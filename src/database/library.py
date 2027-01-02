"""Readers and ledgers behind the client library: the daily allowance of new feeds, the latest episodes, and batched lookups."""
from datetime import date, timedelta
from functools import lru_cache

from database.client_requests import local_day
from database.playback import _PAIR_CHUNK, _SORT_KEY, PREFERRED_FEED_ORDER, _pairs
from database.settings import instance_zone
from database.stats import _PROCESSED_EPISODE_EXISTS_SQL
from utils.source_guid import derived_guid
from utils.sql import chunked
from utils.time import utc_now_iso


class LibraryMixin:
    def reserve_new_feed(self, profile_id: int, limit: int) -> str | None:
        """Count one new feed against the profile's day and return that day, or None when the day is full."""
        # A ledger apart from client_processing_requests: an administrator's reset of today's requests leaves new feeds alone.
        day = local_day(instance_zone(self))
        with self.transaction(immediate=True) as conn:
            used = conn.execute(
                "SELECT added FROM client_feed_additions WHERE profile_id = ? AND day = ?", (profile_id, day)).fetchone()
            if used is not None and used['added'] >= limit:
                return None
            conn.execute(
                "INSERT INTO client_feed_additions (profile_id, day, added) VALUES (?, ?, 1) "
                "ON CONFLICT(profile_id, day) DO UPDATE SET added = added + 1", (profile_id, day))
        return day

    def purge_new_feed_additions(self) -> int:
        """Delete ledger days more than a week old; returns the count."""
        cutoff = _week_before(local_day(instance_zone(self)))
        with self.transaction(immediate=True) as conn:
            return conn.execute("DELETE FROM client_feed_additions WHERE day < ?", (cutoff,)).rowcount

    def release_new_feed(self, profile_id: int, day: str) -> None:
        """Give back a count taken by reserve_new_feed, for a feed that was not added after all."""
        with self.transaction(immediate=True) as conn:
            conn.execute(
                "UPDATE client_feed_additions SET added = MAX(added - 1, 0) WHERE profile_id = ? AND day = ?",
                (profile_id, day))

    def first_match_open(self, profile_id: int) -> bool:
        """Whether the profile has not yet completed a match in which every address was attempted."""
        row = self.get_connection().execute("SELECT first_match_at FROM profiles WHERE id = ?", (profile_id,)).fetchone()
        return row is not None and row['first_match_at'] is None

    def claim_first_match(self, profile_id: int) -> bool:
        """True once per profile: the caller completes the profile's first match, which the daily allowance does not count."""
        with self.transaction(immediate=True) as conn:
            return conn.execute(
                "UPDATE profiles SET first_match_at = ? WHERE id = ? AND first_match_at IS NULL",
                (utc_now_iso(), profile_id)).rowcount > 0

    def get_latest_followed_episodes(self, profile_id: int, limit: int, after: tuple[str, int] | None = None) -> list[dict]:
        """Episodes of the profile's followed shows, latest first, after the (sort key, id) of the previous page's last row."""
        where, params = '', [profile_id]
        if after is not None:
            where = f"AND ({_SORT_KEY}, e.id) < (?, ?)"
            params += list(after)
        rows = self.get_connection().execute(
            f"SELECT e.*, {_PROCESSED_EPISODE_EXISTS_SQL} AS has_been_processed, {_SORT_KEY} AS sort_key "  # noqa: S608
            "FROM episodes e JOIN profile_follows f ON f.podcast_id = e.podcast_id AND f.profile_id = ? "
            f"WHERE 1 = 1 {where} ORDER BY {_SORT_KEY} DESC, e.id DESC LIMIT ?", [*params, limit])
        return [dict(r) for r in rows]

    def get_podcast_rows_by_source_urls(self, urls) -> dict[str, dict]:
        """{source url: podcast row} for the addresses given; the newest row wins an address kept by two feeds."""
        found: dict[str, dict] = {}
        for chunk in chunked(list(dict.fromkeys(urls))):
            rows = self.get_connection().execute(
                f"SELECT * FROM podcasts WHERE source_url IN ({','.join('?' * len(chunk))}) "  # noqa: S608
                "ORDER BY created_at, id", chunk)
            found.update({r['source_url']: dict(r) for r in rows})
        return found

    def get_podcast_rows_sharing_show_keys(self, keys, *, unkeyed_rows=None) -> dict[str, list[dict]]:
        """{show key: every podcast row with that key, preferred first}; an administrator-added feed, then the oldest.

        unkeyed_rows: a reader of the rows without a stored guid, so a caller resolving many times shares one read."""
        wanted = list(dict.fromkeys(k.strip().lower() for k in keys if k and k.strip()))
        found: dict[str, list[dict]] = {}
        for chunk in chunked(wanted):
            rows = self.get_connection().execute(
                f"SELECT * FROM podcasts WHERE lower(source_guid) IN ({','.join('?' * len(chunk))}) "  # noqa: S608
                f"ORDER BY {PREFERRED_FEED_ORDER}", chunk)
            for r in rows:
                found.setdefault(r['source_guid'].lower(), []).append(dict(r))
        for row in (unkeyed_rows or self.get_podcast_rows_without_source_guid)():
            shown = (derived_guid(row.get('source_url')) or '').lower()
            if shown in wanted:
                found.setdefault(shown, []).append(row)
        for rows in found.values():
            rows.sort(key=lambda r: (bool(r.get('device_added')), r.get('created_at') or '', r['id']))
        return found

    def get_podcast_rows_by_addresses(self, urls) -> dict[str, dict]:
        """{derived key of the address: preferred podcast row} for the addresses given, equal after host, port and fragment are normalised."""
        wanted = {derived_guid(u) for u in urls if u}
        chosen: dict[str, int] = {}
        for row in self.get_connection().execute(
                f"SELECT id, source_url FROM podcasts WHERE source_url != '' ORDER BY {PREFERRED_FEED_ORDER}"):  # noqa: S608
            shown = _derived(row['source_url'])
            if shown in wanted:
                chosen.setdefault(shown, row['id'])
        rows = self.get_podcast_rows_by_ids(list(chosen.values()))
        return {shown: rows[pid] for shown, pid in chosen.items() if pid in rows}

    def get_client_episodes_by_enclosures(self, pairs: list[tuple[int, str]]) -> dict[tuple[int, str], dict]:
        """Episode rows by (podcast_id, enclosure url); the newest episode wins an address kept by two."""
        found: dict[tuple[int, str], dict] = {}
        for chunk in chunked(list(dict.fromkeys(pairs)), _PAIR_CHUNK):
            rows = self.get_connection().execute(
                f"SELECT e.*, {_PROCESSED_EPISODE_EXISTS_SQL} AS has_been_processed "  # noqa: S608
                f"FROM episodes e WHERE (e.podcast_id, e.original_url) IN (VALUES {_pairs(len(chunk))}) ORDER BY e.id",
                [value for pair in chunk for value in pair])
            found.update({(r['podcast_id'], r['original_url']): dict(r) for r in rows})
        return found


@lru_cache(maxsize=8192)
def _derived(url: str) -> str | None:
    """derived_guid of a stored address, remembered: the normalisation is pure and the scan reads every feed."""
    return derived_guid(url)


def _week_before(day: str) -> str:
    """The date seven days before a YYYY-MM-DD day, as the same format."""
    return (date.fromisoformat(day) - timedelta(days=7)).isoformat()
