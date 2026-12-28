"""SponsorBlock gate: schedule YouTube episodes before they enter the queue."""
import json
import logging
from dataclasses import replace
from datetime import datetime, timedelta

from config import (
    DEFER_SERVICE_SPONSORBLOCK, PROCESSING_MODE_PASSTHROUGH, PROCESSING_MODE_STANDARD,
    resolve_feed_processing_mode, resolve_processing_mode,
)
from database.podcasts import is_oneoffs_feed
from database.queue import compute_queue_priority
from offline_queue import record_probe_state
from utils.json_fields import load_json_list
from utils.markers import overlaps_any_span, parse_ad_markers
from utils.time import overlap_ratio, parse_iso_utc, utc_now
from youtube import settings as yt_settings, sponsorblock

logger = logging.getLogger(__name__)

BATCH = 50
MAX_BACKOFF = timedelta(hours=24)
# Terminal, but a cut episode keeps being re-checked until the watch ceiling.
TERMINAL = ('llm', 'exhausted', 'done')
# States that still wait on SponsorBlock marks.
OPEN_STATES = ('waiting', 'probing', 'watching')
IN_FLIGHT = ('pending', 'processing')
RETRY_SOON = sponsorblock.RETRY_SOON
# An existing marker covering this share of a new segment already decides that span.
RECHECK_COVER_RATIO = 0.5


def schedule_new_episode(db, slug, episode_id, resolved, published, podcast) -> bool:
    """First sighting of a video: due after the process delay, or at once for a pass-through feed."""
    delay = 0 if resolve_feed_processing_mode(podcast) == PROCESSING_MODE_PASSTHROUGH else resolved.process_delay_minutes
    due = max(utc_now(), published + timedelta(minutes=delay))
    return db.schedule_sponsorblock_wait(slug, episode_id, due.isoformat(), user_requested=is_oneoffs_feed(podcast))


def early_pass_allowed(resolved, podcast, row, manual=False) -> bool:
    """The early pattern pass: a standard-mode feed episode nobody asked for by hand, unpublished and still waiting."""
    return bool(resolved.early_pattern_pass and not manual and not is_oneoffs_feed(podcast)
                and resolve_processing_mode(podcast, row) == PROCESSING_MODE_STANDARD
                and not row.get('reprocess_requested_at')
                and (row.get('sb_state') or 'waiting') in OPEN_STATES and row.get('status') != 'processed')


def _queue_early(out):
    """Queue the early pattern pass; its check time must survive the queueing."""
    out.update(queue=True, early=True, keep_schedule=True)


def _anchor(row):
    return parse_iso_utc(row.get('published_at')) or parse_iso_utc(row.get('created_at'))


def _ceiling_passed(row, resolved, now) -> bool:
    anchor = _anchor(row) or now
    return now >= anchor + timedelta(days=resolved.watch_max_days)


def recheck_at(episode, resolved, now) -> str | None:
    """Next re-check of a cut episode, or None when disabled, undated or past the watch ceiling."""
    if not resolved.sb_recheck_enabled or _anchor(episode) is None or _ceiling_passed(episode, resolved, now):
        return None
    return (now + timedelta(hours=resolved.watch_interval_hours)).isoformat()


def _error_retry(state, resolved, now) -> datetime:
    """Retry a failed lookup at the state's normal interval, capped at 24 h."""
    if state in ('waiting', 'probing'):
        gap = timedelta(minutes=resolved.probe_interval_minutes)
    else:
        gap = timedelta(hours=resolved.watch_interval_hours)
    return now + min(gap, MAX_BACKOFF)


def transition(row, resolved, marks, now, passthrough=False) -> dict:
    """Pure SponsorBlock state machine: next state, schedule and queue intent for one row.

    marks: None when the request failed, else whether any usable marker remains after filtering.
    A cut episode (done) only gets its next re-check time here; the re-check itself is _recheck_row.
    passthrough: no marks are needed, so any open row is released as exhausted.
    early: the queued run is the early pattern pass; keep_schedule: its check time must survive the queueing.
    """
    state = row.get('sb_state') or 'waiting'
    attempts = int(row.get('sb_attempts') or 0)
    watch_next = (now + timedelta(hours=resolved.watch_interval_hours)).isoformat()
    out = {'sb_state': state, 'sb_attempts': attempts, 'sb_next_check_at': None,
           'sb_last_error': None, 'queue': False}
    published = sponsorblock.early_published(row)
    early = resolved.early_pattern_pass and row.get('status') == 'discovered'
    if state == 'done':
        out['sb_next_check_at'] = None if passthrough else recheck_at(row, resolved, now)
        return out
    if state in TERMINAL:
        # A due terminal row that is already published is a follow-up run that failed: retry it.
        if published and row.get('sb_next_check_at') and not passthrough:
            out.update(queue=True, keep_schedule=True)
        return out
    if passthrough:
        out.update(sb_state='exhausted', queue=True, sb_note=sponsorblock.PASSTHROUGH_NOTE)
        return out
    if marks is None:
        out['sb_next_check_at'] = _error_retry(state, resolved, now).isoformat()
        out['sb_last_error'] = 'SponsorBlock request failed'
        return out
    if published:
        out['keep_schedule'] = True
    if state in ('waiting', 'probing'):
        if marks:
            out.update(sb_state='probing', queue=True)
            return out
        attempts += 1
        out['sb_attempts'] = attempts
        if attempts < resolved.probe_attempts:
            out.update(sb_state='probing',
                       sb_next_check_at=(now + timedelta(minutes=resolved.probe_interval_minutes)).isoformat())
            if early:
                _queue_early(out)
        elif resolved.llm_fallback:
            out.update(sb_state='llm', queue=True)
        else:
            out.update(sb_state='watching', sb_next_check_at=watch_next)
            if early:
                _queue_early(out)
        return out
    if state == 'watching':
        if marks:
            out['queue'] = True
        elif _ceiling_passed(row, resolved, now):
            out['sb_state'] = 'exhausted'
            # Nothing would run at the ceiling, so the early version stays as the final one.
            out['queue'] = not (published and not resolved.llm_at_ceiling)
        else:
            out['sb_next_check_at'] = watch_next
            if early:
                _queue_early(out)
    return out


def queue_for_processing(db, row, podcast):
    """Queue an episode on the normal auto-process path; False when the row guard refused it."""
    # Lazy: main_app instantiates Storage on import.
    from main_app import status_service
    slug, episode_id = row['slug'], row['episode_id']
    title = row.get('title') or 'Unknown'
    podcast_name = podcast.get('title') or slug
    priority = compute_queue_priority(podcast.get('queue_priority'), row.get('published_at'), manual=False)
    queued = db.upsert_episode_for_processing(
        slug, episode_id, row['original_url'], row.get('title'), row.get('published_at'),
        row.get('description'), priority=priority, expected_episode_pk=row['id'])
    if queued is None:
        return False
    status_service.queue_episode(slug, episode_id, title, podcast_name)
    return True


def _safety_check_at(state, resolved, now) -> str:
    """A non-NULL next check written before queueing, so a crash between steps cannot orphan the row."""
    if state in ('waiting', 'probing'):
        return (now + timedelta(minutes=resolved.probe_interval_minutes)).isoformat()
    return (now + timedelta(hours=resolved.watch_interval_hours)).isoformat()


def _recheck_candidates(db, row, marks, new_uuids) -> list[dict]:
    """New usable SponsorBlock markers to cut: same filtering as a first fetch, minus rejected or already covered spans."""
    found, _ = sponsorblock.to_markers(marks, row.get('original_duration'))
    found = [m for m in found if m.get('sb_uuid') in new_uuids]
    if not found:
        return []
    rejected = db.get_false_positive_corrections(row['podcast_id'], row['episode_id'])
    existing = parse_ad_markers(db.get_episode_ad_markers_json(row['id'])) or []
    out = []
    for m in found:
        if overlaps_any_span(rejected, m['start'], m['end']):
            continue
        if any(overlap_ratio(m['start'], m['end'], e['start'], e['end']) >= RECHECK_COVER_RATIO for e in existing):
            continue
        out.append(dict(m, sponsor=sponsorblock.SPONSORBLOCK_CATEGORY_LABELS.get(m['category']),
                        label_sponsor=True))
    return out


def _recheck_outcome(db, row, marks, next_at):
    """The row fields to settle after a re-check, plus the markers to cut and the new and fetched UUID sets."""
    # Lazy: main_app builds Storage on import.
    from main_app.pipeline import sponsorblock as sb_stage
    slug, episode_id = row['slug'], row['episode_id']
    fetched = {seg['UUID'] for seg in marks if seg.get('UUID')}
    stored = row.get('sb_seen_uuids')
    seen = set(load_json_list(stored))
    new = fetched - seen
    fields = {'sb_next_check_at': next_at, 'sb_last_error': None}
    markers = []
    if new:
        fields['sb_seen_uuids'] = json.dumps(sorted(seen | fetched))
        if stored is not None and row.get('original_duration'):
            markers = _recheck_candidates(db, row, marks, new)
    if markers and not sb_stage.recut_ready(slug, episode_id):
        logger.info(f"[{slug}:{episode_id}] SponsorBlock re-check: {len(new)} new segment(s), no retained "
                    f"original to recut; recorded as seen")
        markers = []
    if markers:
        fields['sb_recut_markers'] = json.dumps(markers)
    return fields, markers, new, fetched


def _recheck_row(db, row, podcast, resolved, now) -> bool:
    """Look a cut episode up again; True when the SponsorBlock request failed.

    The seen set and the next check are written in one conditional update before anything is
    queued, so a segment is acted on once per episode and two workers cannot both recut it.
    """
    slug, episode_id, pk = row['slug'], row['episode_id'], row['id']
    expected = row.get('sb_next_check_at')
    next_at = recheck_at(row, resolved, now)
    if (next_at is None or row.get('status') != 'processed'
            or db.auto_process_block(slug, podcast) is not None):
        db.settle_sponsorblock_recheck(pk, expected, sb_next_check_at=next_at)
        return False
    marks = sponsorblock.fetch_segments(row['youtube_video_id']) if row.get('youtube_video_id') else []
    if marks is None:
        gap = min(timedelta(hours=resolved.watch_interval_hours), MAX_BACKOFF)
        db.settle_sponsorblock_recheck(pk, expected, sb_next_check_at=(now + gap).isoformat(),
                                       sb_last_error='SponsorBlock request failed')
        return True
    fields, markers, new, fetched = _recheck_outcome(db, row, marks, next_at)
    if not db.settle_sponsorblock_recheck(pk, expected, **fields):
        return False
    if markers:
        try:
            queued = queue_for_processing(db, row, podcast)
        except Exception:
            db.release_recheck_markers(slug, episode_id, failed_queue_pk=pk)
            raise
        if not queued:
            db.release_recheck_markers(slug, episode_id, failed_queue_pk=pk)
            return False
        logger.info(f"[{slug}:{episode_id}] SponsorBlock re-check: {len(new)} new of {len(fetched)} "
                    f"segment(s), recut queued with {len(markers)} marker(s)")
    return False


def _process_row(db, row, podcast, now, base, passthrough) -> bool:
    """Run one due row through the state machine; True when the SponsorBlock request failed."""
    slug, episode_id = row['slug'], row['episode_id']
    rechecking = row.get('sb_state') == 'done' and not passthrough
    if row.get('status') in IN_FLIGHT or (rechecking and (row.get('reprocess_mode') or row.get('pending_recut_at'))):
        db.update_episode_sponsorblock_by_pk(row['id'], sb_next_check_at=(now + RETRY_SOON).isoformat())
        return False
    resolved = yt_settings.resolve_feed(db, podcast, base=base)
    if rechecking:
        return _recheck_row(db, row, podcast, resolved, now)
    if resolved.early_pattern_pass and not early_pass_allowed(resolved, podcast, row):
        resolved = replace(resolved, early_pattern_pass=False)
    marks, marks_present = [], False
    if not passthrough:
        marks = sponsorblock.fetch_segments(row['youtube_video_id']) if row.get('youtube_video_id') else []
        marks_present = None if marks is None else bool(sponsorblock.to_markers(marks, row.get('original_duration'))[0])
    out = transition(row, resolved, marks_present, now, passthrough)
    fields = {k: out[k] for k in ('sb_state', 'sb_attempts', 'sb_next_check_at', 'sb_last_error')}
    if 'sb_note' in out:
        fields['sb_note'] = out['sb_note']
    if out['queue']:
        fields['sb_next_check_at'] = fields['sb_next_check_at'] or _safety_check_at(out['sb_state'], resolved, now)
    db.update_episode_sponsorblock_by_pk(row['id'], **fields)
    if out['queue']:
        try:
            queue_for_processing(db, row, podcast)
        except Exception:
            restore = {'sb_state': row.get('sb_state'), 'sb_attempts': int(row.get('sb_attempts') or 0)}
            if 'sb_note' in out:
                restore['sb_note'] = row.get('sb_note')
            db.update_episode_sponsorblock_by_pk(row['id'], **restore)
            raise
        if not out.get('keep_schedule'):
            db.update_episode_sponsorblock_by_pk(row['id'], sb_next_check_at=None)
        logger.info(f"[{slug}:{episode_id}] SponsorBlock gate: {row.get('sb_state')} -> "
                    f"{out['sb_state']}, queued{' for the early pattern pass' if out.get('early') else ''}")
    return marks is None


def sponsorblock_tick(db):
    """Probe SponsorBlock for due YouTube episodes and queue the ones that are ready."""
    if not yt_settings.enabled(db):
        return
    now = utc_now()
    was_reachable = sponsorblock.availability(db)[0]
    due = db.get_due_sponsorblock_episodes(now.isoformat(), BATCH)
    reachable = True
    # A good verdict stands until a fetch fails; probe only to find out or to detect recovery.
    if was_reachable is not True:
        reachable = sponsorblock.record_availability(db)
        if reachable and was_reachable is False:
            logger.info("SponsorBlock is reachable again; resuming held episodes")
        elif not reachable and was_reachable is not False:
            logger.warning("SponsorBlock is unreachable; holding YouTube episodes that wait on it")
    base = yt_settings.load_global(db)
    podcasts = {}
    request_failed = False
    deferred = 0
    for row in due:
        slug = row['slug']
        try:
            if slug not in podcasts:
                podcasts[slug] = db.get_podcast_by_slug(slug)
            podcast = podcasts[slug]
            if not podcast:
                continue
            # Pass-through rows need no SponsorBlock, so they are released even while it is down.
            passthrough = resolve_processing_mode(podcast, row) == PROCESSING_MODE_PASSTHROUGH
            if passthrough:
                _process_row(db, row, podcast, now, base, passthrough)
            elif not reachable:
                continue
            elif request_failed:
                db.update_episode_sponsorblock_by_pk(
                    row['id'], sb_next_check_at=(now + RETRY_SOON).isoformat(),
                    sb_last_error='SponsorBlock request failed')
                deferred += 1
            else:
                request_failed = _process_row(db, row, podcast, now, base, passthrough)
        except Exception as exc:
            logger.exception(f"[{slug}:{row.get('episode_id')}] SponsorBlock tick failed")
            try:
                db.update_episode_sponsorblock_by_pk(
                    row['id'], sb_next_check_at=(now + RETRY_SOON).isoformat(),
                    sb_last_error=type(exc).__name__)
            except Exception:
                logger.exception(f"[{slug}:{row.get('episode_id')}] SponsorBlock retry reschedule failed")
    if request_failed:
        if was_reachable is True:
            record_probe_state(db, DEFER_SERVICE_SPONSORBLOCK, False)
        logger.warning(f"SponsorBlock request failed; deferred {deferred} remaining episode(s) by "
                       f"{int(RETRY_SOON.total_seconds() // 60)} min")
