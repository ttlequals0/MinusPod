"""Audiobookshelf sync: the podcast created per feed and the episodes already handed over."""
import json

from database.episodes import NOT_AWAITING_APPROVAL
from utils.constants import DEFAULT_FEED_KIND
from utils.time import utc_now_iso


class AudiobookshelfMixin:
    """abs_podcasts, abs_pushed and abs_pending_trims rows, plus the one query that finds episodes still to push."""

    def abs_settings(self) -> dict[str, str]:
        return self.settings_with_prefix('abs_')

    def abs_podcast_rows(self) -> list[dict]:
        """Every created podcast with its feed's sync fields; gone is true once the feed no longer exists."""
        rows = self.get_connection().execute(
            "SELECT a.slug, a.library_item_id, a.library_id, a.feed_url, a.created_at, a.max_episodes_to_keep, "
            "p.title AS title, COALESCE(p.feed_type, ?) AS feed_type, p.abs_sync_excluded, "
            "p.deletion_requested_at, p.id IS NULL AS gone "
            "FROM abs_podcasts a LEFT JOIN podcasts p ON p.slug = a.slug ORDER BY a.slug",
            (DEFAULT_FEED_KIND,)).fetchall()
        return [dict(row) for row in rows]

    def abs_save_podcast(self, slug: str, library_item_id: str, library_id: str, feed_url: str) -> None:
        """Remember a created or adopted podcast, with no episode limit applied to it yet."""
        with self.transaction(immediate=True) as conn:
            conn.execute(
                "INSERT OR REPLACE INTO abs_podcasts (slug, library_item_id, library_id, feed_url, created_at) "
                "VALUES (?, ?, ?, ?, ?)", (slug, library_item_id, library_id, feed_url, utc_now_iso()))

    def abs_set_feed_url(self, slug: str, feed_url: str) -> None:
        with self.transaction(immediate=True) as conn:
            conn.execute("UPDATE abs_podcasts SET feed_url = ? WHERE slug = ?", (feed_url, slug))

    def abs_set_max_episodes(self, slug: str, max_episodes_to_keep: int) -> None:
        with self.transaction(immediate=True) as conn:
            conn.execute("UPDATE abs_podcasts SET max_episodes_to_keep = ? WHERE slug = ?", (max_episodes_to_keep, slug))

    def abs_drop_podcast(self, slug: str, with_pushed: bool = False) -> None:
        """Forget the created podcast; with_pushed also forgets which episodes were handed over."""
        with self.transaction(immediate=True) as conn:
            conn.execute("DELETE FROM abs_podcasts WHERE slug = ?", (slug,))
            conn.execute("DELETE FROM abs_pending_trims WHERE slug = ?", (slug,))
            if with_pushed:
                conn.execute("DELETE FROM abs_pushed WHERE slug = ?", (slug,))

    def abs_clear_all(self) -> None:
        with self.transaction(immediate=True) as conn:
            conn.execute("DELETE FROM abs_podcasts")
            conn.execute("DELETE FROM abs_pushed")
            conn.execute("DELETE FROM abs_pending_trims")

    @staticmethod
    def _insert_pushed(conn, slug: str, episode_ids: list[str], pushed_at: str, sent_slug=None) -> None:
        conn.executemany(
            "INSERT OR IGNORE INTO abs_pushed (slug, episode_id, pushed_at, sent_slug) VALUES (?, ?, ?, ?)",
            [(slug, episode_id, pushed_at, sent_slug) for episode_id in episode_ids])

    def abs_record_existing(self, slug: str, episode_ids: list[str]) -> None:
        """Skip future uploads without granting permission to trim these episodes."""
        now = utc_now_iso()
        with self.transaction(immediate=True) as conn:
            self._insert_pushed(conn, slug, episode_ids, now)

    def abs_record_pushed(self, slug: str, episode_ids: list[str], trim: bool = False, *, sent_slug=None) -> None:
        now = utc_now_iso()
        with self.transaction(immediate=True) as conn:
            self._insert_pushed(conn, slug, episode_ids, now, sent_slug or slug)
            if trim:
                row = conn.execute("SELECT episode_ids FROM abs_pending_trims WHERE slug = ?", (slug,)).fetchone()
                delivered = sorted({*(json.loads(row['episode_ids']) if row else ()), *episode_ids})
                conn.execute("INSERT OR REPLACE INTO abs_pending_trims (slug, episode_ids) VALUES (?, ?)",
                             (slug, json.dumps(delivered)))

    def abs_sent_keys(self, slug: str) -> set[tuple[str, str]]:
        rows = self.get_connection().execute(
            "SELECT sent_slug, episode_id FROM abs_pushed WHERE slug = ? AND sent_slug IS NOT NULL", (slug,))
        return {(row['sent_slug'], row['episode_id']) for row in rows}

    def abs_pending_trims(self, kinds: list[str]) -> list[dict]:
        """Pending trims of live, synced podcasts of these feed kinds; episode_ids comes back as a set."""
        if not kinds:
            return []
        marks = ', '.join('?' for _ in kinds)
        rows = self.get_connection().execute(
            f"""SELECT t.slug, t.episode_ids, t.attempts, t.next_attempt_at, t.last_error, a.library_item_id
                FROM abs_pending_trims t JOIN abs_podcasts a ON a.slug = t.slug JOIN podcasts p ON p.slug = t.slug
                WHERE p.abs_sync_excluded = 0 AND p.deletion_requested_at IS NULL
                  AND COALESCE(p.feed_type, '{DEFAULT_FEED_KIND}') IN ({marks})
                ORDER BY t.slug""",  # noqa: S608
            tuple(kinds)).fetchall()
        return [{**dict(row), 'episode_ids': set(json.loads(row['episode_ids']))} for row in rows]

    def abs_clear_trim(self, slug: str) -> None:
        with self.transaction(immediate=True) as conn:
            conn.execute("DELETE FROM abs_pending_trims WHERE slug = ?", (slug,))

    def abs_delay_trim(self, slug: str, error: str, next_attempt_at: str) -> None:
        """Count a failed trim and hold the podcast's next one until next_attempt_at."""
        with self.transaction(immediate=True) as conn:
            conn.execute("UPDATE abs_pending_trims SET attempts = attempts + 1, last_error = ?, next_attempt_at = ? "
                         "WHERE slug = ?", (error, next_attempt_at, slug))

    def abs_reset_trim_delays(self, conn) -> None:
        """Make every pending trim due again, inside the caller's transaction."""
        conn.execute("UPDATE abs_pending_trims SET attempts = 0, last_error = NULL, next_attempt_at = NULL")

    def abs_counts(self) -> dict[str, int]:
        row = self.get_connection().execute(
            "SELECT (SELECT COUNT(*) FROM abs_podcasts) AS podcasts, (SELECT COUNT(*) FROM abs_pushed) AS episodes"
        ).fetchone()
        return {'podcasts': row['podcasts'], 'episodes': row['episodes']}

    def abs_candidate_episodes(self, since_iso: str, kinds: list[str]) -> list[dict]:
        """Processed, servable episodes of syncable feeds that finished at or after since_iso and were not handed over."""
        if not kinds:
            return []
        marks = ', '.join('?' for _ in kinds)
        rows = self.get_connection().execute(
            f"""SELECT p.slug, p.title AS podcast_title, p.title_skip_action, p.title_skip_patterns,
                       p.title_include_patterns, p.description_skip_patterns, p.min_duration_seconds,
                       p.max_duration_seconds, e.episode_id, e.title, e.description, e.published_at,
                       e.processed_at, e.processed_file, e.processed_version, e.processed_size_bytes,
                       e.rss_duration, e.episode_number, e.episode_type
                FROM episodes e JOIN podcasts p ON p.id = e.podcast_id
                WHERE e.status = 'processed' AND e.processed_file IS NOT NULL
                  AND e.{NOT_AWAITING_APPROVAL}
                  AND COALESCE(e.processed_at, e.updated_at) >= ?
                  AND p.abs_sync_excluded = 0 AND p.deletion_requested_at IS NULL
                  AND COALESCE(p.feed_type, '{DEFAULT_FEED_KIND}') IN ({marks})
                  AND NOT EXISTS (SELECT 1 FROM abs_pushed x WHERE x.slug = p.slug AND x.episode_id = e.episode_id)
                ORDER BY p.slug, e.published_at""",  # noqa: S608
            (since_iso, *kinds)).fetchall()
        return [dict(row) for row in rows]
