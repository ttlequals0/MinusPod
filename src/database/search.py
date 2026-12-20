"""Full-text search mixin for MinusPod database."""
import html
import fcntl
import logging
import os
import re
import sqlite3
import threading
import time
from contextlib import contextmanager

from utils.text import escape_like

logger = logging.getLogger(__name__)

FULL_REBUILD_SETTING = 'search_index_last_full_rebuild'

# The corpus is already built in the shadow table when the final swap runs, so
# a swap that loses the write lock retries a few times rather than discarding
# the whole rebuild. The busy_timeout waits within each attempt.
_SWAP_LOCK_RETRIES = 3
_SWAP_LOCK_BACKOFF_SECONDS = 2.0
_REBUILD_LOCK_RETRIES = 3
_REBUILD_LOCK_BACKOFF_SECONDS = 1.0

_TAG_RE = re.compile(r'<[^>]+>')
_WS_RE = re.compile(r'\s+')


def strip_html(text):
    """Plain text for indexing: tags out, entities decoded, whitespace collapsed."""
    if not text:
        return ''
    end = text.rfind('>') + 1  # the tail after the last '>' cannot hold a tag
    return _WS_RE.sub(' ', html.unescape(_TAG_RE.sub(' ', text[:end]) + text[end:])).strip()


_PODCAST_SQL = "SELECT slug, title, description FROM podcasts"
_EPISODE_SQL = """SELECT e.episode_id, e.title, e.description, p.slug, ed.transcript_text
    FROM episodes e JOIN podcasts p ON e.podcast_id = p.id
    LEFT JOIN episode_details ed ON e.id = ed.episode_id"""
_PATTERN_SQL = """SELECT ap.id, ap.text_template, ks.name AS sponsor, ap.scope
    FROM ad_patterns ap LEFT JOIN known_sponsors ks ON ap.sponsor_id = ks.id
    WHERE ap.is_active = 1"""
_SPONSOR_SQL = "SELECT id, name, aliases FROM known_sponsors WHERE is_active = 1"


def _podcast_row(r):
    return ('podcast', r['slug'], r['slug'], r['title'], strip_html(r['description']), '')


def _episode_row(r):
    return ('episode', r['episode_id'], r['slug'], r['title'],
            (r['transcript_text'] or '')[:100000], strip_html(r['description']))


def _pattern_row(r):
    return ('pattern', str(r['id']), r['scope'] or 'global',
            r['sponsor'] or 'Unknown', r['text_template'] or '', '')


def _sponsor_row(r):
    return ('sponsor', str(r['id']), 'global', r['name'], r['aliases'] or '', '')


# Grouped-search snippet delimiters: literal "<mark>" in indexed text must not read as a highlight.
_HL_OPEN = '\x02'
_HL_CLOSE = '\x03'

# All groups search_grouped can compute; also the valid values for the /search groups= param.
SEARCH_GROUP_NAMES = ('shows', 'episodes', 'transcripts', 'patterns', 'sponsors')
SEARCH_INDEX_CONTENT_TYPES = ('podcast', 'episode', 'pattern', 'sponsor')

# Episodes per indexing statement: two bound params each, plus one MATCH term each.
_INDEX_CHUNK = 500

# Rows per write transaction during a rebuild; bounds the lock hold when
# bodies run to 100k characters.
_REBUILD_TX_ROWS = 50

# Pause after each rebuild write so a waiting writer wins the next BEGIN IMMEDIATE.
_REBUILD_YIELD_SECONDS = 0.02

# One definition for the migration and the rebuild's shadow table.
SEARCH_INDEX_DDL = """CREATE VIRTUAL TABLE IF NOT EXISTS {name} USING fts5(
    content_type,
    content_id,
    podcast_slug,
    title,
    body,
    metadata,
    tokenize='porter unicode61'
)"""
_SHADOW_PREFIX = 'search_index_new'
_SHADOW_NAME_RE = re.compile(r'^search_index_new_[0-9]+_[0-9]+$')
# The old index is renamed aside rather than dropped in the swap transaction
# (an FTS5 DROP walks and deletes the whole corpus); it is purged afterwards.
_RETIRED_PREFIX = 'search_index_retired'
_RETIRED_NAME_RE = re.compile(r'^search_index_retired_[0-9]+_[0-9]+$')
_PURGE_CHUNK_ROWS = _REBUILD_TX_ROWS


@contextmanager
def _search_rebuild_lock(db_path):
    fd = os.open(f'{db_path}.search-rebuild.lock', os.O_CREAT | os.O_RDWR, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError('Search index rebuild already in progress') from exc
        yield
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)

SEARCH_CHANGE_JOURNAL_DDL = """CREATE TABLE IF NOT EXISTS search_index_changes (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    content_type TEXT NOT NULL,
    content_id TEXT NOT NULL,
    podcast_slug TEXT NOT NULL DEFAULT '',
    changed_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
)"""

SEARCH_CHANGE_TRIGGERS_SQL = """
CREATE TRIGGER IF NOT EXISTS search_change_podcasts_insert AFTER INSERT ON podcasts BEGIN
  INSERT INTO search_index_changes(content_type, content_id, podcast_slug) VALUES ('podcast', NEW.slug, NEW.slug);
END;
CREATE TRIGGER IF NOT EXISTS search_change_podcasts_delete BEFORE DELETE ON podcasts BEGIN
  INSERT INTO search_index_changes(content_type, content_id, podcast_slug) VALUES ('podcast', OLD.slug, OLD.slug);
  INSERT INTO search_index_changes(content_type, content_id, podcast_slug)
    SELECT 'episode', episode_id, OLD.slug FROM episodes WHERE podcast_id = OLD.id;
END;
CREATE TRIGGER IF NOT EXISTS search_change_podcasts_update AFTER UPDATE ON podcasts
WHEN OLD.slug IS NOT NEW.slug OR OLD.title IS NOT NEW.title OR OLD.description IS NOT NEW.description BEGIN
  INSERT INTO search_index_changes(content_type, content_id, podcast_slug) VALUES ('podcast', OLD.slug, OLD.slug);
  INSERT INTO search_index_changes(content_type, content_id, podcast_slug) VALUES ('podcast', NEW.slug, NEW.slug);
  INSERT INTO search_index_changes(content_type, content_id, podcast_slug)
    SELECT 'episode', episode_id, OLD.slug FROM episodes
    WHERE podcast_id = NEW.id AND OLD.slug IS NOT NEW.slug;
  INSERT INTO search_index_changes(content_type, content_id, podcast_slug)
    SELECT 'episode', episode_id, NEW.slug FROM episodes
    WHERE podcast_id = NEW.id AND OLD.slug IS NOT NEW.slug;
END;
CREATE TRIGGER IF NOT EXISTS search_change_episodes_insert AFTER INSERT ON episodes BEGIN
  INSERT INTO search_index_changes(content_type, content_id, podcast_slug)
    SELECT 'episode', NEW.episode_id, slug FROM podcasts WHERE id = NEW.podcast_id;
END;
CREATE TRIGGER IF NOT EXISTS search_change_episodes_delete AFTER DELETE ON episodes BEGIN
  INSERT INTO search_index_changes(content_type, content_id, podcast_slug)
    SELECT 'episode', OLD.episode_id, slug FROM podcasts WHERE id = OLD.podcast_id;
END;
CREATE TRIGGER IF NOT EXISTS search_change_episodes_update AFTER UPDATE ON episodes
WHEN OLD.episode_id IS NOT NEW.episode_id
  OR OLD.podcast_id IS NOT NEW.podcast_id
  OR OLD.title IS NOT NEW.title
  OR OLD.description IS NOT NEW.description BEGIN
  INSERT INTO search_index_changes(content_type, content_id, podcast_slug)
    SELECT 'episode', OLD.episode_id, slug FROM podcasts WHERE id = OLD.podcast_id;
  INSERT INTO search_index_changes(content_type, content_id, podcast_slug)
    SELECT 'episode', NEW.episode_id, slug FROM podcasts WHERE id = NEW.podcast_id;
END;
CREATE TRIGGER IF NOT EXISTS search_change_details_insert AFTER INSERT ON episode_details BEGIN
  INSERT INTO search_index_changes(content_type, content_id, podcast_slug)
    SELECT 'episode', e.episode_id, p.slug FROM episodes e
    JOIN podcasts p ON p.id = e.podcast_id WHERE e.id = NEW.episode_id;
END;
CREATE TRIGGER IF NOT EXISTS search_change_details_delete AFTER DELETE ON episode_details BEGIN
  INSERT INTO search_index_changes(content_type, content_id, podcast_slug)
    SELECT 'episode', e.episode_id, p.slug FROM episodes e
    JOIN podcasts p ON p.id = e.podcast_id WHERE e.id = OLD.episode_id;
END;
CREATE TRIGGER IF NOT EXISTS search_change_details_update AFTER UPDATE ON episode_details
WHEN OLD.episode_id IS NOT NEW.episode_id
  OR OLD.transcript_text IS NOT NEW.transcript_text BEGIN
  INSERT INTO search_index_changes(content_type, content_id, podcast_slug)
    SELECT 'episode', e.episode_id, p.slug FROM episodes e
    JOIN podcasts p ON p.id = e.podcast_id WHERE e.id IN (OLD.episode_id, NEW.episode_id);
END;
CREATE TRIGGER IF NOT EXISTS search_change_patterns_insert AFTER INSERT ON ad_patterns BEGIN
  INSERT INTO search_index_changes(content_type, content_id, podcast_slug)
    VALUES ('pattern', CAST(NEW.id AS TEXT), COALESCE(NEW.scope, 'global'));
END;
CREATE TRIGGER IF NOT EXISTS search_change_patterns_delete AFTER DELETE ON ad_patterns BEGIN
  INSERT INTO search_index_changes(content_type, content_id, podcast_slug)
    VALUES ('pattern', CAST(OLD.id AS TEXT), COALESCE(OLD.scope, 'global'));
END;
CREATE TRIGGER IF NOT EXISTS search_change_patterns_update AFTER UPDATE ON ad_patterns
WHEN OLD.id IS NOT NEW.id OR OLD.text_template IS NOT NEW.text_template
  OR OLD.sponsor_id IS NOT NEW.sponsor_id OR OLD.scope IS NOT NEW.scope
  OR OLD.is_active IS NOT NEW.is_active BEGIN
  INSERT INTO search_index_changes(content_type, content_id, podcast_slug)
    VALUES ('pattern', CAST(OLD.id AS TEXT), COALESCE(OLD.scope, 'global'));
  INSERT INTO search_index_changes(content_type, content_id, podcast_slug)
    VALUES ('pattern', CAST(NEW.id AS TEXT), COALESCE(NEW.scope, 'global'));
END;
CREATE TRIGGER IF NOT EXISTS search_change_sponsors_insert AFTER INSERT ON known_sponsors BEGIN
  INSERT INTO search_index_changes(content_type, content_id, podcast_slug)
    VALUES ('sponsor', CAST(NEW.id AS TEXT), 'global');
END;
CREATE TRIGGER IF NOT EXISTS search_change_sponsors_delete AFTER DELETE ON known_sponsors BEGIN
  INSERT INTO search_index_changes(content_type, content_id, podcast_slug)
    VALUES ('sponsor', CAST(OLD.id AS TEXT), 'global');
END;
CREATE TRIGGER IF NOT EXISTS search_change_sponsors_update AFTER UPDATE ON known_sponsors
WHEN OLD.id IS NOT NEW.id OR OLD.name IS NOT NEW.name
  OR OLD.aliases IS NOT NEW.aliases OR OLD.is_active IS NOT NEW.is_active BEGIN
  INSERT INTO search_index_changes(content_type, content_id, podcast_slug)
    SELECT 'sponsor', CAST(OLD.id AS TEXT), 'global' WHERE OLD.id IS NOT NEW.id;
  INSERT INTO search_index_changes(content_type, content_id, podcast_slug)
    VALUES ('sponsor', CAST(NEW.id AS TEXT), 'global');
  INSERT INTO search_index_changes(content_type, content_id, podcast_slug)
    SELECT 'pattern', CAST(id AS TEXT), COALESCE(scope, 'global')
    FROM ad_patterns WHERE sponsor_id IN (OLD.id, NEW.id);
END;
"""


# search_index column order: content_type, content_id, podcast_slug, title, body, metadata.
_SNIPPET_COL = {'title': 3, 'body': 4, 'metadata': 5}
# A title hit outranks the same words buried in a description or transcript.
_BM25_WEIGHTS = {'title': 10.0, 'body': 1.0, 'metadata': 1.0}
# Words in nearly every description; the AND branch of a multi-word query drops them.
_STOPWORDS = frozenset('a an and are as at be by for from in is it of on or the to with'.split())


def _bm25(cols):
    """bm25 over the group's matched columns only; any other column would rank rows by length."""
    weights = [_BM25_WEIGHTS[c] if c in cols else 0.0 for c in _SNIPPET_COL]
    return f"bm25(search_index, 0.0, 0.0, 0.0, {', '.join(map(str, weights))})"


class SearchMixin:
    """Full-text search (FTS5) methods."""

    def rebuild_search_index(self) -> int:
        """Rebuild search under a process-shared single-writer lock.
        A lost write-lock race propagates: the background caller backs off a
        cycle rather than re-running the whole corpus while the lock is held."""
        shadow = f"{_SHADOW_PREFIX}_{os.getpid()}_{threading.get_ident()}"
        with _search_rebuild_lock(self.db_path):
            try:
                return self._rebuild_search_index_locked()
            finally:
                try:
                    conn = self.get_connection()
                    if conn.execute(
                            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
                            (shadow,)).fetchone():
                        conn.execute(f'DROP TABLE IF EXISTS "{shadow}"')
                        conn.commit()
                except Exception as exc:
                    # Preserve the rebuild failure. A later rebuild removes a
                    # leftover shadow while holding the same process lock.
                    logger.warning("Search index shadow cleanup failed: %s", exc)

    def _rebuild_search_index_locked(self) -> int:
        """Rebuild the FTS5 search index from scratch.

        Indexes episodes (title, description, transcript), podcasts (title,
        description), patterns (text, sponsor) and sponsors (name, aliases).
        Returns count of indexed items.
        """
        conn = self.get_connection()
        self._drop_stale_shadows(conn)
        shadow = f"{_SHADOW_PREFIX}_{os.getpid()}_{threading.get_ident()}"
        def create_shadow(tx):
            active = [row['name'] for row in tx.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name GLOB ?",
                (f'{_SHADOW_PREFIX}_[0-9]*_[0-9]*',),
            ) if _SHADOW_NAME_RE.fullmatch(row['name'])]
            if active:
                raise RuntimeError('Search index rebuild already in progress')
            tx.execute(SEARCH_INDEX_DDL.format(name=shadow))
            start_seq = tx.execute(
                "SELECT COALESCE(MAX(seq), 0) FROM search_index_changes"
            ).fetchone()[0]
            return start_seq

        start_seq = self._run_rebuild_write(create_shadow)

        insert = (f"INSERT INTO {shadow} (content_type, content_id, podcast_slug, title, body, metadata) "  # noqa: S608
                  "VALUES (?, ?, ?, ?, ?, ?)")
        source_chunks = self._search_source_chunks()
        try:
            for rows in source_chunks:
                self._run_rebuild_write(
                    lambda tx, rows=rows: tx.executemany(insert, rows), yield_first=True)
            self._swap_in_shadow(shadow, insert, start_seq)
        except Exception:
            conn.rollback()
            raise
        finally:
            source_chunks.close()

        count = conn.execute("SELECT COUNT(*) FROM search_index").fetchone()[0]
        logger.info(f"Search index rebuilt with {count} items")
        self._record_full_rebuild_time()
        return count

    def _record_full_rebuild_time(self) -> None:
        """Persist when a full rebuild finished; a failed write costs one extra rebuild later."""
        try:
            self.set_system_setting(FULL_REBUILD_SETTING, str(time.time()))
        except Exception as exc:
            logger.warning("Could not store the search index rebuild time: %s", exc)

    def refresh_search_index(self) -> int:
        """Apply the change journal to the live index in short transactions; returns keys applied."""
        with _search_rebuild_lock(self.db_path):
            keys = self.get_connection().execute(
                "SELECT content_type, content_id, podcast_slug, MAX(seq) "
                "FROM search_index_changes GROUP BY 1, 2, 3 ORDER BY 4").fetchall()
            insert = ("INSERT INTO search_index (content_type, content_id, podcast_slug, "
                      "title, body, metadata) VALUES (?, ?, ?, ?, ?, ?)")
            for start in range(0, len(keys), _REBUILD_TX_ROWS):
                chunk = keys[start:start + _REBUILD_TX_ROWS]

                def apply(tx, chunk=chunk):
                    self._delete_indexed_rows(tx, [k[:3] for k in chunk])
                    for content_type, content_id, slug, _ in chunk:
                        row = self._current_search_row(tx, content_type, content_id, slug)
                        if row is not None:
                            tx.execute(insert, row)
                    tx.execute("DELETE FROM search_index_changes WHERE seq <= ?",
                               (max(k[3] for k in chunk),))

                self._run_rebuild_write(apply, yield_first=start > 0)
        if keys:
            logger.info(f"Search index refreshed: {len(keys)} change(s)")
        return len(keys)

    def _run_rebuild_write(self, operation, yield_first=False):
        """Run one rebuild write transaction, retrying transient contention."""
        if yield_first:
            time.sleep(_REBUILD_YIELD_SECONDS)
        for attempt in range(_REBUILD_LOCK_RETRIES):
            try:
                with self.transaction(immediate=True) as tx:
                    return operation(tx)
            except sqlite3.OperationalError as exc:
                if 'locked' not in str(exc).lower() or attempt == _REBUILD_LOCK_RETRIES - 1:
                    raise
                logger.warning(
                    "Search index rebuild write was locked (attempt %d/%d); retrying",
                    attempt + 1, _REBUILD_LOCK_RETRIES)
                time.sleep(_REBUILD_LOCK_BACKOFF_SECONDS * (attempt + 1))

    def _swap_in_shadow(self, shadow, insert, start_seq):
        """Replay changes into the shadow and swap it in, retrying on a lost write lock.
        The outgoing table is renamed aside (metadata-only, so the lock is held briefly);
        the FTS5 drop that actually holds the lock runs after, in _purge_retired_shadow."""
        retired = f"{_RETIRED_PREFIX}_{os.getpid()}_{threading.get_ident()}"
        for attempt in range(_SWAP_LOCK_RETRIES):
            try:
                with self.transaction(immediate=True) as tx:
                    self._replay_search_changes(tx, shadow, insert, start_seq)
                    applied_seq = tx.execute(
                        "SELECT COALESCE(MAX(seq), 0) FROM search_index_changes"
                    ).fetchone()[0]
                    tx.execute("DELETE FROM search_index_changes WHERE seq <= ?", (applied_seq,))
                    tx.execute(f'ALTER TABLE search_index RENAME TO "{retired}"')
                    tx.execute(f'ALTER TABLE "{shadow}" RENAME TO search_index')
                try:
                    self._purge_retired_shadow(retired)
                except Exception as exc:
                    # The swap already committed; a purge failure must not be
                    # reported as a failed rebuild. The next rebuild's
                    # _drop_stale_shadows finishes the cleanup.
                    logger.warning("Search index retired-table purge failed for %s: %s",
                                   retired, exc)
                return
            except sqlite3.OperationalError as exc:
                if 'locked' not in str(exc).lower() or attempt == _SWAP_LOCK_RETRIES - 1:
                    raise
                logger.warning(
                    "Search index swap lost the write lock (attempt %d/%d); retrying",
                    attempt + 1, _SWAP_LOCK_RETRIES)
                time.sleep(_SWAP_LOCK_BACKOFF_SECONDS * (attempt + 1))

    def _purge_retired_shadow(self, name: str) -> None:
        """Empty a renamed-aside index in short transactions, then drop it.
        Raises on failure; callers must not let that fail the rebuild, since a table left behind is purged by the next rebuild."""
        while True:
            with self.transaction(immediate=True) as tx:
                cur = tx.execute(
                    f'DELETE FROM "{name}" WHERE rowid IN '  # noqa: S608
                    f'(SELECT rowid FROM "{name}" LIMIT {_PURGE_CHUNK_ROWS})')
                if cur.rowcount <= 0:
                    break
            time.sleep(_REBUILD_YIELD_SECONDS)
        with self.transaction(immediate=True) as tx:
            tx.execute(f'DROP TABLE IF EXISTS "{name}"')

    def _search_source_chunks(self):
        # Keep the source snapshot off the connection that writes the shadow.
        # Change-journal replay covers commits made during this read pass.
        read_conn = sqlite3.connect(str(self.db_path), timeout=60)
        read_conn.row_factory = sqlite3.Row
        read_conn.execute('PRAGMA busy_timeout = 60000')
        sources = (
            (_PODCAST_SQL, _podcast_row),
            (_EPISODE_SQL, _episode_row),
            (_PATTERN_SQL, _pattern_row),
            (_SPONSOR_SQL, _sponsor_row),
        )
        try:
            for sql, shape in sources:
                cursor = read_conn.execute(sql)
                while batch := cursor.fetchmany(_REBUILD_TX_ROWS):
                    yield [shape(row) for row in batch]
        finally:
            read_conn.close()

    @staticmethod
    def _replay_search_changes(conn, shadow, insert, start_seq):
        changes = conn.execute(
            "SELECT DISTINCT content_type, content_id, podcast_slug "
            "FROM search_index_changes WHERE seq > ?", (start_seq,)
        ).fetchall()
        SearchMixin._delete_indexed_rows(conn, [tuple(c) for c in changes], shadow)
        for content_type, content_id, podcast_slug in changes:
            row = SearchMixin._current_search_row(
                conn, content_type, content_id, podcast_slug)
            if row is not None:
                conn.execute(insert, row)

    @staticmethod
    def _current_search_row(conn, content_type, content_id, podcast_slug):
        if content_type == 'podcast':
            row = conn.execute(f"{_PODCAST_SQL} WHERE slug = ?", (content_id,)).fetchone()
            build = _podcast_row
        elif content_type == 'episode':
            row = conn.execute(
                f"{_EPISODE_SQL} WHERE e.episode_id = ? AND p.slug = ?",
                (content_id, podcast_slug)).fetchone()
            build = _episode_row
        elif content_type == 'pattern':
            row = conn.execute(
                f"{_PATTERN_SQL} AND ap.id = ? AND COALESCE(ap.scope, 'global') = ?",
                (content_id, podcast_slug)).fetchone()
            build = _pattern_row
        elif content_type == 'sponsor':
            row = conn.execute(f"{_SPONSOR_SQL} AND id = ?", (content_id,)).fetchone()
            build = _sponsor_row
        else:
            return None
        return build(row) if row is not None else None

    def _drop_stale_shadows(self, conn) -> None:
        """Remove shadows while the caller holds the exclusive rebuild lock,
        and finish purging any retired table a crash left mid-swap."""
        names = [r['name'] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name GLOB ? "
            "AND sql LIKE 'CREATE VIRTUAL TABLE%USING fts5%'",
            (f"{_SHADOW_PREFIX}_[0-9]*_[0-9]*",))
            if _SHADOW_NAME_RE.fullmatch(r['name'])]
        dropped = 0
        for name in names:
            try:
                self._purge_retired_shadow(name)
                dropped += 1
            except Exception as exc:
                logger.warning("Search index stale-shadow purge failed for %s: %s", name, exc)
        if dropped:
            logger.info(f"Dropped {dropped} stale search index shadow table(s)")

        retired_names = [r['name'] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name GLOB ? "
            "AND sql LIKE 'CREATE VIRTUAL TABLE%USING fts5%'",
            (f"{_RETIRED_PREFIX}_[0-9]*_[0-9]*",))
            if _RETIRED_NAME_RE.fullmatch(r['name'])]
        for name in retired_names:
            logger.warning(f"Purging retired search index table left by a previous rebuild: {name}")
            try:
                self._purge_retired_shadow(name)
            except Exception as exc:
                logger.warning("Search index retired-table purge failed for %s: %s", name, exc)

    def index_episode(self, episode_id: str, slug: str) -> bool:
        """Index or re-index a single episode in the search index."""
        return self.index_episodes([(episode_id, slug)]) > 0

    def index_episodes(self, pairs: list[tuple[str, str]], conn=None) -> int:
        """Batch (re)index episodes as a DELETE+INSERT per chunk. pairs is
        [(episode_id, slug), ...]; if conn is passed, the caller owns the transaction."""
        pairs = list(dict.fromkeys(pairs))
        if not pairs:
            return 0
        own_conn = conn is None
        if own_conn:
            conn = self.get_connection()
        try:
            indexed = 0
            for start in range(0, len(pairs), _INDEX_CHUNK):
                indexed += self._index_episode_chunk(conn, pairs[start:start + _INDEX_CHUNK])
            if own_conn:
                conn.commit()
            return indexed
        except Exception as e:
            if own_conn:
                conn.rollback()
            logger.error(f"Batch index failed for {len(pairs)} episode(s): {e}")
            return 0

    def _index_episode_chunk(self, conn, pairs: list[tuple[str, str]]) -> int:
        """Reindex one chunk of pairs, small enough to stay under SQLite's variable limit."""
        self._delete_indexed_episodes(conn, pairs)
        values_sql = ','.join('(?,?)' for _ in pairs)
        rows = conn.execute(
            "SELECT e.episode_id, e.title, e.description, p.slug, ed.transcript_text "  # noqa: S608
            "FROM episodes e "
            "JOIN podcasts p ON e.podcast_id = p.id "
            "LEFT JOIN episode_details ed ON e.id = ed.episode_id "
            f"WHERE (e.episode_id, p.slug) IN (VALUES {values_sql})",
            [v for pair in pairs for v in pair]
        ).fetchall()
        insert_values = [
            ('episode', row['episode_id'], row['slug'], row['title'],
             (row['transcript_text'] or '')[:100000], strip_html(row['description']))
            for row in rows
        ]
        if insert_values:
            conn.executemany("""
                INSERT INTO search_index (content_type, content_id, podcast_slug, title, body, metadata)
                VALUES (?, ?, ?, ?, ?, ?)
            """, insert_values)
        return len(insert_values)

    def _delete_indexed_episodes(self, conn, pairs: list[tuple[str, str]]) -> None:
        self._delete_indexed_rows(conn, [('episode', eid, slug) for eid, slug in pairs])

    @staticmethod
    def _delete_indexed_rows(conn, keys, table='search_index') -> None:
        """Drop rows for (content_type, content_id, podcast_slug) keys, resolving rowids with
        one MATCH: FTS5 pushes no constraint down for a column comparison, so it scans the table."""
        # unicode61 tokenizes on alphanumerics, so an id without one has no term to MATCH.
        matchable, unmatchable = [], []
        for key in keys:
            (matchable if any(c.isalnum() for c in key[1]) else unmatchable).append(key)
        for start in range(0, len(matchable), _INDEX_CHUNK):
            part = matchable[start:start + _INDEX_CHUNK]
            terms = ' OR '.join(
                f'(content_type:"{ctype}" AND content_id:"' + cid.replace('"', '""') + '")'
                for ctype, cid, _ in part)
            hits = conn.execute(
                f'SELECT rowid, content_type, content_id, podcast_slug FROM "{table}" '  # noqa: S608
                f'WHERE "{table}" MATCH ?', (terms,)).fetchall()
            # A phrase can match a longer id, and two podcasts can share one, so verify all three.
            wanted = set(part)
            rowids = [h[0] for h in hits if tuple(h[1:]) in wanted]
            # Chunked too: duplicate index rows for one key would otherwise let the
            # rowid list outgrow the bound-variable limit a chunk of keys stays under.
            for rstart in range(0, len(rowids), _INDEX_CHUNK):
                batch = rowids[rstart:rstart + _INDEX_CHUNK]
                conn.execute(
                    f'DELETE FROM "{table}" '  # noqa: S608
                    f"WHERE rowid IN ({','.join('?' * len(batch))})", batch)
        for start in range(0, len(unmatchable), _INDEX_CHUNK):
            part = unmatchable[start:start + _INDEX_CHUNK]
            conn.execute(
                f'DELETE FROM "{table}" WHERE (content_type, content_id, podcast_slug) '  # noqa: S608
                f"IN (VALUES {','.join('(?,?,?)' for _ in part)})",
                [v for key in part for v in key])

    def _pick_snippet(self, row, *keys):
        """First of the named snippet columns FTS5 highlighted, escaped before the
        sentinels become tags so a literal <mark> in indexed text stays text."""
        for key in keys:
            value = row[key]
            if value and _HL_OPEN in value:
                return (html.escape(value, quote=False)
                        .replace(_HL_OPEN, '<mark>').replace(_HL_CLOSE, '</mark>'))
        return None

    def search_grouped(self, query: str, limit: int = 50, groups: list[str] | None = None) -> dict:
        """Grouped search: shows, episodes, transcripts, patterns, sponsors, each an independent
        FTS query. All five keys are always present; a name outside groups (default: all), a
        group whose query raised, or a query under two characters comes back empty."""
        conn = self.get_connection()
        empty = {'shows': [], 'episodes': [], 'transcripts': [], 'patterns': [], 'sponsors': []}
        needle = query.strip()
        # A needle this short matches nearly everything and is not worth five FTS
        # queries plus the LIKE passes; the UI holds to the same minimum.
        if len(needle) < 2:
            return empty
        fts_query = self._safe_fts_query(query.replace('"', '""').strip())
        # Escape LIKE metacharacters so user input cannot widen the match
        escaped = escape_like(needle)
        like_pattern = f'%{escaped}%'
        like_prefix = f'{escaped}%'
        wanted = set(SEARCH_GROUP_NAMES) if groups is None else set(groups)

        # Each group is independent: one group's unexpected failure should not blank the others.
        group_fns = {
            'shows': lambda: self._search_shows(conn, fts_query, like_pattern, like_prefix, limit),
            'episodes': lambda: self._search_episodes(conn, fts_query, like_pattern, like_prefix, limit),
            'transcripts': lambda: self._search_transcripts(conn, fts_query, limit),
            'patterns': lambda: self._search_patterns(conn, fts_query, limit),
            'sponsors': lambda: self._search_sponsors(conn, fts_query, limit),
        }
        results = dict(empty)
        for name, fn in group_fns.items():
            if name not in wanted:
                continue
            try:
                results[name] = fn()
            except Exception as e:
                logger.error(f"Grouped search ({name}) failed for query '{query}': {e}")

        return results

    @staticmethod
    def _safe_fts_query(clean_query: str) -> str:
        """Quote every term so punctuation and bare AND/OR/NOT can't be parsed as FTS5 syntax."""
        tokens = clean_query.split()
        # One token makes the phrase branch identical to the term branch; skip the duplicate OR.
        if len(tokens) == 1:
            return f'"{tokens[0]}"*'
        terms = [t for t in tokens if t.lower() not in _STOPWORDS] or tokens
        quoted = [f'"{t}"' for t in terms]
        if terms[-1] == tokens[-1]:
            quoted[-1] += '*'
        return f'"{clean_query}"* OR {" AND ".join(quoted)}'

    @staticmethod
    def _merge_fts_and_like(fts_rows, key_fn, row_builder, like_fetch, like_row_builder,
                            limit, like_when_empty=False):
        """FTS rows, then a LIKE pass for substrings FTS tokenization misses, deduped by
        key_fn and capped at limit. like_when_empty runs the pass only on a total miss."""
        results = [row_builder(r) for r in fts_rows]
        seen = {key_fn(r) for r in fts_rows}
        run_like = not results if like_when_empty else len(results) < limit
        if run_like:
            for r in like_fetch():
                key = key_fn(r)
                if key not in seen:
                    results.append(like_row_builder(r))
                    seen.add(key)
        return results[:limit]

    def _fts_group(self, conn, content_type, cols, fts_query, limit, select=(), join=''):
        """One group's FTS pass over the named columns, with a snippet for each. The
        content_type inside the MATCH makes FTS5 intersect doclists rather than filter."""
        snippets = [
            f"snippet(search_index, {_SNIPPET_COL[col]}, char({ord(_HL_OPEN)}), "
            f"char({ord(_HL_CLOSE)}), '...', 64) AS {col}_snippet" for col in cols
        ]
        target = cols[0] if len(cols) == 1 else '{' + ' '.join(cols) + '}'
        return conn.execute(
            f"SELECT {', '.join(tuple(select) + tuple(snippets))} "  # noqa: S608
            f"FROM search_index si {join} "
            f"WHERE si.content_type = '{content_type}' "
            f"AND search_index MATCH 'content_type:{content_type} AND {target}:(' || ? || ')' "
            f"ORDER BY {_bm25(cols)} LIMIT ?",
            (fts_query, limit)
        ).fetchall()

    def _search_shows(self, conn, fts_query, like_pattern, like_prefix, limit):
        """Shows: FTS over title+description, plus a title LIKE pass for substrings."""
        rows = self._fts_group(
            conn, 'podcast', ('title', 'body'), fts_query, limit,
            select=('si.content_id AS slug',
                    'COALESCE(p.title_override, p.title) AS title'),
            join='JOIN podcasts p ON p.slug = si.content_id')

        def like_fetch():
            return conn.execute("""
                SELECT slug, COALESCE(title_override, title) AS title
                FROM podcasts
                WHERE COALESCE(title_override, title) LIKE ? ESCAPE '\\'
                ORDER BY (COALESCE(title_override, title) LIKE ? ESCAPE '\\') DESC, title
                LIMIT ?
            """, (like_pattern, like_prefix, limit)).fetchall()

        return self._merge_fts_and_like(
            rows, key_fn=lambda r: r['slug'],
            row_builder=lambda r: {'slug': r['slug'], 'title': r['title'],
                                    'titleSnippet': self._pick_snippet(r, 'title_snippet'),
                                    'snippet': self._pick_snippet(r, 'body_snippet')},
            like_fetch=like_fetch,
            like_row_builder=lambda r: {'slug': r['slug'], 'title': r['title'],
                                         'titleSnippet': None, 'snippet': None},
            limit=limit)

    def _search_episodes(self, conn, fts_query, like_pattern, like_prefix, limit):
        """Episodes: FTS over title+description, plus a title LIKE pass, deduped by episode."""
        rows = self._fts_group(
            conn, 'episode', ('title', 'metadata'), fts_query, limit,
            select=('si.content_id AS episode_id', 'p.slug AS feed_slug',
                    'COALESCE(p.title_override, p.title) AS feed_title',
                    'e.title AS title', 'e.status AS status',
                    'e.published_at AS publish_date'),
            join='JOIN podcasts p ON p.slug = si.podcast_slug '
                 'JOIN episodes e ON e.episode_id = si.content_id AND e.podcast_id = p.id')

        def like_fetch():
            return conn.execute("""
                SELECT e.episode_id AS episode_id, p.slug AS feed_slug,
                       COALESCE(p.title_override, p.title) AS feed_title,
                       e.title AS title, e.status AS status, e.published_at AS publish_date
                FROM episodes e JOIN podcasts p ON e.podcast_id = p.id
                WHERE e.title LIKE ? ESCAPE '\\'
                ORDER BY (e.title LIKE ? ESCAPE '\\') DESC, e.published_at DESC
                LIMIT ?
            """, (like_pattern, like_prefix, limit)).fetchall()

        def row_builder(r):
            return {'feedSlug': r['feed_slug'], 'feedTitle': r['feed_title'], 'episodeId': r['episode_id'],
                    'title': r['title'], 'status': r['status'], 'publishDate': r['publish_date'],
                    'titleSnippet': self._pick_snippet(r, 'title_snippet'),
                    'snippet': self._pick_snippet(r, 'metadata_snippet')}

        def like_row_builder(r):
            return {'feedSlug': r['feed_slug'], 'feedTitle': r['feed_title'], 'episodeId': r['episode_id'],
                    'title': r['title'], 'status': r['status'], 'publishDate': r['publish_date'],
                    'titleSnippet': None, 'snippet': None}

        # Episodes is the big table here, so its LIKE pass only runs on a total miss.
        return self._merge_fts_and_like(
            rows, key_fn=lambda r: (r['feed_slug'], r['episode_id']),
            row_builder=row_builder, like_fetch=like_fetch,
            like_row_builder=like_row_builder, limit=limit, like_when_empty=True)

    def _search_transcripts(self, conn, fts_query, limit):
        """Transcripts: body-only word matches. search_index holds one row per episode,
        so no episode can flood the group; timestamp is always None (no VTT offset)."""
        rows = self._fts_group(
            conn, 'episode', ('body',), fts_query, limit,
            select=('si.content_id AS episode_id', 'si.podcast_slug AS feed_slug',
                    'si.title AS title'))
        return [{
            'feedSlug': r['feed_slug'], 'episodeId': r['episode_id'], 'title': r['title'],
            'snippet': self._pick_snippet(r, 'body_snippet'), 'timestamp': None,
        } for r in rows]

    def _search_patterns(self, conn, fts_query, limit):
        """Patterns: FTS over sponsor name + pattern text. Advanced-page-only group."""
        rows = self._fts_group(
            conn, 'pattern', ('title', 'body'), fts_query, limit,
            select=('si.content_id AS id', 'si.podcast_slug AS scope', 'si.title AS sponsor'))
        return [{'id': r['id'], 'scope': r['scope'], 'sponsor': r['sponsor'],
                 'snippet': self._pick_snippet(r, 'body_snippet', 'title_snippet')} for r in rows]

    def _search_sponsors(self, conn, fts_query, limit):
        """Sponsors: FTS over name + aliases. Advanced-page-only group."""
        rows = self._fts_group(
            conn, 'sponsor', ('title', 'body'), fts_query, limit,
            select=('si.content_id AS id', 'si.title AS name'))
        return [{'id': r['id'], 'name': r['name'],
                 'snippet': self._pick_snippet(r, 'body_snippet', 'title_snippet')} for r in rows]

    def get_search_index_stats(self) -> dict[str, int]:
        """Get statistics about the search index."""
        conn = self.get_connection()

        count_queries = ' UNION ALL '.join(
            'SELECT ? AS content_type, COUNT(*) AS count FROM search_index '
            'WHERE search_index MATCH ?'
            for _ in SEARCH_INDEX_CONTENT_TYPES
        )
        params = tuple(
            value
            for content_type in SEARCH_INDEX_CONTENT_TYPES
            for value in (content_type, f'content_type:{content_type}')
        )
        stats = {
            row['content_type']: row['count']
            for row in conn.execute(count_queries, params)
            if row['count']
        }

        stats['total'] = sum(stats.values())
        return stats
