"""Outcome of a cancelled run: remove its partial output and return the episode to pending."""
import logging

import streaming_jit
from database.podcasts import has_upstream_audio
from utils.constants import CANCELED_ERROR_MESSAGE, EpisodeStatus
from utils.episode_paths import episode_relative_path, published_episode_version

from main_app.pipeline import transcribe
from main_app.pipeline.shared import db, status_service, storage

audio_logger = logging.getLogger('podcast.audio')


def replacement_published(episode_id, episode_at_start, current_episode) -> bool:
    """Whether the episode row already points at the replacement this run was producing."""
    replacement_version = transcribe._next_processed_version(episode_at_start or {})
    version = published_episode_version(current_episode) if current_episode.get('processed_file') else None
    return (version == replacement_version
            and current_episode.get('processed_file') == episode_relative_path(episode_id, replacement_version))


def cleanup_cancelled_output(slug, episode_id, run_id, queue, episode_at_start, keep_original):
    """Return whether the run remains owned and its replacement is published."""
    if not queue.owns(run_id, allow_cancel_requested=True):
        return False, False

    current_episode = db.get_episode(slug, episode_id)
    if current_episode is None:
        return False, False

    rows = (episode_at_start or {}, current_episode)
    versions = []
    for row in rows:
        if row.get('processed_file'):
            version = published_episode_version(row)
            if version is None:
                audio_logger.warning(
                    f"[{slug}:{episode_id}] Skipping cancelled-output cleanup: "
                    "processed-file metadata is invalid"
                )
                return queue.owns(run_id, allow_cancel_requested=True), False
            versions.append(version)
        else:
            versions.append(None)

    previous_version, current_version = versions
    if previous_version is not None and not current_episode.get('processed_file'):
        audio_logger.warning(
            f"[{slug}:{episode_id}] Skipping cancelled-output cleanup: "
            "published-file metadata disappeared during the run"
        )
        return queue.owns(run_id, allow_cancel_requested=True), False

    replacement_version = transcribe._next_processed_version(episode_at_start or {})
    if replacement_published(episode_id, episode_at_start, current_episode):
        return True, True

    if (current_version is not None
            and current_version not in {previous_version, replacement_version}):
        audio_logger.warning(
            f"[{slug}:{episode_id}] Skipping cancelled-output cleanup: "
            "published version changed during the run"
        )
        return queue.owns(run_id, allow_cancel_requested=True), False

    if previous_version is None and current_version is None:
        rows_never_published = all(
            not row.get('processed_file')
            and not row.get('processed_at')
            and row.get('status') != EpisodeStatus.PROCESSED.value
            and (row.get('processed_version') is None
                 or (type(row.get('processed_version')) is int
                     and row.get('processed_version') == 0))
            for row in rows
        )
        if not rows_never_published:
            audio_logger.warning(
                f"[{slug}:{episode_id}] Skipping cancelled-output cleanup: "
                "publication metadata is incomplete"
            )
            return queue.owns(run_id, allow_cancel_requested=True), False
        storage.delete_processed_file(
            slug, episode_id, keep_original=keep_original,
            can_delete=lambda: queue.owns(
                run_id, allow_cancel_requested=True),
        )
        return queue.owns(run_id, allow_cancel_requested=True), False

    replacement_path = storage.get_episode_path(
        slug, episode_id, version=replacement_version)
    if replacement_path.exists():
        if not queue.owns(run_id, allow_cancel_requested=True):
            return False, False
        replacement_path.unlink()
        audio_logger.info(
            f"[{slug}:{episode_id}] Removed cancelled replacement audio: "
            f"{replacement_path.name}"
        )
    return True, False



def remove_partial_output(slug, episode_id, run_id, queue, episode_at_start):
    """Remove a stopped run's partial replacement; returns (still_owned, replacement_published)."""
    try:
        podcast_row = db.get_podcast_row(slug)
        return cleanup_cancelled_output(
            slug, episode_id, run_id, queue, episode_at_start,
            keep_original=not has_upstream_audio(podcast_row))
    except Exception as cleanup_err:
        audio_logger.warning(f"[{slug}:{episode_id}] Failed to clean up partial file: {cleanup_err}")
        return queue.owns(run_id, allow_cancel_requested=True), False


def finish_cancelled(slug, episode_id, run_id, queue, episode_at_start, remove_files=True):
    """Return a cancelled run's episode to pending; remove_files=False leaves files a stuck thread may still write."""
    # Clear any transaction the aborted run left open (issue #566).
    db.clear_leaked_transaction(audio_logger, 'episode processing (cancel)')
    if not queue.owns(run_id, allow_cancel_requested=True):
        return
    if remove_files:
        audio_logger.info(f"[{slug}:{episode_id}] Cancelled - cleaning up partial files")
        still_owned, published = remove_partial_output(slug, episode_id, run_id, queue, episode_at_start)
    else:
        current = db.get_episode(slug, episode_id)
        if episode_at_start is None:
            # No start snapshot to compare: reset only an episode still processing, else treat it as settled.
            published = not current or current.get('status') != EpisodeStatus.PROCESSING.value
        else:
            published = bool(current) and replacement_published(episode_id, episode_at_start, current)
        still_owned = True
    try:
        if still_owned and queue.owns(run_id, allow_cancel_requested=True):
            if not published:
                # A preview that exists keeps the episode servable, as after a failed normal run.
                kept = streaming_jit.keeps_preview(storage, db, slug, episode_id)
                db.upsert_episode(
                    slug, episode_id,
                    status=EpisodeStatus.STREAMED.value if kept else EpisodeStatus.PENDING.value,
                    error_message=CANCELED_ERROR_MESSAGE, rate_limited_since=None)
            status_service.complete_job(slug, episode_id, run_id=run_id)
    except Exception as db_err:
        audio_logger.warning(f"[{slug}:{episode_id}] Failed to reset status after cancel: {db_err}")
