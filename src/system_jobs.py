"""Registry and run state of the periodic background jobs, shown and triggered through the API."""
import json
import logging
import threading
from contextlib import contextmanager

from database.error_text import redact_error
from tools.reviewer_calibration import CALIBRATION_AGREEMENT_THRESHOLD
from utils.time import utc_now_iso

logger = logging.getLogger('podcast.system_jobs')

STATE_SETTING = 'system_jobs_state'
REQUEST_PREFIX = 'job_run_requested:'
CALIBRATION_JOB = 'reviewer_calibration'
CALIBRATION_SETTING = 'reviewer_calibration_last'
DETAIL_MAX = 300

# name -> (description, triggerable)
JOBS = {
    'stuck_processing_reset': ('Resets episodes left in processing by a crashed worker.', True),
    'failed_queue_retry': ('Re-queues failed queue rows that are still under the retry limit.', True),
    'queue_hygiene': ('Resets orphaned queue rows and clears completed and expired failed rows.', False),
    'requested_delete_sweep': ('Completes episode deletes that were requested while the episode was busy.', False),
    'orphan_directory_sweep': ('Removes feed directories whose feed no longer exists.', False),
    'offline_queue': ('Expires deferred episodes and re-queues them once their service is reachable.', False),
    'rate_limit_hold': ('Reaps expired LLM rate limit holds and resumes the queue.', False),
    'sponsorblock_watch': ('Checks watched YouTube videos for new SponsorBlock segments.', False),
    'youtube_metadata_backfill': ('Fills missing YouTube episode descriptions and publish times.', True),
    'community_outbox_drain': ('Sends queued community pattern submissions and votes.', True),
    'geo_lookup': ('Looks up the location of recent download addresses.', False),
    'deferred_upgrade_steps': ('Finishes data upgrade steps that startup left pending.', False),
    'stream_settle': ('Hands waiting streams that nobody listens to over to the normal queue.', False),
    'stream_file_sweep': ('Removes stream preview files that are no longer served.', False),
    CALIBRATION_JOB: ('Self-tests the review model against a fixed set of cases.', True),
}
# Triggers handed to the background leader; the calibration runs in the answering worker.
LEADER_JOBS = tuple(name for name, (_, triggerable) in JOBS.items()
                    if triggerable and name != CALIBRATION_JOB)

_LOCK = threading.Lock()
_STATE: dict[str, dict] = {}
_dirty = False


def record_run(name: str, ok: bool, detail: str | None = None) -> None:
    """Note a run in memory only; flush writes it."""
    entry = {'lastRunAt': utc_now_iso(), 'lastOk': bool(ok),
             'lastDetail': redact_error(detail, DETAIL_MAX) if detail else None}
    global _dirty
    with _LOCK:
        _STATE[name] = entry
        _dirty = True


class _Run:
    detail: str | None = None


@contextmanager
def track(name: str):
    """Record the wrapped call as one run; an exception is noted and re-raised."""
    run = _Run()
    try:
        yield run
    except Exception as e:
        record_run(name, False, f'{type(e).__name__}: {e}')
        raise
    record_run(name, True, run.detail)


def _stored(db) -> dict:
    state = db.get_json_setting(STATE_SETTING, {})
    for run in state.values():
        if isinstance(run, dict) and run.get('lastDetail'):
            run['lastDetail'] = redact_error(run['lastDetail'], DETAIL_MAX)
    return state


def flush(db) -> None:
    """Merge newly recorded runs atomically into the state setting, keeping newer runs per job."""
    global _dirty
    with _LOCK:
        if not _dirty:
            return
        pending = dict(_STATE)
        _STATE.clear()
        _dirty = False

    def merge(raw):
        try:
            current = json.loads(raw) if raw else {}
        except ValueError:
            current = {}
        merged = dict(current) if isinstance(current, dict) else {}
        for name, entry in pending.items():
            existing = merged.get(name)
            if not isinstance(existing, dict) or (entry.get('lastRunAt') or '') >= (existing.get('lastRunAt') or ''):
                merged[name] = entry
        return json.dumps(merged)

    try:
        db.merge_setting(STATE_SETTING, merge)
    except Exception:
        with _LOCK:
            for name, entry in pending.items():
                if name not in _STATE:
                    _STATE[name] = entry
            _dirty = True
        raise


def read_state(db) -> dict:
    """name -> {lastRunAt, lastOk, lastDetail} as last flushed."""
    return _stored(db)


def request_run(db, name: str) -> None:
    """Ask the background leader to run a job; a request already pending is left as it is."""
    db.get_or_create_setting(f'{REQUEST_PREFIX}{name}', utc_now_iso(), is_default=False)


def take_requested(db) -> list[str]:
    """Pop the runs a web worker handed to the background leader."""
    keys = [f'{REQUEST_PREFIX}{name}' for name in LEADER_JOBS]
    query = f"SELECT key FROM settings WHERE key IN ({','.join('?' * len(keys))})"  # noqa: S608
    if not db.get_connection().execute(query, keys).fetchall():
        return []
    with db.transaction(immediate=True) as conn:
        found = {row['key'] for row in conn.execute(query, keys).fetchall()}
        conn.executemany('DELETE FROM settings WHERE key = ?', [(key,) for key in found])
    return [name for name, key in zip(LEADER_JOBS, keys, strict=True) if key in found]


def _calibration_state(db) -> dict:
    last = db.get_json_setting(CALIBRATION_SETTING)
    if last is None:
        return {}
    agreement = last.get('agreement')
    if last.get('error'):
        ok, detail = False, redact_error(last['error'], DETAIL_MAX)
    elif isinstance(agreement, (int, float)) and not isinstance(agreement, bool):
        ok = agreement >= CALIBRATION_AGREEMENT_THRESHOLD
        detail = f'agreement {agreement:.3f}'
        cases = last.get('cases')
        if isinstance(cases, list) and cases:
            detail = f"{sum(1 for c in cases if c.get('agree'))} of {len(cases)} cases agreed, {detail}"
    else:
        ok, detail = False, None
    return {'lastRunAt': last.get('ran_at'), 'lastOk': ok, 'lastDetail': detail}


def jobs_status(db) -> list[dict]:
    """The status payload: every registered job with its last run and any pending request."""
    state = read_state(db)
    requested = db.settings_with_prefix(REQUEST_PREFIX)
    jobs = []
    for name, (description, triggerable) in JOBS.items():
        run = _calibration_state(db) if name == CALIBRATION_JOB else state.get(name, {})
        jobs.append({
            'name': name,
            'description': description,
            'triggerable': triggerable,
            'lastRunAt': run.get('lastRunAt'),
            'lastOk': run.get('lastOk'),
            'lastDetail': run.get('lastDetail'),
            'requestedAt': requested.get(f'{REQUEST_PREFIX}{name}') if name in LEADER_JOBS else None,
        })
    return jobs
