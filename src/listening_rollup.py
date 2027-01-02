"""Rolling the oldest listening sessions into monthly rows, with an archive file written first."""
import logging
from pathlib import Path

from database.client_settings import client_limit
from session_archive import archive_lock, archive_path, archive_sessions

logger = logging.getLogger('podcast.client')

ROLLUP_BATCH_MAX = 50_000
_KEEP_PER_ROLL = 1000  # a roll leaves at least this much room below the limit
ROLLUP_LOCK_WAIT = 2.0  # seconds a roll waits for the profile's archive lock before it skips the round


def _discard(path: Path) -> None:
    """Delete an archive file that no database change backs, and its folder when that is empty."""
    path.unlink(missing_ok=True)
    try:
        path.parent.rmdir()
    except OSError:
        pass  # other archive files remain


def _roll_batch(db, profile: dict, rows) -> int:
    """Archive and fold one batch; a batch whose sessions are gone (cleared while waiting) writes nothing to the database."""
    ids = [r['session_id'] for r in rows]
    path = archive_path(db.data_dir, profile['id'], rows)
    fresh = not path.exists()
    written = archive_sessions(db.data_dir, profile, rows)
    with db.transaction(immediate=True) as tx:
        stale = db.listening_stored_session_count(tx, ids, profile_id=profile['id']) != len(ids)
        done = 0 if stale else db.listening_roll_up(tx, ids, profile_id=profile['id'])
    # Under the lock a file this attempt created backs no database change; a finished file is never touched.
    if stale and fresh:
        _discard(written)
    return -1 if stale else done


def roll_up_if_needed(db, profile_id: int) -> int:
    """Archive and roll up the oldest sessions when the profile is over its limit; never raises."""
    rolled = 0
    try:
        limit = client_limit(db, 'sessionsPerProfile')
        conn = db.get_connection()
        if db.listening_session_count(conn, profile_id=profile_id) <= limit:
            return 0
        with archive_lock(db.data_dir, profile_id, ROLLUP_LOCK_WAIT) as held:
            if not held:
                return 0
            count = db.listening_session_count(conn, profile_id=profile_id)
            target = max(0, limit - max(limit // 10, _KEEP_PER_ROLL))
            profile = db.get_profile(profile_id)
            while count > target and profile is not None:
                rows = db.listening_oldest_sessions(conn, min(count - target, ROLLUP_BATCH_MAX), profile_id=profile_id)
                if not rows:
                    break
                done = _roll_batch(db, profile, rows)
                if done <= 0:
                    break
                rolled += done
                count = db.listening_session_count(conn, profile_id=profile_id)
    except Exception:
        logger.exception('Rolling up listening sessions failed for profile %s', profile_id)
    return rolled
