"""OpenAI models through the Responses API.

Used with an API key and with "Sign in with ChatGPT", in which the request is
paid by the user's ChatGPT plan.  That route accepts only stateless, streamed
requests and requires tools to be grouped in a namespace.
"""
from __future__ import annotations

from ..http_client import ApiError, classify
from .base import ModelInfo, Provider, ToolCall, Turn, data_uri, effort_traits, interrupted, load_event

API = 'https://api.openai.com/v1'
# Levels documented for the current families; the account catalogue, when it brings its own list, wins.
USUAL_EFFORTS = ('low', 'medium', 'high', 'xhigh', 'max')
NAMESPACE = 'bdgd'


class OpenAIProvider(Provider):
    """``credential()`` returns a valid bearer token for each request."""

    def __init__(self, credential, http=None, plan=False, base_url=API):
        super().__init__(http)
        self._credential, self.plan, self._base = credential, plan, base_url.rstrip('/')

    def _headers(self):
        return {'Authorization': f'Bearer {self._credential()}'}

    def models(self):
        answer = self.http.request('GET', f'{self._base}/models', self._headers())
        if 'models' in answer:  # Catalogue of the signed-in ChatGPT account, in its own order.
            return [ModelInfo(item['slug'], item.get('display_name') or item['slug'], self._traits(item))
                    for item in answer['models'] if item.get('visibility') == 'list']
        excluded = ('audio', 'realtime', 'image', 'transcribe', 'tts', 'search', 'embedding', 'instruct', 'moderation',
                    'codex', 'cyber')
        models = [item for item in answer.get('data', [])
                  if str(item.get('id', '')).startswith('gpt-') and not any(word in item['id'] for word in excluded)]
        models.sort(key=lambda item: item.get('created') or 0, reverse=True)
        return [ModelInfo(item['id'], item['id'], self._traits({'slug': item['id']})) for item in models]

    @staticmethod
    def _traits(item):
        reasons = not item['slug'].startswith(('gpt-3', 'gpt-4')) and '-chat' not in item['slug']
        levels = item.get('supported_reasoning_levels')
        # Without an effort the API uses medium; the catalogue's own default belongs to another program.
        traits = effort_traits(levels if levels is not None else USUAL_EFFORTS if reasons else (), 'medium')
        return {**traits, 'vision': 'image' in item.get('input_modalities', ('text', 'image'))}

    def add_user(self, text):
        self.messages.append({'role': 'user', 'content': text})

    def _add_assistant_text(self, text):
        self.messages.append({'role': 'assistant', 'content': text})

    def add_results(self, results):
        self.messages += [{'type': 'function_call_output', 'call_id': call.id,
                           'output': self._output(('Erro: ' if error else '') + text, image)} for call, text, error, image in results]

    def forget_images(self):
        for item in self.messages:
            if isinstance(item.get('output'), list):
                item['output'] = item['output'][0]['text']

    def _output(self, text, image):
        if not image or not self.vision:
            return text
        return [{'type': 'input_text', 'text': text}, {'type': 'input_image', 'image_url': data_uri(image), 'detail': 'high'}]

    def run(self, model, on_text, cancellation):
        functions = [{'type': 'function', 'name': tool.name, 'description': tool.description,
                      'parameters': tool.schema, 'strict': False} for tool in self.tools]
        if self.plan:
            functions = [{'type': 'namespace', 'name': NAMESPACE, 'tools': functions,
                          'description': 'Consulta às bases BDGD ativas no QGIS.'}]
        body = {'model': model, 'instructions': self.instructions, 'input': self.messages, 'store': False, 'stream': True,
                'tools': functions}
        if self.effort:
            body['reasoning'] = {'effort': self.effort}
        items, final = {}, None
        for _event, data in self.http.stream(f'{self._base}/responses', self._headers(), body, cancellation):
            event = load_event(data)
            kind = event.get('type')
            if kind == 'response.output_text.delta':
                on_text(event.get('delta', ''))
            elif kind == 'response.refusal.delta':
                on_text(event.get('delta', ''))
            elif kind == 'response.output_item.done':
                items[event.get('output_index', len(items))] = event['item']
            elif kind == 'response.completed':
                final = event.get('response') or {}
            elif kind == 'response.incomplete':
                reason = ((event.get('response') or {}).get('incomplete_details') or {}).get('reason')
                return Turn('', [], 'refusal' if reason == 'content_filter' else 'length', {}, model)
            elif kind == 'response.failed':
                raise _stream_error((event.get('response') or {}).get('error') or {})
            elif kind == 'error':
                raise _stream_error(event.get('error') or event)
        if final is None:
            raise interrupted()
        output = final.get('output') or [items[index] for index in sorted(items)]
        self.messages += [_replayable(item) for item in output]
        calls = [ToolCall(item['call_id'], item['name'], item.get('arguments') or '')
                 for item in output if item.get('type') == 'function_call']
        parts = [part for item in output if item.get('type') == 'message' for part in item.get('content') or []]
        text = ''.join(part.get('text') or part.get('refusal') or '' for part in parts)
        usage = final.get('usage') or {}
        return Turn(text, calls, 'tools' if calls else 'end',
                    {'input': usage.get('input_tokens') or 0, 'output': usage.get('output_tokens') or 0},
                    final.get('model') or model)


def _replayable(item):
    """Output item as input: the same content, without response-only fields."""
    clean = {key: value for key, value in item.items() if key != 'status' and value is not None}
    if clean.get('type') == 'message':
        clean['content'] = [{key: value for key, value in part.items() if key != 'logprobs'} for part in clean['content']]
    return clean


def _stream_error(error):
    code = str(error.get('code') or error.get('type') or '')
    status = {'rate_limit_exceeded': 429, 'server_error': 500, 'server_is_overloaded': 503,
              'subscription_sharing_usage_limit_exceeded': 429, 'subscription_sharing_usage_unavailable': 503,
              'subscription_sharing_user_unavailable': 503, 'context_length_exceeded': 400}.get(code, 400)
    failure = classify(status, {'error': error})
    if code == 'invalid_prompt' and 'policy' in failure.detail.lower():
        return ApiError('refusal', 'O serviço de IA recusou esta pergunta por sua política de uso.', status, code, failure.detail)
    return failure
