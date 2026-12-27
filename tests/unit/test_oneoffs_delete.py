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
    from api import get_status_service
    get_status_service().remove_feed_from_queue(SLUG)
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
    assert body['skippedEpisodes'] == [{'episodeId': busy, 'reason': 'Deleting when processing stops'}]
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


# ---- delete rules in the feed payload and the auto-finish when processing stops ----

def _feed_json(client, slug):
    return client.get(f'/api/v1/feeds/{slug}').get_json()


def test_feed_payload_carries_delete_rule_fields(client):
    _add_processed(client)
    _db().create_podcast('delete-rule-podcast', 'https://example.com/feed.xml', 'Example')
    _db().create_podcast('delete-rule-local', 'local://delete-rule-local', 'Example local', feed_type='local')
    try:
        oneoffs = _feed_json(client, SLUG)
        assert (oneoffs['ownsEpisodeRows'], oneoffs['bulkDeleteRemovesEpisodes']) == (True, True)
        local = _feed_json(client, 'delete-rule-local')
        assert (local['ownsEpisodeRows'], local['bulkDeleteRemovesEpisodes']) == (True, False)
        subscribed = _feed_json(client, 'delete-rule-podcast')
        assert (subscribed['ownsEpisodeRows'], subscribed['bulkDeleteRemovesEpisodes']) == (False, False)
        listed = {f['slug']: f for f in client.get('/api/v1/feeds').get_json()['feeds']}
        assert listed[SLUG]['bulkDeleteRemovesEpisodes'] is True
        assert listed['delete-rule-local']['ownsEpisodeRows'] is True
        assert listed['delete-rule-podcast']['ownsEpisodeRows'] is False
    finally:
        _db().delete_podcast('delete-rule-podcast')
        _db().delete_podcast('delete-rule-local')


def test_bulk_delete_branch_follows_the_predicate(client):
    episode_id = _add_processed(client)
    with patch('api.episodes.runs.bulk_delete_removes_episodes', return_value=False):
        assert _bulk_delete(client, SLUG, [episode_id]).status_code == 200
    assert _db().get_episode(SLUG, episode_id) is not None
    assert _bulk_delete(client, SLUG, [episode_id]).status_code == 200
    assert _db().get_episode(SLUG, episode_id) is None


def _end_marked_run(episode_id, *, cancel, slug=SLUG, clear_mark=False):
    """Run the worker wrapper for a marked episode whose process_episode ends or is cancelled."""
    from contextlib import nullcontext
    from main_app import processing
    from main_app.pipeline import finalize
    from processing_queue import ProcessingQueue
    queue = ProcessingQueue()
    run_id = queue.acquire(slug, episode_id)
    assert run_id
    _db().mark_episodes_for_deletion(slug, [episode_id], removes_row=True)

    def body(*args, **kwargs):
        if clear_mark:
            _db().clear_episode_deletion_requests(slug, [episode_id])
        if cancel:
            raise processing.ProcessingCancelled

    with (patch.object(processing, 'process_episode', side_effect=body),
          patch.object(processing, 'pattern_catalog_scope', return_value=nullcontext()),
          patch.object(finalize, '_start_run_log', return_value=None),
          patch.object(finalize, '_end_run_log'),
          patch.object(processing.status_service, 'complete_job')):
        processing._process_episode_background(
            slug, episode_id, 'https://example.com/a.mp3', 'Video', 'One-offs', None, None, run_id=run_id)


@pytest.mark.parametrize('cancel', [True, False])
def test_marked_oneoff_is_deleted_when_processing_stops(client, cancel):
    from api import get_storage
    episode_id = _add_processed(client)
    original = get_storage().get_original_path(SLUG, episode_id)
    original.parent.mkdir(parents=True, exist_ok=True)
    original.write_bytes(b'fake-audio')

    _end_marked_run(episode_id, cancel=cancel)

    assert _db().get_episode(SLUG, episode_id) is None
    assert not original.exists()


def test_marked_episode_on_subscribed_feed_is_not_deleted(client):
    _db().create_podcast('delete-rule-podcast', 'https://example.com/feed.xml', 'Example')
    try:
        _db().upsert_episode('delete-rule-podcast', 'a1b2c3d4e5f6', title='Ep', status='processed',
                             original_url='https://example.com/a.mp3')
        _end_marked_run('a1b2c3d4e5f6', cancel=False, slug='delete-rule-podcast')
        assert _db().get_episode('delete-rule-podcast', 'a1b2c3d4e5f6') is not None
    finally:
        _db().delete_podcast('delete-rule-podcast')


def test_episode_whose_mark_was_cleared_is_not_deleted(client):
    episode_id = _add_processed(client)
    _end_marked_run(episode_id, cancel=False, clear_mark=True)
    assert _db().get_episode(SLUG, episode_id) is not None


def test_requested_delete_hook_swallows_and_logs_errors(client, caplog):
    from api.episode_delete import complete_requested_delete
    from api import get_storage
    episode_id = _add_processed(client)
    _db().mark_episodes_for_deletion(SLUG, [episode_id], removes_row=True)
    with patch('api.episode_delete.finish_hard_delete', side_effect=RuntimeError('boom')):
        with caplog.at_level('ERROR'):
            assert complete_requested_delete(_db(), get_storage(), SLUG, episode_id) is False
    assert 'Could not complete the requested delete' in caplog.text
    assert _db().get_episode(SLUG, episode_id) is not None
    assert complete_requested_delete(_db(), get_storage(), SLUG, 'a1b2c3d4e5f6') is False


def test_sweep_finishes_marks_left_idle_and_skips_active(client):
    from api.episode_delete import sweep_requested_deletes
    from api import get_storage
    from processing_queue import ProcessingQueue
    idle = _add_processed(client, 'aaaaaaaaaaa')
    busy = _add_processed(client, 'bbbbbbbbbbb')
    queue = ProcessingQueue()
    run_id = queue.acquire(SLUG, busy)
    assert run_id
    _db().mark_episodes_for_deletion(SLUG, [idle, busy], removes_row=True)
    try:
        assert sweep_requested_deletes(_db(), get_storage()) == 1
    finally:
        queue.release(run_id, 'interrupted')
    assert _db().get_episode(SLUG, idle) is None
    assert _db().get_episode(SLUG, busy) is not None


def test_generic_bulk_delete_keeps_a_pending_hard_mark_on_a_busy_episode(client):
    _db().create_podcast('delete-rule-local', 'local://delete-rule-local', 'Local', feed_type='local')
    try:
        _db().upsert_episode('delete-rule-local', 'a1b2c3d4e5f6', title='Ep', status='failed')
        _db().mark_episodes_for_deletion('delete-rule-local', ['a1b2c3d4e5f6'], removes_row=True)
        resp = _bulk_delete(client, 'delete-rule-local', ['a1b2c3d4e5f6'])
        assert resp.status_code == 200, resp.get_json()
        episode = _db().get_episode('delete-rule-local', 'a1b2c3d4e5f6')
        assert episode is not None and episode['deletion_requested_at'] is not None
    finally:
        _db().delete_podcast('delete-rule-local')
