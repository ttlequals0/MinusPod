"""Stream runs mixin: one row per episode's stream, and the atomic transitions between its states."""
import json

from database.error_text import redact_error
from utils.constants import EpisodeStatus

# A stream in these states never grows again; 'error' and 'cancelled' also leave a partial file feed clients must not get.
FINISHED_STATES = ('done', 'error', 'cancelled')
UNFINISHED_STATES = ('error', 'cancelled')
# States a new run continues from; a crash leaves 'streaming'.
RESUMABLE_STATES = ('streaming', 'waiting', 'paused')
# A stopped stream a listener or its normal run can still pick up.
PARKED_STATES = ('waiting', 'paused')

_NOW = "strftime('%Y-%m-%dT%H:%M:%SZ', 'now')"
_PODCAST_ID = "(SELECT id FROM podcasts WHERE slug = ?)"
_INSERT_RUN = ("INSERT OR IGNORE INTO stream_runs (podcast_id, episode_id, state, started_at) "  # noqa: S608
               f"SELECT id, ?, 'fetching', {_NOW} FROM podcasts WHERE slug = ?")
_UPDATABLE = frozenset({
    'declared_size', 'source_length', 'duration_seconds', 'stream_format', 'idle_since',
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

    def get_stream_hold_state(self, slug: str, episode_id: str) -> dict | None:
        """The narrow row a held response polls, decoded as get_stream_run does."""
        row = self.get_connection().execute(
            "SELECT updated_at, state, retired, no_resume, error, stream_format FROM stream_runs "  # noqa: S608
            f"WHERE podcast_id = {_PODCAST_ID} AND episode_id = ?", (slug, episode_id)).fetchone()
        return _decode(row) if row else None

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

    def list_unfinished_stream_runs(self) -> list[dict]:
        """Streams that ended in error or cancelled: (slug, episode_id) for the failed-file sweep."""
        marks = ', '.join('?' for _ in UNFINISHED_STATES)
        rows = self.get_connection().execute(
            "SELECT p.slug, sr.episode_id FROM stream_runs sr JOIN podcasts p ON p.id = sr.podcast_id "  # noqa: S608
            f"WHERE sr.state IN ({marks})", UNFINISHED_STATES).fetchall()
        return [dict(row) for row in rows]

    def list_stream_run_keys(self) -> set[tuple[str, str]]:
        """(slug, episode_id) of every stream row."""
        rows = self.get_connection().execute(
            "SELECT p.slug, sr.episode_id FROM stream_runs sr JOIN podcasts p ON p.id = sr.podcast_id").fetchall()
        return {(row['slug'], row['episode_id']) for row in rows}

    # Transitions: each moves the stream row, the episode and the queue row together in one transaction.

    def begin_stream_run(self, slug: str, episode_id: str, *, resuming: bool, prior_status: str) -> None:
        """A stream run starts: the row goes to 'fetching' and the episode to 'processing'."""
        with self.transaction(immediate=True) as conn:
            conn.execute(_INSERT_RUN, (episode_id, slug))
            keep = "" if resuming else (
                ", prior_status = ?, output_seconds = NULL, ads_removed = NULL, "
                "ads_seconds = NULL, stream_format = NULL")
            conn.execute(
                "UPDATE stream_runs SET state = 'fetching', error = NULL, ended_at = NULL, retired = 0, "  # noqa: S608
                f"no_resume = 0, idle_since = NULL, started_at = {_NOW}, updated_at = {_NOW}{keep} "
                f"WHERE podcast_id = {_PODCAST_ID} AND episode_id = ?",
                ([] if resuming else [prior_status]) + [slug, episode_id])
            self.upsert_episode(slug, episode_id, commit=False, status=EpisodeStatus.PROCESSING.value)

    def record_stream_chunk(self, slug: str, episode_id: str, *, output_seconds: float, ads_removed: int,
                            ads_seconds: float) -> None:
        """A chunk is emitted: progress columns move and the stream is 'streaming'."""
        conn = self.get_connection()
        conn.execute(
            "UPDATE stream_runs SET state = 'streaming', output_seconds = ?, ads_removed = ?, "  # noqa: S608
            f"ads_seconds = ?, updated_at = {_NOW} "  # noqa: S608
            f"WHERE podcast_id = {_PODCAST_ID} AND episode_id = ?",
            (output_seconds, ads_removed, ads_seconds, slug, episode_id))
        conn.commit()

    def request_stream_run(self, slug: str, episode_id: str, *, requested_at: str, source: str) -> bool:
        """A stream is requested: its row exists and the episode is marked as a person's request.

        True when this call created the row.
        """
        with self.transaction(immediate=True) as conn:
            cursor = conn.execute(_INSERT_RUN, (episode_id, slug))
            self.upsert_episode(slug, episode_id, commit=False,
                                reprocess_requested_at=requested_at, reprocess_source=source)
            return cursor.rowcount > 0

    def withdraw_stream_request(self, slug: str, episode_id: str, *, created: bool) -> None:
        """A requested stream could not start: drop its row when this request created it and nothing ran."""
        if created:
            conn = self.get_connection()
            conn.execute(
                f"DELETE FROM stream_runs WHERE podcast_id = {_PODCAST_ID} AND episode_id = ? "  # noqa: S608
                "AND state = 'fetching' AND output_seconds IS NULL", (slug, episode_id))
            conn.commit()

    def conclude_stream_run(self, slug: str, episode_id: str, state: str, *, produced: bool,
                            priority: int, queue_normal: bool = True, error: str | None = None,
                            no_resume: bool = False, ads_removed: int | None = None, ads_seconds: float | None = None) -> None:
        """A stream ended: the episode becomes streamed (or is restored when nothing was served); its normal run is queued unless ``queue_normal`` is False, which closes its queue row."""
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
                self.bump_episode_retry_count_in(conn, slug, episode_id)
                failure = {'error_message': error}
            self.upsert_episode(
                slug, episode_id, commit=False,
                status=EpisodeStatus.STREAMED.value if produced else prior, **failure)
            if queue_normal:
                self.queue_normal_run_in(conn, slug, episode_id, priority)
            else:
                self.close_queue_rows_for_episode_in(conn, slug, episode_id)

    def queue_kept_preview_run(self, slug: str, episode_id: str, priority: int) -> bool:
        """Queue the normal run of a kept paused preview; False unless it is still streamed, paused, unretired and has no open queue row."""
        with self.transaction(immediate=True) as conn:
            kept = conn.execute(
                "SELECT 1 FROM stream_runs sr JOIN episodes e ON e.podcast_id = sr.podcast_id "  # noqa: S608
                "AND e.episode_id = sr.episode_id "
                f"WHERE sr.podcast_id = {_PODCAST_ID} AND sr.episode_id = ? "
                "AND sr.state = 'paused' AND sr.retired = 0 AND e.status = ? "
                "AND NOT EXISTS (SELECT 1 FROM auto_process_queue q WHERE q.podcast_id = sr.podcast_id "
                "AND q.episode_id = sr.episode_id AND q.status IN ('pending', 'processing'))",
                (slug, episode_id, EpisodeStatus.STREAMED.value)).fetchone()
            if kept is None:
                return False
            self.queue_normal_run_in(conn, slug, episode_id, priority)
            return True

    def enter_stream_waiting(self, slug: str, episode_id: str) -> None:
        """The run stops ahead of its listeners: the row waits, the queue row closes and the episode is streamed."""
        with self.transaction(immediate=True) as conn:
            conn.execute(
                "UPDATE stream_runs SET state = 'waiting', error = NULL, idle_since = NULL, "  # noqa: S608
                f"ended_at = {_NOW}, updated_at = {_NOW} "
                f"WHERE podcast_id = {_PODCAST_ID} AND episode_id = ?", (slug, episode_id))
            self.close_queue_rows_for_episode_in(conn, slug, episode_id)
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
        end = "state = 'done'" if published else "state = 'error', error = 'the full processing run failed'"
        where = f"WHERE podcast_id = {_PODCAST_ID} AND episode_id = ? AND state"
        marks = ', '.join('?' for _ in PARKED_STATES)
        conn.execute(
            f"UPDATE stream_runs SET retired = 1, {end}, updated_at = {_NOW} {where} IN ({marks})",  # noqa: S608
            (slug, episode_id, *PARKED_STATES))
        conn.execute(
            f"UPDATE stream_runs SET retired = 1, updated_at = {_NOW} {where} NOT IN ({marks})",  # noqa: S608
            (slug, episode_id, *PARKED_STATES))
        conn.commit()
