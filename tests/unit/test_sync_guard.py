"""Guard 1: database triggers keep local ad_patterns rows untouched while a community sync writes."""
import sqlite3
import threading

import pytest

from tests.community_apply import apply_catalog
from database import Database
from database.patterns import SYNC_GUARD_SQL, SYNC_GUARD_TRIGGER_NAMES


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


def _temp_triggers(conn):
    return {r[0] for r in conn.execute("SELECT name FROM sqlite_temp_master WHERE type = 'trigger'")}


def _persistent_triggers(conn):
    return {r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'trigger' AND name LIKE 'sync_guard%'")}


def test_no_guard_objects_are_persisted(db):
    conn = db.get_connection()
    assert _persistent_triggers(conn) == set() and _temp_triggers(conn) == set()
    with db.community_sync_guard():
        assert set(SYNC_GUARD_TRIGGER_NAMES) <= _temp_triggers(conn)
        assert _persistent_triggers(conn) == set()
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert 'sync_guard' not in tables


def test_guard_survives_ad_patterns_rebuild_of_the_schema(db):
    _local(db)
    conn = db.get_connection()
    db._rebuild_ad_patterns(conn)
    conn.commit()
    assert _persistent_triggers(conn) == set()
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


def test_guard_allows_synced_marker_on_protected_row(db):
    pid = _community(db, protected=1)
    conn = db.get_connection()
    with db.community_sync_guard():
        db.update_community_pattern(pid, community_synced_hash='h' * 64, community_synced_sponsor='Acme',
                                    community_synced_language='en')
        with pytest.raises(sqlite3.DatabaseError, match='protected pattern'):
            conn.execute("UPDATE ad_patterns SET text_template = 'x' WHERE id = ?", (pid,))
        conn.rollback()
    row = conn.execute('SELECT * FROM ad_patterns WHERE id = ?', (pid,)).fetchone()
    assert (row['community_synced_hash'], row['community_synced_sponsor'], row['community_synced_language']) == (
        'h' * 64, 'Acme', 'en')
    assert row['text_template'].endswith('community')


def test_full_sync_and_reconcile_pass_with_guard_on(db):
    local_id = _local(db)
    apply_catalog(db, {'manifest_version': 1, 'patterns': [_entry('c-1'), _entry('c-2', 'second')]})
    summary = apply_catalog(db, {'manifest_version': 2, 'patterns': [_entry('c-1', 'changed', 2)]})
    assert summary['deleted'] == 1 and summary['errors'] == 0
    conn = db.get_connection()
    assert conn.execute('SELECT text_template FROM ad_patterns WHERE id = ?', (local_id,)).fetchone()[0] == TEXT
    assert _temp_triggers(conn) == set()


def test_purge_runs_under_guard_and_spares_local(db):
    local_id = _local(db)
    _community(db)
    assert db.delete_all_community_patterns() == 1
    assert db.get_connection().execute('SELECT id FROM ad_patterns').fetchone()[0] == local_id


def test_guard_is_gone_after_exit_including_after_an_exception(db):
    pid = _local(db)
    conn = db.get_connection()
    with db.community_sync_guard():
        pass
    assert _temp_triggers(conn) == set()
    conn.execute("UPDATE ad_patterns SET text_template = 'x' WHERE id = ?", (pid,))
    conn.commit()
    with pytest.raises(RuntimeError):
        with db.community_sync_guard():
            conn.execute("UPDATE settings SET value = value WHERE key = 'nothing'")
            raise RuntimeError('boom')
    assert _temp_triggers(conn) == set() and not conn.in_transaction
    conn.execute("UPDATE ad_patterns SET text_template = 'y' WHERE id = ?", (pid,))
    conn.commit()


def test_guard_dropped_even_when_exit_finds_an_open_transaction(db):
    pid = _local(db)
    conn = db.get_connection()
    with db.community_sync_guard():
        conn.execute("UPDATE settings SET value = value WHERE key = 'nothing'")
    assert _temp_triggers(conn) == set()
    conn.rollback()
    conn.execute("UPDATE ad_patterns SET text_template = 'z' WHERE id = ?", (pid,))
    conn.commit()


def test_nested_guard_joins_the_outer_one(db):
    pid = _local(db)
    conn = db.get_connection()
    with db.community_sync_guard():
        with db.community_sync_guard():
            pass
        assert set(SYNC_GUARD_TRIGGER_NAMES) <= _temp_triggers(conn)
        with pytest.raises(sqlite3.DatabaseError, match='local pattern modified'):
            conn.execute("UPDATE ad_patterns SET text_template = 'x' WHERE id = ?", (pid,))
        conn.rollback()
    assert _temp_triggers(conn) == set()


def test_other_connection_is_not_blocked_while_a_guard_is_active(db):
    local_id = _local(db)
    other = sqlite3.connect(str(db.db_path), timeout=0.2)
    with db.community_sync_guard():
        other.execute("UPDATE ad_patterns SET text_template = 'edited' WHERE id = ?", (local_id,))
        other.commit()
    other.close()
    assert db.get_connection().execute(
        'SELECT text_template FROM ad_patterns WHERE id = ?', (local_id,)).fetchone()[0] == 'edited'


def test_other_thread_is_not_blocked_while_a_guard_is_active(db):
    local_id = _local(db)
    errors = []

    def edit():
        try:
            db.get_connection().execute("UPDATE ad_patterns SET text_template = 'edited' WHERE id = ?", (local_id,))
            db.get_connection().commit()
        except Exception as exc:
            errors.append(exc)

    with db.community_sync_guard():
        t = threading.Thread(target=edit)
        t.start()
        t.join()
    assert errors == []


def test_guard_dies_with_its_connection(db):
    pid = _local(db)
    conn = db.get_connection()
    with db.community_sync_guard():
        other = sqlite3.connect(str(db.db_path))
        assert _temp_triggers(other) == set()
        other.close()
        assert set(SYNC_GUARD_TRIGGER_NAMES) <= _temp_triggers(conn)
    fresh = sqlite3.connect(str(db.db_path))
    fresh.execute("UPDATE ad_patterns SET text_template = 'x' WHERE id = ?", (pid,))
    fresh.commit()
    fresh.close()


def test_sync_that_writes_a_local_row_is_refused(db, monkeypatch):
    local_id = _local(db)
    apply_catalog(db, {'manifest_version': 1, 'patterns': [_entry('c-1')]})
    real = db.update_ad_pattern
    real_community = db.update_community_pattern

    def buggy(pattern_id, **kwargs):
        real(local_id, **kwargs)
        return real_community(pattern_id, **kwargs)

    monkeypatch.setattr(db, 'update_community_pattern', buggy)
    summary = apply_catalog(db, {'manifest_version': 2, 'patterns': [_entry('c-1', 'changed text', 2)]})
    assert summary['errors'] == 1
    row = db.get_connection().execute('SELECT text_template, is_active FROM ad_patterns WHERE id = ?',
                                      (local_id,)).fetchone()
    assert row[0] == TEXT and row[1] == 1


def test_connection_carries_no_sync_state_and_writes_outside_a_guard_take_no_snapshot(db):
    from database import TracedConnection
    assert not [a for a in dir(TracedConnection) if a.startswith('_sync')]
    pid = _community(db)
    assert db.update_community_pattern(pid, is_active=0) is True
    assert db.list_community_snapshots() == []


def test_guard_refuses_an_open_transaction_and_keeps_its_writes(db):
    pid = _local(db)
    conn = db.get_connection()
    conn.execute("UPDATE ad_patterns SET text_template = 'pending' WHERE id = ?", (pid,))
    assert conn.in_transaction
    with pytest.raises(RuntimeError, match='open transaction'):
        with db.community_sync_guard():
            pass
    assert conn.in_transaction and _temp_triggers(conn) == set()
    conn.commit()
    assert db.get_ad_pattern_by_id(pid)['text_template'] == 'pending'


@pytest.mark.parametrize('value', [
    None, '', 'true', 'TRUE', ' true ', '\ttrue\n', '1', 'yes', 'on', 'false', '0', 'no', 'off', 'enabled', 'garbage'])
def test_kill_switch_sql_and_python_agree(db, value):
    _community(db)
    conn = db.get_connection()
    conn.execute("DELETE FROM settings WHERE key = 'community_patterns_matching_enabled'")
    if value is not None:
        conn.execute("INSERT INTO settings (key, value) VALUES ('community_patterns_matching_enabled', ?)", (value,))
    conn.commit()
    included = len(db.get_ad_patterns(active_only=False, for_matching=True)) == 1
    assert included == db.community_matching_enabled()


def test_guard_entry_heals_a_stale_temp_trigger(db):
    conn = db.get_connection()
    conn.execute(SYNC_GUARD_SQL[0])
    assert _temp_triggers(conn)
    with db.community_sync_guard():
        assert _temp_triggers(conn)
    assert _temp_triggers(conn) == set()


def _imported(db):
    return db.create_ad_pattern(scope='global', text_template=TEXT + ' imported', source='imported')


def test_imported_update_delete_insert_blocked_inside_guard(db):
    pid = _imported(db)
    conn = db.get_connection()
    with db.community_sync_guard():
        with pytest.raises(sqlite3.DatabaseError, match='local pattern modified'):
            conn.execute("UPDATE ad_patterns SET text_template = 'x' WHERE id = ?", (pid,))
        conn.rollback()
        with pytest.raises(sqlite3.DatabaseError, match='local pattern modified'):
            conn.execute('DELETE FROM ad_patterns WHERE id = ?', (pid,))
        conn.rollback()
        with pytest.raises(sqlite3.DatabaseError, match='local pattern inserted'):
            conn.execute("INSERT INTO ad_patterns (scope, text_template, source) VALUES ('global', 'y', 'imported')")
        conn.rollback()
    assert conn.execute('SELECT text_template FROM ad_patterns WHERE id = ?', (pid,)).fetchone()[0] == TEXT + ' imported'


def test_imported_changes_allowed_outside_guard(db):
    pid = _imported(db)
    conn = db.get_connection()
    conn.execute("UPDATE ad_patterns SET text_template = 'x' WHERE id = ?", (pid,))
    conn.execute("INSERT INTO ad_patterns (scope, text_template, source) VALUES ('global', 'y', 'imported')")
    conn.execute('DELETE FROM ad_patterns WHERE id = ?', (pid,))
    conn.commit()
    assert conn.execute('SELECT COUNT(*) FROM ad_patterns').fetchone()[0] == 1


def test_source_change_to_or_from_community_blocked_inside_guard(db):
    imported, community = _imported(db), _community(db)
    conn = db.get_connection()
    with db.community_sync_guard():
        for sql, pid in (("UPDATE ad_patterns SET source = 'community' WHERE id = ?", imported),
                         ("UPDATE ad_patterns SET source = 'imported' WHERE id = ?", community)):
            with pytest.raises(sqlite3.DatabaseError):
                conn.execute(sql, (pid,))
            conn.rollback()
