"""Rolling the oldest listening sessions into monthly rows, with an archive file written first."""
import fcntl
import json
import logging
import os
import shutil
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

from database.client_settings import client_limit
from utils.app_version import APP_VERSION
from utils.time import now_ms

logger = logging.getLogger('podcast.client')

ROLLUP_BATCH_MAX = 50_000
ARCHIVE_DIR = 'session-archive'
_KEEP_PER_ROLL = 1000  # a roll leaves at least this much room below the limit
ROLLUP_LOCK_WAIT = 2.0  # seconds a roll waits for the profile's archive lock before it skips the round
REMOVE_LOCK_WAIT = 30.0  # seconds a removal waits; a file it cannot remove is reported as left behind


def archive_dir(data_dir: Path, profile_id: int) -> Path:
    return Path(data_dir) / ARCHIVE_DIR / str(profile_id)


@contextmanager
def archive_lock(data_dir: Path, profile_id: int, wait: float):
    """Hold the profile's cross-process archive lock (a lock file in the data folder); yields False when not taken in `wait` seconds."""
    fd = os.open(Path(data_dir) / f'.session-archive-{profile_id}.lock', os.O_CREAT | os.O_RDWR, 0o600)
    held = False
    try:
        deadline = time.monotonic() + wait
        while not held:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                held = True
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    break
                time.sleep(0.05)
        yield held
    finally:
        if held:
            fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def export_session(row) -> dict:
    """A stored session row as a session of the import format."""
    out = {
        'sourceId': row['session_id'], 'showSourceId': row['show_key'],
        'episodeSourceId': f"{row['show_key']}/{row['episode_id']}", 'startedAt': row['started_at'],
        'utcOffsetMinutes': row['utc_offset_minutes'], 'wallSeconds': row['wall_seconds'],
        'fromPositionSeconds': row['from_position'], 'toPositionSeconds': row['to_position'],
        'speed': row['speed'], 'skippedSeconds': row['skipped_seconds'], 'deviceId': row['device_id'],
        'slug': row['slug'], 'episodeId': row['episode_id'], 'mediaVersion': row['media_version'],
        'audio': row['audio'], 'trimSavedSeconds': row['trim_saved_seconds'],
        'adSecondsSaved': row['ad_seconds_saved'], 'endReason': row['end_reason'],
        'title': row['episode_title'], 'showTitle': row['show_title'],
    }
    for key, column in (('originalFromPositionSeconds', 'original_from'), ('originalToPositionSeconds', 'original_to')):
        if row[column] is not None:
            out[key] = row[column]
    return out


def _write_atomic(path: Path, document: dict) -> None:
    """Write the file beside its final name, flush it to disk, rename it, then flush the folder."""
    tmp = path.with_name(f'{path.name}.{uuid.uuid4().hex}.tmp')
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, 'w', encoding='utf-8') as handle:
            json.dump(document, handle, ensure_ascii=False, separators=(',', ':'))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    folder = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(folder)
    finally:
        os.close(folder)


def archive_path(data_dir: Path, profile_id: int, rows) -> Path:
    first = rows[0]
    return archive_dir(data_dir, profile_id) / f"sessions-{first['started_at']}-{len(rows)}-{first['session_id'][:8]}.json"


def archive_sessions(data_dir: Path, profile: dict, rows) -> Path:
    """Write the sessions to the profile's archive in the import format; the name depends only on the batch."""
    titles: dict[str, str | None] = {}
    for row in rows:
        titles[row['show_key']] = row['show_title'] or titles.get(row['show_key'])
    document = {
        'format': 'minuspod-import', 'version': 1,
        'source': {'app': 'minuspod', 'appVersion': APP_VERSION, 'exportedAt': now_ms()},
        'profile': {'username': profile['username']},
        'shows': [{'sourceId': key, 'title': title or key} for key, title in titles.items()],
        'sessions': [export_session(row) for row in rows],
    }
    path = archive_path(data_dir, profile['id'], rows)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    _write_atomic(path, document)
    return path


def remove_show_from_archive(data_dir: Path, profile_id: int, show_key: str) -> int:
    """Drop one show's sessions from every archive file of the profile; return how many were removed."""
    removed = 0
    with archive_lock(data_dir, profile_id, REMOVE_LOCK_WAIT) as held:
        if not held:
            raise TimeoutError('The session archive is busy')
        for path in sorted(archive_dir(data_dir, profile_id).glob('sessions-*.json')):
            document = json.loads(path.read_text(encoding='utf-8'))
            kept = [s for s in document['sessions'] if s['showSourceId'] != show_key]
            if len(kept) == len(document['sessions']):
                continue
            removed += len(document['sessions']) - len(kept)
            if not kept:
                path.unlink()
                continue
            _write_atomic(path, {**document, 'sessions': kept,
                                 'shows': [s for s in document['shows'] if s['sourceId'] != show_key]})
    return removed


def remove_archive(data_dir: Path, profile_id: int) -> bool:
    """Delete every archive file of the profile; True when something could not be removed."""
    failures: list[str] = []

    def note(_function, _path, error):
        if not isinstance(error, FileNotFoundError):
            failures.append(type(error).__name__)

    with archive_lock(data_dir, profile_id, REMOVE_LOCK_WAIT) as held:
        if held:
            shutil.rmtree(archive_dir(data_dir, profile_id), onexc=note)
        else:
            failures.append('LockBusy')
    if failures:
        logger.warning('Could not remove every session archive file of profile %s (%s)', profile_id,
                       ', '.join(sorted(set(failures))))
    return bool(failures)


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
