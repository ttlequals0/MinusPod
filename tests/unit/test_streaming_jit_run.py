"""Run-level streaming JIT tests: hold-back, hand-off, failure and resume.

The streamed file is a temporary preview: the run never publishes it. When
the stream ends (completed, failed or abandoned) the episode is handed to
the normal queue, whose run publishes the processed audio.
"""
import concurrent.futures
import os
import shutil
import subprocess
import threading
import time
from unittest.mock import patch

import pytest

from tests.app_bootstrap import bootstrap

bootstrap('streaming_jit_run_')

import streaming_jit  # noqa: E402
from main_app import status_service  # noqa: E402

SLUG = 'jitrun'
EPISODE = 'abcdef123456'


class FakePipeline:
    """Stands in for _ParallelTranscriber: no ffmpeg slicing in unit tests."""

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
    def __init__(self, ads=None):
        self.ads = ads or {}

    def detect_ads(self, segments, **kwargs):
        for lo, hi, cuts in self.ads.get('windows', []):
            if lo <= segments[0]['start'] < hi:
                return {'ads': [{'start': a, 'end': b, 'confidence': 0.9}
                                for a, b in cuts]}
        return {'ads': []}


@pytest.fixture(autouse=True)
def clean_run_episode():
    db = _db()
    db.delete_podcast(SLUG)
    shutil.rmtree(_storage().get_podcast_dir(SLUG), ignore_errors=True)
    streaming_jit.drop_listeners(SLUG, EPISODE)
    yield
    db.delete_podcast(SLUG)
    shutil.rmtree(_storage().get_podcast_dir(SLUG), ignore_errors=True)
    streaming_jit.drop_listeners(SLUG, EPISODE)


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
         detector=None, listener=False):
    db = db or _db()
    storage = storage or _storage()
    if listener:
        # The play request that started the run is a listener at byte 0.
        streaming_jit.listener_connected(SLUG, EPISODE)
    with patch.object(streaming_jit, '_ParallelTranscriber', FakePipeline), \
         patch.object(streaming_jit, '_ffprobe_duration', return_value=duration), \
         patch.object(streaming_jit, '_encode_piece', side_effect=encode or _fake_encode), \
         patch.object(streaming_jit, '_download_progressive'), \
         patch.object(streaming_jit, '_partial_audio_ready', return_value=True), \
         patch.object(status_service, 'update_job_stage'), \
         patch.object(status_service, 'complete_job'):
        streaming_jit.run_streaming_episode(
            db, storage, transcriber or FakeTranscriber(),
            detector or FakeDetector(), SLUG, EPISODE,
            None, 'Episode', 'Podcast', 'Description')


def _manifest(storage):
    _, manifest_path = streaming_jit.stream_paths(storage, SLUG, EPISODE)
    return streaming_jit._read_manifest(manifest_path)


def _encoded_ranges(encode_calls):
    return sorted((round(s), round(e)) for s, e, *_ in encode_calls)


def test_run_streams_the_cut_and_hands_off_to_the_queue():
    db = _db()
    storage = _storage()
    _settings(db)
    _episode()

    _run(db, storage, listener=True)

    out_path, manifest_path = streaming_jit.stream_paths(storage, SLUG, EPISODE)
    manifest = _manifest(storage)
    episode = db.get_episode(SLUG, EPISODE)
    assert manifest['done'] is True
    assert manifest['state'] == 'done'
    # The streamed file is a preview: never published, never deleted here.
    assert out_path.exists()
    assert not storage.get_episode_path(SLUG, EPISODE, version=1).exists()
    # The normal queue follows the stream.
    assert episode['reprocess_mode'] == 'reprocess'
    assert episode['reprocess_requested_at'] is not None


def test_declared_size_pads_the_stream_file():
    db = _db()
    storage = _storage()
    _settings(db)
    original = _episode()
    expected_size = streaming_jit.declared_size_from_hints(
        60.0, original.stat().st_size, '64k')

    _run(db, storage, listener=True)

    out_path, _ = streaming_jit.stream_paths(storage, SLUG, EPISODE)
    assert _manifest(storage)['declared_size'] == expected_size
    assert out_path.stat().st_size == expected_size


def test_detection_failure_fails_the_run_and_queues_normal_processing():
    db = _db()
    storage = _storage()
    _settings(db)
    _episode()
    original = storage.get_original_path(SLUG, EPISODE)

    def explode(original_path, start, end, dest, bitrate):
        raise RuntimeError('encoder exploded')

    with pytest.raises(RuntimeError, match='encoder exploded'):
        _run(db, storage, encode=explode, listener=True)

    manifest = _manifest(storage)
    episode = db.get_episode(SLUG, EPISODE)
    assert manifest['state'] == 'error'
    assert manifest['error'] == 'encoder exploded'
    # No published audio, and no uncut fallback: the normal queue follows.
    assert not storage.get_episode_path(SLUG, EPISODE, version=1).exists()
    assert episode['reprocess_mode'] == 'reprocess'
    assert original.exists()


def test_detector_error_fails_the_run_instead_of_streaming_ads():
    db = _db()
    storage = _storage()
    _settings(db)
    _episode()

    class ExplodingDetector:
        def detect_ads(self, segments, **kwargs):
            raise RuntimeError('detector down')

    with pytest.raises(RuntimeError, match='detector down'):
        _run(db, storage, detector=ExplodingDetector(), listener=True)

    manifest = _manifest(storage)
    assert manifest['state'] == 'error'
    assert 'detector down' in manifest['error']
    assert db.get_episode(SLUG, EPISODE)['reprocess_mode'] == 'reprocess'


def test_hold_back_cuts_a_cross_boundary_ad_once():
    """An ad spanning two chunks is cut once, in full, from the merged cuts.

    Chunk 0's lookahead window sees the whole ad (25s-45s across the 30s
    boundary); chunk 1's transcript starts mid-ad and its detection misses
    it. The hold-back lets chunk 0's emission wait for chunk 1's detection
    and applies the merged cut across both chunks, so no part of the ad is
    emitted and neither half is cut twice.
    """
    db = _db()
    storage = _storage()
    _settings(db)
    _episode()
    encode_calls = []

    def recording_encode(original_path, start, end, dest, bitrate):
        encode_calls.append((start, end))
        with open(dest, 'wb') as f:
            f.write(b'piece')

    # 30s chunks, 10s lookahead (capped at chunk_len / 3): chunk 0 transcribes
    # 0-40 and sees the whole 25-45 ad; chunk 1 transcribes 30-60 and misses it.
    detector = FakeDetector(ads={'windows': [
        (0, 30, [(25.0, 45.0)]),
        (30, 60, []),
    ]})

    _run(db, storage, duration=60.0, encode=recording_encode, detector=detector,
         listener=True)

    manifest = _manifest(storage)
    chunk_cuts = [tuple(cut) for chunk in manifest['chunks'] for cut in chunk['cuts']]
    assert (25.0, 45.0) in chunk_cuts
    # The ad never reaches the stream: no encoded piece covers any of 25-45.
    for start, end in _encoded_ranges(encode_calls):
        assert end <= 25 or start >= 45, (start, end)
    # The merged marker list counts the ad once.
    markers = _db().get_connection().execute(
        "SELECT ed.ad_markers_json FROM episode_details ed "
        "JOIN episodes e ON e.id = ed.episode_id WHERE e.episode_id = ?",
        (EPISODE,)).fetchone()
    import json as _json
    markers = _json.loads(markers['ad_markers_json'])
    assert len(markers) == 1
    assert (round(float(markers[0]['start'])), round(float(markers[0]['end']))) == (25, 45)


def test_run_resumes_from_the_manifest():
    db = _db()
    storage = _storage()
    _settings(db)
    _episode()
    _, manifest_path = streaming_jit.stream_paths(storage, SLUG, EPISODE)
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    out_path, _ = streaming_jit.stream_paths(storage, SLUG, EPISODE)
    out_path.write_bytes(b'AAAABCDEAD')
    streaming_jit._write_manifest(manifest_path, {
        'state': 'streaming', 'done': False, 'declared_size': None,
        'emitted_bytes': 4,
        'chunks': [{'pos': 0.0, 'chunk_end': 30.0, 'cuts': [[1.0, 2.0]],
                    'ads_removed': 1, 'ads_seconds': 1.0, 'segments': []}],
    })
    encode_calls = []

    def recording_encode(original_path, start, end, dest, bitrate):
        encode_calls.append((round(start), round(end)))
        with open(dest, 'wb') as f:
            f.write(b'piece')

    _run(db, storage, encode=recording_encode, listener=True)

    manifest = _manifest(storage)
    assert manifest['done'] is True
    # The file was trimmed back to the emitted bytes before the crash.
    chunk_positions = [chunk['pos'] for chunk in manifest['chunks']]
    assert chunk_positions == [0.0, 30.0]
    # Only the unfinished chunk was processed.
    assert all(start >= 30 for start, _ in encode_calls)


def test_abandoned_run_pauses_and_queues_normal_processing():
    db = _db()
    storage = _storage()
    _settings(db)
    _episode()
    # The starting listener went quiet 3 minutes ago: past the abandon timer.
    streaming_jit.listener_connected(SLUG, EPISODE)
    with streaming_jit._LISTENERS_LOCK:
        state = streaming_jit._LISTENERS[(SLUG, EPISODE)]
        state['last_connect'] = time.monotonic() - 180
        state['last_disconnect'] = time.monotonic() - 179

    _run(db, storage)

    manifest = _manifest(storage)
    assert manifest['state'] == 'paused'
    assert manifest['done'] is not True
    episode = db.get_episode(SLUG, EPISODE)
    assert episode['reprocess_mode'] == 'reprocess'
    assert not storage.get_episode_path(SLUG, EPISODE, version=1).exists()


def test_download_renames_the_temp_file_on_completion(temp_dir):
    calls = []

    def fake_get(url, **kwargs):
        calls.append(url)

        class Response:
            headers = {'Content-Length': '12'}

            def raise_for_status(self):
                pass

        return Response()

    def fake_stream(response, f, max_bytes, chunk_size=65536):
        f.write(b'0123456789AB')
        return 12

    final = os.path.join(temp_dir, 'eid-original.mp3')
    renamed = os.path.join(temp_dir, 'eid-original-renamed.mp3')
    with patch('utils.safe_http.safe_get', side_effect=fake_get), \
         patch('utils.safe_http.stream_to_file_capped', side_effect=fake_stream), \
         patch('transcriber.download_user_agent', return_value='ua'):
        done = threading.Event()
        errors = []
        streaming_jit._download_progressive(
            'slug', 'eid', 'https://example.com/a.mp3', final, done, errors, renamed)
        done.wait(5)

    assert errors == []
    assert not os.path.exists(final)
    assert os.path.exists(renamed)
    assert open(renamed, 'rb').read() == b'0123456789AB'
    assert calls == ['https://example.com/a.mp3']


def test_real_encoding_produces_a_decodable_stream_file():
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

    # Real encoder, real probe: nothing patched but the status service.
    with patch.object(status_service, 'update_job_stage'), \
         patch.object(status_service, 'complete_job'):
        streaming_jit.run_streaming_episode(
            db, storage, FakeTranscriber(), FakeDetector(), SLUG, EPISODE,
            None, 'Episode', 'Podcast', 'Description')

    out_path, manifest_path = streaming_jit.stream_paths(storage, SLUG, EPISODE)
    manifest = _manifest(storage)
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
