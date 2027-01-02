"""A profile's listening statistics read from session parts, monthly rollups and the daily counters kept from before its first session."""
import calendar
import json
import sqlite3
from datetime import datetime, timezone
from itertools import chain

from database.listening import CHUNK, _chunks, _pairs_sql
from database.settings import instance_zone
from listening_sessions import check_rollup_row
from listening_time import mask_days, resolve_today
from utils.source_guid import show_key

COUNTS = ('listened_ms', 'saved_by_speed_ms', 'saved_by_trimming_ms', 'skipped_ms', 'saved_by_ad_cuts_ms',
          'sessions', 'episodes_finished')
_COUNTER_COLUMNS = ('listened', 'saved_by_speed', 'saved_by_trimming', 'skipped', 'saved_by_ad_cuts')
_SUMS = ', '.join(f'COALESCE(SUM({c}), 0) AS {c}' for c in COUNTS)
_GROUP_KEY = {'day': 'day', 'hour': 'CAST(hour AS TEXT)', 'show': 'show_key', 'episode': "show_key || '/' || episode_id"}


def zero_counts() -> dict:
    return dict.fromkeys(COUNTS, 0)


def add_counts(total: dict, row) -> None:
    for name in COUNTS:
        total[name] += row[name] or 0


def counter_counts(row) -> dict:
    """The five counters of a daily row, stored in seconds, as milliseconds."""
    out = zero_counts()
    for name, column in zip(COUNTS, _COUNTER_COLUMNS, strict=False):
        out[name] = (row[column] or 0) * 1000
    return out


def _nonzero(counts: dict) -> bool:
    return any(counts[name] for name in COUNTS)


class ListeningStatsMixin:
    """Every read takes the caller's connection and the profile."""

    @staticmethod
    def counter_show_keys(conn, slugs) -> dict[str, tuple[str, str | None]]:
        """Map each slug of a daily counter to (show key, title); a feed that is gone keeps its slug as the key."""
        found: dict[str, tuple[str, str | None]] = {}
        slugs = list(dict.fromkeys(slugs))
        for chunk in _chunks(slugs, 2 * CHUNK):
            rows = conn.execute(
                "SELECT slug, title, source_guid, source_url FROM podcasts "  # noqa: S608
                f"WHERE slug IN ({', '.join('?' * len(chunk))})", chunk)
            for r in rows:
                found[r['slug']] = (show_key(dict(r)) or r['slug'], r['title'])
        return {slug: found.get(slug, (slug, None)) for slug in slugs}

    def stats_between(self, conn, profile_id: int, from_day: str, to_day: str, group_by: str) -> list[dict]:
        """Groups of totals in milliseconds with a key; days also hold the daily counters and shows add whole-month rollups."""
        key = _GROUP_KEY[group_by]
        groups: dict[str, dict] = {}
        rows = conn.execute(
            f"SELECT {key} AS k, {_SUMS} FROM listening_session_parts "  # noqa: S608
            f"WHERE profile_id = ? AND day BETWEEN ? AND ? GROUP BY k", (profile_id, from_day, to_day))
        for r in rows:
            add_counts(groups.setdefault(r['k'], zero_counts()), r)
        if group_by in ('day', 'show'):
            counters = conn.execute(
                "SELECT day, slug, SUM(listened) AS listened, SUM(saved_by_speed) AS saved_by_speed, "
                "SUM(saved_by_trimming) AS saved_by_trimming, SUM(skipped) AS skipped, "
                "SUM(saved_by_ad_cuts) AS saved_by_ad_cuts FROM listening_statistics "
                "WHERE profile_id = ? AND day BETWEEN ? AND ? GROUP BY day, slug", (profile_id, from_day, to_day)).fetchall()
            keys = self.counter_show_keys(conn, [r['slug'] for r in counters])
            for r in counters:
                add_counts(groups.setdefault(r['day'] if group_by == 'day' else keys[r['slug']][0], zero_counts()),
                           counter_counts(r))
        if group_by == 'show':
            rollups = conn.execute(
                f"SELECT show_key AS k, month, {_SUMS} FROM listening_rollups "  # noqa: S608
                "WHERE profile_id = ? AND show_key != '' AND month BETWEEN ? AND ? GROUP BY show_key, month",
                (profile_id, from_day[:7], to_day[:7]))
            for r in rollups:
                year, month = int(r['month'][:4]), int(r['month'][5:])
                first, last = f"{r['month']}-01", f"{r['month']}-{calendar.monthrange(year, month)[1]:02d}"
                if from_day <= first and last <= to_day:
                    add_counts(groups.setdefault(r['k'], zero_counts()), r)
        return [{'key': k, **counts} for k, counts in groups.items() if _nonzero(counts)]

    def stats_summary(self, conn, profile_id: int) -> dict:
        """Totals in milliseconds over parts, rollups and counters, and the first day with data."""
        total = zero_counts()
        add_counts(total, conn.execute(f"SELECT {_SUMS} FROM listening_session_parts WHERE profile_id = ?",  # noqa: S608
                                       (profile_id,)).fetchone())
        add_counts(total, conn.execute(f"SELECT {_SUMS} FROM listening_rollups WHERE profile_id = ?",  # noqa: S608
                                       (profile_id,)).fetchone())
        counters = conn.execute(
            "SELECT SUM(listened) AS listened, SUM(saved_by_speed) AS saved_by_speed, "
            "SUM(saved_by_trimming) AS saved_by_trimming, SUM(skipped) AS skipped, SUM(saved_by_ad_cuts) AS saved_by_ad_cuts, "
            "MIN(day) AS first FROM listening_statistics WHERE profile_id = ?", (profile_id,)).fetchone()
        add_counts(total, counter_counts(counters))
        firsts = [counters['first'],
                  conn.execute("SELECT MIN(day) FROM listening_session_parts WHERE profile_id = ?", (profile_id,)).fetchone()[0]]
        for r in conn.execute("SELECT month, days_mask FROM listening_rollups WHERE profile_id = ?", (profile_id,)):
            days = mask_days(r['month'], r['days_mask'])
            firsts.append(days[0] if days else f"{r['month']}-01")
        total['since'] = min((d for d in firsts if d), default=None)
        return total

    @staticmethod
    def all_listening_days(conn, profile_id: int) -> set[str]:
        """Every local day with listening: part days, counter days with listening, and rollup mask days."""
        days = {r[0] for r in conn.execute("SELECT DISTINCT day FROM listening_session_parts WHERE profile_id = ?",
                                           (profile_id,))}
        days.update(r[0] for r in conn.execute(
            "SELECT DISTINCT day FROM listening_statistics WHERE profile_id = ? AND listened > 0", (profile_id,)))
        for r in conn.execute("SELECT month, days_mask FROM listening_rollups WHERE profile_id = ?", (profile_id,)):
            days.update(mask_days(r['month'], r['days_mask']))
        return days

    @staticmethod
    def latest_session_offset(conn, profile_id: int) -> int | None:
        row = conn.execute("SELECT utc_offset_minutes FROM listening_sessions WHERE profile_id = ? "
                           "ORDER BY started_at DESC, session_id DESC LIMIT 1", (profile_id,)).fetchone()
        return row[0] if row else None

    def show_titles(self, conn, profile_id: int, keys: list[str]) -> dict[str, str | None]:
        """A title per show key: the newest session's, else a rollup's, else the feed's."""
        titles: dict[str, str | None] = {}
        keys = list(dict.fromkeys(keys))
        for chunk in _chunks(keys, 2 * CHUNK):
            marks = ', '.join('?' * len(chunk))
            for table in ('listening_rollups', 'listening_sessions'):
                order = 'month' if table == 'listening_rollups' else 'started_at, session_id'
                rows = conn.execute(
                    f"SELECT show_key, show_title FROM {table} WHERE profile_id = ? AND show_key IN ({marks}) "  # noqa: S608
                    f"AND show_title IS NOT NULL AND show_title != '' ORDER BY {order}", [profile_id, *chunk])
                titles.update({r['show_key']: r['show_title'] for r in rows})
        if any(k not in titles for k in keys):
            for r in conn.execute("SELECT slug, title, source_guid, source_url FROM podcasts"):
                titles.setdefault(show_key(dict(r)) or r['slug'], r['title'])
        return {k: titles.get(k) for k in keys}

    @staticmethod
    def episode_titles(conn, profile_id: int, refs: list[tuple[str, str]]) -> dict[tuple[str, str], str | None]:
        """A title per (show key, episode id): the newest session's."""
        titles: dict[tuple[str, str], str | None] = {}
        refs = list(dict.fromkeys(refs))
        for chunk in _chunks(refs):
            rows = conn.execute(
                "SELECT show_key, episode_id, episode_title FROM listening_sessions "  # noqa: S608
                f"WHERE profile_id = ? AND (show_key, episode_id) IN (VALUES {_pairs_sql(len(chunk))}) "
                "AND episode_title IS NOT NULL AND episode_title != '' ORDER BY started_at, session_id",
                [profile_id, *chain.from_iterable(chunk)])
            titles.update({(r['show_key'], r['episode_id']): r['episode_title'] for r in rows})
        return {ref: titles.get(ref) for ref in refs}

    @staticmethod
    def history_rows(conn, profile_id: int, after: tuple[int, str] | None, limit: int) -> list[sqlite3.Row]:
        """Stored sessions, newest first, past the keyset position `after`."""
        if after is None:
            return conn.execute("SELECT * FROM listening_sessions WHERE profile_id = ? "
                                "ORDER BY started_at DESC, session_id DESC LIMIT ?", (profile_id, limit)).fetchall()
        return conn.execute("SELECT * FROM listening_sessions WHERE profile_id = ? AND (started_at, session_id) < (?, ?) "
                            "ORDER BY started_at DESC, session_id DESC LIMIT ?", (profile_id, *after, limit)).fetchall()

    @staticmethod
    def progress_for_insights(conn, profile_id: int) -> list[sqlite3.Row]:
        """Started episodes: a position above zero or played, with the feed they belong to."""
        return conn.execute(
            "SELECT p.slug, p.title, p.source_guid, p.source_url, lp.position_seconds, lp.duration_seconds, lp.played "
            "FROM listening_progress lp JOIN podcasts p ON p.id = lp.podcast_id "
            "WHERE lp.profile_id = ? AND lp.deleted = 0 AND (lp.position_seconds > 0 OR lp.played = 1)",
            (profile_id,)).fetchall()

    @staticmethod
    def year_has_listening(conn, profile_id: int, year: int) -> bool:
        """True when a part, a rollup month or a counter day with listening lies in the year."""
        first, last = f'{year}-01-01', f'{year}-12-31'
        return any((
            conn.execute("SELECT 1 FROM listening_session_parts WHERE profile_id = ? AND day BETWEEN ? AND ? LIMIT 1",
                         (profile_id, first, last)).fetchone(),
            conn.execute("SELECT 1 FROM listening_rollups WHERE profile_id = ? AND month BETWEEN ? AND ? LIMIT 1",
                         (profile_id, first[:7], last[:7])).fetchone(),
            conn.execute("SELECT 1 FROM listening_statistics WHERE profile_id = ? AND day BETWEEN ? AND ? LIMIT 1",
                         (profile_id, first, last)).fetchone()))

    def wrap_inputs(self, conn, profile_id: int, year: int) -> dict:
        """Totals of one local year by month and show, its listening days, and milliseconds per hour from parts."""
        first, last = f'{year}-01-01', f'{year}-12-31'
        by_month = {m: zero_counts() for m in range(1, 13)}
        by_show: dict[str, dict] = {}
        days: set[str] = set()
        for r in conn.execute(
                f"SELECT CAST(substr(day, 6, 2) AS INTEGER) AS m, show_key, day, hour, {_SUMS} FROM listening_session_parts "  # noqa: S608
                "WHERE profile_id = ? AND day BETWEEN ? AND ? GROUP BY m, show_key, day, hour", (profile_id, first, last)):
            add_counts(by_month[r['m']], r)
            add_counts(by_show.setdefault(r['show_key'], zero_counts()), r)
            days.add(r['day'])
        hours = {r['hour']: r['listened_ms'] for r in conn.execute(
            "SELECT hour, SUM(listened_ms) AS listened_ms FROM listening_session_parts "
            "WHERE profile_id = ? AND day BETWEEN ? AND ? GROUP BY hour", (profile_id, first, last))}
        for r in conn.execute(f"SELECT show_key, month, days_mask, {_SUMS} FROM listening_rollups "  # noqa: S608
                              "WHERE profile_id = ? AND month BETWEEN ? AND ? GROUP BY show_key, month, days_mask",
                              (profile_id, first[:7], last[:7])):
            add_counts(by_month[int(r['month'][5:])], r)
            if r['show_key']:
                add_counts(by_show.setdefault(r['show_key'], zero_counts()), r)
            days.update(mask_days(r['month'], r['days_mask']))
        counters = conn.execute(
            "SELECT day, slug, SUM(listened) AS listened, SUM(saved_by_speed) AS saved_by_speed, "
            "SUM(saved_by_trimming) AS saved_by_trimming, SUM(skipped) AS skipped, SUM(saved_by_ad_cuts) AS saved_by_ad_cuts "
            "FROM listening_statistics WHERE profile_id = ? AND day BETWEEN ? AND ? GROUP BY day, slug",
            (profile_id, first, last)).fetchall()
        keys = self.counter_show_keys(conn, [r['slug'] for r in counters])
        for r in counters:
            counts = counter_counts(r)
            add_counts(by_month[int(r['day'][5:7])], counts)
            add_counts(by_show.setdefault(keys[r['slug']][0], zero_counts()), counts)
            if r['listened'] > 0:
                days.add(r['day'])
        return {'by_month': by_month, 'by_show': by_show, 'days': days, 'hours': hours}

    @staticmethod
    def stats_version(conn, profile_id: int) -> int:
        row = conn.execute("SELECT stats_version FROM listening_totals WHERE profile_id = ?", (profile_id,)).fetchone()
        return row[0] if row else 0

    def listening_wrap(self, conn, profile_id: int, year: int, *, build) -> dict | None:
        """The cached wrap of a year while the profile's statistics are unchanged, else a fresh `build()` stored in its place."""
        version = self.stats_version(conn, profile_id)
        cached = conn.execute("SELECT version, body FROM listening_wraps WHERE profile_id = ? AND year = ?",
                              (profile_id, year)).fetchone()
        if cached and cached['body'] is not None and cached['version'] == version:
            return json.loads(cached['body'])
        body = build()
        if body is None:
            return None
        with self.transaction(immediate=True) as write:
            write.execute(
                "INSERT INTO listening_wraps (profile_id, year, version, body) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(profile_id, year) DO UPDATE SET version = excluded.version, body = excluded.body",
                (profile_id, year, version, json.dumps(body)))
        return body

    def listening_add_rollups(self, conn, rows: list[dict], *, profile_id: int, import_id: str) -> int:
        """Store the monthly rows of one import, replacing that import's earlier rows, and bump the statistics version."""
        columns = ('show_title', *COUNTS, 'days_mask')
        for r in rows:
            check_rollup_row(r['month'], r.get('days_mask', 0), {c: r.get(c, 0) for c in COUNTS})
        conn.executemany(
            f"INSERT INTO listening_rollups (profile_id, show_key, month, import_id, {', '.join(columns)}) "  # noqa: S608
            f"VALUES (?, ?, ?, ?, {', '.join('?' * len(columns))}) "
            "ON CONFLICT(profile_id, show_key, month, import_id) DO UPDATE SET "
            + ', '.join(f'{c} = excluded.{c}' for c in columns),
            [(profile_id, r['show_key'], r['month'], import_id, *(r.get(c, 0 if c != 'show_title' else None) for c in columns))
             for r in rows])
        self.listening_touch_statistics(conn, profile_id=profile_id)
        return len(rows)

    def listening_announce_wrap(self, conn, profile_id: int, now_ms: int) -> int | None:
        """Send wrap_ready once for the year that just ended in the listener's zone, if they listened in it; the year or None."""
        now = datetime.fromtimestamp(now_ms / 1000, tz=timezone.utc)
        year = resolve_today(None, self.latest_session_offset(conn, profile_id), instance_zone(self), now).year - 1
        first, last = f'{year}-01-01', f'{year}-12-31'
        ready = conn.execute(
            "SELECT NOT COALESCE((SELECT announced FROM listening_wraps WHERE profile_id = ?1 AND year = ?2), 0) AND ("
            "EXISTS(SELECT 1 FROM listening_session_parts WHERE profile_id = ?1 AND day BETWEEN ?3 AND ?4) OR "
            "EXISTS(SELECT 1 FROM listening_rollups WHERE profile_id = ?1 AND month BETWEEN ?5 AND ?6) OR "
            "EXISTS(SELECT 1 FROM listening_statistics WHERE profile_id = ?1 AND day BETWEEN ?3 AND ?4))",
            (profile_id, year, first, last, first[:7], last[:7])).fetchone()[0]
        if not ready:
            return None
        conn.execute("INSERT INTO listening_wraps (profile_id, year, announced) VALUES (?, ?, 1) "
                     "ON CONFLICT(profile_id, year) DO UPDATE SET announced = 1", (profile_id, year))
        self.record_client_event('wrap_ready', profile_id=profile_id, year=year, conn=conn)
        return year
