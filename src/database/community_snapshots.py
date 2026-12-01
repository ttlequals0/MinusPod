"""Snapshots of the community pattern rows and the rollback that restores them."""
import base64
import json
import logging
import zlib

from config import COMMUNITY_SNAPSHOTS_KEEP
from database.fingerprint_cleanup import delete_pattern_dependents_in
from utils.pattern_catalog import invalidate_pattern_catalog_scope
from utils.time import utc_now_iso

logger = logging.getLogger(__name__)

CURSOR_SETTING = 'community_sync_manifest_version'
# Columns the operator's own use changes; a rollback undoes the server's changes, not these.
OPERATOR_COLUMNS = (
    'protected_from_sync', 'is_active', 'disabled_at', 'disabled_reason',
    'confirmation_count', 'false_positive_count', 'last_matched_at', 'avg_duration', 'duration_samples',
    'cleanup_reviewed_at', 'cleanup_reviewed_hash', 'cleanup_stats_reviewed', 'audio_removed',
)


# Tables a sync delete removes with a pattern (explicitly, and by FK cascade). Corrections and cleanup
# history are not deleted by sync, so they are not copied.
DEPENDENT_TABLES = ('audio_fingerprints', 'audio_fingerprint_matches')


def _pack_dependents(conn) -> bytes:
    """zlib JSON of the dependent rows of every community pattern; blobs as base64."""
    out = {}
    for table in DEPENDENT_TABLES:
        rows = []
        for row in conn.execute(
                f"SELECT * FROM {table} WHERE pattern_id IN "  # noqa: S608
                "(SELECT id FROM ad_patterns WHERE source = 'community')"):
            rows.append({k: (base64.b64encode(v).decode('ascii') if isinstance(v, bytes) else v)
                         for k, v in dict(row).items()})
        out[table] = rows
    return zlib.compress(json.dumps(out).encode('utf-8'))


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
        rows = [dict(r) for r in conn.execute("SELECT * FROM ad_patterns WHERE source = 'community' ORDER BY id")]
        cursor = conn.execute("SELECT value FROM settings WHERE key = ?", (CURSOR_SETTING,)).fetchone()
        snapshot_id = conn.execute(
            "INSERT INTO community_pattern_snapshots (taken_at, cursor, pattern_count, rows_json, dependents_z) "
            "VALUES (?, ?, ?, ?, ?)",
            (utc_now_iso(), cursor['value'] if cursor else None, len(rows), json.dumps(rows),
             _pack_dependents(conn))).lastrowid
        conn.execute(
            "DELETE FROM community_pattern_snapshots WHERE id NOT IN "
            "(SELECT id FROM community_pattern_snapshots ORDER BY id DESC LIMIT ?)", (COMMUNITY_SNAPSHOTS_KEEP,))
        return snapshot_id

    def list_community_snapshots(self) -> list[dict]:
        """Newest first: id, taken_at, pattern_count, cursor."""
        cursor = self.get_connection().execute(
            "SELECT id, taken_at, pattern_count, cursor FROM community_pattern_snapshots ORDER BY id DESC")
        return [dict(r) for r in cursor.fetchall()]

    def restore_community_snapshot(self, snapshot_id: int) -> dict | None:
        """Roll the community rows back to a snapshot; None when it does not exist. Local rows are never touched."""
        invalidate_pattern_catalog_scope()
        counts = {'restored': 0, 'reinserted': 0, 'reinsertedNewId': 0, 'removed': 0, 'skippedProtected': 0}
        with self.community_sync_guard():
            with self.transaction(immediate=True) as conn:
                snap = conn.execute(
                    "SELECT taken_at, cursor, rows_json, dependents_z FROM community_pattern_snapshots WHERE id = ?", (snapshot_id,)).fetchone()
                if snap is None:
                    return None
                wanted = json.loads(snap['rows_json'])
                current = {r['id']: dict(r) for r in conn.execute(
                    "SELECT * FROM ad_patterns WHERE source = 'community'")}
                by_cid = {r['community_id']: r for r in current.values() if r['community_id']}
                protected = {r['id'] for r in current.values() if r['protected_from_sync']}
                kept = set()
                final_ids = {}
                for old in wanted:
                    live = current.get(old['id']) or by_cid.get(old['community_id'])
                    if live is None:
                        final_ids[old['id']] = self._reinsert_community_row(conn, old, counts)
                        continue
                    final_ids[old['id']] = live['id']
                    kept.add(live['id'])
                    if live['protected_from_sync']:
                        counts['skippedProtected'] += 1
                        continue
                    self._restore_community_row(conn, live['id'], old)
                    counts['restored'] += 1
                for row_id, live in current.items():
                    if row_id in kept:
                        continue
                    if live['protected_from_sync']:
                        counts['skippedProtected'] += 1
                        continue
                    delete_pattern_dependents_in(
                        conn, "(SELECT id FROM ad_patterns WHERE id = ? AND source = 'community')", (row_id,))
                    conn.execute("DELETE FROM ad_patterns WHERE id = ? AND source = 'community'", (row_id,))
                    counts['removed'] += 1
                self._restore_dependents(conn, _unpack_dependents(snap['dependents_z']), final_ids,
                                         protected, snap['taken_at'])
                self._upsert_setting(conn, CURSOR_SETTING, snap['cursor'] or '', False)
        return counts

    @staticmethod
    def _restore_community_row(conn, row_id: int, old: dict) -> None:
        """Put the server-side columns back in place; the id and operator columns stay as they are."""
        skip = set(OPERATOR_COLUMNS) | {'id', 'source'}
        columns = [c for c in old if c not in skip]
        conn.execute(
            f"UPDATE ad_patterns SET {', '.join(f'{c} = ?' for c in columns)} "  # noqa: S608
            "WHERE id = ? AND source = 'community'",
            [old[c] for c in columns] + [row_id])

    @staticmethod
    def _restore_dependents(conn, dependents: dict, final_ids: dict, protected: set, taken_at: str) -> None:
        """Re-point references from a changed id, then put back dependents that are missing."""
        for old_id, new_id in final_ids.items():
            if old_id != new_id:
                # Only rows from before the snapshot can belong to the old pattern, not to a row now holding its id.
                conn.execute("UPDATE pattern_corrections SET pattern_id = ? WHERE pattern_id = ? AND created_at <= ?",
                             (new_id, old_id, taken_at))
        for row in dependents.get('audio_fingerprints', []):
            target = final_ids.get(row['pattern_id'])
            if target is None or target in protected:
                continue
            fields = {k: v for k, v in row.items() if k not in ('id', 'pattern_id')}
            conn.execute(
                f"INSERT OR IGNORE INTO audio_fingerprints (pattern_id, {', '.join(fields)}) "  # noqa: S608
                f"VALUES (?, {', '.join('?' * len(fields))})", [target, *fields.values()])
        for row in dependents.get('audio_fingerprint_matches', []):
            target = final_ids.get(row['pattern_id'])
            if target is None or target in protected:
                continue
            fields = {k: v for k, v in row.items() if k not in ('id', 'pattern_id')}
            conn.execute(
                f"INSERT INTO audio_fingerprint_matches (pattern_id, {', '.join(fields)}) "  # noqa: S608
                "SELECT ?, " + ', '.join('?' * len(fields)) +
                " WHERE NOT EXISTS (SELECT 1 FROM audio_fingerprint_matches WHERE pattern_id = ? AND episode_id = ? "
                "AND podcast_slug = ? AND match_start = ? AND match_end = ?)",
                [target, *fields.values(), target, row['episode_id'], row['podcast_slug'],
                 row['match_start'], row['match_end']])

    @staticmethod
    def _reinsert_community_row(conn, old: dict, counts: dict) -> int:
        """Insert a row the sync deleted, under its old id when free, else a new one; returns the id."""
        row = dict(old)
        row['source'] = 'community'
        counts['reinserted'] += 1
        if conn.execute("SELECT 1 FROM ad_patterns WHERE id = ?", (row['id'],)).fetchone():
            del row['id']
            counts['reinsertedNewId'] += 1
        if row.get('sponsor_id') is not None and not conn.execute(
                "SELECT 1 FROM known_sponsors WHERE id = ?", (row['sponsor_id'],)).fetchone():
            row['sponsor_id'] = None
        return conn.execute(
            f"INSERT INTO ad_patterns ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})",  # noqa: S608
            list(row.values())).lastrowid
