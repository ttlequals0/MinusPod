import os
import sys
import tempfile
from unittest.mock import patch

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..', 'src'))
os.environ.setdefault('MINUSPOD_DATA_DIR', tempfile.mkdtemp(prefix='oneoffs-delete-test-'))

from tests.unit.test_oneoffs_api import SLUG, _add, _authed, _csrf, _db, _lookup

CHANNEL_SLUG = 'example-channel-feed'


@pytest.fixture
def client(app_client):
    from api import limiter
    limiter.reset()
    _db().delete_podcast(SLUG)
    _db().set_setting('youtube_enabled', 'true', is_default=False)
    _authed(app_client)
    yield app_client
    _db().delete_podcast(SLUG)
    limiter.reset()


@pytest.fixture(autouse=True)
def _align_main_app_singletons(app_client):
    import main_app.feeds as mf
    import local_feed_builder as lfb
    from api import get_database, get_storage
    db, storage = get_database(), get_storage()
    orig = (mf.db, mf.storage, lfb.db, lfb.storage)
    mf.db, mf.storage = db, storage
    lfb.db, lfb.storage = db, storage
    yield
    mf.db, mf.storage, lfb.db, lfb.storage = orig


def _rss():
    from api import get_storage
    return get_storage().get_rss(SLUG) or ''


def _add_processed(client, video_id='aaaaaaaaaaa'):
    with _lookup(video_id):
        body = _add(client, f'https://youtu.be/{video_id}').get_json()
    episode_id = body['episode']['id']
    _db().upsert_episode(SLUG, episode_id, status='processed', processed_file=f'{episode_id}.mp3',
                         processed_at='2026-01-02T00:00:00Z')
    return episode_id


def _delete(client, slug, episode_id):
    return client.delete(f'/api/v1/feeds/{slug}/episodes/{episode_id}', headers=_csrf(client))


def _queue_rows(episode_id):
    podcast = _db().get_podcast_by_slug(SLUG)
    return _db().get_connection().execute(
        'SELECT COUNT(*) FROM auto_process_queue WHERE podcast_id = ? AND episode_id = ?',
        (podcast['id'], episode_id)).fetchone()[0]


def test_delete_oneoff_removes_row_and_files(client):
    from api import get_storage
    episode_id = _add_processed(client)
    original = get_storage().get_original_path(SLUG, episode_id)
    original.parent.mkdir(parents=True, exist_ok=True)
    original.write_bytes(b'fake-audio')
    from youtube.feed import rebuild_youtube_feed
    assert rebuild_youtube_feed(SLUG)
    assert episode_id in _rss()

    resp = _delete(client, SLUG, episode_id)

    assert resp.status_code == 200, resp.get_json()
    assert resp.get_json()['deleted'] == 1
    assert _db().get_episode(SLUG, episode_id) is None
    assert not original.exists()
    assert episode_id not in _rss()


def test_delete_drops_the_queue_row(client):
    episode_id = _add_processed(client)
    podcast = _db().get_podcast_by_slug(SLUG)
    conn = _db().get_connection()
    conn.execute('INSERT INTO auto_process_queue (podcast_id, episode_id, original_url, title) '
                 'VALUES (?, ?, ?, ?)', (podcast['id'], episode_id, 'https://example.com/a', 'Video'))
    conn.commit()
    assert _queue_rows(episode_id) == 1

    assert _delete(client, SLUG, episode_id).status_code == 200
    assert _queue_rows(episode_id) == 0


def test_delete_on_channel_feed_still_400(client):
    _db().create_podcast(CHANNEL_SLUG, 'youtube://channel/UCaaaaaaaaaaaaaaaaaaaaaa', 'Example Channel',
                         feed_type='youtube')
    try:
        _db().upsert_episode(CHANNEL_SLUG, 'a1b2c3d4e5f6', title='Video', status='discovered',
                             original_url='https://www.youtube.com/watch?v=aaaaaaaaaaa')
        resp = _delete(client, CHANNEL_SLUG, 'a1b2c3d4e5f6')
        assert resp.status_code == 400
        assert resp.get_json()['error'] == 'This endpoint is only available for local feeds and the one-offs feed'
        assert _db().get_episode(CHANNEL_SLUG, 'a1b2c3d4e5f6') is not None
    finally:
        _db().delete_podcast(CHANNEL_SLUG)


def test_delete_while_processing_returns_202(client):
    episode_id = _add_processed(client)
    from processing_queue import ProcessingQueue
    queue = ProcessingQueue()
    run_id = queue.acquire(SLUG, episode_id)
    assert run_id
    try:
        with patch('api.local_episodes.wait_for_cancellation', return_value=False):
            resp = _delete(client, SLUG, episode_id)
    finally:
        queue.release(run_id, 'interrupted')

    assert resp.status_code == 202
    assert _db().get_episode(SLUG, episode_id)['deletion_requested_at'] is not None


def test_deleted_then_readded_is_new(client):
    from youtube.watch import queue_for_processing
    episode_id = _add_processed(client)
    podcast = _db().get_podcast_row(SLUG)
    stale = _db().get_episode(SLUG, episode_id)
    assert _delete(client, SLUG, episode_id).status_code == 200
    with _lookup():
        resp = _add(client)
    assert resp.status_code == 201, resp.get_json()
    assert resp.get_json()['created'] is True
    assert resp.get_json()['episode']['id'] == episode_id
    queue_for_processing(_db(), stale, podcast)
    assert _queue_rows(episode_id) == 0
    queue_for_processing(_db(), _db().get_episode(SLUG, episode_id), podcast)
    assert _queue_rows(episode_id) == 1


def _bulk_delete(client, slug, ids):
    return client.post(f'/api/v1/feeds/{slug}/episodes/bulk',
                       json={'episodeIds': ids, 'action': 'delete'}, headers=_csrf(client))


def test_bulk_delete_removes_oneoff_rows_and_skips_unknown(client):
    first = _add_processed(client, 'aaaaaaaaaaa')
    second = _add_processed(client, 'bbbbbbbbbbb')
    resp = _bulk_delete(client, SLUG, [first, second, 'a1b2c3d4e5f6'])
    body = resp.get_json()
    assert resp.status_code == 200, body
    assert body['queued'] == 2
    assert body['skipped'] == 1
    assert body['errors'] == []
    assert _db().get_episode(SLUG, first) is None
    assert _db().get_episode(SLUG, second) is None


def test_bulk_delete_skips_processing_oneoff(client):
    busy = _add_processed(client, 'aaaaaaaaaaa')
    idle = _add_processed(client, 'bbbbbbbbbbb')
    from processing_queue import ProcessingQueue
    queue = ProcessingQueue()
    run_id = queue.acquire(SLUG, busy)
    assert run_id
    try:
        resp = _bulk_delete(client, SLUG, [busy, idle])
    finally:
        queue.release(run_id, 'interrupted')
    body = resp.get_json()
    assert resp.status_code == 200, body
    assert body['queued'] == 1
    assert body['skipped'] == 1
    assert body['skippedEpisodes'] == [{'episodeId': busy, 'reason': 'Already processing'}]
    assert _db().get_episode(SLUG, busy) is not None
    assert _db().get_episode(SLUG, idle) is None


def test_bulk_delete_failure_clears_marks_but_keeps_busy_mark(client):
    busy = _add_processed(client, 'aaaaaaaaaaa')
    idle = _add_processed(client, 'bbbbbbbbbbb')
    from processing_queue import ProcessingQueue
    queue = ProcessingQueue()
    run_id = queue.acquire(SLUG, busy)
    assert run_id
    try:
        with patch.object(type(_db()), 'delete_episode_rows', side_effect=RuntimeError('boom')):
            resp = _bulk_delete(client, SLUG, [busy, idle])
    finally:
        queue.release(run_id, 'interrupted')
    body = resp.get_json()
    assert resp.status_code == 200, body
    assert body['errors'] == ['bulk delete failed']
    assert _db().get_episode(SLUG, idle)['deletion_requested_at'] is None
    assert _db().get_episode(SLUG, busy)['deletion_requested_at'] is not None
