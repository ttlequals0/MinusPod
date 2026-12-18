"""Scheduled SQLite database backups.

Writes a consistent snapshot of the podcast database to a configurable
destination on a cron schedule, modeled on the community-sync feature.
Two retention modes: overwrite (keepCount == 1, one fixed filename) and
rotate (keepCount > 1, timestamped filenames pruned to the last N).

Settings keys (in the `settings` table):

  - db_backup_enabled (bool, default false)
  - db_backup_cron    (str cron expression, default '30 3 * * *')
  - db_backup_dest    (absolute dir path; '' resolves to <data_dir>/backups)
  - db_backup_keep_count (int as string, default '1', clamped 1..365)
  - db_backup_last_run, db_backup_last_error, db_backup_last_summary
"""
from __future__ import annotations

import fcntl
import json
import logging
import os
import re
import secrets
import shutil
import stat
import tempfile
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from secrets_crypto import count_plaintext_secrets, count_stored_secrets
from utils.cron import is_due
from utils.db_backup import snapshot_database
from utils.paths import STATIC_UI_DIR
from utils.time import (
    parse_iso_utc as _parse_iso,
    utc_now as _utc_now,
    utc_now_iso,
)

logger = logging.getLogger('podcast.db_backup')

DEFAULT_CRON = '30 3 * * *'  # daily 03:30 UTC
FIXED_BACKUP_NAME = 'minuspod-backup.db'
TEMP_BACKUP_NAME = '.minuspod-backup.db.tmp'
ROTATED_NAME_RE = re.compile(r'^minuspod-backup-auto-\d{8}-\d{6}\.db$')
KEEP_COUNT_MIN, KEEP_COUNT_MAX = 1, 365
LOCK_FILENAME = '.db_backup.lock'
_LOCK_RETRY_ATTEMPTS = 5
_LOCK_RETRY_DELAY_SECONDS = 0.05
_lock_retry_sleep = time.sleep


class BackupInProgressError(Exception):
    """Raised when another backup already holds the lock."""


class BackupDestinationError(ValueError):
    """Raised when the configured destination fails validation."""


_APP_ROOT = Path(__file__).resolve().parent.parent


def served_directories(data_dir: str | Path) -> list[Path]:
    """Directories the app serves over HTTP, resolved; a database copy must never land in one."""
    data_root = Path(os.path.realpath(str(data_dir)))
    candidates = [
        data_root / 'podcasts',  # episode audio, artwork, transcripts, chapters, feed XML
        data_root / 'logs',  # per-episode run logs
        STATIC_UI_DIR,
        Path(__file__).resolve().parent / 'main_app' / 'static',  # Flask default /static
        _APP_ROOT / 'assets',  # replacement audio
        _APP_ROOT / 'assets_builtin',
    ]
    return [Path(os.path.realpath(str(c))) for c in candidates]


def validate_backup_dest(raw: Any, data_dir: str | Path) -> Path:
    """Resolve and validate a backup destination directory.

    Raises ValueError with a user-facing message on rejection. Normalizes with os.path.realpath before
    any filesystem check so collision checks and the CodeQL path-injection sink see the resolved path.
    """
    if not isinstance(raw, str):
        raise ValueError('destination must be a string')
    if len(raw) > 4096:
        raise ValueError('destination path is too long')

    data_root = os.path.realpath(str(data_dir))
    if raw == '':
        # Default destination: a data_dir subdirectory. Still runs the guards
        # below (the not-a-directory check matters if a file sits there).
        target = os.path.join(data_root, 'backups')
    else:
        if not os.path.isabs(raw):
            raise ValueError('destination must be an absolute path')
        target = raw

    resolved = os.path.realpath(target)
    if resolved == data_root:
        raise ValueError('destination must not be the data directory itself')
    if resolved == '/':
        raise ValueError('destination must not be the filesystem root')
    for served in served_directories(data_root):
        if Path(resolved) == served or served in Path(resolved).parents:
            raise ValueError(
                f'destination must not be inside a directory MinusPod serves over HTTP ({served.name})')
    if os.path.exists(resolved) and not os.path.isdir(resolved):
        raise ValueError('destination exists and is not a directory')
    return Path(resolved)


def _clamp_keep_count(raw: str | None) -> int:
    try:
        value = int(raw) if raw is not None else 1
    except (TypeError, ValueError):
        value = 1
    return max(KEEP_COUNT_MIN, min(KEEP_COUNT_MAX, value))


def _rotated_name(stamp: str) -> str:
    # 'auto' namespaces scheduler-rotated files apart from operator downloads
    # (GET /system/backup names those minuspod-backup-<ts>.db). Without it the
    # prune regex would match and delete a saved download in the dest dir.
    return f'minuspod-backup-auto-{stamp}.db'


_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW


def _list_dir(fd: int) -> list[str]:
    """Names in the directory pinned as `fd`; reopened for reading because `fd` may be O_PATH."""
    read_fd = os.open('.', os.O_RDONLY | os.O_DIRECTORY, dir_fd=fd)
    try:
        return os.listdir(read_fd)
    finally:
        os.close(read_fd)


def _exists_at(fd: int, name: str) -> bool:
    try:
        os.stat(name, dir_fd=fd, follow_symlinks=False)
    except FileNotFoundError:
        return False
    return True


def _next_rotated_name(dest_fd: int, now: datetime) -> str:
    """Return a non-colliding rotated backup name for `now` in the pinned directory.

    Two backups in the same UTC second would share a filename and the second os.replace would destroy
    the first snapshot, so step forward a second until the name is free (keepCount > 1 keeps distinct files).
    """
    for offset in range(60):
        stamp = (now + timedelta(seconds=offset)).strftime('%Y%m%d-%H%M%S')
        name = _rotated_name(stamp)
        if not _exists_at(dest_fd, name):
            return name
    # 60 taken names in a row is implausible; fall back to the base name.
    logger.warning('db_backup: rotation name space exhausted; base name will be overwritten')
    return _rotated_name(now.strftime('%Y%m%d-%H%M%S'))


def _prune_rotated(dest_fd: int, keep: int, keep_name: str | None = None) -> int:
    """Prune rotated backups down to `keep`; drop the fixed file in rotate mode / all rotated files in
    overwrite mode. `keep_name` (the file just written) is never pruned. Errors are logged, never raised."""
    pruned = 0
    names = _list_dir(dest_fd)
    if keep == 1:
        # Overwrite mode: no timestamped files should survive.
        stale = [n for n in names if ROTATED_NAME_RE.match(n)]
    else:
        # Rotate mode: keep the newest `keep` timestamped files; also remove a
        # leftover fixed file from a prior overwrite-mode run.
        rotated = sorted((n for n in names if ROTATED_NAME_RE.match(n)), reverse=True)
        stale = rotated[keep:]
        if FIXED_BACKUP_NAME in names:
            stale.append(FIXED_BACKUP_NAME)

    for name in stale:
        if name == keep_name:
            continue
        try:
            os.unlink(name, dir_fd=dest_fd)
            pruned += 1
        except OSError as e:
            logger.warning('db_backup: could not prune %s: %s', name, e)
    return pruned


def dest_writable(path: Path) -> bool:
    """Report whether a backup could be written under `path`.

    Matches mkdir(parents=True): an existing `path` must be a writable directory; otherwise the nearest
    existing ancestor must be one (mkdir would create the missing levels under it).
    """
    if path.exists():
        return path.is_dir() and os.access(path, os.W_OK)
    ancestor = path.parent
    while not ancestor.exists() and ancestor != ancestor.parent:
        ancestor = ancestor.parent
    return ancestor.is_dir() and os.access(ancestor, os.W_OK)


STALE_STAGING_SECONDS = 3600


def _remove_tree_at(fd: int) -> None:
    """Delete everything inside the directory held as `fd` without following symlinks."""
    for name in os.listdir(fd):
        info = os.stat(name, dir_fd=fd, follow_symlinks=False)
        if stat.S_ISDIR(info.st_mode):
            child_fd = os.open(name, _DIR_FLAGS, dir_fd=fd)
            try:
                _remove_tree_at(child_fd)
            finally:
                os.close(child_fd)
            os.rmdir(name, dir_fd=fd)
        else:
            os.unlink(name, dir_fd=fd)


def _sweep_stale_staging_dirs(dest_fd: int) -> None:
    """Remove old owned staging directories without blocking a new backup."""
    cutoff = time.time() - STALE_STAGING_SECONDS
    try:
        names = _list_dir(dest_fd)
    except OSError:
        logger.warning('db_backup: could not inspect leftover staging directories')
        return
    for name in names:
        if not name.startswith(STAGING_PREFIX):
            continue
        try:
            info = os.stat(name, dir_fd=dest_fd, follow_symlinks=False)
            if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
                continue
            stage_fd = os.open(name, _DIR_FLAGS, dir_fd=dest_fd)
            try:
                stage_info = os.fstat(stage_fd)
                if (stage_info.st_dev, stage_info.st_ino) != (info.st_dev, info.st_ino):
                    continue
                # Another instance may still be writing into this directory.
                with os.scandir(stage_fd) as children:
                    newest = max([stage_info.st_mtime, *(
                        child.stat(follow_symlinks=False).st_mtime for child in children)])
                if newest > cutoff:
                    continue
                _remove_tree_at(stage_fd)
            finally:
                os.close(stage_fd)
            os.rmdir(name, dir_fd=dest_fd)
        except OSError:
            logger.warning('db_backup: could not clean staging directory %s', name)
            continue
        logger.info('db_backup: removed stale staging directory %s', name)


_FD_ROOT = Path('/proc/self/fd')
STAGING_PREFIX = '.minuspod-backup-'
_COPY_CHUNK = 1024 * 1024


def _make_staging_dir(dest_fd: int) -> tuple[str, int]:
    """Create a private staging directory under the pinned destination using only fd-relative calls."""
    while True:
        name = f'{STAGING_PREFIX}{secrets.token_hex(6)}'
        try:
            os.mkdir(name, 0o700, dir_fd=dest_fd)
            break
        except FileExistsError:
            continue
    try:
        return name, os.open(name, _DIR_FLAGS, dir_fd=dest_fd)
    except BaseException:
        os.rmdir(name, dir_fd=dest_fd)
        raise


def _copy_into_dir(src: Path, dir_fd: int, name: str) -> None:
    """Copy `src` (no symlink follow) to a new 0600 file `name` in the directory `dir_fd`, then fsync."""
    src_fd = os.open(src, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        dst_fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=dir_fd)
        try:
            while chunk := os.read(src_fd, _COPY_CHUNK):
                view = memoryview(chunk)
                while view:
                    view = view[os.write(dst_fd, view):]
            os.fsync(dst_fd)
        finally:
            os.close(dst_fd)
    finally:
        os.close(src_fd)


def _ensure_dest_dir(dest: Path) -> int:
    """Pin the destination, creating missing directories privately without following symlinks."""
    flags = getattr(os, 'O_PATH', os.O_RDONLY) | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(dest.anchor, flags)
    try:
        for part in dest.parts[1:]:
            try:
                child_fd = os.open(part, flags, dir_fd=fd)
            except FileNotFoundError:
                try:
                    os.mkdir(part, 0o700, dir_fd=fd)
                except FileExistsError:
                    pass
                child_fd = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child_fd
        return fd
    except BaseException:
        os.close(fd)
        raise


_secret_state_logged = False


def _log_snapshot_secret_state(db, final, summary) -> None:
    """Log once per process what a snapshot exposes.

    Provider secrets are ciphertext whenever an encryption key exists (Database.set_secret
    encrypts on write), so a key is the safe case; the exposed case is a snapshot with none.
    """
    global _secret_state_logged
    if _secret_state_logged:
        logger.debug('db_backup: %s', summary)
        return
    _secret_state_logged = True
    try:
        plaintext = count_plaintext_secrets(db)
        stored = 0 if plaintext else count_stored_secrets(db)
    except Exception as e:
        logger.debug('db_backup: could not count plaintext secrets: %s', e)
        logger.info('db_backup: %s', summary)
        return
    # The counts stay out of the log lines: CodeQL classifies any value
    # returned by a secret-named helper as sensitive, count or not.
    if plaintext:
        logger.warning(
            'db_backup: snapshot at %s holds provider secrets in plaintext. '
            'Set MINUSPOD_MASTER_PASSPHRASE to encrypt them at rest; stored '
            'values migrate on the next write. %s',
            final, summary,
        )
    elif stored:
        logger.info(
            'db_backup: snapshot at %s has encrypted provider secrets. The '
            'key-derivation salt is inside the file, so keep the passphrase '
            '(or the generated key shown in the app) somewhere other than beside the backup. %s',
            final, summary,
        )
    else:
        logger.info(
            'db_backup: snapshot at %s contains no provider secrets. %s',
            final, summary,
        )


def _acquire_exclusive_lock(lock_fd) -> bool:
    """Take the lock without blocking, retrying briefly so a momentary shared probe does not refuse a backup."""
    for attempt in range(_LOCK_RETRY_ATTEMPTS + 1):
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except BlockingIOError:
            if attempt < _LOCK_RETRY_ATTEMPTS:
                _lock_retry_sleep(_LOCK_RETRY_DELAY_SECONDS)
    return False


def backup_in_progress(db) -> bool:
    """True when a backup holds the exclusive lock; probes share it so they never see each other."""
    try:
        with open(Path(db.data_dir) / LOCK_FILENAME, 'a') as lock_fd:
            try:
                fcntl.flock(lock_fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except BlockingIOError:
                return True
            fcntl.flock(lock_fd, fcntl.LOCK_UN)
    except OSError:
        return False
    return False


def stored_dest_problem(db) -> str | None:
    """Why the stored destination cannot be used (for example after an upgrade), else None."""
    try:
        validate_backup_dest(db.get_setting('db_backup_dest') or '', db.data_dir)
    except ValueError as e:
        return str(e)
    return None


def warn_if_dest_unusable(db) -> None:
    """Log one startup warning when backups are on but the stored destination is refused."""
    if not db.get_setting_bool('db_backup_enabled', default=False):
        return
    problem = stored_dest_problem(db)
    if problem:
        logger.warning('db_backup: scheduled backups will fail until the destination is changed: %s', problem)


def backup_now(db) -> dict[str, Any]:
    """Run a backup now regardless of schedule. Returns a summary dict.

    Stamps last_run right after acquiring the lock (community-sync convention: a persistently failing
    backup retries at the next cron fire, not every tick). On failure the error is recorded in the
    settings table and the exception re-raises for the caller.
    """
    lock_path = Path(db.data_dir) / LOCK_FILENAME
    lock_fd = open(lock_path, 'w')
    try:
        if not _acquire_exclusive_lock(lock_fd):
            # Expected control-flow signal for callers; the low-level lock
            # errno adds nothing they act on.
            raise BackupInProgressError('a backup is already in progress')

        # An unusable destination is recorded as the error and never stamps last_run.
        try:
            dest = validate_backup_dest(db.get_setting('db_backup_dest') or '', db.data_dir)
        except ValueError as e:
            db.set_setting('db_backup_last_error', str(e))
            logger.warning('db_backup: backup failed: %s', e)
            raise BackupDestinationError(str(e)) from e

        # Stamp last_run only once we hold the lock and a backup genuinely runs;
        # a contending caller must not consume the retry slot.
        db.set_setting('db_backup_last_run', utc_now_iso())

        start = time.monotonic()
        dest_fd = None
        stage_fd = None
        stage_name = None
        private_dir = None
        try:
            keep = _clamp_keep_count(db.get_setting('db_backup_keep_count'))
            dest_fd = _ensure_dest_dir(dest)
            by_path = not _FD_ROOT.is_dir()
            _sweep_stale_staging_dirs(dest_fd)
            stage_name, stage_fd = _make_staging_dir(dest_fd)
            stage_stat = os.fstat(stage_fd)
            if stage_stat.st_uid != os.geteuid() or stat.S_IMODE(stage_stat.st_mode) & 0o077:
                os.close(stage_fd)
                stage_fd = None
                os.rmdir(stage_name, dir_fd=dest_fd)
                stage_name = None
                raise ValueError('backup staging directory is not private')
            if by_path:
                # No /proc: SQLite never opens a path under the destination. It writes into a private dir
                # in the data dir (doubling transient space there), then the file is copied via stage_fd.
                private_dir = Path(tempfile.mkdtemp(prefix='.minuspod-snapshot-', dir=str(db.data_dir)))
                private_tmp = private_dir / TEMP_BACKUP_NAME
                snapshot_database(db, private_tmp, tighten_dir_perms=False)
                _copy_into_dir(private_tmp, stage_fd, TEMP_BACKUP_NAME)
            else:
                tmp = _FD_ROOT / str(stage_fd) / TEMP_BACKUP_NAME
                os.close(os.open(TEMP_BACKUP_NAME,
                                 os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                                 0o600, dir_fd=stage_fd))
                snapshot_database(db, tmp, tighten_dir_perms=False)

            if keep == 1:
                mode = 'overwrite'
                final_name = FIXED_BACKUP_NAME
            else:
                mode = 'rotate'
                final_name = _next_rotated_name(dest_fd, _utc_now())
            current_dest = os.stat(dest, follow_symlinks=False)
            opened_dest = os.fstat(dest_fd)
            if (current_dest.st_dev, current_dest.st_ino) != (opened_dest.st_dev, opened_dest.st_ino):
                raise ValueError('backup destination changed during snapshot')
            os.replace(TEMP_BACKUP_NAME, final_name, src_dir_fd=stage_fd, dst_dir_fd=dest_fd)
            final = dest / final_name
            size_bytes = os.stat(final_name, dir_fd=dest_fd, follow_symlinks=False).st_size
            pruned = _prune_rotated(dest_fd, keep, keep_name=final_name)
        except Exception as e:
            db.set_setting('db_backup_last_error', str(e))
            logger.warning('db_backup: backup failed: %s', e)
            raise
        finally:
            if private_dir is not None:
                shutil.rmtree(private_dir, ignore_errors=True)
            if stage_fd is not None:
                try:
                    for name in os.listdir(stage_fd):
                        os.unlink(name, dir_fd=stage_fd)
                except OSError:
                    logger.warning('db_backup: could not remove a staged backup file')
            if dest_fd is not None and stage_name is not None:
                try:
                    os.rmdir(stage_name, dir_fd=dest_fd)
                except OSError:
                    logger.warning('db_backup: could not remove the backup staging directory')
            for fd in (stage_fd, dest_fd):
                if fd is not None:
                    try:
                        os.close(fd)
                    except OSError:
                        logger.warning('db_backup: could not close a backup directory descriptor')

        summary = {
            'path': str(final),
            'sizeBytes': size_bytes,
            'durationMs': int((time.monotonic() - start) * 1000),
            'mode': mode,
            'keepCount': keep,
            'prunedCount': pruned,
            'finishedAt': utc_now_iso(),
        }
        db.set_setting('db_backup_last_error', '')
        db.set_setting('db_backup_last_summary', json.dumps(summary))
        _log_snapshot_secret_state(db, final, summary)
        return summary
    finally:
        lock_fd.close()


def db_backup_tick(db, force: bool = False) -> dict[str, Any] | None:
    """Run a backup if due (or forced). Returns the summary dict, or None."""
    enabled = db.get_setting_bool('db_backup_enabled', default=False)
    if not enabled and not force:
        return None

    cron = db.get_setting('db_backup_cron') or DEFAULT_CRON
    last_run = _parse_iso(db.get_setting('db_backup_last_run'))
    now = _utc_now()

    if not force and last_run is not None and not is_due(cron, last_run, now):
        return None

    try:
        return backup_now(db)
    except BackupInProgressError:
        # Another backup genuinely runs and stamped last_run itself; skip
        # quietly and do not stamp last_error (nothing failed).
        logger.info('db_backup: skipped, another backup is in progress')
        return None
    except Exception:
        # backup_now already logged + stamped settings.
        return None
