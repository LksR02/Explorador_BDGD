"""In-process stand-ins for the AI services, strict about what they receive."""
from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs


class FakeService:
    """Answers each request with the next step of ``script``.

    A step is a list of events (streamed as server-sent events), a dict (JSON),
    or ``(status, payload[, headers])``. It may also be a function that receives
    the decoded request and returns one of those.
    """

    def __init__(self, script):
        self.script, self.requests, self.release = list(script), [], threading.Event()
        service = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = 'HTTP/1.1'

            def log_message(self, *_):
                pass

            def _reply(self):
                size = int(self.headers.get('Content-Length') or 0)
                raw = self.rfile.read(size).decode('utf-8')
                kind = self.headers.get('Content-Type', '')
                body = json.loads(raw) if 'json' in kind and raw else {k: v[0] for k, v in parse_qs(raw).items()}
                service.requests.append({'method': self.command, 'path': self.path, 'headers': self.headers,
                                         'body': json.loads(json.dumps(body))})
                step = service.script.pop(0)
                if callable(step):
                    step = step(body)
                if isinstance(step, list):
                    return self._stream(step)
                status, payload, *headers = step if isinstance(step, tuple) else (200, step)
                data = json.dumps(payload).encode()
                self.send_response(status)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(data)))
                for name, value in (headers[0] if headers else {}).items():
                    self.send_header(name, value)
                self.end_headers()
                self.wfile.write(data)

            def _stream(self, events):
                self.send_response(200)
                self.send_header('Content-Type', 'text/event-stream')
                self.send_header('Transfer-Encoding', 'chunked')
                self.end_headers()
                for event in events:
                    if event == 'WAIT':  # Keeps the answer open, like a model that is thinking.
                        service.release.wait(10)
                        continue
                    text = event if isinstance(event, str) else (
                        f'event: {event["type"]}\n' if 'type' in event else '') + f'data: {json.dumps(event)}\n\n'
                    data = text.encode()
                    try:
                        self.wfile.write(f'{len(data):x}\r\n'.encode() + data + b'\r\n')
                        self.wfile.flush()
                    except OSError:
                        return
                self.wfile.write(b'0\r\n\r\n')

            do_GET = do_POST = _reply

        self._server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self._server.daemon_threads = True
        self._server.handle_error = lambda *_: None  # Clients that give up are part of the tests.
        self.url = f'http://127.0.0.1:{self._server.server_address[1]}'
        threading.Thread(target=self._server.serve_forever, kwargs={'poll_interval': 0.05}, daemon=True).start()

    def close(self):
        self.release.set()
        self._server.shutdown()
        self._server.server_close()


# ------------------------------------------------------------ Claude messages
CLAUDE_MODELS = {'data': [
    {'id': 'claude-haiku-4-5', 'display_name': 'Claude Haiku 4.5', 'max_tokens': 64000,
     'capabilities': {'thinking': {'types': {'adaptive': {'supported': False}}}, 'effort': {'supported': False}}},
    {'id': 'claude-opus-5-6', 'display_name': 'Claude Opus 5.6', 'max_tokens': 128000,
     'allowed_fallback_models': ['claude-opus-4-8'],
     'capabilities': {'thinking': {'types': {'adaptive': {'supported': True}}}, 'image_input': {'supported': True},
                      'effort': {'supported': True, 'xhigh': {'supported': False}, **{level: {'supported': True} for level in ('low', 'medium', 'high', 'max')}}}},
]}


def claude_answer(text='', tools=(), stop=None, thinking='assinatura-1'):
    events = [{'type': 'message_start', 'message': {'id': 'msg_1', 'model': 'claude-opus-5-6',
                                                    'usage': {'input_tokens': 10, 'cache_read_input_tokens': 5}}},
              {'type': 'ping'}]
    index = 0
    if thinking:
        events += [{'type': 'content_block_start', 'index': 0, 'content_block': {'type': 'thinking', 'thinking': '', 'signature': ''}},
                   {'type': 'content_block_delta', 'index': 0, 'delta': {'type': 'signature_delta', 'signature': thinking}},
                   {'type': 'content_block_stop', 'index': 0}]
        index = 1
    if text:
        events.append({'type': 'content_block_start', 'index': index, 'content_block': {'type': 'text', 'text': ''}})
        events += [{'type': 'content_block_delta', 'index': index, 'delta': {'type': 'text_delta', 'text': piece}}
                   for piece in (text[:4], text[4:])]
        events.append({'type': 'content_block_stop', 'index': index})
        index += 1
    for identifier, name, arguments in tools:
        raw = arguments if isinstance(arguments, str) else json.dumps(arguments)
        events += [{'type': 'content_block_start', 'index': index,
                    'content_block': {'type': 'tool_use', 'id': identifier, 'name': name, 'input': {}}},
                   {'type': 'content_block_delta', 'index': index, 'delta': {'type': 'input_json_delta', 'partial_json': raw[:7]}},
                   {'type': 'content_block_delta', 'index': index, 'delta': {'type': 'input_json_delta', 'partial_json': raw[7:]}},
                   {'type': 'content_block_stop', 'index': index}]
        index += 1
    return events + [{'type': 'message_delta', 'delta': {'stop_reason': stop or ('tool_use' if tools else 'end_turn')},
                      'usage': {'output_tokens': 7}}, {'type': 'message_stop'}]


def check_claude_history(requests):
    """Raise unless every request only extends the previous one."""
    bodies = [item['body'] for item in requests if item['path'].endswith('/messages')]
    for before, after in zip(bodies, bodies[1:]):
        assert after['messages'][:len(before['messages'])] == before['messages'], 'o histórico foi reescrito'
        assert after['system'] == before['system'] and after['tools'] == before['tools'], 'instruções ou ferramentas mudaram'
    for body in bodies:
        pending = set()
        for message in body['messages']:
            answered = {block['tool_use_id'] for block in message['content'] if block['type'] == 'tool_result'}
            assert answered == pending, 'chamada de ferramenta sem resposta'
            pending = {block['id'] for block in message['content'] if block['type'] == 'tool_use'}
        assert not pending and body['messages'][-1]['role'] == 'user'


# ----------------------------------------------------------- OpenAI Responses
def responses_answer(text='', tools=(), namespace=None):
    output = [{'type': 'reasoning', 'id': 'rs_1', 'summary': [], 'encrypted_content': 'cifrado', 'status': None}]
    output += [{'type': 'function_call', 'id': f'fc_{identifier}', 'call_id': identifier, 'name': name, 'status': 'completed',
                'arguments': json.dumps(arguments), **({'namespace': namespace} if namespace else {})}
               for identifier, name, arguments in tools]
    if text:
        output.append({'type': 'message', 'id': 'msg_1', 'role': 'assistant', 'status': 'completed',
                       'content': [{'type': 'output_text', 'text': text, 'annotations': [], 'logprobs': []}]})
    events = [{'type': 'response.created', 'response': {}}]
    if text:
        events += [{'type': 'response.output_text.delta', 'delta': piece} for piece in (text[:4], text[4:])]
    events += [{'type': 'response.output_item.done', 'output_index': index, 'item': item} for index, item in enumerate(output)]
    return events + [{'type': 'response.completed', 'response': {
        'model': 'gpt-teste', 'output': output, 'usage': {'input_tokens': 11, 'output_tokens': 3}}}]


# ----------------------------------------------------------- Chat Completions
def chat_answer(text='', tools=(), extra=None):
    chunks = [{'choices': [{'delta': {'role': 'assistant', 'content': piece}}]} for piece in ((text[:4], text[4:]) if text else ())]
    for index, (identifier, name, arguments) in enumerate(tools):
        raw = json.dumps(arguments)
        chunks.append({'choices': [{'delta': {'tool_calls': [
            {'index': index, 'id': identifier, 'type': 'function', 'function': {'name': name, 'arguments': raw[:5]}, **(extra or {})}]}}]})
        chunks.append({'choices': [{'delta': {'tool_calls': [{'index': index, 'function': {'arguments': raw[5:]}}]}}]})
    chunks.append({'choices': [{'delta': {}, 'finish_reason': 'tool_calls' if tools else 'stop'}]})
    chunks.append({'choices': [], 'model': 'modelo-teste', 'usage': {'prompt_tokens': 9, 'completion_tokens': 2}})
    return chunks + ['data: [DONE]\n\n']
