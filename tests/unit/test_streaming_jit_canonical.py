"""Canonical JIT byte layout: stable HEAD/GET/Range responses before and after publish."""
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

bootstrap('streaming_jit_canonical_', reset_storage=True)

import streaming_jit  # noqa: E402
from database import Database  # noqa: E402
from main_app import app, db, storage  # noqa: E402
from rss_parser import RSSParser  # noqa: E402

SLUG = 'jitcanon'
EPISODE = 'abcdef123456'


@pytest.fixture(autouse=True)
def clean_episode():
    db.delete_podcast(SLUG)
    shutil.rmtree(storage.get_podcast_dir(SLUG), ignore_errors=True)
    yield
    db.delete_podcast(SLUG)
    shutil.rmtree(storage.get_podcast_dir(SLUG), ignore_errors=True)


def _feed_map():
    return {SLUG: {'in': f'local://{SLUG}', 'out': f'/{SLUG}'}}


def _published_episode(declared, version=1, started_at=1700000000.0):
    db.create_podcast(SLUG, f'local://{SLUG}', feed_type='local')
    db.upsert_episode(SLUG, EPISODE, original_url=f'local://{EPISODE}',
                      title='Episode', status='discovered')
    db.upsert_episode(
        SLUG, EPISODE, status='processed', processed_version=version,
        processed_file=episode_relative_path(EPISODE, version),
        processed_size_bytes=declared,
    )
    path = storage.get_episode_path(SLUG, EPISODE, version=version)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b'A' * declared)
    out_path, manifest_path = streaming_jit.stream_paths(storage, SLUG, EPISODE)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    streaming_jit._write_manifest(manifest_path, {
        'state': 'done', 'done': True, 'declared_size': declared,
        'publish_version': version, 'published_version': version,
        'started_at_ts': started_at,
    })
    return path


def test_published_file_keeps_the_same_etag_and_length_for_head_get_and_ranges():
    declared = 4096
    _published_episode(declared)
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
    assert len(full_data) == declared
    assert first.status_code == 206
    assert first.headers['Content-Range'] == f'bytes 0-1/{declared}'
    assert first.headers['Content-Length'] == '2' and first_data == b'AA'
    assert suffix.status_code == 206
    assert suffix.headers['Content-Range'] == f'bytes {declared - 128}-{declared - 1}/{declared}'
    assert len(suffix_data) == 128
    assert after.status_code == 206 and len(after_data) == 100
    assert conditional.status_code == 304


def test_if_range_mismatch_returns_the_full_file():
    declared = 2048
    _published_episode(declared)
    with patch('main_app.routes.get_feed_map', return_value=_feed_map()):
        with app.test_client() as client:
            response = client.get(
                f'/episodes/{SLUG}/{EPISODE}.mp3',
                headers={'Range': 'bytes=0-9', 'If-Range': '"stale"'},
            )
    assert response.status_code == 200
    assert len(response.get_data()) == declared


def test_head_before_processing_reports_the_declared_contract_without_starting_a_run():
    declared = streaming_jit.declared_size_from_hints(120.0, 1_000_000, '64k')
    db.create_podcast(SLUG, f'local://{SLUG}', feed_type='local')
    db.upsert_episode(SLUG, EPISODE, original_url=f'local://{EPISODE}',
                      title='Episode', status='discovered')
    db.set_setting('stream_jit_enabled', 'true')
    db.set_setting('stream_download_mode', 'declared')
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


def _state_episode(state, declared, canonical, started_at=1700000000.0):
    db.set_setting('stream_jit_enabled', 'true')
    db.create_podcast(SLUG, f'local://{SLUG}', feed_type='local')
    db.upsert_episode(SLUG, EPISODE, original_url=f'local://{EPISODE}',
                      title='Episode', status='discovered')
    out_path, manifest_path = streaming_jit.stream_paths(storage, SLUG, EPISODE)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(canonical)
    if state == 'pre_publish':
        db.upsert_episode(SLUG, EPISODE, status='processing',
                          reprocess_mode='streaming')
        streaming_jit._write_manifest(manifest_path, {
            'state': 'done', 'done': True, 'declared_size': declared,
            'publish_version': 1, 'started_at_ts': started_at,
        })
    else:
        db.upsert_episode(
            SLUG, EPISODE, status='processed', processed_version=1,
            processed_file=episode_relative_path(EPISODE, 1),
            processed_size_bytes=declared,
        )
        published = storage.get_episode_path(SLUG, EPISODE, version=1)
        published.write_bytes(canonical)
        streaming_jit._write_manifest(manifest_path, {
            'state': 'done', 'done': True, 'declared_size': declared,
            'publish_version': 1, 'published_version': 1,
            'started_at_ts': started_at,
        })


@pytest.mark.parametrize('state', ['pre_publish', 'published'])
def test_head_get_and_ranges_share_the_whole_audio_contract(state):
    declared = 4096
    canonical = _audio_bytes(declared)
    _state_episode(state, declared, canonical)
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


def test_resume_across_publish_joins_the_live_and_published_bytes():
    declared = 4096
    downloaded = 1000
    canonical = _audio_bytes(declared)
    db.set_setting('stream_jit_enabled', 'true')
    db.create_podcast(SLUG, f'local://{SLUG}', feed_type='local')
    db.upsert_episode(SLUG, EPISODE, original_url=f'local://{EPISODE}',
                      title='Episode', status='processing',
                      reprocess_mode='streaming')
    out_path, manifest_path = streaming_jit.stream_paths(storage, SLUG, EPISODE)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(canonical[:downloaded])
    streaming_jit._write_manifest(manifest_path, {
        'state': 'streaming', 'done': False, 'declared_size': declared,
        'publish_version': 1, 'started_at_ts': 1700000000.0,
    })
    etag = streaming_jit.canonical_etag(SLUG, EPISODE, 1, declared)
    with patch('main_app.routes.get_feed_map', return_value=_feed_map()):
        with app.test_client() as client:
            live = client.get(
                f'/episodes/{SLUG}/{EPISODE}.mp3',
                headers={'Range': f'bytes=0-{downloaded - 1}'})
            live_data = live.get_data()

            out_path.write_bytes(canonical)
            db.upsert_episode(
                SLUG, EPISODE, status='processed', processed_version=1,
                processed_file=episode_relative_path(EPISODE, 1),
                processed_size_bytes=declared,
            )
            storage.get_episode_path(SLUG, EPISODE, version=1).write_bytes(canonical)
            streaming_jit._update_manifest(
                manifest_path, state='done', done=True, published_version=1)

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
    db.set_setting('stream_jit_enabled', 'true')
    db.create_podcast(SLUG, f'local://{SLUG}', feed_type='local')
    db.upsert_episode(SLUG, EPISODE, original_url=f'local://{EPISODE}',
                      title='Episode', status='processing',
                      reprocess_mode='streaming')
    out_path, manifest_path = streaming_jit.stream_paths(storage, SLUG, EPISODE)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(canonical[:declared - 500])
    streaming_jit._write_manifest(manifest_path, {
        'state': 'streaming', 'done': False, 'declared_size': declared,
        'publish_version': 1, 'started_at_ts': 1700000000.0,
    })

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
    db.set_setting('stream_jit_enabled', 'true')
    db.create_podcast(SLUG, f'local://{SLUG}', feed_type='local')
    db.upsert_episode(SLUG, EPISODE, original_url=f'local://{EPISODE}',
                      title='Episode', status='processing',
                      reprocess_mode='streaming')
    out_path, manifest_path = streaming_jit.stream_paths(storage, SLUG, EPISODE)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(canonical[:100])
    streaming_jit._write_manifest(manifest_path, {
        'state': 'streaming', 'done': False, 'declared_size': declared,
        'publish_version': 1, 'started_at_ts': 1700000000.0,
    })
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
        'publish_version': 1, 'published_version': 1,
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
                None, None, SLUG, EPISODE, start=start, end=end,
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
    db.set_setting('stream_download_mode', 'declared')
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
    _published_episode(declared)
    etag = streaming_jit.canonical_etag(SLUG, EPISODE, 1, declared)
    path = storage.get_episode_path(SLUG, EPISODE, version=1)
    path.write_bytes(canonical)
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
    _published_episode(declared)
    etag = streaming_jit.canonical_etag(SLUG, EPISODE, 1, declared)
    storage.get_episode_path(SLUG, EPISODE, version=1).write_bytes(canonical)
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
    _published_episode(declared)
    storage.get_episode_path(SLUG, EPISODE, version=1).write_bytes(canonical)
    with patch('main_app.routes.get_feed_map', return_value=_feed_map()):
        with app.test_client() as client:
            response = client.get(
                f'/episodes/{SLUG}/{EPISODE}.mp3',
                headers={'Range': 'bytes=0-1,4-5'})
            data = response.get_data()
    assert response.status_code == 200
    assert data == canonical
