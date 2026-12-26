"""The 'streamed' status: serving the preview, corrections, payload, failure, cleanup and the run that follows."""
import shutil
from unittest.mock import MagicMock, patch

import pytest

from tests.app_bootstrap import bootstrap
from utils.episode_paths import episode_relative_path

bootstrap('streamed_status_')

import streaming_jit  # noqa: E402
from config import LANE_MAIN, LANE_STREAM  # noqa: E402
from main_app import app, background, db, storage, status_service  # noqa: E402
from main_app.pipeline import cancel_outcome  # noqa: E402
from main_app.pipeline.failure import _handle_processing_failure  # noqa: E402
from processing_queue import ProcessingQueue, set_processing_paused  # noqa: E402

SLUG = 'streamedfeed'
EPISODE = 'abcdef123456'
DECLARED = 64


def _bytes(size):
    return (b'0123456789abcdef' * (size // 16 + 1))[:size]


@pytest.fixture(autouse=True)
def clean():
    db.delete_podcast(SLUG)
    ProcessingQueue().clear_all()
    shutil.rmtree(storage.get_podcast_dir(SLUG), ignore_errors=True)
    db.set_setting('allow_public_processing', 'true')
    db.set_setting('feed_auth_enabled', 'false')
    db.set_setting('jit_blocked_user_agents', '[]')
    yield
    ProcessingQueue().clear_all()
    status_service.remove_feed_from_queue(SLUG)
    db.delete_podcast(SLUG)
    shutil.rmtree(storage.get_podcast_dir(SLUG), ignore_errors=True)


def _streamed(*, produced=DECLARED, state='done', manifest=True):
    db.set_setting('stream_jit_enabled', 'true')
    db.set_setting('stream_slots', '1')
    set_processing_paused(False, db)
    db.create_podcast(SLUG, f'local://{SLUG}', feed_type='local')
    db.upsert_episode(SLUG, EPISODE, original_url=f'local://{EPISODE}', title='Episode',
                      status='streamed')
    out_path, manifest_path = streaming_jit.stream_paths(storage, SLUG, EPISODE)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(_bytes(produced))
    if manifest:
        streaming_jit._write_manifest(manifest_path, {
            'state': state, 'done': state == 'done', 'declared_size': DECLARED,
            'publish_version': 1, 'started_at_ts': 1700000000.0,
            'ads_removed': 2, 'ads_seconds': 61.5, 'ended_at': '2026-01-01T00:00:00Z',
            'chunks': [{'pos': 0.0, 'chunk_end': 30.0, 'markers': [
                {'start': 5.0, 'end': 20.0, 'confidence': 0.9, 'reason': 'sponsor read'}]}]})
    return out_path, manifest_path


def _ep_data():
    return {'id': EPISODE, 'url': f'local://{EPISODE}', 'title': 'Episode', 'description': None,
            'artwork_url': None, 'published': None, 'rss_duration': 120.0, 'enclosure_length': None}


def _request(method='get', relay=False, headers=None):
    with patch('main_app.routes.get_feed_map',
               return_value={SLUG: {'in': f'local://{SLUG}', 'out': f'/{SLUG}'}}), \
         patch('main_app.routes._lookup_episode', return_value=(_ep_data(), 'Podcast')), \
         patch('main_app.routes.is_culvert_request', return_value=relay), \
         patch('main_app.processing.start_background_processing',
               return_value=(False, 'queue_busy:x:y')) as start:
        with app.test_client() as client:
            response = getattr(client, method)(f'/episodes/{SLUG}/{EPISODE}.mp3',
                                               headers=headers or {'User-Agent': 'Pocket Casts'})
            data = response.get_data()
    return response, data, start


def test_the_preview_is_served_with_the_canonical_identity():
    _streamed()
    etag = streaming_jit.canonical_etag(SLUG, EPISODE, 1, DECLARED)
    response, data, start = _request()
    assert response.status_code == 200 and data == _bytes(DECLARED)
    assert response.headers['ETag'] == etag
    assert response.headers['Content-Length'] == str(DECLARED)
    head, _, _ = _request('head')
    assert head.headers['ETag'] == etag and head.headers['Content-Length'] == str(DECLARED)
    ranged, ranged_data, _ = _request(headers={'User-Agent': 'Pocket Casts', 'Range': 'bytes=10-19'})
    assert ranged.status_code == 206 and ranged_data == _bytes(DECLARED)[10:20]
    assert ranged.headers['Content-Range'] == f'bytes 10-19/{DECLARED}'
    start.assert_not_called()


def test_a_streamed_episode_without_a_preview_is_served_as_an_unprocessed_one():
    _streamed()
    out_path, _ = streaming_jit.stream_paths(storage, SLUG, EPISODE)
    out_path.unlink()
    response, _, start = _request()
    assert response.status_code == 503
    assert start.call_count >= 1


def test_a_relay_request_gets_the_unprocessed_response_not_the_preview():
    _streamed()
    response, data, start = _request(relay=True)
    assert response.status_code == 503
    assert data != _bytes(DECLARED)
    assert start.call_count >= 1


def test_a_blocked_agent_does_not_get_the_preview():
    import json
    _streamed()
    db.set_setting('jit_blocked_user_agents', json.dumps(['BlockedCrawler']))
    response, data, _ = _request(headers={'User-Agent': 'BlockedCrawler/1.0'})
    assert data != _bytes(DECLARED)
    assert response.status_code in (302, 503)


def test_corrections_are_locked_while_streamed():
    _streamed()
    created = db.create_api_token('streamed-corrections')
    headers = {'Authorization': f"Bearer {created['token']}"}
    try:
        with app.test_client() as client:
            posted = client.post(f'/api/v1/episodes/{SLUG}/{EPISODE}/corrections',
                                 json={'type': 'confirm', 'original_ad': {'start': 5, 'end': 20}},
                                 headers=headers)
            deleted = client.delete(f'/api/v1/episodes/{SLUG}/{EPISODE}/corrections/1',
                                    headers=headers)
    finally:
        db.revoke_api_token(created['id'])
    assert posted.status_code == 409 and deleted.status_code == 409
    assert 'locked' in posted.get_json()['error']


def _detail():
    created = db.create_api_token('streamed-detail')
    try:
        with app.test_client() as client:
            return client.get(f'/api/v1/feeds/{SLUG}/episodes/{EPISODE}',
                              headers={'Authorization': f"Bearer {created['token']}"}).get_json()
    finally:
        db.revoke_api_token(created['id'])


def test_the_detail_carries_the_stream_preview_while_streamed():
    _streamed()
    payload = _detail()
    assert payload['status'] == 'streamed'
    assert payload['streamPreview'] == {
        'state': 'done', 'adsRemoved': 2, 'adsSeconds': 61.5, 'endedAt': '2026-01-01T00:00:00Z',
        'adMarkers': [{'start': 5.0, 'end': 20.0, 'confidence': 0.9, 'reason': 'sponsor read'}]}


def test_the_detail_has_no_stream_preview_without_a_manifest_or_once_processed():
    _streamed(manifest=False)
    assert _detail()['streamPreview'] is None
    _, manifest_path = streaming_jit.stream_paths(storage, SLUG, EPISODE)
    streaming_jit._write_manifest(manifest_path, {'state': 'done', 'done': True})
    db.upsert_episode(SLUG, EPISODE, status='processed')
    assert _detail()['streamPreview'] is None


def _fail(error, **episode):
    db.upsert_episode(SLUG, EPISODE, status='processing', retry_count=0, **episode)
    with patch('main_app.processing.status_service'):
        _handle_processing_failure(SLUG, EPISODE, 'Episode', 'Podcast', db.get_episode(SLUG, EPISODE),
                                   error, start_time=0.0)
    return db.get_episode(SLUG, EPISODE)


def test_a_failed_normal_run_returns_to_streamed_and_keeps_the_ladder():
    _streamed()
    episode = _fail(ConnectionError('connection reset by peer'))
    assert episode['status'] == 'streamed'
    assert episode['retry_count'] == 1
    assert 'connection reset' in episode['error_message']
    rows = db.get_connection().execute(
        "SELECT status FROM processing_history WHERE episode_id = ?", (EPISODE,)).fetchall()
    assert [r['status'] for r in rows] == ['failed']
    # The queue's retry ladder still resets the failed row of a streamed episode.
    db.upsert_episode_for_processing(SLUG, EPISODE, f'local://{EPISODE}', 'Episode')
    row = db.get_connection().execute(
        "SELECT id FROM auto_process_queue WHERE episode_id = ?", (EPISODE,)).fetchone()
    db.get_connection().execute(
        "UPDATE auto_process_queue SET status = 'failed', attempts = 1, "
        "updated_at = '2020-01-01T00:00:00Z' WHERE id = ?", (row['id'],))
    db.get_connection().commit()
    db.get_connection().execute("UPDATE episodes SET updated_at = datetime('now') WHERE episode_id = ?", (EPISODE,))
    db.get_connection().commit()
    assert db.reset_failed_queue_items(max_age_hours=10 ** 6) == 1


def test_a_permanent_failure_after_a_stream_is_permanently_failed():
    _streamed()
    episode = _fail(ValueError('unrecoverable'))
    assert episode['status'] == 'permanently_failed'


def test_a_failure_without_a_preview_is_an_ordinary_failed_episode():
    _streamed(produced=0, manifest=False)
    episode = _fail(ConnectionError('connection reset by peer'))
    assert episode['status'] == 'failed'


def test_a_failed_run_retires_a_resumable_manifest():
    _, manifest_path = _streamed(state='paused')
    _fail(ConnectionError('connection reset by peer'))
    manifest = streaming_jit._read_manifest(manifest_path)
    assert manifest['state'] == 'error'


def test_a_finished_stream_queues_an_ordinary_main_lane_run():
    _streamed()
    db.upsert_episode(SLUG, EPISODE, status='processing', reprocess_mode='streaming')
    _, manifest_path = streaming_jit.stream_paths(storage, SLUG, EPISODE)
    out_path, _ = streaming_jit.stream_paths(storage, SLUG, EPISODE)
    streaming_jit._conclude_stream(db, SLUG, EPISODE, manifest_path, out_path, 'done')
    episode = db.get_episode(SLUG, EPISODE)
    assert episode['status'] == 'streamed' and episode['reprocess_mode'] is None
    assert db.claim_next_queued_episode(lane=LANE_STREAM) is None
    claimed = db.claim_next_queued_episode(lane=LANE_MAIN)
    assert claimed and claimed['episode_id'] == EPISODE


def test_the_stuck_processing_reset_leaves_a_streamed_episode_alone():
    _streamed()
    db.get_connection().execute(
        "UPDATE episodes SET updated_at = '2020-01-01T00:00:00Z' WHERE episode_id = ?", (EPISODE,))
    db.get_connection().commit()
    with patch.object(background, 'db', db):
        background.reset_stuck_processing_episodes()
    assert db.get_episode(SLUG, EPISODE)['status'] == 'streamed'


def test_deleting_a_streamed_episode_removes_its_stream_files_and_resets_it():
    out_path, manifest_path = _streamed()
    side = out_path.parent / f'{EPISODE}-stream-part-0.mp3'
    side.write_bytes(b'x')
    reset, _ = db.delete_episodes(SLUG, [EPISODE], storage)
    assert reset == 1
    assert not out_path.exists() and not manifest_path.exists() and not side.exists()
    assert db.get_episode(SLUG, EPISODE)['status'] == 'discovered'


def test_the_sweep_removes_every_stream_file_once_processed_and_unwatched():
    out_path, manifest_path = _streamed()
    side = out_path.parent / f'{EPISODE}-stream.segments.json'
    side.write_bytes(b'[]')
    db.upsert_episode(SLUG, EPISODE, status='processed', processed_at='2026-01-01T00:00:00Z')
    removed, _ = streaming_jit.sweep_published_stream_files(storage, db, now=1800000000.0)
    assert removed == 1
    assert not out_path.exists() and not manifest_path.exists() and not side.exists()


def test_the_feed_lists_a_streamed_episode_as_unprocessed():
    _streamed()
    statuses, _ = db.get_episode_statuses_for_podcast(SLUG, podcast_id=db.get_podcast_row(SLUG)['id'])
    assert statuses[EPISODE] == 'streamed'
    assert EPISODE not in {e['episode_id'] for e in db.get_processed_episodes_for_feed(
        db.get_podcast_row(SLUG)['id'])}


def _cancel(**episode):
    db.upsert_episode(SLUG, EPISODE, status='processing', **episode)
    queue = MagicMock()
    queue.owns.return_value = True
    with patch.object(cancel_outcome.status_service, 'complete_job'):
        cancel_outcome.finish_cancelled(SLUG, EPISODE, 'run-1', queue, None, remove_files=False)
    return db.get_episode(SLUG, EPISODE)


def test_a_cancelled_normal_run_returns_to_streamed_when_a_preview_exists():
    _streamed()
    assert _cancel()['status'] == 'streamed'


def test_a_cancelled_run_without_a_preview_goes_back_to_pending():
    _streamed(produced=0, manifest=False)
    assert _cancel()['status'] == 'pending'


def test_a_cancelled_stream_run_goes_back_to_pending():
    _streamed(state='cancelled')
    assert _cancel()['status'] == 'pending'


@pytest.mark.parametrize('method', ['get', 'head'])
def test_a_processing_episode_after_a_stream_serves_the_preview(method):
    _streamed()
    db.upsert_episode(SLUG, EPISODE, status='processing')
    response, data, start = _request(method)
    assert response.status_code == 200
    assert response.headers['ETag'] == streaming_jit.canonical_etag(SLUG, EPISODE, 1, DECLARED)
    if method == 'get':
        assert data == _bytes(DECLARED)
    start.assert_not_called()
    assert db.get_episode(SLUG, EPISODE)['reprocess_mode'] is None


def test_a_processing_episode_serves_the_preview_only_while_no_stream_run_and_no_retirement():
    _streamed()
    db.upsert_episode(SLUG, EPISODE, status='processing')
    episode = db.get_episode(SLUG, EPISODE)
    assert streaming_jit.processing_preview_servable(storage, SLUG, EPISODE, episode)
    with patch.object(streaming_jit, 'stream_running', return_value=True):
        assert not streaming_jit.processing_preview_servable(storage, SLUG, EPISODE, episode)
    streaming_jit.retire_manifest(storage, SLUG, EPISODE, published=True)
    assert not streaming_jit.processing_preview_servable(storage, SLUG, EPISODE, episode)


def test_a_reader_of_a_complete_preview_finishes_it_after_the_episode_publishes():
    _streamed()
    published = storage.get_episode_path(SLUG, EPISODE, version=0)
    published.parent.mkdir(parents=True, exist_ok=True)
    published.write_bytes(b'x')
    db.upsert_episode(SLUG, EPISODE, status='processed', processed_version=0,
                      processed_file=episode_relative_path(EPISODE, 0))
    data = b''.join(streaming_jit.stream_hold_generator(
        storage, db, SLUG, EPISODE, declared_size=DECLARED))
    assert data == _bytes(DECLARED)


@pytest.mark.parametrize('status,retry_count', [('streamed', 1), ('streamed', 99), ('failed', 1), ('failed', 99)])
def test_a_streamed_episode_without_a_preview_gets_the_failed_gate(status, retry_count):
    _streamed(produced=0, manifest=False)
    db.upsert_episode(SLUG, EPISODE, status=status, retry_count=retry_count)
    with patch('streaming_jit.request_stream_start') as stream_start:
        response, _, start = _request()
    stream_start.assert_not_called()
    start.assert_not_called()
    assert db.get_episode(SLUG, EPISODE)['reprocess_mode'] is None
    if retry_count == 1:
        assert response.status_code == 503 and int(response.headers['Retry-After']) >= 30
    else:
        assert db.get_episode(SLUG, EPISODE)['status'] == 'permanently_failed'


def test_the_streamed_and_failed_gates_answer_the_same():
    answers = []
    for status in ('streamed', 'failed'):
        db.delete_podcast(SLUG)
        _streamed(produced=0, manifest=False)
        db.upsert_episode(SLUG, EPISODE, status=status, retry_count=1)
        response, _, _ = _request()
        answers.append((response.status_code, response.headers.get('Retry-After')))
    assert answers[0] == answers[1]


def _conclude_failed(produced):
    out_path, manifest_path = _streamed(produced=produced, state='streaming')
    db.upsert_episode(SLUG, EPISODE, status='processing', reprocess_mode='streaming', retry_count=0)
    streaming_jit._update_manifest(manifest_path, error='boom', prior_status='pending')
    streaming_jit._conclude_stream(db, SLUG, EPISODE, manifest_path, out_path, 'error')
    return manifest_path


@pytest.mark.parametrize('produced,status', [(DECLARED, 'streamed'), (0, 'pending')])
def test_a_failed_stream_spends_one_retry_and_cannot_be_restarted(produced, status):
    _conclude_failed(produced)
    episode = db.get_episode(SLUG, EPISODE)
    assert episode['retry_count'] == 1 and episode['status'] == status
    assert episode['reprocess_mode'] is None
    with patch('main_app.processing.start_background_processing', return_value=(True, 'started')) as start:
        for _ in range(2):
            assert streaming_jit.request_stream_start(db, storage, SLUG, EPISODE, relay=False) is None
    start.assert_not_called()
    assert db.get_episode(SLUG, EPISODE)['reprocess_mode'] is None
    assert db.get_episode(SLUG, EPISODE)['retry_count'] == 1


def test_a_finished_stream_cannot_restart_and_a_published_episode_cannot_resume():
    _, manifest_path = _streamed(state='paused')
    streaming_jit.retire_manifest(storage, SLUG, EPISODE, published=True)
    manifest = streaming_jit._read_manifest(manifest_path)
    assert manifest['state'] == 'done' and manifest['retired']
    db.upsert_episode(SLUG, EPISODE, status='processed', processed_version=0,
                      processed_file=episode_relative_path(EPISODE, 0))
    published = storage.get_episode_path(SLUG, EPISODE, version=0)
    published.parent.mkdir(parents=True, exist_ok=True)
    published.write_bytes(b'x')
    with patch('main_app.processing.start_background_processing', return_value=(True, 'started')) as start:
        assert streaming_jit.request_stream_start(db, storage, SLUG, EPISODE, relay=False) is None
    start.assert_not_called()


def test_a_paused_stream_is_still_resumable():
    _streamed(state='paused')
    with patch('main_app.processing.start_background_processing', return_value=(True, 'started')):
        assert streaming_jit.request_stream_start(db, storage, SLUG, EPISODE, relay=False) == 'started'
