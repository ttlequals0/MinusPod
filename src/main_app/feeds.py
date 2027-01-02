"""Feed management: get_feed_map, invalidate_feed_cache, refresh_rss_feed, refresh_all_feeds."""
import copy
import logging
import random
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import ExitStack
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone

from config import (
    FEED_REFRESH_FAILURE_ALERT_THRESHOLD,
    FEED_REFRESH_FAILURE_COUNT_INTERVAL,
    FEED_REFRESH_OUTAGE_FRACTION,
    FEED_REFRESH_OUTAGE_MIN_FEEDS,
    FEED_REFRESH_OUTAGE_RETRY_BASE_SECONDS,
    FEED_REFRESH_OUTAGE_RETRY_JITTER_SECONDS,
    PROCESSING_MODE_DIRECT,
    PROCESSING_MODE_PASSTHROUGH,
    episode_matches_feed_filters,
    resolve_adaptive_refresh,
    is_direct_feed,
    resolve_feed_processing_mode,
    resolve_processing_summary_in_notes,
    resolve_review_links_in_notes,
)

from database.episodes import normalize_published_at
from database.error_text import redact_error
from database.settings import feed_itunes_block_enabled, migration_recorded
from database.podcasts import ONEOFFS_SLUG, is_local_feed, is_oneoffs_feed, is_recents_feed, is_youtube_feed, podping_declaration_columns
from database.queue import compute_queue_priority
from chapter_notes import chapter_notes_for
# Module imports: both builders import main_app, so their names may not exist yet when this loads.
import feed_problems
import feed_schedule
import local_feed_builder
import recents_feed
from utils.feed_guid import compute_feed_guid
from utils.paths import ONEOFFS_ARTWORK_PATH, RECENTS_ARTWORK_PATH
from utils.podcasting_fields import channel_extras_json
from utils.http import redact_exc_urls, safe_url_for_log
from utils.source_guid import device_feed_identity, listed_public_hosts, resolve_source_guid
from utils.retry import calculate_backoff
from utils.time import ISO_FORMAT, parse_iso_utc, utc_now_iso
from utils.validation import is_http_url
from youtube import settings as yt_settings
from youtube.feed import rebuild_youtube_feed

from slugify import slugify

from main_app.cache import TTLCache
# Singletons are created in main_app/__init__.py before it imports this module
# (near its bottom), so a module-level import is safe despite the circular
# shape. Replaces the positional tuple from _get_components().
from main_app import db, rss_parser, storage, status_service, pattern_service
from storage import RssBuildLockTimeout
from main_app.feed_auth import active_feed_key
from main_app.shared_state import invalidate_episode_lookup_cache

import webhook_service

refresh_logger = logging.getLogger('podcast.refresh')
feed_logger = logging.getLogger('podcast.feed')

# Initialize caches for performance
_feed_cache = TTLCache(ttl_seconds=30)

# Coalesce back-to-back refreshes of the same feed (a client poll's on-demand
# refresh and the background loop would otherwise both hit upstream seconds
# apart). `force=True` (finalize hook, manual reprocess, API force-refresh)
# bypasses the skip but still stamps so later non-force calls coalesce.
_refresh_coalesce = TTLCache(ttl_seconds=30)

# Unparseable-body backoff: a body that never parses used to force a full
# refetch every cycle. Doubles per consecutive failure, cleared by a clean parse.
PARSE_FAILURE_BACKOFF_BASE_SECONDS = 1800
PARSE_FAILURE_BACKOFF_MAX_SECONDS = 6 * 3600


@dataclass(frozen=True)
class RefreshOutcome:
    success: bool
    status: str
    new_episodes: int = 0
    queued_episodes: int = 0
    error: str | None = None

    def to_dict(self) -> dict:
        return {**asdict(self), 'error': redact_error(self.error)}

    def __bool__(self) -> bool:
        return self.success


def _record_refresh_failure(slug: str, error_message: str, podcast=None):
    """Persist per-feed failure state and alert once per outage.

    Only failures spaced at least FEED_REFRESH_FAILURE_COUNT_INTERVAL apart
    count, so client-poll retries during a brief blip cannot reach the alert
    threshold in minutes. The notification fires only on the exact transition to
    the threshold, so a feed that stays broken does not re-alert. Callers that
    hold the podcast row pass it to skip the re-read.
    """
    try:
        if podcast is None:
            podcast = db.get_podcast_row(slug)
        if not podcast:
            return
        now = datetime.now(timezone.utc)
        last_counted = parse_iso_utc(podcast.get('last_refresh_failure_at'))
        if last_counted and (now - last_counted).total_seconds() < FEED_REFRESH_FAILURE_COUNT_INTERVAL:
            return
        count = (podcast.get('refresh_failure_count') or 0) + 1
        db.update_podcast(
            slug,
            refresh_failure_count=count,
            last_refresh_error=error_message,
            # Stamp only the first failure of a run so the UI shows how
            # long the feed has been broken, not the latest attempt.
            last_refresh_error_at=(podcast.get('last_refresh_error_at')
                                   or utc_now_iso()),
            last_refresh_failure_at=utc_now_iso(),
        )
        if count == FEED_REFRESH_FAILURE_ALERT_THRESHOLD:
            sent = webhook_service.fire_feed_refresh_failed_event(
                slug=slug,
                podcast_name=podcast.get('title') or slug,
                feed_url=safe_url_for_log(podcast.get('source_url') or ''),
                error_message=error_message,
                failure_count=count,
            )
            if not sent:
                # Suppressed by the dedup/burst caps. Step the count back so
                # the next counted failure re-crosses the threshold and retries,
                # otherwise this outage's one alert is lost.
                db.update_podcast(slug, refresh_failure_count=count - 1)
    except Exception:
        refresh_logger.exception(f"[{slug}] Failed to record refresh failure")


def _update_hint_columns(channel_elem) -> dict:
    """Publish-rate hint columns read from the raw channel."""
    hints = rss_parser.extract_update_hints(channel_elem)
    return {'update_hint_seconds': hints['period_seconds'], 'feed_complete': int(hints['complete'])}


_FAILED_STATUSES = ('fetch_failed', 'parse_failed', 'internal_error')


def _schedule_after_attempt(slug: str, outcome, meta: dict, *, outage: bool = False):
    """Store what the attempt learned and next_refresh_at in one write, from the final failure count.

    outage: the failure was not counted (our network looks down), so retry at the floor."""
    if not isinstance(outcome, RefreshOutcome) or outcome.status in ('coalesced', 'failed'):
        return
    try:
        podcast = db.get_podcast_row(slug)
        if not podcast or not podcast.get('source_url') or is_local_feed(podcast) or is_recents_feed(podcast):
            return
        now = datetime.now(timezone.utc)
        failed = outcome.status in _FAILED_STATUSES
        fields = {}
        if outcome.success:
            fields = {'last_refresh_ok_at': now.strftime(ISO_FORMAT), 'retry_after_until': None,
                      'http_hint_seconds': meta.get('max_age')}
        elif failed:
            retry_after = (feed_schedule.retry_after_seconds(meta.get('retry_after'))
                           if meta.get('status') in (429, 503) else None)
            fields = {'retry_after_until': (
                (now + timedelta(seconds=retry_after)).strftime(ISO_FORMAT) if retry_after else None)}
            if outcome.status != 'internal_error':
                fields['last_refresh_error_kind'] = ('invalid_xml' if outcome.status == 'parse_failed'
                                                     else meta.get('kind') or 'unknown')
        state = {**podcast, **fields}
        adaptive, max_seconds, floor_seconds = resolve_adaptive_refresh(db)
        failures = state.get('refresh_failure_count') or 0
        if failed:
            failures = 0 if outage else max(failures, 1)
        dates = [d for d in (parse_iso_utc(v) for v in db.get_recent_episode_dates(podcast['id'])) if d]
        decision = feed_schedule.compute_refresh_interval(
            now=now, floor_seconds=floor_seconds, max_seconds=max_seconds,
            episode_dates=dates, update_period_seconds=state.get('update_hint_seconds'),
            feed_complete=bool(state.get('feed_complete')),
            http_max_age_seconds=state.get('http_hint_seconds'), failures=failures,
            retry_after_until=parse_iso_utc(state.get('retry_after_until')),
            adaptive=adaptive and not (failed and outage), dormant=db.is_feed_dormant(state))
        db.update_podcast(
            slug, **fields,
            next_refresh_at=feed_schedule.next_refresh_at(now, decision).strftime(ISO_FORMAT),
            refresh_interval_seconds=decision.interval_seconds,
            refresh_interval_reason=decision.reason)
        level = feed_schedule.reason_log_level(podcast.get('refresh_interval_reason'), decision.reason)
        if level is not None:
            refresh_logger.log(
                level,
                f"[{slug}] Next refresh in {decision.interval_seconds / 60:.0f} min "
                f"({decision.reason}), host {safe_url_for_log(podcast['source_url'])}")
    except Exception:
        refresh_logger.exception(f"[{slug}] Failed to schedule the next refresh")


def _rss_cache_stale(slug: str, podcast) -> bool:
    """True when the served RSS is missing an episode we have already processed."""
    cached_rss = storage.get_rss(slug)
    if not cached_rss:
        return True
    processed = db.get_processed_episodes_for_feed(podcast['id'], include_extras=False)
    if podcast.get('title_skip_action') == 'hide':
        processed = [
            ep for ep in processed
            if not episode_matches_feed_filters(ep, podcast)
        ]
    return any(ep['episode_id'] not in cached_rss for ep in processed)


def _parse_backoff_seconds(failure_count: int) -> float:
    """Exponential backoff for an unparseable feed body, capped."""
    if failure_count <= 0:
        return 0.0
    return calculate_backoff(
        failure_count - 1, base_delay=PARSE_FAILURE_BACKOFF_BASE_SECONDS,
        max_delay=PARSE_FAILURE_BACKOFF_MAX_SECONDS, jitter=False)


def _parse_backoff_remaining(podcast) -> float:
    """Seconds left before an unparseable feed may be fully refetched again."""
    count = (podcast or {}).get('parse_failure_count') or 0
    last_at = parse_iso_utc((podcast or {}).get('last_parse_failure_at'))
    if count <= 0 or last_at is None:
        return 0.0
    elapsed = (datetime.now(timezone.utc) - last_at).total_seconds()
    return max(0.0, _parse_backoff_seconds(count) - elapsed)


def _parse_backoff_skip(slug: str, backoff: float) -> RefreshOutcome:
    """Hold a full refetch of a body that has not parsed, and say for how long."""
    refresh_logger.info(
        f"[{slug}] Last feed body did not parse; holding the full fetch "
        f"for another {backoff / 60:.0f} min")
    db.update_podcast(slug, last_checked_at=utc_now_iso())
    status_service.complete_feed_refresh(slug, 0)
    return RefreshOutcome(
        False, 'parse_backoff',
        error=f'Feed body did not parse; backing off for another '
              f'{backoff / 60:.0f} min')


def _record_parse_failure(slug: str, podcast=None, log: bool = True) -> float:
    """Bump the feed's consecutive unparseable-body counter and return the backoff now in effect.
    log=False leaves the warning to a caller that reports the failure itself.
    Separate from the alerting refresh-failure counter: a fetch that never reached
    the parser must not extend this one."""
    try:
        count = ((podcast or {}).get('parse_failure_count') or 0) + 1
        db.update_podcast(slug, parse_failure_count=count,
                          last_parse_failure_at=utc_now_iso())
        backoff = _parse_backoff_seconds(count)
        if log:
            refresh_logger.warning(
                f"[{slug}] Feed body unparseable {count} time(s) in a row; "
                f"holding forced full fetches after a 304 for {backoff / 60:.0f} min")
        return backoff
    except Exception:
        refresh_logger.exception(f"[{slug}] Failed to record parse failure")
        return 0.0


def _record_refresh_success(slug: str):
    """Clear failure state after a successful refresh (no-op when clean).

    Fires the recovery event once, only when the feed had crossed the problem threshold."""
    try:
        previous = db.clear_refresh_failure_state(slug)
        if isinstance(previous, int) and previous >= FEED_REFRESH_FAILURE_ALERT_THRESHOLD:
            podcast = db.get_podcast_row(slug) or {}
            webhook_service.fire_feed_refresh_recovered_event(
                slug=slug,
                podcast_name=podcast.get('title') or slug,
                feed_url=safe_url_for_log(podcast.get('source_url') or ''),
                failure_count=previous,
            )
    except Exception:
        refresh_logger.exception(f"[{slug}] Failed to clear refresh failure state")


def get_feed_map():
    """Get feed map from database, with TTL caching."""
    cached = _feed_cache.get('all_feeds')
    if cached is not None:
        return cached

    feeds = db.get_feeds_config()
    result = {slugify(feed['out'].strip('/')): feed for feed in feeds}
    _feed_cache.set('all_feeds', result)
    return result


def invalidate_feed_cache():
    """Invalidate feed cache after any feed modification."""
    _feed_cache.invalidate('all_feeds')


_EPOCH = datetime.min.replace(tzinfo=timezone.utc)
YOUTUBE_ARTWORK_RETRY = timedelta(hours=24)
_youtube_artwork_retry_at: dict[str, datetime] = {}


def _fetch_youtube_source_artwork(slug, podcast, force):
    """Pull the channel or playlist thumbnail; returns True when it was saved."""
    if not yt_settings.enabled(db) or is_oneoffs_feed(podcast):
        return False
    from youtube import discovery
    from youtube.urls import Source
    info = discovery.resolve_source(db, Source(podcast['youtube_source_kind'], podcast['youtube_source_id']))
    if not info.artwork_url:
        return False
    return storage.download_artwork(slug, [info.artwork_url], force=force)


def _refresh_youtube_feed(slug, podcast, force, record_failure) -> RefreshOutcome:
    """Discover videos, queue SponsorBlock waits, render the served RSS."""
    from youtube import discovery, watch as yt_watch  # lazy: avoids an import cycle at startup
    if not force and _refresh_coalesce.get(slug) is not None:
        return RefreshOutcome(True, 'coalesced')
    enabled = yt_settings.enabled(db)
    if not enabled or is_oneoffs_feed(podcast):
        if not rebuild_youtube_feed(slug, podcast):
            return RefreshOutcome(False, 'fetch_failed', error='Could not rebuild the YouTube feed')
        _record_refresh_success(slug)
        return RefreshOutcome(True, 'refreshed' if enabled else 'disabled', 0, 0)
    _refresh_coalesce.set(slug, True)
    db.update_podcast(slug, last_refresh_attempt_at=utc_now_iso())
    try:
        limit = db.get_max_episodes_for_podcast(slug, podcast=podcast)
        resolved = yt_settings.resolve_feed(db, podcast)
        try:
            episodes = discovery.list_videos(db, podcast, limit, resolved)
        except discovery.DiscoveryError as exc:
            if record_failure:
                _record_refresh_failure(slug, str(exc), podcast=podcast)
            refresh_logger.warning(f"[{slug}] YouTube listing failed: {exc}")
            if not storage.get_rss(slug):
                # Listing failed with nothing cached: serve the episodes already in the DB.
                rebuild_youtube_feed(slug, podcast)
            status_service.complete_feed_refresh(slug, 0)
            _refresh_coalesce.invalidate(slug)
            return RefreshOutcome(False, 'fetch_failed', error=str(exc))
        inserted, ep_statuses, _ = db.bulk_upsert_discovered_episodes(slug, episodes, return_state=True)
        if inserted > 0:
            refresh_logger.info(f"[{slug}] Discovered {inserted} new video(s)")
        scheduled = 0
        cutoff = datetime.now(timezone.utc) - timedelta(hours=db.get_auto_process_max_age_hours(podcast))
        if db.is_auto_process_enabled_for_podcast(slug, podcast=podcast):
            candidates = []
            for ep in episodes:
                published = parse_iso_utc(ep.get('published'))
                if ep_statuses.get(ep['id']) in (None, 'discovered') and published:
                    candidates.append((ep, published, published))
            for ep, published in _select_for_queue(slug, podcast, cutoff, candidates, 'video'):
                if yt_watch.schedule_new_episode(db, slug, ep['id'], resolved, published, podcast):
                    scheduled += 1
        if scheduled:
            refresh_logger.info(f"[{slug}] {scheduled} video(s) waiting for SponsorBlock")
        if not podcast.get('artwork_cached') and datetime.now(timezone.utc) >= _youtube_artwork_retry_at.get(slug, _EPOCH):
            try:
                saved = _fetch_youtube_source_artwork(slug, podcast, force=False)
            except Exception as e:
                saved = False
                refresh_logger.debug(f"[{slug}] YouTube source artwork fetch failed: {e}")
            if saved:
                _youtube_artwork_retry_at.pop(slug, None)
            else:
                _youtube_artwork_retry_at[slug] = datetime.now(timezone.utc) + YOUTUBE_ARTWORK_RETRY
        rebuild_youtube_feed(slug, podcast)
        _record_refresh_success(slug)
        status_service.complete_feed_refresh(slug, 0)
        return RefreshOutcome(True, 'refreshed', inserted, scheduled)
    except Exception as e:
        refresh_logger.error(f"[{slug}] YouTube refresh failed: {e}")
        status_service.remove_feed_refresh(slug)
        _refresh_coalesce.invalidate(slug)
        return RefreshOutcome(False, 'internal_error', error='Internal refresh error')


def _refresh_source_guid(slug, prev, feed_url, meta, channel_elem):
    """Store the source show's guid and how it was found; one UPDATE, only when either changed."""
    identity = rss_parser.extract_source_identity(channel_elem)
    served = compute_feed_guid(f"{rss_parser._resolved_base_url().rstrip('/')}/{slug}")
    guid, status = resolve_source_guid(
        feed_url, permanent_url=meta.get('permanent_url'), moved_url=identity['moved_url'],
        declared=identity['declared_guid'], blocked=identity['blocked'], served_guid=served,
        generator=identity['generator'],
        public_hosts=listed_public_hosts(db))
    if prev.get('device_added'):
        # A feed a device added keeps the key of its own address, whatever guid or redirect it claims.
        guid, status = device_feed_identity(feed_url, status)
    if (guid, status) == (prev.get('source_guid'), prev.get('source_guid_status')):
        return
    db.update_podcast(slug, source_guid=guid, source_guid_status=status)
    if prev.get('source_guid'):
        detail = f"{prev['source_guid']} -> {guid} ({status})" if guid else f"no longer shared ({status})"
        refresh_logger.info(f"[{slug}] Source guid changed: {detail}")


def _select_for_queue(slug, podcast, cutoff, items, label):
    """Pick the (item, extra) pairs to queue from (item, published, extra) candidates and clear the backfill marker.

    Call only when auto-process is on for the feed, so the marker outlasts refreshes that queue nothing.
    A feed still marked backfill_pending also takes its newest feed_add_backfill_count items of any age."""
    pending = bool(podcast.get('backfill_pending'))
    count = db.get_feed_add_backfill_count() if pending else 0
    eligible = []
    for item, published, extra in items:
        if published < cutoff and not count:
            continue
        if episode_matches_feed_filters(item, podcast):
            if published >= cutoff:
                refresh_logger.info(f"[{slug}] Skipping {label} matched by feed filters: {item.get('title')}")
            continue
        eligible.append((item, published, extra))
    if count:
        newest = {id(entry) for entry in sorted(eligible, key=lambda entry: entry[1], reverse=True)[:count]}
        eligible = [entry for entry in eligible if entry[1] >= cutoff or id(entry) in newest]
    if pending:
        db.update_podcast(slug, backfill_pending=0)
    return [(item, extra) for item, _, extra in eligible]


def _discover_and_queue(slug, podcast, feed_content, parsed_feed, channel_elem):
    """Upsert the feed's episodes as 'discovered' and auto-queue the new recent ones.

    Returns (inserted, queued_count). Never prunes: absent episodes are left alone.
    """
    # Pass parsed_feed so extract_episodes does not re-parse the same XML.
    all_episodes = rss_parser.extract_episodes(
        feed_content, parsed_feed=parsed_feed, source=slug, channel=channel_elem)
    discovery = db.bulk_upsert_discovered_episodes(
        slug, all_episodes, return_state=True)
    if isinstance(discovery, tuple):
        inserted, ep_statuses, title_date_map = discovery
    else:
        inserted = discovery
        ep_statuses, title_date_map = db.get_episode_statuses_for_podcast(slug)
    if inserted > 0:
        refresh_logger.info(f"[{slug}] Discovered {inserted} new episode(s)")

    # Queue new episodes for auto-processing if enabled
    # Only queue episodes published inside the auto-process window to avoid processing the whole backlog
    queued_count = 0
    auto_process = db.is_auto_process_enabled_for_podcast(slug, podcast=podcast)
    if auto_process:
        cutoff_time = datetime.now(timezone.utc) - timedelta(
            hours=db.get_auto_process_max_age_hours(podcast))
        # Read once per refresh, not per episode.
        fresh_boost_enabled = db.get_setting_bool('process_new_episodes_first', True)

        candidates = []
        for ep in all_episodes:
            # Check if episode already exists in database with a non-discovered status
            existing_status = ep_statuses.get(ep['id'])
            if existing_status is None or existing_status == 'discovered':
                # Also check by title+pubDate to catch ID changes (Megaphone feeds, etc.)
                # This prevents duplicate processing when RSS GUID changes
                iso_published = normalize_published_at(ep.get('published', '')) or None

                if iso_published and ep.get('title'):
                    existing_id = title_date_map.get((ep.get('title'), iso_published))
                    if existing_id and existing_id != ep['id']:
                        refresh_logger.debug(
                            f"[{slug}] Episode kept under stored ID {existing_id} "
                            f"(feed now lists {ep['id']}), not auto-queued, "
                            f"title: {ep.get('title')}"
                        )
                        continue  # Skip - episode already exists with different ID

                # Parse publish date to check if recent
                pub_date = None
                if iso_published:
                    try:
                        pub_date = datetime.fromisoformat(iso_published.replace('Z', '+00:00'))
                    except (ValueError, TypeError):
                        # If we can't parse the date, skip this episode for auto-process
                        refresh_logger.debug(f"[{slug}] Could not parse date for episode: {ep.get('title')}")
                if pub_date is not None:
                    candidates.append((ep, pub_date, iso_published))

        feed_priority = podcast.get('queue_priority') if podcast else None
        queue_candidates = [{
            'episode_id': ep['id'], 'original_url': ep['url'],
            'title': ep.get('title'), 'published_at': iso_published,
            'description': ep.get('description'),
            'priority': compute_queue_priority(
                feed_priority, iso_published, manual=False, apply_fresh_boost=fresh_boost_enabled),
        } for ep, iso_published in _select_for_queue(slug, podcast, cutoff_time, candidates, 'episode')]

        queued_ids = db.queue_episodes_for_processing(
            slug, queue_candidates, podcast=podcast)
        queued_count = len(queued_ids)

        if queued_count > 0:
            refresh_logger.info(f"[{slug}] Queued {queued_count} new episode(s) for auto-processing")
    elif inserted > 0 and db.is_feed_dormant(podcast):
        refresh_logger.info(
            f"[{slug}] Feed dormant (no recent feed requests); "
            f"new episodes wait for a client to fetch the feed")
    return inserted, queued_count


def _discover_partial(slug, podcast, refetch_body, first_body):
    """Discovery only from a cut-off body's complete leading items.

    Returns (inserted, queued, complete_items_used); all 0 when none or on failure."""
    # Not a refresh: the served feed is rebuilt from the whole document, so metadata, the
    # served RSS and the stored validators stay untouched. A failure here must not hide
    # the parse failure already recorded.
    try:
        partial = ((refetch_body and rss_parser.parse_truncated_feed(refetch_body, source=slug))
                   or rss_parser.parse_truncated_feed(first_body, source=slug))
        if not partial:
            return 0, 0, 0
        feed, document = partial
        inserted, queued = _discover_and_queue(
            slug, podcast, document, feed, rss_parser.find_channel_element(document))
        refresh_logger.info(
            f"[{slug}] Truncated feed: {len(feed.entries)} complete item(s) used for discovery")
        return inserted, queued, len(feed.entries)
    except Exception:
        refresh_logger.exception(f"[{slug}] Discovery from truncated feed failed")
        return 0, 0, 0


def refresh_rss_feed(slug: str, feed_url: str, force: bool = False,
                      record_failure: bool = True, meta: dict | None = None,
                      manual: bool = False, lock_timeout: float | None = None):
    """Refresh RSS feed for a podcast, then schedule its next refresh.

    Args:
        slug: Podcast slug
        feed_url: URL of the original RSS feed
        force: If True, bypass conditional GET (ETag/Last-Modified) to force full
               fetch (e.g. the RSS cache was deleted). Also bypasses the
               refresh-attempt throttle.
        record_failure: If False, an origin fetch/parse failure is returned
               without touching refresh_failure_count or firing the alert;
               refresh_all_feeds passes False and counts itself once it knows
               whether the batch looks like a shared outage, and schedules too.
        meta: filled with the fetch's HTTP facts; refresh_all_feeds keeps it per feed.
        manual: an explicit user refresh; probes through an open host circuit breaker.
        lock_timeout: seconds to wait for the feed's build lock; a refresh that cannot get it returns 'failed'.
    """
    meta = {} if meta is None else meta
    try:
        outcome = _refresh_rss_feed(slug, feed_url, force, record_failure, meta, manual, lock_timeout)
    except Exception:
        if record_failure:
            _schedule_after_attempt(slug, RefreshOutcome(False, 'internal_error'), meta)
        raise
    if record_failure:
        _schedule_after_attempt(slug, outcome, meta)
    return outcome


def on_feed_mode_changed(slug, before_row, after_row):
    """Re-render what a feed's processing mode shows. Returns the refresh outcome, None when nothing changed.

    Only a pass-through flip (cover badge) or a direct flip (enclosure links) reaches served output; the etag is
    cleared first so a failed refresh cannot 304.
    """
    def served_shape(row):
        mode = resolve_feed_processing_mode(row)
        return mode if mode in (PROCESSING_MODE_PASSTHROUGH, PROCESSING_MODE_DIRECT) else None
    if served_shape(before_row) == served_shape(after_row):
        return None
    db.update_podcast_etag(slug, None, None)
    outcome = refresh_rss_feed(slug, (after_row or {}).get('source_url'), force=True)
    try:
        recents_feed.rebuild_recents_feed()
    except Exception as e:
        refresh_logger.warning(f"[{slug}] Recents rebuild after mode change failed: {e}")
    return outcome


def _refresh_rss_feed(slug: str, feed_url: str, force: bool, record_failure: bool, meta: dict,
                      manual: bool = False, lock_timeout: float | None = None):
    podcast = db.get_podcast_row(slug)
    if is_local_feed(podcast):
        success = bool(local_feed_builder.rebuild_local_feed(slug, podcast))
        return RefreshOutcome(success, 'refreshed' if success else 'failed')
    if is_recents_feed(podcast):
        success = bool(recents_feed.rebuild_recents_feed(podcast))
        return RefreshOutcome(success, 'refreshed' if success else 'failed')
    if is_youtube_feed(podcast):
        return _refresh_youtube_feed(slug, podcast, force, record_failure)

    if not force and _refresh_coalesce.get(slug) is not None:
        refresh_logger.debug(f"[{slug}] Skipping refresh (recent attempt within coalesce window)")
        return RefreshOutcome(True, 'coalesced')
    _refresh_coalesce.set(slug, True)
    breaker_opts = {'bypass_breaker': True} if manual else {}
    # Stamp the attempt up front, before any fetch can fail, so the staggered
    # scheduler retries this feed on the interval instead of re-selecting it
    # every tick while it keeps failing (last_checked_at is success-only).
    db.update_podcast(slug, last_refresh_attempt_at=utc_now_iso())

    lock_stack = ExitStack()
    try:
        # Get podcast name and etag for conditional fetch
        podcast = db.get_podcast_row(slug)
        podcast_name = podcast.get('title', slug) if podcast else slug

        # A body that never parses yields no discovery, so hold the fetches
        # that re-download it whole. A conditional GET still runs: its 304
        # costs nothing, and a changed body may parse. force is user-driven.
        backoff = 0.0 if force else _parse_backoff_remaining(podcast)

        # Track feed refresh in status service
        status_service.start_feed_refresh(slug, podcast_name)

        # Host only: premium feed URLs carry the subscriber token in the path.
        refresh_logger.info(
            f"[{slug}] Starting RSS refresh from: {safe_url_for_log(feed_url)}")

        # Fetch original RSS with conditional GET (ETag/Last-Modified)
        # Skip conditional GET if force=True (cache was deleted, need full content)
        existing_etag = None if force else (podcast.get('etag') if podcast else None)
        existing_last_modified = None if force else (podcast.get('last_modified_header') if podcast else None)
        if backoff > 0 and not existing_etag and not existing_last_modified:
            return _parse_backoff_skip(slug, backoff)

        # Held until the served RSS is saved, so the fetched body is never staler than a concurrent render.
        lock_stack.enter_context(storage.rss_build_lock(slug, timeout=lock_timeout))
        feed_content, new_etag, new_last_modified = rss_parser.fetch_feed_conditional(
            feed_url,
            etag=existing_etag,
            last_modified=existing_last_modified,
            podcast=podcast, meta=meta, **breaker_opts,
        )

        # Handle 304 Not Modified - feed hasn't changed
        if feed_content is None and (new_etag or new_last_modified):
            # If no episodes exist yet (pre-v1.0.41 feed), force full fetch for initial
            # discovery; a fully-processed feed still has rows here, of any status.
            if db.has_episodes(slug):
                # Even on 304, ensure artwork is cached (may be missing after DB restore)
                podcast = db.get_podcast_row(slug)
                # A 304 carries no body, so a steady-state feed would never
                # have its <podcast:podping> tag ingested (#579). Stamped only
                # on a successful fetch, so a failing feed retries each cycle.
                forced_reason = None
                if podcast and not podcast.get('artwork_cached'):
                    forced_reason = 'artwork missing'
                elif podcast and not podcast.get('podping_checked_at'):
                    forced_reason = 'podping declaration never read'
                elif podcast and not podcast.get('channel_metadata_at'):
                    # Rows written before the raw-XML read can hold a live
                    # item's description or link (#596).
                    forced_reason = 'channel metadata never read from raw XML'
                elif _rss_cache_stale(slug, podcast):
                    forced_reason = 'RSS cache stale'
                if forced_reason and backoff > 0:
                    return _parse_backoff_skip(slug, backoff)
                if forced_reason:
                    refresh_logger.info(
                        f"[{slug}] Feed unchanged (304) but {forced_reason}, forcing full fetch")
                    feed_content, new_etag, new_last_modified = rss_parser.fetch_feed_conditional(
                        feed_url, etag=None, last_modified=None, podcast=podcast, meta=meta,
                    **breaker_opts
                    )
                else:
                    refresh_logger.debug(f"[{slug}] Feed unchanged (304), skipping refresh")
                    db.update_podcast(slug, last_checked_at=utc_now_iso())
                    _record_refresh_success(slug)
                    status_service.complete_feed_refresh(slug, 0)
                    return RefreshOutcome(True, 'not_modified')
            elif backoff > 0:
                return _parse_backoff_skip(slug, backoff)
            else:
                refresh_logger.info(
                    f"[{slug}] Feed unchanged (304) but no episodes discovered yet, "
                    f"forcing full fetch for initial discovery"
                )
                feed_content, new_etag, new_last_modified = rss_parser.fetch_feed_conditional(
                    feed_url, etag=None, last_modified=None, podcast=podcast, meta=meta,
                    **breaker_opts
                )

        if not feed_content and meta.get('capacity_skip'):
            refresh_logger.info(f"[{slug}] Feed refresh skipped: earlier requests to its host are still stalled")
            status_service.complete_feed_refresh(slug, 0)
            _refresh_coalesce.invalidate(slug)
            return RefreshOutcome(False, 'failed', error='Skipped while the feed host is stalled')

        if not feed_content:
            what = 'Feed source is offline' if meta.get('relay') == feed_problems.RELAY_OFFLINE else 'Feed refresh failed'
            refresh_logger.info(f"[{slug}] {what}; will retry next refresh")
            fetch_error = feed_problems.fetch_failure_detail(meta)
            if record_failure:
                _record_refresh_failure(slug, fetch_error, podcast=podcast)
            status_service.complete_feed_refresh(slug, 0)
            _refresh_coalesce.invalidate(slug)
            return RefreshOutcome(False, 'fetch_failed', error=fetch_error)

        # Parse feed to extract metadata. A body with neither channel metadata nor
        # entries that also tripped the parser (bozo) is an origin failure (error
        # page served as RSS), not a success that would reset the failure counter
        # mid-outage. A clean parse of an empty placeholder feed is a success.
        first_body = feed_content
        parsed_feed = rss_parser.parse_feed(feed_content, source=slug)
        if parsed_feed is None:
            # One immediate refetch usually clears a body cut in transfer before falling back to backoff.
            refresh_logger.info(f"[{slug}] Feed body failed to parse; refetching once")
            feed_content, new_etag, new_last_modified = rss_parser.fetch_feed_conditional(
                feed_url, etag=None, last_modified=None, podcast=podcast, meta=meta,
                **breaker_opts
            )
            if feed_content:
                parsed_feed = rss_parser.parse_feed(feed_content, source=slug)
        if not parsed_feed or (not parsed_feed.feed and not parsed_feed.entries
                               and getattr(parsed_feed, 'bozo', False)):
            inserted, queued_count, used = (0, 0, 0) if parsed_feed else _discover_partial(
                slug, podcast, feed_content, first_body)
            if used:
                parse_error = (f'Feed body was cut short ({len(feed_content or first_body)} bytes); '
                               f'used {used} complete item(s)')
            else:
                refresh_logger.error(f"[{slug}] Fetched feed could not be parsed as RSS")
                parse_error = ('Fetched feed could not be parsed as RSS (the URL '
                               'may be returning an error page)')
            if record_failure:
                backoff = _record_parse_failure(slug, podcast=podcast, log=not used)
                backoff_note = f'holding forced full fetches after a 304 for {backoff / 60:.0f} min'
                parse_error += f'{", " if used else "; "}{backoff_note}'
                _record_refresh_failure(slug, parse_error, podcast=podcast)
            if used:
                refresh_logger.warning(f"[{slug}] {parse_error}")
            status_service.complete_feed_refresh(slug, 0)
            _refresh_coalesce.invalidate(slug)
            return RefreshOutcome(False, 'parse_failed', inserted, queued_count, error=parse_error)
        # The body parsed, which is the only event that ends the backoff.
        try:
            db.clear_parse_failure_state(slug)
        except Exception:
            refresh_logger.exception(f"[{slug}] Failed to clear parse failure state")
        channel_elem = None
        if parsed_feed and parsed_feed.feed:
            # feedparser flattens <podcast:liveItem> into the channel dict,
            # so read the raw children and fall back per field (#596).
            channel_elem = rss_parser.find_channel_element(feed_content)
            fields = rss_parser.resolve_channel_fields(
                feed_content, parsed_feed=parsed_feed, channel=channel_elem)

            title = fields['title'] or None
            # 10k bounds a pathological feed without visibly truncating real
            # descriptions (#596; the old 500 cap surfaced once the UI
            # stopped line-clamping).
            description = fields['description'][:10000]

            # Extract ordered artwork candidates from RAW xml (feedparser
            # corrupts the channel image with the last per-episode
            # itunes:image it sees): itunes:image first, then <image><url>.
            artwork_candidates = rss_parser.extract_podcast_artwork_url(
                feed_content, channel=channel_elem)

            # Channel-level <link> is the show's website (#521); only keep
            # real http(s) URLs. Refreshed with the rest of the metadata.
            website_url = fields['link'].strip()
            if not is_http_url(website_url):
                website_url = None

            # Upstream <podcast:podping> declaration (#579): who may podping
            # this feed, and whether it opts out entirely.
            podping = rss_parser.extract_podping_declaration(
                feed_content, channel=channel_elem)

            prev = podcast or {}
            # "Changed" means the resolved cover dropped out of the feed's candidate
            # set entirely, not just that the preferred candidate differs: otherwise
            # a persistently-broken itunes:image (with a working RSS <image>) would
            # force a redownload of the known-bad URL every refresh.
            artwork_source_changed = (bool(artwork_candidates)
                                      and prev.get('artwork_url') not in artwork_candidates)
            changed = [
                name for name, before, after in (
                    ('title', prev.get('title'), title),
                    ('description', prev.get('description'), description),
                    ('website', prev.get('website_url'), website_url),
                )
                if after and before != after
            ]
            if artwork_source_changed:
                changed.append('artwork')
            if changed:
                refresh_logger.info(
                    f"[{slug}] Feed metadata changed upstream: {', '.join(changed)}")

            # Update podcast metadata (and ETag if available) in one DB call.
            # artwork_url/artwork_cached are not written here: storage.download_artwork
            # is their sole writer (via save_artwork), so a failed candidate never
            # clears a still-valid cached cover.
            update_kwargs = dict(
                title=title,
                description=description,
                website_url=website_url,
                **podping_declaration_columns(
                    podping.get('uses_podping'), podping.get('hive_accounts')),
                channel_metadata_at=utc_now_iso(),
                channel_extras=channel_extras_json(channel_elem),
                **_update_hint_columns(channel_elem),
            )
            db.update_podcast(slug, **update_kwargs)
            _refresh_source_guid(slug, prev, feed_url, meta, channel_elem)

            # Detect DAI platform and network from feed metadata
            feed_author = fields['author']
            network_info = pattern_service.update_podcast_metadata(
                podcast_id=slug,
                feed_url=feed_url,
                feed_content=feed_content,
                feed_title=title,
                feed_description=description,
                feed_author=feed_author
            )
            platform_found = network_info.get('dai_platform') or network_info.get('dai_platform_hint')
            if platform_found or network_info.get('network_id'):
                refresh_logger.debug(
                    f"[{slug}] Detected: platform={platform_found}, "
                    f"network={network_info.get('network_id')}"
                )

            # A changed source forces the fetch past the "already cached"
            # guard; otherwise the durable per-URL backoff throttles retries
            # of a still-broken candidate while a working one stays served.
            if artwork_candidates:
                # Automatic refresh: bypass the cached-guard for a changed
                # source, but keep the per-URL backoff so a persistently broken
                # replacement is not refetched on every refresh.
                storage.download_artwork(slug, artwork_candidates,
                                         force=artwork_source_changed,
                                         bypass_backoff=False)

        inserted, queued_count = _discover_and_queue(
            slug, podcast, feed_content, parsed_feed, channel_elem)

        # Rebuild and persist the served RSS for the current feed/output settings.
        _build_and_save_served_rss(slug, feed_content, parsed_feed, podcast)
        completed = {'last_checked_at': utc_now_iso()}
        if new_etag or new_last_modified or force:
            completed['etag'] = new_etag
            completed['last_modified_header'] = new_last_modified
        db.update_podcast(slug, **completed)

        refresh_logger.debug(f"[{slug}] RSS refresh complete")
        _record_refresh_success(slug)
        status_service.complete_feed_refresh(slug, 0)
        return RefreshOutcome(True, 'refreshed', inserted, queued_count)
    except RssBuildLockTimeout:
        refresh_logger.info(f"[{slug}] RSS refresh skipped: another build holds the feed lock")
        status_service.remove_feed_refresh(slug)
        _refresh_coalesce.invalidate(slug)
        return RefreshOutcome(False, 'failed', error='Feed is busy')
    except Exception as e:
        # Deliberately not recorded as a feed failure: these are internal faults
        # (DB locked, disk full, bugs) and the Feed Refresh Failed alert blames the
        # publisher's feed. Origin failures are recorded at the fetch/parse
        # boundaries above.
        refresh_logger.error(
            f"[{slug}] RSS refresh failed: {e}")
        status_service.remove_feed_refresh(slug)
        _refresh_coalesce.invalidate(slug)
        return RefreshOutcome(False, 'internal_error', error='Internal refresh error')
    finally:
        lock_stack.close()


def refresh_all_feeds(force: bool = False):
    """Refresh every subscribed feed in parallel.

    Args:
        force: If True, bypass each feed's ETag and 30s refresh-coalesce window
               so every feed is fully re-fetched (UI Force Refresh All). The
               background scheduler staggers instead (see refresh_due_feeds).
    """
    return _run_refresh_batch(force, label=f"all RSS feeds (force={force})")


def refresh_due_feeds(batch_size: int):
    """Refresh feeds past next_refresh_at, most overdue first, capped at batch_size (one short tick)."""
    due = db.get_due_feed_slugs(batch_size)
    if not due:
        return {'success': True, 'succeeded': 0, 'failed': 0, 'outcomes': {},
                'outage': {'detected': False, 'affectedCount': 0, 'nextRetryAt': None}}
    return _run_refresh_batch(False, slugs=due, label=f"{len(due)} due feed(s)")


def _run_refresh_batch(force, slugs=None, label='RSS feeds'):
    """Refresh a set of feeds in parallel and judge a shared outage over the
    batch. slugs=None means every feed in the map (the force sweep); a list
    restricts it to those slugs (the staggered tick)."""
    try:
        refresh_logger.info(f"Refreshing {label}")

        # The force sweep enumerates every configured feed; the staggered tick
        # passes the due slugs. Either way the fetch URL and feed_type come from the
        # podcast row, so a due slug never round-trips through the slugify-keyed map.
        candidates = slugs if slugs is not None else list(get_feed_map().keys())

        # Parallelize feed refresh with ThreadPoolExecutor. record_failure=False:
        # per-feed failure counting is deferred until the batch fraction is
        # known below, so a shared outage never marks healthy feeds broken.
        feed_rows = {r['slug']: r for r in db.get_podcast_feed_urls()}
        metas = {}
        with ThreadPoolExecutor(max_workers=5) as executor:
            futures = {}
            for slug in candidates:
                # One slug/source_url/feed_type query for all feeds, not a row per slug.
                row = feed_rows.get(slug)
                if not row or is_local_feed(row) or is_recents_feed(row):
                    continue
                source_url = row.get('source_url')
                if not source_url:
                    continue
                metas[slug] = {}
                futures[executor.submit(
                    refresh_rss_feed, slug, source_url, force, False, metas[slug])] = slug
            outcomes = {}
            for future in as_completed(futures):
                slug = futures[future]
                try:
                    outcome = future.result()
                    outcomes[slug] = outcome
                except Exception as e:
                    refresh_logger.error(
                        f"[{slug}] Feed refresh failed: {e}")
                    outcomes[slug] = RefreshOutcome(
                        False, 'internal_error', error='Internal refresh error')

        # A parse_backoff is a deliberate skip, not a failure: counting it
        # would, on a small instance, read as a shared outage.
        skipped = sum(1 for outcome in outcomes.values()
                      if not outcome.success and outcome.status == 'parse_backoff')
        succeeded = sum(1 for outcome in outcomes.values() if outcome.success)
        total = len(outcomes)
        failed = total - succeeded - skipped
        refresh_logger.info(
            f"RSS refresh complete: {succeeded} succeeded, {failed} failed, "
            f"{skipped} in parse backoff")

        # Judged over the feeds actually attempted: a batch mostly in parse
        # backoff has no opinion on whether the network path is up.
        attempted = total - skipped
        outage_detected = (
            failed > 0 and attempted >= FEED_REFRESH_OUTAGE_MIN_FEEDS
            and (failed / attempted) >= FEED_REFRESH_OUTAGE_FRACTION
        )
        outage_info = {'detected': False, 'affectedCount': failed, 'nextRetryAt': None}

        if outage_detected:
            # Shared outage: the network path broke, not the origin feeds. A failed
            # refresh_rss_feed leaves cached feed data and conditional-fetch
            # validators untouched, so nothing needs preserving beyond not counting
            # the failures. One jittered retry avoids every instance hammering the
            # same upstream host back-to-back.
            refresh_logger.warning(
                f"RSS refresh: shared outage detected ({failed}/{attempted} feeds "
                "failed together) - skipping per-feed failure counting, "
                "scheduling one jittered retry")
            retry_delay = (FEED_REFRESH_OUTAGE_RETRY_BASE_SECONDS
                           + random.uniform(0, FEED_REFRESH_OUTAGE_RETRY_JITTER_SECONDS))
            next_retry_at = datetime.now(timezone.utc) + timedelta(seconds=retry_delay)
            next_retry_iso = next_retry_at.isoformat()
            db.set_setting('feeds_refresh_outage_active', '1')
            db.set_setting('feeds_refresh_outage_affected_count', str(failed))
            db.set_setting('feeds_refresh_outage_detected_at', utc_now_iso())
            db.set_setting('feeds_next_refresh_retry_at', next_retry_iso)
            outage_info = {
                'detected': True, 'affectedCount': failed, 'nextRetryAt': next_retry_iso,
            }
        else:
            # Not an outage (or too few feeds to judge): count failures the
            # same way refresh_rss_feed would have inline.
            for slug, outcome in outcomes.items():
                if outcome.status == 'parse_failed':
                    _record_parse_failure(slug, podcast=db.get_podcast_row(slug))
                if outcome.status in ('fetch_failed', 'parse_failed'):
                    _record_refresh_failure(slug, outcome.error or 'RSS refresh failed')
            if db.get_setting('feeds_refresh_outage_active') == '1':
                db.set_setting('feeds_refresh_outage_active', '0')
                db.set_setting('feeds_next_refresh_retry_at', '')

        # Scheduled here, not per feed, so each feed sees its final failure count.
        for slug, outcome in outcomes.items():
            _schedule_after_attempt(slug, outcome, metas.get(slug, {}), outage=outage_detected)

        # The dashboard "all feeds fresh as of T" indicator is computed on read
        # from MIN(last_checked_at); no sweep-completion timestamp is written.
        return {
            'success': failed == 0,
            'succeeded': succeeded,
            'failed': failed,
            'outcomes': {slug: outcome.to_dict() for slug, outcome in outcomes.items()},
            'outage': outage_info,
        }
    except Exception as e:
        refresh_logger.error(f"RSS refresh failed: {e}")
        return {'success': False, 'succeeded': 0, 'failed': 0, 'outcomes': {},
                'outage': {'detected': False, 'affectedCount': 0, 'nextRetryAt': None}}


def refresh_single_feed(slug: str) -> bool:
    """Refresh one feed by slug. Used by the podping listener; the background
    scheduler staggers feeds through refresh_due_feeds instead."""
    podcast = db.get_podcast_row(slug)
    if not podcast or not podcast.get('source_url'):
        return False
    if is_local_feed(podcast):
        return False
    held = parse_iso_utc(podcast.get('retry_after_until'))
    if held and held > datetime.now(timezone.utc):
        refresh_logger.info(f"[{slug}] Podping noted; host asked us to wait, refresh left to the schedule")
        return True
    try:
        outcome = refresh_rss_feed(slug, podcast['source_url'])
        if not isinstance(outcome, RefreshOutcome):
            return bool(outcome)
        # A held full fetch is the backoff working as intended; the caller
        # must not log it or count it as a failed refresh.
        return outcome.success or outcome.status == 'parse_backoff'
    except Exception as e:
        refresh_logger.error(
            f"[{slug}] Single-feed refresh failed: {e}")
        return False


def _without_episodes(parsed_feed, episode_ids):
    """A shallow copy of the parsed feed minus entries whose episode_id is in episode_ids."""
    if not episode_ids or parsed_feed is None:
        return parsed_feed
    def entry_id(entry):
        for enclosure in entry.get('enclosures', []):
            if 'audio' in enclosure.get('type', ''):
                return rss_parser.generate_episode_id(enclosure.get('href', ''), entry.get('id'))
        return None
    trimmed = copy.copy(parsed_feed)
    trimmed.entries = [e for e in parsed_feed.entries if entry_id(e) not in episode_ids]
    return trimmed


def _build_and_save_served_rss(slug, feed_content, parsed_feed, podcast):
    """Render and persist a feed's served RSS. The caller holds storage.rss_build_lock(slug), which is not re-entrant."""
    _render_and_save_served_rss(slug, feed_content, parsed_feed, podcast)
    db.update_podcast(slug, last_checked_at=utc_now_iso())
    # A re-render means the upstream feed moved, so lookups pinned from the old copy are suspect.
    invalidate_episode_lookup_cache(slug)


def _render_and_save_served_rss(slug, feed_content, parsed_feed, podcast):
    """Run modify_feed for the current feed/output settings and persist the served RSS.

    Both feed_cap and processed_only resolve per-feed override -> global default
    -> hard fallback via the database mixin.
    """
    feed_cap = db.get_max_episodes_for_podcast(slug, podcast=podcast)
    direct = is_direct_feed(podcast)
    # A direct feed lists the publisher's episodes only; processed audio left on disk is not served.
    extra_episodes = [] if direct else db.get_processed_episodes_for_feed(podcast['id'])
    # Backfill the enclosure length for rows finalized before the
    # processed_size_bytes column existed; a one-time stat per episode.
    for ep in extra_episodes:
        rss_parser.backfill_processed_size(db, storage, slug, ep)

    # When the resolved value is True, hide upstream entries that have not
    # finished processing so auto-downloading clients don't hit 503.
    processed_only = not direct and db.is_only_expose_processed_for_podcast(slug, podcast=podcast)
    review_links = resolve_review_links_in_notes(db, podcast)
    processed_ids = None
    review_link_ids = None
    awaiting_ids = set(db.get_awaiting_approval_episode_ids(podcast['id']))
    parsed_feed = _without_episodes(parsed_feed, awaiting_ids)
    if processed_only or review_links:
        statuses, _ = db.get_episode_statuses_for_podcast(slug, podcast_id=podcast['id'])
        if processed_only:
            processed_ids = {eid for eid, status in statuses.items()
                             if status == 'processed' and eid not in awaiting_ids}
        if review_links:
            review_link_ids = statuses.keys() - awaiting_ids

    declared_sizes = None
    if not processed_only and not direct:
        import streaming_jit
        sized_ids = {ep['episode_id'] for ep in extra_episodes if ep.get('processed_size_bytes')}

        def _stream_hint_items():
            for entry in (parsed_feed.entries if parsed_feed else []):
                for enclosure in entry.get('enclosures', []):
                    if 'audio' not in enclosure.get('type', ''):
                        continue
                    episode_id = rss_parser.generate_episode_id(
                        enclosure.get('href', ''), entry.get('id'))
                    if episode_id not in sized_ids:
                        yield (
                            episode_id,
                            rss_parser._parse_itunes_duration(entry.get('itunes_duration')),
                            enclosure.get('length'),
                        )
                    break

        # The cached feed is shared, so it declares sizes as for any non-relay listener.
        declared_sizes = streaming_jit.declared_sizes_for_feed(db, podcast, _stream_hint_items())

    watermark_artwork = db.get_setting_bool('artwork_watermark_enabled', False)
    # None while feed auth is disabled, so serving reverts to keyless URLs
    # even though the stored key is retained for re-enable.
    feed_auth_key = active_feed_key(db)
    details = db.get_feed_render_details(podcast['id'])
    chapter_notes = chapter_notes_for(db, podcast, details.chapters)
    itunes_block = feed_itunes_block_enabled(db)
    processing_summaries = ({eid: v for eid, v in details.processing_summaries.items() if eid not in awaiting_ids}
                     if resolve_processing_summary_in_notes(db, podcast) else None)
    # Hide applies both title and duration exclusions to served RSS.
    hide_filters = podcast if podcast.get('title_skip_action') == 'hide' else {}
    modified_rss = rss_parser.modify_feed(feed_content, slug, storage=storage,
                                          max_episodes=feed_cap,
                                          extra_episodes=extra_episodes,
                                          processed_only=processed_only,
                                          processed_episode_ids=processed_ids,
                                          parsed_feed=parsed_feed,
                                          title_override=(podcast or {}).get('title_override'),
                                          description_override=(podcast or {}).get('description_override'),
                                          watermark_artwork=watermark_artwork,
                                          feed_auth_key=feed_auth_key,
                                          own_episode_guids=(podcast or {}).get('own_episode_guids'),
                                          hide_filters=hide_filters,
                                          chapter_notes=chapter_notes,
                                          applied_cuts=details.applied_cuts,
                                          review_link_ids=review_link_ids,
                                          processing_summaries=processing_summaries,
                                          itunes_block=itunes_block,
                                          podcasting2_flags=details.flags,
                                          podcast_row=podcast,
                                          declared_sizes=declared_sizes,
                                          direct=direct)
    if modified_rss is feed_content:
        raise ValueError('feed could not be rendered; the stored copy is kept')
    storage.save_rss(slug, modified_rss)
    db.clear_unmarked_repair(slug)


ONEOFFS_COVER_GATE = 'oneoffs_cover_replaced'


def replace_default_oneoffs_artwork() -> bool:
    """Once, swap a One-offs cover that is byte-identical to the Recents default for the One-offs cover."""
    try:
        conn = db.get_connection()
        if migration_recorded(conn, ONEOFFS_COVER_GATE):
            return False
        if not (ONEOFFS_ARTWORK_PATH.exists() and RECENTS_ARTWORK_PATH.exists()):
            return False
        stored = storage.artwork_file(ONEOFFS_SLUG)
        if not stored:
            return False  # no feed yet: look again next boot
        # Storage keeps uploaded bytes verbatim, so equal bytes means the stored cover is the default.
        if stored[0].read_bytes() == RECENTS_ARTWORK_PATH.read_bytes():
            if not storage.save_artwork(ONEOFFS_SLUG, ONEOFFS_ARTWORK_PATH.read_bytes(), 'image/png'):
                return False
            rebuild_served_rss(ONEOFFS_SLUG)
            invalidate_feed_cache()
            feed_logger.info("Replaced the default One-offs cover with its own artwork")
            _record_oneoffs_cover_gate(conn)
            return True
        _record_oneoffs_cover_gate(conn)
        return False
    except Exception as e:
        feed_logger.warning(f"One-offs cover replacement skipped: {e}")
        return False


def _record_oneoffs_cover_gate(conn):
    conn.execute("INSERT OR IGNORE INTO schema_migrations (name) VALUES (?)", (ONEOFFS_COVER_GATE,))
    conn.commit()


def rebuild_served_rss(slug, podcast=None):
    """Re-render one feed's served RSS with the current URL settings (feed auth
    key, cover badge, BASE_URL). Fetches upstream for fresh content but never
    re-discovers or queues episodes, so it cannot trigger processing or touch
    episode rows/stats. Returns True on success.
    """
    podcast = podcast or db.get_podcast_by_slug(slug)
    if is_local_feed(podcast):
        return local_feed_builder.rebuild_local_feed(slug, podcast)
    if is_recents_feed(podcast):
        return recents_feed.rebuild_recents_feed(podcast)
    if is_youtube_feed(podcast):
        return rebuild_youtube_feed(slug, podcast)
    if not podcast or not podcast.get('source_url'):
        return False
    try:
        # Fetch under the lock so a slower, staler fetch cannot save over a newer render.
        with storage.rss_build_lock(slug):
            feed_content = rss_parser.fetch_feed(podcast['source_url'], podcast=podcast)
            if not feed_content:
                return False
            parsed_feed = rss_parser.parse_feed(feed_content, source=slug)
            if not parsed_feed or (not parsed_feed.feed and not parsed_feed.entries
                                   and getattr(parsed_feed, 'bozo', False)):
                return False
            _build_and_save_served_rss(slug, feed_content, parsed_feed, podcast)
        return True
    except Exception as e:
        refresh_logger.warning(f"[{slug}] served RSS rebuild failed: {redact_exc_urls(e)}")
        return False


def refresh_feed_artwork(slug, podcast=None):
    """Re-pull a feed's cover art and rebuild its served RSS so the cover-art
    badge setting (issue #420) takes effect, without re-discovering or queuing
    episodes (so it never triggers processing). Returns True on success.
    """
    podcast = podcast or db.get_podcast_by_slug(slug)
    if not podcast or not podcast.get('source_url'):
        return False
    if is_local_feed(podcast):
        # Local artwork is uploaded, never re-fetched.
        return False
    try:
        if is_youtube_feed(podcast):
            _fetch_youtube_source_artwork(slug, podcast, force=True)
            _youtube_artwork_retry_at.pop(slug, None)
            storage.clear_watermark_cache(slug)
            return rebuild_served_rss(slug, podcast)
        # Re-derive candidates from the live feed so a manual refresh can recover
        # from a preferred candidate that started 404ing, not just re-fetch the
        # URL on the row. Falls back to the stored URL if the feed can't be fetched.
        candidates = []
        try:
            feed_content = rss_parser.fetch_feed(podcast['source_url'], podcast=podcast)
            if feed_content:
                candidates = rss_parser.extract_podcast_artwork_url(feed_content)
        except Exception as e:
            refresh_logger.warning(f"[{slug}] artwork candidate fetch failed: {redact_exc_urls(e)}")
        if not candidates and podcast.get('artwork_url'):
            candidates = [podcast['artwork_url']]
        # force, because the guard reads the same URL off the row and would always
        # match; without it this only cleared the badge variant. Then drop the
        # cached badge so it recomposites even when the cover itself is unchanged.
        if candidates:
            storage.download_artwork(slug, candidates, force=True)
        storage.clear_watermark_cache(slug)
    except Exception as e:
        refresh_logger.warning(f"[{slug}] artwork refresh failed: {e}")
        return False
    return rebuild_served_rss(slug, podcast)


def refresh_all_artwork():
    """Re-pull every feed's cover and rebuild its served RSS so the cover-art
    badge setting applies. Returns the number of feeds refreshed.
    """
    feed_map = get_feed_map()
    count = 0
    with ThreadPoolExecutor(max_workers=5) as executor:
        futures = {executor.submit(refresh_feed_artwork, slug): slug
                   for slug in feed_map}
        for future in as_completed(futures):
            try:
                if future.result():
                    count += 1
            except Exception as e:
                refresh_logger.error(f"[{futures[future]}] artwork refresh failed: {e}")
    return count


def rebuild_all_served_feeds():
    """Re-render every feed's served RSS with the current URL settings (feed auth
    key, cover badge, BASE_URL). Same no-processing guarantee as
    rebuild_served_rss. Returns the number of feeds rebuilt.
    """
    feed_map = get_feed_map()
    count = 0
    with ThreadPoolExecutor(max_workers=5) as executor:
        futures = {executor.submit(rebuild_served_rss, slug): slug
                   for slug in feed_map}
        for future in as_completed(futures):
            try:
                if future.result():
                    count += 1
            except Exception as e:
                refresh_logger.error(f"[{futures[future]}] served RSS rebuild failed: {e}")
    return count
