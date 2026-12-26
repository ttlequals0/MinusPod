"""Listening progress and the Up next list that playback clients sync through the API."""
from itertools import chain

SEQ_KEY = 'listening_seq'
SERVER_DEVICE = 'server'
CHUNK = 400  # pairs per IN list, two variables each

_ENTRY_SQL = (
    "SELECT p.slug, lp.episode_id, lp.position_seconds, lp.duration_seconds, lp.played, "
    "lp.processed_version, lp.changed_at, lp.device_id, lp.deleted, lp.seq, "
    "e.processed_version AS current_version "
    "FROM listening_progress lp JOIN podcasts p ON p.id = lp.podcast_id "
    "LEFT JOIN episodes e ON e.podcast_id = lp.podcast_id AND e.episode_id = lp.episode_id ")


def _entry(row) -> dict:
    current = row['current_version']
    stored = row['processed_version']
    return {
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


def _chunks(items: list):
    for start in range(0, len(items), CHUNK):
        yield items[start:start + CHUNK]


def _pairs_sql(count: int) -> str:
    return ', '.join(['(?, ?)'] * count)


class ListeningMixin:
    """Primitives take the caller's connection so one request commits or rolls back as a whole."""

    @staticmethod
    def listening_seq(conn) -> int:
        row = conn.execute("SELECT value FROM settings WHERE key = ?", (SEQ_KEY,)).fetchone()
        return int(row['value']) if row else 0

    @staticmethod
    def listening_up_next_state(conn) -> dict:
        row = conn.execute("SELECT changed_at, device_id, seq FROM listening_up_next_state WHERE id = 1").fetchone()
        if row is None:
            return {'changedAt': 0, 'deviceId': '', 'seq': 0}
        return {'changedAt': row['changed_at'], 'deviceId': row['device_id'], 'seq': row['seq']}

    def _listening_set_up_next_state(self, conn, changed_at: int, device_id: str) -> None:
        seq = self.add_setting_int(conn, SEQ_KEY)
        conn.execute(
            "INSERT INTO listening_up_next_state (id, changed_at, device_id, seq) VALUES (1, ?, ?, ?) "
            "ON CONFLICT(id) DO UPDATE SET changed_at = excluded.changed_at, device_id = excluded.device_id, "
            "seq = excluded.seq", (changed_at, device_id, seq))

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

    def listening_apply_many(self, conn, rows: list[dict]) -> int:
        """Store each change that is newest by (changed_at, device_id), in order; return how many were stored."""
        best: dict[tuple, dict] = {}
        for row in rows:  # one winner per episode; the later row takes a tie
            key = (row['podcast_id'], row['episode_id'])
            if key not in best or (row['changed_at'], row['device_id']) >= (best[key]['changed_at'], best[key]['device_id']):
                best[key] = row
        rows = list(best.values())
        keys = list(best)
        newest = {}
        for chunk in _chunks(keys):
            found = conn.execute(
                "SELECT lp.podcast_id, lp.episode_id, lp.changed_at, lp.device_id "  # noqa: S608
                f"FROM (VALUES {_pairs_sql(len(chunk))}) AS k JOIN listening_progress lp "
                "ON lp.podcast_id = k.column1 AND lp.episode_id = k.column2",
                list(chain.from_iterable(chunk)))
            newest.update({(r['podcast_id'], r['episode_id']): (r['changed_at'], r['device_id']) for r in found})
        winners = []
        for row in rows:
            key, stamp = (row['podcast_id'], row['episode_id']), (row['changed_at'], row['device_id'])
            if key in newest and stamp < newest[key]:
                continue
            newest[key] = stamp
            winners.append(row)
        if not winners:
            return 0
        base = self.add_setting_int(conn, SEQ_KEY, len(winners)) - len(winners)
        conn.executemany(
            "INSERT INTO listening_progress (podcast_id, episode_id, position_seconds, duration_seconds, "
            "played, processed_version, changed_at, device_id, seq, deleted) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(podcast_id, episode_id) DO UPDATE SET position_seconds = excluded.position_seconds, "
            "duration_seconds = excluded.duration_seconds, played = excluded.played, "
            "processed_version = excluded.processed_version, changed_at = excluded.changed_at, "
            "device_id = excluded.device_id, seq = excluded.seq, deleted = excluded.deleted",
            [self._listening_row_values(row, base + number) for number, row in enumerate(winners, 1)])
        return len(winners)

    @staticmethod
    def _listening_row_values(row: dict, seq: int) -> tuple:
        if row['deleted']:
            state = (0.0, None, 0, None)
        else:
            state = (row['position'], row['duration'], int(row['played']), row['processed_version'])
        return (row['podcast_id'], row['episode_id'], *state, row['changed_at'], row['device_id'], seq,
                int(row['deleted']))

    def listening_replace_up_next(self, conn, entries: list[tuple[int, str]], *, device_id: str,
                                  changed_at: int) -> bool:
        """Replace the whole list when this change is newest; entries are (podcast_id, episode_id)."""
        state = self.listening_up_next_state(conn)
        if (changed_at, device_id) < (state['changedAt'], state['deviceId']):
            return False
        conn.execute("DELETE FROM listening_up_next")
        conn.executemany(
            "INSERT INTO listening_up_next (position, podcast_id, episode_id) VALUES (?, ?, ?)",
            [(position, podcast_id, episode_id) for position, (podcast_id, episode_id) in enumerate(entries)])
        self._listening_set_up_next_state(conn, changed_at, device_id)
        return True

    @staticmethod
    def listening_changes(conn, since: int, device_id: str, own_floor: int, limit: int) -> tuple[list[dict], int | None, bool]:
        """Return (entries, last seq, more due) for seq > since, leaving out this device's writes newer than own_floor."""
        rows = conn.execute(
            _ENTRY_SQL + "WHERE lp.seq > ? AND NOT (lp.device_id = ? AND lp.seq > ?) ORDER BY lp.seq LIMIT ?",
            (since, device_id, own_floor, limit + 1)).fetchall()
        more = len(rows) > limit
        rows = rows[:limit]
        return [_entry(row) for row in rows], rows[-1]['seq'] if rows else None, more

    @staticmethod
    def listening_up_next_items(conn) -> list[dict]:
        rows = conn.execute(
            "SELECT p.slug, u.episode_id, e.title, p.title AS podcast_title FROM listening_up_next u "
            "JOIN podcasts p ON p.id = u.podcast_id "
            "LEFT JOIN episodes e ON e.podcast_id = u.podcast_id AND e.episode_id = u.episode_id "
            "ORDER BY u.position").fetchall()
        return [{'slug': r['slug'], 'episodeId': r['episode_id'], 'title': r['title'],
                 'podcastTitle': r['podcast_title']} for r in rows]

    def get_listening_progress(self, slug: str, episode_id: str) -> dict | None:
        row = self.get_connection().execute(
            _ENTRY_SQL + "WHERE p.slug = ? AND lp.episode_id = ? AND lp.deleted = 0",
            (slug, episode_id)).fetchone()
        return _entry(row) if row else None

    def get_listening_up_next(self) -> dict:
        conn = self.get_connection()
        return {'changedAt': self.listening_up_next_state(conn)['changedAt'],
                'items': self.listening_up_next_items(conn)}

    def listening_clear(self, now_ms: int, slug: str | None = None) -> int:
        """Tombstone stored progress (and empty Up next when no slug is given); return entries cleared."""
        with self.transaction(immediate=True) as conn:
            live = conn.execute(
                "SELECT podcast_id, episode_id, changed_at FROM listening_progress WHERE deleted = 0 "
                "AND (? IS NULL OR podcast_id = (SELECT id FROM podcasts WHERE slug = ?))", (slug, slug)).fetchall()
            # One ms past the stored change, so the server's clear always wins the newest-wins rule.
            self.listening_apply_many(conn, [
                {'podcast_id': r['podcast_id'], 'episode_id': r['episode_id'], 'device_id': SERVER_DEVICE,
                 'changed_at': max(now_ms, r['changed_at'] + 1), 'deleted': True} for r in live])
            if slug is None and conn.execute("SELECT 1 FROM listening_up_next LIMIT 1").fetchone():
                at = max(now_ms, self.listening_up_next_state(conn)['changedAt'] + 1)
                self.listening_replace_up_next(conn, [], device_id=SERVER_DEVICE, changed_at=at)
        return len(live)

    def listening_forget_podcast(self, conn, slug: str, now_ms: int) -> None:
        """Drop a deleted feed's progress and Up next entries; the list's seq moves when it changed."""
        # No tombstones on purpose: the episodes are gone, and a device that pushes them is told unknown feed.
        conn.execute("DELETE FROM listening_progress WHERE podcast_id = (SELECT id FROM podcasts WHERE slug = ?)",
                     (slug,))
        removed = conn.execute("DELETE FROM listening_up_next WHERE podcast_id = (SELECT id FROM podcasts WHERE slug = ?)",
                               (slug,)).rowcount
        if removed > 0:
            self._listening_set_up_next_state(conn, now_ms, SERVER_DEVICE)

    def listening_export(self) -> dict:
        conn = self.get_connection()
        rows = conn.execute(_ENTRY_SQL + "WHERE lp.deleted = 0 ORDER BY lp.seq").fetchall()
        state = self.listening_up_next_state(conn)
        return {
            'progress': [{k: v for k, v in _entry(r).items() if k not in ('currentProcessedVersion', 'stale', 'deleted')}
                         for r in rows],
            'upNext': {'changedAt': state['changedAt'], 'deviceId': state['deviceId'],
                       'items': [{'slug': i['slug'], 'episodeId': i['episodeId']}
                                 for i in self.listening_up_next_items(conn)]},
        }
