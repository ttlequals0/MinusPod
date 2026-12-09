"""gPodder sync settings: GET/PUT /settings/gpodder, POST /test, GET /devices, POST /sync."""
import json
import logging

from flask import request

import gpodder_client
import gpodder_sync
from api import api, error_response, get_database, json_response, limiter, log_request
from database.settings import (
    GPODDER_INT_BOUNDS, GPODDER_MAX_TARGET_DEVICES, SETTINGS_REGISTRY, registry_bool,
    registry_current_value, registry_default, registry_int,
)
from feed_build_support import feed_auth_enabled
from secrets_crypto import is_available as crypto_available
from utils.secret_writes import SecretWriteRejected, set_or_clear_secret

logger = logging.getLogger('podcast.api')

_PASSWORD_KEY = 'gpodder_password'
_USERNAME_MAX = 256
# camelName -> (db key, kind); integer bounds come from the registry's GPODDER_INT_BOUNDS.
_FIELDS = {
    'enabled': ('gpodder_enabled', 'bool'),
    'serverUrl': ('gpodder_server_url', 'url'),
    'username': ('gpodder_username', 'username'),
    'deviceId': ('gpodder_device_id', 'device'),
    'targetDevices': ('gpodder_target_devices', 'devices'),
    'syncSubscribed': ('gpodder_sync_subscribed', 'bool'),
    'syncYoutube': ('gpodder_sync_youtube', 'bool'),
    'syncLocal': ('gpodder_sync_local', 'bool'),
    'syncRecents': ('gpodder_sync_recents', 'bool'),
    'replaceOriginals': ('gpodder_replace_originals', 'bool'),
    'settleSeconds': ('gpodder_settle_seconds', 'int'),
    'fullCheckHours': ('gpodder_full_check_hours', 'int'),
}
_NOT_CONFIGURED = 'Enter and save the server URL, username and password first.'
_CRYPTO_UNAVAILABLE = 'The password cannot be stored because secret encryption is unavailable.'
_PASSWORD_REQUIRED = 'Enter the password again when changing the server or username.'
_DEVICE_ID_RULE = '1 to 64 letters, digits, underscores, dots or hyphens'
_REDIRECTED = 'The server redirected the request. Use the final URL, for example https instead of http.'


class _Invalid(ValueError):
    """A request field failed validation; the message is the 400 body."""


def _current(db, kind: str, key: str):
    if kind == 'bool':
        return registry_bool(db, key)
    if kind == 'int':
        return registry_int(db, key)
    if kind == 'devices':
        return gpodder_sync.extra_devices(db)
    return registry_current_value(db, key) or ''


def _default(kind: str, key: str):
    raw = registry_default(key)
    if kind == 'bool':
        return raw == 'true'
    if kind == 'int':
        return int(raw)
    if kind == 'devices':
        return json.loads(raw)
    return raw if kind == 'device' else ''


def gpodder_payload(db) -> dict:
    out = {name: _current(db, kind, key) for name, (key, kind) in _FIELDS.items()}
    out['passwordConfigured'] = bool(db.get_setting(_PASSWORD_KEY))
    out['feedAuthEnabled'] = feed_auth_enabled(db)
    out['status'] = gpodder_sync.status(db)
    out['defaults'] = {name: _default(kind, key) for name, (key, kind) in _FIELDS.items()}
    return out


def _validate_field(db, data: dict, name: str, key: str, kind: str) -> str:
    """Storage text for one supplied field, or _Invalid."""
    value = data[name]
    if kind == 'bool':
        if not isinstance(value, bool):
            raise _Invalid(f'{name} must be a boolean')
        return 'true' if value else 'false'
    if kind == 'int':
        lo, hi = GPODDER_INT_BOUNDS[key]
        if isinstance(value, bool) or not isinstance(value, int):
            raise _Invalid(f'{name} must be an integer')
        if not lo <= value <= hi:
            raise _Invalid(f'{name} must be between {lo} and {hi}')
        return str(value)
    if kind == 'url':
        if not isinstance(value, str):
            raise _Invalid('serverUrl must be a string')
        value = value.strip()
        reason = gpodder_client.valid_gpodder_server_url(value) if value else None
        if reason:
            raise _Invalid(f'serverUrl: {reason}')
        return gpodder_client.normalize_server_url(value) if value else ''
    if kind == 'username':
        if not isinstance(value, str) or ':' in value:
            raise _Invalid('username must be a string without a colon')
        if len(value.strip()) > _USERNAME_MAX:
            raise _Invalid(f'username can be at most {_USERNAME_MAX} characters')
        return value.strip()
    valid_id = SETTINGS_REGISTRY['gpodder_device_id'].validator
    if kind == 'device':
        if not isinstance(value, str) or not valid_id(value):
            raise _Invalid(f'deviceId must be {_DEVICE_ID_RULE}')
        return value
    if not isinstance(value, list) or not all(isinstance(d, str) and valid_id(d) for d in value):
        raise _Invalid(f'targetDevices must be a list of device ids, each {_DEVICE_ID_RULE}')
    own = data['deviceId'] if isinstance(data.get('deviceId'), str) else registry_current_value(db, 'gpodder_device_id')
    devices = [d for d in dict.fromkeys(value) if d != own]
    if len(devices) > GPODDER_MAX_TARGET_DEVICES:
        raise _Invalid(f'targetDevices can hold at most {GPODDER_MAX_TARGET_DEVICES} devices.')
    return json.dumps(devices)


def _validate(db, data: dict) -> tuple[list[tuple[str, str]], str | None]:
    """Return (writes as (db_key, text) pairs, password); raises _Invalid."""
    writes = [(key, _validate_field(db, data, name, key, kind))
              for name, (key, kind) in _FIELDS.items() if name in data]
    password = data.get('password')
    if password is not None and not isinstance(password, str):
        raise _Invalid('password must be a string or null')
    written = dict(writes)
    saved_server = registry_current_value(db, 'gpodder_server_url') or ''
    saved_server = gpodder_client.normalize_server_url(saved_server) if saved_server else ''
    new_server, new_user = written.get('gpodder_server_url'), written.get('gpodder_username')
    moved = bool((new_server and new_server != saved_server)
                 or (new_user and new_user != (registry_current_value(db, 'gpodder_username') or '')))
    if moved and not (password or '').strip():
        raise _Invalid(_PASSWORD_REQUIRED)
    return writes, password


@api.route('/settings/gpodder', methods=['GET'])
@log_request
def get_gpodder_settings():
    return json_response(gpodder_payload(get_database()))


@api.route('/settings/gpodder', methods=['PUT'])
@log_request
def put_gpodder_settings():
    db = get_database()
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return error_response('Request body must be a JSON object', 400)
    try:
        writes, password = _validate(db, data)
    except _Invalid as exc:
        return error_response(str(exc), 400)
    server_cleared = dict(writes).get('gpodder_server_url') == ''
    if (password or '').strip() and not crypto_available():
        return error_response(_CRYPTO_UNAVAILABLE, 409)
    if writes or 'password' in data:
        try:
            with db.settings_transaction() as conn:
                for db_key, value in writes:
                    db.set_setting(db_key, value, is_default=False)
                if 'password' in data or server_cleared:
                    set_or_clear_secret(db, _PASSWORD_KEY, password)
                db.clear_setting('gpodder_next_attempt_at')
                db.bump_gpodder_change(conn)
        except SecretWriteRejected:
            return error_response(_CRYPTO_UNAVAILABLE, 409)
    return json_response(gpodder_payload(db))


def _failure_detail(result) -> str:
    if result.kind == 'auth':
        return 'The server refused the username or password.'
    if result.kind == 'invalid_url':
        return 'The server URL is not valid.'
    if result.kind == 'redirect':
        return _REDIRECTED
    if result.kind == 'not_found':
        return 'The server does not offer the gPodder device list. Check the server URL.'
    if result.status is None:
        return 'Could not reach the server. Check the URL and that the server is running.'
    return f'The server returned HTTP {result.status}.'


@api.route('/settings/gpodder/test', methods=['POST'])
@log_request
@limiter.limit("10 per minute")
def test_gpodder_connection():
    """Connection test using the saved credentials; always HTTP 200."""
    creds = gpodder_sync.credentials(get_database())
    if not creds:
        return json_response({'ok': False, 'reachable': False, 'detail': _NOT_CONFIGURED}, 200)
    return json_response(_test_body(gpodder_client.list_devices(*creds)), 200)


def _test_body(result) -> dict:
    body = {'ok': result.ok, 'reachable': result.status is not None or result.kind == 'redirect'}
    if result.status is not None:
        body['status'] = result.status
    body['detail'] = 'Connected. The server accepted the credentials.' if result.ok else _failure_detail(result)
    return body


@api.route('/settings/gpodder/devices', methods=['GET'])
@log_request
@limiter.limit("10 per minute")
def list_gpodder_devices():
    creds = gpodder_sync.credentials(get_database())
    if not creds:
        return error_response(_NOT_CONFIGURED, 400)
    result = gpodder_client.list_devices(*creds)
    if not result.ok:
        return error_response(_failure_detail(result), 502)
    return json_response({'devices': result.data or []})


@api.route('/settings/gpodder/sync', methods=['POST'])
@log_request
@limiter.limit("10 per minute")
def sync_gpodder_now():
    outcome = gpodder_sync.reconcile(get_database())
    if outcome.get('detail') == 'already running':
        return error_response('A sync is already running.', 409)
    return json_response(outcome)
