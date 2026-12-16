"""gPodder API v2 client. Every call returns a Result and never raises."""
import base64
import ipaddress

from utils.sync_http import Result, normalize_server_url, path_segment as _seg, send_json  # noqa: F401 - normalize_server_url is re-exported
from utils.url import (
    SSRFError, URL_CREDENTIALS, URL_INVALID, URL_NO_HOST, URL_QUERY, check_resolved_ip, url_structure_problem,
)


def _private_host(host: str) -> bool:
    """True for localhost and literal loopback or private addresses; metadata and link-local never."""
    if host == 'localhost':
        return True
    try:
        addr = ipaddress.ip_address(host)
    except ValueError:
        return False
    try:
        check_resolved_ip(str(addr), allow_private=True)
    except SSRFError:
        return False
    return addr.is_loopback or addr.is_private


def valid_gpodder_server_url(url: str) -> str | None:
    """None when the URL is acceptable, else a short reason."""
    if not isinstance(url, str) or not url.strip() or any(c in url for c in ' \t\r\n'):
        return 'Enter a server URL'
    parts, problem = url_structure_problem(url)
    reasons = {URL_INVALID: 'Server URL is not valid', URL_CREDENTIALS: 'Server URL must not contain credentials',
               URL_QUERY: 'Server URL must not contain a query or fragment', URL_NO_HOST: 'Server URL needs a host'}
    if problem:
        return reasons[problem]
    host = parts.hostname.lower()
    if parts.scheme == 'https':
        return None
    if parts.scheme == 'http':
        return None if _private_host(host) else 'Plain HTTP is only allowed for local and private-network hosts'
    return 'Server URL must start with https://'


def _auth_header(username: str, password: str) -> str:
    return 'Basic ' + base64.b64encode(f'{username}:{password}'.encode('utf-8')).decode('ascii')


def _send(method: str, server: str, path: str, username: str, password: str, payload=None) -> Result:
    if valid_gpodder_server_url(server) is not None:
        return Result(False, None, 'invalid_url', 'invalid server URL')
    return send_json(method, server.strip().rstrip('/') + path,
                     {'Authorization': _auth_header(username, password)}, payload, label='gpodder')


def register_device(server: str, username: str, password: str, device_id: str,
                    caption: str = 'MinusPod') -> Result:
    path = f'/api/2/devices/{_seg(username)}/{_seg(device_id)}.json'
    result = _send('POST', server, path, username, password, {'caption': caption, 'type': 'server'})
    if result.kind == 'bad_request':
        result = _send('POST', server, path, username, password, {'caption': caption, 'type': 'other'})
    return result


def list_devices(server: str, username: str, password: str) -> Result:
    result = _send('GET', server, f'/api/2/devices/{_seg(username)}.json', username, password)
    if not result.ok:
        return result
    devices = []
    for item in result.data if isinstance(result.data, list) else []:
        if isinstance(item, dict) and isinstance(item.get('id'), str):
            devices.append({'id': item['id'], 'caption': str(item.get('caption') or ''),
                            'type': str(item.get('type') or '')})
    return Result(True, result.status, 'ok', '', devices)


def _stored_urls(body) -> dict[str, str]:
    pairs = body.get('update_urls') if isinstance(body, dict) else None
    mapping = {}
    for pair in pairs if isinstance(pairs, list) else []:
        if (isinstance(pair, list) and len(pair) == 2 and all(isinstance(u, str) for u in pair)
                and pair[1] and pair[0] != pair[1]):
            mapping[pair[0]] = pair[1]
    return mapping


def upload_changes(server: str, username: str, password: str, device_id: str,
                   add: list[str], remove: list[str]) -> Result:
    path = f'/api/2/subscriptions/{_seg(username)}/{_seg(device_id)}.json'
    result = _send('POST', server, path, username, password, {'add': list(add), 'remove': list(remove)})
    if not result.ok:
        return result
    return Result(True, result.status, 'ok', '', _stored_urls(result.data))
