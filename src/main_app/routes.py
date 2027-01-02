"""Flask routes: serve_ui, serve_rss, serve_episode, serve_transcript_vtt, serve_chapters_json, health_check."""
import hashlib
import json
import logging
import mimetypes
import os
import re
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from functools import lru_cache, wraps
from pathlib import Path
from urllib.parse import urlencode, urlsplit

import requests
import requests.exceptions
from flask import Response, g, send_file, abort, redirect, send_from_directory, request
from werkzeug.exceptions import HTTPException
from werkzeug.utils import safe_join

import config
from base_url import get_base_url, local_name_base_url, served_base_url
from culvert_urls import IMAGE_URL_LINK, map_feed_links, remote_address, remote_slug, rewrite_feed_links, to_remote
from media_address import KeyWouldReachMedia, load_media_links, move_file_links
from api import apply_url_prefix, daily_limit_response, image_response, limiter, public_path
from api.app_pairing import PRIVATE_HEADERS, TOKEN_RE, live_token_expiry
import pairing_tokens
import episode_gate
import passthrough_stream
import streaming_jit
from config import (
    FEED_REQUEST_TOUCH_INTERVAL_SECONDS,
    HTTP_MAX_REDIRECTS_FEED,
    HTTP_TIMEOUT_API,
    MAX_EPISODE_RETRIES,
    PROCESSING_MODE_PASSTHROUGH,
    episode_matches_feed_filters,
    resolve_jit_blocked_user_agents,
    resolve_processing_mode,
    user_agent_is_jit_blocked,
)
from ad_chapters import served_chapters_body
from database.client_settings import client_limit
from database.downloads import capture_request
from database.podcasts import has_upstream_audio, is_youtube_feed
from database.queue import compute_queue_priority
from server_links import is_server_link
from feed_key_state import (
    holds_key_shaped_link, rekey_cached_feed, repoint_feed_links, stamp_former_base_feed, stamp_legacy_feed,
    subscriber_keys_in_links,
)
from storage import RssBuildLockTimeout
from rss_parser import (
    RSS_RENDER_VERSION,
    extract_cached_base_url,
    extract_cached_direct,
    extract_cached_feed_key_id,
    extract_cached_render_version,
    feed_key_id,
    strip_render_marker,
)
from user_agent import download_user_agent
from youtube import settings as yt_settings
from youtube.feed import source_link as youtube_source_link
from utils.constants import EpisodeStatus, REPROCESS_SOURCE_JIT
from utils.episode_paths import MEDIA_VERSION_HEADER, published_episode_version, version_of_audio_path
from utils.safe_http import ResponseDeadlineError, URLTrust, safe_head, validate_feed_source_url
from utils.time import parse_iso_utc, utc_now_iso
from utils.url import SSRFError, reject_url_whitespace
from utils.validation import (
    validate_slug_param,
    validate_slug_and_episode_params,
)

# The only build outputs with baked /ui/ URLs; always served no-cache.
_REVALIDATED_UI_FILES = ('index.html', 'sw.js', 'manifest.webmanifest')


@lru_cache(maxsize=2)
def _prefixed_ui_bodies(static_dir: str, prefix: str) -> dict[str, bytes]:
    """The three baked SPA files with every /ui/ URL moved under `prefix`, read once per process."""
    return {name: apply_url_prefix((Path(static_dir) / name).read_text(encoding='utf-8')).encode('utf-8')
            for name in _REVALIDATED_UI_FILES}


def _prefixed_ui_response(static_dir, name):
    """Serve one of the rewritten SPA files; `name` only selects from the constant set."""
    body = _prefixed_ui_bodies(str(static_dir), config.URL_PREFIX)[name]
    response = Response(body, mimetype=mimetypes.guess_type(name)[0])
    response.headers['Cache-Control'] = 'no-cache, must-revalidate'
    response.set_etag(hashlib.sha1(body).hexdigest())
    return response.make_conditional(request)


def _conditional_feed_response(body, mimetype):
    """Build a private no-cache response whose ETag covers the exact bytes sent; a matching If-None-Match gets 304."""
    data = body.encode('utf-8') if isinstance(body, str) else body
    response = Response(data, mimetype=mimetype)
    response.headers['Referrer-Policy'] = 'no-referrer'
    response.headers['Cache-Control'] = 'private, no-cache'
    # The feed shares an origin with the UI; a browser that opens it must not run anything from it.
    response.headers['X-Content-Type-Options'] = 'nosniff'
    response.headers['Content-Security-Policy'] = "default-src 'none'; sandbox"
    # Salted for relayed requests so a shared cache never confuses them with the local copy of the same feed.
    salt = _CULVERT_ETAG_SALT if is_culvert_request() else b''
    response.set_etag(hashlib.sha256(salt + data).hexdigest())
    return response.make_conditional(request)


feed_logger = logging.getLogger('podcast.feed')
refresh_logger = logging.getLogger('podcast.refresh')

# Import shared warn-dedup set so routes and processing share one instance
from main_app.shared_state import permanently_failed_warned as _permanently_failed_warned
from main_app.shared_state import episode_lookup_cache, episode_lookup_key, lookup_miss_cache
# Singletons are created in main_app/__init__.py before it imports this module
# (`from main_app.routes import register_routes`), so a module-level import is
# safe. Replaces the positional tuple from _get_components().
from main_app import db, storage, rss_parser, status_service
from main_app.feed_auth import (
    SUBSCRIBER_KEY_RE, active_feed_key, allow_public_processing,
    feed_auth_enabled, require_feed_key,
)
from utils.feed_listener import is_client_port_request, is_culvert_request, is_feed_listener_request
from utils.http import client_ip, redact_feed_credentials

# Resolved once at registration time
STATIC_DIR = None

AWAITING_APPROVAL_RETRY_SECONDS = 1800
RSS_BUILD_LOCK_WAIT_S = 30  # longest a feed request waits for another build before serving the cache or a 503
RSS_BUSY_RETRY_AFTER_S = 30
HEAD_UPSTREAM_DEADLINE_S = 15
_CULVERT_ETAG_SALT = b'culvert\n'


class _AudioRequestLedger:
    """The counted ledger row an audio request reserves before it starts processing, and its uncounted note."""

    def __init__(self, profile_id, slug, episode_id, podcast):
        self.profile_id, self.slug, self.episode_id, self.podcast = profile_id, slug, episode_id, podcast
        self.ids: list[int] = []
        self.failed = False  # the ledger write raised, as opposed to the daily limit refusing it

    def reserve(self) -> bool:
        """Reserve one counted request; False when the daily limit refuses or the ledger write fails."""
        try:
            self.ids = db.record_client_requests(
                self.profile_id, g.feed_device['id'], [(self.podcast['id'], self.episode_id)], 'audio',
                limit=client_limit(db, 'requestsPerDay')) or []
        except Exception:
            feed_logger.exception(f"[{self.slug}:{self.episode_id}] Could not reserve the processing request")
            self.failed = True
        return bool(self.ids)

    def release(self) -> None:
        if self.ids:
            try:
                db.delete_client_requests(self.ids)
            except Exception:
                feed_logger.exception(f"[{self.slug}:{self.episode_id}] Could not release the processing request")
            self.ids = []

    @contextmanager
    def releasing_on_error(self):
        try:
            yield
        except BaseException:
            self.release()
            raise

    def note_uncounted(self) -> None:
        if self.profile_id is None:
            return
        try:
            db.record_client_requests(self.profile_id, g.feed_device['id'], [(self.podcast['id'], self.episode_id)],
                                      'audio', counted=False)
        except Exception:
            feed_logger.exception(f"[{self.slug}:{self.episode_id}] Could not record the processing request")


def _awaiting_approval_response(slug, episode_id):
    feed_logger.info(f"[{slug}:{episode_id}] Awaiting manual approval")
    return Response('{"error": "awaiting_approval"}', status=503,
                    mimetype='application/json',
                    headers={'Retry-After': str(AWAITING_APPROVAL_RETRY_SECONDS)})


def _on_served_address(rss: str, cached_base: str | None, slug: str, direct: bool) -> str:
    """Re-point the feed's own links from the canonical address to the one this request used."""
    served = served_base_url()
    # A feed with no links of its own has no cached base; the canonical address is the current one.
    cached_base = cached_base or get_base_url()
    if served == cached_base:
        return rss
    return repoint_feed_links(rss, slug, cached_base, served, direct)


def _media_base_for(slug: str, has_key: bool) -> str | None:
    """The media address for one feed's file links with or without a key, or None to stay on the served address."""
    podcast = db.get_podcast_by_slug(slug)
    return load_media_links(db).base((podcast or {}).get('media_address_override'), has_key)


def _on_media_address(rss: str, slug: str, direct: bool) -> str:
    """Move this feed's own file links to the media address link by link, each by its own feed's override and key; 503 if a key would reach it."""
    links = load_media_links(db)
    if not links.address:
        return rss
    try:
        return move_file_links(rss, served_base_url(), links, db.get_media_address_overrides(), slug, direct)
    except KeyWouldReachMedia:
        abort(503, description='cannot safely serve links on the media address')


def _remote_address_or_503():
    """The Culvert address for a relayed request; 503 while Culvert is off or its identity is unusable."""
    address = remote_address(db)
    if address is None:
        abort(503)
    return address


def _on_remote_address(rss: str, cached_base: str | None, direct: bool = False) -> str:
    """Re-point the served feed's links to this instance at the Culvert address; the cache is not touched."""
    # The marker names the local address, which a relayed feed must not carry.
    return rewrite_feed_links(strip_render_marker(rss), cached_base or get_base_url(), _remote_address_or_503(), direct=direct)


REPAIR_MIN_GAP_SECONDS = 60


def _repair_allowed(slug: str, last_attempt: str | None, unmarked: bool = False) -> bool:
    """False while the feed's refresh hold is active or its last refresh attempt is newer than the minimum gap.

    A cache that cannot be served without its marker gets one attempt past this server's own backoff, shared by
    all workers and cleared by a render. A host's Retry-After is always honored.
    """
    if not db.get_refresh_hold_until(slug):
        attempted = parse_iso_utc(last_attempt)
        if attempted is None or (datetime.now(timezone.utc) - attempted).total_seconds() >= REPAIR_MIN_GAP_SECONDS:
            return db.claim_unmarked_repair(slug, honor_host_hold=False) if unmarked else True
    return unmarked and db.claim_unmarked_repair(slug)


def _own_bases() -> set[str]:
    return {get_base_url().rstrip('/'), served_base_url().rstrip('/')}


def _serves_a_foreign_key(served: str, slug: str, cached_base: str | None, direct: bool = False) -> bool:
    """True when the feed would reach a request with the stored global key or a subscriber or device key it did not present.

    The global key is searched for in the whole body on purpose: it is the last defense for a stored key sitting
    in publisher text, and a publisher can trigger it only by already knowing the key. Subscriber keys are
    looked for only on links the server itself writes, so publisher links cannot make a feed unservable.
    """
    supplied = request.args.get('key') or ''
    stored = db.get_setting('feed_auth_key')
    if stored and supplied != stored and stored in served:
        return True
    bases = _own_bases() | {cached_base, load_media_links(db).address}  # a moved link sits under the media address
    tokens = subscriber_keys_in_links(served, slug, bases, direct)
    if is_culvert_request():
        address = remote_address(db)
        if address is not None:  # a relayed body's links are under the relay base with a hashed slug
            tokens |= subscriber_keys_in_links(served, remote_slug(address.slug_key, slug), {address.base}, direct)
    return any(token != supplied for token in tokens)


def _at_current_key_state(slug: str, cached_rss: str) -> str | None:
    """The cached feed moved to the current base address and set to the current feed key state; None when it cannot be trusted.

    The marker is written by the renderer alone, so an older base in it is a past setting, not a threat: the links
    are re-pointed locally, with no upstream fetch.
    """
    active = active_feed_key(db)
    current = get_base_url().rstrip('/')
    base = extract_cached_base_url(cached_rss)
    direct = extract_cached_direct(cached_rss)
    if not direct and extract_cached_render_version(cached_rss) != RSS_RENDER_VERSION and db.is_direct_feed_slug(slug):
        return None  # an older render of a direct feed may have no mode in its marker: re-render it, never key it
    if base is None:
        # Not a marked rendering: safe only when no key is in force and no stored key or key-shaped link is in it, under any base.
        stored = db.get_setting('feed_auth_key')
        clean = not active and not (stored and stored in cached_rss) and not holds_key_shaped_link(cached_rss, slug, direct)
        return cached_rss if clean else None
    if base.rstrip('/') == current and extract_cached_feed_key_id(cached_rss) == feed_key_id(active):
        return cached_rss
    return rekey_cached_feed(cached_rss, active, slug, new_base=current, direct=direct)


def _trusted_cache(slug: str, cached_rss: str) -> str | None:
    """The cached feed at the current base and key state, saved as the cache; None when it cannot be trusted."""
    return _update_cache(slug, cached_rss, lambda text: _at_current_key_state(slug, _stamped(slug, text)))


def _stamped(slug: str, cached_rss: str) -> str:
    """A cache from before the marker (always standard) with its marker added when its own links make that safe; otherwise unchanged."""
    if extract_cached_base_url(cached_rss) is not None:
        return cached_rss
    return (stamp_legacy_feed(slug, cached_rss, get_base_url())
            or stamp_former_base_feed(slug, cached_rss, db.get_setting('feed_auth_key'))
            or cached_rss)


def _update_cache(slug: str, cached_rss: str, update) -> str | None:
    """update(cached feed) saved as the new cache when the build lock is free, and returned; served unsaved when it is not."""
    fixed = update(cached_rss)
    if fixed is None or fixed == cached_rss:
        return fixed
    try:
        with storage.rss_build_lock(slug, timeout=2):
            latest = storage.get_rss(slug) or cached_rss
            fixed = update(latest)
            if fixed is not None and fixed != latest:
                storage.save_rss(slug, fixed)
    except RssBuildLockTimeout:
        pass  # served as computed, saved by a later request
    return fixed


def _personalize_rss_for_key(cached_rss: str) -> str:
    """Re-key the cached feed's own links with the request's subscriber or device key; 503 if the global key would remain."""
    supplied = request.args.get('key') or ''
    if not SUBSCRIBER_KEY_RE.fullmatch(supplied):
        return cached_rss
    slug = request.view_args.get('slug', '') if request.view_args else ''
    if extract_cached_base_url(cached_rss) is None:
        return cached_rss  # an unmarked cache reaches here only once judged clean: it holds no key to replace
    base_url = extract_cached_base_url(cached_rss).rstrip('/')
    direct = extract_cached_direct(cached_rss)
    if not slug or base_url not in _own_bases():
        abort(503, description='cannot safely personalize scoped RSS')
    if slug == 'recents':
        asset_path = (r'(?:episodes/[^/"\'<> ]+/[^"\'<> ]*|'
                      r'recents/cover-minuspod(?:-[0-9a-f]{8})?\.jpg)')
    else:
        asset_path = rf'(?:episodes/{re.escape(slug)}/[^"\'<> ]*|{re.escape(slug)}/cover-minuspod(?:-[0-9a-f]{{8}})?\.jpg)'
    prefix = base_url + '/'
    key_query = re.compile(rf'({re.escape(base_url)}/{asset_path}[?&](?:amp;)?key=)[0-9a-f]{{64}}')
    cover_token = re.compile(
        rf'{re.escape(base_url)}/{re.escape(slug)}/cover-minuspod-(?:([0-9a-f]{{8}})-)?[0-9a-f]{{64}}\.jpg')

    def rekey(url):
        if not is_server_link(url, prefix, slug):
            return url
        if key_query.fullmatch(url):
            return key_query.sub(rf'\g<1>{supplied}', url)
        token = cover_token.fullmatch(url)
        if token:
            version = f'-{token.group(1)}' if token.group(1) else ''
            return f'{base_url}/{slug}/cover-minuspod{version}.jpg?key={supplied}'
        return url

    # Only the links the renderer writes are re-keyed; publisher text, CDATA, comments and a direct feed's enclosures never are.
    rss = map_feed_links(cached_rss, rekey, IMAGE_URL_LINK, direct=direct)
    global_key = active_feed_key(db)
    if global_key and global_key in rss:
        abort(503, description='cannot safely personalize scoped RSS')
    return rss


# Endpoints served to podcast apps and other unauthenticated clients. None can
# use a CSRF token, and minting one writes the session, adding a cookie and
# `Vary: Cookie` that stops CDN caching. The after_request hook in
# main_app/__init__.py skips them. serve_ui is absent on purpose: the SPA reads
# the CSRF cookie from JS.
PUBLIC_FEED_ENDPOINTS = frozenset({
    'serve_rss',
    'serve_episode',
    'serve_transcript_vtt',
    'serve_chapters_json',
    'serve_chapter_image',
    'serve_episode_artwork',
    'serve_minuspod_cover',
    'favicon',
    'apple_touch_icon',
    'health_check',
})

# Mac app pairing page and its assets: no session, no CSRF cookie, never on the feed-only listener.
PAIRING_PAGE_ENDPOINTS = frozenset({'serve_pair_page', 'serve_pair_asset'})
PAIR_PAGE_DIR = Path(__file__).parent / 'pair_page'
PAIR_PAGE_ASSETS = frozenset({'pair.js', 'pair.css'})
SESSIONLESS_ENDPOINTS = PUBLIC_FEED_ENDPOINTS | PAIRING_PAGE_ENDPOINTS


def is_sessionless_request() -> bool:
    """True when this request reads no session and gets no session or CSRF cookie."""
    # The whole client blueprint qualifies, so a route added to it later needs no listing.
    return (request.endpoint in SESSIONLESS_ENDPOINTS or request.blueprint == 'client'
            or is_feed_listener_request() or is_client_port_request())


# The only endpoints reachable on the feed-only listener (GET/HEAD); a new route is blocked there by default.
FEED_LISTENER_ENDPOINTS = (
    PUBLIC_FEED_ENDPOINTS - {'favicon', 'apple_touch_icon', 'health_check'}) | {'api.get_artwork'}

# Stale-while-revalidate guard: at most one in-flight background refresh
# thread per slug. refresh_rss_feed's 30 s coalesce window in feeds.py
# additionally dedupes the upstream fetch against the scheduler.
_bg_refresh_inflight = set()
_bg_refresh_lock = threading.Lock()


def _kick_background_refresh(slug, feed_url):
    """Run refresh_rss_feed on a daemon thread so serve_rss can return
    cached bytes immediately instead of blocking on the upstream fetch."""
    with _bg_refresh_lock:
        if slug in _bg_refresh_inflight:
            return
        _bg_refresh_inflight.add(slug)

    def _run():
        try:
            # Import at call time so tests patching main_app.feeds see it
            from main_app.feeds import refresh_rss_feed
            refresh_rss_feed(slug, feed_url)
        except Exception:
            refresh_logger.exception(f"[{slug}] Background RSS refresh failed")
        finally:
            with _bg_refresh_lock:
                _bg_refresh_inflight.discard(slug)

    threading.Thread(target=_run, name=f"rss-bg-refresh-{slug}",
                     daemon=True).start()


def log_request_detailed(f):
    """Decorator to log requests with detailed info (IP, user-agent, response time)."""
    @wraps(f)
    def decorated(*args, **kwargs):
        start_time = time.time()
        ip = client_ip()
        user_agent = request.headers.get('User-Agent', 'Unknown')[:100]

        try:
            result = f(*args, **kwargs)
            elapsed = (time.time() - start_time) * 1000  # ms
            status = result.status_code if hasattr(result, 'status_code') else 200
            path = redact_feed_credentials(request.path)
            feed_logger.info(f"{request.method} {path} {status} {elapsed:.0f}ms [{ip}] [{user_agent}]")
            return result
        except Exception as e:
            elapsed = (time.time() - start_time) * 1000
            if isinstance(e, HTTPException) and e.code is not None and e.code < 500:
                # A 404 from a scanner or a 416 from a stale client offset is the client's condition, not an operator problem.
                path = redact_feed_credentials(request.path)
                feed_logger.info(f"{request.method} {path} {e.code} {elapsed:.0f}ms [{ip}] - {e}")
            else:
                path = redact_feed_credentials(request.path)
                feed_logger.error(f"{request.method} {path} ERROR {elapsed:.0f}ms [{ip}] - {e}")
            raise
    return decorated


def get_feed_map():
    """Wrapper that delegates to feeds module (allows patching in tests)."""
    from main_app.feeds import get_feed_map as _get_feed_map
    return _get_feed_map()


def _lookup_episode(slug, episode_id, feed_map, episode_row=None):
    """Fetch the RSS feed once and return episode data + podcast name.

    Returns (episode_dict, podcast_name) or (None, None).
    episode_dict keys: url, title, description, artwork_url, published.
    Falls back to database if episode is not in the upstream RSS feed.

    Hits are cached for EPISODE_LOOKUP_TTL_SECONDS: a podcast client HEADs every
    unprocessed episode on each refresh, and each would otherwise refetch and
    reparse the whole upstream feed. Misses are not cached, or a feed caught
    mid-publish would 404 for the full TTL. After an upstream miss the slug is
    throttled for LOOKUP_MISS_THROTTLE_SECONDS: ids with no row skip the refetch.
    """
    cache_key = episode_lookup_key(slug, episode_id)
    cached = episode_lookup_cache.get(cache_key)
    if cached is not None:
        return cached

    # Local feeds have no upstream (source_url is the local://<slug> sentinel),
    # so go straight to the DB fallback below; this also avoids an SSRF-blocked
    # fetch_feed call on every lookup.
    episode = episode_row
    missed_ids = lookup_miss_cache.get(slug)
    if missed_ids is not None:
        episode = episode or db.get_episode(slug, episode_id)
        if not episode and episode_id not in missed_ids:
            return None, None

    podcast = db.get_podcast_by_slug(slug)
    upstream_ids = set()
    # An unknown row keeps the historical fetch; local, recents and YouTube rows have no RSS to fetch.
    original_feed = (rss_parser.fetch_feed(feed_map[slug]['in'], podcast=podcast)
                     if has_upstream_audio(podcast) else None)
    if original_feed:
        parsed_feed = rss_parser.parse_feed(original_feed, source=slug)
        podcast_name = parsed_feed.feed.get('title', 'Unknown') if parsed_feed else 'Unknown'
        episodes = rss_parser.extract_episodes(
            original_feed, parsed_feed=parsed_feed, source=slug)
        # The whole feed is parsed either way, so cache every entry: a client
        # refresh HEADs N unprocessed episodes back to back, and caching only
        # the requested one would repeat the identical fetch+parse N times.
        found = None
        for ep in episodes:
            episode_lookup_cache.set(
                episode_lookup_key(slug, ep['id']), (ep, podcast_name))
            upstream_ids.add(ep['id'])
            if ep['id'] == episode_id:
                found = ep
        if found is not None:
            return found, podcast_name

    # Fallback: episode not in upstream RSS (dropped off due to age/cap).
    # Use the original_url stored in the database from discovery.
    episode = episode or db.get_episode(slug, episode_id)
    if episode and episode.get('original_url'):
        result = ({
            'id': episode_id,
            'url': episode['original_url'],
            'title': episode.get('title'),
            'description': episode.get('description'),
            'artwork_url': episode.get('artwork_url'),
            'published': episode.get('published_at'),
        }, episode.get('podcast_title', 'Unknown'))
        # Cache only when upstream really answered and lacks the episode. A
        # transient fetch failure (timeout, 5xx, open breaker) also lands here,
        # and caching it would pin the discovery-time URL for the full TTL.
        if original_feed:
            episode_lookup_cache.set(cache_key, result)
        return result

    if original_feed and not episode:
        lookup_miss_cache.set(slug, frozenset(upstream_ids))
    return None, None


def _head_upstream(slug, episode_id, original_url):
    """Proxy a HEAD request to the upstream audio URL.

    Audio enclosures are FEED_CONTENT: private addresses are refused on the
    initial URL and on every redirect hop.
    """
    try:
        resp = safe_head(
            original_url,
            trust=URLTrust.FEED_CONTENT,
            timeout=HTTP_TIMEOUT_API,
            # Real-world podcast CDNs (Megaphone, Art19, Acast, simplecast)
            # chain 6-8 redirects per asset request.
            max_redirects=HTTP_MAX_REDIRECTS_FEED,
            headers={'User-Agent': download_user_agent(db.get_podcast_by_slug(slug))},
            deadline=time.monotonic() + HEAD_UPSTREAM_DEADLINE_S,
        )
    except SSRFError as e:
        feed_logger.warning(f"[{slug}:{episode_id}] SSRF blocked in HEAD upstream: {e}")
        abort(502)
    except (requests.exceptions.RequestException, ResponseDeadlineError) as e:
        feed_logger.warning(f"[{slug}:{episode_id}] HEAD upstream failed: {e}")
        abort(503)

    if resp.status_code == 200:
        proxy_resp = Response('', status=200)
        for h in ('Content-Type', 'Accept-Ranges'):
            if h in resp.headers:
                proxy_resp.headers[h] = resp.headers[h]
        if 'Content-Length' in resp.headers:
            proxy_resp.content_length = int(resp.headers['Content-Length'])
        return proxy_resp
    abort(503)


def _published_processed_path(slug, episode_id, episode,
                             requested_version=None):
    current_version = published_episode_version(episode)
    if current_version is None:
        return None
    versions = []
    if (type(requested_version) is int
            and 0 <= requested_version <= current_version):
        versions.append(requested_version)
    if current_version not in versions:
        versions.append(current_version)
    for version in versions:
        path = storage.get_episode_path(slug, episode_id, version=version)
        if path.exists():
            return path
    return None


def _send_published(path, **kwargs):
    """send_file for a published cut, stamped with the version of the file served."""
    response = send_file(path, mimetype='audio/mpeg', **kwargs)
    response.headers[MEDIA_VERSION_HEADER] = str(version_of_audio_path(path))
    return response


def _stamp_current_version(response, slug, episode_id):
    """Header a transcript or chapters response with the episode's current media version."""
    state = db.get_episode_state(slug, episode_id)
    response.headers[MEDIA_VERSION_HEADER] = str((state or {}).get('processed_version') or 0)
    response.headers['Access-Control-Expose-Headers'] = MEDIA_VERSION_HEADER
    return response


def _audio_head_response(size=None):
    resp = Response(status=200)
    resp.headers['Content-Type'] = 'audio/mpeg'
    if size is None:
        resp.automatically_set_content_length = False
    else:
        resp.content_length = size
    return resp


def _empty_status_response(status, headers, length=None):
    response = Response(status=status, headers=headers)
    response.headers['Content-Type'] = 'audio/mpeg'
    response.automatically_set_content_length = False
    if length is not None:
        response.content_length = length
    return response


def _jit_audio_response(slug, episode_id, identity, start_source=None, may_start=None):
    """Hold-open JIT audio: the canonical declared-size layout when known, open-ended otherwise."""
    total = identity.get('declared_size')
    headers = {'Cache-Control': 'no-store'}
    if total:
        headers['Accept-Ranges'] = 'bytes'
        etag = identity.get('etag')
        if etag:
            headers['ETag'] = etag
        if_none_match = request.headers.get('If-None-Match', '')
        if etag and if_none_match and (
                if_none_match.strip() == '*'
                or etag in [tag.strip() for tag in if_none_match.split(',')]):
            return Response(status=304, headers=headers)
        range_header = request.headers.get('Range')
        if_range = request.headers.get('If-Range')
        if range_header and if_range and if_range != etag:
            range_header = None
        try:
            parsed = streaming_jit.parse_range_header(range_header, total)
        except streaming_jit.RangeNotSatisfiable:
            headers['Content-Range'] = f'bytes */{total}'
            return Response('', status=416, headers=headers)
        if parsed is None:
            start, end, status = 0, total - 1, 200
        else:
            start, end = parsed
            status = 206
            headers['Content-Range'] = f'bytes {start}-{end}/{total}'
        length = end - start + 1
        headers['Content-Length'] = str(length)
    else:
        try:
            start, end, status, range_headers = streaming_jit.parse_open_range(
                request.headers.get('Range'))
        except streaming_jit.RangeNotSatisfiable:
            return Response('', status=416, headers={'Content-Range': 'bytes */*'})
        headers['Accept-Ranges'] = 'bytes'
        headers.update(range_headers)
        length = end - start + 1 if end is not None else None
    if request.method == 'HEAD':
        return _empty_status_response(status, headers, length)
    response = streaming_jit.build_hold_response(
        db, storage, slug, episode_id, start=start, end=end,
        status=status, headers=headers, relay=is_culvert_request(),
        start_source=start_source, may_start=may_start,
        on_first_byte=lambda: _record_download(slug, episode_id),
    )
    if response is None:
        return Response('', status=503, headers={'Retry-After': '5'})
    return response


def _head_local(slug, episode_id, episode, podcast, requested_version=None):
    """HEAD the published local cut or retained original."""
    path = _published_processed_path(
        slug, episode_id, episode, requested_version)
    if path is None:
        path = storage.get_original_path(slug, episode_id)
    if path.exists():
        return _audio_head_response(path.stat().st_size)
    if is_youtube_feed(podcast):
        # Discovered video not downloaded yet: apps probe with HEAD before the first play.
        return _audio_head_response()
    abort(404)


def _stamp_jit_play(slug, episode_id, episode):
    """Mark a play as user intent unless a reprocess or requeue already owns the row."""
    episode = episode or {}
    if episode.get('reprocess_source') or episode.get('reprocess_mode'):
        return False
    db.upsert_episode(slug, episode_id,
                      reprocess_requested_at=utc_now_iso(),
                      reprocess_source=REPROCESS_SOURCE_JIT)
    return True


def _may_start_processing():
    """Whether this caller may start processing; read again at each resume of a held stream."""
    return feed_auth_enabled(db) or allow_public_processing(db)


def _jit_start_source(slug, podcast, ep_data, podcast_name=None):
    """The feed lookup's fields a resumed stream starts with; None falls back to the stored rows."""
    if not ep_data:
        return None
    return {
        'original_url': ep_data['url'], 'title': ep_data.get('title', 'Unknown'),
        'podcast_name': podcast_name or (podcast or {}).get('title') or slug,
        'description': ep_data.get('description'),
        'artwork_url': ep_data.get('artwork_url'), 'published': ep_data.get('published'),
        'rss_duration': ep_data.get('rss_duration'),
        'enclosure_length': ep_data.get('enclosure_length'),
    }


def _stream_hold_response(slug, episode_id, podcast, episode, ep_data=None, *, persist=True):
    """Serve the canonical JIT byte layout of a stream, holding until the bytes exist."""
    if episode_gate.awaiting_approval(db.get_episode_stream_state(slug, episode_id)):
        return _awaiting_approval_response(slug, episode_id)
    identity = streaming_jit.canonical_identity(
        storage, db, slug, episode_id,
        duration_hint=((ep_data or {}).get('rss_duration') or (episode or {}).get('rss_duration')),
        source_length=(ep_data or {}).get('enclosure_length'),
        persist=persist)
    return _jit_audio_response(
        slug, episode_id, identity,
        start_source=_jit_start_source(slug, podcast, ep_data),
        may_start=_may_start_processing)


def _feed_filtered(podcast, ep_data, episode=None):
    """Whether the feed's title or duration filters send this episode to its upstream audio (a feed with its own audio has none)."""
    if not has_upstream_audio(podcast):
        return False
    return episode_matches_feed_filters({
        'title': ep_data.get('title', 'Unknown'), 'description': ep_data.get('description'),
        'rss_duration': ep_data.get('rss_duration', (episode or {}).get('rss_duration'))}, podcast)


def _record_download(slug, episode_id):
    """Log a GET download for the history tab; never affects serving."""
    if not _is_client_fetch(include_web_player=True):
        return
    try:
        if not db.get_setting_bool('download_history_enabled', True):
            return
        line, headers = capture_request(
            request.method, request.path,
            request.query_string.decode('utf-8', 'replace'), request.headers)
        db.record_download(
            slug, episode_id, client_ip(),
            (request.user_agent.string or '')[:200],
            subscriber_key_id=getattr(g, 'subscriber_key_id', None),
            device_id=(getattr(g, 'feed_device', None) or {}).get('id'),
            request_line=line, request_headers=headers)
    except Exception as exc:
        feed_logger.debug(f"[{slug}:{episode_id}] download not recorded: {exc}")


# Per-process memo of the last served-RSS stamp per slug, saving a database round trip per poll.
_feed_request_stamped_at: dict[str, float] = {}
_FEED_MEMO_PRUNE_AT = 256


def _is_client_fetch(*, include_web_player=False):
    """A GET from a podcast client; HEAD probes never count, and the web UI's same-origin player
    only when include_web_player (download history lists it, fetch tracking does not)."""
    return (request.method == 'GET'
            and (include_web_player or request.headers.get('Sec-Fetch-Site') != 'same-origin'))


def _note_feed_request(slug):
    """Stamp a served-RSS fetch for dormant-feed tracking; never affects serving."""
    if not _is_client_fetch():
        return
    now = time.monotonic()
    last = _feed_request_stamped_at.get(slug)
    if last is not None and now - last < FEED_REQUEST_TOUCH_INTERVAL_SECONDS:
        return
    if len(_feed_request_stamped_at) >= _FEED_MEMO_PRUNE_AT:
        for stale, stamped in list(_feed_request_stamped_at.items()):
            if now - stamped >= FEED_REQUEST_TOUCH_INTERVAL_SECONDS:
                _feed_request_stamped_at.pop(stale, None)
    _feed_request_stamped_at[slug] = now
    try:
        db.touch_feed_request(slug, FEED_REQUEST_TOUCH_INTERVAL_SECONDS)
    except Exception as exc:
        feed_logger.debug(f"[{slug}] feed request not recorded: {exc}")


def _note_episode_fetch(slug, episode_id):
    """Stamp the first processed-audio serve for unfetched retention; never affects serving."""
    if not _is_client_fetch():
        return
    try:
        db.mark_episode_fetched(slug, episode_id)
    except Exception as exc:
        feed_logger.debug(f"[{slug}:{episode_id}] fetch not recorded: {exc}")


def _live_passthrough_response(slug, episode_id, entry):
    """200 following a pass-through download in progress, or None for the usual 503."""
    entry.wait_decided(passthrough_stream.FIRST_BYTES_WAIT_SECONDS)
    reader = entry.claim(_is_client_fetch())
    if reader is None:
        return None
    feed_logger.info(f"[{slug}:{episode_id}] Streaming pass-through download live")
    _record_download(slug, episode_id)
    return Response(
        entry.follow(reader), status=200, mimetype='audio/mpeg',
        direct_passthrough=True,  # keeps the follower as the app iterable, so a cancel can close it
        headers={'Content-Length': str(entry.length), 'Accept-Ranges': 'none',
                 'Cache-Control': 'no-store'})


def _stored_after_live_miss(slug, episode_id, requested_version):
    """The stored file when the job finished before the live stream could be claimed, else None."""
    episode = db.get_episode(slug, episode_id)
    if not episode or episode['status'] != EpisodeStatus.PROCESSED or episode.get('approval_pending_at'):
        return None
    file_path = _published_processed_path(slug, episode_id, episode, requested_version)
    if file_path is None:
        return None
    _record_download(slug, episode_id)
    _note_episode_fetch(slug, episode_id)
    return _send_published(file_path)


def _local_original_response(slug, episode_id, requested_version=None):
    """200 with the best available audio for a local-feed episode that isn't PROCESSED right now.

    Replaces the 503/410 that would otherwise be returned.

    Reprocess window: status can read pending/processing/failed while an earlier
    version's cut is still on disk (e.g. a second reprocess was requested; the
    first one's output is untouched until this run finishes). That cut file is
    preferred over the raw ad-laden original, which would hand listeners ads for
    as long as the reprocess takes, strictly worse than the 503 this avoids.
    Tries the exact version the URL requested (a client with a stale versioned
    RSS URL), then the DB's current processed_version, and falls back to the
    retained original only when neither exists. Returns None (caller falls back
    to its normal response) when nothing is retained.
    """
    episode = db.get_episode(slug, episode_id)
    # A gated episode must not fall back to its original while it reprocesses.
    if episode and episode.get('approval_pending_at') and not episode.get('approved_at'):
        return _awaiting_approval_response(slug, episode_id)
    processed_path = _published_processed_path(
        slug, episode_id, episode, requested_version)
    if processed_path is not None:
        feed_logger.info(
            f"[{slug}:{episode_id}] serving published processed file "
            "during reprocess window")
        _record_download(slug, episode_id)
        response = _send_published(processed_path, conditional=True)
        response.headers['Accept-Ranges'] = 'bytes'
        return response

    original_path = storage.get_original_path(slug, episode_id)
    if not original_path.exists():
        return None
    feed_logger.info(
        f"[{slug}:{episode_id}] serving retained original (episode not processed)")
    _record_download(slug, episode_id)
    response = send_file(original_path, mimetype='audio/mpeg', conditional=True)
    response.headers['Accept-Ranges'] = 'bytes'
    return response


def _permanently_failed_response():
    return Response("Episode processing has permanently failed after multiple attempts", status=410)


def _direct_audio_response(slug, episode_id, episode, feed_map):
    """302 to the publisher's audio for a direct feed; a URL that fails validation is a 404, and no run starts."""
    url = (episode or {}).get('original_url')
    if not url:
        ep_data, _ = _lookup_episode(slug, episode_id, feed_map, episode_row=episode)
        url = (ep_data or {}).get('url')
    try:
        reject_url_whitespace(url)
        target = validate_feed_source_url(url, db.get_podcast_row(slug))
    except (SSRFError, TypeError):
        feed_logger.warning(f"[{slug}:{episode_id}] Direct feed audio URL refused")
        abort(404)
    feed_logger.info(f"[{slug}:{episode_id}] Direct feed, redirecting to the publisher")
    return redirect(target, code=302)


def _blocked_agent_response(slug, episode_id, podcast, episode, feed_map, requested_version):
    """Where a blocked crawler is sent instead of a processing run."""
    if is_youtube_feed(podcast):
        if not (podcast.get('youtube_source_kind') and podcast.get('youtube_source_id')):
            abort(503)
        feed_logger.info(
            f"[{slug}:{episode_id}] JIT suppressed for blocked agent, redirecting to YouTube source")
        return redirect(youtube_source_link(podcast), code=302)
    if has_upstream_audio(podcast):
        ep_data, _ = _lookup_episode(slug, episode_id, feed_map, episode_row=episode)
        if not ep_data:
            abort(404)
        feed_logger.info(
            f"[{slug}:{episode_id}] JIT suppressed for blocked agent, serving original")
        return redirect(ep_data['url'], code=302)
    feed_logger.info(
        f"[{slug}:{episode_id}] JIT suppressed for blocked agent, serving local original")
    original_response = _local_original_response(slug, episode_id, requested_version)
    if original_response is not None:
        return original_response
    if episode and episode['status'] == EpisodeStatus.PERMANENTLY_FAILED:
        return _permanently_failed_response()
    abort(503)


def register_routes(app):
    """Register all routes on the Flask app."""
    global STATIC_DIR

    STATIC_DIR = Path(__file__).parent.parent.parent / 'static' / 'ui'

    # ========== Web UI Static File Serving ==========

    @app.route('/')
    def root_redirect():
        """Send a bare host:port visit to the UI instead of a 404."""
        return redirect(public_path('/ui/'), code=302)

    @app.route('/ui/')
    @app.route('/ui/<path:path>')
    def serve_ui(path=''):
        """Serve React UI static files.

        Cache headers vary per file class: Vite-fingerprinted ``assets/*`` are
        immutable (1 year); ``index.html`` must revalidate on every load so a
        deploy is picked up; everything else gets a 1 hour cap.
        """
        if not STATIC_DIR.exists():
            return "UI not built. Run 'npm run build' in frontend directory.", 404

        # safe_join returns None on traversal attempts (e.g. '../secret').
        safe_path = safe_join(str(STATIC_DIR), path) if path else None

        if path and path.startswith('assets/'):
            if not safe_path or not os.path.isfile(safe_path):
                return "Asset not found", 404
            response = send_from_directory(STATIC_DIR, path)
            response.headers['Cache-Control'] = 'public, max-age=31536000, immutable'
            return response

        is_file = bool(path and safe_path and os.path.isfile(safe_path))
        # Unknown paths are SPA routes and get index.html; a cached copy of
        # these files would delay update detection, so they always revalidate.
        if not is_file or path in _REVALIDATED_UI_FILES:
            name = path if is_file else 'index.html'
            if config.URL_PREFIX:
                return _prefixed_ui_response(STATIC_DIR, name)
            response = send_from_directory(STATIC_DIR, name)
            response.headers['Cache-Control'] = 'no-cache, must-revalidate'
            return response

        response = send_from_directory(STATIC_DIR, path)
        response.headers['Cache-Control'] = 'public, max-age=3600'
        return response

    # /api/v1/docs and /api/v1/openapi.yaml are defined in
    # src/api/system.py so the blueprint's check_auth gate applies.

    # ========== Browser Icon Routes ==========
    # Short-circuit favicon/apple-touch-icon requests so they don't fall through
    # to the /<slug> feed route and trigger expensive DB lookups.

    @app.route('/pair/<token>')
    @limiter.limit('30 per minute')
    def serve_pair_page(token):
        """Serve the phone pairing page under the Mac app; 404 when outside the app or expired."""
        if pairing_tokens.launcher_secret() is None or not TOKEN_RE.fullmatch(token):
            abort(404)
        name_base = urlsplit(local_name_base_url() or '')
        connect = f"'self' {name_base.scheme}://{name_base.netloc}" if name_base.netloc else "'self'"
        response = send_from_directory(PAIR_PAGE_DIR, 'index.html', max_age=0)
        if response.status_code == 200 and live_token_expiry(db, token) is None:
            response.status_code = 404
        response.headers.update(PRIVATE_HEADERS)
        response.headers['Content-Security-Policy'] = (
            f"default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; connect-src {connect}; "
            "base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
        return response

    @app.route('/pair-assets/<name>')
    @limiter.limit('60 per minute')
    def serve_pair_asset(name):
        """Serve the pairing page script and stylesheet; 404 outside the Mac app."""
        if name not in PAIR_PAGE_ASSETS or pairing_tokens.launcher_secret() is None:
            abort(404)
        response = send_from_directory(PAIR_PAGE_DIR, name, max_age=0)
        response.headers['Cache-Control'] = 'no-cache'
        return response

    @app.route('/favicon.ico')
    def favicon():
        response = send_from_directory(STATIC_DIR, 'favicon.svg')
        response.headers['Content-Type'] = 'image/svg+xml'
        return response

    @app.route('/apple-touch-icon.png')
    @app.route('/apple-touch-icon-precomposed.png')
    @app.route('/apple-touch-icon-120x120.png')
    @app.route('/apple-touch-icon-120x120-precomposed.png')
    def apple_touch_icon():
        return send_from_directory(STATIC_DIR, 'apple-touch-icon.png')

    # ========== RSS Feed Routes ==========

    @app.route('/<slug>')
    @validate_slug_param
    @require_feed_key
    @log_request_detailed
    def serve_rss(slug):
        """Serve modified RSS feed."""
        # Import here to use the module-level get_feed_map (patchable)
        import main_app.routes as _routes
        from main_app.feeds import refresh_rss_feed

        feed_map = _routes.get_feed_map()

        if slug not in feed_map:
            # Do not trigger a full refresh on every unknown slug: bots probe
            # random slugs and each probe would fire an outbound request per
            # subscribed feed. The scheduled refresher keeps feed_map current; a
            # bogus slug just 404s.
            feed_logger.info(f"[{slug}] Feed not found (no refresh-on-miss)")
            abort(404)

        _note_feed_request(slug)
        feed_direct = db.is_direct_feed_slug(slug)

        # Check if RSS cache exists or is stale
        cached_rss = storage.get_rss(slug)
        cached_base = None
        trusted = None
        last_checked, last_attempt = db.get_podcast_rss_freshness(slug)

        should_refresh = False
        refreshed = False
        force_refresh = False  # Force full fetch bypasses 304 for cache repairs
        if not cached_rss:
            should_refresh = True
            force_refresh = True  # No cache, must get full content (can't use 304)
            feed_logger.info(f"[{slug}] No RSS cache, refreshing")
        else:
            # Repairs re-render from the upstream feed, so each one waits out the refresh hold and a
            # minimum gap after the last attempt: a mismatch a refresh cannot fix never fetches per request.
            cached_rss = _update_cache(slug, cached_rss, lambda text: _stamped(slug, text))
            trusted = _trusted_cache(slug, cached_rss)
            if trusted is not None:
                cached_rss = trusted
            cached_base = extract_cached_base_url(cached_rss)
            repair = None
            if extract_cached_render_version(cached_rss) != RSS_RENDER_VERSION:
                repair = "renderer version mismatch"
            elif extract_cached_direct(cached_rss) != feed_direct:
                repair = "render mode mismatch"  # served in its own mode until the re-render
            elif trusted is None:
                repair = "cache cannot be trusted"
            if repair and _repair_allowed(slug, last_attempt, unmarked=trusted is None):
                should_refresh = True
                force_refresh = True
                feed_logger.info(f"[{slug}] cached RSS {repair}, forcing refresh")
            elif repair:
                feed_logger.debug(f"[{slug}] cached RSS {repair}; repair waits for the refresh hold")
        if not should_refresh and (last_checked or last_attempt):
            checked_at = parse_iso_utc(last_checked)
            if last_checked and checked_at is None:
                should_refresh = True
            else:
                now = datetime.now(timezone.utc)
                # last_checked_at is success-only; count any refresh attempt so a failing feed is not refetched on every request.
                # A timestamp ahead of the clock is ignored so it cannot hold the feed stale.
                seen = [t for t in (checked_at, parse_iso_utc(last_attempt)) if t and t <= now]
                age_minutes = (now - max(seen)).total_seconds() / 60 if seen else None
                if age_minutes is None or age_minutes > 15:
                    held_until = db.get_refresh_hold_until(slug)
                    if held_until:
                        # A failing feed's backoff or a host's Retry-After: client polls must not cut the wait short.
                        feed_logger.debug(f"[{slug}] RSS cache stale, refresh held until {held_until.isoformat()}")
                    else:
                        should_refresh = True
                        age_text = 'unknown age' if age_minutes is None else f'{age_minutes:.0f}min'
                        feed_logger.info(f"[{slug}] RSS cache stale ({age_text}), refreshing")

        if should_refresh:
            if force_refresh or not cached_rss:
                # No serveable cache (missing, BASE_URL mismatch, or feed-key
                # mismatch): the client must wait for the synchronous refresh.
                refresh_rss_feed(slug, feed_map[slug]['in'], force=force_refresh,
                                 lock_timeout=RSS_BUILD_LOCK_WAIT_S)
                refreshed = True
                cached_rss = storage.get_rss(slug)
                cached_base = extract_cached_base_url(cached_rss) if cached_rss else None
            else:
                # Stale-while-revalidate: valid cached RSS exists and only the
                # 15-min freshness window lapsed. Serve the cache now and refresh
                # in the background instead of blocking on the upstream fetch.
                feed_logger.info(
                    f"[{slug}] Serving cached RSS, refresh kicked to background")
                _kick_background_refresh(slug, feed_map[slug]['in'])

        if refreshed:
            trusted = _trusted_cache(slug, cached_rss) if cached_rss else None
            cached_base = extract_cached_base_url(trusted) if trusted else None
        if cached_rss:
            cached_rss = trusted
            if cached_rss is None:
                feed_logger.warning(f"[{slug}] cached RSS cannot be trusted, not served until it is re-rendered")
                busy = Response('', status=503)
                busy.headers['Retry-After'] = str(RSS_BUSY_RETRY_AFTER_S)
                return busy
        if cached_rss:
            feed_logger.info(f"[{slug}] Serving RSS feed")
            direct = extract_cached_direct(cached_rss)  # the document's mode, not the feed's current one
            personalized = _personalize_rss_for_key(cached_rss)
            served = (_on_remote_address(personalized, cached_base, direct) if is_culvert_request()
                      else _on_media_address(_on_served_address(personalized, cached_base, slug, direct), slug, direct))
            if _serves_a_foreign_key(served, slug, cached_base, direct):
                feed_logger.warning(f"[{slug}] feed held back: it holds a key the request did not present")
                busy = Response('', status=503)
                busy.headers['Retry-After'] = str(RSS_BUSY_RETRY_AFTER_S)
                return busy
            return _conditional_feed_response(served, 'application/rss+xml')
        else:
            feed_logger.error(f"[{slug}] RSS feed not available")
            busy = Response('', status=503)
            busy.headers['Retry-After'] = str(RSS_BUSY_RETRY_AFTER_S)
            return busy

    @app.route('/episodes/<slug>/<episode_id>.mp3')
    @app.route('/episodes/<slug>/<episode_id>-v<int:requested_version>.mp3')
    @validate_slug_and_episode_params
    @require_feed_key
    @log_request_detailed
    def serve_episode(slug, episode_id, requested_version=None):
        """Serve processed episode audio (JIT processing).

        Two URL shapes are accepted:
        - ``/episodes/<slug>/<episode_id>.mp3`` (legacy, unversioned) serves the
          DB's current ``processed_version``, so stale RSS URLs get the latest cut.
        - ``/episodes/<slug>/<episode_id>-v<N>.mp3`` serves that exact version
          if the file exists, or the current version as a fallback.
        """
        import main_app.routes as _routes
        from main_app.processing import start_background_processing

        relay = is_culvert_request()
        head = request.method == 'HEAD'

        feed_map = _routes.get_feed_map()

        if slug not in feed_map:
            feed_logger.info(f"[{slug}] Feed not found for episode {episode_id} (no refresh-on-miss)")
            abort(404)

        # Check episode status
        episode = db.get_episode(slug, episode_id)
        status = episode['status'] if episode else None

        # A direct feed never serves or starts audio of its own, even where processed audio is still on disk.
        if episode.get('feed_direct_enabled') if episode else db.is_direct_feed_slug(slug):
            return _direct_audio_response(slug, episode_id, episode, feed_map)

        if status == EpisodeStatus.PROCESSED:
            if episode.get('approval_pending_at'):
                return _awaiting_approval_response(slug, episode_id)
            file_path = _published_processed_path(
                slug, episode_id, episode, requested_version)
            if file_path is not None:
                feed_logger.info(
                    f"[{slug}:{episode_id}] Cache hit for published audio"
                )
                _record_download(slug, episode_id)
                if not episode.get('first_fetched_at'):
                    _note_episode_fetch(slug, episode_id)
                return _send_published(file_path)
            else:
                feed_logger.error(
                    f"[{slug}:{episode_id}] Published processed file missing")
                status = None

        # Fetched once and reused below (status branches, HEAD branch,
        # title-blacklist guard). Placed after the PROCESSED fast-return above,
        # the hottest path in the app, which must not pay for a row it never uses.
        podcast = db.get_podcast_by_slug(slug)
        serves_own_audio = not has_upstream_audio(podcast)

        # A blocked crawler never starts processing; it gets the origin audio or source page.
        if request.method == 'GET':
            blocked_agents = resolve_jit_blocked_user_agents(
                db.get_setting('jit_blocked_user_agents'))
            if user_agent_is_jit_blocked(request.headers.get('User-Agent'), blocked_agents):
                return _blocked_agent_response(
                    slug, episode_id, podcast, episode, feed_map, requested_version)

        if status == EpisodeStatus.PERMANENTLY_FAILED:
            ep_key = f"{slug}:{episode_id}"
            if ep_key not in _permanently_failed_warned:
                _permanently_failed_warned.add(ep_key)
                feed_logger.warning(f"[{ep_key}] Episode permanently failed, not retrying")
            else:
                feed_logger.debug(f"[{ep_key}] Episode permanently failed (already warned)")
            # A local feed always has its original mp3 on disk; a listener
            # should never be blanked by a permanently-failed ad-removal
            # pass when the untouched source audio is right there.
            if serves_own_audio:
                original_response = _routes._local_original_response(slug, episode_id, requested_version)
                if original_response is not None:
                    return original_response
            return _permanently_failed_response()

        stream_action = streaming_jit.decide_serve(
            db, storage, slug, episode_id, podcast, episode, relay=relay, head=head, may_start=_may_start_processing)
        if stream_action == streaming_jit.SERVE_HOLD:
            resp = _stream_hold_response(slug, episode_id, podcast, episode, persist=not head)
            if not head and serves_own_audio and resp.status_code == 503:
                original_response = _routes._local_original_response(slug, episode_id, requested_version)
                if original_response is not None:
                    return original_response
            return resp

        if status in (EpisodeStatus.FAILED, EpisodeStatus.STREAMED):
            # No preview or no streaming for this caller: the failed episode's retry gate.
            retry_count = episode.get('retry_count', 0) or 0
            refusal = episode_gate.failed_retry_refusal(episode)
            if refusal and refusal[0] == 'max_retries':
                feed_logger.warning(f"[{slug}:{episode_id}] Max retries ({MAX_EPISODE_RETRIES}) exceeded, marking permanently failed")
                db.upsert_episode(slug, episode_id, status=EpisodeStatus.PERMANENTLY_FAILED.value)
                if serves_own_audio:
                    original_response = _routes._local_original_response(slug, episode_id, requested_version)
                    if original_response is not None:
                        return original_response
                return _permanently_failed_response()
            # Cooldown check - don't retry if failed recently (gives CDN time to propagate)
            if refusal:
                wait_remaining = refusal[1]
                feed_logger.debug(f"[{slug}:{episode_id}] Failed recently, cooldown {wait_remaining}s left (retry {retry_count})")
                if serves_own_audio:
                    original_response = _routes._local_original_response(slug, episode_id, requested_version)
                    if original_response is not None:
                        return original_response
                return Response(
                    "Episode processing failed recently, retrying soon",
                    status=503,
                    headers={'Retry-After': str(max(wait_remaining, 30))}
                )

            feed_logger.info(f"[{slug}:{episode_id}] Retrying failed episode (attempt {retry_count + 1}/{MAX_EPISODE_RETRIES})")
            status = None

        elif status == EpisodeStatus.PROCESSING:
            feed_logger.info(f"[{slug}:{episode_id}] Currently processing")
            if serves_own_audio:
                original_response = _routes._local_original_response(slug, episode_id, requested_version)
                if original_response is not None:
                    return original_response
            return Response(
                "Episode is being processed",
                status=503,
                headers={'Retry-After': '30'}
            )

        # HEAD requests should not trigger processing; they report the same
        # response GET would, without starting a run.
        if head and status != EpisodeStatus.PROCESSED:
            ep_data, _ = _routes._lookup_episode(slug, episode_id, feed_map, episode_row=episode)
            if ep_data:
                if (stream_action == streaming_jit.SERVE_START
                        and episode is not None
                        and _may_start_processing()
                        and not _feed_filtered(podcast, ep_data, episode)):
                    return _stream_hold_response(slug, episode_id, podcast, episode, ep_data, persist=False)
                if serves_own_audio:
                    return _routes._head_local(
                        slug, episode_id, episode, podcast, requested_version)
                return _routes._head_upstream(slug, episode_id, ep_data['url'])
            abort(404)

        if is_youtube_feed(podcast) and not yt_settings.enabled(db):
            return Response('YouTube feeds are disabled in Settings', status=503)

        # Need to process - find original URL from RSS
        if not feed_auth_enabled(db) and not allow_public_processing(db):
            return Response(
                'Public requests cannot start episode processing',
                status=503,
            )
        ep_data, podcast_name = _routes._lookup_episode(slug, episode_id, feed_map, episode_row=episode)
        if not ep_data:
            feed_logger.error(f"[{slug}:{episode_id}] Episode not found in RSS or database")
            abort(404)

        original_url = ep_data['url']
        episode_title = ep_data.get('title', 'Unknown')
        episode_description = ep_data.get('description')
        episode_artwork_url = ep_data.get('artwork_url')

        # Filtered subscribed episodes serve upstream audio without processing.
        # Reuses the podcast row fetched above instead of separate per-column queries.
        if _feed_filtered(podcast, ep_data, episode):
            feed_logger.info(f"[{slug}:{episode_id}] Matched feed filters, serving original: {episode_title}")
            return redirect(original_url, code=302)

        # A device key that would start processing reserves a counted request first, so concurrent starts cannot pass the limit.
        profile_id = getattr(g, 'feed_profile_id', None)
        already_queued = profile_id is not None and (
            status == EpisodeStatus.PENDING or db.get_episode_job_states([episode_id]).get((slug, episode_id)) is not None)
        ledger = _AudioRequestLedger(profile_id, slug, episode_id, podcast)
        if profile_id is not None and not already_queued and not ledger.reserve():
            if serves_own_audio:
                original_response = _routes._local_original_response(slug, episode_id, requested_version)
                if original_response is not None:
                    return original_response
            if ledger.failed:
                return Response('Could not record the request, retry soon', status=503, headers={'Retry-After': '30'})
            return daily_limit_response(db)

        def enqueue_play():
            feed_priority = db.get_podcast_queue_priority(slug)
            priority = compute_queue_priority(
                feed_priority, ep_data.get('published'), manual=True)
            db.upsert_episode_for_processing(
                slug, episode_id, original_url, episode_title,
                ep_data.get('published'), episode_description, priority=priority)
            status_service.queue_episode(slug, episode_id, episode_title, podcast_name)

        # Streaming JIT (#1235): request a stream and hold the connection while the stream lane runs it;
        # a refusal leaves nothing queued and the classic path below answers.
        if stream_action == streaming_jit.SERVE_START and episode is not None:
            with ledger.releasing_on_error():
                stream_started = streaming_jit.request_stream_start(
                    db, storage, slug, episode_id, relay=relay,
                    source=_jit_start_source(slug, podcast, ep_data, podcast_name))
            if stream_started:
                if already_queued:
                    ledger.note_uncounted()
                resp = _stream_hold_response(slug, episode_id, podcast, episode, ep_data)
                if serves_own_audio and resp.status_code == 503:
                    original_response = _routes._local_original_response(slug, episode_id, requested_version)
                    if original_response is not None:
                        return original_response
                return resp

        live = None
        with ledger.releasing_on_error():
            # An own-audio play is user intent; acquire treats a stamp as manual, never over an existing one.
            if serves_own_audio:
                _stamp_jit_play(slug, episode_id, episode)

            # A plain GET of a pass-through episode can follow the download live.
            if (request.method == 'GET' and 'Range' not in request.headers and not serves_own_audio
                    and resolve_processing_mode(podcast, episode) == PROCESSING_MODE_PASSTHROUGH):
                live = passthrough_stream.expect(slug, episode_id)

        # Start background processing (non-blocking)
        started = False
        live_response = None
        try:
            with ledger.releasing_on_error():
                started, reason = start_background_processing(
                    slug, episode_id, original_url, episode_title,
                    podcast_name, episode_description, episode_artwork_url,
                    published_at=ep_data.get('published'))
            if started and live is not None:
                live_response = _live_passthrough_response(slug, episode_id, live)
        finally:
            # A no-op once the job has adopted the entry.
            if live is not None:
                passthrough_stream.abandon(slug, episode_id, live)

        if started:
            if already_queued:
                ledger.note_uncounted()
            feed_logger.info(f"[{slug}:{episode_id}] Started background processing")
            if live_response is not None:
                return live_response
            if live is not None:
                stored = _stored_after_live_miss(slug, episode_id, requested_version)
                if stored is not None:
                    return stored
            busy = Response(
                "Episode processing started, please retry",
                status=503,
                headers={'Retry-After': '30'}
            )
        elif reason == "already_processing":
            ledger.release()
            ledger.note_uncounted()
            feed_logger.info(f"[{slug}:{episode_id}] Already processing")
            busy = Response(
                "Episode is being processed",
                status=503,
                headers={'Retry-After': '30'}
            )
        else:
            # Queue is busy: this must reach the real work queue the drainer reads,
            # not only the status file the UI shows. The user-intent mark gets it
            # past the drainer's auto-process gate on a feed with auto-process off.
            # Never over an existing stamp: relabelling a person's reprocess as a
            # play request would let automatic policies act on their run.
            with ledger.releasing_on_error():
                if not serves_own_audio:
                    _stamp_jit_play(slug, episode_id, episode)
                enqueue_play()
            if already_queued:
                ledger.note_uncounted()
            queue_position = status_service.get_queue_position(slug, episode_id)
            feed_logger.info(f"[{slug}:{episode_id}] Queue busy ({reason}), queued at position {queue_position}")
            busy = Response(
                json.dumps({
                    'status': 'queued',
                    'message': f'Episode queued for processing at position {queue_position}',
                    'queuePosition': queue_position,
                    'retryAfter': 60
                }),
                status=503,
                mimetype='application/json',
                headers={'Retry-After': '60'}
            )
        # A stream another request started since the early decision is joined, not answered with the queue 503.
        if streaming_jit.decide_serve(
                db, storage, slug, episode_id, podcast, db.get_episode_stream_state(slug, episode_id),
                relay=relay, head=head, may_start=_may_start_processing) == streaming_jit.SERVE_HOLD:
            return _stream_hold_response(slug, episode_id, podcast, episode, ep_data)
        if serves_own_audio:
            original_response = _routes._local_original_response(slug, episode_id, requested_version)
            if original_response is not None:
                return original_response
        return busy

    @app.route('/episodes/<slug>/<episode_id>.vtt')
    @validate_slug_and_episode_params
    @require_feed_key
    @log_request_detailed
    def serve_transcript_vtt(slug, episode_id):
        """Serve VTT transcript for episode (Podcasting 2.0)."""
        vtt_content = storage.get_transcript_vtt(slug, episode_id)
        if not vtt_content:
            feed_logger.info(f"[{slug}:{episode_id}] VTT transcript not found")
            abort(404)

        feed_logger.info(f"[{slug}:{episode_id}] Serving VTT transcript")
        # Podcasting 2.0 clients fetch transcripts cross-origin from the player
        # host; Access-Control-Allow-Origin: * is intentional and spec-standard.
        # No credentials are involved; the endpoint carries no session.
        response = Response(vtt_content, mimetype='text/vtt')
        response.headers['Access-Control-Allow-Origin'] = '*'
        response.headers['Cache-Control'] = 'private, no-cache'
        return _stamp_current_version(response, slug, episode_id)

    @app.route('/episodes/<slug>/<episode_id>/chapters.json')
    @validate_slug_and_episode_params
    @require_feed_key
    @log_request_detailed
    def serve_chapters_json(slug, episode_id):
        """Serve chapters JSON for episode (Podcasting 2.0)."""
        chapters = storage.get_chapters_json(slug, episode_id)
        if not chapters:
            feed_logger.info(f"[{slug}:{episode_id}] Chapters not found")
            abort(404)

        feed_logger.info(f"[{slug}:{episode_id}] Serving chapters JSON")
        # Podcasting 2.0 chapters.json is fetched cross-origin by
        # podcast players; the wildcard Access-Control-Allow-Origin
        # is intentional. No credentials travel with the request.
        remote = _remote_address_or_503() if is_culvert_request() else None
        supplied_key = request.args.get('key') if (remote or feed_auth_enabled(db)) else None
        media = None if remote else _media_base_for(slug, bool(supplied_key))

        def image_url(path, _filename):
            url = (to_remote(path, get_base_url(), remote) if remote
                   else (media or served_base_url()).rstrip('/') + path)
            return url + '?' + urlencode({'key': supplied_key}) if supplied_key else url

        body = served_chapters_body(chapters, slug, episode_id, image_url)
        response = Response(json.dumps(body), mimetype='application/json+chapters')
        response.headers['Access-Control-Allow-Origin'] = '*'
        response.headers['Cache-Control'] = 'private, no-cache'
        return _stamp_current_version(response, slug, episode_id)

    @app.route('/episodes/<slug>/<episode_id>/chapter-images/<filename>')
    @validate_slug_and_episode_params
    @require_feed_key
    @log_request_detailed
    def serve_chapter_image(slug, episode_id, filename):
        """Serve a local JPEG/PNG extracted from an embedded chapter."""
        result = storage.get_chapter_image(slug, episode_id, filename)
        if not result:
            abort(404)
        image_data, content_type = result
        response = Response(image_data, mimetype=content_type)
        response.headers['X-Content-Type-Options'] = 'nosniff'
        response.headers['Content-Security-Policy'] = "default-src 'none'"
        response.headers['Access-Control-Allow-Origin'] = '*'
        return response

    @app.route('/episodes/<slug>/<episode_id>/artwork')
    @validate_slug_and_episode_params
    @require_feed_key
    @log_request_detailed
    def serve_episode_artwork(slug, episode_id):
        """Serve a cached per-episode cover art (local feeds; issue #617).

        Never fetches on demand: the cache is populated out of band. 404 when
        nothing is cached, same as the transcript/chapters routes.
        """
        result = storage.episode_artwork_file(slug, episode_id)
        if not result:
            feed_logger.info(f"[{slug}:{episode_id}] Episode artwork not found")
            abort(404)
        response = image_response(*result)
        response.headers['Access-Control-Allow-Origin'] = '*'
        return response

    @app.route('/<slug>/cover-minuspod.jpg')
    @app.route('/<slug>/cover-minuspod-<token>.jpg')
    @app.route('/episodes/<slug>/cover-minuspod.jpg')
    @app.route('/episodes/<slug>/cover-minuspod-<token>.jpg')
    @validate_slug_param
    @require_feed_key
    @log_request_detailed
    def serve_minuspod_cover(slug, token=None):
        """Serve the MinusPod-badged podcast-level cover art (issue #420).

        The served feed points its channel image at /<slug>/cover-minuspod-<token>.jpg
        when the watermark setting is on. The <token> is a content hash that
        cache-busts a changed cover/badge while the URL still ends in .jpg (podcast
        apps reject query-string tokens); it is ignored for serving, since the
        current variant always matches. The token-less and /episodes/ paths stay
        as back-compat aliases for apps that cached an earlier URL.

        Falls back to the plain source cover via storage.get_artwork when the
        watermark setting is off or compositing failed: a local feed's channel
        <image> always points at this route (unlike a subscribed feed, which can
        use the upstream URL), and a compositing failure must not 404 a feed with
        cached artwork.
        """
        result = None
        if db.get_setting_bool('artwork_watermark_enabled', False):
            result = storage.get_watermarked_artwork(slug)
        if not result:
            result = storage.get_artwork(slug)
        if not result:
            abort(404)
        image_data, content_type = result
        response = Response(image_data, mimetype=content_type)
        response.headers['X-Content-Type-Options'] = 'nosniff'
        response.headers['Content-Security-Policy'] = "default-src 'none'"
        response.headers['Access-Control-Allow-Origin'] = '*'
        return response

    @app.route('/health')
    @log_request_detailed
    def health_check():
        """Health check endpoint."""
        import main_app.routes as _routes
        from utils.app_version import APP_VERSION
        version = APP_VERSION

        feed_map = _routes.get_feed_map()
        return {'status': 'ok', 'feeds': len(feed_map), 'version': version}
