"""Answer a relayed Culvert request by calling the Flask feed routes in process."""
import io
import ipaddress
import itertools
import logging
import re
import sys
import threading
import time
from urllib.parse import unquote

from werkzeug.exceptions import HTTPException
from werkzeug.wsgi import FileWrapper

import config
from culvert_slug import RECENTS_PATH, resolve_feed_slug
from utils.feed_listener import CULVERT_KEY, FEED_LISTENER_KEY
from utils.http import redact_exc, redact_feed_credentials

logger = logging.getLogger('podcast.culvert')
access_logger = logging.getLogger('gunicorn.access')

DEFAULT_CHUNK_BYTES = 262144
ALLOWED_METHODS = frozenset({'GET', 'HEAD'})
FORWARDED_REQUEST_HEADERS = frozenset({
    'range', 'if-range', 'if-none-match', 'if-modified-since', 'user-agent', 'accept', 'accept-encoding',
})
RESPONSE_HEADERS = frozenset({
    'content-type', 'content-length', 'content-range', 'accept-ranges', 'content-encoding', 'etag',
    'last-modified', 'cache-control', 'retry-after', 'location', 'content-disposition', 'referrer-policy',
})
SLUG_ARGUMENT = 'slug'
# The Recents feed has a fixed path; it and its cover are the only places the literal slug is accepted.
RECENTS_ENDPOINTS = frozenset({'serve_rss', 'serve_minuspod_cover'})
# Never a real host: no link is derived from a relay-supplied value.
_SERVER_NAME = 'culvert.invalid'
_MAX_HEADER_CHARS = 8192
_UNSAFE_LOG_CHARS = re.compile(r'[^\x20-\x7e]|"')


class RouteShapeError(RuntimeError):
    """A feed-listener endpoint has a URL shape the dispatcher cannot translate."""


def allowed_endpoints():
    """The feed-listener endpoints a relayed request may reach."""
    from main_app.routes import FEED_LISTENER_ENDPOINTS  # deferred: importing main_app builds the app
    return FEED_LISTENER_ENDPOINTS


def check_route_shapes(app, endpoints=None):
    """Raise RouteShapeError unless every feed-listener endpoint is slug-bearing."""
    endpoints = allowed_endpoints() if endpoints is None else endpoints
    seen = set()
    for rule in app.url_map.iter_rules():
        if rule.endpoint not in endpoints:
            continue
        seen.add(rule.endpoint)
        if SLUG_ARGUMENT not in rule.arguments:
            raise RouteShapeError(f'{rule.endpoint} ({rule.rule}) has no slug')
    missing = set(endpoints) - seen
    if missing:
        raise RouteShapeError(f'no route for feed-listener endpoints {sorted(missing)}')


def translate_path(app, db, slug_key, path):
    """The local feed path for a remote path, or None when the remote namespace does not serve it."""
    decoded = unquote(path)
    if not decoded.startswith('/') or any(ord(ch) < 32 or ch == '\x7f' for ch in decoded):
        return None
    try:
        rule, args = app.url_map.bind(_SERVER_NAME).match(decoded, method='GET', return_rule=True)
    except HTTPException:
        return None
    if rule.endpoint not in allowed_endpoints():
        return None
    if SLUG_ARGUMENT not in rule.arguments:
        return None
    remote = args[SLUG_ARGUMENT]
    if remote == RECENTS_PATH and rule.endpoint in RECENTS_ENDPOINTS:
        return decoded
    real = resolve_feed_slug(db, slug_key, remote)
    if real is None:
        return None
    built = rule.build({**args, SLUG_ARGUMENT: real}, append_unknown=False)
    return built[1] if built else None


def _listener_ip(value):
    """The IP literal as given, or None when it is not a plain IPv4 or IPv6 address."""
    if not isinstance(value, str) or '%' in value:
        return None
    try:
        ipaddress.ip_address(value)
    except ValueError:
        return None
    return value


def _forwarded_headers(headers):
    out = {}
    for name, value in (headers or {}).items():
        key = str(name).lower()
        if key in FORWARDED_REQUEST_HEADERS and isinstance(value, str) and len(value) <= _MAX_HEADER_CHARS:
            out[key] = value.replace('\r', ' ').replace('\n', ' ')
    return out


def _file_wrapper(chunk_bytes):
    return lambda file, buffer_size=8192: FileWrapper(file, chunk_bytes)


def _build_environ(method, path_info, query, headers, client_ip, chunk_bytes):
    environ = {
        'REQUEST_METHOD': method,
        'SCRIPT_NAME': '',
        'PATH_INFO': path_info.encode('utf-8').decode('latin-1'),
        'QUERY_STRING': (query or '').lstrip('?'),
        'SERVER_NAME': _SERVER_NAME,
        'SERVER_PORT': '443',
        'SERVER_PROTOCOL': 'HTTP/1.1',
        'REMOTE_ADDR': client_ip,
        'wsgi.version': (1, 0),
        'wsgi.url_scheme': 'https',
        'wsgi.input': io.BytesIO(b''),
        'wsgi.errors': sys.stderr,
        'wsgi.multithread': True,
        'wsgi.multiprocess': False,
        'wsgi.run_once': False,
        'wsgi.file_wrapper': _file_wrapper(chunk_bytes),
        FEED_LISTENER_KEY: True,
        CULVERT_KEY: True,
    }
    for name, value in headers.items():
        environ['HTTP_' + name.upper().replace('-', '_')] = value
    return environ


def _log_text(value, limit):
    return _UNSAFE_LOG_CHARS.sub('?', redact_feed_credentials(value or ''))[:limit]


class DispatchResponse:
    """Status, allowlisted headers and a chunk iterator; close() stops the stream and frees the app iterable."""

    def __init__(self, status, headers=None, source=(), iterable=None, *, method='GET', chunk_bytes=DEFAULT_CHUNK_BYTES,
                 log_ip='-', log_path='-', user_agent=''):
        self.status = status
        self.headers = headers or {}
        self.failed = False
        self._source = iter(source)
        self._iterable = iterable
        self._method = method
        self._chunk_bytes = chunk_bytes
        self._log = (log_ip, log_path, user_agent)
        self._lock = threading.Lock()
        self._closed = False
        self._sent = 0
        self.body = self._chunks()

    def __iter__(self):
        return self.body

    def _next_piece(self):
        with self._lock:
            if self._closed:
                return None
            return next(self._source, None)

    def _chunks(self):
        try:
            if self._method == 'HEAD':
                return
            while True:
                try:
                    piece = self._next_piece()
                except Exception as exc:
                    self.failed = True
                    logger.error('Culvert response stream failed: %s', redact_exc(exc, 200))
                    return
                if piece is None:
                    return
                if not piece:
                    continue
                if len(piece) <= self._chunk_bytes:
                    self._sent += len(piece)
                    yield piece
                    continue
                view = memoryview(piece)
                for start in range(0, len(view), self._chunk_bytes):
                    chunk = view[start:start + self._chunk_bytes]
                    self._sent += len(chunk)
                    yield chunk
        finally:
            self.close()

    def close(self):
        """Stop the stream and release the app's iterable; safe to call more than once."""
        # A body that can block in next() wakes it first, since next() holds the lock below.
        interrupt = getattr(self._iterable, 'interrupt', None)
        if interrupt is not None:
            try:
                interrupt()
            except Exception as exc:
                logger.warning('Culvert response interrupt failed: %s', redact_exc(exc, 200))
        with self._lock:
            if self._closed:
                return
            self._closed = True
            close = getattr(self._iterable, 'close', None)
            if close is not None:
                try:
                    close()
                except Exception as exc:
                    logger.warning('Culvert response close failed: %s', redact_exc(exc, 200))
        self._write_access_line()

    def _write_access_line(self):
        ip, path, user_agent = self._log
        stamp = time.strftime('[%d/%b/%Y:%H:%M:%S %z]')
        access_logger.info(
            '%s - - %s "%s %s HTTP/1.1" %s %s "-" "%s" culvert',
            ip, stamp, self._method, _log_text(path, 512), self.status,
            self._sent or '-', _log_text(user_agent, 200))


def dispatch(app, db, slug_key, method, path, query, headers, client_ip, chunk_bytes=DEFAULT_CHUNK_BYTES):
    """Call the Flask app in process for one relayed request; never raises."""
    chunk_bytes = max(1, int(chunk_bytes))
    forwarded = _forwarded_headers(headers)
    log = {'method': method if method in ALLOWED_METHODS else 'GET', 'chunk_bytes': chunk_bytes,
           'log_path': path or '-', 'user_agent': forwarded.get('user-agent', '')}
    ip = _listener_ip(client_ip)
    log['log_ip'] = ip or '-'
    if method not in ALLOWED_METHODS:
        return DispatchResponse(405, **{**log, 'method': str(method)[:16]})
    if ip is None:
        return DispatchResponse(400, **log)
    try:
        local = translate_path(app, db, slug_key, path) if isinstance(path, str) else None
    except Exception as exc:
        logger.error('Culvert path translation failed: %s', redact_exc(exc, 200))
        return DispatchResponse(500, **log)
    if local is None:
        return DispatchResponse(404, **log)
    path_info = config.URL_PREFIX + local
    log['log_path'] = path_info
    return _call_app(app, _build_environ(method, path_info, query, forwarded, ip, chunk_bytes), log)


def _call_app(app, environ, log):
    captured = {}

    def start_response(status, response_headers, exc_info=None):
        captured['status'] = int(status.split(' ', 1)[0])
        captured['headers'] = response_headers
        return _no_write

    iterable = None
    try:
        iterable = app.wsgi_app(environ, start_response)
        source = iter(iterable)
        if 'status' not in captured:  # a generator app calls start_response on its first item
            source = itertools.chain([next(source, b'')], source)
        if 'status' not in captured:
            raise RuntimeError('app returned without calling start_response')
    except Exception as exc:
        logger.error('Culvert dispatch failed: %s', redact_exc(exc, 200))
        close = getattr(iterable, 'close', None)
        if close is not None:
            try:
                close()
            except Exception:
                logger.debug('Culvert close after failure failed', exc_info=True)
        return DispatchResponse(500, **log)
    headers = {name.lower(): value for name, value in captured['headers'] if name.lower() in RESPONSE_HEADERS}
    return DispatchResponse(captured['status'], headers, source, iterable, **log)


def _no_write(_data):
    raise NotImplementedError('write() is not supported')
