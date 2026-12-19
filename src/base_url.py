"""Effective public base URL: env BASE_URL, else the saved setting, else MINUSPOD_APP_BASE_URL, else the localhost default."""
import ipaddress
import logging
import os
from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps
from urllib.parse import urlsplit

from flask import has_request_context, request

import config
from utils.url import URL_CREDENTIALS, URL_INVALID, URL_NO_HOST, URL_QUERY, url_structure_problem

logger = logging.getLogger(__name__)

BASE_URL_SETTING = 'base_url'
DEFAULT_BASE_URL = 'http://localhost:8000'
SOURCE_ENV = 'env'
SOURCE_SAVED = 'saved'
SOURCE_APP = 'app'
SOURCE_DEFAULT = 'default'


def env_base_url() -> str | None:
    """The BASE_URL env value, or None when unset or blank."""
    value = os.environ.get('BASE_URL')
    return value if value and value.strip() else None


_warned_app_values: set[str] = set()  # warn once per bad value, not once per read


def app_base_url() -> str | None:
    """The MINUSPOD_APP_BASE_URL value when valid; None when unset, blank or invalid (warned)."""
    raw = os.environ.get('MINUSPOD_APP_BASE_URL')
    if not raw or not raw.strip():
        return None
    url, error = normalize_base_url(raw)
    if error and raw not in _warned_app_values:
        _warned_app_values.add(raw)
        logger.warning("Ignoring MINUSPOD_APP_BASE_URL: %s", error)
    return url


_scope: ContextVar[dict | None] = ContextVar('base_url_scope', default=None)


def open_scope():
    """Memoize the effective base URL for this context; None (nothing to close) when a scope is already open."""
    return _scope.set({}) if _scope.get() is None else None


def close_scope(token) -> None:
    if token is None:
        return
    try:
        _scope.reset(token)
    except ValueError:  # closed from a different context than it was opened in
        _scope.set(None)


def forget_scoped_base_url() -> None:
    """Drop the memoized address after a write so the same request reads the new one."""
    cell = _scope.get()
    if cell is not None:
        cell.clear()


def scoped(func):
    """Run the function inside a base_url_scope."""
    @wraps(func)
    def wrapper(*args, **kwargs):
        with base_url_scope():
            return func(*args, **kwargs)
    return wrapper


@contextmanager
def base_url_scope():
    """One settings read per feed build or request, with no state shared between threads."""
    token = open_scope()
    try:
        yield
    finally:
        close_scope(token)


def _read_base_url(db) -> tuple[str, str]:
    env = env_base_url()
    if env is not None:
        return env, SOURCE_ENV
    try:
        if db is None:
            from database import Database  # deferred: database imports modules that read the base URL
            db = Database()
        saved = db.get_setting(BASE_URL_SETTING)
    except Exception:
        logger.warning("Could not read the saved base URL; using the default", exc_info=True)
        saved = None
    if saved and saved.strip():
        return saved.strip(), SOURCE_SAVED
    app = app_base_url()
    if app is not None:
        return app, SOURCE_APP
    return DEFAULT_BASE_URL, SOURCE_DEFAULT


def effective_base_url(db=None) -> tuple[str, str]:
    """(url, source); read per call, or once per open scope, so a saved change reaches every worker unrestarted."""
    cell = _scope.get()
    if cell is None:
        return _read_base_url(db)
    if 'value' not in cell:
        cell['value'] = _read_base_url(db)
    return cell['value']


def get_base_url(db=None) -> str:
    return effective_base_url(db)[0]


def _unmapped_ip(text):
    """An ipaddress object with IPv4-mapped IPv6 reduced to IPv4, or None when text is not an IP."""
    try:
        ip = ipaddress.ip_address(text.split('%', 1)[0])
    except ValueError:
        return None
    return ip.ipv4_mapped or ip if ip.version == 6 else ip


def _socket_ip(environ):
    sock = environ.get('gunicorn.socket')
    try:
        name = sock.getsockname()
    except (AttributeError, OSError):
        return None
    return _unmapped_ip(name[0]) if isinstance(name, tuple) and name else None


def served_base_url(db=None, allow_loopback: bool = True) -> str:
    """The address for links in this response: the one the request used when the Mac app vouches for it, else the canonical one.

    allow_loopback=False keeps links a phone must use off a localhost request (the app's own window).
    """
    canonical = get_base_url(db)
    if not has_request_context() or effective_base_url(db)[1] != SOURCE_APP:
        return canonical
    app_url = urlsplit(app_base_url() or '')
    default_port = 443 if app_url.scheme == 'https' else 80
    try:
        asked = urlsplit('//' + request.host)
        asked_port = asked.port or default_port
        app_port = app_url.port or default_port
    except ValueError:
        return canonical
    host = asked.hostname
    if not host or asked_port != app_port:
        return canonical
    local_name = (os.environ.get('MINUSPOD_APP_LOCAL_NAME') or '').strip().lower()
    ip = _unmapped_ip(host)
    if ip is not None:
        vouched = ip == _socket_ip(request.environ) or (allow_loopback and host == '127.0.0.1')
    else:
        vouched = (allow_loopback and host == 'localhost') or (bool(local_name) and host == local_name)
    if not vouched:
        return canonical
    shown = f'[{host}]' if ':' in host else host
    return f'{app_url.scheme}://{shown}:{asked_port}{config.URL_PREFIX}'


def local_name_base_url() -> str | None:
    """The Mac's `.local` name at the app's port and scheme, or None when the app set no name or address."""
    name = (os.environ.get('MINUSPOD_APP_LOCAL_NAME') or '').strip().lower()
    app_url = urlsplit(app_base_url() or '')
    if not name or not app_url.scheme:
        return None
    port = f':{app_url.port}' if app_url.port else ''
    return f'{app_url.scheme}://{name}{port}{config.URL_PREFIX}'


def base_url_state(db=None) -> dict:
    """The {value, source} shape every API response uses for the address."""
    value, source = effective_base_url(db)
    return {'value': value, 'source': source}


def configured_base_url(db=None) -> str:
    """The env, saved or app address; empty when none is set, so the localhost default is never published."""
    value, source = effective_base_url(db)
    return '' if source == SOURCE_DEFAULT else value


def normalize_base_url(value) -> tuple[str | None, str | None]:
    """(clean url, None) or (None, error message) for a user-supplied base URL."""
    if not isinstance(value, str) or not value.strip():
        return None, 'baseUrl must be a non-empty string'
    url = value.strip()
    if any(ch.isspace() or ord(ch) < 32 for ch in url):
        return None, 'baseUrl must not contain whitespace or control characters'
    parts, problem = url_structure_problem(url)
    if problem == URL_INVALID:
        return None, 'baseUrl is not a valid URL'
    if parts.scheme.lower() not in ('http', 'https'):
        return None, 'baseUrl must start with http:// or https://'
    messages = {URL_NO_HOST: 'baseUrl must include a host', URL_CREDENTIALS: 'baseUrl must not contain credentials',
                URL_QUERY: 'baseUrl must not contain a query or fragment'}
    if problem in messages:
        return None, messages[problem]
    url = url.rstrip('/')
    prefix = config.URL_PREFIX
    if prefix and not parts.path.rstrip('/').endswith(prefix):
        return None, f'baseUrl must end with the configured path prefix {prefix}'
    return url, None
