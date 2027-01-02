"""Adding a feed to the server for a device: validate the address, fetch it once, key it, and create it as a direct feed."""
import logging
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from dataclasses import dataclass
from urllib.parse import urlsplit

from flask import current_app
from slugify import slugify

import run_context
import webhook_service
from config import PROCESSING_MODE_COLUMN_UPDATES, PROCESSING_MODE_STANDARD, is_direct_feed
from database.client_settings import client_bool_setting
from database.follows import ROUTE_DIRECT, ROUTE_MINUSPOD
from database.podcasts import BUILTIN_FEED_SLUGS
from rss_parser import RSSParser
from utils.http import log_ssrf_failure, safe_url_for_log
from utils.safe_http import DEVICE_ADDED_FEED, validate_feed_source_url
from utils.source_guid import derived_guid, device_feed_identity, resolve_source_guid
from utils.url import SSRFError, classify_ssrf, reject_url_whitespace
from utils.validation import is_valid_slug

logger = logging.getLogger('podcast.client')

MAX_URL_LENGTH = 2048
FETCH_TIMEOUT_S = 15
# Feeds fetched at once for one match request, the time one of them may take, and the time the whole request may take.
MATCH_WORKERS = 8
MATCH_ITEM_SECONDS = 20
MATCH_CEILING_SECONDS = 60

# Fixed error categories: what a device is told about a failed add, never a fetched body or an address.
INVALID_URL = 'invalid_url'
BLOCKED_ADDRESS = 'blocked_address'
UNREACHABLE = 'unreachable'
TIMEOUT = 'timeout'
NOT_A_FEED = 'not_a_feed'
DAILY_LIMIT = 'daily_limit'
INTERNAL = 'internal_error'

CATEGORY_TEXT = {
    INVALID_URL: 'The feed address is not valid',
    BLOCKED_ADDRESS: 'The feed address is not allowed',
    UNREACHABLE: 'The feed could not be fetched',
    TIMEOUT: 'The feed took too long to answer; try again',
    NOT_A_FEED: 'The address did not return a podcast feed',
    DAILY_LIMIT: 'The daily limit of new feeds is reached',
    INTERNAL: 'The feed could not be added; try again',
}
# Categories a client may retry without changing the request.
RETRYABLE = frozenset({TIMEOUT, DAILY_LIMIT, INTERNAL})


class FeedAddError(Exception):
    """A feed that cannot be added; `category` is one of the fixed categories above."""

    def __init__(self, category: str):
        super().__init__(category)
        self.category = category

    @property
    def message(self) -> str:
        return CATEGORY_TEXT[self.category]


@dataclass(frozen=True)
class FetchedFeed:
    """What one fetch of a feed address tells the server about the show."""
    url: str
    title: str
    source_guid: str | None
    source_guid_status: str
    show_key: str
    canonical: str


def check_feed_url(url) -> str:
    """The address, trimmed, when it may be fetched; raises FeedAddError. Refuses before any request is made."""
    if not isinstance(url, str) or not url.strip() or len(url) > MAX_URL_LENGTH:
        raise FeedAddError(INVALID_URL)
    url = url.strip()
    try:
        reject_url_whitespace(url)
        validate_feed_source_url(url, DEVICE_ADDED_FEED)
    except SSRFError as exc:
        log_ssrf_failure(logger, 'client feed add', exc, None, with_reason=False)
        kind = classify_ssrf(str(exc))[0]
        raise FeedAddError({'invalid_url': INVALID_URL, 'dns': UNREACHABLE}.get(kind, BLOCKED_ADDRESS)) from None
    return url


def fetch_feed(parser: RSSParser, url: str) -> FetchedFeed:
    """Fetch a checked address once and work out the show's title and key; raises FeedAddError."""
    meta: dict = {}
    content, _, _ = parser.fetch_feed_conditional(
        url, timeout=FETCH_TIMEOUT_S, podcast=DEVICE_ADDED_FEED, meta=meta, log_ssrf_reason=False)
    if not content:
        kind = meta.get('kind')
        if kind == 'timeout':
            raise FeedAddError(TIMEOUT)
        if kind in ('blocked_address', 'insecure_redirect'):
            raise FeedAddError(BLOCKED_ADDRESS)
        if kind == 'invalid_url':
            raise FeedAddError(INVALID_URL)
        raise FeedAddError(NOT_A_FEED if kind == 'not_feed' else UNREACHABLE)
    parsed = parser.parse_feed(content, source=safe_url_for_log(url))
    if not (parsed and parsed.feed and (parsed.feed.get('title') or parsed.entries)):
        raise FeedAddError(NOT_A_FEED)
    identity = parser.extract_source_identity(parser.find_channel_element(content))
    guid, status = resolve_source_guid(
        url, permanent_url=meta.get('permanent_url'), moved_url=identity['moved_url'],
        declared=identity['declared_guid'], blocked=identity['blocked'], generator=identity['generator'])
    title = (parsed.feed.get('title') or '').strip()
    canonical = meta.get('permanent_url') or url
    return FetchedFeed(url, title, guid, status, guid or derived_guid(url), canonical)


def _free_slug(db, title: str, url: str) -> str:
    """A valid slug no feed holds yet, from the title or else the host."""
    base = slugify(title) if title else ''
    if not base or base.isdigit():
        base = slugify(urlsplit(url).hostname or '')
    base = base[:190] or 'feed'
    for n in range(1, 50):
        candidate = base if n == 1 else f'{base}-{n}'
        if is_valid_slug(candidate) and candidate not in BUILTIN_FEED_SLUGS and db.get_podcast_row(candidate) is None:
            return candidate
    raise FeedAddError(INTERNAL)


def route_for_feed(db, podcast: dict, requested: str | None) -> tuple[str, bool]:
    """(route, refused) for a request on an existing feed; starts processing a direct feed when the server lets a device do so.

    No request: a direct feed stays direct and any other feed is followed through MinusPod.
    """
    direct = is_direct_feed(podcast)
    if requested is None:
        return (ROUTE_DIRECT if direct else ROUTE_MINUSPOD), False
    if requested == ROUTE_DIRECT or not direct:
        return requested, False
    if not client_bool_setting(db, 'deviceCanAddProcessedShow'):
        return ROUTE_DIRECT, True
    db.update_podcast(podcast['slug'], **PROCESSING_MODE_COLUMN_UPDATES[PROCESSING_MODE_STANDARD],
                      auto_process_override='true')
    podcast.update(PROCESSING_MODE_COLUMN_UPDATES[PROCESSING_MODE_STANDARD], auto_process_override='true')
    return ROUTE_MINUSPOD, False


def create_feed(db, fetched: FetchedFeed, requested: str | None, profile_id: int) -> tuple[dict, str, bool]:
    """Create the fetched feed as a direct feed, or a standard auto-processed one when the device asked and may; (row, route, refused)."""
    processed = requested == ROUTE_MINUSPOD and client_bool_setting(db, 'deviceCanAddProcessedShow')
    # A feed a device adds is keyed by its own address, never by a guid or a redirect it claims.
    guid, status = device_feed_identity(fetched.url, fetched.source_guid_status)
    updates = {'source_guid': guid, 'source_guid_status': status}
    updates.update(PROCESSING_MODE_COLUMN_UPDATES[PROCESSING_MODE_STANDARD] if processed else {'direct_enabled': 1})
    if processed:
        updates['auto_process_override'] = 'true'
    for _ in range(3):
        slug = _free_slug(db, fetched.title, fetched.url)
        try:
            with db.transaction() as conn:
                db.create_podcast(slug, fetched.url, fetched.title or None, conn=conn, follow=False,
                                  added_by_profile_id=profile_id, device_added=True)
                db.update_podcast(slug, conn=conn, **updates)
            break
        except sqlite3.IntegrityError:
            continue
    else:
        raise FeedAddError(INTERNAL)
    # Inline: main_app imports the client blueprint, whose modules import this one.
    from main_app.feeds import invalidate_feed_cache
    invalidate_feed_cache()
    start_refresh(slug)
    webhook_service.fire_feed_library_event(
        webhook_service.EVENT_FEED_ADDED, slug, fetched.title or slug, 'subscribed', fetched.url)
    row = db.get_podcast_row(slug)
    return row, (ROUTE_MINUSPOD if processed else ROUTE_DIRECT), requested == ROUTE_MINUSPOD and not processed


def start_refresh(slug: str) -> None:
    """Load the new feed's episodes in the background, so the request that added it returns at once."""
    from main_app.feeds import refresh_single_feed
    threading.Thread(target=run_context.run_in_worker_thread(refresh_single_feed), args=(slug,), daemon=True).start()


def fetch_many(parser: RSSParser, urls: list[str]) -> dict[str, FetchedFeed | FeedAddError]:
    """Fetch checked addresses with a bounded pool; an address not done in time or when the ceiling passes answers a retryable timeout."""
    results: dict[str, FetchedFeed | FeedAddError] = {}
    pool = ThreadPoolExecutor(max_workers=MATCH_WORKERS, thread_name_prefix='client-match')
    started = time.monotonic()
    app = current_app._get_current_object()
    futures = {url: pool.submit(_fetch_quietly, app, parser, url) for url in urls}
    for url, future in futures.items():
        wait = min(MATCH_ITEM_SECONDS, MATCH_CEILING_SECONDS - (time.monotonic() - started))
        try:
            results[url] = future.result(timeout=max(wait, 0))
        except FutureTimeout:
            future.cancel()
            results[url] = FeedAddError(TIMEOUT)
    pool.shutdown(wait=False, cancel_futures=True)
    return results


def _fetch_quietly(app, parser: RSSParser, url: str) -> FetchedFeed | FeedAddError:
    try:
        with app.app_context():
            return fetch_feed(parser, check_feed_url(url))
    except FeedAddError as exc:
        return exc
    except Exception as exc:
        logger.warning("Unexpected %s while fetching a feed for a client", type(exc).__name__)
        return FeedAddError(INTERNAL)

