"""Admin routes for client profiles, their devices and pairing codes, and the client settings."""
import json
import logging

from flask import Response, request

from api import api, coded_error_response, error_response, get_database, json_response, limiter, log_request
from api.auth_state import current_auth
from api.settings.common import int_range_writes
from client_api.addresses import normalize_addresses
from client_api.shapes import (
    addresses_state, device_json, no_store, pairing_code_json, profile_json, removal_json,
    with_paired_flag,
)
from database.client_settings import (
    CLIENT_BOOL_SETTINGS, CLIENT_INT_SETTINGS, CLIENT_LIMITS, DEFAULT_SERVER_NAME,
    FEEDBACK_MODES, MAX_SERVER_NAME_LENGTH, client_limit,
)
from database.profiles import MAX_DISPLAY_NAME_LENGTH, ProfileError
from database.settings import registry_current_value, registry_int
from secrets_crypto import CryptoUnavailableError, NoPassphraseError
from session_archive import archive_bytes
from utils.time import now_ms
from utils.url import normalize_host

logger = logging.getLogger('podcast.api')

PROFILE_STATUS = {'invalid_username': 400, 'username_taken': 409, 'profile_limit': 409, 'last_profile': 409}
MAX_POKE_TOKEN_LENGTH = 512
MAX_POKE_HOST_LENGTH = 253


def _profile_error(exc: ProfileError):
    return coded_error_response(str(exc), PROFILE_STATUS.get(exc.code, 400), exc.code)


def _admin_json(db, profile: dict, device_count: int, requests_today: int) -> dict:
    return {**profile_json(profile), 'deviceCount': device_count, 'requestsToday': requests_today,
            'sessionCount': db.listening_session_count(db.get_connection(), profile_id=profile['id']),
            'sessionArchiveBytes': archive_bytes(db.data_dir, profile['id'])}


def _admin_profile(db, profile_id: int) -> dict | None:
    """Profile JSON with its device count, or None when it does not exist."""
    profile = db.get_profile(profile_id)
    return None if profile is None else _admin_json(
        db, profile, db.active_device_count(profile_id), db.requests_used_today(profile_id))


def _require_profile(db, profile_id: int):
    """(profile, None), or (None, the 404 answer)."""
    profile = db.get_profile(profile_id)
    return (profile, None) if profile else (None, error_response('Profile not found', 404))


def _display_name_problem(body: dict) -> str | None:
    name = body.get('displayName')
    if name is not None and (not isinstance(name, str) or len(name) > MAX_DISPLAY_NAME_LENGTH):
        return f'displayName must be a string of at most {MAX_DISPLAY_NAME_LENGTH} characters'
    return None


@api.route('/profiles', methods=['GET'])
@log_request
def list_profiles():
    db = get_database()
    used = db.requests_used_today_by_profile()
    return json_response({'profiles': [
        _admin_json(db, p, p['device_count'], used.get(p['id'], 0)) for p in db.list_profiles()]})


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


@api.route('/profiles/<int:profileId>/requests/reset', methods=['POST'])
@limiter.limit('30 per hour')
@log_request
def reset_profile_requests(profileId):
    db = get_database()
    if not db.reset_profile_requests(profileId):
        return error_response('Profile not found', 404)
    logger.info("Requests of profile %d reset", profileId)
    return json_response(_admin_profile(db, profileId))


@api.route('/profiles/<int:profileId>/listening', methods=['DELETE'])
@limiter.limit('6 per minute')
@log_request
def clear_profile_listening(profileId):
    db = get_database()
    _, missing = _require_profile(db, profileId)
    if missing:
        return missing
    cleared = db.listening_clear(now_ms(), profile_id=profileId)
    logger.info("Listening data of profile %d cleared (%d entries)", profileId, cleared)
    return Response(status=204)


@api.route('/profiles/<int:profileId>/devices', methods=['GET'])
@log_request
def list_profile_devices(profileId):
    db = get_database()
    _, missing = _require_profile(db, profileId)
    if missing:
        return missing
    return json_response({'devices': [
        device_json(d, None, d['paired_by_device_name']) for d in db.list_devices(profileId)]})


@api.route('/profiles/<int:profileId>/devices', methods=['DELETE'])
@limiter.limit('10 per hour')
@log_request
def remove_all_profile_devices(profileId):
    db = get_database()
    _, missing = _require_profile(db, profileId)
    if missing:
        return missing
    removed = db.revoke_all_devices(profileId)
    logger.info("All %d devices of profile %d removed", removed, profileId)
    return json_response({'removed': removed})


@api.route('/profiles/<int:profileId>/devices/<deviceId>', methods=['DELETE'])
@limiter.limit('60 per hour')
@log_request
def remove_profile_device(profileId, deviceId):
    with_paired = with_paired_flag(request.args)
    if with_paired is None:
        return error_response('withPaired must be true or false', 400)
    result = get_database().revoke_device(profileId, deviceId, with_paired=with_paired)
    if result is None:
        return error_response('Device not found', 404)
    return json_response(removal_json(result))


@api.route('/profiles/<int:profileId>/pairing', methods=['POST'])
@limiter.limit('30 per hour')
@log_request
def start_profile_pairing(profileId):
    """Create a pairing code for a profile. Session only: it mints a credential."""
    db = get_database()
    profile, missing = _require_profile(db, profileId)
    if missing:
        return missing
    return no_store(json_response(pairing_code_json(db, profile, db.create_pairing_code(profileId)), 201))


# ========== Client settings ==========

POKE_TOKENS_KEY = 'client_poke_access_tokens'
UNREADABLE_POKE_TOKENS = 'Stored poke access tokens cannot be read; unlock secret encryption with the master passphrase first'


def _poke_entries(db) -> list[dict]:
    """The stored allowlist: one {host} entry per allowed host."""
    try:
        stored = json.loads(db.get_setting('client_poke_allowed_hosts') or '[]')
    except ValueError:
        return []
    return [{'host': e['host']} for e in stored if isinstance(e, dict) and isinstance(e.get('host'), str)] \
        if isinstance(stored, list) else []


class UnreadablePokeTokens(Exception):
    """Poke access tokens are stored but cannot be decrypted or parsed."""


def _poke_tokens(db) -> dict[str, str]:
    """Access tokens by host, decrypted; empty when unset. Raises UnreadablePokeTokens when stored but unreadable."""
    if not db.get_setting(POKE_TOKENS_KEY):
        return {}
    try:
        stored = json.loads(db.get_secret(POKE_TOKENS_KEY) or '')
    except ValueError:
        raise UnreadablePokeTokens from None
    if not isinstance(stored, dict):
        raise UnreadablePokeTokens
    return {h: t for h, t in stored.items() if isinstance(t, str) and t}


def _settings_view(db) -> dict:
    address_list, addresses_are_default = addresses_state(db)
    return {
        'serverName': db.get_setting('client_server_name') or DEFAULT_SERVER_NAME,
        'addresses': address_list,
        'addressesAreDefault': addresses_are_default,
        'feedbackMode': registry_current_value(db, 'client_feedback_mode'),
        **{name: registry_current_value(db, key) == 'true' for name, (key, _d) in CLIENT_BOOL_SETTINGS.items()},
        **{name: registry_int(db, key) for name, (key, *_r) in CLIENT_INT_SETTINGS.items()},
        'pokeAllowedHosts': _poke_entries(db),
        'pokePendingRequests': [],
        'limits': {name: client_limit(db, name) for name in CLIENT_LIMITS},
    }


_INT_FIELDS = [(field, key, low, high) for field, (key, _default, low, high) in CLIENT_INT_SETTINGS.items()]
_LIMIT_FIELDS = [(f'limits.{field}', key, low, high) for field, (key, _default, low, high) in CLIENT_LIMITS.items()]


def _poke_hosts(db, stored_poke, value):
    """(entries, tokens by host or None to leave the secret, None) or (None, None, message); a host without accessToken keeps its token."""
    if not isinstance(value, list):
        return None, None, 'pokeAllowedHosts must be an array'
    entries: list[dict] = []
    for item in value:
        host = normalize_host(item.get('host')) if isinstance(item, dict) and isinstance(item.get('host'), str) else ''
        if not host or len(host) > MAX_POKE_HOST_LENGTH or any(c in host for c in '/?# \t\r\n@'):
            return None, None, 'pokeAllowedHosts: each entry needs a host name or address without a scheme or path'
        if not any(e['host'] == host for e in entries):
            entries.append({'host': host})
    if entries == stored_poke and not any('accessToken' in item for item in value):
        return entries, None, None
    try:
        kept = _poke_tokens(db)
    except UnreadablePokeTokens:
        return None, None, UNREADABLE_POKE_TOKENS
    tokens: dict[str, str] = {}
    seen: set[str] = set()
    for item in value:
        host = normalize_host(item['host'])
        if host in seen:
            continue
        seen.add(host)
        token = item['accessToken'] if 'accessToken' in item else kept.get(host)
        if token is not None and not (isinstance(token, str) and 1 <= len(token) <= MAX_POKE_TOKEN_LENGTH):
            return None, None, f'accessToken must be null or a string of 1 to {MAX_POKE_TOKEN_LENGTH} characters'
        if token:
            tokens[host] = token
    return entries, tokens, None


def _parse_settings(db, body: dict, stored_poke: list[dict]):
    """(updates, addresses, poke entries, poke tokens, None) or (None, None, None, None, message)."""
    updates: dict[str, str] = {}
    name = body.get('serverName')
    if 'serverName' in body:
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= MAX_SERVER_NAME_LENGTH:
            return None, None, None, None, f'serverName must be 1 to {MAX_SERVER_NAME_LENGTH} characters'
        updates['client_server_name'] = name.strip()
    if 'feedbackMode' in body:
        if body['feedbackMode'] not in FEEDBACK_MODES:
            return None, None, None, None, f'feedbackMode must be one of {", ".join(FEEDBACK_MODES)}'
        updates['client_feedback_mode'] = body['feedbackMode']
    for field, (key, _default) in CLIENT_BOOL_SETTINGS.items():
        if field in body:
            if not isinstance(body[field], bool):
                return None, None, None, None, f'{field} must be true or false'
            updates[key] = str(body[field]).lower()
    writes, problem = int_range_writes(body, _INT_FIELDS, strict=True)
    if problem:
        return None, None, None, None, problem[0]
    updates.update((key, str(value)) for key, value in writes)
    limits = body.get('limits', {})
    if not isinstance(limits, dict):
        return None, None, None, None, 'limits must be an object'
    writes, problem = int_range_writes({f'limits.{name}': value for name, value in limits.items()}, _LIMIT_FIELDS, strict=True)
    if problem:
        return None, None, None, None, problem[0]
    updates.update((key, str(value)) for key, value in writes)
    new_addresses = None
    if 'addresses' in body:
        new_addresses, problem = normalize_addresses(body['addresses'])
        if problem:
            return None, None, None, None, problem
        updates['client_addresses'] = json.dumps(new_addresses)
    new_poke = new_tokens = None
    if 'pokeAllowedHosts' in body:
        new_poke, new_tokens, problem = _poke_hosts(db, stored_poke, body['pokeAllowedHosts'])
        if problem:
            return None, None, None, None, problem
        updates['client_poke_allowed_hosts'] = json.dumps(new_poke)
    return updates, new_addresses, new_poke, new_tokens, None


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
    stored_poke = _poke_entries(db)
    updates, new_addresses, new_poke, new_tokens, problem = _parse_settings(db, body, stored_poke)
    if problem:
        return error_response(problem, 400)
    current_addresses, addresses_are_default = addresses_state(db)
    stored = [] if addresses_are_default else current_addresses
    # Resending the fallback while none is stored keeps the default instead of storing it.
    if new_addresses is not None and not stored and new_addresses == current_addresses:
        updates['client_addresses'] = '[]'
        new_addresses = []
    if current_auth().token_id is not None:
        addresses_changed = new_addresses is not None and new_addresses != stored
        poke_changed = new_poke is not None and (
            new_poke != stored_poke or any('accessToken' in item for item in body['pokeAllowedHosts']))
        if addresses_changed or poke_changed:
            return error_response('Changing addresses or pokeAllowedHosts requires a signed-in session', 403)
    try:
        with db.settings_transaction():
            for key, value in updates.items():
                db.set_setting(key, value, is_default=False)
            if new_tokens is not None:
                if new_tokens:
                    db.set_secret(POKE_TOKENS_KEY, json.dumps(new_tokens))
                else:
                    db.clear_secret(POKE_TOKENS_KEY)
    except (CryptoUnavailableError, NoPassphraseError):
        return error_response('Set a master passphrase before storing an access token', 400)
    return json_response(_settings_view(db))
