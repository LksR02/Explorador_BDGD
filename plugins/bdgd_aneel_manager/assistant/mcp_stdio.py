"""MCP over standard input/output, for AI clients that start a local program.

Usage: ``python mcp_stdio.py``.  The program answers the protocol by itself and
forwards tool calls to the server running inside QGIS, so it can be registered
once and keeps working when QGIS is closed and reopened.  Standard library
only; it never imports QGIS.
"""
from __future__ import annotations

import argparse
import base64
import json
import sys
import threading
import urllib.error
import urllib.request
from pathlib import Path

if __package__ in (None, ''):  # Started by path, outside QGIS.
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from bdgd_aneel_manager.assistant.mcp_protocol import MODERN, PARSE_ERROR, PREFIX, McpProtocol, failure
    from bdgd_aneel_manager.assistant.mcp_server import STATE_FILE, TOKEN_NAME
    from bdgd_aneel_manager.assistant.secret_store import SecretStore, app_folder
else:
    from .mcp_protocol import MODERN, PARSE_ERROR, PREFIX, McpProtocol, failure
    from .mcp_server import STATE_FILE, TOKEN_NAME
    from .secret_store import SecretStore, app_folder

CLOSED = ('O QGIS não está aberto com o acesso de outras IAs ativado. Peça ao usuário para abrir o QGIS e, no Assistente '
          'BDGD, ativar a opção do menu “…” → Usar em outra IA (MCP).')


def forward(folder, name, arguments):
    """Run a tool in QGIS and return ``(text, is_error, image)``."""
    try:
        url = json.loads((folder / STATE_FILE).read_text(encoding='utf-8'))['url']
        token = SecretStore(folder / 'credenciais').get(TOKEN_NAME)
        if not token or not url.startswith('http://127.0.0.1:'):
            return CLOSED, True, ()
        body = {'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call', 'params': {
            'name': name, 'arguments': arguments,
            '_meta': {PREFIX + 'protocolVersion': MODERN, PREFIX + 'clientCapabilities': {}}}}
        request = urllib.request.Request(url, json.dumps(body).encode('utf-8'), {
            'Content-Type': 'application/json', 'Accept': 'application/json, text/event-stream',
            'Authorization': f'Bearer {token}', 'MCP-Protocol-Version': MODERN, 'Mcp-Method': 'tools/call',
            'Mcp-Name': name})
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # Never through a proxy.
        with opener.open(request, timeout=300) as response:
            result = json.loads(response.read().decode('utf-8'))['result']
        picture = next((item for item in result['content'] if item.get('type') == 'image'), None)
        image = (base64.b64decode(picture['data']), picture['mimeType']) if picture else ()
        return result['content'][0]['text'], bool(result.get('isError')), image
    except (OSError, ValueError, KeyError, IndexError, urllib.error.URLError):
        return CLOSED, True, ()


def serve(source, target, folder, version='0'):
    protocol = McpProtocol(lambda name, arguments: forward(folder, name, arguments), version)
    lock, workers = threading.Lock(), []

    def reply(payload):
        with lock:
            target.write(json.dumps(payload, ensure_ascii=False).encode('utf-8') + b'\n')
            target.flush()

    def answer(message):
        _status, payload = protocol.handle(message)
        if payload is not None:
            reply(payload)

    for line in source:
        if not line.strip():
            continue
        try:
            message = json.loads(line.decode('utf-8'))
        except ValueError:
            reply(failure(None, PARSE_ERROR, 'Parse error'))
            continue
        if isinstance(message, dict) and message.get('method') == 'tools/call':
            # A long query must not delay the other messages.
            worker = threading.Thread(target=answer, args=(message,))
            worker.start()
            workers = [item for item in workers if item.is_alive()] + [worker]
        else:
            answer(message)
    for worker in workers:
        worker.join()


def main():
    parser = argparse.ArgumentParser(description='Ponte MCP do Explorador BDGD')
    parser.add_argument('--pasta', type=Path, default=app_folder(), help='pasta de dados do complemento')
    parser.add_argument('--versao', default='0')
    options = parser.parse_args()
    serve(sys.stdin.buffer, sys.stdout.buffer, options.pasta, options.versao)


if __name__ == '__main__':
    main()
