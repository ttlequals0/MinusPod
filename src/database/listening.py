"""Listening progress and the Up next list that playback clients sync through the API."""
import json
import logging
import uuid
from itertools import chain

from listening_position import convert_progress, to_original
from listening_rollup import remove_show_from_archive
from utils.source_guid import show_key
from utils.time import parse_applied_cuts

logger = logging.getLogger('podcast.database')

SEQ_KEY = 'listening_seq'
SERVER_DEVICE = 'server'
MS_PER_DAY = 86_400_000
CHUNK = 400  # pairs per IN list, two variables each
# Every table of one profile's listening data; items and statistics go first so their totals triggers run.
LISTENING_TABLES = ('listening_items', 'listening_statistics', 'listening_session_parts', 'listening_sessions',
                    'listening_rollups', 'listening_rolled_ids', 'listening_wraps', 'listening_totals',
                    'listening_progress', 'listening_up_next', 'listening_up_next_state')

STAT_COLUMNS = (('listened', 'listened'), ('savedBySpeed', 'saved_by_speed'),
                ('savedByTrimming', 'saved_by_trimming'), ('skipped', 'skipped'),
                ('savedByAdCuts', 'saved_by_ad_cuts'))

_ENTRY_SQL = (
    "SELECT p.slug, lp.podcast_id, lp.episode_id, lp.position_seconds, lp.duration_seconds, lp.played, "
    "lp.processed_version, lp.changed_at, lp.device_id, lp.deleted, lp.seq, "
    "lp.original_position_seconds, lp.audio, lp.chapter_original_start, "
    "e.processed_version AS current_version, e.title, p.title AS podcast_title "
    "FROM listening_progress lp JOIN podcasts p ON p.id = lp.podcast_id "
    "LEFT JOIN episodes e ON e.podcast_id = lp.podcast_id AND e.episode_id = lp.episode_id ")


def _entry(row, titles: bool = False, originals: bool = False) -> dict:
    """A sync entry; originals=True adds the original-timeline fields as saved (for export)."""
    current = row['current_version']
    stored = row['processed_version']
    entry = {
        'slug': row['slug'],
        'episodeId': row['episode_id'],
        'positionSeconds': row['position_seconds'],
        'durationSeconds': row['duration_seconds'],
        'played': bool(row['played']),
        'processedVersion': stored,
        'currentProcessedVersion': current,
        'stale': stored is not None and current is not None and stored != current and not row['deleted'],
        'changedAt': row['changed_at'],
        'deviceId': row['device_id'],
        'deleted': bool(row['deleted']),
    }
    if titles:
        entry.update(title=row['title'], podcastTitle=row['podcast_title'])
    if originals:
        for key, column in (('originalPositionSeconds', 'original_position_seconds'), ('audio', 'audio'),
                            ('chapterOriginalStartSeconds', 'chapter_original_start')):
            if row[column] is not None:
                entry[key] = row[column]
    return entry


def _original_position(position: float, cuts_json: str) -> float | None:
    """The point on the original audio of a saved position, or None when the cut map cannot be read."""
    cuts = parse_applied_cuts(cuts_json)
    return None if cuts is None else to_original(position, cuts)


def _converted_entry(row, context) -> dict:
    """A sync entry with the position converted to the current cut, and converted, approximate, originalPositionSeconds."""
    entry = _entry(row, titles=True)
    if row['deleted']:
        return entry
    done = convert_progress(dict(row), row['current_version'], context)
    entry.update(positionSeconds=done['positionSeconds'], processedVersion=done['processedVersion'],
                 converted=done['converted'], approximate=done['approximate'])
    entry['stale'] = (entry['processedVersion'] is not None and entry['currentProcessedVersion'] is not None
                      and entry['processedVersion'] != entry['currentProcessedVersion'])
    if row['original_position_seconds'] is not None:
        entry['originalPositionSeconds'] = row['original_position_seconds']
    return entry


def _chunks(items: list, size: int = CHUNK):
    for start in range(0, len(items), size):
        yield items[start:start + size]


def _pairs_sql(count: int) -> str:
    return ', '.join(['(?, ?)'] * count)


def _newest_per_key(rows: list[dict], key_of, changed_at: str, device_id: str) -> dict:
    """One winner per key, the newest by (changed_at, device_id); the later row takes a tie."""
    best: dict = {}
    for row in rows:
        key = key_of(row)
        if key not in best or (row[changed_at], row[device_id]) >= (best[key][changed_at], best[key][device_id]):
            best[key] = row
    return best


def apply_up_next_edits(entries: list[tuple[int, str]], edits: list[dict]) -> list[tuple[int, str]]:
    """Apply edits in order; an edit naming an episode or anchor that is not in the list is skipped."""
    entries = list(entries)
    for edit in edits:
        action, episode = edit['action'], edit['episode']
        if action == 'clear':
            entries = []
            continue
        if action == 'remove':
            entries = [e for e in entries if e != episode]
            continue
        if action == 'move' and episode not in entries:
            continue
        rest = [e for e in entries if e != episode]
        if edit['place'] == 'next':
            at = 0
        elif edit['place'] == 'last':
            at = len(rest)
        elif edit['after'] in rest:
            at = rest.index(edit['after']) + 1
        else:
            continue
        rest.insert(at, episode)
        entries = rest
    return entries


class ListeningMixin:
    """Primitives take the caller's connection so one request commits or rolls back as a whole."""

    @staticmethod
    def listening_seq(conn) -> int:
        row = conn.execute("SELECT value FROM settings WHERE key = ?", (SEQ_KEY,)).fetchone()
        return int(row['value']) if row else 0

    @staticmethod
    def listening_library_state(conn, profile_id: int) -> tuple[str, int, int]:
        """(library id, progress purge horizon, items purge horizon) in one read; the id is created on first use."""
        row = conn.execute(
            "SELECT listening_library_id, listening_purged_seq, listening_items_purged_seq FROM profiles WHERE id = ?",
            (profile_id,)).fetchone()
        if row is None:
            raise ValueError(f'No profile {profile_id}')
        library_id = row['listening_library_id']
        if library_id is None:
            library_id = uuid.uuid4().hex
            conn.execute("UPDATE profiles SET listening_library_id = ? WHERE id = ?", (library_id, profile_id))
        return library_id, row['listening_purged_seq'], row['listening_items_purged_seq']

    @staticmethod
    def listening_library_id(conn, profile_id: int) -> str:
        """The id of this profile's listening library, created on first use."""
        return ListeningMixin.listening_library_state(conn, profile_id)[0]

    @staticmethod
    def listening_set_library_id(conn, library_id: str, *, profile_id: int) -> None:
        conn.execute("UPDATE profiles SET listening_library_id = ? WHERE id = ?", (library_id, profile_id))

    def _listening_next_seq(self, conn, count: int) -> int:
        """Reserve count sequence numbers and return the last one before them."""
        return self.add_setting_int(conn, SEQ_KEY, count) - count

    @staticmethod
    def listening_item_totals(conn, *, profile_id: int) -> tuple[int, int, int]:
        """Return (live items, bytes of their stored values, all rows including tombstones)."""
        row = conn.execute(
            "SELECT live_items, live_bytes, total_items FROM listening_totals WHERE profile_id = ?",
            (profile_id,)).fetchone()
        return (row[0], row[1], row[2]) if row else (0, 0, 0)

    @staticmethod
    def listening_statistics_count(conn, *, profile_id: int) -> int:
        row = conn.execute("SELECT stats_rows FROM listening_totals WHERE profile_id = ?", (profile_id,)).fetchone()
        return row[0] if row else 0

    @staticmethod
    def listening_stored_items(conn, keys: list[tuple[str, str]], values: bool = False, *, profile_id: int) -> dict[tuple[str, str], tuple]:
        """Map (kind, id) to (changed_at, device_id, value bytes or None for a tombstone, value text if asked)."""
        stored = {}
        for chunk in _chunks(keys):
            rows = conn.execute(
                f"SELECT kind, id, changed_at, device_id, length(CAST(value AS BLOB)){', value' if values else ''} "  # noqa: S608
                f"FROM listening_items WHERE profile_id = ? AND (kind, id) IN (VALUES {_pairs_sql(len(chunk))})",
                [profile_id, *chain.from_iterable(chunk)])
            stored.update({(r[0], r[1]): tuple(r[2:]) for r in rows})
        return stored

    def listening_plan_items(self, conn, rows: list[dict], *, profile_id: int) -> list[tuple[dict, tuple | None]]:
        """The (row, stored) pairs that a write of these rows would change; stored is None for a new key."""
        best = _newest_per_key(rows, lambda row: (row['kind'], row['id']), 'changedAt', 'deviceId')
        stored = self.listening_stored_items(conn, list(best), profile_id=profile_id)
        plan, ties = [], []
        for key, row in best.items():
            old = stored.get(key)
            if old is None or (row['changedAt'], row['deviceId']) > old[:2]:
                plan.append((row, old))
            elif (row['changedAt'], row['deviceId']) == old[:2]:
                ties.append((key, row, old))
        if ties:  # the same change again is not a write
            texts = self.listening_stored_items(conn, [key for key, _, _ in ties], values=True, profile_id=profile_id)
            plan += [(row, old) for key, row, old in ties if texts[key][3] != row['value']]
        return plan

    @staticmethod
    def listening_stored_statistics(conn, keys: list[tuple[str, str, str]], *, profile_id: int) -> set[tuple[str, str, str]]:
        """The (device_id, day, slug) keys among keys that have a stored row."""
        stored = set()
        for chunk in _chunks(keys, 250):
            rows = conn.execute(
                "SELECT device_id, day, slug FROM listening_statistics "  # noqa: S608
                f"WHERE profile_id = ? AND (device_id, day, slug) IN (VALUES {', '.join(['(?, ?, ?)'] * len(chunk))})",
                [profile_id, *chain.from_iterable(chunk)])
            stored.update((r[0], r[1], r[2]) for r in rows)
        return stored

    def listening_apply_statistics(self, conn, days: list[dict], *, profile_id: int) -> None:
        """Keep the larger of each stored and sent counter; a row that does not grow keeps its seq."""
        best: dict[tuple, dict] = {}
        for day in days:
            key = (day['deviceId'], day['day'], day['slug'])
            prior = best.get(key)
            best[key] = day if prior is None else {**day, **{n: max(prior[n], day[n]) for n, _ in STAT_COLUMNS}}
        if not best:
            return
        names = [column for _, column in STAT_COLUMNS]
        stored: dict[tuple[str, str, str], tuple[int, ...]] = {}
        for chunk in _chunks(list(best), 250):
            rows = conn.execute(
                f"SELECT device_id, day, slug, {', '.join(names)} FROM listening_statistics "  # noqa: S608
                f"WHERE profile_id = ? AND (device_id, day, slug) IN (VALUES {', '.join(['(?, ?, ?)'] * len(chunk))})",
                [profile_id, *chain.from_iterable(chunk)])
            stored.update({(r[0], r[1], r[2]): tuple(r[3:]) for r in rows})
        to_write = []
        for key, day in best.items():
            old = stored.get(key)
            incoming = tuple(day[n] for n, _ in STAT_COLUMNS)
            if old is None or any(new > cur for new, cur in zip(incoming, old, strict=True)):
                to_write.append((day, incoming))
        if not to_write:
            return
        self.listening_touch_statistics(conn, profile_id=profile_id)
        base = self._listening_next_seq(conn, len(to_write))
        changed = ' OR '.join(f'excluded.{c} > {c}' for c in names)
        conn.executemany(
            f"INSERT INTO listening_statistics (profile_id, device_id, day, slug, {', '.join(names)}, seq) "  # noqa: S608
            f"VALUES (?, ?, ?, ?, {', '.join('?' * len(names))}, ?) "
            "ON CONFLICT(profile_id, device_id, day, slug) DO UPDATE SET "
            + ', '.join(f'{c} = MAX({c}, excluded.{c})' for c in names)
            + f", seq = excluded.seq WHERE {changed}",
            [(profile_id, d['deviceId'], d['day'], d['slug'], *incoming, base + number)
             for number, (d, incoming) in enumerate(to_write, 1)])

    @staticmethod
    def _listening_page_bounds(conn, table: str, cursor: int, profile_id: int) -> tuple[int, int]:
        """Return the profile's top seq in the table and the cursor, or 0 when the cursor is past that top."""
        top = conn.execute(f"SELECT COALESCE(MAX(seq), 0) FROM {table} WHERE profile_id = ?",  # noqa: S608
                           (profile_id,)).fetchone()[0]
        return top, cursor if cursor <= top else 0

    def listening_statistics_page(self, conn, cursor: int, device_id: str, own_floor: int, limit: int,
                                  *, profile_id: int) -> dict:
        """Days with seq past the cursor, leaving out this device's writes newer than own_floor."""
        top, since = self._listening_page_bounds(conn, 'listening_statistics', cursor, profile_id)
        rows = conn.execute(
            "SELECT device_id, day, slug, listened, saved_by_speed, saved_by_trimming, skipped, saved_by_ad_cuts, seq "
            "FROM listening_statistics WHERE profile_id = ? AND seq > ? AND NOT (device_id = ? AND seq > ?) "
            "ORDER BY seq LIMIT ?",
            (profile_id, since, device_id, own_floor, limit + 1)).fetchall()
        more = len(rows) > limit
        rows = rows[:limit]
        days = [{'deviceId': r['device_id'], 'day': r['day'], 'slug': r['slug'],
                 **{name: r[column] for name, column in STAT_COLUMNS}} for r in rows]
        return {'cursor': rows[-1]['seq'] if more else top, 'days': days, 'hasMore': more}

    def listening_apply_items(self, conn, rows: list[dict], *, profile_id: int, planned: bool = False) -> None:
        """Store each item that is newest by (changed_at, device_id); value is JSON text, None is a tombstone."""
        to_write = rows if planned else [row for row, _ in self.listening_plan_items(conn, rows, profile_id=profile_id)]
        if not to_write:
            return
        base = self._listening_next_seq(conn, len(to_write))
        conn.executemany(
            "INSERT INTO listening_items (profile_id, kind, id, value, changed_at, device_id, seq) "
            "VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT(profile_id, kind, id) DO UPDATE SET value = excluded.value, changed_at = excluded.changed_at, "
            "device_id = excluded.device_id, seq = excluded.seq",
            [(profile_id, r['kind'], r['id'], r['value'], r['changedAt'], r['deviceId'], base + number)
             for number, r in enumerate(to_write, 1)])

    def listening_items_page(self, conn, cursor: int, device_id: str, own_floor: int, limit: int, max_bytes: int,
                             *, profile_id: int) -> dict:
        """Items with seq past the cursor, stopping at limit entries or max_bytes of encoded values."""
        top, since = self._listening_page_bounds(conn, 'listening_items', cursor, profile_id)
        found = conn.execute(
            "SELECT kind, id, value, length(CAST(value AS BLOB)) AS bytes, changed_at, device_id, seq "
            "FROM listening_items "
            "WHERE profile_id = ? AND seq > ? AND NOT (device_id = ? AND seq > ?) ORDER BY seq LIMIT ?",
            (profile_id, since, device_id, own_floor, limit + 1))
        items, last_seq, size, more = [], 0, 0, False
        try:
            for row in found:
                weight = row['bytes'] or 0
                if items and (len(items) >= limit or size + weight > max_bytes):
                    more = True
                    break
                items.append({'kind': row['kind'], 'id': row['id'],
                              'value': None if row['value'] is None else json.loads(row['value']),
                              'changedAt': row['changed_at'], 'deviceId': row['device_id']})
                size += weight
                last_seq = row['seq']
        finally:
            found.close()
        return {'cursor': last_seq if more else top, 'items': items, 'hasMore': more}

    @staticmethod
    def listening_up_next_state(conn, *, profile_id: int) -> dict:
        row = conn.execute("SELECT changed_at, device_id, seq FROM listening_up_next_state WHERE profile_id = ?",
                           (profile_id,)).fetchone()
        if row is None:
            return {'changedAt': 0, 'deviceId': '', 'seq': 0}
        return {'changedAt': row['changed_at'], 'deviceId': row['device_id'], 'seq': row['seq']}

    def _listening_set_up_next_state(self, conn, changed_at: int, device_id: str, *, profile_id: int) -> None:
        seq = self.add_setting_int(conn, SEQ_KEY)
        conn.execute(
            "INSERT INTO listening_up_next_state (profile_id, changed_at, device_id, seq) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(profile_id) DO UPDATE SET changed_at = excluded.changed_at, device_id = excluded.device_id, "
            "seq = excluded.seq", (profile_id, changed_at, device_id, seq))

    @staticmethod
    def listening_resolve_many(conn, pairs) -> dict[tuple[str, str], tuple[int, int | None]]:
        """Map (slug, episode_id) to (podcast_id, processed_version) for the pairs the server has."""
        found = {}
        for chunk in _chunks(list(dict.fromkeys(pairs))):
            rows = conn.execute(
                "SELECT p.slug, e.episode_id, p.id AS podcast_id, e.processed_version "  # noqa: S608
                "FROM podcasts p JOIN episodes e ON e.podcast_id = p.id "
                f"WHERE (p.slug, e.episode_id) IN (VALUES {_pairs_sql(len(chunk))})",
                list(chain.from_iterable(chunk))).fetchall()
            found.update({(r['slug'], r['episode_id']): (r['podcast_id'], r['processed_version']) for r in rows})
        return found

    @staticmethod
    def listening_known_slugs(conn, slugs) -> set[str]:
        """The slugs of these that name a feed."""
        slugs = list(slugs)
        known = set()
        for start in range(0, len(slugs), 2 * CHUNK):
            chunk = slugs[start:start + 2 * CHUNK]
            rows = conn.execute(
                f"SELECT slug FROM podcasts WHERE slug IN ({', '.join('?' * len(chunk))})", chunk)  # noqa: S608
            known.update(r['slug'] for r in rows)
        return known

    def listening_apply_many(self, conn, rows: list[dict], *, profile_id: int) -> int:
        """Store each change that is newest by (changed_at, device_id), in order; return how many were stored."""
        best = _newest_per_key(rows, lambda row: (row['podcast_id'], row['episode_id']), 'changed_at', 'device_id')
        rows = list(best.values())
        keys = list(best)
        stored = {}
        for chunk in _chunks(keys):
            found = conn.execute(
                "SELECT lp.podcast_id, lp.episode_id, lp.changed_at, lp.device_id, "  # noqa: S608
                "lp.position_seconds, lp.duration_seconds, lp.played, lp.processed_version, lp.deleted, "
                "lp.original_position_seconds, lp.audio, lp.chapter_original_start "
                f"FROM (VALUES {_pairs_sql(len(chunk))}) AS k JOIN listening_progress lp "
                "ON lp.podcast_id = k.column1 AND lp.episode_id = k.column2 AND lp.profile_id = ?",
                [*chain.from_iterable(chunk), profile_id])
            stored.update({
                (r['podcast_id'], r['episode_id']): (
                    (r['changed_at'], r['device_id']),
                    (r['position_seconds'], r['duration_seconds'], r['played'], r['processed_version'],
                     r['deleted'], r['original_position_seconds'], r['audio'], r['chapter_original_start']),
                ) for r in found})
        winners = []
        for row in rows:
            key = (row['podcast_id'], row['episode_id'])
            stamp = (row['changed_at'], row['device_id'])
            existing = stored.get(key)
            if existing is not None:
                old_stamp, old_state = existing
                if stamp < old_stamp:
                    continue
                if stamp == old_stamp and self._listening_row_state(row) == old_state:
                    continue
            winners.append(row)
        if not winners:
            return 0
        base = self._listening_next_seq(conn, len(winners))
        conn.executemany(
            "INSERT INTO listening_progress (profile_id, podcast_id, episode_id, position_seconds, duration_seconds, "
            "played, processed_version, changed_at, device_id, seq, deleted, original_position_seconds, audio, "
            "chapter_original_start) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(profile_id, podcast_id, episode_id) DO UPDATE SET position_seconds = excluded.position_seconds, "
            "duration_seconds = excluded.duration_seconds, played = excluded.played, "
            "processed_version = excluded.processed_version, changed_at = excluded.changed_at, "
            "device_id = excluded.device_id, seq = excluded.seq, deleted = excluded.deleted, "
            "original_position_seconds = excluded.original_position_seconds, audio = excluded.audio, "
            "chapter_original_start = excluded.chapter_original_start",
            [self._listening_row_values(row, base + number, profile_id) for number, row in enumerate(winners, 1)])
        return len(winners)

    @staticmethod
    def _listening_row_state(row: dict) -> tuple:
        if row['deleted']:
            return (0.0, None, 0, None, 1, None, None, None)
        original, chapter = row.get('original_position'), row.get('chapter_original_start')
        return (float(row['position']), None if row['duration'] is None else float(row['duration']),
                int(row['played']), row['processed_version'], 0,
                None if original is None else float(original), row.get('audio'),
                None if chapter is None else float(chapter))

    @classmethod
    def _listening_row_values(cls, row: dict, seq: int, profile_id: int) -> tuple:
        pos, dur, played, version, deleted, original, audio, chapter = cls._listening_row_state(row)
        return (profile_id, row['podcast_id'], row['episode_id'], pos, dur, played, version,
                row['changed_at'], row['device_id'], seq, deleted, original, audio, chapter)

    @staticmethod
    def listening_cut_context(conn, pairs: list[tuple[int, str]]) -> dict[tuple[int, str], tuple]:
        """Map (podcast_id, episode_id) to (applied_cuts_json, chapters_json) of the current cut."""
        found = {}
        for chunk in _chunks(list(dict.fromkeys(pairs))):
            rows = conn.execute(
                "SELECT e.podcast_id, e.episode_id, ed.applied_cuts_json, ed.chapters_json "  # noqa: S608
                "FROM episodes e JOIN episode_details ed ON ed.episode_id = e.id "
                f"WHERE (e.podcast_id, e.episode_id) IN (VALUES {_pairs_sql(len(chunk))})",
                list(chain.from_iterable(chunk))).fetchall()
            found.update({(r['podcast_id'], r['episode_id']): (r['applied_cuts_json'], r['chapters_json']) for r in rows})
        return found

    def listening_backfill_original_positions(self, conn, episode_ids: list[int]) -> None:
        """Store the original-audio position of progress rows on each episode's current cut before its cut map goes; never raises."""
        try:
            conn.create_function('minuspod_original_position', 2, _original_position)
            for chunk in _chunks(list(episode_ids)):
                conn.execute(
                    "UPDATE listening_progress SET original_position_seconds = "  # noqa: S608
                    "minuspod_original_position(listening_progress.position_seconds, src.applied_cuts_json) "
                    "FROM (SELECT e.podcast_id, e.episode_id, e.processed_version, ed.applied_cuts_json "
                    "FROM episodes e JOIN episode_details ed ON ed.episode_id = e.id "
                    f"WHERE e.id IN ({', '.join('?' * len(chunk))}) AND ed.applied_cuts_json IS NOT NULL "
                    "AND e.processed_version IS NOT NULL) src "
                    "WHERE listening_progress.podcast_id = src.podcast_id AND listening_progress.episode_id = src.episode_id "
                    "AND listening_progress.deleted = 0 AND listening_progress.original_position_seconds IS NULL "
                    "AND listening_progress.audio IS NULL AND listening_progress.processed_version = src.processed_version",
                    chunk)
        except Exception as exc:
            logger.warning("Could not store original positions before a cut map was discarded: %s", exc)

    def listening_version_changed(self, slug: str, episode_id: str, version: int, *, conn=None) -> None:
        """Give every profile's progress row that a new cut makes stale a new seq, so each device reads it converted; never raises."""
        try:
            if conn is not None:
                self._mark_progress_stale(conn, slug, episode_id, version)
            else:
                with self.transaction(immediate=True) as own:
                    self._mark_progress_stale(own, slug, episode_id, version)
        except Exception as exc:
            logger.warning("Could not mark listening progress for a new cut of %s/%s: %s", slug, episode_id, exc)

    def _mark_progress_stale(self, conn, slug: str, episode_id: str, version: int) -> None:
        rows = conn.execute(
            "SELECT lp.profile_id, lp.podcast_id FROM listening_progress lp "
            "JOIN podcasts p ON p.id = lp.podcast_id WHERE p.slug = ? AND lp.episode_id = ? AND lp.deleted = 0 "
            "AND (lp.processed_version IS NOT ? OR lp.audio IS NOT NULL)", (slug, episode_id, version)).fetchall()
        if not rows:
            return
        base = self._listening_next_seq(conn, len(rows))
        conn.executemany(
            "UPDATE listening_progress SET seq = ? WHERE profile_id = ? AND podcast_id = ? AND episode_id = ?",
            [(base + n, r['profile_id'], r['podcast_id'], episode_id) for n, r in enumerate(rows, 1)])

    def listening_replace_up_next(self, conn, entries: list[tuple[int, str]], *, device_id: str,
                                  changed_at: int, profile_id: int) -> bool:
        """Replace the whole list when this change is newest; entries are (podcast_id, episode_id)."""
        state = self.listening_up_next_state(conn, profile_id=profile_id)
        stamp = (changed_at, device_id)
        old_stamp = (state['changedAt'], state['deviceId'])
        if stamp < old_stamp:
            return False
        if state['seq'] > 0 and stamp == old_stamp:
            current = [(r['podcast_id'], r['episode_id']) for r in conn.execute(
                "SELECT podcast_id, episode_id FROM listening_up_next WHERE profile_id = ? ORDER BY position",
                (profile_id,))]
            if current == entries:
                return False
        conn.execute("DELETE FROM listening_up_next WHERE profile_id = ?", (profile_id,))
        conn.executemany(
            "INSERT INTO listening_up_next (profile_id, position, podcast_id, episode_id) VALUES (?, ?, ?, ?)",
            [(profile_id, position, podcast_id, episode_id) for position, (podcast_id, episode_id) in enumerate(entries)])
        self._listening_set_up_next_state(conn, changed_at, device_id, profile_id=profile_id)
        return True

    def listening_edit_up_next(self, conn, edits: list[dict], *, device_id: str, profile_id: int,
                               max_entries: int) -> bool:
        """Apply resolved edits, oldest first, to the stored list; an edit is a delta, so it never loses to the state's time."""
        if not edits:
            return False
        current = [(r['podcast_id'], r['episode_id']) for r in conn.execute(
            "SELECT podcast_id, episode_id FROM listening_up_next WHERE profile_id = ? ORDER BY position",
            (profile_id,))]
        entries = apply_up_next_edits(current, edits)
        if entries == current:
            return False
        if len(entries) > max_entries and len(entries) > len(current):
            raise OverflowError('Up Next list is full')
        conn.execute("DELETE FROM listening_up_next WHERE profile_id = ?", (profile_id,))
        conn.executemany(
            "INSERT INTO listening_up_next (profile_id, position, podcast_id, episode_id) VALUES (?, ?, ?, ?)",
            [(profile_id, position, podcast_id, episode_id) for position, (podcast_id, episode_id) in enumerate(entries)])
        state = self.listening_up_next_state(conn, profile_id=profile_id)
        newest = max(edit['changedAt'] for edit in edits)
        # An older edit keeps the state's stamp, so a full replace older than the list still loses.
        stamp = (newest, device_id) if (newest, device_id) > (state['changedAt'], state['deviceId']) else (
            state['changedAt'], state['deviceId'])
        self._listening_set_up_next_state(conn, *stamp, profile_id=profile_id)
        return True

    @staticmethod
    def listening_changes(conn, since: int, device_id: str, own_floor: int, limit: int,
                          *, profile_id: int) -> tuple[list[dict], int | None, bool]:
        """Return (entries, last seq, more due) for seq > since, leaving out this device's writes newer than own_floor."""
        rows = conn.execute(
            _ENTRY_SQL + "WHERE lp.profile_id = ? AND lp.seq > ? AND NOT (lp.device_id = ? AND lp.seq > ?) "
            "ORDER BY lp.seq LIMIT ?",
            (profile_id, since, device_id, own_floor, limit + 1)).fetchall()
        more = len(rows) > limit
        rows = rows[:limit]
        contexts = ListeningMixin.listening_cut_context(conn, [
            (r['podcast_id'], r['episode_id']) for r in rows if not r['deleted']])
        return ([_converted_entry(row, contexts.get((row['podcast_id'], row['episode_id']))) for row in rows],
                rows[-1]['seq'] if rows else None, more)

    @staticmethod
    def listening_up_next_items(conn, *, profile_id: int) -> list[dict]:
        rows = conn.execute(
            "SELECT p.slug, u.episode_id, e.title, p.title AS podcast_title FROM listening_up_next u "
            "JOIN podcasts p ON p.id = u.podcast_id "
            "LEFT JOIN episodes e ON e.podcast_id = u.podcast_id AND e.episode_id = u.episode_id "
            "WHERE u.profile_id = ? ORDER BY u.position", (profile_id,)).fetchall()
        return [{'slug': r['slug'], 'episodeId': r['episode_id'], 'title': r['title'],
                 'podcastTitle': r['podcast_title']} for r in rows]

    def get_listening_progress(self, slug: str, episode_id: str, *, profile_id: int) -> dict | None:
        row = self.get_connection().execute(
            _ENTRY_SQL + "WHERE lp.profile_id = ? AND p.slug = ? AND lp.episode_id = ? AND lp.deleted = 0 "
            "AND e.episode_id IS NOT NULL",
            (profile_id, slug, episode_id)).fetchone()
        return _entry(row) if row else None

    def get_listening_up_next(self, *, profile_id: int) -> dict:
        conn = self.get_connection()
        return {'changedAt': self.listening_up_next_state(conn, profile_id=profile_id)['changedAt'],
                'items': self.listening_up_next_items(conn, profile_id=profile_id)}

    def listening_clear(self, now_ms: int, slug: str | None = None, *, profile_id: int) -> int:
        """Tombstone stored progress and remove the listening data of the profile or, with a slug, of one feed; return entries cleared."""
        archive_key = None
        with self.transaction(immediate=True) as conn:
            live = conn.execute(
                "SELECT podcast_id, episode_id, changed_at FROM listening_progress WHERE profile_id = ? AND deleted = 0 "
                "AND (? IS NULL OR podcast_id = (SELECT id FROM podcasts WHERE slug = ?))",
                (profile_id, slug, slug)).fetchall()
            # One ms past the stored change, so the server's clear always wins the newest-wins rule.
            self.listening_apply_many(conn, [
                {'podcast_id': r['podcast_id'], 'episode_id': r['episode_id'], 'device_id': SERVER_DEVICE,
                 'changed_at': max(now_ms, r['changed_at'] + 1), 'deleted': True} for r in live],
                profile_id=profile_id)
            if slug is None:
                if conn.execute("SELECT 1 FROM listening_up_next WHERE profile_id = ? LIMIT 1",
                                (profile_id,)).fetchone():
                    at = max(now_ms, self.listening_up_next_state(conn, profile_id=profile_id)['changedAt'] + 1)
                    self.listening_replace_up_next(conn, [], device_id=SERVER_DEVICE, changed_at=at,
                                                   profile_id=profile_id)
                # clients that still hold this data learn of it from the new library id
                conn.execute("DELETE FROM listening_statistics WHERE profile_id = ?", (profile_id,))
                conn.execute("DELETE FROM listening_items WHERE profile_id = ?", (profile_id,))
                for table in ('listening_session_parts', 'listening_sessions', 'listening_rollups',
                              'listening_rolled_ids', 'listening_wraps'):
                    conn.execute(f"DELETE FROM {table} WHERE profile_id = ?", (profile_id,))  # noqa: S608
                # Counters count again until the profile sends a session.
                conn.execute("INSERT INTO listening_totals (profile_id, stats_version) VALUES (?, 1) "
                             "ON CONFLICT(profile_id) DO UPDATE SET counters_closed = 0, stats_version = stats_version + 1",
                             (profile_id,))
                self.listening_set_library_id(conn, uuid.uuid4().hex, profile_id=profile_id)
            else:
                archive_key = self._listening_clear_show(conn, slug, profile_id)
        if slug is None:
            self.listening_remove_archive(profile_id, 'a clear')
        else:
            try:
                remove_show_from_archive(self.data_dir, profile_id, archive_key)
            except Exception:
                logger.warning('Could not remove a feed from the session archive files of profile %s', profile_id,
                               exc_info=True)
        return len(live)

    def _listening_clear_show(self, conn, slug: str, profile_id: int) -> str:
        """Remove one feed's sessions, parts and rollup rows; their ids are kept so a device upload stays ignored."""
        podcast = conn.execute("SELECT source_guid, source_url FROM podcasts WHERE slug = ?", (slug,)).fetchone()
        key = (show_key(dict(podcast)) if podcast else None) or slug
        mine = "profile_id = ? AND (show_key = ? OR slug = ?)"
        args = (profile_id, key, slug)
        conn.execute(
            "INSERT OR IGNORE INTO listening_rolled_ids (profile_id, session_id) "  # noqa: S608
            f"SELECT profile_id, session_id FROM listening_sessions WHERE {mine}", args)
        conn.execute(
            "DELETE FROM listening_session_parts WHERE profile_id = ? AND session_id IN "  # noqa: S608
            f"(SELECT session_id FROM listening_sessions WHERE {mine})", (profile_id, *args))
        conn.execute(f"DELETE FROM listening_sessions WHERE {mine}", args)  # noqa: S608
        conn.execute("DELETE FROM listening_rollups WHERE profile_id = ? AND show_key = ?", (profile_id, key))
        conn.execute("INSERT INTO listening_totals (profile_id, stats_version) VALUES (?, 1) "
                     "ON CONFLICT(profile_id) DO UPDATE SET stats_version = stats_version + 1", (profile_id,))
        return key

    @staticmethod
    def listening_purge_horizons(conn, *, profile_id: int) -> tuple[int, int]:
        """Highest purged marker seq of (progress, items); a cursor below its table's horizon cannot be served completely."""
        row = conn.execute("SELECT listening_purged_seq, listening_items_purged_seq FROM profiles WHERE id = ?",
                           (profile_id,)).fetchone()
        return (row[0], row[1]) if row else (0, 0)

    def listening_purge_markers(self, now_ms: int, retention_days: int) -> int:
        """Remove progress and item deletion markers older than the retention period and record each profile's horizon."""
        cutoff = now_ms - retention_days * MS_PER_DAY
        removed = 0
        with self.transaction(immediate=True) as conn:
            for table, marker, horizon in (('listening_progress', 'deleted = 1', 'listening_purged_seq'),
                                           ('listening_items', 'value IS NULL', 'listening_items_purged_seq')):
                for profile_id, top, count in conn.execute(
                        f"SELECT profile_id, MAX(seq), COUNT(*) FROM {table} "  # noqa: S608
                        f"WHERE {marker} AND changed_at < ? GROUP BY profile_id", (cutoff,)).fetchall():
                    conn.execute(f"UPDATE profiles SET {horizon} = MAX({horizon}, ?) WHERE id = ?",  # noqa: S608
                                 (top, profile_id))
                    removed += count
                conn.execute(f"DELETE FROM {table} WHERE {marker} AND changed_at < ?", (cutoff,))  # noqa: S608
        return removed

    def listening_forget_podcast(self, conn, slug: str, now_ms: int) -> None:
        """Drop a deleted feed's progress and Up next entries for every profile; a changed list moves its seq."""
        # No tombstones on purpose: the episodes are gone, and a device that pushes them is told unknown feed.
        conn.execute("DELETE FROM listening_progress WHERE podcast_id = (SELECT id FROM podcasts WHERE slug = ?)",
                     (slug,))
        touched = [r[0] for r in conn.execute(
            "SELECT DISTINCT profile_id FROM listening_up_next WHERE podcast_id = (SELECT id FROM podcasts WHERE slug = ?)",
            (slug,))]
        conn.execute("DELETE FROM listening_up_next WHERE podcast_id = (SELECT id FROM podcasts WHERE slug = ?)", (slug,))
        for profile_id in touched:
            at = max(now_ms, self.listening_up_next_state(conn, profile_id=profile_id)['changedAt'] + 1)
            self._listening_set_up_next_state(conn, at, SERVER_DEVICE, profile_id=profile_id)

    def listening_export(self, items: bool = True, statistics: bool = True,
                         *, profile_id: int, conn=None, base: dict | None = None) -> dict:
        """Everything stored for export; items and statistics can be left out without reading them."""
        conn = conn or self.get_connection()
        if base is not None:
            out = dict(base)
        else:
            library = conn.execute("SELECT listening_library_id FROM profiles WHERE id = ?", (profile_id,)).fetchone()
            rows = conn.execute(_ENTRY_SQL + "WHERE lp.profile_id = ? AND lp.deleted = 0 ORDER BY lp.seq",
                                (profile_id,)).fetchall()
            state = self.listening_up_next_state(conn, profile_id=profile_id)
            out = {
                'progress': [{k: v for k, v in _entry(r, originals=True).items() if k not in ('currentProcessedVersion', 'stale', 'deleted')}
                             for r in rows],
            }
            if state['seq'] > 0:
                out['upNext'] = {
                    'changedAt': state['changedAt'], 'deviceId': state['deviceId'],
                    'items': [{'slug': i['slug'], 'episodeId': i['episodeId']}
                              for i in self.listening_up_next_items(conn, profile_id=profile_id)],
                }
            if library and library['listening_library_id']:
                out['libraryId'] = library['listening_library_id']
        if statistics:
            out['statistics'] = [
                {'deviceId': r['device_id'], 'day': r['day'], 'slug': r['slug'],
                 **{name: r[column] for name, column in STAT_COLUMNS}}
                for r in conn.execute(
                    "SELECT device_id, day, slug, listened, saved_by_speed, saved_by_trimming, skipped, "
                    "saved_by_ad_cuts FROM listening_statistics WHERE profile_id = ? ORDER BY seq", (profile_id,))]
        if items:
            out['items'] = [
                {'kind': r['kind'], 'id': r['id'], 'value': None if r['value'] is None else json.loads(r['value']),
                 'changedAt': r['changed_at'], 'deviceId': r['device_id']}
                for r in conn.execute(
                    "SELECT kind, id, value, changed_at, device_id FROM listening_items WHERE profile_id = ? ORDER BY seq",
                    (profile_id,))]
        return out
