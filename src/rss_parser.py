"""RSS feed parsing and management."""
import feedparser
import logging
import hashlib
import io
import math
import re
import threading
import time
from functools import lru_cache
from typing import NamedTuple
from audio_processor import get_replacement_duration
from chapter_notes import compose_item_description
from review_links import append_review_links
from server_links import is_server_link
from datetime import datetime, timezone
from email.utils import format_datetime, parsedate_to_datetime
import requests

from urllib.parse import quote, unquote, urlparse

from config import (
    HTTP_MAX_REDIRECTS_FEED, MAX_RSS_BYTES_MIN,
    get_env_backed_int, episode_matches_feed_filters,
)
from defusedxml.common import DefusedXmlException
from defusedxml.ElementTree import fromstring as defused_fromstring

import feed_schedule
import feed_passthrough as fp
from base_url import get_base_url, scoped
import feed_problems
from utils.circuit_breaker import CircuitBreaker, CircuitBreakerOpen
from utils.episode_paths import episode_public_url
from utils.feed_guid import compute_feed_guid
from utils.source_guid import permanent_redirect_target
from utils.text import bound_description, collapse_whitespace, is_timezone_drift, normalize_title_for_match
from utils.time import parse_iso_datetime, parse_iso_utc, parse_timestamp
from utils.url import SSRFError
from user_agent import feed_user_agent
from utils.http import log_ssrf_failure, redact_exc_urls, safe_url_for_log
from utils.safe_http import (
    IncompleteResponseError, ResponseDeadlineError, ResponseTooLargeError, StallBudgetExceeded, feed_trust,
    read_response_capped, safe_get,
)

FEED_FETCH_DEADLINE_S = 60  # total time for one feed fetch, connect through last body byte


_FEED_CONTENT_TYPES = frozenset({
    'application/rss+xml',
    'application/atom+xml',
    'application/xml',
    'text/xml',
    'application/octet-stream',  # common fallback from static hosts
})


def _max_rss_bytes() -> int:
    """Cap on the RSS body size ingested. Default 200 MB covers the largest feeds (3k+ episodes);
    floored at 1 MB so a typo cannot starve feeds. The UI value wins; MINUSPOD_MAX_RSS_BYTES seeds the default.
    """
    return get_env_backed_int('max_rss_bytes', floor=MAX_RSS_BYTES_MIN)


def _read_capped_feed_body(response, url, breaker, probe_token, deadline=None) -> bytes | None:
    """Read a feed body under the size cap and close the response. On an
    oversize or truncated body, record a breaker failure and return None."""
    max_bytes = _max_rss_bytes()
    try:
        return read_response_capped(response, max_bytes, deadline=deadline)
    except ResponseTooLargeError:
        logger.warning("feed_size_cap_exceeded: url=%s max=%d",
                       safe_url_for_log(url), max_bytes)
        breaker.record_failure(token=probe_token)
        return None
    except IncompleteResponseError as e:
        logger.warning("feed_body_truncated: url=%s err=%s",
                       safe_url_for_log(url), redact_exc_urls(e))
        breaker.record_failure(token=probe_token)
        return None
    finally:
        response.close()


def _content_type_looks_like_feed(header_value: str | None) -> bool:
    """Accept anything that plausibly carries RSS / Atom bytes.

    A missing header is allowed (many legacy hosts send none); explicit HTML or binary types are
    rejected so a compromised aggregator cannot feed arbitrary bytes to feedparser.
    """
    if not header_value:
        return True
    main_type = header_value.split(';', 1)[0].strip().lower()
    if not main_type:
        return True
    return main_type in _FEED_CONTENT_TYPES


# Parse-error text that means the document ended mid-structure. feedparser sets
# bozo for benign reasons too (encoding overrides, undeclared namespaces), so
# only these signatures are treated as a truncated body.
_TRUNCATION_MARKERS = (
    'no element found',
    'unclosed token',
    'unexpected end of data',
    'unexpected end of file',
    # A body cut mid-character leaves a partial multibyte sequence, which
    # expat reports as an invalid token rather than a missing element.
    'not well-formed (invalid token)',
    # A body cut inside a CDATA block reports this instead of a missing element.
    'unclosed cdata section',
)


def _is_truncation_error(exc) -> bool:
    """True when a feedparser bozo_exception indicates a cut-off document."""
    if exc is None:
        return False
    return any(marker in str(exc).lower() for marker in _TRUNCATION_MARKERS)


_ROOT_CLOSE = re.compile(r'</(?:rss|feed|rdf:RDF)\s*>\s*$', re.IGNORECASE)
_ITEM_CLOSE = re.compile(r'</item\s*>')
_ENTRY_CLOSE = re.compile(r'</entry\s*>')
_RDF_ROOT = re.compile(r'<((?:[\w.-]+:)?RDF)[\s>]')
# Complete sections, or an unterminated trailing one that runs to the end of the body.
_CDATA_SECTION = re.compile(r'<!\[CDATA\[.*?(?:\]\]>|\Z)', re.DOTALL)


def _has_forbidden_construct(header_bytes, log: bool = True) -> bool:
    """True when the first 64 KB carries a DOCTYPE or ENTITY; logs it unless log is False."""
    # 64 KB is cheap to lowercase and catches feeds with long comment or iTunes blocks
    # before the DOCTYPE that a 4 KB window missed.
    header = header_bytes[:65536].lower()
    if b'<!doctype' not in header and b'<!entity' not in header:
        return False
    if log:
        construct = 'DOCTYPE' if b'<!doctype' in header else 'ENTITY'
        logger.warning(
            "XML forbidden construct in feed: %s",
            construct,
            extra={'event': 'xml_forbidden_construct', 'construct': construct},
        )
    return True


logger = logging.getLogger(__name__)

# Per-host circuit breakers for upstream RSS feed fetching.
# Keyed by hostname so one failing server doesn't block unrelated feeds.
# Grows one entry per unique host; acceptable since podcast count is bounded.
_rss_circuit_breakers: dict[str, CircuitBreaker] = {}


def _get_rss_circuit_breaker(url: str) -> CircuitBreaker:
    """Get or create a circuit breaker for the given URL's host."""
    host = urlparse(url).hostname or url
    if host not in _rss_circuit_breakers:
        _rss_circuit_breakers[host] = CircuitBreaker(
            f"rss-{host}", failure_threshold=5, recovery_timeout=60
        )
    return _rss_circuit_breakers[host]


# Last logged suppressed-item count per feed; per process, cleared when it outgrows the cap.
_SUPPRESSED_LAST_COUNT_MAX = 1024
_suppressed_last_count: dict[str, int] = {}
_suppressed_lock = threading.Lock()


def _log_suppressed_upstream(slug: str, count: int) -> None:
    """Log the suppressed-duplicates count at INFO only when it changed for this feed."""
    with _suppressed_lock:
        if count == _suppressed_last_count.get(slug, 0):
            return
        if count:
            if len(_suppressed_last_count) >= _SUPPRESSED_LAST_COUNT_MAX and slug not in _suppressed_last_count:
                _suppressed_last_count.clear()
            _suppressed_last_count[slug] = count
        else:
            _suppressed_last_count.pop(slug, None)
    if count:
        logger.info(
            "[%s] Suppressed %d upstream item(s) duplicating an already-included "
            "processed episode by title and date", slug, count)


# Hosts whose gzip stream failed to decode. The plain retry recovers the body,
# so ask this URL for identity encoding up front until the TTL expires rather
# than transferring a multi-MB feed twice every cycle.
_GZIP_BROKEN_TTL_SECONDS = 3600
_gzip_broken_until: dict[str, float] = {}
_gzip_broken_lock = threading.Lock()


def _gzip_is_broken(url: str) -> bool:
    """True while this URL is known to serve an undecodable gzip stream."""
    with _gzip_broken_lock:
        until = _gzip_broken_until.get(url)
        if until is None:
            return False
        if time.monotonic() >= until:
            del _gzip_broken_until[url]
            return False
        return True


def _mark_gzip_broken(url: str) -> None:
    with _gzip_broken_lock:
        _gzip_broken_until[url] = time.monotonic() + _GZIP_BROKEN_TTL_SECONDS


def _identity_headers(url: str, headers: dict) -> dict:
    """Add Accept-Encoding: identity when this URL's gzip is known broken."""
    if not _gzip_is_broken(url):
        return headers
    return {**headers, 'Accept-Encoding': 'identity'}


_PODCAST_NS_CANONICAL = fp.PODCAST_NS_CANONICAL

_sanitize_feed_html = fp.sanitize_feed_html


# Dropped before re-encoding an already-decoded body; see find_channel_element.
_XML_ENCODING_DECL = re.compile(r'<\?xml[^>]*?\?>', re.IGNORECASE)

# Self-closing is only safe on these; HTML ignores the solidus elsewhere.
_HTML_VOID_ELEMENTS = frozenset({
    'area', 'base', 'br', 'col', 'embed', 'hr', 'img', 'input',
    'link', 'meta', 'param', 'source', 'track', 'wbr',
})

_SY_NS_PREFIX = "{http://purl.org/rss/1.0/modules/syndication/}"
_ITUNES_NS = fp.ITUNES_NS
_CONTENT_NS = fp.CONTENT_NS


@lru_cache(maxsize=32)
def _sanitized_collapsed(text) -> str:
    """Whitespace-collapsed sanitized text, cached so each description is sanitized once."""
    return collapse_whitespace(_sanitize_feed_html(text))


class RawItem(NamedTuple):
    """One raw <item>: matching keys, transcripts and the first non-blank text elements."""
    transcripts: list
    guid: str | None
    enclosure_url: str | None
    description: object
    content: object
    itunes_summary: object
    guid_is_permalink: str | None = None
    extras: tuple = ()


_RAW_ITEM_FIELD_TAGS = {
    'description': 'description',
    '{' + _CONTENT_NS + '}encoded': 'content',
    '{' + _ITUNES_NS + '}summary': 'itunes_summary',
}
# Keeps directories from indexing the feed and stops app-side matching to the public show.
ITUNES_BLOCK_LINE = '<itunes:block>Yes</itunes:block>'

def _is_podcast_element(elem) -> bool:
    """True if elem belongs to the Podcast Namespace (either URI variant)."""
    tag = getattr(elem, "tag", "")
    if not isinstance(tag, str) or not tag.startswith("{"):
        return False
    end = tag.find("}")
    if end == -1:
        return False
    return fp.canonical_uri(tag[1:end]) == _PODCAST_NS_CANONICAL


def _podcast_localname(elem) -> str:
    """Return the local name of a {ns}local element, or the raw tag if unnamespaced."""
    tag = getattr(elem, "tag", "")
    if not isinstance(tag, str) or not tag.startswith("{"):
        return tag
    end = tag.find("}")
    return tag[end + 1:] if end != -1 else tag


# Preference order for picking one podcast:transcript tag among several
# (2.98.0 transcript differential). Compared case-insensitively.
_TRANSCRIPT_TYPE_PRIORITY = (
    'text/vtt', 'application/srt', 'application/x-subrip',
    'application/json', 'text/plain', 'text/html',
)


def _best_upstream_transcript_tag(tags):
    """Pick the (url, lowercased type) with the best type rank; http(s) only."""
    best = None
    best_rank = len(_TRANSCRIPT_TYPE_PRIORITY)
    for url, raw_type in tags:
        if not url or urlparse(url).scheme not in ('http', 'https'):
            continue
        norm_type = (raw_type or '').strip().lower()
        try:
            rank = _TRANSCRIPT_TYPE_PRIORITY.index(norm_type)
        except ValueError:
            rank = len(_TRANSCRIPT_TYPE_PRIORITY)
        if best is None or rank < best_rank:
            best = (url, norm_type or None)
            best_rank = rank
    return best


RSS_RENDER_VERSION = 11

_EPISODE_TYPES = frozenset({'full', 'bonus', 'trailer'})


def normalize_episode_type(raw) -> str | None:
    """Lowercased itunes:episodeType when it is full, bonus or trailer, else None."""
    value = str(raw or '').strip().lower()
    return value if value in _EPISODE_TYPES else None


def episode_type_line(raw) -> str | None:
    """The item <itunes:episodeType> line for a valid type, else None; the value is whitelisted so needs no escaping."""
    episode_type = normalize_episode_type(raw)
    return f'  <itunes:episodeType>{episode_type}</itunes:episodeType>' if episode_type else None


def normalize_season_number(raw) -> int | None:
    """A positive integer season, else None."""
    try:
        value = int(str(raw or '').strip())
    except ValueError:
        return None
    return value if value > 0 else None


def normalize_explicit(raw) -> str | None:
    """Lowercased itunes:explicit when it is true, false, yes or no, else None."""
    value = str(raw or '').strip().lower()
    return value if value in ('true', 'false', 'yes', 'no') else None


def explicit_line(raw) -> str | None:
    """The item <itunes:explicit> line for a true/false/yes/no value, else None."""
    value = normalize_explicit(raw)
    return f'  <itunes:explicit>{value}</itunes:explicit>' if value else None


def item_body_html(raw, *, slug, episode_id, cuts, notes, replacement_duration,
                   review_links, processing_summary: str | None) -> str:
    """Compose an item body: description, chapter notes, review links, then the processing summary."""
    html = compose_item_description(raw, cuts, notes, replacement_duration=replacement_duration)
    if review_links:
        html = append_review_links(html, slug, episode_id)
    if processing_summary:
        html = '\n\n'.join(part for part in (html, processing_summary) if part)
    return html


def content_encoded_line(raw, *, slug, episode_id, cuts, notes, replacement_duration,
                         review_links, processing_summary: str | None) -> str:
    """Build the item <content:encoded> line, or '' when there is no content."""
    if not raw:
        return ''
    html = item_body_html(
        _sanitize_feed_html(raw), slug=slug, episode_id=episode_id, cuts=cuts, notes=notes,
        replacement_duration=replacement_duration, review_links=review_links,
        processing_summary=processing_summary)
    return f'  <content:encoded><![CDATA[{RSSParser._escape_cdata(html)}]]></content:encoded>'
_RENDER_VERSION_RE = re.compile(r'<!-- minuspod-rss-render-version:(\d+) -->')
# Only the server-written prologue is trusted: XML declaration, version comment, then the marker.
_LEGACY_PROLOGUE = r'\A<\?xml[^>]*\?>\s*<!-- minuspod-rss-render-version:\d+ -->\s*'
_LEGACY_PROLOGUE_RE = re.compile(_LEGACY_PROLOGUE)
_PROLOGUE_RE = re.compile(
    _LEGACY_PROLOGUE + r'(?P<marker><!-- minuspod-rss-render: base=(?P<base>\S+) key=(?P<key>none|[0-9a-f]{16})(?P<mode> mode=direct)? -->)\s*')


# The salt is fixed on purpose: every worker and every restart must compute the same fingerprint.
_KEY_STATE_SALT = b'minuspod-feed-key-state'
_KEY_STATE_ITERATIONS = 100_000


@lru_cache(maxsize=8)
def _key_fingerprint(key: str) -> str:
    return hashlib.pbkdf2_hmac('sha256', key.encode(), _KEY_STATE_SALT, _KEY_STATE_ITERATIONS).hex()[:16]


def feed_key_id(key: str | None) -> str:
    """A short fingerprint of the feed auth key, or 'none'; names the key state without holding the key."""
    return _key_fingerprint(key) if key else 'none'


def render_marker(base_url: str, feed_auth_key: str | None, direct: bool = False) -> str:
    """The comment stating the base address, key state and mode a feed was rendered with; the only thing read back for them."""
    base = quote(base_url.rstrip('/'), safe=':/').replace('-', '%2D')
    return f'<!-- minuspod-rss-render: base={base} key={feed_key_id(feed_auth_key)}{" mode=direct" if direct else ""} -->'


def extract_cached_base_url(cached_rss: str) -> str | None:
    """The base address a cached feed was rendered with, from its prologue marker only; None without one.

    serve_rss compares it to the current base (issue #193). Anything else in the feed never counts.
    """
    m = _PROLOGUE_RE.match(cached_rss)
    return unquote(m.group('base')) if m else None


def extract_cached_direct(cached_rss: str) -> bool:
    """True when the prologue marker says the feed was rendered in direct mode; an unmarked or plain marker is standard."""
    m = _PROLOGUE_RE.match(cached_rss)
    return bool(m and m.group('mode'))


def with_render_marker(rss: str, base_url: str, feed_auth_key: str | None) -> str | None:
    """The feed with its prologue marker set to this base and key state, added if absent; None without a server prologue.

    The render mode is the document's own, so an existing marker keeps it and a new one is standard.
    """
    found = _PROLOGUE_RE.match(rss)
    marker = render_marker(base_url, feed_auth_key, bool(found and found.group('mode')))
    if found:
        return rss[:found.start('marker')] + marker + rss[found.end('marker'):]
    legacy = _LEGACY_PROLOGUE_RE.match(rss)
    return rss[:legacy.end()] + marker + '\n' + rss[legacy.end():] if legacy else None


def strip_render_marker(rss: str) -> str:
    """The feed without its marker, for a copy that must not name the local address."""
    m = _PROLOGUE_RE.match(rss)
    return rss[:m.start('marker')] + rss[m.end():] if m else rss


def extract_cached_render_version(cached_rss: str) -> int | None:
    """Return the renderer version embedded in a cached RSS document."""
    m = _RENDER_VERSION_RE.search(cached_rss)
    return int(m.group(1)) if m else None


def extract_cached_feed_key_id(cached_rss: str) -> str | None:
    """The key fingerprint a cached feed was rendered with ('none' for no key), from its prologue marker only.

    serve_rss compares it to feed_key_id(active key) so enabling, disabling or rotating the key re-renders the feed.
    """
    m = _PROLOGUE_RE.match(cached_rss)
    return m.group('key') if m else None


def effective_channel_text(override, source, *, sanitize=False):
    """Stripped override when non-blank (sanitized on request), else the source."""
    text = (override or '').strip()
    if not text:
        return source
    return _sanitize_feed_html(text) if sanitize else text




def _note_response_meta(response, meta, url=None):
    """Record status, the response headers the refresh scheduler reads and where permanent redirects led."""
    headers = response.headers
    permanent = permanent_redirect_target(
        url, getattr(response, 'history', None) or [], getattr(response, 'url', None) or url) if url else None
    if permanent and permanent != url:
        meta['permanent_url'] = permanent
    meta.update(
        status=response.status_code,
        max_age=feed_schedule.parse_cache_control_max_age(headers.get('Cache-Control')),
        retry_after=headers.get('Retry-After'))


def _note_exception_meta(exc, meta):
    """Record the failure class; a response on the exception also carries its Retry-After."""
    kind, detail = feed_problems.classify_exception(exc)
    meta.update(kind=kind, detail=detail)
    response = getattr(exc, 'response', None)
    if response is not None:
        meta.update(status=response.status_code, retry_after=response.headers.get('Retry-After'))
        marker = response.headers.get(feed_problems.RELAY_HEADER)
        if marker:
            meta['relay'] = marker


def _log_fetch_failure(label, url, exc, breaker, probe_token, suffix='', meta=None):
    """Log a failed feed fetch; a relay-marked answer is the relay speaking, not a host failure."""
    if meta is None:
        meta = {}
        _note_exception_meta(exc, meta)
    marker = meta.get('relay')
    if not marker:
        logger.warning(f"{label} from {safe_url_for_log(url)}{suffix}: {redact_exc_urls(exc)}")
        breaker.record_failure(token=probe_token)
        return
    # Released, not recorded as success: the relay answered but the host's other feeds may still be failing
    breaker.release_probe(probe_token)
    if marker == feed_problems.RELAY_OFFLINE:
        wait = feed_schedule.retry_after_seconds(meta.get('retry_after'))
        logger.info("Feed source is offline behind the relay at %s%s",
                    safe_url_for_log(url), f"; retry after {wait}s" if wait else "")
    else:
        logger.warning("Relay at %s answered %s (%s)", safe_url_for_log(url), meta.get('status'), marker)


class RSSParser:
    def __init__(self, base_url: str = None):
        self._explicit_base_url = base_url
        self.base_url = base_url or get_base_url()

    def _resolved_base_url(self) -> str:
        """The explicit constructor URL, else the effective one; never stored on the shared parser (#193)."""
        if getattr(self, '_explicit_base_url', None) is not None:
            return self._explicit_base_url
        return get_base_url()

    def _is_own_url(self, url, slug: str) -> bool:
        """True for a publisher value that is exactly a link the renderer writes for this feed; the renderer drops it, so every such link in a feed is its own.

        Any other URL under this server's address, such as images it hosts elsewhere on the domain, is kept.
        """
        return isinstance(url, str) and is_server_link(url, self._resolved_base_url().rstrip('/') + '/', slug)

    @staticmethod
    def _skip_for_capacity(url, exc, breaker, probe_token, meta=None):
        """A local stall budget refusal: no breaker failure, and meta flags it so the refresh counts no feed failure."""
        breaker.release_probe(probe_token)
        logger.info(f"Feed fetch skipped, host has stalled requests: {safe_url_for_log(url)}: {exc}")
        if meta is not None:
            meta.update(kind='connection', detail='Skipped while earlier requests to this host are stalled', capacity_skip=True)
        return None

    def fetch_feed(self, url: str, timeout: int = 30, podcast=None) -> str | None:
        """Fetch RSS feed from URL. Pass podcast to honor its feed UA override."""
        breaker = _get_rss_circuit_breaker(url)
        probe_token = None
        try:
            probe_token = breaker.check()
        except CircuitBreakerOpen as e:
            logger.debug(f"RSS fetch skipped: {redact_exc_urls(e)}")
            return None

        deadline = time.monotonic() + FEED_FETCH_DEADLINE_S
        try:
            logger.info(f"Fetching RSS feed from: {safe_url_for_log(url)}")
            # Some feed hosts (e.g. feeds.podcastindex.org) 403 the default python-requests UA.
            response = safe_get(
                url,
                trust=feed_trust(podcast),
                timeout=timeout,
                max_redirects=HTTP_MAX_REDIRECTS_FEED,
                stream=True,
                headers=_identity_headers(url, {'User-Agent': feed_user_agent(podcast)}),
                deadline=deadline,
            )
            try:
                response.raise_for_status()
                if not _content_type_looks_like_feed(response.headers.get('Content-Type')):
                    logger.warning(
                        "RSS fetch rejected on content-type: url=%s content_type=%r",
                        safe_url_for_log(url), response.headers.get('Content-Type'),
                    )
                    breaker.record_failure(token=probe_token)
                    return None
                body = _read_capped_feed_body(response, url, breaker, probe_token, deadline)
                if body is None:
                    return None
                logger.info(f"Successfully fetched RSS feed, size: {len(body)} bytes")
                breaker.record_success(token=probe_token)
                return body.decode('utf-8', errors='replace')
            finally:
                response.close()
        except SSRFError as e:
            breaker.release_probe(probe_token)
            log_ssrf_failure(logger, 'fetch_feed', e, url)
            return None
        except requests.exceptions.ContentDecodingError as e:
            # Some servers claim gzip encoding but send malformed data
            # Retry without accepting compressed responses
            _mark_gzip_broken(url)
            logger.warning(
                "Gzip decompression failed, retrying without compression: "
                "url=%s err=%s", safe_url_for_log(url), redact_exc_urls(e))
            try:
                response = safe_get(
                    url,
                    trust=feed_trust(podcast),
                    timeout=timeout,
                    max_redirects=HTTP_MAX_REDIRECTS_FEED,
                    stream=True,
                    headers={
                        'Accept-Encoding': 'identity',
                        'User-Agent': feed_user_agent(podcast),
                    },
                    deadline=deadline,
                )
                response.raise_for_status()
                body = _read_capped_feed_body(response, url, breaker, probe_token, deadline)
                if body is None:
                    return None
                logger.info(
                    "Identity retry after gzip failure: url=%s bytes=%d content_length=%s "
                    "transfer_encoding=%s content_encoding=%s",
                    safe_url_for_log(url), len(body),
                    response.headers.get('Content-Length') or 'none',
                    response.headers.get('Transfer-Encoding') or 'none',
                    response.headers.get('Content-Encoding') or 'none')
                breaker.record_success(token=probe_token)
                return body.decode('utf-8', errors='replace')
            except StallBudgetExceeded as retry_e:
                self._skip_for_capacity(url, retry_e, breaker, probe_token)
                return None
            except (requests.RequestException, ResponseDeadlineError, SSRFError) as retry_e:
                _log_fetch_failure('Failed to fetch RSS feed', url, retry_e, breaker, probe_token, ' (retry)')
                return None
        except StallBudgetExceeded as e:
            self._skip_for_capacity(url, e, breaker, probe_token)
            return None
        except (requests.RequestException, ResponseDeadlineError) as e:
            _log_fetch_failure('Failed to fetch RSS feed', url, e, breaker, probe_token)
            return None

    def fetch_feed_conditional(self, url: str, etag: str = None,
                               last_modified: str = None, timeout: int = 30,
                               podcast=None, meta: dict | None = None, bypass_breaker: bool = False,
                               deadline_seconds: float | None = None):
        """Fetch RSS feed with conditional GET support.

        Sends If-None-Match / If-Modified-Since to skip unchanged feeds. etag and last_modified are
        the previously received header values; podcast supplies its feed UA override, if any.

        meta, when given, is cleared and filled with this fetch's status, max-age, Retry-After and failure class.
        bypass_breaker: an explicit user refresh takes one probe through an open host breaker.
        deadline_seconds: a shorter total time for the fetch, connect through the last body byte, than FEED_FETCH_DEADLINE_S.
        A device-added feed's blocked target is logged without its resolved address.

        Returns (content, new_etag, new_last_modified); on 304 (None, etag, last_modified);
        on error (None, None, None).
        """
        meta = {} if meta is None else meta
        meta.clear()
        headers = _identity_headers(url, {'User-Agent': feed_user_agent(podcast)})
        if etag:
            headers['If-None-Match'] = etag
        if last_modified:
            headers['If-Modified-Since'] = last_modified

        breaker = _get_rss_circuit_breaker(url)
        probe_token = None
        try:
            probe_token = breaker.check(force=bypass_breaker)
        except CircuitBreakerOpen as e:
            logger.debug(f"RSS conditional fetch skipped: {redact_exc_urls(e)}")
            meta.update(kind='connection', detail='Paused after repeated failures')
            return None, None, None

        deadline = time.monotonic() + min(deadline_seconds or FEED_FETCH_DEADLINE_S, FEED_FETCH_DEADLINE_S)
        try:
            response = safe_get(
                url,
                trust=feed_trust(podcast),
                timeout=timeout,
                max_redirects=HTTP_MAX_REDIRECTS_FEED,
                stream=True,
                headers=headers,
                deadline=deadline,
            )

            _note_response_meta(response, meta, url)
            if response.status_code == 304:
                logger.debug(f"Feed not modified (304): {safe_url_for_log(url)}")
                breaker.record_success(token=probe_token)
                response.close()
                return None, etag, last_modified

            response.raise_for_status()
            if not _content_type_looks_like_feed(response.headers.get('Content-Type')):
                logger.warning(
                    "RSS conditional fetch rejected on content-type: url=%s content_type=%r",
                    safe_url_for_log(url), response.headers.get('Content-Type'),
                )
                response.close()
                breaker.record_failure(token=probe_token)
                meta.update(kind='not_feed', detail='Response was not a feed')
                return None, None, None

            new_etag = response.headers.get('ETag')
            new_last_modified = response.headers.get('Last-Modified')

            body = _read_capped_feed_body(response, url, breaker, probe_token, deadline)
            if body is None:
                meta.update(kind='not_feed', detail='Response too large')
                return None, None, None

            logger.debug(f"Fetched RSS feed, size: {len(body)} bytes")
            breaker.record_success(token=probe_token)
            return body.decode('utf-8', errors='replace'), new_etag, new_last_modified

        except SSRFError as e:
            breaker.release_probe(probe_token)
            _note_exception_meta(e, meta)
            log_ssrf_failure(logger, 'fetch_feed_conditional', e, url, with_reason=not (podcast or {}).get('device_added'))
            return None, None, None

        except requests.exceptions.ContentDecodingError as e:
            # Retry without accepting compressed responses
            _mark_gzip_broken(url)
            logger.warning(
                "Gzip decompression failed, retrying: url=%s err=%s",
                safe_url_for_log(url), redact_exc_urls(e))
            try:
                response = safe_get(
                    url,
                    trust=feed_trust(podcast),
                    timeout=timeout,
                    max_redirects=HTTP_MAX_REDIRECTS_FEED,
                    stream=True,
                    headers={**headers, 'Accept-Encoding': 'identity'},
                    deadline=deadline,
                )
                _note_response_meta(response, meta, url)
                if response.status_code == 304:
                    breaker.record_success(token=probe_token)
                    response.close()
                    return None, etag, last_modified
                response.raise_for_status()
                new_etag = response.headers.get('ETag')
                new_last_modified = response.headers.get('Last-Modified')
                body = _read_capped_feed_body(response, url, breaker, probe_token, deadline)
                if body is None:
                    return None, None, None
                logger.info(
                    "Identity retry after gzip failure: url=%s bytes=%d content_length=%s "
                    "transfer_encoding=%s content_encoding=%s",
                    safe_url_for_log(url), len(body),
                    response.headers.get('Content-Length') or 'none',
                    response.headers.get('Transfer-Encoding') or 'none',
                    response.headers.get('Content-Encoding') or 'none')
                breaker.record_success(token=probe_token)
                return (
                    body.decode('utf-8', errors='replace'),
                    new_etag,
                    new_last_modified,
                )
            except StallBudgetExceeded as retry_e:
                self._skip_for_capacity(url, retry_e, breaker, probe_token, meta)
                return None, None, None
            except (SSRFError, requests.RequestException, ResponseDeadlineError) as retry_e:
                _note_exception_meta(retry_e, meta)
                _log_fetch_failure('Conditional fetch failed', url, retry_e, breaker, probe_token, ' (retry)', meta)
                return None, None, None

        except StallBudgetExceeded as e:
            self._skip_for_capacity(url, e, breaker, probe_token, meta)
            return None, None, None
        except (requests.RequestException, ResponseDeadlineError) as e:
            _note_exception_meta(e, meta)
            _log_fetch_failure('Conditional fetch failed', url, e, breaker, probe_token, meta=meta)
            return None, None, None

    def parse_feed(self, feed_content: str, source: str = None) -> dict:
        """Parse RSS feed content.

        XXE defence: ``defusedxml.defuse_stdlib()`` blocks DOCTYPE / ENTITY at parse time, but
        feedparser swallows the typed exception as a generic SAXParseException('syntax error').
        So the raw bytes are pre-scanned for those markers and the structured
        ``xml_forbidden_construct`` event is emitted before feedparser runs.
        """
        try:
            # Normalise to bytes for the pre-scan; feedparser accepts either.
            if isinstance(feed_content, str):
                header_bytes = feed_content.encode('utf-8', errors='ignore')
            else:
                header_bytes = feed_content
            if _has_forbidden_construct(header_bytes):
                return None

            # A file-like object stops feedparser treating the body as a URL or path to open.
            feed = feedparser.parse(io.BytesIO(header_bytes))
            if feed.bozo:
                truncated = _is_truncation_error(feed.bozo_exception)
                # Named: a malformed body correlates with the gzip retry above,
                # and without the feed there is no way to tie the two together.
                # A truncation is reported once by the refresh, so it stays at INFO here.
                logger.log(logging.INFO if truncated else logging.WARNING,
                           "RSS parse warning: source=%s bytes=%d err=%s",
                           source or 'unknown', len(feed_content or ''),
                           feed.bozo_exception)
                if truncated:
                    # A document that ends mid-element parses to a short entry
                    # list. Accepting it would drop every episode past the cut,
                    # so fail the parse and keep the stored episodes instead.
                    logger.info(
                        "feed_document_truncated: source=%s bytes=%d entries=%d",
                        source or 'unknown', len(feed_content or ''),
                        len(feed.entries),
                    )
                    return None

            logger.debug(f"Parsed RSS feed: {feed.feed.get('title', 'Unknown')} with {len(feed.entries)} entries")
            return feed
        except Exception as e:
            logger.error(f"Failed to parse RSS feed: {e}")
            return None

    def parse_truncated_feed(self, feed_content, source: str = None):
        """(feed, document) of a truncated body's complete leading items, else None."""
        try:
            # Same bytes parse_feed hands feedparser: a str as UTF-8, bytes untouched (latin-1 is lossless).
            if isinstance(feed_content, bytes):
                text, codec = feed_content.decode('latin-1'), 'latin-1'
            else:
                text, codec = feed_content, 'utf-8'
            if not text:
                return None
            # Closing tags inside CDATA are show notes, not structure.
            masked = _CDATA_SECTION.sub(lambda m: ' ' * len(m.group()), text)
            if _ROOT_CLOSE.search(masked):
                return None
            # parse_feed already logged a forbidden construct for this body.
            if _has_forbidden_construct(text[:65536].encode(codec, errors='ignore'), log=False):
                return None
            rdf = _RDF_ROOT.search(masked[:65536])
            ends = [m.end() for m in _ITEM_CLOSE.finditer(masked)]
            closer = '</channel></rss>'
            if rdf:
                closer = f'</{rdf.group(1)}>'
            if not ends:
                ends = [m.end() for m in _ENTRY_CLOSE.finditer(masked)]
                closer = '</feed>'
            if not ends:
                return None
            # The cut-off last entry can lack its guid or enclosure, so keep only closed items.
            document = text[:ends[-1]] + closer
            payload = document.encode(codec)
            feed = feedparser.parse(io.BytesIO(payload))
            # Anything the masking missed (a comment, say) leaves a count mismatch or a malformed prefix.
            if _is_truncation_error(feed.get('bozo_exception')) or len(feed.entries) != len(ends):
                return None
            return feed, (payload if isinstance(feed_content, bytes) else document)
        except Exception as e:
            logger.error("Failed to parse truncated RSS feed: source=%s err=%s", source or 'unknown', e)
            return None

    @staticmethod
    def extract_podping_declaration(feed_content, channel=None) -> dict:
        """Channel-level ``<podcast:podping>`` declaration.

        ``usesPodping="false"`` opts the feed out; each nested ``<podcast:hiveAccount account="...">``
        names an account allowed to podping it. uses_podping is None when the tag is absent
        (the common case, meaning "unknown").
        """
        unknown = {'uses_podping': None, 'hive_accounts': []}
        if not feed_content and channel is None:
            return unknown

        if channel is None:
            try:
                payload = (feed_content.encode('utf-8')
                           if isinstance(feed_content, str) else feed_content)
                root = defused_fromstring(payload)
            except Exception as e:
                logger.debug("Podping declaration parse failed (%s)", type(e).__name__)
                return unknown
            for child in list(root) if root is not None else []:
                tag = getattr(child, 'tag', '')
                if isinstance(tag, str) and (tag == 'channel' or tag.endswith('}channel')):
                    channel = child
                    break
            if channel is None:
                return unknown

        for elem in channel:
            if not _is_podcast_element(elem) or _podcast_localname(elem) != 'podping':
                continue
            raw = (elem.get('usesPodping') or '').strip().lower()
            uses = True if not raw else raw in ('true', '1', 'yes')
            accounts = []
            for child in elem:
                if not _is_podcast_element(child):
                    continue
                if _podcast_localname(child) != 'hiveAccount':
                    continue
                name = (child.get('account') or '').strip().lower()
                if name and name not in accounts:
                    accounts.append(name)
            return {'uses_podping': uses, 'hive_accounts': accounts}

        return unknown

    @staticmethod
    def extract_source_identity(channel) -> dict:
        """Channel-level declared podcast:guid, moved-feed URL, itunes:block and generator, read from the parsed channel."""
        found = {'declared_guid': None, 'moved_url': None, 'blocked': False, 'generator': None}
        if channel is None:
            return found
        itunes = '{' + _ITUNES_NS + '}'
        for child in channel:
            tag = child.tag if isinstance(child.tag, str) else ''
            text = (child.text or '').strip()
            if _is_podcast_element(child) and _podcast_localname(child) == 'guid':
                found['declared_guid'] = found['declared_guid'] or text
            elif tag == itunes + 'new-feed-url':
                found['moved_url'] = found['moved_url'] or text
            elif tag == itunes + 'block':
                found['blocked'] = found['blocked'] or text.lower() == 'yes'
            elif tag == 'generator':
                found['generator'] = found['generator'] or text
        return found

    @staticmethod
    def extract_update_hints(channel) -> dict:
        """Channel publish-rate hints, ``{'period_seconds': int|None, 'complete': bool}``, from
        podcast:updateFrequency and sy:*; malformed values are ignored."""
        hints = {'period_seconds': None, 'complete': False}
        if channel is None:
            return hints
        sy = {}
        for elem in channel:
            tag = getattr(elem, 'tag', '')
            if not isinstance(tag, str):
                continue
            if _is_podcast_element(elem) and _podcast_localname(elem) == 'updateFrequency':
                if (elem.get('complete') or '').strip().lower() in ('true', '1', 'yes'):
                    hints['complete'] = True
                period = feed_schedule.parse_rrule_period_seconds(elem.get('rrule'))
                if period and hints['period_seconds'] is None:
                    hints['period_seconds'] = period
            elif tag.startswith(_SY_NS_PREFIX):
                sy[tag[len(_SY_NS_PREFIX):]] = (elem.text or '').strip()
        if hints['period_seconds'] is None:
            hints['period_seconds'] = feed_schedule.parse_sy_period_seconds(
                sy.get('updatePeriod'), sy.get('updateFrequency'))
        return hints

    @staticmethod
    def _parse_raw_items(channel):
        """Raw item records (transcripts, guid, enclosure_url, text fields) by position and unambiguous key."""
        positional: list = []
        by_key: dict = {}
        ambiguous_keys: set = set()
        if channel is None:
            return positional, by_key

        for item in channel:
            tag = getattr(item, 'tag', '')
            if not (isinstance(tag, str) and (tag == 'item' or tag.endswith('}item'))):
                continue
            transcripts = []
            guid_text = None
            guid_permalink = None
            extras = []
            enclosure_url = None
            elements = {}
            for elem in item:
                elem_tag = getattr(elem, 'tag', '')
                field = _RAW_ITEM_FIELD_TAGS.get(elem_tag)
                if field and field not in elements and ((elem.text or '').strip() or len(elem)):
                    elements[field] = elem
                if elem_tag == 'guid':
                    guid_text = (elem.text or '').strip()
                    permalink = (elem.get('isPermaLink') or '').strip().lower()
                    guid_permalink = permalink if permalink in ('true', 'false') else None
                elif elem_tag == 'enclosure':
                    enclosure_url = elem.get('url')
                elif _is_podcast_element(elem) and _podcast_localname(elem).lower() == 'transcript':
                    url = elem.get('url')
                    if url:
                        transcripts.append((url, elem.get('type') or ''))
                if isinstance(elem_tag, str) and not fp.is_owned(elem, fp.ITEM_OWNED):
                    extras.append(elem)
            record = RawItem(transcripts, guid_text, enclosure_url, elements.get('description'),
                             elements.get('content'), elements.get('itunes_summary'),
                             guid_permalink, tuple(extras))
            positional.append(record)
            for key in (guid_text, enclosure_url):
                if not key:
                    continue
                if key in ambiguous_keys:
                    continue
                if key in by_key:
                    ambiguous_keys.add(key)
                    del by_key[key]
                else:
                    by_key[key] = record
        return positional, by_key

    @staticmethod
    def _positional_alignment_holds(positional, entries) -> bool:
        """Check raw-item GUIDs and enclosure URLs against feedparser order, not just item count."""
        for raw, entry in zip(positional, entries, strict=True):
            guid_text, enclosure_url = raw.guid, raw.enclosure_url
            entry_guid = entry.get('id') or ''
            entry_enclosure = ''
            for enclosure in entry.get('enclosures', []):
                if 'audio' in enclosure.get('type', ''):
                    entry_enclosure = enclosure.get('href', '')
                    break
            if guid_text and entry_guid and guid_text != entry_guid:
                return False
            if enclosure_url and entry_enclosure and enclosure_url != entry_enclosure:
                return False
        return True

    @staticmethod
    def _match_raw_items(channel, entries) -> list:
        """RawItem per feedparser entry (None when unmatched), by position else unambiguous guid/enclosure key.

        Position wins because duplicate guids defeat keys; keys cover a count mismatch.
        """
        positional, by_key = RSSParser._parse_raw_items(channel)
        if len(positional) == len(entries) and RSSParser._positional_alignment_holds(positional, entries):
            return list(positional)
        records = []
        for entry in entries:
            audio_url = next((e.get('href', '') for e in entry.get('enclosures', [])
                              if 'audio' in e.get('type', '')), '')
            records.append(by_key.get(entry.get('id', '')) or by_key.get(audio_url))
        return records

    @staticmethod
    def find_channel_element(feed_content):
        """The <channel> element from raw feed bytes/str, or None.

        Atom has no <channel>, so None is a normal result, not an error.
        """
        if not feed_content:
            return None
        try:
            if isinstance(feed_content, str):
                # The body was already decoded, so a declared non-UTF-8
                # encoding would make expat decode these bytes twice and
                # mojibake every accented character.
                payload = _XML_ENCODING_DECL.sub(
                    '', feed_content, count=1).encode('utf-8')
            else:
                payload = feed_content
            root = defused_fromstring(payload)
        except Exception:
            return None
        for child in root:
            tag = getattr(child, 'tag', '')
            if isinstance(tag, str) and (tag == 'channel' or tag.endswith('}channel')):
                return fp.unwrap_core_namespace(child)
        return None

    @staticmethod
    def _inner_markup(elem, _depth: int = 0) -> str:
        """Element text with inline child markup preserved.

        ``elem.text`` alone stops at the first child, losing the rest of a
        description written as inline HTML. Depth-capped like the siblings.
        """
        if _depth > 16:
            return ''

        parts = [elem.text or '']
        for child in elem:
            tag = getattr(child, 'tag', '')
            if not isinstance(tag, str):
                continue
            local = tag.split('}', 1)[1] if tag.startswith('{') else tag
            attrs = ''.join(
                f' {name}="{RSSParser._escape_xml(value)}"'
                for name, value in child.attrib.items()
                if not name.startswith('{'))
            inner = RSSParser._inner_markup(child, _depth + 1)
            if inner or local.lower() not in _HTML_VOID_ELEMENTS:
                # HTML ignores the solidus on a non-void tag, so emitting
                # <iframe /> would swallow the rest of the description.
                parts.append(f'<{local}{attrs}>{inner}</{local}>')
            else:
                parts.append(f'<{local}{attrs} />')
            parts.append(child.tail or '')
        return ''.join(parts)

    @staticmethod
    def extract_channel_metadata(feed_content, channel=None) -> dict | None:
        """Channel metadata from the direct <channel> children.

        feedparser flattens <podcast:liveItem> into the channel dict and aliases <description> onto
        <itunes:summary>. None means no <channel> (Atom, RDF) or bad XML; callers fall back per field.
        """
        if channel is None:
            channel = RSSParser.find_channel_element(feed_content)
        if channel is None:
            return None

        itunes_prefix = '{' + _ITUNES_NS + '}'
        plain = ('title', 'description', 'link', 'language', 'managingEditor')
        namespaced = ('summary', 'subtitle', 'author')
        meta: dict = {'categories': []}
        for elem in channel:
            tag = getattr(elem, 'tag', '')
            if not isinstance(tag, str):
                continue
            local = tag[len(itunes_prefix):] if tag.startswith(itunes_prefix) else None
            if local == 'category':
                # The label lives in @text, and subcategories nest one deep.
                for node in (elem, *elem):
                    label = (node.get('text') or '').strip()
                    if label and label not in meta['categories']:
                        meta['categories'].append(label)
                continue
            if tag == 'category':
                label = (elem.text or '').strip()
                if label and label not in meta['categories']:
                    meta['categories'].append(label)
                continue
            if tag in plain:
                key = tag
            elif local in namespaced:
                key = 'itunes_' + local
            else:
                continue
            if key in meta:
                continue
            value = RSSParser._inner_markup(elem).strip()
            if value:
                meta[key] = value
        return meta

    def resolve_channel_fields(self, feed_content, parsed_feed=None, channel=None) -> dict:
        """Channel metadata with the raw <channel> children preferred.

        The one place the raw children are layered over the feedparser dict.
        """
        raw = self.extract_channel_metadata(feed_content, channel=channel) or {}
        fallback = getattr(parsed_feed, 'feed', None) or {}
        return {
            'title': raw.get('title') or fallback.get('title') or '',
            'link': raw.get('link') or fallback.get('link') or '',
            'language': raw.get('language') or fallback.get('language') or '',
            'author': (raw.get('itunes_author') or raw.get('managingEditor')
                       or fallback.get('author') or ''),
            'categories': (raw.get('categories')
                           or self._dedup_category_labels(fallback.get('tags'))),
            # Sanitized because the raw read bypasses feedparser, which
            # stripped scripts and event handlers before this text reached
            # the served feed. The fallback arrives sanitized already.
            'description': (_sanitize_feed_html(self._get_channel_description(raw))
                            or self._get_channel_description(fallback)),
        }

    @staticmethod
    def extract_podcast_artwork_url(feed_content_or_parsed, channel=None) -> list[str]:
        """Ordered channel-level podcast artwork candidate URLs.

        feedparser flattens ``<itunes:image>`` across the document, so ``feed.image.href`` is
        clobbered by the last one (usually a per-episode override); pc20.xml surfaces a 40 MB
        episode GIF instead of the 144x144 channel PNG. This parses the raw XML for direct
        children of ``<channel>`` only, deduped, in preference order so callers can fall back
        on a 404:

          1. ``<itunes:image href="...">``
          2. ``<image><url>``

        Empty when neither exists. Accepts raw bytes/str (preferred) or a feedparser result
        (legacy, at most one candidate, narrow because of the bug above).
        """
        if not feed_content_or_parsed:
            return []

        if channel is not None or isinstance(feed_content_or_parsed, (str, bytes)):
            if channel is None:
                channel = RSSParser.find_channel_element(feed_content_or_parsed)
                if channel is None:
                    return []

            ITUNES_NS_TAGS = (
                '{http://www.itunes.com/dtds/podcast-1.0.dtd}image',
                'itunes:image',
            )
            channel_itunes_image = None
            channel_rss_image = None
            # No early break: both candidates are collected in one pass
            # (the itunes:image tag commonly precedes <image> in channel
            # order, and a caller needs both to build the fallback list).
            for elem in channel:
                tag = getattr(elem, 'tag', '')
                if not isinstance(tag, str):
                    continue
                if channel_itunes_image is None and tag in ITUNES_NS_TAGS:
                    href = elem.get('href') or ''
                    if href.strip():
                        channel_itunes_image = href.strip()
                    continue
                if channel_rss_image is None and (tag == 'image' or tag.endswith('}image')):
                    for sub in elem:
                        sub_tag = getattr(sub, 'tag', '')
                        if isinstance(sub_tag, str) and (sub_tag == 'url' or sub_tag.endswith('}url')):
                            url_text = (sub.text or '').strip()
                            if url_text:
                                channel_rss_image = url_text
                                break
            seen = set()
            candidates = []
            for url in (channel_itunes_image, channel_rss_image):
                if url and url not in seen:
                    seen.add(url)
                    candidates.append(url)
            return candidates

        # Legacy feedparser path (kept narrow; see docstring).
        feed = getattr(feed_content_or_parsed, 'feed', None)
        if feed is None:
            return []
        if hasattr(feed, 'image') and hasattr(feed.image, 'href') and feed.image.href:
            return [feed.image.href]
        if 'itunes_image' in feed:
            href = feed.itunes_image.get('href')
            return [href] if href else []
        return []

    @staticmethod
    def _dedup_category_labels(tags) -> list[str]:
        """Extract term/label strings from a feedparser tags list, order-preserving dedup."""
        labels: list[str] = []
        for t in tags or []:
            label = None
            if isinstance(t, dict):
                label = t.get('term') or t.get('label')
            else:
                label = getattr(t, 'term', None) or getattr(t, 'label', None)
            if label and isinstance(label, str):
                labels.append(label.strip())
        seen = set()
        out: list[str] = []
        for lab in labels:
            if lab not in seen:
                seen.add(lab)
                out.append(lab)
        return out

    def generate_episode_id(self, episode_url: str, guid: str = None) -> str:
        """Generate consistent episode ID from GUID or URL.

        Prefers the RSS GUID, else a URL hash, so CDN tracking parameters in audio URLs
        (e.g. Megaphone's awCollectionId / awEpisodeId) do not change the id.

        MD5 truncated to 12 hex chars is a deduplication id, not a security hash (48 bits gives a
        birthday-collision threshold of ~16M episodes per instance). It is kept rather than moved
        to SHA-256 because changing it would invalidate every existing URL in every subscription.
        The contract is `is_valid_episode_id` in `utils.validation` (`[0-9a-f]{12}`), not the hash.
        """
        if guid and guid.strip():
            clean_guid = guid.strip()
            return hashlib.md5(clean_guid.encode(), usedforsecurity=False).hexdigest()[:12]
        return hashlib.md5(episode_url.encode(), usedforsecurity=False).hexdigest()[:12]

    @scoped
    def modify_feed(self, feed_content: str, slug: str, storage=None,
                    max_episodes: int = 300,
                    extra_episodes: list[dict] | None = None,
                    processed_only: bool = False,
                    processed_episode_ids: set | None = None,
                    parsed_feed=None,
                    title_override: str | None = None,
                    description_override: str | None = None,
                    watermark_artwork: bool = False,
                    feed_auth_key: str | None = None,
                    own_episode_guids: bool = False,
                    hide_filters: dict | None = None,
                    chapter_notes: dict[str, str] | None = None,
                    applied_cuts: dict[str, str] | None = None,
                    review_link_ids: set[str] | None = None,
                    processing_summaries: dict[str, str] | None = None,
                    itunes_block: bool = False,
                    podcasting2_flags: dict[str, tuple[bool, bool]] | None = None,
                    podcast_row: dict | None = None,
                    declared_sizes: dict[str, int] | None = None,
                    direct: bool = False) -> str:
        """Modify RSS feed to use our server URLs.

        Args:
            feed_content: Original RSS feed XML
            slug: Podcast slug
            title_override: When non-empty, replaces the channel title (issue #375); episode titles are unaffected.
            description_override: When non-empty, replaces the channel description.
            storage: Optional Storage instance for checking Podcasting 2.0 assets
            podcast_row: The feed's podcasts row, so the cover token skips a second lookup.
            max_episodes: Max episodes to include in feed (1-500, default 300)
            extra_episodes: Processed episodes from DB to append beyond the cap.
                Each dict must have: episode_id, title, description, published_at,
                new_duration, episode_number.
            processed_only: When True, upstream entries not in processed_episode_ids are dropped
                (issue #181); extra_episodes are unaffected.
            processed_episode_ids: Allow-list of status='processed' episode_ids; required with
                processed_only, ignored otherwise.
            parsed_feed: Optional pre-parsed feedparser object; None re-parses feed_content.
            chapter_notes: {episode_id: chapters_json} to append to
                descriptions (#720); empty or None appends nothing.
            applied_cuts: {episode_id: raw applied_cuts_json} used to shift description timestamps.
            review_link_ids: Episode ids whose descriptions get review and rate links.
            processing_summaries: {episode_id: summary HTML} for episodes whose descriptions get the processing summary.
            itunes_block: Emit itunes:block Yes and drop the upstream value.
            podcasting2_flags: {episode_id: (has_transcript_vtt, has_chapters)}; when given, replaces the per-item storage lookups.
            feed_auth_key: Global feed auth key. When set, enclosure/vtt/chapters URLs carry ``?key=``
                and the badged cover embeds it in the path token (image URLs must end in .jpg; apps
                reject query strings there). Passed explicitly, never stored on self: the module-level
                singleton is shared across refresh worker threads.
            own_episode_guids: When True, item GUIDs are the MinusPod episode ids
                (isPermaLink="false") instead of upstream entry ids (#598), matching DB-appended items.
            hide_filters: Feed filter row (title_skip_action 'hide'); entries it filters, upstream
                and DB-appended, are dropped from the served feed.
            direct: Direct feed: each enclosure keeps the publisher's own URL, type and length.
        """
        feed = (parsed_feed if parsed_feed is not None
                else self.parse_feed(feed_content, source=slug))
        if not feed:
            return feed_content

        # Build modified RSS with Podcasting 2.0 namespace
        lines = []
        lines.append('<?xml version="1.0" encoding="UTF-8"?>')
        lines.append(f'<!-- minuspod-rss-render-version:{RSS_RENDER_VERSION} -->')
        lines.append(render_marker(self._resolved_base_url(), feed_auth_key, direct))
        registry = fp.NamespaceRegistry(feed_content)
        root_index = len(lines)
        lines.append('')
        lines.append('<channel>')

        # Located once and threaded through the metadata / artwork / PC2
        # helpers; None makes each of them re-parse and log for itself.
        channel_elem = self.find_channel_element(feed_content)
        replacement_duration = get_replacement_duration()

        fields = self.resolve_channel_fields(feed_content, parsed_feed=feed,
                                             channel=channel_elem)
        # Per-feed title override (#375): the rename must actually change the
        # channel title subscribers see, not just the DB/UI.
        effective_title = effective_channel_text(title_override, fields['title'])
        channel_link = fields['link']
        lines.append(f'<title>{self._escape_xml(effective_title)}</title>')
        lines.append(f'<link>{self._escape_xml(channel_link)}</link>')
        effective_description = effective_channel_text(
            description_override, fields['description'], sanitize=True)
        lines.append(f'<description><![CDATA[{self._escape_cdata(effective_description)}]]></description>')
        lines.append(f'<language>{self._escape_xml(fields["language"] or "en")}</language>')

        # Pass through RSS + iTunes channel metadata (author, category, explicit, owner, ...);
        # Apple Podcasts and most apps silently drop feeds without it.
        upstream_enclosures = self._upstream_enclosure_urls(channel_elem, feed)
        self._emit_channel_metadata_passthrough(lines, feed_content, channel=channel_elem,
                                                itunes_block=itunes_block, registry=registry,
                                                enclosure_urls=upstream_enclosures)

        # Channel artwork comes from raw XML (feedparser's feed.image.href is corrupted by
        # per-episode overrides); emit both the <image> block and the preferred <itunes:image>.
        artwork_candidates = self.extract_podcast_artwork_url(feed_content, channel=channel_elem)
        artwork_url = next((url for url in artwork_candidates if not self._is_own_url(url, slug)), None)
        # With the watermark on and the cover cached, point the channel image at the badged
        # variant (issue #420) via the podcast-level path; a stable /episodes/ alias still
        # serves apps that cached the old URL. Falls back to upstream when the cover is not cached.
        if watermark_artwork and storage is not None and storage.has_artwork(slug):
            base = f"{self._resolved_base_url()}/{slug}/cover-minuspod"
            # Cache-bust via the path, not a query string: Pocket Casts / Apple require a real image
            # extension, so a "?v=" URL is rejected before fetching. The content-addressed token
            # sits before .jpg (also keeping the Cloudflare .jpg allow rule matching), so apps
            # re-fetch only when the cover or badge changes.
            version = storage.artwork_version(slug, podcast_row)
            # The auth key rides the path token too; both parts are hex, so serving splits on the last hyphen.
            token = '-'.join(p for p in (version, feed_auth_key) if p)
            artwork_url = f"{base}-{token}.jpg" if token else f"{base}.jpg"
        if artwork_url:
            channel_title = effective_title or ''
            lines.append('<image>')
            lines.append(f'  <url>{self._escape_xml(artwork_url)}</url>')
            lines.append(f'  <title>{self._escape_xml(channel_title)}</title>')
            lines.append(f'  <link>{self._escape_xml(channel_link)}</link>')
            lines.append('</image>')
            lines.append(f'<itunes:image href="{self._escape_xml(artwork_url)}" />')

        # Channel-level Podcasting 2.0 tags: minted guid, passthrough of safe
        # upstream tags, ai-content disclosure. See docs/podcasting-2.0.md.
        self._emit_channel_pc2_tags(lines, feed_content, slug, channel=channel_elem, registry=registry,
                                    enclosure_urls=upstream_enclosures)

        # Limit to most recent episodes to keep feed size manageable
        # Pocket Casts and other apps may reject very large feeds (>1MB)
        max_episodes = max(1, min(max_episodes, 500))
        entries = feed.entries[:max_episodes]
        # Matched against the full list: alignment depends on every raw item, not the capped slice.
        raw_items = self._match_raw_items(channel_elem, feed.entries)

        if len(feed.entries) > max_episodes:
            logger.debug(f"[{slug}] Limiting feed from {len(feed.entries)} to {max_episodes} episodes")

        # Process each episode from RSS
        included_episode_ids = set()
        review_link_ids = review_link_ids or set()
        processed_meta = {
            ep.get('episode_id'): ep
            for ep in (extra_episodes or [])
            if ep.get('episode_id')
        }
        # Catch a leftover discovery-layer duplicate by title and date, but
        # not an extra_episode already matched to an upstream entry by id.
        upstream_episode_ids = set()
        for entry in entries:
            for enclosure in entry.get('enclosures', []):
                if 'audio' in enclosure.get('type', ''):
                    upstream_episode_ids.add(
                        self.generate_episode_id(enclosure.get('href', ''), entry.get('id')))
                    break
        db_title_dates: dict[str, list] = {}
        for ep in (extra_episodes or []):
            if ep.get('episode_id') in upstream_episode_ids:
                continue
            pub_dt = parse_iso_utc(ep.get('published_at'))
            title_key = normalize_title_for_match(ep.get('title'))
            if pub_dt and title_key:
                db_title_dates.setdefault(title_key, []).append(pub_dt)
        suppressed_upstream_duplicates = 0
        for entry_index, entry in enumerate(entries):
            episode_url = None
            # Find audio URL in enclosures
            for enclosure in entry.get('enclosures', []):
                if 'audio' in enclosure.get('type', ''):
                    episode_url = enclosure.get('href', '')
                    break

            if not episode_url:
                # Skip entries without audio
                logger.warning(f"Skipping entry without audio: {entry.get('title', 'Unknown')}")
                continue

            episode_id = self.generate_episode_id(episode_url, entry.get('id'))
            if processed_only and episode_id not in (processed_episode_ids or set()):
                continue
            raw_item = raw_items[entry_index]
            raw_description, itunes_summary = self._resolve_item_text(entry, raw_item)
            if episode_matches_feed_filters({
                    'title': entry.get('title'),
                    'description': raw_description,
                    'rss_duration': self._parse_itunes_duration(entry.get('itunes_duration')),
            }, hide_filters):
                continue
            if db_title_dates and self._matches_db_duplicate(entry, db_title_dates):
                suppressed_upstream_duplicates += 1
                continue
            included_episode_ids.add(episode_id)
            modified_url = episode_public_url(self._resolved_base_url(), slug,
                                              episode_id, key=feed_auth_key)

            cuts = (applied_cuts or {}).get(episode_id)
            notes = (chapter_notes or {}).get(episode_id)
            has_links = episode_id in review_link_ids
            summary = (processing_summaries or {}).get(episode_id)
            # feedparser sanitized both at parse time; stored notes are sanitized again because rows are served without re-parsing.
            description = item_body_html(
                raw_description, slug=slug, episode_id=episode_id, cuts=cuts, notes=notes,
                replacement_duration=replacement_duration, review_links=has_links,
                processing_summary=summary)
            lines.append('<item>')
            lines.append(f'  <title>{self._escape_xml(entry.get("title", ""))}</title>')
            lines.append(f'  <description><![CDATA[{self._escape_cdata(description)}]]></description>')
            content_line = content_encoded_line(
                self._resolve_item_content(entry, raw_item, raw_description), slug=slug,
                episode_id=episode_id, cuts=cuts, notes=notes,
                replacement_duration=replacement_duration, review_links=has_links,
                processing_summary=summary)
            if content_line:
                lines.append(content_line)
            if itunes_summary.strip():
                lines.append(f'  <itunes:summary>{self._escape_xml(itunes_summary)}</itunes:summary>')
            lines.append(f'  <link>{self._escape_xml(entry.get("link", ""))}</link>')
            # Per-feed GUID scheme (#598): our stable episode id matches the
            # DB-appended items; otherwise upstream's id passes through.
            if own_episode_guids:
                lines.append(f'  <guid isPermaLink="false">{episode_id}</guid>')
            else:
                permalink = raw_item.guid_is_permalink if raw_item else None
                permalink_attr = f' isPermaLink="{permalink}"' if permalink else ''
                lines.append(f'  <guid{permalink_attr}>{self._escape_xml(entry.get("id", episode_url))}</guid>')
            lines.append(f'  <pubDate>{self._escape_xml(entry.get("published", ""))}</pubDate>')

            # Modified enclosure URL. A processed episode's length is the cut
            # file's stored byte count; an unprocessed one passes through
            # whatever usable length upstream declared, never a guess.
            processed_ep = processed_meta.get(episode_id)
            processed_size = (processed_ep or {}).get('processed_size_bytes')
            if processed_size:
                length_attr = f' length="{int(processed_size)}"'
            else:
                declared_size = (declared_sizes or {}).get(episode_id)
                if declared_size:
                    length_attr = f' length="{int(declared_size)}"'
                else:
                    upstream_length = self._upstream_enclosure_length(enclosure)
                    length_attr = f' length="{upstream_length}"' if upstream_length else ''
            if direct:
                enclosure_type = self._escape_xml(enclosure.get('type') or 'audio/mpeg')
                lines.append(f'  <enclosure url="{self._escape_xml(episode_url)}" type="{enclosure_type}"{length_attr} />')
            else:
                lines.append(f'  <enclosure url="{modified_url}" type="audio/mpeg"{length_attr} />')

            # Processed enclosures need the duration of the served file.
            processed_duration = (processed_ep or {}).get('new_duration')
            try:
                processed_duration = float(processed_duration)
            except (TypeError, ValueError):
                processed_duration = None
            if processed_duration is not None and math.isfinite(processed_duration) and processed_duration > 0:
                lines.append(f'  <itunes:duration>{int(processed_duration)}</itunes:duration>')
            elif 'itunes_duration' in entry:
                rss_seconds = self._parse_itunes_duration(entry.itunes_duration)
                if rss_seconds is not None:
                    lines.append(f'  <itunes:duration>{int(rss_seconds)}</itunes:duration>')

            if 'itunes_explicit' in entry:
                explicit = entry.itunes_explicit
                if explicit and str(explicit).lower() in ('true', 'false', 'yes', 'no'):
                    lines.append(f'  <itunes:explicit>{explicit}</itunes:explicit>')

            # Episode number (itunes:episode)
            if hasattr(entry, 'itunes_episode'):
                try:
                    ep_num = int(str(entry.itunes_episode or '').strip())
                except ValueError:
                    ep_num = -1
                if ep_num >= 0:
                    lines.append(f'  <itunes:episode>{ep_num}</itunes:episode>')

            type_line = episode_type_line(entry.get('itunes_episodetype'))
            if type_line:
                lines.append(type_line)

            # Episode artwork (itunes:image)
            artwork_url = None
            if hasattr(entry, 'image') and hasattr(entry.image, 'href'):
                artwork_url = entry.image.href
            elif 'itunes_image' in entry:
                artwork_url = entry.itunes_image.get('href')
            if artwork_url and not self._is_own_url(artwork_url, slug):
                lines.append(f'  <itunes:image href="{self._escape_xml(artwork_url)}" />')

            # Podcasting 2.0 tags (transcript and chapters). Emits a
            # MinusPod-served URL only when our regenerated file is
            # cached; never falls back to upstream.
            self._append_podcasting2_tags(lines, slug, episode_id, storage,
                                          feed_auth_key,
                                          **self._flags_for(podcasting2_flags, episode_id))

            if raw_item and raw_item.extras:
                extras = fp.render_item_extras(raw_item.extras, registry, (raw_item.enclosure_url, episode_url))
                if extras.xml:
                    lines.append(extras.xml)
            lines.append('</item>')

        # Append processed episodes that fell outside the RSS cap
        appended_count = 0
        if extra_episodes:
            for ep in extra_episodes:
                ep_id = ep['episode_id']
                if ep_id in included_episode_ids:
                    continue
                if episode_matches_feed_filters(ep, hide_filters):
                    continue
                self._append_db_episode_item(lines, slug, ep, storage,
                                             feed_auth_key,
                                             podcasting2_flags=podcasting2_flags,
                                             chapter_notes=chapter_notes,
                                             applied_cuts=applied_cuts,
                                             replacement_duration=replacement_duration,
                                             review_links=ep_id in review_link_ids,
                                             processing_summary=(processing_summaries or {}).get(ep_id),
                                             registry=registry)
                appended_count += 1

        lines[root_index] = ('<rss version="2.0" '
                             f'xmlns:itunes="{_ITUNES_NS}" '
                             f'xmlns:content="{_CONTENT_NS}" '
                             f'xmlns:podcast="{_PODCAST_NS_CANONICAL}"{registry.root_attrs()}>')
        lines.append('</channel>')
        lines.append('</rss>')

        total_episodes = len(included_episode_ids) + appended_count
        modified_rss = '\n'.join(lines)
        logger.info(f"[{slug}] Modified RSS feed with {total_episodes} episodes ({appended_count} appended from DB)")
        _log_suppressed_upstream(slug, suppressed_upstream_duplicates)
        return modified_rss

    @staticmethod
    def _matches_db_duplicate(entry, db_title_dates) -> bool:
        """True when `entry` shares a normalized title and a timezone-drift
        published date with a DB-appended episode."""
        candidates = db_title_dates.get(normalize_title_for_match(entry.get('title', '')))
        if not candidates:
            return False
        try:
            entry_dt = parsedate_to_datetime(entry.get('published', ''))
        except (ValueError, TypeError):
            return False
        if entry_dt.tzinfo is None:
            entry_dt = entry_dt.replace(tzinfo=timezone.utc)
        return any(is_timezone_drift(entry_dt, db_dt) for db_dt in candidates)

    @staticmethod
    def _flags_for(flags, episode_id) -> dict:
        """Tag-flag kwargs from the prefetched map; empty when absent so storage is queried."""
        if flags is None:
            return {}
        has_transcript, has_chapters = flags.get(episode_id, (False, False))
        return {'has_transcript': has_transcript, 'has_chapters': has_chapters}

    def _append_podcasting2_tags(self, lines: list, slug: str, episode_id: str,
                                 storage, feed_auth_key=None,
                                 has_transcript=None, has_chapters=None) -> None:
        # Emit only when MinusPod has the cached file. Upstream URLs must
        # never appear in the served feed; see docs/podcasting-2.0.md.
        # Callers that already hold the row pass the flags to skip a lookup.
        if not storage:
            return
        base_url = self._resolved_base_url()
        key_suffix = f"?key={feed_auth_key}" if feed_auth_key else ""
        if has_transcript is None:
            has_transcript = storage.has_transcript_vtt(slug, episode_id)
        if has_chapters is None:
            has_chapters = storage.has_chapters_json(slug, episode_id)
        if has_transcript:
            transcript_url = f"{base_url}/episodes/{slug}/{episode_id}.vtt{key_suffix}"
            lines.append(f'  <podcast:transcript url="{transcript_url}" type="text/vtt" language="en" rel="captions" />')
        if has_chapters:
            chapters_url = f"{base_url}/episodes/{slug}/{episode_id}/chapters.json{key_suffix}"
            lines.append(f'  <podcast:chapters url="{chapters_url}" type="application/json+chapters" />')

    @staticmethod
    def _upstream_enclosure_length(enclosure: dict) -> int | None:
        """Upstream's declared enclosure length, when it is a usable
        positive byte count. None for missing, zero, or non-numeric values:
        the RSS spec requires a real size, never a guess."""
        try:
            value = int(enclosure.get('length'))
        except (TypeError, ValueError):
            return None
        return value if value > 0 else None

    def backfill_processed_size(self, db, storage, slug: str, ep: dict) -> int | None:
        """Stat and persist a pre-migration row's size once; mutates ``ep``
        in place. Returns None, without touching the DB, if the file is missing."""
        size = ep.get('processed_size_bytes')
        if size:
            return int(size)
        try:
            path = storage.get_episode_path(slug, ep['episode_id'],
                                            version=ep.get('processed_version'))
            size = path.stat().st_size
        except OSError:
            return None
        ep['processed_size_bytes'] = size
        db.upsert_episode(slug, ep['episode_id'], processed_size_bytes=size)
        return size

    def _append_db_episode_item(self, lines: list, slug: str, ep: dict, storage,
                                feed_auth_key=None, chapter_notes=None,
                                review_links=False, processing_summary=None, applied_cuts=None,
                                replacement_duration=0.0, podcasting2_flags=None, *, registry) -> None:
        """Append a single <item> for a processed episode from the database."""
        ep_id = ep['episode_id']
        modified_url = episode_public_url(self._resolved_base_url(), slug, ep_id,
                                           ep.get('processed_version'),
                                           key=feed_auth_key)
        cuts = (applied_cuts or {}).get(ep_id)
        notes = (chapter_notes or {}).get(ep_id)
        description = item_body_html(
            ep.get('description'), slug=slug, episode_id=ep_id, cuts=cuts, notes=notes,
            replacement_duration=replacement_duration, review_links=review_links,
            processing_summary=processing_summary)
        lines.append('<item>')
        lines.append(f'  <title>{self._escape_xml(ep.get("title") or "Unknown")}</title>')
        if description:
            lines.append(f'  <description><![CDATA[{self._escape_cdata(description)}]]></description>')
        content_line = content_encoded_line(
            ep.get('content_encoded'), slug=slug, episode_id=ep_id, cuts=cuts, notes=notes,
            replacement_duration=replacement_duration, review_links=review_links,
            processing_summary=processing_summary)
        if content_line:
            lines.append(content_line)
        if (ep.get('itunes_summary') or '').strip():
            lines.append(f'  <itunes:summary>{self._escape_xml(ep["itunes_summary"])}</itunes:summary>')
        size = ep.get('processed_size_bytes')
        length_attr = f' length="{int(size)}"' if size else ''
        lines.append(f'  <enclosure url="{modified_url}" type="audio/mpeg"{length_attr} />')
        lines.append(f'  <guid isPermaLink="false">{ep_id}</guid>')
        if ep.get('published_at'):
            lines.append(f'  <pubDate>{self._format_rfc2822(ep["published_at"])}</pubDate>')
        if ep.get('new_duration'):
            lines.append(f'  <itunes:duration>{int(ep["new_duration"])}</itunes:duration>')
        try:
            episode_number = int(ep.get('episode_number') or 0)
        except (TypeError, ValueError):
            episode_number = 0
        if episode_number > 0:
            lines.append(f'  <itunes:episode>{episode_number}</itunes:episode>')
        type_line = episode_type_line(ep.get('episode_type'))
        if type_line:
            lines.append(type_line)
        explicit = explicit_line(ep.get('itunes_explicit'))
        if explicit:
            lines.append(explicit)
        if ep.get('artwork_url') and not self._is_own_url(ep['artwork_url'], slug):
            lines.append(f'  <itunes:image href="{self._escape_xml(ep["artwork_url"])}" />')
        self._append_podcasting2_tags(lines, slug, ep_id, storage, feed_auth_key,
                                      **self._flags_for(podcasting2_flags, ep_id))
        extras_xml = fp.stored_item_extras(ep.get('item_extras'), registry, (ep.get('original_url'),))
        if extras_xml:
            lines.append(extras_xml)
        lines.append('</item>')

    def _format_rfc2822(self, iso_date: str) -> str:
        """Convert ISO 8601 date string to RFC 2822 format for RSS pubDate."""
        try:
            dt = parse_iso_datetime(iso_date)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return format_datetime(dt)
        except (ValueError, TypeError, AttributeError):
            return iso_date

    @staticmethod
    def _get_channel_description(channel) -> str:
        """Channel description with iTunes fallback chain.

        Mirrors ``_get_episode_description`` at channel scope. Falls back only when the upstream
        ``<description>`` is empty or whitespace, never because it is short. May return raw HTML;
        the caller wraps it in CDATA.
        """
        desc = channel.get('description', '') or ''
        if desc.strip():
            return desc

        itunes_summary = channel.get('itunes_summary', '') or ''
        if itunes_summary.strip():
            return itunes_summary

        subtitle = channel.get('subtitle', '') or ''
        if subtitle.strip():
            return subtitle

        itunes_subtitle = channel.get('itunes_subtitle', '') or ''
        if itunes_subtitle.strip():
            return itunes_subtitle

        return ''

    @staticmethod
    def _raw_content_value(entry) -> str:
        """Return the HTML <content:encoded> value (else the last non-blank entry), or ''."""
        content = entry.get('content', [])
        if not content or not isinstance(content, list):
            return ''
        values = [(str(c.get('type') or '').lower(), c.get('value', '') or '') for c in content]
        values = [(t, v) for t, v in values if v.strip()]
        for t, v in values:
            if t.endswith('/html') or t.endswith('xhtml'):
                return v
        return values[-1][1] if values else ''

    @staticmethod
    def _same_text(value, *others) -> bool:
        """Whitespace-insensitive match of value against any other, raw first then sanitized."""
        target = collapse_whitespace(value)
        return bool(target) and any(
            target == collapse_whitespace(o) or target == _sanitized_collapsed(o) for o in others)

    @staticmethod
    def _elem_text(elem) -> str:
        """Stripped inner markup of a raw element, '' when absent."""
        return RSSParser._inner_markup(elem).strip() if elem is not None else ''

    @staticmethod
    def _resolve_item_text(entry, raw) -> tuple[str, str]:
        """(description, itunes_summary) for an entry.

        feedparser folds <description> and <itunes:summary> into one summary slot, so with a raw
        item each comes from its own element. raw is None (Atom, no channel, unmatched) keeps feedparser's view.
        """
        description = RSSParser._get_episode_description(entry)
        if raw is None:
            return description, ''
        itunes_summary = RSSParser._elem_text(raw.itunes_summary)
        raw_description = RSSParser._elem_text(raw.description)
        if (raw_description and itunes_summary and raw_description != itunes_summary
                and RSSParser._same_text(entry.get('description') or '', itunes_summary)):
            description = _sanitize_feed_html(raw_description)
        return description, itunes_summary

    @staticmethod
    def _resolve_item_content(entry, raw, description) -> str:
        """<content:encoded> HTML for an entry, never the itunes:summary or a description overflow."""
        if raw is None:
            return RSSParser._get_episode_content(entry, description)
        raw_content = RSSParser._elem_text(raw.content)
        raw_description = RSSParser._elem_text(raw.description)
        itunes_summary = RSSParser._elem_text(raw.itunes_summary)
        # No description, summary or subtitle: the description fell back to the content.
        if not raw_content or not (raw_description or itunes_summary
                                   or (entry.get('subtitle') or '').strip()):
            return ''
        if RSSParser._same_text(raw_content, raw_description, description):
            return ''
        for item in entry.get('content') or []:
            kind = str(item.get('type') or '').lower()
            value = item.get('value') or ''
            if ((kind.endswith('/html') or kind.endswith('xhtml')) and value.strip()
                    and not RSSParser._same_text(value, raw_description, itunes_summary)):
                return value
        return _sanitize_feed_html(raw_content)

    @staticmethod
    def _get_episode_content(entry, description=None) -> str:
        """Return <content:encoded> HTML, or '' when absent or already used as the description."""
        value = RSSParser._raw_content_value(entry)
        if description is None:
            description = RSSParser._get_episode_description(entry)
        return '' if value == description else value

    @staticmethod
    def _get_episode_description(entry) -> str:
        """Extract episode description with fallback to iTunes fields.

        Many feeds leave <description> empty and put the summary in <itunes:subtitle> or
        <content:encoded> (feedparser: 'subtitle' and 'content'). The result may contain raw
        HTML; callers should wrap it in CDATA, not XML-escape it.
        """
        # feedparser aliases <description> and 'summary', so checking 'description' suffices.
        desc = entry.get('description', '') or ''
        if desc.strip():
            return desc

        # <itunes:subtitle> -> 'subtitle'
        subtitle = entry.get('subtitle', '') or ''
        if subtitle.strip():
            return subtitle

        # <content:encoded> -> 'content' list (may contain HTML)
        return RSSParser._raw_content_value(entry)

    @staticmethod
    def _escape_xml(text: str) -> str:
        """Escape XML special characters."""
        return fp.escape_xml(text)

    @staticmethod
    def _escape_cdata(text) -> str:
        """Make ``text`` safe to embed inside a ``<![CDATA[...]]>`` block.

        The only sequence that can break out of CDATA is the terminator ``]]>``. Upstream
        descriptions are attacker-influenced, and an unescaped one corrupts the served feed for
        every subscriber. Splitting it across two CDATA sections preserves the literal text.
        """
        if not text:
            return ""
        return str(text).replace(']]>', ']]]]><![CDATA[>')

    def _parse_upstream_channel_pc2_tags(self, feed_content: str, channel=None) -> dict:
        # Never raises. Returns ``{"locked": None, "passthrough": []}`` on any
        # parse failure so the feed still builds with our minted guid and
        # ai-content disclosure even when upstream XML is malformed.
        result = {"locked": None, "passthrough": []}
        if not feed_content:
            return result

        if channel is None:
            try:
                payload = feed_content.encode("utf-8") if isinstance(feed_content, str) else feed_content
                root = defused_fromstring(payload)
            except DefusedXmlException as e:
                # Mirror the xml_forbidden_construct event in parse_feed so an
                # operator scanning logs sees the same signal at the same level.
                logger.warning(
                    "Upstream feed rejected during channel-PC2 parse: %s",
                    type(e).__name__,
                    extra={
                        'event': 'xml_forbidden_construct',
                        'construct': type(e).__name__,
                        'phase': 'pc2_channel_parse',
                    },
                )
                return result
            except Exception as e:
                logger.debug("PC2 channel parse failed (%s); skipping passthrough", type(e).__name__)
                return result

            for child in list(root) if root is not None else []:
                tag = getattr(child, "tag", "")
                if isinstance(tag, str) and (tag == "channel" or tag.endswith("}channel")):
                    channel = fp.unwrap_core_namespace(child)
                    break
            if channel is None:
                return result

        for elem in channel:
            if not _is_podcast_element(elem):
                continue
            if _podcast_localname(elem).lower() == "locked":
                elem.tag = "{" + _PODCAST_NS_CANONICAL + "}locked"
                result["locked"] = elem
                continue
            if fp.is_stripped(elem, 'channel'):
                continue
            result["passthrough"].append(elem)

        return result

    @staticmethod
    def _upstream_enclosure_urls(channel, feed) -> set:
        """Every enclosure URL the upstream feed declares, so a channel element pointing at one is stripped."""
        urls = {e.get('href') for entry in feed.entries for e in entry.get('enclosures', [])}
        for item in channel if channel is not None else ():
            if getattr(item, 'tag', '') != 'item':
                continue
            urls.update(e.get('url') for e in item if getattr(e, 'tag', '') == 'enclosure')
        return fp.url_set(urls)

    def _emit_channel_metadata_passthrough(self, lines: list, feed_content: str, channel=None,
                                           itunes_block: bool = False, *, registry, enclosure_urls=()) -> None:
        # Every channel child MinusPod does not generate passes through; podcast: elements go via _emit_channel_pc2_tags.
        if not feed_content:
            return
        if channel is None:
            channel = self.find_channel_element(feed_content)

        if channel is not None:
            for elem in channel:
                if not isinstance(elem.tag, str) or _is_podcast_element(elem):
                    continue
                if fp.is_owned(elem, fp.CHANNEL_OWNED):
                    continue
                if itunes_block and fp.element_key(elem) == fp.key(_ITUNES_NS, 'block'):
                    continue
                xml = fp.serialize_element(elem, registry, 'channel', enclosure_urls)
                if xml:
                    lines.append(xml)

        if itunes_block:
            lines.append(ITUNES_BLOCK_LINE)

        # Always-emit channel timestamps and identifier so apps that rely on
        # these for refresh detection or attribution see fresh values from
        # the proxy, not stale ones inherited from upstream.
        lines.append(f'<lastBuildDate>{format_datetime(datetime.now(timezone.utc))}</lastBuildDate>')
        lines.append('<generator>MinusPod</generator>')

    def _emit_channel_pc2_tags(self, lines: list, feed_content: str, slug: str, channel=None,
                               *, registry, enclosure_urls=()) -> None:
        # Order matches docs/podcasting-2.0.md: minted guid, locked (upstream or default "yes"),
        # passthrough set, then the ai-content disclosure.
        #
        # ``rstrip('/')`` keeps the GUID stable whether or not the base URL has a trailing slash.
        # Deliberately keyless: folding in the feed auth key would change every guid on
        # enable/rotate and make apps treat feeds as new podcasts.
        served_feed_url = f"{self._resolved_base_url().rstrip('/')}/{slug}"
        guid = compute_feed_guid(served_feed_url)
        if guid:
            lines.append(f'<podcast:guid>{self._escape_xml(guid)}</podcast:guid>')

        upstream = self._parse_upstream_channel_pc2_tags(feed_content, channel=channel)

        upstream_locked_value = ""
        if upstream["locked"] is not None:
            upstream_locked_value = (upstream["locked"].text or "").strip().lower()
        if upstream_locked_value in ("yes", "no"):
            lines.append(fp.serialize_element(upstream["locked"], registry, 'channel'))
        else:
            # Upstream silent, self-closing or non-conformant: the spec requires "yes" or "no", so default.
            lines.append('<podcast:locked>yes</podcast:locked>')

        for elem in upstream["passthrough"]:
            xml = fp.serialize_element(elem, registry, 'channel', enclosure_urls)
            if xml:
                lines.append(xml)

        lines.append('<podcast:txt purpose="ai-content">true</podcast:txt>')

    def deduplicate_episodes(self, episodes: list[dict]) -> list[dict]:
        """
        De-duplicate episodes, keeping only the latest version of each.

        Duplicates share a normalized title and published day; the one with the latest published
        timestamp or URL update wins, matching podcast apps. `episodes` come from extract_episodes().
        """
        if not episodes:
            return episodes

        # Group episodes by normalized title + publish date
        groups: dict[tuple, list[dict]] = {}
        for ep in episodes:
            # Normalize title: lowercase, strip whitespace
            title_key = (ep.get('title') or '').lower().strip()

            # Extract date portion only (ignore time for grouping)
            pub_str = ep.get('published', '')
            try:
                pub_dt = parsedate_to_datetime(pub_str)
                date_key = pub_dt.strftime('%Y-%m-%d')
            except (ValueError, TypeError):
                date_key = pub_str[:10] if pub_str else 'unknown'

            key = (title_key, date_key)

            if key not in groups:
                groups[key] = []
            groups[key].append(ep)

        # For each group, keep only the latest version
        deduplicated = []
        for key, group in groups.items():
            if len(group) == 1:
                deduplicated.append(group[0])
            else:
                # Sort by published timestamp (most recent first)
                # Then by URL (to handle ?updated= params - higher = newer)
                def sort_key(ep):
                    try:
                        pub_dt = parsedate_to_datetime(ep.get('published', ''))
                        pub_ts = pub_dt.timestamp()
                    except (ValueError, TypeError):
                        pub_ts = 0
                    url = ep.get('url', '')
                    return (pub_ts, url)

                group.sort(key=sort_key, reverse=True)
                latest = group[0]

                logger.info(
                    f"De-duplicated {len(group)} versions of "
                    f"'{key[0][:50]}' ({key[1]}) - keeping latest"
                )
                deduplicated.append(latest)

        if len(deduplicated) < len(episodes):
            logger.info(
                f"Removed {len(episodes) - len(deduplicated)} duplicate episodes"
            )

        return deduplicated

    @staticmethod
    def _parse_itunes_duration(raw) -> float | None:
        """itunes:duration in seconds (plain seconds, MM:SS, or HH:MM:SS
        via utils.time.parse_timestamp); None for missing, zero, or
        malformed values."""
        if raw is None or raw == '':
            return None
        try:
            seconds = parse_timestamp(raw)
        except (ValueError, TypeError, OverflowError):
            return None
        return seconds if math.isfinite(seconds) and seconds > 0 else None

    def extract_episodes(self, feed_content: str, parsed_feed=None,
                         source: str = None, channel=None) -> list[dict]:
        """Extract episode information from feed.

        Args:
            feed_content: Original RSS feed XML.
            parsed_feed: Optional pre-parsed feedparser object; skips parse_feed so one refresh
                does not parse three times.
            source: Feed identifier named in a parse warning from the fallback re-parse.
            channel: Optional pre-parsed <channel> element from find_channel_element.
        """
        feed = (parsed_feed if parsed_feed is not None
                else self.parse_feed(feed_content, source=source))
        if not feed:
            return []

        if channel is None:
            channel = self.find_channel_element(feed_content)
        raw_items = self._match_raw_items(channel, feed.entries)
        registry = fp.NamespaceRegistry(feed_content)
        oversized = 0

        episodes = []
        for entry_index, entry in enumerate(feed.entries):
            episode_url = None
            episode_length = None
            for enclosure in entry.get('enclosures', []):
                if 'audio' in enclosure.get('type', ''):
                    episode_url = enclosure.get('href', '')
                    episode_length = enclosure.get('length')
                    break

            if episode_url:
                # Extract episode artwork (itunes:image or standard image tag)
                artwork_url = None
                if hasattr(entry, 'image') and hasattr(entry.image, 'href'):
                    artwork_url = entry.image.href
                elif 'itunes_image' in entry:
                    artwork_url = entry.itunes_image.get('href')

                # Extract episode number (itunes:episode)
                episode_number = None
                if hasattr(entry, 'itunes_episode'):
                    try:
                        episode_number = int(entry.itunes_episode)
                    except (ValueError, TypeError):
                        pass

                episode_type = normalize_episode_type(entry.get('itunes_episodetype'))
                season_number = normalize_season_number(entry.get('itunes_season'))
                explicit = normalize_explicit(entry.get('itunes_explicit'))

                # Feed-declared duration (itunes:duration), for comparing
                # against the downloaded copy's real length (#519).
                rss_duration = self._parse_itunes_duration(
                    entry.get('itunes_duration'))

                # Upstream podcast:chapters JSON URL (#560): some feeds publish chapters only as a
                # separate file, which Auto mode fetches (upstream_chapters.py) when the embedded
                # probe comes up short. http(s) only.
                upstream_chapters_url = None
                raw_chapters_tag = entry.get('podcast_chapters')
                if isinstance(raw_chapters_tag, dict):
                    candidate = raw_chapters_tag.get('url')
                    if candidate and urlparse(candidate).scheme in ('http', 'https'):
                        upstream_chapters_url = candidate

                # Upstream podcast:transcript (2.98.0 transcript differential):
                # best type among this entry's raw-XML tags.
                upstream_transcript_url = None
                upstream_transcript_type = None
                raw_item = raw_items[entry_index]
                transcript_tags = raw_item.transcripts if raw_item else None
                if transcript_tags:
                    best = _best_upstream_transcript_tag(transcript_tags)
                    if best:
                        upstream_transcript_url, upstream_transcript_type = best

                extras_json = ''
                if raw_item and raw_item.extras:
                    extras = fp.render_item_extras(raw_item.extras, registry, (raw_item.enclosure_url, episode_url))
                    oversized += extras.oversized
                    extras_json = extras.to_json() or ''

                description, itunes_summary = self._resolve_item_text(entry, raw_item)
                description = bound_description(description)
                content_encoded = self._resolve_item_content(entry, raw_item, description)
                episodes.append({
                    'id': self.generate_episode_id(episode_url, entry.get('id', '')),
                    'url': episode_url,
                    'enclosure_length': episode_length,
                    'title': entry.get('title', 'Unknown'),
                    'published': entry.get('published', ''),
                    'description': description,
                    'content_encoded': content_encoded,
                    'itunes_summary': itunes_summary,
                    'artwork_url': artwork_url,
                    'episode_number': episode_number,
                    'episode_type': episode_type,
                    'season_number': season_number,
                    'itunes_explicit': explicit,
                    'item_extras': extras_json,
                    'item_link': entry.get('link'),
                    'rss_duration': rss_duration,
                    'upstream_chapters_url': upstream_chapters_url,
                    'upstream_transcript_url': upstream_transcript_url,
                    'upstream_transcript_type': upstream_transcript_type,
                })

        if oversized:
            logger.info("[%s] %d item(s) exceeded the %d byte passthrough limit; extra tags dropped",
                        source or 'feed', oversized, fp.ITEM_EXTRAS_MAX_BYTES)
        # De-duplicate episodes (keep latest when multiple versions exist)
        return self.deduplicate_episodes(episodes)
