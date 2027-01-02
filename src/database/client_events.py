"""The client change feed: events in one table with an increasing sequence, read per profile."""
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from database.client_requests import _stamp
from utils.time import now_ms

logger = logging.getLogger('podcast.client')

EVENT_TYPES = ('episode_ready', 'requested_ready', 'version_changed', 'awaiting_approval', 'processing_failed',
               'audio_removed', 'library_changed', 'wrap_ready')
PAGE_SIZE = 100
PURGED_KEY = 'client_events_purged_id'
# Types whose last occurrence marks the moment an episode last became playable.
_READY_TYPES = ('episode_ready', 'requested_ready')


def preview_in_flight(run: dict | None) -> bool:
    """Whether a stream run still stands for a playable preview."""
    return bool(run) and not run.get('retired') and run.get('state') not in ('error', 'cancelled')


def announces_ready(previous: int | None, had_published_cut: bool) -> bool:
    """episode_ready is for a first downloadable cut: no earlier version, or only a preview."""
    return previous is None or not had_published_cut


def announces_version_change(previous: int | None, current: int | None) -> bool:
    """version_changed is for a cut that replaced an earlier version, a preview included."""
    return previous is not None and previous != current


def event_visible_to(profile_id: int) -> tuple[str, tuple]:
    """SQL (table aliased e) and params for the events a profile may read.

    A private event names its profile. A requester reads requested_ready and not the episode_ready it covers.
    """
    return ("(e.profile_id IS NULL OR e.profile_id = ?) AND NOT EXISTS "
            "(SELECT 1 FROM client_events c WHERE c.covers_event_id = e.id AND c.profile_id = ?)",
            (profile_id, profile_id))


@dataclass(frozen=True)
class NewEvent:
    """The fields of one event to append; `podcast_id` is looked up from `slug` when missing."""
    type: str
    slug: str | None = None
    podcast_id: int | None = None
    episode_id: str | None = None
    profile_id: int | None = None
    covers_event_id: int | None = None
    previous_version: int | None = None
    current_version: int | None = None
    year: int | None = None
    announced_ready: bool | None = None


class ClientEventMixin:
    def record_client_event(self, event_type: str, *, slug: str | None = None, podcast_id: int | None = None,
                            episode_id: str | None = None, profile_id: int | None = None,
                            covers_event_id: int | None = None, previous_version: int | None = None,
                            current_version: int | None = None, year: int | None = None,
                            announced_ready: bool | None = None, conn=None) -> int | None:
        """Append one event and return its id; never raises. With `conn` it joins the caller's transaction."""
        event = NewEvent(event_type, slug, podcast_id, episode_id, profile_id, covers_event_id,
                         previous_version, current_version, year, announced_ready)
        try:
            if conn is not None:
                return self._insert_client_event(conn, event)
            with self.transaction(immediate=True) as own:
                return self._insert_client_event(own, event)
        except Exception as exc:
            logger.warning("Could not record the %s event for %s/%s: %s", event_type, slug or podcast_id, episode_id, exc)
            return None

    @staticmethod
    def _insert_client_event(conn, event: NewEvent) -> int:
        if event.type not in EVENT_TYPES:
            raise ValueError(f'unknown event type {event.type}')
        podcast_id = event.podcast_id
        if podcast_id is None and event.slug is not None:
            found = conn.execute("SELECT id FROM podcasts WHERE slug = ?", (event.slug,)).fetchone()
            podcast_id = found['id'] if found else None
        return conn.execute(
            "INSERT INTO client_events (type, at, podcast_id, episode_id, profile_id, covers_event_id, "
            "previous_version, current_version, year, announced_ready) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (event.type, now_ms(), podcast_id, event.episode_id, event.profile_id, event.covers_event_id,
             event.previous_version, event.current_version, event.year,
             None if event.announced_ready is None else int(event.announced_ready))).lastrowid

    def record_episode_ready(self, slug: str, episode_id: str, requesters: list[int], *,
                             podcast_id: int | None = None, conn=None) -> None:
        """episode_ready for everyone, and requested_ready instead of it for each profile that asked; never raises."""
        ready = self.record_client_event('episode_ready', slug=slug, podcast_id=podcast_id, episode_id=episode_id, conn=conn)
        if ready is None:
            return
        for profile_id in requesters:
            self.record_client_event('requested_ready', slug=slug, podcast_id=podcast_id, episode_id=episode_id,
                                     profile_id=profile_id, covers_event_id=ready, conn=conn)

    def record_audio_removed(self, slug: str, episode_ids: list[str], *, conn=None) -> None:
        """One audio_removed event for each episode whose processed audio was just deleted; never raises."""
        for episode_id in episode_ids:
            self.record_client_event('audio_removed', slug=slug, episode_id=episode_id, conn=conn)

    def profiles_awaiting_ready(self, podcast_id: int, episode_id: str) -> list[int]:
        """Profiles that asked for the episode after it last became playable, for an approval that publishes it."""
        last = self.get_connection().execute(
            "SELECT MAX(at) FROM client_events WHERE podcast_id = ? AND episode_id = ? AND type IN (?, ?)",
            (podcast_id, episode_id, *_READY_TYPES)).fetchone()[0]
        rows = self.get_connection().execute(
            "SELECT DISTINCT profile_id FROM client_processing_requests "
            "WHERE podcast_id = ? AND episode_id = ? AND requested_at > ? ORDER BY profile_id",
            (podcast_id, episode_id, _stamp_after(last))).fetchall()
        return [r['profile_id'] for r in rows]

    def last_awaiting_hold(self, podcast_id: int, episode_id: str) -> tuple[int | None, int | None, bool | None]:
        """(previous, current, announced_ready) stored with the latest approval hold; announced_ready is None for an older hold."""
        row = self.get_connection().execute(
            "SELECT previous_version, current_version, announced_ready FROM client_events "
            "WHERE podcast_id = ? AND episode_id = ? AND type = 'awaiting_approval' ORDER BY id DESC LIMIT 1",
            (podcast_id, episode_id)).fetchone()
        if not row:
            return None, None, None
        return row['previous_version'], row['current_version'], None if row['announced_ready'] is None else bool(row['announced_ready'])

    def was_published_before(self, slug: str, podcast_id: int, episode_id: str) -> bool:
        """Whether a cut was already downloadable before a held one: a ready event exists, or no stream preview ever stood in for it."""
        conn = self.get_connection()
        if conn.execute("SELECT 1 FROM client_events WHERE podcast_id = ? AND episode_id = ? AND type IN (?, ?) LIMIT 1",
                        (podcast_id, episode_id, *_READY_TYPES)).fetchone():
            return True
        return self.get_stream_run(slug, episode_id) is None

    def client_events_head(self) -> int:
        """The id of the newest event ever written, 0 when none."""
        row = self.get_connection().execute(
            "SELECT seq FROM sqlite_sequence WHERE name = 'client_events'").fetchone()
        return row['seq'] if row else 0

    def client_events_purged_id(self) -> int:
        """The highest event id removed by the purge; a cursor below it cannot be served completely."""
        return self.get_setting_int(PURGED_KEY, 0)

    def list_client_events(self, profile_id: int, after_id: int, head: int, limit: int) -> list[dict]:
        """Up to `limit` events after `after_id` and no later than `head` that the profile may read, oldest first."""
        visible, params = event_visible_to(profile_id)
        rows = self.get_connection().execute(
            "SELECT e.id, e.type, e.at, e.podcast_id, e.episode_id, e.previous_version, e.current_version, e.year "  # noqa: S608
            f"FROM client_events e WHERE e.id > ? AND e.id <= ? AND {visible} ORDER BY e.id LIMIT ?",
            (after_id, head, *params, limit))
        return [dict(r) for r in rows]

    def purge_client_events(self, older_than_days: int) -> int:
        """Delete events older than the retention, record the highest deleted id, and return the count."""
        cutoff = now_ms() - int(timedelta(days=older_than_days).total_seconds() * 1000)
        with self.transaction(immediate=True) as conn:
            top, count = conn.execute(
                "SELECT MAX(id), COUNT(*) FROM client_events WHERE at < ?", (cutoff,)).fetchone()
            if not count:
                return 0
            conn.execute("DELETE FROM client_events WHERE at < ?", (cutoff,))
            self._upsert_setting(conn, PURGED_KEY, str(max(top, self.client_events_purged_id())), False)
        return count


def _stamp_after(at: int | None) -> str:
    """The ledger stamp of the millisecond after `at`, so a request in the same millisecond counts as earlier."""
    if at is None:
        return ''
    return _stamp(datetime.fromtimestamp((at + 1) / 1000, tz=timezone.utc))
