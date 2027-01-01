"""JSON shapes shared by the client routes and the admin routes."""
import json

from base_url import served_base_url
from client_api.contract import QR_FORMAT_VERSION
from database.client_settings import DEFAULT_SERVER_NAME
from database.settings import server_id
from utils.time import parse_iso_utc

PAIRED_BY_SOURCE = {'web': 'web_ui', 'device': 'device'}


def ms(iso: str | None) -> int | None:
    parsed = parse_iso_utc(iso)
    return None if parsed is None else int(parsed.timestamp() * 1000)


def profile_json(profile: dict) -> dict:
    return {'id': profile['id'], 'username': profile['username'],
            'displayName': profile['display_name'], 'createdAt': ms(profile['created_at'])}


def device_json(device: dict, current_device_id: str | None = None, paired_by_name: str | None = None) -> dict:
    via_device = device['paired_via'] == 'device'
    return {
        'deviceId': device['device_id'],
        'type': 'device',
        'name': device['device_name'],
        'appId': device['app_id'],
        'appVersion': device.get('app_version'),
        'tokenPrefix': device['token_prefix'],
        'createdAt': ms(device['created_at']),
        'lastSeenAt': ms(device['last_seen_at']),
        'current': device['device_id'] == current_device_id,
        'pairedBy': {
            'source': PAIRED_BY_SOURCE[device['paired_via']],
            'deviceId': device['paired_by_device_id'] if via_device else None,
            'deviceName': paired_by_name if via_device else None,
        },
    }


def current_device_json(db, device: dict) -> dict:
    """The requesting device, with the name of the device that paired it."""
    for row in db.list_devices(device['profile_id']):
        if row['device_id'] == device['device_id']:
            return device_json(device, device['device_id'], row['paired_by_device_name'])
    return device_json(device, device['device_id'])


def server_json(db) -> dict:
    return {'serverId': server_id(db), 'name': db.get_setting('client_server_name') or DEFAULT_SERVER_NAME}


def addresses(db) -> list[str]:
    """The configured address list, else the address this server is served at."""
    try:
        configured = json.loads(db.get_setting('client_addresses') or '[]')
    except ValueError:
        configured = []
    listed = [a for a in configured if isinstance(a, str) and a] if isinstance(configured, list) else []
    return listed or [served_base_url(db, allow_loopback=False)]


def pairing_code_json(db, profile: dict, code: dict) -> dict:
    """The PairingCode answer for a new code."""
    return {
        'username': profile['username'],
        'pin': code['pin'],
        'qrPayload': {'v': QR_FORMAT_VERSION, 'serverId': server_id(db), 'addresses': addresses(db),
                      'qrToken': code['qr_token']},
        'expiresAt': ms(code['expires_at']),
    }
