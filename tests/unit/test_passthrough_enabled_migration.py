"""Migration for episodes.passthrough_enabled (#746): the column is added to a pre-#746 schema with no data loss."""
import pytest

from database.schema.tables import TABLE_DDL
from tests.legacy_db import legacy_db_without_column, open_database


@pytest.fixture
def legacy_db_path(tmp_path):
    return legacy_db_without_column(
        tmp_path, r"\n\s*-- Per-episode pass-through override, issue #746\.\n\s*passthrough_enabled INTEGER,\n")


@pytest.fixture
def legacy_db(legacy_db_path):
    with open_database(legacy_db_path) as db:
        yield db


def _column_info(conn, table, column):
    for row in conn.execute(f"PRAGMA table_info({table})"):
        if row['name'] == column:
            return row
    return None


def test_column_added_and_existing_row_preserved(legacy_db):
    conn = legacy_db.get_connection()

    col = _column_info(conn, 'episodes', 'passthrough_enabled')
    assert col is not None
    assert col['notnull'] == 0  # nullable, no forced default

    row = conn.execute(
        "SELECT episode_id, title, status, passthrough_enabled "
        "FROM episodes WHERE episode_id = 'ep-1'"
    ).fetchone()
    assert row['title'] == 'Episode 1'
    assert row['status'] == 'processed'
    assert row['passthrough_enabled'] is None


def test_migration_is_idempotent_on_second_init(legacy_db_path):
    from database import Database

    Database._instance = None
    db = Database(data_dir=str(legacy_db_path.parent))
    db.set_episodes_passthrough('migration-feed', ['ep-1'], True)
    Database._instance = None

    db2 = Database(data_dir=str(legacy_db_path.parent))
    conn = db2.get_connection()
    row = conn.execute(
        "SELECT passthrough_enabled FROM episodes WHERE episode_id = 'ep-1'"
    ).fetchone()
    assert row['passthrough_enabled'] == 1
    Database._instance = None


def test_fresh_database_has_column():
    """A brand-new DB (SCHEMA_SQL path, not the migration loop) also has
    the column, via the CREATE TABLE DDL in tables.py."""
    assert 'passthrough_enabled' in TABLE_DDL['episodes']
