"""The feeds list counts read a covering episodes index, on fresh and upgraded databases."""
from database import Database
from database.podcasts import _ALL_PODCASTS_SQL

INDEX = 'idx_episodes_feed_counts'


def _open(tmp_path):
    Database._instance = None  # type: ignore[attr-defined]
    return Database(data_dir=str(tmp_path))


def _index_columns(db):
    return [r['name'] for r in db.get_connection().execute(f'PRAGMA index_info({INDEX})')]


def _seed(db):
    db.create_podcast('example-podcast', 'https://example.com/feed.xml', 'The Daily Tech Show')
    db.create_podcast('other-podcast', 'https://example.com/other.xml', 'Other')
    for n in range(4):
        db.upsert_episode('example-podcast', f'ep{n}')
    db.upsert_episode('other-podcast', 'ep9')
    db.get_connection().execute("UPDATE episodes SET status = 'processed' WHERE episode_id IN ('ep0', 'ep1')")
    db.get_connection().execute("UPDATE episodes SET approval_pending_at = '2026-01-01T00:00:00Z' WHERE episode_id = 'ep1'")
    db.get_connection().commit()


def test_a_fresh_database_has_the_index(tmp_path):
    db = _open(tmp_path)
    try:
        assert _index_columns(db) == ['podcast_id', 'status', 'created_at', 'approval_pending_at']
    finally:
        Database._instance = None  # type: ignore[attr-defined]


def test_an_existing_database_gains_the_index_and_the_result_is_unchanged(tmp_path):
    db = _open(tmp_path)
    try:
        _seed(db)
        expected = db.get_all_podcasts()
        db.get_connection().execute(f'DROP INDEX {INDEX}')
        db.get_connection().commit()
        db.get_connection().close()
        db = _open(tmp_path)
        assert _index_columns(db) == ['podcast_id', 'status', 'created_at', 'approval_pending_at']
        assert db.get_all_podcasts() == expected
        assert {p['slug']: p['episode_count'] for p in expected} == {'example-podcast': 4, 'other-podcast': 1}
        assert next(p for p in expected if p['slug'] == 'example-podcast')['awaiting_approval_count'] == 1
    finally:
        Database._instance = None  # type: ignore[attr-defined]


def test_the_feeds_query_reads_the_covering_index(tmp_path):
    db = _open(tmp_path)
    try:
        plan = ' '.join(r['detail'] for r in db.get_connection().execute('EXPLAIN QUERY PLAN ' + _ALL_PODCASTS_SQL))
        assert f'COVERING INDEX {INDEX}' in plan
    finally:
        Database._instance = None  # type: ignore[attr-defined]
