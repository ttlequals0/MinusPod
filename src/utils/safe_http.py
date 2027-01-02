"""Consolidated outbound HTTP fetcher with trust tiers and streaming caps.

Two trust tiers:

- ``OPERATOR_CONFIGURED``: admin-typed URLs (LLM base URL, webhook URL,
  operator RSS source). Allows private/loopback; blocks cloud metadata,
  multicast, and reserved.
- ``FEED_CONTENT``: URLs parsed out of fetched RSS (artwork, enclosures).
  Blocks every private range.
- ``FEED_SOURCE_LISTED``: feed source URLs when MINUSPOD_PRIVATE_FEED_HOSTS is set.
  Strict, except listed hosts and addresses may be private.

Layered defenses:

- Every redirect target is revalidated against the tier before it is followed.
- HTTPS -> HTTP downgrade is blocked at every tier.
- The final URL is validated on every request.
- DNS-rebinding defense: each request and redirect hop resolves the hostname
  once, validates all addresses, and connects to the pinned address while the
  URL, Host header, SNI, and certificate check stay on the hostname. Set
  ``SSRF_IP_PINNING=false`` for the stock adapters and validate-then-fetch.
"""

from __future__ import annotations

import contextvars
import enum
import logging
import os
import re
import threading
import time
from typing import Protocol
from urllib.parse import urlparse

import requests
from urllib3.exceptions import DecodeError, ProtocolError, ReadTimeoutError, SSLError as Urllib3SSLError

from config import HTTP_MAX_REDIRECTS_API, HTTP_MAX_REDIRECTS_FEED, HTTP_TIMEOUT_API, HTTP_TIMEOUT_FETCH
from utils.http import merge_headers, safe_url_for_log
from utils.pinned_transport import PinnedHTTPAdapter
from utils.url import SSRFError, get_private_feed_hosts, validate_base_url, validate_url

logger = logging.getLogger(__name__)


class URLTrust(enum.Enum):
    OPERATOR_CONFIGURED = "operator_configured"
    FEED_CONTENT = "feed_content"
    FEED_SOURCE_LISTED = "feed_source_listed"


class ResponseTooLargeError(Exception):
    """Raised when a streamed response exceeds the caller-supplied cap."""


class IncompleteResponseError(Exception):
    """Raised when a body ends before its declared Content-Length."""


class ResponseDeadlineError(Exception):
    """Raised when a streamed body is still arriving at the caller's deadline."""


class StallBudgetExceeded(ResponseDeadlineError):
    """Too many earlier requests to this host are still stalled; a local capacity skip, not a failure of the host."""


class _WorkerAbandoned(ResponseDeadlineError):
    """The deadline passed mid-request; the worker thread still holds the session and closes it."""


class _ChunkedResponse(Protocol):
    headers: object

    def iter_content(self, chunk_size: int) -> object: ...


def _iter_bounded(response, chunk_size: int, deadline: float | None):
    """Yield body chunks; with a deadline, read1 returns after one recv, so a drip overshoots by at most one socket timeout."""
    read1 = getattr(getattr(response, 'raw', None), 'read1', None) if deadline is not None else None
    if read1 is None:
        yield from response.iter_content(chunk_size=chunk_size)
        return
    while True:
        # Mirror requests' iter_content error mapping so callers see requests exceptions.
        try:
            chunk = read1(chunk_size, decode_content=True)
        except ProtocolError as e:
            raise requests.exceptions.ChunkedEncodingError(e) from e
        except DecodeError as e:
            raise requests.exceptions.ContentDecodingError(e) from e
        except ReadTimeoutError as e:
            raise requests.exceptions.ConnectionError(e) from e
        except Urllib3SSLError as e:
            raise requests.exceptions.SSLError(e) from e
        if not chunk:
            return
        yield chunk


def read_response_capped(
    response: _ChunkedResponse, max_bytes: int, chunk_size: int = 65536,
    deadline: float | None = None,
) -> bytes:
    """Stream a response body, raising above max_bytes, past a time.monotonic() deadline,
    or on a short read: a connection truncated mid-body ends iter_content without raising."""
    buf = bytearray()
    try:
        for chunk in _iter_bounded(response, chunk_size, deadline):
            if deadline is not None and time.monotonic() > deadline:
                raise ResponseDeadlineError(f"body still arriving at deadline ({len(buf)} bytes)")
            if not chunk:
                continue
            if len(buf) + len(chunk) > max_bytes:
                raise ResponseTooLargeError(
                    f"response exceeds {max_bytes} bytes (had {len(buf)}, chunk {len(chunk)})"
                )
            buf.extend(chunk)
    except (ResponseDeadlineError, ResponseTooLargeError):
        if deadline is not None:
            response.close()
        raise

    expected = _declared_length(response)
    if expected is not None and len(buf) < expected:
        raise IncompleteResponseError(
            f"body ended at {len(buf)} of {expected} declared bytes"
        )
    return bytes(buf)


def _declared_length(response: _ChunkedResponse) -> int | None:
    """Declared Content-Length, or None when absent, malformed, or the body was
    content-encoded: iter_content decodes gzip, so the header counts encoded bytes."""
    headers = response.headers
    encoding = (headers.get('Content-Encoding') or '').strip().lower()
    if encoding and encoding != 'identity':
        return None
    raw = headers.get('Content-Length')
    if raw is None:
        return None
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return None
    return value if value >= 0 else None


def stream_to_file_capped(response, fh, max_bytes, *, already=0, chunk_size=8192,
                          max_seconds=None, progress=None, on_chunk=None):
    """Stream a response body into file handle ``fh`` with a hard total byte cap
    (counting ``already`` bytes already on disk). Raises ``ResponseTooLargeError``
    if exceeded, or ``ResponseDeadlineError`` past ``max_seconds``. ``progress`` is
    called as (total_bytes, elapsed_s) at most once a minute. ``on_chunk`` is called
    as (total_bytes) after each chunk is flushed to ``fh``.
    Returns total bytes written."""
    total = already
    start = last_progress = time.monotonic()
    for chunk in response.iter_content(chunk_size=chunk_size):
        if not chunk:
            continue
        total += len(chunk)
        if total > max_bytes:
            raise ResponseTooLargeError(f"stream exceeds {max_bytes} bytes")
        fh.write(chunk)
        if on_chunk is not None:
            fh.flush()
            on_chunk(total)
        now = time.monotonic()
        elapsed = now - start
        if max_seconds is not None and elapsed > max_seconds:
            raise ResponseDeadlineError(
                f"stream exceeded {max_seconds}s budget ({total} bytes in {elapsed:.0f}s)")
        if progress is not None and now - last_progress >= 60:
            last_progress = now
            progress(total, elapsed)
    return total


_SCHEME_RE = re.compile(r'^[A-Za-z][A-Za-z0-9+.\-]*:')
_AUTHORITY_BAD_RE = re.compile(r'[\\\s\x00-\x1f\x7f-\x9f]')


def _reject_ambiguous_authority(url: str) -> None:
    """Refuse a backslash, whitespace or control character in the authority: parsers disagree on where it ends."""
    stripped = url.strip()
    rest = _SCHEME_RE.sub('', stripped, count=1)
    if rest.startswith('\\') or rest.startswith('/\\'):
        raise SSRFError("URL contains a backslash in its host")
    if rest == stripped:
        # No scheme: only a scheme-relative value has an authority; a path is checked as the next hop's URL.
        if not rest.startswith('//'):
            return
    authority = re.split(r'[/?#]', rest.lstrip('/'), maxsplit=1)[0]
    if _AUTHORITY_BAD_RE.search(authority):
        raise SSRFError("URL contains a backslash, whitespace or control character in its host")


def _sent_url(url: str) -> str:
    """The URL requests will send, normalised by the parser it uses, so the validator and the sender agree."""
    _reject_ambiguous_authority(url)
    prepared = requests.PreparedRequest()
    try:
        prepared.prepare_url(url, None)
    except requests.exceptions.RequestException:
        raise SSRFError("URL contains an invalid host or port") from None
    return prepared.url


def _validate_for_tier(url: str, trust: URLTrust, private_hosts=None) -> None:
    """Run the tier-appropriate SSRF validator on the URL as sent. Raises ``SSRFError`` on reject."""
    url = _sent_url(url)
    if trust is URLTrust.OPERATOR_CONFIGURED:
        validate_base_url(url)
    elif trust is URLTrust.FEED_SOURCE_LISTED:
        validate_url(url, private_hosts=(
            get_private_feed_hosts() if private_hosts is None else private_hosts))
    else:
        validate_url(url)


# The row stand-in for an address a device supplies before any feed row exists.
DEVICE_ADDED_FEED = {'device_added': 1}


def feed_trust(podcast: dict | None = None) -> URLTrust:
    """SSRF tier for feed URLs: strict by default, widened by the private-feed-host settings, but never for a device_added row."""
    if podcast and podcast.get('device_added'):
        return URLTrust.FEED_CONTENT
    opt_in = os.environ.get('MINUSPOD_ALLOW_PRIVATE_FEED_HOSTS', '').strip().lower()
    if opt_in in ('1', 'true', 'yes', 'on'):
        return URLTrust.OPERATOR_CONFIGURED
    if get_private_feed_hosts():
        return URLTrust.FEED_SOURCE_LISTED
    return URLTrust.FEED_CONTENT


def validate_feed_source_url(url: str, podcast: dict | None = None) -> str:
    """Validate a feed source URL against the tier feed_trust() selects for the feed row."""
    _validate_for_tier(url, feed_trust(podcast))
    return url.strip()


def _reject_https_downgrade(original: str, target: str) -> None:
    if urlparse(original).scheme.lower() == 'https' and urlparse(target).scheme.lower() != 'https':
        raise SSRFError(f"HTTPS -> HTTP redirect blocked: {safe_url_for_log(target)}")


# Names of caller-supplied secret headers for the request in flight; set per call, read on redirect.
_sensitive_headers: contextvars.ContextVar[frozenset] = contextvars.ContextVar(
    '_sensitive_headers', default=frozenset())


def _track_sensitive(call, names):
    """Wrap call so a cross-host redirect drops the headers named in names."""
    if not names:
        return call
    lowered = frozenset(name.lower() for name in names)

    def wrapped(timeout):
        token = _sensitive_headers.set(lowered)
        try:
            return call(timeout)
        finally:
            _sensitive_headers.reset(token)
    return wrapped


def _origin(url: str) -> tuple:
    """(scheme, host, port) with default ports filled in."""
    parsed = urlparse(url)
    scheme = (parsed.scheme or '').lower()
    return scheme, (parsed.hostname or '').lower(), parsed.port or {'http': 80, 'https': 443}.get(scheme)


class _RevalidatingSession(requests.Session):
    """Revalidates every redirect hop against the trust tier and blocks HTTPS -> HTTP downgrades."""

    def __init__(self, trust: URLTrust, max_redirects: int):
        super().__init__()
        self._trust = trust
        self._private_hosts = (
            get_private_feed_hosts() if trust is URLTrust.FEED_SOURCE_LISTED else None)
        self.max_redirects = max_redirects
        # Explicit falsey list, not coerce_bool_setting: unknown values must
        # keep the security control ON (fail secure), not fall back to False.
        pinning = os.environ.get('SSRF_IP_PINNING', 'true').strip().lower()
        if pinning not in ('0', 'false', 'no', 'off'):
            adapter = PinnedHTTPAdapter(
                allow_private=trust is URLTrust.OPERATOR_CONFIGURED,
                private_hosts=self._private_hosts,
            )
            self.mount('http://', adapter)
            self.mount('https://', adapter)

    def rebuild_auth(self, prepared_request, response):
        original_origin = _origin(response.request.url) if response.request else None
        super().rebuild_auth(prepared_request, response)
        location = response.headers.get('location')
        if isinstance(location, str):
            _reject_ambiguous_authority(location)
        target = prepared_request.url
        _reject_https_downgrade(response.url, target)
        _validate_for_tier(target, self._trust, self._private_hosts)
        # requests' rebuild_auth strips Authorization only on some origin changes and not provider-specific
        # auth headers; drop those whenever scheme, host, or port changes so a 3xx cannot exfiltrate a key.
        if original_origin and _origin(target) != original_origin:
            for header in ('x-api-key', 'api-key', 'x-goog-api-key', 'x-instance-id',
                           *_sensitive_headers.get()):
                prepared_request.headers.pop(header, None)


def new_revalidating_session(
    trust: URLTrust, max_redirects: int = HTTP_MAX_REDIRECTS_API,
) -> requests.Session:
    """Long-lived keep-alive session with per-hop revalidation and connect-time pinning.

    Pass it to ``safe_post(session=...)``; the caller closes it.
    """
    return _RevalidatingSession(trust, max_redirects)


_DEADLINE_GRACE_S = 0.5
# A server that drips headers keeps an abandoned worker alive. Stalls are counted per host so one slow
# server cannot starve the rest; past its cap new deadline calls to that host fail fast, and a global cap backstops.
_MAX_STALLED_PER_HOST = 2
_MAX_STALLED_WORKERS = 32
_SHARED_HOST = ''
_stalled_workers = 0
_stalled_by_host: dict[str, int] = {}
_stalled_lock = threading.Lock()


def _host_key(url: str) -> str:
    try:
        return (urlparse(url).hostname or _SHARED_HOST).lower()
    except ValueError:
        return _SHARED_HOST


def _stalled(change: int, host: str = _SHARED_HOST) -> None:
    global _stalled_workers
    with _stalled_lock:
        _stalled_workers += change
        count = _stalled_by_host.get(host, 0) + change
        if count > 0:
            _stalled_by_host[host] = count
        else:
            _stalled_by_host.pop(host, None)


def _stall_budget_spent(host: str) -> bool:
    with _stalled_lock:
        return (_stalled_workers >= _MAX_STALLED_WORKERS
                or _stalled_by_host.get(host, 0) >= _MAX_STALLED_PER_HOST)


def _call_within_deadline(call, timeout: float, deadline: float | None, on_abandon=None, host: str = _SHARED_HOST):
    """Run call(socket_timeout) under a time.monotonic() deadline; an abandoned worker closes a late response, then on_abandon()."""
    if deadline is None:
        return call(timeout)
    if _stall_budget_spent(host):
        raise StallBudgetExceeded("too many earlier requests to this host are still stalled past their deadline")
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise ResponseDeadlineError("deadline passed before the request started")
    # The socket timeout cannot bound a server that drips headers; the grace lets the deadline error win the race.
    effective = max(0.001, min(timeout, remaining + _DEADLINE_GRACE_S))
    lock = threading.Lock()
    finished = threading.Event()
    box: dict = {}

    def work():
        try:
            outcome = {'value': call(effective)}
        except Exception as exc:  # noqa: BLE001 - re-raised in the caller
            outcome = {'error': exc}
        with lock:
            if box.get('abandoned'):
                _stalled(-1, host)
                late = outcome.get('value')
                if late is not None:
                    late.close()
                if on_abandon is not None:
                    on_abandon()
                return
            box.update(outcome)
        finished.set()

    context = contextvars.copy_context()
    threading.Thread(target=context.run, args=(work,), daemon=True).start()
    if not finished.wait(remaining):
        with lock:
            if not box:
                box['abandoned'] = True
                _stalled(1, host)
                raise _WorkerAbandoned("no response headers by the deadline")
    if 'error' in box:
        raise box['error']
    return box['value']


class _Returned:
    """A value with the close() that an abandoned worker calls on a late result."""

    def __init__(self, value):
        self.value = value

    def close(self) -> None:
        pass


def call_within_deadline(call, deadline: float, url: str = ''):
    """Run call() under a time.monotonic() deadline, for work that cannot be interrupted such as a DNS lookup.

    Raises ResponseDeadlineError when it has not returned by then; the late call runs on in a counted, abandoned thread.
    """
    return _call_within_deadline(lambda _timeout: _Returned(call()), 0.0, deadline, host=_host_key(url)).value


def _preflight(url: str, trust: URLTrust, deadline: float | None):
    """Check the address now, or with a deadline return the check for _send to run under it (resolving the host can stall)."""
    if deadline is None:
        _validate_for_tier(url, trust)
        return None
    return lambda: call_within_deadline(lambda: _validate_for_tier(url, trust), deadline, url)


def _send(session, owned: bool, stream: bool, timeout: float, deadline: float | None, call, url: str = '', check=None):
    """Run the request; an owned session is closed here unless a stream succeeded, or by the worker when it was abandoned."""
    try:
        if check is not None:
            check()
        response = _call_within_deadline(call, timeout, deadline, session.close if owned else None, _host_key(url))
    except _WorkerAbandoned:
        raise
    except BaseException:
        if owned:
            session.close()
        raise
    if owned and not stream:
        session.close()
    return response


def safe_get(
    url: str,
    trust: URLTrust,
    *,
    max_redirects: int = HTTP_MAX_REDIRECTS_API,
    timeout: float = HTTP_TIMEOUT_FETCH,
    stream: bool = False,
    headers: dict | None = None,
    proxies: dict | None = None,
    deadline: float | None = None,
    custom_headers: dict | None = None,
) -> requests.Response:
    """GET ``url`` via a session that revalidates every redirect hop.

    ``custom_headers`` are applied over ``headers`` and dropped if a redirect leaves the original host.

    ``proxies`` is an operator-supplied requests proxy mapping; the origin URL is still validated.
    ``deadline`` (time.monotonic()) bounds connect and headers, raising ``ResponseDeadlineError``;
    pass the same value to ``read_response_capped`` to cover the body.

    Raises ``SSRFError`` for disallowed URLs (initial or redirect targets)
    and ``requests.RequestException`` for network errors. Callers apply
    ``read_response_capped`` on the returned response to enforce size.
    """
    # Pre-flight verdict only; PinnedHTTPAdapter re-validates at connect time.
    check = _preflight(url, trust, deadline)
    session = _RevalidatingSession(trust, max_redirects)
    headers = merge_headers(headers, custom_headers)
    return _send(session, True, stream, timeout, deadline,
                 _track_sensitive(lambda t: session.get(
                     url, timeout=t, stream=stream, headers=headers, proxies=proxies), custom_headers or ()), url, check)


def get_feed_content_with_agents(url: str, agents: list[str], accept: str, *,
                                 timeout: float = HTTP_TIMEOUT_API,
                                 extra_headers: dict | None = None,
                                 on_fallback_ok=None, deadline: float | None = None) -> requests.Response:
    """Streamed feed-content GET that tries each User-Agent in order, moving on after a 403.

    on_fallback_ok is called when a later agent got a non-error response; ``deadline`` as in ``safe_get``."""
    if not agents:
        raise ValueError("no User-Agent to fetch with")
    for i, agent in enumerate(agents):
        response = safe_get(
            url,
            trust=URLTrust.FEED_CONTENT,
            max_redirects=HTTP_MAX_REDIRECTS_FEED,
            timeout=timeout,
            stream=True,
            headers={**(extra_headers or {}), 'User-Agent': agent, 'Accept': accept},
            deadline=deadline,
        )
        if response.status_code == 403 and i < len(agents) - 1:
            response.close()
            continue
        if i > 0 and on_fallback_ok and response.status_code < 400:
            on_fallback_ok()
        return response


def get_capped(
    url: str,
    trust: URLTrust,
    max_bytes: int,
    *,
    max_redirects: int = HTTP_MAX_REDIRECTS_API,
    timeout: float = HTTP_TIMEOUT_FETCH,
    headers: dict | None = None,
) -> bytes:
    """GET ``url`` and return the body, enforcing a hard byte cap on the
    streamed response so a small compressed payload cannot balloon in memory.
    Always closes the session. Raises ``SSRFError``, ``requests.RequestException``,
    ``ResponseTooLargeError``, or ``IncompleteResponseError``."""
    response = safe_get(
        url, trust, max_redirects=max_redirects, timeout=timeout,
        stream=True, headers=headers,
    )
    try:
        return read_response_capped(response, max_bytes)
    finally:
        response.close()


def safe_head(
    url: str,
    trust: URLTrust,
    *,
    max_redirects: int = HTTP_MAX_REDIRECTS_API,
    timeout: float = HTTP_TIMEOUT_API,
    headers: dict | None = None,
    deadline: float | None = None,
) -> requests.Response:
    """HEAD ``url`` via a session that revalidates every redirect hop; ``deadline`` as in ``safe_get``."""
    check = _preflight(url, trust, deadline)
    session = _RevalidatingSession(trust, max_redirects)
    return _send(session, True, False, timeout, deadline,
                 lambda t: session.head(url, timeout=t, headers=headers, allow_redirects=True), url, check)


def safe_request(
    method: str,
    url: str,
    trust: URLTrust,
    *,
    max_redirects: int = HTTP_MAX_REDIRECTS_API,
    timeout: float = HTTP_TIMEOUT_FETCH,
    data=None,
    json=None,
    files=None,
    headers: dict | None = None,
    stream: bool = False,
    session: requests.Session | None = None,
    deadline: float | None = None,
    custom_headers: dict | None = None,
) -> requests.Response:
    """Send ``method`` to ``url`` with per-hop revalidation as in ``safe_get``; raises ``SSRFError`` on rejected URLs.

    A caller-supplied ``session`` is reused and never closed; with ``stream=True`` the caller closes the response."""
    check = _preflight(url, trust, deadline)
    owned = session is None
    if not owned and deadline is not None:
        # An abandoned worker would keep using a session the caller goes on to reuse.
        raise ValueError("deadline cannot be combined with a caller-supplied session")
    if custom_headers and not owned and not isinstance(session, _RevalidatingSession):
        # Only the revalidating session drops custom headers on a cross-origin redirect.
        raise ValueError("custom_headers need a session from new_revalidating_session")
    if owned:
        session = _RevalidatingSession(trust, max_redirects)
    headers = merge_headers(headers, custom_headers)
    return _send(session, owned, stream, timeout, deadline, _track_sensitive(lambda t: session.request(
        method, url, timeout=t, data=data, json=json, files=files, headers=headers, stream=stream),
        custom_headers or ()), url, check)


def safe_post(url: str, trust: URLTrust, *, max_redirects: int = HTTP_MAX_REDIRECTS_API,
              timeout: float = HTTP_TIMEOUT_FETCH, data=None, json=None, files=None, headers: dict | None = None,
              stream: bool = False, session: requests.Session | None = None,
              deadline: float | None = None, custom_headers: dict | None = None) -> requests.Response:
    """POST via ``safe_request``."""
    return safe_request('POST', url, trust, max_redirects=max_redirects, timeout=timeout, data=data, json=json,
                        files=files, headers=headers, stream=stream, session=session, deadline=deadline,
                        custom_headers=custom_headers)


def safe_patch(url: str, trust: URLTrust, *, max_redirects: int = HTTP_MAX_REDIRECTS_API,
               timeout: float = HTTP_TIMEOUT_FETCH, data=None, headers: dict | None = None, stream: bool = False,
               session: requests.Session | None = None, deadline: float | None = None) -> requests.Response:
    """PATCH via ``safe_request``."""
    return safe_request('PATCH', url, trust, max_redirects=max_redirects, timeout=timeout, data=data,
                        headers=headers, stream=stream, session=session, deadline=deadline)


def safe_delete(url: str, trust: URLTrust, *, max_redirects: int = HTTP_MAX_REDIRECTS_API,
                timeout: float = HTTP_TIMEOUT_FETCH, headers: dict | None = None, stream: bool = False,
                session: requests.Session | None = None, deadline: float | None = None) -> requests.Response:
    """DELETE via ``safe_request``."""
    return safe_request('DELETE', url, trust, max_redirects=max_redirects, timeout=timeout, headers=headers,
                        stream=stream, session=session, deadline=deadline)
