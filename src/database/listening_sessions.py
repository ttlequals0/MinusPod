"""Listening sessions that playback clients upload: storage, idempotency and the sync page."""
import logging
import sqlite3
import uuid
from itertools import chain

from database.listening import CHUNK, _chunks, _pairs_sql
from session_archive import remove_archive
from listening_sessions import check_rollup_row, session_amounts, session_parts
from listening_time import day_bit, month_of
from utils.source_guid import show_key

logger = logging.getLogger('podcast.database')

_SESSION_COLUMNS = (
    'profile_id', 'session_id', 'seq', 'device_id', 'slug', 'show_key', 'episode_id', 'show_title', 'episode_title',
    'media_version', 'audio', 'started_at', 'utc_offset_minutes', 'wall_seconds', 'from_position', 'to_position',
    'original_from', 'original_to', 'speed', 'trim_saved_seconds', 'skipped_seconds', 'ad_seconds_saved',
    'end_reason')
_ROLLUP_COLUMNS = ('listened_ms', 'saved_by_speed_ms', 'saved_by_trimming_ms', 'skipped_ms',
                   'saved_by_ad_cuts_ms', 'sessions', 'episodes_finished')
_PART_COLUMNS = ('profile_id', 'session_id', 'part', 'day', 'hour', 'show_key', 'episode_id', 'listened_ms',
                 'saved_by_speed_ms', 'saved_by_trimming_ms', 'skipped_ms', 'saved_by_ad_cuts_ms', 'sessions',
                 'episodes_finished')


def _is_uuid(value: str) -> bool:
    try:
        uuid.UUID(value)
    except ValueError:
        return False
    return True


def stored_session(row: sqlite3.Row) -> dict:
    """A StoredSession as the sync returns it."""
    out = {
        'sessionId': row['session_id'], 'slug': row['slug'], 'episodeId': row['episode_id'],
        'mediaVersion': row['media_version'], 'audio': row['audio'], 'startedAt': row['started_at'],
        'utcOffsetMinutes': row['utc_offset_minutes'], 'wallSeconds': row['wall_seconds'],
        'fromPositionSeconds': row['from_position'], 'toPositionSeconds': row['to_position'],
        'originalFromPositionSeconds': row['original_from'], 'originalToPositionSeconds': row['original_to'],
        'speed': row['speed'], 'trimSavedSeconds': row['trim_saved_seconds'],
        'skippedSeconds': row['skipped_seconds'], 'endReason': row['end_reason'], 'deviceId': row['device_id'],
        'adSecondsSaved': row['ad_seconds_saved'], 'title': row['episode_title'], 'showTitle': row['show_title'],
    }
    if _is_uuid(row['show_key']):
        out['showKey'] = row['show_key']
    return out


BACKUP_ROLLUP_FIELDS = (('listened_ms', 'listenedMs'), ('saved_by_speed_ms', 'savedBySpeedMs'),
                         ('saved_by_trimming_ms', 'savedByTrimmingMs'), ('skipped_ms', 'skippedMs'),
                         ('saved_by_ad_cuts_ms', 'savedByAdCutsMs'), ('sessions', 'sessions'),
                         ('episodes_finished', 'episodesFinished'), ('days_mask', 'daysMask'))
BACKUP_ROLLUP_KEYS = tuple(name for _, name in BACKUP_ROLLUP_FIELDS)
_BACKUP_PAGE = 1000


def backup_session(row: sqlite3.Row) -> dict:
    """A stored session as the configuration export writes it: the sync shape with the stored show key, empty fields left out."""
    out = stored_session(row)
    del out['adSecondsSaved']
    out['showKey'] = row['show_key']
    return {k: v for k, v in out.items() if v is not None}


def backup_rollup(row: sqlite3.Row) -> dict:
    """A rollup row as the configuration export writes it, in exact milliseconds."""
    out = {'showKey': row['show_key'], 'month': row['month'], **{name: row[column] for column, name in BACKUP_ROLLUP_FIELDS}}
    if row['import_id']:
        out['importId'] = row['import_id']
    if row['show_title']:
        out['showTitle'] = row['show_title']
    return out


class ListeningSessionMixin:
    """Primitives take the caller's connection so one request commits or rolls back as a whole."""

    @staticmethod
    def listening_known_session_ids(conn, ids, *, profile_id: int) -> set[str]:
        """The ids among `ids` that are stored or already rolled up."""
        known: set[str] = set()
        for chunk in _chunks(list(ids), 2 * CHUNK):
            marks = ', '.join('?' * len(chunk))
            for table in ('listening_sessions', 'listening_rolled_ids'):
                rows = conn.execute(
                    f"SELECT session_id FROM {table} WHERE profile_id = ? AND session_id IN ({marks})",  # noqa: S608
                    [profile_id, *chunk])
                known.update(r[0] for r in rows)
        return known

    @staticmethod
    def listening_stored_session_count(conn, ids: list[str], *, profile_id: int) -> int:
        """How many of the ids are stored sessions of the profile."""
        found = 0
        for chunk in _chunks(ids, 2 * CHUNK):
            found += conn.execute(
                "SELECT COUNT(*) FROM listening_sessions "  # noqa: S608
                f"WHERE profile_id = ? AND session_id IN ({', '.join('?' * len(chunk))})",
                [profile_id, *chunk]).fetchone()[0]
        return found

    def listening_remove_archive(self, profile_id: int, action: str) -> None:
        """Remove the profile's archive files after a committed change; a file left behind is logged, never raised."""
        if remove_archive(self.data_dir, profile_id):
            logger.warning('Session archive files of profile %s were left behind after %s', profile_id, action)

    @staticmethod
    def listening_export_sessions_page(conn, *, profile_id: int, after: tuple[int, str] | None, limit: int):
        """The next `limit` stored sessions in (started_at, session_id) order, past `after`."""
        if after is None:
            return conn.execute("SELECT * FROM listening_sessions WHERE profile_id = ? "
                                "ORDER BY started_at, session_id LIMIT ?", (profile_id, limit)).fetchall()
        return conn.execute("SELECT * FROM listening_sessions WHERE profile_id = ? AND (started_at, session_id) > (?, ?) "
                            "ORDER BY started_at, session_id LIMIT ?", (profile_id, *after, limit)).fetchall()

    @staticmethod
    def listening_session_show_titles(conn, *, profile_id: int) -> dict[str, str | None]:
        """Each show key of the profile's sessions with its newest non-empty title, read without the sessions."""
        rows = conn.execute(
            "SELECT s.show_key, (SELECT t.show_title FROM listening_sessions t WHERE t.profile_id = s.profile_id "
            "AND t.show_key = s.show_key AND t.show_title IS NOT NULL AND t.show_title != '' "
            "ORDER BY t.started_at DESC, t.session_id DESC LIMIT 1) AS title "
            "FROM (SELECT DISTINCT profile_id, show_key FROM listening_sessions WHERE profile_id = ?) s "
            "ORDER BY s.show_key", (profile_id,))
        return {r['show_key']: r['title'] for r in rows}

    @staticmethod
    def listening_export_rollups(conn, *, profile_id: int) -> list[sqlite3.Row]:
        return conn.execute("SELECT * FROM listening_rollups WHERE profile_id = ? ORDER BY month, show_key, import_id",
                            (profile_id,)).fetchall()

    def listening_backup_sessions(self, conn, *, profile_id: int) -> list[dict]:
        """Every stored session of the profile in the configuration export shape, oldest first."""
        out: list[dict] = []
        after = None
        while True:
            rows = self.listening_export_sessions_page(conn, profile_id=profile_id, after=after, limit=_BACKUP_PAGE)
            out.extend(backup_session(r) for r in rows)
            if len(rows) < _BACKUP_PAGE:
                return out
            after = (rows[-1]['started_at'], rows[-1]['session_id'])

    @staticmethod
    def listening_rollup_keys(conn, *, profile_id: int) -> set[tuple[str, str, str]]:
        """The (show key, month, import id) of every rollup row of the profile."""
        return {tuple(r) for r in conn.execute(
            "SELECT show_key, month, import_id FROM listening_rollups WHERE profile_id = ?", (profile_id,))}

    @staticmethod
    def listening_merge_rollups(conn, rows: list[dict], *, profile_id: int) -> int:
        """Fold exported rollup rows in by key, keeping the larger figure of each column so a repeat changes nothing."""
        columns = [column for column, _ in BACKUP_ROLLUP_FIELDS if column != 'days_mask']
        for r in rows:
            check_rollup_row(r['month'], r['daysMask'], {column: r[name] for column, name in BACKUP_ROLLUP_FIELDS})
        conn.executemany(
            "INSERT INTO listening_rollups (profile_id, show_key, month, import_id, show_title, "  # noqa: S608
            f"{', '.join(columns)}, days_mask) VALUES (?, ?, ?, ?, ?, {', '.join('?' * len(columns))}, ?) "
            "ON CONFLICT(profile_id, show_key, month, import_id) DO UPDATE SET "
            "show_title = COALESCE(show_title, excluded.show_title), days_mask = days_mask | excluded.days_mask, "
            + ', '.join(f'{c} = MAX({c}, excluded.{c})' for c in columns),
            [(profile_id, r['showKey'], r['month'], r.get('importId', ''), r.get('showTitle'),
              *(r[name] for column, name in BACKUP_ROLLUP_FIELDS if column != 'days_mask'), r['daysMask']) for r in rows])
        if rows:
            conn.execute("INSERT INTO listening_totals (profile_id, stats_version) VALUES (?, 1) "
                         "ON CONFLICT(profile_id) DO UPDATE SET stats_version = stats_version + 1", (profile_id,))
        return len(rows)

    @staticmethod
    def listening_close_counters(conn, *, profile_id: int) -> None:
        """Mark the profile as past its daily counters, as storing its first session does."""
        conn.execute("INSERT INTO listening_totals (profile_id, counters_closed, stats_version) VALUES (?, 1, 1) "
                     "ON CONFLICT(profile_id) DO UPDATE SET counters_closed = 1, stats_version = stats_version + 1",
                     (profile_id,))

    @staticmethod
    def listening_export_counters(conn, *, profile_id: int) -> list[sqlite3.Row]:
        """The daily counters summed over devices and days of each feed and month."""
        return conn.execute(
            "SELECT slug, substr(day, 1, 7) AS month, SUM(listened) AS listened, SUM(saved_by_speed) AS saved_by_speed, "
            "SUM(saved_by_trimming) AS saved_by_trimming, SUM(skipped) AS skipped, "
            "SUM(saved_by_ad_cuts) AS saved_by_ad_cuts FROM listening_statistics WHERE profile_id = ? "
            "GROUP BY slug, month ORDER BY month, slug", (profile_id,)).fetchall()

    @staticmethod
    def listening_session_count(conn, *, profile_id: int) -> int:
        row = conn.execute("SELECT session_rows FROM listening_totals WHERE profile_id = ?", (profile_id,)).fetchone()
        return row[0] if row else 0

    @staticmethod
    def listening_session_context(conn, refs: list[tuple[str, str]]) -> dict:
        """Map (slug, episodeId) to showKey, showTitle and episodeTitle; a feed or episode that is gone has no entry or a None title."""
        out: dict[tuple[str, str], dict] = {}
        refs = list(dict.fromkeys(refs))
        slugs = list(dict.fromkeys(slug for slug, _ in refs))
        shows: dict[str, dict] = {}
        for chunk in _chunks(slugs, 2 * CHUNK):
            rows = conn.execute(
                "SELECT slug, title, source_guid, source_url FROM podcasts "  # noqa: S608
                f"WHERE slug IN ({', '.join('?' * len(chunk))})", chunk)
            shows.update({r['slug']: dict(r) for r in rows})
        titles: dict[tuple[str, str], str | None] = {}
        for chunk in _chunks(refs):
            rows = conn.execute(
                "SELECT p.slug, e.episode_id, e.title FROM podcasts p JOIN episodes e ON e.podcast_id = p.id "  # noqa: S608
                f"WHERE (p.slug, e.episode_id) IN (VALUES {_pairs_sql(len(chunk))})",
                list(chain.from_iterable(chunk)))
            titles.update({(r['slug'], r['episode_id']): r['title'] for r in rows})
        for slug, episode_id in refs:
            podcast = shows.get(slug)
            if podcast is not None:
                out[(slug, episode_id)] = {'showKey': show_key(podcast), 'showTitle': podcast['title'],
                                           'episodeTitle': titles.get((slug, episode_id))}
        return out

    @staticmethod
    def listening_counters_closed(conn, *, profile_id: int) -> bool:
        """True once the profile has stored a session, after which daily counters are no longer used."""
        row = conn.execute("SELECT counters_closed FROM listening_totals WHERE profile_id = ?", (profile_id,)).fetchone()
        return bool(row and row[0])

    @staticmethod
    def listening_touch_statistics(conn, *, profile_id: int) -> None:
        """Bump the version that a cached statistics answer is keyed on."""
        conn.execute("INSERT INTO listening_totals (profile_id, stats_version) VALUES (?, 1) "
                     "ON CONFLICT(profile_id) DO UPDATE SET stats_version = stats_version + 1", (profile_id,))

    def listening_add_sessions(self, conn, sessions: list[dict], *, profile_id: int, device_id: str) -> int:
        """Store the sessions whose id is new, with their parts; sessions carry showKey, showTitle and episodeTitle."""
        known = self.listening_known_session_ids(conn, [s['sessionId'] for s in sessions], profile_id=profile_id)
        fresh = []
        for entry in sessions:
            if entry['sessionId'] not in known:
                known.add(entry['sessionId'])
                fresh.append(entry)
        if not fresh:
            return 0
        base = self._listening_next_seq(conn, len(fresh))
        session_rows, part_rows = [], []
        for number, entry in enumerate(fresh, 1):
            amounts = session_amounts(entry)
            session_rows.append((
                profile_id, entry['sessionId'], base + number, device_id, entry['slug'], entry['showKey'],
                entry['episodeId'], entry.get('showTitle'), entry.get('episodeTitle'), entry['mediaVersion'],
                entry['audio'], entry['startedAt'], entry['utcOffsetMinutes'], entry['wallSeconds'],
                entry['fromPositionSeconds'], entry['toPositionSeconds'], entry['originalFromPositionSeconds'],
                entry['originalToPositionSeconds'], entry['speed'], entry['trimSavedSeconds'],
                entry['skippedSeconds'], amounts['ad_seconds_saved'], entry['endReason']))
            for part in session_parts(entry):
                part_rows.append((profile_id, entry['sessionId'], part['part'], part['day'], part['hour'],
                                  entry['showKey'], entry['episodeId'], part['listened_ms'],
                                  part['saved_by_speed_ms'], part['saved_by_trimming_ms'], part['skipped_ms'],
                                  part['saved_by_ad_cuts_ms'], part['sessions'], part['episodes_finished']))
        conn.executemany(
            f"INSERT INTO listening_sessions ({', '.join(_SESSION_COLUMNS)}) "  # noqa: S608
            f"VALUES ({', '.join('?' * len(_SESSION_COLUMNS))})", session_rows)
        conn.executemany(
            f"INSERT INTO listening_session_parts ({', '.join(_PART_COLUMNS)}) "  # noqa: S608
            f"VALUES ({', '.join('?' * len(_PART_COLUMNS))})", part_rows)
        conn.execute("INSERT INTO listening_totals (profile_id, counters_closed, stats_version) VALUES (?, 1, 1) "
                     "ON CONFLICT(profile_id) DO UPDATE SET counters_closed = 1, stats_version = stats_version + 1",
                     (profile_id,))
        return len(fresh)

    def listening_sessions_page(self, conn, cursor: int, device_id: str, own_floor: int, limit: int,
                                *, profile_id: int) -> dict:
        """Sessions with seq past the cursor, leaving out this device's writes newer than own_floor."""
        top, since = self._listening_page_bounds(conn, 'listening_sessions', cursor, profile_id)
        rows = conn.execute(
            "SELECT * FROM listening_sessions WHERE profile_id = ? AND seq > ? AND NOT (device_id = ? AND seq > ?) "
            "ORDER BY seq LIMIT ?", (profile_id, since, device_id, own_floor, limit + 1)).fetchall()
        more = len(rows) > limit
        rows = rows[:limit]
        return {'cursor': rows[-1]['seq'] if more else top, 'sessions': [stored_session(r) for r in rows],
                'hasMore': more}

    @staticmethod
    def listening_oldest_sessions(conn, count: int, *, profile_id: int) -> list[sqlite3.Row]:
        """The count sessions with the earliest start, oldest first."""
        return conn.execute(
            "SELECT * FROM listening_sessions WHERE profile_id = ? ORDER BY started_at, session_id LIMIT ?",
            (profile_id, count)).fetchall()

    @staticmethod
    def listening_roll_up(conn, session_ids: list[str], *, profile_id: int) -> int:
        """Fold the sessions that are still stored into monthly rows, keep their ids and delete them; call inside a transaction."""
        present = []
        for chunk in _chunks(session_ids, 2 * CHUNK):
            rows = conn.execute(
                "SELECT session_id FROM listening_sessions "  # noqa: S608
                f"WHERE profile_id = ? AND session_id IN ({', '.join('?' * len(chunk))})", [profile_id, *chunk])
            present.extend(r[0] for r in rows)
        folded: dict[tuple[str, str], dict] = {}
        for chunk in _chunks(present, 2 * CHUNK):
            rows = conn.execute(
                "SELECT p.show_key, p.day, s.show_title, " + ', '.join(f'p.{c}' for c in _ROLLUP_COLUMNS) + " "  # noqa: S608
                "FROM listening_session_parts p JOIN listening_sessions s "
                "ON s.profile_id = p.profile_id AND s.session_id = p.session_id "
                f"WHERE p.profile_id = ? AND p.session_id IN ({', '.join('?' * len(chunk))}) "
                "ORDER BY s.started_at", [profile_id, *chunk])
            for r in rows:
                entry = folded.setdefault((r['show_key'], month_of(r['day'])),
                                          {'title': None, 'mask': 0, **{c: 0 for c in _ROLLUP_COLUMNS}})
                for c in _ROLLUP_COLUMNS:
                    entry[c] += r[c]
                entry['mask'] |= day_bit(r['day'])
                entry['title'] = r['show_title'] or entry['title']
        conn.executemany(
            "INSERT INTO listening_rollups (profile_id, show_key, month, import_id, show_title, "  # noqa: S608
            f"{', '.join(_ROLLUP_COLUMNS)}, days_mask) "
            f"VALUES (?, ?, ?, '', ?, {', '.join('?' * len(_ROLLUP_COLUMNS))}, ?) "
            "ON CONFLICT(profile_id, show_key, month, import_id) DO UPDATE SET "
            "show_title = COALESCE(excluded.show_title, show_title), days_mask = days_mask | excluded.days_mask, "
            + ', '.join(f'{c} = {c} + excluded.{c}' for c in _ROLLUP_COLUMNS),
            [(profile_id, key, month, e['title'], *(e[c] for c in _ROLLUP_COLUMNS), e['mask'])
             for (key, month), e in folded.items()])
        conn.executemany("INSERT OR IGNORE INTO listening_rolled_ids (profile_id, session_id) VALUES (?, ?)",
                         [(profile_id, sid) for sid in present])
        for chunk in _chunks(present, 2 * CHUNK):
            conn.execute(
                "DELETE FROM listening_sessions "  # noqa: S608
                f"WHERE profile_id = ? AND session_id IN ({', '.join('?' * len(chunk))})", [profile_id, *chunk])
        return len(present)
