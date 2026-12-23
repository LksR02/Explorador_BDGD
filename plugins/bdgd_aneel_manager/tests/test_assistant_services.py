import base64
import hashlib
import json
import shutil
import tempfile
import threading
import time
import unittest
import urllib.request
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from bdgd_aneel_manager.assistant import http_client, sign_in
from bdgd_aneel_manager.assistant.agent import MAX_STEPS, Conversation
from bdgd_aneel_manager.assistant.http_client import ApiError, Cancellation, HttpClient
from bdgd_aneel_manager.assistant.local_base import LocalEngine, discover_bases
from bdgd_aneel_manager.assistant.providers.anthropic import AnthropicProvider
from bdgd_aneel_manager.assistant.providers.catalog import PROVIDERS, _gemini_traits, _openrouter_traits, connected, create
from bdgd_aneel_manager.assistant.providers.chat_completions import ChatCompletionsProvider
from bdgd_aneel_manager.assistant.providers.openai_responses import OpenAIProvider
from bdgd_aneel_manager.assistant.secret_store import SecretStore
from bdgd_aneel_manager.assistant.tool_definitions import DEFINITIONS
from bdgd_aneel_manager.assistant.tools import Outcome, Toolbox
from bdgd_aneel_manager.assistant.workspace import Workspace
from bdgd_aneel_manager.tests.bdgd_fixture import prepared_storage
from bdgd_aneel_manager.tests.fake_ai import (
    CLAUDE_MODELS, FakeService, chat_answer, check_claude_history, claude_answer, responses_answer,
)

COUNT = {'sql': 'SELECT count(DISTINCT COD_ID) AS unidades FROM UCBT', 'objetivo': 'Total de unidades'}
QUICK = patch.object(http_client, 'RETRY_DELAYS', (0.01, 0.01))


class ServiceCase(unittest.TestCase):
    def setUp(self):
        QUICK.start()
        self.addCleanup(QUICK.stop)
        self.workspace = Workspace()
        self.workspace.activate(LocalEngine([base for base in discover_bases(prepared_storage()) if base.year == 2024]))
        self.addCleanup(self.workspace.close)
        self.conversation = Conversation(self.workspace, Toolbox(self.workspace))
        self.events = []

    def service(self, *script):
        service = FakeService(script)
        self.addCleanup(service.close)
        return service

    def ask(self, provider, question='Quantas unidades existem?', cancellation=None, mode='direta', effort=lambda: None):
        self.conversation.use(provider)
        return self.conversation.ask(question, 'claude-opus-5-6', mode, lambda kind, value: self.events.append((kind, value)),
                                     cancellation or Cancellation(), effort)

    def streamed(self):
        return ''.join(value for kind, value in self.events if kind == 'text')


class ClaudeTests(ServiceCase):
    def test_answer_is_grounded_and_history_only_grows(self):
        service = self.service(CLAUDE_MODELS, claude_answer('Vou contar.', [('t1', 'consultar', COUNT)]),
                               claude_answer('São **240** unidades.'), claude_answer('De nada.'))
        provider = AnthropicProvider('chave', base_url=service.url)
        exchange = self.ask(provider)
        self.assertEqual((exchange.answer, exchange.sources), ('São **240** unidades.', (('TESTE_RJ_2024', 'UCBT'),)))
        self.assertEqual(exchange.usage, {'input': 30, 'output': 14})
        self.assertEqual(self.streamed(), 'Vou contar.São **240** unidades.')
        self.ask(provider, 'Obrigado')
        check_claude_history(service.requests)
        first, last = service.requests[1], service.requests[-1]['body']
        self.assertEqual((first['headers']['x-api-key'], first['headers']['anthropic-version']), ('chave', '2026-10-21'))
        self.assertIn('server-side-fallback', first['headers']['anthropic-beta'])
        self.assertEqual((first['body']['fallbacks'], first['body']['thinking']), ('default', {'type': 'adaptive'}))
        self.assertFalse({'temperature', 'top_p', 'top_k', 'tool_choice'} & set(first['body']))
        self.assertEqual(last['messages'][1]['content'][0], {'type': 'thinking', 'thinking': '', 'signature': 'assinatura-1'})
        result = json.loads(last['messages'][2]['content'][0]['content'])
        self.assertEqual(result['linhas'], [[240]])
        self.assertIn('arquivos locais: teste_rj: 2024', last['messages'][0]['content'][0]['text'])
        self.assertEqual(last['messages'][-1]['content'][0]['text'], 'Obrigado')  # Context is not repeated.

    def test_tool_errors_and_broken_arguments_go_back_to_the_model(self):
        service = self.service(CLAUDE_MODELS, claude_answer(tools=[('t1', 'consultar', '{"sql": "SELECT'), ('t2', 'consultar', {
            'sql': 'DELETE FROM UCBT', 'objetivo': 'x'})]), claude_answer('Não é possível.'))
        self.assertEqual(self.ask(AnthropicProvider('k', base_url=service.url)).answer, 'Não é possível.')
        results = service.requests[-1]['body']['messages'][-1]['content']
        self.assertEqual([(item['tool_use_id'], item['is_error']) for item in results], [('t1', True), ('t2', True)])
        check_claude_history(service.requests)

    def test_unfinished_work_before_a_model_fallback_is_not_sent_back(self):
        answer = claude_answer('Início ', [('perdida', 'consultar', COUNT)])[:-2]
        answer += [{'type': 'content_block_start', 'index': 3, 'content_block': {
            'type': 'fallback', 'from': {'model': 'claude-opus-5-6'}, 'to': {'model': 'claude-opus-4-8'}}}, {'type': 'content_block_stop', 'index': 3},
            {'type': 'content_block_start', 'index': 4, 'content_block': {'type': 'text', 'text': ''}},
            {'type': 'content_block_delta', 'index': 4, 'delta': {'type': 'text_delta', 'text': 'e fim.'}},
            {'type': 'message_delta', 'delta': {'stop_reason': 'end_turn'}, 'usage': {}}, {'type': 'message_stop'}]
        service = self.service(CLAUDE_MODELS, answer, claude_answer('ok'))
        provider = AnthropicProvider('k', base_url=service.url)
        self.assertEqual(self.ask(provider).answer, 'Início e fim.')
        self.ask(provider, 'Outra')
        echoed = service.requests[-1]['body']['messages'][1]['content']
        self.assertEqual([block['type'] for block in echoed], ['text', 'fallback', 'text'])

    def test_refusal_and_overload(self):
        service = self.service(CLAUDE_MODELS, claude_answer('parcial', stop='refusal'),
                               (529, {'error': {'type': 'overloaded_error', 'message': 'busy'}}), claude_answer('Pronto.'))
        provider = AnthropicProvider('k', base_url=service.url)
        with self.assertRaises(ApiError) as caught:
            self.ask(provider)
        self.assertEqual((caught.exception.kind, provider.messages, self.conversation.exchanges), ('refusal', [], []))
        self.assertEqual(self.ask(provider).answer, 'Pronto.')  # Retried once, transparently.

    def test_failures_are_explained(self):
        cases = ((401, {'error': {'type': 'authentication_error', 'message': 'x'}}, 'auth'),
                 (400, {'error': {'type': 'invalid_request_error', 'message': 'Your credit balance is too low'}}, 'billing'),
                 (404, {'error': {'type': 'not_found_error', 'message': 'model'}}, 'model'),
                 (429, {'error': {'type': 'rate_limit_error', 'message': 'x'}}, 'rate'),
                 (400, {'error': {'type': 'invalid_request_error', 'message': 'prompt is too long'}}, 'context'))
        for status, payload, kind in cases:
            service = self.service(CLAUDE_MODELS, (status, payload))
            with self.subTest(kind), self.assertRaises(ApiError) as caught:
                self.ask(AnthropicProvider('k', base_url=service.url))
            self.assertEqual(caught.exception.kind, kind)

    def test_error_inside_the_stream_and_early_end(self):
        broken = claude_answer('Texto')
        service = self.service(CLAUDE_MODELS, broken[:4] + [{'type': 'error', 'error': {'type': 'overloaded_error', 'message': 'x'}}],
                               broken[:-1])
        for kind in ('busy', 'network'):
            with self.subTest(kind), self.assertRaises(ApiError) as caught:
                self.ask(AnthropicProvider('k', base_url=service.url) if kind == 'busy' else self.conversation._provider)
            self.assertEqual(caught.exception.kind, kind)

    def test_stop_button_interrupts_a_waiting_answer(self):
        service = self.service(CLAUDE_MODELS, claude_answer('Texto')[:7] + ['WAIT'])
        cancellation, started = Cancellation(), time.monotonic()
        threading.Timer(0.4, cancellation.cancel).start()
        provider = AnthropicProvider('k', base_url=service.url)
        with self.assertRaises(ApiError) as caught:
            self.ask(provider, cancellation=cancellation)
        self.assertEqual((caught.exception.kind, provider.messages), ('cancelled', []))
        self.assertLess(time.monotonic() - started, 4)


class OtherServicesTests(ServiceCase):
    def test_chatgpt_plan_groups_tools_and_replays_reasoning(self):
        service = self.service(responses_answer(tools=[('c1', 'consultar', COUNT)], namespace='bdgd'), responses_answer('240 unidades.'))
        provider = OpenAIProvider(lambda: 'token', plan=True, base_url=service.url)
        self.assertEqual(self.ask(provider).answer, '240 unidades.')
        first, second = (item['body'] for item in service.requests)
        self.assertEqual((first['store'], first['stream'], first['tools'][0]['type'], len(first['tools'][0]['tools'])),
                         (False, True, 'namespace', len(DEFINITIONS)))
        self.assertFalse({'temperature', 'max_output_tokens', 'metadata', 'previous_response_id', 'user'} & set(first))
        self.assertEqual([item.get('type', item.get('role')) for item in second['input']],
                         ['user', 'reasoning', 'function_call', 'function_call_output'])
        self.assertEqual((second['input'][1]['encrypted_content'], second['input'][2]['namespace']), ('cifrado', 'bdgd'))
        self.assertNotIn('status', second['input'][2])
        self.assertEqual(service.requests[0]['headers']['Authorization'], 'Bearer token')

    def test_api_key_uses_plain_functions(self):
        service = self.service(responses_answer('ok'))
        self.ask(OpenAIProvider(lambda: 'k', base_url=service.url))
        self.assertEqual({tool['type'] for tool in service.requests[0]['body']['tools']}, {'function'})

    def test_chatgpt_limit_is_reported_as_such(self):
        limit = {'code': 'subscription_sharing_usage_limit_exceeded', 'message': 'limit'}
        service = self.service((429, {'error': limit}), [{'type': 'response.failed', 'response': {'error': limit}}])
        provider = OpenAIProvider(lambda: 'token', plan=True, base_url=service.url)
        for _ in range(2):
            with self.assertRaises(ApiError) as caught:
                self.ask(provider)
            self.assertEqual(caught.exception.kind, 'limit')

    def test_compatible_services_keep_the_fields_they_add(self):
        signature = {'extra_content': {'google': {'thought_signature': 'xyz'}}}
        service = self.service(chat_answer('Um momento.', [('c1', 'consultar', COUNT)], signature), chat_answer('São 240.'))
        provider = ChatCompletionsProvider(service.url, 'k')
        self.assertEqual(self.ask(provider).answer, 'São 240.')
        messages = service.requests[1]['body']['messages']
        self.assertEqual([message['role'] for message in messages], ['system', 'user', 'assistant', 'tool'])
        self.assertEqual((messages[2]['tool_calls'][0]['extra_content'], json.loads(messages[2]['tool_calls'][0]['function']['arguments'])),
                         (signature['extra_content'], COUNT))
        service = self.service(chat_answer('Texto')[:-3])
        with self.assertRaises(ApiError):
            self.ask(ChatCompletionsProvider(service.url))

    def test_changing_the_ai_keeps_the_conversation(self):
        first, second = self.service(chat_answer('Resposta um.')), self.service(responses_answer('Resposta dois.'))
        self.ask(ChatCompletionsProvider(first.url), 'Pergunta um')
        self.ask(OpenAIProvider(lambda: 'k', base_url=second.url), 'Pergunta dois')
        history = second.requests[0]['body']['input']
        self.assertEqual([item['content'] for item in history[:2]], ['Pergunta um', 'Resposta um.'])
        self.assertIn('bases disponíveis', history[2]['content'])

    def test_endless_tool_use_is_bounded(self):
        script = [chat_answer(tools=[(f'c{i}', 'listar_bases', {})]) for i in range(MAX_STEPS + 1)]
        service = self.service(*script)
        with self.assertRaisesRegex(ApiError, 'etapas demais'):
            self.ask(ChatCompletionsProvider(service.url))
        self.assertEqual(len(service.requests), MAX_STEPS)
        self.assertIn('Limite de etapas', service.requests[-1]['body']['messages'][-1]['content'])

    def test_catalogue_lists_only_usable_models(self):
        service = self.service({'data': [{'id': 'gpt-9', 'created': 2}, {'id': 'gpt-8', 'created': 1}, {'id': 'gpt-9-audio', 'created': 3},
                                         {'id': 'text-embedding', 'created': 4}]},
                               {'models': [{'slug': 'a', 'display_name': 'A', 'visibility': 'list'}, {'slug': 'b', 'visibility': 'hide'}]})
        provider = OpenAIProvider(lambda: 'k', base_url=service.url)
        self.assertEqual([model.id for model in provider.models()], ['gpt-9', 'gpt-8'])
        self.assertEqual([model.label for model in provider.models()], ['A'])


class EffortTests(ServiceCase):
    """The level reaches each service in its own words and may change in the middle of an answer."""

    def bodies(self, provider, service, *levels):
        chosen = iter(levels)
        self.ask(provider, effort=lambda: next(chosen))
        return [item['body'] for item in service.requests if item['method'] == 'POST']

    def test_level_is_read_again_before_each_step(self):
        service = self.service(CLAUDE_MODELS, claude_answer(tools=[('t1', 'consultar', COUNT)]), claude_answer('ok'))
        bodies = self.bodies(AnthropicProvider('k', base_url=service.url), service, 'low', 'max')
        self.assertEqual([(body['output_config'], body['max_tokens']) for body in bodies], [({'effort': 'low'}, 32000), ({'effort': 'max'}, 64000)])
        service = self.service(CLAUDE_MODELS, claude_answer('ok'))
        self.assertEqual(self.bodies(AnthropicProvider('k', base_url=service.url), service, None)[0]['output_config'], {'effort': 'medium'})

    def test_each_service_has_its_own_field(self):
        service = self.service(responses_answer('ok'), responses_answer('ok'))
        provider = OpenAIProvider(lambda: 'k', base_url=service.url)
        self.assertEqual(self.bodies(provider, service, 'xhigh')[0]['reasoning'], {'effort': 'xhigh'})
        self.assertNotIn('reasoning', self.bodies(provider, service, None)[-1])  # The service's own default.
        service = self.service(chat_answer('ok'))
        self.assertEqual(self.bodies(ChatCompletionsProvider(service.url), service, 'high')[0]['reasoning_effort'], 'high')
        service = self.service(chat_answer('ok'))
        self.assertEqual(self.bodies(ChatCompletionsProvider(service.url, nested=True), service, 'high')[0]['reasoning'], {'effort': 'high'})

    def test_model_without_the_level_still_answers(self):
        refused = (400, {'error': {'message': "Unsupported value: 'reasoning.effort' does not support 'max'", 'code': 'unsupported_value'}})
        service = self.service(refused, responses_answer('ok'), (400, {'error': {'message': 'other', 'code': 'x'}}))
        provider = OpenAIProvider(lambda: 'k', base_url=service.url)
        bodies = self.bodies(provider, service, 'max')
        self.assertEqual(['reasoning' in body for body in bodies], [True, False])
        with self.assertRaises(ApiError):  # Any other refusal is reported as it is.
            self.ask(provider, effort=lambda: 'max')

    def test_levels_come_from_what_each_service_publishes(self):
        catalogue = {'models': [
            {'slug': 'gpt-6.3-astra', 'visibility': 'list', 'default_reasoning_level': 'low', 'input_modalities': ['text', 'image'],
             'supported_reasoning_levels': [{'effort': level} for level in ('low', 'medium', 'high', 'xhigh', 'max', 'ultra')]},
            {'slug': 'texto', 'visibility': 'list', 'supported_reasoning_levels': [], 'input_modalities': ['text']}]}
        service = self.service(catalogue, {'data': [{'id': 'gpt-6-luna'}, {'id': 'gpt-4o'}]}, CLAUDE_MODELS)
        first, second = OpenAIProvider(lambda: 'k', base_url=service.url).models()
        self.assertEqual(first.traits, {'efforts': ['low', 'medium', 'high', 'xhigh', 'max'], 'effort': 'medium', 'vision': True})
        self.assertEqual(second.traits, {'vision': False})
        self.assertEqual([bool(model.traits.get('efforts')) for model in OpenAIProvider(lambda: 'k', base_url=service.url).models()], [True, False])
        opus, haiku = AnthropicProvider('k', base_url=service.url).models()
        self.assertEqual((opus.traits['efforts'], opus.traits['effort'], opus.traits['vision']), (['low', 'medium', 'high', 'max'], 'medium', True))
        self.assertNotIn('efforts', haiku.traits)
        self.assertEqual(_openrouter_traits({'reasoning': {'supported_efforts': None, 'mandatory': True}})['efforts'][0], 'minimal')
        self.assertEqual(_openrouter_traits({'reasoning': {'supported_efforts': ['high', 'low'], 'default_effort': 'high'},
                                             'architecture': {'input_modalities': ['text', 'image']}}), {'efforts': ['low', 'high'], 'effort': 'high', 'vision': True})
        self.assertEqual((_openrouter_traits({'id': 'x'}), _gemini_traits({'id': 'gemini-4-neon'})['efforts'][-1]), ({'vision': False}, 'xhigh'))


class PictureTests(ServiceCase):
    """What the map looks like goes back to models that can see, in the format of each service."""

    def answers(self, provider, vision):
        self.conversation.toolbox.call = lambda *_: Outcome('{"titulo":"Rede"}', image=(b'figura', 'image/jpeg'))
        provider.vision = vision
        self.ask(provider)

    def test_picture_follows_the_text_of_the_tool(self):
        uri, call = 'data:image/jpeg;base64,' + base64.b64encode(b'figura').decode(), ('c1', 'ver_mapa', {})
        for vision in (True, False):
            with self.subTest(vision=vision):
                service = self.service(CLAUDE_MODELS, claude_answer(tools=[call]), claude_answer('ok'))
                self.answers(AnthropicProvider('k', base_url=service.url), vision)
                content = service.requests[-1]['body']['messages'][-1]['content'][0]['content']
                self.assertEqual(content[1]['source'] if vision else content,
                                 {'type': 'base64', 'media_type': 'image/jpeg', 'data': uri.split(',')[1]} if vision else '{"titulo":"Rede"}')
                check_claude_history(service.requests)
                service = self.service(responses_answer(tools=[call]), responses_answer('ok'))
                self.answers(OpenAIProvider(lambda: 'k', base_url=service.url), vision)
                output = service.requests[-1]['body']['input'][-1]['output']
                self.assertEqual(output[1]['image_url'] if vision else output, uri if vision else '{"titulo":"Rede"}')
                service = self.service(chat_answer(tools=[call]), chat_answer('ok'))
                self.answers(ChatCompletionsProvider(service.url), vision)
                last = service.requests[-1]['body']['messages'][-1]
                self.assertEqual((last['role'], last['content'][1]['image_url']['url']) if vision else (last['role'], last['content']),
                                 ('user', uri) if vision else ('tool', '{"titulo":"Rede"}'))


    def test_service_without_pictures_still_answers(self):
        refused, call = (400, {'error': {'message': 'This model does not support image input', 'code': 'x'}}), ('c1', 'ver_mapa', {})
        for provider, answer in ((lambda url: AnthropicProvider('k', base_url=url), claude_answer), (lambda url: OpenAIProvider(lambda: 'k', base_url=url), responses_answer),
                                 (ChatCompletionsProvider, chat_answer)):
            with self.subTest(answer.__name__):
                listing = [CLAUDE_MODELS] if answer is claude_answer else []
                service = self.service(*listing, answer(tools=[call]), refused, answer('ok'))
                self.answers(provider(service.url), True)
                self.assertEqual([('image' in json.dumps(item['body']).replace('imagem', '')) for item in service.requests if item['method'] == 'POST'], [False, True, False])


class NetworkTests(ServiceCase):
    def test_credentials_do_not_follow_redirects(self):
        other = self.service({})
        service = self.service((302, {}, {'Location': other.url}))
        with self.assertRaises(ApiError):
            HttpClient().request('GET', service.url, {'Authorization': 'Bearer segredo'})
        self.assertEqual(other.requests, [])

    def test_public_services_need_https(self):
        for address in ('http://api.exemplo.com/v1', 'ftp://exemplo.com', 'exemplo'):
            with self.subTest(address), self.assertRaises(ApiError):
                HttpClient().request('GET', address)
        self.assertTrue(http_client._private('192.168.0.10') and http_client._private('servidor'))
        self.assertFalse(http_client._private('8.8.8.8') or http_client._private('exemplo.com'))

    def test_unreachable_local_model_gets_a_useful_message(self):
        service = self.service()
        service.close()
        with self.assertRaisesRegex(ApiError, 'confira se ele está ligado'):
            HttpClient().request('GET', service.url)


# Throwaway key used only to sign the identity tokens of these tests.
MODULUS = int(
    'b83c6e526a3a58a87babc2d995ff0a667eaf374011fe472c1032c27ff443db8f3e8b6e3419ca471aed0c6311bd6dbad17d17'
    '517e4590ef122680a996f640ab2fae94b7ac631d0932ea4b73b6d82329158f75ee87225c30bd51175fd303bf63c7a21fc556'
    'ec8eafed80549ca8b3abb2ba37d214a0e31c8fecf5d3aee1e131cd96518519a2354a088649b257c38da463a1f6b56b98d625'
    '7afd2583086e368d343c340e095da646ae33d541d9fb924f3881f822f1afb0b8ef252e96ada37622babe2a2bd2b45b9235af'
    'c9c9603d77b08500f516b16bc29ada425bb6de81371ff2e7ff8fe54f5a054d45190293044b5e9760f9262694b9f034dca8ec'
    'f76940bf586b', 16)
PRIVATE = int(
    '2cb017d06cccdf416ad2044ed3d7cb9585e8093e44bf0953725065a634c11aea1971279782a3f270610c4ea17871bbcd618a'
    'bced24819dc3a8cc2f969aff9fa64eb1eb0568fb1b869a9717a7c3b06fa037ae92df7b61a23ee1830a6ebc2b79cfec0ec9c6'
    'a6558bedcf6176a863006437501fe87a07ec9f2a8a8c4090b0976c76bea831a9435c6589c186e2639c282ec3a5e03157a449'
    '8795889a1ad42b6cb10317793d0030e387b9c2e01aa49ed3afb25d9b2c9aea3cf7e6d6c2db70ad7430239f1dab81c271af87'
    '59b327d2cd8b7a2050e530e225950813f9b4c7655d46730147ff5fff66bd9af3610e4756d439ceccbb9d4ccbadb9bf197959'
    '5d8930ab58d5', 16)


def encode(data):
    return base64.urlsafe_b64encode(data).rstrip(b'=').decode()


def identity(claims, algorithm='RS256'):
    text = '.'.join(encode(json.dumps(part).encode()) for part in ({'alg': algorithm, 'kid': 'k1'}, claims))
    digest = bytes.fromhex('3031300d060960864801650304020105000420') + hashlib.sha256(text.encode()).digest()
    block = b'\x00\x01' + b'\xff' * (256 - len(digest) - 3) + b'\x00' + digest
    return f'{text}.{encode(pow(int.from_bytes(block, "big"), PRIVATE, MODULUS).to_bytes(256, "big"))}'


class SignInTests(unittest.TestCase):
    KEYS = {'keys': [{'kty': 'RSA', 'kid': 'k1', 'n': encode(MODULUS.to_bytes(256, 'big')), 'e': 'AQAB'}]}

    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.folder, True)
        self.store, self.opened, self.changes = SecretStore(self.folder), [], {}
        self.account = sign_in.ChatGPTAccount(self.store)

    def service(self, *script):
        service = FakeService(script)
        self.addCleanup(service.close)
        for name in ('TOKEN_URL', 'KEYS_URL', 'REVOKE_URL', 'OPENROUTER_KEYS'):
            changed = patch.object(sign_in, name, f'{service.url}/{name}')
            changed.start()
            self.addCleanup(changed.stop)
        return service

    def browser(self, address):
        """Behaves like the user approving the request in the browser."""
        query = {key: values[0] for key, values in parse_qs(urlsplit(address).query).items()}
        self.opened.append(query)
        answer = {'code': 'codigo', 'state': query.get('state', ''), 'client_id': 'oaiapp_1', **self.changes}
        target = query.get('redirect_uri') or query['callback_url'].replace('localhost', '127.0.0.1')
        text = '&'.join(f'{key}={value}' for key, value in answer.items() if value is not None)
        threading.Thread(target=lambda: urllib.request.urlopen(f'{target}?{text}', timeout=5).read(), daemon=True).start()

    def tokens(self, **claims):
        def answer(_body):
            content = {'iss': 'https://auth.openai.com', 'aud': 'oaiapp_1', 'sub': 'pessoa', 'email': 'a@b.c',
                       'exp': time.time() + 600, 'nonce': self.opened[-1]['nonce'], **claims}
            return {'access_token': 'acesso-1', 'refresh_token': 'renova-1', 'id_token': identity(content),
                    'expires_in': 3600, 'scope': sign_in.SCOPES}
        return answer

    def test_first_sign_in_registers_and_later_ones_reuse_the_registration(self):
        service = self.service(self.tokens(), self.KEYS, self.tokens(), self.KEYS)
        self.assertTrue(self.account.sign_in(self.browser, Cancellation()))
        self.assertEqual((self.account.access_token(), self.account.email), ('acesso-1', 'a@b.c'))
        self.assertFalse(self.account.sign_in(self.browser, Cancellation()))
        first, second = self.opened
        self.assertEqual((first['client_id'], first['agent_name_hint'], first['code_challenge_method']),
                         ('dynamic_agent_client', 'Explorador BDGD', 'S256'))
        self.assertTrue(first['redirect_uri'].startswith('http://127.0.0.1:') and first['ext_agent_host_id'].startswith('urn:uuid:'))
        self.assertEqual((second['client_id'], second['ext_agent_host_id']), ('oaiapp_1', first['ext_agent_host_id']))
        self.assertNotIn('agent_name_hint', second)
        self.assertIn('id_token_hint', second)
        form = service.requests[0]['body']
        self.assertEqual(encode(hashlib.sha256(form['code_verifier'].encode()).digest()), first['code_challenge'])
        self.assertEqual((form['client_id'], form['redirect_uri']), ('oaiapp_1', first['redirect_uri']))

    def test_forged_or_foreign_identities_are_refused(self):
        for claims in ({'nonce': 'outro'}, {'aud': 'outro'}, {'iss': 'https://exemplo.com'}, {'exp': 1}, {'sub': ''}):
            self.service(self.tokens(**claims), self.KEYS)
            with self.subTest(claims), self.assertRaises(ApiError):
                self.account.sign_in(self.browser, Cancellation())
            self.assertFalse(self.account.signed_in)
        token = identity({'iss': 'i', 'aud': 'a', 'sub': 's', 'exp': 9e9, 'nonce': 'n'})
        keys = self.KEYS['keys']
        self.assertEqual(sign_in.validate_id_token(token, keys, 'i', 'a', 'n')['sub'], 's')
        head, payload, signature = token.split('.')
        other = encode(json.dumps({'iss': 'i', 'aud': 'a', 'sub': 'x', 'exp': 9e9, 'nonce': 'n'}).encode())
        unsigned = encode(json.dumps({'alg': 'none', 'kid': 'k1'}).encode())
        for forged in (f'{head}.{other}.{signature}', f'{unsigned}.{payload}.', f'{head}.{payload}.{signature[:-4]}AAAA', 'x', ''):
            with self.subTest(forged[:20]), self.assertRaises(ApiError):
                sign_in.validate_id_token(forged, keys, 'i', 'a', 'n')

    def test_state_denial_and_missing_permission(self):
        without = lambda body: {**self.tokens()(body), 'scope': 'openid profile'}
        for changes, script in (({'state': 'outro'}, ()), ({'error': 'access_denied', 'code': None}, ()),
                                ({'client_id': None}, ()), ({}, (without, self.KEYS))):
            self.changes = changes
            self.service(*script)
            with self.subTest(changes), self.assertRaises(ApiError):
                self.account.sign_in(self.browser, Cancellation())
            self.assertFalse(self.account.signed_in)

    def test_token_is_renewed_once_and_rotated(self):
        renewed = {'access_token': 'acesso-2', 'refresh_token': 'renova-2', 'expires_in': 3600, 'scope': sign_in.SCOPES}
        service = self.service(self.tokens(), self.KEYS, renewed, (400, {'error': 'invalid_grant'}))
        self.account.sign_in(self.browser, Cancellation())
        self.store.set('chatgpt', {**self.account.record, 'expires_at': time.time() + 10})
        self.assertEqual([self.account.access_token() for _ in range(2)], ['acesso-2', 'acesso-2'])
        self.assertEqual(service.requests[2]['body']['refresh_token'], 'renova-1')
        self.assertEqual(self.account.record['refresh_token'], 'renova-2')
        self.store.set('chatgpt', {**self.account.record, 'expires_at': 0})
        with self.assertRaisesRegex(ApiError, 'terminou'):
            self.account.access_token()
        self.assertEqual(set(self.account.record), {'client_id', 'subject', 'email'})

    def test_sign_out_revokes_and_forgets_tokens(self):
        service = self.service(self.tokens(), self.KEYS, {})
        self.account.sign_in(self.browser, Cancellation())
        self.assertTrue(self.account.sign_out())
        self.assertEqual(service.requests[-1]['body'], {'token': 'renova-1', 'token_type_hint': 'refresh_token', 'client_id': 'oaiapp_1'})
        self.assertFalse(self.account.signed_in or connected('chatgpt', self.store))

    def test_sign_in_can_be_cancelled(self):
        cancellation = Cancellation()
        threading.Timer(0.3, cancellation.cancel).start()
        with self.assertRaises(ApiError) as caught:
            self.account.sign_in(lambda _address: None, cancellation)
        self.assertEqual(caught.exception.kind, 'cancelled')

    def test_openrouter_returns_a_user_key(self):
        service = self.service({'key': 'sk-or-1'})
        self.assertEqual(sign_in.openrouter_sign_in(HttpClient(), self.browser, Cancellation()), 'sk-or-1')
        self.assertEqual(encode(hashlib.sha256(service.requests[0]['body']['code_verifier'].encode()).digest()),
                         self.opened[0]['code_challenge'])

    def test_every_service_can_be_created_from_saved_credentials(self):
        for key in PROVIDERS:
            self.assertFalse(connected(key, self.store))
            self.store.set(f'ia_{key}', {'key': 'x', 'address': 'http://localhost:1/v1'})
            self.assertIsNotNone(create(key, self.store, HttpClient()))
            self.assertEqual(connected(key, self.store), key != 'chatgpt')


if __name__ == '__main__':
    unittest.main()
