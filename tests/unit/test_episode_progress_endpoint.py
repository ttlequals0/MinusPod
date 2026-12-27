"""GET /feeds/{slug}/episodes/{episode_id}/progress: one episode's live state."""
import os
import sys
import tempfile
from unittest.mock import patch

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..', 'src'))
os.environ.setdefault('MINUSPOD_DATA_DIR',
                      tempfile.mkdtemp(prefix='episode-progress-endpoint-test-'))

SLUG = 'progress-endpoint-feed'


@pytest.fixture
def seeded_feed(app_client, tmp_path, monkeypatch):
    from api import get_database, get_status_service
    db = get_database()
    db.create_podcast(SLUG, 'https://example.com/feed.xml', 'Progress Pod')
    monkeypatch.setattr(get_status_service(), 'status_file',
                        str(tmp_path / 'processing_status.json'))
    yield {'db': db, 'podcast_id': db.get_podcast_by_slug(SLUG)['id']}
    db.delete_podcast(SLUG)


def _episode(db, episode_id, status='discovered'):
    db.upsert_episode(SLUG, episode_id, title=f'Episode {episode_id}', status=status,
                      original_url=f'https://example.com/{episode_id}.mp3')


def _queue_row(db, podcast_id, episode_id, priority=0, minutes_ago=0):
    conn = db.get_connection()
    conn.execute(
        """INSERT INTO auto_process_queue
           (podcast_id, episode_id, original_url, title, status, priority, created_at)
           VALUES (?, ?, ?, ?, 'pending', ?, datetime('now', ?))""",
        (podcast_id, episode_id, f'https://example.com/{episode_id}.mp3',
         f'Episode {episode_id}', priority, f'-{minutes_ago} minutes'))
    conn.commit()


def _authed(client):
    with client.session_transaction() as sess:
        sess['authenticated'] = True
    client.get('/api/v1/auth/status')


def _progress(client, episode_id, slug=SLUG):
    return client.get(f'/api/v1/feeds/{slug}/episodes/{episode_id}/progress')


def test_idle_episode_reports_nulls(app_client, seeded_feed):
    _episode(seeded_feed['db'], 'a1b2c3d4e5f6', status='processed')
    _authed(app_client)

    resp = _progress(app_client, 'a1b2c3d4e5f6')

    assert resp.status_code == 200
    assert resp.get_json() == {
        'slug': SLUG, 'episodeId': 'a1b2c3d4e5f6', 'state': 'idle', 'stage': None,
        'progress': None, 'startedAt': None, 'elapsed': None, 'stageDetail': None,
        'queuePosition': None, 'queueTotal': None, 'priority': None,
        'episodeStatus': 'processed', 'stream': None,
    }


def test_processing_episode_reports_job_fields(app_client, seeded_feed):
    from api import get_status_service
    _episode(seeded_feed['db'], 'a1b2c3d4e5f6', status='processing')
    svc = get_status_service()
    svc.start_job(SLUG, 'a1b2c3d4e5f6', 'Episode', 'Progress Pod')
    svc.update_job_stage(SLUG, 'a1b2c3d4e5f6', 'transcribing', progress=40.0)
    svc.update_job_stage_detail(SLUG, 'a1b2c3d4e5f6', 30, 120, 'seconds')
    _authed(app_client)

    body = _progress(app_client, 'a1b2c3d4e5f6').get_json()

    assert body['state'] == 'processing'
    assert body['stage'] == 'transcribing'
    assert body['progress'] == 40.0
    assert body['stageDetail'] == {'processed': 30, 'total': 120, 'unit': 'seconds'}
    assert isinstance(body['startedAt'], str)
    assert body['elapsed'] >= 0
    assert body['queuePosition'] is None
    assert body['episodeStatus'] == 'processing'


def test_active_job_wins_over_a_pending_row(app_client, seeded_feed):
    from api import get_status_service
    db = seeded_feed['db']
    _episode(db, 'a1b2c3d4e5f6', status='processing')
    _queue_row(db, seeded_feed['podcast_id'], 'a1b2c3d4e5f6')
    get_status_service().start_job(SLUG, 'a1b2c3d4e5f6', 'Episode', 'Progress Pod')
    _authed(app_client)

    assert _progress(app_client, 'a1b2c3d4e5f6').get_json()['state'] == 'processing'


def test_queued_episode_matches_processing_listing(app_client, seeded_feed):
    db, podcast_id = seeded_feed['db'], seeded_feed['podcast_id']
    for ep in ('a1b2c3d4e5f1', 'a1b2c3d4e5f2', 'a1b2c3d4e5f3'):
        _episode(db, ep, status='pending')
    _queue_row(db, podcast_id, 'a1b2c3d4e5f1', minutes_ago=30)
    _queue_row(db, podcast_id, 'a1b2c3d4e5f2', minutes_ago=5)
    _queue_row(db, podcast_id, 'a1b2c3d4e5f3', priority=20, minutes_ago=1)
    _authed(app_client)

    listed = {e['episodeId']: e for e in app_client.get('/api/v1/episodes/processing').get_json()
              if e['stage'] == 'queued'}
    for ep in ('a1b2c3d4e5f1', 'a1b2c3d4e5f2', 'a1b2c3d4e5f3'):
        body = _progress(app_client, ep).get_json()
        assert body['state'] == 'queued'
        assert body['queuePosition'] == listed[ep]['queuePosition']
        assert body['queueTotal'] == listed[ep]['queueTotal'] == 3
        assert body['priority'] == listed[ep]['priority']
        assert body['stage'] is None and body['progress'] is None
        assert body['startedAt'] is None and body['elapsed'] is None
        assert body['episodeStatus'] == 'pending'
    assert _progress(app_client, 'a1b2c3d4e5f3').get_json()['queuePosition'] == 1


def test_display_queue_entry_is_queued_without_a_priority(app_client, seeded_feed):
    from api import get_status_service
    _episode(seeded_feed['db'], 'a1b2c3d4e5f6', status='pending')
    svc = get_status_service()
    entry = {'slug': SLUG, 'episode_id': 'a1b2c3d4e5f6', 'title': 'Extra',
             'podcast_name': 'Progress Pod', 'queued_at': 0}
    snapshot = svc.get_status()
    snapshot.queued_episodes = [entry]
    _authed(app_client)

    with patch.object(svc, 'get_status', return_value=snapshot):
        body = _progress(app_client, 'a1b2c3d4e5f6').get_json()
        listed_with = [e for e in app_client.get('/api/v1/episodes/processing').get_json()
                       if e['episodeId'] == 'a1b2c3d4e5f6'][0]
    assert body['state'] == 'queued'
    assert body['priority'] is None
    assert body['queuePosition'] == listed_with['queuePosition'] == 1
    assert body['queueTotal'] == listed_with['queueTotal'] == 1


def test_unknown_feed_is_404(app_client, seeded_feed):
    _authed(app_client)
    assert _progress(app_client, 'a1b2c3d4e5f6', slug='no-such-feed').status_code == 404


def test_unknown_episode_is_404(app_client, seeded_feed):
    _authed(app_client)
    assert _progress(app_client, 'ffffffffffff').status_code == 404


def _run_row(db, podcast_id, episode_id, state):
    conn = db.get_connection()
    conn.execute(
        "INSERT INTO processing_runs (run_id, podcast_id, episode_id, owner_pid, state, lane) "
        "VALUES (?, ?, ?, 1, ?, 'default')",
        (f'run-{episode_id}-{state}', podcast_id, episode_id, state))
    conn.commit()


@pytest.mark.parametrize('run_state', ['running', 'cancel_requested'])
def test_registered_run_without_a_job_is_processing(app_client, seeded_feed, run_state):
    _episode(seeded_feed['db'], 'a1b2c3d4e5f6', status='processing')
    _run_row(seeded_feed['db'], seeded_feed['podcast_id'], 'a1b2c3d4e5f6', run_state)
    _authed(app_client)

    body = _progress(app_client, 'a1b2c3d4e5f6').get_json()

    assert body['state'] == 'processing'
    for field in ('stage', 'progress', 'startedAt', 'elapsed', 'stageDetail', 'queuePosition'):
        assert body[field] is None
    assert body['episodeStatus'] == 'processing'


def test_finished_run_is_idle(app_client, seeded_feed):
    _episode(seeded_feed['db'], 'a1b2c3d4e5f6', status='processed')
    _run_row(seeded_feed['db'], seeded_feed['podcast_id'], 'a1b2c3d4e5f6', 'finished')
    _authed(app_client)

    assert _progress(app_client, 'a1b2c3d4e5f6').get_json()['state'] == 'idle'


def test_idle_episode_skips_the_backlog_lookup(app_client, seeded_feed):
    _episode(seeded_feed['db'], 'a1b2c3d4e5f6', status='processed')
    _authed(app_client)

    with patch('api.episodes.runs._waiting_extras') as extras:
        _progress(app_client, 'a1b2c3d4e5f6')

    extras.assert_not_called()


def _manifest(slug, episode_id, **fields):
    from tests.stream_helpers import seed_stream_run
    from api import get_database
    seed_stream_run(get_database(), slug, episode_id, fields.pop('state'), **fields)


def test_stream_object_reports_the_stream_row(app_client, seeded_feed):
    _episode(seeded_feed['db'], 'a1b2c3d4e5f6', status='processing')
    _manifest(SLUG, 'a1b2c3d4e5f6', state='streaming', output_seconds=95.5, ads_removed=2)
    _authed(app_client)

    body = _progress(app_client, 'a1b2c3d4e5f6').get_json()

    assert body['stream'] == {'state': 'streaming', 'readySeconds': 95.5, 'adsRemoved': 2, 'lane': 'stream'}


def test_retired_stream_has_no_stream_object(app_client, seeded_feed):
    _episode(seeded_feed['db'], 'a1b2c3d4e5f6', status='processed')
    _manifest(SLUG, 'a1b2c3d4e5f6', state='done', output_seconds=10, ads_removed=0, retired=True)
    _authed(app_client)

    assert _progress(app_client, 'a1b2c3d4e5f6').get_json()['stream'] is None


def test_streamed_episode_reports_its_normal_run_place(app_client, seeded_feed):
    db, podcast_id = seeded_feed['db'], seeded_feed['podcast_id']
    _episode(db, 'a1b2c3d4e5f1', status='pending')
    _episode(db, 'a1b2c3d4e5f6', status='streamed')
    _queue_row(db, podcast_id, 'a1b2c3d4e5f1', minutes_ago=10)
    _queue_row(db, podcast_id, 'a1b2c3d4e5f6', minutes_ago=1)
    _manifest(SLUG, 'a1b2c3d4e5f6', state='done', output_seconds=60, ads_removed=1)
    _authed(app_client)

    body = _progress(app_client, 'a1b2c3d4e5f6').get_json()

    assert body['episodeStatus'] == 'streamed'
    assert (body['state'], body['queuePosition'], body['queueTotal']) == ('queued', 2, 2)
    assert body['stream']['state'] == 'done'


def test_active_job_does_not_scan_pending_queue_place(app_client, seeded_feed):
    from api import get_status_service
    db = seeded_feed['db']
    _episode(db, 'a1b2c3d4e5f6', status='processing')
    _queue_row(db, seeded_feed['podcast_id'], 'a1b2c3d4e5f1')
    get_status_service().start_job(SLUG, 'a1b2c3d4e5f6', 'Episode', 'Progress Pod')
    _authed(app_client)

    with patch.object(db, 'get_pending_queue_place', side_effect=AssertionError('should not scan')):
        body = _progress(app_client, 'a1b2c3d4e5f6').get_json()

    assert body['state'] == 'processing'
    assert body['queueTotal'] == 1


def test_registered_run_with_queued_rerun_stays_processing_with_queue_total(app_client, seeded_feed):
    db, pid = seeded_feed['db'], seeded_feed['podcast_id']
    _episode(db, 'a1b2c3d4e5f6', status='processing')
    _run_row(db, pid, 'a1b2c3d4e5f6', 'running')
    _queue_row(db, pid, 'a1b2c3d4e5f6')
    _queue_row(db, pid, 'a1b2c3d4e5f1')
    _authed(app_client)

    body = _progress(app_client, 'a1b2c3d4e5f6').get_json()

    assert body['state'] == 'processing'
    assert body['queuePosition'] is None
    assert body['queueTotal'] == 2
