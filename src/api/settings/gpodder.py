"""gPodder sync settings: GET/PUT /settings/gpodder, POST /test, GET /devices, POST /sync."""
import json
import logging

from flask import request

import gpodder_client
import gpodder_sync
from api import api, error_response, get_database, json_response, limiter, log_request
from api.settings import sync_routes
from api.settings.sync_routes import Invalid
from database.settings import registry_default
from feed_build_support import feed_auth_enabled
from secrets_crypto import is_available as crypto_available
from sync_common import field_error
from utils.secret_writes import set_or_clear_secret

logger = logging.getLogger('podcast.api')

_PASSWORD_KEY = 'gpodder_password'
# camelName -> (db key, kind); integer bounds come from the registry constraints.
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
    'address': ('gpodder_address', 'address'),
    'settleSeconds': ('gpodder_settle_seconds', 'int'),
    'fullCheckHours': ('gpodder_full_check_hours', 'int'),
}
_NOT_CONFIGURED = 'Enter and save the server URL, username and password first.'
_CRYPTO_UNAVAILABLE = 'The password cannot be stored because secret encryption is unavailable.'
_PASSWORD_REQUIRED = 'Enter the password again when changing the server or username.'


def _current(db, kind: str, key: str):
    if kind == 'devices':
        return gpodder_sync.extra_devices(db)
    return sync_routes.current_value(db, kind, key)


def _default(kind: str, key: str):
    if kind == 'devices':
        return json.loads(registry_default(key))
    return registry_default(key) if kind == 'device' else sync_routes.default_value(kind, key)


def gpodder_payload(db) -> dict:
    out = {name: _current(db, kind, key) for name, (key, kind) in _FIELDS.items()}
    out['passwordConfigured'] = bool(db.get_setting(_PASSWORD_KEY))
    out['feedAuthEnabled'] = feed_auth_enabled(db)
    out['status'] = gpodder_sync.status(db)
    out['defaults'] = {name: _default(kind, key) for name, (key, kind) in _FIELDS.items()}
    return out


def _validate_field(db, data: dict, name: str, key: str, kind: str) -> str:
    """Storage text for one supplied field, or Invalid."""
    value = data[name]
    if kind in ('bool', 'int', 'address'):
        return sync_routes.validate_scalar(name, key, kind, value)
    try:
        if kind == 'url':
            return gpodder_sync.server_url_text(value)
        if kind == 'username':
            return gpodder_sync.username_text(value)
        if kind == 'device':
            return gpodder_sync.device_id_text(value)
        return gpodder_sync.target_devices_text(value, gpodder_sync.own_device(db, data.get('deviceId')))
    except ValueError as exc:
        raise Invalid(field_error(name, exc)) from None


def _validate(db, data: dict) -> tuple[list[tuple[str, str]], str | None]:
    """Return (writes as (db_key, text) pairs, password); raises Invalid."""
    writes = [(key, _validate_field(db, data, name, key, kind))
              for name, (key, kind) in _FIELDS.items() if name in data]
    password = data.get('password')
    if password is not None and not isinstance(password, str):
        raise Invalid('password must be a string or null')
    written = dict(writes)
    saved_server, saved_user = gpodder_sync.saved_account(db)
    new_server, new_user = written.get('gpodder_server_url'), written.get('gpodder_username')
    moved = bool((new_server and new_server != saved_server)
                 or (new_user and new_user != saved_user))
    if moved and not (password or '').strip():
        raise Invalid(_PASSWORD_REQUIRED)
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
    except Invalid as exc:
        return error_response(str(exc), 400)
    server_cleared = dict(writes).get('gpodder_server_url') == ''
    if not (writes or 'password' in data):
        return json_response(gpodder_payload(db))

    def bump(conn):
        db.clear_setting('gpodder_next_attempt_at')
        db.bump_gpodder_change(conn)

    saving_secret = 'password' in data or server_cleared
    failure = sync_routes.save_settings(
        db, writes, crypto_message=_CRYPTO_UNAVAILABLE, extra=bump,
        secret_blocked=bool((password or '').strip()) and not crypto_available(),
        write_secret=(lambda: set_or_clear_secret(db, _PASSWORD_KEY, password)) if saving_secret else None)
    return failure or json_response(gpodder_payload(db))


def _failure_detail(result) -> str:
    return sync_routes.failure_detail(
        result, auth='The server refused the username or password.',
        not_found='The server does not offer the gPodder device list. Check the server URL.')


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
    return sync_routes.test_result_body(result, 'Connected. The server accepted the credentials.',
                                        _failure_detail(result))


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
    return sync_routes.sync_now_response(gpodder_sync.reconcile(get_database()))
