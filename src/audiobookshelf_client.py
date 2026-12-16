"""Audiobookshelf API client. Every call returns a Result and never raises."""
import ipaddress
import socket
from urllib.parse import parse_qsl, urlsplit

from utils.sync_http import Result, normalize_server_url, path_segment as _seg, send_json  # noqa: F401 - normalize_server_url is re-exported
from utils.url import (
    SSRFError, URL_CREDENTIALS, URL_INVALID, URL_NO_HOST, URL_QUERY, check_resolved_ip, resolve_and_check,
    url_structure_problem,
)

# An item list (limit=0) and an expanded podcast with every episode can be large; everything else is small.
LARGE_BODY_BYTES = 32 * 1024 * 1024
AUTH_DETAIL = 'Audiobookshelf refused the API token. It must belong to an admin user.'
ADMIN_TYPES = frozenset({'root', 'admin'})
NOT_ADMIN_DETAIL = 'The API key works but its user is not an admin. The key must belong to an admin user.'
HTTP_REASON = 'Plain HTTP is only allowed for localhost and private-network hosts'


def _private_address(addr) -> bool:
    """Loopback or private, never multicast, reserved, unspecified or link-local."""
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        addr = addr.ipv4_mapped
    if addr.is_loopback:  # ::1 sits inside Python's reserved ::/8, so test it first
        return True
    if addr.is_multicast or addr.is_reserved or addr.is_unspecified or addr.is_link_local:
        return False
    return addr.is_private


def _plain_http_reason(host: str, port: int, resolve: bool) -> str | None:
    """None when plain HTTP is acceptable for the host: localhost, a private literal or a name resolving only to private addresses."""
    if host == 'localhost':
        return None
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        literal = None
    if literal is not None:
        try:
            check_resolved_ip(str(literal), allow_private=True)
        except SSRFError:
            return HTTP_REASON
        return None if _private_address(literal) else HTTP_REASON
    if not resolve:
        return None
    try:
        infos = resolve_and_check(host, port, allow_private=True)
    except SSRFError:
        return HTTP_REASON
    except (socket.gaierror, OSError):
        return 'Could not resolve the server host name'
    addresses = [ipaddress.ip_address(info[4][0]) for info in infos]
    return None if all(_private_address(a) for a in addresses) else HTTP_REASON


def valid_server_url(url: str, resolve: bool = True) -> str | None:
    """None when the URL is acceptable, else a short reason; resolve=False skips the DNS lookup for http host names."""
    if not isinstance(url, str) or not url.strip() or any(c in url for c in ' \t\r\n'):
        return 'Enter a server URL'
    parts, problem = url_structure_problem(url)
    reasons = {URL_INVALID: 'Server URL is not valid', URL_CREDENTIALS: 'Server URL must not contain credentials',
               URL_QUERY: 'Server URL must not contain a query or fragment', URL_NO_HOST: 'Server URL needs a host'}
    if problem:
        return reasons[problem]
    if parts.scheme == 'https':
        return None
    if parts.scheme == 'http':
        return _plain_http_reason(parts.hostname.lower(), parts.port or 80, resolve)
    return 'Server URL must start with https://'


def feed_url_identity(url: str) -> str:
    """A feed URL for comparison: lowercase scheme and host, no trailing slash, the key query value dropped."""
    try:
        parts = urlsplit((url or '').strip())
        port = parts.port
    except ValueError:
        return (url or '').strip()
    query = '&'.join(f'{k}={v}' for k, v in parse_qsl(parts.query, keep_blank_values=True) if k != 'key')
    base = f'{parts.scheme.lower()}://{(parts.hostname or "").lower()}'
    base += f':{port}' if port else ''
    return base + parts.path.rstrip('/') + (f'?{query}' if query else '')


def _send(method: str, server: str, path: str, token: str, payload=None, max_bytes: int | None = None) -> Result:
    if valid_server_url(server) is not None:
        return Result(False, None, 'invalid_url', 'invalid server URL')
    kwargs = {} if max_bytes is None else {'max_bytes': max_bytes}
    result = send_json(method, server.strip().rstrip('/') + path, {'Authorization': f'Bearer {token}'},
                       payload, label='audiobookshelf', **kwargs)
    if result.kind == 'auth':
        return Result(False, result.status, 'auth', AUTH_DETAIL)
    return result


def _item_path(item_id: str, suffix: str = '') -> str:
    return f'/api/items/{_seg(item_id)}{suffix}'


def list_podcast_libraries(server: str, token: str) -> Result:
    """Podcast libraries only, as [{id, name, folders: [{id, path}]}]."""
    result = _send('GET', server, '/api/libraries', token)
    if not result.ok:
        return result
    libraries = []
    raw = result.data.get('libraries') if isinstance(result.data, dict) else None
    for lib in raw if isinstance(raw, list) else []:
        if not (isinstance(lib, dict) and lib.get('mediaType') == 'podcast' and isinstance(lib.get('id'), str)):
            continue
        folders = [{'id': f['id'], 'path': str(f.get('fullPath') or '')}
                   for f in lib.get('folders') or [] if isinstance(f, dict) and isinstance(f.get('id'), str)]
        libraries.append({'id': lib['id'], 'name': str(lib.get('name') or ''), 'folders': folders})
    return Result(True, result.status, 'ok', '', libraries)


def find_item_by_feed_url(server: str, token: str, library_id: str, feed_url: str) -> Result:
    """data is the id of the library item whose feed URL matches, or None."""
    result = _send('GET', server, f'/api/libraries/{_seg(library_id)}/items?limit=0', token,
                   max_bytes=LARGE_BODY_BYTES)
    if not result.ok:
        return result
    wanted = feed_url_identity(feed_url)
    rows = result.data.get('results') if isinstance(result.data, dict) else None
    for item in rows if isinstance(rows, list) else []:
        if not isinstance(item, dict):
            continue
        metadata = (item.get('media') or {}).get('metadata') or {}
        if (isinstance(item.get('id'), str) and isinstance(metadata.get('feedUrl'), str)
                and feed_url_identity(metadata['feedUrl']) == wanted):
            return Result(True, result.status, 'ok', '', item['id'])
    return Result(True, result.status, 'ok', '', None)


def create_podcast(server: str, token: str, library_id: str, folder_id: str, path: str,
                   metadata: dict, max_episodes_to_keep: int = 0) -> Result:
    """Create a podcast with auto-download on; data is the new library item id."""
    body = {'libraryId': library_id, 'folderId': folder_id, 'path': path,
            'media': {'metadata': metadata, 'autoDownloadEpisodes': True, 'autoDownloadSchedule': '0 * * * *',
                      'maxEpisodesToKeep': max_episodes_to_keep, 'maxNewEpisodesToDownload': 3}}
    result = _send('POST', server, '/api/podcasts', token, body)
    if not result.ok:
        return result
    item_id = result.data.get('id') if isinstance(result.data, dict) else None
    if not isinstance(item_id, str) or not item_id:
        return Result(False, result.status, 'retry', 'the server did not return the new podcast id')
    return Result(True, result.status, 'ok', '', item_id)


def get_item_episode_urls(server: str, token: str, item_id: str) -> Result:
    """Enclosure URLs of the episodes Audiobookshelf already has for the podcast."""
    result = _send('GET', server, _item_path(item_id, '?expanded=1'), token, max_bytes=LARGE_BODY_BYTES)
    if not result.ok:
        return result
    media = (result.data.get('media') if isinstance(result.data, dict) else None) or {}
    urls = [e['enclosure']['url'] for e in media.get('episodes') or []
            if isinstance(e, dict) and isinstance(e.get('enclosure'), dict) and isinstance(e['enclosure'].get('url'), str)]
    return Result(True, result.status, 'ok', '', urls)


def get_queued_download_urls(server: str, token: str, item_id: str) -> Result:
    """URLs waiting in the podcast's download queue; finished and failed downloads do not count."""
    result = _send('GET', server, f'/api/podcasts/{_seg(item_id)}/downloads', token)
    if not result.ok:
        return result
    rows = result.data.get('downloads') if isinstance(result.data, dict) else None
    urls = [d['url'] for d in rows if isinstance(d, dict) and isinstance(d.get('url'), str)
            and not d.get('isFinished') and not d.get('failed')] if isinstance(rows, list) else []
    return Result(True, result.status, 'ok', '', urls)


def download_episodes(server: str, token: str, item_id: str, episodes: list[dict]) -> Result:
    return _send('POST', server, f'/api/podcasts/{_seg(item_id)}/download-episodes', token, list(episodes))


def update_feed_url(server: str, token: str, item_id: str, feed_url: str) -> Result:
    return _send('PATCH', server, _item_path(item_id, '/media'), token, {'metadata': {'feedUrl': feed_url}})


def delete_item(server: str, token: str, item_id: str) -> Result:
    """Remove the library item only; the files stay on disk."""
    return _send('DELETE', server, _item_path(item_id), token)


def get_user_type(server: str, token: str) -> Result:
    """data is the calling user's type: root, admin, user or guest."""
    result = _send('GET', server, '/api/me', token)
    if not result.ok:
        return result
    user_type = result.data.get('type') if isinstance(result.data, dict) else None
    return Result(True, result.status, 'ok', '', user_type if isinstance(user_type, str) else None)


def check_connection(server: str, token: str) -> Result:
    """Probe with the library list, then the user type; data is the number of podcast libraries.

    A user who is not root or admin fails as kind auth, since only those can create podcasts.
    """
    result = list_podcast_libraries(server, token)
    if not result.ok:
        return result
    me = get_user_type(server, token)
    if me.ok and me.data is not None and me.data not in ADMIN_TYPES:
        return Result(False, me.status, 'auth', NOT_ADMIN_DETAIL)
    return Result(True, result.status, 'ok', '', len(result.data))
