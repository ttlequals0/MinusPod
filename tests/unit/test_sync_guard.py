"""Guard 1: database triggers keep local ad_patterns rows untouched while a community sync writes."""
import sqlite3

import pytest

from community_sync import apply_manifest
from database import Database
from database.patterns import SYNC_GUARD_TRIGGER_NAMES


@pytest.fixture
def db(tmp_path):
    Database._instance = None  # type: ignore[attr-defined]
    instance = Database(data_dir=str(tmp_path))
    yield instance
    Database._instance = None  # type: ignore[attr-defined]


TEXT = 'visit acme dot com slash show for ten percent off your first order today only'


def _local(db, text=TEXT):
    return db.create_ad_pattern(scope='global', text_template=text, source='local')


def _community(db, cid='c-1', protected=0):
    return db.create_ad_pattern(scope='global', text_template=TEXT + ' community', source='community',
                                community_id=cid, protected_from_sync=protected)


def _entry(cid, text='community text', version=1):
    return {'community_id': cid, 'version': version, 'data': {
        'community_id': cid, 'version': version, 'scope': 'global', 'sponsor': 'Acme',
        'text_template': f'{text} for Acme dot com slash show promo SHOW save ten percent today extra body',
        'intro_variants': [], 'outro_variants': []}}


def _triggers(conn):
    return {r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'trigger' AND tbl_name = 'ad_patterns'")}


def test_triggers_exist_on_fresh_database(db):
    assert set(SYNC_GUARD_TRIGGER_NAMES) <= _triggers(db.get_connection())


def test_triggers_recreated_on_upgraded_database(db):
    conn = db.get_connection()
    for name in SYNC_GUARD_TRIGGER_NAMES:
        conn.execute(f'DROP TRIGGER {name}')
    conn.execute('DROP TABLE sync_guard')
    conn.commit()
    db._init_schema_inner()
    assert set(SYNC_GUARD_TRIGGER_NAMES) <= _triggers(conn)
    assert conn.execute('SELECT active FROM sync_guard').fetchone()[0] == 0


def test_triggers_survive_ad_patterns_rebuild(db):
    _local(db)
    conn = db.get_connection()
    db._rebuild_ad_patterns(conn)
    conn.commit()
    assert set(SYNC_GUARD_TRIGGER_NAMES) <= _triggers(conn)
    pid = conn.execute("SELECT id FROM ad_patterns").fetchone()[0]
    with db.community_sync_guard():
        with pytest.raises(sqlite3.DatabaseError, match='local pattern modified'):
            conn.execute('UPDATE ad_patterns SET is_active = 0 WHERE id = ?', (pid,))
        conn.rollback()


def test_local_update_delete_blocked_inside_guard_and_unchanged(db):
    pid = _local(db)
    conn = db.get_connection()
    with db.community_sync_guard():
        with pytest.raises(sqlite3.DatabaseError, match='local pattern modified'):
            conn.execute("UPDATE ad_patterns SET text_template = 'x' WHERE id = ?", (pid,))
        conn.rollback()
        with pytest.raises(sqlite3.DatabaseError, match='local pattern modified'):
            conn.execute('DELETE FROM ad_patterns WHERE id = ?', (pid,))
        conn.rollback()
    assert conn.execute('SELECT text_template FROM ad_patterns WHERE id = ?', (pid,)).fetchone()[0] == TEXT


def test_same_statements_work_outside_guard(db):
    pid = _local(db)
    conn = db.get_connection()
    conn.execute("UPDATE ad_patterns SET text_template = 'x' WHERE id = ?", (pid,))
    conn.execute('DELETE FROM ad_patterns WHERE id = ?', (pid,))
    conn.commit()
    assert conn.execute('SELECT COUNT(*) FROM ad_patterns').fetchone()[0] == 0


def test_source_change_and_local_insert_blocked_inside_guard(db):
    cid_row = _community(db)
    conn = db.get_connection()
    with db.community_sync_guard():
        with pytest.raises(sqlite3.DatabaseError, match='source changed'):
            conn.execute("UPDATE ad_patterns SET source = 'local' WHERE id = ?", (cid_row,))
        conn.rollback()
        with pytest.raises(sqlite3.DatabaseError, match='local pattern inserted'):
            conn.execute("INSERT INTO ad_patterns (scope, text_template, source) VALUES ('global', 'x', 'local')")
        conn.rollback()


def test_protected_content_blocked_but_disable_allowed(db):
    pid = _community(db, protected=1)
    conn = db.get_connection()
    with db.community_sync_guard():
        with pytest.raises(sqlite3.DatabaseError, match='protected pattern'):
            conn.execute("UPDATE ad_patterns SET text_template = 'x' WHERE id = ?", (pid,))
        conn.rollback()
        conn.execute("UPDATE ad_patterns SET is_active = 0, disabled_reason = 'category_filtered' WHERE id = ?", (pid,))
        conn.commit()
    assert conn.execute('SELECT is_active FROM ad_patterns WHERE id = ?', (pid,)).fetchone()[0] == 0


def test_full_sync_and_reconcile_pass_with_guard_on(db):
    local_id = _local(db)
    apply_manifest(db, {'manifest_version': 1, 'patterns': [_entry('c-1'), _entry('c-2', 'second')]})
    summary = apply_manifest(db, {'manifest_version': 2, 'patterns': [_entry('c-1', 'changed', 2)]})
    assert summary['deleted'] == 1 and summary['errors'] == 0
    conn = db.get_connection()
    assert conn.execute('SELECT text_template FROM ad_patterns WHERE id = ?', (local_id,)).fetchone()[0] == TEXT
    assert conn.execute('SELECT active FROM sync_guard').fetchone()[0] == 0
    assert not conn._sync_guard_armed and not conn._sync_guard_wanted


def test_purge_runs_under_guard_and_spares_local(db):
    local_id = _local(db)
    _community(db)
    assert db.delete_all_community_patterns() == 1
    assert db.get_connection().execute('SELECT id FROM ad_patterns').fetchone()[0] == local_id


def test_flag_cleared_on_exception_and_rolled_back(db):
    _local(db)
    conn = db.get_connection()
    with pytest.raises(RuntimeError):
        with db.community_sync_guard():
            conn.execute("UPDATE settings SET value = value WHERE key = 'nothing'")
            raise RuntimeError('boom')
    conn.rollback()
    assert conn.execute('SELECT active FROM sync_guard').fetchone()[0] == 0
    assert not conn._sync_guard_wanted and not conn._sync_guard_armed


def test_other_connection_not_blocked_while_sync_transaction_open(db, tmp_path):
    local_id = _local(db)
    other = sqlite3.connect(str(db.db_path), timeout=0.2)
    conn = db.get_connection()
    with db.community_sync_guard():
        conn.execute("UPDATE settings SET value = value WHERE key = 'nothing'")
        assert conn.execute('SELECT active FROM sync_guard').fetchone()[0] == 1
        assert other.execute('SELECT active FROM sync_guard').fetchone()[0] == 0
        # B sees the committed flag as 0; its edit is held only by the write lock, never by the trigger
        with pytest.raises(sqlite3.OperationalError, match='locked'):
            other.execute("UPDATE ad_patterns SET text_template = 'edited' WHERE id = ?", (local_id,))
        conn.commit()
    other.execute("UPDATE ad_patterns SET text_template = 'edited' WHERE id = ?", (local_id,))
    other.commit()
    other.close()
    assert conn.execute('SELECT text_template FROM ad_patterns WHERE id = ?', (local_id,)).fetchone()[0] == 'edited'


def test_crash_leaves_flag_zero(db):
    conn = db.get_connection()
    with db.community_sync_guard():
        conn.execute("UPDATE settings SET value = value WHERE key = 'nothing'")
        db.get_connection().rollback()
    other = sqlite3.connect(str(db.db_path))
    assert other.execute('SELECT active FROM sync_guard').fetchone()[0] == 0
    other.close()


def test_startup_clears_stuck_flag(db):
    conn = db.get_connection()
    conn.execute('UPDATE sync_guard SET active = 1')
    conn.commit()
    db._init_schema_inner()
    assert conn.execute('SELECT active FROM sync_guard').fetchone()[0] == 0


def test_sync_that_writes_a_local_row_is_refused(db, monkeypatch):
    local_id = _local(db)
    apply_manifest(db, {'manifest_version': 1, 'patterns': [_entry('c-1')]})
    real = db.update_ad_pattern
    real_community = db.update_community_pattern

    def buggy(pattern_id, **kwargs):
        real(local_id, **kwargs)
        return real_community(pattern_id, **kwargs)

    monkeypatch.setattr(db, 'update_community_pattern', buggy)
    summary = apply_manifest(db, {'manifest_version': 2, 'patterns': [_entry('c-1', 'changed text', 2)]})
    assert summary['errors'] == 1
    row = db.get_connection().execute('SELECT text_template, is_active FROM ad_patterns WHERE id = ?',
                                      (local_id,)).fetchone()
    assert row[0] == TEXT and row[1] == 1
