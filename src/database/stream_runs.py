"""Stream runs mixin: one row per episode's stream, and the atomic transitions between its states."""
import json

from config import REPROCESS_MODE_STREAMING
from database.episodes import normalize_published_at
from database.error_text import redact_error
from utils.constants import EpisodeStatus

# A stream in these states never grows again; 'error' and 'cancelled' also leave a partial file feed clients must not get.
FINISHED_STATES = ('done', 'error', 'cancelled')
UNFINISHED_STATES = ('error', 'cancelled')
# States a new run continues from; a crash leaves 'streaming'.
RESUMABLE_STATES = ('streaming', 'waiting', 'paused')

_NOW = "strftime('%Y-%m-%dT%H:%M:%SZ', 'now')"
_PODCAST_ID = "(SELECT id FROM podcasts WHERE slug = ?)"
_UPDATABLE = frozenset({
    'declared_size', 'source_length', 'duration_seconds', 'stream_format', 'idle_since', 'emitted_bytes',
    'output_seconds', 'ads_removed', 'ads_seconds', 'error', 'retired', 'no_resume',
})


def _decode(row) -> dict:
    out = dict(row)
    fmt = out.get('stream_format')
    out['stream_format'] = json.loads(fmt) if fmt else None
    for key in ('retired', 'no_resume'):
        out[key] = bool(out[key])
    return out


class StreamRunMixin:
    def get_stream_run(self, slug: str, episode_id: str) -> dict | None:
        row = self.get_connection().execute(
            "SELECT sr.*, p.slug FROM stream_runs sr JOIN podcasts p ON p.id = sr.podcast_id "
            "WHERE p.slug = ? AND sr.episode_id = ?", (slug, episode_id)).fetchone()
        return _decode(row) if row else None

    def get_stream_hold_state(self, slug: str, episode_id: str) -> tuple | None:
        """The narrow row a held response polls: (updated_at, state, retired, no_resume, error, stream_format JSON)."""
        row = self.get_connection().execute(
            "SELECT updated_at, state, retired, no_resume, error, stream_format FROM stream_runs "  # noqa: S608
            f"WHERE podcast_id = {_PODCAST_ID} AND episode_id = ?", (slug, episode_id)).fetchone()
        return tuple(row) if row else None

    def delete_stream_runs(self, slug: str, episode_ids: list[str]) -> None:
        if not episode_ids:
            return
        marks = ','.join('?' for _ in episode_ids)
        conn = self.get_connection()
        conn.execute(
            f"DELETE FROM stream_runs WHERE podcast_id = {_PODCAST_ID} AND episode_id IN ({marks})",  # noqa: S608
            [slug, *episode_ids])
        conn.commit()

    def update_stream_run(self, slug: str, episode_id: str, **fields) -> bool:
        """Write scalar columns of an existing row; False when there is none."""
        unknown = set(fields) - _UPDATABLE
        if unknown:
            raise ValueError(f'not updatable: {sorted(unknown)}')
        if 'stream_format' in fields and fields['stream_format'] is not None:
            fields['stream_format'] = json.dumps(fields['stream_format'])
        if 'error' in fields and fields['error'] is not None:
            fields['error'] = redact_error(fields['error'])
        assignments = ', '.join(f"{key} = ?" for key in fields)
        conn = self.get_connection()
        cursor = conn.execute(
            f"UPDATE stream_runs SET {assignments}, updated_at = {_NOW} "  # noqa: S608
            f"WHERE podcast_id = {_PODCAST_ID} AND episode_id = ?",
            [*fields.values(), slug, episode_id])
        conn.commit()
        return cursor.rowcount > 0

    def set_stream_declared_size(self, slug: str, episode_id: str, size: int, cap: int) -> int | None:
        """Store the declared size unless a valid one (within ``cap``) is already set; returns the size now stored."""
        conn = self.get_connection()
        conn.execute(
            f"UPDATE stream_runs SET declared_size = ?, updated_at = {_NOW} "  # noqa: S608
            f"WHERE podcast_id = {_PODCAST_ID} AND episode_id = ? "
            "AND (declared_size IS NULL OR declared_size <= 0 OR declared_size > ?)",
            (size, slug, episode_id, cap))
        conn.commit()
        row = conn.execute(
            f"SELECT declared_size FROM stream_runs WHERE podcast_id = {_PODCAST_ID} AND episode_id = ?",  # noqa: S608
            (slug, episode_id)).fetchone()
        return row['declared_size'] if row else None

    def get_stream_declared_sizes(self, podcast_id: int) -> dict[str, int]:
        """Declared sizes of every stream of a feed, in one query."""
        rows = self.get_connection().execute(
            "SELECT episode_id, declared_size FROM stream_runs WHERE podcast_id = ? AND declared_size > 0",
            (podcast_id,)).fetchall()
        return {row['episode_id']: row['declared_size'] for row in rows}

    def list_stream_runs(self, slug: str | None = None, episode_id: str | None = None,
                         limit: int = 100) -> list[dict]:
        """Streams newest first, with the titles the Queue page shows."""
        rows = self.get_connection().execute(
            "SELECT sr.*, p.slug, p.title AS feed_title, e.title AS episode_title, "
            "e.original_duration, e.rss_duration "
            "FROM stream_runs sr JOIN podcasts p ON p.id = sr.podcast_id "
            "LEFT JOIN episodes e ON e.podcast_id = sr.podcast_id AND e.episode_id = sr.episode_id "
            "WHERE (? IS NULL OR p.slug = ?) AND (? IS NULL OR sr.episode_id = ?) "
            "ORDER BY sr.updated_at DESC, sr.episode_id DESC LIMIT ?",
            (slug, slug, episode_id, episode_id, limit)).fetchall()
        return [_decode(row) for row in rows]

    def list_waiting_stream_runs(self) -> list[dict]:
        """Waiting streams of episodes still streamed or processing: slug, episode_id and idle_since."""
        rows = self.get_connection().execute(
            "SELECT p.slug, sr.episode_id, sr.idle_since FROM stream_runs sr "
            "JOIN podcasts p ON p.id = sr.podcast_id "
            "JOIN episodes e ON e.podcast_id = sr.podcast_id AND e.episode_id = sr.episode_id "
            "WHERE sr.state = 'waiting' AND sr.retired = 0 AND e.status IN (?, ?)",
            (EpisodeStatus.STREAMED.value, EpisodeStatus.PROCESSING.value)).fetchall()
        return [dict(row) for row in rows]

    def list_published_stream_runs(self) -> list[dict]:
        """Streams whose episode is published: (slug, episode_id, processed_at) for the artifact sweep."""
        rows = self.get_connection().execute(
            "SELECT p.slug, sr.episode_id, e.processed_at FROM stream_runs sr "
            "JOIN podcasts p ON p.id = sr.podcast_id "
            "JOIN episodes e ON e.podcast_id = sr.podcast_id AND e.episode_id = sr.episode_id "
            "WHERE e.status IN (?, ?) AND e.processed_at IS NOT NULL",
            (EpisodeStatus.PROCESSED.value, EpisodeStatus.COMPLETED.value)).fetchall()
        return [dict(row) for row in rows]

    # Transitions: each moves the stream row, the episode and the queue row together in one transaction.

    def begin_stream_run(self, slug: str, episode_id: str, *, resuming: bool, prior_status: str) -> None:
        """A stream run starts: the row goes to 'fetching' and the episode to 'processing'."""
        with self.transaction(immediate=True) as conn:
            conn.execute(
                "INSERT OR IGNORE INTO stream_runs (podcast_id, episode_id, state, started_at) "  # noqa: S608
                f"SELECT id, ?, 'fetching', {_NOW} FROM podcasts WHERE slug = ?", (episode_id, slug))
            keep = "" if resuming else (
                ", prior_status = ?, emitted_bytes = 0, output_seconds = NULL, ads_removed = NULL, "
                "ads_seconds = NULL, stream_format = NULL")
            conn.execute(
                "UPDATE stream_runs SET state = 'fetching', error = NULL, ended_at = NULL, retired = 0, "  # noqa: S608
                f"no_resume = 0, idle_since = NULL, started_at = {_NOW}, updated_at = {_NOW}{keep} "
                f"WHERE podcast_id = {_PODCAST_ID} AND episode_id = ?",
                ([] if resuming else [prior_status]) + [slug, episode_id])
            self.upsert_episode(slug, episode_id, commit=False, status=EpisodeStatus.PROCESSING.value)

    def record_stream_chunk(self, slug: str, episode_id: str, *, output_seconds: float, ads_removed: int,
                            ads_seconds: float, emitted_bytes: int) -> None:
        """A chunk is emitted: progress columns move and the stream is 'streaming'."""
        conn = self.get_connection()
        conn.execute(
            "UPDATE stream_runs SET state = 'streaming', output_seconds = ?, ads_removed = ?, "  # noqa: S608
            f"ads_seconds = ?, emitted_bytes = ?, updated_at = {_NOW} "  # noqa: S608
            f"WHERE podcast_id = {_PODCAST_ID} AND episode_id = ?",
            (output_seconds, ads_removed, ads_seconds, emitted_bytes, slug, episode_id))
        conn.commit()

    def request_stream_run(self, slug: str, episode_id: str, *, requested_at: str, source: str) -> bool:
        """A stream is requested: its row exists and the episode carries the stamp that selects the stream lane.

        True when this call created the row.
        """
        with self.transaction(immediate=True) as conn:
            cursor = conn.execute(
                "INSERT OR IGNORE INTO stream_runs (podcast_id, episode_id, state, started_at) "  # noqa: S608
                f"SELECT id, ?, 'fetching', {_NOW} FROM podcasts WHERE slug = ?", (episode_id, slug))
            self.upsert_episode(slug, episode_id, commit=False, reprocess_mode=REPROCESS_MODE_STREAMING,
                                reprocess_requested_at=requested_at, reprocess_source=source)
            return cursor.rowcount > 0

    def withdraw_stream_request(self, slug: str, episode_id: str, *, created: bool, previous_mode: str | None) -> None:
        """A requested stream could not start: drop its row if this request created it and restore the stamp."""
        with self.transaction(immediate=True) as conn:
            if created:
                conn.execute(
                    f"DELETE FROM stream_runs WHERE podcast_id = {_PODCAST_ID} AND episode_id = ? "  # noqa: S608
                    "AND state = 'fetching' AND emitted_bytes = 0", (slug, episode_id))
            self.upsert_episode(slug, episode_id, commit=False, reprocess_mode=previous_mode or None)

    def conclude_stream_run(self, slug: str, episode_id: str, state: str, *, produced: bool,
                            priority: int, error: str | None = None, no_resume: bool = False,
                            ads_removed: int | None = None, ads_seconds: float | None = None) -> None:
        """A stream ended ('done', 'paused' or 'error'): the episode becomes streamed (or is restored when nothing was
        served) and its normal run is queued, all in one transaction."""
        with self.transaction(immediate=True) as conn:
            row = conn.execute(
                "SELECT prior_status FROM stream_runs "  # noqa: S608
                f"WHERE podcast_id = {_PODCAST_ID} AND episode_id = ?", (slug, episode_id)).fetchone()
            prior = (row['prior_status'] if row else None) or EpisodeStatus.PENDING.value
            sets = ["state = ?", f"ended_at = {_NOW}", "error = ?", "idle_since = NULL",
                    "no_resume = no_resume OR ?"]
            values = [state, redact_error(error) if state == 'error' else None, int(no_resume)]
            if ads_removed is not None:
                sets += ["ads_removed = ?", "ads_seconds = ?"]
                values += [ads_removed, ads_seconds]
            conn.execute(
                f"UPDATE stream_runs SET {', '.join(sets)}, updated_at = {_NOW} "  # noqa: S608
                f"WHERE podcast_id = {_PODCAST_ID} AND episode_id = ?", [*values, slug, episode_id])
            failure = {}
            if state == 'error':
                conn.execute(
                    "UPDATE episodes SET retry_count = COALESCE(retry_count, 0) + 1 "  # noqa: S608
                    f"WHERE episode_id = ? AND podcast_id = {_PODCAST_ID}", (episode_id, slug))
                failure = {'error_message': error}
            self.upsert_episode(
                slug, episode_id, commit=False, reprocess_mode=None,
                status=EpisodeStatus.STREAMED.value if produced else prior, **failure)
            self._queue_normal_run_in(conn, slug, episode_id, priority)

    def enter_stream_waiting(self, slug: str, episode_id: str) -> None:
        """The run stops ahead of its listeners: the row waits, the queue row closes and the episode is streamed."""
        with self.transaction(immediate=True) as conn:
            conn.execute(
                "UPDATE stream_runs SET state = 'waiting', error = NULL, idle_since = NULL, "  # noqa: S608
                f"ended_at = {_NOW}, updated_at = {_NOW} "
                f"WHERE podcast_id = {_PODCAST_ID} AND episode_id = ?", (slug, episode_id))
            conn.execute(
                "UPDATE auto_process_queue SET status = 'completed', "  # noqa: S608
                f"updated_at = {_NOW} WHERE podcast_id = {_PODCAST_ID} AND episode_id = ? "
                "AND status IN ('pending', 'processing', 'failed')", (slug, episode_id))
            self.upsert_episode(slug, episode_id, commit=False, status=EpisodeStatus.STREAMED.value)

    def stop_stream_run(self, slug: str, episode_id: str, state: str, error: str) -> None:
        """A run was cancelled or stopped: only the row changes; the raising run's own handler owns the episode and queue."""
        conn = self.get_connection()
        conn.execute(
            f"UPDATE stream_runs SET state = ?, error = ?, ended_at = {_NOW}, updated_at = {_NOW} "  # noqa: S608
            f"WHERE podcast_id = {_PODCAST_ID} AND episode_id = ?",
            (state, redact_error(error), slug, episode_id))
        conn.commit()

    def retire_stream_run(self, slug: str, episode_id: str, *, published: bool) -> None:
        """A normal run ended: a waiting or paused stream can no longer resume, and a new one may start."""
        conn = self.get_connection()
        conn.execute(
            "UPDATE stream_runs SET retired = 1, "  # noqa: S608
            "state = CASE WHEN state IN ('waiting', 'paused') THEN ? ELSE state END, "
            "error = CASE WHEN state IN ('waiting', 'paused') AND ? = 0 "
            f"THEN 'the full processing run failed' ELSE error END, updated_at = {_NOW} "  # noqa: S608
            f"WHERE podcast_id = {_PODCAST_ID} AND episode_id = ?",
            ('done' if published else 'error', int(published), slug, episode_id))
        conn.commit()

    def _queue_normal_run_in(self, conn, slug: str, episode_id: str, priority: int) -> None:
        """Queue the ordinary run that publishes the real file: reopen the claimed row, else insert a fresh one."""
        reopened = conn.execute(
            f"UPDATE auto_process_queue SET status = 'pending', updated_at = {_NOW} "  # noqa: S608
            f"WHERE episode_id = ? AND status = 'processing' AND podcast_id = {_PODCAST_ID}",
            (episode_id, slug)).rowcount
        if reopened:
            return
        conn.execute(
            "DELETE FROM auto_process_queue WHERE episode_id = ? AND status IN ('completed', 'failed') "  # noqa: S608
            f"AND podcast_id = {_PODCAST_ID}", (episode_id, slug))
        episode = conn.execute(
            "SELECT e.original_url, e.title, e.published_at, e.description, e.podcast_id FROM episodes e "  # noqa: S608
            f"WHERE e.podcast_id = {_PODCAST_ID} AND e.episode_id = ?", (slug, episode_id)).fetchone()
        if episode is None:
            return
        conn.execute(
            "INSERT INTO auto_process_queue (podcast_id, episode_id, original_url, title, published_at, "
            "description, priority) VALUES (?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(podcast_id, episode_id) DO NOTHING",
            (episode['podcast_id'], episode_id, episode['original_url'] or '', episode['title'],
             normalize_published_at(episode['published_at']), episode['description'], priority))
