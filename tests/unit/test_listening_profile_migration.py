"""The 2.x listening tables move under the first profile without losing a row, with a backup first."""
import sqlite3
from pathlib import Path

import pytest

from database import Database

GATE = 'listening_per_profile_v1'

OLD_DDL = {
    'listening_progress': """CREATE TABLE listening_progress (
    podcast_id INTEGER NOT NULL REFERENCES podcasts(id) ON DELETE CASCADE,
    episode_id TEXT NOT NULL,
    position_seconds REAL NOT NULL DEFAULT 0,
    duration_seconds REAL,
    played INTEGER NOT NULL DEFAULT 0,
    processed_version INTEGER,
    changed_at INTEGER NOT NULL,
    device_id TEXT NOT NULL,
    seq INTEGER NOT NULL,
    deleted INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (podcast_id, episode_id)
)""",
    'listening_up_next': """CREATE TABLE listening_up_next (
    position INTEGER PRIMARY KEY,
    podcast_id INTEGER NOT NULL REFERENCES podcasts(id) ON DELETE CASCADE,
    episode_id TEXT NOT NULL
)""",
    'listening_up_next_state': """CREATE TABLE listening_up_next_state (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    changed_at INTEGER NOT NULL,
    device_id TEXT NOT NULL,
    seq INTEGER NOT NULL
)""",
    'listening_statistics': """CREATE TABLE listening_statistics (
    device_id TEXT NOT NULL,
    day TEXT NOT NULL,
    slug TEXT NOT NULL,
    listened INTEGER NOT NULL DEFAULT 0,
    saved_by_speed INTEGER NOT NULL DEFAULT 0,
    saved_by_trimming INTEGER NOT NULL DEFAULT 0,
    skipped INTEGER NOT NULL DEFAULT 0,
    saved_by_ad_cuts INTEGER NOT NULL DEFAULT 0,
    seq INTEGER NOT NULL,
    PRIMARY KEY (device_id, day, slug)
)""",
    'listening_items': """CREATE TABLE listening_items (
    kind TEXT NOT NULL,
    id TEXT NOT NULL,
    value TEXT,
    changed_at INTEGER NOT NULL,
    device_id TEXT NOT NULL,
    seq INTEGER NOT NULL,
    PRIMARY KEY (kind, id)
)""",
    'listening_totals': """CREATE TABLE listening_totals (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    live_items INTEGER NOT NULL DEFAULT 0,
    live_bytes INTEGER NOT NULL DEFAULT 0,
    total_items INTEGER NOT NULL DEFAULT 0,
    stats_rows INTEGER NOT NULL DEFAULT 0
)""",
}
OLD_INDEXES = (
    "CREATE INDEX idx_listening_progress_seq ON listening_progress(seq)",
    "CREATE INDEX idx_listening_statistics_seq ON listening_statistics(seq)",
    "CREATE INDEX idx_listening_items_seq ON listening_items(seq)",
)
OLD_TRIGGERS = (
    "CREATE TRIGGER listening_totals_items_insert AFTER INSERT ON listening_items BEGIN "
    "UPDATE listening_totals SET live_items = live_items + (NEW.value IS NOT NULL), "
    "live_bytes = live_bytes + COALESCE(length(CAST(NEW.value AS BLOB)), 0), total_items = total_items + 1 "
    "WHERE id = 1; END",
    "CREATE TRIGGER listening_totals_items_update AFTER UPDATE OF value ON listening_items BEGIN "
    "UPDATE listening_totals SET live_items = live_items + (NEW.value IS NOT NULL) - (OLD.value IS NOT NULL), "
    "live_bytes = live_bytes + COALESCE(length(CAST(NEW.value AS BLOB)), 0) "
    "- COALESCE(length(CAST(OLD.value AS BLOB)), 0) WHERE id = 1; END",
    "CREATE TRIGGER listening_totals_items_delete AFTER DELETE ON listening_items BEGIN "
    "UPDATE listening_totals SET live_items = live_items - (OLD.value IS NOT NULL), "
    "live_bytes = live_bytes - COALESCE(length(CAST(OLD.value AS BLOB)), 0), total_items = total_items - 1 "
    "WHERE id = 1; END",
    "CREATE TRIGGER listening_totals_stats_insert AFTER INSERT ON listening_statistics BEGIN "
    "UPDATE listening_totals SET stats_rows = stats_rows + 1 WHERE id = 1; END",
    "CREATE TRIGGER listening_totals_stats_delete AFTER DELETE ON listening_statistics BEGIN "
    "UPDATE listening_totals SET stats_rows = stats_rows - 1 WHERE id = 1; END",
)
TABLES = tuple(OLD_DDL)
DATA_TABLES = tuple(t for t in TABLES if t != 'listening_totals')
MULTIBYTE = '{"title":"Café 日本語 \U0001f3a7"}'
LIBRARY_ID = 'c0ffee' * 5 + 'aa'
NOW = 1_800_000_000_000


def _reset():
    Database._instance = None  # type: ignore[attr-defined]


def _to_old_shape(db, *, populate=True):
    """Replace the new listening tables of a fresh database with the 2.x shape and return the old row counts."""
    conn = db.get_connection()
    conn.execute("PRAGMA foreign_keys = OFF")
    for name in [r['name'] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'trigger' AND name LIKE 'listening%'")]:
        conn.execute(f'DROP TRIGGER {name}')
    for table in TABLES:
        conn.execute(f'DROP TABLE {table}')
    for table in TABLES:
        conn.execute(OLD_DDL[table])
    for statement in OLD_INDEXES + OLD_TRIGGERS:
        conn.execute(statement)
    conn.execute("INSERT INTO listening_totals (id) VALUES (1)")
    if populate:
        podcast = conn.execute("SELECT id FROM podcasts WHERE slug = 'example-podcast'").fetchone()['id']
        conn.executemany(
            "INSERT INTO listening_progress VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [(podcast, 'a1b2c3d4e5f0', 42.5, 3600.0, 0, 2, NOW, 'device-a', 1, 0),
             (podcast, 'a1b2c3d4e5f1', 0.0, None, 1, None, NOW + 1, 'device-b', 2, 0),
             (podcast, 'a1b2c3d4e5f2', 0.0, None, 0, None, NOW + 2, 'server', 3, 1)])
        conn.executemany("INSERT INTO listening_up_next VALUES (?, ?, ?)",
                         [(0, podcast, 'a1b2c3d4e5f1'), (1, podcast, 'a1b2c3d4e5f0')])
        conn.execute("INSERT INTO listening_up_next_state VALUES (1, ?, 'device-a', 4)", (NOW,))
        conn.executemany(
            "INSERT INTO listening_statistics VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [('device-a', '2026-12-30', 'example-podcast', 100, 5, 6, 7, 8, 5),
             ('device-b', '2026-12-30', 'example-podcast', 1, 2, 3, 4, 5, 6)])
        conn.executemany(
            "INSERT INTO listening_items VALUES (?, ?, ?, ?, ?, ?)",
            [('queue', 'one', '{"a":1}', NOW, 'device-a', 7),
             ('queue', 'gone', None, NOW + 1, 'device-b', 8),
             ('note', 'unicode', MULTIBYTE, NOW + 2, 'device-a', 9)])
        conn.execute("INSERT OR REPLACE INTO settings (key, value, is_default) VALUES ('listening_seq', '9', 0)")
    conn.execute("INSERT OR REPLACE INTO settings (key, value, is_default) VALUES ('listening_library_id', ?, 0)",
                 (LIBRARY_ID,))
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("DELETE FROM schema_migrations WHERE name = ?", (GATE,))
    conn.commit()


def _rows(conn, table, *, skip_profile=False):
    cols = [r['name'] for r in conn.execute(f'PRAGMA table_info({table})') if not (skip_profile and r['name'] == 'profile_id')]
    order = ', '.join(cols)
    return [tuple(r) for r in conn.execute(f'SELECT {order} FROM {table} ORDER BY {order}')]  # noqa: S608


def _carried(before, table):
    """The old rows of a table as the new shape keeps them: the fixed id column is gone, new columns are NULL."""
    if table == 'listening_progress':
        return [(*row, None, None, None) for row in before[table]]
    return [row[1:] for row in before[table]] if table == 'listening_up_next_state' else before[table]


def _snapshot(conn):
    return {t: _rows(conn, t) for t in TABLES}


def _backups(tmp_path):
    return sorted((Path(tmp_path) / 'backups').glob('pre-3.0-migration-*.db')) if (Path(tmp_path) / 'backups').exists() else []


def _make_old(tmp_path, *, populate=True):
    _reset()
    db = Database(data_dir=str(tmp_path))
    db.create_podcast('example-podcast', 'https://example.com/a.xml', 'Example Podcast')
    for number in range(3):
        db.upsert_episode('example-podcast', f'a1b2c3d4e5f{number}', title=f'Episode {number}')
    _to_old_shape(db, populate=populate)
    if populate:
        conn = db.get_connection()
        conn.execute("UPDATE listening_totals SET live_items = 2, live_bytes = ?, total_items = 3, stats_rows = 2 "
                     "WHERE id = 1", (len('{"a":1}'.encode()) + len(MULTIBYTE.encode()),))
        conn.commit()
    before = _snapshot(db.get_connection())
    _reset()
    return before


@pytest.fixture(autouse=True)
def _clean():
    _reset()
    yield
    _reset()


def test_every_row_moves_under_the_first_profile_unchanged(tmp_path):
    before = _make_old(tmp_path)
    db = Database(data_dir=str(tmp_path))
    conn = db.get_connection()
    first = db.first_profile_id()
    for table in DATA_TABLES:
        assert {r[0] for r in conn.execute(f'SELECT DISTINCT profile_id FROM {table}')} == {first}  # noqa: S608
        assert _rows(conn, table, skip_profile=True) == _carried(before, table), table
    assert db.listening_item_totals(conn, profile_id=first) == (2, len(b'{"a":1}') + len(MULTIBYTE.encode()), 3)
    assert db.listening_statistics_count(conn, profile_id=first) == 2
    row = conn.execute('SELECT live_items, live_bytes, total_items, stats_rows FROM listening_totals').fetchone()
    assert tuple(row) == before['listening_totals'][0][1:]


def test_null_values_and_multibyte_text_survive_exactly(tmp_path):
    _make_old(tmp_path)
    conn = Database(data_dir=str(tmp_path)).get_connection()
    assert conn.execute("SELECT value FROM listening_items WHERE id = 'gone'").fetchone()[0] is None
    assert conn.execute("SELECT value FROM listening_items WHERE id = 'unicode'").fetchone()[0] == MULTIBYTE
    assert tuple(conn.execute("SELECT duration_seconds, processed_version FROM listening_progress "
                              "WHERE episode_id = 'a1b2c3d4e5f1'").fetchone()) == (None, None)


def test_the_triggers_keep_totals_per_profile_afterwards(tmp_path):
    _make_old(tmp_path)
    db = Database(data_dir=str(tmp_path))
    other = db.create_profile('second-user', 'Second')['id']
    first = db.first_profile_id()
    with db.transaction(immediate=True) as conn:
        db.listening_apply_items(conn, [{'kind': 'k', 'id': 'i', 'value': '"xyz"', 'changedAt': NOW, 'deviceId': 'd'}],
                                 profile_id=other)
    conn = db.get_connection()
    assert db.listening_item_totals(conn, profile_id=other) == (1, 5, 1)
    assert db.listening_item_totals(conn, profile_id=first)[2] == 3
    conn.execute("DELETE FROM listening_items WHERE profile_id = ? AND id = 'one'", (first,))
    conn.commit()
    assert db.listening_item_totals(conn, profile_id=first)[2] == 2
    assert db.listening_item_totals(conn, profile_id=other) == (1, 5, 1)


def test_the_library_id_moves_to_the_first_profile(tmp_path):
    _make_old(tmp_path)
    db = Database(data_dir=str(tmp_path))
    conn = db.get_connection()
    assert conn.execute("SELECT 1 FROM settings WHERE key = 'listening_library_id'").fetchone() is None
    assert db.listening_library_id(conn, db.first_profile_id()) == LIBRARY_ID
    assert db.listening_library_id(conn, db.create_profile('second-user', 'Second')['id']) != LIBRARY_ID


def test_the_gate_is_recorded_and_the_global_seq_is_kept(tmp_path):
    _make_old(tmp_path)
    db = Database(data_dir=str(tmp_path))
    conn = db.get_connection()
    assert conn.execute("SELECT 1 FROM schema_migrations WHERE name = ?", (GATE,)).fetchone()
    assert db.listening_seq(conn) == 9


def test_the_indexes_and_triggers_are_the_per_profile_ones(tmp_path):
    _make_old(tmp_path)
    conn = Database(data_dir=str(tmp_path)).get_connection()
    sql = {r['name']: r['sql'] for r in conn.execute("SELECT name, sql FROM sqlite_master WHERE name LIKE '%listening%'")}
    assert 'profile_id, seq' in sql['idx_listening_progress_seq']
    assert 'profile_id, seq' in sql['idx_listening_statistics_seq']
    assert 'profile_id, seq' in sql['idx_listening_items_seq']
    assert 'podcast_id, episode_id' in sql['idx_listening_up_next_episode']
    assert len([n for n in sql if n.startswith('listening_totals_')]) == 7
    assert all('profile_id' in sql[n] for n in sql if n.startswith('listening_totals_'))
    assert not [n for n in sql if n.endswith('_new')]


def test_the_backup_opens_with_the_old_shape_and_the_same_rows(tmp_path):
    before = _make_old(tmp_path)
    Database(data_dir=str(tmp_path))
    files = _backups(tmp_path)
    assert len(files) == 1
    backup = sqlite3.connect(str(files[0]))
    backup.row_factory = sqlite3.Row
    try:
        cols = [r['name'] for r in backup.execute('PRAGMA table_info(listening_progress)')]
        assert 'profile_id' not in cols
        assert _snapshot(backup) == before
        assert backup.execute("SELECT value FROM settings WHERE key = 'listening_library_id'").fetchone()[0] == LIBRARY_ID
    finally:
        backup.close()


def test_running_again_changes_nothing_and_makes_no_second_backup(tmp_path):
    _make_old(tmp_path)
    db = Database(data_dir=str(tmp_path))
    after = _snapshot(db.get_connection())
    _reset()
    again = Database(data_dir=str(tmp_path))
    assert _snapshot(again.get_connection()) == after
    assert len(_backups(tmp_path)) == 1


def test_empty_tables_migrate(tmp_path):
    _make_old(tmp_path, populate=False)
    db = Database(data_dir=str(tmp_path))
    conn = db.get_connection()
    assert 'profile_id' in [r['name'] for r in conn.execute('PRAGMA table_info(listening_items)')]
    assert db.listening_item_totals(conn, profile_id=db.first_profile_id()) == (0, 0, 0)
    assert db.listening_library_id(conn, db.first_profile_id()) == LIBRARY_ID
    assert conn.execute("SELECT 1 FROM schema_migrations WHERE name = ?", (GATE,)).fetchone()


def test_a_fresh_database_has_the_new_shape_the_gate_and_no_backup(tmp_path):
    db = Database(data_dir=str(tmp_path))
    conn = db.get_connection()
    for table in TABLES:
        assert 'profile_id' in [r['name'] for r in conn.execute(f'PRAGMA table_info({table})')]
    assert conn.execute("SELECT 1 FROM schema_migrations WHERE name = ?", (GATE,)).fetchone()
    assert _backups(tmp_path) == []


def test_keys_lead_with_the_profile(tmp_path):
    conn = Database(data_dir=str(tmp_path)).get_connection()
    keys = {
        'listening_progress': ['profile_id', 'podcast_id', 'episode_id'],
        'listening_up_next': ['profile_id', 'position'],
        'listening_up_next_state': ['profile_id'],
        'listening_statistics': ['profile_id', 'device_id', 'day', 'slug'],
        'listening_items': ['profile_id', 'kind', 'id'],
        'listening_totals': ['profile_id'],
    }
    for table, expected in keys.items():
        pk = sorted(((r['pk'], r['name']) for r in conn.execute(f'PRAGMA table_info({table})') if r['pk']))
        assert [name for _, name in pk] == expected, table


def test_a_failed_copy_rolls_everything_back_and_a_later_run_succeeds(tmp_path, monkeypatch):
    before = _make_old(tmp_path)
    original = Database._copy_listening_table
    calls = []

    def failing(self, conn, table, profile_id):
        calls.append(table)
        if len(calls) == 3:
            raise RuntimeError('disk full')
        return original(self, conn, table, profile_id)

    monkeypatch.setattr(Database, '_copy_listening_table', failing)
    with pytest.raises(RuntimeError, match='disk full'):
        Database(data_dir=str(tmp_path))
    assert len(calls) == 3
    _reset()
    raw = sqlite3.connect(str(tmp_path / 'podcast.db'))
    raw.row_factory = sqlite3.Row
    assert 'profile_id' not in [r['name'] for r in raw.execute('PRAGMA table_info(listening_progress)')]
    assert _snapshot(raw) == before
    assert not [r[0] for r in raw.execute("SELECT name FROM sqlite_master WHERE name LIKE 'listening%_new'")]
    assert raw.execute("SELECT 1 FROM schema_migrations WHERE name = ?", (GATE,)).fetchone() is None
    assert raw.execute("SELECT value FROM settings WHERE key = 'listening_library_id'").fetchone()[0] == LIBRARY_ID
    assert len(_backups(tmp_path)) == 1
    raw.close()
    monkeypatch.undo()
    db = Database(data_dir=str(tmp_path))
    assert db.listening_item_totals(db.get_connection(), profile_id=db.first_profile_id())[2] == 3
    assert not [r[0] for r in db.get_connection().execute("SELECT name FROM sqlite_master WHERE name LIKE 'listening%_new'")]


class _ShortCopy:
    """A connection that copies only one row when a table is copied, so the row count check sees a real mismatch."""

    def __init__(self, conn, table):
        self._conn, self._table = conn, table

    def execute(self, sql, *args):
        if sql.startswith(f"INSERT INTO {self._table}_new"):
            sql += " LIMIT 1"
        return self._conn.execute(sql, *args)


def test_a_copy_that_loses_rows_fails_the_row_count_check_and_changes_nothing(tmp_path, monkeypatch):
    before = _make_old(tmp_path)
    original = Database._copy_listening_table

    def short(self, conn, table, profile_id):
        return original(self, _ShortCopy(conn, table) if table == 'listening_statistics' else conn, table, profile_id)

    monkeypatch.setattr(Database, '_copy_listening_table', short)
    with pytest.raises(RuntimeError, match=r'listening_statistics: copied 1 of 2 rows'):
        Database(data_dir=str(tmp_path))
    _reset()
    raw = sqlite3.connect(str(tmp_path / 'podcast.db'))
    raw.row_factory = sqlite3.Row
    assert 'profile_id' not in [r['name'] for r in raw.execute('PRAGMA table_info(listening_progress)')]
    assert _snapshot(raw) == before
    assert not [r[0] for r in raw.execute("SELECT name FROM sqlite_master WHERE name LIKE 'listening%_new'")]
    assert raw.execute("SELECT 1 FROM schema_migrations WHERE name = ?", (GATE,)).fetchone() is None
    raw.close()


def test_a_failed_backup_changes_nothing(tmp_path, monkeypatch):
    before = _make_old(tmp_path)

    def broken(db, path, *args, **kwargs):
        raise OSError('no space left on device')

    monkeypatch.setattr('database.schema.snapshot_database', broken)
    with pytest.raises(OSError, match='no space'):
        Database(data_dir=str(tmp_path))
    _reset()
    raw = sqlite3.connect(str(tmp_path / 'podcast.db'))
    raw.row_factory = sqlite3.Row
    assert _snapshot(raw) == before
    assert raw.execute("SELECT 1 FROM schema_migrations WHERE name = ?", (GATE,)).fetchone() is None
    raw.close()


def test_the_error_log_names_the_backup(tmp_path, monkeypatch, caplog):
    _make_old(tmp_path)

    def failing(self, conn, table, profile_id):
        raise RuntimeError('boom')

    monkeypatch.setattr(Database, '_copy_listening_table', failing)
    with caplog.at_level('ERROR'), pytest.raises(RuntimeError):
        Database(data_dir=str(tmp_path))
    assert str(_backups(tmp_path)[0]) in caplog.text


def test_leftover_new_tables_from_an_interrupted_attempt_are_replaced(tmp_path):
    before = _make_old(tmp_path)
    raw = sqlite3.connect(str(tmp_path / 'podcast.db'))
    raw.execute("CREATE TABLE listening_progress_new (junk TEXT)")
    raw.execute("CREATE TABLE listening_items_new (junk TEXT)")
    raw.execute("INSERT INTO listening_items_new VALUES ('stale')")
    raw.commit()
    raw.close()
    db = Database(data_dir=str(tmp_path))
    conn = db.get_connection()
    assert not [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE name LIKE 'listening%_new'")]
    for table in DATA_TABLES:
        assert _rows(conn, table, skip_profile=True) == _carried(before, table)


def test_missing_triggers_and_totals_are_repaired_per_profile(tmp_path):
    _make_old(tmp_path)
    db = Database(data_dir=str(tmp_path))
    first = db.first_profile_id()
    second = db.create_profile('second-user', 'Second')['id']
    with db.transaction(immediate=True) as conn:
        db.listening_apply_items(conn, [{'kind': 'k', 'id': 'i', 'value': '"x"', 'changedAt': NOW, 'deviceId': 'd'}],
                                 profile_id=second)
    conn = db.get_connection()
    conn.execute("DROP TRIGGER listening_totals_items_insert")
    conn.execute("DELETE FROM listening_totals")
    conn.commit()
    _reset()
    again = Database(data_dir=str(tmp_path))
    conn = again.get_connection()
    assert again.listening_item_totals(conn, profile_id=first)[2] == 3
    assert again.listening_item_totals(conn, profile_id=second) == (1, 3, 1)
    assert conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'listening_totals_items_insert'").fetchone()


def test_the_items_horizon_starts_at_the_old_shared_horizon_on_an_existing_database(tmp_path):
    db = Database(data_dir=str(tmp_path))
    conn = db.get_connection()
    conn.execute("UPDATE profiles SET listening_purged_seq = 7")
    conn.execute("ALTER TABLE profiles DROP COLUMN listening_items_purged_seq")
    conn.commit()
    _reset()
    conn = Database(data_dir=str(tmp_path)).get_connection()
    assert [tuple(r) for r in conn.execute(
        "SELECT listening_purged_seq, listening_items_purged_seq FROM profiles")] == [(7, 7)]


def _index_names(conn):
    return {r['name'] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'index'")}


def test_a_new_database_has_the_up_next_episode_index(tmp_path):
    _reset()
    assert 'idx_listening_up_next_episode' in _index_names(Database(data_dir=str(tmp_path)).get_connection())


def test_an_existing_database_without_the_up_next_episode_index_gets_it(tmp_path):
    _reset()
    db = Database(data_dir=str(tmp_path))
    db.get_connection().execute("DROP INDEX idx_listening_up_next_episode")
    db.get_connection().commit()
    _reset()
    assert 'idx_listening_up_next_episode' in _index_names(Database(data_dir=str(tmp_path)).get_connection())
