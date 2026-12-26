"""A stream response's body always matches its Content-Length; failed previews are not served."""
import shutil
from unittest.mock import patch

import pytest

from tests.app_bootstrap import bootstrap

bootstrap('stream_consistency_')

import streaming_jit  # noqa: E402
from main_app import app, db, storage  # noqa: E402
from processing_queue import ProcessingQueue, set_processing_paused  # noqa: E402

SLUG = 'consistency'
EPISODE = 'abcdef123456'
DECLARED = 4096
PARTIAL = 1000


@pytest.fixture(autouse=True)
def clean():
    def wipe():
        ProcessingQueue().clear_all()
        db.delete_podcast(SLUG)
        shutil.rmtree(storage.get_podcast_dir(SLUG), ignore_errors=True)
    wipe()
    set_processing_paused(False, db)
    db.set_setting('stream_jit_enabled', 'true')
    db.set_setting('stream_slots', '1')
    yield
    wipe()
    db.set_setting('stream_jit_enabled', 'false')


def _audio(size):
    return (b'0123456789abcdef' * (size // 16 + 1))[:size]


def _ep_data():
    return {'id': EPISODE, 'url': f'local://{EPISODE}', 'title': 'Episode', 'description': None,
            'artwork_url': None, 'published': None, 'rss_duration': 120.0, 'enclosure_length': 1_000_000}


def _streamed(state, produced=PARTIAL, **manifest):
    """A streamed episode with a preview of ``produced`` bytes and a manifest in ``state``."""
    db.create_podcast(SLUG, f'local://{SLUG}', feed_type='local')
    db.upsert_episode(SLUG, EPISODE, original_url=f'local://{EPISODE}', title='Episode',
                      status='streamed', retry_count=1)
    out_path, manifest_path = streaming_jit.stream_paths(storage, SLUG, EPISODE)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(_audio(produced))
    streaming_jit._write_manifest(manifest_path, {
        'state': state, 'done': state == 'done', 'declared_size': DECLARED, **manifest})
    return out_path, manifest_path


def _request(method='get', headers=None, start=(False, 'queue_busy:other:x')):
    with patch('main_app.routes.get_feed_map',
               return_value={SLUG: {'in': f'local://{SLUG}', 'out': f'/{SLUG}'}}), \
         patch('main_app.routes._lookup_episode', return_value=(_ep_data(), 'Podcast')), \
         patch('main_app.processing.start_background_processing', return_value=start):
        with app.test_client() as client:
            response = getattr(client, method)(f'/episodes/{SLUG}/{EPISODE}.mp3', headers=headers or {})
            return response, response.get_data()


def _assert_body_matches_length(response, data):
    if response.status_code in (200, 206) and 'Content-Length' in response.headers:
        assert len(data) == int(response.headers['Content-Length'])


@pytest.mark.parametrize('state', ['error', 'cancelled'])
@pytest.mark.parametrize('range_header', [None, 'bytes=0-99', 'bytes=2000-2099', 'bytes=-50'])
def test_a_failed_partial_stream_is_never_served_short(state, range_header):
    _streamed(state, error='boom' if state == 'error' else None)
    headers = {'Range': range_header} if range_header else {}
    response, data = _request('get', headers)
    _assert_body_matches_length(response, data)
    assert data != _audio(PARTIAL)[:len(data)] or not data
    assert response.headers.get('ETag') != streaming_jit.canonical_etag(SLUG, EPISODE, DECLARED)


@pytest.mark.parametrize('state', ['error', 'cancelled'])
def test_a_failed_partial_stream_gets_the_classic_response_of_an_unprocessed_episode(state):
    _streamed(state)
    failed, _ = _request()
    db.set_setting('stream_jit_enabled', 'false')
    plain, _ = _request()
    assert failed.status_code == plain.status_code
    assert failed.headers.get('Content-Type') == plain.headers.get('Content-Type')


@pytest.mark.parametrize('state', ['error', 'cancelled'])
def test_failed_streams_are_not_servable_previews(state):
    _streamed(state)
    episode = db.get_episode_stream_state(SLUG, EPISODE)
    assert streaming_jit.preview_manifest(storage, SLUG, EPISODE, episode) is None
    assert streaming_jit.keeps_preview(storage, db, SLUG, EPISODE) is False
    assert streaming_jit.processing_preview_servable(storage, SLUG, EPISODE, episode) is False


@pytest.mark.parametrize('state', ['waiting', 'paused', 'done'])
def test_resumable_and_finished_streams_stay_servable_previews(state):
    _streamed(state)
    episode = db.get_episode_stream_state(SLUG, EPISODE)
    assert streaming_jit.preview_manifest(storage, SLUG, EPISODE, episode) is not None
    assert streaming_jit.keeps_preview(storage, db, SLUG, EPISODE) is True
    assert streaming_jit.processing_preview_servable(storage, SLUG, EPISODE, episode) is True


def test_a_preview_that_will_not_grow_is_identified_by_its_actual_size():
    _streamed('error')
    identity = streaming_jit.canonical_identity(storage, db, SLUG, EPISODE)
    assert identity['declared_size'] == PARTIAL
    assert identity['etag'] == streaming_jit.canonical_etag(SLUG, EPISODE, PARTIAL)
    assert identity['etag'] != streaming_jit.canonical_etag(SLUG, EPISODE, DECLARED)


def test_a_stream_that_ends_in_error_under_a_held_response_never_exceeds_its_header():
    _, manifest_path = _streamed('error')
    # A response that raced the failure still gets a header equal to what exists.
    with patch.object(streaming_jit, 'preview_manifest', return_value={'state': 'streaming'}):
        response, data = _request('get', {'Range': 'bytes=0-4095'})
    assert response.status_code == 206
    assert response.headers['Content-Range'] == f'bytes 0-{PARTIAL - 1}/{PARTIAL}'
    assert len(data) == int(response.headers['Content-Length']) == PARTIAL
    with patch.object(streaming_jit, 'preview_manifest', return_value={'state': 'streaming'}):
        past, _ = _request('get', {'Range': 'bytes=2000-'})
    assert past.status_code == 416
    assert past.headers['Content-Range'] == f'bytes */{PARTIAL}'


def test_a_done_preview_is_served_with_a_body_equal_to_its_declared_size():
    _streamed('done', produced=DECLARED)
    full, data = _request()
    assert full.status_code == 200
    assert int(full.headers['Content-Length']) == DECLARED == len(data)
    ranged, ranged_data = _request('get', {'Range': 'bytes=4000-'})
    assert ranged.status_code == 206 and len(ranged_data) == DECLARED - 4000
    assert int(ranged.headers['Content-Length']) == len(ranged_data)


def test_a_done_preview_without_a_declared_size_uses_its_file_size():
    out_path, manifest_path = _streamed('done', produced=3000)
    streaming_jit._update_manifest(manifest_path, declared_size=None, duration=60.0, source_length=2_000_000)
    response, data = _request()
    assert int(response.headers['Content-Length']) == len(data) == 3000


def test_the_operator_player_cuts_a_bounded_range_to_a_finished_stream():
    _streamed('done', produced=PARTIAL)
    created = db.create_api_token('consistency-test')
    try:
        with app.test_client() as client:
            response = client.get(f'/api/v1/streaming/{SLUG}/{EPISODE}/audio',
                                  headers={'Authorization': f"Bearer {created['token']}", 'Range': 'bytes=900-5000'})
            data = response.get_data()
            past = client.get(f'/api/v1/streaming/{SLUG}/{EPISODE}/audio',
                              headers={'Authorization': f"Bearer {created['token']}", 'Range': 'bytes=2000-3000'})
    finally:
        db.revoke_api_token(created['id'])
    assert response.status_code == 206
    assert len(data) == int(response.headers['Content-Length']) == 100
    assert past.status_code == 416


def test_head_and_get_agree_on_length_and_etag_before_and_after_the_manifest_exists():
    db.create_podcast(SLUG, f'local://{SLUG}', feed_type='local')
    db.upsert_episode(SLUG, EPISODE, original_url=f'local://{EPISODE}', title='Episode', status='discovered')
    _, manifest_path = streaming_jit.stream_paths(storage, SLUG, EPISODE)
    with patch.object(streaming_jit, 'stream_hold_generator', side_effect=lambda *a, **kw: iter(())), \
         patch.object(streaming_jit, 'request_stream_start', side_effect=streaming_jit.request_stream_start) as start:
        head_before, _ = _request('head')
        assert not manifest_path.exists()
        get, _ = _request('get', start=(True, 'started'))
        head_after, _ = _request('head')
    assert start.call_count >= 1
    assert manifest_path.exists()
    assert head_before.headers['Content-Length'] == get.headers['Content-Length'] == head_after.headers['Content-Length']
    assert head_before.headers['ETag'] == get.headers['ETag'] == head_after.headers['ETag']
