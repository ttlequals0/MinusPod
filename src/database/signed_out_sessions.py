"""Signed-out sessions, which the server has to refuse. Only a SHA-256 hash is stored."""

from datetime import timedelta

from config import SESSION_LIFETIME_HOURS_MAX
from utils.time import ISO_FORMAT, utc_now, utc_now_iso


class SignedOutSessionMixin:
    """A session is only a cookie, and a copy of it can outlive the sign-out that deleted it."""

    def record_signed_out_session(self, session_hash: str) -> None:
        with self.transaction(immediate=True) as conn:
            conn.execute(
                "INSERT OR IGNORE INTO signed_out_sessions (session_hash, signed_out_at) VALUES (?, ?)",
                (session_hash, utc_now_iso()))

    def session_signed_out(self, session_hash: str | None) -> bool:
        return self.get_connection().execute(
            "SELECT 1 FROM signed_out_sessions WHERE session_hash = ?", (session_hash,)
        ).fetchone() is not None

    def session_ended(self, generation: int | None, session_hash: str | None) -> bool:
        """Whether a password change or a sign-out ended the session, in one query."""
        return bool(self.get_connection().execute(
            """SELECT COALESCE(CAST((SELECT value FROM settings WHERE key = 'auth_session_generation') AS INTEGER), 0)
                      IS NOT ?
                   OR EXISTS (SELECT 1 FROM signed_out_sessions WHERE session_hash = ?)""",
            (generation, session_hash)).fetchone()[0])

    def cleanup_signed_out_sessions(self) -> int:
        """Delete rows older than any cookie the server accepts, plus a day for a clock set back; return the count."""
        cutoff = (utc_now() - timedelta(days=1, hours=SESSION_LIFETIME_HOURS_MAX)).strftime(ISO_FORMAT)
        with self.transaction(immediate=True) as conn:
            return conn.execute("DELETE FROM signed_out_sessions WHERE signed_out_at < ?", (cutoff,)).rowcount
