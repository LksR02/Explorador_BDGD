"""Local MCP endpoint that lets the user's own AI tools query the active bases.

Off until the user turns it on.  It listens only on this computer, requires a
secret token, refuses requests that come from web pages (``Origin``) or use a
foreign host name (DNS rebinding), and offers the same read-only tools as the
chat panel.
"""
from __future__ import annotations

import hmac
import json
import os
import secrets
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .mcp_protocol import PARSE_ERROR, McpProtocol, failure
from .secret_store import SecretStore, app_folder

HOST, PATH, DEFAULT_PORT = '127.0.0.1', '/mcp', 47825
MAX_BODY = 1024 * 1024
STATE_FILE = 'mcp.json'
TOKEN_NAME = 'mcp_token'


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    # On Windows this option would let another program take over the same port.
    allow_reuse_address = os.name != 'nt'

    def server_bind(self):
        if hasattr(socket, 'SO_EXCLUSIVEADDRUSE'):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()

    def handle_error(self, request, client_address):
        pass  # A client that disconnects is not an error worth a traceback.


def _handler(protocol, token, port):
    names = {f'{host}:{port}' for host in ('127.0.0.1', 'localhost')}
    origins = {f'http://{name}' for name in names}

    class Handler(BaseHTTPRequestHandler):
        protocol_version = 'HTTP/1.1'
        server_version, sys_version = 'ExploradorBDGD', ''
        timeout = 120

        def log_message(self, *_):
            pass

        def _answer(self, status, payload=None, headers=()):
            body = b'' if payload is None else json.dumps(payload, ensure_ascii=False).encode('utf-8')
            self.send_response(status)
            if payload is not None:
                self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Cache-Control', 'no-store')
            for name, value in headers:
                self.send_header(name, value)
            if status >= 400:
                self.send_header('Connection', 'close')
                self.close_connection = True
            self.end_headers()
            self.wfile.write(body)

        def _allowed(self):
            if self.headers.get('Host', '') not in names:
                self._answer(403)
                return False
            origin = self.headers.get('Origin')
            if origin is not None and origin not in origins:
                self._answer(403)
                return False
            supplied = self.headers.get('Authorization', '')
            if not hmac.compare_digest(supplied.encode('utf-8', 'replace'), f'Bearer {token}'.encode()):
                self._answer(401, headers=[('WWW-Authenticate', 'Bearer')])
                return False
            if self.path.split('?', 1)[0] != PATH:
                self._answer(404)
                return False
            return True

        def do_POST(self):  # noqa: N802 - http.server API
            if not self._allowed():
                return
            try:
                size = int(self.headers.get('Content-Length', ''))
            except ValueError:
                self._answer(411)
                return
            if not 0 < size <= MAX_BODY:
                self._answer(413)
                return
            try:
                message = json.loads(self.rfile.read(size).decode('utf-8'))
            except ValueError:
                self._answer(400, failure(None, PARSE_ERROR, 'Parse error'))
                return
            self._answer(*protocol.handle(message, self.headers))

        def _not_allowed(self):
            if self._allowed():
                self._answer(405, headers=[('Allow', 'POST')])

        do_GET = do_DELETE = do_PUT = do_OPTIONS = _not_allowed  # noqa: N815 - http.server API

    return Handler


class McpServer:
    def __init__(self, toolbox, version='0', folder=None, secrets_store=None, on_call=None):
        self.toolbox, self.on_call = toolbox, on_call or (lambda name, arguments, outcome: None)
        self.folder = Path(folder) if folder else app_folder()
        self.store = secrets_store or SecretStore(self.folder / 'credenciais')
        self.protocol = McpProtocol(self._call, version)
        self._server = self._thread = None

    @property
    def running(self):
        return self._server is not None

    @property
    def port(self):
        return self._server.server_address[1] if self._server else None

    @property
    def url(self):
        return f'http://{HOST}:{self.port}{PATH}' if self._server else ''

    @property
    def token(self):
        token = self.store.get(TOKEN_NAME)
        if not token:
            token = secrets.token_urlsafe(32)
            self.store.set(TOKEN_NAME, token)
        return token

    def renew_token(self):
        """Invalidate every client configured with the current token."""
        port, was_running = self.port, self.running
        self.stop()
        self.store.delete(TOKEN_NAME)
        if was_running:
            self.start(port)

    def start(self, port=DEFAULT_PORT):
        """Listen on ``port``, or on a free one if another program uses it."""
        if self._server:
            return self.url
        for candidate in (port or DEFAULT_PORT, 0):
            try:
                server = _Server((HOST, candidate), BaseHTTPRequestHandler)
                break
            except OSError:
                if candidate == 0:
                    raise
        server.RequestHandlerClass = _handler(self.protocol, self.token, server.server_address[1])
        self._server = server
        self._thread = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': 0.25},
                                        name='bdgd-mcp', daemon=True)
        self._thread.start()
        self.folder.mkdir(parents=True, exist_ok=True)
        # The stdio bridge finds the running server here. No secret in this file.
        (self.folder / STATE_FILE).write_text(json.dumps({'url': self.url, 'pid': os.getpid()}), encoding='utf-8')
        return self.url

    def stop(self):
        if not self._server:
            return
        server, self._server = self._server, None
        server.shutdown()
        server.server_close()
        self._thread.join(5)
        try:
            state = json.loads((self.folder / STATE_FILE).read_text(encoding='utf-8'))
            if state.get('pid') == os.getpid():
                (self.folder / STATE_FILE).unlink()
        except (OSError, ValueError):
            pass

    def _call(self, name, arguments):
        try:
            outcome = self.toolbox.call(name, arguments, origin='mcp')
        except Exception:
            return 'A consulta foi interrompida ou falhou no QGIS. Tente novamente.', True
        self.on_call(name, arguments, outcome)
        return outcome.text, outcome.error, outcome.image
