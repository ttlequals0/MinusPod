"""Effective public base URL: env BASE_URL, else the saved setting, else MINUSPOD_APP_BASE_URL, else the localhost default."""
import logging
import os
from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps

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
