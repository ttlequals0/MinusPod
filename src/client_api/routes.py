"""Client routes: ping, pairing, the signed-in profile and its devices, and capabilities."""
import re

from flask import g, request

import listening_sync
from api import get_database, json_response, limiter
from client_api import client
from client_api.auth import client_error
from client_api.contract import CONTRACT_STABLE, CONTRACT_VERSION, valid_device_id
from client_api.shapes import addresses, current_device_json, device_json, pairing_code_json, profile_json, server_json
from database.client_settings import CLIENT_LIMITS, DEFAULT_FEEDBACK_MODE
from database.device_tokens import DeviceTokenError
from database.settings import registry_int, server_id
from utils.app_version import APP_VERSION

USERNAME_RE = re.compile(r'[a-z0-9._-]{5,32}')
PIN_RE = re.compile(r'[0-9]{6}')
QR_TOKEN_LENGTH = 43
# Limits the contract lists in the capabilities answer.
CAPABILITY_LIMITS = ('devicesPerProfile', 'sessionsPerProfile', 'itemsPerProfile', 'itemBytesPerProfile',
                     'statisticsRowsPerProfile', 'eventRetentionDays', 'latestPerRequest', 'requestsPerDay')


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
    if not valid_device_id(fields['deviceId']):
        return None, 'deviceId must be 1 to 64 letters, digits, periods, underscores or hyphens, starting with a letter or digit'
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
    device = current_device_json(db, issued)
    return _no_store(json_response({
        'deviceToken': issued['token'],
        'feedKey': issued['feed_key'],
        'profile': profile_json(profile),
        'device': device,
        'server': server_json(db),
        'addresses': addresses(db),
    }, 201))


@client.route('/me', methods=['GET'])
def me():
    db = get_database()
    return json_response({
        'profile': profile_json(g.client_profile),
        'device': current_device_json(db, g.client_device),
        'server': server_json(db),
        'addresses': addresses(db),
    })


@client.route('/me/devices', methods=['GET'])
def list_my_devices():
    db = get_database()
    current = g.client_device['device_id']
    return json_response({'devices': [
        device_json(d, current, d['paired_by_device_name']) for d in db.list_devices(g.client_profile['id'])]})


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
        'pairedDevices': [device_json(d, g.client_device['device_id']) for d in result['paired_devices']],
    })


@client.route('/me/pairing', methods=['POST'])
def start_pairing():
    db = get_database()
    profile = g.client_profile
    try:
        code = db.create_pairing_code(profile['id'], created_by_device_id=g.client_device['device_id'])
    except DeviceTokenError:
        return client_error('A valid device token is required', 401, 'invalid_token')
    return _no_store(json_response(pairing_code_json(db, profile, code), 201))


@client.route('/capabilities', methods=['GET'])
def capabilities():
    db = get_database()
    return json_response({
        'serverVersion': APP_VERSION,
        'contractVersion': CONTRACT_VERSION,
        'stable': CONTRACT_STABLE,
        'server': server_json(db),
        # A feature is true only when the client path serves it today.
        'features': {
            'streaming': False, 'sessions': False, 'directFeeds': False,
            'feedbackMode': db.get_setting('client_feedback_mode') or DEFAULT_FEEDBACK_MODE,
            'sponsorBlockVotes': False, 'poke': [], 'vapidPublicKey': None, 'gpodder': False,
            'deviceCanAddProcessedShow': False,
        },
        'limits': {
            'syncItemsPerRequest': listening_sync.MAX_ITEMS,
            **{name: registry_int(db, CLIENT_LIMITS[name][0]) for name in CAPABILITY_LIMITS},
        },
        'relayMarkers': [],
    })
