"""Migration for episode_details.transcript_source_url: added to an older schema, existing rows stay NULL."""
import sqlite3

import pytest

from tests.legacy_db import legacy_db_without_column, open_database


@pytest.fixture
def legacy_path(tmp_path):
    path = legacy_db_without_column(tmp_path, slug='f')
    conn = sqlite3.connect(path)
    conn.execute("ALTER TABLE episode_details DROP COLUMN transcript_source_url")
    conn.execute("INSERT INTO episode_details (episode_id, transcript_text) VALUES (1, 'kept text')")
    conn.commit()
    conn.close()
    return path


def _columns(db):
    return [r['name'] for r in db.get_connection().execute("PRAGMA table_info(episode_details)")]


def _row(db):
    return db.get_connection().execute(
        "SELECT transcript_text, transcript_source_url FROM episode_details WHERE episode_id = 1").fetchone()


def test_column_added_and_existing_row_kept(legacy_path):
    with open_database(legacy_path) as db:
        row = _row(db)
        assert 'transcript_source_url' in _columns(db)
        assert (row['transcript_text'], row['transcript_source_url']) == ('kept text', None)


def test_migration_twice_is_harmless(legacy_path):
    with open_database(legacy_path):
        pass
    with open_database(legacy_path) as db:
        assert _columns(db).count('transcript_source_url') == 1
        assert _row(db)['transcript_text'] == 'kept text'
