"""Snapshots of the community pattern rows and the rollback that restores them."""
import base64
import json
import logging
import zlib

from config import COMMUNITY_SNAPSHOTS_KEEP_MAX, SETTING_CONSTRAINTS
from database.fingerprint_cleanup import PATTERN_DEPENDENT_TABLES, delete_pattern_dependents_in
from utils.community_tags import (
    DEFAULT_SERVER_URL, DISABLED_CATEGORY_FILTERED, DISABLED_LANGUAGE_FILTERED, DISABLED_TIER_UNPLACEABLE,
    PATTERN_SOURCE_COMMUNITY, SERVER_CHANGED_KEY, SERVER_URL_KEY, server_origin,
)
from utils.markers import positive_duration
from utils.pattern_catalog import invalidate_pattern_catalog_scope
from utils.sql import chunked
from utils.time import utc_now_iso

logger = logging.getLogger(__name__)

CURSOR_SETTING = 'community_sync_cursor'
KEEP_SETTING = 'community_snapshots_keep'
# Stored for a snapshot taken mid-switch: its rows match no single server, so it never restores.
MIXED_ORIGIN = ''
# Columns the operator's own use changes; a rollback undoes the server's changes, not these.
OPERATOR_COLUMNS = (
    'protected_from_sync', 'is_active', 'disabled_at', 'disabled_reason',
    'confirmation_count', 'false_positive_count', 'last_matched_at', 'avg_duration', 'duration_samples',
    'cleanup_reviewed_at', 'cleanup_reviewed_hash', 'cleanup_stats_reviewed', 'audio_removed',
    'community_vote', 'community_vote_reason', 'community_vote_at', 'community_submitted_at',
    'community_submit_result', 'community_variant_id',
)
# The sync also writes the enabled group through disable_for_sync / reenable_for_sync with these reasons.
SYNC_DISABLE_REASONS = (DISABLED_CATEGORY_FILTERED, DISABLED_TIER_UNPLACEABLE, DISABLED_LANGUAGE_FILTERED)
ENABLED_GROUP = ('is_active', 'disabled_at', 'disabled_reason')


def _without_bad_duration(row: dict) -> dict:
    """Copy of an old row whose zero, negative or infinite avg_duration is cleared along with its samples."""
    if 'avg_duration' not in row or positive_duration(row['avg_duration']) is not None:
        return dict(row)
    return {**row, 'avg_duration': None, 'duration_samples': 0}


class SnapshotServerMismatch(Exception):
    """The snapshot's rows came from a different AdSieve server than the one configured now."""


def _switch_pending(conn) -> bool:
    """A server switch awaits its first full sync, so the rows are still the old server's."""
    return conn.execute(
        "SELECT 1 FROM settings WHERE key = ? AND value = '1'", (SERVER_CHANGED_KEY,)).fetchone() is not None


def _configured_origin(conn) -> str:
    """Read on the transaction's connection so it sees the same state as the rows being snapshotted or restored."""
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (SERVER_URL_KEY,)).fetchone()
    return server_origin((row and row['value']) or DEFAULT_SERVER_URL)


def _restorable(conn, origin: str | None) -> bool:
    """A snapshot from before origins were recorded (None) restores unless a switch is pending."""
    if origin is None:
        return not _switch_pending(conn)
    return origin == _configured_origin(conn)


def _pack_dependents(conn) -> bytes:
    """zlib JSON of the dependent rows of every community pattern; blobs as base64."""
    out = {}
    for table in PATTERN_DEPENDENT_TABLES:
        rows = []
        for row in conn.execute(
                f"SELECT * FROM {table} WHERE pattern_id IN "  # noqa: S608
                "(SELECT id FROM ad_patterns WHERE source = ?)", (PATTERN_SOURCE_COMMUNITY,)):
            rows.append({k: (base64.b64encode(v).decode('ascii') if isinstance(v, bytes) else v)
                         for k, v in dict(row).items()})
        out[table] = rows
    return zlib.compress(json.dumps(out).encode('utf-8'))


def _pack_rows(rows: list[dict]) -> bytes:
    return zlib.compress(json.dumps(rows).encode('utf-8'))


def _unpack_dependents(blob) -> dict:
    if not blob:
        return {}
    data = json.loads(zlib.decompress(blob))
    for rows in data.values():
        for row in rows:
            if isinstance(row.get('fingerprint'), str):
                row['fingerprint'] = base64.b64decode(row['fingerprint'])
    return data


class CommunitySnapshotMixin:
    """Take, list and restore community_pattern_snapshots."""

    def take_community_snapshot(self, conn) -> int:
        """Copy the community rows on conn's open transaction and prune old snapshots; no commit."""
        rows = [dict(r) for r in conn.execute(
            "SELECT * FROM ad_patterns WHERE source = ? ORDER BY id", (PATTERN_SOURCE_COMMUNITY,))]
        cursor = conn.execute("SELECT value FROM settings WHERE key = ?", (CURSOR_SETTING,)).fetchone()
        origin = MIXED_ORIGIN if _switch_pending(conn) else _configured_origin(conn)
        snapshot_id = conn.execute(
            "INSERT INTO community_pattern_snapshots "
            "(taken_at, cursor, pattern_count, rows_z, dependents_z, server_origin) VALUES (?, ?, ?, ?, ?, ?)",
            (utc_now_iso(), cursor['value'] if cursor else None, len(rows), _pack_rows(rows),
             _pack_dependents(conn), origin)).lastrowid
        self._prune_community_snapshots(conn)
        return snapshot_id

    @staticmethod
    def _snapshots_keep(conn) -> int:
        """Stored keep count, or the default when the row is missing or out of range."""
        row = conn.execute("SELECT value FROM settings WHERE key = ?", (KEEP_SETTING,)).fetchone()
        if row and SETTING_CONSTRAINTS[KEEP_SETTING].stored_valid(row['value']):
            return int(row['value'])
        return COMMUNITY_SNAPSHOTS_KEEP_MAX

    def _prune_community_snapshots(self, conn) -> None:
        conn.execute(
            "DELETE FROM community_pattern_snapshots WHERE id NOT IN "
            "(SELECT id FROM community_pattern_snapshots ORDER BY id DESC LIMIT ?)", (self._snapshots_keep(conn),))

    def prune_community_snapshots(self) -> None:
        """Drop copies beyond the keep count on this thread's connection, joining any open settings transaction."""
        self._prune_community_snapshots(self.get_connection())

    def community_snapshots_keep(self) -> int:
        return self._snapshots_keep(self.get_connection())

    def set_community_snapshots_keep(self, keep: int) -> None:
        """Save the keep count and drop the extra oldest copies in the same transaction."""
        with self.transaction() as conn:
            self._upsert_setting(conn, KEEP_SETTING, str(keep), False)
            self._prune_community_snapshots(conn)

    def _before_community_write(self, conn) -> None:
        """Inside a sync guard, snapshot the community rows before the sync's first write (again if that one rolled back)."""
        state = getattr(self._local, 'community_guard', None)
        if state is None:
            return
        taken = state['snapshot_id']
        if taken is None or not conn.execute(
                "SELECT 1 FROM community_pattern_snapshots WHERE id = ?", (taken,)).fetchone():
            state['snapshot_id'] = self.take_community_snapshot(conn)

    def list_community_snapshots(self) -> list[dict]:
        """Newest first: id, taken_at, pattern_count, cursor, server_origin (None before origins were recorded)."""
        cursor = self.get_connection().execute(
            "SELECT id, taken_at, pattern_count, cursor, server_origin FROM community_pattern_snapshots ORDER BY id DESC")
        return [dict(r) for r in cursor.fetchall()]

    def restore_community_snapshot(self, snapshot_id: int) -> dict | None:
        """Roll the community rows back to a snapshot; None when missing; raises SnapshotServerMismatch for another server or a mid-switch snapshot."""
        invalidate_pattern_catalog_scope()
        counts = {'restored': 0, 'reinserted': 0, 'reinsertedNewId': 0, 'removed': 0, 'skippedProtected': 0}
        with self.community_sync_guard():
            with self.transaction(immediate=True) as conn:
                snap = conn.execute(
                    "SELECT taken_at, cursor, rows_z, dependents_z, server_origin FROM community_pattern_snapshots "
                    "WHERE id = ?", (snapshot_id,)).fetchone()
                if snap is None:
                    return None
                if not _restorable(conn, snap['server_origin']):
                    raise SnapshotServerMismatch(snap['server_origin'])
                self.bump_pattern_generation()
                wanted = json.loads(zlib.decompress(snap['rows_z']))
                current = {r['id']: dict(r) for r in conn.execute(
                    "SELECT * FROM ad_patterns WHERE source = ?", (PATTERN_SOURCE_COMMUNITY,))}
                by_cid = {r['community_id']: r for r in current.values() if r['community_id']}
                protected = {r['id'] for r in current.values() if r['protected_from_sync']}
                sponsor_ids = {r['id'] for r in conn.execute('SELECT id FROM known_sponsors')}
                kept = set()
                in_place = []
                final_ids = {}
                for old in wanted:
                    live = by_cid.get(old['community_id']) if old['community_id'] else current.get(old['id'])
                    if live is not None and live['community_id'] != old['community_id']:
                        live = None
                    if live is None:
                        final_ids[old['id']] = self._reinsert_community_row(conn, old, counts, sponsor_ids)
                        continue
                    final_ids[old['id']] = live['id']
                    kept.add(live['id'])
                    if live['protected_from_sync']:
                        counts['skippedProtected'] += 1
                        continue
                    self._restore_community_row(conn, live, old, sponsor_ids)
                    in_place.append(live['id'])
                    counts['restored'] += 1
                doomed = []
                for row_id, live in current.items():
                    if row_id in kept:
                        continue
                    if live['protected_from_sync']:
                        counts['skippedProtected'] += 1
                    else:
                        doomed.append(row_id)
                for chunk in chunked(doomed):
                    marks = ', '.join('?' * len(chunk))
                    delete_pattern_dependents_in(
                        conn, f"(SELECT id FROM ad_patterns WHERE id IN ({marks}) AND source = 'community')",  # noqa: S608
                        chunk)
                    counts['removed'] += conn.execute(
                        f"DELETE FROM ad_patterns WHERE id IN ({marks}) AND source = 'community'",  # noqa: S608
                        chunk).rowcount
                for chunk in chunked(in_place):
                    marks = ', '.join('?' * len(chunk))
                    delete_pattern_dependents_in(conn, f"({marks})", chunk)
                self._restore_dependents(conn, _unpack_dependents(snap['dependents_z']), final_ids,
                                         protected, snap['taken_at'])
                self._upsert_setting(conn, CURSOR_SETTING, snap['cursor'] or '', False)
        return counts

    @staticmethod
    def _restore_community_row(conn, live: dict, old: dict, sponsor_ids: set) -> None:
        """Put the server-side columns back in place; the id and operator columns stay as they are.

        The enabled group is restored too when a sync set it, on either side.
        """
        row_id = live['id']
        skip = set(OPERATOR_COLUMNS) | {'id', 'source'}
        manually_disabled = not live['is_active'] and live.get('disabled_reason') not in SYNC_DISABLE_REASONS
        if not manually_disabled and (old.get('disabled_reason') in SYNC_DISABLE_REASONS
                                      or live.get('disabled_reason') in SYNC_DISABLE_REASONS):
            skip -= set(ENABLED_GROUP)
        if old.get('sponsor_id') is not None and old['sponsor_id'] not in sponsor_ids:
            skip.add('sponsor_id')
        columns = [c for c in old if c not in skip]
        conn.execute(
            f"UPDATE ad_patterns SET {', '.join(f'{c} = ?' for c in columns)} "  # noqa: S608
            "WHERE id = ? AND source = 'community'",
            [old[c] for c in columns] + [row_id])

    @staticmethod
    def _restore_dependents(conn, dependents: dict, final_ids: dict, protected: set, taken_at: str) -> None:
        """Re-point references from a changed id, then insert the snapshot dependents of rows with none left."""
        for old_id, new_id in final_ids.items():
            if old_id != new_id:
                # Only rows from before the snapshot can belong to the old pattern, not to a row now holding its id.
                conn.execute("UPDATE pattern_corrections SET pattern_id = ? WHERE pattern_id = ? AND created_at <= ?",
                             (new_id, old_id, taken_at))
        for table in PATTERN_DEPENDENT_TABLES:
            rows = [(final_ids[r['pattern_id']], r) for r in dependents.get(table, [])
                    if final_ids.get(r['pattern_id']) is not None and final_ids[r['pattern_id']] not in protected]
            if not rows:
                continue
            columns = [c for c in rows[0][1] if c not in ('id', 'pattern_id')]
            conn.executemany(
                f"INSERT INTO {table} (pattern_id, {', '.join(columns)}) "  # noqa: S608
                f"VALUES (?, {', '.join('?' * len(columns))})",
                [[t, *(r[c] for c in columns)] for t, r in rows])

    @staticmethod
    def _reinsert_community_row(conn, old: dict, counts: dict, sponsor_ids: set) -> int:
        """Insert a row the sync deleted, under its old id when free, else a new one; returns the id."""
        row = _without_bad_duration(old)
        row['source'] = PATTERN_SOURCE_COMMUNITY
        counts['reinserted'] += 1
        if conn.execute("SELECT 1 FROM ad_patterns WHERE id = ?", (row['id'],)).fetchone():
            del row['id']
            counts['reinsertedNewId'] += 1
        if row.get('sponsor_id') is not None and row['sponsor_id'] not in sponsor_ids:
            row['sponsor_id'] = None
        return conn.execute(
            f"INSERT INTO ad_patterns ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})",  # noqa: S608
            list(row.values())).lastrowid
