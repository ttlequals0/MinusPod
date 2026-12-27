"""Canonical JIT byte layout: stable HEAD/GET/Range responses while a stream runs."""
import concurrent.futures
import errno
import logging
import random
import shutil
import threading
import time
from types import SimpleNamespace
from unittest.mock import patch
from flask import Response
from werkzeug.exceptions import RequestedRangeNotSatisfiable

import pytest

from tests.app_bootstrap import bootstrap
from tests.stream_helpers import decide, seed_stream_run, set_stream_state
from utils.episode_paths import episode_relative_path

bootstrap('streaming_jit_canonical_')

import streaming_jit  # noqa: E402
from database import Database  # noqa: E402
from main_app import app, db, storage, status_service  # noqa: E402
from config import LANE_STREAM  # noqa: E402
from processing_queue import ProcessingQueue, set_processing_paused  # noqa: E402
from rss_parser import RSSParser  # noqa: E402

SLUG = 'jitcanon'
EPISODE = 'abcdef123456'


@pytest.fixture(autouse=True)
def clean_episode():
    db.delete_podcast(SLUG)
    ProcessingQueue().clear_all()
    shutil.rmtree(storage.get_podcast_dir(SLUG), ignore_errors=True)
    yield
    ProcessingQueue().clear_all()
    status_service.remove_feed_from_queue(SLUG)
    db.delete_podcast(SLUG)
    shutil.rmtree(storage.get_podcast_dir(SLUG), ignore_errors=True)


def _feed_map():
    return {SLUG: {'in': f'local://{SLUG}', 'out': f'/{SLUG}'}}


def _live_episode(declared, canonical, *, done=True, produced=None, lease=True):
    """A streaming episode: stream row, stream-lane lease and output file."""
    db.set_setting('stream_jit_enabled', 'true')
    db.create_podcast(SLUG, f'local://{SLUG}', feed_type='local')
    db.upsert_episode(SLUG, EPISODE, original_url=f'local://{EPISODE}',
                      title='Episode', status='processing')
    out_path, _ = streaming_jit.stream_paths(storage, SLUG, EPISODE)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(canonical if produced is None else canonical[:produced])
    seed_stream_run(db, SLUG, EPISODE, 'done' if done else 'streaming', declared_size=declared)
    if lease:
        assert ProcessingQueue().acquire(SLUG, EPISODE, lane=LANE_STREAM)
    return out_path


def test_stream_keeps_the_same_etag_and_length_for_head_get_and_ranges():
    declared = 4096
    canonical = _audio_bytes(declared)
    _live_episode(declared, canonical)
    etag = streaming_jit.canonical_etag(SLUG, EPISODE, declared)
    with patch('main_app.routes.get_feed_map', return_value=_feed_map()):
        with app.test_client() as client:
            head = client.head(f'/episodes/{SLUG}/{EPISODE}.mp3')
            full = client.get(f'/episodes/{SLUG}/{EPISODE}.mp3')
            full_data = full.get_data()
            first = client.get(f'/episodes/{SLUG}/{EPISODE}.mp3',
                               headers={'Range': 'bytes=0-1'})
            first_data = first.get_data()
            suffix = client.get(f'/episodes/{SLUG}/{EPISODE}.mp3',
                                headers={'Range': 'bytes=-128'})
            suffix_data = suffix.get_data()
            after = client.get(f'/episodes/{SLUG}/{EPISODE}.mp3',
                               headers={'Range': 'bytes=1000-1099'})
            after_data = after.get_data()
            conditional = client.get(f'/episodes/{SLUG}/{EPISODE}.mp3',
                                     headers={'If-None-Match': etag})

    assert head.status_code == 200
    assert head.headers['Content-Length'] == str(declared)
    assert head.headers['ETag'] == etag
    assert head.headers['Accept-Ranges'] == 'bytes'
    assert full.status_code == 200 and full.headers['ETag'] == etag
    assert full_data == canonical
    assert first.status_code == 206
    assert first.headers['Content-Range'] == f'bytes 0-1/{declared}'
    assert first.headers['Content-Length'] == '2' and first_data == canonical[:2]
    assert suffix.status_code == 206
    assert suffix.headers['Content-Range'] == f'bytes {declared - 128}-{declared - 1}/{declared}'
    assert suffix_data == canonical[-128:]
    assert after.status_code == 206 and after_data == canonical[1000:1100]
    assert conditional.status_code == 304


def test_if_range_mismatch_returns_the_full_file():
    declared = 2048
    _live_episode(declared, _audio_bytes(declared))
    with patch('main_app.routes.get_feed_map', return_value=_feed_map()):
        with app.test_client() as client:
            response = client.get(
                f'/episodes/{SLUG}/{EPISODE}.mp3',
                headers={'Range': 'bytes=0-9', 'If-Range': '"stale"'},
            )
    assert response.status_code == 200
    assert response.get_data() == _audio_bytes(declared)


def test_head_before_processing_reports_the_declared_contract_without_starting_a_run():
    # The default stream bitrate is auto, which follows the normal audio bitrate.
    declared = streaming_jit.declared_size_from_hints(
        120.0, 1_000_000, streaming_jit.resolved_stream_bitrate(db))
    db.create_podcast(SLUG, f'local://{SLUG}', feed_type='local')
    db.upsert_episode(SLUG, EPISODE, original_url=f'local://{EPISODE}',
                      title='Episode', status='discovered')
    db.set_setting('stream_jit_enabled', 'true')
    ep_data = {'id': EPISODE, 'url': f'local://{EPISODE}', 'title': 'Episode',
               'description': None, 'artwork_url': None, 'published': None,
               'rss_duration': 120.0, 'enclosure_length': 1_000_000}
    with patch('main_app.routes.get_feed_map', return_value=_feed_map()), \
         patch('main_app.routes._lookup_episode',
               return_value=(ep_data, 'Podcast')):
        with app.test_client() as client:
            response = client.head(f'/episodes/{SLUG}/{EPISODE}.mp3')
            again = client.head(f'/episodes/{SLUG}/{EPISODE}.mp3')
    assert response.status_code == 200
    assert response.headers['Content-Length'] == str(declared)
    assert response.headers['Content-Type'] == 'audio/mpeg'
    assert response.headers['ETag'] == streaming_jit.canonical_etag(
        SLUG, EPISODE, declared)
    assert again.headers['ETag'] == response.headers['ETag']
    assert db.get_episode(SLUG, EPISODE)['status'] == 'discovered'
    out_path, manifest_path = streaming_jit.stream_paths(storage, SLUG, EPISODE)
    assert not out_path.exists()
    assert not manifest_path.exists()
    assert db.get_stream_run(SLUG, EPISODE) is None


@patch.object(streaming_jit, '_reader_can_wait', new=lambda *a, **kw: True)
def test_stream_player_initial_open_range_stays_a_full_200():
    db.set_setting('stream_jit_enabled', 'true')
    db.create_podcast(SLUG, f'local://{SLUG}', feed_type='local')
    db.upsert_episode(SLUG, EPISODE, original_url=f'local://{EPISODE}',
                      title='Episode', status='discovered')
    out_path, manifest_path = streaming_jit.stream_paths(storage, SLUG, EPISODE)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(b'0123456789')
    seed_stream_run(db, SLUG, EPISODE, 'done')
    created = db.create_api_token('stream-player-test')
    headers = {'Authorization': f"Bearer {created['token']}"}
    try:
        with app.test_client() as client:
            initial = client.get(
                f'/api/v1/streaming/{SLUG}/{EPISODE}/audio',
                headers={**headers, 'Range': 'bytes=0-'})
            initial_data = initial.get_data()
            bounded = client.get(
                f'/api/v1/streaming/{SLUG}/{EPISODE}/audio',
                headers={**headers, 'Range': 'bytes=0-1'})
            bounded_data = bounded.get_data()
            resumed = client.get(
                f'/api/v1/streaming/{SLUG}/{EPISODE}/audio',
                headers={**headers, 'Range': 'bytes=5-'})
            resumed_data = resumed.get_data()
    finally:
        db.revoke_api_token(created['id'])

    assert initial.status_code == 200
    assert 'Content-Range' not in initial.headers
    assert initial.headers.get('Accept-Ranges') == 'bytes'
    assert initial_data == b'0123456789'
    assert bounded.status_code == 206
    assert bounded.headers['Content-Range'] == 'bytes 0-1/10'
    assert bounded.headers['Content-Length'] == '2'
    assert bounded_data == b'01'
    assert resumed.status_code == 206
    assert resumed.headers['Content-Range'] == 'bytes 5-9/10'
    assert resumed.headers['Content-Length'] == '5'
    assert resumed_data == b'56789'


@patch.object(streaming_jit, '_reader_can_wait', new=lambda *a, **kw: True)
def test_stream_player_holds_until_the_first_chunk_is_written():
    db.set_setting('stream_jit_enabled', 'true')
    db.create_podcast(SLUG, f'local://{SLUG}', feed_type='local')
    db.upsert_episode(SLUG, EPISODE, original_url=f'local://{EPISODE}',
                      title='Episode', status='discovered')
    out_path, manifest_path = streaming_jit.stream_paths(storage, SLUG, EPISODE)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    seed_stream_run(db, SLUG, EPISODE, 'fetching')
    created = db.create_api_token('stream-player-hold-test')
    headers = {'Authorization': f"Bearer {created['token']}"}

    def produce():
        time.sleep(0.2)
        out_path.write_bytes(b'first-chunk')
        set_stream_state(db, SLUG, EPISODE, 'done')

    producer = threading.Thread(target=produce)
    try:
        producer.start()
        with app.test_client() as client:
            response = client.get(
                f'/api/v1/streaming/{SLUG}/{EPISODE}/audio', headers=headers)
            data = response.get_data()
    finally:
        producer.join(timeout=5)
        db.revoke_api_token(created['id'])

    assert not producer.is_alive()
    assert response.status_code == 200
    assert data == b'first-chunk'


def _audio_bytes(size):
    pattern = b'0123456789abcdef'
    return (pattern * ((size // len(pattern)) + 1))[:size]


def _feed_length(declared):
    parser = RSSParser(base_url='https://minuspod.example')
    episode_id = parser.generate_episode_id('https://example.com/audio.mp3',
                                            'episode-guid')
    feed = """<?xml version="1.0"?>
<rss version="2.0"><channel><title>Example</title><link>https://example.com</link>
<description>Example</description><item><title>Episode</title>
<guid>episode-guid</guid>
<enclosure url="https://example.com/audio.mp3" type="audio/mpeg" length="1" />
</item></channel></rss>"""
    xml = parser.modify_feed(feed, SLUG, declared_sizes={episode_id: declared})
    line = next(line for line in xml.splitlines() if '<enclosure ' in line)
    return int(line.split('length="', 1)[1].split('"', 1)[0])


def _assert_audio_headers(response, total, etag, status, content_range=None):
    assert response.status_code == status
    assert response.headers['Content-Type'] == 'audio/mpeg'
    assert response.headers['Accept-Ranges'] == 'bytes'
    assert response.headers['ETag'] == etag
    if content_range is None:
        assert response.headers['Content-Length'] == str(total)
        assert 'Content-Range' not in response.headers
    else:
        assert response.headers['Content-Range'] == content_range
        length = int(content_range.split('-')[1].split('/')[0]) - int(
            content_range.split(' ')[1].split('-')[0]) + 1
        assert response.headers['Content-Length'] == str(length)


def test_head_get_and_ranges_share_the_whole_audio_contract():
    declared = 4096
    canonical = _audio_bytes(declared)
    _live_episode(declared, canonical)
    etag = streaming_jit.canonical_etag(SLUG, EPISODE, declared)
    with patch('main_app.routes.get_feed_map', return_value=_feed_map()):
        with app.test_client() as client:
            head = client.head(f'/episodes/{SLUG}/{EPISODE}.mp3')
            full = client.get(f'/episodes/{SLUG}/{EPISODE}.mp3')
            full_data = full.get_data()
            first = client.get(f'/episodes/{SLUG}/{EPISODE}.mp3',
                               headers={'Range': 'bytes=0-9'})
            first_data = first.get_data()
            suffix = client.get(f'/episodes/{SLUG}/{EPISODE}.mp3',
                                headers={'Range': 'bytes=-128'})
            suffix_data = suffix.get_data()

    _assert_audio_headers(head, declared, etag, 200)
    _assert_audio_headers(full, declared, etag, 200)
    _assert_audio_headers(first, declared, etag, 206,
                          f'bytes 0-9/{declared}')
    _assert_audio_headers(suffix, declared, etag, 206,
                          f'bytes {declared - 128}-{declared - 1}/{declared}')
    assert full_data == canonical
    assert first_data == canonical[:10]
    assert suffix_data == canonical[-128:]
    assert _feed_length(declared) == int(head.headers['Content-Length'])


def test_resume_joins_the_bytes_written_so_far_with_the_rest():
    declared = 4096
    downloaded = 1000
    canonical = _audio_bytes(declared)
    out_path = _live_episode(declared, canonical, done=False, produced=downloaded)
    etag = streaming_jit.canonical_etag(SLUG, EPISODE, declared)
    with patch('main_app.routes.get_feed_map', return_value=_feed_map()):
        with app.test_client() as client:
            live = client.get(
                f'/episodes/{SLUG}/{EPISODE}.mp3',
                headers={'Range': f'bytes=0-{downloaded - 1}'})
            live_data = live.get_data()

            out_path.write_bytes(canonical)
            set_stream_state(db, SLUG, EPISODE, 'done')

            resumed = client.get(
                f'/episodes/{SLUG}/{EPISODE}.mp3',
                headers={'Range': f'bytes={downloaded}-',
                         'If-Range': etag})
            resumed_data = resumed.get_data()

    assert live.status_code == 206
    assert live.headers['ETag'] == etag
    assert live_data == canonical[:downloaded]
    assert resumed.status_code == 206
    assert resumed.headers['ETag'] == etag
    assert resumed.headers['Content-Range'] == (
        f'bytes {downloaded}-{declared - 1}/{declared}')
    assert live_data + resumed_data == canonical


def test_live_suffix_range_waits_for_the_tail_to_be_written():
    declared = 2048
    canonical = _audio_bytes(declared)
    out_path = _live_episode(
        declared, canonical, done=False, produced=declared - 500)

    def finish():
        time.sleep(0.1)
        out_path.write_bytes(canonical)
        set_stream_state(db, SLUG, EPISODE, 'done')

    producer = threading.Thread(target=finish)
    try:
        producer.start()
        with patch('main_app.routes.get_feed_map', return_value=_feed_map()):
            with app.test_client() as client:
                response = client.get(f'/episodes/{SLUG}/{EPISODE}.mp3',
                                      headers={'Range': 'bytes=-128'})
                data = response.get_data()
    finally:
        producer.join(timeout=5)

    assert not producer.is_alive()
    assert response.status_code == 206
    assert response.headers['Content-Range'] == (
        f'bytes {declared - 128}-{declared - 1}/{declared}')
    assert data == canonical[-128:]


def test_processing_get_does_not_start_another_run_or_truncate_the_stream():
    declared = 512
    canonical = _audio_bytes(declared)
    out_path = _live_episode(declared, canonical, done=False, produced=100)
    before = out_path.read_bytes()
    with patch('main_app.routes.get_feed_map', return_value=_feed_map()), \
         patch('main_app.processing.start_background_processing') as start:
        with app.test_client() as client:
            response = client.get(f'/episodes/{SLUG}/{EPISODE}.mp3',
                                  headers={'Range': 'bytes=0-9'})
            data = response.get_data()
    assert response.status_code == 206
    assert data == canonical[:10]
    assert out_path.read_bytes() == before
    start.assert_not_called()


def test_completed_get_does_not_start_another_run_or_truncate_the_stream():
    declared = 512
    canonical = _audio_bytes(declared)
    db.create_podcast(SLUG, f'local://{SLUG}', feed_type='local')
    db.upsert_episode(SLUG, EPISODE, original_url=f'local://{EPISODE}',
                      title='Episode', status='discovered')
    db.upsert_episode(
        SLUG, EPISODE, status='processed', processed_version=1,
        processed_file=episode_relative_path(EPISODE, 1),
        processed_size_bytes=declared,
    )
    out_path, _ = streaming_jit.stream_paths(storage, SLUG, EPISODE)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(canonical)
    storage.get_episode_path(SLUG, EPISODE, version=1).write_bytes(canonical)
    seed_stream_run(db, SLUG, EPISODE, 'done', declared_size=declared)
    with patch('main_app.routes.get_feed_map', return_value=_feed_map()), \
         patch('main_app.processing.start_background_processing') as start:
        with app.test_client() as client:
            response = client.get(f'/episodes/{SLUG}/{EPISODE}.mp3')
            data = response.get_data()
    assert response.status_code == 200
    assert data == canonical
    assert out_path.read_bytes() == canonical
    start.assert_not_called()


def _new_database(data_dir):
    other = object.__new__(Database)
    other._initialized = False
    Database.__init__(other, data_dir=str(data_dir))
    return other


def test_canonical_identity_first_writer_wins_across_sqlite_connections():
    db.create_podcast(SLUG, f'local://{SLUG}', feed_type='local')
    db.upsert_episode(SLUG, EPISODE, original_url=f'local://{EPISODE}',
                      title='Episode', status='discovered')
    db.request_stream_run(SLUG, EPISODE, requested_at='2026-01-01T00:00:00Z', source='jit')
    other = _new_database(db.data_dir)
    barrier = threading.Barrier(2)

    def resolve(database, duration):
        barrier.wait()
        return streaming_jit.canonical_identity(
            storage, database, SLUG, EPISODE,
            duration_hint=duration, persist=True)

    try:
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            one = pool.submit(resolve, db, 60.0)
            two = pool.submit(resolve, other, 120.0)
            first, second = one.result(), two.result()
    finally:
        other.get_connection().close()

    assert first['declared_size'] == second['declared_size']
    assert db.get_stream_run(SLUG, EPISODE)['declared_size'] == first['declared_size']
    assert first['etag'] == second['etag']


@patch.object(streaming_jit, '_reader_can_wait', new=lambda *a, **kw: True)
def test_random_ranges_always_return_the_canonical_slice(temp_dir):
    declared = 5000
    canonical = _audio_bytes(declared)
    rng = random.Random(1234)
    out_path = str(temp_dir + '/stream.mp3')
    db.create_podcast(SLUG, f'local://{SLUG}', feed_type='local')
    for _ in range(20):
        produced = rng.randint(0, declared)
        start = rng.randint(0, declared - 1)
        end = rng.randint(start, declared - 1)
        with open(out_path, 'wb') as f:
            f.write(canonical[:produced])
        seed_stream_run(db, SLUG, EPISODE, 'streaming', declared_size=declared)
        got = []

        def consume():
            got.append(b''.join(streaming_jit.stream_hold_generator(
                None, db, SLUG, EPISODE, start=start, end=end)))

        with patch.object(streaming_jit, 'stream_paths',
                          side_effect=lambda storage, slug, episode_id: (
                              out_path, out_path + '.json')):
            thread = threading.Thread(target=consume)
            thread.start()
            time.sleep(0.02)
            with open(out_path, 'wb') as f:
                f.write(canonical)
            set_stream_state(db, SLUG, EPISODE, 'done')
            thread.join(timeout=5)

        assert not thread.is_alive()
        assert got == [canonical[start:end + 1]]


def test_feed_builder_uses_the_declared_length_for_an_unprocessed_episode():
    declared = streaming_jit.declared_size_from_hints(120.0, 1_000_000, '64k')
    feed = """<?xml version="1.0"?>
<rss version="2.0" xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd">
<channel><title>Example</title><link>https://example.com</link>
<description>Example</description><item><title>Episode</title>
<guid>episode-guid</guid><itunes:duration>120</itunes:duration>
<enclosure url="https://example.com/audio.mp3" type="audio/mpeg" length="1000000" />
</item></channel></rss>"""
    db.create_podcast(SLUG, 'https://example.com/feed.xml',
                      feed_type='subscribed', title='Example')
    db.update_podcast(SLUG, only_expose_processed_episodes=0)
    db.set_setting('stream_jit_enabled', 'true')
    db.set_setting('stream_bitrate', '64k')
    db.set_setting('only_expose_processed_default', 'false')
    parser = RSSParser()
    parsed = parser.parse_feed(feed, source=SLUG)
    from main_app.feeds import _build_and_save_served_rss
    _build_and_save_served_rss(SLUG, feed, parsed, db.get_podcast_by_slug(SLUG))
    saved = storage.get_rss(SLUG)
    assert f'length="{declared}"' in saved


def test_if_range_matching_etag_returns_the_requested_partial():
    declared = 2048
    canonical = _audio_bytes(declared)
    _live_episode(declared, canonical)
    etag = streaming_jit.canonical_etag(SLUG, EPISODE, declared)
    with patch('main_app.routes.get_feed_map', return_value=_feed_map()):
        with app.test_client() as client:
            response = client.get(
                f'/episodes/{SLUG}/{EPISODE}.mp3',
                headers={'Range': 'bytes=10-19', 'If-Range': etag},
            )
            data = response.get_data()
    assert response.status_code == 206
    assert data == canonical[10:20]


def test_weak_if_range_does_not_match_a_strong_etag():
    declared = 2048
    canonical = _audio_bytes(declared)
    _live_episode(declared, canonical)
    etag = streaming_jit.canonical_etag(SLUG, EPISODE, declared)
    with patch('main_app.routes.get_feed_map', return_value=_feed_map()):
        with app.test_client() as client:
            response = client.get(
                f'/episodes/{SLUG}/{EPISODE}.mp3',
                headers={'Range': 'bytes=10-19', 'If-Range': f'W/{etag}'},
            )
            data = response.get_data()
    assert response.status_code == 200
    assert data == canonical


def test_multi_range_is_deliberately_ignored_with_a_full_200():
    declared = 512
    canonical = _audio_bytes(declared)
    _live_episode(declared, canonical)
    with patch('main_app.routes.get_feed_map', return_value=_feed_map()):
        with app.test_client() as client:
            response = client.get(
                f'/episodes/{SLUG}/{EPISODE}.mp3',
                headers={'Range': 'bytes=0-1,4-5'})
            data = response.get_data()
    assert response.status_code == 200
    assert data == canonical


# --- the serve route's start decision ---

OTHER = 'abcdef654321'


def _ep_data():
    return {'id': EPISODE, 'url': f'local://{EPISODE}', 'title': 'Episode', 'description': None,
            'artwork_url': None, 'published': None, 'rss_duration': 120.0, 'enclosure_length': 1_000_000}


def _unprocessed(*, enabled='true', slots='1'):
    db.set_setting('stream_jit_enabled', enabled)
    db.set_setting('stream_slots', slots)
    set_processing_paused(False, db)
    db.create_podcast(SLUG, f'local://{SLUG}', feed_type='local')
    for eid in (EPISODE, OTHER):
        db.upsert_episode(SLUG, eid, original_url=f'local://{eid}', title='Episode', status='discovered')


def _finished_stream_files(declared=64):
    out_path, _ = streaming_jit.stream_paths(storage, SLUG, EPISODE)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(_audio_bytes(declared))
    seed_stream_run(db, SLUG, EPISODE, 'done', declared_size=declared, retired=True)
    return _audio_bytes(declared)


def _get(method='get', relay=False, headers=None, start=(False, 'queue_busy:other:x')):
    with patch('main_app.routes.get_feed_map', return_value=_feed_map()), \
         patch('main_app.routes._lookup_episode', return_value=(_ep_data(), 'Podcast')), \
         patch('main_app.routes.is_culvert_request', return_value=relay), \
         patch('main_app.processing.start_background_processing', return_value=start) as mock_start:
        with app.test_client() as client:
            response = getattr(client, method)(f'/episodes/{SLUG}/{EPISODE}.mp3', headers=headers or {})
            data = response.get_data()
    return response, data, mock_start


def _requested():
    """'stream' while the episode has a stream row or a stream-lane queue row, else None."""
    return 'stream' if db.get_stream_run(SLUG, EPISODE) or _lane() == 'stream' else None


def _lane():
    return db.get_queue_row_lane(SLUG, EPISODE)


def _classic_503(response, mock_start):
    assert response.status_code == 503
    assert response.get_json()['status'] == 'queued'
    assert mock_start.call_count == 1
    assert 'lane' not in mock_start.call_args.kwargs
    assert _lane() != 'stream'


def test_no_free_stream_slot_gives_the_classic_503_and_no_requested():
    _unprocessed()
    assert ProcessingQueue().acquire(SLUG, OTHER, lane=LANE_STREAM)
    response, _, mock_start = _get()
    _classic_503(response, mock_start)
    assert db.has_open_queue_row(SLUG, EPISODE)


def test_paused_gives_the_classic_503_and_no_requested():
    _unprocessed()
    set_processing_paused(True, db)
    try:
        response, _, mock_start = _get(start=(False, 'processing_paused'))
    finally:
        set_processing_paused(False, db)
    _classic_503(response, mock_start)


@pytest.mark.parametrize('enabled,slots', [('false', '1'), ('true', '0')])
def test_switch_off_or_zero_slots_behaves_as_without_streaming(enabled, slots):
    _unprocessed(enabled=enabled, slots=slots)
    response, _, mock_start = _get()
    _classic_503(response, mock_start)


def test_a_free_slot_requests_starts_in_the_stream_lane_and_holds():
    _unprocessed()
    canonical = _finished_stream_files()
    response, data, mock_start = _get(start=(True, 'started'))
    assert response.status_code == 200
    assert data == canonical
    assert mock_start.call_count == 1
    assert mock_start.call_args.kwargs['lane'] == LANE_STREAM
    assert _requested() == 'stream'


def test_a_refused_start_withdraws_the_request_and_falls_through_to_the_classic_path():
    _unprocessed()
    response, _, mock_start = _get(start=(False, 'rate_limit_paused'))
    assert response.status_code == 503
    assert mock_start.call_count == 2
    assert mock_start.call_args_list[0].kwargs['lane'] == LANE_STREAM
    assert 'lane' not in mock_start.call_args_list[1].kwargs
    assert _requested() is None


def test_a_follower_hands_the_requested_episode_to_the_leader_and_holds():
    _unprocessed()
    canonical = _finished_stream_files()
    response, data, mock_start = _get(start=(False, 'queue_only'))
    assert response.status_code == 200 and data == canonical
    assert mock_start.call_count == 1
    assert _requested() == 'stream'
    assert db.has_open_queue_row(SLUG, EPISODE, lane='stream')


def test_a_second_listener_joins_the_running_stream():
    _unprocessed()
    canonical = _finished_stream_files()
    db.upsert_episode(SLUG, EPISODE, status='processing')
    assert ProcessingQueue().acquire(SLUG, EPISODE, lane=LANE_STREAM)
    for _ in range(2):
        response, data, mock_start = _get()
        assert response.status_code == 200 and data == canonical
        mock_start.assert_not_called()


def _waiting_stream(produced=64, declared=64):
    """A stream whose run went waiting: a waiting stream row, no lease, no queue row."""
    canonical = _finished_stream_files(declared)
    out_path, _ = streaming_jit.stream_paths(storage, SLUG, EPISODE)
    out_path.write_bytes(canonical[:produced])
    seed_stream_run(db, SLUG, EPISODE, 'waiting', declared_size=declared,
                    stream_format={'bitrate': '64k', 'channels': 1, 'sample_rate': 24000})
    db.upsert_episode(SLUG, EPISODE, status='processing')
    return canonical


def test_a_second_request_joins_a_waiting_stream():
    _unprocessed()
    canonical = _waiting_stream()
    response, data, mock_start = _get()
    assert response.status_code == 200 and data == canonical
    mock_start.assert_not_called()


def test_a_request_joining_a_waiting_stream_resumes_it_when_it_needs_more_bytes():
    _unprocessed()
    canonical = _waiting_stream(produced=10)
    out_path, _ = streaming_jit.stream_paths(storage, SLUG, EPISODE)

    def resume(*args, **kwargs):
        out_path.write_bytes(canonical)
        set_stream_state(db, SLUG, EPISODE, 'done')
        return 'started'

    with patch('streaming_jit.request_stream_start', side_effect=resume) as ask:
        response, data, _ = _get()
    assert response.status_code == 200 and data == canonical
    assert ask.call_count == 1
    assert ask.call_args.kwargs['relay'] is False
    # The processing branch has no feed lookup: the start reads the stored rows.
    assert ask.call_args.kwargs['source'] is None


def test_a_paused_stream_is_served_its_preview_but_not_joined_as_in_flight():
    _unprocessed()
    _waiting_stream()
    set_stream_state(db, SLUG, EPISODE, 'paused')
    db.upsert_episode(SLUG, EPISODE, reprocess_mode='reprocess')
    assert decide(db, storage, SLUG, EPISODE) == streaming_jit.SERVE_HOLD
    assert not streaming_jit.stream_in_flight(db, SLUG, EPISODE)


def _request(start=(True, 'started')):
    with patch('main_app.processing.start_background_processing', return_value=start) as mock_start:
        outcome = streaming_jit.request_stream_start(db, storage, SLUG, EPISODE, relay=False)
    return outcome, mock_start


def test_request_stream_start_starts_in_the_stream_lane():
    _unprocessed()
    outcome, mock_start = _request()
    assert outcome == 'started'
    assert mock_start.call_args.kwargs['lane'] == LANE_STREAM
    assert mock_start.call_args.args[:3] == (SLUG, EPISODE, f'local://{EPISODE}')
    assert _requested() == 'stream'


def test_request_stream_start_hands_a_follower_start_to_the_leader():
    _unprocessed()
    outcome, _ = _request(start=(False, 'queue_only'))
    assert outcome == 'queued'
    assert db.has_open_queue_row(SLUG, EPISODE, lane='stream')


@pytest.mark.parametrize('relay,enabled', [(True, 'true'), (False, 'false')])
def test_request_stream_start_refuses_what_is_not_eligible(relay, enabled):
    _unprocessed(enabled=enabled)
    with patch('main_app.processing.start_background_processing') as mock_start:
        assert streaming_jit.request_stream_start(db, storage, SLUG, EPISODE, relay=relay) is None
    mock_start.assert_not_called()
    assert _requested() is None


def test_request_stream_start_refuses_while_paused_or_without_a_slot():
    _unprocessed()
    set_processing_paused(True, db)
    try:
        outcome, mock_start = _request()
    finally:
        set_processing_paused(False, db)
    assert outcome is None
    mock_start.assert_not_called()
    assert ProcessingQueue().acquire(SLUG, OTHER, lane=LANE_STREAM)
    outcome, mock_start = _request()
    assert outcome is None
    mock_start.assert_not_called()


def test_a_paused_stream_is_resumed_and_a_refused_resume_queues_nothing_for_the_stream_lane():
    _unprocessed()
    _waiting_stream()
    set_stream_state(db, SLUG, EPISODE, 'paused')
    db.upsert_episode(SLUG, EPISODE, status='streamed', reprocess_mode=None)
    outcome, _ = _request(start=(False, 'queue_busy:other:x'))
    assert outcome is None
    assert _lane() is None
    outcome, _ = _request()
    assert outcome == 'started'


def test_a_finished_stream_is_never_restarted():
    _unprocessed()
    _finished_stream_files()
    db.upsert_episode(SLUG, EPISODE, status='streamed', reprocess_mode=None)
    outcome, mock_start = _request()
    assert outcome is None
    mock_start.assert_not_called()
    assert _lane() is None


def test_a_waiting_stream_nobody_listens_to_goes_to_the_normal_queue():
    _unprocessed()
    _waiting_stream()
    assert streaming_jit.settle_waiting_streams(db, storage) == 0
    assert db.get_stream_run(SLUG, EPISODE)['idle_since'] is not None
    set_stream_state(db, SLUG, EPISODE, 'waiting', idle_since=time.time() - 200)
    assert streaming_jit.settle_waiting_streams(db, storage) == 1
    assert db.get_stream_run(SLUG, EPISODE)['state'] == 'paused'
    assert _lane() is None
    assert db.get_episode(SLUG, EPISODE)['status'] == 'streamed'
    assert db.has_open_queue_row(SLUG, EPISODE)


def test_a_waiting_stream_nobody_listens_to_keeps_its_preview_when_the_followup_is_off():
    _unprocessed()
    _waiting_stream()
    db.set_setting('stream_followup_enabled', 'false')
    set_stream_state(db, SLUG, EPISODE, 'waiting', idle_since=time.time() - 200)
    assert streaming_jit.settle_waiting_streams(db, storage) == 1
    assert db.get_stream_run(SLUG, EPISODE)['state'] == 'paused'
    assert db.get_episode(SLUG, EPISODE)['status'] == 'streamed'
    assert not db.has_open_queue_row(SLUG, EPISODE)


def _kept_paused_preview(produced=10, declared=64):
    """A preview kept by the follow-up switch: paused, episode streamed, no queue row, partial file."""
    _unprocessed()
    canonical = _waiting_stream(produced=produced, declared=declared)
    set_stream_state(db, SLUG, EPISODE, 'paused')
    db.upsert_episode(SLUG, EPISODE, status='streamed', reprocess_mode=None)
    db.set_setting('stream_followup_enabled', 'false')
    assert not db.has_open_queue_row(SLUG, EPISODE)
    return canonical


def _read_kept_preview(may_start=None, declared=64):
    seen = []
    with pytest.raises(streaming_jit.StreamTruncated):
        for chunk in streaming_jit.stream_hold_generator(
                storage, db, SLUG, EPISODE, start=0, end=declared - 1, may_start=may_start):
            seen.append(chunk)
    return b''.join(seen)


def test_a_reader_resumes_a_kept_paused_preview_when_a_slot_is_free_and_queues_no_normal_run():
    canonical = _kept_paused_preview()
    out_path, _ = streaming_jit.stream_paths(storage, SLUG, EPISODE)

    def resume(*args, **kwargs):
        out_path.write_bytes(canonical)
        set_stream_state(db, SLUG, EPISODE, 'done')
        return 'started'

    with patch('streaming_jit.request_stream_start', side_effect=resume) as ask:
        data = b''.join(streaming_jit.stream_hold_generator(storage, db, SLUG, EPISODE))
    assert data == canonical and ask.call_count == 1
    assert not db.has_open_queue_row(SLUG, EPISODE)


def test_a_kept_paused_preview_with_streaming_turned_off_queues_the_normal_run_on_the_next_request():
    _kept_paused_preview()
    db.set_setting('stream_jit_enabled', 'false')
    response, _, mock_start = _get()
    assert response.status_code == 503 and response.get_json()['status'] == 'queued'
    assert 'lane' not in mock_start.call_args.kwargs
    assert db.has_open_queue_row(SLUG, EPISODE) and _lane() is None


def test_a_reader_on_a_kept_paused_preview_queues_the_normal_run_when_streaming_is_turned_off_mid_read():
    _kept_paused_preview()
    db.set_setting('stream_jit_enabled', 'false')
    assert _read_kept_preview() == _audio_bytes(64)[:10]
    assert db.has_open_queue_row(SLUG, EPISODE) and _lane() is None
    assert db.get_stream_run(SLUG, EPISODE)['state'] == 'paused'
    assert db.get_episode(SLUG, EPISODE)['status'] == 'streamed'


def test_a_reader_on_a_kept_paused_preview_queues_the_normal_run_when_the_resume_is_refused_for_good():
    _kept_paused_preview()
    with patch('streaming_jit.request_stream_start', return_value=None):
        assert _read_kept_preview() == _audio_bytes(64)[:10]
    assert db.has_open_queue_row(SLUG, EPISODE) and _lane() is None


def test_a_busy_slot_or_paused_processing_leaves_a_kept_paused_preview_resumable_with_no_normal_run():
    _kept_paused_preview()
    run_id = ProcessingQueue().acquire(SLUG, OTHER, lane=LANE_STREAM)
    assert run_id
    assert _read_kept_preview() == _audio_bytes(64)[:10]
    assert not db.has_open_queue_row(SLUG, EPISODE)
    ProcessingQueue().release(run_id)
    set_processing_paused(True, db)
    try:
        assert _read_kept_preview() == _audio_bytes(64)[:10]
    finally:
        set_processing_paused(False, db)
    assert not db.has_open_queue_row(SLUG, EPISODE)


@pytest.mark.parametrize('followup', ['false', 'true'])
@pytest.mark.parametrize('state', ['done', 'paused'])
def test_a_full_hold_cap_answers_a_kept_preview_503_without_starting_or_queueing_a_run(state, followup):
    canonical = _kept_paused_preview(produced=64)
    set_stream_state(db, SLUG, EPISODE, state)
    db.set_setting('stream_followup_enabled', followup)
    db.set_setting('stream_holds_per_worker', '1')
    assert streaming_jit.reserve_hold(1)
    try:
        response, _, mock_start = _get()
        head, _, head_start = _get('head')
    finally:
        streaming_jit.release_hold()
    assert response.status_code == 503 and response.headers['Retry-After'] == '5'
    mock_start.assert_not_called()
    assert not db.has_open_queue_row(SLUG, EPISODE)
    assert head.status_code == 200 and head.headers['ETag']
    head_start.assert_not_called()
    response, data, mock_start = _get()
    assert response.status_code == 200 and data == canonical
    mock_start.assert_not_called()


def test_a_full_hold_cap_still_lets_a_request_that_would_start_a_stream_fall_through():
    _unprocessed()
    db.set_setting('stream_holds_per_worker', '1')
    assert streaming_jit.reserve_hold(1)
    try:
        response, _, mock_start = _get()
    finally:
        streaming_jit.release_hold()
    _classic_503(response, mock_start)


def test_a_reader_who_may_not_start_processing_queues_nothing_for_a_kept_paused_preview():
    _kept_paused_preview()
    assert _read_kept_preview(may_start=lambda: False) == _audio_bytes(64)[:10]
    assert not db.has_open_queue_row(SLUG, EPISODE)


def test_the_normal_run_of_a_kept_paused_preview_is_queued_once_and_not_over_a_retired_stream():
    _kept_paused_preview()
    assert db.queue_kept_preview_run(SLUG, EPISODE, 5) is True
    assert db.queue_kept_preview_run(SLUG, EPISODE, 5) is False
    assert db.has_open_queue_row(SLUG, EPISODE)
    db.close_queue_rows_for_episode(SLUG, EPISODE)
    db.retire_stream_run(SLUG, EPISODE, published=True)
    assert db.queue_kept_preview_run(SLUG, EPISODE, 5) is False


def test_a_waiting_stream_with_a_listener_is_left_alone():
    _unprocessed()
    _waiting_stream()
    set_stream_state(db, SLUG, EPISODE, 'waiting', idle_since=time.time() - 200)
    db.upsert_stream_listener('lst', SLUG, EPISODE, read_offset=0, wanted_offset=0)
    try:
        assert streaming_jit.settle_waiting_streams(db, storage) == 0
    finally:
        db.delete_stream_listener('lst')
    assert db.get_stream_run(SLUG, EPISODE)['state'] == 'waiting'
    assert db.get_stream_run(SLUG, EPISODE)['idle_since'] is None
    assert _requested() == 'stream'


@pytest.mark.parametrize('race', [True, False])
def test_the_loser_of_a_slot_race_joins_the_winner_without_withdrawing_its_request(race):
    _unprocessed()
    canonical = _finished_stream_files()
    assert ProcessingQueue().acquire(SLUG, EPISODE, lane=LANE_STREAM)
    # race: both requests saw a free slot; otherwise the winner's lease already fills it
    with patch('streaming_jit.stream_admission_block', return_value=None if race else 'no_slot'):
        response, data, _ = _get(start=(False, 'already_processing'))
    assert response.status_code == 200 and data == canonical
    assert _requested() == 'stream'


def test_relay_requests_get_the_classic_503_in_every_branch():
    _unprocessed()
    canonical = _finished_stream_files()
    # start branch: no stream request, no stream-lane start
    response, _, mock_start = _get(relay=True, start=(False, 'queue_busy:other:x'))
    _classic_503(response, mock_start)
    # already-processing branch while a stream for the episode runs
    assert ProcessingQueue().acquire(SLUG, EPISODE, lane=LANE_STREAM)
    response, data, mock_start = _get(relay=True, start=(False, 'already_processing'))
    assert response.status_code == 503
    assert data != canonical
    original = storage.get_original_path(SLUG, EPISODE)
    original.parent.mkdir(parents=True, exist_ok=True)
    original.write_bytes(b'orig')
    # HEAD: the declared stream size is never advertised
    head, _, mock_start = _get('head', relay=True)
    assert head.headers.get('Content-Length') == '4'
    assert 'ETag' not in head.headers
    mock_start.assert_not_called()


def test_relay_to_a_processing_stream_gets_no_hold():
    _unprocessed()
    canonical = _finished_stream_files()
    db.upsert_episode(SLUG, EPISODE, status='processing')
    assert ProcessingQueue().acquire(SLUG, EPISODE, lane=LANE_STREAM)
    response, data, mock_start = _get(relay=True)
    assert response.status_code == 503
    assert data != canonical
    mock_start.assert_not_called()


def test_a_head_before_processing_declares_the_stream_size_only_when_eligible():
    _unprocessed(enabled='false')
    original = storage.get_original_path(SLUG, EPISODE)
    original.parent.mkdir(parents=True, exist_ok=True)
    original.write_bytes(b'orig')
    off, _, _ = _get('head')
    assert off.headers['Content-Length'] == '4'
    db.set_setting('stream_jit_enabled', 'true')
    db.set_setting('stream_slots', '0')
    zero, _, _ = _get('head')
    assert zero.headers['Content-Length'] == '4'
    db.set_setting('stream_slots', '1')
    on, _, _ = _get('head')
    assert on.headers['Content-Length'] != '4'
    assert 'ETag' in on.headers


def test_an_unprocessed_episode_holds_only_for_a_running_lease_an_open_stream_lane_row_or_a_waiting_stream():
    _unprocessed()
    queue = ProcessingQueue()
    url = f'local://{EPISODE}'
    hold, start = streaming_jit.SERVE_HOLD, streaming_jit.SERVE_START

    assert decide(db, storage, SLUG, EPISODE) == start
    db.upsert_episode_for_processing(SLUG, EPISODE, url, title='Episode')
    assert decide(db, storage, SLUG, EPISODE) == start  # an ordinary queued run is not a stream
    db.upsert_episode_for_processing(SLUG, EPISODE, url, title='Episode', lane=LANE_STREAM)
    assert decide(db, storage, SLUG, EPISODE) == hold  # handed to the leader's stream lane
    db.upsert_episode_for_processing(SLUG, EPISODE, url, title='Episode')
    assert decide(db, storage, SLUG, EPISODE) == start  # lane replaced: just a queued normal run
    db.close_queue_rows_for_episode(SLUG, EPISODE)
    seed_stream_run(db, SLUG, EPISODE, 'waiting')
    assert decide(db, storage, SLUG, EPISODE) == hold  # waiting for its next reader
    set_stream_state(db, SLUG, EPISODE, 'waiting', retired=1)
    assert decide(db, storage, SLUG, EPISODE) == start
    run_id = queue.acquire(SLUG, EPISODE, lane=LANE_STREAM)
    assert decide(db, storage, SLUG, EPISODE) == hold and streaming_jit.stream_running(SLUG, EPISODE)
    queue.release(run_id)
    assert decide(db, storage, SLUG, EPISODE) == start


def test_a_main_lane_run_is_not_a_running_stream():
    _unprocessed()
    assert ProcessingQueue().acquire(SLUG, EPISODE, main_limit=1)
    assert not streaming_jit.stream_running(SLUG, EPISODE)
    assert not streaming_jit.stream_in_flight(db, SLUG, EPISODE)


@pytest.mark.parametrize('setup,message', [
    (dict(), None),
    (dict(enabled='false'), 'Streaming is not available'),
    (dict(slots='0'), 'Streaming is not available'),
    (dict(paused=True), 'paused'),
    (dict(full=True), 'No stream slot is free'),
])
def test_the_player_reprocess_mode_refuses_with_a_409_and_requests_nothing(setup, message):
    from api.episodes.runs import _check_streaming_preconditions
    _unprocessed(enabled=setup.get('enabled', 'true'), slots=setup.get('slots', '1'))
    if setup.get('paused'):
        set_processing_paused(True, db)
    if setup.get('full'):
        assert ProcessingQueue().acquire(SLUG, OTHER, lane=LANE_STREAM)
    try:
        with app.app_context():
            result = _check_streaming_preconditions(db, SLUG, EPISODE, db.get_episode(SLUG, EPISODE))
            if message is None:
                assert result is None
            else:
                assert result.status_code == 409
                assert message in result.get_json()['error']
    finally:
        set_processing_paused(False, db)
    assert _lane() != 'stream'


@pytest.fixture(params=['no_resume', 'normal_run'])
def paused_preview(request):
    """A paused preview of 1500 bytes that declared 4096, which no reader can resume."""
    canonical = _audio_bytes(4096)
    out_path = _live_episode(4096, canonical, done=False, produced=1500, lease=False)
    if request.param == 'no_resume':
        set_stream_state(db, SLUG, EPISODE, 'paused', no_resume=1)
        yield canonical[:1500]
    else:
        set_stream_state(db, SLUG, EPISODE, 'paused')
        with patch.object(ProcessingQueue, 'is_processing', return_value=True):
            yield canonical[:1500]
    assert out_path.exists()


def test_a_paused_preview_is_served_at_its_actual_size_for_get_head_and_range(paused_preview):
    etag = streaming_jit.canonical_etag(SLUG, EPISODE, 1500)
    url = f'/episodes/{SLUG}/{EPISODE}.mp3'
    with patch('main_app.routes.get_feed_map', return_value=_feed_map()):
        with app.test_client() as client:
            head = client.head(url)
            full = client.get(url)
            full_data = full.get_data()
            ranged = client.get(url, headers={'Range': 'bytes=1000-'})
            ranged_data = ranged.get_data()
            first = client.get(url, headers={'Range': 'bytes=0-99'})
            first_data = first.get_data()

    assert head.status_code == 200 and head.headers['Content-Length'] == '1500'
    assert head.headers['ETag'] == etag
    assert full.status_code == 200 and full.headers['ETag'] == etag
    assert full.headers['Content-Length'] == '1500' and full_data == paused_preview
    assert ranged.status_code == 206 and ranged.headers['ETag'] == etag
    assert ranged.headers['Content-Range'] == 'bytes 1000-1499/1500'
    assert ranged_data == paused_preview[1000:]
    assert first.status_code == 206 and first.headers['Content-Range'] == 'bytes 0-99/1500'
    assert first_data == paused_preview[:100]


def test_a_paused_stream_a_reader_can_resume_keeps_its_declared_size():
    _live_episode(4096, _audio_bytes(4096), done=False, produced=1500, lease=False)
    set_stream_state(db, SLUG, EPISODE, 'paused')
    identity = streaming_jit.canonical_identity(storage, db, SLUG, EPISODE)
    assert identity['declared_size'] == 4096


def test_a_stream_that_fails_before_its_first_byte_answers_503_not_an_empty_200():
    _live_episode(4096, _audio_bytes(4096), done=False, produced=0)

    def empty(*args, **kwargs):
        return iter(())

    with patch('main_app.routes.get_feed_map', return_value=_feed_map()), \
            patch.object(streaming_jit, 'stream_hold_generator', side_effect=empty):
        with app.test_client() as client:
            response = client.get(f'/episodes/{SLUG}/{EPISODE}.mp3')

    assert response.status_code == 503
    assert response.headers['Retry-After'] == '30'
    assert 'Content-Length' not in response.headers or response.headers['Content-Length'] != '4096'
    assert streaming_jit.active_holds() == 0


def test_a_bounded_hold_that_ends_short_raises_instead_of_ending_cleanly():
    _live_episode(100, _audio_bytes(100), done=False, produced=10, lease=False)
    set_stream_state(db, SLUG, EPISODE, 'error', error='boom')
    seen = []

    with pytest.raises(streaming_jit.StreamTruncated):
        for chunk in streaming_jit.stream_hold_generator(storage, db, SLUG, EPISODE, start=0, end=99):
            seen.append(chunk)

    assert b''.join(seen) == _audio_bytes(100)[:10]


def test_a_range_past_the_end_logs_at_info_like_a_404(caplog):
    from main_app.routes import log_request_detailed

    @log_request_detailed
    def view():
        raise RequestedRangeNotSatisfiable(10)

    with caplog.at_level(logging.DEBUG), app.test_request_context('/episodes/x/y.mp3'):
        with pytest.raises(RequestedRangeNotSatisfiable):
            view()

    records = [r for r in caplog.records if '416' in r.getMessage()]
    assert records and all(r.levelno == logging.INFO for r in records)


def test_a_stream_that_never_starts_answers_503_with_retry_after_and_frees_its_hold():
    _live_episode(4096, _audio_bytes(4096), done=False, produced=0, lease=False)
    set_stream_state(db, SLUG, EPISODE, 'error', error='audio download timed out')

    with patch('main_app.routes.get_feed_map', return_value=_feed_map()):
        with app.test_client() as client:
            response = client.get(f'/episodes/{SLUG}/{EPISODE}.mp3')

    assert response.status_code == 503
    assert response.headers['Retry-After'] == '30'
    assert streaming_jit.active_holds() == 0


def test_a_truncated_stream_is_a_connection_reset_the_server_treats_as_a_client_disconnect():
    exc = streaming_jit.StreamTruncated('x')
    assert isinstance(exc, ConnectionResetError) and exc.errno == errno.ECONNRESET


def test_a_truncated_stream_logs_one_warning_naming_the_episode(caplog):
    _live_episode(100, _audio_bytes(100), done=False, produced=10, lease=False)
    set_stream_state(db, SLUG, EPISODE, 'error', error='boom')

    with caplog.at_level(logging.DEBUG, logger='podcast.streaming'):
        with pytest.raises(streaming_jit.StreamTruncated):
            list(streaming_jit.stream_hold_generator(storage, db, SLUG, EPISODE, start=0, end=99))

    lines = [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert len(lines) == 1 and lines[0].levelno == logging.WARNING
    assert EPISODE in lines[0].getMessage() and 'stream ended early, connection dropped' in lines[0].getMessage()


def _clock_at(now):
    """streaming_jit's clock reading ``now`` for wall time."""
    return patch.object(streaming_jit, 'time', SimpleNamespace(time=lambda: now, monotonic=time.monotonic,
                                                               sleep=time.sleep))


def _stream_state():
    """(run state, episode status, open queue lane or None, live lease) as an observer sees them."""
    run = db.get_stream_run(SLUG, EPISODE)
    return (run['state'], db.get_episode(SLUG, EPISODE)['status'], _lane(),
            streaming_jit.stream_running(SLUG, EPISODE))


def _stranded():
    """A processing episode with a stream row, no queue row and no live run: nothing would ever move it."""
    state, status, lane, running = _stream_state()
    return status == 'processing' and lane is None and not running


def test_a_waiting_stream_keeps_its_episode_reachable_while_the_listener_is_away_and_returns():
    _unprocessed()
    out_path, _ = streaming_jit.stream_paths(storage, SLUG, EPISODE)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(b'x' * 64)
    db.begin_stream_run(SLUG, EPISODE, resuming=False, prior_status='discovered')
    db.upsert_episode_for_processing(SLUG, EPISODE, f'local://{EPISODE}', 'Episode', lane=LANE_STREAM)
    db.record_stream_chunk(SLUG, EPISODE, output_seconds=30.0, ads_removed=0, ads_seconds=0.0)
    db.upsert_stream_listener('lst', SLUG, EPISODE, read_offset=0, wanted_offset=0)
    assert _stream_state() == ('streaming', 'processing', 'stream', False)

    db.enter_stream_waiting(SLUG, EPISODE)
    assert _stream_state() == ('waiting', 'streamed', None, False)
    assert streaming_jit.settle_waiting_streams(db, storage) == 0
    assert db.get_stream_run(SLUG, EPISODE)['idle_since'] is None

    db.delete_stream_listener('lst')
    now = time.time()
    with _clock_at(now):
        assert streaming_jit.settle_waiting_streams(db, storage) == 0
    with _clock_at(now + 20):
        assert streaming_jit.settle_waiting_streams(db, storage) == 0
    assert _stream_state() == ('waiting', 'streamed', None, False)
    assert not _stranded()
    run = db.get_stream_run(SLUG, EPISODE)
    assert run['idle_since'] == pytest.approx(now) and not run['retired']
    assert streaming_jit.decide_serve(
        db, storage, SLUG, EPISODE, db.get_podcast_by_slug(SLUG), db.get_episode_stream_state(SLUG, EPISODE),
        relay=False, head=False, may_start=lambda: True) == streaming_jit.SERVE_HOLD

    db.upsert_stream_listener('lst', SLUG, EPISODE, read_offset=0, wanted_offset=0)
    try:
        outcome, _ = _request(start=(False, 'queue_only'))
        assert outcome == 'queued'
        assert _stream_state() == ('waiting', 'streamed', 'stream', False)
        with _clock_at(now + 30):
            assert streaming_jit.settle_waiting_streams(db, storage) == 0
        assert db.get_stream_run(SLUG, EPISODE)['idle_since'] is None
    finally:
        db.delete_stream_listener('lst')

    db.begin_stream_run(SLUG, EPISODE, resuming=True, prior_status='discovered')
    assert ProcessingQueue().acquire(SLUG, EPISODE, lane=LANE_STREAM)
    assert not _stranded() and _stream_state()[3] is True


def test_a_waiting_stream_nobody_returns_to_ends_on_the_normal_queue_not_stranded():
    _unprocessed()
    out_path, _ = streaming_jit.stream_paths(storage, SLUG, EPISODE)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(b'x' * 64)
    db.begin_stream_run(SLUG, EPISODE, resuming=False, prior_status='discovered')
    db.enter_stream_waiting(SLUG, EPISODE)
    now = time.time()
    with _clock_at(now):
        streaming_jit.settle_waiting_streams(db, storage)
    with _clock_at(now + streaming_jit.LISTENER_ABANDON_SECONDS + 1):
        assert streaming_jit.settle_waiting_streams(db, storage) == 1
    assert _stream_state() == ('paused', 'streamed', None, False)
    assert db.has_open_queue_row(SLUG, EPISODE) and not db.has_open_queue_row(SLUG, EPISODE, lane='stream')


def test_reprocess_streaming_rejects_published_episode_with_409_and_resets_stale_on_unprocessed():
    _unprocessed()
    created = db.create_api_token('reprocess-stream-test')
    headers = {'Authorization': f"Bearer {created['token']}"}
    try:
        # Episode with processed_file gets 409.
        db.upsert_episode(SLUG, EPISODE, status='processed', processed_file=f'episodes/{EPISODE}-v1.mp3')
        with app.test_client() as client:
            rejected = client.post(
                f'/api/v1/episodes/{SLUG}/{EPISODE}/reprocess',
                json={'mode': 'streaming'}, headers=headers)
        assert rejected.status_code == 409

        # Unpublished episode with stale stream state clears it and creates a fresh stream_runs row on follower queue_only.
        db.upsert_episode(SLUG, EPISODE, status='discovered', processed_file=None)
        out_path, _ = streaming_jit.stream_paths(storage, SLUG, EPISODE)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(b'stale-preview')
        seed_stream_run(db, SLUG, EPISODE, 'error', error='old failure')
        with patch('main_app.processing.start_background_processing', return_value=(False, 'queue_only')):
            with app.test_client() as client:
                accepted = client.post(
                    f'/api/v1/episodes/{SLUG}/{EPISODE}/reprocess',
                    json={'mode': 'streaming'}, headers=headers)
        assert accepted.status_code == 202
        assert not out_path.exists()
        run = db.get_stream_run(SLUG, EPISODE)
        assert run is not None and run['state'] == 'fetching' and run['error'] is None
        assert db.get_queue_row_lane(SLUG, EPISODE) == LANE_STREAM
    finally:
        db.revoke_api_token(created['id'])


def test_reprocess_streaming_refuses_with_409_while_a_stream_is_in_flight_and_keeps_its_files():
    _unprocessed()
    out_path, _ = streaming_jit.stream_paths(storage, SLUG, EPISODE)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(b'live-preview')
    seed_stream_run(db, SLUG, EPISODE, 'waiting')
    assert ProcessingQueue().acquire(SLUG, EPISODE, lane=LANE_STREAM)
    created = db.create_api_token('reprocess-stream-inflight')
    headers = {'Authorization': f"Bearer {created['token']}"}
    try:
        with app.test_client() as client:
            resp = client.post(
                f'/api/v1/episodes/{SLUG}/{EPISODE}/reprocess',
                json={'mode': 'streaming'}, headers=headers)
        assert resp.status_code == 409
        assert out_path.read_bytes() == b'live-preview'
        assert db.get_stream_run(SLUG, EPISODE)['state'] == 'waiting'
    finally:
        db.revoke_api_token(created['id'])


def test_bulk_reprocess_accepts_streamed_episodes():
    _unprocessed()
    db.upsert_episode(SLUG, EPISODE, status='streamed')
    created = db.create_api_token('bulk-streamed-test')
    headers = {'Authorization': f"Bearer {created['token']}"}
    try:
        with app.test_client() as client:
            resp = client.post(
                f'/api/v1/feeds/{SLUG}/episodes/bulk',
                json={'episodeIds': [EPISODE], 'action': 'reprocess'}, headers=headers)
        assert resp.status_code == 200
        assert resp.get_json()['queued'] == 1
    finally:
        db.revoke_api_token(created['id'])


def test_streaming_audio_route_refuses_unfinished_states_and_returns_503_when_holds_full():
    _unprocessed()
    out_path, _ = streaming_jit.stream_paths(storage, SLUG, EPISODE)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(b'0123456789')
    created = db.create_api_token('stream-route-guards')
    headers = {'Authorization': f"Bearer {created['token']}"}
    try:
        for bad_state in ('error', 'cancelled'):
            seed_stream_run(db, SLUG, EPISODE, bad_state)
            with app.test_client() as client:
                resp = client.get(f'/api/v1/streaming/{SLUG}/{EPISODE}/audio', headers=headers)
            assert resp.status_code == 404

        seed_stream_run(db, SLUG, EPISODE, 'done')
        # Out-of-bounds open range on finished stream returns 416 with total size.
        with app.test_client() as client:
            oob = client.get(
                f'/api/v1/streaming/{SLUG}/{EPISODE}/audio',
                headers={**headers, 'Range': 'bytes=50-'})
        assert oob.status_code == 416
        assert oob.headers['Content-Range'] == 'bytes */10'

        # Full hold cap returns 503 with Retry-After instead of 404.
        db.set_setting('stream_holds_per_worker', '1')
        assert streaming_jit.reserve_hold(1)
        try:
            with app.test_client() as client:
                full = client.get(f'/api/v1/streaming/{SLUG}/{EPISODE}/audio', headers=headers)
        finally:
            streaming_jit.release_hold()
        assert full.status_code == 503
        assert full.headers['Retry-After'] == '5'
    finally:
        db.revoke_api_token(created['id'])


def test_streaming_audio_route_head_answers_without_taking_a_hold():
    _unprocessed()
    out_path, _ = streaming_jit.stream_paths(storage, SLUG, EPISODE)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(b'0123456789')
    seed_stream_run(db, SLUG, EPISODE, 'done')
    created = db.create_api_token('stream-route-head')
    headers = {'Authorization': f"Bearer {created['token']}"}
    try:
        with patch.object(streaming_jit, 'build_hold_response') as build, \
                patch.object(streaming_jit, 'reserve_hold') as reserve, \
                app.test_client() as client:
            resp = client.head(f'/api/v1/streaming/{SLUG}/{EPISODE}/audio', headers=headers)
    finally:
        db.revoke_api_token(created['id'])
    assert resp.status_code == 200
    assert resp.headers['Accept-Ranges'] == 'bytes'
    assert resp.headers['Content-Type'] == 'audio/mpeg'
    build.assert_not_called()
    reserve.assert_not_called()


def _growing_stream_request(method, range_header, declared_size):
    _unprocessed()
    out_path, _ = streaming_jit.stream_paths(storage, SLUG, EPISODE)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(b'0123456789')
    extra = {} if declared_size is None else {'declared_size': declared_size}
    seed_stream_run(db, SLUG, EPISODE, 'streaming', **extra)
    created = db.create_api_token('stream-route-growing')
    headers = {'Authorization': f"Bearer {created['token']}"}
    if range_header:
        headers['Range'] = range_header
    try:
        with patch.object(streaming_jit, '_reader_can_wait', new=lambda *a, **kw: True), \
                patch.object(streaming_jit, 'build_hold_response',
                             return_value=Response(b'x', status=206)) as build, \
                app.test_client() as client:
            resp = getattr(client, method)(
                f'/api/v1/streaming/{SLUG}/{EPISODE}/audio', headers=headers)
    finally:
        db.revoke_api_token(created['id'])
    return resp, build


def test_growing_stream_open_range_with_a_declared_size_is_a_206_from_that_byte():
    resp, build = _growing_stream_request('get', 'bytes=40-', 100)
    assert resp.status_code == 206
    build.assert_called_once()
    kwargs = build.call_args.kwargs
    assert (kwargs['start'], kwargs['end'], kwargs['status']) == (40, 99, 206)
    assert kwargs['headers']['Content-Range'] == 'bytes 40-99/100'
    assert kwargs['headers']['Content-Length'] == '60'
    assert kwargs['headers']['Accept-Ranges'] == 'bytes'


@pytest.mark.parametrize('header', ['bytes=100-', 'bytes=500-'])
def test_growing_stream_open_range_at_or_past_the_declared_size_is_416(header):
    resp, build = _growing_stream_request('get', header, 100)
    assert resp.status_code == 416
    assert resp.headers['Content-Range'] == 'bytes */100'
    build.assert_not_called()


def test_growing_stream_open_range_without_a_declared_size_stays_a_200_from_zero():
    resp, build = _growing_stream_request('get', 'bytes=40-', None)
    kwargs = build.call_args.kwargs
    assert (kwargs['start'], kwargs['end'], kwargs['status']) == (0, None, 200)
    assert 'Content-Range' not in kwargs['headers']
    assert kwargs['headers']['Accept-Ranges'] == 'bytes'
    assert db.get_stream_run(SLUG, EPISODE).get('declared_size') is None


@pytest.mark.parametrize('header', [None, 'bytes=0-'])
def test_growing_stream_zero_open_range_and_no_range_stay_open_ended_200s(header):
    resp, build = _growing_stream_request('get', header, 100)
    kwargs = build.call_args.kwargs
    assert (kwargs['start'], kwargs['end'], kwargs['status']) == (0, None, 200)
    assert kwargs['headers'] == {'Accept-Ranges': 'bytes', 'Cache-Control': 'no-store'}


def test_growing_stream_head_with_an_open_range_returns_206_headers_without_a_hold():
    resp, build = _growing_stream_request('head', 'bytes=40-', 100)
    assert resp.status_code == 206
    assert resp.headers['Content-Range'] == 'bytes 40-99/100'
    assert resp.headers['Content-Length'] == '60'
    build.assert_not_called()


def test_stream_admission_block_counts_pending_stream_queue_rows():
    _unprocessed(slots='1')
    assert streaming_jit.stream_admission_block(db) is None
    db.upsert_episode_for_processing(SLUG, OTHER, f'local://{OTHER}', 'Other', lane=LANE_STREAM)
    assert streaming_jit.stream_admission_block(db) == 'no_slot'


def test_local_feed_falls_back_to_original_on_503_and_records_download_on_first_byte():
    canonical = _kept_paused_preview(produced=64)
    original = storage.get_original_path(SLUG, EPISODE)
    original.parent.mkdir(parents=True, exist_ok=True)
    original.write_bytes(b'local-original-audio')
    db.set_setting('stream_holds_per_worker', '1')
    assert streaming_jit.reserve_hold(1)
    try:
        response, data, _ = _get()
    finally:
        streaming_jit.release_hold()
    assert response.status_code == 200
    assert data == b'local-original-audio'

    # When hold succeeds, GET records a download once the first byte arrives.
    set_stream_state(db, SLUG, EPISODE, 'done')
    with patch('main_app.routes._record_download') as rec_dl:
        ok, ok_data, _ = _get()
    assert ok.status_code == 200 and ok_data == canonical
    rec_dl.assert_called_once_with(SLUG, EPISODE)


def test_local_feed_builder_emits_streaming_declared_size_for_eligible_local_feed():
    from local_feed_builder import build_local_feed_xml
    _unprocessed()
    original = storage.get_original_path(SLUG, EPISODE)
    original.parent.mkdir(parents=True, exist_ok=True)
    original.write_bytes(b'x' * 5000)
    podcast = db.get_podcast_by_slug(SLUG)
    episode = db.get_episode(SLUG, EPISODE)
    expected = streaming_jit.declared_size_from_hints(
        episode.get('rss_duration'), 5000, streaming_jit.resolved_stream_bitrate(db))
    xml = build_local_feed_xml(podcast, [episode], storage=storage, db=db)
    assert f'length="{expected}"' in xml


def test_patch_feed_stream_jit_override_triggers_rss_refresh():
    _unprocessed()
    created = db.create_api_token('feed-override-refresh')
    headers = {'Authorization': f"Bearer {created['token']}"}
    try:
        with patch('main_app.feeds.refresh_rss_feed') as refresh:
            with app.test_client() as client:
                resp = client.patch(
                    f'/api/v1/feeds/{SLUG}',
                    json={'streamJitOverride': True}, headers=headers)
        assert resp.status_code == 200
        refresh.assert_called_once()
    finally:
        db.revoke_api_token(created['id'])
