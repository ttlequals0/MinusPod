"""Run-level streaming JIT tests: identity, padding, publish and fallback."""
import concurrent.futures
import shutil
import subprocess
from unittest.mock import patch

import pytest

from tests.app_bootstrap import bootstrap

bootstrap('streaming_jit_run_', reset_storage=True)

import streaming_jit  # noqa: E402
from main_app import status_service  # noqa: E402

SLUG = 'jitrun'
EPISODE = 'abcdef123456'


class FakePipeline:
    def __init__(self, *args, **kwargs):
        pass

    def submit_transcription(self, pos, span_end):
        future = concurrent.futures.Future()
        future.set_result((pos, [{'start': pos, 'end': min(pos + 1, span_end),
                                  'text': 'segment'}]))
        return future

    def close(self):
        pass


class FakeTranscriber:
    def transcribe(self, path, **kwargs):
        return [{'start': 0.0, 'end': 1.0, 'text': 'segment'}]


class FakeDetector:
    def detect_ads(self, segments, **kwargs):
        return {'ads': []}


@pytest.fixture(autouse=True)
def clean_run_episode():
    db = _db()
    db.delete_podcast(SLUG)
    shutil.rmtree(_storage().get_podcast_dir(SLUG), ignore_errors=True)
    yield
    db.delete_podcast(SLUG)
    shutil.rmtree(_storage().get_podcast_dir(SLUG), ignore_errors=True)


def _db():
    from main_app import db
    return db


def _storage():
    from main_app import storage
    return storage


def _settings(db, **overrides):
    values = {
        'stream_chunk_seconds': '30',
        'stream_first_chunk_seconds': '30',
        'stream_bitrate': '64k',
        'stream_download_mode': 'declared',
    }
    values.update(overrides)
    for key, value in values.items():
        db.set_setting(key, value)


def _episode(original_bytes=b'source-audio', rss_duration=60.0):
    db = _db()
    storage = _storage()
    db.create_podcast(SLUG, f'local://{SLUG}', feed_type='local')
    db.upsert_episode(SLUG, EPISODE, original_url=f'local://{EPISODE}',
                      title='Episode', status='discovered')
    db.upsert_episode(SLUG, EPISODE, rss_duration=rss_duration)
    original = storage.get_original_path(SLUG, EPISODE)
    original.parent.mkdir(parents=True, exist_ok=True)
    original.write_bytes(original_bytes)
    return original


def _fake_encode(original_path, start, end, dest, bitrate):
    with open(dest, 'wb') as f:
        f.write(b'piece')


def _run(db=None, storage=None, duration=60.0, encode=None, transcriber=None,
         detector=None):
    db = db or _db()
    storage = storage or _storage()
    with patch.object(streaming_jit, '_ParallelTranscriber', FakePipeline), \
         patch.object(streaming_jit, '_ffprobe_duration', return_value=duration), \
         patch.object(streaming_jit, '_encode_piece', side_effect=encode or _fake_encode), \
         patch.object(streaming_jit, '_download_progressive'), \
         patch.object(status_service, 'update_job_stage'), \
         patch.object(status_service, 'complete_job'):
        streaming_jit.run_streaming_episode(
            db, storage, transcriber or FakeTranscriber(),
            detector or FakeDetector(), SLUG, EPISODE,
            None, 'Episode', 'Podcast', 'Description')


def test_declared_run_pads_and_publishes_the_same_bytes():
    db = _db()
    storage = _storage()
    _settings(db)
    original = _episode()
    expected_size = streaming_jit.declared_size_from_hints(
        60.0, original.stat().st_size, '64k')

    _run(db, storage)

    out_path, manifest_path = streaming_jit.stream_paths(storage, SLUG, EPISODE)
    manifest = streaming_jit._read_manifest(manifest_path)
    published = storage.get_episode_path(SLUG, EPISODE, version=1)
    episode = db.get_episode(SLUG, EPISODE)
    assert manifest['declared_size'] == expected_size
    assert manifest['done'] is True
    # The streamed file is a duplicate of the published cut: removed at publish.
    assert not out_path.exists()
    assert published.stat().st_size == expected_size
    assert episode['processed_version'] == 1
    assert episode['processed_size_bytes'] == expected_size


def test_publish_closes_the_pending_auto_process_row():
    db = _db()
    storage = _storage()
    _settings(db)
    _episode()
    queue_id = db.upsert_episode_for_processing(
        SLUG, EPISODE, f'local://{EPISODE}', 'Episode')
    assert queue_id

    _run(db, storage)

    status = db.get_connection().execute(
        'SELECT status FROM auto_process_queue WHERE id = ?', (queue_id,)
    ).fetchone()['status']
    assert status == 'completed'


def test_chunked_run_publishes_the_unpadded_cut():
    db = _db()
    storage = _storage()
    _settings(db, stream_download_mode='chunked')
    _episode()

    _run(db, storage)

    out_path, manifest_path = streaming_jit.stream_paths(storage, SLUG, EPISODE)
    manifest = streaming_jit._read_manifest(manifest_path)
    published = storage.get_episode_path(SLUG, EPISODE, version=1)
    assert 'declared_size' not in manifest
    # The stream file is a duplicate of the published cut: removed at publish.
    assert not out_path.exists()
    assert published.stat().st_size < 10000


def test_detection_failure_publishes_an_uncut_padded_fallback():
    db = _db()
    storage = _storage()
    _settings(db)
    original = _episode()
    expected_size = streaming_jit.declared_size_from_hints(
        60.0, original.stat().st_size, '64k')
    calls = []

    def encode(original_path, start, end, dest, bitrate):
        calls.append((start, end))
        if len(calls) == 1:
            raise RuntimeError('encoder exploded')
        with open(dest, 'wb') as f:
            f.write(b'fallback-audio')

    _run(db, storage, encode=encode)

    out_path, manifest_path = streaming_jit.stream_paths(storage, SLUG, EPISODE)
    manifest = streaming_jit._read_manifest(manifest_path)
    published = storage.get_episode_path(SLUG, EPISODE, version=1)
    episode = db.get_episode(SLUG, EPISODE)
    assert manifest['state'] == 'degraded'
    assert manifest['done'] is True
    assert manifest['degraded_error']
    assert not out_path.exists()
    assert published.stat().st_size == expected_size
    assert episode['detection_degraded'] in (1, '1')


def test_failure_without_a_fallback_marks_error_and_does_not_publish():
    db = _db()
    storage = _storage()
    _settings(db)
    _episode()
    original = storage.get_original_path(SLUG, EPISODE)

    def explode(original_path, start, end, dest, bitrate):
        raise RuntimeError('encoder exploded')

    with pytest.raises(RuntimeError, match='encoder exploded'):
        _run(db, storage, encode=explode)

    _, manifest_path = streaming_jit.stream_paths(storage, SLUG, EPISODE)
    manifest = streaming_jit._read_manifest(manifest_path)
    assert manifest['state'] == 'error'
    assert not storage.get_episode_path(SLUG, EPISODE, version=1).exists()
    assert original.exists()


def test_capacity_overflow_raises_before_publishing_a_mismatched_file():
    db = _db()
    storage = _storage()
    _settings(db)
    _episode(original_bytes=b'x')

    def too_large(original_path, start, end, dest, bitrate):
        with open(dest, 'wb') as f:
            f.write(b'x' * 300000)

    with pytest.raises(ValueError, match='declared'):
        _run(db, storage, duration=2.0, encode=too_large)

    _, manifest_path = streaming_jit.stream_paths(storage, SLUG, EPISODE)
    manifest = streaming_jit._read_manifest(manifest_path)
    assert manifest['state'] == 'error'
    assert not storage.get_episode_path(SLUG, EPISODE, version=1).exists()


def test_new_run_replaces_a_stale_published_identity():
    db = _db()
    storage = _storage()
    _settings(db)
    original = _episode()
    db.upsert_episode(SLUG, EPISODE, status='processing', processed_version=1)
    _, manifest_path = streaming_jit.stream_paths(storage, SLUG, EPISODE)
    streaming_jit._write_manifest(manifest_path, {
        'published_version': 1, 'declared_size': 999,
        'publish_version': 1, 'started_at_ts': 1.0,
        'source_length': 999, 'done': True,
    })

    _run(db, storage)

    manifest = streaming_jit._read_manifest(manifest_path)
    assert manifest['publish_version'] == 2
    assert manifest['declared_size'] == streaming_jit.declared_size_from_hints(
        60.0, original.stat().st_size, '64k')


def test_real_encoding_produces_a_decodable_canonical_file(temp_dir):
    db = _db()
    storage = _storage()
    _settings(db)
    original = storage.get_original_path(SLUG, EPISODE)
    original.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ['ffmpeg', '-y', '-v', 'error', '-f', 'lavfi',
         '-i', 'sine=frequency=330:duration=65', '-ac', '1', '-ar', '24000',
         '-b:a', '64k', str(original)],
        check=True)
    db.create_podcast(SLUG, f'local://{SLUG}', feed_type='local')
    db.upsert_episode(SLUG, EPISODE, original_url=f'local://{EPISODE}',
                      title='Episode', status='discovered')

    with patch.object(status_service, 'update_job_stage'), \
         patch.object(status_service, 'complete_job'):
        streaming_jit.run_streaming_episode(
            db, storage, FakeTranscriber(), FakeDetector(), SLUG, EPISODE,
            None, 'Episode', 'Podcast', 'Description')

    _, manifest_path = streaming_jit.stream_paths(storage, SLUG, EPISODE)
    out_path = storage.get_episode_path(SLUG, EPISODE, version=1)
    manifest = streaming_jit._read_manifest(manifest_path)
    assert manifest['declared_size'] == out_path.stat().st_size
    pcm = subprocess.run(
        ['ffmpeg', '-v', 'error', '-i', str(out_path), '-f', 's16le', '-'],
        capture_output=True, check=True)
    assert pcm.stderr == b''
    decoded_seconds = len(pcm.stdout) / 2 / 24000
    assert abs(decoded_seconds - 65.0) < 1.0
    probe = subprocess.run(
        ['ffprobe', '-v', 'error', '-show_entries', 'format=duration',
         '-of', 'default=nw=1:nk=1', str(out_path)],
        capture_output=True, text=True, check=True)
    assert float(probe.stdout.strip()) >= decoded_seconds - 0.1
