"""Claude through Anthropic's Messages API.

Raw HTTP on purpose: the official SDK depends on compiled packages that are not
part of the Python shipped with QGIS.
"""
from __future__ import annotations

import base64
import json

from ..http_client import ApiError, classify
from .base import EFFORTS, ModelInfo, Provider, ToolCall, Turn, effort_traits, interrupted, load_event

API = 'https://api.anthropic.com/v1'
VERSION = '2026-10-21'
FALLBACK_BETA = 'server-side-fallback-2026-07-01'
DEFAULT_MODEL = 'claude-opus-5-6'
MAX_TOKENS = 32_000
DEEP_TOKENS = 64_000  # Reasoning counts towards the limit, so the deepest levels need more room.
# Statuses that error events inside a stream correspond to.
STREAM_STATUS = {'overloaded_error': 529, 'rate_limit_error': 429, 'api_error': 500, 'timeout_error': 504,
                 'authentication_error': 401, 'permission_error': 403, 'billing_error': 402, 'not_found_error': 404}


class AnthropicProvider(Provider):
    def __init__(self, api_key, http=None, base_url=''):
        super().__init__(http)
        self._key, self._base, self._known = api_key, (base_url or API).rstrip('/'), {}

    def _headers(self, beta=None):
        headers = {'x-api-key': self._key, 'anthropic-version': VERSION}
        if beta:
            headers['anthropic-beta'] = beta
        return headers

    def models(self):
        url = f'{self._base}/models?limit=100'
        try:
            answer = self.http.request('GET', url, self._headers(FALLBACK_BETA))
        except ApiError as error:
            if error.kind != 'invalid':
                raise
            answer = self.http.request('GET', url, self._headers())
        models = []
        for item in answer.get('data', []):
            capabilities = item.get('capabilities') or {}
            thinking = (capabilities.get('thinking') or {}).get('types') or {}
            effort = capabilities.get('effort') or {}
            levels = [level for level in EFFORTS if (effort.get(level) or {}).get('supported')] if effort.get('supported') else []
            traits = {'adaptive': bool((thinking.get('adaptive') or {}).get('supported')),
                      'vision': bool((capabilities.get('image_input') or {}).get('supported')),
                      'fallback': bool(item.get('allowed_fallback_models')),
                      'max_tokens': item.get('max_tokens') or MAX_TOKENS, **effort_traits(levels, 'medium')}
            models.append(ModelInfo(item['id'], item.get('display_name') or item['id'], traits))
        self._known = {model.id: model.traits for model in models}
        return sorted(models, key=lambda model: model.id != DEFAULT_MODEL)

    def _traits(self, model):
        if not self._known:
            try:
                self.models()
            except ApiError as error:
                if error.kind in ('auth', 'billing', 'permission', 'cancelled'):
                    raise
        return self._known.get(model, {})

    def add_user(self, text):
        self.messages.append({'role': 'user', 'content': [{'type': 'text', 'text': text}]})

    def _add_assistant_text(self, text):
        self.messages.append({'role': 'assistant', 'content': [{'type': 'text', 'text': text}]})

    def add_results(self, results):
        self.messages.append({'role': 'user', 'content': [
            {'type': 'tool_result', 'tool_use_id': call.id, 'content': self._content(text, image), 'is_error': error}
            for call, text, error, image in results]})

    def forget_images(self):
        for block in self.messages[-1]['content']:
            if isinstance(block.get('content'), list):
                block['content'] = block['content'][0]['text']

    def _content(self, text, image):
        if not image or not self.vision:
            return text
        source = {'type': 'base64', 'media_type': image[1], 'data': base64.b64encode(image[0]).decode('ascii')}
        return [{'type': 'text', 'text': text}, {'type': 'image', 'source': source}]

    def run(self, model, on_text, cancellation):
        traits = self._traits(model)
        effort = self.effort if self.effort in traits.get('efforts', ()) else traits.get('effort')
        room = DEEP_TOKENS if effort in ('xhigh', 'max') else MAX_TOKENS
        body = {
            'model': model, 'max_tokens': min(room, traits.get('max_tokens', MAX_TOKENS)), 'stream': True,
            'system': [{'type': 'text', 'text': self.instructions}],
            'tools': [{'name': tool.name, 'description': tool.description, 'input_schema': tool.schema,
                       'eager_input_streaming': True} for tool in self.tools],
            'messages': self.messages, 'cache_control': {'type': 'ephemeral'},
        }
        if traits.get('adaptive'):
            body['thinking'] = {'type': 'adaptive'}
        if effort:
            body['output_config'] = {'effort': effort}
        if traits.get('fallback'):
            # If a safety filter declines a harmless question, Anthropic retries
            # it on the model recommended for that case.
            body['fallbacks'] = 'default'
        blocks, partial, state = {}, {}, {'stop': None, 'usage': {}, 'model': model, 'done': False}
        headers = self._headers(FALLBACK_BETA if traits.get('fallback') else None)
        for _event, data in self.http.stream(f'{self._base}/messages', headers, body, cancellation):
            self._apply(load_event(data), blocks, partial, state, on_text)
        if not state['done']:
            raise interrupted()
        return self._finish([blocks[index] for index in sorted(blocks)], partial, state)

    @staticmethod
    def _apply(event, blocks, partial, state, on_text):
        kind = event.get('type')
        if kind == 'message_start':
            message = event.get('message', {})
            state['model'] = message.get('model') or state['model']
            state['usage'].update(message.get('usage') or {})
        elif kind == 'content_block_start':
            block = dict(event['content_block'])
            blocks[event['index']] = block
            if block.get('type') == 'tool_use':
                partial[event['index']] = ''
            elif block.get('type') == 'text' and block.get('text'):
                on_text(block['text'])
        elif kind == 'content_block_delta':
            block, delta = blocks[event['index']], event['delta']
            if delta['type'] == 'text_delta':
                block['text'] += delta['text']
                on_text(delta['text'])
            elif delta['type'] == 'input_json_delta':
                partial[event['index']] += delta['partial_json']
            elif delta['type'] == 'thinking_delta':
                block['thinking'] = block.get('thinking', '') + delta['thinking']
            elif delta['type'] == 'signature_delta':
                block['signature'] = delta['signature']
        elif kind == 'message_delta':
            state['stop'] = (event.get('delta') or {}).get('stop_reason') or state['stop']
            state['usage'].update(event.get('usage') or {})
        elif kind == 'message_stop':
            state['done'] = True
        elif kind == 'error':
            error = event.get('error') or {}
            raise classify(STREAM_STATUS.get(error.get('type'), 400), {'error': error})

    def _finish(self, content, partial, state):
        calls = []
        tool_blocks = [block for block in content if block.get('type') == 'tool_use']
        for block, raw in zip(tool_blocks, (partial[index] for index in sorted(partial))):
            call = ToolCall(block['id'], block['name'], raw)
            block['input'] = call.arguments if call.arguments is not None else {}
            calls.append(call)
        text = ''.join(block.get('text', '') for block in content if block.get('type') == 'text')
        stop = {'end_turn': 'end', 'stop_sequence': 'end', 'tool_use': 'tools', 'pause_turn': 'resume',
                'refusal': 'refusal'}.get(state['stop'], 'length')
        if state['stop'] == 'schema_enforcement_failed':
            raise ApiError('busy', 'O modelo não concluiu a resposta. Tente novamente.')
        if stop in ('end', 'tools', 'resume'):
            echo = _echo(content)
            if echo:
                self.messages.append({'role': 'assistant', 'content': echo})
            boundary = max((i for i, block in enumerate(content) if block.get('type') == 'fallback'), default=-1)
            valid = {block['id'] for block in content[boundary + 1:] if block.get('type') == 'tool_use'}
            calls = [call for call in calls if call.id in valid]
        usage = state['usage']
        spent = {'input': sum(usage.get(key) or 0 for key in
                              ('input_tokens', 'cache_creation_input_tokens', 'cache_read_input_tokens')),
                 'output': usage.get('output_tokens') or 0}
        return Turn(text, calls if stop == 'tools' else [], stop, spent, state['model'])


def _echo(content):
    """Assistant turn to send back: unchanged, except around a model fallback.

    When another model finished the answer, the unfinished reasoning and tool
    calls that precede the switch must be left out.
    """
    boundary = max((i for i, block in enumerate(content) if block.get('type') == 'fallback'), default=-1)
    kept = [block for index, block in enumerate(content)
            if index >= boundary or block.get('type') in ('text', 'fallback')]
    return [json.loads(json.dumps(block)) for block in kept if block.get('type') != 'text' or block.get('text')]
