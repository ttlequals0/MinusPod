"""Run-level streaming JIT tests: hold-back, hand-off, failure and resume."""
import concurrent.futures
import json
import os
import shutil
import subprocess
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from tests.app_bootstrap import bootstrap
from tests.stream_helpers import seed_stream_run, stream_view, write_layout

bootstrap('streaming_jit_run_')

import config  # noqa: E402
import run_context  # noqa: E402
import streaming_jit  # noqa: E402
from cancel import ProcessingCancelled  # noqa: E402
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
    _clear_listeners(db)
    streaming_jit._DOWNLOADS.clear()
    yield
    db.delete_podcast(SLUG)
    shutil.rmtree(_storage().get_podcast_dir(SLUG), ignore_errors=True)
    _clear_listeners(db)


def _clear_listeners(db):
    db.get_connection().execute("DELETE FROM stream_listeners WHERE slug = ?", (SLUG,))
    db.get_connection().commit()


def _listen(wanted_offset=0, listener_id='lst'):
    """A live listener row, as a hold generator in any worker would keep it."""
    _db().upsert_stream_listener(listener_id, SLUG, EPISODE, read_offset=0,
                                 wanted_offset=wanted_offset)


class FakeClock:
    """Stands in for the time module: sleeping and advance() move it, nothing really waits."""

    def __init__(self, on_sleep=None):
        self.offset = 0.0
        self.on_sleep = on_sleep

    def advance(self, seconds):
        self.offset += seconds

    def monotonic(self):
        return time.monotonic() + self.offset

    def time(self):
        return time.time() + self.offset

    def sleep(self, seconds):
        self.offset += seconds
        if self.on_sleep:
            self.on_sleep()

    def __getattr__(self, name):
        return getattr(time, name)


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


def _episode(original_bytes=b'source-audio', rss_duration=60.0, feed_type='local'):
    db = _db()
    storage = _storage()
    source_url = f'https://example.com/{SLUG}.xml' if feed_type == 'subscribed' else f'local://{SLUG}'
    ep_url = f'https://example.com/{EPISODE}.mp3' if feed_type == 'subscribed' else f'local://{EPISODE}'
    db.create_podcast(SLUG, source_url, feed_type=feed_type)
    db.upsert_episode(SLUG, EPISODE, original_url=ep_url,
                      title='Episode', status='discovered')
    db.upsert_episode(SLUG, EPISODE, rss_duration=rss_duration)
    original = storage.get_original_path(SLUG, EPISODE)
    original.parent.mkdir(parents=True, exist_ok=True)
    original.write_bytes(original_bytes)
    return original


def _fake_encode(original_path, start, end, dest, bitrate, channels, sample_rate):
    with open(dest, 'wb') as f:
        f.write(b'piece')


class SyncThread:
    """Runs the download target inline so the partial file exists before the loop."""

    def __init__(self, target=None, args=(), daemon=None):
        self._target, self._args = target, args

    def start(self):
        self._target(*self._args)


def _run(db=None, storage=None, duration=60.0, encode=None, transcriber=None,
         detector=None, listener=False, pipeline=FakePipeline, episode_url=None,
         download=None, layout=(1, 24000), clock=None, ready=None):
    db = db or _db()
    storage = storage or _storage()
    if listener:
        # The play request that started the run is a listener at byte 0.
        _listen()
    thread_ns = (SimpleNamespace(Thread=SyncThread, Event=threading.Event, Timer=threading.Timer)
                 if download else threading)
    probe = {'side_effect': duration} if callable(duration) else {'return_value': duration}
    with patch.object(streaming_jit, '_ParallelTranscriber', pipeline), \
         patch.object(streaming_jit, 'threading', thread_ns), \
         patch.object(streaming_jit, '_ffprobe_duration', **probe), \
         patch.object(streaming_jit, '_probe_audio_layout', return_value=layout), \
         patch.object(streaming_jit, '_encode_piece', side_effect=encode or _fake_encode), \
         patch.object(streaming_jit, '_download_progressive', side_effect=download), \
         patch.object(streaming_jit, '_partial_audio_ready',
                      **({'side_effect': ready} if ready else {'return_value': True})), \
         patch.object(streaming_jit, 'time', clock or streaming_jit.time), \
         patch.object(status_service, 'update_job_stage'), \
         patch.object(status_service, 'complete_job'):
        streaming_jit.run_streaming_episode(
            db, storage, transcriber or FakeTranscriber(),
            detector or FakeDetector(), SLUG, EPISODE,
            episode_url, 'Episode', 'Podcast', 'Description')


def _manifest(storage):
    return stream_view(storage, _db(), SLUG, EPISODE)


def _stream_files(storage):
    """The preview, layout and sidecar files left for the episode."""
    directory = streaming_jit.stream_paths(storage, SLUG, EPISODE)[0].parent
    return sorted(p.name for p in directory.glob(f'{EPISODE}-stream[.-]*'))


def _stream_outcome(history_row):
    return history_row['stream_outcome']


def _history_rows(db):
    return [dict(r) for r in db.get_connection().execute(
        "SELECT * FROM processing_history WHERE episode_id = ? ORDER BY id",
        (EPISODE,)).fetchall()]


def _encoded_ranges(encode_calls):
    return sorted((round(s), round(e)) for s, e, *_ in encode_calls)


def test_default_stream_bitrate_is_auto():
    assert config.STREAM_BITRATE_DEFAULT == 'auto'
    assert 'auto' in config.STREAM_BITRATES
    assert config.resolve_env_backed_default('stream_bitrate') == 'auto'


def test_resolved_bitrate_follows_audio_bitrate_for_auto_only():
    db = _db()
    db.set_setting('audio_bitrate', '192k')
    db.set_setting('stream_bitrate', 'auto')
    assert streaming_jit.resolved_stream_bitrate(db) == '192k'
    db.set_setting('stream_bitrate', '96k')
    assert streaming_jit.resolved_stream_bitrate(db) == '96k'
    db.set_setting('stream_bitrate', 'auto')
    db.set_setting('audio_bitrate', '128k')
    assert streaming_jit.resolved_stream_bitrate(db) == '128k'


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
    # The episode is a stream preview until an ordinary queued run publishes the real file.
    assert episode['status'] == 'streamed'
    assert episode['reprocess_mode'] is None
    assert db.has_open_queue_row(SLUG, EPISODE)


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

    def explode(original_path, start, end, dest, bitrate, channels, sample_rate):
        raise RuntimeError('encoder exploded')

    _run(db, storage, encode=explode, listener=True)

    manifest = _manifest(storage)
    episode = db.get_episode(SLUG, EPISODE)
    assert manifest['state'] == 'error'
    assert manifest['error'] == 'encoder exploded'
    # No published audio, and no uncut fallback: the normal queue follows.
    assert not storage.get_episode_path(SLUG, EPISODE, version=1).exists()
    # Nothing was served: the episode is back as it was and queued as an ordinary run.
    assert episode['reprocess_mode'] is None
    assert episode['status'] == 'discovered'
    assert db.has_open_queue_row(SLUG, EPISODE)
    assert original.exists()


def test_detector_error_fails_the_run_instead_of_streaming_ads():
    db = _db()
    storage = _storage()
    _settings(db)
    _episode()

    class ExplodingDetector:
        def detect_ads(self, segments, **kwargs):
            raise RuntimeError('detector down')

    _run(db, storage, detector=ExplodingDetector(), listener=True)

    manifest = _manifest(storage)
    assert manifest['state'] == 'error'
    assert 'detector down' in manifest['error']
    assert db.get_episode(SLUG, EPISODE)['reprocess_mode'] is None
    assert db.has_open_queue_row(SLUG, EPISODE)


def test_hold_back_cuts_a_cross_boundary_ad_once():
    """An ad seen whole by chunk 0's lookahead (25s-45s across the 30s boundary) is carried into chunk 1 and cut once."""
    db = _db()
    storage = _storage()
    _settings(db)
    _episode()
    encode_calls = []

    def recording_encode(original_path, start, end, dest, bitrate, channels, sample_rate):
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
    assert manifest['ads_removed'] == 1
    # The ad never reaches the stream: no encoded piece covers any of 25-45.
    for start, end in _encoded_ranges(encode_calls):
        assert end <= 25 or start >= 45, (start, end)
    # The merged marker list counts the ad once, with the detector's fields.
    markers = manifest['ad_markers']
    assert len(markers) == 1
    assert (round(markers[0]['start']), round(markers[0]['end'])) == (25, 45)
    assert markers[0]['confidence'] == 0.9


@pytest.mark.parametrize('state', ['streaming', 'waiting', 'paused'])
def test_run_resumes_from_the_manifest(state):
    db = _db()
    storage = _storage()
    _settings(db)
    _episode()
    out_path, _ = streaming_jit.stream_paths(storage, SLUG, EPISODE)
    write_layout(storage, SLUG, EPISODE, [
        {'pos': 0.0, 'chunk_end': 30.0, 'cuts': [[1.0, 2.0]], 'ads_removed': 1, 'ads_seconds': 1.0,
         'emitted_bytes': 4}])
    out_path.write_bytes(b'AAAABCDEAD')
    seed_stream_run(db, SLUG, EPISODE, state)
    encode_calls = []
    statuses = []

    def recording_encode(original_path, start, end, dest, bitrate, channels, sample_rate):
        encode_calls.append((round(start), round(end)))
        statuses.append(db.get_episode(SLUG, EPISODE)['status'])
        with open(dest, 'wb') as f:
            f.write(b'piece')

    _run(db, storage, encode=recording_encode, listener=True)

    # A resumed run is processing again while it works.
    assert set(statuses) == {'processing'}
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
    clock = FakeClock()

    class SlowDetector(FakeDetector):
        def detect_ads(self, segments, **kwargs):
            clock.advance(180)
            return super().detect_ads(segments, **kwargs)

    # No listener ever connected and 3 minutes pass: past the abandon timer.
    with patch.object(streaming_jit, 'time', clock):
        _run(db, storage, detector=SlowDetector())

    manifest = _manifest(storage)
    assert manifest['state'] == 'paused'
    assert manifest['done'] is not True
    episode = db.get_episode(SLUG, EPISODE)
    # Nothing was emitted before the abandon: the episode is as it was, queued as an ordinary run.
    assert episode['reprocess_mode'] is None
    assert episode['status'] == 'discovered'
    assert db.has_open_queue_row(SLUG, EPISODE)
    assert not storage.get_episode_path(SLUG, EPISODE, version=1).exists()
    row = _history_rows(db)[0]
    assert row['status'] == 'completed'
    assert row['stream_outcome'] == 'abandoned' and row['is_stream'] == 1


def test_abandoned_run_after_audio_marks_the_episode_streamed_and_queues_a_normal_run():
    db = _db()
    storage = _storage()
    _settings(db)
    _episode()
    clock = FakeClock()
    second_chunk_seen = threading.Event()

    class LateSlowDetector(FakeDetector):
        def detect_ads(self, segments, **kwargs):
            # Chunk 0 returns only after chunk 1's detection moved the clock, so the
            # run always sees the idle time before it starts chunk 1.
            if segments[0]['start'] == 0.0:
                assert second_chunk_seen.wait(timeout=10)
            else:
                clock.advance(180)
                second_chunk_seen.set()
            return super().detect_ads(segments, **kwargs)

    with patch.object(streaming_jit, 'time', clock):
        _run(db, storage, detector=LateSlowDetector())

    episode = db.get_episode(SLUG, EPISODE)
    out_path, _ = streaming_jit.stream_paths(storage, SLUG, EPISODE)
    assert out_path.stat().st_size > 0
    assert _manifest(storage)['state'] == 'paused'
    assert episode['status'] == 'streamed'
    assert episode['reprocess_mode'] is None
    assert db.has_open_queue_row(SLUG, EPISODE)


def test_run_with_a_listener_at_the_start_waits_ten_minutes_ahead_and_frees_its_slot():
    db = _db()
    storage = _storage()
    _settings(db)
    _episode(rss_duration=660.0)
    db.upsert_episode_for_processing(SLUG, EPISODE, f'local://{EPISODE}', 'Episode')
    encode_calls = []

    def recording_encode(original_path, start, end, dest, bitrate, channels, sample_rate):
        encode_calls.append((start, end))
        with open(dest, 'wb') as f:
            f.write(b'piece')

    _run(db, storage, duration=660.0, encode=recording_encode, listener=True)

    manifest = _manifest(storage)
    episode = db.get_episode(SLUG, EPISODE)
    assert manifest['state'] == 'waiting'
    assert manifest['done'] is not True
    assert manifest.get('error') is None
    # 600s ahead of a listener at byte 0: chunks up to 600s are done, the next starts at 630s.
    assert max(chunk['chunk_end'] for chunk in manifest['chunks']) == 630.0
    # Nothing handed to the normal queue and no open queue row left to requeue.
    assert episode['reprocess_mode'] is None
    assert episode['status'] == 'streamed'
    assert not db.has_open_queue_row(SLUG, EPISODE)
    rows = _history_rows(db)
    assert [r['status'] for r in rows] == ['completed']
    assert rows[0]['stream_outcome'] == 'waiting'


def test_a_listener_far_ahead_pulls_the_run_forward_instead_of_stalling():
    db = _db()
    storage = _storage()
    _settings(db)
    _episode(rss_duration=660.0)
    # The reader seeked to 11 minutes of audio at 64 kbit/s; the run is far behind it.
    _listen(wanted_offset=660 * 64000 // 8)

    _run(db, storage, duration=660.0)

    manifest = _manifest(storage)
    assert manifest['state'] == 'done'
    assert manifest['done'] is True


def test_the_run_paces_on_the_wanted_offset_not_on_delivered_bytes():
    db = _db()
    storage = _storage()
    _settings(db)
    _episode(rss_duration=660.0)
    # Wanted 100s in: the cap is 600s ahead of that, so chunks run to 700s and the 660s episode finishes.
    _listen(wanted_offset=100 * 64000 // 8)

    _run(db, storage, duration=660.0)

    assert _manifest(storage)['state'] == 'done'


def test_the_run_reads_listeners_through_a_second_database_connection(temp_dir):
    from tests.conftest import _new_isolated_database
    db = _db()
    storage = _storage()
    _settings(db)
    _episode(rss_duration=660.0)
    other = _new_isolated_database(str(db.data_dir))
    other.upsert_stream_listener('lst', SLUG, EPISODE, read_offset=0, wanted_offset=0)
    seen = []
    real = db.stream_listener_summary

    def spy(slug, episode_id, now=None):
        seen.append(real(slug, episode_id, now=now))
        return seen[-1]

    with patch.object(db, 'stream_listener_summary', side_effect=spy):
        _run(db, storage, duration=660.0)

    assert seen and seen[0]['count'] == 1
    assert _manifest(storage)['state'] == 'waiting'


def test_download_renames_the_temp_file_on_completion(temp_dir):
    calls = []

    def fake_get(url, **kwargs):
        calls.append(url)

        class Response:
            headers = {'Content-Length': '12'}

            def raise_for_status(self):
                pass

        return Response()

    def fake_stream(response, f, max_bytes, chunk_size=65536, on_chunk=None):
        f.write(b'0123456789AB')
        return 12

    part = os.path.join(temp_dir, 'eid-original.part.mp3')
    final = os.path.join(temp_dir, 'eid-original.mp3')
    db = _db()
    db.create_podcast('slug', 'local://slug', feed_type='local')
    db.upsert_episode('slug', 'eid', original_url='local://eid', title='Episode', status='discovered')
    seed_stream_run(db, 'slug', 'eid', 'fetching')
    with patch('transcriber.safe_get', side_effect=fake_get), \
         patch.object(streaming_jit, 'stream_to_file_capped', side_effect=fake_stream), \
         patch('transcriber.download_user_agent', return_value='ua'):
        done = threading.Event()
        errors = []
        streaming_jit._download_progressive(
            'slug', 'eid', 'https://example.com/a.mp3', part, final, db, done, errors)
        done.wait(5)

    assert errors == []
    assert not os.path.exists(part)
    assert open(final, 'rb').read() == b'0123456789AB'
    assert db.get_stream_run('slug', 'eid')['source_length'] == 12
    db.delete_podcast('slug')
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


def test_slices_read_the_partial_download_then_the_renamed_original():
    db = _db()
    storage = _storage()
    _settings(db)
    original = _episode(feed_type='subscribed')
    original.unlink()
    part = original.with_suffix('.part.mp3')
    state = {}
    sources = []

    def download(slug, eid, url, part_path, final_path, db, done, errors, abandoned=None, *args, **kwargs):
        Path(part_path).write_bytes(b'partial')
        state['done'] = done

    def encode(original_path, start, end, dest, bitrate, channels, sample_rate):
        sources.append(Path(original_path))
        if len(sources) == 1:
            os.replace(part, original)
            state['done'].set()
        with open(dest, 'wb') as f:
            f.write(b'piece')

    _run(db, storage, encode=encode, listener=True, download=download,
         episode_url='https://example.com/a.mp3')

    assert sources == [part, original]
    assert _manifest(storage)['done'] is True


def test_slice_retries_on_finished_download(tmp_path):
    original = tmp_path / 'e-original.mp3'
    part = tmp_path / 'e-original.part.mp3'
    part.write_bytes(b'partial')
    done = threading.Event()
    pipeline = streaming_jit._ParallelTranscriber(FakeTranscriber(), 's', 'e', original, download_done=done)
    inputs = []

    def finish_download(timeout):
        os.replace(part, original)
        done.set()
        return True

    def fake_ffmpeg(*args):
        source = args[args.index('-i') + 1]
        inputs.append(source)
        if source == part:
            raise subprocess.CalledProcessError(1, 'ffmpeg')
        Path(args[-1]).write_bytes(b'slice')

    try:
        with patch.object(streaming_jit, '_ffmpeg', side_effect=fake_ffmpeg), \
                patch.object(done, 'wait', side_effect=finish_download):
            assert pipeline._slice(0, 30).read_bytes() == b'slice'
    finally:
        pipeline.close()
    assert inputs == [part, original]


def test_slice_failure_on_finished_source(tmp_path):
    original = tmp_path / 'e-original.mp3'
    original.write_bytes(b'invalid')
    pipeline = streaming_jit._ParallelTranscriber(FakeTranscriber(), 's', 'e', original)
    try:
        with patch.object(streaming_jit, '_ffmpeg', side_effect=subprocess.CalledProcessError(1, 'ffmpeg')) as ffmpeg:
            with pytest.raises(subprocess.CalledProcessError):
                pipeline._slice(0, 30)
            ffmpeg.assert_called_once()
    finally:
        pipeline.close()


def test_slice_failed_download(tmp_path):
    original = tmp_path / 'e-original.mp3'
    done = threading.Event()
    done.set()
    pipeline = streaming_jit._ParallelTranscriber(FakeTranscriber(), 's', 'e', original, download_done=done)
    try:
        with patch.object(streaming_jit, '_ffmpeg', side_effect=subprocess.CalledProcessError(1, 'ffmpeg')) as ffmpeg:
            with pytest.raises(subprocess.CalledProcessError):
                pipeline._slice(0, 30)
            ffmpeg.assert_called_once()
    finally:
        pipeline.close()


def test_slice_source_is_chosen_at_each_read(tmp_path):
    original = tmp_path / 'e-original.mp3'
    part = tmp_path / 'e-original.part.mp3'
    part.write_bytes(b'x')
    pipeline = streaming_jit._ParallelTranscriber(FakeTranscriber(), 's', 'e', original)
    inputs = []

    def fake_ffmpeg(*args):
        inputs.append(str(args[args.index('-i') + 1]))

    try:
        with patch.object(streaming_jit, '_ffmpeg', side_effect=fake_ffmpeg):
            pipeline._slice(0, 30)
            os.replace(part, original)
            pipeline._slice(30, 60)
    finally:
        pipeline.close()

    assert inputs == [str(part), str(original)]


def test_transcription_error_fails_the_run_instead_of_streaming_ads():
    db = _db()
    storage = _storage()
    _settings(db)
    _episode()
    calls = []

    class DownTranscriber:
        def transcribe(self, path, **kwargs):
            calls.append(kwargs)
            raise RuntimeError('whisper down')

    def fake_slice_ffmpeg(*args):
        open(args[-1], 'wb').close()

    with patch.object(streaming_jit, '_ffmpeg', side_effect=fake_slice_ffmpeg):
        _run(db, storage, transcriber=DownTranscriber(),
             pipeline=streaming_jit._ParallelTranscriber, listener=True)

    manifest = _manifest(storage)
    assert manifest['state'] == 'error'
    assert 'whisper down' in manifest['error']
    assert db.get_episode(SLUG, EPISODE)['reprocess_mode'] is None
    assert all('whisper_settings' not in kwargs for kwargs in calls)


def test_first_chunk_is_emitted_before_the_second_detection_returns():
    db = _db()
    storage = _storage()
    _settings(db)
    _episode()
    out_path, _ = streaming_jit.stream_paths(storage, SLUG, EPISODE)
    seen = {}

    class GatedDetector:
        def detect_ads(self, segments, **kwargs):
            if segments[0]['start'] >= 30:
                deadline = time.monotonic() + 10
                while time.monotonic() < deadline:
                    if out_path.exists() and out_path.stat().st_size > 0:
                        break
                    time.sleep(0.05)
                seen['size'] = out_path.stat().st_size if out_path.exists() else 0
            return {'ads': []}

    _run(db, storage, detector=GatedDetector(), listener=True)

    assert seen['size'] > 0


def test_resume_carries_a_cut_that_crosses_the_resume_boundary():
    db = _db()
    storage = _storage()
    _settings(db)
    _episode()
    out_path, _ = streaming_jit.stream_paths(storage, SLUG, EPISODE)
    write_layout(storage, SLUG, EPISODE, [
        {'pos': 0.0, 'chunk_end': 30.0, 'cuts': [[25.0, 45.0]], 'ads_removed': 1, 'ads_seconds': 5.0,
         'emitted_bytes': 4}])
    out_path.write_bytes(b'AAAABCDEAD')
    seed_stream_run(db, SLUG, EPISODE, 'streaming')
    encode_calls = []

    def recording_encode(original_path, start, end, dest, bitrate, channels, sample_rate):
        encode_calls.append((round(start), round(end)))
        with open(dest, 'wb') as f:
            f.write(b'piece')

    _run(db, storage, encode=recording_encode, listener=True)

    assert encode_calls == [(45, 60)]
    assert _manifest(storage)['ads_removed'] == 1


def test_declared_size_ignores_the_size_of_a_partial_download():
    db = _db()
    storage = _storage()
    _settings(db)
    original = _episode(feed_type='subscribed')
    original.unlink()
    seed_stream_run(db, SLUG, EPISODE, 'fetching', source_length=5_000_000, duration_seconds=60.0)

    def download(slug, eid, url, part_path, final_path, db, done, errors, abandoned=None, *args, **kwargs):
        Path(part_path).write_bytes(bytes(6_000_000))
        done.set()

    _run(db, storage, listener=True, download=download,
         episode_url='https://example.com/a.mp3')

    assert _manifest(storage)['declared_size'] == streaming_jit.declared_size_from_hints(
        60.0, 5_000_000, '64k')


def test_failed_detection_status_fails_the_run_and_records_a_failed_row():
    db = _db()
    storage = _storage()
    _settings(db)
    _episode()

    class FailedDetector:
        def detect_ads(self, segments, **kwargs):
            return {'ads': [], 'status': 'failed', 'error': 'No API key',
                    'credential_not_configured': True}

    _run(db, storage, detector=FailedDetector(), listener=True)

    manifest = _manifest(storage)
    assert manifest['state'] == 'error'
    assert db.get_episode(SLUG, EPISODE)['reprocess_mode'] is None
    row = _history_rows(db)[0]
    assert row['status'] == 'failed'
    assert row['stream_outcome'] == 'failed'


def test_empty_transcript_chunk_is_not_a_failure_and_skips_detection():
    db = _db()
    storage = _storage()
    _settings(db)
    _episode()
    calls = []

    class SilentPipeline(FakePipeline):
        def submit_transcription(self, pos, span_end):
            future = concurrent.futures.Future()
            future.set_result((pos, []))
            return future

    class CountingDetector:
        def detect_ads(self, segments, **kwargs):
            calls.append(segments)
            return {'ads': [], 'status': 'failed', 'error': 'must not be called'}

    _run(db, storage, detector=CountingDetector(), pipeline=SilentPipeline, listener=True)

    assert calls == []
    assert _manifest(storage)['done'] is True


def test_no_transcript_or_markers_are_saved_for_the_episode():
    db = _db()
    storage = _storage()
    _settings(db)
    _episode()
    detector = FakeDetector(ads={'windows': [(0, 30, [(5.0, 15.0)])]})

    with patch.object(storage, 'save_original_segments') as save_segments, \
         patch.object(storage, 'save_transcript') as save_transcript:
        _run(db, storage, detector=detector, listener=True)

    save_segments.assert_not_called()
    save_transcript.assert_not_called()
    episode = db.get_episode(SLUG, EPISODE)
    assert not episode.get('ad_markers')
    assert not episode.get('has_transcript')
    manifest = _manifest(storage)
    assert all('segments' not in chunk for chunk in manifest['chunks'])
    assert manifest['ad_markers'][0]['confidence'] == 0.9
    _, manifest_path = streaming_jit.stream_paths(storage, SLUG, EPISODE)
    assert not list(manifest_path.parent.glob(f'{EPISODE}-stream.segments*'))


def test_markers_keep_detector_confidence_and_reason_across_a_carried_cut():
    db = _db()
    storage = _storage()
    _settings(db)
    _episode()

    class ReasonDetector:
        def detect_ads(self, segments, **kwargs):
            if segments[0]['start'] < 30:
                return {'ads': [{'start': 25.0, 'end': 45.0, 'confidence': 0.8,
                                 'reason': 'sponsor read', 'end_text': 'x'}]}
            return {'ads': []}

    _run(db, storage, detector=ReasonDetector(), listener=True)

    markers = _manifest(storage)['ad_markers']
    assert markers == [{'start': 25.0, 'end': 45.0, 'confidence': 0.8,
                        'reason': 'sponsor read'}]


def test_worker_threads_run_inside_the_run_context():
    db = _db()
    storage = _storage()
    _settings(db)
    _episode()
    seen = {'transcribe': [], 'detect': []}

    class ContextTranscriber:
        def transcribe(self, path, **kwargs):
            seen['transcribe'].append(run_context.current_run_id())
            return [{'start': 0.0, 'end': 1.0, 'text': 'segment'}]

    class ContextDetector:
        def detect_ads(self, segments, **kwargs):
            seen['detect'].append(run_context.current_run_id())
            return {'ads': []}

    def fake_slice_ffmpeg(*args):
        open(args[-1], 'wb').close()

    queue = MagicMock()
    queue.poll.return_value = 'running'
    ctx = run_context.begin(SLUG, EPISODE, run_id='run-ctx-1')
    try:
        with patch('cancel.ProcessingQueue', return_value=queue), \
             patch.object(streaming_jit, '_ffmpeg', side_effect=fake_slice_ffmpeg):
            _run(db, storage, transcriber=ContextTranscriber(),
                 detector=ContextDetector(),
                 pipeline=streaming_jit._ParallelTranscriber, listener=True)
    finally:
        run_context.end(ctx)

    assert seen['transcribe'] and set(seen['transcribe']) == {'run-ctx-1'}
    assert seen['detect'] and set(seen['detect']) == {'run-ctx-1'}


def test_cancel_requested_through_the_database_stops_within_a_chunk():
    db = _db()
    storage = _storage()
    _settings(db)
    _episode()
    encode_calls = []
    queue = MagicMock()
    queue.poll.side_effect = lambda run_id: (
        'cancel_requested' if encode_calls else 'running')

    def recording_encode(original_path, start, end, dest, bitrate, channels, sample_rate):
        encode_calls.append((round(start), round(end)))
        with open(dest, 'wb') as f:
            f.write(b'piece')

    ctx = run_context.begin(SLUG, EPISODE, run_id='run-cancel-1')
    try:
        with patch('cancel.ProcessingQueue', return_value=queue), \
             pytest.raises(ProcessingCancelled):
            _run(db, storage, encode=recording_encode, listener=True)
    finally:
        run_context.end(ctx)

    assert _manifest(storage)['state'] == 'cancelled'
    assert all(end <= 30 for _, end in encode_calls)
    assert db.get_episode(SLUG, EPISODE)['reprocess_mode'] != 'reprocess'


def test_stream_format_is_decided_once_stored_and_reused_on_resume():
    db = _db()
    storage = _storage()
    _settings(db, stream_bitrate='auto')
    db.set_setting('audio_bitrate', '96k')
    _episode()
    pieces = []

    def recording_encode(original_path, start, end, dest, bitrate, channels, sample_rate):
        pieces.append((bitrate, channels, sample_rate))
        with open(dest, 'wb') as f:
            f.write(b'piece')

    try:
        _run(db, storage, encode=recording_encode, listener=True, layout=(2, 44100))
    finally:
        db.set_setting('audio_bitrate', '128k')

    assert set(pieces) == {('96k', 2, 44100)}
    assert _manifest(storage)['stream_format'] == {
        'bitrate': '96k', 'channels': 2, 'sample_rate': 44100}

    out_path, _ = streaming_jit.stream_paths(storage, SLUG, EPISODE)
    write_layout(storage, SLUG, EPISODE, [
        {'pos': 0.0, 'chunk_end': 30.0, 'cuts': [], 'ads_removed': 0, 'ads_seconds': 0.0, 'emitted_bytes': 4}])
    out_path.write_bytes(b'AAAABCDEAD')
    seed_stream_run(db, SLUG, EPISODE, 'streaming',
                    stream_format={'bitrate': '64k', 'channels': 1, 'sample_rate': 22050})
    pieces.clear()
    _run(db, storage, encode=recording_encode, listener=True, layout=(2, 44100))
    assert set(pieces) == {('64k', 1, 22050)}


def test_history_row_counts_audio_over_busy_time_for_this_run_only():
    db = _db()
    storage = _storage()
    _settings(db)
    _episode()
    storage.get_original_path(SLUG, EPISODE).parent.mkdir(parents=True, exist_ok=True)
    out_path, _ = streaming_jit.stream_paths(storage, SLUG, EPISODE)
    write_layout(storage, SLUG, EPISODE, [
        {'pos': 0.0, 'chunk_end': 30.0, 'cuts': [], 'ads_removed': 0, 'ads_seconds': 0.0, 'emitted_bytes': 4}])
    out_path.write_bytes(b'AAAABCDEAD')
    seed_stream_run(db, SLUG, EPISODE, 'streaming',
                    stream_format={'bitrate': '64k', 'channels': 1, 'sample_rate': 24000})

    class SlowDetector:
        def detect_ads(self, segments, **kwargs):
            time.sleep(0.3)
            return {'ads': []}

    _run(db, storage, detector=SlowDetector(), listener=True)

    row = _history_rows(db)[0]
    stats = json.loads(row['processing_stats_json'])
    # Only the resumed run's own chunk (30s of audio) counts, not the 60s episode.
    assert stats['stream_seconds'] == 30.0
    assert row['stream_outcome'] == 'completed'
    assert 0 < row['stream_speed'] <= 30.0 / 0.3


def test_real_encoding_keeps_source_layout_across_pieces_after_a_cut():
    db = _db()
    storage = _storage()
    _settings(db, stream_bitrate='auto')
    original = storage.get_original_path(SLUG, EPISODE)
    original.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ['ffmpeg', '-y', '-v', 'error', '-f', 'lavfi',
         '-i', 'sine=frequency=330:duration=65', '-ac', '2', '-ar', '44100',
         '-b:a', '128k', str(original)],
        check=True)
    db.create_podcast(SLUG, f'local://{SLUG}', feed_type='local')
    db.upsert_episode(SLUG, EPISODE, original_url=f'local://{EPISODE}',
                      title='Episode', status='discovered')
    detector = FakeDetector(ads={'windows': [(0, 30, [(10.0, 20.0)])]})

    with patch.object(status_service, 'update_job_stage'), \
         patch.object(status_service, 'complete_job'):
        streaming_jit.run_streaming_episode(
            db, storage, FakeTranscriber(), detector, SLUG, EPISODE,
            None, 'Episode', 'Podcast', 'Description')

    out_path, _ = streaming_jit.stream_paths(storage, SLUG, EPISODE)
    assert _manifest(storage)['stream_format'] == {
        'bitrate': '128k', 'channels': 2, 'sample_rate': 44100}
    probe = subprocess.run(
        ['ffprobe', '-v', 'error', '-select_streams', 'a:0', '-show_entries',
         'stream=channels,sample_rate', '-of', 'json', str(out_path)],
        capture_output=True, text=True, check=True)
    stream = json.loads(probe.stdout)['streams'][0]
    assert (stream['channels'], int(stream['sample_rate'])) == (2, 44100)
    decode = subprocess.run(
        ['ffmpeg', '-v', 'error', '-i', str(out_path), '-f', 's16le', '-'],
        capture_output=True, check=True)
    assert decode.stderr == b''
    decoded_seconds = len(decode.stdout) / 2 / 2 / 44100
    assert abs(decoded_seconds - 55.0) < 1.5


def _episode_with_hint(hint):
    """An episode whose feed declared ``hint`` seconds (upsert_episode does not store rss_duration)."""
    original = _episode(rss_duration=hint)
    db = _db()
    db.get_connection().execute(
        "UPDATE episodes SET rss_duration = ? WHERE episode_id = ?", (hint, EPISODE))
    db.get_connection().commit()
    return original


def _sized_encode(calls):
    """Writes as many bytes as the bitrate would produce and records the bitrate used."""
    def encode(original_path, start, end, dest, bitrate, channels, sample_rate):
        calls.append(bitrate)
        with open(dest, 'wb') as f:
            f.write(bytes(int((end - start) * streaming_jit._bitrate_bps(bitrate) / 8)))
    return encode


def _retry_count(db):
    return db.get_episode_stream_state(SLUG, EPISODE).get('retry_count') or 0


def test_a_source_twenty_percent_longer_than_its_rss_duration_completes_at_a_lower_bitrate():
    db = _db()
    storage = _storage()
    _settings(db)
    _listen(wanted_offset=10**9)
    _episode_with_hint(600.0)
    calls = []

    _run(db, storage, duration=720.0, encode=_sized_encode(calls), listener=False)

    manifest = _manifest(storage)
    out_path, _ = streaming_jit.stream_paths(storage, SLUG, EPISODE)
    assert manifest['state'] == 'done' and not manifest.get('error')
    assert '64k' not in calls and set(calls) == {'56k'}
    assert manifest['stream_format']['bitrate'] == '56k'
    assert out_path.stat().st_size == manifest['declared_size']
    assert _retry_count(db) == 0
    assert _history_rows(db)[0]['stream_outcome'] == 'completed'


def test_a_source_that_cannot_fit_even_at_the_lowest_rate_hands_off_without_spending_a_retry():
    db = _db()
    storage = _storage()
    _settings(db)
    _listen(wanted_offset=10**9)
    _episode_with_hint(60.0)
    calls = []

    _run(db, storage, duration=2000.0, encode=_sized_encode(calls), listener=False)

    manifest = _manifest(storage)
    episode = db.get_episode_stream_state(SLUG, EPISODE)
    assert manifest['state'] == 'paused' and manifest['no_resume'] is True
    assert not manifest.get('error')
    assert calls == []
    assert _retry_count(db) == 0
    assert episode['reprocess_mode'] is None and episode['status'] == 'discovered'
    assert db.has_open_queue_row(SLUG, EPISODE)
    row = _history_rows(db)[0]
    assert row['status'] == 'completed'
    assert row['stream_outcome'] == 'abandoned' and row['is_stream'] == 1


def test_a_source_whose_real_duration_shows_after_chunks_were_emitted_hands_off_cleanly():
    db = _db()
    storage = _storage()
    _settings(db)
    db.set_setting('stream_jit_enabled', 'true')
    db.set_setting('stream_slots', '1')
    _listen(wanted_offset=10**9)
    _episode_with_hint(60.0)
    out_path, _ = streaming_jit.stream_paths(storage, SLUG, EPISODE)
    calls = []

    def probe(path=None):
        return 2000.0 if out_path.exists() and out_path.stat().st_size > 0 else 60.0

    _run(db, storage, duration=probe, encode=_sized_encode(calls), listener=False)

    run = db.get_stream_run(SLUG, EPISODE)
    episode = db.get_episode_stream_state(SLUG, EPISODE)
    assert run['state'] == 'paused' and run['no_resume'] and not run['error']
    assert len(calls) > 0 and out_path.stat().st_size > 0
    assert _retry_count(db) == 0
    assert episode['status'] == 'streamed' and db.has_open_queue_row(SLUG, EPISODE)
    assert _stream_outcome(_history_rows(db)[0]) == 'abandoned'
    # A reader gets the bytes that exist and the response ends; no resume is started.
    with patch.object(streaming_jit, 'time', FakeClock()):
        got = b''.join(streaming_jit.stream_hold_generator(storage, db, SLUG, EPISODE))
    assert got == out_path.read_bytes()


def test_a_crash_between_the_layout_write_and_the_row_update_resumes_without_a_gap_or_a_repeat():
    db = _db()
    storage = _storage()
    _settings(db)
    _episode()

    class Crash(BaseException):
        pass

    real = db.record_stream_chunk
    seen = []

    def crash_on_second(*args, **kwargs):
        seen.append(1)
        if len(seen) == 2:
            raise Crash()
        return real(*args, **kwargs)

    with patch.object(db, 'record_stream_chunk', side_effect=crash_on_second), pytest.raises(Crash):
        _run(db, storage, listener=True)
    out_path, _ = streaming_jit.stream_paths(storage, SLUG, EPISODE)
    lagging = db.get_stream_run(SLUG, EPISODE)
    layout = _manifest(storage)
    # The layout file is one chunk ahead of the row, and the file holds both chunks.
    assert len(layout['chunks']) == 2 and lagging['output_seconds'] == layout['chunks'][0]['chunk_end']
    assert out_path.stat().st_size == layout['chunks'][1]['emitted_bytes']

    encode_calls = []

    def recording_encode(original_path, start, end, dest, bitrate, channels, sample_rate):
        encode_calls.append((start, end))
        with open(dest, 'wb') as f:
            f.write(b'piece')

    _run(db, storage, encode=recording_encode, listener=True)

    assert encode_calls == []
    view = _manifest(storage)
    assert view['state'] == 'done' and [c['pos'] for c in view['chunks']] == [0.0, 30.0]
    assert out_path.stat().st_size == view['declared_size']
    assert out_path.read_bytes().startswith(b'piecepiece')


def test_the_layout_file_holds_only_the_chunk_layout_and_markers():
    db = _db()
    storage = _storage()
    _settings(db)
    _episode()
    _run(db, storage, listener=True)
    _, manifest_path = streaming_jit.stream_paths(storage, SLUG, EPISODE)
    layout = streaming_jit._read_manifest(manifest_path)
    assert set(layout) == {'chunks', 'ad_markers'}


def test_a_handed_off_stream_is_never_resumed_by_a_reader():
    db = _db()
    storage = _storage()
    _settings(db)
    _listen(wanted_offset=10**9)
    _episode_with_hint(60.0)
    _run(db, storage, duration=2000.0, listener=False)
    db.set_setting('stream_jit_enabled', 'true')
    try:
        assert streaming_jit.request_stream_start(db, storage, SLUG, EPISODE, relay=False) is None
    finally:
        db.set_setting('stream_jit_enabled', 'false')


def test_an_overflow_that_could_not_be_predicted_hands_off_instead_of_raising_in_the_pad():
    db = _db()
    storage = _storage()
    _settings(db)
    _listen(wanted_offset=10**9)
    _episode_with_hint(60.0)

    def fat_encode(original_path, start, end, dest, bitrate, channels, sample_rate):
        with open(dest, 'wb') as f:
            f.write(bytes(450_000))

    _run(db, storage, duration=60.0, encode=fat_encode, listener=False)

    manifest = _manifest(storage)
    assert manifest['state'] == 'paused' and manifest['no_resume'] is True
    assert not manifest.get('error')
    assert _retry_count(db) == 0


@pytest.mark.parametrize('real,hint', [(720.0, 600.0), (60.0, 60.0), (63.0, 60.0)])
def test_no_stream_file_ever_exceeds_its_declared_size(real, hint):
    db = _db()
    storage = _storage()
    _settings(db)
    _listen(wanted_offset=10**9)
    _episode_with_hint(hint)

    _run(db, storage, duration=real, encode=_sized_encode([]), listener=False)

    out_path, _ = streaming_jit.stream_paths(storage, SLUG, EPISODE)
    manifest = _manifest(storage)
    assert manifest['state'] == 'done'
    assert out_path.stat().st_size == manifest['declared_size']


def test_fit_remaining_bitrate_respects_the_lowest_rate_of_the_sample_rate():
    fit = streaming_jit.fit_remaining_bitrate
    assert fit(1_000_000, 0, 100.0, '64k', 24000) == '64k'
    assert fit(1_000_000, 0, 400.0, '64k', 24000) == '16k'
    assert fit(1_000_000, 0, 4000.0, '64k', 24000) is None
    assert fit(1_000_000, 0, 400.0, '64k', 44100) is None
    assert fit(1_000_000, 0, 200.0, '64k', 44100) == '32k'
    assert fit(1_000_000, 1_000_000, 10.0, '64k', 24000) is None
    assert fit(1_000_000, 0, 0.0, '64k', 24000) == '64k'


class _FakeDownload:
    """A download that has produced nothing yet; each fake sleep of the run moves it one step."""

    def __init__(self, original, steps):
        self.original = original
        self.part = original.with_suffix('.part.mp3')
        self.steps = steps
        self.step = 0
        self.done = None
        self.errors = None
        self.abandoned = None

    def start(self, slug, eid, url, part_path, final_path, db, done, errors, abandoned=None, *args, **kwargs):
        self.done, self.errors, self.abandoned = done, errors, abandoned

    def tick(self):
        self.step += 1
        action = self.steps.get(self.step)
        if action:
            action(self)

    def write(self):
        with open(self.part, 'ab') as f:
            f.write(b'bytes')

    def finish(self):
        self.write()
        os.replace(self.part, self.original)
        self.done.set()

    def fail(self, message='boom'):
        self.errors.append(RuntimeError(message))
        self.done.set()


def _stream_without_original(steps, encode=None, ready=None):
    db = _db()
    storage = _storage()
    _settings(db)
    original = _episode(feed_type='subscribed')
    original.unlink()
    fake = _FakeDownload(original, steps)
    _run(db, storage, encode=encode, listener=True, download=fake.start,
         episode_url='https://example.com/a.mp3', clock=FakeClock(fake.tick), ready=ready)
    return fake


def test_a_stream_waits_for_a_download_that_creates_its_file_late():
    fake = _stream_without_original({3: _FakeDownload.write, 5: _FakeDownload.finish})

    manifest = _manifest(_storage())
    assert manifest['state'] == 'done' and not manifest.get('error')
    assert len(manifest['chunks']) == 2
    assert fake.step >= 3


def test_the_first_chunk_is_emitted_before_the_download_finishes():
    encoded_while_downloading = []

    def encode(original_path, start, end, dest, bitrate, channels, sample_rate):
        encoded_while_downloading.append(not fake.done.is_set())
        with open(dest, 'wb') as f:
            f.write(b'piece')

    seconds = {'ready': 0.0}

    def grow(download):
        seconds['ready'] += 15.0
        download.write()
        if seconds['ready'] >= 90.0:
            download.finish()

    def ready(path, needed, memo=None):
        return seconds['ready'] >= needed

    steps = {n: grow for n in range(1, 12)}
    db = _db()
    storage = _storage()
    _settings(db)
    original = _episode(feed_type='subscribed')
    original.unlink()
    fake = _FakeDownload(original, steps)
    _run(db, storage, encode=encode, listener=True, download=fake.start,
         episode_url='https://example.com/a.mp3', clock=FakeClock(fake.tick), ready=ready)

    assert encoded_while_downloading[0] is True
    assert _manifest(storage)['state'] == 'done'


@pytest.mark.parametrize('steps, message', [
    ({2: lambda d: d.fail('boom')}, 'audio download failed: boom'),
    ({2: lambda d: d.done.set()}, 'audio download produced no file'),
    ({}, 'audio download timed out'),
])
def test_a_download_that_never_produces_a_file_ends_the_stream_as_an_error(steps, message):
    db = _db()
    _stream_without_original(steps)

    manifest = _manifest(_storage())
    assert manifest['state'] == 'error'
    assert message in manifest['error'] and 'Errno' not in manifest['error']
    assert db.get_episode(SLUG, EPISODE)['status'] == 'discovered'
    assert db.has_open_queue_row(SLUG, EPISODE)
    assert _stream_outcome(_history_rows(db)[0]) == 'failed'


def test_a_download_that_finishes_while_chunks_are_behind_still_streams_every_chunk():
    steps = {1: _FakeDownload.write, 2: _FakeDownload.finish}
    _stream_without_original(steps)

    manifest = _manifest(_storage())
    assert manifest['state'] == 'done'
    assert [chunk['pos'] for chunk in manifest['chunks']] == [0.0, 30.0]


def test_a_finished_download_too_short_to_stream_ends_as_an_error():
    db = _db()
    storage = _storage()
    _settings(db)
    _episode(rss_duration=None)

    _run(db, storage, duration=0.5, listener=True)

    manifest = _manifest(storage)
    assert manifest['state'] == 'error' and 'no usable length' in manifest['error']


def test_ads_outside_the_chunk_window_are_counted_in_their_own_chunk_only():
    """Chunk 0 sees a 35-50s ad only in its lookahead; chunk 1 is told of a 5-12s ad before its own window. Only applied cuts count."""
    db = _db()
    storage = _storage()
    _settings(db)
    _episode()
    detector = FakeDetector(ads={'windows': [
        (0, 30, [(10.0, 14.0), (35.0, 50.0)]),
        (30, 60, [(5.0, 12.0), (35.0, 50.0)]),
    ]})

    _run(db, storage, detector=detector, listener=True)

    manifest = _manifest(storage)
    assert [chunk['ads_removed'] for chunk in manifest['chunks']] == [1, 1]
    assert manifest['ads_removed'] == 2
    assert manifest['ads_seconds'] == 19.0


class _FakeProbe:
    """Stands in for an ffprobe process: yields packet times, or blocks until killed."""

    def __init__(self, times=(), hang=False):
        self.pid = 4242
        self.times = list(times)
        self.hang = hang
        self.killed = threading.Event()
        self.waited = False
        self.returncode = None
        self.stdout = self

    def __iter__(self):
        for t in self.times:
            yield f'{t}\n'
        if self.hang:
            assert self.killed.wait(5), 'the probe was never killed'

    def poll(self):
        return self.returncode

    def kill(self):
        self.returncode = -9
        self.killed.set()

    def send_signal(self, sig):
        self.kill()

    def wait(self, timeout=None):
        self.waited = True
        self.returncode = self.returncode if self.returncode is not None else 0
        return self.returncode


class _ProbeFactory:
    """A subprocess.Popen replacement that hands out the queued fake probes in order."""

    def __init__(self, *probes):
        self.probes = list(probes)
        self.calls = []

    def __call__(self, cmd, **kwargs):
        self.calls.append(cmd)
        return self.probes.pop(0) if len(self.probes) > 1 else self.probes[0]


def test_a_growing_download_is_probed_again_once_it_has_grown(tmp_path):
    from utils import subprocess_registry
    part = tmp_path / 'a.part.mp3'
    part.write_bytes(b'x' * 10)
    early, later = _FakeProbe([0.0, 10.0, 20.0]), _FakeProbe([0.0, 20.0, 31.0])
    factory = _ProbeFactory(early, later)
    memo = {}
    with patch('subprocess.Popen', factory):
        assert streaming_jit._partial_audio_ready(part, 30.0, memo) is False
        assert streaming_jit._partial_audio_ready(part, 30.0, memo) is False
        assert len(factory.calls) == 1
        part.write_bytes(b'x' * 20)
        assert streaming_jit._partial_audio_ready(part, 30.0, memo) is True
    assert len(factory.calls) == 2
    assert early.killed.is_set() and later.killed.is_set() and early.waited and later.waited
    assert not subprocess_registry._processes


def test_a_probe_that_times_out_is_killed_and_reads_as_not_yet(tmp_path):
    from utils import subprocess_registry
    part = tmp_path / 'a.part.mp3'
    part.write_bytes(b'x' * 10)
    probe = _FakeProbe([0.0], hang=True)
    timers = []

    class FireAtOnce:
        def __init__(self, interval, function):
            self.interval, self.function = interval, function
            self.cancelled = False
            timers.append(self)

        def start(self):
            self.function()

        def cancel(self):
            self.cancelled = True

    with patch('subprocess.Popen', _ProbeFactory(probe)), \
            patch.object(streaming_jit, 'threading', SimpleNamespace(Timer=FireAtOnce)):
        assert streaming_jit._probe_packets_reach(part, 30.0) is False
    assert probe.killed.is_set() and probe.waited
    assert timers[0].interval == config.FFPROBE_TIMEOUT and timers[0].cancelled
    assert not subprocess_registry._processes


def test_a_missing_ffprobe_reads_as_not_yet(tmp_path):
    with patch('subprocess.Popen', side_effect=FileNotFoundError('ffprobe')):
        assert streaming_jit._probe_packets_reach(tmp_path / 'a.mp3', 5.0) is False


def test_a_download_that_dies_after_the_first_chunk_drops_a_connection_that_has_headers():
    db = _db()
    storage = _storage()
    probes = _ProbeFactory(_FakeProbe([0.0, 20.0, 41.0]))
    steps = {1: _FakeDownload.write, 6: lambda d: d.fail('boom')}

    _settings(db)
    original = _episode(feed_type='subscribed')
    original.unlink()
    fake = _FakeDownload(original, steps)
    real = streaming_jit._partial_audio_ready
    with patch('subprocess.Popen', probes):
        _run(db, storage, listener=True, download=fake.start,
             episode_url='https://example.com/a.mp3', clock=FakeClock(fake.tick), ready=real)

    manifest = _manifest(storage)
    assert manifest['state'] == 'error' and 'audio download failed: boom' in manifest['error']
    assert 'generatorcontextmanager' not in manifest['error'].lower()
    assert probes.calls
    assert db.get_episode(SLUG, EPISODE)['status'] == 'discovered'
    assert db.has_open_queue_row(SLUG, EPISODE) and not db.has_open_queue_row(SLUG, EPISODE, lane='stream')
    assert _stream_outcome(_history_rows(db)[0]) == 'failed'
    assert not _stream_files(storage)
    with pytest.raises(streaming_jit.StreamTruncated):
        list(streaming_jit.stream_hold_generator(storage, db, SLUG, EPISODE, start=0, end=99999))
    assert streaming_jit.active_holds() == 0


class _GiveUpClock(FakeClock):
    """A FakeClock whose run is aborted if it is still waiting after ``limit`` fake seconds."""

    def __init__(self, on_sleep, limit=400.0):
        super().__init__(on_sleep)
        self.limit = limit

    def sleep(self, seconds):
        if self.offset > self.limit:
            raise AssertionError(f'still waiting after {self.limit:.0f}s')
        super().sleep(seconds)


def _stalled_stream(steps, ready=None):
    db = _db()
    storage = _storage()
    _settings(db)
    original = _episode(feed_type='subscribed')
    original.unlink()
    fake = _FakeDownload(original, steps)
    clock = _GiveUpClock(fake.tick)
    _run(db, storage, listener=True, download=fake.start,
         episode_url='https://example.com/a.mp3', clock=clock, ready=ready)
    return fake, clock


@pytest.mark.parametrize('steps', [{}, {1: _FakeDownload.write}])
def test_a_download_that_sends_nothing_ends_the_stream_within_the_start_limit(steps):
    db = _db()
    fake, clock = _stalled_stream(steps, ready=lambda path, needed, memo=None: False)

    manifest = _manifest(_storage())
    assert manifest['state'] == 'error' and 'audio download timed out' in manifest['error']
    assert clock.offset <= streaming_jit.SOURCE_START_SECONDS + 5
    assert fake.abandoned.is_set()
    assert not streaming_jit._DOWNLOADS and not fake.part.exists()
    assert db.has_open_queue_row(SLUG, EPISODE) and not db.has_open_queue_row(SLUG, EPISODE, lane='stream')
    assert db.get_episode(SLUG, EPISODE)['status'] == 'discovered'


def test_a_download_that_stalls_after_the_first_chunk_keeps_the_long_limit():
    def ready(path, needed, memo=None):
        return needed <= 40.0

    fake, clock = _stalled_stream({1: _FakeDownload.write}, ready=ready)

    manifest = _manifest(_storage())
    assert manifest['state'] == 'error' and 'audio download timed out' in manifest['error']
    assert not _stream_files(_storage())
    assert streaming_jit.SOURCE_WAIT_SECONDS <= clock.offset <= streaming_jit.SOURCE_WAIT_SECONDS + 10
    assert fake.abandoned.is_set() and not fake.part.exists()


class _FakeResponse:
    def __init__(self, chunks, headers=None, on_chunk=None):
        self.headers = headers or {}
        self.chunks = chunks
        self.on_chunk = on_chunk
        self.closed = False

    def iter_content(self, chunk_size=0):
        for chunk in self.chunks:
            if self.on_chunk:
                self.on_chunk()
            yield chunk

    def close(self):
        self.closed = True


def _download_args(tmp_path, abandoned):
    part, final = tmp_path / 'e.part.mp3', tmp_path / 'e.mp3'
    return part, final, (SLUG, EPISODE, 'https://example.com/a.mp3', part, final, MagicMock(),
                         threading.Event(), [], abandoned)


def test_an_abandoned_download_that_wakes_late_writes_nothing(tmp_path):
    abandoned = threading.Event()
    abandoned.set()
    part, final, args = _download_args(tmp_path, abandoned)
    response = _FakeResponse([b'late'], {'Content-Length': '4'})
    with patch.object(streaming_jit, 'open_audio_stream', return_value=response):
        streaming_jit._download_progressive(*args)
    assert not part.exists() and not final.exists()
    assert args[5].update_stream_run.call_count == 0
    assert args[6].is_set() and response.closed


def test_a_download_abandoned_part_way_removes_its_partial_file_and_never_renames(tmp_path):
    abandoned = threading.Event()
    part, final, args = _download_args(tmp_path, abandoned)
    response = _FakeResponse([b'one', b'two', b'three'])
    seen = []
    response.on_chunk = lambda: (seen.append(1), abandoned.set() if len(seen) == 2 else None)
    with patch.object(streaming_jit, 'open_audio_stream', return_value=response):
        streaming_jit._download_progressive(*args)
    assert not part.exists() and not final.exists()
    assert len(seen) <= 3 and args[6].is_set() and response.closed


def test_a_completed_download_still_renames_when_never_abandoned(tmp_path):
    part, final, args = _download_args(tmp_path, threading.Event())
    with patch.object(streaming_jit, 'open_audio_stream', return_value=_FakeResponse([b'ab', b'cd'])):
        streaming_jit._download_progressive(*args)
    assert final.read_bytes() == b'abcd' and not part.exists() and not args[7]


def test_the_files_of_a_stream_that_ends_in_error_are_removed():
    db = _db()
    storage = _storage()
    _settings(db)
    _episode()

    def explode_second(original_path, start, end, dest, bitrate, channels, sample_rate):
        if start > 0:
            raise RuntimeError('encoder exploded')
        _fake_encode(original_path, start, end, dest, bitrate, channels, sample_rate)

    _run(db, storage, encode=explode_second, listener=True)

    assert _manifest(storage)['state'] == 'error'
    assert _stream_files(storage) == []
    assert db.get_stream_run(SLUG, EPISODE) is not None


def test_the_files_of_a_cancelled_stream_are_removed():
    db = _db()
    storage = _storage()
    _settings(db)
    _episode()
    cancel = threading.Event()

    def encode(original_path, start, end, dest, bitrate, channels, sample_rate):
        _fake_encode(original_path, start, end, dest, bitrate, channels, sample_rate)
        cancel.set()

    def check_cancel(event, slug, episode_id):
        if cancel.is_set():
            raise ProcessingCancelled()

    with patch.object(streaming_jit, '_check_cancel', check_cancel):
        with pytest.raises(ProcessingCancelled):
            _run(db, storage, encode=encode, listener=True)

    assert db.get_stream_run(SLUG, EPISODE)['state'] == 'cancelled'
    assert _stream_files(storage) == []


def test_a_reader_holding_the_response_when_the_stream_fails_ends_truncated_without_an_exception(caplog):
    db = _db()
    storage = _storage()
    _settings(db)
    _episode()
    state = {}

    def encode(original_path, start, end, dest, bitrate, channels, sample_rate):
        if start > 0:
            raise RuntimeError('encoder exploded')
        _fake_encode(original_path, start, end, dest, bitrate, channels, sample_rate)

    def fail_with_a_reader():
        # The reader has taken the first bytes and holds the open preview file when the stream fails.
        gen = streaming_jit.stream_hold_generator(storage, db, SLUG, EPISODE, start=0, end=99999)
        state['gen'] = gen
        state['first'] = next(gen)

    real_conclude = streaming_jit._conclude_stream

    def conclude(*args, **kwargs):
        fail_with_a_reader()
        real_conclude(*args, **kwargs)

    with patch.object(streaming_jit, '_conclude_stream', conclude):
        _run(db, storage, encode=encode, listener=True)

    assert state['first'] == b'piece'
    assert _stream_files(storage) == []
    with caplog.at_level('ERROR'), pytest.raises(streaming_jit.StreamTruncated):
        list(state['gen'])
    assert 'Stream hold generator failed' not in caplog.text
    assert streaming_jit.active_holds() == 0


def test_a_download_that_dies_while_a_chunk_is_cut_names_the_download_failure():
    db = _db()
    box = {}

    def encode(original_path, start, end, dest, bitrate, channels, sample_rate):
        box['fake'].fail('boom')
        raise subprocess.CalledProcessError(1, ['ffmpeg', '-i', str(original_path.with_suffix('.part.mp3'))])

    storage = _storage()
    _settings(db)
    original = _episode(feed_type='subscribed')
    original.unlink()
    box['fake'] = fake = _FakeDownload(original, {1: _FakeDownload.write})
    _run(db, storage, encode=encode, listener=True, download=fake.start,
         episode_url='https://example.com/a.mp3', clock=FakeClock(fake.tick))

    run = db.get_stream_run(SLUG, EPISODE)
    assert run['state'] == 'error' and 'audio download failed: boom' in run['error']
    assert 'ffmpeg' not in run['error'] and 'CalledProcessError' not in run['error']


def test_all_ad_chunk_does_not_fail_the_run():
    """A chunk that is entirely ad emits no bytes, and the run carries on."""
    db = _db()
    storage = _storage()
    _settings(db)
    _episode()
    encode_calls = []

    def recording_encode(original_path, start, end, dest, bitrate, channels, rate):
        encode_calls.append((round(start), round(end)))
        with open(dest, 'wb') as f:
            f.write(b'piece')

    # Chunk 0 (0-30) is entirely inside the detected ad (0-35.8); chunk 1 emits.
    detector = FakeDetector(ads={'windows': [
        (0, 30, [(0.0, 35.8)]),
        (30, 60, [(0.0, 5.8)]),
    ]})

    _run(db, storage, encode=recording_encode, detector=detector, listener=True)

    manifest = _manifest(storage)
    assert manifest['done'] is True
    for start, end in _encoded_ranges(encode_calls):
        assert start >= 35, (start, end)


def test_begin_stream_failure_runs_cleanup_and_completes_job():
    db = _db()
    storage = _storage()
    _settings(db)
    _episode()
    with patch.object(streaming_jit, '_begin_stream', side_effect=RuntimeError('begin exploded')), \
            patch.object(status_service, 'complete_job') as complete:
        streaming_jit.run_streaming_episode(
            db, storage, FakeTranscriber(), FakeDetector(),
            SLUG, EPISODE, f'local://{EPISODE}', 'Episode', 'Podcast', 'Description')
    complete.assert_called_once_with(SLUG, EPISODE)
    assert _history_rows(db)[0]['stream_outcome'] == 'failed'


def test_begin_stream_does_not_zero_extend_missing_or_short_preview():
    db = _db()
    storage = _storage()
    _settings(db)
    _episode()
    out_path, manifest_path = streaming_jit.stream_paths(storage, SLUG, EPISODE)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    seed_stream_run(db, SLUG, EPISODE, 'paused')
    write_layout(storage, SLUG, EPISODE, chunks=[{'pos': 0.0, 'chunk_end': 30.0, 'emitted_bytes': 1000}])
    out_path.write_bytes(b'short')

    _, resuming, chunks, emitted_bytes, _ = streaming_jit._begin_stream(
        db, SLUG, EPISODE, out_path, manifest_path, db.get_episode_stream_state(SLUG, EPISODE))
    assert resuming is False
    assert chunks == []
    assert emitted_bytes == 0
    assert not out_path.exists()


def test_begin_stream_raises_when_stream_row_missing_after_begin():
    db = _db()
    storage = _storage()
    _episode()
    out_path, manifest_path = streaming_jit.stream_paths(storage, SLUG, EPISODE)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with patch.object(db, 'begin_stream_run'), \
            patch.object(db, 'get_stream_run', return_value=None), \
            pytest.raises(RuntimeError, match='stream run row missing'):
        streaming_jit._begin_stream(db, SLUG, EPISODE, out_path, manifest_path, {})


def test_short_rss_duration_hint_does_not_truncate_live_download():
    db = _db()
    storage = _storage()
    _settings(db, stream_chunk_seconds='30', stream_first_chunk_seconds='30')
    original = _episode(rss_duration=30.0, feed_type='subscribed')
    original.unlink()
    probed_durations = [30.0]

    def grow_then_finish(d):
        d.write()
        probed_durations[0] = 60.0
        d.finish()

    fake = _FakeDownload(original, {1: _FakeDownload.write, 3: grow_then_finish})
    _run(db, storage, duration=lambda _p: probed_durations[0], listener=True,
         download=fake.start, episode_url='https://example.com/a.mp3',
         clock=FakeClock(fake.tick))

    manifest = _manifest(storage)
    assert manifest['state'] == 'done'
    assert [c['pos'] for c in manifest['chunks']] == [0.0, 30.0]


def test_resume_after_chunk_length_change_starts_at_previous_chunk_end():
    db = _db()
    storage = _storage()
    _settings(db, stream_chunk_seconds='60', stream_first_chunk_seconds='45')
    _episode(rss_duration=90.0)
    out_path, manifest_path = streaming_jit.stream_paths(storage, SLUG, EPISODE)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(b'piece')
    seed_stream_run(db, SLUG, EPISODE, 'paused',
                    stream_format={'bitrate': '64k', 'channels': 1, 'sample_rate': 24000})
    write_layout(storage, SLUG, EPISODE, chunks=[{'pos': 0.0, 'chunk_end': 25.0, 'emitted_bytes': 5}])

    _run(db, storage, duration=90.0, listener=True)

    manifest = _manifest(storage)
    assert manifest['state'] == 'done'
    assert [c['pos'] for c in manifest['chunks']] == [0.0, 25.0, 85.0]


def test_mid_stream_part_exceeding_declared_size_hands_off_without_overflow():
    db = _db()
    storage = _storage()
    _settings(db)
    _episode(rss_duration=60.0)
    seed_stream_run(db, SLUG, EPISODE, 'fetching', declared_size=20)
    out_path, _ = streaming_jit.stream_paths(storage, SLUG, EPISODE)

    def oversized_encode(original_path, start, end, dest, bitrate, channels, sample_rate):
        with open(dest, 'wb') as f:
            f.write(b'x' * 25)

    # Bypass fit_remaining_bitrate so the per-piece overflow guard itself is exercised.
    with patch.object(streaming_jit, 'fit_remaining_bitrate', return_value='64k'):
        _run(db, storage, encode=oversized_encode, listener=True)

    manifest = _manifest(storage)
    assert manifest['state'] == 'paused' and manifest['no_resume'] is True
    assert not out_path.exists()
    assert list(out_path.parent.glob(f'{EPISODE}-stream-part-*.mp3')) == []


def test_detection_filters_confidence_keep_actions_opening_exclusion_and_forwards_metadata():
    db = _db()
    storage = _storage()
    _settings(db)
    _episode(rss_duration=60.0)
    db.set_setting('min_cut_confidence', '0.80')
    db.set_setting('ad_detection_exclude_start_seconds', '15')
    db.update_podcast(SLUG, description='Show desc', detection_notes='Watch for reads',
                      language_override='de',
                      segment_category_actions=json.dumps({'self_promo': 'keep'}))
    seen_detect = []
    seen_transcribe = []

    class CapturingPipeline(FakePipeline):
        def __init__(self, transcriber, slug, episode_id, original_path, **kwargs):
            seen_transcribe.append(kwargs.get('language_override'))

    class FilteringDetector:
        def detect_ads(self, segments, **kwargs):
            seen_detect.append(kwargs)
            if segments[0]['start'] == 0.0:
                return {'ads': [
                    {'start': 5.0, 'end': 10.0, 'confidence': 0.95, 'category': 'sponsor'},
                    {'start': 16.0, 'end': 20.0, 'confidence': 0.65, 'category': 'sponsor'},
                    {'start': 20.0, 'end': 24.0, 'confidence': 0.95, 'category': 'self_promo'},
                    {'start': 24.0, 'end': 28.0, 'confidence': 0.95, 'category': 'sponsor'},
                ]}
            return {'ads': []}

    encode_calls = []

    def recording_encode(original_path, start, end, dest, bitrate, channels, rate):
        encode_calls.append((round(start), round(end)))
        _fake_encode(original_path, start, end, dest, bitrate, channels, rate)

    _run(db, storage, encode=recording_encode, detector=FilteringDetector(),
         pipeline=CapturingPipeline, listener=True)

    assert seen_transcribe == ['de']
    assert seen_detect[0]['podcast_description'] == 'Show desc'
    assert seen_detect[0]['detection_notes'] == 'Watch for reads'
    assert seen_detect[0]['action_map']['self_promo'] == 'keep'
    # Only the 24-28s sponsor ad survives opening exclusion (15s), min_cut_confidence (0.80), and keep action.
    assert _encoded_ranges(encode_calls) == [(0, 24), (28, 30), (30, 60)]
    assert _manifest(storage)['ads_removed'] == 1
    assert _history_rows(db)[0]['ads_detected'] == 1


def test_local_feed_never_calls_open_audio_stream():
    db = _db()
    storage = _storage()
    _settings(db)
    original = _episode(feed_type='local')
    original.unlink()
    with patch.object(streaming_jit, 'open_audio_stream', side_effect=AssertionError('must not fetch local://')):
        _run(db, storage, episode_url=f'local://{EPISODE}', listener=True)
    assert _manifest(storage)['state'] == 'error'
    assert 'no local episode audio exists' in _manifest(storage)['error']


def test_download_progressive_pops_registry_forwards_user_agent_and_abandon_closes_response(tmp_path):
    db = _db()
    _episode(feed_type='subscribed')
    closed = []
    started = threading.Event()
    gate = threading.Event()

    class BlockingResponse:
        headers = {'Content-Length': '100'}

        def iter_content(self, chunk_size=65536):
            started.set()
            gate.wait(timeout=5)
            yield b'chunk'

        def close(self):
            closed.append(True)
            gate.set()

    seen_ua = []
    part = tmp_path / 'a.part.mp3'
    final = tmp_path / 'a.mp3'
    done = threading.Event()
    errors = []
    abandoned = threading.Event()
    entry = {'done': done, 'error': errors, 'abandoned': abandoned, 'response': None}
    streaming_jit._DOWNLOADS[(SLUG, EPISODE)] = entry

    def fake_open(url, user_agent=None):
        seen_ua.append(user_agent)
        return BlockingResponse()

    with patch.object(streaming_jit, 'open_audio_stream', side_effect=fake_open):
        t = threading.Thread(target=streaming_jit._download_progressive, args=(
            SLUG, EPISODE, 'https://example.com/a.mp3', part, final, db,
            done, errors, abandoned, 'CustomUA/1.0', entry))
        t.start()
        assert started.wait(timeout=5)
        streaming_jit._abandon_download(SLUG, EPISODE, final)
        t.join(timeout=5)

    assert seen_ua == ['CustomUA/1.0']
    assert len(closed) >= 1
    assert (SLUG, EPISODE) not in streaming_jit._DOWNLOADS
    assert done.is_set()


def test_conclude_done_keep_preview_deletes_or_stamps_original_file():
    db = _db()
    storage = _storage()
    _settings(db)
    original = _episode(feed_type='subscribed')
    db.set_setting('stream_followup_enabled', 'false')
    db.set_setting('keep_original_audio', 'false')
    out_path, _ = streaming_jit.stream_paths(storage, SLUG, EPISODE)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(b'preview')
    seed_stream_run(db, SLUG, EPISODE, 'streaming')

    streaming_jit._conclude_stream(db, SLUG, EPISODE, out_path, 'done')
    assert not original.exists()

    # When keep_original_audio is true, original stays and episodes.original_file is stamped.
    original.write_bytes(b'source-audio')
    db.set_setting('keep_original_audio', 'true')
    seed_stream_run(db, SLUG, EPISODE, 'streaming')
    streaming_jit._conclude_stream(db, SLUG, EPISODE, out_path, 'done')
    assert original.exists()
    assert db.get_episode(SLUG, EPISODE)['original_file'] == f'episodes/{EPISODE}-original.mp3'


def test_record_stream_history_finalizes_run_log():
    db = _db()
    _episode()
    with patch('main_app.pipeline.finalize._finalize_run_log') as fin:
        streaming_jit._record_stream_history(
            db, SLUG, EPISODE, 'Podcast', 'Episode', 30.0, 2.0, 1.5, 2, 'completed')
    assert fin.call_count == 1
    args = fin.call_args.args
    assert args[0] is db and isinstance(args[1], int) and args[1] > 0
    assert args[2:] == (SLUG, EPISODE)
