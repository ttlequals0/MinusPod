"""Migration for episodes.processed_mode: added to an older schema, existing rows stay NULL."""
import pytest

from tests.legacy_db import legacy_db_without_column, open_database


@pytest.fixture
def legacy_db(tmp_path):
    path = legacy_db_without_column(tmp_path, r"\n[^\n]*\n\s*processed_mode TEXT,\n", slug='f')
    with open_database(path) as db:
        yield db


def test_column_added_and_existing_row_kept(legacy_db):
    row = legacy_db.get_connection().execute(
        "SELECT title, status, processed_mode FROM episodes WHERE episode_id = 'ep-1'").fetchone()
    assert (row['title'], row['status'], row['processed_mode']) == ('Episode 1', 'processed', None)


def test_mode_is_writable_and_read_back(legacy_db):
    legacy_db.upsert_episode('f', 'ep-1', processed_mode='standard')
    assert legacy_db.get_episode('f', 'ep-1')['processed_mode'] == 'standard'
