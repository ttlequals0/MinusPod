"""Audiobookshelf sync settings: GET/PUT /settings/audiobookshelf, POST /test, GET /libraries, POST /sync."""
import logging

from flask import request

import audiobookshelf_client
import audiobookshelf_sync
from api import api, error_response, get_database, json_response, limiter, log_request
from api.settings import sync_routes
from api.settings.sync_routes import Invalid
from database.settings import registry_bool, registry_current_value
from feed_build_support import feed_auth_enabled
from secrets_crypto import is_available as crypto_available
from sync_common import field_error
from utils.secret_writes import set_or_clear_secret
from utils.time import utc_now_iso

logger = logging.getLogger('podcast.api')

_KEY_KEY = 'abs_api_key'
# camelName -> (db key, kind); bounds and the id rule come from the registry.
_FIELDS = {
    'enabled': ('abs_enabled', 'bool'),
    'serverUrl': ('abs_server_url', 'url'),
    'libraryId': ('abs_library_id', 'id'),
    'folderId': ('abs_folder_id', 'id'),
    'syncSubscribed': ('abs_sync_subscribed', 'bool'),
    'syncYoutube': ('abs_sync_youtube', 'bool'),
    'syncLocal': ('abs_sync_local', 'bool'),
    'maxEpisodesToKeep': ('abs_max_episodes_to_keep', 'int'),
    'updateMaxEpisodes': ('abs_update_max_episodes', 'bool'),
    'enforceEpisodeLimit': ('abs_enforce_episode_limit', 'bool'),
    'removeOnDelete': ('abs_remove_on_delete', 'bool'),
    'address': ('abs_address', 'address'),
}
_NOT_CONFIGURED = 'Enter and save the server URL and API key first.'
_CRYPTO_UNAVAILABLE = 'The API key cannot be stored because secret encryption is unavailable.'
_KEY_REQUIRED = 'Enter the API key again when changing the server.'


def audiobookshelf_payload(db) -> dict:
    out = {name: sync_routes.current_value(db, kind, key) for name, (key, kind) in _FIELDS.items()}
    out['apiKeyConfigured'] = bool(db.get_secret(_KEY_KEY))
    out['feedAuthEnabled'] = feed_auth_enabled(db)
    out['status'] = audiobookshelf_sync.status(db)
    out['defaults'] = {name: sync_routes.default_value(kind, key) for name, (key, kind) in _FIELDS.items()}
    return out


def _validate_field(data: dict, name: str, key: str, kind: str) -> str:
    """Storage text for one supplied field, or Invalid."""
    if kind != 'url':
        return sync_routes.validate_scalar(name, key, kind, data[name])
    try:
        return audiobookshelf_sync.server_url_text(data[name])
    except ValueError as exc:
        raise Invalid(field_error(name, exc)) from None


def _validate(db, data: dict) -> tuple[list[tuple[str, str]], str | None]:
    """Return (writes as (db_key, text) pairs, api key); raises Invalid."""
    writes = [(key, _validate_field(data, name, key, kind))
              for name, (key, kind) in _FIELDS.items() if name in data]
    api_key = data.get('apiKey')
    if api_key is not None and not isinstance(api_key, str):
        raise Invalid('apiKey must be a string or null')
    new_server = dict(writes).get('abs_server_url')
    if new_server and new_server != audiobookshelf_sync.saved_server(db) and not (api_key or '').strip():
        raise Invalid(_KEY_REQUIRED)
    return writes, api_key


@api.route('/settings/audiobookshelf', methods=['GET'])
@log_request
def get_audiobookshelf_settings():
    return json_response(audiobookshelf_payload(get_database()))


@api.route('/settings/audiobookshelf', methods=['PUT'])
@log_request
def put_audiobookshelf_settings():
    db = get_database()
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return error_response('Request body must be a JSON object', 400)
    try:
        writes, api_key = _validate(db, data)
    except Invalid as exc:
        return error_response(str(exc), 400)
    server_cleared = dict(writes).get('abs_server_url') == ''
    if not (writes or 'apiKey' in data):
        return json_response(audiobookshelf_payload(db))
    newly_enabled = dict(writes).get('abs_enabled') == 'true' and not registry_bool(db, 'abs_enabled')

    def stamp_and_reset(conn):
        if newly_enabled:
            db.set_setting('abs_enabled_at', utc_now_iso(), is_default=False)
        for state_key in ('abs_next_attempt_at', 'abs_last_error', 'abs_attempts'):
            db.clear_setting(state_key)
        db.abs_reset_trim_delays(conn)

    saving_secret = 'apiKey' in data or server_cleared
    failure = sync_routes.save_settings(
        db, writes, crypto_message=_CRYPTO_UNAVAILABLE, extra=stamp_and_reset,
        secret_blocked=bool((api_key or '').strip()) and not crypto_available(),
        write_secret=(lambda: set_or_clear_secret(db, _KEY_KEY, api_key)) if saving_secret else None)
    return failure or json_response(audiobookshelf_payload(db))


def _failure_detail(result) -> str:
    return sync_routes.failure_detail(
        result, auth=result.detail, not_found='The server does not offer the Audiobookshelf API. Check the server URL.')


def _test_body(result) -> dict:
    count = result.data
    ok_detail = (f'Connected. The server accepted the API token and has {count} podcast '
                 f'librar{"y" if count == 1 else "ies"}.') if result.ok else ''
    return sync_routes.test_result_body(result, ok_detail, _failure_detail(result))


def _test_credentials(db, data) -> tuple[str, str] | str:
    """(server, api key) from the request body, falling back to the saved values; else a detail message."""
    data = data if isinstance(data, dict) else {}
    server = data.get('serverUrl') if 'serverUrl' in data else registry_current_value(db, 'abs_server_url')
    token = data.get('apiKey') if data.get('apiKey') else db.get_secret(_KEY_KEY)
    if not isinstance(server, str) or not isinstance(token, str) or not server.strip() or not token.strip():
        return _NOT_CONFIGURED
    try:
        server = audiobookshelf_sync.server_url_text(server)
    except ValueError as exc:
        return field_error('Server URL', exc)
    if not data.get('apiKey') and server != audiobookshelf_sync.saved_server(db):
        return _KEY_REQUIRED  # the saved key is never sent to a server it was not saved for
    return server, token.strip()


@api.route('/settings/audiobookshelf/test', methods=['POST'])
@log_request
@limiter.limit("10 per minute")
def test_audiobookshelf_connection():
    """Connection test with the supplied or saved server and API key; always HTTP 200."""
    creds = _test_credentials(get_database(), request.get_json(silent=True))
    if isinstance(creds, str):
        return json_response({'ok': False, 'reachable': False, 'detail': creds}, 200)
    return json_response(_test_body(audiobookshelf_client.check_connection(*creds)), 200)


@api.route('/settings/audiobookshelf/libraries', methods=['GET'])
@log_request
@limiter.limit("10 per minute")
def list_audiobookshelf_libraries():
    creds = audiobookshelf_sync.credentials(get_database())
    if not creds:
        return error_response(_NOT_CONFIGURED, 400)
    result = audiobookshelf_client.list_podcast_libraries(*creds)
    if not result.ok:
        return error_response(_failure_detail(result), 502)
    return json_response({'libraries': result.data})


@api.route('/settings/audiobookshelf/sync', methods=['POST'])
@log_request
@limiter.limit("10 per minute")
def sync_audiobookshelf_now():
    return sync_routes.sync_now_response(audiobookshelf_sync.reconcile(get_database()))
