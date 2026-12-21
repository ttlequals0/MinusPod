"""Skeleton shared by the sync integration settings routes (gPodder, Audiobookshelf)."""
from api import error_response, json_response
from config import SETTING_CONSTRAINTS
from database.settings import ID_MAX_CHARS, SETTINGS_REGISTRY, registry_bool, registry_current_value, registry_default, registry_int
from sync_common import ADDRESS_LOCAL, ADDRESS_REMOTE
from utils.secret_writes import SecretWriteRejected

ADDRESS_CHOICES = (ADDRESS_LOCAL, ADDRESS_REMOTE)
REDIRECTED = 'The server redirected the request. Use the final URL, for example https instead of http.'


class Invalid(ValueError):
    """A request field failed validation; the message is the 400 body."""


def current_value(db, kind: str, key: str):
    if kind == 'bool':
        return registry_bool(db, key)
    if kind == 'int':
        return registry_int(db, key)
    return registry_current_value(db, key) or ''


def default_value(kind: str, key: str):
    raw = registry_default(key)
    if kind == 'bool':
        return raw == 'true'
    if kind == 'address':
        return raw
    return int(raw) if kind == 'int' else ''


def validate_scalar(name: str, key: str, kind: str, value) -> str:
    """Storage text for a bool, int or id field, using the registry's bounds and validator."""
    if kind == 'bool':
        if not isinstance(value, bool):
            raise Invalid(f'{name} must be a boolean')
        return 'true' if value else 'false'
    if kind == 'address':
        if value not in ADDRESS_CHOICES:
            raise Invalid(f'{name} must be one of: {", ".join(ADDRESS_CHOICES)}')
        return value
    if kind == 'int':
        bounds = SETTING_CONSTRAINTS[key]
        if isinstance(value, bool) or not isinstance(value, int):
            raise Invalid(f'{name} must be an integer')
        if not bounds.min <= value <= bounds.max:
            raise Invalid(f'{name} must be between {bounds.min} and {bounds.max}')
        return str(value)
    if not isinstance(value, str) or not SETTINGS_REGISTRY[key].validator(value.strip()):
        raise Invalid(f'{name} must be a string of at most {ID_MAX_CHARS} characters without spaces')
    return value.strip()


def save_settings(db, writes, *, crypto_message: str, secret_blocked: bool, write_secret=None, extra=None):
    """Write validated settings, and the secret when write_secret is given, in one transaction.

    Returns a 409 response when the secret cannot be stored, else None. `extra(conn)` runs in the transaction.
    """
    if secret_blocked:
        return error_response(crypto_message, 409)
    try:
        with db.settings_transaction() as conn:
            for db_key, value in writes:
                db.set_setting(db_key, value, is_default=False)
            if write_secret is not None:
                write_secret()
            if extra is not None:
                extra(conn)
    except SecretWriteRejected:
        return error_response(crypto_message, 409)
    return None


def failure_detail(result, *, auth: str, not_found: str) -> str:
    if result.kind == 'auth':
        return auth
    if result.kind == 'invalid_url':
        return 'The server URL is not valid.'
    if result.kind == 'redirect':
        return REDIRECTED
    if result.kind == 'not_found':
        return not_found
    if result.status is None:
        return 'Could not reach the server. Check the URL and that the server is running.'
    return f'The server returned HTTP {result.status}.'


def test_result_body(result, ok_detail: str, failure: str) -> dict:
    body = {'ok': result.ok, 'reachable': result.status is not None or result.kind == 'redirect'}
    if result.status is not None:
        body['status'] = result.status
    body['detail'] = ok_detail if result.ok else failure
    return body


def sync_now_response(outcome: dict):
    """The sync route's response: 409 while a pass is already running."""
    if outcome.get('detail') == 'already running':
        return error_response('A sync is already running.', 409)
    return json_response(outcome)
