"""Client routes: ping, pairing, the signed-in profile and its devices, and capabilities."""
import json
import re

from flask import g, request

import listening_sync
from api import get_database, json_response, limiter
from base_url import served_base_url
from client_api import client
from client_api.auth import client_error
from client_api.contract import CONTRACT_STABLE, CONTRACT_VERSION, QR_FORMAT_VERSION
from database.device_tokens import DEFAULT_MAX_DEVICES, DeviceTokenError
from database.settings import server_id
from utils.app_version import APP_VERSION
from utils.time import parse_iso_utc

USERNAME_RE = re.compile(r'[a-z0-9._-]{5,32}')
PIN_RE = re.compile(r'[0-9]{6}')
QR_TOKEN_LENGTH = 43
DEFAULT_SERVER_NAME = 'MinusPod'
# Contract defaults for limits with no setting yet.
DEFAULT_SESSIONS_PER_PROFILE = 500_000
DEFAULT_EVENT_RETENTION_DAYS = 30
DEFAULT_LATEST_PER_REQUEST = 10
DEFAULT_REQUESTS_PER_DAY = 50
PAIRED_BY_SOURCE = {'web': 'web_ui', 'device': 'device'}


def _ms(iso: str | None) -> int | None:
    parsed = parse_iso_utc(iso)
    return None if parsed is None else int(parsed.timestamp() * 1000)


def _profile_json(profile: dict) -> dict:
    return {'id': profile['id'], 'username': profile['username'],
            'displayName': profile['display_name'], 'createdAt': _ms(profile['created_at'])}


def _device_json(device: dict, current_device_id: str | None = None, paired_by_name: str | None = None) -> dict:
    via_device = device['paired_via'] == 'device'
    return {
        'deviceId': device['device_id'],
        'type': 'device',
        'name': device['device_name'],
        'appId': device['app_id'],
        'appVersion': device.get('app_version'),
        'tokenPrefix': device['token_prefix'],
        'createdAt': _ms(device['created_at']),
        'lastSeenAt': _ms(device['last_seen_at']),
        'current': device['device_id'] == current_device_id,
        'pairedBy': {
            'source': PAIRED_BY_SOURCE[device['paired_via']],
            'deviceId': device['paired_by_device_id'] if via_device else None,
            'deviceName': paired_by_name if via_device else None,
        },
    }


def _current_device_json(db, device: dict) -> dict:
    """The requesting device, with the name of the device that paired it."""
    for row in db.list_devices(device['profile_id']):
        if row['device_id'] == device['device_id']:
            return _device_json(device, device['device_id'], row['paired_by_device_name'])
    return _device_json(device, device['device_id'])


def _server_json(db) -> dict:
    return {'serverId': server_id(db), 'name': db.get_setting('client_server_name') or DEFAULT_SERVER_NAME}


def _addresses(db) -> list[str]:
    """The configured address list, else the address this server is served at."""
    try:
        configured = json.loads(db.get_setting('client_addresses') or '[]')
    except ValueError:
        configured = []
    addresses = [a for a in configured if isinstance(a, str) and a] if isinstance(configured, list) else []
    return addresses or [served_base_url(db, allow_loopback=False)]


def _no_store(response):
    response.headers['Cache-Control'] = 'no-store'
    return response


@client.route('/ping', methods=['GET'])
def ping():
    db = get_database()
    return json_response({'serverId': server_id(db), 'contractVersion': CONTRACT_VERSION,
                          'pairingAvailable': db.pairing_available()})


def _claim_fields(body):
    """The validated claim body, or an error message."""
    if not isinstance(body, dict):
        return None, 'A JSON object is required'
    fields = {}
    for key, limit in (('deviceId', 64), ('deviceName', 64), ('appId', 128)):
        value = body.get(key)
        if not isinstance(value, str) or not 1 <= len(value) <= limit:
            return None, f'{key} must be a string of 1 to {limit} characters'
        fields[key] = value
    app_version = body.get('appVersion')
    if app_version is not None and (not isinstance(app_version, str) or len(app_version) > 32):
        return None, 'appVersion must be a string of at most 32 characters'
    fields['appVersion'] = app_version
    username, pin, qr_token = body.get('username'), body.get('pin'), body.get('qrToken')
    if qr_token is not None:
        if username is not None or pin is not None:
            return None, 'Send either username and pin, or qrToken'
        if not isinstance(qr_token, str) or len(qr_token) != QR_TOKEN_LENGTH:
            return None, f'qrToken must be {QR_TOKEN_LENGTH} characters'
        fields['qr_token'] = qr_token
        return fields, None
    if not isinstance(username, str) or not USERNAME_RE.fullmatch(username.strip().lower()):
        return None, 'username must be 5 to 32 characters: a-z, 0-9, dot, underscore or hyphen'
    if not isinstance(pin, str) or not PIN_RE.fullmatch(pin):
        return None, 'pin must be 6 digits'
    fields['username'], fields['pin'] = username.strip().lower(), pin
    return fields, None


CLAIM_FAILURES = {
    'pairing_failed': 'Pairing failed. Check the username and the PIN, or create a new code',
    'code_expired': 'The pairing code has expired. Create a new one',
    'code_void': 'The pairing code is no longer valid. Create a new one',
}


@client.route('/pair/claim', methods=['POST'])
@limiter.limit('10 per minute')
def pair_claim():
    fields, problem = _claim_fields(request.get_json(silent=True))
    if problem:
        return client_error(problem, 400)
    db = get_database()
    try:
        status, issued = db.pair_device(
            username=fields.get('username'), pin=fields.get('pin'), qr_token=fields.get('qr_token'),
            device_id=fields['deviceId'], device_name=fields['deviceName'], app_id=fields['appId'],
            app_version=fields.get('appVersion'))
    except DeviceTokenError as exc:
        if exc.code == 'device_limit':
            return client_error(str(exc), 409, 'limit_reached')
        return client_error('Pairing failed. Create a new code', 403, 'pairing_failed')
    if status != 'ok':
        return client_error(CLAIM_FAILURES[status], 403, status)
    profile = db.get_profile(issued['profile_id'])
    device = _current_device_json(db, issued)
    return _no_store(json_response({
        'deviceToken': issued['token'],
        'feedKey': issued['feed_key'],
        'profile': _profile_json(profile),
        'device': device,
        'server': _server_json(db),
        'addresses': _addresses(db),
    }, 201))


@client.route('/me', methods=['GET'])
def me():
    db = get_database()
    return json_response({
        'profile': _profile_json(g.client_profile),
        'device': _current_device_json(db, g.client_device),
        'server': _server_json(db),
        'addresses': _addresses(db),
    })


@client.route('/me/devices', methods=['GET'])
def list_my_devices():
    db = get_database()
    current = g.client_device['device_id']
    return json_response({'devices': [
        _device_json(d, current, d['paired_by_device_name']) for d in db.list_devices(g.client_profile['id'])]})


@client.route('/me/devices/<device_id>', methods=['DELETE'])
def remove_my_device(device_id):
    raw = request.args.get('withPaired', 'false').lower()
    if raw not in ('true', 'false'):
        return client_error('withPaired must be true or false', 400)
    db = get_database()
    result = db.revoke_device(g.client_profile['id'], device_id, with_paired=raw == 'true')
    if result is None:
        return client_error('Device not found', 404)
    return json_response({
        'removed': result['removed'],
        'pairedDevices': [_device_json(d, g.client_device['device_id']) for d in result['paired_devices']],
    })


@client.route('/me/pairing', methods=['POST'])
def start_pairing():
    db = get_database()
    profile = g.client_profile
    try:
        code = db.create_pairing_code(profile['id'], created_by_device_id=g.client_device['device_id'])
    except DeviceTokenError:
        return client_error('A valid device token is required', 401, 'invalid_token')
    addresses = _addresses(db)
    return _no_store(json_response({
        'username': profile['username'],
        'pin': code['pin'],
        'qrPayload': {'v': QR_FORMAT_VERSION, 'serverId': server_id(db), 'addresses': addresses,
                      'qrToken': code['qr_token']},
        'expiresAt': _ms(code['expires_at']),
    }, 201))


@client.route('/capabilities', methods=['GET'])
def capabilities():
    db = get_database()
    return json_response({
        'serverVersion': APP_VERSION,
        'contractVersion': CONTRACT_VERSION,
        'stable': CONTRACT_STABLE,
        'server': _server_json(db),
        # A feature is true only when the client path serves it today.
        'features': {
            'streaming': False, 'sessions': False, 'directFeeds': False, 'feedbackMode': 'review',
            'sponsorBlockVotes': False, 'poke': [], 'vapidPublicKey': None, 'gpodder': False,
            'deviceCanAddProcessedShow': False,
        },
        'limits': {
            'syncItemsPerRequest': listening_sync.MAX_ITEMS,
            'devicesPerProfile': db.get_setting_int('client_max_devices_per_profile', DEFAULT_MAX_DEVICES),
            'sessionsPerProfile': DEFAULT_SESSIONS_PER_PROFILE,
            'itemsPerProfile': listening_sync.MAX_ITEM_TOTAL_ROWS,
            'itemBytesPerProfile': listening_sync.MAX_ITEM_BYTES,
            'statisticsRowsPerProfile': listening_sync.MAX_STATISTICS_ROWS,
            'eventRetentionDays': DEFAULT_EVENT_RETENTION_DAYS,
            'latestPerRequest': DEFAULT_LATEST_PER_REQUEST,
            'requestsPerDay': DEFAULT_REQUESTS_PER_DAY,
        },
        'relayMarkers': [],
    })
