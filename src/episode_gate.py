"""The episode-state checks shared by the serve route's start path and a stream resume."""
from datetime import datetime, timezone

from config import JIT_RETRY_COOLDOWN_SECONDS, MAX_EPISODE_RETRIES
from utils.constants import EpisodeStatus
from utils.time import parse_iso_datetime


def failed_retry_refusal(episode, now=None):
    """('max_retries', 0) or ('cooldown', seconds left) for a failed episode, else None."""
    retry_count = (episode or {}).get('retry_count', 0) or 0
    if retry_count >= MAX_EPISODE_RETRIES:
        return 'max_retries', 0
    updated_at = (episode or {}).get('updated_at')
    if updated_at and retry_count > 0:
        now = now or datetime.now(timezone.utc)
        cooldown = JIT_RETRY_COOLDOWN_SECONDS * (2 ** (retry_count - 1))
        elapsed = (now - parse_iso_datetime(updated_at)).total_seconds()
        if elapsed < cooldown:
            return 'cooldown', int(cooldown - elapsed)
    return None


def awaiting_approval(episode):
    return bool((episode or {}).get('approval_pending_at') and not (episode or {}).get('approved_at'))


def start_refusal(episode, *, published_exists, now=None):
    """Why a run or stream must not start for this episode row, or None when it may.

    Reasons: 'awaiting_approval', 'processed' (a published file exists),
    'permanently_failed', 'max_retries' and 'cooldown'.
    """
    if awaiting_approval(episode):
        return 'awaiting_approval'
    status = (episode or {}).get('status')
    if status == EpisodeStatus.PROCESSED and published_exists:
        return 'processed'
    if status == EpisodeStatus.PERMANENTLY_FAILED:
        return 'permanently_failed'
    if status in (EpisodeStatus.FAILED, EpisodeStatus.STREAMED):
        failed = failed_retry_refusal(episode, now)
        return failed[0] if failed else None
    return None
