"""Services that follow the Chat Completions format.

Covers Gemini and OpenRouter, and any compatible server chosen by the user,
including models that run on their own computer (Ollama, LM Studio).
"""
from __future__ import annotations

from ..http_client import classify
from .base import ModelInfo, Provider, ToolCall, Turn, data_uri, interrupted, load_event


class ChatCompletionsProvider(Provider):
    def __init__(self, base_url, api_key='', http=None, model_filter=None, extra_headers=None, listing=None, traits=None, nested=False):
        """``traits(item)`` reads what the service says about a model; ``nested`` sends the effort inside ``reasoning``."""
        super().__init__(http)
        self._read_traits, self._nested = traits or (lambda item: {}), nested
        self._base, self._key = base_url.rstrip('/'), api_key
        self._filter, self._extra, self._listing = model_filter or (lambda item: True), extra_headers or {}, listing

    def _headers(self):
        headers = dict(self._extra)
        if self._key:
            headers['Authorization'] = f'Bearer {self._key}'
        return headers

    def models(self):
        answer = self.http.request('GET', self._listing or f'{self._base}/models', self._headers())
        models = []
        for item in answer.get('data') or []:
            if item.get('id') and self._filter(item):
                identifier = item['id'].removeprefix('models/')
                models.append(ModelInfo(identifier, item.get('name') or item.get('display_name') or identifier, self._read_traits(item)))
        return models

    def start(self, instructions, tools, transcript=()):
        super().start(instructions, tools, transcript)
        self.messages.insert(0, {'role': 'system', 'content': instructions})

    def add_user(self, text):
        self.messages.append({'role': 'user', 'content': text})

    def _add_assistant_text(self, text):
        self.messages.append({'role': 'assistant', 'content': text})

    def add_results(self, results):
        self.messages += [{'role': 'tool', 'tool_call_id': call.id, 'content': ('Erro: ' if error else '') + text}
                          for call, text, error, _image in results]
        images = [image for *_, image in results if image]
        if images and self.vision:  # In this format a tool answers with text only: the picture follows as a message.
            self.messages.append({'role': 'user', 'content': [
                {'type': 'text', 'text': '[Imagem do mapa devolvida por ver_mapa.]'},
                *({'type': 'image_url', 'image_url': {'url': data_uri(image)}} for image in images)]})

    def forget_images(self):
        if isinstance(self.messages[-1].get('content'), list):
            self.messages.pop()

    def run(self, model, on_text, cancellation):
        body = {'model': model, 'messages': self.messages, 'stream': True, 'stream_options': {'include_usage': True},
                'tools': [{'type': 'function', 'function': {'name': tool.name, 'description': tool.description,
                                                            'parameters': tool.schema}} for tool in self.tools]}
        if self.effort:
            body.update({'reasoning': {'effort': self.effort}} if self._nested else {'reasoning_effort': self.effort})
        text, calls, reasoning, reason, usage, served = [], {}, [], None, {}, model
        for _event, data in self.http.stream(f'{self._base}/chat/completions', self._headers(), body, cancellation):
            if data.strip() == '[DONE]':
                break
            chunk = load_event(data)
            if chunk.get('error'):
                error = chunk['error']
                code = error.get('code') if isinstance(error, dict) else None
                raise classify(code if isinstance(code, int) else 400, chunk)
            usage, served = chunk.get('usage') or usage, chunk.get('model') or served
            for choice in chunk.get('choices') or []:
                delta = choice.get('delta') or {}
                if delta.get('content'):
                    text.append(delta['content'])
                    on_text(delta['content'])
                for piece in delta.get('tool_calls') or []:
                    _merge_call(calls, piece)
                reasoning += delta.get('reasoning_details') or []
                reason = choice.get('finish_reason') or reason
        if reason is None:
            raise interrupted()
        return self._finish(''.join(text), [calls[key] for key in sorted(calls)], reasoning, reason, usage, served)

    def _finish(self, text, calls, reasoning, reason, usage, model):
        if reason in ('length', 'content_filter'):
            return Turn(text, [], 'length' if reason == 'length' else 'refusal', {}, model)
        message = {'role': 'assistant', 'content': text or None}
        for position, call in enumerate(calls):
            call.setdefault('id', f'chamada_{len(self.messages)}_{position}')
        if calls:
            message['tool_calls'] = calls
        else:
            message['content'] = text
        if reasoning:
            message['reasoning_details'] = _merge_reasoning(reasoning)
        self.messages.append(message)
        found = [ToolCall(call['id'], call['function'].get('name') or '', call['function'].get('arguments') or '')
                 for call in calls]
        return Turn(text, found, 'tools' if found else 'end',
                    {'input': usage.get('prompt_tokens') or 0, 'output': usage.get('completion_tokens') or 0}, model)


def _merge_call(calls, piece):
    """Accumulate a streamed tool call, keeping fields the service adds.

    Gemini, for instance, attaches a signature that must be sent back intact.
    """
    index = piece.get('index')
    if index is None:  # Some servers send complete calls without an index.
        index = len(calls)
    call = calls.setdefault(index, {'type': 'function', 'function': {'name': '', 'arguments': ''}})
    for key, value in piece.items():
        if key == 'function':
            for name, part in (value or {}).items():
                if name == 'arguments':
                    call['function']['arguments'] += part or ''
                elif part:
                    call['function'][name] = part
        elif key != 'index' and value:
            call[key] = value


def _merge_reasoning(pieces):
    """Join streamed reasoning fragments that belong to the same block."""
    merged = []
    for piece in pieces:
        last = merged[-1] if merged else None
        same = last and all(last.get(key) == piece.get(key) for key in ('type', 'index')) and piece.get('index') is not None
        if not same:
            merged.append(dict(piece))
            continue
        for key, value in piece.items():
            if key in ('text', 'summary', 'data') and isinstance(value, str):
                last[key] = (last.get(key) or '') + value
            elif value is not None:
                last[key] = value
    return merged
