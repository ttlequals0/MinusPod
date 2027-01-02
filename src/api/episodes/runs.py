"""Reprocess, cancel, passthrough, recut and processing queue routes."""

import copy
import logging
import threading
import time
from flask import request
from api import (
    api, limiter, log_request, json_response, error_response,
    get_database, get_storage, get_status_service,
)
from config import (
    LANE_MAIN, LANE_STREAM, episode_matches_feed_filters, is_direct_feed, is_keep_like, is_pending_review, normalize_segment_category, resolve_processing_mode, DEFAULT_SEGMENT_ACTION,
    PROCESSING_MODE_DIRECT, PROCESSING_MODE_PASSTHROUGH, PROCESSING_MODE_SKIP_DETECTION, PROCESSING_MODE_CUE_ONLY,
)
from database.episodes import EPISODE_FRESH_START
from database.podcasts import bulk_delete_removes_episodes, is_local_feed, is_youtube_feed
from ad_validator import user_trimmed_keep_ranges
from audio_processor import AudioProcessor
from cancel import request_cancellation, wait_for_cancellation
from database.queue import (
    compute_queue_priority, PENDING_QUEUE_LIMIT,
    QUEUE_PRIORITY_MAX, QUEUE_PRIORITY_MIN,
)
from llm_client import start_episode_token_tracking, get_episode_token_totals, llm_disabled
import run_context
import streaming_jit
from processing_schedule import schedule_state
from reprocess_modes import (
    REPROCESS_MODE_NEEDS_TRANSCRIPT, batch_clear_episodes_for_mode, clear_episode_for_mode, reset_episode_for_reprocess,
    user_request_columns,
)
from utils.constants import EpisodeStatus, REPROCESS_SOURCE_RERENDER
from utils.markers import fresh_confirms, overlaps_any_span
from utils.text import parse_transcript_segments
from utils.time import epoch_to_iso, utc_now_iso
from api.episode_delete import finish_hard_delete
from api.episodes import common

logger = logging.getLogger('podcast.api')


_STREAM_REFUSALS = {
    'paused': 'Processing is paused, so no stream can start now.',
    'no_slot': 'No stream slot is free. Try again when a stream finishes.',
}


def _check_streaming_preconditions(db, slug, episode_id, episode):
    """409 unless streaming is on for this unpublished episode, none is in flight, processing runs and a stream slot is free."""
    if (episode or {}).get('processed_file'):
        return error_response(
            'Streaming is only available for unpublished episodes; this episode already has processed audio.', 409)
    if not streaming_jit.stream_eligible(db, db.get_podcast_row(slug), episode, relay=False):
        return error_response(
            'Streaming is not available for this episode: it is off, has no stream slots, '
            'or the feed or mode does not support streaming.', 409)
    if streaming_jit.stream_in_flight(db, slug, episode_id):
        return error_response('A stream is already running for this episode. Wait for it to finish.', 409)
    block = streaming_jit.stream_admission_block(db)
    return error_response(_STREAM_REFUSALS[block], 409) if block else None


def _check_recut_preconditions(db, slug, episode_id, episode):
    """Check the retained original, saved segments (only if a transcript exists) and detections.

    Returns an actionable error_response, or None when the recut can run."""
    if not get_storage().get_original_path(slug, episode_id).exists():
        return error_response(
            'Original audio was not retained for this episode, so it cannot '
            'be re-cut. Use "reprocess" or "full" to rebuild it from source.', 409)
    if episode.get('has_transcript') and not db.get_original_segments(slug, episode_id):
        return error_response(
            'No saved transcript segments for this episode; recut needs them '
            'to re-time the transcript. Use "reprocess" or "full" first.', 409)
    if not episode.get('ad_markers_json'):
        return error_response(
            'No ad detections to cut. Detect ads first with "reprocess" or "full".', 409)
    return None


def _marker_wants_cut(marker, action, false_positives, confirmed) -> bool:
    """Whether the recorded decisions ask for this marker to leave the audio.

    Conservative: anything not plainly kept/marked, rejected or awaiting review counts as
    wanted, so an unclear marker costs a recut, not a silently dropped decision.
    """
    if is_keep_like(action):
        return False
    if overlaps_any_span(false_positives, marker['start'], marker['end']):
        return False
    # An approved hold stays held until a recut applies it, so the marker
    # alone does not say it is wanted.
    if marker.get('approved') or overlaps_any_span(confirmed, marker['start'], marker['end']):
        return True
    if is_pending_review(marker):
        return False
    return (marker.get('validation') or {}).get('decision') != 'REJECT'


def _same_cut(a, b, tol=0.05) -> bool:
    if abs(a['start'] - b['start']) > tol or abs(a['end'] - b['end']) > tol:
        return False
    # Legacy rows carry no replacement_duration; compare it only when stored.
    if 'replacement_duration' in a and 'replacement_duration' in b:
        return abs(a['replacement_duration'] - b['replacement_duration']) <= tol
    return True


def chapters_only_decisions(markers, applied_cuts, original_duration,
                            actions=None, false_positives=(), confirmed=(),
                            keep_override=None, replacement_sound_enabled=True):
    """True when cutting the current markers reproduces the applied cuts.

    Then the decisions changed only which ad chapters the audio carries, so an apply can
    rebuild those instead of re-rendering. `actions` is the feed's resolved category action
    map; `keep_override(marker, action)` returns the action an override row gives a marker
    whose category resolves to the keep-like `action`. Unknown inputs (no persisted cut list
    or duration) answer False: recut is safe.
    """
    if applied_cuts is None or not original_duration:
        return False
    if not replacement_sound_enabled and any('replacement_duration' not in cut for cut in applied_cuts):
        return False
    # A marker without bounds cannot be compared; dropping it shortens the
    # wanted list, which answers False rather than guessing.
    resolved = [
        (m, actions.get(normalize_segment_category(m.get('category')),
                        DEFAULT_SEGMENT_ACTION)
            if actions is not None else m.get('action_applied'))
        for m in markers
        if m.get('start') is not None and m.get('end') is not None
    ]
    resolved = [(m, keep_override(m, action)
                 if is_keep_like(action) and keep_override else action)
                for m, action in resolved]
    protected = [*(m for m, action in resolved if is_keep_like(action)),
                 *user_trimmed_keep_ranges(list(confirmed))]
    wanted = AudioProcessor(replacement_sound_enabled=replacement_sound_enabled).compute_applied_cuts(
        [dict(m, beep=(action == 'beep')) for m, action in resolved
         if _marker_wants_cut(m, action, false_positives, confirmed)],
        original_duration, cut_barriers=protected, hard_barriers=protected,
    )
    return (len(wanted) == len(applied_cuts)
            and all(_same_cut(w, a)
                    for w, a in zip(wanted, applied_cuts, strict=True)))


def _apply_needs_chapters_only(db, slug, episode_id, episode, markers) -> bool:
    """chapters_only_decisions for one pending-recut episode."""
    # Module-level import would be a cycle: main_app imports this package.
    from main_app.pipeline.keep_rules import _resolve_keep_override, _load_stored_dai_differential, _make_differential_evidence
    from main_app.pipeline.recut import _apply_boundary_adjustments
    evidence = _make_differential_evidence(_load_stored_dai_differential(slug, episode_id))
    actions = db.resolve_segment_actions(slug)
    false_positives = db.get_false_positive_corrections(episode['podcast_id'], episode_id)
    # An adjust leaves a cut marker's stored bounds alone until a recut replays it, so
    # replay it on copies here too. A replay that raises answers False: a real recut.
    try:
        markers = copy.deepcopy(markers)
        _apply_boundary_adjustments(slug, episode_id, markers, episode=episode,
                                    false_positive_spans=false_positives, quiet=True)
    except Exception:
        logger.warning(f"[{slug}:{episode_id}] Boundary-adjustment replay failed; "
                       f"treating the episode as needing a recut", exc_info=True)
        return False
    return chapters_only_decisions(
        markers, db.get_applied_cuts(slug, episode_id),
        episode.get('original_duration'),
        actions=actions,
        false_positives=false_positives,
        confirmed=fresh_confirms(
            db.get_confirmed_corrections(episode['podcast_id'], episode_id),
            episode.get('original_duration')),
        replacement_sound_enabled=db.resolve_audio_output(slug)['replacement_sound_enabled'],
        keep_override=lambda m, action: _resolve_keep_override(dict(m), action, actions, evidence))


# Reprocess-mode rules shared by the three reprocess endpoints (reprocess_all_episodes =
# 'batch', bulk_episode_action = 'bulk', reprocess_episode_with_mode = 'single'). Fields:
#   contexts:       endpoints that may request the mode (recut is single-episode-only).
#   preconditions:  extra per-episode input checks, single-episode-only (error_response or None).
# What each mode wipes and which need a saved transcript live in reprocess_modes.
REPROCESS_MODE_SPECS = {
    'reprocess': {
        'contexts': ('batch', 'bulk', 'single'),
        'preconditions': None,
    },
    'full': {
        'contexts': ('batch', 'bulk', 'single'),
        'preconditions': None,
    },
    'llm': {
        'contexts': ('batch', 'bulk', 'single'),
        'preconditions': None,
    },
    'recut': {
        'contexts': ('single',),
        'preconditions': _check_recut_preconditions,
    },
    # Streaming JIT: chunked pipeline serving a cut preview live; the normal run that follows publishes.
    'streaming': {
        'contexts': ('single',),
        'preconditions': _check_streaming_preconditions,
    },
}

# Waiting-list pagination for GET /episodes/processing (#696).
_QUEUE_PAGE_DEFAULT_LIMIT = PENDING_QUEUE_LIMIT
_QUEUE_PAGE_MAX_LIMIT = 1000


def direct_feed_refusal(podcast):
    """409 for a feed in direct mode, whose audio is never downloaded or processed; None otherwise."""
    if is_direct_feed(podcast):
        return error_response('Processing mode is direct; this feed\'s audio is not downloaded or processed', 409)
    return None


def _mode_allowed(mode, context):
    spec = REPROCESS_MODE_SPECS.get(mode)
    return spec is not None and context in spec['contexts']


@api.route('/feeds/<slug>/episodes/<episode_id>/reprocess', methods=['POST'])
@limiter.limit("5 per minute")
@log_request
def reprocess_episode(slug, episode_id):
    """Legacy URL for the mode-aware reprocess handler."""
    return _reprocess_episode_with_mode(slug, episode_id, legacy=True)


@api.route('/feeds/<slug>/reprocess-all', methods=['POST'])
@limiter.limit("2 per minute")
@log_request
def reprocess_all_episodes(slug):
    """Queue all processed episodes for reprocessing, e.g. after detection logic improves.

    Modes: reprocess (default; pattern DB + Claude), full (skip the pattern DB, fresh Claude
    analysis), llm (re-detect and re-cut from each saved transcript without re-transcribing,
    #349; episodes without a transcript are skipped).
    """
    db = get_database()

    # Get mode from request body
    data = request.get_json() or {}
    mode = data.get('mode', 'reprocess')

    if not _mode_allowed(mode, 'batch'):
        return error_response('Invalid mode. Use "reprocess", "full", or "llm"', 400)

    podcast = db.get_podcast_row(slug)
    if not podcast:
        return error_response('Feed not found', 404)
    if (refusal := direct_feed_refusal(podcast)) is not None:
        return refusal

    # Get all episodes that have been processed
    episodes, _ = db.get_episodes(slug, status=EpisodeStatus.PROCESSED.value)

    if not episodes:
        return json_response({
            'message': 'No processed episodes to reprocess',
            'queued': 0,
            'skipped': 0,
            'mode': mode
        })

    queued = []
    skipped = []
    with_transcript = (db.get_episode_ids_with_transcript(slug)
                       if REPROCESS_MODE_NEEDS_TRANSCRIPT[mode] else set())

    for episode in episodes:
        episode_id = episode['episode_id']

        # Skip if already processing
        if episode.get('status') == EpisodeStatus.PROCESSING:
            skipped.append({'episodeId': episode_id, 'reason': 'Already processing'})
            continue

        # LLM-only reprocess needs a saved transcript; skip episodes without one.
        if REPROCESS_MODE_NEEDS_TRANSCRIPT[mode] and episode_id not in with_transcript:
            skipped.append({'episodeId': episode_id,
                            'reason': 'No transcript for LLM-only reprocess'})
            continue

        try:
            # Keep existing audio until the new version is durable (orchestration-5).
            clear_episode_for_mode(db, slug, episode_id, mode)

            # Reset status to pending with reprocess mode for priority queue
            db.upsert_episode(
                slug, episode_id,
                status=EpisodeStatus.PENDING.value,
                reprocess_mode=mode,
                reprocess_requested_at=utc_now_iso(),
                **user_request_columns(mode),
                **EPISODE_FRESH_START,
            )

            queued.append({'episodeId': episode_id, 'title': episode.get('title', '')})
            logger.info(f"Queued for reprocessing: {slug}:{episode_id}")

        except Exception as e:
            logger.error(f"Failed to queue {slug}:{episode_id} for reprocessing: {e}")
            skipped.append({'episodeId': episode_id, 'reason': 'queue failed'})

    logger.info(f"Batch reprocess {slug} (mode={mode}): {len(queued)} queued, {len(skipped)} skipped")

    return json_response({
        'message': f'Queued {len(queued)} episodes for {mode} reprocessing',
        'queued': len(queued),
        'skipped': len(skipped),
        'mode': mode,
        'episodes': {
            'queued': queued,
            'skipped': skipped
        }
    })


def enqueue_pending_episodes(db, podcast, episodes):
    """Put episodes already marked pending into the work queue, each at the bulk priority."""
    slug = podcast['slug']
    for ep in episodes:
        try:
            # No manual boost in bulk: a boosted backlog starved JIT plays and single reprocesses.
            priority = compute_queue_priority(
                podcast.get('queue_priority'), ep.get('published_at'), bulk=True)
            if is_youtube_feed(podcast):
                db.disarm_sponsorblock_watch(slug, ep['episode_id'])
            db.upsert_episode_for_processing(
                slug, ep['episode_id'],
                ep.get('original_url', ''),
                ep.get('title'),
                ep.get('published_at'),
                ep.get('description'),
                priority=priority,
            )
        except Exception as e:
            logger.warning(f"[{slug}:{ep['episode_id']}] Could not enqueue for processing: {e}")


# Terminal statuses a user can act on in bulk (reprocess/delete).
# 'deferred' episodes (#482) are included so a stuck offline queue
# can be force-retried or cleaned up by hand.
REPROCESSABLE_STATUSES = ('processed', 'streamed', 'failed', 'permanently_failed', 'deferred')

@api.route('/feeds/<slug>/episodes/bulk', methods=['POST'])
@limiter.limit("5 per minute")
@log_request
def bulk_episode_action(slug):
    """Bulk actions on episodes: process, reprocess, reprocess_full, reprocess_llm, delete.

    reprocess_llm re-detects and re-cuts from each saved transcript without re-transcribing
    (#349); episodes without a transcript are skipped.
    """
    db = get_database()
    storage = get_storage()

    podcast = db.get_podcast_row(slug)
    if not podcast:
        return error_response('Feed not found', 404)

    data = request.get_json()
    if not data:
        return error_response('Request body required', 400)

    episode_ids = data.get('episodeIds', [])
    action = data.get('action', '')

    if not episode_ids:
        return error_response('episodeIds is required and must be non-empty', 400)
    if len(episode_ids) > 500:
        return error_response('Maximum 500 episodes per bulk action', 400)
    if action not in ('process', 'reprocess', 'reprocess_full', 'reprocess_llm', 'delete'):
        return error_response('Invalid action. Use: process, reprocess, reprocess_full, reprocess_llm, delete', 400)
    if action != 'delete' and (refusal := direct_feed_refusal(podcast)) is not None:
        return refusal

    queued = 0
    skipped = 0
    freed_mb = 0.0
    errors = []
    skipped_episodes = []
    eligible_ids = []
    enqueue_ids = []

    # Batch-fetch all episodes upfront to avoid N+1 queries
    all_episodes = db.get_episodes_by_ids(slug, episode_ids)
    episodes_by_id = {ep['episode_id']: ep for ep in all_episodes}

    if action == 'process':
        # Discovered rows follow the existing bulk path. Pending rows can only
        # be restored when no queue entry or active run already owns them.
        eligible_ids = []
        stranded_pending = []
        for episode_id in episode_ids:
            episode = episodes_by_id.get(episode_id)
            if not episode:
                skipped += 1
                continue
            if episode_matches_feed_filters(episode, podcast):
                skipped += 1
                skipped_episodes.append({
                    'episodeId': episode_id,
                    'reason': 'Episode matches feed filters',
                })
                continue
            if episode.get('status') == EpisodeStatus.DISCOVERED.value:
                eligible_ids.append(episode_id)
            elif episode.get('status') == EpisodeStatus.PENDING.value:
                stranded_pending.append({
                    'episode_id': episode_id,
                    'priority': compute_queue_priority(
                        podcast.get('queue_priority'), episode.get('published_at'), bulk=True),
                })
            else:
                skipped += 1
        if eligible_ids:
            # reprocess_requested_at marks the row as user-initiated so the
            # background drainer's auto-process-disabled gate bypasses it.
            queued = db.batch_set_episodes_pending(slug, eligible_ids,
                                                    reprocess_requested_at=utc_now_iso())
            skipped += len(eligible_ids) - queued
            if queued:
                enqueue_ids = eligible_ids
        pending_result = db.requeue_stranded_pending_episodes(
            slug, stranded_pending, utc_now_iso())
        queued += len(pending_result['queued'])
        skipped += len(pending_result['skipped'])
        skipped_episodes.extend(pending_result['skipped'])

    elif action in ('reprocess', 'reprocess_full', 'reprocess_llm'):
        # File cleanup must be per-episode, but DB updates are batched
        mode = {'reprocess_full': 'full', 'reprocess_llm': 'llm'}.get(action, 'reprocess')
        eligible_ids = []
        with_transcript = None
        for episode_id in episode_ids:
            try:
                episode = episodes_by_id.get(episode_id)
                if not episode or episode.get('status') not in REPROCESSABLE_STATUSES:
                    skipped += 1
                    continue
                # LLM-only reprocess needs a saved transcript; skip episodes without one.
                if REPROCESS_MODE_NEEDS_TRANSCRIPT[mode]:
                    if with_transcript is None:
                        with_transcript = db.get_episode_ids_with_transcript(slug)
                    if episode_id not in with_transcript:
                        skipped += 1
                        continue
                # Keep existing audio until the new version is durable (orchestration-5).
                eligible_ids.append(episode_id)
            except Exception as e:
                logger.error(f"Bulk action error for {slug}:{episode_id}: {e}")
                errors.append(f"{episode_id}: bulk action failed")
        if eligible_ids:
            batch_clear_episodes_for_mode(db, slug, eligible_ids, mode)
            now_str = utc_now_iso()
            queued = db.batch_set_episodes_pending(slug, eligible_ids,
                                                    reprocess_mode=mode,
                                                    reprocess_requested_at=now_str,
                                                    extra_columns=user_request_columns(mode))
            if queued:
                enqueue_ids = eligible_ids

    elif action == 'delete' and bulk_delete_removes_episodes(podcast):
        eligible_ids = [episode_id for episode_id in episode_ids if episode_id in episodes_by_id]
        skipped += len(episode_ids) - len(eligible_ids)
        if eligible_ids:
            busy = set()
            try:
                active = db.mark_episodes_for_deletion(slug, eligible_ids, removes_row=True)
                busy = set(active['processing']) | set(active['uploading'])
                cancel_failed = [episode_id for episode_id in active['processing']
                                 if not request_cancellation(slug, episode_id)]
                if cancel_failed:
                    db.clear_episode_deletion_requests(slug, cancel_failed)
                for episode_id in eligible_ids:
                    if episode_id in busy:
                        skipped += 1
                        skipped_episodes.append({
                            'episodeId': episode_id,
                            'reason': 'Deleting when processing stops',
                        })
                ready_ids = [episode_id for episode_id in eligible_ids if episode_id not in busy]
                if ready_ids:
                    queued = finish_hard_delete(db, storage, podcast, slug, ready_ids)
            except Exception as e:
                logger.error(f"Bulk delete error for {slug}: {e}")
                errors.append('bulk delete failed')
                stuck = [episode_id for episode_id in eligible_ids if episode_id not in busy]
                try:
                    db.clear_episode_deletion_requests(slug, stuck)
                except Exception:
                    logger.exception(f"Could not clear deletion marks for {slug}")

    elif action == 'delete':
        # Collect eligible IDs, let delete_episodes handle batching
        eligible_ids = []
        for episode_id in episode_ids:
            episode = episodes_by_id.get(episode_id)
            if not episode or episode.get('status') not in REPROCESSABLE_STATUSES:
                skipped += 1
                continue
            eligible_ids.append(episode_id)
        if eligible_ids:
            try:
                active = db.mark_episodes_for_deletion(slug, eligible_ids)
                try:
                    busy = set(active['processing']) | set(active['uploading'])
                    ready_ids = [episode_id for episode_id in eligible_ids
                                 if episode_id not in busy]
                    skipped += len(busy)
                    # Local feeds retain their only original and delete processed output only.
                    local_feed = is_local_feed(podcast)
                    reset, freed = db.delete_episodes(
                        slug, ready_ids, storage, keep_original=local_feed)
                    queued += reset
                    freed_mb += freed
                    if local_feed and reset:
                        from local_feed_builder import rebuild_local_feed
                        rebuild_local_feed(slug)
                    if reset:
                        from recents_feed import rebuild_recents_feed
                        rebuild_recents_feed()
                finally:
                    db.clear_episode_deletion_requests(slug, eligible_ids, soft_only=True)
            except Exception as e:
                logger.error(f"Bulk delete error for {slug}: {e}")
                errors.append('bulk delete failed')

    # Enqueue into auto_process_queue so the background processor picks episodes up
    # sequentially (episodes marked pending in the DB are otherwise never processed).
    if action in ('process', 'reprocess', 'reprocess_full', 'reprocess_llm') and enqueue_ids:
        enqueue_pending_episodes(db, podcast, [episodes_by_id[i] for i in enqueue_ids if i in episodes_by_id])

    logger.info(f"Bulk {action} on {slug}: {queued} queued, {skipped} skipped, {freed_mb:.1f} MB freed")

    response = {
        'queued': queued,
        'skipped': skipped,
        'freedMb': round(freed_mb, 2),
        'errors': errors,
        'skippedEpisodes': skipped_episodes,
    }
    # Bulk enqueues never start processing synchronously (unlike the single
    # reprocess endpoint), so the authoritative state is 'queued' whenever
    # anything was queued, else 'idle'. Not applicable to 'delete'.
    if action in ('process', 'reprocess', 'reprocess_full', 'reprocess_llm'):
        response['jobState'] = common._job_state(EpisodeStatus.PENDING.value,
                                                 'queued' if queued else None)

    return json_response(response)


@api.route('/feeds/<slug>/episodes/passthrough', methods=['POST'])
@limiter.limit("5 per minute")
@log_request
def set_episodes_passthrough(slug):
    """Set or clear the per-episode pass-through override (#746) for one or more episodes.

    A flagged episode runs pass-through (download + relay, no transcription/detection/LLM)
    even when its feed is not in a passthrough mode. Enabling enqueues a normal reprocess for
    each episode so this run takes the pass-through branch; disabling only clears the flag
    for future processing. An episode a run already owns is rejected when enabling (that run
    already resolved its mode) and accepted when disabling.
    """
    db = get_database()

    podcast = db.get_podcast_row(slug)
    if not podcast:
        return error_response('Feed not found', 404)

    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return error_response('Request body must be a JSON object', 400)

    episode_ids = data.get('episodeIds')
    enabled = data.get('enabled')
    if enabled is True and (refusal := direct_feed_refusal(podcast)) is not None:
        return refusal

    if not isinstance(episode_ids, list) or not episode_ids:
        return error_response('episodeIds is required and must be a non-empty array', 400)
    if not all(isinstance(episode_id, str) and episode_id for episode_id in episode_ids):
        return error_response('episodeIds must contain only non-empty strings', 400)
    if len(episode_ids) > 500:
        return error_response('Maximum 500 episodes per bulk action', 400)
    if not isinstance(enabled, bool):
        return error_response('enabled is required and must be a boolean', 400)

    # Dedup in request order so a repeated id yields one result entry.
    requested = list(dict.fromkeys(episode_ids))
    episodes_by_id = {ep['episode_id']: ep for ep in db.get_episodes_by_ids(slug, requested)}
    job_states = db.get_episode_job_states(requested)

    accepted = []
    rejected = []
    for episode_id in requested:
        episode = episodes_by_id.get(episode_id)
        if not episode:
            rejected.append({'episodeId': episode_id, 'reason': 'not_found'})
            continue
        owned = common._job_state(episode['status'], job_states.get((slug, episode_id)))
        if enabled and owned == 'processing':
            rejected.append({'episodeId': episode_id, 'reason': 'processing'})
            continue
        accepted.append(episode_id)

    updated = 0
    queued_ids = []
    if accepted:
        # Flag and reprocess obligation land together; a pending episode whose
        # queue insert below fails is still picked up as stranded pending work.
        updated = db.set_episodes_passthrough(
            slug, accepted, enabled,
            reprocess_ids=accepted if enabled else None,
            reprocess_requested_at=utc_now_iso() if enabled else None)
    if enabled and accepted:
        for episode_id in accepted:
            try:
                ep = episodes_by_id[episode_id]
                priority = compute_queue_priority(
                    podcast.get('queue_priority'), ep.get('published_at'), bulk=True)
                db.upsert_episode_for_processing(
                    slug, episode_id,
                    ep.get('original_url', ''),
                    ep.get('title'),
                    ep.get('published_at'),
                    ep.get('description'),
                    priority=priority,
                )
            except Exception as e:
                logger.warning(
                    f"[{slug}:{episode_id}] Could not enqueue for pass-through: {e}")
        # Counted from the queue itself, so a swallowed insert failure above
        # cannot be reported as queued work.
        states_after = db.get_episode_job_states(accepted)
        queued_ids = [episode_id for episode_id in accepted
                      if states_after.get((slug, episode_id))]

    logger.info(f"Set passthrough={enabled} on {slug}: {updated} updated, "
                f"{len(queued_ids)} queued, {len(rejected)} rejected")
    response = {
        'updated': updated,
        'queued': len(queued_ids),
        'accepted': accepted,
        'rejected': rejected,
    }
    if enabled:
        response['jobState'] = common._job_state(EpisodeStatus.PENDING.value,
                                          'queued' if queued_ids else None)
    return json_response(response)


@api.route('/feeds/<slug>/episodes/<episode_id>/retry-ad-detection', methods=['POST'])
@limiter.limit("5 per minute")
@log_request
def retry_ad_detection(slug, episode_id):
    """Retry ad detection for an episode using existing transcript."""
    db = get_database()
    storage = get_storage()

    podcast = db.get_podcast_row(slug)
    if not podcast:
        return error_response('Feed not found', 404)
    # Per-episode override included (#746): an episode marked pass-through
    # makes no LLM call even when its feed is on the standard mode.
    episode = db.get_episode(slug, episode_id)
    mode = resolve_processing_mode(podcast, episode)
    if mode in (PROCESSING_MODE_DIRECT, PROCESSING_MODE_PASSTHROUGH, PROCESSING_MODE_SKIP_DETECTION,
                PROCESSING_MODE_CUE_ONLY):
        return error_response(
            f'Processing mode is {mode}; LLM ad detection is disabled '
            f'for this episode', 409)

    if not episode:
        return error_response('Episode not found', 404)

    # Get transcript
    transcript = storage.get_transcript(slug, episode_id)
    if not transcript:
        return error_response('No transcript available - full reprocess required', 400)

    ctx = run_context.begin(slug, episode_id)
    try:
        # Route like a pipeline run so per-stage provider settings apply.
        from main_app.pipeline.admission import _resolve_route_snapshot
        route_snapshot = _resolve_route_snapshot()
        if route_snapshot is not None:
            ctx.set_route_snapshot(route_snapshot)
        # Parse transcript back into segments
        segments = parse_transcript_segments(transcript)

        if not segments:
            return error_response('Could not parse transcript into segments', 400)

        podcast_name = podcast.get('title', slug)

        # Retry ad detection with token tracking
        start_episode_token_tracking()

        from ad_detector import AdDetector
        ad_detector = AdDetector()
        # No positional_prior_hint here (issue #360): the stored transcript
        # is post-cut for processed episodes, so original-timeline hint
        # times would misdirect the model, the same reason pass 2 skips it.
        ad_result = ad_detector.process_transcript(
            segments, podcast_name, episode.get('title', 'Unknown'), slug, episode_id,
            podcast_id=slug,  # Pass slug as podcast_id for pattern matching
            skip_llm=llm_disabled(),
        )

        ad_detection_status = ad_result.get('status', 'failed')

        if ad_detection_status in ('success', 'llm_skipped'):
            storage.save_ads_json(slug, episode_id, ad_result)
            db.upsert_episode(slug, episode_id, ad_detection_status='success')

            ads = ad_result.get('ads', [])
            return json_response({
                'message': 'Ad detection retry successful',
                'episodeId': episode_id,
                'adsFound': len(ads),
                'status': 'success',
                'note': 'Full reprocess required to apply new ad markers to audio'
            })
        else:
            db.upsert_episode(slug, episode_id, ad_detection_status='failed')
            return json_response({
                'message': 'Ad detection retry failed',
                'episodeId': episode_id,
                'error': ad_result.get('error'),
                'retryable': ad_result.get('retryable', False),
                'status': 'failed'
            }, 500)

    except Exception:
        logger.exception(f"Failed to retry ad detection for {slug}:{episode_id}")
        return error_response('Failed to retry ad detection', 500)
    finally:
        token_totals = get_episode_token_totals()
        run_context.end(ctx)
        if token_totals['input_tokens'] > 0:
            db.increment_episode_token_usage(
                podcast['id'], episode_id,
                token_totals['input_tokens'],
                token_totals['output_tokens'],
                token_totals['cost'],
            )


# ========== Processing Queue Endpoints ==========

def _annotate_queue_admission(db, queued: list[dict], pending_rows: list[dict]) -> None:
    """Stamp each waiting entry with why it is not starting.

    Resolves the route snapshot and feature gates once per page and memoizes each hold marker,
    so a long backlog costs one pass. Never raises: an unexplained entry reports unblocked.
    """
    from main_app.pipeline.admission import _admission_gates, _resolve_route_snapshot, admission_explanation
    from processing_queue import is_processing_paused
    idle = {'blocked': False, 'phase': None, 'slot': None,
            'reason': None, 'resumesAt': None}
    if not queued:
        return
    try:
        snapshot = _resolve_route_snapshot()
        gates = _admission_gates(db)
        paused = is_processing_paused(db)
        schedule = schedule_state(db)
    except Exception as exc:
        logger.warning("Could not resolve queue admission state: %s", exc)
        for entry in queued:
            entry['admission'] = dict(idle)
        return
    rows = {(row['podcast_slug'], row['episode_id']): row for row in pending_rows}
    hold_cache: dict = {}
    for entry in queued:
        try:
            entry['admission'] = admission_explanation(
                db, entry['slug'], entry['episodeId'], snapshot=snapshot,
                gates=gates, queue_row=rows.get((entry['slug'], entry['episodeId'])),
                paused=paused, hold_cache=hold_cache, schedule=schedule)
        except Exception as exc:
            logger.warning("Could not explain admission for %s:%s: %s",
                           entry['slug'], entry['episodeId'], exc)
            entry['admission'] = dict(idle)


def _waiting_extras(db, status, seen):
    """Display-queue entries not in `seen` (which is extended) and not owned by a queue row or run."""
    candidates = []
    for q in status.queued_episodes:
        key = (q['slug'], q['episode_id'])
        if key in seen:
            continue
        seen.add(key)
        candidates.append(q)
    owned_keys = (set(db.get_episode_job_states([q['episode_id'] for q in candidates]))
                  if candidates else set())
    return [q for q in candidates if (q['slug'], q['episode_id']) not in owned_keys]


@api.route('/episodes/processing', methods=['GET'])
@log_request
def get_processing_episodes():
    """Episodes processing now, then the pending queue in dequeue order (#236).

    Sources: DB 'processing' rows plus StatusService.jobs for active jobs; auto_process_queue
    pending rows plus StatusService's display queue for the backlog. The waiting list is
    paginated with `offset`/`limit` (default 200, cap 1000), rows carry an offset-aware
    `queuePosition` (#696) and an `admission` object saying whether and by what it is blocked.
    """
    from main_app.pipeline.admission import resolve_admission_lane  # cycle: main_app imports this package

    db = get_database()
    conn = db.get_connection()

    offset = max(0, request.args.get('offset', 0, type=int))
    limit = min(max(request.args.get('limit', _QUEUE_PAGE_DEFAULT_LIMIT, type=int), 1),
                _QUEUE_PAGE_MAX_LIMIT)

    cursor = conn.execute("""
        SELECT e.episode_id, e.title, p.slug, p.title as podcast
        FROM episodes e
        JOIN podcasts p ON e.podcast_id = p.id
        WHERE e.status = 'processing'
        ORDER BY e.updated_at DESC
    """)
    run_lanes = {(r['slug'], r['episode_id']): r['lane'] for r in conn.execute(
        "SELECT p.slug, r.episode_id, r.lane FROM processing_runs r JOIN podcasts p ON p.id = r.podcast_id "
        "WHERE r.state IN ('running', 'cancel_requested')")}
    episodes = [{
        'episodeId': ep['episode_id'],
        'slug': ep['slug'],
        'title': ep['title'] or 'Unknown',
        'podcast': ep['podcast'] or ep['slug'],
        'startedAt': None,
        'stage': None,
        'lane': run_lanes.get((ep['slug'], ep['episode_id']), LANE_MAIN),
    } for ep in cursor.fetchall()]

    status = get_status_service().get_status()
    for job in status.jobs:
        match = next((e for e in episodes
                      if e['slug'] == job.slug and e['episodeId'] == job.episode_id), None)
        if match:
            match['title'] = job.title or match['title']
            match['podcast'] = job.podcast_name or match['podcast']
            match['startedAt'] = epoch_to_iso(job.started_at)
            match['stage'] = job.stage
            match['lane'] = run_lanes.get((job.slug, job.episode_id), job.lane)
        else:
            episodes.append({
                'episodeId': job.episode_id,
                'slug': job.slug,
                'title': job.title or 'Unknown',
                'podcast': job.podcast_name or job.slug,
                'startedAt': epoch_to_iso(job.started_at),
                'stage': job.stage,
                'lane': run_lanes.get((job.slug, job.episode_id), job.lane),
            })

    # Append the waiting queue after the active job(s). auto_process_queue rows are the
    # real backlog, first and in dequeue order (priority DESC, then the feed's processing
    # order), sliced to the page. StatusService's display queue only holds hand-enqueued
    # entries, so it trails.
    seen = {(e['slug'], e['episodeId']) for e in episodes}
    queued = []
    pending_rows = db.get_pending_queued_episodes(limit=limit, offset=offset)
    # An empty page means either an empty backlog (offset 0) or a page past
    # its end, and only the latter needs the count query.
    pending_total = (pending_rows[0]['total_pending'] if pending_rows
                     else (db.count_pending_queued_episodes() if offset else 0))
    for row in pending_rows:
        key = (row['podcast_slug'], row['episode_id'])
        if key in seen:
            continue
        seen.add(key)
        queued.append({
            'episodeId': row['episode_id'],
            'slug': row['podcast_slug'],
            'title': row['title'] or 'Unknown',
            'podcast': row['podcast_title'] or row['podcast_slug'],
            'startedAt': None,
            'queuedAt': row['created_at'],
            'priority': row['priority'],
            'stage': 'queued',
            'lane': resolve_admission_lane(row['podcast_slug'], row['episode_id'], queue_row=row),
        })

    # Extras trail the DB backlog at virtual positions pending_total.., so
    # they dedup against the whole backlog, not just this page: `seen` covers
    # the active job and display-queue repeats, the ownership lookup the rest.
    valid_extras = _waiting_extras(db, status, seen)
    start = max(0, offset - pending_total)
    page_extras = valid_extras[start:start + limit - len(pending_rows)]
    for q in page_extras:
        queued.append({
            'episodeId': q['episode_id'],
            'slug': q['slug'],
            'title': q.get('title') or 'Unknown',
            'podcast': q.get('podcast_name') or q['slug'],
            'startedAt': None,
            'queuedAt': epoch_to_iso(q.get('queued_at')),
            'priority': None,
            'stage': 'queued',
            'lane': resolve_admission_lane(q['slug'], q['episode_id']),
        })

    _annotate_queue_admission(db, queued, pending_rows)

    # queueTotal is the whole backlog, not the page. Stamped on every entry,
    # active ones included, so a page whose rows all deduped away still
    # reports it instead of collapsing the pager to one page.
    queue_total = pending_total + len(valid_extras)
    for entry in episodes:
        entry['queueTotal'] = queue_total
    for position, entry in enumerate(queued, start=offset + 1):
        entry['queuePosition'] = position
        entry['queueTotal'] = queue_total

    return json_response(episodes + queued)


@api.route('/feeds/<slug>/episodes/<episode_id>/progress', methods=['GET'])
@log_request
def get_episode_progress(slug, episode_id):
    """One episode's live state: processing, queued or idle, with the job and queue fields that apply."""
    db = get_database()
    episode = db.get_episode(slug, episode_id)
    if not episode:
        return error_response('Episode not found' if db.get_podcast_row(slug) else 'Feed not found', 404)

    out = {
        'slug': slug, 'episodeId': episode_id, 'state': 'idle', 'stage': None,
        'progress': None, 'startedAt': None, 'elapsed': None, 'stageDetail': None,
        'queuePosition': None, 'queueTotal': None, 'priority': None,
        'episodeStatus': episode.get('status'),
        'stream': streaming_jit.progress_summary(db, slug, episode_id),
    }
    status = get_status_service().get_status()
    key = (slug, episode_id)
    job = next((j for j in status.jobs if (j.slug, j.episode_id) == key), None)
    owned = None if job else db.get_episode_job_states([episode_id]).get(key)
    # A streamed episode's normal run waits in the database queue only, never the display queue.
    if (not job and not owned and episode.get('status') != EpisodeStatus.STREAMED
            and all((q['slug'], q['episode_id']) != key for q in status.queued_episodes)):
        return json_response(out)

    # Display-queue extras trail the DB backlog, as in get_processing_episodes.
    extras = [(q['slug'], q['episode_id'])
              for q in _waiting_extras(db, status, {(j.slug, j.episode_id) for j in status.jobs})]

    if job:
        pending_total = db.count_pending_queued_episodes()
        out.update(
            state='processing', stage=job.stage, progress=job.progress,
            startedAt=epoch_to_iso(job.started_at),
            elapsed=max(0.0, time.time() - job.started_at), stageDetail=job.stage_detail,
            queueTotal=pending_total + len(extras))
    elif owned == 'processing':
        # A registered or cancel-requested run with no published job yet.
        pending_total = db.count_pending_queued_episodes()
        out.update(state='processing', queueTotal=pending_total + len(extras))
    else:
        place = db.get_pending_queue_place(slug, episode_id)
        pending_total = place['total'] if place else db.count_pending_queued_episodes()
        if place:
            out.update(state='queued', priority=place['priority'], queuePosition=place['position'],
                       queueTotal=pending_total + len(extras))
        elif key in extras:
            out.update(state='queued', queuePosition=pending_total + extras.index(key) + 1,
                       queueTotal=pending_total + len(extras))
    return json_response(out)


def _request_run_cancel(db, status_service, slug, episode_id):
    """Signal an active run to stop and clear its queue entries; returns the run id or None."""
    run_id = request_cancellation(slug, episode_id)
    if not run_id:
        return None
    # Clear stale queue entries so a follow-up enqueue starts clean.
    status_service.remove_queued_episode(slug, episode_id)
    db.close_queue_rows_for_episode(slug, episode_id)
    return run_id


@api.route('/episodes/processing/cancel-all', methods=['POST'])
@limiter.limit("2 per minute")
@log_request
def cancel_all_processing():
    """Cancel every active run and remove every queued episode."""
    db = get_database()
    status_service = get_status_service()
    # Close the queue first so a worker freed by a cancel finds nothing new to start.
    rows_closed = db.close_all_queue_rows()
    display_removed = status_service.remove_all_queued_episodes()
    requested = sum(
        _request_run_cancel(db, status_service, slug, episode_id) is not None
        for slug, episode_id in db.get_active_run_episodes()
    )
    logger.info("Cancel all processing: %d active requested, %d queue rows closed, "
                "%d display entries removed", requested, rows_closed, display_removed)
    return json_response({
        'message': 'Cancellation requested for all active and queued episodes',
        'activeRequested': requested,
        'queueRowsClosed': rows_closed,
        'displayEntriesRemoved': display_removed,
    })


@api.route('/feeds/<slug>/episodes/<episode_id>/cancel', methods=['POST'])
@log_request
def cancel_episode_processing(slug, episode_id):
    """Cancel an episode that is processing OR queued."""
    db = get_database()
    status_service = get_status_service()

    episode = db.get_episode(slug, episode_id)
    if not episode:
        return error_response('Episode not found', 404)

    if episode['status'] != EpisodeStatus.PROCESSING:
        # Queued (waiting on the lock): close the DB queue row first so the worker stops
        # seeing it as pending, then drop it from the display queue. The reverse order leaves
        # a window where the worker could claim the row after the user clicked Cancel.
        closed_db_rows = db.close_queue_rows_for_episode(slug, episode_id)
        removed_from_display = status_service.remove_queued_episode(slug, episode_id)
        if not removed_from_display and not closed_db_rows:
            return error_response(
                f"Episode is not processing or queued (status: {episode['status']})",
                400
            )
        logger.info(f"Removed queued episode from queue: {slug}:{episode_id}")
        return json_response({
            'message': 'Episode removed from queue',
            'episodeId': episode_id,
            'slug': slug
        })

    run_id = _request_run_cancel(db, status_service, slug, episode_id)
    if not run_id:
        return error_response('Could not record cancellation; run remains active', 503)

    if not wait_for_cancellation(run_id, timeout=2.0):
        logger.info("Cancellation pending: %s:%s (%s)", slug, episode_id, run_id)
        return json_response({
            'message': 'Cancellation requested; processing is stopping',
            'episodeId': episode_id,
            'slug': slug,
        }, 202)

    logger.info(f"Canceled processing: {slug}:{episode_id}")
    return json_response({
        'message': 'Episode canceled and reset to pending',
        'episodeId': episode_id,
        'slug': slug
    })


_BULK_PRIORITY_MAX_ITEMS = 500


def _queue_priority_change(data: dict):
    """(priority, delta, problem) from a body holding exactly one in-range integer of the two."""
    priority, delta = data.get('priority'), data.get('delta')
    if (priority is None) == (delta is None):
        return None, None, 'Provide exactly one of priority or delta'
    given = priority if delta is None else delta
    if not isinstance(given, int) or isinstance(given, bool):
        return None, None, 'priority and delta must be integers'
    if not QUEUE_PRIORITY_MIN <= given <= QUEUE_PRIORITY_MAX:
        return None, None, f'Value must be between {QUEUE_PRIORITY_MIN} and {QUEUE_PRIORITY_MAX}'
    return priority, delta, None


@api.route('/feeds/<slug>/episodes/<episode_id>/queue-priority', methods=['POST'])
@log_request
def set_episode_queue_priority(slug, episode_id):
    """Change a queued episode's priority (#696).

    Body: {"priority": int} sets an absolute value, {"delta": int} nudges the stored one
    (applied in SQL so a stepper cannot lose a click to a stale read). Either can raise or
    lower, unlike the monotonic MAX() rule on re-enqueue; a later feed-level queuePriority
    change restamps the row.
    """
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return error_response('Body must be a JSON object', 400)
    priority, delta, problem = _queue_priority_change(data)
    if problem:
        return error_response(problem, 400)

    db = get_database()
    if not db.get_podcast_row(slug):
        return error_response('Feed not found', 404)
    stored = db.set_queue_row_priority(slug, episode_id, priority=priority, delta=delta)
    if stored is None:
        return error_response('No pending queue row for this episode', 404)
    logger.info(f"Queue priority set to {stored} for {slug}:{episode_id}")
    return json_response({
        'message': 'Queue priority updated',
        'episodeId': episode_id,
        'slug': slug,
        'priority': stored,
    })


@api.route('/episodes/processing/queue-priority', methods=['POST'])
@log_request
def set_queue_priority_bulk():
    """Set or nudge the priority of many queued episodes in one transaction.

    Body: {"items": [{"slug", "episodeId"}], "priority": int | "delta": int}; the value rules match the single route.
    """
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return error_response('Body must be a JSON object', 400)
    items = data.get('items')
    if not isinstance(items, list) or not 1 <= len(items) <= _BULK_PRIORITY_MAX_ITEMS:
        return error_response(f'items must be a list of 1 to {_BULK_PRIORITY_MAX_ITEMS} objects', 400)
    def _valid_id(value) -> bool:
        return isinstance(value, str) and bool(value) and not any('\ud800' <= c <= '\udfff' for c in value)

    pairs: list[tuple[str, str]] = []
    for item in items:
        if not isinstance(item, dict) or not _valid_id(item.get('slug')) or not _valid_id(item.get('episodeId')):
            return error_response('Each item needs a non-empty valid string slug and episodeId', 400)
        pairs.append((item['slug'], item['episodeId']))
    pairs = list(dict.fromkeys(pairs))
    priority, delta, problem = _queue_priority_change(data)
    if problem:
        return error_response(problem, 400)

    stored = get_database().set_queue_rows_priority(pairs, priority=priority, delta=delta)
    updated = [{'slug': s, 'episodeId': e, 'priority': stored[(s, e)]}
               for s, e in pairs if stored[(s, e)] is not None]
    not_queued = [{'slug': s, 'episodeId': e} for s, e in pairs if stored[(s, e)] is None]
    logger.info(f"Bulk queue priority: {len(updated)} updated, {len(not_queued)} not queued")
    return json_response({'updated': updated, 'notQueued': not_queued})


def _recut_handled_by_own_run(row) -> bool:
    """Whether a pending-recut row's episode has its own run coming.

    That run reads the recorded decisions itself, and upserting a recut over it would
    downgrade a queued full/llm rerun. A 'pending' episode with no queue row (cleared queue)
    has no run coming, so a recut is the only path. Shared by the apply loop and the
    readiness flags so the button never counts rows apply would skip.
    """
    return bool(
        row['status'] == EpisodeStatus.PROCESSING.value
        or (row['status'] == EpisodeStatus.PENDING.value and row['has_queue_row']))


# Shown as chaptersRegenError when the re-check under the claim finds the episode needs a recut.
NEEDS_RECUT_MESSAGE = 'The episode needs a recut; it stays marked for one'


def _chapters_only_rebuild_applies(db, slug, episode_id, episode, markers=None) -> bool:
    """Whether the episode's review decisions only need its ad chapters rebuilt.

    Only a processed episode: rebuild_ad_chapters writes nothing for any other, so clearing
    its stamp would drop decisions a run has not applied yet.
    """
    if episode.get('status') != EpisodeStatus.PROCESSED.value:
        return False
    if markers is None:
        markers = common._markers_from_row(episode) or []
    return _apply_needs_chapters_only(db, slug, episode_id, episode, markers)


def _rebuild_chapters_and_clear(db, slug, episode_id, claim=None) -> bool:
    """Rebuild one chapters-only episode's ad chapters under a chapters claim, then clear its stamp; True when rebuilt.

    The episode is re-read and re-checked under the claim, and the clear needs the claim, the
    processed status and the stamp read here, so a decision or run started meanwhile keeps the stamp."""
    from main_app.pipeline import publish
    if claim is None:
        claim = db.claim_chapters_regen(slug, episode_id)
        if not claim:
            logger.info(f"[{slug}:{episode_id}] Chapters busy or episode processing; "
                        f"leaving it stamped")
            return False
    error = None
    try:
        episode = db.get_episode(slug, episode_id)
        if not episode:
            return False
        if episode.get('status') != EpisodeStatus.PROCESSED.value:
            logger.info(f"[{slug}:{episode_id}] Episode not processed "
                        f"(status {episode.get('status')}); leaving it stamped for its run")
            return False
        markers = common._markers_from_row(episode) or []
        if not _chapters_only_rebuild_applies(db, slug, episode_id, episode, markers):
            logger.info(f"[{slug}:{episode_id}] Needs a recut since the chapters-only check; "
                        f"leaving it stamped")
            error = NEEDS_RECUT_MESSAGE
            return False
        stamp = episode.get('pending_recut_at')
        publish.rebuild_ad_chapters(slug, episode_id, markers, episode=episode,
                                    raise_on_failure=True)
        if stamp:
            db.clear_episode_pending_recut(slug, episode_id, before=stamp,
                                           chapters_claim=claim)
        return True
    except Exception as e:
        error = str(e) or 'Ad chapter rebuild failed'
        logger.warning(f"[{slug}:{episode_id}] Chapter rebuild failed; "
                       f"leaving it stamped: {e}")
        return False
    finally:
        db.finish_chapters_regen(slug, episode_id, claim, error=error)


def _start_chapter_rebuilds(db, rows):
    """Rebuild the chapters of the chapters-only episodes on one daemon thread.

    Each rebuild is a full-file remux, so the apply request must not wait; one thread walks
    them rather than starting an ffmpeg per episode. A stamp is cleared only once its episode
    is rebuilt, so a failure is retried by the next apply. rows are (slug, episode_id) pairs;
    an unexpected error on one (a database error taking or releasing the claim) is logged and
    the walk goes on with the next.
    """
    if not rows:
        return

    def _run():
        for slug, episode_id in rows:
            try:
                _rebuild_chapters_and_clear(db, slug, episode_id)
            except Exception as e:
                logger.warning(f"[{slug}:{episode_id}] Chapter rebuild failed "
                               f"during apply; leaving it stamped: {e}")

    logger.info(f"Apply pending recuts: rebuilding chapters on {len(rows)} "
                f"episode(s) with no audio change")
    threading.Thread(target=_run, name='ad-chapters-apply', daemon=True).start()


@api.route('/episodes/pending-recuts', methods=['GET'])
@log_request
def get_pending_recuts():
    """Episodes carrying review decisions that are not in the audio yet.
    Decisions are recorded as made and cut in one pass per episode when the operator applies them."""
    db = get_database()
    slug = request.args.get('slug') or None
    episodes = db.get_episodes_pending_recut(slug=slug)
    storage = get_storage()

    def chapters_only(e):
        """Whether an apply would rebuild this row's chapters instead of
        recutting. Only asked of rows a recut cannot take, so the common
        row costs no extra reads on this polled endpoint."""
        slug, episode_id = e['podcast_slug'], e['episode_id']
        episode = db.get_episode(slug, episode_id) or {}
        return _chapters_only_rebuild_applies(db, slug, episode_id, episode)

    def entry(e):
        running = _recut_handled_by_own_run(e)
        # Mirrors _check_recut_preconditions, so the UI can say which rows
        # an apply will rebuild now, which are mid-run, and which wait for
        # a full reprocess. A chapters-only row needs none of those inputs.
        data_ok = bool(
            (e['has_segments'] or not e['has_transcript']) and e['has_markers']
            and storage.get_original_path(
                e['podcast_slug'], e['episode_id']).exists())
        if not data_ok and not running:
            data_ok = chapters_only(e)
        return {
            'slug': e['podcast_slug'],
            'episodeId': e['episode_id'],
            'title': e['title'],
            'podcast': e['podcast_title'],
            'pendingSince': e['pending_recut_at'],
            'recutReady': data_ok and not running,
            'inFlight': running,
        }

    return json_response({
        'count': len(episodes),
        'episodes': [entry(e) for e in episodes],
    })


def _queue_recut(db, slug, episode_id, episode, podcast, *, bulk):
    """Mark an episode for recut and start it, falling back to the queue."""
    from main_app.processing import start_background_processing

    db.upsert_episode(
        slug, episode_id,
        status=EpisodeStatus.PENDING.value,
        reprocess_mode='recut',
        reprocess_requested_at=utc_now_iso(),
        **({'reprocess_source': REPROCESS_SOURCE_RERENDER} if bulk else {}),
        **EPISODE_FRESH_START,
    )
    started, _reason = start_background_processing(
        slug, episode_id, episode.get('original_url'),
        episode.get('title', 'Unknown'), podcast.get('title', slug),
        episode.get('description'), None, episode.get('published_at'),
    )
    if not started:
        # Bulk recut gets no manual boost, so JIT plays and single reprocesses outrank it.
        priority = compute_queue_priority(
            podcast.get('queue_priority'), episode.get('published_at'),
            **({'bulk': True} if bulk else {'manual': True}))
        db.upsert_episode_for_processing(
            slug, episode_id, episode.get('original_url'),
            episode.get('title', 'Unknown'),
            episode.get('published_at'), episode.get('description'),
            priority=priority,
        )
        get_status_service().queue_episode(
            slug, episode_id, episode.get('title', 'Unknown'),
            podcast.get('title', slug))


@api.route('/episodes/pending-recuts/apply', methods=['POST'])
@limiter.limit("5 per minute")
@log_request
def apply_pending_recuts():
    """Recut every episode holding unapplied review decisions, once each.

    Same recut path and preconditions as the per-feed segment re-render (one recut queue). An
    episode failing them stays stamped so its decisions are not lost.
    """
    db = get_database()

    payload = request.get_json(silent=True)
    scope = (payload.get('slug') or None) if isinstance(payload, dict) else None
    queued, skipped = 0, 0
    chapters_only = []
    for row in db.get_episodes_pending_recut(slug=scope):
        slug, episode_id = row['podcast_slug'], row['episode_id']
        episode = db.get_episode(slug, episode_id)
        podcast = db.get_podcast_row(slug)
        if not episode or not podcast or is_direct_feed(podcast):
            skipped += 1
            continue
        if _recut_handled_by_own_run(row):
            skipped += 1
            continue
        # Chapters-only decisions are settled here, before the recut
        # preconditions: they need neither the retained original nor the
        # saved transcript, so they must not be reported as blocked.
        if _chapters_only_rebuild_applies(db, slug, episode_id, episode):
            chapters_only.append((slug, episode_id))
            continue
        if _check_recut_preconditions(db, slug, episode_id, episode) is not None:
            skipped += 1
            continue
        try:
            _queue_recut(db, slug, episode_id, episode, podcast, bulk=False)
            queued += 1
        except Exception:
            logger.exception(
                f"[{slug}:{episode_id}] Failed to queue pending-recut apply")
            skipped += 1

    logger.info(f"Apply pending recuts: {queued} queued, "
                f"{len(chapters_only)} chapters-only, {skipped} skipped")
    _start_chapter_rebuilds(db, chapters_only)
    return json_response({'queued': queued, 'skipped': skipped,
                          'chaptersRebuilding': len(chapters_only)})


# ========== Episode Reprocessing Endpoint ==========

@api.route('/episodes/<slug>/<episode_id>/reprocess', methods=['POST'])
@log_request
def reprocess_episode_with_mode(slug, episode_id):
    """Reprocess an episode with the specified mode.

    Modes: reprocess (default; pattern DB + Claude), full (skip the pattern DB), llm (re-run
    detection and re-cut from the saved transcript, #349; needs a transcript), recut (re-cut
    the retained original from the current ad detections and re-time the saved transcript;
    no transcription or LLM, #422; needs the original audio, saved segments and ad markers),
    streaming (chunked JIT preview of the cut audio, run in the stream lane; 409 when streaming
    is off, processing is paused or no stream slot is free; the normal run that follows publishes).
    """
    return _reprocess_episode_with_mode(slug, episode_id)


def _reprocess_episode_with_mode(slug, episode_id, legacy=False):
    db = get_database()

    # Legacy clients post no body or a non-JSON one; both mean the default mode.
    data = request.get_json(silent=legacy)
    if legacy and data is None:
        data = {}
    if not isinstance(data, dict):
        return error_response('Request body must be a JSON object', 400)
    mode = data.get('mode', 'reprocess')

    if not _mode_allowed(mode, 'single'):
        return error_response('Invalid mode. Use "reprocess", "full", "llm", "recut", or "streaming"', 400)
    mode_spec = REPROCESS_MODE_SPECS[mode]

    episode = db.get_episode(slug, episode_id)
    if not episode:
        return error_response('Episode not found', 404)

    if episode['status'] == EpisodeStatus.PROCESSING:
        # Duplicate submission: report the current job state rather than a
        # bare error, so the client reconciles from jobState alone.
        return json_response({
            'error': 'Episode is currently processing',
            'status': 409,
            'jobState': common._episode_job_state(db, slug, episode_id, episode['status']),
        }, 409)

    podcast = db.get_podcast_row(slug)
    if not podcast:
        return error_response('Podcast not found', 404)
    if (refusal := direct_feed_refusal(podcast)) is not None:
        return refusal

    # LLM-only reprocess reuses the saved transcript to skip re-transcription;
    # it cannot run without one. Mirror retry-ad-detection's guard.
    if REPROCESS_MODE_NEEDS_TRANSCRIPT[mode] and not db.has_transcript(slug, episode_id):
        return error_response(
            'No Whisper transcript for LLM-only reprocess. '
            'Use "reprocess" or "full" first.', 400)

    if mode_spec['preconditions']:
        err = mode_spec['preconditions'](db, slug, episode_id, episode)
        if err is not None:
            return err

    stream_created = False
    try:
        if mode == 'streaming':
            # Clear stale stream state and preview files so an explicit streaming request starts fresh.
            db.delete_stream_runs(slug, [episode_id])
            streaming_jit._drop_stream_files(get_storage(), slug, episode_id)
        # Mode, user-request mark, and the per-mode clear. The processed audio
        # stays until the new version is durable (orchestration-5).
        reset_episode_for_reprocess(db, slug, episode_id, mode)
        if is_youtube_feed(podcast):
            db.disarm_sponsorblock_watch(slug, episode_id)
        if mode == 'streaming':
            stream_created = db.request_stream_run(slug, episode_id)
            streaming_jit.canonical_identity(
                get_storage(), db, slug, episode_id,
                duration_hint=episode.get('rss_duration'))

        # Get episode metadata for processing
        episode_url = episode.get('original_url')
        episode_title = episode.get('title', 'Unknown')
        podcast_name = podcast.get('title', slug)
        episode_description = episode.get('description')
        episode_published_at = episode.get('published_at')

        # 5. Start background processing (non-blocking)
        from main_app.processing import start_background_processing
        label = mode if mode == 'reprocess' else f'{mode} reprocess'
        logger.info(f"[{slug}:{episode_id}] Starting {label} (async)")

        started, reason = start_background_processing(
            slug, episode_id, episode_url, episode_title,
            podcast_name, episode_description, None, episode_published_at,
            lane=LANE_STREAM if mode == 'streaming' else None,
        )

        if started:
            return json_response({
                'message': ('Episode reprocess started' if legacy and mode == 'reprocess'
                            else f'Episode {mode} reprocess started'),
                'episodeId': episode_id,
                'mode': mode,
                'status': 'processing',
                'jobState': common._episode_job_state(db, slug, episode_id,
                                               EpisodeStatus.PROCESSING.value),
            }, 202)  # 202 Accepted
        else:
            if mode == 'streaming' and reason != 'queue_only':
                db.withdraw_stream_request(slug, episode_id, created=stream_created)
            priority = compute_queue_priority(
                podcast.get('queue_priority'), episode_published_at, manual=True)
            # A stream queued by a follower worker is claimed by the leader's stream lane; a lost slot race queues a normal run.
            db.upsert_episode_for_processing(
                slug, episode_id, episode_url, episode_title,
                episode_published_at, episode_description, priority=priority,
                lane=LANE_STREAM if mode == 'streaming' and reason == 'queue_only' else None
            )
            get_status_service().queue_episode(slug, episode_id, episode_title, podcast_name)
            logger.info(f"[{slug}:{episode_id}] Queue busy ({reason}), added to processing queue")
            return json_response({
                'message': ('Episode queued for reprocess' if legacy and mode == 'reprocess'
                            else f'Episode queued for {mode} reprocess'),
                'episodeId': episode_id,
                'mode': mode,
                'status': 'queued',
                'reason': reason,
                'jobState': common._episode_job_state(db, slug, episode_id,
                                               EpisodeStatus.PENDING.value),
            }, 202)

    except Exception:
        if mode == 'streaming' and stream_created:
            try:
                db.withdraw_stream_request(slug, episode_id, created=True)
            except Exception:
                pass
        logger.exception(f"[{slug}:{episode_id}] {mode} reprocess failed")
        return error_response('Reprocess failed', 500)
