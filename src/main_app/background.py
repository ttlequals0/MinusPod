"""Background tasks: background_rss_refresh, background_queue_processor, run_cleanup, reset_stuck."""
import logging
import math
import os
import shutil
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Literal

import community_outbox
import failover
import geo_lookup
import run_context
import run_log
import system_jobs
from community_sync_engine import community_sync_tick
from audiobookshelf_sync import audiobookshelf_tick
from gpodder_sync import gpodder_tick
from config import (
    resolve_download_history_retention_days,
    DEFER_SERVICE_LLM, DEFER_SERVICE_WHISPER, LANE_LIGHT, LANE_MAIN, LANE_STREAM,
    FEED_REFRESH_OUTAGE_MIN_FEEDS, MAX_EPISODE_RETRIES,
    PROCESSING_MODE_CUE_ONLY, resolve_run_lane,
    resolve_episode_log_retention_days, resolve_processing_mode, resolve_refresh_floor_seconds,
    resolve_skip_transcription, episode_matches_feed_filters,
)
from database.client_settings import client_limit
from database.queue import AUTO_PROCESS_DIRECT, AUTO_PROCESS_DORMANT, PENDING_QUEUE_LIMIT
from database.search import FULL_REBUILD_SETTING
from db_backup_service import backup_in_progress
from processing_schedule import is_schedule_closed
from utils.constants import CANCELED_ERROR_MESSAGE, EpisodeStatus
from utils.time import now_ms, parse_iso_utc
from transcriber import local as transcriber_local
from transcriber.settings import active_whisper_settings
from whisper_pool import get_pool
# Singletons are bound in main_app/__init__.py before this submodule
# is loaded by the explicit `from main_app.background import ...` at
# the bottom of that file, so the apparent circular import is safe.
from main_app import db, hard_timeout, storage, shutdown_event
import streaming_jit
from main_app.pipeline.admission import _active_phases_for_admission, _admission_gates, _required_providers_for_admission, _resolve_route_snapshot
import recents_feed
from youtube import metadata as youtube_metadata

refresh_logger = logging.getLogger('podcast.refresh')
audio_logger = logging.getLogger('podcast.audio')

IDLE_WAIT_SECONDS = 5.0
WAITER_POLL_SECONDS = 10
# Idle wait while a hold blocks every pending row: the scan reads up to
# BLOCKED_SCAN_MAX_ROWS, so repeating it on the short tick is wasted work.
HELD_IDLE_WAIT_SECONDS = 30.0
# While streaming is usable the idle waits poll this often for a stream start a follower worker queued.
STREAM_POLL_SECONDS = 1.0
# Waiting streams settle on a shorter cadence than the 5-minute maintenance tick so idle abandons happen promptly.
STREAM_SETTLE_INTERVAL_SECONDS = 30.0
MAINTENANCE_INTERVAL_SECONDS = 300.0
# The refresh loop wakes on this short tick and refreshes only the feeds due
# this tick, so feed writes spread across the interval instead of landing in
# one whole-corpus burst that starves every other writer.
REFRESH_TICK_SECONDS = 60.0
# Shared-outage retry: each consecutive outage pass doubles the shortened
# wait, up to the normal refresh interval.
OUTAGE_RETRY_MAX_DOUBLINGS = 4
# Hold gating scans pending rows a page at a time and keeps paging only while
# every row of the page is blocked, so a pass that claims several rows does
# not meet an unscored one.
BLOCKED_SCAN_PAGE = PENDING_QUEUE_LIMIT
WAL_TRUNCATE_MIN_BYTES = 1024 * 1024
BLOCKED_SCAN_MAX_ROWS = 1000
# Cooldown before a failed search index rebuild is attempted again. The
# rebuild is a whole-corpus write, so retrying it every pass feeds the
# lock contention that made it fail.
INDEX_REBUILD_RETRY_SECONDS = 2700
INDEX_REBUILD_INTERVAL_SECONDS = 21600
INDEX_FULL_REBUILD_INTERVAL_SECONDS = 7 * 24 * 3600
DOWNLOAD_PRUNE_INTERVAL_SECONDS = 24 * 3600
# Epoch-second cadence stamps for the cleanup pass.
_INDEX_STATE = {'last_refresh': 0, 'last_full': 0}
_DOWNLOAD_STATE = {'last_prune': 0}
_GEO_STATE = {'thread': None}
_GEO_LOCK = threading.Lock()
_UPGRADE_STATE = {'thread': None, 'retry_at': None}
_UPGRADE_LOCK = threading.Lock()
# Pause between upgrade pages so a competing writer gets the lock between two of them.
UPGRADE_PAGE_PAUSE_SECONDS = 0.02
UPGRADE_RETRY_SECONDS = 3600.0
# Ceiling on deferring to active runs: an instance that is never idle would
# otherwise never rebuild at all.
INDEX_REBUILD_MAX_DEFERRAL_SECONDS = 2 * INDEX_REBUILD_INTERVAL_SECONDS


def _load_last_full_rebuild(db) -> float:
    """Epoch seconds of the last full index rebuild, 0.0 when unknown."""
    try:
        return float(db.get_system_setting(FULL_REBUILD_SETTING) or 0.0)
    except Exception:
        return 0.0


def _blocked_queue_entries(db, held_pairs: set, legacy_hold: bool = False) -> set:
    """Pending (slug, episode_id) pairs the dispatcher must skip while held.

    Scored per row because a pass-through override can leave one feed with both
    blocked and eligible rows. ``legacy_hold`` is the unscoped pre-migration
    marker that blocks every row needing an LLM account. Unresolvable routes
    leave a row eligible so the per-run check can refuse it.
    """
    # Both are slug-independent, so one resolution covers the whole scan.
    snapshot = _resolve_route_snapshot()
    if snapshot is None:
        return set()
    gates = _admission_gates(db)
    blocked: set = set()
    try:
        rows = db.get_pending_queued_episodes(limit=BLOCKED_SCAN_MAX_ROWS)
    except Exception as e:
        refresh_logger.warning(
            f"Could not list pending episodes for hold gating: {e}")
        return blocked
    for start in range(0, len(rows), BLOCKED_SCAN_PAGE):
        page = rows[start:start + BLOCKED_SCAN_PAGE]
        page_all_blocked = True
        for row in page:
            entry = (row['podcast_slug'], row['episode_id'])
            required = _required_providers_for_admission(
                entry[0], entry[1], snapshot=snapshot, gates=gates, queue_row=row)
            needs_an_account = required is None or bool(required)
            if ((legacy_hold and needs_an_account)
                    or (required and held_pairs & set(required))):
                blocked.add(entry)
                continue
            page_all_blocked = False
        if not page_all_blocked or len(page) < BLOCKED_SCAN_PAGE:
            break
    return blocked


# Tick name -> job name shown by GET /system/jobs.
_TICK_JOBS = {
    'offline_queue_tick': 'offline_queue',
    'rate_limit_hold_tick': 'rate_limit_hold',
    'youtube_sponsorblock_tick': 'sponsorblock_watch',
    'community_outbox_tick': 'community_outbox_drain',
    'youtube_metadata_backfill_tick': 'youtube_metadata_backfill',
    'stream_waiting_settle': 'stream_settle',
}


def _run_tick(tick_fn, name):
    """Run one scheduled tick, logging (never raising) on failure; None if it raised."""
    job = _TICK_JOBS.get(name)
    try:
        result = tick_fn(db)
        if job:
            system_jobs.record_run(job, True)
        return result
    except Exception as e:
        if job:
            system_jobs.record_run(job, False, f'{type(e).__name__}: {e}')
        refresh_logger.warning(f"{name} failed: {e}")
        # A tick that died mid-write may have left a transaction open; clear
        # it here so the next write in this iteration cannot commit the
        # tick's partial work (issue #566).
        db.clear_leaked_transaction(refresh_logger, name)
        return None


def _offline_queue_target_resolver(settings_db):
    snapshot = _resolve_route_snapshot()
    try:
        gates = _admission_gates(settings_db)
    except Exception:
        gates = None

    def resolve(service, episode):
        slug = episode['podcast_slug']
        episode_id = episode['episode_id']
        podcast_row = settings_db.get_podcast_row(slug)
        episode_row = settings_db.get_episode(slug, episode_id)
        rerun_mode = (episode_row or {}).get('reprocess_mode')
        mode = resolve_processing_mode(podcast_row, episode_row)
        if resolve_run_lane(podcast_row, episode_row) == LANE_LIGHT:
            return []
        if service == DEFER_SERVICE_LLM:
            phases = None if snapshot is None else _active_phases_for_admission(
                slug, episode_id, snapshot=snapshot, gates=gates)
            return failover.run_probe_targets(phases, whisper_required=False)
        if service != DEFER_SERVICE_WHISPER:
            return []

        skip_transcription = (
            mode == PROCESSING_MODE_CUE_ONLY
            and resolve_skip_transcription(podcast_row)
        )
        if (skip_transcription or rerun_mode == 'llm'):
            return []
        active = active_whisper_settings()
        return ['whisper:failover' if active.get('is_failover') else 'whisper:active']

    return resolve


def _run_geo_lookup_safely():
    try:
        with system_jobs.track('geo_lookup'):
            geo_lookup.run_geo_lookup(db)
    except Exception as e:
        refresh_logger.error(f"Download geo lookup failed: {e}")


def _start_geo_lookup():
    """Run the geo lookup off the maintenance thread; skip while one is still running."""
    # The settings PUT and the maintenance loop can both call this at once.
    with _GEO_LOCK:
        running = _GEO_STATE['thread']
        if running is not None and running.is_alive():
            return
        thread = threading.Thread(target=_run_geo_lookup_safely, name='download-geo', daemon=True)
        _GEO_STATE['thread'] = thread
        thread.start()


def _run_deferred_upgrade_safely(clock=time.time):
    run_context.mark_background_thread()
    try:
        ok = db.run_deferred_upgrade_steps(
            pause=lambda: shutdown_event.wait(UPGRADE_PAGE_PAUSE_SECONDS), should_stop=shutdown_event.is_set)
    except Exception as e:
        refresh_logger.warning(f"Deferred upgrade steps failed with {type(e).__name__}: {e}")
        ok = False
    finally:
        run_context.clear_background_thread()
    system_jobs.record_run('deferred_upgrade_steps', ok)
    _UPGRADE_STATE['retry_at'] = None if ok else clock() + UPGRADE_RETRY_SECONDS


def start_deferred_upgrade_steps(clock=time.time):
    """Run the upgrade steps startup left pending off the request path; a failed run is retried after an hour."""
    with _UPGRADE_LOCK:
        running = _UPGRADE_STATE['thread']
        retry_at = _UPGRADE_STATE['retry_at']
        if (running is not None and running.is_alive()) or (retry_at is not None and clock() < retry_at):
            return
        if not db.pending_upgrade_steps():
            return
        thread = threading.Thread(target=lambda: _run_deferred_upgrade_safely(clock),
                                  name='deferred-upgrade', daemon=True)
        _UPGRADE_STATE['thread'] = thread
        thread.start()


def run_cleanup():
    """Run episode cleanup based on retention period."""
    try:
        reset_count, freed_mb = db.cleanup_old_episodes(storage=storage)
        if reset_count > 0:
            refresh_logger.info(f"Cleanup: reset {reset_count} episodes to discovered, freed {freed_mb:.1f} MB")
            recents_feed.rebuild_recents_feed()
    except Exception as e:
        refresh_logger.error(f"Cleanup failed: {e}")
        db.clear_leaked_transaction(refresh_logger, 'cleanup')

    # Marks left by a restart or an upload that finished: delete once the episode is idle.
    try:
        from api.episode_delete import sweep_requested_deletes  # api imports main_app at load
        with system_jobs.track('requested_delete_sweep') as sweep:
            done = sweep_requested_deletes(db, storage, skip=hard_timeout.has_live_orphan)
            sweep.detail = f'{done} deleted' if done else None
            if done:
                refresh_logger.info(f"Cleanup: completed {done} requested episode delete(s)")
    except Exception as e:
        refresh_logger.error(f"Requested delete sweep failed: {e}")
        db.clear_leaked_transaction(refresh_logger, 'requested delete sweep')

    # Clean orphan podcast directories (podcasts deleted from DB but directories remain)
    try:
        with system_jobs.track('orphan_directory_sweep'):
            valid_slugs = {p['slug'] for p in db.get_all_podcast_rows()}
            podcast_base = os.path.join(storage.data_dir, 'podcasts')
            if os.path.exists(podcast_base):
                for slug in os.listdir(podcast_base):
                    if slug not in valid_slugs:
                        orphan_path = os.path.join(podcast_base, slug)
                        if os.path.isdir(orphan_path):
                            refresh_logger.warning(f"Removing orphan podcast directory: {slug}")
                            shutil.rmtree(orphan_path, ignore_errors=True)
    except Exception as e:
        refresh_logger.error(f"Orphan cleanup failed: {e}")

    # Episode run logs (#660): prune by age and drop files no row points at.
    # Hourly at most; the cleanup tick runs far more often than the log tree
    # changes, and the sweep walks every stored log.
    try:
        last_sweep = getattr(run_cleanup, '_last_run_log_sweep', 0)
        if time.time() - last_sweep > 3600:
            run_cleanup._last_run_log_sweep = time.time()
            pruned, orphans = run_log.sweep_expired_logs(
                db, storage.data_dir, resolve_episode_log_retention_days(db))
            if pruned or orphans:
                refresh_logger.info(
                    f"Cleanup: removed {pruned} expired run log(s) and {orphans} orphan file(s)")
    except Exception as e:
        refresh_logger.error(f"Run log cleanup failed: {e}")

    # Streamed JIT cut files that duplicate published audio: removed once the
    # published version has been the served audio for the grace period.
    try:
        with system_jobs.track('stream_file_sweep') as stream_sweep:
            removed, freed = streaming_jit.sweep_published_stream_files(storage, db)
            if removed:
                stream_sweep.detail = f'{removed} removed'
                refresh_logger.info(
                    f"Cleanup: removed {removed} published stream artifact(s), "
                    f"freed {freed / 1e6:.1f} MB")
    except Exception as e:
        refresh_logger.error(f"Stream artifact sweep failed: {e}")

    # Stale peaks temp files from interrupted writes: one directory scan per feed, hourly.
    try:
        last_sweep = getattr(run_cleanup, '_last_peaks_temp_sweep', 0)
        if time.time() - last_sweep > 3600:
            run_cleanup._last_peaks_temp_sweep = time.time()
            removed = storage.sweep_peaks_temp_files()
            if removed:
                refresh_logger.info(f"Cleanup: removed {removed} stale peaks temp file(s)")
    except Exception as e:
        refresh_logger.error(f"Peaks temp cleanup failed: {e}")

    # Failed sign-in records whose window and lockout have passed.
    try:
        removed = db.cleanup_auth_failures()
        if removed:
            refresh_logger.info(f"Cleanup: removed {removed} expired failed sign-in record(s)")
    except Exception as e:
        refresh_logger.error(f"Auth failure cleanup failed: {e}")

    # Client data past the change feed retention; it is read each run so a changed setting applies.
    try:
        days = client_limit(db, 'eventRetentionDays')
    except Exception as e:
        refresh_logger.error(f"Client data cleanup could not read its retention: {e}")
    else:
        # The events purge records its horizon for resync.
        for noun, cleanup, purge in (
            ('listening deletion marker', 'listening marker cleanup', lambda: db.listening_purge_markers(now_ms(), days)),
            ('processing request record', 'processing request cleanup', lambda: db.purge_client_requests(days)),
            ('new feed count', 'new feed count cleanup', db.purge_new_feed_additions),
            ('change feed event', 'change feed cleanup', lambda: db.purge_client_events(days)),
        ):
            try:
                removed = purge()
                if removed:
                    refresh_logger.info(f"Cleanup: removed {removed} {noun}(s)")
            except Exception as e:
                refresh_logger.error(f"{cleanup.capitalize()} failed: {e}")
                db.clear_leaked_transaction(refresh_logger, cleanup)

    # Download history: drop rows past retention (geo lookup runs on the 5-minute tick).
    if time.time() - _DOWNLOAD_STATE['last_prune'] > DOWNLOAD_PRUNE_INTERVAL_SECONDS:
        try:
            db.prune_downloads(resolve_download_history_retention_days(db))
            _DOWNLOAD_STATE['last_prune'] = time.time()
        except Exception as e:
            refresh_logger.error(f"Download history prune failed: {e}")

    # Journal refresh every 6 hours, full rebuild weekly. Both log their own results.
    try:
        from processing_queue import ProcessingQueue
        now = time.time()
        overdue_by = now - _INDEX_STATE['last_refresh']
        # Another worker or the API route may have rebuilt since this process cached its stamp.
        # A stamp in the future (clock stepped back) would suppress the weekly rebuild, so ignore it.
        _INDEX_STATE['last_full'] = max(
            (t for t in (_INDEX_STATE['last_full'], _load_last_full_rebuild(db)) if t <= now),
            default=0.0)
        full_due = now - _INDEX_STATE['last_full'] > INDEX_FULL_REBUILD_INTERVAL_SECONDS
        if overdue_by > INDEX_REBUILD_INTERVAL_SECONDS:
            # A whole-corpus rewrite alongside a live run is what produces the
            # "database is locked" failures; wait for an idle pass, but only
            # up to the deferral ceiling.
            if (overdue_by <= INDEX_REBUILD_MAX_DEFERRAL_SECONDS
                    and ProcessingQueue().slot_count() > 0):
                refresh_logger.debug("Search index rebuild deferred: a run is active")
            else:
                try:
                    if full_due:
                        db.rebuild_search_index()
                        _INDEX_STATE['last_full'] = now
                    else:
                        db.refresh_search_index()
                    _INDEX_STATE['last_refresh'] = now
                except Exception as e:
                    refresh_logger.error(f"Search index rebuild failed: {e}")
                    db.clear_leaked_transaction(refresh_logger, 'search index rebuild')
                    # Back off instead of retrying on the next pass: the retry
                    # feeds the same contention that made this attempt fail.
                    _INDEX_STATE['last_refresh'] = (
                        now - INDEX_REBUILD_INTERVAL_SECONDS + INDEX_REBUILD_RETRY_SECONDS)
    except Exception as e:
        # The rebuild has its own handler, so this is the slot lookup failing;
        # it touched no index, so the cadence stays as it was.
        refresh_logger.error(f"Search index rebuild check failed: {e}")


def _resolve_refresh_interval_seconds() -> float:
    """The configured refresh interval in seconds, clamped 5-1440 minutes."""
    return resolve_refresh_floor_seconds(db)


def _due_batch_size(interval_seconds: float, active_count: int) -> int:
    """Per-tick feed cap that covers the whole set once per interval, floored at
    the outage sample size so a backlog still gives outage detection a batch to
    judge. The due-filter keeps steady-state cadence to once per interval."""
    ticks = max(interval_seconds / REFRESH_TICK_SECONDS, 1.0)
    steady = math.ceil(active_count / ticks)
    return max(steady, FEED_REFRESH_OUTAGE_MIN_FEEDS)


def background_rss_refresh():
    """Refresh due RSS feeds on a short tick, staggered across the interval.

    The default 15-minute interval spreads writes so they do not contend in one
    burst. Heavy maintenance runs behind its own timer. Uses
    shutdown_event.wait() so shutdown can interrupt the sleep.
    """
    from main_app.feeds import refresh_due_feeds
    from pricing_fetcher import refresh_pricing_if_stale
    from db_backup_service import db_backup_tick
    from pattern_cleanup import new_pattern_cleanup_tick, pattern_cleanup_tick
    from update_checker import update_check_tick
    from youtube.metadata import backfill_tick as metadata_backfill_tick
    from youtube.watch import sponsorblock_tick
    from youtube.ytdlp import update_tick as ytdlp_update_tick
    outage_passes = 0
    # None (not 0.0) so the first pass always runs: monotonic() is uptime,
    # which can be below interval_seconds on a freshly booted host.
    last_maintenance = None
    while not shutdown_event.is_set():
        interval_seconds = _resolve_refresh_interval_seconds()
        batch = _due_batch_size(interval_seconds, db.count_subscribed_feeds())
        result = refresh_due_feeds(batch)

        # Maintenance keeps its old once-per-interval cadence rather than
        # running on every short tick; run_cleanup's orphan-directory walk is
        # not internally time-gated.
        if last_maintenance is None or time.monotonic() - last_maintenance >= interval_seconds:
            last_maintenance = time.monotonic()
            run_cleanup()
            refresh_pricing_if_stale()  # TTL-gated, fetches once per 24h
            # Each of these is gated by its own setting and schedule, so it is
            # safe to call on the maintenance cadence.
            _run_tick(db_backup_tick, 'db_backup_tick')
            _run_tick(pattern_cleanup_tick, 'pattern_cleanup_tick')
            _run_tick(update_check_tick, 'update_check_tick')
        # These self-throttle, so they run every pass.
        _run_tick(sponsorblock_tick, 'youtube_sponsorblock_tick')
        _run_tick(new_pattern_cleanup_tick, 'new_pattern_cleanup_tick')
        _run_tick(community_sync_tick, 'community_sync_tick')
        _run_tick(community_outbox.outbox_tick, 'community_outbox_tick')
        _run_tick(gpodder_tick, 'gpodder_tick')
        _run_tick(audiobookshelf_tick, 'audiobookshelf_tick')
        _run_tick(metadata_backfill_tick, 'youtube_metadata_backfill_tick')
        _run_tick(ytdlp_update_tick, 'youtube_ytdlp_update_tick')
        # Guard point for issue #566: a tick that swallowed a write failure
        # may have left a transaction open. Clear it before the wait so it
        # cannot block other writers.
        db.clear_leaked_transaction(refresh_logger, 'refresh loop')
        wait_seconds = REFRESH_TICK_SECONDS

        # A shared outage backs the wait off (doubling per pass, capped at the
        # interval) so a down host is not hit every tick; recovery returns to
        # the tick.
        outage = result.get('outage') if isinstance(result, dict) else None
        if outage and outage.get('detected'):
            retry_at = parse_iso_utc(outage.get('nextRetryAt'))
            if retry_at:
                backoff = (retry_at - datetime.now(timezone.utc)).total_seconds()
                backoff *= 2 ** min(outage_passes, OUTAGE_RETRY_MAX_DOUBLINGS)
                if backoff > 0:
                    wait_seconds = max(wait_seconds, min(backoff, interval_seconds))
            outage_passes += 1
            # The refresh batch armed this setting at the base delay and the
            # system health panel renders it, so correct it to the attempt
            # this loop will actually make.
            try:
                db.set_setting(
                    'feeds_next_refresh_retry_at',
                    (datetime.now(timezone.utc)
                     + timedelta(seconds=wait_seconds)).isoformat())
            except Exception as e:
                refresh_logger.warning(f"Could not record the next refresh retry: {e}")
        else:
            outage_passes = 0

        # Wait, but allow early exit on shutdown. A changed setting applies
        # after the current wait completes.
        shutdown_event.wait(timeout=wait_seconds)


ClaimResult = Literal['started', 'skipped', 'bounced']


def _run_claimed_episode(queued: dict, running: set, lane: str) -> ClaimResult:
    """Handle one claim's gates and start inline; the run polls on its own thread.

    'started': a waiter thread owns the run. 'skipped': the row was closed
    without starting. 'bounced': the row went back to 'pending' and the
    dispatcher should back off before reclaiming it.
    """
    try:
        queue_id = queued['id']
        slug = queued['podcast_slug']
        episode_id = queued['episode_id']
        original_url = queued['original_url']
        title = queued.get('title', 'Unknown')
        podcast_name = queued.get('podcast_title', slug)
        published_at = queued.get('published_at')
        description = queued.get('description')
    except Exception as e:
        # Malformed claim row: nothing has touched it yet, so put it back
        # rather than mark it failed.
        queue_id = queued.get('id') if isinstance(queued, dict) else None
        refresh_logger.error(f"Auto-process error reading claimed row {queue_id}: {e}")
        if queue_id is not None:
            db.clear_leaked_transaction(refresh_logger, 'auto-process error path')
            db.close_claimed_queue_row(queue_id, 'pending')
        return 'bounced'

    try:
        from main_app.processing import start_background_processing

        # Every status write below reports on the row this claim
        # holds, so all of them go through close_claimed_queue_row.
        # Resolve automatic processing and feed filters from one podcast row.
        podcast = db.get_podcast_by_slug(slug)
        auto_block = db.auto_process_block(slug, podcast)
        auto_process_enabled = auto_block is None
        episode_row = None
        if podcast and (podcast.get('min_duration_seconds') is not None
                        or podcast.get('max_duration_seconds') is not None):
            episode_row = db.get_episode(slug, episode_id)
        feed_filtered = episode_matches_feed_filters(
            {**(episode_row or {}), 'title': title, 'description': description}, podcast)

        # A direct feed processes nothing, whoever asked; its audio stays with the publisher.
        if auto_block == AUTO_PROCESS_DIRECT:
            db.close_claimed_queue_row(queue_id, 'completed', 'skipped: direct feed')
            stale = db.get_episode(slug, episode_id)
            if stale and stale.get('status') == EpisodeStatus.PENDING:
                db.upsert_episode(slug, episode_id, status=EpisodeStatus.DISCOVERED.value)
            refresh_logger.info(f"[{slug}:{episode_id}] Skipped - direct feed")
            return 'skipped'

        # An explicit user reprocess bypasses both gates below; only
        # fetched when a gate would otherwise skip this claim.
        user_requested = False
        if not auto_process_enabled or feed_filtered:
            episode_row = episode_row or db.get_episode(slug, episode_id)
            user_requested = bool(episode_row and episode_row.get('reprocess_requested_at'))

        # Auto-process gate (inside the try so a gate error reverts the claimed
        # row instead of leaving it in 'processing'): skip if disabled, unless
        # the user explicitly reprocessed (reprocess_requested_at set).
        if not auto_process_enabled:
            if not user_requested:
                if auto_block == AUTO_PROCESS_DORMANT:
                    # Keep the row pending: the claim skips dormant feeds, and the feed's next fetch releases it.
                    db.close_claimed_queue_row(queue_id, 'pending')
                    refresh_logger.info(f"[{slug}:{episode_id}] Held - feed dormant (no recent feed requests)")
                    return 'bounced'
                reason = 'Auto-process disabled for this feed'
                db.close_claimed_queue_row(queue_id, 'completed', reason)
                refresh_logger.info(f"[{slug}:{episode_id}] Skipped - {reason}")
                return 'skipped'
            refresh_logger.info(f"[{slug}:{episode_id}] Auto-process disabled but user-initiated reprocess; honoring")

        # Explicit manual reprocessing bypasses the feed filters.
        if feed_filtered and not user_requested:
            db.close_claimed_queue_row(queue_id, 'completed', 'skipped: feed filters')
            refresh_logger.info(f"[{slug}:{episode_id}] Skipped - feed filter match: {title}")
            return 'skipped'

        refresh_logger.info(f"[{slug}:{episode_id}] Auto-processing queued episode: {title}")

        # Try to start background processing using the existing queue
        started, reason = start_background_processing(
            slug, episode_id, original_url, title, podcast_name, description, None, published_at, lane=lane
        )

        if started:
            # Row stays claimed 'processing'. A daemon thread polls it to
            # completion and files the verdict, freeing this thread to keep
            # claiming up to the pool's remaining slots.
            waiter = threading.Thread(
                target=_wait_and_signal, args=(queue_id, slug, episode_id),
                daemon=True, name=f"episode-{slug}-{episode_id}")
            try:
                waiter.start()
            except Exception as e:
                # The run is already live (start_background_processing
                # returned True); a failed poller thread must not mark the
                # row failed. Leave it as 'processing' for the orphan sweep.
                refresh_logger.error(f"[{slug}:{episode_id}] Could not start claim waiter thread: {e}")
                return 'skipped'
            running.add(waiter)
            return 'started'
        elif reason == "already_processing":
            # Episode is already being processed elsewhere. Release our
            # claim back to 'pending'; the dispatcher backs off before retrying.
            db.close_claimed_queue_row(queue_id, 'pending')
            refresh_logger.info(f"[{slug}:{episode_id}] Already processing, will retry")
            return 'bounced'
        else:
            # Queue busy or rate-limit paused; put back in queue and back off.
            db.close_claimed_queue_row(queue_id, 'pending')
            refresh_logger.debug(f"[{slug}:{episode_id}] Queue busy, will retry")
            return 'bounced'

    except Exception as e:
        # Clear any leaked transaction before the status write so
        # the bookkeeping cannot commit partial work (issue #566).
        db.clear_leaked_transaction(refresh_logger, 'auto-process error path')
        db.close_claimed_queue_row(queue_id, 'failed', str(e))
        refresh_logger.error(f"[{slug}:{episode_id}] Auto-process error: {e}")
        return 'skipped'


# Set by every waiter as its run ends, so the dispatcher wakes on any run instead of polling one.
_run_ended = threading.Event()


def _wait_and_signal(queue_id: int, slug: str, episode_id: str) -> None:
    try:
        _wait_for_claimed_episode(queue_id, slug, episode_id)
    finally:
        _run_ended.set()


def _wait_for_claimed_episode(queue_id: int, slug: str, episode_id: str) -> None:
    """Poll a started run to completion and close its claimed row with the verdict."""
    from processing_queue import ProcessingQueue
    from rate_limit_hold import any_hold_active
    try:
        # No cap: the hard timeout enforcer fails a hung run, and giving up first would requeue a row it is about to fail.
        waited = 0
        queue = ProcessingQueue()
        # Consecutive polls where the row says processing but no
        # worker holds the lock. One poll of grace lets a job
        # that just finished write its status first.
        orphan_polls = 0
        deleted = False
        while not shutdown_event.is_set():
            shutdown_event.wait(timeout=WAITER_POLL_SECONDS)
            waited += WAITER_POLL_SECONDS
            episode = db.get_episode_state(slug, episode_id)
            if episode is None:
                deleted = True
                break
            if episode['status'] in ('processed', 'failed', 'permanently_failed', 'deferred', 'discovered', 'streamed'):
                break
            # A rate-limit hold put the row back to pending.
            if episode['status'] == 'pending' and any_hold_active(db):
                break
            if queue.is_processing(slug, episode_id):
                orphan_polls = 0
                continue
            orphan_polls += 1
            if orphan_polls >= 2:
                refresh_logger.warning(
                    f"[{slug}:{episode_id}] Row says {episode['status']} but no worker holds "
                    f"the lock after {waited}s; treating as orphaned"
                )
                break

        # The job writes its status before its finally block drops
        # the lock; wait that gap out so the next claim does not trip
        # acquire's same-process rejection.
        for _ in range(60):
            if shutdown_event.is_set() or not queue.is_processing(slug, episode_id):
                break
            shutdown_event.wait(timeout=0.5)

        if deleted:
            refresh_logger.info(
                f"[{slug}:{episode_id}] Episode was deleted while queued or processing; "
                "nothing to retry")
            return

        # Check final status
        episode = db.get_episode(slug, episode_id)
        if episode and episode['status'] == 'processed':
            # finalize already closes the row on success, so only a
            # row back in 'pending' means the run queued a rerun.
            if (db.close_claimed_queue_row(queue_id, 'completed')
                    or db.get_queue_row_status(queue_id) != 'pending'):
                refresh_logger.info(f"[{slug}:{episode_id}] Auto-process completed successfully")
            else:
                refresh_logger.info(
                    f"[{slug}:{episode_id}] Auto-process completed; a rerun was "
                    f"queued during the run and stays queued")
        elif episode and episode['status'] == 'processing':
            # Still running: requeue rather than fail. The next
            # claim restarts an orphan, since the lock gates a
            # start, not the row's status.
            db.close_claimed_queue_row(queue_id, 'pending')
            if queue.is_processing(slug, episode_id):
                refresh_logger.info(f"[{slug}:{episode_id}] Still processing after {waited}s, will check again later")
            else:
                refresh_logger.warning(f"[{slug}:{episode_id}] Orphaned after {waited}s with no worker on it; requeued")
        elif episode and episode['status'] == 'deferred':
            # Offline queue (#482) owns the episode now. Close the row so it is
            # not counted as a failure; the re-drive re-opens it as pending.
            db.close_claimed_queue_row(queue_id, 'completed')
            refresh_logger.info(f"[{slug}:{episode_id}] Deferred to offline queue (endpoint unreachable)")
        elif (episode and episode['status'] == 'streamed'
                and db.get_queue_row_status(queue_id) in ('pending', 'completed')):
            # A stream ended: its normal run is queued, or its row closed (waiting stream, kept preview).
            refresh_logger.info(f"[{slug}:{episode_id}] Stream ended; queue row left as the stream set it")
        elif episode and episode['status'] == 'discovered':
            # A YouTube episode stepped aside to wait for SponsorBlock marks;
            # the watcher re-queues it, so the row closes without a failure.
            db.close_claimed_queue_row(queue_id, 'completed')
            refresh_logger.info(f"[{slug}:{episode_id}] Waiting for SponsorBlock marks; queue row closed")
        elif (episode and episode['status'] == 'pending'
                and any_hold_active(db)):
            # The failure handler already reopened the row as
            # pending; it is claimed again after the reset.
            refresh_logger.info(f"[{slug}:{episode_id}] Paused by rate-limit hold; stays queued")
        elif (episode and episode['status'] in ('pending', 'streamed')
                and episode.get('error_message') == CANCELED_ERROR_MESSAGE):
            # Only a user cancel closes the row. The stuck-row
            # sweep also writes 'pending', and that one still
            # needs the retry ladder.
            db.close_claimed_queue_row(queue_id, 'completed')
            refresh_logger.info(f"[{slug}:{episode_id}] Cancelled; queue row closed")
        else:
            # Actually failed - get the real error message
            error_msg = episode.get('error_message') if episode else None
            if not error_msg:
                error_msg = f"Processing ended with status: {episode.get('status') if episode else 'unknown'}"
            wrote = db.close_claimed_queue_row(queue_id, 'failed', error_msg)
            episode_status = episode.get('status') if episode else None
            if not wrote and db.get_queue_row_status(queue_id) == 'pending':
                refresh_logger.info(
                    f"[{slug}:{episode_id}] Run ended as {episode_status}; a rerun "
                    f"was queued during the run and stays queued")
            elif episode_status == EpisodeStatus.PERMANENTLY_FAILED:
                refresh_logger.warning(f"[{slug}:{episode_id}] Auto-process permanently failed: {error_msg}")
            else:
                refresh_logger.info(f"[{slug}:{episode_id}] Auto-process failed (transient), will auto-retry: {error_msg}")

    except Exception as e:
        # Clear any leaked transaction before the status write so
        # the bookkeeping cannot commit partial work (issue #566).
        db.clear_leaked_transaction(refresh_logger, 'auto-process error path')
        db.close_claimed_queue_row(queue_id, 'failed', str(e))
        refresh_logger.error(f"[{slug}:{episode_id}] Auto-process error: {e}")


def _run_maintenance_tick(registry):
    """Queue hygiene, offline-queue drive and geo lookup, every 5 minutes."""
    from offline_queue import offline_queue_tick
    # A live slot means the run is still going, whatever the row's
    # age says: updated_at is only written at a stage change.
    with system_jobs.track('queue_hygiene') as hygiene:
        reset_count, failed_count = db.reset_orphaned_queue_items(
            stuck_minutes=65, exclude_running=registry.get_current())
        if reset_count > 0 or failed_count > 0:
            refresh_logger.info(f"Reset {reset_count} orphaned queue items, {failed_count} exceeded max attempts")
            hygiene.detail = f'{reset_count} reset, {failed_count} failed'

    with system_jobs.track('failed_queue_retry') as retry:
        retry_count = db.reset_failed_queue_items(max_retries=MAX_EPISODE_RETRIES)
        if retry_count > 0:
            refresh_logger.info(f"Reset {retry_count} failed queue items for automatic retry")
            retry.detail = f'{retry_count} rows reset'

    # A waiting stream no one listens to goes to the normal queue before the stuck reset can touch it.
    _run_tick(lambda settings_db: streaming_jit.settle_waiting_streams(settings_db, storage),
              'stream_waiting_settle')

    # Backstop for every way a stamp becomes unrunnable (settings, imports, feed overrides, restarts).
    _run_tick(streaming_jit.release_unrunnable_streams, 'stream_release')

    # Episode rows orphaned in 'processing' by a killed worker.
    # This ran at startup only, so a row could sit unprocessable
    # until the next restart.
    with system_jobs.track('stuck_processing_reset'):
        reset_stuck_processing_episodes()

    # Offline queue (#482): expire deferred episodes past their
    # TTL and re-queue the rest once their service is reachable.
    _run_tick(
        lambda settings_db: offline_queue_tick(
            settings_db, _offline_queue_target_resolver),
        'offline_queue_tick')

    db.clear_completed_queue_items(older_than_hours=24)
    expired_failed = db.clear_expired_failed_queue_items()
    if expired_failed > 0:
        refresh_logger.info(f"Removed {expired_failed} failed queue items past the retry window")

    _start_geo_lookup()

    start_deferred_upgrade_steps()

    _maybe_checkpoint_wal(registry)

    _run_tick(system_jobs.flush, 'system_jobs_flush')


# Runs a web worker can hand to the leader; each takes the settings db.
REQUESTED_RUNNERS = {
    'stuck_processing_reset': lambda settings_db: reset_stuck_processing_episodes(),
    'failed_queue_retry': lambda settings_db: settings_db.reset_failed_queue_items(
        max_retries=MAX_EPISODE_RETRIES, force=True),
    'youtube_metadata_backfill': lambda settings_db: youtube_metadata.backfill_tick(settings_db, force=True),
    'community_outbox_drain': lambda settings_db: community_outbox.outbox_tick(settings_db),
}


def run_requested_jobs(settings_db):
    """Run the jobs a web worker asked for, record each and flush once after them."""
    requested = system_jobs.take_requested(settings_db)
    if not requested:
        return
    for name in requested:
        try:
            with system_jobs.track(name) as run:
                result = REQUESTED_RUNNERS[name](settings_db)
                if name == 'failed_queue_retry':
                    run.detail = f'{result} rows reset'
        except Exception as e:
            refresh_logger.warning(f"Requested run of {name} failed: {e}")
            settings_db.clear_leaked_transaction(refresh_logger, name)
    system_jobs.flush(settings_db)


def _wal_bytes() -> int:
    try:
        return os.stat(f'{db.db_path}-wal').st_size
    except OSError:
        return 0


def _maybe_checkpoint_wal(registry) -> None:
    """Truncate a sizeable WAL while idle; a reader in the way means try again next tick."""
    if registry.slot_count() != 0 or backup_in_progress(db) or _wal_bytes() < WAL_TRUNCATE_MIN_BYTES:
        return
    try:
        result = db.checkpoint_wal(mode='truncate')
    except Exception as e:
        refresh_logger.warning(f"WAL truncating checkpoint failed: {e}")
        return
    if result.get('busy'):
        refresh_logger.debug("WAL truncating checkpoint skipped: a reader blocked it")
    else:
        refresh_logger.debug(
            "WAL truncated: log_pages=%s checkpointed_pages=%s duration_ms=%s",
            result['logPages'], result['checkpointedPages'], result['durationMs'])


def _idle_checks() -> None:
    transcriber_local.unload_whisper_if_idle()
    hard_timeout.enforce_if_due()


def _stream_request_pending(stream_cap: int, blocked) -> bool:
    """Whether a stream-stamped row is claimable and the stream lane has a free slot."""
    from processing_queue import ProcessingQueue
    return (ProcessingQueue().slot_count(LANE_STREAM) < stream_cap
            and db.has_claimable_queued_episode(blocked, LANE_STREAM))


def _idle_wait(event: threading.Event, timeout: float, stream_cap: int = 0, blocked=()) -> bool:
    """event.wait(timeout), cut short within STREAM_POLL_SECONDS by a queued stream start (plain wait while streaming is off)."""
    if stream_cap <= 0 or not streaming_jit.streams_usable(db):
        return event.wait(timeout=timeout)
    deadline = time.monotonic() + timeout
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        if event.wait(timeout=min(STREAM_POLL_SECONDS, remaining)):
            return True
        if _stream_request_pending(stream_cap, blocked):
            return False


def _wait_for_a_run_to_end(running: set, stream_cap: int = 0, blocked=()) -> None:
    """Block until any claimed run ends or one idle interval passes, then run the idle checks."""
    if not any(waiter.is_alive() for waiter in running):
        return _idle_checks()
    _idle_wait(_run_ended, IDLE_WAIT_SECONDS, stream_cap, blocked)
    _run_ended.clear()
    _idle_checks()


def background_queue_processor():
    """Dispatcher: keep up to the pool's max_episodes claimed rows running."""
    from processing_queue import ProcessingQueue, is_processing_paused, lane_limit
    from rate_limit_hold import (
        active_held_pairs, get_active_hold, probe_rate_limit, rate_limit_hold_tick,
    )
    run_context.mark_background_thread()
    try:
        refresh_logger.info("Auto-process queue processor started")
        registry = ProcessingQueue()
        # A stamp left from before a restart may no longer be runnable.
        _run_tick(streaming_jit.release_unrunnable_streams, 'stream_release')
        running: set[threading.Thread] = set()
        # Backdated so the very first pass always runs the maintenance block.
        last_maintenance = time.monotonic() - MAINTENANCE_INTERVAL_SECONDS
        last_stream_settle = time.monotonic() - STREAM_SETTLE_INTERVAL_SECONDS
        last_probe = time.monotonic() - 3600
        backoff = 30  # Initial backoff for a bounced claim
        rate_limit_pause_logged = False
        held_message = None
        while not shutdown_event.is_set():
            # Guard point for issue #566 (see Database.rollback_open_transaction).
            db.clear_leaked_transaction(refresh_logger, 'queue processor')
            try:
                # Orphan/failed-item sweep, stuck-row reset, offline-queue drive:
                # every 5 minutes of wall-clock time (the first pass runs it too).
                if time.monotonic() - last_maintenance >= MAINTENANCE_INTERVAL_SECONDS:
                    last_maintenance = time.monotonic()
                    last_stream_settle = last_maintenance
                    _run_maintenance_tick(registry)
                elif (time.monotonic() - last_stream_settle >= STREAM_SETTLE_INTERVAL_SECONDS
                        and streaming_jit.streams_usable(db)):
                    last_stream_settle = time.monotonic()
                    _run_tick(lambda settings_db: streaming_jit.settle_waiting_streams(settings_db, storage),
                              'stream_waiting_settle')

                _idle_checks()

                # Provider health probe (#806): own interval, independent of the
                # maintenance cadence above.
                if time.monotonic() - last_probe >= failover.probe_interval_seconds():
                    last_probe = time.monotonic()
                    _run_tick(failover.take_requested_probes, 'failover_probe_requests')
                    _run_tick(failover.probe_tick, 'failover_probe_tick')
                else:
                    requested = _run_tick(failover.take_requested_probes, 'failover_probe_requests')
                    if requested:
                        _run_tick(lambda tick_db: failover.probe_tick(tick_db, requested),
                                  'failover_probe_tick')

                _run_tick(run_requested_jobs, 'system_jobs_run_requests')

                for waiter in list(running):
                    if not waiter.is_alive():
                        running.discard(waiter)

                # Runs every pass, not only while held: the tick reaps expired
                # markers and fires the resume event, so the last hold to expire
                # still gets cleaned up (#696).
                _run_tick(rate_limit_hold_tick, 'rate_limit_hold_tick')
                # Holds defer only entries whose required account is held; the
                # unscoped legacy marker blocks every account, so under it only
                # work that needs no LLM account gets through.
                legacy_until, _ = get_active_hold(db)
                held_pairs = active_held_pairs(db)
                blocked_episodes: set = set()
                if legacy_until or held_pairs:
                    if _run_tick(probe_rate_limit, 'rate_limit_probe'):
                        # The probe cleared a hold; re-read it all on a fresh pass.
                        rate_limit_pause_logged = False
                        continue
                    legacy_until, _ = get_active_hold(db)
                    held_pairs = active_held_pairs(db)
                if legacy_until:
                    if not rate_limit_pause_logged:
                        refresh_logger.info(
                            "Queue paused: LLM provider rate limit; only work needing "
                            "no LLM account dispatches until reset")
                        rate_limit_pause_logged = True
                else:
                    rate_limit_pause_logged = False
                if legacy_until or held_pairs:
                    blocked_episodes = _blocked_queue_entries(
                        db, held_pairs, legacy_hold=bool(legacy_until))

                # Idle-wait while held instead of claiming and bouncing, which
                # would ramp the backoff to its 5-minute ceiling and stall resume (#992).
                # The schedule never holds the stream lane: a stream is an interactive play.
                lanes = (LANE_STREAM, LANE_MAIN, LANE_LIGHT)
                paused = is_processing_paused(db)
                if paused:
                    message = "New processing paused by operator; queue holds until resumed"
                elif is_schedule_closed(db):
                    message = "Outside the processing schedule; queue holds until the window opens"
                    lanes = (LANE_STREAM,)
                else:
                    message = None
                if message != held_message:
                    if message:
                        refresh_logger.info(message)
                    held_message = message
                if paused:
                    shutdown_event.wait(timeout=IDLE_WAIT_SECONDS)
                    continue

                # Refreshed every pass (cheap: the settings reader has its own
                # TTL) so an operator raising max_episodes takes effect without
                # a restart.
                pool = get_pool()
                pool.refresh()
                limit = pool.max_episodes
                claimed_any = False
                bounced = False
                nothing_to_claim = False
                stream_cap = 0
                # The registry, not `running`: it also sees runs a Play or
                # Reprocess started on this leader outside the dispatcher.
                # Each lane fills to its own bound, so a full lane never blocks the other.
                for lane in lanes:
                    lane_cap = lane_limit(lane, limit, db)
                    if lane == LANE_STREAM:
                        stream_cap = lane_cap
                    while registry.slot_count(lane) < lane_cap and not shutdown_event.is_set():
                        # A plain read first: the claim opens a write transaction even when it finds nothing.
                        if not db.has_claimable_queued_episode(blocked_episodes, lane):
                            nothing_to_claim = True
                            break
                        queued = db.claim_next_queued_episode(
                            exclude_episodes=blocked_episodes, lane=lane)
                        if not queued:
                            nothing_to_claim = True
                            break
                        claimed_any = True
                        result = _run_claimed_episode(queued, running, lane)
                        if result == 'started':
                            backoff = 30
                        elif result == 'bounced':
                            bounced = True
                            break
                        # 'skipped': row already closed, neither resets backoff nor bounces

                if bounced:
                    # A claim bounced (busy elsewhere, rate-limited); back off
                    # instead of reclaiming the same row at full speed.
                    shutdown_event.wait(timeout=backoff)
                    backoff = min(backoff * 2, 300)  # Max 5 minutes
                elif message and not claimed_any:
                    # Schedule closed and no stream to claim: check again on the idle tick.
                    _idle_wait(shutdown_event, IDLE_WAIT_SECONDS, stream_cap, blocked_episodes)
                elif not claimed_any:
                    # No queued episodes, wait before checking again. Under a hold
                    # an empty claim means the scan just scored every pending row,
                    # so wait longer than the idle tick before repeating it.
                    if nothing_to_claim and (legacy_until or held_pairs):
                        shutdown_event.wait(timeout=HELD_IDLE_WAIT_SECONDS)
                    elif any(waiter.is_alive() for waiter in running):
                        _wait_for_a_run_to_end(running, stream_cap, blocked_episodes)
                    else:
                        busy = pool.active or registry.slot_count() > 0
                        _idle_wait(shutdown_event, IDLE_WAIT_SECONDS if busy else 30,
                                   stream_cap, blocked_episodes)
                elif running:
                    # The other lane may have work; wait for a run to end, then claim again.
                    _wait_for_a_run_to_end(running, stream_cap, blocked_episodes)

            except Exception as e:
                refresh_logger.error(f"Queue processor error: {e}")
                db.clear_leaked_transaction(refresh_logger, 'queue processor error path')
                shutdown_event.wait(timeout=60)  # Wait before retrying on error
    finally:
        run_context.clear_background_thread()


def reset_stuck_processing_episodes():
    """Reset episodes stuck in 'processing' from a previous crash.

    Only resets those processing longer than 30 minutes, so a worker restart
    does not kill live jobs. Does not increment retry_count: infrastructure
    crashes (SIGKILL, OOM, worker timeout) are not processing failures. Only
    _handle_processing_failure increments it, and episodes become
    permanently_failed when it reaches MAX_EPISODE_RETRIES.
    """
    from processing_queue import ProcessingQueue

    conn = db.get_connection()
    cursor = conn.execute(
        """SELECT e.id, e.episode_id, e.retry_count, p.slug
           FROM episodes e
           JOIN podcasts p ON e.podcast_id = p.id
           WHERE e.status = 'processing'
             AND datetime(e.updated_at) < datetime('now', '-30 minutes')"""
    )
    stuck = cursor.fetchall()

    # Age alone cannot distinguish a slow pass from a crash; the lock can. A row
    # is only written at start and at ad_detection_status, so a long
    # transcription looks stale while the job is very much alive.
    running = ProcessingQueue().get_current()
    reset_count = 0
    failed_count = 0

    for row in stuck:
        if (row['slug'], row['episode_id']) in running:
            continue

        current_retry_count = row['retry_count'] or 0

        if current_retry_count >= MAX_EPISODE_RETRIES:
            # Already exceeded retries from real failures - mark as permanently failed
            refresh_logger.warning(
                f"Marking episode as permanently_failed (retry_count={current_retry_count}): "
                f"{row['slug']}/{row['episode_id']}"
            )
            conn.execute(
                """UPDATE episodes SET
                   status = 'permanently_failed',
                   error_message = 'Exceeded retry limit after repeated processing failures'
                   WHERE id = ?""",
                (row['id'],)
            )
            failed_count += 1
        else:
            # Reset to pending without incrementing retry_count (orphan != failure)
            refresh_logger.info(
                f"Resetting stuck episode (no retry penalty, retry_count={current_retry_count}): "
                f"{row['slug']}/{row['episode_id']}"
            )
            conn.execute(
                """UPDATE episodes SET
                   status = 'pending',
                   error_message = 'Reset after worker crash (no retry penalty)'
                   WHERE id = ?""",
                (row['id'],)
            )
            reset_count += 1

    conn.commit()

    if reset_count or failed_count:
        refresh_logger.info(
            f"Stuck episode cleanup: {reset_count} reset to pending, "
            f"{failed_count} marked permanently_failed"
        )
    reconcile_orphaned_stream_runs()


def reconcile_orphaned_stream_runs(fetching_grace_seconds: int = 60) -> tuple[int, int]:
    """Transition active stream rows with no live lease or stream queue row to paused or error."""
    paused_count = 0
    errored_count = 0
    for row in db.list_orphaned_active_stream_runs(fetching_grace_seconds=fetching_grace_seconds):
        has_preview = streaming_jit._preview_file_exists(storage, row['slug'], row['episode_id'])
        if db.recover_orphaned_stream_run(row['podcast_id'], row['episode_id'], has_preview=has_preview):
            if has_preview:
                paused_count += 1
            else:
                errored_count += 1
    if paused_count or errored_count:
        refresh_logger.info(
            f"Orphaned stream cleanup: {paused_count} paused, {errored_count} marked error"
        )
    return paused_count, errored_count
