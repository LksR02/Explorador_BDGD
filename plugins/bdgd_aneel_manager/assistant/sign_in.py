"""Browser sign-in for the services that offer it to desktop applications.

* ChatGPT: OpenAI's "Sign in with ChatGPT" flow for open-source, locally hosted
  apps.  Requests are paid by the user's own ChatGPT plan.
* OpenRouter: PKCE flow that issues an API key tied to the user's account.

The password is typed only on the service's own page.  Tokens stay in
``SecretStore`` and are never written to logs, settings or QGIS projects.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import html
import json
import secrets
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlencode, urlsplit

from .http_client import ApiError, HttpClient

APP_NAME = 'Explorador BDGD'
WAIT_SECONDS = 300


def pkce():
    verifier = secrets.token_urlsafe(64)
    return verifier, _base64url(hashlib.sha256(verifier.encode()).digest())


def _base64url(data):
    return base64.urlsafe_b64encode(data).rstrip(b'=').decode()


def _decode(text):
    return base64.urlsafe_b64decode(text + '=' * (-len(text) % 4))


class CallbackServer:
    """Waits on this computer for the browser to return from the sign-in page."""

    def __init__(self, path, preferred_port=0):
        self.path, self.parameters = path, None
        owner = self

        class Handler(BaseHTTPRequestHandler):
            timeout = 10

            def log_message(self, *_):
                pass  # The address carries the authorization code.

            def do_GET(self):  # noqa: N802 - http.server API
                parts = urlsplit(self.path)
                if parts.path != owner.path or owner.parameters is not None:
                    self.send_error(404)
                    return
                owner.parameters = {key: values[0] for key, values in parse_qs(parts.query).items()}
                failed = 'error' in owner.parameters or 'code' not in owner.parameters
                title = 'A conexão não foi concluída' if failed else 'Conta conectada'
                body = (f'<!doctype html><html lang="pt-BR"><meta charset="utf-8"><title>{html.escape(title)}</title>'
                        '<body style="font-family:Segoe UI,sans-serif;background:#f2f5f9;color:#0f2438;display:grid;'
                        f'place-items:center;height:95vh"><main style="text-align:center"><h1>{html.escape(title)}</h1>'
                        '<p>Pode fechar esta página e voltar ao QGIS.</p></main></body></html>').encode()
                self.send_response(200)
                self.send_header('Content-Type', 'text/html; charset=utf-8')
                self.send_header('Content-Length', str(len(body)))
                self.send_header('Referrer-Policy', 'no-referrer')
                self.end_headers()
                self.wfile.write(body)

        for port in (preferred_port, 0):
            try:
                self._server = HTTPServer(('127.0.0.1', port), Handler)
                break
            except OSError:
                if port == 0:
                    raise ApiError('network', 'Não foi possível abrir a porta local usada no login.') from None
        self._server.timeout = 0.3
        self.port = self._server.server_address[1]

    def wait(self, cancellation, seconds=WAIT_SECONDS):
        deadline = time.monotonic() + seconds
        try:
            while self.parameters is None:
                if cancellation():
                    raise ApiError('cancelled', 'Login cancelado.')
                if time.monotonic() > deadline:
                    raise ApiError('auth', 'O login não foi concluído a tempo. Tente novamente.')
                self._server.handle_request()
            return self.parameters
        finally:
            self._server.server_close()


# ----------------------------------------------------------------- ID token
def rs256_valid(message, signature, modulus, exponent):
    """RSASSA-PKCS1-v1_5 verification with SHA-256 (RFC 8017, section 8.2.2)."""
    size = (modulus.bit_length() + 7) // 8
    number = int.from_bytes(signature, 'big')
    if size < 256 or len(signature) != size or number >= modulus:
        return False
    digest_info = bytes.fromhex('3031300d060960864801650304020105000420') + hashlib.sha256(message).digest()
    expected = b'\x00\x01' + b'\xff' * (size - len(digest_info) - 3) + b'\x00' + digest_info
    return hmac.compare_digest(pow(number, exponent, modulus).to_bytes(size, 'big'), expected)


def validate_id_token(token, keys, issuer, audience, nonce, now=None):
    """Return the claims of a genuine, current token issued for this sign-in."""
    refused = ApiError('auth', 'A identidade recebida no login não pôde ser confirmada. Tente novamente.')
    try:
        header_part, payload_part, signature_part = token.split('.')
        header, claims = json.loads(_decode(header_part)), json.loads(_decode(payload_part))
        key = next(item for item in keys if item.get('kid') == header.get('kid') and item.get('kty') == 'RSA')
        modulus, exponent = (int.from_bytes(_decode(key[name]), 'big') for name in ('n', 'e'))
        genuine = header.get('alg') == 'RS256' and rs256_valid(
            f'{header_part}.{payload_part}'.encode(), _decode(signature_part), modulus, exponent)
    except (ValueError, KeyError, StopIteration, TypeError):
        raise refused from None
    audiences = claims.get('aud')
    audiences = audiences if isinstance(audiences, list) else [audiences]
    current = time.time() if now is None else now
    if (not genuine or claims.get('iss') != issuer or audience not in audiences or not claims.get('sub')
            or float(claims.get('exp') or 0) < current - 60
            or not hmac.compare_digest(str(claims.get('nonce') or ''), nonce)):
        raise refused
    return claims


# ------------------------------------------------------------------ ChatGPT
ISSUER = 'https://auth.openai.com'
AUTHORIZE_URL = ISSUER + '/api/accounts/authorize'
TOKEN_URL = ISSUER + '/api/accounts/oauth/token'
REVOKE_URL = ISSUER + '/api/accounts/oauth/revoke'
KEYS_URL = ISSUER + '/.well-known/jwks.json'
RESOURCE = 'https://api.openai.com/v1'
PLAN_SCOPE = 'chatgpt.tokens.use.direct'
SCOPES = f'openid profile email offline_access resource.invoke {PLAN_SCOPE}'
REGISTRATION_CLIENT = 'dynamic_agent_client'
USAGE_URL = 'https://chatgpt.com/settings/usage'
ENDED = {'invalid_grant', 'invalid_refresh_token', 'token_expired', 'refresh_token_expired',
         'refresh_token_invalidated', 'refresh_token_reused'}


class ChatGPTAccount:
    """The ChatGPT account connected to this installation."""

    RECORD, HOST = 'chatgpt', 'chatgpt_host'

    def __init__(self, store, http=None):
        self.store, self.http = store, http or HttpClient()
        self._lock = threading.Lock()

    @property
    def record(self):
        return self.store.get(self.RECORD) or {}

    @property
    def signed_in(self):
        return bool(self.record.get('refresh_token'))

    @property
    def email(self):
        return self.record.get('email', '')

    def _host(self):
        host = self.store.get(self.HOST)
        if not host:
            host = f'urn:uuid:{uuid.uuid4()}'
            self.store.set(self.HOST, host)
        return host

    def sign_in(self, open_browser, cancellation, another=False):
        """Complete a sign-in; returns True on the first one (a notice is due)."""
        saved = {} if another else self.record
        client = saved.get('client_id')
        callback = CallbackServer('/auth/callback', 1455)
        redirect = f'http://127.0.0.1:{callback.port}/auth/callback'
        state, nonce = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        verifier, challenge = pkce()
        query = {'client_id': client or REGISTRATION_CLIENT, 'ext_agent_host_id': self._host(), 'response_type': 'code',
                 'redirect_uri': redirect, 'scope': SCOPES, 'resource': RESOURCE, 'state': state, 'nonce': nonce,
                 'code_challenge': challenge, 'code_challenge_method': 'S256'}
        if client:
            if saved.get('id_token'):
                query['id_token_hint'] = saved['id_token']
            if saved.get('email'):
                query['login_hint'] = saved['email']
        else:
            query['agent_name_hint'] = APP_NAME
        open_browser(f'{AUTHORIZE_URL}?{urlencode(query)}')
        answer = callback.wait(cancellation)
        if not hmac.compare_digest(answer.get('state', ''), state):
            raise ApiError('auth', 'A resposta do login não corresponde a este pedido. Tente novamente.')
        if answer.get('error'):
            raise ApiError('auth', 'O login foi recusado ou cancelado na página do ChatGPT.')
        issued = answer.get('client_id') or client
        if not answer.get('code') or not issued or issued == REGISTRATION_CLIENT or (client and issued != client):
            raise ApiError('auth', 'O cadastro do complemento na sua conta não foi concluído. Tente novamente.')
        tokens = self.http.request('POST', TOKEN_URL, form={
            'grant_type': 'authorization_code', 'client_id': issued, 'code': answer['code'], 'code_verifier': verifier,
            'redirect_uri': redirect, 'resource': RESOURCE}, cancellation=cancellation, retry=False)
        keys = self.http.request('GET', KEYS_URL, cancellation=cancellation).get('keys', [])
        claims = validate_id_token(tokens.get('id_token', ''), keys, ISSUER, issued, nonce)
        if client and saved.get('subject') and claims['sub'] != saved['subject']:
            raise ApiError('auth', 'A conta usada no navegador é outra. Use “Conectar outra conta”.')
        if PLAN_SCOPE not in str(tokens.get('scope', '')).split():
            raise ApiError('permission', 'Você entrou no ChatGPT, mas não autorizou o uso do seu plano. Conecte de novo e '
                           'autorize, ou use uma chave de API.')
        self._save(tokens, {'client_id': issued, 'subject': claims['sub'], 'email': claims.get('email', '')})
        return not client

    def _save(self, tokens, identity):
        self.store.set(self.RECORD, {
            **identity, 'access_token': tokens['access_token'], 'refresh_token': tokens['refresh_token'],
            'id_token': tokens.get('id_token') or identity.get('id_token', ''),
            'scopes': str(tokens.get('scope') or ' '.join(identity.get('scopes', []))).split(),
            'expires_at': time.time() + float(tokens.get('expires_in') or 3600)})

    def access_token(self):
        """A valid token, renewed when less than two minutes remain."""
        with self._lock:
            record = self.record
            if not record.get('refresh_token'):
                raise ApiError('auth', 'Conecte sua conta do ChatGPT para continuar.')
            if record['expires_at'] - time.time() > 120:
                return record['access_token']
            with self.store.exclusive(self.RECORD):
                record = self.record  # Another QGIS window may have renewed it.
                if record.get('expires_at', 0) - time.time() > 120:
                    return record['access_token']
                try:
                    tokens = self.http.request('POST', TOKEN_URL, form={
                        'grant_type': 'refresh_token', 'client_id': record['client_id'],
                        'refresh_token': record['refresh_token'], 'resource': RESOURCE}, retry=False)
                except ApiError as error:
                    if {error.code, error.detail} & ENDED or error.kind == 'auth':
                        self._forget_tokens(record)
                        raise ApiError('auth', 'Sua sessão do ChatGPT terminou. Conecte a conta novamente.') from None
                    raise
                self._save(tokens, record)
                return tokens['access_token']

    def _forget_tokens(self, record):
        """Keep only the registration, reused if the same account returns."""
        self.store.set(self.RECORD, {key: record[key] for key in ('client_id', 'subject', 'email') if key in record})

    def sign_out(self):
        """End the session; False when OpenAI could not confirm the revocation."""
        with self._lock:
            record = self.record
            confirmed = True
            if record.get('refresh_token'):
                try:
                    self.http.request('POST', REVOKE_URL, form={
                        'token': record['refresh_token'], 'token_type_hint': 'refresh_token',
                        'client_id': record['client_id']})
                except ApiError:
                    confirmed = False
            self._forget_tokens(record)
            return confirmed


# --------------------------------------------------------------- OpenRouter
OPENROUTER_AUTHORIZE = 'https://openrouter.ai/auth'
OPENROUTER_KEYS = 'https://openrouter.ai/api/v1/auth/keys'


def openrouter_sign_in(http, open_browser, cancellation):
    """Return the API key that OpenRouter creates for this plugin."""
    callback = CallbackServer('/callback')
    state = secrets.token_urlsafe(32)
    verifier, challenge = pkce()
    open_browser(OPENROUTER_AUTHORIZE + '?' + urlencode({
        'callback_url': f'http://localhost:{callback.port}/callback', 'code_challenge': challenge,
        'code_challenge_method': 'S256', 'key_label': APP_NAME, 'state': state}))
    answer = callback.wait(cancellation)
    if not hmac.compare_digest(answer.get('state', ''), state):
        raise ApiError('auth', 'A resposta do login não corresponde a este pedido. Tente novamente.')
    if not answer.get('code'):
        raise ApiError('auth', 'O login foi recusado ou cancelado na página do OpenRouter.')
    result = http.request('POST', OPENROUTER_KEYS, body={
        'code': answer['code'], 'code_verifier': verifier, 'code_challenge_method': 'S256'},
        cancellation=cancellation, retry=False)
    if not result.get('key'):
        raise ApiError('auth', 'O OpenRouter não devolveu uma chave de acesso. Tente novamente.')
    return result['key']
