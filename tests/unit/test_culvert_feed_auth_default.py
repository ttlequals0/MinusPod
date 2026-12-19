"""Authenticated feeds default: on for a new install, untouched on an existing one."""
import pytest

from database import Database
from tests.legacy_db import legacy_db_without_column, open_database

FEED_AUTH = 'feed_auth_enabled'


@pytest.fixture(autouse=True)
def _no_env_override(monkeypatch):
    monkeypatch.delenv('FEED_AUTH_ENABLED', raising=False)


def _fresh(tmp_path):
    Database._instance = None
    try:
        database = Database(data_dir=str(tmp_path))
        return database.get_setting(FEED_AUTH), database.get_setting_bool(FEED_AUTH, False)
    finally:
        Database._instance = None


def test_a_new_install_starts_with_authenticated_feeds_on(tmp_path):
    raw, enabled = _fresh(tmp_path)
    assert raw == 'true' and enabled


def test_a_new_install_still_follows_an_explicit_env_value(tmp_path, monkeypatch):
    monkeypatch.setenv('FEED_AUTH_ENABLED', 'false')
    assert _fresh(tmp_path) == ('false', False)


def test_the_new_install_default_survives_restarts(tmp_path):
    _fresh(tmp_path)
    assert _fresh(tmp_path)[1] is True


def test_the_registry_default_is_on(tmp_path):
    from database.settings import registry_default
    assert registry_default(FEED_AUTH) == 'true'


def test_an_existing_install_without_the_setting_stays_off(tmp_path):
    path = legacy_db_without_column(tmp_path)
    with open_database(path) as database:
        assert database.get_setting(FEED_AUTH) == 'false'
        assert not database.get_setting_bool(FEED_AUTH, False)
        assert database.get_setting_bool('feed_auth_enabled', True) is False


def test_an_existing_install_with_a_default_off_row_stays_off(tmp_path):
    path = legacy_db_without_column(tmp_path)
    import sqlite3
    conn = sqlite3.connect(path)
    conn.execute("INSERT INTO settings (key, value, is_default) VALUES (?, 'false', 1)", (FEED_AUTH,))
    conn.commit()
    conn.close()
    with open_database(path) as database:
        assert database.get_setting(FEED_AUTH) == 'false'
    with open_database(path) as database:  # and on the next start
        assert database.get_setting(FEED_AUTH) == 'false'


def test_an_existing_install_with_an_invalid_env_value_stays_off(tmp_path, monkeypatch):
    monkeypatch.setenv('FEED_AUTH_ENABLED', 'maybe')
    path = legacy_db_without_column(tmp_path)
    with open_database(path) as database:
        assert database.get_setting(FEED_AUTH) == 'false'


def test_an_existing_install_follows_a_valid_env_value_as_before(tmp_path, monkeypatch):
    monkeypatch.setenv('FEED_AUTH_ENABLED', 'true')
    path = legacy_db_without_column(tmp_path)
    with open_database(path) as database:
        assert database.get_setting(FEED_AUTH) == 'true'


def test_an_existing_install_that_turned_it_on_keeps_it_and_its_key(tmp_path):
    path = legacy_db_without_column(tmp_path)
    import sqlite3
    conn = sqlite3.connect(path)
    conn.execute("INSERT INTO settings (key, value, is_default) VALUES (?, 'true', 0)", (FEED_AUTH,))
    conn.execute("INSERT INTO settings (key, value, is_default) VALUES ('feed_auth_key', ?, 0)", ('a' * 64,))
    conn.commit()
    conn.close()
    with open_database(path) as database:
        assert database.get_setting(FEED_AUTH) == 'true'
        assert database.get_setting('feed_auth_key') == 'a' * 64
