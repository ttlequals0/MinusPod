"""Episode CRUD mixin for MinusPod database."""
import json
import logging
import sqlite3
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from typing import ClassVar, NamedTuple

from database.error_text import redact_error, redact_json_error
from database.fingerprint_cleanup import delete_matches_for_episodes
from database.listening import SERVER_DEVICE
from database.marker_refs import replace_marker_refs
from processing_summary import format_processing_summary
from database.podcasts import RECENTS_MEMBER_FEED_TYPES, is_oneoffs_feed
# Shared with the stats mixin so both agree on what counts as processed.
from database.stats import _PROCESSED_EPISODE_EXISTS_SQL
from utils.constants import EpisodeStatus
from utils.sql import chunked
from utils.text import is_timezone_drift, normalize_title_for_match
from utils.time import ISO_FORMAT, now_ms, parse_applied_cuts, parse_iso_utc, utc_now, utc_now_iso
from utils.youtube_fields import MIDNIGHT_ONLY, PLACEHOLDER_TITLES

logger = logging.getLogger(__name__)

# Busy wait for the best-effort cache fill, so a feed read never stalls behind a writer.
_FEED_FILL_BUSY_MS = 1000
# Upsert heals for rows that stored itunes:summary as description or a description overflow as content.
_UPSERT_DESCRIPTION_SQL = """CASE
                        WHEN COALESCE(episodes.description, '') = '' THEN excluded.description
                        WHEN episodes.description = excluded.itunes_summary AND COALESCE(excluded.description, '') != ''
                             AND excluded.description != excluded.itunes_summary THEN excluded.description
                        ELSE episodes.description END"""
# '' means the item was seen without extras: clear the stored block; NULL means it was not in the refresh.
_UPSERT_EXTRAS_SQL = ("CASE WHEN excluded.item_extras = '' THEN NULL "
                      "ELSE COALESCE(excluded.item_extras, episodes.item_extras) END")
_UPSERT_CONTENT_HEALS = ("excluded.content_encoded IS NULL AND "
                         "episodes.content_encoded IN (excluded.itunes_summary, excluded.description)")
_ERROR_KEYS = frozenset({'error_message', 'chapters_regen_error', 'detection_degraded'})
_DETAIL_ERROR_JSON = frozenset({'dai_differential_json', 'upstream_transcript_json'})


# True when any transcript form is stored; {a} is the episode_details alias.
HAS_TRANSCRIPT_SQL = (
    "({a}.transcript_text IS NOT NULL OR {a}.original_transcript_text IS NOT NULL "
    "OR {a}.transcript_vtt IS NOT NULL)")

# octet_length (SQLite 3.43+) reads only the value header, so the transcript is not loaded.
_NONEMPTY_SQL = (
    "octet_length({d}.transcript_text) > 0" if sqlite3.sqlite_version_info >= (3, 43, 0)
    else "{d}.transcript_text != ''")

# Saved Whisper transcript rule; {d} is the episode_details alias. A publisher transcript never counts.
WHISPER_TRANSCRIPT_SQL = (
    "({d}.transcript_text IS NOT NULL AND " + _NONEMPTY_SQL
    + " AND COALESCE({d}.transcript_source, '') != 'upstream')")

# Whisper-only rule of has_transcript(), unlike HAS_TRANSCRIPT_SQL (any form); {e} is the episodes alias.
TRANSCRIPT_AVAILABLE_SQL = (
    "EXISTS (SELECT 1 FROM episode_details td WHERE td.episode_id = {e}.id AND "  # noqa: S608
    + WHISPER_TRANSCRIPT_SQL.format(d="td") + ")")

# Servable means not held for manual approval; episodes is the only table with the column.
NOT_AWAITING_APPROVAL = "approval_pending_at IS NULL"


class FeedRenderDetails(NamedTuple):
    chapters: dict[str, str]
    applied_cuts: dict[str, str]
    flags: dict[str, tuple[bool, bool]]
    processing_summaries: dict[str, str]

# Episodes per discovery write transaction. One spanning a large archive feed
# held the write lock past other writers' 30s busy_timeout ("database is locked").
DISCOVERY_UPSERT_CHUNK = 50
_DETECTION_FILL_BUSY_MS = 1000
# ad_markers_json values that mean no markers (NULL is handled separately).
_NO_MARKERS = (None, '', '[]', 'null')

# Preference order when several existing rows fall inside the fuzzy match
# window: a row with real processing state wins over a bare discovered one.
_STATUS_MATCH_PRIORITY = {
    EpisodeStatus.PROCESSED.value: 2,
    EpisodeStatus.PROCESSING.value: 1,
    EpisodeStatus.STREAMED.value: 1,
}

# What a fresh start clears on an episode. Paths that keep part of it (crash resets, cancel,
# deferrals, failures) set their own columns.
EPISODE_FRESH_START = {
    'retry_count': 0, 'error_message': None, 'deferred_at': None, 'deferred_service': None,
    'rate_limited_since': None,
}
EPISODE_FRESH_START_SET_SQL = ', '.join(
    f"{column} = {'NULL' if value is None else value}" for column, value in EPISODE_FRESH_START.items())

# Shared SET clause for requeueing an episode to 'pending' (params: reprocess_mode,
# reprocess_requested_at). One definition so a new reset column cannot be added to
# one requeue path and missed by the other.
_REQUEUE_PENDING_SET_SQL = (
    f"status = 'pending', {EPISODE_FRESH_START_SET_SQL}, "
    "reprocess_mode = ?, reprocess_requested_at = ?, reprocess_source = NULL, "
    "updated_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now')"
)
# The retry of a failed episode: the same requeue, keeping the retry count and the rate-limit stamp.
_RETRY_PENDING_SET_SQL = _REQUEUE_PENDING_SET_SQL.replace(f"{EPISODE_FRESH_START_SET_SQL}, ", "")

# A regen stamp older than this belongs to a worker that died mid-run.
CHAPTERS_REGEN_STALE_SECONDS = 900


def _chapters_regen_cutoff() -> str:
    """Stamps at or below this are stale and can be taken over."""
    return (utc_now() - timedelta(seconds=CHAPTERS_REGEN_STALE_SECONDS)).strftime(ISO_FORMAT)

AD_DATA_NULL_SET_SQL = """SET ad_markers_json = NULL,
                   first_pass_prompt = NULL,
                   first_pass_response = NULL,
                   second_pass_prompt = NULL,
                   second_pass_response = NULL,
                   chapters_json = NULL,
                   transcript_vtt = NULL,
                   final_segments_json = NULL,
                   applied_cuts_json = NULL"""


def normalize_published_at(value: str | None) -> str | None:
    """Normalize a published_at value to ISO 8601 format.

    Reads ISO 8601, then RFC 2822 (e.g. 'Tue, 10 Mar 2026 19:10:06 PDT' or
    '10 Mar 2026 19:10:06 GMT'); a value neither reads is returned unchanged.
    """
    if not value:
        return value
    # Stored as true UTC: cross-feed ordering and the recents cutoff compare
    # these strings directly, so a publisher's local offset must not survive.
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        try:
            parsed = parsedate_to_datetime(value)
        except (ValueError, TypeError):
            return value
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc).strftime(ISO_FORMAT)


def _serialize_applied_cut(cut: dict) -> dict:
    """Trim an applied-cut dict to the fields persisted in applied_cuts_json.

    'replacement_duration' (see audio_processor.compute_applied_cuts) is kept only
    when present, so a legacy cut round-trips as {'start', 'end'}; a missing key
    falls back to the fixed beep clip length on read (utils.time.merge_cut_spans).
    """
    out = {'start': float(cut['start']), 'end': float(cut['end'])}
    replacement = cut.get('replacement_duration')
    if replacement is not None:
        out['replacement_duration'] = float(replacement)
    return out


def _fuzzy_index_key_and_dt(row: dict):
    """Normalized title and parsed published_at for a row, or (None, None)
    when either is missing so the row cannot ever fuzzy-match."""
    title = row.get('title')
    published = row.get('published_at')
    if not title or not published:
        return None, None
    dt = parse_iso_utc(published)
    if not dt:
        return None, None
    key = normalize_title_for_match(title)
    return (key, dt) if key else (None, None)


def _add_to_fuzzy_index(fuzzy_index: dict, row: dict) -> None:
    key, dt = _fuzzy_index_key_and_dt(row)
    if key is not None:
        fuzzy_index.setdefault(key, []).append((dt, row))


def _remove_from_fuzzy_index(fuzzy_index: dict, row: dict | None) -> None:
    """Drop the entry for row['episode_id'] from the bucket row's title maps to.

    Matches by id, not identity: titles are immutable once set (see
    _upsert_one_discovered_episode), so a stale copy shares its bucket with a fresh one."""
    if row is None:
        return
    key, _ = _fuzzy_index_key_and_dt(row)
    bucket = fuzzy_index.get(key) if key is not None else None
    if not bucket:
        return
    episode_id = row.get('episode_id')
    for i, (_, candidate) in enumerate(bucket):
        if candidate.get('episode_id') == episode_id:
            bucket.pop(i)
            break
    if not bucket:
        fuzzy_index.pop(key, None)


class PodcastNotFoundError(ValueError):
    """Raised when a write targets a podcast that no longer exists."""


class EpisodeMixin:
    """Episode management methods."""

    VALID_SORT_COLUMNS: ClassVar[set] = {'published_at', 'created_at', 'episode_number', 'title', 'status'}

    def get_episodes(self, slug: str, status: str = None,
                     limit: int = 50, offset: int = 0,
                     sort_by: str = 'created_at', sort_dir: str = 'desc',
                     search: str = '', selection: bool = False,
                     episode_ids: list[str] | None = None,
                     with_transcript_flag: bool = False) -> tuple[list[dict], int]:
        """Get episodes for a podcast with pagination and sorting.

        ``with_transcript_flag`` adds the per-row ``transcript_available`` column.

        ``episode_ids`` restricts the result to those episodes (still sorted
        and counted as usual); an empty list matches nothing. ``limit=None``
        returns every matching row.
        """
        conn = self.get_connection()

        # Get podcast ID
        podcast = self.get_podcast_row(slug)
        if not podcast:
            return [], 0

        podcast_id = podcast['id']

        # Build query
        where_clause = "WHERE e.podcast_id = ?"
        params = [podcast_id]

        if status and status != 'all':
            where_clause += " AND e.status = ?"
            params.append(status)

        if search:
            where_clause += " AND INSTR(LOWER(COALESCE(e.title, '')), LOWER(?)) > 0"
            params.append(search)

        if episode_ids is not None:
            if not episode_ids:
                return [], 0
            where_clause += f" AND e.episode_id IN ({','.join('?' * len(episode_ids))})"
            params.extend(episode_ids)

        # Get total count
        cursor = conn.execute(
            f"SELECT COUNT(*) FROM episodes e {where_clause}",  # noqa: S608
            params
        )
        total = cursor.fetchone()[0]

        # Build ORDER BY clause with whitelist validation
        sort_col = sort_by if sort_by in self.VALID_SORT_COLUMNS else 'created_at'
        sort_direction = 'ASC' if sort_dir == 'asc' else 'DESC'

        if sort_col == 'episode_number':
            order_clause = f"ORDER BY e.episode_number IS NULL, e.episode_number {sort_direction}"
        elif sort_col == 'published_at':
            order_clause = f"ORDER BY COALESCE(e.published_at, e.created_at) {sort_direction}"
        else:
            order_clause = f"ORDER BY e.{sort_col} {sort_direction}"

        # Get episodes
        pagination = ''
        if limit is not None:
            pagination = 'LIMIT ? OFFSET ?'
            params.extend([limit, offset])
        if selection:
            columns = 'e.episode_id, e.title, e.description, e.status, e.rss_duration'
        else:
            columns = f'e.*, {_PROCESSED_EPISODE_EXISTS_SQL} AS has_been_processed'
            if with_transcript_flag:
                columns += f', {TRANSCRIPT_AVAILABLE_SQL.format(e="e")} AS transcript_available'
        cursor = conn.execute(
            f"""SELECT {columns}
                FROM episodes e
                {where_clause}
                {order_clause}
                {pagination}""",  # noqa: S608
            params
        )

        episodes = [dict(row) for row in cursor.fetchall()]
        return episodes, total

    def has_episodes(self, slug: str) -> bool:
        """Whether a podcast has any episode rows at all, of any status."""
        podcast = self.get_podcast_row(slug)
        if not podcast:
            return False
        conn = self.get_connection()
        cursor = conn.execute(
            "SELECT 1 FROM episodes WHERE podcast_id = ? LIMIT 1", (podcast['id'],))
        return cursor.fetchone() is not None

    def get_latest_episodes_for_podcasts(self, podcast_ids: list[int],
                                         per_feed_limit: int) -> dict[int, list[dict]]:
        """Latest `per_feed_limit` episodes for each of `podcast_ids`, newest first.

        One ROW_NUMBER query ranks every feed at once. Ordering matches
        get_episodes: COALESCE(published_at, created_at) DESC, id DESC.
        """
        result: dict[int, list[dict]] = {pid: [] for pid in podcast_ids}
        if not podcast_ids:
            return result
        conn = self.get_connection()
        placeholders = ','.join('?' * len(podcast_ids))
        cursor = conn.execute(
            f"""SELECT e.*, {_PROCESSED_EPISODE_EXISTS_SQL} AS has_been_processed,
                       {TRANSCRIPT_AVAILABLE_SQL.format(e='e')} AS transcript_available
                FROM (
                    SELECT ep.*,
                           ROW_NUMBER() OVER (
                               PARTITION BY ep.podcast_id
                               ORDER BY COALESCE(ep.published_at, ep.created_at) DESC, ep.id DESC
                           ) AS rn
                    FROM episodes ep
                    WHERE ep.podcast_id IN ({placeholders})
                ) e
                WHERE e.rn <= ?
                ORDER BY e.podcast_id, e.rn""",  # noqa: S608
            [*podcast_ids, per_feed_limit]
        )
        for row in cursor.fetchall():
            row_dict = dict(row)
            result[row_dict['podcast_id']].append(row_dict)
        return result

    def get_episode(self, slug: str, episode_id: str) -> dict | None:
        """Get episode by slug and episode_id."""
        conn = self.get_connection()
        cursor = conn.execute(
            f"""SELECT e.*, p.slug, p.title AS podcast_title,
                      -- Fixed-width ISO stamps compare as strings; NULL yields NULL.
                      (e.chapters_regen_started_at > ?) AS chapters_regen_active,
                      {_PROCESSED_EPISODE_EXISTS_SQL} AS has_been_processed,
                      ed.transcript_text,
                      (ed.original_transcript_text IS NOT NULL) as has_original_transcript,
                      {HAS_TRANSCRIPT_SQL.format(a='ed')} AS has_transcript,
                      ed.transcript_vtt, ed.transcript_source, ed.transcript_source_url,
                      ed.chapters_json, ed.ad_markers_json,
                      ed.first_pass_response, ed.first_pass_prompt,
                      ed.second_pass_prompt, ed.second_pass_response,
                      ed.dai_differential_json
               FROM episodes e
               JOIN podcasts p ON e.podcast_id = p.id
               LEFT JOIN episode_details ed ON e.id = ed.episode_id
               WHERE p.slug = ? AND e.episode_id = ?""",  # noqa: S608
            (_chapters_regen_cutoff(), slug, episode_id)
        )
        row = cursor.fetchone()
        return dict(row) if row else None

    def get_episode_artwork_url(self, slug: str, episode_id: str) -> str | None:
        """The episode's publisher cover URL (one narrow row, no transcript join), or None."""
        row = self.get_connection().execute(
            """SELECT e.artwork_url FROM episodes e
               JOIN podcasts p ON e.podcast_id = p.id
               WHERE p.slug = ? AND e.episode_id = ?""",
            (slug, episode_id)).fetchone()
        return row['artwork_url'] if row else None

    def get_episode_neighbors(self, slug: str, episode_id: str) -> dict[str, dict | None]:
        """Adjacent episodes in the feed's default newest-first order.

        Order is (COALESCE(published_at, created_at), id); `id` breaks timestamp
        ties. 'previous' is the newer neighbor, 'next' the older; either is None
        at a feed boundary. Each ref is {'id': episode_id, 'title': title}.
        """
        empty = {'previous': None, 'next': None}
        podcast = self.get_podcast_row(slug)
        if not podcast:
            return empty
        podcast_id = podcast['id']
        conn = self.get_connection()

        cur = conn.execute(
            """SELECT id, COALESCE(published_at, created_at) AS k
               FROM episodes WHERE podcast_id = ? AND episode_id = ?""",
            (podcast_id, episode_id)
        ).fetchone()
        if not cur:
            return empty

        def _neighbor(comparison: str, direction: str) -> dict | None:
            row = conn.execute(
                f"""SELECT episode_id, title FROM episodes
                    WHERE podcast_id = ?
                      AND (COALESCE(published_at, created_at), id) {comparison} (?, ?)
                    ORDER BY COALESCE(published_at, created_at) {direction}, id {direction}
                    LIMIT 1""",  # noqa: S608
                (podcast_id, cur['k'], cur['id'])
            ).fetchone()
            return {'id': row['episode_id'], 'title': row['title']} if row else None

        return {
            'previous': _neighbor('>', 'ASC'),   # newer: smallest key above current
            'next': _neighbor('<', 'DESC'),      # older: largest key below current
        }

    def get_episode_statuses_for_podcast(
            self, slug: str, podcast_id: int | None = None,
    ) -> tuple[dict[str, str], dict[tuple[str, str], str]]:
        """Bulk-load episode statuses for a podcast (lightweight, no JOINs to details).

        Returns ({episode_id: status}, {(title, published_at): episode_id} for dedup).
        """
        conn = self.get_connection()
        if podcast_id is None:
            podcast = self.get_podcast_row(slug)
            if not podcast:
                return {}, {}
            podcast_id = podcast['id']

        cursor = conn.execute(
            "SELECT episode_id, status, title, published_at FROM episodes WHERE podcast_id = ?",
            (podcast_id,)
        )
        id_to_status = {}
        title_date_to_id = {}
        for row in cursor.fetchall():
            id_to_status[row['episode_id']] = row['status']
            if row['title'] and row['published_at']:
                title_date_to_id[(row['title'], row['published_at'])] = row['episode_id']
        return id_to_status, title_date_to_id

    def upsert_episode(self, slug: str, episode_id: str, defer_index: bool = False,
                       commit: bool = True, **kwargs) -> int:
        """Insert or update an episode, returning its database ID. defer_index leaves a
        new row out of the search index so a bulk caller can index the batch itself."""
        conn = self.get_connection()

        if kwargs.get('published_at'):
            kwargs['published_at'] = normalize_published_at(kwargs['published_at'])

        # Get podcast ID
        podcast = self.get_podcast_row(slug)
        if not podcast:
            raise PodcastNotFoundError(f"Podcast not found: {slug}")

        podcast_id = podcast['id']

        # Check if episode exists
        cursor = conn.execute(
            "SELECT id FROM episodes WHERE podcast_id = ? AND episode_id = ?",
            (podcast_id, episode_id)
        )
        row = cursor.fetchone()

        if row:
            # Update existing episode
            db_id = row['id']
            # Provenance travels with the stamp: a write that re-stamps
            # reprocess_requested_at without naming a source clears the old one.
            if 'reprocess_requested_at' in kwargs and 'reprocess_source' not in kwargs:
                kwargs = dict(kwargs, reprocess_source=None)
            if kwargs:
                fields = []
                values = []
                for key, value in kwargs.items():
                    if key in ('original_url', 'title', 'description', 'status', 'processed_file',
                               'original_file', 'processed_at', 'processed_version',
                               'original_duration', 'new_duration',
                               'ads_removed', 'ads_removed_firstpass', 'ads_removed_secondpass',
                               'error_message', 'ad_detection_status', 'artwork_url',
                               'reprocess_mode', 'reprocess_requested_at', 'retry_count',
                               'published_at', 'episode_number',
                               'deferred_at', 'deferred_service', 'rate_limited_since', 'detection_degraded',
                               'low_yield_rerun_at', 'reprocess_source',
                               'season_number', 'p20_item_json',
                               'pending_recut_at', 'chapters_regen_error',
                               'processed_size_bytes', 'first_fetched_at', 'yt_metadata_at',
                               'approval_pending_at', 'approved_at', 'processed_mode',
                               'passthrough_enabled'):
                        # A caller without the cover (queue, reprocess) must not blank the stored one.
                        fields.append("artwork_url = COALESCE(NULLIF(?, ''), artwork_url)" if key == 'artwork_url'
                                      else f"{key} = ?")
                        values.append(redact_error(value) if key in _ERROR_KEYS and isinstance(value, str) else value)

                if fields:
                    fields.append("updated_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now')")
                    values.append(db_id)
                    conn.execute(
                        f"UPDATE episodes SET {', '.join(fields)} WHERE id = ?",  # noqa: S608
                        values
                    )
                    if commit:
                        conn.commit()
        else:
            # Insert new episode
            cursor = conn.execute(
                """INSERT INTO episodes
                   (podcast_id, episode_id, original_url, title, description, status,
                    processed_file, processed_at, original_duration,
                    new_duration, ads_removed, ads_removed_firstpass, ads_removed_secondpass,
                    error_message, ad_detection_status, artwork_url, episode_number,
                    retry_count, published_at, deferred_at, deferred_service,
                    reprocess_requested_at, reprocess_source,
                    season_number, p20_item_json, original_file)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    podcast_id,
                    episode_id,
                    kwargs.get('original_url', ''),
                    kwargs.get('title'),
                    kwargs.get('description'),
                    kwargs.get('status', 'pending'),
                    kwargs.get('processed_file'),
                    kwargs.get('processed_at'),
                    kwargs.get('original_duration'),
                    kwargs.get('new_duration'),
                    kwargs.get('ads_removed', 0),
                    kwargs.get('ads_removed_firstpass', 0),
                    kwargs.get('ads_removed_secondpass', 0),
                    redact_error(kwargs.get('error_message')),
                    kwargs.get('ad_detection_status'),
                    kwargs.get('artwork_url'),
                    kwargs.get('episode_number'),
                    kwargs.get('retry_count', 0),
                    kwargs.get('published_at'),
                    kwargs.get('deferred_at'),
                    kwargs.get('deferred_service'),
                    kwargs.get('reprocess_requested_at'),
                    kwargs.get('reprocess_source'),
                    kwargs.get('season_number'),
                    kwargs.get('p20_item_json'),
                    kwargs.get('original_file'),
                )
            )
            db_id = cursor.lastrowid
            if not defer_index:
                # Indexed on the open connection so the insert and its index row
                # land in one transaction.
                self.index_episodes([(episode_id, slug)], conn=conn)
            if commit:
                conn.commit()

        return db_id

    def _get_episode_db_id(self, slug: str, episode_id: str) -> int | None:
        """Resolve (slug, episode_id) to the episodes.id PK, or None; skips episode_details.
        """
        conn = self.get_connection()
        cursor = conn.execute(
            """SELECT e.id FROM episodes e
               JOIN podcasts p ON e.podcast_id = p.id
               WHERE p.slug = ? AND e.episode_id = ?""",
            (slug, episode_id)
        )
        row = cursor.fetchone()
        return row['id'] if row else None

    def set_episode_rating(self, slug: str, episode_id: str, rating: int | None,
                           notes: str | None = None) -> bool:
        """Store or (rating None) clear the quality rating, notes and stamp."""
        db_id = self._get_episode_db_id(slug, episode_id)
        if not db_id:
            return False
        conn = self.get_connection()
        conn.execute(
            "UPDATE episodes SET quality_rating = ?, quality_notes = ?, quality_rated_at = ? WHERE id = ?",
            (rating, notes if rating is not None else None,
             utc_now_iso() if rating is not None else None, db_id))
        conn.commit()
        return True

    def get_rated_episodes(self, start_iso: str, end_iso: str, limit: int) -> list[dict]:
        """Episodes rated inside [start_iso, end_iso], newest rating first."""
        rows = self.get_connection().execute(
            """SELECT p.slug, e.episode_id, e.title, e.quality_rating, e.quality_notes,
                      e.quality_rated_at, ed.ad_markers_json
               FROM episodes e
               JOIN podcasts p ON e.podcast_id = p.id
               LEFT JOIN episode_details ed ON e.id = ed.episode_id
               WHERE e.quality_rating IS NOT NULL
                 AND e.quality_rated_at >= ? AND e.quality_rated_at <= ?
               ORDER BY e.quality_rated_at DESC LIMIT ?""", (start_iso, end_iso, limit)).fetchall()
        return [dict(r) for r in rows]

    def get_episode_state(self, slug: str, episode_id: str) -> dict | None:
        """Just the fields a caller needs to decide whether to act on an episode."""
        conn = self.get_connection()
        cursor = conn.execute(
            """SELECT e.status, e.processed_version, e.passthrough_enabled, e.reprocess_mode,
                      (ed.transcript_vtt IS NOT NULL) AS has_transcript_vtt
               FROM episodes e
               JOIN podcasts p ON e.podcast_id = p.id
               LEFT JOIN episode_details ed ON e.id = ed.episode_id
               WHERE p.slug = ? AND e.episode_id = ?""",
            (slug, episode_id)
        )
        row = cursor.fetchone()
        return dict(row) if row else None

    def get_episode_cut_state(self, slug: str, episode_id: str) -> dict | None:
        """The columns that say which cut of an episode a listener could play: podcast id, file, version, approval hold."""
        row = self.get_connection().execute(
            """SELECT e.podcast_id, e.processed_file, e.processed_version, e.approval_pending_at
               FROM episodes e JOIN podcasts p ON e.podcast_id = p.id
               WHERE p.slug = ? AND e.episode_id = ?""", (slug, episode_id)).fetchone()
        return dict(row) if row else None

    def get_episode_stream_state(self, slug: str, episode_id: str) -> dict | None:
        """The episode columns the streaming paths read, without transcripts, prompts or markers."""
        row = self.get_connection().execute(
            """SELECT e.episode_id, e.status, e.approval_pending_at, e.approved_at, e.retry_count,
                      e.updated_at, e.passthrough_enabled, e.processed_version, e.processed_file, e.processed_at, e.reprocess_mode,
                      e.reprocess_source, e.title, e.description, e.original_url, e.artwork_url,
                      e.published_at, e.original_duration, e.rss_duration
               FROM episodes e JOIN podcasts p ON e.podcast_id = p.id
               WHERE p.slug = ? AND e.episode_id = ?""",
            (slug, episode_id)).fetchone()
        return dict(row) if row else None

    def bump_episode_retry_count_in(self, conn, slug: str, episode_id: str) -> None:
        """Increment retry_count inside the caller's transaction."""
        conn.execute(
            "UPDATE episodes SET retry_count = COALESCE(retry_count, 0) + 1 "
            "WHERE episode_id = ? AND podcast_id = (SELECT id FROM podcasts WHERE slug = ?)",
            (episode_id, slug))

    def claim_chapters_regen(self, slug: str, episode_id: str) -> str | None:
        """Stamp a chapter regeneration as in flight and return the stamp that owns
        it. None when a fresh stamp exists or the episode is processing; a stale
        stamp is taken over."""
        conn = self.get_connection()
        stamp = utc_now_iso()
        cursor = conn.execute(
            """UPDATE episodes
               SET chapters_regen_started_at = ?, chapters_regen_error = NULL
               WHERE episode_id = ?
                 AND podcast_id = (SELECT id FROM podcasts WHERE slug = ?)
                 AND status != 'processing'
                 AND (chapters_regen_started_at IS NULL
                      OR chapters_regen_started_at <= ?)""",
            (stamp, episode_id, slug, _chapters_regen_cutoff())
        )
        conn.commit()
        return stamp if cursor.rowcount == 1 else None

    def finish_chapters_regen(self, slug: str, episode_id: str, stamp: str,
                              error: str | None = None):
        """Clear the in-flight stamp; error is kept until the next run starts.
        A stamp taken over by a newer run no longer matches, so its state stands."""
        conn = self.get_connection()
        cursor = conn.execute(
            """UPDATE episodes
               SET chapters_regen_started_at = NULL, chapters_regen_error = ?
               WHERE episode_id = ?
                 AND podcast_id = (SELECT id FROM podcasts WHERE slug = ?)
                 AND chapters_regen_started_at = ?""",
            (redact_error(error), episode_id, slug, stamp)
        )
        conn.commit()
        if cursor.rowcount == 0:
            logger.info(f"[{slug}:{episode_id}] Chapter regen stamp {stamp} was taken over; "
                        f"outcome dropped (error={redact_error(error)})")

    def clear_chapters_regen_stamps(self) -> int:
        """Drop every in-flight stamp; a restart killed the threads behind them."""
        conn = self.get_connection()
        cursor = conn.execute(
            """UPDATE episodes SET chapters_regen_started_at = NULL
               WHERE chapters_regen_started_at IS NOT NULL"""
        )
        conn.commit()
        return cursor.rowcount

    def save_episode_details(self, slug: str, episode_id: str,
                            transcript_text: str = None,
                            transcript_vtt: str = None,
                            chapters_json: str = None,
                            ad_markers: list[dict] = None,
                            first_pass_response: str = None,
                            first_pass_prompt: str = None,
                            second_pass_prompt: str = None,
                            second_pass_response: str = None,
                            pending_review_count: int | None = None):
        """Save or update episode details (transcript, VTT, chapters, ad markers, pass data).

        pending_review_count, when given, is written to episodes.pending_review_count
        (denormalized so list views skip per-row JSON parsing).
        """
        conn = self.get_connection()

        db_episode_id = self._get_episode_db_id(slug, episode_id)
        if not db_episode_id:
            raise ValueError(f"Episode not found: {slug}/{episode_id}")

        # Check if details exist
        cursor = conn.execute(
            "SELECT id FROM episode_details WHERE episode_id = ?",
            (db_episode_id,)
        )
        row = cursor.fetchone()

        ad_markers_json_str = json.dumps(ad_markers) if ad_markers is not None else None

        if row:
            # Update existing
            updates = []
            values = []
            if transcript_text is not None:
                updates.append("transcript_text = ?")
                values.append(transcript_text)
            if transcript_vtt is not None:
                updates.append("transcript_vtt = ?")
                values.append(transcript_vtt)
            if chapters_json is not None:
                updates.append("chapters_json = ?")
                values.append(chapters_json)
            if ad_markers_json_str is not None:
                updates.append("ad_markers_json = ?")
                values.append(ad_markers_json_str)
            if first_pass_response is not None:
                updates.append("first_pass_response = ?")
                values.append(first_pass_response)
            if first_pass_prompt is not None:
                updates.append("first_pass_prompt = ?")
                values.append(first_pass_prompt)
            if second_pass_prompt is not None:
                updates.append("second_pass_prompt = ?")
                values.append(second_pass_prompt)
            if second_pass_response is not None:
                updates.append("second_pass_response = ?")
                values.append(second_pass_response)

            if updates:
                values.append(row['id'])
                conn.execute(
                    f"UPDATE episode_details SET {', '.join(updates)} WHERE id = ?",  # noqa: S608
                    values
                )
        else:
            # Insert new
            conn.execute(
                """INSERT INTO episode_details
                   (episode_id, transcript_text, transcript_vtt, chapters_json,
                    ad_markers_json, first_pass_response, first_pass_prompt,
                    second_pass_prompt, second_pass_response)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (db_episode_id, transcript_text, transcript_vtt, chapters_json,
                 ad_markers_json_str, first_pass_response, first_pass_prompt,
                 second_pass_prompt, second_pass_response)
            )

        # pending_review_count lives in episodes (denormalized; avoids JSON parse in list)
        if pending_review_count is not None:
            conn.execute(
                "UPDATE episodes SET pending_review_count = ? WHERE id = ?",
                (pending_review_count, db_episode_id)
            )

        # Refs and markers commit together, so a failed write leaves neither changed
        try:
            if ad_markers is not None:
                replace_marker_refs(conn, db_episode_id, ad_markers)
                self.replace_pattern_cuts(conn, slug, episode_id, ad_markers)
            conn.commit()
        except Exception:
            conn.rollback()
            raise

    def save_original_transcript(self, slug: str, episode_id: str, transcript_text: str):
        """Save original (pre-cut) transcript. Write-once: never overwrites an existing value."""
        conn = self.get_connection()

        db_episode_id = self._get_episode_db_id(slug, episode_id)
        if not db_episode_id:
            logger.warning(f"Episode not found for original transcript: {slug}/{episode_id}")
            return

        # Atomic upsert with write-once guard: inserts if no row exists,
        # otherwise sets original_transcript_text only if still NULL.
        conn.execute(
            """INSERT INTO episode_details (episode_id, original_transcript_text)
               VALUES (?, ?)
               ON CONFLICT(episode_id) DO UPDATE
               SET original_transcript_text = COALESCE(
                   episode_details.original_transcript_text, excluded.original_transcript_text
               )""",
            (db_episode_id, transcript_text)
        )

        conn.commit()
        logger.debug(f"[{slug}:{episode_id}] Saved original transcript to database")

    def save_repaired_original_transcript(self, slug: str, episode_id: str,
                                          transcript_text: str, segments: list[dict]):
        """Overwrite the original transcript and segments with a hole/tail repair of the same transcription."""
        conn = self.get_connection()
        db_episode_id = self._get_episode_db_id(slug, episode_id)
        if not db_episode_id:
            return
        conn.execute(
            """INSERT INTO episode_details (episode_id, original_transcript_text, original_segments_json)
               VALUES (?, ?, ?)
               ON CONFLICT(episode_id) DO UPDATE
               SET original_transcript_text = excluded.original_transcript_text,
                   original_segments_json = excluded.original_segments_json""",
            (db_episode_id, transcript_text, json.dumps(segments))
        )
        conn.commit()

    def get_repair_holes(self, slug: str, episode_id: str) -> list[dict]:
        """Holes already re-transcribed without finding speech: [{start, end, reason}]."""
        conn = self.get_connection()
        row = conn.execute(
            """SELECT ed.repair_holes_json FROM episode_details ed
               JOIN episodes e ON ed.episode_id = e.id
               JOIN podcasts p ON e.podcast_id = p.id
               WHERE p.slug = ? AND e.episode_id = ?""",
            (slug, episode_id)
        ).fetchone()
        if not row or not row['repair_holes_json']:
            return []
        try:
            holes = json.loads(row['repair_holes_json'])
        except (TypeError, ValueError):
            return []
        return holes if isinstance(holes, list) else []

    def add_repair_holes(self, slug: str, episode_id: str, holes: list[dict],
                         replace: bool = False):
        """Append (or with replace, set) the holes that yielded no speech."""
        if not holes and not replace:
            return
        db_episode_id = self._get_episode_db_id(slug, episode_id)
        if not db_episode_id:
            return
        prior = [] if replace else self.get_repair_holes(slug, episode_id)
        merged = prior + list(holes)
        conn = self.get_connection()
        conn.execute(
            """INSERT INTO episode_details (episode_id, repair_holes_json) VALUES (?, ?)
               ON CONFLICT(episode_id) DO UPDATE SET repair_holes_json = excluded.repair_holes_json""",
            (db_episode_id, json.dumps(merged))
        )
        conn.commit()

    def get_original_transcript(self, slug: str, episode_id: str) -> str:
        """Get original (pre-cut) transcript text, or None."""
        conn = self.get_connection()
        cursor = conn.execute(
            """SELECT ed.original_transcript_text FROM episode_details ed
               JOIN episodes e ON ed.episode_id = e.id
               JOIN podcasts p ON e.podcast_id = p.id
               WHERE p.slug = ? AND e.episode_id = ?""",
            (slug, episode_id)
        )
        row = cursor.fetchone()
        return row['original_transcript_text'] if row else None

    def save_original_segments(self, slug: str, episode_id: str, segments: list[dict]):
        """Save original (pre-cut) Whisper segments as JSON. Write-once."""
        conn = self.get_connection()

        db_episode_id = self._get_episode_db_id(slug, episode_id)
        if not db_episode_id:
            logger.warning(f"Episode not found for original segments: {slug}/{episode_id}")
            return

        segments_json = json.dumps(segments)
        conn.execute(
            """INSERT INTO episode_details (episode_id, original_segments_json)
               VALUES (?, ?)
               ON CONFLICT(episode_id) DO UPDATE
               SET original_segments_json = COALESCE(
                   episode_details.original_segments_json, excluded.original_segments_json
               )""",
            (db_episode_id, segments_json)
        )

        conn.commit()
        logger.debug(f"[{slug}:{episode_id}] Saved {len(segments)} original segments to database")

    def save_processing_assets(self, slug, episode_id, assets):
        """Publish a validated asset set in one episode-details update."""
        fields = {
            'final_segments': 'final_segments_json', 'chapters': 'chapters_json',
            'applied_cuts': 'applied_cuts_json', 'transcript_vtt': 'transcript_vtt',
            'transcript_text': 'transcript_text', 'transcript_source': 'transcript_source',
            'original_segments': 'original_segments_json',
            'upstream_transcript': 'upstream_transcript_json',
            'transcript_source_url': 'transcript_source_url',
        }
        json_keys = ('final_segments', 'chapters', 'applied_cuts',
                     'original_segments', 'upstream_transcript')
        if not assets or any(key not in fields for key in assets):
            raise ValueError('Invalid processing asset fields')
        identifier = self._get_episode_db_id(slug, episode_id)
        if identifier is None:
            raise ValueError('Episode not found for asset publication')
        keys = tuple(fields)
        normalized = {**assets}
        if normalized.get('applied_cuts') is not None:
            normalized['applied_cuts'] = [_serialize_applied_cut(cut) for cut in normalized['applied_cuts']]
        if isinstance(normalized.get('upstream_transcript'), dict):
            normalized['upstream_transcript'] = json.loads(
                redact_json_error(json.dumps(normalized['upstream_transcript'])))
        values = [None if normalized.get(key) is None else
                  json.dumps(normalized[key]) if key in json_keys
                  else assets[key] for key in keys]
        present = [key in assets for key in keys]
        conn = self.get_connection()
        if 'applied_cuts' in assets:
            self.listening_backfill_original_positions(conn, [identifier])
        conn.execute(
            """INSERT INTO episode_details
               (episode_id, final_segments_json, chapters_json, applied_cuts_json,
                transcript_vtt, transcript_text, transcript_source,
                original_segments_json, upstream_transcript_json, transcript_source_url)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(episode_id) DO UPDATE SET
               final_segments_json = CASE WHEN ? THEN excluded.final_segments_json ELSE final_segments_json END,
               chapters_json = CASE WHEN ? THEN excluded.chapters_json ELSE chapters_json END,
               applied_cuts_json = CASE WHEN ? THEN excluded.applied_cuts_json ELSE applied_cuts_json END,
               transcript_vtt = CASE WHEN ? THEN excluded.transcript_vtt ELSE transcript_vtt END,
               transcript_text = CASE WHEN ? THEN excluded.transcript_text ELSE transcript_text END,
               transcript_source = CASE WHEN ? THEN excluded.transcript_source ELSE transcript_source END,
               original_segments_json = CASE WHEN ? THEN excluded.original_segments_json ELSE original_segments_json END,
               upstream_transcript_json = CASE WHEN ? THEN excluded.upstream_transcript_json ELSE upstream_transcript_json END,
               transcript_source_url = CASE WHEN ? THEN excluded.transcript_source_url ELSE transcript_source_url END""",
            (identifier, *values, *present),
        )
        conn.commit()

    def save_final_segments(self, slug: str, episode_id: str, segments: list[dict]):
        """Save final (post-cut) segments as JSON. Overwrites on reprocess."""
        conn = self.get_connection()

        db_episode_id = self._get_episode_db_id(slug, episode_id)
        if not db_episode_id:
            logger.warning(f"Episode not found for final segments: {slug}/{episode_id}")
            return

        segments_json = json.dumps(segments)
        conn.execute(
            """INSERT INTO episode_details (episode_id, final_segments_json)
               VALUES (?, ?)
               ON CONFLICT(episode_id) DO UPDATE
               SET final_segments_json = excluded.final_segments_json""",
            (db_episode_id, segments_json)
        )

        conn.commit()
        logger.debug(f"[{slug}:{episode_id}] Saved {len(segments)} final segments to database")

    def save_applied_cuts(self, slug: str, episode_id: str, cuts: list[dict]):
        """Save the applied cut list (original-episode coordinates) the served chapters were generated against.

        Overwrites on reprocess/recut. The recut chapter remap loads this instead
        of rebuilding it from was_cut markers (which drop trusted sub-10s cuts and
        cannot reproduce pass-2 boundary shifts). A span's 'replacement_duration'
        (beep clip length, or the span's own length for 'beep') is kept when present
        so merge_cut_spans reads it per span; cuts without it round-trip as {start, end}.
        """
        conn = self.get_connection()

        db_episode_id = self._get_episode_db_id(slug, episode_id)
        if not db_episode_id:
            logger.warning(f"Episode not found for applied cuts: {slug}/{episode_id}")
            return

        cuts_json = json.dumps([_serialize_applied_cut(c) for c in cuts])
        self.listening_backfill_original_positions(conn, [db_episode_id])
        conn.execute(
            """INSERT INTO episode_details (episode_id, applied_cuts_json)
               VALUES (?, ?)
               ON CONFLICT(episode_id) DO UPDATE
               SET applied_cuts_json = excluded.applied_cuts_json""",
            (db_episode_id, cuts_json)
        )

        conn.commit()
        logger.debug(f"[{slug}:{episode_id}] Saved {len(cuts)} applied cut(s) to database")

    def save_chapters_and_applied_cuts(self, slug: str, episode_id: str,
                                       chapters_json: str, cuts: list[dict]):
        """Persist chapters JSON and the applied cut list it was generated against in one upsert.

        They must move together: fresh chapters with stale cuts would make the
        next recut remap through the wrong cut list and ship wrong timestamps,
        whereas both old is merely stale-but-consistent.
        """
        conn = self.get_connection()

        db_episode_id = self._get_episode_db_id(slug, episode_id)
        if not db_episode_id:
            logger.warning(f"Episode not found for chapters+applied cuts: {slug}/{episode_id}")
            return

        cuts_json = json.dumps([_serialize_applied_cut(c) for c in cuts])
        self.listening_backfill_original_positions(conn, [db_episode_id])
        conn.execute(
            """INSERT INTO episode_details (episode_id, chapters_json, applied_cuts_json)
               VALUES (?, ?, ?)
               ON CONFLICT(episode_id) DO UPDATE
               SET chapters_json = excluded.chapters_json,
                   applied_cuts_json = excluded.applied_cuts_json""",
            (db_episode_id, chapters_json, cuts_json)
        )

        conn.commit()
        logger.debug(f"[{slug}:{episode_id}] Saved chapters JSON + {len(cuts)} applied cut(s) atomically")

    def get_applied_cuts(self, slug: str, episode_id: str) -> list[dict] | None:
        """Get the persisted applied cut list, or None when never persisted.

        None (NULL) means no authoritative cuts exist (rendered before the column
        existed, or cleared for reprocess); the recut remap must skip, not treat it
        as an empty list. A persisted [] is authoritative (nothing was cut).
        """
        conn = self.get_connection()
        cursor = conn.execute(
            """SELECT ed.applied_cuts_json FROM episode_details ed
               JOIN episodes e ON ed.episode_id = e.id
               JOIN podcasts p ON e.podcast_id = p.id
               WHERE p.slug = ? AND e.episode_id = ?""",
            (slug, episode_id)
        )
        row = cursor.fetchone()
        if not row or row['applied_cuts_json'] is None:
            return None
        return parse_applied_cuts(row['applied_cuts_json'])

    def get_original_segments(self, slug: str, episode_id: str) -> list[dict] | None:
        """Get original (pre-cut) Whisper segments as a list, or None."""
        conn = self.get_connection()
        cursor = conn.execute(
            """SELECT ed.original_segments_json FROM episode_details ed
               JOIN episodes e ON ed.episode_id = e.id
               JOIN podcasts p ON e.podcast_id = p.id
               WHERE p.slug = ? AND e.episode_id = ?""",
            (slug, episode_id)
        )
        row = cursor.fetchone()
        if not row or not row['original_segments_json']:
            return None
        return json.loads(row['original_segments_json'])

    def get_final_segments(self, slug: str, episode_id: str) -> list[dict] | None:
        """Get final (post-cut) segments as a list, or None."""
        conn = self.get_connection()
        cursor = conn.execute(
            """SELECT ed.final_segments_json FROM episode_details ed
               JOIN episodes e ON ed.episode_id = e.id
               JOIN podcasts p ON e.podcast_id = p.id
               WHERE p.slug = ? AND e.episode_id = ?""",
            (slug, episode_id)
        )
        row = cursor.fetchone()
        if not row or not row['final_segments_json']:
            return None
        return json.loads(row['final_segments_json'])

    def get_transcript_for_timestamps(self, slug: str, episode_id: str) -> str:
        """Get the best transcript for timestamp-based extraction.

        Prefers the original (pre-cut) transcript so ad timestamps align; falls
        back to the edited one for episodes processed before v1.0.51.
        """
        conn = self.get_connection()
        cursor = conn.execute(
            """SELECT COALESCE(ed.original_transcript_text, ed.transcript_text)
                      AS transcript
               FROM episode_details ed
               JOIN episodes e ON ed.episode_id = e.id
               JOIN podcasts p ON e.podcast_id = p.id
               WHERE p.slug = ? AND e.episode_id = ?""",
            (slug, episode_id)
        )
        row = cursor.fetchone()
        return row['transcript'] if row else None

    _DETAIL_JSON_UPSERT = {
        'audio_analysis_json': """
            INSERT INTO episode_details (episode_id, audio_analysis_json)
            VALUES (?, ?)
            ON CONFLICT(episode_id) DO UPDATE
            SET audio_analysis_json = excluded.audio_analysis_json""",
        'dai_differential_json': """
            INSERT INTO episode_details (episode_id, dai_differential_json)
            VALUES (?, ?)
            ON CONFLICT(episode_id) DO UPDATE
            SET dai_differential_json = excluded.dai_differential_json""",
        'upstream_transcript_json': """
            INSERT INTO episode_details (episode_id, upstream_transcript_json)
            VALUES (?, ?)
            ON CONFLICT(episode_id) DO UPDATE
            SET upstream_transcript_json = excluded.upstream_transcript_json""",
    }

    def _upsert_episode_detail_json(self, slug, episode_id, column, value) -> bool:
        """Set one JSON column on episode_details in a single immediate
        transaction, so a locked write rolls back instead of leaking (#566)."""
        db_episode_id = self._get_episode_db_id(slug, episode_id)
        if not db_episode_id:
            logger.warning(f"Episode not found for {column}: {slug}/{episode_id}")
            return False
        with self.transaction(immediate=True) as conn:
            if column in _DETAIL_ERROR_JSON:
                value = redact_json_error(value)
            conn.execute(self._DETAIL_JSON_UPSERT[column], (db_episode_id, value))
        return True

    def save_episode_audio_analysis(self, slug: str, episode_id: str, audio_analysis_json: str):
        """Save audio analysis results for an episode."""
        if self._upsert_episode_detail_json(slug, episode_id, 'audio_analysis_json', audio_analysis_json):
            logger.debug(f"[{slug}:{episode_id}] Saved audio analysis to database")

    def get_episode_audio_analysis(self, slug: str, episode_id: str):
        """Return the raw audio_analysis_json for an episode, or None."""
        conn = self.get_connection()
        db_episode_id = self._get_episode_db_id(slug, episode_id)
        if not db_episode_id:
            return None
        row = conn.execute(
            "SELECT audio_analysis_json FROM episode_details WHERE episode_id = ?",
            (db_episode_id,),
        ).fetchone()
        return row['audio_analysis_json'] if row else None

    def get_episode_splice_calibration(self, slug: str, episode_id: str) -> dict | None:
        """The stored splice_evidence calibration for an episode, or None."""
        db_episode_id = self._get_episode_db_id(slug, episode_id)
        if not db_episode_id:
            return None
        row = self.get_connection().execute(
            "SELECT CASE WHEN json_valid(audio_analysis_json) THEN json_extract("
            "audio_analysis_json, '$.splice_evidence.calibration') END AS calibration "
            "FROM episode_details WHERE episode_id = ?",
            (db_episode_id,),
        ).fetchone()
        try:
            calibration = json.loads(row['calibration']) if row and row['calibration'] else None
        except (TypeError, ValueError):
            return None
        return calibration if isinstance(calibration, dict) else None

    def save_episode_dai_differential(self, slug: str, episode_id: str,
                                      dai_differential_json: str):
        """Save the cross-fetch differential result for an episode."""
        if self._upsert_episode_detail_json(slug, episode_id, 'dai_differential_json', dai_differential_json):
            logger.debug(f"[{slug}:{episode_id}] Saved DAI differential to database")

    def get_episode_dai_differential(self, slug: str, episode_id: str):
        """Return the raw dai_differential_json for an episode, or None."""
        conn = self.get_connection()
        db_episode_id = self._get_episode_db_id(slug, episode_id)
        if not db_episode_id:
            return None
        row = conn.execute(
            "SELECT dai_differential_json FROM episode_details WHERE episode_id = ?",
            (db_episode_id,),
        ).fetchone()
        return row['dai_differential_json'] if row else None

    def save_episode_upstream_transcript(self, slug: str, episode_id: str, payload: dict):
        """Save the upstream transcript differential result for an episode."""
        if self._upsert_episode_detail_json(
                slug, episode_id, 'upstream_transcript_json', json.dumps(payload)):
            logger.debug(f"[{slug}:{episode_id}] Saved upstream transcript diff to database")

    def get_episode_upstream_transcript(self, slug: str, episode_id: str) -> dict | None:
        """Return the parsed upstream_transcript_json for an episode, or None."""
        conn = self.get_connection()
        db_episode_id = self._get_episode_db_id(slug, episode_id)
        if not db_episode_id:
            return None
        row = conn.execute(
            "SELECT upstream_transcript_json FROM episode_details WHERE episode_id = ?",
            (db_episode_id,),
        ).fetchone()
        if not row or not row['upstream_transcript_json']:
            return None
        try:
            return json.loads(row['upstream_transcript_json'])
        except (TypeError, ValueError):
            return None

    def get_transcribed_details_created_at(self, slug: str, episode_id: str) -> str | None:
        """created_at of the details row, when it holds a transcript.

        A forced re-transcription recreates the row, so one newer than the
        reprocess request holds that request's transcript and a retry may reuse it.
        """
        db_episode_id = self._get_episode_db_id(slug, episode_id)
        if not db_episode_id:
            return None
        row = self.get_connection().execute(
            """SELECT created_at FROM episode_details
               WHERE episode_id = ? AND transcript_text IS NOT NULL""",
            (db_episode_id,)
        ).fetchone()
        return row['created_at'] if row else None

    def clear_episode_details(self, slug: str, episode_id: str,
                              *, commit: bool = True):
        """Clear transcript and ad markers for an episode."""
        conn = self.get_connection()

        db_episode_id = self._get_episode_db_id(slug, episode_id)
        if not db_episode_id:
            return

        self.listening_backfill_original_positions(conn, [db_episode_id])
        conn.execute(
            "DELETE FROM episode_details WHERE episode_id = ?",
            (db_episode_id,)
        )
        conn.execute(
            "UPDATE episodes SET pending_review_count = 0 WHERE id = ?",
            (db_episode_id,)
        )
        if commit:
            conn.commit()
        logger.debug(f"[{slug}:{episode_id}] Cleared episode details from database")

    def clear_episode_ad_data(self, slug: str, episode_id: str):
        """Clear ad-detection outputs and regenerated assets, preserving the transcript (#349 LLM-only reprocess).

        Nulls what the detection and cut stages regenerate (ad markers, both LLM
        passes, chapters, VTT, post-cut segments) but keeps ``transcript_text``,
        ``original_transcript_text`` and ``original_segments_json`` so
        ``_download_and_transcribe`` skips re-transcription. Unlike
        ``clear_episode_details`` it UPDATEs to NULL instead of deleting the row.
        """
        conn = self.get_connection()

        db_episode_id = self._get_episode_db_id(slug, episode_id)
        if not db_episode_id:
            return

        self.listening_backfill_original_positions(conn, [db_episode_id])
        conn.execute(
            f"""UPDATE episode_details
               {AD_DATA_NULL_SET_SQL}
               WHERE episode_id = ?""",
            (db_episode_id,)
        )
        conn.execute(
            "UPDATE episodes SET pending_review_count = 0 WHERE id = ?",
            (db_episode_id,)
        )
        conn.commit()
        logger.debug(
            f"[{slug}:{episode_id}] Cleared ad-detection data "
            f"(transcript preserved) from database"
        )

    def has_transcript(self, slug: str, episode_id: str) -> bool:
        """True if a non-empty Whisper transcript is saved, without loading the blob (gates #349 LLM-only reprocess).

        Matches ``storage.get_transcript``'s truthiness; a publisher transcript has no word timings and never counts.
        """
        db_episode_id = self._get_episode_db_id(slug, episode_id)
        if not db_episode_id:
            return False
        conn = self.get_connection()
        row = conn.execute(
            "SELECT 1 FROM episode_details d WHERE d.episode_id = ? AND "  # noqa: S608
            + WHISPER_TRANSCRIPT_SQL.format(d="d") + " LIMIT 1",
            (db_episode_id,)
        ).fetchone()
        return row is not None

    def get_episode_ids_with_transcript(self, slug: str) -> set[str]:
        """episode_ids of a feed with a saved non-empty transcript; the batch form
        of has_transcript (same rules) for per-episode loops."""
        rows = self.get_connection().execute(
            "SELECT e.episode_id FROM episode_details d "  # noqa: S608
            "JOIN episodes e ON e.id = d.episode_id "
            "JOIN podcasts p ON p.id = e.podcast_id "
            "WHERE p.slug = ? AND " + WHISPER_TRANSCRIPT_SQL.format(d="d"),
            (slug,)
        ).fetchall()
        return {row['episode_id'] for row in rows}

    def get_recent_ad_yields(self, podcast_id: int, exclude_episode_id: str,
                             limit: int = 5) -> list[float]:
        """Seconds of ad time removed from the feed's most recently processed
        episodes, excluding the given one. Baseline for the low-ad-yield
        comparison (#519)."""
        conn = self.get_connection()
        rows = conn.execute(  # noqa: S608
            """SELECT original_duration - new_duration AS removed
               FROM episodes
               WHERE podcast_id = ? AND episode_id != ? AND status = 'processed'
                 AND original_duration IS NOT NULL AND new_duration IS NOT NULL
               ORDER BY processed_at DESC LIMIT ?""",
            (podcast_id, exclude_episode_id, limit)
        ).fetchall()
        return [row['removed'] for row in rows if row['removed'] is not None]

    def get_detection_rows(self) -> list[dict]:
        """All episodes that have ad markers, with feed metadata, for the
        cross-episode ad review endpoint.

        Markers come from the episode_detection_markers cache; episodes without a
        row are read from episode_details (the slow read) and cached best-effort.
        """
        conn = self.get_connection()
        rows = [dict(row) for row in conn.execute('''
            SELECT e.id AS episode_pk, e.podcast_id AS podcast_id,
                   p.slug AS feed_slug, p.title AS feed_title,
                   p.segment_category_actions AS segment_category_actions,
                   p.segment_override_actions AS segment_override_actions,
                   e.episode_id, e.title AS episode_title,
                   e.published_at, e.created_at, e.original_file,
                   e.processed_version, e.original_duration,
                   m.ad_markers_json AS ad_markers_json
            FROM episodes e
            JOIN podcasts p ON e.podcast_id = p.id
            LEFT JOIN episode_detection_markers m ON m.episode_id = e.id
            WHERE EXISTS (SELECT 1 FROM episode_details d WHERE d.episode_id = e.id)
              AND (m.episode_id IS NULL OR m.ad_markers_json IS NOT NULL)
        ''').fetchall()]
        # The WHERE drops cached rows without markers, so a NULL here is a cache miss.
        missing = {r['episode_pk']: r for r in rows if r['ad_markers_json'] is None}
        computed: dict = {}
        for chunk in chunked(list(missing)):
            for r in conn.execute(
                f"SELECT episode_id, ad_markers_json FROM episode_details "  # noqa: S608
                f"WHERE episode_id IN ({','.join('?' for _ in chunk)})",
                chunk,
            ).fetchall():
                source = r['ad_markers_json']
                usable = None if source in _NO_MARKERS else source
                missing[r['episode_id']]['ad_markers_json'] = usable
                computed[r['episode_id']] = (source, usable)
        self._store_detection_markers(computed)
        return [{k: v for k, v in r.items() if k != 'episode_pk'}
                for r in rows if r['ad_markers_json'] is not None]

    def _store_detection_markers(self, computed: dict) -> None:
        """Best-effort cache write of {pk: (source, usable)}; skips rows whose source changed."""
        if not computed or self.get_connection().in_transaction:
            return
        try:
            for chunk in chunked(list(computed.items())):
                with self.transaction(immediate=True, busy_timeout_ms=_DETECTION_FILL_BUSY_MS) as conn:
                    conn.executemany(
                        "INSERT OR IGNORE INTO episode_detection_markers (episode_id, ad_markers_json) "
                        "SELECT d.episode_id, ? FROM episode_details d "
                        "WHERE d.episode_id = ? AND d.ad_markers_json IS ?",
                        [(usable, pk, source) for pk, (source, usable) in chunk])
        except sqlite3.Error as e:
            logger.info(f"Skipped episode_detection_markers fill: {e}")

    def get_processed_episodes_for_feed(self, podcast_id: int, *, include_extras: bool = True) -> list[dict]:
        """Get all processed episodes with files for inclusion in RSS feed; include_extras=False omits item_extras."""
        conn = self.get_connection()
        extras_col = "item_extras, " if include_extras else ""
        cursor = conn.execute(
            f"""SELECT episode_id, title, description, published_at,
                      new_duration, episode_number, episode_type, season_number,
                      itunes_explicit, {extras_col}artwork_url, original_url, rss_duration,
                      processed_version, processed_size_bytes, content_encoded, itunes_summary
               FROM episodes
               WHERE podcast_id = ? AND status = 'processed'
                     AND processed_file IS NOT NULL
                     AND {NOT_AWAITING_APPROVAL}
               ORDER BY published_at DESC""",  # noqa: S608
            (podcast_id,)
        )
        return [dict(row) for row in cursor.fetchall()]

    _APPROVAL_ROW_COLS = ("e.episode_id, e.title, e.ads_removed, e.pending_review_count, "
                          "e.approval_pending_at, e.processed_at, p.slug AS podcast_slug, "
                          "p.title AS podcast_title")

    def list_review_episodes(self, kind: str, slug: str | None = None, limit: int = 100,
                             offset: int = 0) -> tuple[list[dict], int]:
        """Episodes needing a decision plus the total: kind 'awaiting' (oldest first) or 'held' (newest first)."""
        if kind == 'awaiting':
            cond = "e.approval_pending_at IS NOT NULL AND (? IS NULL OR p.slug = ?)"
            params: tuple = (slug, slug)
            order = "e.approval_pending_at ASC, e.id ASC"
        elif kind == 'held':
            cond = "e.pending_review_count > 0 AND e.status = 'processed'"
            params = ()
            order = "e.processed_at DESC, e.id DESC"
        else:
            raise ValueError(f"unknown review kind: {kind}")
        conn = self.get_connection()
        where = f"FROM episodes e JOIN podcasts p ON p.id = e.podcast_id WHERE {cond}"
        total = conn.execute(f"SELECT COUNT(*) {where}", params).fetchone()[0]  # noqa: S608
        rows = conn.execute(
            f"SELECT {self._APPROVAL_ROW_COLS} {where} ORDER BY {order} LIMIT ? OFFSET ?",  # noqa: S608
            (*params, limit, offset)).fetchall()
        return [dict(r) for r in rows], total

    def get_held_episodes(self, slug: str | None = None) -> list[dict]:
        """Processed episodes with pending holds (slug, episode_id, podcast_id, ad_markers_json), optionally one feed."""
        rows = self.get_connection().execute(
            "SELECT p.slug, e.episode_id, e.podcast_id, e.original_duration, d.ad_markers_json "
            "FROM episodes e JOIN podcasts p ON p.id = e.podcast_id "
            "LEFT JOIN episode_details d ON d.episode_id = e.id "
            "WHERE e.pending_review_count > 0 AND e.status = ? AND (? IS NULL OR p.slug = ?) "
            "ORDER BY e.id", (EpisodeStatus.PROCESSED.value, slug, slug)).fetchall()
        return [dict(r) for r in rows]

    def replace_markers_if_unchanged(self, slug: str, episode_id: str, previous_json: str,
                                     ad_markers: list, pending_review_count: int) -> bool:
        """Swap markers only while they still equal previous_json and the episode is processed."""
        conn = self.get_connection()
        pk = self._get_episode_db_id(slug, episode_id)
        if not pk:
            return False
        try:
            cursor = conn.execute(
                "UPDATE episode_details SET ad_markers_json = ? WHERE episode_id = ? "
                "AND ad_markers_json = ? "
                "AND EXISTS (SELECT 1 FROM episodes WHERE id = ? AND status = ?)",
                (json.dumps(ad_markers), pk, previous_json, pk, EpisodeStatus.PROCESSED.value))
            if cursor.rowcount == 0:
                conn.rollback()
                return False
            conn.execute("UPDATE episodes SET pending_review_count = ? WHERE id = ?",
                         (pending_review_count, pk))
            replace_marker_refs(conn, pk, ad_markers)
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        return True

    def approve_episode(self, slug: str, episode_id: str, approved_at: str) -> bool:
        """Clear the approval wait. False when the episode was not waiting."""
        conn = self.get_connection()
        cursor = conn.execute(
            "UPDATE episodes SET approval_pending_at = NULL, approved_at = ?, "
            "updated_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now') "
            "WHERE approval_pending_at IS NOT NULL AND episode_id = ? "
            "AND podcast_id = (SELECT id FROM podcasts WHERE slug = ?)",
            (approved_at, episode_id, slug))
        conn.commit()
        return cursor.rowcount > 0

    def get_awaiting_approval_episode_ids(self, podcast_id: int) -> list[str]:
        """episode_ids of a feed's episodes waiting for manual approval, oldest wait first."""
        cursor = self.get_connection().execute(
            "SELECT episode_id FROM episodes WHERE podcast_id = ? "
            "AND approval_pending_at IS NOT NULL ORDER BY approval_pending_at ASC, id ASC",
            (podcast_id,))
        return [row['episode_id'] for row in cursor.fetchall()]

    # Recents feed membership (#721): processed episodes of member feed types published on or after
    # the cutoff. Publish date only; type list is constants, not user input.
    _RECENTS_WHERE = ("FROM episodes e JOIN podcasts p ON p.id = e.podcast_id "
                      "WHERE e.status = 'processed' AND e.processed_file IS NOT NULL "
                      "AND p.feed_type IN (" + ", ".join(f"'{t}'" for t in RECENTS_MEMBER_FEED_TYPES) + ") "
                      "AND e.published_at IS NOT NULL AND e.published_at >= ? "
                      "AND " + NOT_AWAITING_APPROVAL)
    # Feed-rendering fields from the narrow cache, else from episode_details (exact either way).
    # _FEED_PENDING_FILL marks rows served from episode_details with no cache row yet.
    _FEED_DETAIL_JOINS = ("LEFT JOIN episode_feed_details f ON f.episode_id = e.id "
                          "LEFT JOIN episode_details d ON d.episode_id = e.id AND f.episode_id IS NULL ")
    _FEED_DETAIL_COLS = ("COALESCE(f.chapters_json, d.chapters_json) AS chapters_json, "
                         "COALESCE(f.applied_cuts_json, d.applied_cuts_json) AS applied_cuts_json, "
                         "COALESCE(f.has_transcript_vtt, d.transcript_vtt != '', 0) AS has_transcript_vtt")
    _FEED_PENDING_FILL = "(f.episode_id IS NULL AND d.episode_id IS NOT NULL) AS _feed_pending_fill"

    def _fill_feed_details(self, episode_pks) -> None:
        """Best-effort cache fill for the given episodes.id values; skipped on lock contention."""
        if self.get_connection().in_transaction:
            return  # an immediate transaction would roll back the caller's open one
        try:
            for chunk in chunked(list(episode_pks)):
                with self.transaction(immediate=True, busy_timeout_ms=_FEED_FILL_BUSY_MS) as conn:
                    conn.execute(
                        "INSERT OR IGNORE INTO episode_feed_details "  # noqa: S608
                        "(episode_id, chapters_json, applied_cuts_json, has_transcript_vtt) "
                        "SELECT d.episode_id, d.chapters_json, d.applied_cuts_json, "
                        "COALESCE(d.transcript_vtt != '', 0) FROM episode_details d "
                        f"WHERE d.episode_id IN ({','.join('?' for _ in chunk)})", chunk)
        except sqlite3.OperationalError as e:
            logger.info(f"Skipped episode_feed_details fill: {e}")

    _RECENTS_SOURCE_COLS = ("p.slug AS source_slug, "
                            "COALESCE(NULLIF(p.title_override, ''), NULLIF(p.title, ''), p.slug) AS source_title, "
                            "p.feed_type AS source_feed_type, p.chapters_in_notes AS source_chapters_in_notes, "
                            "p.review_links_in_notes AS source_review_links_in_notes, "
                            "p.processing_summary_in_notes AS source_processing_summary_in_notes, "
                            "p.title_skip_patterns AS source_title_skip_patterns, "
                            "p.title_include_patterns AS source_title_include_patterns, "
                            "p.description_skip_patterns AS source_description_skip_patterns, "
                            "p.min_duration_seconds AS source_min_duration_seconds, "
                            "p.max_duration_seconds AS source_max_duration_seconds")

    def count_recent_processed_episodes(self, since: str, search: str = '') -> int:
        where = self._RECENTS_WHERE
        params = [since]
        if search:
            where += " AND INSTR(LOWER(COALESCE(e.title, '')), LOWER(?)) > 0"
            params.append(search)
        return self.get_connection().execute(
            f"SELECT COUNT(*) {where}", params).fetchone()[0]

    def get_recent_processed_episodes(self, since: str, limit: int | None = None,
                                      offset: int = 0, sort_by: str = 'published_at',
                                      sort_dir: str = 'desc', details: bool = False,
                                      search: str = '') -> list[dict]:
        """Each row carries its source feed's slug, display title, feed type and
        chapters override. details=True adds chapters_json, applied_cuts_json and has_transcript_vtt
        for the feed renderer, read from the episode_feed_details cache (filled on first read)."""
        sort_col = sort_by if sort_by in self.VALID_SORT_COLUMNS else 'published_at'
        direction = 'ASC' if str(sort_dir).lower() == 'asc' else 'DESC'
        cols = f"e.*, {self._RECENTS_SOURCE_COLS}"
        join = ''
        if details:
            cols += f", {self._FEED_DETAIL_COLS}, {self._FEED_PENDING_FILL}"
            join = self._FEED_DETAIL_JOINS
        where = self._RECENTS_WHERE.replace('WHERE ', f'{join}WHERE ', 1)
        params: list = [since]
        if search:
            where += " AND INSTR(LOWER(COALESCE(e.title, '')), LOWER(?)) > 0"
            params.append(search)
        query = f"SELECT {cols} {where} ORDER BY e.{sort_col} {direction}, e.id DESC"
        if limit:
            query += " LIMIT ? OFFSET ?"
            params += [limit, offset]
        rows = [dict(r) for r in self.get_connection().execute(query, params).fetchall()]
        if details:
            to_fill = [r['id'] for r in rows if r.pop('_feed_pending_fill')]
            if to_fill:
                self._fill_feed_details(to_fill)
        return rows

    def is_recent_processed_episode(self, source_slug: str, episode_id: str,
                                    since: str, limit: int | None = None) -> bool:
        """Whether an episode is in the Recents set: eligible and, with limit, within the top
        `limit` rows in the order get_recent_processed_episodes renders them."""
        inner = (f"SELECT p.slug AS slug, e.episode_id AS episode_id {self._RECENTS_WHERE} "
                 "ORDER BY e.published_at DESC, e.id DESC LIMIT ?")  # LIMIT -1 is unlimited
        query = f"SELECT 1 FROM ({inner}) WHERE slug = ? AND episode_id = ?"  # noqa: S608
        params = [since, limit or -1, source_slug, episode_id]
        return bool(self.get_connection().execute(query, params).fetchone())

    def get_feed_render_details(self, podcast_id: int) -> FeedRenderDetails:
        """Chapters, applied cuts, podcasting2 flags and processing summaries by episode_id from one scan.

        Chapters, cuts and summaries cover processed episodes only (timestamps are on the cut timeline); flags cover every episode.
        """
        rows = self._feed_detail_rows(podcast_id)
        processed = [r for r in rows if r['status'] == 'processed']
        chapters = {r['episode_id']: r['chapters_json'] for r in processed
                    if r['chapters_json'] is not None}
        cuts = {r['episode_id']: r['applied_cuts_json'] for r in processed
                if r['applied_cuts_json'] is not None}
        flags = {r['episode_id']: (bool(r['has_transcript_vtt']), bool(r['chapters_json']))
                 for r in rows}
        summaries = {r['episode_id']: s for r in processed if (s := format_processing_summary(
            r['ads_removed'] or 0, r['original_duration'], r['new_duration'], r['processed_mode']))}
        return FeedRenderDetails(chapters, cuts, flags, summaries)

    def _feed_detail_rows(self, podcast_id: int) -> list[dict]:
        """A feed's episodes with the cache-backed feed-rendering fields; fills missing cache rows."""
        rows = [dict(r) for r in self.get_connection().execute(
            f"""SELECT e.id, e.episode_id, e.status, e.ads_removed, e.original_duration,
                      e.new_duration, e.processed_mode, {self._FEED_DETAIL_COLS}, {self._FEED_PENDING_FILL}
               FROM episodes e {self._FEED_DETAIL_JOINS}
               WHERE e.podcast_id = ?""",  # noqa: S608
            (podcast_id,)).fetchall()]
        to_fill = [r['id'] for r in rows if r['_feed_pending_fill']]
        if to_fill:
            self._fill_feed_details(to_fill)
        return rows

    _EPISODE_JSON_COLS = frozenset({'ad_markers_json', 'audio_analysis_json',
                                    'original_segments_json'})

    def _get_recent_episode_json_col(self, slug: str, col: str,
                                     exclude_episode_id: str | None = None,
                                     limit: int = 30,
                                     min_duration: float = 60) -> list[dict]:
        """Shared query for fetching a JSON detail column from recent processed episodes."""
        if col not in self._EPISODE_JSON_COLS:
            raise ValueError(f"Invalid column: {col!r}")
        conn = self.get_connection()
        cursor = conn.execute(
            f"""SELECT e.episode_id, e.original_duration, ed.{col}
               FROM (SELECT e.id, COALESCE(e.published_at, e.created_at) AS sort_key
                     FROM episodes e
                     JOIN podcasts p ON e.podcast_id = p.id
                     JOIN episode_details ed ON ed.episode_id = e.id
                     WHERE p.slug = ? AND e.status = 'processed'
                           AND e.episode_id != COALESCE(?, '')
                           AND e.original_duration > ?
                           AND ed.{col} IS NOT NULL
                     ORDER BY sort_key DESC
                     LIMIT ?) pick
               JOIN episodes e ON e.id = pick.id
               JOIN episode_details ed ON ed.episode_id = e.id
               ORDER BY pick.sort_key DESC""",  # noqa: S608
            (slug, exclude_episode_id, min_duration, limit)
        )
        return [dict(row) for row in cursor.fetchall()]

    def get_recent_episode_ad_history(self, slug: str,
                                      exclude_episode_id: str | None = None,
                                      limit: int = 30,
                                      min_duration: float = 60) -> list[dict]:
        """Get recent processed episodes' ad markers for positional prior learning.

        Newest-first rows with episode_id, original_duration and raw
        ad_markers_json; episodes at or under min_duration seconds are excluded.
        """
        return self._get_recent_episode_json_col(
            slug, 'ad_markers_json', exclude_episode_id, limit, min_duration)

    def get_recent_audio_analyses(self, slug: str,
                                  exclude_episode_id: str | None = None,
                                  limit: int = 5,
                                  min_duration: float = 60) -> list[dict]:
        """Get recent processed episodes' audio analysis for splice calibration.

        Newest-first rows with episode_id, original_duration and raw audio_analysis_json.
        """
        return self._get_recent_episode_json_col(
            slug, 'audio_analysis_json', exclude_episode_id, limit, min_duration)

    def get_recent_original_segments(self, slug: str,
                                     exclude_episode_id: str | None = None,
                                     limit: int = 5,
                                     min_duration: float = 60) -> list[list[dict]]:
        """Original (pre-cut) Whisper segments of the feed's recent processed episodes, newest
        first, for text recurrence.

        Episodes at or under min_duration seconds are excluded.
        """
        rows = self._get_recent_episode_json_col(
            slug, 'original_segments_json', exclude_episode_id, limit,
            min_duration)
        return [json.loads(r['original_segments_json']) for r in rows]

    def get_episodes_by_ids(self, slug: str, episode_ids: list[str]) -> list[dict]:
        """Get multiple episodes by slug and episode_ids in a single query."""
        if not episode_ids:
            return []
        conn = self.get_connection()
        placeholders = ','.join('?' for _ in episode_ids)
        cursor = conn.execute(
            f"""SELECT e.*, p.slug
                FROM episodes e
                JOIN podcasts p ON e.podcast_id = p.id
                WHERE p.slug = ? AND e.episode_id IN ({placeholders})""",  # noqa: S608
            [slug] + list(episode_ids)
        )
        return [dict(row) for row in cursor.fetchall()]

    def get_episode_job_states(self, episode_ids: list[str]) -> dict:
        """Queue/run ownership by (feed slug, episode id), batched for SQLite."""
        if not episode_ids:
            return {}
        conn = self.get_connection()
        states: dict = {}
        chunk_size = min(500, conn.getlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER) // 2)
        for chunk in chunked(episode_ids, size=chunk_size):
            placeholders = ','.join('?' * len(chunk))
            rows = conn.execute(
                f"""SELECT p.slug AS podcast_slug, q.episode_id AS episode_id,
                           CASE WHEN q.status = 'processing' THEN 'processing'
                                ELSE 'queued' END AS job_state
                    FROM auto_process_queue q
                    JOIN podcasts p ON q.podcast_id = p.id
                    WHERE q.status IN ('pending', 'processing')
                      AND q.episode_id IN ({placeholders})
                    UNION ALL
                    SELECT p.slug, r.episode_id, 'processing'
                    FROM processing_runs r
                    JOIN podcasts p ON r.podcast_id = p.id
                    WHERE r.state IN ('running', 'cancel_requested')
                      AND r.episode_id IN ({placeholders})""",  # noqa: S608
                [*chunk, *chunk]
            )
            for row in rows.fetchall():
                key = (row['podcast_slug'], row['episode_id'])
                # An owned run outranks a waiting queue row for the same episode.
                if states.get(key) != 'processing':
                    states[key] = row['job_state']
        return states

    def batch_clear_episode_details(self, slug: str, episode_ids: list[str]) -> None:
        """Clear episode_details for multiple episodes in one query."""
        if not episode_ids:
            return
        episodes = self.get_episodes_by_ids(slug, episode_ids)
        if not episodes:
            return
        db_ids = [ep['id'] for ep in episodes]
        conn = self.get_connection()
        placeholders = ','.join('?' for _ in db_ids)
        self.listening_backfill_original_positions(conn, db_ids)
        conn.execute(
            f"DELETE FROM episode_details WHERE episode_id IN ({placeholders})",  # noqa: S608
            db_ids
        )
        conn.execute(
            f"UPDATE episodes SET pending_review_count = 0 WHERE id IN ({placeholders})",  # noqa: S608
            db_ids
        )
        conn.commit()

    def batch_clear_episode_ad_data(self, slug: str, episode_ids: list[str]) -> None:
        """Clear ad-detection outputs for many episodes, keeping transcripts (#349 bulk reprocess).

        UPDATE-to-NULL mirror of ``batch_clear_episode_details``; see
        ``clear_episode_ad_data`` for the per-column rationale."""
        if not episode_ids:
            return
        episodes = self.get_episodes_by_ids(slug, episode_ids)
        if not episodes:
            return
        db_ids = [ep['id'] for ep in episodes]
        conn = self.get_connection()
        placeholders = ','.join('?' for _ in db_ids)
        self.listening_backfill_original_positions(conn, db_ids)
        conn.execute(
            f"""UPDATE episode_details
                {AD_DATA_NULL_SET_SQL}
                WHERE episode_id IN ({placeholders})""",
            db_ids
        )
        conn.execute(
            f"UPDATE episodes SET pending_review_count = 0 WHERE id IN ({placeholders})",  # noqa: S608
            db_ids
        )
        conn.commit()

    def mark_episode_fetched(self, slug: str, episode_id: str) -> bool:
        """Stamp the first serve of an episode's processed audio. Later
        fetches leave the stamp alone. Returns True when a row was written."""
        with self.transaction(immediate=True) as conn:
            cursor = conn.execute(
                """UPDATE episodes SET first_fetched_at = ?
                   WHERE podcast_id = (SELECT id FROM podcasts WHERE slug = ?)
                     AND episode_id = ? AND first_fetched_at IS NULL""",
                (utc_now_iso(), slug, episode_id),
            )
            return cursor.rowcount > 0

    def batch_reset_episodes_to_discovered(
            self, slug: str, episode_ids: list[str], *, commit: bool = True,
    ) -> None:
        """Reset multiple episodes to discovered state in one query."""
        if not episode_ids:
            return
        conn = self.get_connection()
        podcast = self.get_podcast_row(slug)
        if not podcast:
            return
        placeholders = ','.join('?' for _ in episode_ids)
        # A pasted link can be scheduled again after its audio expires.
        reset_watch = (
            "sb_state = NULL, sb_next_check_at = NULL, sb_attempts = 0, sb_last_error = NULL, "
            "sb_note = NULL, sb_recut_markers = NULL, sb_seen_uuids = NULL, sb_segment_uuids = NULL,"
            if is_oneoffs_feed(podcast) else ""
        )
        conn.execute(
            f"""UPDATE episodes SET
                status = 'discovered',
                {reset_watch}
                processed_file = NULL, original_file = NULL, processed_at = NULL,
                processed_size_bytes = NULL, first_fetched_at = NULL,
                original_duration = NULL, new_duration = NULL,
                ads_removed = 0, ads_removed_firstpass = 0, ads_removed_secondpass = 0,
                error_message = NULL, ad_detection_status = NULL, rate_limited_since = NULL,
                pending_recut_at = NULL,  -- deleted audio leaves nothing to recut
                processed_mode = NULL,
                updated_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
            WHERE podcast_id = ? AND episode_id IN ({placeholders})""",  # noqa: S608
            [podcast['id']] + list(episode_ids)
        )
        if commit:
            conn.commit()

    def bulk_upsert_discovered_episodes(
            self, slug: str, episodes: list[dict], *, return_state: bool = False,
            match_title_and_date: bool = True, insert_only: bool = False,
    ) -> int | tuple[int, dict[str, str], dict[tuple[str, str], str]]:
        """Insert or update episodes as 'discovered'.

        On conflict, backfills empty title/description from new data but
        never overwrites an existing episode's status or non-empty metadata.
        Returns count of newly inserted rows. match_title_and_date=False turns off the
        same-title-and-date duplicate match, for feeds where each id is its own episode.
        insert_only skips ids already known to the loaded rows instead of upserting them.

        Not atomic across the feed: a failing chunk leaves earlier chunks committed
        and the caller retries; the upsert is idempotent.

        Each chunk runs in its own immediate transaction: a deferred begin fails
        instantly with "database is locked" at the first INSERT instead of waiting
        on busy_timeout (#566), and chunking keeps the lock from starving other
        writers on a large archive feed (#728).
        """
        podcast = self.get_podcast_row(slug)
        if not podcast:
            logger.error(f"Cannot upsert discovered episodes: podcast not found: {slug}")
            return (0, {}, {}) if return_state else 0

        podcast_id = podcast['id']
        inserted = 0
        skipped = 0
        stamp_now = utc_now_iso() if podcast.get('feed_type') == 'youtube' else None

        normalized = []
        for episode in episodes:
            item = dict(episode)
            item['_iso_published'] = normalize_published_at(item.get('published', '')) or None
            normalized.append(item)

        # ID-only inserts need just the rows read under the writer lock below.
        rows = self.get_connection().execute(
            "SELECT episode_id, episode_number, episode_type, season_number, itunes_explicit, item_extras, status, title, published_at "
            "FROM episodes WHERE podcast_id = ?", (podcast_id,)
        ).fetchall() if match_title_and_date or return_state else ()
        existing_by_id = {row['episode_id']: dict(row) for row in rows}
        title_date_map = {
            (row['title'], row['published_at']): row['episode_id']
            for row in rows if row['title'] and row['published_at']
        }
        fuzzy_index = self._build_fuzzy_index(existing_by_id)

        for start in range(0, len(normalized), DISCOVERY_UPSERT_CHUNK):
            chunk = normalized[start:start + DISCOVERY_UPSERT_CHUNK]
            chunk_ids = [ep['id'] for ep in chunk if ep.get('id')]
            stale_snapshot = {cid: existing_by_id[cid] for cid in chunk_ids if cid in existing_by_id}
            with self.transaction(immediate=True) as conn:
                touched_ids = self._refresh_discovery_state(
                    conn, podcast_id, chunk, existing_by_id, title_date_map, match_title_and_date) or set()
                if match_title_and_date:
                    for tid in set(chunk_ids) | touched_ids:
                        refreshed = existing_by_id.get(tid)
                        if refreshed:
                            _remove_from_fuzzy_index(fuzzy_index, refreshed)
                            _add_to_fuzzy_index(fuzzy_index, refreshed)
                        else:
                            _remove_from_fuzzy_index(fuzzy_index, stale_snapshot.get(tid))
                newly_inserted_pairs = []
                for ep in chunk:
                    if insert_only and ep['id'] in existing_by_id:
                        continue
                    row_inserted, row_skipped = self._upsert_one_discovered_episode(
                        conn, podcast_id, slug, ep, existing_by_id, title_date_map, fuzzy_index, stamp_now,
                        match_title_and_date)
                    inserted += row_inserted
                    skipped += row_skipped
                    if row_inserted:
                        newly_inserted_pairs.append((ep['id'], slug))

                # Indexed in the chunk's own transaction, so a crash between
                # commit and index cannot leave rows unindexed. Never
                # index_episode() per row (it commits per call).
                if newly_inserted_pairs:
                    self.index_episodes(newly_inserted_pairs, conn=conn)

        if skipped:
            logger.warning(
                f"[{slug}] skipped {skipped} of {len(episodes)} discovered "
                f"episodes on per-row faults"
            )
        if return_state:
            statuses = {episode_id: row['status'] for episode_id, row in existing_by_id.items()}
            return inserted, statuses, title_date_map
        return inserted

    @staticmethod
    def _refresh_discovery_state(
            conn, podcast_id, chunk, existing_by_id, title_date_map, match_title_and_date):
        """Refresh the chunk's dedup keys after taking the writer lock.

        Returns episode_ids whose existing_by_id entry may have changed, for fuzzy-index resync.
        """
        ids = [episode['id'] for episode in chunk if episode.get('id')]
        title_dates = [
            (episode.get('title'), episode['_iso_published']) for episode in chunk
            if episode.get('title') and episode['_iso_published']
        ] if match_title_and_date else []
        clauses = []
        params = [podcast_id]
        if ids:
            clauses.append(f"episode_id IN ({','.join('?' for _ in ids)})")
            params.extend(ids)
        if title_dates:
            clauses.append(
                f"(title, published_at) IN ({','.join('(?, ?)' for _ in title_dates)})")
            for title, published_at in title_dates:
                params.extend((title, published_at))
        if not clauses:
            return set()

        for episode_id in ids:
            existing_by_id.pop(episode_id, None)
        for key in title_dates:
            title_date_map.pop(key, None)
        rows = conn.execute(
            "SELECT episode_id, episode_number, episode_type, season_number, itunes_explicit, item_extras, status, title, published_at "  # noqa: S608
            f"FROM episodes WHERE podcast_id = ? AND ({' OR '.join(clauses)})",
            params,
        ).fetchall()
        touched_ids = set(ids)
        for raw_row in rows:
            row = dict(raw_row)
            touched_ids.add(row['episode_id'])
            existing_by_id[row['episode_id']] = row
            if row['title'] and row['published_at']:
                title_date_map[(row['title'], row['published_at'])] = row['episode_id']
        return touched_ids

    @staticmethod
    def _build_fuzzy_index(existing_by_id: dict) -> dict:
        """Group existing rows by normalized title, with published_at parsed
        once, so fuzzy lookup is a dict lookup plus a scan of same-title rows."""
        fuzzy_index: dict = {}
        for row in existing_by_id.values():
            _add_to_fuzzy_index(fuzzy_index, row)
        return fuzzy_index

    @staticmethod
    def _find_fuzzy_duplicate(title, iso_published, exclude_id, fuzzy_index):
        """Find a same-episode row under a different GUID via a dropped
        timezone offset, when the exact title+date lookup misses."""
        target_dt = parse_iso_utc(iso_published)
        target_title = normalize_title_for_match(title)
        if not target_dt or not target_title:
            return None
        bucket = fuzzy_index.get(target_title)
        if not bucket:
            return None
        best, best_key = None, None
        for candidate_dt, row in bucket:
            if row.get('episode_id') == exclude_id:
                continue
            if not is_timezone_drift(candidate_dt, target_dt):
                continue
            delta_seconds = abs((candidate_dt - target_dt).total_seconds())
            key = (-_STATUS_MATCH_PRIORITY.get(row.get('status'), 0), delta_seconds)
            if best is None or key < best_key:
                best, best_key = row, key
        return best

    def _upsert_one_discovered_episode(
            self, conn, podcast_id, slug, ep, existing_by_id, title_date_map, fuzzy_index, stamp_now=None,
            match_title_and_date=True):
        """Upsert one discovered episode. Returns an (inserted, skipped) delta.

        Lock errors propagate so the caller retries the feed; only per-row data
        faults count as skipped.
        """
        try:
            iso_published = ep['_iso_published']

            # Check for existing episode with same title+date but different ID
            # Skip insert to prevent duplicate rows from GUID changes
            if match_title_and_date and ep.get('title') and iso_published:
                existing_id = title_date_map.get((ep.get('title'), iso_published))
                existing = existing_by_id.get(existing_id) if existing_id != ep['id'] else None
                if existing is None:
                    existing = self._find_fuzzy_duplicate(
                        ep.get('title'), iso_published, ep['id'], fuzzy_index)
                if existing is not None:
                    # Update episode_id to match new GUID for discovered episodes
                    # (no cached files yet, safe to update)
                    if existing['status'] == 'discovered':
                        renamed = conn.execute(
                            """UPDATE episodes SET episode_id = ?
                               WHERE podcast_id = ? AND episode_id = ?
                                 AND status = 'discovered'
                                 AND NOT EXISTS (
                                   SELECT 1 FROM processing_runs r
                                   WHERE r.podcast_id = episodes.podcast_id
                                     AND r.episode_id = episodes.episode_id
                                     AND r.state IN ('running', 'cancel_requested')
                                 )""",
                            (ep['id'], podcast_id, existing['episode_id'])
                        )
                        if renamed.rowcount:
                            self._delete_indexed_episodes(
                                conn, [(existing['episode_id'], slug)])
                            self.index_episodes([(ep['id'], slug)], conn=conn)
                            existing_by_id.pop(existing['episode_id'], None)
                            existing['episode_id'] = ep['id']
                            existing_by_id[ep['id']] = existing
                            title_date_map[(ep.get('title'), iso_published)] = ep['id']
                    current_id = existing['episode_id']
                    # Backfill missing episode_number, episode_type and item tags on the existing row
                    backfill = {
                        'episode_number': ep.get('episode_number') or None,
                        'episode_type': ep.get('episode_type') or None,
                        'season_number': ep.get('season_number') or None,
                        'itunes_explicit': ep.get('itunes_explicit') or None,
                        'item_extras': ep.get('item_extras') or None,
                    }
                    if any(value and not existing.get(col) for col, value in backfill.items()):
                        sets = ', '.join(f'{col} = COALESCE({col}, ?)' for col in backfill)
                        conn.execute(
                            f"UPDATE episodes SET {sets} WHERE podcast_id = ? AND episode_id = ?",  # noqa: S608
                            (*backfill.values(), podcast_id, current_id)
                        )
                        for col, value in backfill.items():
                            existing[col] = existing.get(col) or value
                    # Episode already exists under a different GUID.
                    return 0, 0

            current = existing_by_id.get(ep['id'])
            conn.execute(
                f"""INSERT INTO episodes
                   (podcast_id, episode_id, original_url, title, description,
                    artwork_url, episode_number, episode_type, season_number,
                    itunes_explicit, item_extras, published_at, rss_duration,
                    upstream_chapters_url, upstream_transcript_url,
                    upstream_transcript_type, youtube_video_id, yt_metadata_at,
                    content_encoded, itunes_summary, author, status)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'discovered')
                   ON CONFLICT(podcast_id, episode_id) DO UPDATE SET
                    episode_number = COALESCE(excluded.episode_number, episodes.episode_number),
                    episode_type = COALESCE(excluded.episode_type, episodes.episode_type),
                    season_number = COALESCE(excluded.season_number, episodes.season_number),
                    itunes_explicit = COALESCE(excluded.itunes_explicit, episodes.itunes_explicit),
                    item_extras = {_UPSERT_EXTRAS_SQL},
                    published_at = COALESCE(excluded.published_at, episodes.published_at),
                    rss_duration = COALESCE(excluded.rss_duration, episodes.rss_duration),
                    upstream_chapters_url = COALESCE(excluded.upstream_chapters_url, episodes.upstream_chapters_url),
                    upstream_transcript_url = COALESCE(excluded.upstream_transcript_url, episodes.upstream_transcript_url),
                    upstream_transcript_type = CASE WHEN excluded.upstream_transcript_url IS NOT NULL
                        THEN excluded.upstream_transcript_type ELSE episodes.upstream_transcript_type END,
                    original_url = COALESCE(episodes.original_url, excluded.original_url),
                    title = CASE WHEN COALESCE(episodes.title, '') = '' THEN excluded.title ELSE episodes.title END,
                    description = {_UPSERT_DESCRIPTION_SQL},
                    artwork_url = COALESCE(episodes.artwork_url, excluded.artwork_url),
                    youtube_video_id = COALESCE(episodes.youtube_video_id, excluded.youtube_video_id),
                    content_encoded = CASE
                        WHEN COALESCE(episodes.content_encoded, '') = '' THEN excluded.content_encoded
                        WHEN {_UPSERT_CONTENT_HEALS} THEN NULL
                        ELSE episodes.content_encoded END,
                    itunes_summary = CASE WHEN COALESCE(episodes.itunes_summary, '') = '' THEN excluded.itunes_summary ELSE episodes.itunes_summary END,
                    author = COALESCE(episodes.author, excluded.author)
                   WHERE episodes.episode_number IS NOT COALESCE(episodes.episode_number, excluded.episode_number)
                      OR episodes.episode_type IS NOT COALESCE(excluded.episode_type, episodes.episode_type)
                      OR episodes.season_number IS NOT COALESCE(excluded.season_number, episodes.season_number)
                      OR episodes.itunes_explicit IS NOT COALESCE(excluded.itunes_explicit, episodes.itunes_explicit)
                      OR episodes.item_extras IS NOT {_UPSERT_EXTRAS_SQL}
                      OR episodes.published_at IS NOT COALESCE(episodes.published_at, excluded.published_at)
                      OR episodes.rss_duration IS NOT COALESCE(episodes.rss_duration, excluded.rss_duration)
                      OR episodes.upstream_chapters_url IS NOT COALESCE(episodes.upstream_chapters_url, excluded.upstream_chapters_url)
                      OR episodes.upstream_transcript_url IS NOT COALESCE(excluded.upstream_transcript_url, episodes.upstream_transcript_url)
                      OR episodes.upstream_transcript_type IS NOT CASE WHEN excluded.upstream_transcript_url IS NOT NULL
                        THEN excluded.upstream_transcript_type ELSE episodes.upstream_transcript_type END
                      OR episodes.original_url IS NOT COALESCE(episodes.original_url, excluded.original_url)
                      OR episodes.title IS NOT CASE WHEN COALESCE(episodes.title, '') = '' THEN excluded.title ELSE episodes.title END
                      OR episodes.description IS NOT {_UPSERT_DESCRIPTION_SQL}
                      OR episodes.artwork_url IS NOT COALESCE(episodes.artwork_url, excluded.artwork_url)
                      OR episodes.youtube_video_id IS NOT COALESCE(episodes.youtube_video_id, excluded.youtube_video_id)
                      OR (COALESCE(episodes.content_encoded, '') = '' AND excluded.content_encoded IS NOT NULL)
                      OR ({_UPSERT_CONTENT_HEALS})
                      OR (COALESCE(episodes.itunes_summary, '') = '' AND excluded.itunes_summary IS NOT NULL)
                      OR (episodes.author IS NULL AND excluded.author IS NOT NULL)""",  # noqa: S608
                (
                    podcast_id,
                    ep['id'],
                    ep.get('url', ''),
                    ep.get('title'),
                    ep.get('description'),
                    ep.get('artwork_url'),
                    ep.get('episode_number'),
                    ep.get('episode_type'),
                    ep.get('season_number'),
                    ep.get('itunes_explicit'),
                    ep.get('item_extras'),
                    iso_published,
                    ep.get('rss_duration'),
                    ep.get('upstream_chapters_url'),
                    ep.get('upstream_transcript_url'),
                    ep.get('upstream_transcript_type'),
                    ep.get('video_id'),
                    stamp_now if stamp_now and ep.get('description') and iso_published
                    and not MIDNIGHT_ONLY.match(iso_published)
                    and ep.get('title') not in PLACEHOLDER_TITLES.values() else None,
                    ep.get('content_encoded') or None,
                    ep.get('itunes_summary') or None,
                    ep.get('author') or None,
                )
            )
            if ep['id'] not in existing_by_id:
                new_row = {
                    'episode_id': ep['id'], 'episode_number': ep.get('episode_number'),
                    'status': 'discovered', 'title': ep.get('title'),
                    'published_at': iso_published,
                }
                existing_by_id[ep['id']] = new_row
                if match_title_and_date:
                    _add_to_fuzzy_index(fuzzy_index, new_row)
                if ep.get('title') and iso_published:
                    title_date_map[(ep.get('title'), iso_published)] = ep['id']
                return 1, 0
            old_key = (current['title'], current['published_at'])
            effective_title = current['title'] or ep.get('title')
            effective_published = current['published_at'] or iso_published
            if all(old_key) and title_date_map.get(old_key) == ep['id']:
                title_date_map.pop(old_key)
            _remove_from_fuzzy_index(fuzzy_index, current)
            current.update(
                episode_number=ep.get('episode_number') or current['episode_number'],
                title=effective_title,
                published_at=effective_published,
            )
            _add_to_fuzzy_index(fuzzy_index, current)
            if effective_title and effective_published:
                title_date_map[(effective_title, effective_published)] = ep['id']
        except sqlite3.OperationalError:
            raise
        except Exception as e:
            logger.debug(f"Skipped discovered episode {ep.get('id')}: {e}")
            return 0, 1
        return 0, 0

    def batch_set_episodes_pending(self, slug: str, episode_ids: list[str],
                                    reprocess_mode: str = None,
                                    reprocess_requested_at: str = None,
                                    extra_columns: dict | None = None,
                                    keep_retry_state: bool = False) -> int:
        """Set multiple episodes pending in one query; ``extra_columns`` are written alongside.

        ``keep_retry_state`` leaves the retry count and the rate-limit stamp, for the retry of a failed episode.
        """
        if not episode_ids:
            return 0
        conn = self.get_connection()
        podcast = self.get_podcast_row(slug)
        if not podcast:
            return 0
        placeholders = ','.join('?' for _ in episode_ids)
        extra = extra_columns or {}
        extra_sql = ''.join(f", {column} = ?" for column in extra)
        params = [reprocess_mode, reprocess_requested_at, *extra.values(),
                  podcast['id']] + list(episode_ids)
        cursor = conn.execute(
            f"""UPDATE episodes SET {_RETRY_PENDING_SET_SQL if keep_retry_state else _REQUEUE_PENDING_SET_SQL}{extra_sql}
            WHERE podcast_id = ? AND episode_id IN ({placeholders})""",  # noqa: S608
            params
        )
        conn.commit()
        return cursor.rowcount

    def set_episodes_passthrough(self, slug: str, episode_ids: list[str],
                                  enabled: bool, *,
                                  reprocess_ids: list[str] | None = None,
                                  reprocess_requested_at: str = None) -> int:
        """Set passthrough_enabled for a feed's episodes (#746). Returns count updated.

        ``reprocess_ids`` (a subset) are marked pending with a reprocess stamp in
        the same transaction, so the obligation survives a failed enqueue
        (requeue_stranded_pending_episodes picks up a pending row with no queue entry).
        """
        if not episode_ids:
            return 0
        podcast = self.get_podcast_row(slug)
        if not podcast:
            return 0
        value = 1 if enabled else None  # off means inherit the feed's mode, not force processing
        reprocess_set = set(reprocess_ids or ())
        updated = 0
        for start in range(0, len(episode_ids), DISCOVERY_UPSERT_CHUNK):
            chunk = list(episode_ids[start:start + DISCOVERY_UPSERT_CHUNK])
            chunk_reprocess = [eid for eid in chunk if eid in reprocess_set]
            with self.transaction(immediate=True) as conn:
                placeholders = ','.join('?' for _ in chunk)
                cursor = conn.execute(
                    f"""UPDATE episodes SET
                        passthrough_enabled = ?,
                        updated_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
                    WHERE podcast_id = ? AND episode_id IN ({placeholders})""",  # noqa: S608
                    [value, podcast['id'], *chunk]
                )
                updated += cursor.rowcount
                if chunk_reprocess:
                    reprocess_placeholders = ','.join('?' for _ in chunk_reprocess)
                    conn.execute(
                        f"""UPDATE episodes SET {_REQUEUE_PENDING_SET_SQL}
                        WHERE podcast_id = ?
                          AND episode_id IN ({reprocess_placeholders})""",  # noqa: S608
                        ['reprocess', reprocess_requested_at, podcast['id'], *chunk_reprocess]
                    )
        return updated

    def delete_episodes(self, slug: str, episode_ids: list[str], storage,
                         keep_original: bool = False) -> tuple[int, float]:
        """Delete audio files and reset episodes to 'discovered'.

        Does not delete DB rows or touch processing_history. keep_original=True
        keeps the retained pre-cut original (the only copy for local feeds) and
        removes only the processed output. Returns (count reset, MB freed).
        """
        episodes = self.get_episodes_by_ids(slug, episode_ids)
        episodes_by_id = {ep['episode_id']: ep for ep in episodes}

        freed_bytes = 0
        ids_to_reset = []

        for episode_id in episode_ids:
            episode = episodes_by_id.get(episode_id)
            if not episode or not (episode.get('processed_file')
                                   or episode.get('status') == EpisodeStatus.STREAMED):
                continue

            if keep_original:
                for path in storage.iter_episode_audio_paths(slug, episode_id, '.mp3'):
                    if path.exists():
                        freed_bytes += path.stat().st_size
                storage.delete_processed_file(slug, episode_id, keep_original=True)
                freed_bytes += storage.delete_stream_files(slug, episode_id)
            else:
                freed_bytes += storage.cleanup_episode_files(slug, episode_id)
            ids_to_reset.append(episode_id)

        if ids_to_reset:
            conn = self.get_connection()
            self.detach_pattern_cuts(conn, slug, ids_to_reset)
            conn.commit()
            self.batch_clear_episode_details(slug, ids_to_reset)
            self.delete_stream_runs(slug, ids_to_reset)
            if keep_original:
                for episode_id in ids_to_reset:
                    freed_bytes += storage.remove_chapter_images(slug, episode_id)
            self.batch_reset_episodes_to_discovered(slug, ids_to_reset, commit=False)
            self.record_audio_removed(
                slug, [i for i in ids_to_reset if episodes_by_id[i].get('processed_file')], conn=conn)
            conn.commit()

        freed_mb = freed_bytes / (1024 * 1024)
        return len(ids_to_reset), freed_mb

    def mark_episodes_for_deletion(self, slug: str, episode_ids: list[str],
                                   removes_row: bool = False) -> dict[str, list[str]]:
        """Persist deletion intent and report active processing or uploads.

        removes_row records a hard delete to finish later; a soft mark never downgrades a pending hard one.
        """
        if not episode_ids:
            return {'processing': [], 'uploading': []}
        with self.transaction(immediate=True) as conn:
            podcast = conn.execute(
                "SELECT id FROM podcasts WHERE slug = ?", (slug,)
            ).fetchone()
            if not podcast:
                return {'processing': [], 'uploading': []}
            placeholders = ','.join('?' for _ in episode_ids)
            params = [podcast['id']] + list(episode_ids)
            conn.execute(  # noqa: S608
                f"UPDATE episodes SET deletion_removes_row = CASE WHEN ? THEN 1 "  # noqa: S608
                f"WHEN deletion_requested_at IS NOT NULL AND deletion_removes_row = 1 THEN 1 ELSE NULL END, "
                f"deletion_requested_at = "
                f"COALESCE(deletion_requested_at, strftime('%Y-%m-%dT%H:%M:%SZ', 'now')) "
                f"WHERE podcast_id = ? AND episode_id IN ({placeholders})",  # noqa: S608
                [1 if removes_row else 0] + params,
            )
            processing = conn.execute(  # noqa: S608
                f"SELECT episode_id FROM processing_runs WHERE podcast_id = ? "  # noqa: S608
                f"AND episode_id IN ({placeholders}) "
                f"AND state IN ('running', 'cancel_requested')",  # noqa: S608
                params,
            ).fetchall()
            uploading = conn.execute(  # noqa: S608
                f"SELECT target_key AS episode_id FROM upload_reservations "  # noqa: S608
                f"WHERE podcast_id = ? AND scope = 'episode' "
                f"AND target_key IN ({placeholders}) "
                f"AND state IN ('reserved', 'prepared', 'publishing')",  # noqa: S608
                params,
            ).fetchall()
        return {
            'processing': [row['episode_id'] for row in processing],
            'uploading': [row['episode_id'] for row in uploading],
        }

    def clear_episode_deletion_requests(self, slug: str, episode_ids: list[str],
                                        soft_only: bool = False) -> None:
        """Clear marks and hard intent; soft_only leaves rows carrying a hard mark alone."""
        if not episode_ids:
            return
        podcast = self.get_podcast_row(slug)
        if not podcast:
            return
        placeholders = ','.join('?' for _ in episode_ids)
        self.get_connection().execute(  # noqa: S608
            f"UPDATE episodes SET deletion_requested_at = NULL, deletion_removes_row = NULL "  # noqa: S608
            f"WHERE podcast_id = ? AND episode_id IN ({placeholders})"  # noqa: S608
            f"{' AND deletion_removes_row IS NOT 1' if soft_only else ''}",
            [podcast['id']] + list(episode_ids),
        )
        self.get_connection().commit()

    _DELETE_READY_SQL = (
        "FROM episodes e JOIN podcasts p ON p.id = e.podcast_id "
        "WHERE e.deletion_requested_at IS NOT NULL AND e.deletion_removes_row = 1 "
        "AND NOT EXISTS (SELECT 1 FROM processing_runs r WHERE r.podcast_id = e.podcast_id "
        "AND r.episode_id = e.episode_id AND r.state IN ('running', 'cancel_requested')) "
        "AND NOT EXISTS (SELECT 1 FROM upload_reservations u WHERE u.podcast_id = e.podcast_id "
        "AND u.scope = 'episode' AND u.target_key = e.episode_id "
        "AND u.state IN ('reserved', 'prepared', 'publishing'))"
    )

    def is_deletion_ready(self, slug: str, episode_id: str) -> bool:
        """True when the episode still carries a deletion mark and no run or upload is active."""
        row = self.get_connection().execute(  # noqa: S608
            f"SELECT 1 {self._DELETE_READY_SQL} AND p.slug = ? AND e.episode_id = ?",
            (slug, episode_id),
        ).fetchone()
        return row is not None

    def list_deletion_ready_episodes(self) -> list[tuple[str, str]]:
        """(slug, episode_id) of every marked episode with no active run or upload."""
        rows = self.get_connection().execute(  # noqa: S608
            f"SELECT p.slug, e.episode_id {self._DELETE_READY_SQL}"
        ).fetchall()
        return [(row['slug'], row['episode_id']) for row in rows]

    def clear_stale_soft_deletion_marks(self, max_age_seconds: int) -> int:
        """Clear soft marks (no hard intent) older than max_age_seconds on idle episodes; deletes nothing."""
        cutoff = (utc_now() - timedelta(seconds=max_age_seconds)).strftime(ISO_FORMAT)
        conn = self.get_connection()
        cursor = conn.execute(
            "UPDATE episodes SET deletion_requested_at = NULL, deletion_removes_row = NULL "
            "WHERE deletion_requested_at IS NOT NULL AND deletion_requested_at < ? "
            "AND (deletion_removes_row IS NULL OR deletion_removes_row = 0) "
            "AND NOT EXISTS (SELECT 1 FROM processing_runs r WHERE r.podcast_id = episodes.podcast_id "
            "AND r.episode_id = episodes.episode_id AND r.state IN ('running', 'cancel_requested')) "
            "AND NOT EXISTS (SELECT 1 FROM upload_reservations u WHERE u.podcast_id = episodes.podcast_id "
            "AND u.scope = 'episode' AND u.target_key = episodes.episode_id "
            "AND u.state IN ('reserved', 'prepared', 'publishing'))",
            (cutoff,),
        )
        conn.commit()
        return cursor.rowcount

    def delete_episode_rows(self, slug: str, episode_ids: list[str], storage) -> int:
        """Hard-delete episode rows (local and one-offs feeds), removing files first. Returns rows deleted.

        Unlike delete_episodes this drops the row, since local (imported-archive)
        and one-offs feeds have no upstream feed to re-discover from. It also drops any
        auto_process_queue rows for these ids: the queue processor would otherwise
        resurrect the episode (it reads title/url off the queue row), and the
        UNIQUE(podcast_id, episode_id) + ON CONFLICT DO NOTHING enqueue would
        swallow a future re-upload of the same id.
        """
        conn = self.get_connection()
        podcast = self.get_podcast_row(slug)
        if not podcast or not episode_ids:
            return 0

        for episode_id in episode_ids:
            storage.cleanup_episode_files(slug, episode_id)
            storage.remove_episode_artwork(slug, episode_id)

        placeholders = ','.join('?' for _ in episode_ids)
        params = [podcast['id']] + list(episode_ids)
        conn.execute(
            f"DELETE FROM auto_process_queue WHERE podcast_id = ? AND episode_id IN ({placeholders})",  # noqa: S608
            params
        )
        conn.execute(
            f"DELETE FROM stream_listeners WHERE slug = ? AND episode_id IN ({placeholders})",  # noqa: S608
            [slug] + list(episode_ids)
        )
        conn.execute(
            f"DELETE FROM stream_runs WHERE podcast_id = ? AND episode_id IN ({placeholders})",  # noqa: S608
            params
        )
        live = conn.execute(
            "SELECT profile_id, podcast_id, episode_id, changed_at FROM listening_progress "  # noqa: S608
            f"WHERE deleted = 0 AND podcast_id = ? AND episode_id IN ({placeholders})", params).fetchall()
        now = now_ms()
        for profile_id in sorted({r['profile_id'] for r in live}):
            self.listening_apply_many(conn, [
                {'podcast_id': r['podcast_id'], 'episode_id': r['episode_id'], 'device_id': SERVER_DEVICE,
                 'changed_at': max(now, r['changed_at'] + 1), 'deleted': True}
                for r in live if r['profile_id'] == profile_id], profile_id=profile_id)
        touched = [r[0] for r in conn.execute(
            "SELECT DISTINCT profile_id FROM listening_up_next "  # noqa: S608
            f"WHERE podcast_id = ? AND episode_id IN ({placeholders})", params)]
        conn.execute(
            f"DELETE FROM listening_up_next WHERE podcast_id = ? AND episode_id IN ({placeholders})",  # noqa: S608
            params
        )
        for profile_id in touched:
            at = max(now_ms(), self.listening_up_next_state(conn, profile_id=profile_id)['changedAt'] + 1)
            self._listening_set_up_next_state(conn, at, SERVER_DEVICE, profile_id=profile_id)
        delete_matches_for_episodes(conn, slug, episode_ids)
        self.detach_pattern_cuts(conn, slug, episode_ids)
        cursor = conn.execute(
            f"DELETE FROM episodes WHERE podcast_id = ? AND episode_id IN ({placeholders})",  # noqa: S608
            params
        )
        conn.commit()
        return cursor.rowcount
