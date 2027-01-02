"""get_setting serves repeat reads inside one request and never across requests or outside one."""
import sqlite3
import threading

from tests.app_bootstrap import bootstrap

bootstrap('request_settings_cache_')

import database  # noqa: E402
from main_app import app  # noqa: E402

KEY = 'request_cache_probe'


def _statements(db, work):
    seen = []
    conn = db.get_connection()
    conn.set_trace_callback(seen.append)
    try:
        work()
    finally:
        conn.set_trace_callback(None)
    return [s for s in seen if 'FROM settings' in s]


def test_a_repeat_read_in_a_request_is_one_query_and_a_write_drops_it():
    db = database.Database()
    db.set_setting(KEY, 'one')
    with app.test_request_context():
        assert len(_statements(db, lambda: [db.get_setting(KEY) for _ in range(3)])) == 1
        db.set_setting(KEY, 'two')
        assert db.get_setting(KEY) == 'two'


def test_a_raw_write_on_the_connection_drops_the_cache_too():
    db = database.Database()
    db.set_setting(KEY, 'one')
    with app.test_request_context():
        assert db.get_setting(KEY) == 'one'
        conn = db.get_connection()
        conn.execute("DELETE FROM settings WHERE key = ?", (KEY,))
        conn.commit()
        assert db.get_setting(KEY) is None


def test_nothing_is_cached_outside_a_request_or_across_requests():
    db = database.Database()
    db.set_setting(KEY, 'one')
    assert len(_statements(db, lambda: [db.get_setting(KEY) for _ in range(2)])) == 2
    with app.test_request_context():
        assert db.get_setting(KEY) == 'one'
    db.set_setting(KEY, 'two')
    with app.test_request_context():
        assert db.get_setting(KEY) == 'two'


def test_a_write_on_another_connection_is_read_fresh_in_the_same_request():
    db = database.Database()
    db.set_setting(KEY, 'one')
    with app.test_request_context():
        assert db.get_setting(KEY) == 'one'
        other = database.Database()
        other.set_setting(KEY, 'two')
        assert db.get_setting(KEY) == 'two'
        other.get_connection().execute("DELETE FROM settings WHERE key = ?", (KEY,))
        other.get_connection().commit()
        assert db.get_setting(KEY) is None


def test_a_write_on_another_thread_is_read_fresh_in_the_same_request():
    db = database.Database()
    db.set_setting(KEY, 'one')
    with app.test_request_context():
        assert db.get_setting(KEY) == 'one'
        worker = threading.Thread(target=lambda: database.Database().set_setting(KEY, 'two'))
        worker.start()
        worker.join()
        assert db.get_setting(KEY) == 'two'


def test_a_write_from_another_process_is_stale_for_one_second_then_fresh(monkeypatch):
    db = database.Database()
    db.set_setting(KEY, 'one')
    clock = [1000.0]
    monkeypatch.setattr('database.settings.time.monotonic', lambda: clock[0])
    with app.test_request_context():
        assert db.get_setting(KEY) == 'one'
        # A bare sqlite3 connection does not touch the process write counter.
        raw = sqlite3.connect(str(db.db_path))
        raw.execute("UPDATE settings SET value = 'two' WHERE key = ?", (KEY,))
        raw.commit()
        raw.close()
        clock[0] += 0.5
        assert db.get_setting(KEY) == 'one'
        clock[0] += 0.5
        assert db.get_setting(KEY) == 'two'
