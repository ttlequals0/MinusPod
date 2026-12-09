"""gPodder API v2 client. Every call returns a Result and never raises."""
import base64
import ipaddress
import json
import logging
import time
from dataclasses import dataclass
from urllib.parse import quote, urlsplit

import requests

from utils.app_version import app_user_agent
from utils.safe_http import URLTrust, read_response_capped, safe_get, safe_post
from utils.url import SSRFError, check_resolved_ip

logger = logging.getLogger(__name__)

TIMEOUT_S = 20
BODY_DEADLINE_S = 60
MAX_BODY_BYTES = 4 * 1024 * 1024
DETAIL_MAX = 200


@dataclass(frozen=True)
class Result:
    ok: bool
    status: int | None
    kind: str  # ok, auth, bad_request, not_found, redirect (3xx, never followed), retry (5xx or network), invalid_url
    detail: str = ''
    data: object | None = None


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
    try:
        parts = urlsplit(url)
        host = (parts.hostname or '').lower()
        parts.port  # noqa: B018 - raises ValueError on a bad port
    except ValueError:
        return 'Server URL is not valid'
    if parts.username is not None or parts.password is not None:
        return 'Server URL must not contain credentials'
    if parts.query or parts.fragment or '?' in url or '#' in url:
        return 'Server URL must not contain a query or fragment'
    if not host:
        return 'Server URL needs a host'
    if parts.scheme == 'https':
        return None
    if parts.scheme == 'http':
        return None if _private_host(host) else 'Plain HTTP is only allowed for local and private-network hosts'
    return 'Server URL must start with https://'


def normalize_server_url(url: str) -> str:
    """Lowercase scheme and host and drop trailing slashes; the path prefix is kept."""
    parts = urlsplit(url.strip())
    host = (parts.hostname or '').lower()
    if ':' in host:
        host = f'[{host}]'
    port = f':{parts.port}' if parts.port else ''
    return f'{parts.scheme.lower()}://{host}{port}{parts.path.rstrip("/")}'


def _auth_header(username: str, password: str) -> str:
    return 'Basic ' + base64.b64encode(f'{username}:{password}'.encode('utf-8')).decode('ascii')


def _seg(value: str) -> str:
    return quote(str(value), safe='')


def _decode(raw: bytes):
    try:
        return json.loads(raw) if raw else None
    except ValueError:
        return None


def _kind(status: int) -> str:
    if 200 <= status < 300:
        return 'ok'
    if status in (401, 403):
        return 'auth'
    if status == 400:
        return 'bad_request'
    if status == 404:
        return 'not_found'
    if 300 <= status < 400:
        return 'redirect'
    return 'retry'


def _send(method: str, server: str, path: str, username: str, password: str, payload=None) -> Result:
    """One request; a body that is not valid JSON on a 2xx comes back as ok with data None."""
    if valid_gpodder_server_url(server) is not None:
        return Result(False, None, 'invalid_url', 'invalid server URL')
    response = None
    deadline = time.monotonic() + BODY_DEADLINE_S
    try:
        url = server.strip().rstrip('/') + path
        headers = {'User-Agent': app_user_agent(), 'Accept': 'application/json',
                   'Authorization': _auth_header(username, password)}
        if method == 'GET':
            response = safe_get(url, URLTrust.OPERATOR_CONFIGURED, timeout=TIMEOUT_S, stream=True,
                                headers=headers, max_redirects=0, deadline=deadline)
        else:
            headers['Content-Type'] = 'application/json'
            data = json.dumps(payload, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
            response = safe_post(url, URLTrust.OPERATOR_CONFIGURED, timeout=TIMEOUT_S, stream=True,
                                 data=data, headers=headers, max_redirects=0, deadline=deadline)
        status = response.status_code
        body = _decode(read_response_capped(response, MAX_BODY_BYTES, deadline=deadline))
        kind = _kind(status)
        result = Result(kind == 'ok', status, kind, '' if kind == 'ok' else f'HTTP {status}', body)
    except requests.TooManyRedirects:
        result = Result(False, None, 'redirect', 'redirected')
    except Exception as exc:  # noqa: BLE001 - the contract is never to raise
        result = Result(False, None, 'retry', f'request failed: {type(exc).__name__}'[:DETAIL_MAX])
    finally:
        if response is not None:
            try:
                response.close()
            except Exception:  # noqa: BLE001
                pass
    logger.info('gpodder %s %s', method, result.status if result.status is not None else result.kind)
    return result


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
