"""The ledger of processing requests made by client profiles: the daily allowance and who asked for what."""
from datetime import datetime, time, timedelta, timezone, tzinfo

from database.client_settings import client_limit
from database.settings import registry_current_value
from utils.time import resolve_display_timezone, utc_now

STAMP_FORMAT = '%Y-%m-%dT%H:%M:%S.%fZ'
SOURCES = ('prepare', 'audio')


def _stamp(moment: datetime) -> str:
    return moment.strftime(STAMP_FORMAT)


def server_zone(db) -> tzinfo:
    """The zone of the processing schedule, UTC when none is configured."""
    return resolve_display_timezone(registry_current_value(db, 'notification_timezone'))


def local_day(db, now: datetime | None = None) -> str:
    """The server-local date of an instant, the day a request is counted on."""
    return (now or utc_now()).astimezone(server_zone(db)).strftime('%Y-%m-%d')


def next_reset(db, now: datetime | None = None) -> datetime:
    """The next local midnight as a UTC instant, when the daily count starts again."""
    zone = server_zone(db)
    tomorrow = (now or utc_now()).astimezone(zone).date() + timedelta(days=1)
    return datetime.combine(tomorrow, time(0), tzinfo=zone).astimezone(timezone.utc)


# Rows counted today since the profile's last reset (table aliased r, profile p).
_TODAY_SQL = """r.counted = 1 AND r.day = ? AND (p.requests_reset_at IS NULL OR r.requested_at > p.requests_reset_at)"""
# A request of the profile for this episode that the episode has not been finalized since.
_OPEN_SQL = """r.podcast_id = e.podcast_id AND r.episode_id = e.episode_id
               AND (e.processed_at IS NULL OR substr(r.requested_at, 1, 19) >= substr(e.processed_at, 1, 19))"""


class ClientRequestMixin:
    def requests_used_today(self, profile_id: int) -> int:
        return self._used_in(self.get_connection(), profile_id, local_day(self))

    def requests_used_today_by_profile(self) -> dict[int, int]:
        """Counted requests of the current UTC day since each profile's last reset, for profiles that have any."""
        rows = self.get_connection().execute(
            f"""SELECT r.profile_id, COUNT(*) AS used FROM client_processing_requests r
                JOIN profiles p ON p.id = r.profile_id
                WHERE {_TODAY_SQL} GROUP BY r.profile_id""",  # noqa: S608
            (local_day(self),)).fetchall()
        return {r['profile_id']: r['used'] for r in rows}

    def requests_remaining_today(self, profile_id: int) -> int:
        return max(0, client_limit(self, 'requestsPerDay') - self.requests_used_today(profile_id))

    def record_client_requests(self, profile_id: int, device_id: int | None, keys: list[tuple[int, str]],
                               source: str, *, counted: bool = True, limit: int | None = None) -> list[int] | None:
        """One ledger row for each (podcast id, episode id); returns the new row ids.

        An uncounted row is skipped while the profile has an open request for the episode. With `limit`, a
        batch that would take the day's count past it writes nothing and returns None.
        """
        if source not in SOURCES:
            raise ValueError('source must be prepare or audio')
        now = utc_now()
        stamp, day = _stamp(now), local_day(self, now)
        ids: list[int] = []
        with self.transaction(immediate=True) as conn:
            if counted and limit is not None and self._used_in(conn, profile_id, day) + len(keys) > limit:
                return None
            for podcast_id, episode_id in keys:
                if not counted and self._has_open_request(conn, profile_id, podcast_id, episode_id):
                    continue
                ids.append(conn.execute(
                    """INSERT INTO client_processing_requests
                       (profile_id, device_id, podcast_id, episode_id, source, requested_at, day, counted)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                    (profile_id, device_id, podcast_id, episode_id, source, stamp, day, 1 if counted else 0)).lastrowid)
        return ids

    def delete_client_requests(self, ids: list[int]) -> None:
        """Take back ledger rows whose episodes could not be queued."""
        with self.transaction(immediate=True) as conn:
            conn.executemany("DELETE FROM client_processing_requests WHERE id = ?", [(i,) for i in ids])

    @staticmethod
    def _used_in(conn, profile_id: int, day: str) -> int:
        return conn.execute(
            f"""SELECT COUNT(*) FROM client_processing_requests r JOIN profiles p ON p.id = r.profile_id
                WHERE r.profile_id = ? AND {_TODAY_SQL}""",  # noqa: S608
            (profile_id, day)).fetchone()[0]

    @staticmethod
    def _has_open_request(conn, profile_id: int, podcast_id: int, episode_id: str) -> bool:
        return conn.execute(
            f"""SELECT 1 FROM client_processing_requests r
                JOIN episodes e ON e.podcast_id = r.podcast_id AND e.episode_id = r.episode_id
                WHERE r.profile_id = ? AND r.podcast_id = ? AND r.episode_id = ? AND {_OPEN_SQL} LIMIT 1""",  # noqa: S608
            (profile_id, podcast_id, episode_id)).fetchone() is not None

    def open_requests_of_profile(self, profile_id: int, keys: list[tuple[int, str]]) -> set[tuple[int, str]]:
        """The (podcast id, episode id) pairs among `keys` that this profile requested and that are not finalized since."""
        found: set[tuple[int, str]] = set()
        for start in range(0, len(keys), 200):
            chunk = keys[start:start + 200]
            marks = ','.join('(?, ?)' for _ in chunk)
            rows = self.get_connection().execute(
                f"""SELECT DISTINCT r.podcast_id, r.episode_id FROM client_processing_requests r
                    JOIN episodes e ON e.podcast_id = r.podcast_id AND e.episode_id = r.episode_id
                    WHERE r.profile_id = ? AND (r.podcast_id, r.episode_id) IN (VALUES {marks}) AND {_OPEN_SQL}""",  # noqa: S608
                (profile_id, *[value for key in chunk for value in key])).fetchall()
            found.update((r['podcast_id'], r['episode_id']) for r in rows)
        return found

    def profiles_requesting_episode(self, podcast_id: int, episode_id: str) -> list[int]:
        """Profiles that requested the episode since it was last finalized, for the ready event."""
        rows = self.get_connection().execute(
            f"""SELECT DISTINCT r.profile_id FROM client_processing_requests r
                JOIN episodes e ON e.podcast_id = r.podcast_id AND e.episode_id = r.episode_id
                WHERE r.podcast_id = ? AND r.episode_id = ? AND {_OPEN_SQL} ORDER BY r.profile_id""",  # noqa: S608
            (podcast_id, episode_id)).fetchall()
        return [r['profile_id'] for r in rows]

    def open_requested_episode_keys(self, profile_id: int, limit: int) -> list[tuple[int, str]]:
        """The (podcast id, episode id) pairs this profile requested that are not finalized since, newest first."""
        rows = self.get_connection().execute(
            f"""SELECT r.podcast_id, r.episode_id FROM client_processing_requests r
                JOIN episodes e ON e.podcast_id = r.podcast_id AND e.episode_id = r.episode_id
                WHERE r.profile_id = ? AND {_OPEN_SQL}
                GROUP BY r.podcast_id, r.episode_id ORDER BY MAX(r.requested_at) DESC LIMIT ?""",  # noqa: S608
            (profile_id, limit)).fetchall()
        return [(r['podcast_id'], r['episode_id']) for r in rows]

    def reset_profile_requests(self, profile_id: int) -> bool:
        """Start the profile's daily count again from now; the ledger rows stay. False when there is no such profile."""
        with self.transaction(immediate=True) as conn:
            return conn.execute(
                "UPDATE profiles SET requests_reset_at = ? WHERE id = ?",
                (_stamp(utc_now()), profile_id)).rowcount > 0

    def purge_client_requests(self, older_than_days: int) -> int:
        """Delete ledger rows older than the retention; returns the count."""
        cutoff = _stamp(utc_now() - timedelta(days=older_than_days))
        with self.transaction(immediate=True) as conn:
            return conn.execute(
                "DELETE FROM client_processing_requests WHERE requested_at < ?", (cutoff,)).rowcount
