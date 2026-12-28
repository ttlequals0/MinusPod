"""YouTube feed and SponsorBlock state queries."""
import json
from datetime import timedelta

from database.error_text import redact_error
from utils.constants import REPROCESS_SOURCE_SB_RECHECK
from utils.json_fields import load_json_dict, load_json_list
from utils.time import parse_iso_utc, utc_now_iso

SB_COLUMNS = frozenset({
    'youtube_video_id', 'sb_state', 'sb_next_check_at', 'sb_attempts',
    'sb_segment_uuids', 'sb_last_error', 'sb_note', 'sb_submissions', 'sb_votes_cast',
    'sb_seen_uuids', 'sb_recut_markers',
})


def _check_sb_columns(fields) -> None:
    unknown = set(fields) - SB_COLUMNS
    if unknown:
        raise ValueError(f"not a SponsorBlock column: {', '.join(sorted(unknown))}")


def arm_done_rechecks(conn, now, interval_hours: int, max_days: int) -> int:
    """Arm a re-check for cut episodes still inside the watch window, spread across one interval."""
    spread = max(1, interval_hours * 60)
    rows = conn.execute(
        """SELECT e.id, e.published_at, e.created_at FROM episodes e JOIN podcasts p ON p.id = e.podcast_id
           WHERE e.sb_state = 'done' AND e.sb_next_check_at IS NULL AND p.feed_type = 'youtube'
                 AND e.status = 'processed' AND e.reprocess_mode IS NULL AND e.pending_recut_at IS NULL
                 AND NOT COALESCE(e.passthrough_enabled, 0) AND NOT COALESCE(p.passthrough_enabled, 0)""").fetchall()
    updates = []
    for row in rows:
        anchor = parse_iso_utc(row['published_at']) or parse_iso_utc(row['created_at'])
        if anchor is None or now >= anchor + timedelta(days=max_days):
            continue
        updates.append(((now + timedelta(minutes=row['id'] % spread)).isoformat(), row['id']))
    conn.executemany("UPDATE episodes SET sb_next_check_at = ? WHERE id = ?", updates)
    conn.commit()
    return len(updates)


class YouTubeMixin:
    def find_youtube_siblings(self, video_id: str, exclude_slug: str, limit: int = 5) -> list[dict]:
        """Finished episodes of the same video in other feeds that retain an original, most recently processed first."""
        rows = self.get_connection().execute(
            """SELECT p.slug, e.episode_id, e.title, e.description, e.published_at, ed.transcript_source
               FROM episodes e JOIN podcasts p ON p.id = e.podcast_id
               LEFT JOIN episode_details ed ON ed.episode_id = e.id
               WHERE e.youtube_video_id = ? AND p.slug != ? AND e.status = 'processed'
                     AND e.original_file IS NOT NULL AND e.reprocess_mode IS NULL
                     AND e.pending_recut_at IS NULL AND e.deletion_requested_at IS NULL
               ORDER BY e.processed_at DESC, e.id DESC LIMIT ?""",
            (video_id, exclude_slug, limit)).fetchall()
        return [dict(row) for row in rows]

    def arm_sponsorblock_rechecks(self, now, interval_hours: int, max_days: int) -> int:
        return arm_done_rechecks(self.get_connection(), now, interval_hours, max_days)

    def settle_sponsorblock_recheck(self, db_id: int, expected_next_check_at: str | None, **fields) -> bool:
        """Write a re-check outcome only while the row still holds the check time the caller read; False when another worker settled it first."""
        _check_sb_columns(fields)
        guard = ""
        if fields.get('sb_recut_markers'):
            guard = " AND deletion_requested_at IS NULL AND reprocess_mode IS NULL AND pending_recut_at IS NULL"
            fields.update(reprocess_mode='recut', reprocess_requested_at=utc_now_iso(),
                          reprocess_source=REPROCESS_SOURCE_SB_RECHECK)
        if 'sb_last_error' in fields:
            fields = {**fields, 'sb_last_error': redact_error(fields['sb_last_error'])}
        assignments = ', '.join(f"{col} = ?" for col in fields)
        conn = self.get_connection()
        cur = conn.execute(
            f"UPDATE episodes SET {assignments}, "  # noqa: S608
            "updated_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now') WHERE id = ? AND sb_next_check_at IS ?" + guard,
            (*fields.values(), db_id, expected_next_check_at))
        conn.commit()
        return cur.rowcount > 0

    def disarm_sponsorblock_rechecks(self) -> int:
        """Stop re-checking cut episodes (the setting went off)."""
        conn = self.get_connection()
        cur = conn.execute("UPDATE episodes SET sb_next_check_at = NULL "
                           "WHERE sb_state = 'done' AND sb_next_check_at IS NOT NULL")
        conn.commit()
        return cur.rowcount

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

    def record_sponsorblock_vote(self, slug: str, episode_id: str, uuid: str, record: dict) -> bool:
        """Store a vote record under its segment UUID, replacing an earlier one; the read and write share one transaction."""
        db_id = self._get_episode_db_id(slug, episode_id)
        if not db_id:
            return False
        with self.transaction(immediate=True) as conn:
            row = conn.execute("SELECT sb_votes_cast FROM episodes WHERE id = ?", (db_id,)).fetchone()
            votes = load_json_dict(row[0] if row else None)
            votes[uuid] = record
            conn.execute("UPDATE episodes SET sb_votes_cast = ? WHERE id = ?", (json.dumps(votes), db_id))
        return True

    def get_episode_ad_markers_json(self, db_id: int) -> str | None:
        """Just the stored markers column of one episode."""
        row = self.get_connection().execute(
            "SELECT ad_markers_json FROM episode_details WHERE episode_id = ?", (db_id,)).fetchone()
        return row[0] if row else None

    def release_recheck_markers(self, slug: str, episode_id: str, *, failed_queue_pk=None) -> bool:
        """Clear the pending re-check markers and un-see exactly their UUIDs so the next check cuts them; one transaction."""
        db_id = failed_queue_pk if failed_queue_pk is not None else self._get_episode_db_id(slug, episode_id)
        if db_id is None:
            return False
        with self.transaction(immediate=True) as conn:
            if failed_queue_pk is not None:
                conn.execute("UPDATE episodes SET reprocess_mode = NULL, reprocess_requested_at = NULL, "
                             "reprocess_source = NULL WHERE id = ? AND reprocess_source = ?",
                             (db_id, REPROCESS_SOURCE_SB_RECHECK))
            row = conn.execute("SELECT sb_seen_uuids, sb_recut_markers FROM episodes WHERE id = ?",
                               (db_id,)).fetchone()
            pending = {m.get('sb_uuid') for m in load_json_list(row[1] if row else None) if isinstance(m, dict)}
            seen = load_json_list(row[0] if row else None)
            kept = [u for u in seen if u not in pending]
            conn.execute("UPDATE episodes SET sb_recut_markers = NULL, sb_seen_uuids = ?, "
                         "updated_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now') WHERE id = ?",
                         (json.dumps(kept) if row and row[0] is not None else None, db_id))
        return True

    def schedule_sponsorblock_wait(self, slug: str, episode_id: str, due_iso: str, *, user_requested=False) -> bool:
        """Arm the first SponsorBlock check only for a row with no state yet."""
        db_id = self._get_episode_db_id(slug, episode_id)
        if not db_id:
            return False
        conn = self.get_connection()
        cur = conn.execute(
            "UPDATE episodes SET sb_state = 'waiting', sb_attempts = 0, sb_next_check_at = ?, "
            "reprocess_requested_at = CASE WHEN ? THEN strftime('%Y-%m-%dT%H:%M:%SZ', 'now') "
            "ELSE reprocess_requested_at END, updated_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now') "
            "WHERE id = ? AND sb_state IS NULL AND deletion_requested_at IS NULL",
            (due_iso, user_requested, db_id))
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
                      e.sb_next_check_at, e.sb_seen_uuids, e.reprocess_mode, e.pending_recut_at, e.podcast_id,
                      e.original_duration, e.created_at, e.passthrough_enabled, e.sb_note, e.reprocess_requested_at, p.slug
               FROM episodes e JOIN podcasts p ON p.id = e.podcast_id
               WHERE p.feed_type = 'youtube' AND e.sb_next_check_at IS NOT NULL
                     AND e.deletion_requested_at IS NULL
                     AND e.sb_next_check_at <= ?
               -- pass-through rows first (they need no SponsorBlock), re-checks of cut episodes last
               ORDER BY (COALESCE(e.passthrough_enabled, 0) OR COALESCE(p.passthrough_enabled, 0)) DESC,
                        e.sb_state = 'done' ASC, e.sb_next_check_at ASC LIMIT ?""",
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
