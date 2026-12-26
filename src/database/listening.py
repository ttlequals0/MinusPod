"""Listening progress and the Up next list that playback clients sync through the API."""
import json

from utils.time import utc_now_iso

SEQ_KEY = 'listening_seq'
UP_NEXT_META_KEY = 'listening_up_next_meta'
SERVER_DEVICE = 'server'
TOMBSTONE_RETENTION_MS = 90 * 24 * 3600 * 1000

_ENTRY_SQL = (
    "SELECT p.slug, lp.episode_id, lp.position_seconds, lp.duration_seconds, lp.played, "
    "lp.processed_version, lp.changed_at, lp.device_id, lp.deleted, lp.seq, "
    "e.processed_version AS current_version "
    "FROM listening_progress lp JOIN podcasts p ON p.id = lp.podcast_id "
    "LEFT JOIN episodes e ON e.podcast_id = lp.podcast_id AND e.episode_id = lp.episode_id ")


def _entry(row) -> dict:
    current = row['current_version']
    stored = row['processed_version']
    return {
        'slug': row['slug'],
        'episodeId': row['episode_id'],
        'positionSeconds': row['position_seconds'],
        'durationSeconds': row['duration_seconds'],
        'played': bool(row['played']),
        'processedVersion': stored,
        'currentProcessedVersion': current,
        'stale': stored is not None and current is not None and stored != current and not row['deleted'],
        'changedAt': row['changed_at'],
        'deviceId': row['device_id'],
        'deleted': bool(row['deleted']),
    }


class ListeningMixin:
    """Primitives take the caller's connection so one request commits or rolls back as a whole."""

    @staticmethod
    def listening_seq(conn) -> int:
        row = conn.execute("SELECT value FROM settings WHERE key = ?", (SEQ_KEY,)).fetchone()
        return int(row['value']) if row else 0

    @staticmethod
    def _listening_next_seq(conn) -> int:
        now = utc_now_iso()
        conn.execute(
            "INSERT INTO settings (key, value, is_default, updated_at) VALUES (?, '1', 0, ?) "
            "ON CONFLICT(key) DO UPDATE SET is_default = 0, updated_at = excluded.updated_at, "
            "value = CAST(CAST(value AS INTEGER) + 1 AS TEXT)", (SEQ_KEY, now))
        return ListeningMixin.listening_seq(conn)

    @staticmethod
    def listening_up_next_meta(conn) -> dict:
        row = conn.execute("SELECT value FROM settings WHERE key = ?", (UP_NEXT_META_KEY,)).fetchone()
        try:
            meta = json.loads(row['value']) if row else {}
        except ValueError:
            meta = {}
        return {'changedAt': 0, 'deviceId': '', 'seq': 0, **(meta if isinstance(meta, dict) else {})}

    def _listening_set_up_next_meta(self, conn, changed_at: int, device_id: str) -> None:
        meta = json.dumps({'changedAt': changed_at, 'deviceId': device_id,
                           'seq': self._listening_next_seq(conn)}, separators=(',', ':'))
        conn.execute(
            "INSERT INTO settings (key, value, is_default, updated_at) VALUES (?, ?, 0, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value, is_default = 0, "
            "updated_at = excluded.updated_at", (UP_NEXT_META_KEY, meta, utc_now_iso()))

    @staticmethod
    def listening_resolve(conn, slug: str, episode_id: str) -> tuple[dict | None, str | None]:
        """Return ({podcast_id, processed_version}, None) or (None, reason) for an unknown feed or episode."""
        row = conn.execute(
            "SELECT p.id AS podcast_id, e.episode_id AS found, e.processed_version "
            "FROM podcasts p LEFT JOIN episodes e ON e.podcast_id = p.id AND e.episode_id = ? "
            "WHERE p.slug = ?", (episode_id, slug)).fetchone()
        if row is None:
            return None, 'unknown feed'
        if row['found'] is None:
            return None, 'unknown episode'
        return {'podcast_id': row['podcast_id'], 'processed_version': row['processed_version']}, None

    def listening_apply_progress(self, conn, podcast_id: int, episode_id: str, *, device_id: str,
                                 changed_at: int, position: float = 0.0, duration: float | None = None,
                                 played: bool = False, processed_version: int | None = None,
                                 deleted: bool = False) -> bool:
        """Store the change when it is newest by (changed_at, device_id); False when it lost."""
        current = conn.execute(
            "SELECT changed_at, device_id FROM listening_progress WHERE podcast_id = ? AND episode_id = ?",
            (podcast_id, episode_id)).fetchone()
        if current and (changed_at, device_id) < (current['changed_at'], current['device_id']):
            return False
        if deleted:
            position, duration, played, processed_version = 0.0, None, False, None
        conn.execute(
            "INSERT INTO listening_progress (podcast_id, episode_id, position_seconds, duration_seconds, "
            "played, processed_version, changed_at, device_id, seq, deleted) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(podcast_id, episode_id) DO UPDATE SET position_seconds = excluded.position_seconds, "
            "duration_seconds = excluded.duration_seconds, played = excluded.played, "
            "processed_version = excluded.processed_version, changed_at = excluded.changed_at, "
            "device_id = excluded.device_id, seq = excluded.seq, deleted = excluded.deleted",
            (podcast_id, episode_id, position, duration, int(played), processed_version, changed_at,
             device_id, self._listening_next_seq(conn), int(deleted)))
        return True

    def listening_replace_up_next(self, conn, entries: list[tuple[int, str]], *, device_id: str,
                                  changed_at: int) -> bool:
        """Replace the whole list when this change is newest; entries are (podcast_id, episode_id)."""
        meta = self.listening_up_next_meta(conn)
        if (changed_at, device_id) < (meta['changedAt'], meta['deviceId']):
            return False
        conn.execute("DELETE FROM listening_up_next")
        conn.executemany(
            "INSERT INTO listening_up_next (position, podcast_id, episode_id) VALUES (?, ?, ?)",
            [(position, podcast_id, episode_id) for position, (podcast_id, episode_id) in enumerate(entries)])
        self._listening_set_up_next_meta(conn, changed_at, device_id)
        return True

    @staticmethod
    def listening_changes(conn, since: int, device_id: str, own_floor: int, limit: int) -> list[dict]:
        """Entries with seq > since, oldest first, leaving out this device's writes newer than own_floor."""
        rows = conn.execute(
            _ENTRY_SQL + "WHERE lp.seq > ? AND NOT (lp.device_id = ? AND lp.seq > ?) ORDER BY lp.seq LIMIT ?",
            (since, device_id, own_floor, limit)).fetchall()
        return [{**_entry(row), 'seq': row['seq']} for row in rows]

    @staticmethod
    def listening_up_next_items(conn) -> list[dict]:
        rows = conn.execute(
            "SELECT p.slug, u.episode_id, e.title, p.title AS podcast_title FROM listening_up_next u "
            "JOIN podcasts p ON p.id = u.podcast_id "
            "LEFT JOIN episodes e ON e.podcast_id = u.podcast_id AND e.episode_id = u.episode_id "
            "ORDER BY u.position").fetchall()
        return [{'slug': r['slug'], 'episodeId': r['episode_id'], 'title': r['title'],
                 'podcastTitle': r['podcast_title']} for r in rows]

    def get_listening_progress(self, slug: str, episode_id: str) -> dict | None:
        row = self.get_connection().execute(
            _ENTRY_SQL + "WHERE p.slug = ? AND lp.episode_id = ? AND lp.deleted = 0",
            (slug, episode_id)).fetchone()
        return _entry(row) if row else None

    def get_listening_up_next(self) -> dict:
        conn = self.get_connection()
        return {'changedAt': self.listening_up_next_meta(conn)['changedAt'],
                'items': self.listening_up_next_items(conn)}

    def listening_clear(self, now_ms: int, slug: str | None = None) -> int:
        """Tombstone stored progress (and empty Up next when no slug is given); return entries cleared."""
        with self.transaction(immediate=True) as conn:
            where, args = ("AND podcast_id = (SELECT id FROM podcasts WHERE slug = ?)", (slug,)) if slug else ("", ())
            rows = conn.execute(
                f"SELECT podcast_id, episode_id FROM listening_progress WHERE deleted = 0 {where}",  # noqa: S608
                args).fetchall()
            for row in rows:
                conn.execute(
                    "UPDATE listening_progress SET position_seconds = 0, duration_seconds = NULL, played = 0, "
                    "processed_version = NULL, changed_at = ?, device_id = ?, seq = ?, deleted = 1 "
                    "WHERE podcast_id = ? AND episode_id = ?",
                    (now_ms, SERVER_DEVICE, self._listening_next_seq(conn), row['podcast_id'], row['episode_id']))
            cleared = len(rows)
            if slug is None and conn.execute("SELECT 1 FROM listening_up_next LIMIT 1").fetchone():
                conn.execute("DELETE FROM listening_up_next")
                self._listening_set_up_next_meta(conn, now_ms, SERVER_DEVICE)
        return cleared

    def listening_forget_podcast(self, conn, slug: str, now_ms: int) -> None:
        """Drop a deleted feed's progress and Up next entries; the list's seq moves when it changed."""
        owner = "(SELECT id FROM podcasts WHERE slug = ?)"
        conn.execute(f"DELETE FROM listening_progress WHERE podcast_id = {owner}", (slug,))  # noqa: S608
        cursor = conn.execute(f"DELETE FROM listening_up_next WHERE podcast_id = {owner}", (slug,))  # noqa: S608
        if cursor.rowcount > 0:
            self._listening_set_up_next_meta(conn, now_ms, SERVER_DEVICE)

    def purge_listening_tombstones(self, now_ms: int) -> int:
        with self.transaction(immediate=True) as conn:
            return conn.execute(
                "DELETE FROM listening_progress WHERE deleted = 1 AND changed_at < ?",
                (now_ms - TOMBSTONE_RETENTION_MS,)).rowcount

    def listening_export(self) -> dict:
        conn = self.get_connection()
        rows = conn.execute(_ENTRY_SQL + "WHERE lp.deleted = 0 ORDER BY lp.seq").fetchall()
        meta = self.listening_up_next_meta(conn)
        return {
            'progress': [{k: v for k, v in _entry(r).items() if k not in ('currentProcessedVersion', 'stale', 'deleted')}
                         for r in rows],
            'upNext': {'changedAt': meta['changedAt'], 'deviceId': meta['deviceId'],
                       'items': [{'slug': i['slug'], 'episodeId': i['episodeId']}
                                 for i in self.listening_up_next_items(conn)]},
        }
