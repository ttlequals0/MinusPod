"""Queue of pattern server submissions and votes waiting to be sent."""
import json
import logging

from database.community_stats import insert_activity
from utils.pattern_catalog import invalidate_pattern_catalog_scope
from utils.time import utc_now_iso

logger = logging.getLogger(__name__)

_COLUMNS = ('id, kind, pattern_id, community_id, body, status, attempts, next_attempt_at, '
            'last_error, result, created_at, updated_at')


class CommunityOutboxMixin:
    """Rows in community_outbox; bodies never hold the instance ID."""

    @staticmethod
    def _enqueue_conn(conn, kind: str, body: str, pattern_id: int | None, community_id: str | None,
                      hold_until: str | None = None) -> int:
        if kind == 'vote' and community_id:
            conn.execute("DELETE FROM community_outbox WHERE kind = 'vote' AND status = 'pending' "
                         "AND community_id = ?", (community_id,))
        elif kind == 'submit' and pattern_id is not None:
            inflight = conn.execute("SELECT id FROM community_outbox WHERE kind = 'submit' AND status = 'sending' "
                                    "AND pattern_id = ?", (pattern_id,)).fetchone()
            if inflight:
                return inflight['id']
            conn.execute("DELETE FROM community_outbox WHERE kind = 'submit' AND status = 'pending' "
                         "AND pattern_id = ?", (pattern_id,))
        # Queued during a hold: the state a rate limit leaves, so Retry now and the hold's end release it.
        return conn.execute(
            "INSERT INTO community_outbox (kind, pattern_id, community_id, body, last_error, next_attempt_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (kind, pattern_id, community_id, body, 'rate_limited' if hold_until else None, hold_until)).lastrowid

    def enqueue_outbox(self, kind: str, body: str, pattern_id: int | None = None,
                       community_id: str | None = None, hold_until: str | None = None) -> int:
        """Queue a write, held until `hold_until` when given; replaces a pending vote for the same pattern or a pending submit for the same local row; a submit already sending is kept."""
        with self.transaction(immediate=True) as conn:
            return self._enqueue_conn(conn, kind, body, pattern_id, community_id, hold_until)

    def apply_vote(self, pattern_id: int, community_id: str, fields: dict, body: str,
                   hold_until: str | None = None) -> int:
        """Store the vote's local effects and queue the write in one transaction."""
        invalidate_pattern_catalog_scope()
        with self.transaction(immediate=True) as conn:
            self._update_ad_pattern_conn(conn, pattern_id, **fields)
            return self._enqueue_conn(conn, 'vote', body, pattern_id, community_id, hold_until)

    def claim_due_outbox(self, now_iso: str, limit: int) -> list[dict]:
        """Mark up to limit due pending rows as sending, counting the attempt, and return them oldest first."""
        with self.transaction(immediate=True) as conn:
            rows = [dict(r) for r in conn.execute(
                f"SELECT {_COLUMNS} FROM community_outbox WHERE status = 'pending' "  # noqa: S608
                "AND (next_attempt_at IS NULL OR next_attempt_at <= ?) ORDER BY id LIMIT ?",
                (now_iso, limit))]
            for row in rows:
                conn.execute("UPDATE community_outbox SET status = 'sending', attempts = attempts + 1, "
                             "updated_at = ? WHERE id = ?", (utc_now_iso(), row['id']))
                row['status'] = 'sending'
                row['attempts'] += 1
            return rows

    def has_due_outbox(self, now_iso: str) -> bool:
        """True when a pending row is ready to send."""
        return self.get_connection().execute(
            "SELECT 1 FROM community_outbox WHERE status = 'pending' "
            "AND (next_attempt_at IS NULL OR next_attempt_at <= ?) LIMIT 1", (now_iso,)).fetchone() is not None

    def finish_outbox(self, outbox_id: int, status: str, result: dict | None = None,
                      error: str | None = None, next_attempt_at: str | None = None,
                      activity: tuple[str, str | None] | None = None) -> None:
        """Record the outcome; status pending with next_attempt_at schedules a retry; `activity` is a ledger row written in the same transaction."""
        with self.transaction() as conn:
            conn.execute(
                "UPDATE community_outbox SET status = ?, result = ?, last_error = ?, next_attempt_at = ?, "
                "updated_at = ? WHERE id = ?",
                (status, json.dumps(result) if result is not None else None, error, next_attempt_at,
                 utc_now_iso(), outbox_id))
            if activity:
                conn.execute('SAVEPOINT outbox_activity')
                try:
                    insert_activity(conn, *activity)
                except Exception as exc:  # noqa: BLE001 - a ledger fault must not undo the settled row
                    conn.execute('ROLLBACK TO outbox_activity')
                    logger.warning('could not record AdSieve activity: %s', type(exc).__name__)
                finally:
                    conn.execute('RELEASE outbox_activity')

    def release_outbox(self, outbox_id: int) -> None:
        """Put a claimed row back to pending without counting the claim as an attempt."""
        with self.transaction() as conn:
            conn.execute("UPDATE community_outbox SET status = 'pending', attempts = MAX(attempts - 1, 0), "
                         "updated_at = ? WHERE id = ? AND status = 'sending'", (utc_now_iso(), outbox_id))

    def release_sending_outbox(self) -> int:
        """Startup: rows a crashed sender left as sending go back to pending."""
        with self.transaction() as conn:
            return conn.execute("UPDATE community_outbox SET status = 'pending', updated_at = ? "
                                "WHERE status = 'sending'", (utc_now_iso(),)).rowcount

    def release_rate_limited_outbox(self) -> int:
        """Clear the retry time on pending rows a rate limit deferred; returns how many."""
        with self.transaction() as conn:
            return conn.execute("UPDATE community_outbox SET next_attempt_at = NULL, updated_at = ? "
                                "WHERE status = 'pending' AND last_error = 'rate_limited' "
                                "AND next_attempt_at IS NOT NULL", (utc_now_iso(),)).rowcount

    def discard_pending_outbox(self) -> int:
        """Delete every unsent row; returns how many."""
        with self._settings_write() as conn:
            return conn.execute("DELETE FROM community_outbox WHERE status IN ('pending', 'sending')").rowcount

    def count_pending_outbox(self) -> int:
        row = self.get_connection().execute(
            "SELECT COUNT(*) FROM community_outbox WHERE status IN ('pending', 'sending')").fetchone()
        return row[0]

    def list_outbox(self, ids: list[int] | None = None, limit: int = 50) -> list[dict]:
        """Newest first, rows as stored."""
        conn = self.get_connection()
        if ids is not None:
            if not ids:
                return []
            marks = ', '.join('?' * len(ids))
            cursor = conn.execute(
                f"SELECT {_COLUMNS} FROM community_outbox WHERE id IN ({marks}) "  # noqa: S608
                "ORDER BY id DESC LIMIT ?", (*ids, limit))
        else:
            cursor = conn.execute(
                f"SELECT {_COLUMNS} FROM community_outbox ORDER BY id DESC LIMIT ?", (limit,))  # noqa: S608
        return [dict(r) for r in cursor]

    def prune_outbox(self, older_than_iso: str) -> int:
        """Delete finished rows last updated before the cutoff."""
        with self.transaction() as conn:
            return conn.execute("DELETE FROM community_outbox WHERE status IN ('done', 'failed') "
                                "AND updated_at < ?", (older_than_iso,)).rowcount
