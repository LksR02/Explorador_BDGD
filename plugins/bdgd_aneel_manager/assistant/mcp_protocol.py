"""Model Context Protocol messages, independent of the transport.

Both generations of the protocol are answered: revision 2026-07-28, in which
every request is self-contained, and the earlier revisions that begin with an
``initialize`` handshake.  Clients in use today speak one or the other.
"""
from __future__ import annotations

import base64
import binascii

from .prompt import external_instructions
from .tool_definitions import external_definitions

MODERN = '2026-07-28'
LEGACY = ('2025-11-25', '2025-06-18', '2025-03-26', '2024-11-05')
PREFIX = 'io.modelcontextprotocol/'
SERVER_NAME = 'explorador-bdgd'
PARSE_ERROR, INVALID_REQUEST, METHOD_NOT_FOUND, INVALID_PARAMS = -32700, -32600, -32601, -32602
HEADER_MISMATCH, UNSUPPORTED_VERSION = -32020, -32022


def failure(identifier, code, message, data=None):
    error = {'code': code, 'message': message}
    if data is not None:
        error['data'] = data
    answer = {'jsonrpc': '2.0', 'error': error}
    if identifier is not None:
        answer['id'] = identifier
    return answer


def header_value(value):
    """Decode ``=?base64?…?=``, used for names that are not plain ASCII."""
    if value and value.startswith('=?base64?') and value.endswith('?='):
        try:
            return base64.b64decode(value[9:-2], validate=True).decode('utf-8')
        except (binascii.Error, UnicodeDecodeError):
            return None
    return value


class McpProtocol:
    def __init__(self, call_tool, version='0'):
        """``call_tool(name, arguments) -> (text, is_error, image)`` runs in the caller's thread."""
        self._call_tool, self.version = call_tool, version

    @property
    def server_info(self):
        return {'name': SERVER_NAME, 'title': 'Explorador BDGD', 'version': self.version}

    def tools(self):
        return [{
            'name': item.name, 'title': item.title, 'description': item.description, 'inputSchema': item.schema,
            'annotations': {'title': item.title, 'readOnlyHint': item.read_only, 'destructiveHint': item.destructive,
                            'openWorldHint': False},
        } for item in external_definitions()]

    def handle(self, message, headers=None):
        """Return ``(http_status, response)``; the response is None for notifications.

        ``headers`` is a case-insensitive mapping on HTTP and None on stdio.
        """
        if not isinstance(message, dict) or message.get('jsonrpc') != '2.0' or not isinstance(message.get('method'), str):
            return 400, failure(None, INVALID_REQUEST, 'Invalid JSON-RPC request')
        if 'id' not in message:
            return 202, None
        identifier, method = message['id'], message['method']
        if isinstance(identifier, bool) or not isinstance(identifier, (str, int)):
            return 400, failure(None, INVALID_REQUEST, 'Request id must be a string or an integer')
        params = message.get('params', {})
        if not isinstance(params, dict):
            return 400, failure(identifier, INVALID_PARAMS, 'params must be an object')
        meta = params.get('_meta')
        meta = meta if isinstance(meta, dict) else {}
        declared = meta.get(PREFIX + 'protocolVersion')
        header_version = headers.get('MCP-Protocol-Version') if headers is not None else None
        if declared is None and header_version != MODERN and method != 'server/discover':
            if header_version and header_version not in LEGACY:
                return 400, failure(identifier, UNSUPPORTED_VERSION, 'Unsupported protocol version',
                                    {'supported': [MODERN, *LEGACY], 'requested': header_version})
            return self._legacy(identifier, method, params)
        return self._modern(identifier, method, params, meta, declared, headers)

    # ---------------------------------------------------- revision 2026-07-28
    def _modern(self, identifier, method, params, meta, declared, headers):
        if not isinstance(declared, str) or not isinstance(meta.get(PREFIX + 'clientCapabilities'), dict):
            return 400, failure(identifier, INVALID_PARAMS,
                                f'_meta must include {PREFIX}protocolVersion and {PREFIX}clientCapabilities')
        if headers is not None:
            expected = {'MCP-Protocol-Version': declared, 'Mcp-Method': method}
            if method == 'tools/call':
                expected['Mcp-Name'] = params.get('name')
            for name, value in expected.items():
                if header_value(headers.get(name)) != value:
                    return 400, failure(identifier, HEADER_MISMATCH, f'Header mismatch: {name} is missing or differs from the body')
        if declared != MODERN:
            return 400, failure(identifier, UNSUPPORTED_VERSION, 'Unsupported protocol version',
                                {'supported': [MODERN, *LEGACY], 'requested': declared})
        fresh = {'ttlMs': 300_000, 'cacheScope': 'private'}
        if method == 'server/discover':
            result = {'supportedVersions': [MODERN, *LEGACY], 'capabilities': {'tools': {}},
                      'instructions': external_instructions(), **fresh}
        elif method == 'tools/list':
            result = {'tools': self.tools(), **fresh}
        elif method == 'tools/call':
            result = self._run(params)
            if result is None:
                return 200, failure(identifier, INVALID_PARAMS, 'Unknown tool or invalid arguments')
        else:
            return 404, failure(identifier, METHOD_NOT_FOUND, 'Method not found')
        return 200, {'jsonrpc': '2.0', 'id': identifier,
                     'result': {'resultType': 'complete', **result, '_meta': {PREFIX + 'serverInfo': self.server_info}}}

    # ---------------------------------------------------- earlier revisions
    def _legacy(self, identifier, method, params):
        if method == 'initialize':
            requested = params.get('protocolVersion')
            result = {'protocolVersion': requested if requested in LEGACY else LEGACY[0], 'capabilities': {'tools': {}},
                      'serverInfo': self.server_info, 'instructions': external_instructions()}
        elif method == 'ping':
            result = {}
        elif method == 'tools/list':
            result = {'tools': self.tools()}
        elif method == 'tools/call':
            result = self._run(params)
            if result is None:
                return 200, failure(identifier, INVALID_PARAMS, 'Unknown tool or invalid arguments')
        else:
            return 200, failure(identifier, METHOD_NOT_FOUND, 'Method not found')
        return 200, {'jsonrpc': '2.0', 'id': identifier, 'result': result}

    def _run(self, params):
        name, arguments = params.get('name'), params.get('arguments')
        arguments = {} if arguments is None else arguments
        if name not in {item.name for item in external_definitions()} or not isinstance(arguments, dict):
            return None
        text, error, image = self._call_tool(name, arguments)
        content = [{'type': 'text', 'text': text}]
        if image:
            content.append({'type': 'image', 'data': base64.b64encode(image[0]).decode('ascii'), 'mimeType': image[1]})
        return {'content': content, 'isError': bool(error)}
