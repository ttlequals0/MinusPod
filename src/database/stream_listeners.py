"""Stream listeners mixin: one row per open stream response, shared across workers."""
import time

# A row with no update for this long no longer counts as a live listener.
LISTENER_LIVE_SECONDS = 30.0


class StreamListenerMixin:
    def upsert_stream_listener(self, listener_id: str, slug: str, episode_id: str, *,
                               read_offset: int, wanted_offset: int,
                               last_read_at: float | None = None, now: float | None = None) -> None:
        """Register or refresh one connection's row; connected_at is set once."""
        now = time.time() if now is None else now
        conn = self.get_connection()
        conn.execute(
            "INSERT INTO stream_listeners (id, slug, episode_id, connected_at, last_read_at, "
            "read_offset, wanted_offset, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(id) DO UPDATE SET last_read_at = excluded.last_read_at, "
            "read_offset = excluded.read_offset, wanted_offset = excluded.wanted_offset, "
            "updated_at = excluded.updated_at",
            (listener_id, slug, episode_id, now, last_read_at, read_offset, wanted_offset, now))
        conn.commit()

    def delete_stream_listener(self, listener_id: str) -> None:
        conn = self.get_connection()
        conn.execute("DELETE FROM stream_listeners WHERE id = ?", (listener_id,))
        conn.commit()

    def stream_listener_summary(self, slug: str, episode_id: str, now: float | None = None) -> dict:
        """Live listeners of one episode: count, furthest wanted byte, latest read and connect times."""
        now = time.time() if now is None else now
        row = self.get_connection().execute(
            "SELECT COUNT(*) AS n, MAX(wanted_offset) AS wanted, MAX(last_read_at) AS last_read, "
            "MAX(connected_at) AS connected FROM stream_listeners "
            "WHERE slug = ? AND episode_id = ? AND updated_at >= ?",
            (slug, episode_id, now - LISTENER_LIVE_SECONDS)).fetchone()
        return {'count': row['n'], 'wanted_offset': row['wanted'] or 0,
                'last_read_at': row['last_read'], 'connected_at': row['connected']}

    def delete_stale_stream_listeners(self, now: float | None = None) -> int:
        """Drop rows no response has refreshed lately (a killed worker leaves them)."""
        now = time.time() if now is None else now
        conn = self.get_connection()
        cursor = conn.execute(
            "DELETE FROM stream_listeners WHERE updated_at < ?", (now - LISTENER_LIVE_SECONDS,))
        conn.commit()
        return cursor.rowcount

    def get_processing_stream_stamps(self) -> list[tuple[str, str]]:
        """(slug, episode_id) of episodes stamped for streaming whose status is processing or streamed (a waiting stream)."""
        rows = self.get_connection().execute(
            "SELECT p.slug, e.episode_id FROM episodes e JOIN podcasts p ON e.podcast_id = p.id "
            "WHERE e.reprocess_mode = 'streaming' AND e.status IN ('processing', 'streamed')").fetchall()
        return [(row['slug'], row['episode_id']) for row in rows]
