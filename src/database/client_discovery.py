"""Readers behind the client library search and the person search, both limited to the shows a profile follows."""
import logging
import sqlite3

from database.playback import _SORT_KEY
from database.search import _HL_CLOSE, _HL_OPEN, _SNIPPET_COL, _bm25
from database.stats import _PROCESSED_EPISODE_EXISTS_SQL
from utils.sql import chunked

logger = logging.getLogger(__name__)

# Characters of one stored transcript that a position search reads.
TRANSCRIPT_READ_CHARS = 2_000_000


class ClientDiscoveryMixin:
    def get_followed_person_candidates(self, profile_id: int, limit: int, after: tuple[str, int] | None = None) -> list[dict]:
        """(id, sort key, stored extras) of the newest episodes of the followed shows that carry a podcast:person tag, after the previous page's last row."""
        where, params = '', [profile_id]
        if after is not None:
            where = f"AND ({_SORT_KEY}, e.id) < (?, ?)"
            params += list(after)
        rows = self.get_connection().execute(
            f"SELECT e.id, {_SORT_KEY} AS sort_key, e.item_extras "  # noqa: S608
            "FROM episodes e JOIN profile_follows f ON f.podcast_id = e.podcast_id AND f.profile_id = ? "
            f"WHERE e.item_extras LIKE '%podcast:person%' {where} ORDER BY {_SORT_KEY} DESC, e.id DESC LIMIT ?", [*params, limit])
        return [dict(r) for r in rows]

    def get_client_episodes_by_row_ids(self, row_ids: list[int]) -> dict[int, dict]:
        """Episode rows as the client reads them, by episodes.id; a row that is gone is absent."""
        found: dict[int, dict] = {}
        for chunk in chunked(list(dict.fromkeys(row_ids))):
            rows = self.get_connection().execute(
                f"SELECT e.*, {_PROCESSED_EPISODE_EXISTS_SQL} AS has_been_processed "  # noqa: S608
                f"FROM episodes e WHERE e.id IN ({','.join('?' * len(chunk))})", chunk)
            found.update({r['id']: dict(r) for r in rows})
        return found

    def search_followed_library(self, profile_id: int, query: str, columns: tuple[str, ...], limit: int) -> list[dict]:
        """(episodes.id, plain snippet) of the best matches of `query` in the named search columns, in the followed shows only.

        The query is quoted term by term before it reaches FTS, so no operator in it is read as one.
        """
        fts_query = self._safe_fts_query(query.replace('"', '""').strip())
        target = columns[0] if len(columns) == 1 else '{' + ' '.join(columns) + '}'
        snippets = ', '.join(
            f"snippet(search_index, {_SNIPPET_COL[c]}, char({ord(_HL_OPEN)}), char({ord(_HL_CLOSE)}), '...', 32)" for c in columns)
        try:
            rows = self.get_connection().execute(
                f"SELECT e.id AS row_id, {snippets} "  # noqa: S608
                "FROM search_index si "
                "JOIN podcasts p ON p.slug = si.podcast_slug "
                "JOIN profile_follows f ON f.podcast_id = p.id AND f.profile_id = ? "
                "JOIN episodes e ON e.podcast_id = p.id AND e.episode_id = si.content_id "
                "WHERE si.content_type = 'episode' "
                f"AND search_index MATCH 'content_type:episode AND {target}:(' || ? || ')' "
                f"ORDER BY {_bm25(columns)} LIMIT ?", (profile_id, fts_query, limit)).fetchall()
        except sqlite3.OperationalError as exc:
            logger.warning("A library search could not run: %s", type(exc).__name__)
            return []
        out = []
        for row in rows:
            text = next((v for v in tuple(row)[1:] if v and _HL_OPEN in v), None) or row[1] or ''
            out.append({'row_id': row['row_id'], 'snippet': text.replace(_HL_OPEN, '').replace(_HL_CLOSE, '')})
        return out

    def iter_transcripts_for_positions(self, row_ids: list[int]):
        """Yield (episodes.id, original transcript text, applied cuts JSON) one episode at a time, so one transcript is held at once.

        An episode with no transcript is skipped. The caller reads no other query until the iteration ends.
        """
        for chunk in chunked(list(dict.fromkeys(row_ids))):
            rows = self.get_connection().execute(
                "SELECT e.id, substr(COALESCE(ed.original_transcript_text, ed.transcript_text), 1, ?) AS text, "  # noqa: S608
                "ed.applied_cuts_json FROM episodes e JOIN episode_details ed ON ed.episode_id = e.id "
                f"WHERE e.id IN ({','.join('?' * len(chunk))})", [TRANSCRIPT_READ_CHARS, *chunk])
            for r in rows:
                if r['text']:
                    yield r['id'], r['text'], r['applied_cuts_json']
