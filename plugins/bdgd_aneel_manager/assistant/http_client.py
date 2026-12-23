"""HTTPS client for AI services: JSON requests, streamed answers, cancelling.

Standard library only, because the Python bundled with QGIS has none of the
official AI SDKs and a plugin cannot install them (they depend on compiled
packages).  Requests honour the proxy set in QGIS or in the system.
"""
from __future__ import annotations

import base64
import http.client
import json
import os
import socket
import ssl
import threading
import urllib.request
from contextlib import contextmanager
from urllib.parse import unquote, urlencode, urlsplit

USER_AGENT = 'ExploradorBDGD (complemento QGIS)'
CONNECT_TIMEOUT, IDLE_TIMEOUT = 20, 180
RETRY_DELAYS = (1.0, 3.0)
RETRYABLE = {500, 502, 503, 504, 520, 522, 524, 529}
LOOPBACK = {'localhost', '127.0.0.1', '::1'}


class ApiError(RuntimeError):
    """A failed request, already classified for the interface.

    ``kind``: auth, billing, limit, permission, model, rate, busy, network,
    invalid, context, refusal or cancelled.
    """

    def __init__(self, kind, message, status=None, code=None, detail='', retry_after=None):
        super().__init__(message)
        self.kind, self.status, self.code, self.detail, self.retry_after = kind, status, code, detail, retry_after


class Cancellation:
    """Shared stop signal: callable as a check, and able to interrupt I/O."""

    def __init__(self):
        self._event, self._lock, self._callbacks = threading.Event(), threading.Lock(), []

    def __call__(self):
        return self._event.is_set()

    def cancel(self):
        with self._lock:
            self._event.set()
            callbacks = list(self._callbacks)
        for callback in callbacks:
            try:
                callback()
            except Exception:
                pass  # The resource may already be closed.

    def wait(self, seconds):
        return self._event.wait(seconds)

    @contextmanager
    def interrupting(self, callback):
        with self._lock:
            self._callbacks.append(callback)
            already = self._event.is_set()
        if already:
            callback()
        try:
            yield
        finally:
            with self._lock:
                self._callbacks.remove(callback)


def _tls_context():
    context = ssl.create_default_context()
    if not context.cert_store_stats().get('x509_ca'):
        try:
            import certifi
            context.load_verify_locations(certifi.where())
        except (ImportError, OSError):
            pass
    return context


class HttpClient:
    def __init__(self, proxy=None):
        """``proxy``: ``http://user:password@host:port``, '' for none, None for the system's."""
        self._proxy, self._context = proxy, None

    def _proxy_for(self, scheme, host):
        if host in LOOPBACK:
            return None
        if self._proxy is not None:
            return urlsplit(self._proxy) if self._proxy else None
        try:
            if urllib.request.proxy_bypass(host):
                return None
        except OSError:
            pass
        address = urllib.request.getproxies().get(scheme)
        return urlsplit(address if '://' in address else 'http://' + address) if address else None

    def _connect(self, url):
        parts = urlsplit(url)
        host = parts.hostname
        if parts.scheme not in ('https', 'http') or not host:
            raise ApiError('invalid', 'Endereço do serviço inválido.')
        if parts.scheme == 'http' and host not in LOOPBACK and not _private(host):
            raise ApiError('invalid', 'Por segurança, serviços fora da rede local precisam usar https://.')
        proxy = self._proxy_for(parts.scheme, host)
        target = parts.path or '/'
        if parts.query:
            target += '?' + parts.query
        if parts.scheme == 'http':
            return http.client.HTTPConnection(host, parts.port or 80, timeout=CONNECT_TIMEOUT), target
        if self._context is None:
            self._context = _tls_context()
        if proxy is None or not proxy.hostname:
            return http.client.HTTPSConnection(host, parts.port or 443, timeout=CONNECT_TIMEOUT,
                                               context=self._context), target
        connection = http.client.HTTPSConnection(proxy.hostname, proxy.port or 8080, timeout=CONNECT_TIMEOUT,
                                                 context=self._context)
        headers = {}
        if proxy.username:
            secret = f'{unquote(proxy.username)}:{unquote(proxy.password or "")}'.encode()
            headers['Proxy-Authorization'] = 'Basic ' + base64.b64encode(secret).decode()
        connection.set_tunnel(host, parts.port or 443, headers)
        return connection, target

    @contextmanager
    def _open(self, method, url, headers, body, cancellation):
        """Yield a response with status 2xx; redirects are errors on purpose.

        Following a redirect would resend the user's credential to an address
        that nobody chose.
        """
        connection, target = self._connect(url)
        opened = []  # http.client forgets the socket once the answer begins.

        def interrupt():
            for sock in opened or filter(None, [connection.sock]):
                _abort(sock)

        with cancellation.interrupting(interrupt):
            try:
                connection.request(method, target, body, {'User-Agent': USER_AGENT, **headers})
                opened.append(connection.sock)
                connection.sock.settimeout(IDLE_TIMEOUT)
                response = connection.getresponse()
                if not 200 <= response.status < 300:
                    raise _http_error(response)
                yield response
            except ApiError:
                raise
            except ssl.SSLCertVerificationError:
                raise ApiError('network', 'O certificado de segurança do serviço não pôde ser verificado. Em redes '
                               'corporativas, confira o proxy nas opções do QGIS.') from None
            except (OSError, http.client.HTTPException, ValueError) as error:
                if cancellation():
                    raise ApiError('cancelled', 'Interrompido.') from None
                raise ApiError('network', _network_message(error)) from None
            finally:
                connection.close()

    def request(self, method, url, headers=None, body=None, form=None, cancellation=None, retry=True):
        """Send JSON or a form and return the decoded JSON answer."""
        cancellation, headers = cancellation or Cancellation(), dict(headers or {})
        data = None
        if form is not None:
            data, headers['Content-Type'] = urlencode(form).encode(), 'application/x-www-form-urlencoded'
        elif body is not None:
            data, headers['Content-Type'] = json.dumps(body).encode('utf-8'), 'application/json'
        headers.setdefault('Accept', 'application/json')
        for delay in (*(RETRY_DELAYS if retry else ()), None):
            try:
                with self._open(method, url, headers, data, cancellation) as response:
                    content = response.read()
                return json.loads(content.decode('utf-8')) if content.strip() else {}
            except ApiError as error:
                self._pause(error, delay, cancellation)
            except ValueError:
                raise ApiError('network', 'O serviço respondeu em um formato inesperado. Confira o endereço.') from None

    def stream(self, url, headers, body, cancellation):
        """Yield ``(event, data)`` from a server-sent events answer.

        Only failures before the first event are retried: later ones could
        repeat text the user has already seen.
        """
        data = json.dumps(body).encode('utf-8')
        headers = {'Content-Type': 'application/json', 'Accept': 'text/event-stream', **headers}
        for delay in (*RETRY_DELAYS, None):
            started = False
            try:
                with self._open('POST', url, headers, data, cancellation) as response:
                    for event in read_events(response):
                        started = True
                        yield event
                return
            except ApiError as error:
                if started:
                    raise
                self._pause(error, delay, cancellation)

    @staticmethod
    def _pause(error, delay, cancellation):
        """Wait before another attempt, or raise when retrying cannot help."""
        wait = error.retry_after if error.kind == 'rate' and error.retry_after is not None else delay
        retryable = error.kind in ('busy', 'network') or (error.kind == 'rate' and error.retry_after is not None
                                                          and error.retry_after <= 10)
        if delay is None or not retryable or cancellation.wait(wait):
            raise error


def _abort(sock):
    """Wake a thread that is blocked reading ``sock``."""
    try:
        sock.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass
    if os.name == 'nt':
        # Windows only wakes the reader when the handle itself is closed.
        # Detaching first keeps Python from closing a reused handle later.
        try:
            handle = sock.detach()
            if handle >= 0:
                socket.close(handle)
        except OSError:
            pass


def read_events(lines):
    """Parse a server-sent events stream into ``(event, data)`` pairs."""
    event, data = '', []
    for raw in lines:
        line = raw.decode('utf-8', 'replace').rstrip('\r\n')
        if not line:
            if data:
                yield event or 'message', '\n'.join(data)
            event, data = '', []
        elif line.startswith(':'):
            continue
        else:
            name, _, value = line.partition(':')
            value = value[1:] if value.startswith(' ') else value
            if name == 'event':
                event = value
            elif name == 'data':
                data.append(value)
    if data:
        yield event or 'message', '\n'.join(data)


def _private(host):
    """Local network addresses, where self-hosted models commonly use http."""
    import ipaddress
    try:
        return ipaddress.ip_address(host).is_private
    except ValueError:
        return '.' not in host or host.endswith(('.local', '.lan', '.internal'))


def _network_message(error):
    if isinstance(error, (socket.timeout, TimeoutError)):
        return 'O serviço de IA demorou demais para responder. Tente novamente.'
    if isinstance(error, socket.gaierror):
        return 'Não foi possível encontrar o serviço de IA. Verifique a internet ou o proxy do QGIS.'
    if isinstance(error, ConnectionRefusedError):
        return 'O serviço recusou a conexão. Se for um modelo local, confira se ele está ligado.'
    return 'A conexão com o serviço de IA falhou. Verifique a internet e tente novamente.'


def _http_error(response):
    status = response.status
    try:
        payload = json.loads(response.read(64 * 1024).decode('utf-8', 'replace'))
    except (ValueError, OSError):
        payload = {}
    retry_after = response.headers.get('Retry-After', '')
    return classify(status, payload, float(retry_after) if retry_after.replace('.', '', 1).isdigit() else None)


BILLING_CODES = {'insufficient_quota', 'credit_balance_exhausted', 'organization_spend_limit_exceeded',
                 'project_spend_limit_exceeded', 'api_key_spend_limit_exceeded', 'organization_usage_limit_exceeded',
                 'enforced_spend_limit_reached', 'billing_error', 'billing_hard_limit_reached'}


def classify(status, payload, retry_after=None):
    """Turn a provider's error body into an :class:`ApiError`."""
    error = payload.get('error') if isinstance(payload, dict) else None
    if isinstance(payload, list) and payload and isinstance(payload[0], dict):  # Gemini wraps errors in a list.
        error = payload[0].get('error')
    if isinstance(error, str):
        error = {'message': error}
    if not isinstance(error, dict):
        error = {'message': str(payload.get('detail', '')) if isinstance(payload, dict) else ''}
    details = error.get('details') if isinstance(error.get('details'), dict) else {}
    code = str(details.get('error_code') or error.get('code') or error.get('type') or '')
    detail = ' '.join(str(error.get('message') or '').split())[:300]
    lowered = detail.lower()
    names = {code, str(error.get('type') or '')}

    def make(kind, message):
        return ApiError(kind, message, status, code, detail, retry_after)

    if code == 'subscription_sharing_usage_limit_exceeded':
        return make('limit', 'Você atingiu o limite de uso do ChatGPT para este complemento ou para o seu plano.')
    if code == 'subscription_sharing_user_not_eligible':
        return make('permission', 'O uso do plano ChatGPT não está disponível para esta conta ou espaço de trabalho.')
    if names & BILLING_CODES or status == 402 or 'credit balance is too low' in lowered:
        return make('billing', 'A conta de IA está sem créditos ou atingiu o limite de gastos.')
    if status == 401 or 'invalid_api_key' in names or 'api key not valid' in lowered:
        return make('auth', 'O serviço de IA não aceitou a credencial. Conecte a conta novamente.')
    if status == 403:
        return make('permission', 'Esta conta não tem permissão para usar o serviço ou o modelo escolhido.')
    if status == 404 or 'model_not_found' in names:
        return make('model', 'O modelo escolhido não está disponível nesta conta. Escolha outro modelo.')
    if status == 429:
        return make('rate', 'Muitas perguntas em pouco tempo para esta conta. Aguarde um instante e tente novamente.')
    if status in RETRYABLE:
        return make('busy', 'O serviço de IA está sobrecarregado. Tente novamente em instantes.')
    if 'context_length_exceeded' in names or 'prompt is too long' in lowered or 'context length' in lowered:
        return make('context', 'A conversa ficou longa demais para o modelo. Comece uma nova conversa.')
    if status is not None and 300 <= status < 400:
        return make('invalid', 'O endereço do serviço redireciona para outro lugar. Informe o endereço final.')
    return make('invalid', 'O serviço de IA recusou o pedido.' + (f' Detalhe: {detail}' if detail else ''))
