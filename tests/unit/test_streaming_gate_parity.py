"""Every streaming branch of the serve route applies the classic path's gates."""
import json
import shutil
import time
from unittest.mock import patch

import pytest

from tests.app_bootstrap import bootstrap
from tests.stream_helpers import seed_stream_run
from utils.episode_paths import episode_relative_path

bootstrap('streaming_gate_parity_')

import streaming_jit  # noqa: E402
from config import LANE_STREAM  # noqa: E402
from main_app import app, db, storage, status_service  # noqa: E402
from processing_queue import ProcessingQueue, set_processing_paused  # noqa: E402

SLUG = 'gateparity'
EPISODE = 'abcdef123456'
PEER = 'abcdef654321'
BROWSER = {'User-Agent': 'Pocket Casts'}
BLOCKED = {'User-Agent': 'BlockedCrawler/1.0'}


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


def _bytes(size):
    return (b'0123456789abcdef' * (size // 16 + 1))[:size]


def _setup(*, feed_type='local', status='discovered', **episode):
    db.set_setting('stream_jit_enabled', 'true')
    db.set_setting('stream_slots', '1')
    set_processing_paused(False, db)
    db.create_podcast(SLUG, f'local://{SLUG}' if feed_type == 'local' else 'https://example.com/f.xml',
                      feed_type=feed_type)
    db.upsert_episode(SLUG, EPISODE, original_url=f'https://example.com/{EPISODE}.mp3',
                      title='Episode', status=status, **episode)


def _running_stream(declared=64, state='streaming'):
    """A stream with its lease, row and file: what a joiner meets."""
    db.upsert_episode(SLUG, EPISODE, status='processing')
    out_path, _ = streaming_jit.stream_paths(storage, SLUG, EPISODE)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(_bytes(declared))
    seed_stream_run(db, SLUG, EPISODE, state, declared_size=declared,
                    stream_format={'bitrate': '64k', 'channels': 1, 'sample_rate': 24000})
    assert ProcessingQueue().acquire(SLUG, EPISODE, lane=LANE_STREAM)
    return out_path


def _ep_data():
    return {'id': EPISODE, 'url': f'https://example.com/{EPISODE}.mp3', 'title': 'Episode',
            'description': None, 'artwork_url': None, 'published': None,
            'rss_duration': 120.0, 'enclosure_length': 1_000_000}


def _request(method='get', headers=None, ep_data=None, truncated=False):
    with patch('main_app.routes.get_feed_map',
               return_value={SLUG: {'in': 'https://example.com/f.xml', 'out': f'/{SLUG}'}}), \
         patch('main_app.routes._lookup_episode', return_value=(ep_data or _ep_data(), 'Podcast')), \
         patch('main_app.routes._head_upstream') as head_upstream, \
         patch('main_app.processing.start_background_processing',
               return_value=(False, 'queue_busy:x:y')) as start, \
         patch('streaming_jit.request_stream_start', return_value=None) as stream_start:
        with app.test_client() as client:
            response = getattr(client, method)(f'/episodes/{SLUG}/{EPISODE}.mp3',
                                               headers=headers or BROWSER)
            try:
                data = response.get_data()
            except streaming_jit.StreamTruncated:
                assert truncated, 'the hold ended short of its declared length'
                data = None
    return response, data, start, stream_start, head_upstream


def _stamp():
    """'stream' when a stream was requested for the episode (its row exists), else None."""
    return 'stream' if db.get_stream_run(SLUG, EPISODE) else None


@pytest.mark.parametrize('method', ['get', 'head'])
def test_an_episode_awaiting_approval_with_a_running_stream_gets_the_approval_response(method):
    _setup()
    _running_stream()
    db.upsert_episode(SLUG, EPISODE, approval_pending_at='2026-01-01T00:00:00Z')
    response, data, start, stream_start, _ = _request(method)
    assert response.status_code == 503
    assert response.headers['Retry-After'] == '1800'
    if method == 'get':
        assert json.loads(data) == {'error': 'awaiting_approval'}
    start.assert_not_called()
    stream_start.assert_not_called()


def test_an_episode_awaiting_approval_is_not_started_as_a_stream():
    _setup()
    db.upsert_episode(SLUG, EPISODE, approval_pending_at='2026-01-01T00:00:00Z')
    with patch('main_app.routes.get_feed_map',
               return_value={SLUG: {'in': f'local://{SLUG}', 'out': f'/{SLUG}'}}), \
         patch('main_app.routes._lookup_episode', return_value=(_ep_data(), 'Podcast')), \
         patch('main_app.processing.start_background_processing',
               return_value=(False, 'queue_busy:x:y')):
        with app.test_client() as client:
            client.get(f'/episodes/{SLUG}/{EPISODE}.mp3', headers=BROWSER)
    assert _stamp() != 'stream'
    assert not ProcessingQueue().get_current(LANE_STREAM)


def test_a_blocked_user_agent_gets_the_classic_response_and_starts_nothing():
    _setup(feed_type='subscribed')
    db.set_setting('jit_blocked_user_agents', json.dumps(['BlockedCrawler']))
    response, _, start, stream_start, _ = _request(headers=BLOCKED)
    assert response.status_code == 302
    assert response.headers['Location'] == _ep_data()['url']
    start.assert_not_called()
    stream_start.assert_not_called()
    assert _stamp() != 'stream'


def test_a_blocked_user_agent_does_not_join_a_running_stream():
    _setup(feed_type='subscribed')
    _running_stream()
    db.set_setting('jit_blocked_user_agents', json.dumps(['BlockedCrawler']))
    response, _, start, stream_start, _ = _request(headers=BLOCKED)
    assert response.status_code == 302
    start.assert_not_called()
    stream_start.assert_not_called()


def test_a_filtered_episode_is_redirected_and_never_streamed():
    _setup(feed_type='subscribed')
    db.update_podcast(SLUG, title_skip_patterns=json.dumps(['Episode']))
    response, _, start, stream_start, _ = _request()
    assert response.status_code == 302
    start.assert_not_called()
    stream_start.assert_not_called()


def test_a_filtered_running_stream_is_not_joined():
    _setup(feed_type='subscribed')
    _running_stream()
    db.update_podcast(SLUG, title_skip_patterns=json.dumps(['Episode']))
    response, _, _, stream_start, _ = _request()
    assert response.status_code == 503
    assert response.headers.get('ETag') is None
    stream_start.assert_not_called()


def test_head_of_a_filtered_episode_reports_the_original_not_the_stream():
    _setup(feed_type='subscribed')
    db.update_podcast(SLUG, title_skip_patterns=json.dumps(['Episode']))
    _, _, _, _, head_upstream = _request('head')
    head_upstream.assert_called_once()


def test_public_processing_refused_gives_the_classic_503_and_starts_nothing():
    _setup()
    db.set_setting('allow_public_processing', 'false')
    response, _, start, stream_start, _ = _request()
    assert response.status_code == 503
    assert b'Public requests cannot start' in response.data
    start.assert_not_called()
    stream_start.assert_not_called()


def test_a_public_reader_of_a_waiting_stream_gets_the_existing_bytes_and_no_resume():
    _setup()
    out_path = _running_stream(declared=64, state='waiting')
    ProcessingQueue().clear_all()
    out_path.write_bytes(_bytes(10))
    db.set_setting('allow_public_processing', 'false')
    response, data, start, stream_start, _ = _request(truncated=True)
    # The 10 bytes that exist went out under a declared 64: the server drops the connection after them.
    assert response.status_code == 200
    assert response.headers['Content-Length'] == '64'
    start.assert_not_called()
    assert all(c.kwargs['allow_start'] is False for c in stream_start.call_args_list)
    assert _stamp() == 'stream'
    assert not ProcessingQueue().get_current(LANE_STREAM)


def _queued_stream():
    """An episode whose stream is admitted but not yet running."""
    db.upsert_episode_for_processing(SLUG, EPISODE, f'https://example.com/{EPISODE}.mp3',
                                     title='Episode', lane=LANE_STREAM)
    assert db.has_open_queue_row(SLUG, EPISODE, lane=LANE_STREAM)


@pytest.mark.parametrize('method', ['get', 'head'])
def test_a_queued_stream_is_not_joined_by_a_request_that_may_not_start_processing(method):
    _setup()
    _queued_stream()
    db.set_setting('allow_public_processing', 'false')
    with patch.object(streaming_jit, 'reserve_hold', wraps=streaming_jit.reserve_hold) as reserve:
        response, _, start, stream_start, _ = _request(method)
    # A HEAD never reaches the processing gate: it reports the local original, which is absent here.
    assert response.status_code == (503 if method == 'get' else 404)
    start.assert_not_called()
    stream_start.assert_not_called()
    reserve.assert_not_called()
    assert db.get_stream_run(SLUG, EPISODE) is None
    assert db.stream_listener_summary(SLUG, EPISODE, now=time.time())['count'] == 0


def test_a_queued_stream_is_held_for_a_request_that_may_start_processing():
    _setup()
    _queued_stream()
    with patch('main_app.routes._stream_hold_response', return_value=app.response_class('held')) as hold:
        response, data, _, _, _ = _request()
    hold.assert_called_once()
    assert data == b'held'


@pytest.mark.parametrize('method', ['get', 'head'])
def test_a_running_stream_is_still_joined_by_a_request_that_may_not_start_processing(method):
    _setup()
    _running_stream()
    db.set_setting('allow_public_processing', 'false')
    with patch('main_app.routes._stream_hold_response', return_value=app.response_class('held')) as hold:
        response, data, start, stream_start, _ = _request(method)
    hold.assert_called_once()
    assert response.status_code == 200
    start.assert_not_called()


def test_a_stream_that_appears_before_the_queue_busy_answer_is_joined():
    _setup()
    real = streaming_jit.decide_serve
    calls = []

    def facts(*args, **kwargs):
        calls.append(1)
        if len(calls) == 2:
            _queued_stream()
        return real(*args, **kwargs)

    with patch('streaming_jit.decide_serve', side_effect=facts), \
         patch('main_app.routes._stream_hold_response', return_value=app.response_class('held')) as hold:
        response, data, start, _, _ = _request()
    assert len(calls) == 2
    start.assert_called_once()
    hold.assert_called_once()
    assert data == b'held'


class _Clock:
    """Stands in for the time module in the generator: sleeping advances it."""

    def __init__(self):
        self.offset = 0.0

    def monotonic(self):
        return time.monotonic() + self.offset

    def time(self):
        return time.time() + self.offset

    def sleep(self, seconds):
        self.offset += seconds

    def __getattr__(self, name):
        return getattr(time, name)


def _held(may_start=None, **kwargs):
    with patch.object(streaming_jit, 'time', _Clock()):
        return b''.join(streaming_jit.stream_hold_generator(
            storage, db, SLUG, EPISODE, may_start=may_start, **kwargs))


def test_a_held_connection_resume_is_refused_when_public_processing_is_off():
    _setup()
    out_path = _running_stream(declared=64, state='waiting')
    ProcessingQueue().clear_all()
    out_path.write_bytes(_bytes(10))
    db.set_setting('allow_public_processing', 'false')
    allowed = []

    def may_start():
        allowed.append(1)
        return db.get_setting_bool('allow_public_processing', True)

    with patch('main_app.processing.start_background_processing') as start:
        assert _held(may_start=may_start) == _bytes(10)
    start.assert_not_called()
    assert allowed
    assert _stamp() == 'stream'
    assert db.get_episode(SLUG, EPISODE).get('reprocess_requested_at') is None


def test_the_setting_is_read_again_at_each_resume():
    _setup()
    out_path = _running_stream(declared=64, state='waiting')
    ProcessingQueue().clear_all()
    out_path.write_bytes(_bytes(10))
    answers = iter([True, False])
    with patch.object(streaming_jit, 'request_stream_start', return_value=None) as ask:
        _held(may_start=lambda: next(answers, False))
    assert [c.kwargs['allow_start'] for c in ask.call_args_list][:2] == [True, False]


def _resume(**kwargs):
    with patch('main_app.processing.start_background_processing',
               return_value=(True, 'started')) as start:
        outcome = streaming_jit.request_stream_start(db, storage, SLUG, EPISODE, relay=False, **kwargs)
    return outcome, start


def test_a_resume_without_start_authority_requests_nothing():
    _setup()
    outcome, start = _resume(allow_start=False)
    assert outcome is None
    start.assert_not_called()
    assert _stamp() is None


def test_a_resume_for_a_processed_episode_is_refused():
    _setup()
    db.upsert_episode(SLUG, EPISODE, status='processed', processed_version=0,
                      processed_file=episode_relative_path(EPISODE, 0))
    path = storage.get_episode_path(SLUG, EPISODE, version=0)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b'x')
    outcome, start = _resume()
    assert outcome is None
    start.assert_not_called()
    assert _stamp() is None


def test_a_resume_for_an_episode_awaiting_approval_is_refused():
    _setup()
    db.upsert_episode(SLUG, EPISODE, approval_pending_at='2026-01-01T00:00:00Z')
    outcome, start = _resume()
    assert outcome is None
    start.assert_not_called()
    assert _stamp() is None


def test_a_resume_for_a_permanently_failed_episode_is_refused():
    _setup(status='permanently_failed')
    outcome, start = _resume()
    assert outcome is None
    start.assert_not_called()
    assert _stamp() is None


def test_a_resume_for_a_failed_episode_past_its_retry_limit_is_refused():
    _setup(status='failed', retry_count=99)
    outcome, start = _resume()
    assert outcome is None
    start.assert_not_called()
    assert _stamp() is None


def test_a_resume_for_a_failed_episode_inside_its_cooldown_is_refused():
    _setup(status='failed', retry_count=1)
    db.upsert_episode(SLUG, EPISODE, status='failed', retry_count=1)
    outcome, start = _resume()
    assert outcome is None
    start.assert_not_called()


def test_a_resume_refuses_while_a_normal_run_holds_the_episode():
    _setup()
    assert ProcessingQueue().acquire(SLUG, EPISODE)
    outcome, start = _resume()
    assert outcome is None
    start.assert_not_called()
    assert _stamp() is None


def test_a_held_reader_ends_after_the_episode_is_published():
    _setup()
    out_path = _running_stream(declared=64, state='waiting')
    ProcessingQueue().clear_all()
    out_path.write_bytes(_bytes(10))
    db.upsert_episode(SLUG, EPISODE, status='processed', processed_version=0,
                      processed_file=episode_relative_path(EPISODE, 0))
    published = storage.get_episode_path(SLUG, EPISODE, version=0)
    published.parent.mkdir(parents=True, exist_ok=True)
    published.write_bytes(b'x')
    with patch.object(streaming_jit, 'request_stream_start') as ask:
        assert _held() == _bytes(10)
    ask.assert_not_called()


@pytest.mark.parametrize('state', ['waiting', 'paused'])
def test_a_normal_run_that_publishes_or_fails_retires_a_resumable_stream(state):
    _setup()
    _running_stream(state=state)
    streaming_jit.retire_stream(db, SLUG, EPISODE, published=True)
    assert db.get_stream_run(SLUG, EPISODE)['state'] == 'done'
    seed_stream_run(db, SLUG, EPISODE, state)
    streaming_jit.retire_stream(db, SLUG, EPISODE, published=False)
    run = db.get_stream_run(SLUG, EPISODE)
    assert run['state'] == 'error'
    assert run['error']


@pytest.mark.parametrize('running', [False, True])
def test_at_the_hold_cap_the_classic_response_is_served_and_nothing_starts(running):
    _setup(feed_type='subscribed')
    if running:
        _running_stream()
    db.set_setting('stream_holds_per_worker', '1')
    assert streaming_jit.reserve_hold(1)
    try:
        response, _, start, stream_start, _ = _request()
    finally:
        streaming_jit.release_hold()
        db.set_setting('stream_holds_per_worker', '4')
    assert response.status_code == 503
    stream_start.assert_not_called()
    assert _stamp() == ('stream' if running else None)
