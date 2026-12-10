"""YouTube feed and SponsorBlock state queries."""
from database.error_text import redact_error

SB_COLUMNS = frozenset({
    'youtube_video_id', 'sb_state', 'sb_next_check_at', 'sb_attempts',
    'sb_segment_uuids', 'sb_last_error', 'sb_note', 'sb_submissions',
})


def _check_sb_columns(fields) -> None:
    unknown = set(fields) - SB_COLUMNS
    if unknown:
        raise ValueError(f"not a SponsorBlock column: {', '.join(sorted(unknown))}")


class YouTubeMixin:
    def update_episode_sponsorblock(self, slug: str, episode_id: str, **fields) -> bool:
        _check_sb_columns(fields)
        if not fields:
            return False
        db_id = self._get_episode_db_id(slug, episode_id)
        if not db_id:
            return False
        return self.update_episode_sponsorblock_by_pk(db_id, **fields)

    def update_episode_sponsorblock_by_pk(self, db_id: int, **fields) -> bool:
        _check_sb_columns(fields)
        if not fields:
            return False
        assignments = ', '.join(f"{col} = ?" for col in fields)
        conn = self.get_connection()
        if 'sb_last_error' in fields:
            fields = {**fields, 'sb_last_error': redact_error(fields['sb_last_error'])}
        conn.execute(
            f"UPDATE episodes SET {assignments}, "  # noqa: S608
            "updated_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now') WHERE id = ?",
            (*fields.values(), db_id))
        conn.commit()
        return True

    def schedule_sponsorblock_wait(self, slug: str, episode_id: str, due_iso: str) -> bool:
        """Arm the first SponsorBlock check only for a row with no state yet."""
        db_id = self._get_episode_db_id(slug, episode_id)
        if not db_id:
            return False
        conn = self.get_connection()
        cur = conn.execute(
            "UPDATE episodes SET sb_state = 'waiting', sb_attempts = 0, sb_next_check_at = ?, "
            "updated_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now') WHERE id = ? AND sb_state IS NULL",
            (due_iso, db_id))
        conn.commit()
        return cur.rowcount > 0

    def disarm_sponsorblock_watch(self, slug: str, episode_id: str) -> bool:
        """Clear the next check so the watcher does not race a manual run; the run re-arms it."""
        db_id = self._get_episode_db_id(slug, episode_id)
        if not db_id:
            return False
        conn = self.get_connection()
        cur = conn.execute(
            "UPDATE episodes SET sb_next_check_at = NULL WHERE id = ? AND sb_next_check_at IS NOT NULL", (db_id,))
        conn.commit()
        return cur.rowcount > 0

    def count_sponsorblock_waiting(self) -> int:
        row = self.get_connection().execute(
            "SELECT COUNT(*) FROM episodes WHERE sb_state IN ('waiting', 'probing')").fetchone()
        return row[0]

    def get_sponsorblock_waiting(self, limit: int = 3) -> list[dict]:
        """Episodes waiting on SponsorBlock, soonest next check first (never-scheduled last)."""
        cursor = self.get_connection().execute(
            """SELECT p.slug, e.episode_id, COALESCE(e.title, '') AS title, e.sb_state, e.sb_next_check_at,
                      COALESCE(e.sb_attempts, 0) AS sb_attempts
               FROM episodes e JOIN podcasts p ON p.id = e.podcast_id
               WHERE e.sb_state IN ('waiting', 'probing')
               ORDER BY e.sb_next_check_at IS NULL, e.sb_next_check_at ASC, e.id ASC LIMIT ?""",
            (limit,))
        return [dict(row) for row in cursor.fetchall()]

    def get_due_sponsorblock_episodes(self, now_iso: str, limit: int = 50) -> list[dict]:
        cursor = self.get_connection().execute(
            """SELECT e.id, e.episode_id, e.title, e.original_url, e.published_at, e.description,
                      e.status, e.youtube_video_id, e.sb_state, e.sb_attempts,
                      e.sb_next_check_at, e.podcast_id,
                      e.original_duration, e.created_at, e.passthrough_enabled, e.sb_note, p.slug
               FROM episodes e JOIN podcasts p ON p.id = e.podcast_id
               WHERE p.feed_type = 'youtube' AND e.sb_next_check_at IS NOT NULL
                     AND e.sb_next_check_at <= ?
               -- pass-through rows first: they need no SponsorBlock, so a backlog must not crowd them out
               ORDER BY (COALESCE(e.passthrough_enabled, 0) OR COALESCE(p.passthrough_enabled, 0)) DESC,
                        e.sb_next_check_at ASC LIMIT ?""",
            (now_iso, limit))
        return [dict(row) for row in cursor.fetchall()]

    def get_youtube_episodes_missing_metadata(self, limit: int) -> list[dict]:
        # Pinned: without planner stats SQLite scans every episode row via idx_episodes_published
        cursor = self.get_connection().execute(
            """SELECT e.id, e.episode_id, e.youtube_video_id, e.original_url, e.published_at,
                      e.description, e.title, p.slug, p.language_override
               FROM podcasts p CROSS JOIN episodes e INDEXED BY idx_episodes_yt_metadata_pending ON e.podcast_id = p.id
               WHERE p.feed_type = 'youtube' AND e.yt_metadata_at IS NULL
               ORDER BY e.published_at DESC, e.id DESC LIMIT ?""",
            (limit,))
        return [dict(row) for row in cursor.fetchall()]
