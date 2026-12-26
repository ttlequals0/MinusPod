"""Canonical JIT byte layout: stable HEAD/GET/Range responses while a stream runs."""
import concurrent.futures
import os
import random
import shutil
import threading
import time
from unittest.mock import patch

import pytest

from tests.app_bootstrap import bootstrap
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


def _live_episode(declared, canonical, *, done=True, produced=None, lease=True, started_at=1700000000.0):
    """A streaming episode: stream stamp, stream-lane lease, output file and manifest."""
    db.set_setting('stream_jit_enabled', 'true')
    db.create_podcast(SLUG, f'local://{SLUG}', feed_type='local')
    db.upsert_episode(SLUG, EPISODE, original_url=f'local://{EPISODE}',
                      title='Episode', status='processing',
                      reprocess_mode='streaming')
    out_path, manifest_path = streaming_jit.stream_paths(storage, SLUG, EPISODE)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(canonical if produced is None else canonical[:produced])
    streaming_jit._write_manifest(manifest_path, {
        'state': 'done' if done else 'streaming', 'done': done, 'declared_size': declared,
        'publish_version': 1, 'started_at_ts': started_at,
    })
    if lease:
        assert ProcessingQueue().acquire(SLUG, EPISODE, lane=LANE_STREAM)
    return out_path, manifest_path


def test_stream_keeps_the_same_etag_and_length_for_head_get_and_ranges():
    declared = 4096
    canonical = _audio_bytes(declared)
    _live_episode(declared, canonical)
    etag = streaming_jit.canonical_etag(SLUG, EPISODE, 1, declared)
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
        SLUG, EPISODE, 1, declared)
    assert again.headers['ETag'] == response.headers['ETag']
    assert again.headers['Last-Modified'] == response.headers['Last-Modified']
    assert db.get_episode(SLUG, EPISODE)['status'] == 'discovered'
    out_path, manifest_path = streaming_jit.stream_paths(storage, SLUG, EPISODE)
    assert not out_path.exists()
    assert not manifest_path.exists()
    assert not os.path.exists(str(manifest_path) + '.lock')


def test_stream_player_initial_open_range_stays_a_full_200():
    db.set_setting('stream_jit_enabled', 'true')
    db.create_podcast(SLUG, f'local://{SLUG}', feed_type='local')
    db.upsert_episode(SLUG, EPISODE, original_url=f'local://{EPISODE}',
                      title='Episode', status='discovered')
    out_path, manifest_path = streaming_jit.stream_paths(storage, SLUG, EPISODE)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(b'0123456789')
    streaming_jit._write_manifest(manifest_path, {'state': 'done', 'done': True})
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
    assert initial_data == b'0123456789'
    assert bounded.status_code == 206
    assert bounded.headers['Content-Range'] == 'bytes 0-1/*'
    assert bounded_data == b'01'
    assert resumed.status_code == 206
    assert resumed.headers['Content-Range'] == 'bytes 5-*/*'
    assert resumed_data == b'56789'


def test_stream_player_holds_until_the_first_chunk_is_written():
    db.set_setting('stream_jit_enabled', 'true')
    db.create_podcast(SLUG, f'local://{SLUG}', feed_type='local')
    db.upsert_episode(SLUG, EPISODE, original_url=f'local://{EPISODE}',
                      title='Episode', status='discovered')
    out_path, manifest_path = streaming_jit.stream_paths(storage, SLUG, EPISODE)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    streaming_jit._write_manifest(manifest_path, {'state': 'fetching', 'done': False})
    created = db.create_api_token('stream-player-hold-test')
    headers = {'Authorization': f"Bearer {created['token']}"}

    def produce():
        time.sleep(0.2)
        out_path.write_bytes(b'first-chunk')
        streaming_jit._update_manifest(manifest_path, state='done', done=True)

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
    assert response.headers['Last-Modified']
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
    etag = streaming_jit.canonical_etag(SLUG, EPISODE, 1, declared)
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
    assert head.headers['Last-Modified'] == full.headers['Last-Modified']
    assert head.headers['Last-Modified'] == first.headers['Last-Modified']
    assert head.headers['Last-Modified'] == suffix.headers['Last-Modified']
    assert _feed_length(declared) == int(head.headers['Content-Length'])


def test_resume_joins_the_bytes_written_so_far_with_the_rest():
    declared = 4096
    downloaded = 1000
    canonical = _audio_bytes(declared)
    out_path, manifest_path = _live_episode(declared, canonical, done=False, produced=downloaded)
    etag = streaming_jit.canonical_etag(SLUG, EPISODE, 1, declared)
    with patch('main_app.routes.get_feed_map', return_value=_feed_map()):
        with app.test_client() as client:
            live = client.get(
                f'/episodes/{SLUG}/{EPISODE}.mp3',
                headers={'Range': f'bytes=0-{downloaded - 1}'})
            live_data = live.get_data()

            out_path.write_bytes(canonical)
            streaming_jit._update_manifest(manifest_path, state='done', done=True)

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
    out_path, manifest_path = _live_episode(
        declared, canonical, done=False, produced=declared - 500)

    def finish():
        time.sleep(0.1)
        out_path.write_bytes(canonical)
        streaming_jit._update_manifest(manifest_path, state='done', done=True)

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
    out_path, manifest_path = _live_episode(declared, canonical, done=False, produced=100)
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
    out_path, manifest_path = streaming_jit.stream_paths(storage, SLUG, EPISODE)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(canonical)
    storage.get_episode_path(SLUG, EPISODE, version=1).write_bytes(canonical)
    streaming_jit._write_manifest(manifest_path, {
        'state': 'done', 'done': True, 'declared_size': declared,
        'publish_version': 1,
        'started_at_ts': 1700000000.0,
    })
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
    episode = db.get_episode(SLUG, EPISODE)
    other = _new_database(db.data_dir)
    barrier = threading.Barrier(2)

    def resolve(database, duration):
        barrier.wait()
        return streaming_jit.canonical_identity(
            storage, database, SLUG, EPISODE, episode=episode,
            duration_hint=duration, persist=True)

    try:
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            one = pool.submit(resolve, db, 60.0)
            two = pool.submit(resolve, other, 120.0)
            first, second = one.result(), two.result()
    finally:
        other.get_connection().close()

    _, manifest_path = streaming_jit.stream_paths(storage, SLUG, EPISODE)
    manifest = streaming_jit._read_manifest(manifest_path)
    assert first['declared_size'] == second['declared_size']
    assert first['publish_version'] == second['publish_version']
    assert manifest['declared_size'] == first['declared_size']
    assert manifest['publish_version'] == first['publish_version']


def test_random_ranges_always_return_the_canonical_slice(temp_dir):
    declared = 5000
    canonical = _audio_bytes(declared)
    rng = random.Random(1234)
    out_path = str(temp_dir + '/stream.mp3')
    manifest_path = str(temp_dir + '/stream.json')
    for _ in range(20):
        produced = rng.randint(0, declared)
        start = rng.randint(0, declared - 1)
        end = rng.randint(start, declared - 1)
        with open(out_path, 'wb') as f:
            f.write(canonical[:produced])
        streaming_jit._write_manifest(manifest_path, {
            'state': 'streaming', 'done': False, 'declared_size': declared,
        })
        got = []

        def consume():
            got.append(b''.join(streaming_jit.stream_hold_generator(
                None, db, SLUG, EPISODE, start=start, end=end,
                declared_size=declared)))

        with patch.object(streaming_jit, 'stream_paths',
                          side_effect=lambda storage, slug, episode_id: (
                              out_path, manifest_path)):
            thread = threading.Thread(target=consume)
            thread.start()
            time.sleep(0.02)
            with open(out_path, 'wb') as f:
                f.write(canonical)
            streaming_jit._update_manifest(manifest_path, state='done', done=True)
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
    etag = streaming_jit.canonical_etag(SLUG, EPISODE, 1, declared)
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
    etag = streaming_jit.canonical_etag(SLUG, EPISODE, 1, declared)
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
    out_path, manifest_path = streaming_jit.stream_paths(storage, SLUG, EPISODE)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(_audio_bytes(declared))
    streaming_jit._write_manifest(manifest_path, {
        'state': 'done', 'done': True, 'declared_size': declared,
        'publish_version': 1, 'started_at_ts': 1700000000.0, 'retired': True})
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


def _stamp():
    return db.get_episode(SLUG, EPISODE).get('reprocess_mode')


def _classic_503(response, mock_start):
    assert response.status_code == 503
    assert response.get_json()['status'] == 'queued'
    assert mock_start.call_count == 1
    assert 'lane' not in mock_start.call_args.kwargs
    assert _stamp() != 'streaming'


def test_no_free_stream_slot_gives_the_classic_503_and_no_stamp():
    _unprocessed()
    assert ProcessingQueue().acquire(SLUG, OTHER, lane=LANE_STREAM)
    response, _, mock_start = _get()
    _classic_503(response, mock_start)
    assert db.has_open_queue_row(SLUG, EPISODE)


def test_paused_gives_the_classic_503_and_no_stamp():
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


def test_a_free_slot_stamps_starts_in_the_stream_lane_and_holds():
    _unprocessed()
    canonical = _finished_stream_files()
    response, data, mock_start = _get(start=(True, 'started'))
    assert response.status_code == 200
    assert data == canonical
    assert mock_start.call_count == 1
    assert mock_start.call_args.kwargs['lane'] == LANE_STREAM
    assert _stamp() == 'streaming'


def test_a_refused_start_clears_the_stamp_and_falls_through_to_the_classic_path():
    _unprocessed()
    response, _, mock_start = _get(start=(False, 'rate_limit_paused'))
    assert response.status_code == 503
    assert mock_start.call_count == 2
    assert mock_start.call_args_list[0].kwargs['lane'] == LANE_STREAM
    assert 'lane' not in mock_start.call_args_list[1].kwargs
    assert _stamp() is None


def test_a_follower_hands_the_stamped_episode_to_the_leader_and_holds():
    _unprocessed()
    canonical = _finished_stream_files()
    response, data, mock_start = _get(start=(False, 'queue_only'))
    assert response.status_code == 200 and data == canonical
    assert mock_start.call_count == 1
    assert _stamp() == 'streaming'
    assert db.has_open_queue_row(SLUG, EPISODE)


def test_a_second_listener_joins_the_running_stream():
    _unprocessed()
    canonical = _finished_stream_files()
    db.upsert_episode(SLUG, EPISODE, status='processing', reprocess_mode='streaming')
    assert ProcessingQueue().acquire(SLUG, EPISODE, lane=LANE_STREAM)
    for _ in range(2):
        response, data, mock_start = _get()
        assert response.status_code == 200 and data == canonical
        mock_start.assert_not_called()


def _waiting_stream(produced=64, declared=64):
    """A stream whose run went waiting: stamp and a waiting manifest, no lease, no queue row."""
    canonical = _finished_stream_files(declared)
    out_path, manifest_path = streaming_jit.stream_paths(storage, SLUG, EPISODE)
    out_path.write_bytes(canonical[:produced])
    streaming_jit._write_manifest(manifest_path, {
        'state': 'waiting', 'done': False, 'declared_size': declared,
        'publish_version': 1, 'started_at_ts': 1700000000.0,
        'stream_format': {'bitrate': '64k', 'channels': 1, 'sample_rate': 24000}})
    db.upsert_episode(SLUG, EPISODE, status='processing', reprocess_mode='streaming')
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
    _, manifest_path = streaming_jit.stream_paths(storage, SLUG, EPISODE)
    out_path, _ = streaming_jit.stream_paths(storage, SLUG, EPISODE)

    def resume(*args, **kwargs):
        out_path.write_bytes(canonical)
        streaming_jit._update_manifest(manifest_path, state='done', done=True)
        return 'started'

    with patch('streaming_jit.request_stream_start', side_effect=resume) as ask:
        response, data, _ = _get()
    assert response.status_code == 200 and data == canonical
    assert ask.call_count == 1
    assert ask.call_args.kwargs['relay'] is False
    # The processing branch has no feed lookup: the start reads the stored rows.
    assert ask.call_args.kwargs['source'] is None


def test_a_paused_stream_is_not_joined_by_the_route():
    _unprocessed()
    _waiting_stream()
    _, manifest_path = streaming_jit.stream_paths(storage, SLUG, EPISODE)
    streaming_jit._update_manifest(manifest_path, state='paused')
    db.upsert_episode(SLUG, EPISODE, reprocess_mode='reprocess')
    assert not streaming_jit.stream_pending(storage, db, SLUG, EPISODE)


def _request(start=(True, 'started')):
    with patch('main_app.processing.start_background_processing', return_value=start) as mock_start:
        outcome = streaming_jit.request_stream_start(db, storage, SLUG, EPISODE, relay=False)
    return outcome, mock_start


def test_request_stream_start_stamps_and_starts_in_the_stream_lane():
    _unprocessed()
    outcome, mock_start = _request()
    assert outcome == 'started'
    assert mock_start.call_args.kwargs['lane'] == LANE_STREAM
    assert mock_start.call_args.args[:3] == (SLUG, EPISODE, f'local://{EPISODE}')
    assert _stamp() == 'streaming'


def test_request_stream_start_hands_a_follower_start_to_the_leader():
    _unprocessed()
    outcome, _ = _request(start=(False, 'queue_only'))
    assert outcome == 'queued'
    assert db.has_open_queue_row(SLUG, EPISODE)


@pytest.mark.parametrize('relay,enabled', [(True, 'true'), (False, 'false')])
def test_request_stream_start_refuses_what_is_not_eligible(relay, enabled):
    _unprocessed(enabled=enabled)
    with patch('main_app.processing.start_background_processing') as mock_start:
        assert streaming_jit.request_stream_start(db, storage, SLUG, EPISODE, relay=relay) is None
    mock_start.assert_not_called()
    assert _stamp() is None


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


def test_a_paused_stream_is_resumed_and_the_stamp_restored_when_refused():
    _unprocessed()
    _waiting_stream()
    _, manifest_path = streaming_jit.stream_paths(storage, SLUG, EPISODE)
    streaming_jit._update_manifest(manifest_path, state='paused')
    db.upsert_episode(SLUG, EPISODE, status='streamed', reprocess_mode=None)
    outcome, _ = _request(start=(False, 'queue_busy:other:x'))
    assert outcome is None
    assert _stamp() is None
    outcome, _ = _request()
    assert outcome == 'started'
    assert _stamp() == 'streaming'


def test_a_finished_stream_is_never_restarted():
    _unprocessed()
    _finished_stream_files()
    db.upsert_episode(SLUG, EPISODE, status='streamed', reprocess_mode=None)
    outcome, mock_start = _request()
    assert outcome is None
    mock_start.assert_not_called()
    assert _stamp() is None


def test_a_waiting_stream_nobody_listens_to_goes_to_the_normal_queue():
    _unprocessed()
    _waiting_stream()
    _, manifest_path = streaming_jit.stream_paths(storage, SLUG, EPISODE)
    assert streaming_jit.settle_waiting_streams(db, storage) == 0
    assert streaming_jit._read_manifest(manifest_path)['idle_since'] is not None
    streaming_jit._update_manifest(manifest_path, idle_since=time.time() - 200)
    assert streaming_jit.settle_waiting_streams(db, storage) == 1
    assert streaming_jit._read_manifest(manifest_path)['state'] == 'paused'
    assert _stamp() is None
    assert db.get_episode(SLUG, EPISODE)['status'] == 'streamed'
    assert db.has_open_queue_row(SLUG, EPISODE)


def test_a_waiting_stream_with_a_listener_is_left_alone():
    _unprocessed()
    _waiting_stream()
    _, manifest_path = streaming_jit.stream_paths(storage, SLUG, EPISODE)
    streaming_jit._update_manifest(manifest_path, idle_since=time.time() - 200)
    db.upsert_stream_listener('lst', SLUG, EPISODE, read_offset=0, wanted_offset=0)
    try:
        assert streaming_jit.settle_waiting_streams(db, storage) == 0
    finally:
        db.delete_stream_listener('lst')
    assert streaming_jit._read_manifest(manifest_path)['state'] == 'waiting'
    assert streaming_jit._read_manifest(manifest_path)['idle_since'] is None
    assert _stamp() == 'streaming'


@pytest.mark.parametrize('race', [True, False])
def test_the_loser_of_a_slot_race_joins_the_winner_without_clearing_its_stamp(race):
    _unprocessed()
    canonical = _finished_stream_files()
    db.upsert_episode(SLUG, EPISODE, reprocess_mode='streaming')
    assert ProcessingQueue().acquire(SLUG, EPISODE, lane=LANE_STREAM)
    # race: both requests saw a free slot; otherwise the winner's lease already fills it
    with patch('streaming_jit.stream_admission_block', return_value=None if race else 'no_slot'):
        response, data, _ = _get(start=(False, 'already_processing'))
    assert response.status_code == 200 and data == canonical
    assert _stamp() == 'streaming'


def test_relay_requests_get_the_classic_503_in_every_branch():
    _unprocessed()
    canonical = _finished_stream_files()
    # start branch: no stamp, no stream-lane start
    response, _, mock_start = _get(relay=True, start=(False, 'queue_busy:other:x'))
    _classic_503(response, mock_start)
    # already-processing branch while a stream for the episode runs
    db.upsert_episode(SLUG, EPISODE, reprocess_mode='streaming')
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
    db.upsert_episode(SLUG, EPISODE, status='processing', reprocess_mode='streaming')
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


def test_stream_pending_is_a_running_stream_lease_or_a_stamped_handed_off_row():
    _unprocessed()
    queue = ProcessingQueue()

    def pending():
        return streaming_jit.stream_pending(storage, db, SLUG, EPISODE)

    assert not pending()
    db.upsert_episode(SLUG, EPISODE, reprocess_mode='streaming')
    assert not pending()  # a stamp alone is not a stream
    db.upsert_episode_for_processing(SLUG, EPISODE, f'local://{EPISODE}', title='Episode')
    assert pending()  # stamped and handed to the leader
    db.upsert_episode(SLUG, EPISODE, reprocess_mode=None)
    assert not pending()  # stamp cleared: just a queued normal run
    db.upsert_episode(SLUG, EPISODE, reprocess_mode='streaming')
    db.close_queue_rows_for_episode(SLUG, EPISODE)
    assert not pending()
    run_id = queue.acquire(SLUG, EPISODE, lane=LANE_STREAM)
    assert pending() and streaming_jit.stream_running(SLUG, EPISODE)
    queue.release(run_id)
    assert not pending()


def test_a_main_lane_run_is_not_a_running_stream():
    _unprocessed()
    assert ProcessingQueue().acquire(SLUG, EPISODE, main_limit=1)
    assert not streaming_jit.stream_running(SLUG, EPISODE)
    assert not streaming_jit.stream_pending(storage, db, SLUG, EPISODE)


@pytest.mark.parametrize('setup,message', [
    (dict(), None),
    (dict(enabled='false'), 'Streaming is not available'),
    (dict(slots='0'), 'Streaming is not available'),
    (dict(paused=True), 'paused'),
    (dict(full=True), 'No stream slot is free'),
])
def test_the_player_reprocess_mode_refuses_with_a_409_and_stamps_nothing(setup, message):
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
    assert _stamp() != 'streaming'
