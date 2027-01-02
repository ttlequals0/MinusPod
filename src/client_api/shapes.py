"""JSON shapes shared by the client routes and the admin routes."""
import json
import os
from urllib.parse import urlsplit

from base_url import served_base_url
from client_api.contract import QR_FORMAT_VERSION
from database.client_settings import DEFAULT_SERVER_NAME
from database.settings import server_id
from utils.feed_port import configured_client_port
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


def current_device_json(device: dict) -> dict:
    """The requesting device, with the name of the device that paired it."""
    return device_json(device, device['device_id'], device['paired_by_device_name'])


def with_paired_flag(args) -> bool | None:
    """The withPaired query flag, or None when it is neither true nor false."""
    raw = args.get('withPaired', 'false').lower()
    return None if raw not in ('true', 'false') else raw == 'true'


def removal_json(result: dict, current_device_id: str | None = None) -> dict:
    """The answer to a device removal."""
    return {'removed': result['removed'],
            'pairedDevices': [device_json(d, current_device_id, d['paired_by_device_name'])
                              for d in result['paired_devices']]}


def no_store(response):
    response.headers['Cache-Control'] = 'no-store'
    return response


def server_json(db) -> dict:
    return {'serverId': server_id(db), 'name': db.get_setting('client_server_name') or DEFAULT_SERVER_NAME}


def _client_port_address(base: str) -> str:
    """The base URL on the client port, only when it names the main port; a proxy's port mapping is unknown."""
    try:
        client_port = configured_client_port()
        main_port = int(os.environ.get('MINUSPOD_PORT', '8000'))
        parts = urlsplit(base if '//' in base else '//' + base)
        if client_port is None or parts.port != main_port or not parts.hostname:
            return base
    except ValueError:
        return base
    host = f'[{parts.hostname}]' if ':' in parts.hostname else parts.hostname
    return parts._replace(netloc=f'{host}:{client_port}').geturl() if '//' in base else f'{host}:{client_port}{parts.path}'


def configured_addresses(db) -> list[str]:
    """The address list the operator stored, empty when none is."""
    try:
        configured = json.loads(db.get_setting('client_addresses') or '[]')
    except ValueError:
        return []
    return [a for a in configured if isinstance(a, str) and a] if isinstance(configured, list) else []


def addresses_state(db) -> tuple[list[str], bool]:
    """(addresses, True when none is stored and the list is the address this server is served at)."""
    configured = configured_addresses(db)
    if configured:
        return configured, False
    return [_client_port_address(served_base_url(db, allow_loopback=False))], True


def addresses(db) -> list[str]:
    return addresses_state(db)[0]


def pairing_code_json(db, profile: dict, code: dict) -> dict:
    """The PairingCode answer for a new code."""
    return {
        'username': profile['username'],
        'pin': code['pin'],
        'qrPayload': {'v': QR_FORMAT_VERSION, 'serverId': server_id(db), 'addresses': addresses(db),
                      'qrToken': code['qr_token']},
        'expiresAt': ms(code['expires_at']),
    }
