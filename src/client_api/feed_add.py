"""Adding a feed to the server for a device: validate the address, fetch it once, key it, and create it as a direct feed."""
import calendar
import logging
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor, wait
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
from utils.publisher_data import MAX_URL_LENGTH
from utils.safe_http import DEVICE_ADDED_FEED, ResponseDeadlineError, call_within_deadline, validate_feed_source_url
from utils.source_guid import derived_guid, device_feed_identity, resolve_source_guid
from utils.url import SSRFError, classify_ssrf, reject_url_whitespace
from utils.validation import is_valid_slug

logger = logging.getLogger('podcast.client')

FETCH_TIMEOUT_S = 15
# Newest episodes of a fetched feed compared with the server's feeds, and the entries scanned to find them.
RECENT_EPISODES = 10
SCAN_ENTRIES = 500
# Match fetch slots: shared across matches, held per match, and the item and request time limits.
# Follows have slots of their own so matches cannot starve them.
MATCH_WORKERS = 8
MATCH_PROFILE_SLOTS = 3
FOLLOW_SLOTS = 4
MATCH_ITEM_SECONDS = 20
MATCH_CEILING_SECONDS = 60
# A lease outlasts the worst case by this much, so a crashed worker's lease lapses soon after.
MATCH_LEASE_MARGIN_SECONDS = 10
_match_slots = threading.BoundedSemaphore(MATCH_WORKERS)
_profile_slots_by_id: dict[tuple[int, int], threading.BoundedSemaphore] = {}
_profile_slots_lock = threading.Lock()
_follow_slots = threading.BoundedSemaphore(FOLLOW_SLOTS)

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
    enclosures: tuple[str, ...] = ()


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


# What a failed fetch reported (feed_problems kinds) to the category a device is told.
_KIND_CATEGORY = {'timeout': TIMEOUT, 'blocked_address': BLOCKED_ADDRESS, 'insecure_redirect': BLOCKED_ADDRESS,
                  'invalid_url': INVALID_URL, 'not_feed': NOT_A_FEED}


def category_of(kind: str | None) -> str:
    """The error category of a failed fetch's kind; an unlisted kind is unreachable."""
    return _KIND_CATEGORY.get(kind, UNREACHABLE)


def parse_checked(parser: RSSParser, content: str, url: str):
    """The parsed feed, or raises FeedAddError(NOT_A_FEED) when the text is not a podcast feed."""
    parsed = parser.parse_feed(content, source=safe_url_for_log(url))
    if not (parsed and parsed.feed and (parsed.feed.get('title') or parsed.entries)):
        raise FeedAddError(NOT_A_FEED)
    return parsed


def recent_enclosures(parsed) -> tuple[str, ...]:
    """The audio links of the RECENT_EPISODES newest items, in the order the feed lists them when it gives no dates."""
    items = []
    for entry in parsed.entries[:SCAN_ENTRIES]:
        audio = next((e.get('href') for e in entry.get('enclosures', []) if 'audio' in e.get('type', '')), None)
        if audio:
            stamp = entry.get('published_parsed')
            items.append((calendar.timegm(stamp) if stamp else 0, audio))
    items.sort(key=lambda item: item[0], reverse=True)
    return tuple(audio for _, audio in items[:RECENT_EPISODES])


def identify_feed(parser: RSSParser, url: str, channel, title: str, permanent_url: str | None,
                  enclosures: tuple[str, ...] = ()) -> FetchedFeed:
    """The FetchedFeed of a parsed feed: the key its channel declares (or the address gives) and the address it settled on."""
    identity = parser.extract_source_identity(channel)
    guid, status = resolve_source_guid(
        url, permanent_url=permanent_url, moved_url=identity['moved_url'],
        declared=identity['declared_guid'], blocked=identity['blocked'], generator=identity['generator'])
    return FetchedFeed(url, title, guid, status, guid or derived_guid(url), permanent_url or url, enclosures)


def fetch_feed(parser: RSSParser, url: str, deadline_seconds: float | None = None) -> FetchedFeed:
    """Fetch a checked address once and work out the show's title and key; raises FeedAddError."""
    meta: dict = {}
    content, _, _ = parser.fetch_feed_conditional(
        url, timeout=FETCH_TIMEOUT_S, podcast=DEVICE_ADDED_FEED, meta=meta, deadline_seconds=deadline_seconds)
    if not content:
        raise FeedAddError(category_of(meta.get('kind')))
    parsed = parse_checked(parser, content, url)
    title = (parsed.feed.get('title') or '').strip()
    return identify_feed(parser, url, parser.find_channel_element(content), title, meta.get('permanent_url'),
                         recent_enclosures(parsed))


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


def default_route(podcast: dict) -> str:
    """The route of a feed nobody asked about: a direct feed stays direct, any other is followed through MinusPod."""
    return ROUTE_DIRECT if is_direct_feed(podcast) else ROUTE_MINUSPOD


def route_for_feed(db, podcast: dict, requested: str | None) -> tuple[str, bool]:
    """(route, refused) for a request on an existing feed; starts processing a direct feed when the server lets a device do so."""
    direct = is_direct_feed(podcast)
    if requested is None:
        return default_route(podcast), False
    if requested == ROUTE_DIRECT or not direct:
        return requested, False
    if not client_bool_setting(db, 'deviceCanAddProcessedShow'):
        return ROUTE_DIRECT, True
    db.update_podcast(podcast['slug'], **PROCESSING_MODE_COLUMN_UPDATES[PROCESSING_MODE_STANDARD],
                      auto_process_override='true')
    podcast.update(PROCESSING_MODE_COLUMN_UPDATES[PROCESSING_MODE_STANDARD], auto_process_override='true')
    return ROUTE_MINUSPOD, False


def create_feed(db, fetched: FetchedFeed, requested: str | None) -> tuple[dict, str, bool]:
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
                                  device_added=True)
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


class _Slots:
    """The slots one fetch holds, given back once: by the thread that ends the fetch, never before it has really ended."""

    def __init__(self, mine: threading.BoundedSemaphore):
        self._mine = mine
        self._lock = threading.Lock()
        self._held: list[threading.BoundedSemaphore] = []

    def acquire(self, ceiling: float) -> bool:
        for slot in (self._mine, _match_slots):
            if not slot.acquire(timeout=max(ceiling - time.monotonic(), 0)):
                self.release()
                return False
            with self._lock:
                self._held.append(slot)
        return True

    def release(self) -> None:
        with self._lock:
            held, self._held = self._held, []
        for slot in reversed(held):
            slot.release()


def _profile_slots(profile_id: int) -> threading.BoundedSemaphore:
    """The profile's own slots, shared by its overlapping matches so a stalled fetch of one still counts against the next."""
    with _profile_slots_lock:
        return _profile_slots_by_id.setdefault((profile_id, MATCH_PROFILE_SLOTS), threading.BoundedSemaphore(MATCH_PROFILE_SLOTS))


def match_worst_case_seconds() -> float:
    """The longest a match waits for its fetches: the ceiling plus one item timeout."""
    return MATCH_CEILING_SECONDS + MATCH_ITEM_SECONDS


def match_lease_seconds() -> float:
    """How long a profile's match lease lasts, longer than the worst case so only a crashed worker's lease lapses."""
    return match_worst_case_seconds() + MATCH_LEASE_MARGIN_SECONDS


def fetch_many(parser: RSSParser, urls: list[str], profile_id: int) -> dict[str, FetchedFeed | FeedAddError]:
    """Fetch checked addresses for one profile's match; an address not done by its deadline answers a retryable timeout.

    Each item's whole job (address check, fetch, parse) runs under one deadline that is never after the ceiling, and the
    wait here ends by ceiling plus one item timeout. A resolver that cannot be interrupted leaves an abandoned thread that
    keeps its slots until it really ends, so stalled lookups cost capacity for at most the resolver's own timeout.
    """
    ceiling = time.monotonic() + MATCH_CEILING_SECONDS
    mine = _profile_slots(profile_id)
    app = current_app._get_current_object()
    pool = ThreadPoolExecutor(max_workers=MATCH_WORKERS, thread_name_prefix='client-match')
    futures = {url: pool.submit(_fetch_quietly, app, parser, url, _Slots(mine), ceiling) for url in urls}
    wait(list(futures.values()), timeout=max(ceiling + MATCH_ITEM_SECONDS - time.monotonic(), 0))
    results: dict[str, FetchedFeed | FeedAddError] = {}
    for url, future in futures.items():
        results[url] = future.result() if future.done() and not future.cancelled() else FeedAddError(TIMEOUT)
        future.cancel()
    pool.shutdown(wait=False, cancel_futures=True)
    return results


def _fetch_quietly(app, parser: RSSParser, url: str, slots: _Slots, ceiling: float):
    """Fetch one address once both slots are free; the fetch thread gives the slots back when it really ends."""
    if not slots.acquire(ceiling):
        return FeedAddError(TIMEOUT)
    deadline = min(time.monotonic() + MATCH_ITEM_SECONDS, ceiling)
    begun = threading.Event()

    def job():
        begun.set()
        try:
            with app.app_context():
                return fetch_feed(parser, check_feed_url(url), max(deadline - time.monotonic(), 0.001))
        except FeedAddError as exc:
            return exc
        except ResponseDeadlineError:
            return FeedAddError(TIMEOUT)
        except Exception as exc:
            logger.warning("Unexpected %s while fetching a feed for a client", type(exc).__name__)
            return FeedAddError(INTERNAL)
        finally:
            slots.release()

    try:
        return call_within_deadline(job, deadline, url)
    except ResponseDeadlineError:
        if not begun.is_set():
            slots.release()
        return FeedAddError(TIMEOUT)


def fetch_for_follow(parser: RSSParser, url: str) -> FetchedFeed:
    """fetch_feed for a single follow, on the slots that only follows use; raises FeedAddError(TIMEOUT) when none frees up."""
    if not _follow_slots.acquire(timeout=FETCH_TIMEOUT_S):
        raise FeedAddError(TIMEOUT)
    try:
        return fetch_feed(parser, url)
    finally:
        _follow_slots.release()
