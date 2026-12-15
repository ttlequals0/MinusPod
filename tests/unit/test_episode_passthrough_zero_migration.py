"""One-shot: episodes.passthrough_enabled 0 (an old unflag) becomes NULL (inherit); 1 and NULL are untouched."""
from tests.legacy_db import legacy_db_without_column, open_database

SLUG = 'migration-feed'


def _flags(db):
    return {r['episode_id']: r['passthrough_enabled'] for r in db.get_connection().execute(
        "SELECT episode_id, passthrough_enabled FROM episodes")}


def _seed(path, values):
    import sqlite3
    conn = sqlite3.connect(path)
    for episode_id, value in values.items():
        conn.execute("UPDATE episodes SET passthrough_enabled = ? WHERE episode_id = ?", (value, episode_id))
    conn.commit()
    conn.close()


def test_zero_becomes_null_once(tmp_path):
    path = legacy_db_without_column(tmp_path, episode_ids=('zero', 'one', 'null'))
    _seed(path, {'zero': 0, 'one': 1, 'null': None})
    with open_database(path) as db:
        assert _flags(db) == {'zero': None, 'one': 1, 'null': None}
        gate = db.get_connection().execute(
            "SELECT 1 FROM schema_migrations WHERE name = 'episode_passthrough_zero_to_null_v1'").fetchone()
        assert gate is not None
        db.get_connection().execute("UPDATE episodes SET passthrough_enabled = 0 WHERE episode_id = 'zero'")
        db.get_connection().commit()
    with open_database(path) as db:
        assert _flags(db)['zero'] == 0  # a 0 written after the migration means "force processing"
