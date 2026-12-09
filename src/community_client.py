"""HTTP client for the AdSieve pattern server. Every call returns a Result and never raises."""
import json
import logging
import re
import time
from dataclasses import dataclass
from datetime import timedelta
from urllib.parse import urlencode

from config import valid_server_url
from utils.app_version import app_user_agent
from utils.http import redact_log_text
from utils.safe_http import URLTrust, read_response_capped, safe_get, safe_post
from utils.time import ISO_FORMAT, parse_iso_utc, utc_now

logger = logging.getLogger(__name__)

TIMEOUT_S = 20
BODY_DEADLINE_S = 60
LARGE_BODY_BYTES = 8 * 1024 * 1024
SMALL_BODY_BYTES = 1024 * 1024
DETAIL_MAX = 200
CHANGES_PAGE_LIMIT = 100
INSTANCE_HEADER = 'X-Instance-ID'
RATE_LIMIT_DEFAULT = timedelta(hours=1)
RATE_LIMIT_MAX = timedelta(hours=48)
_REFUSED = frozenset({400, 411, 413})
_UUID_RE = re.compile(r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}')
_PREFIX_RE = re.compile(r'[0-9a-f]{4}')


@dataclass(frozen=True)
class Result:
    status: str
    http_status: int | None = None
    body: dict | None = None
    retry_at: str | None = None
    detail: str = ''


def _clean(text, secrets=()) -> str:
    """Printable, redacted text cut to DETAIL_MAX, with any secret removed."""
    text = ''.join(ch for ch in str(text) if ch.isprintable())
    for secret in secrets:
        if secret:
            text = text.replace(secret, '[redacted]')
    return redact_log_text(text)[:DETAIL_MAX]


def _error_detail(body, http_status, secrets) -> str:
    if isinstance(body, dict):
        code, message = body.get('code'), body.get('message')
        if isinstance(code, str):
            return _clean(f'{code}: {message}' if isinstance(message, str) else code, secrets)
    return _clean(f'HTTP {http_status}', secrets)


def _rate_limit_reset(body, headers) -> str:
    now = utc_now()
    reset = parse_iso_utc(body.get('retry_at')) if isinstance(body, dict) and isinstance(body.get('retry_at'), str) else None
    if reset is None:
        raw = str(headers.get('Retry-After', '')).strip()
        if raw.isascii() and raw.isdigit() and 0 < int(raw) <= 10 ** 9:
            reset = now + timedelta(seconds=int(raw))
        else:
            reset = now + RATE_LIMIT_DEFAULT
    return min(reset, now + RATE_LIMIT_MAX).strftime(ISO_FORMAT)


def _is_int(value, minimum: int | None = None) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and (minimum is None or value >= minimum)


def _changes_shape_ok(body) -> bool:
    if not (isinstance(body, dict) and isinstance(body.get('changes'), list)
            and _is_int(body.get('next')) and isinstance(body.get('has_more'), bool)):
        return False
    return len(body['changes']) <= CHANGES_PAGE_LIMIT and all(
        isinstance(c, dict) and c.get('op') in ('upsert', 'remove')
        and isinstance(c.get('community_id'), str) and _UUID_RE.fullmatch(c['community_id'])
        for c in body['changes'])


def _scopes_shape_ok(body) -> bool:
    return (isinstance(body, dict) and _is_int(body.get('ad_scopes_version'))
            and isinstance(body.get('ad_platforms'), list) and isinstance(body.get('networks'), list))


def _shows_shape_ok(body) -> bool:
    return isinstance(body, dict) and isinstance(body.get('shows'), list)


def _dict_shape_ok(body) -> bool:
    return isinstance(body, dict)


def _ready_shape_ok(body) -> bool:
    return isinstance(body, dict) and isinstance(body.get('status'), str)


def _decode(raw: bytes):
    try:
        return json.loads(raw) if raw else None
    except ValueError:
        return None


def _send(method: str, base_url: str, path: str, *, query: dict | None = None, instance_id: str | None = None,
          payload: dict | None = None, max_bytes: int = SMALL_BODY_BYTES, shape_ok=_dict_shape_ok,
          timeout: float = TIMEOUT_S, deadline_s: float = BODY_DEADLINE_S) -> Result:
    """One request; maps the HTTP outcome to a Result and swallows every failure."""
    secrets = (instance_id,) if instance_id else ()
    response = None
    if not valid_server_url(base_url):
        return Result('refused', None, None, None, 'invalid server URL')
    deadline = time.monotonic() + deadline_s
    try:
        url = base_url.rstrip('/') + path + (f'?{urlencode(query)}' if query else '')
        headers = {'User-Agent': app_user_agent(), 'Accept': 'application/json'}
        if instance_id is not None:
            headers[INSTANCE_HEADER] = instance_id
        if method == 'GET':
            response = safe_get(url, URLTrust.OPERATOR_CONFIGURED, timeout=timeout, stream=True, headers=headers,
                                max_redirects=0, deadline=deadline)
        else:
            data = None
            if payload is not None:
                # Raw UTF-8: requests' json= escapes non-ASCII to 6 bytes a character against the 16 KB cap.
                data = json.dumps(payload, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
                headers['Content-Type'] = 'application/json'
            response = safe_post(url, URLTrust.OPERATOR_CONFIGURED, timeout=TIMEOUT_S, stream=True,
                                 data=data, headers=headers, max_redirects=0, deadline=deadline)
        http_status = response.status_code
        body = _decode(read_response_capped(response, max_bytes, deadline=deadline))
        result = _map(http_status, body, response.headers, shape_ok, secrets)
    except Exception as exc:  # noqa: BLE001 - the contract is never to raise
        result = Result('error', None, None, None, _clean(f'request failed: {type(exc).__name__}', secrets))
    finally:
        if response is not None:
            try:
                response.close()
            except Exception:  # noqa: BLE001
                pass
    logger.info('%s %s %s', method, path, result.http_status if result.http_status is not None else result.status)
    return result


def _map(http_status: int, body, headers, shape_ok, secrets) -> Result:
    if http_status in (200, 201):
        if not shape_ok(body):
            return Result('error', http_status, None, None, 'malformed response')
        outcome = body.get('result') if isinstance(body, dict) else None
        if http_status == 201:
            if outcome not in ('created', 'variant'):
                return Result('error', http_status, None, None, 'malformed response')
            return Result(outcome, http_status, body)
        return Result('duplicate' if outcome == 'duplicate' else 'ok', http_status, body)
    detail = _error_detail(body, http_status, secrets)
    safe_body = body if isinstance(body, dict) else None
    if http_status == 410:
        return Result('cursor_expired', http_status, safe_body, None, detail)
    if http_status == 422:
        return Result('rejected', http_status, safe_body, None, detail)
    if http_status == 429:
        return Result('rate_limited', http_status, safe_body, _rate_limit_reset(body, headers), detail)
    if http_status == 404:
        return Result('not_found', http_status, safe_body, None, detail)
    if http_status in _REFUSED:
        return Result('refused', http_status, safe_body, None, detail)
    if http_status >= 500:
        return Result('unavailable', http_status, safe_body, None, detail)
    return Result('error', http_status, safe_body, None, detail)


def _get_health(base_url: str, path: str, timeout: float, shape_ok) -> Result:
    """GET a health path; a shorter timeout also caps the total body read time."""
    return _send('GET', base_url, path, timeout=timeout, shape_ok=shape_ok, deadline_s=min(BODY_DEADLINE_S, timeout))


def get_health(base_url: str, timeout: float = TIMEOUT_S) -> Result:
    return _get_health(base_url, '/health', timeout, _dict_shape_ok)


def get_health_ready(base_url: str, timeout: float = TIMEOUT_S) -> Result:
    """GET /health/ready, which also queries the server's database."""
    return _get_health(base_url, '/health/ready', timeout, _ready_shape_ok)


def get_changes(base_url: str, since: int) -> Result:
    return _send('GET', base_url, '/v1/changes', query={'since': since, 'limit': CHANGES_PAGE_LIMIT},
                 max_bytes=LARGE_BODY_BYTES, shape_ok=_changes_shape_ok)


def get_ad_scopes(base_url: str) -> Result:
    return _send('GET', base_url, '/v1/ad-scopes', shape_ok=_scopes_shape_ok)


def get_shows(base_url: str, prefix: str) -> Result:
    if not isinstance(prefix, str) or not _PREFIX_RE.fullmatch(prefix):
        return Result('refused', None, None, None, 'invalid show prefix')
    return _send('GET', base_url, f'/v1/shows/{prefix}', max_bytes=LARGE_BODY_BYTES, shape_ok=_shows_shape_ok)


def get_sponsors(base_url: str) -> Result:
    return _send('GET', base_url, '/v1/sponsors', max_bytes=LARGE_BODY_BYTES)


def get_stats(base_url: str) -> Result:
    return _send('GET', base_url, '/v1/stats')


def submit_pattern(base_url: str, instance_id: str, body: dict) -> Result:
    return _send('POST', base_url, '/v1/patterns', instance_id=instance_id, payload=body)


def vote(base_url: str, instance_id: str, community_id: str, body: dict) -> Result:
    if not isinstance(community_id, str) or not _UUID_RE.fullmatch(community_id):
        return Result('refused', None, None, None, 'invalid community id')
    return _send('POST', base_url, f'/v1/patterns/{community_id}/vote', instance_id=instance_id, payload=body)
