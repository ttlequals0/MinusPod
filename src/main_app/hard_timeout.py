"""Enforce the processing hard timeout on runs whose thread never reaches a cancel check."""

import logging
import sys
import threading
import time
import traceback

import processing_timeouts
import run_context
from cancel import ProcessingHardTimeout
from processing_queue import ProcessingQueue
from utils import subprocess_registry

from main_app.pipeline import failure
from main_app.pipeline.shared import db, status_service
from utils.constants import CANCELED_ERROR_MESSAGE, EpisodeStatus

logger = logging.getLogger('podcast.audio')

# Time a run gets to stop on its own after its children are killed, before its slot is taken back.
HARD_TIMEOUT_GRACE_SECONDS = 120
ENFORCE_PERIOD_SECONDS = 15.0
STACK_FRAMES = 6

_lock = threading.Lock()
_last_pass = float('-inf')
_signalled: set[str] = set()
# Cancel-requested runs whose children were already killed, so a cancel from another worker is acted on once.
_cancel_killed: set[str] = set()
# Runs whose slot was taken back while their thread lives: (slug, episode_id) -> thread.
_orphans: dict[tuple[str, str], threading.Thread] = {}


def reset() -> None:
    global _last_pass
    with _lock:
        _last_pass = float('-inf')
        _signalled.clear()
        _cancel_killed.clear()
        _orphans.clear()


def has_live_orphan(slug: str, episode_id: str) -> bool:
    """True while a force-released run of this episode still has a live thread.

    Its per-episode writes (transcript, markers, retained original) could race a new run.
    """
    with _lock:
        thread = _orphans.get((slug, episode_id))
        if thread is not None and not thread.is_alive():
            del _orphans[(slug, episode_id)]
            return False
        return thread is not None


def enforce_if_due() -> None:
    """Run one enforcement pass at most every ENFORCE_PERIOD_SECONDS; never raises."""
    global _last_pass
    now = time.monotonic()
    with _lock:
        if now - _last_pass < ENFORCE_PERIOD_SECONDS:
            return
        _last_pass = now
    try:
        enforce_hard_timeouts()
    except Exception as exc:
        logger.warning("Hard timeout enforcement failed: %s", exc)


def _stack_of(thread: threading.Thread | None) -> str:
    frame = sys._current_frames().get(getattr(thread, 'ident', None))
    if frame is None:
        return 'no live thread'
    lines = [f"{f.filename.rsplit('/', 1)[-1]}:{f.lineno} {f.name}"
             for f in traceback.extract_stack(frame)[-STACK_FRAMES:]]
    return ' <- '.join(reversed(lines))


def enforce_hard_timeouts() -> int:
    """Kill the children of cancelled runs, and of runs past the hard timeout, then take back slots held after the grace.

    Returns how many runs were force-released.
    """
    queue = ProcessingQueue()
    runs = queue.owned_running_runs()
    if runs is None:
        return 0
    limit = processing_timeouts.get_hard_timeout()
    with _lock:
        live = {r['run_id'] for r in runs}
        _signalled.intersection_update(live)
        _cancel_killed.intersection_update(live)
    released = 0
    for row in runs:
        _kill_cancelled_children(row)
        ctx = run_context.find_run(row['run_id'])
        age = time.monotonic() - ctx.started_at if ctx is not None else row['age']
        if age < limit:
            continue
        run_id = row['run_id']
        with _lock:
            first = run_id not in _signalled
            _signalled.add(run_id)
        if first:
            killed = subprocess_registry.terminate_run(run_id)
            logger.warning("[%s:%s] Run is %.0fs old, past the %ss hard timeout; stopped %d child process(es)",
                           row['slug'], row['episode_id'], age, limit, killed)
        if age >= limit + HARD_TIMEOUT_GRACE_SECONDS:
            released += _force_release(queue, row, ctx, age, limit)
    return released


def _kill_cancelled_children(row: dict) -> None:
    """Kill the children of a run cancelled through another worker, once; its own thread sees the cancel only at its next check."""
    if row['state'] != 'cancel_requested':
        return
    with _lock:
        if row['run_id'] in _cancel_killed:
            return
        _cancel_killed.add(row['run_id'])
    killed = subprocess_registry.terminate_run(row['run_id'])
    logger.info("[%s:%s] Cancel requested; stopped %d child process(es)", row['slug'], row['episode_id'], killed)


def _force_release(queue: ProcessingQueue, row: dict, ctx, age: float, limit: int) -> int:
    run_id, slug, episode_id = row['run_id'], row['slug'], row['episode_id']
    cancelled = row['state'] == 'cancel_requested'
    thread = ctx.thread if ctx is not None else None
    logger.error(
        "[%s:%s] Run %s is still running at run age %.0fs, %ss past the %ss hard timeout; releasing its "
        "slot. The thread cannot be stopped and stays blocked at: %s. This episode cannot be retried "
        "until that thread exits or the process restarts.",
        slug, episode_id, run_id, age, HARD_TIMEOUT_GRACE_SECONDS, limit, _stack_of(thread))
    if ctx is not None:
        ctx.disarm_deadline()
        if thread is not None and thread.is_alive():
            with _lock:
                _orphans[(slug, episode_id)] = thread
    try:
        if cancelled:
            _record_cancel(row)
        else:
            _record_failure(row, ctx, age, limit)
    except Exception as exc:
        logger.error("[%s:%s] Could not record the hard timeout %s: %s", slug, episode_id,
                     'cancel' if cancelled else 'failure', exc)
    return 1 if queue.release(run_id, terminal_state='interrupted') else 0


def _record_cancel(row: dict) -> None:
    """Leave the episode as a completed cancel does; the stuck thread's files are not touched."""
    slug, episode_id = row['slug'], row['episode_id']
    db.clear_leaked_transaction(logger, 'hard timeout enforcement')
    episode = db.get_episode(slug, episode_id) or {}
    # A run that already published is left alone, as in the cancel handler.
    if episode.get('status') == EpisodeStatus.PROCESSING.value:
        db.upsert_episode(slug, episode_id, status=EpisodeStatus.PENDING.value,
                          error_message=CANCELED_ERROR_MESSAGE, rate_limited_since=None)
    status_service.complete_job(slug, episode_id, run_id=row['run_id'])


def _record_failure(row: dict, ctx, age: float, limit: int) -> None:
    """Record the failure as the run's own thread would, while the run still holds its slot."""
    slug, episode_id = row['slug'], row['episode_id']
    episode = db.get_episode(slug, episode_id)
    podcast = db.get_podcast_by_slug(slug) or {}
    error = ProcessingHardTimeout(limit)
    db.clear_leaked_transaction(logger, 'hard timeout enforcement')
    args = (slug, episode_id, (episode or {}).get('title') or 'Unknown',
            podcast.get('title') or slug, episode, error, time.time() - age)
    if ctx is None:
        failure._handle_processing_failure(*args, release_gpu=False)
        return
    with run_context.bound_to(ctx):
        failure._handle_processing_failure(*args, release_gpu=False)
