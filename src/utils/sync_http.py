"""Shared JSON-over-HTTP transport for the sync integrations (gPodder, Audiobookshelf). Never raises."""
import json
import logging
import time
from dataclasses import dataclass
from urllib.parse import quote, urlsplit

import requests

from utils.app_version import app_user_agent
from utils.safe_http import URLTrust, read_response_capped, safe_delete, safe_get, safe_patch, safe_post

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


def normalize_server_url(url: str) -> str:
    """Lowercase scheme and host and drop trailing slashes; the path prefix is kept."""
    parts = urlsplit(url.strip())
    host = (parts.hostname or '').lower()
    if ':' in host:
        host = f'[{host}]'
    port = f':{parts.port}' if parts.port else ''
    return f'{parts.scheme.lower()}://{host}{port}{parts.path.rstrip("/")}'


def path_segment(value: str) -> str:
    return quote(str(value), safe='')


def _decode(raw: bytes):
    try:
        return json.loads(raw) if raw else None
    except ValueError:
        return None


def status_kind(status: int) -> str:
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


def send_json(method: str, url: str, headers: dict, payload=None, *, label: str,
              max_bytes: int = MAX_BODY_BYTES) -> Result:
    """One request with redirects off; a body that is not valid JSON on a 2xx comes back as ok with data None."""
    response = None
    deadline = time.monotonic() + BODY_DEADLINE_S
    try:
        headers = {'User-Agent': app_user_agent(), 'Accept': 'application/json', **headers}
        options = dict(timeout=TIMEOUT_S, stream=True, headers=headers, max_redirects=0, deadline=deadline)
        if method in ('GET', 'DELETE'):
            call = safe_get if method == 'GET' else safe_delete
            response = call(url, URLTrust.OPERATOR_CONFIGURED, **options)
        else:
            headers['Content-Type'] = 'application/json'
            data = json.dumps(payload, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
            call = safe_post if method == 'POST' else safe_patch
            response = call(url, URLTrust.OPERATOR_CONFIGURED, data=data, **options)
        status = response.status_code
        body = _decode(read_response_capped(response, max_bytes, deadline=deadline))
        kind = status_kind(status)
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
    logger.info('%s %s %s', label, method, result.status if result.status is not None else result.kind)
    return result
