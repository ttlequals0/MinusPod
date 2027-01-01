"""Admin routes for client profiles, their devices and pairing codes, and the client settings."""
import json
import logging

from flask import Response, request

from api import api, coded_error_response, error_response, get_database, json_response, limiter, log_request
from api.auth_state import current_auth
from client_api.addresses import normalize_addresses
from client_api.shapes import addresses, device_json, pairing_code_json, profile_json
from database.client_settings import (
    CLIENT_BOOL_SETTINGS, CLIENT_INT_SETTINGS, CLIENT_LIMITS, DEFAULT_SERVER_NAME,
    FEEDBACK_MODES, MAX_SERVER_NAME_LENGTH,
)
from database.profiles import MAX_DISPLAY_NAME_LENGTH, ProfileError
from database.settings import registry_current_value, registry_int
from secrets_crypto import CryptoUnavailableError, NoPassphraseError, encrypt
from utils.url import normalize_host

logger = logging.getLogger('podcast.api')

PROFILE_STATUS = {'invalid_username': 400, 'username_taken': 409, 'profile_limit': 409, 'last_profile': 409}
MAX_POKE_TOKEN_LENGTH = 512
MAX_POKE_HOST_LENGTH = 253


def _profile_error(exc: ProfileError):
    return coded_error_response(str(exc), PROFILE_STATUS.get(exc.code, 400), exc.code)


def _admin_profile(db, profile_id: int) -> dict | None:
    """Profile JSON with its device count, or None when it does not exist."""
    for profile in db.list_profiles():
        if profile['id'] == profile_id:
            return {**profile_json(profile), 'deviceCount': profile['device_count']}
    return None


def _display_name_problem(body: dict) -> str | None:
    name = body.get('displayName')
    if name is not None and (not isinstance(name, str) or len(name) > MAX_DISPLAY_NAME_LENGTH):
        return f'displayName must be a string of at most {MAX_DISPLAY_NAME_LENGTH} characters'
    return None


@api.route('/profiles', methods=['GET'])
@log_request
def list_profiles():
    return json_response({'profiles': [
        {**profile_json(p), 'deviceCount': p['device_count']} for p in get_database().list_profiles()]})


@api.route('/profiles', methods=['POST'])
@limiter.limit('30 per hour')
@log_request
def create_profile():
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return error_response('A JSON object is required', 400)
    problem = _display_name_problem(body)
    if problem:
        return error_response(problem, 400)
    db = get_database()
    try:
        profile = db.create_profile(body.get('username'), body.get('displayName') or '')
    except ProfileError as exc:
        return _profile_error(exc)
    logger.info("Profile %d created", profile['id'])
    return json_response(_admin_profile(db, profile['id']), 201)


@api.route('/profiles/<int:profileId>', methods=['PATCH'])
@limiter.limit('60 per hour')
@log_request
def update_profile(profileId):
    body = request.get_json(silent=True)
    if not isinstance(body, dict) or not ({'username', 'displayName'} & body.keys()):
        return error_response('username or displayName is required', 400)
    problem = _display_name_problem(body)
    if problem:
        return error_response(problem, 400)
    db = get_database()
    try:
        profile = db.update_profile(profileId, username=body.get('username'),
                                    display_name=body.get('displayName'))
    except ProfileError as exc:
        return _profile_error(exc)
    if profile is None:
        return error_response('Profile not found', 404)
    return json_response(_admin_profile(db, profileId))


@api.route('/profiles/<int:profileId>', methods=['DELETE'])
@limiter.limit('30 per hour')
@log_request
def delete_profile(profileId):
    try:
        deleted = get_database().delete_profile(profileId)
    except ProfileError as exc:
        return _profile_error(exc)
    if not deleted:
        return error_response('Profile not found', 404)
    logger.info("Profile %d deleted", profileId)
    return Response(status=204)


@api.route('/profiles/<int:profileId>/devices', methods=['GET'])
@log_request
def list_profile_devices(profileId):
    db = get_database()
    if db.get_profile(profileId) is None:
        return error_response('Profile not found', 404)
    return json_response({'devices': [
        device_json(d, None, d['paired_by_device_name']) for d in db.list_devices(profileId)]})


@api.route('/profiles/<int:profileId>/devices', methods=['DELETE'])
@limiter.limit('10 per hour')
@log_request
def remove_all_profile_devices(profileId):
    db = get_database()
    if db.get_profile(profileId) is None:
        return error_response('Profile not found', 404)
    removed = db.revoke_all_devices(profileId)
    logger.info("All %d devices of profile %d removed", removed, profileId)
    return json_response({'removed': removed})


@api.route('/profiles/<int:profileId>/devices/<deviceId>', methods=['DELETE'])
@limiter.limit('60 per hour')
@log_request
def remove_profile_device(profileId, deviceId):
    raw = request.args.get('withPaired', 'false').lower()
    if raw not in ('true', 'false'):
        return error_response('withPaired must be true or false', 400)
    result = get_database().revoke_device(profileId, deviceId, with_paired=raw == 'true')
    if result is None:
        return error_response('Device not found', 404)
    return json_response({
        'removed': result['removed'],
        'pairedDevices': [device_json(d) for d in result['paired_devices']],
    })


@api.route('/profiles/<int:profileId>/pairing', methods=['POST'])
@limiter.limit('30 per hour')
@log_request
def start_profile_pairing(profileId):
    """Create a pairing code for a profile. Session only: it mints a credential."""
    db = get_database()
    profile = db.get_profile(profileId)
    if profile is None:
        return error_response('Profile not found', 404)
    response = json_response(pairing_code_json(db, profile, db.create_pairing_code(profileId)), 201)
    response.headers['Cache-Control'] = 'no-store'
    return response


# ========== Client settings ==========

def _poke_entries(db) -> list[dict]:
    """The stored allowlist: {host} entries, each with an encrypted `token` when one was set."""
    try:
        stored = json.loads(db.get_setting('client_poke_allowed_hosts') or '[]')
    except ValueError:
        return []
    return [e for e in stored if isinstance(e, dict) and isinstance(e.get('host'), str)] if isinstance(stored, list) else []


def _settings_view(db) -> dict:
    return {
        'serverName': db.get_setting('client_server_name') or DEFAULT_SERVER_NAME,
        'addresses': addresses(db),
        'feedbackMode': registry_current_value(db, 'client_feedback_mode'),
        **{name: registry_current_value(db, key) == 'true' for name, (key, _d) in CLIENT_BOOL_SETTINGS.items()},
        **{name: registry_int(db, key) for name, (key, *_r) in CLIENT_INT_SETTINGS.items()},
        'pokeAllowedHosts': [{'host': e['host']} for e in _poke_entries(db)],
        'pokePendingRequests': [],
        'limits': {name: registry_int(db, key) for name, (key, *_r) in CLIENT_LIMITS.items()},
    }


def _whole_number(value, low: int, high: int) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and low <= value <= high


def _poke_hosts(db, value):
    """(entries to store, None) or (None, message). An entry without accessToken keeps its stored token."""
    if not isinstance(value, list):
        return None, 'pokeAllowedHosts must be an array'
    kept = {e['host']: e.get('token') for e in _poke_entries(db)}
    entries: list[dict] = []
    for item in value:
        host = normalize_host(item.get('host')) if isinstance(item, dict) and isinstance(item.get('host'), str) else ''
        if not host or len(host) > MAX_POKE_HOST_LENGTH or any(c in host for c in '/?# \t\r\n@'):
            return None, 'pokeAllowedHosts: each entry needs a host name or address without a scheme or path'
        if any(e['host'] == host for e in entries):
            continue
        entry = {'host': host}
        if 'accessToken' not in item:
            token = kept.get(host)
        elif item['accessToken'] is None:
            token = None
        elif isinstance(item['accessToken'], str) and 1 <= len(item['accessToken']) <= MAX_POKE_TOKEN_LENGTH:
            try:
                token = encrypt(db, item['accessToken'])
            except (CryptoUnavailableError, NoPassphraseError):
                return None, 'Set a master passphrase before storing an access token'
        else:
            return None, f'accessToken must be null or a string of 1 to {MAX_POKE_TOKEN_LENGTH} characters'
        if token:
            entry['token'] = token
        entries.append(entry)
    return entries, None


def _parse_settings(db, body: dict):
    """(updates, addresses_given, poke_given, None) or (None, None, None, message)."""
    updates: dict[str, str] = {}
    name = body.get('serverName')
    if 'serverName' in body:
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= MAX_SERVER_NAME_LENGTH:
            return None, None, None, f'serverName must be 1 to {MAX_SERVER_NAME_LENGTH} characters'
        updates['client_server_name'] = name.strip()
    if 'feedbackMode' in body:
        if body['feedbackMode'] not in FEEDBACK_MODES:
            return None, None, None, f'feedbackMode must be one of {", ".join(FEEDBACK_MODES)}'
        updates['client_feedback_mode'] = body['feedbackMode']
    for field, (key, _default) in CLIENT_BOOL_SETTINGS.items():
        if field in body:
            if not isinstance(body[field], bool):
                return None, None, None, f'{field} must be true or false'
            updates[key] = str(body[field]).lower()
    for field, (key, _default, low, high) in CLIENT_INT_SETTINGS.items():
        if field in body:
            if not _whole_number(body[field], low, high):
                return None, None, None, f'{field} must be a whole number from {low} to {high}'
            updates[key] = str(body[field])
    limits = body.get('limits', {})
    if not isinstance(limits, dict):
        return None, None, None, 'limits must be an object'
    for field, value in limits.items():
        if field not in CLIENT_LIMITS:
            continue
        key, _default, low, high = CLIENT_LIMITS[field]
        if not _whole_number(value, low, high):
            return None, None, None, f'limits.{field} must be a whole number from {low} to {high}'
        updates[key] = str(value)
    new_addresses = None
    if 'addresses' in body:
        new_addresses, problem = normalize_addresses(body['addresses'])
        if problem:
            return None, None, None, problem
        updates['client_addresses'] = json.dumps(new_addresses)
    new_poke = None
    if 'pokeAllowedHosts' in body:
        new_poke, problem = _poke_hosts(db, body['pokeAllowedHosts'])
        if problem:
            return None, None, None, problem
        updates['client_poke_allowed_hosts'] = json.dumps(new_poke)
    return updates, new_addresses, new_poke, None


@api.route('/settings/client', methods=['GET'])
@log_request
def get_client_settings():
    return json_response(_settings_view(get_database()))


@api.route('/settings/client', methods=['PUT'])
@limiter.limit('60 per hour')
@log_request
def put_client_settings():
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return error_response('A JSON object is required', 400)
    db = get_database()
    updates, new_addresses, new_poke, problem = _parse_settings(db, body)
    if problem:
        return error_response(problem, 400)
    if current_auth().token_id is not None:
        addresses_changed = new_addresses is not None and new_addresses != addresses(db)
        poke_changed = new_poke is not None and (
            [e['host'] for e in new_poke] != [e['host'] for e in _poke_entries(db)]
            or any('accessToken' in item for item in body['pokeAllowedHosts']))
        if addresses_changed or poke_changed:
            return error_response('Changing addresses or pokeAllowedHosts requires a signed-in session', 403)
    with db.settings_transaction():
        for key, value in updates.items():
            db.set_setting(key, value, is_default=False)
    return json_response(_settings_view(db))
