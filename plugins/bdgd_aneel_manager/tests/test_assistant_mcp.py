import base64
import http.client
import io
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path

from bdgd_aneel_manager.assistant.local_base import LocalEngine, discover_bases
from bdgd_aneel_manager.assistant.mcp_protocol import LEGACY, MODERN, PREFIX, McpProtocol
from bdgd_aneel_manager.assistant.mcp_server import STATE_FILE, McpServer
from bdgd_aneel_manager.assistant.mcp_stdio import serve
from bdgd_aneel_manager.assistant.secret_store import SecretStore
from bdgd_aneel_manager.assistant.tools import Toolbox
from bdgd_aneel_manager.assistant.workspace import Workspace
from bdgd_aneel_manager.tests.bdgd_fixture import prepared_storage

META = {PREFIX + 'protocolVersion': MODERN, PREFIX + 'clientCapabilities': {}}
COUNT = {'name': 'consultar', 'arguments': {'sql': 'SELECT count(DISTINCT COD_ID) FROM UCBT', 'objetivo': 'Total de unidades'}}


class McpTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.folder, True)
        workspace = Workspace()
        workspace.activate(LocalEngine([base for base in discover_bases(prepared_storage()) if base.year == 2024]))
        self.addCleanup(workspace.close)
        self.calls = []
        self.server = McpServer(Toolbox(workspace), '1.0', self.folder, on_call=lambda name, *_: self.calls.append(name))
        self.server.start(port=0)
        self.addCleanup(self.server.stop)

    def post(self, body, method='POST', **headers):
        connection = http.client.HTTPConnection('127.0.0.1', self.server.port, timeout=10)
        self.addCleanup(connection.close)
        headers = {'Authorization': f'Bearer {self.server.token}', **{k.replace('_', '-'): v for k, v in headers.items()}}
        connection.request(method, '/mcp', json.dumps(body), {k: v for k, v in headers.items() if v is not None})
        response = connection.getresponse()
        content = response.read()
        return response.status, json.loads(content) if content else None

    def modern(self, method, params=None, **headers):
        params = {**(params or {}), '_meta': META}
        named = {'Mcp-Name': params['name']} if 'name' in params else {}
        return self.post({'jsonrpc': '2.0', 'id': 1, 'method': method, 'params': params},
                         **{'MCP-Protocol-Version': MODERN, 'Mcp-Method': method, **named, **headers})

    def test_current_revision_answers_without_a_handshake(self):
        status, answer = self.modern('server/discover')
        self.assertEqual((status, answer['result']['supportedVersions'][0]), (200, MODERN))
        status, answer = self.modern('tools/list')
        names = [tool['name'] for tool in answer['result']['tools']]
        self.assertEqual(names, ['listar_bases', 'listar_tabelas', 'descrever_tabela', 'consultar', 'desenhar_camada', 'compor_mapa', 'ver_mapa',
                                 'exportar_mapa'])
        self.assertEqual(answer['result']['resultType'], 'complete')
        status, answer = self.modern('tools/call', COUNT)
        self.assertEqual(json.loads(answer['result']['content'][0]['text'])['linhas'], [[240]])
        self.assertEqual(self.calls, ['consultar'])

    def test_current_revision_rejects_inconsistent_requests(self):
        cases = (
            (self.modern('tools/call', COUNT, **{'Mcp-Name': 'listar_bases'}), 400, -32020),
            (self.modern('tools/list', **{'Mcp-Method': None}), 400, -32020),
            (self.modern('inexistente'), 404, -32601),
            (self.post({'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'}, **{'MCP-Protocol-Version': MODERN}), 400, -32602),
            (self.post({'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'}, **{'MCP-Protocol-Version': '2099-01-01'}), 400, -32022),
        )
        for (status, answer), expected_status, code in cases:
            self.assertEqual((status, answer['error']['code']), (expected_status, code))

    def test_earlier_revisions_start_with_a_handshake(self):
        start = {'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {'protocolVersion': '2025-06-18', 'capabilities': {}}}
        self.assertEqual(self.post(start)[1]['result']['protocolVersion'], '2025-06-18')
        start['params']['protocolVersion'] = '1999-01-01'
        self.assertEqual(self.post(start)[1]['result']['protocolVersion'], LEGACY[0])
        self.assertEqual(self.post({'jsonrpc': '2.0', 'method': 'notifications/initialized'}), (202, None))
        status, answer = self.post({'jsonrpc': '2.0', 'id': 'a', 'method': 'tools/call', 'params': COUNT})
        self.assertEqual((status, answer['id'], answer['result']['isError']), (200, 'a', False))

    def test_only_authorized_local_programs_are_answered(self):
        request = {'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'}
        self.assertEqual(self.post(request)[0], 200)
        self.assertEqual(self.post(request, Authorization=None)[0], 401)
        self.assertEqual(self.post(request, Authorization='Bearer outro')[0], 401)
        self.assertEqual(self.post(request, Origin='https://exemplo.com')[0], 403)
        self.assertEqual(self.post(request, Origin='null')[0], 403)
        self.assertEqual(self.post(request, Host='exemplo.com')[0], 403)
        self.assertEqual(self.post(request, method='GET')[0], 405)
        self.assertEqual(self.post([request])[0], 400)

    def test_writing_and_chat_only_tools_are_not_available(self):
        attempt = {'name': 'consultar', 'arguments': {'sql': 'DROP TABLE UCBT', 'objetivo': 'x'}}
        self.assertTrue(self.modern('tools/call', attempt)[1]['result']['isError'])
        chart = {'name': 'criar_grafico', 'arguments': {}}
        self.assertEqual(self.modern('tools/call', chart)[1]['error']['code'], -32602)

    def test_new_token_disconnects_existing_clients(self):
        old = self.server.token
        self.server.renew_token()
        request = {'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'}
        self.assertEqual(self.post(request, Authorization=f'Bearer {old}')[0], 401)
        self.assertEqual(self.post(request)[0], 200)

    def test_state_file_has_no_secret_and_disappears(self):
        text = (self.folder / STATE_FILE).read_text(encoding='utf-8')
        self.assertNotIn(self.server.token, text)
        self.server.stop()
        self.assertFalse((self.folder / STATE_FILE).exists())

    def bridge(self, folder, *messages):
        source = io.BytesIO(b''.join(json.dumps(message).encode() + b'\n' for message in messages) + b'isto nao e json\n')
        target = io.BytesIO()
        serve(source, target, folder)
        return {item.get('id'): item for item in map(json.loads, target.getvalue().splitlines())}

    def test_bridge_forwards_calls_and_explains_when_qgis_is_closed(self):
        messages = ({'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {'protocolVersion': LEGACY[0]}},
                    {'jsonrpc': '2.0', 'method': 'notifications/initialized'},
                    {'jsonrpc': '2.0', 'id': 2, 'method': 'tools/list'},
                    {'jsonrpc': '2.0', 'id': 3, 'method': 'tools/call', 'params': COUNT})
        answers = self.bridge(self.folder, *messages)
        self.assertEqual(json.loads(answers[3]['result']['content'][0]['text'])['linhas'], [[240]])
        self.assertEqual((len(answers[2]['result']['tools']), answers[None]['error']['code']), (8, -32700))
        self.server.stop()
        closed = self.bridge(self.folder, *messages)
        self.assertEqual(len(closed[2]['result']['tools']), 8)
        self.assertTrue(closed[3]['result']['isError'])
        self.assertIn('abrir o QGIS', closed[3]['result']['content'][0]['text'])


    def test_picture_of_the_map_reaches_the_external_program(self):
        class Map:
            def describe(self):
                return {'titulo': 'Rede'}

            def snapshot(self):
                return b'figura', 'image/jpeg'

        self.server.toolbox.services = Map()
        view = {'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call', 'params': {'name': 'ver_mapa', 'arguments': {}}}
        for content in (self.modern('tools/call', view['params'])[1]['result']['content'], self.bridge(self.folder, view)[1]['result']['content']):
            self.assertEqual([item['type'] for item in content], ['text', 'image'])
            self.assertEqual((base64.b64decode(content[1]['data']), content[1]['mimeType']), (b'figura', 'image/jpeg'))


class SecretStoreTests(unittest.TestCase):
    def test_values_are_protected_and_recoverable(self):
        folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, folder, True)
        store = SecretStore(folder)
        self.assertEqual(store.get('chave', 'nada'), 'nada')
        store.set('chave', {'key': 'segredo-çã'})
        self.assertEqual(SecretStore(folder).get('chave'), {'key': 'segredo-çã'})
        if os.name == 'nt':
            self.assertNotIn(b'segredo', (folder / 'chave.bin').read_bytes())
        (folder / 'chave.bin').write_bytes(b'corrompido')
        self.assertIsNone(store.get('chave'))
        store.delete('chave')
        store.delete('chave')
        with self.assertRaises(ValueError):
            store.set('../fora', 1)


class ProtocolTests(unittest.TestCase):
    def test_malformed_messages(self):
        protocol = McpProtocol(lambda *_: ('', False, ()))
        for message in (None, [], {}, {'jsonrpc': '2.0', 'method': 1}, {'jsonrpc': '2.0', 'id': True, 'method': 'ping'}):
            with self.subTest(message=message):
                self.assertEqual(protocol.handle(message)[0], 400)


if __name__ == '__main__':
    unittest.main()
