"""The ad reviewer is on for new installs; an existing install keeps its effective value."""
import sqlite3

import pytest

from tests.app_bootstrap import bootstrap

bootstrap('enable_ad_review_default_')

from database import Database  # noqa: E402
from database.settings import SETTINGS_REGISTRY, registry_default  # noqa: E402
from main_app.pipeline import review  # noqa: E402

GATE = 'enable_ad_review_default_on_v1'


def _open(path):
    Database._instance = None
    return Database(data_dir=str(path))


def _row(path, key='enable_ad_review'):
    conn = sqlite3.connect(str(path / 'podcast.db'))
    try:
        return conn.execute("SELECT value, is_default FROM settings WHERE key = ?", (key,)).fetchone()
    finally:
        conn.close()


def _rewind(path, row):
    """Put the file back to its pre-upgrade state: no gate, and `row` as the stored reviewer setting."""
    conn = sqlite3.connect(str(path / 'podcast.db'))
    conn.execute("DELETE FROM schema_migrations WHERE name = ?", (GATE,))
    conn.execute("DELETE FROM settings WHERE key = 'enable_ad_review'")
    if row is not None:
        conn.execute("INSERT INTO settings (key, value, is_default) VALUES ('enable_ad_review', ?, ?)", row)
    conn.commit()
    conn.close()


@pytest.fixture(autouse=True)
def _reset_singleton():
    yield
    Database._instance = None


def test_registry_default_is_on():
    assert registry_default('enable_ad_review') == 'true'
    assert SETTINGS_REGISTRY['enable_ad_review'].resettable is False


def test_fresh_database_has_the_reviewer_on_as_a_default_row(tmp_path):
    db = _open(tmp_path)
    assert db.get_setting('enable_ad_review') == 'true'
    assert review._ad_review_enabled(db) is True
    assert tuple(_row(tmp_path)) == ('true', 1)
    assert GATE in {r[0] for r in db.get_connection().execute("SELECT name FROM schema_migrations")}


@pytest.mark.parametrize('seeded', [None, ('false', 1)])
def test_existing_database_without_a_stored_value_stays_off(tmp_path, seeded):
    _open(tmp_path)
    _rewind(tmp_path, seeded)
    db = _open(tmp_path)
    assert db.get_setting('enable_ad_review') == 'false'
    assert review._ad_review_enabled(db) is False
    assert tuple(_row(tmp_path)) == ('false', 0)


@pytest.mark.parametrize('stored', [('true', 0), ('false', 0)])
def test_existing_stored_value_is_unchanged(tmp_path, stored):
    _open(tmp_path)
    _rewind(tmp_path, stored)
    db = _open(tmp_path)
    assert tuple(_row(tmp_path)) == stored
    assert review._ad_review_enabled(db) is (stored[0] == 'true')


def test_a_seeded_true_row_on_an_existing_database_is_kept_and_marked_stored(tmp_path):
    _open(tmp_path)
    _rewind(tmp_path, ('true', 1))
    _open(tmp_path)
    assert tuple(_row(tmp_path)) == ('true', 0)


def test_step_is_idempotent_and_never_overwrites_a_later_change(tmp_path):
    _open(tmp_path)
    _rewind(tmp_path, None)
    db = _open(tmp_path)
    db.set_setting('enable_ad_review', 'true', is_default=False)
    db = _open(tmp_path)
    db = _open(tmp_path)
    assert tuple(_row(tmp_path)) == ('true', 0)


def test_missing_row_reads_as_the_registry_default(tmp_path):
    db = _open(tmp_path)
    conn = db.get_connection()
    conn.execute("DELETE FROM settings WHERE key = 'enable_ad_review'")
    conn.commit()
    assert review._ad_review_enabled(db) is True


def test_reset_does_not_touch_the_reviewer_switch(tmp_path):
    db = _open(tmp_path)
    db.set_setting('enable_ad_review', 'false', is_default=False)
    assert db.reset_setting('enable_ad_review') is False
    assert db.get_setting('enable_ad_review') == 'false'
