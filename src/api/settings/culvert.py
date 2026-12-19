"""Culvert (feed relay) settings: GET /settings/culvert and its enable, disable, server and reset actions."""
import logging

from flask import request

from api import api, coded_error_response, get_database, json_response, limiter, log_request
from api.settings import common
from community_consent import same_server
from config import SETTING_CONSTRAINTS
from culvert_identity import (
    CryptoUnavailableError, IdentityState, ensure_identity, load_identity, reset_identity,
)
import culvert_status_store
from culvert_urls import culvert_active, forget_remote_address
from feed_build_support import feed_auth_enabled
from secrets_crypto import is_available as crypto_available
from utils.culvert_defaults import CULVERT_DEFAULT_SERVER_URL

logger = logging.getLogger('podcast.api')

ENABLED_KEY = 'culvert_enabled'
SERVER_URL_KEY = 'culvert_server_url'
_CRYPTO_MESSAGE = 'Secret encryption must be set up before Culvert can store its address.'
_IDENTITY_MESSAGES = {
    IdentityState.PARTIAL: 'The stored Culvert address is incomplete. Reset the address to create a new one.',
    IdentityState.UNREADABLE: 'The stored Culvert address cannot be read. Reset the address to create a new one.',
}


def culvert_status_block(db) -> dict:
    """The enabled flag and connection status shared by the settings route and GET /system/status."""
    exists = load_identity(db).state is not IdentityState.MISSING
    enabled = db.get_setting_bool(ENABLED_KEY, False)
    return {'enabled': enabled, 'status': culvert_status_store.status_view(db, enabled, exists)}


def culvert_payload(db) -> dict:
    """Culvert state for the UI; the route token, instance secret and slug key are never included."""
    state = load_identity(db).state
    enabled = db.get_setting_bool(ENABLED_KEY, False)
    return {
        'enabled': enabled,
        'serverUrl': db.get_setting(SERVER_URL_KEY) or CULVERT_DEFAULT_SERVER_URL,
        'defaultServerUrl': CULVERT_DEFAULT_SERVER_URL,
        'identityExists': state is not IdentityState.MISSING,
        'identityState': state.value,
        'cryptoReady': crypto_available(),
        'active': culvert_active(db),
        'feedAuthEnabled': feed_auth_enabled(db),
        'status': culvert_status_store.status_view(db, enabled, state is not IdentityState.MISSING),
    }


def _confirmed(data) -> bool:
    return isinstance(data, dict) and data.get('confirm') is True


def _crypto_error():
    return coded_error_response(_CRYPTO_MESSAGE, 409, 'crypto_unavailable')


def _identity_error(state: IdentityState):
    return coded_error_response(_IDENTITY_MESSAGES[state], 409, f'identity_{state.value}')


def _changed(db):
    """Drop the per-request memo and re-push sync targets that write remote addresses."""
    forget_remote_address()
    db.bump_gpodder_change()


@api.route('/settings/culvert', methods=['GET'])
@log_request
def get_culvert_settings():
    """Return the Culvert state: on or off, the relay server, and whether the address is usable."""
    return json_response(culvert_payload(get_database()))


@api.route('/settings/culvert/enable', methods=['POST'])
@limiter.limit('10 per hour')
@log_request
def enable_culvert():
    """Turn Culvert on: create the address when none exists and turn Authenticated feeds on."""
    db = get_database()
    try:
        result = ensure_identity(db)
    except CryptoUnavailableError:
        return _crypto_error()
    if result.state is not IdentityState.OK:
        return _identity_error(result.state)
    was_enabled = db.get_setting_bool(ENABLED_KEY, False)
    feed_auth_turned_on = False
    with common.post_commit_scope() as pending:
        with db.settings_transaction():
            feed_auth_turned_on = common.apply_feed_auth_enabled(db, True)
            if not was_enabled:
                db.set_setting(ENABLED_KEY, 'true', is_default=False)
                logger.info('Culvert enabled')
    common.run_post_commit(pending)
    _changed(db)
    return json_response({**culvert_payload(db), 'feedAuthTurnedOn': feed_auth_turned_on})


@api.route('/settings/culvert/disable', methods=['POST'])
@limiter.limit('10 per hour')
@log_request
def disable_culvert():
    """Turn Culvert off; the address is kept and works again, unchanged, when it is turned back on."""
    db = get_database()
    if db.get_setting_bool(ENABLED_KEY, False):
        db.set_setting(ENABLED_KEY, 'false', is_default=False)
        logger.info('Culvert disabled')
        _changed(db)
    return json_response(culvert_payload(db))


@api.route('/settings/culvert/server-url', methods=['PUT'])
@limiter.limit('10 per hour')
@log_request
def set_culvert_server_url():
    """Set the relay server. Body: {"serverUrl", "confirm"}. A different server creates a new address, so it needs confirm."""
    db = get_database()
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or 'serverUrl' not in data:
        return coded_error_response('serverUrl is required', 400, 'invalid_request')
    url, problem = SETTING_CONSTRAINTS[SERVER_URL_KEY].payload_issue('serverUrl', data['serverUrl'])
    if problem is not None:
        return coded_error_response(problem, 400, 'invalid_server_url')
    old = db.get_setting(SERVER_URL_KEY) or CULVERT_DEFAULT_SERVER_URL
    rotates = (not same_server(url, old)) and load_identity(db).state is not IdentityState.MISSING
    if rotates and not _confirmed(data):
        return coded_error_response(
            'A different relay server needs a new address, so every remote URL changes. Send confirm: true to continue.',
            409, 'reset_required')
    try:
        with db.settings_transaction():
            if rotates:
                reset_identity(db)
            db.set_setting(SERVER_URL_KEY, url, is_default=False)
    except CryptoUnavailableError:
        return _crypto_error()
    logger.info('Culvert relay server changed%s', ' and the address was reset' if rotates else '')
    _changed(db)
    return json_response(culvert_payload(db))


@api.route('/settings/culvert/reset-address', methods=['POST'])
@limiter.limit('5 per hour')
@log_request
def reset_culvert_address():
    """Create a new address; every remote URL changes. Body: {"confirm": true}."""
    db = get_database()
    if not _confirmed(request.get_json(silent=True)):
        return coded_error_response(
            'Resetting the address changes every remote URL. Send confirm: true to continue.',
            400, 'confirm_required')
    try:
        reset_identity(db)
    except CryptoUnavailableError:
        return _crypto_error()
    logger.info('Culvert address reset')
    _changed(db)
    return json_response(culvert_payload(db))


@api.route('/settings/culvert/rotate-secret', methods=['POST'])
@limiter.limit('5 per hour')
@log_request
def rotate_culvert_secret():
    """Ask the background leader to replace the instance secret; the outcome is in status.rotation."""
    db = get_database()
    result = culvert_status_store.request_rotation(db)
    if result == 'not_connected':
        return coded_error_response('Culvert must be connected to rotate the secret.', 409, 'not_connected')
    if result == 'busy':
        return coded_error_response('A secret rotation is already in progress.', 409, 'rotation_busy')
    logger.info('Culvert secret rotation requested')
    return json_response({'accepted': True, **culvert_payload(db)}, 202)
