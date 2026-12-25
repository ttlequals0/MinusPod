"""One-offs groundwork: author and title_prefix_author columns, pending-recut index, feed predicate."""
from tests.app_bootstrap import bootstrap

bootstrap('oneoffs_schema_test_')

import database  # noqa: E402
from database.podcasts import ONEOFF_KIND, ONEOFFS_SLUG, is_oneoffs_feed  # noqa: E402

db = database.Database()


def _cols(table):
    conn = db.get_connection()
    return {r['name'] for r in conn.execute(f'PRAGMA table_info({table})')}


def _index_names():
    conn = db.get_connection()
    return {r['name'] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'index'")}


def _episode(ep_id, **extra):
    return {
        'id': ep_id, 'title': f'Episode {ep_id}', 'published': '2026-01-01T00:00:00Z',
        'url': f'https://example.com/{ep_id}.mp3', **extra,
    }


def _author(slug, ep_id):
    conn = db.get_connection()
    return conn.execute(
        'SELECT e.author FROM episodes e JOIN podcasts p ON p.id = e.podcast_id '
        'WHERE p.slug = ? AND e.episode_id = ?', (slug, ep_id)).fetchone()['author']


def test_fresh_db_has_columns_and_index():
    assert 'author' in _cols('episodes')
    assert 'title_prefix_author' in _cols('podcasts')
    assert 'idx_episodes_pending_recut' in _index_names()


def test_migrated_db_gains_columns_and_index():
    db.create_podcast('oneoffs-migrate', 'https://example.com/m.xml', 'Migrate')
    db.upsert_episode('oneoffs-migrate', 'a1b2c3d4e5f6', original_url='https://example.com/m.mp3',
                      title='Keep me', status='processed')
    conn = db.get_connection()
    conn.execute('DROP INDEX idx_episodes_pending_recut')
    conn.execute('ALTER TABLE episodes DROP COLUMN author')
    conn.execute('ALTER TABLE podcasts DROP COLUMN title_prefix_author')
    conn.commit()
    assert 'author' not in _cols('episodes')

    db._run_schema_migrations()

    assert 'author' in _cols('episodes')
    assert 'title_prefix_author' in _cols('podcasts')
    assert 'idx_episodes_pending_recut' in _index_names()
    row = db.get_episode('oneoffs-migrate', 'a1b2c3d4e5f6')
    assert row['title'] == 'Keep me' and row['status'] == 'processed'


def test_pending_recut_query_uses_index():
    conn = db.get_connection()
    plan = ' '.join(r['detail'] for r in conn.execute(
        'EXPLAIN QUERY PLAN SELECT episode_id FROM episodes '
        'WHERE pending_recut_at IS NOT NULL ORDER BY pending_recut_at'))
    assert 'idx_episodes_pending_recut' in plan


def test_upsert_writes_author_when_present():
    db.create_podcast('oneoffs-author', 'https://example.com/a.xml', 'Author')
    db.bulk_upsert_discovered_episodes('oneoffs-author', [_episode('aaaaaaaaaaa', author='Example Channel')])
    assert _author('oneoffs-author', 'aaaaaaaaaaa') == 'Example Channel'


def test_upsert_without_author_leaves_null_and_keeps_existing():
    db.create_podcast('oneoffs-keep', 'https://example.com/k.xml', 'Keep')
    db.bulk_upsert_discovered_episodes('oneoffs-keep', [_episode('bbbbbbbbbbb')])
    assert _author('oneoffs-keep', 'bbbbbbbbbbb') is None
    db.bulk_upsert_discovered_episodes('oneoffs-keep', [_episode('ccccccccccc', author='Example Channel')])
    db.bulk_upsert_discovered_episodes('oneoffs-keep', [_episode('ccccccccccc')])
    assert _author('oneoffs-keep', 'ccccccccccc') == 'Example Channel'


def test_is_oneoffs_feed():
    assert ONEOFFS_SLUG == 'one-offs' and ONEOFF_KIND == 'oneoff'
    assert is_oneoffs_feed({'feed_type': 'youtube', 'youtube_source_kind': 'oneoff'})
    assert not is_oneoffs_feed({'feed_type': 'youtube', 'youtube_source_kind': 'channel'})
    assert not is_oneoffs_feed({'feed_type': 'subscribed', 'youtube_source_kind': 'oneoff'})
    assert not is_oneoffs_feed(None)


def _artwork(slug, ep_id):
    conn = db.get_connection()
    return conn.execute(
        'SELECT e.artwork_url FROM episodes e JOIN podcasts p ON p.id = e.podcast_id '
        'WHERE p.slug = ? AND e.episode_id = ?', (slug, ep_id)).fetchone()['artwork_url']


def test_backfill_fills_empty_oneoff_artwork_and_keeps_the_rest():
    conn = db.get_connection()
    try:
        db.create_podcast('oneoffs-art', 'https://example.com/oa.xml', 'Art')
        db.create_podcast('oneoffs-art-chan', 'https://example.com/oc.xml', 'Chan')
        conn.execute("UPDATE podcasts SET feed_type = 'youtube', youtube_source_kind = ? WHERE slug = 'oneoffs-art'",
                     (ONEOFF_KIND,))
        conn.execute("UPDATE podcasts SET feed_type = 'youtube', youtube_source_kind = 'channel' "
                     "WHERE slug = 'oneoffs-art-chan'")
        conn.commit()
        keep = 'https://i.ytimg.com/vi/ccccccccccc/maxresdefault.jpg'
        db.bulk_upsert_discovered_episodes('oneoffs-art', [
            _episode('a1', video_id='aaaaaaaaaaa'), _episode('a2', video_id='bbbbbbbbbbb', artwork_url=keep)])
        db.bulk_upsert_discovered_episodes('oneoffs-art-chan', [_episode('c1', video_id='ddddddddddd')])
        conn.execute("DELETE FROM schema_migrations WHERE name = 'oneoffs_artwork_backfill'")
        conn.commit()

        db._run_schema_migrations()

        assert _artwork('oneoffs-art', 'a1') == 'https://i.ytimg.com/vi/aaaaaaaaaaa/hqdefault.jpg'
        assert _artwork('oneoffs-art', 'a2') == keep
        assert not _artwork('oneoffs-art-chan', 'c1')
        conn.execute("UPDATE episodes SET artwork_url = NULL WHERE episode_id = 'a1'")
        conn.commit()
        db._run_schema_migrations()
        assert _artwork('oneoffs-art', 'a1') is None
    finally:
        db.delete_podcast('oneoffs-art')
        db.delete_podcast('oneoffs-art-chan')
