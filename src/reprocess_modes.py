"""Per-mode reprocess clearing rules, shared by the reprocess API and the
pipeline's automatic reruns."""
from config import (
    REPROCESS_CORRECTIONS_DELETE,
    REPROCESS_CORRECTIONS_KEEP,
    REPROCESS_MODE_RECUT,
    resolve_reprocess_corrections_policy,
)
from database.episodes import EPISODE_FRESH_START
from utils.constants import EpisodeStatus
from utils.time import utc_now_iso

# What to wipe before requeueing: 'details' the whole episode_details row; 'ad_data' only
# the ad-detection outputs (transcription is skipped); 'none' nothing (a recut reuses
# the saved detections and transcript).
REPROCESS_MODE_CLEAR = {
    'reprocess': 'details',
    'full': 'details',
    'llm': 'ad_data',
    REPROCESS_MODE_RECUT: 'none',
    'streaming': 'details',
}


# Modes that reuse the saved transcript to skip re-transcription and cannot
# run without one (issue #349).
REPROCESS_MODE_NEEDS_TRANSCRIPT = {
    'reprocess': False,
    'full': False,
    'llm': True,
    REPROCESS_MODE_RECUT: False,
    'streaming': False,
}

# 'details' modes re-transcribe, but their clear waits for the transcribe
# stage so a crash mid-run leaves the prior data intact (#692). The pipeline
# passes force_transcription instead of relying on a pre-cleared row.
FORCE_TRANSCRIBE_MODES = frozenset(
    mode for mode, clear in REPROCESS_MODE_CLEAR.items() if clear == 'details')


# Modes a user can pick to run detection; they override pass-through for the episode (#1215).
DETECTION_REPROCESS_MODES = frozenset({'reprocess', 'full', 'llm'})


def transcribes_audio_on_request(mode, source):
    """True for a person's 'full' reprocess: the transcript always comes from the audio, never captions or a publisher copy."""
    return mode == 'full' and source is None


def user_request_columns(mode):
    """Episode columns an explicit reprocess in ``mode`` writes: passthrough_enabled 0 forces processing."""
    if mode in DETECTION_REPROCESS_MODES:
        return {'passthrough_enabled': 0}
    return {}


def reprocess_corrections_decision(
    db, storage, slug: str, episode_id: str, mode: str | None,
) -> tuple[bool, str]:
    """Return ``(should_delete, reason)`` for saved per-episode corrections on a rerun."""
    if mode not in DETECTION_REPROCESS_MODES:
        return False, ''
    policy = resolve_reprocess_corrections_policy(db)
    if policy == REPROCESS_CORRECTIONS_DELETE:
        return True, 'reprocess_corrections_policy=delete'
    if policy == REPROCESS_CORRECTIONS_KEEP:
        return False, 'reprocess_corrections_policy=keep'
    try:
        has_original = bool(
            storage is not None and storage.get_original_path(slug, episode_id).exists()
        )
    except Exception:
        has_original = False
    if has_original:
        return True, 'reprocess_corrections_policy=auto, original audio available'
    return False, 'reprocess_corrections_policy=auto, original audio unavailable'


def should_delete_episode_corrections(db, storage, slug: str, episode_id: str, mode: str | None) -> bool:
    """Whether a rerun in ``mode`` should delete saved per-episode corrections."""
    return reprocess_corrections_decision(db, storage, slug, episode_id, mode)[0]


def batch_clear_episodes_for_mode(db, slug, episode_ids, mode):
    """Bulk counterpart of clear_episode_for_mode."""
    if REPROCESS_MODE_CLEAR[mode] != 'ad_data':
        return
    db.batch_clear_episode_ad_data(slug, episode_ids)


def clear_episode_for_mode(db, slug, episode_id, mode):
    """Clear ad-detection outputs for the 'ad_data' rule ('llm').

    'details' modes are wiped in the transcribe stage just before the new transcript is saved (#692).
    """
    if REPROCESS_MODE_CLEAR[mode] != 'ad_data':
        return
    db.clear_episode_ad_data(slug, episode_id)


def reset_episode_for_reprocess(db, slug, episode_id, mode):
    """Requeue an episode for a rerun in ``mode`` (user-requested: it leaves the served feed until done).

    Automatic reruns keep the episode published and clear when the run starts instead.
    Sets the mode before anything reads it and marks the row user-requested for the queue gates.
    """
    db.upsert_episode(
        slug, episode_id,
        status=EpisodeStatus.PENDING.value,
        # A stream is a lane, not a rerun mode: the run's lane selects it.
        reprocess_mode=None if mode == 'streaming' else mode,
        reprocess_requested_at=utc_now_iso(),
        **user_request_columns(mode),
        **EPISODE_FRESH_START,
        chapters_regen_error=None,
    )
    clear_episode_for_mode(db, slug, episode_id, mode)
