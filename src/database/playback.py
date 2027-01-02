"""Batched readers behind the client playback answer: one query per kind of fact, however many episodes."""
from database.queue import _ORDERED_BY
from database.stats import _PROCESSED_EPISODE_EXISTS_SQL
from database.stream_runs import _decode
from utils.source_guid import derived_guid
from utils.sql import chunked

# (podcast_id, episode_id) pairs per statement: two variables each.
_PAIR_CHUNK = 250

_SORT_KEY = "COALESCE(e.published_at, e.created_at)"
# Which feed answers a key that several share: one the administrator added, then the oldest.
PREFERRED_FEED_ORDER = "added_by_profile_id IS NOT NULL, created_at, id"
_QUEUE_PLACE_SQL = """
    SELECT slug, episode_id, priority, position, queue_lane, feed_passthrough_enabled, skip_ad_detection,
           skip_second_pass, detection_mode, chapters_mode, episode_passthrough_enabled, episode_reprocess_mode
    FROM (
        SELECT p.slug, q.episode_id, q.priority, q.lane AS queue_lane,
               p.passthrough_enabled AS feed_passthrough_enabled, p.skip_ad_detection, p.skip_second_pass,
               p.detection_mode, p.chapters_mode,
               e.passthrough_enabled AS episode_passthrough_enabled, e.reprocess_mode AS episode_reprocess_mode,
               ROW_NUMBER() OVER (ORDER BY {order}) AS position
        FROM ordered o
        JOIN auto_process_queue q ON q.id = o.id
        JOIN podcasts p ON q.podcast_id = p.id
        LEFT JOIN episodes e ON e.podcast_id = q.podcast_id AND e.episode_id = q.episode_id
    ) WHERE (slug, episode_id) IN (VALUES {pairs})"""


def _pairs(count: int) -> str:
    return ', '.join(['(?, ?)'] * count)


class PlaybackMixin:
    def get_client_episode(self, podcast_id: int, episode_id: str) -> dict | None:
        """One episodes row with has_been_processed, without the transcript and prompt columns."""
        row = self.get_connection().execute(
            f"SELECT e.*, {_PROCESSED_EPISODE_EXISTS_SQL} AS has_been_processed "  # noqa: S608
            "FROM episodes e WHERE e.podcast_id = ? AND e.episode_id = ?", (podcast_id, episode_id)).fetchone()
        return dict(row) if row else None

    def get_client_episode_page(self, podcast_id: int, limit: int, after: tuple[str, int] | None = None) -> list[dict]:
        """Episodes latest first, at most `limit`, after the (sort key, id) of the last row of the previous page."""
        where, params = '', [podcast_id]
        if after is not None:
            where = f"AND ({_SORT_KEY}, e.id) < (?, ?)"
            params += list(after)
        rows = self.get_connection().execute(
            f"SELECT e.*, {_PROCESSED_EPISODE_EXISTS_SQL} AS has_been_processed, {_SORT_KEY} AS sort_key "  # noqa: S608
            f"FROM episodes e WHERE e.podcast_id = ? {where} ORDER BY {_SORT_KEY} DESC, e.id DESC LIMIT ?",
            [*params, limit])
        return [dict(r) for r in rows]

    def get_client_episodes_by_keys(self, keys: list[tuple[int, str]]) -> dict[tuple[int, str], dict]:
        """Episode rows as get_client_episode reads them, by (podcast_id, episode_id); missing episodes are absent."""
        found: dict[tuple[int, str], dict] = {}
        for chunk in chunked(list(dict.fromkeys(keys)), _PAIR_CHUNK):
            rows = self.get_connection().execute(
                f"SELECT e.*, {_PROCESSED_EPISODE_EXISTS_SQL} AS has_been_processed "  # noqa: S608
                f"FROM episodes e WHERE (e.podcast_id, e.episode_id) IN (VALUES {_pairs(len(chunk))})",
                [value for key in chunk for value in key])
            found.update({(r['podcast_id'], r['episode_id']): dict(r) for r in rows})
        return found

    def get_client_up_next_episodes(self, profile_id: int) -> list[dict]:
        """The episode rows of a profile's Up Next in list order; an entry whose episode is gone is left out."""
        rows = self.get_connection().execute(
            f"SELECT e.*, {_PROCESSED_EPISODE_EXISTS_SQL} AS has_been_processed "  # noqa: S608
            "FROM listening_up_next u JOIN episodes e ON e.podcast_id = u.podcast_id AND e.episode_id = u.episode_id "
            "WHERE u.profile_id = ? ORDER BY u.position", (profile_id,))
        return [dict(r) for r in rows]

    def get_podcast_row_by_source_guid(self, guid: str) -> dict | None:
        """The preferred podcast row whose source guid is `guid`, ignoring case: an administrator-added feed, then the oldest."""
        row = self.get_connection().execute(
            f"SELECT * FROM podcasts WHERE lower(source_guid) = ? ORDER BY {PREFERRED_FEED_ORDER} LIMIT 1", (guid.lower(),)).fetchone()  # noqa: S608
        return dict(row) if row else None

    def get_podcast_row_by_show_key(self, key: str, *, unkeyed_rows=None) -> dict | None:
        """The podcast row whose show key is `key`: a stored guid first, else the key derived from the feed address.

        An administrator-added feed, then the oldest, wins a collision; a feed with a stored guid never answers to a derived key.
        unkeyed_rows: a reader of the rows without a stored guid, so a caller resolving many keys shares one read."""
        wanted = key.strip().lower()
        declared = self.get_podcast_row_by_source_guid(wanted)
        if declared is not None:
            return declared
        for row in (unkeyed_rows or self.get_podcast_rows_without_source_guid)():
            shown = derived_guid(row.get('source_url'))
            if shown and shown.lower() == wanted:
                return row
        return None

    def get_podcast_rows_without_source_guid(self) -> list[dict]:
        """Podcast rows that declare no guid, preferred first: the shows whose key is derived from the feed address."""
        rows = self.get_connection().execute(
            f"SELECT * FROM podcasts WHERE source_guid IS NULL OR source_guid = '' ORDER BY {PREFERRED_FEED_ORDER}")  # noqa: S608
        return [dict(r) for r in rows]

    def get_podcast_rows_by_ids(self, podcast_ids: list[int]) -> dict[int, dict]:
        """Podcast rows by id, one query."""
        rows: dict[int, dict] = {}
        for chunk in chunked(list(podcast_ids)):
            found = self.get_connection().execute(
                f"SELECT * FROM podcasts WHERE id IN ({','.join('?' * len(chunk))})", chunk)  # noqa: S608
            rows.update({r['id']: dict(r) for r in found})
        return rows

    def get_pending_queue_places(self, pairs: list[tuple[str, str]]) -> dict[tuple[str, str], dict]:
        """Dequeue place (1-based), priority and the mode columns admission reads, by (slug, episode_id)."""
        places: dict[tuple[str, str], dict] = {}
        if not pairs:
            return places
        cte, params = self._ordered_pending()
        for chunk in chunked(list(pairs), _PAIR_CHUNK):
            sql = cte + _QUEUE_PLACE_SQL.format(order=_ORDERED_BY, pairs=_pairs(len(chunk)))
            flat = [value for pair in chunk for value in pair]
            for row in self.get_connection().execute(sql, [*params, *flat]):
                places[(row['slug'], row['episode_id'])] = dict(row)
        return places

    def get_stream_runs_for(self, keys: list[tuple[int, str]]) -> dict[tuple[int, str], dict]:
        """Stream rows by (podcast_id, episode_id)."""
        runs: dict[tuple[int, str], dict] = {}
        for chunk in chunked(list(keys), _PAIR_CHUNK):
            flat = [value for key in chunk for value in key]
            rows = self.get_connection().execute(
                "SELECT * FROM stream_runs "  # noqa: S608
                f"WHERE (podcast_id, episode_id) IN (VALUES {_pairs(len(chunk))})", flat)
            runs.update({(r['podcast_id'], r['episode_id']): _decode(r) for r in rows})
        return runs

    def get_episode_asset_flags(self, episode_pks: list[int]) -> dict[int, tuple[bool, bool]]:
        """(has transcript, has chapters) by episodes.id, read from the narrow feed-details cache."""
        flags: dict[int, tuple[bool, bool]] = {}
        to_fill: list[int] = []
        for chunk in chunked(list(episode_pks)):
            rows = self.get_connection().execute(
                f"""SELECT e.id, {self._FEED_DETAIL_COLS}, {self._FEED_PENDING_FILL}
                    FROM episodes e {self._FEED_DETAIL_JOINS}
                    WHERE e.id IN ({','.join('?' * len(chunk))})""", chunk)  # noqa: S608
            for r in rows:
                flags[r['id']] = (bool(r['has_transcript_vtt']), bool(r['chapters_json']))
                if r['_feed_pending_fill']:
                    to_fill.append(r['id'])
        if to_fill:
            self._fill_feed_details(to_fill)
        return flags

    def get_profile_progress_for(self, profile_id: int, keys: list[tuple[int, str]]) -> dict[tuple[int, str], dict]:
        """A profile's live progress rows by (podcast_id, episode_id)."""
        progress: dict[tuple[int, str], dict] = {}
        for chunk in chunked(list(keys), _PAIR_CHUNK):
            flat = [value for key in chunk for value in key]
            rows = self.get_connection().execute(
                "SELECT podcast_id, episode_id, position_seconds, played, processed_version, changed_at, "  # noqa: S608
                "original_position_seconds, audio, chapter_original_start "
                "FROM listening_progress WHERE profile_id = ? AND deleted = 0 "
                f"AND (podcast_id, episode_id) IN (VALUES {_pairs(len(chunk))})", [profile_id, *flat])
            progress.update({(r['podcast_id'], r['episode_id']): dict(r) for r in rows})
        return progress
