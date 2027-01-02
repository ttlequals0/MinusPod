"""Readers behind the client library search and the person search, both limited to the shows a profile follows."""
from database.playback import _SORT_KEY
from database.stats import _PROCESSED_EPISODE_EXISTS_SQL
from utils.sql import chunked


class ClientDiscoveryMixin:
    def get_followed_person_candidates(self, profile_id: int, limit: int, after: tuple[str, int] | None = None) -> list[dict]:
        """(id, sort key) of the newest episodes of the followed shows that carry a podcast:person tag, after the previous page's last row."""
        where, params = '', [profile_id]
        if after is not None:
            where = f"AND ({_SORT_KEY}, e.id) < (?, ?)"
            params += list(after)
        rows = self.get_connection().execute(
            f"SELECT e.id, {_SORT_KEY} AS sort_key "  # noqa: S608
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
