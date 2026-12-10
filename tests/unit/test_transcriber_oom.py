"""Transcription OOM stats, GPU admission guard, and no-false-success health.

A GPU-OOM retry must (a) record the outcome (final batch size, retry count, device, retry-success) for
processing_stats_json, (b) release GPU memory between attempts and on exhaustion, (c) preserve the CUDA
cause so the episode retry classifier stops futile retries and get_local_transcriber_health() reports
unavailable, (d) bound concurrent local CUDA transcriptions so two runs cannot double-allocate VRAM, and
(e) reach /system/status from any gunicorn worker via shared state, following the configured backend.
"""

import json
import sys
import tempfile
import threading
import time
import weakref
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from tests.app_bootstrap import bootstrap

_test_data_dir = bootstrap('transcriber_oom_test_')

import database  # noqa: E402
import main_app.processing as processing  # noqa: E402
from main_app.pipeline import common, finalize, failure
import transcriber as transcriber_mod  # noqa: E402
from transcriber import Transcriber, local  # noqa: E402
from transcriber.helper import HelperClient  # noqa: E402
from main_app.pipeline.common import is_transient_error
from transcribe_helper.protocol import LOAD_OOM_MESSAGE  # noqa: E402
from utils.errors import HelperCrashedError, ModelLoadError  # noqa: E402
from utils.limiter import ResizableLimiter  # noqa: E402


def _db():
    return database.Database()


def _fresh():
    _db().set_setting(local.BATCH_CEILING_SETTING, '')
    _clear_outcome_state()
    return Transcriber()


def _clear_outcome_state(monkeypatch=None):
    """Drop both the in-process mirror and the shared outcome record."""
    _db().set_setting(transcriber_mod.local.LOCAL_OUTCOME_SETTING, '')
    if monkeypatch is not None:
        monkeypatch.setattr(transcriber_mod.local, '_last_local_transcription_outcome', None)
    else:
        transcriber_mod.local._last_local_transcription_outcome = None


def _no_network(*args, **kwargs):
    raise AssertionError('status health reporting must not fire a request')


class _FakePipeline:
    """Raises CUDA OOM for the first `failures` calls, then yields no segments."""

    def __init__(self, failures, error='CUDA out of memory'):
        self.failures = failures
        self.error = error
        self.batch_sizes = []

    def transcribe(self, path, **kwargs):
        self.batch_sizes.append(kwargs['batch_size'])
        if len(self.batch_sizes) <= self.failures:
            raise RuntimeError(self.error)
        info = type('Info', (), {'language': 'en', 'language_probability': 0.99})()
        return iter([]), info


def _patch_common(monkeypatch, pipeline):
    monkeypatch.setenv('WHISPER_DEVICE', 'cuda')
    monkeypatch.setattr(transcriber_mod.local.WhisperModelSingleton,
                        'get_batched_pipeline', classmethod(lambda cls: pipeline))
    monkeypatch.setattr(transcriber_mod.local.WhisperModelSingleton,
                        'get_current_model_name', classmethod(lambda cls: 'fake-model'))
    monkeypatch.setattr(transcriber_mod.local.WhisperModelSingleton,
                        'unload_model', classmethod(lambda cls: None))
    monkeypatch.setattr(Transcriber, 'get_audio_duration', lambda self, p: 30 * 60)
    monkeypatch.setattr(Transcriber, 'preprocess_audio', lambda self, p: None)


def test_oom_reduction_then_success_records_batch_and_retry_stats(monkeypatch):
    """One OOM (16 -> 8) then success: last_transcription_stats carries the
    final (reduced) batch size and the retry it took to get there."""
    pipeline = _FakePipeline(failures=1)
    _patch_common(monkeypatch, pipeline)
    monkeypatch.setattr(Transcriber, 'clear_cuda_cache', lambda self: None)

    t = _fresh()
    result = t.transcribe('/nonexistent/audio.mp3')

    assert result == []
    assert pipeline.batch_sizes == [16, 8]
    stats = t.last_transcription_stats
    assert stats['outcome'] == 'success'
    assert stats['batch_size'] == 8
    assert stats['retry_count'] == 1
    assert stats['retry_succeeded'] is True
    assert stats['device'] == 'cuda'
    assert stats['model'] == 'fake-model'


def test_oom_releases_old_model_before_reload(monkeypatch):
    _patch_common(monkeypatch, MagicMock())
    monkeypatch.setattr(Transcriber, 'clear_cuda_cache', lambda self: None)
    first_ref = None
    loads = 0

    def load_pipeline(cls):
        nonlocal first_ref, loads
        loads += 1
        if loads == 1:
            pipeline = _FakePipeline(failures=1)
            first_ref = weakref.ref(pipeline)
            return pipeline
        assert first_ref() is None
        return _FakePipeline(failures=0)

    monkeypatch.setattr(
        transcriber_mod.local.WhisperModelSingleton,
        'get_batched_pipeline',
        classmethod(load_pipeline),
    )

    assert _fresh().transcribe('/nonexistent/audio.mp3') == []
    assert loads == 2


def test_exhaustion_records_failed_outcome_and_releases_gpu_memory(monkeypatch):
    """All retries burn OOM: the outcome is recorded as failed (not a
    silent success), and GPU memory is released both between attempts and
    on final cleanup."""
    clear_calls = []
    monkeypatch.setattr(transcriber_mod, 'clear_gpu_memory', lambda: clear_calls.append(1))
    pipeline = _FakePipeline(failures=99)
    _patch_common(monkeypatch, pipeline)

    t = _fresh()
    result = t.transcribe('/nonexistent/audio.mp3')

    assert result is None
    stats = t.last_transcription_stats
    assert stats['outcome'] == 'failed'
    assert stats['retry_count'] == 2
    assert stats['retry_succeeded'] is False
    # clear_gpu_memory ran before each of the 3 attempts, after each of the
    # 2 OOMs, and once more on final cleanup: not a one-shot no-op.
    assert len(clear_calls) >= 3


@pytest.fixture(autouse=True)
def _identity_hallucination_filter(monkeypatch):
    monkeypatch.setattr(transcriber_mod.segments, 'filter_hallucinations', lambda segs: segs)


def _chunked_transcriber(chunk_result, stats):
    """A Transcriber whose per-chunk decode is stubbed, for the chunked-loop tests."""
    t = Transcriber.__new__(Transcriber)
    t.get_audio_duration = MagicMock(return_value=3600.0)
    t.transcribe = MagicMock(return_value=chunk_result)
    t.last_transcription_stats = stats
    return t


def _extract_chunk(*args, **kwargs):
    handle = tempfile.NamedTemporaryFile(suffix='.wav', delete=False)
    handle.close()
    return handle.name


def test_chunked_parakeet_warm_up_never_loads_whisper(monkeypatch):
    """The warm-up that overlaps chunk extraction loads the selected backend only."""
    t = _chunked_transcriber([], {})
    monkeypatch.setattr(transcriber_mod.local, '_require_local_transcription', lambda backend=None: None)

    with patch('transcriber.chunking.extract_audio_chunk', side_effect=_extract_chunk), \
            patch('transcriber.settings._get_whisper_settings',
                  return_value={'backend': 'parakeet'}), \
            patch('transcriber.clear_gpu_memory'), \
            patch.object(transcriber_mod.local.WhisperModelSingleton, 'get_batched_pipeline',
                         side_effect=AssertionError('faster-whisper must not load')), \
            patch.object(transcriber_mod.ParakeetModelSingleton, 'get_instance') as warm_up:
        t.transcribe_chunked('/tmp/input.mp3')

    warm_up.assert_called_once()


def test_chunked_cuda_exhaustion_preserves_permanent_error(monkeypatch):
    t = _chunked_transcriber(None, {'error': 'CUDA failed with error out of memory'})

    with patch('transcriber.chunking.calculate_optimal_chunk_duration',
               return_value=(1800.0, 'test')), \
            patch('transcriber.chunking.extract_audio_chunk', side_effect=_extract_chunk), \
            patch('transcriber.settings._get_whisper_settings',
                  return_value={'backend': 'local'}), \
            patch('transcriber.clear_gpu_memory'), \
            patch.object(transcriber_mod.local.WhisperModelSingleton,
                         'get_batched_pipeline', return_value=MagicMock()), \
            patch.object(transcriber_mod.local.WhisperModelSingleton, 'unload_model'):
        with pytest.raises(RuntimeError, match='CUDA.*out of memory') as exc_info:
            t.transcribe_chunked('/tmp/input.mp3')

    assert is_transient_error(exc_info.value) is False


LOAD_OOM = 'CUDA failed with error out of memory'


def test_model_load_oom_error_is_transient_and_avoids_the_oom_words():
    error = ModelLoadError(LOAD_OOM_MESSAGE)
    message = str(error).lower()
    assert 'cuda' not in message and 'oom' not in message and 'memory' not in message
    assert is_transient_error(error) is True


@pytest.fixture
def fake_helper_client():
    root = Path(__file__).resolve().parents[2]
    client = HelperClient(command=[sys.executable, '-u', str(root / 'tests' / 'helper_fake_main.py')],
                          src_dir=str(root / 'src'))
    yield client
    client.terminate()


def _load_through_helper(client, model):
    return client.ensure_loaded('local', {'model': model, 'device': 'cuda', 'compute_type': 'auto',
                                          'cpu_threads': 0}, {'device_auto': False})


@pytest.mark.helper_spawn
def test_load_oom_through_the_helper_is_a_transient_load_error(fake_helper_client):
    with pytest.raises(ModelLoadError) as exc_info:
        _load_through_helper(fake_helper_client, 'oom-load')
    message = str(exc_info.value).lower()
    assert str(exc_info.value) == LOAD_OOM_MESSAGE
    assert 'cuda' not in message and 'oom' not in message and 'memory' not in message
    # The original exception cannot cross the process boundary, so there is no __cause__ to carry.
    assert exc_info.value.__cause__ is None and exc_info.value.exc_type == 'RuntimeError'
    assert is_transient_error(exc_info.value) is True


@pytest.mark.helper_spawn
def test_load_failure_other_than_oom_through_the_helper_keeps_its_error(fake_helper_client):
    with pytest.raises(RuntimeError, match='fake other load failure') as exc_info:
        _load_through_helper(fake_helper_client, 'other-load')
    assert not isinstance(exc_info.value, ModelLoadError)


def test_transcribe_propagates_a_model_load_failure(monkeypatch):
    _patch_common(monkeypatch, None)

    def fail_load(cls):
        raise ModelLoadError('Whisper model could not be loaded')

    monkeypatch.setattr(transcriber_mod.local.WhisperModelSingleton,
                        'get_batched_pipeline', classmethod(fail_load))
    t = _fresh()
    with pytest.raises(ModelLoadError):
        t.transcribe('/nonexistent/audio.mp3')
    assert t.last_transcription_stats['outcome'] == 'failed'


def _chunked(transcribe):
    t = _chunked_transcriber(None, {})
    t.transcribe = transcribe

    with patch('transcriber.chunking.calculate_optimal_chunk_duration',
               return_value=(1800.0, 'test')), \
            patch('transcriber.chunking.extract_audio_chunk', side_effect=_extract_chunk), \
            patch('transcriber.settings._get_whisper_settings',
                  return_value={'backend': 'local'}), \
            patch('transcriber.clear_gpu_memory'), \
            patch.object(transcriber_mod.local.WhisperModelSingleton,
                         'get_batched_pipeline', return_value=MagicMock()), \
            patch.object(transcriber_mod.local.WhisperModelSingleton, 'unload_model'):
        t.transcribe_chunked('/tmp/input.mp3')


def test_chunked_model_load_failure_is_raised_without_shrinking_chunks():
    transcribe = MagicMock(side_effect=ModelLoadError('Whisper model could not be loaded'))
    with pytest.raises(ModelLoadError):
        _chunked(transcribe)
    assert transcribe.call_count == 1


def test_chunked_helper_crash_is_not_read_as_out_of_memory():
    transcribe = MagicMock(side_effect=HelperCrashedError('killed: out of memory in cuda'))
    with pytest.raises(HelperCrashedError):
        _chunked(transcribe)
    assert transcribe.call_count == 1


def _handle_failure(error, retry_count=0):
    episode_data = {'retry_count': retry_count}
    with patch.object(processing, 'db') as db, \
            patch.object(finalize, '_record_history_row'), \
            patch.object(common, '_require_publication_owner'), \
            patch.object(common, '_publish_status'), \
            patch.object(finalize, 'get_episode_token_totals',
                         return_value={'input_tokens': 0, 'output_tokens': 0, 'cost': 0.0}), \
            patch.object(failure, 'get_episode_token_totals',
                         return_value={'input_tokens': 0, 'output_tokens': 0, 'cost': 0.0}), \
            patch.object(failure, 'is_offline_queue_enabled', return_value=False), \
            patch.object(finalize, 'fire_event'), \
            patch.object(failure, 'fire_event'):
        db.get_episode.return_value = episode_data
        failure._handle_processing_failure(
            'example-podcast', 'a1b2c3d4e5f6', 'An Episode', 'Example Show',
            episode_data, error, start_time=0.0)
        return db.upsert_episode.call_args.kwargs


def test_model_load_failure_is_retried_not_permanently_failed(caplog):
    with caplog.at_level('INFO'):
        status = _handle_failure(ModelLoadError('Whisper model could not be loaded'))
    assert status['status'] == processing.EpisodeStatus.FAILED.value
    assert status['retry_count'] == 1
    assert 'Transcription model failed to load, will retry' in caplog.text


def test_model_load_failure_respects_the_retry_cap():
    status = _handle_failure(ModelLoadError('Whisper model could not be loaded'),
                             retry_count=failure.MAX_EPISODE_RETRIES - 1)
    assert status['status'] == processing.EpisodeStatus.PERMANENTLY_FAILED.value


def test_chunk_oom_after_reductions_stays_permanent():
    status = _handle_failure(RuntimeError(f'Local CUDA transcription failed: {LOAD_OOM}'))
    assert status['status'] == processing.EpisodeStatus.PERMANENTLY_FAILED.value


def test_admission_guard_serializes_concurrent_cuda_transcriptions(monkeypatch):
    """Two local CUDA transcriptions must never run inside the pipeline at
    the same time: they would double-allocate VRAM on the same device."""
    monkeypatch.setattr(transcriber_mod.local, '_GPU_ADMISSION_LIMITER', ResizableLimiter(1))
    monkeypatch.setattr(transcriber_mod.local, '_refresh_gpu_admission_limit', lambda: 1)
    monkeypatch.setenv('WHISPER_DEVICE', 'cuda')
    monkeypatch.setattr(transcriber_mod.local.WhisperModelSingleton,
                        'get_current_model_name', classmethod(lambda cls: 'fake-model'))
    monkeypatch.setattr(transcriber_mod.local.WhisperModelSingleton,
                        'unload_model', classmethod(lambda cls: None))
    monkeypatch.setattr(Transcriber, 'get_audio_duration', lambda self, p: 30 * 60)
    monkeypatch.setattr(Transcriber, 'preprocess_audio', lambda self, p: None)
    monkeypatch.setattr(Transcriber, 'clear_cuda_cache', lambda self: None)

    concurrency = {'current': 0, 'max': 0}
    lock = threading.Lock()

    class _SlowPipeline:
        def transcribe(self, path, **kwargs):
            with lock:
                concurrency['current'] += 1
                concurrency['max'] = max(concurrency['max'], concurrency['current'])
            time.sleep(0.05)
            with lock:
                concurrency['current'] -= 1
            info = type('Info', (), {'language': 'en', 'language_probability': 0.99})()
            return iter([]), info

    monkeypatch.setattr(transcriber_mod.local.WhisperModelSingleton,
                        'get_batched_pipeline', classmethod(lambda cls: _SlowPipeline()))

    t = _fresh()
    threads = [threading.Thread(target=t.transcribe, args=('/nonexistent/audio.mp3',))
               for _ in range(3)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()

    assert concurrency['max'] == 1


def test_admission_guard_is_a_pass_through_on_cpu(monkeypatch):
    """CPU transcription shares no VRAM, so the guard must not serialize it."""
    monkeypatch.setattr(transcriber_mod.local, '_GPU_ADMISSION_LIMITER', ResizableLimiter(1))
    monkeypatch.setattr(transcriber_mod.local, '_refresh_gpu_admission_limit', lambda: 1)
    pipeline = _FakePipeline(failures=0)
    _patch_common(monkeypatch, pipeline)
    monkeypatch.setenv('WHISPER_DEVICE', 'cpu')
    monkeypatch.setattr(Transcriber, 'clear_cuda_cache', lambda self: None)

    t = _fresh()
    # A held permit (simulating another in-flight CUDA run) must not block a
    # CPU run at all.
    transcriber_mod.local._GPU_ADMISSION_LIMITER.acquire()
    try:
        result = t.transcribe('/nonexistent/audio.mp3')
    finally:
        transcriber_mod.local._GPU_ADMISSION_LIMITER.release()

    assert result == []


def test_health_reports_available_with_no_prior_attempt(monkeypatch):
    _clear_outcome_state(monkeypatch)
    health = transcriber_mod.local.get_local_transcriber_health()
    assert health['available'] is True
    assert health['lastOutcome'] is None


def test_health_reports_available_after_a_successful_run(monkeypatch):
    _clear_outcome_state(monkeypatch)
    monkeypatch.setattr(transcriber_mod.local, '_last_local_transcription_outcome',
                        {'outcome': 'success', 'batch_size': 8, 'retry_count': 1,
                         'device': 'cpu'})
    health = transcriber_mod.local.get_local_transcriber_health()
    assert health['available'] is True
    assert health['lastOutcome']['status'] == 'success'


def test_health_reports_unavailable_after_gpu_exhaustion(monkeypatch):
    """The single required guarantee: an OOM exhaustion must not read as a
    healthy transcriber quietly failing episode after episode."""
    _clear_outcome_state(monkeypatch)
    monkeypatch.setattr(transcriber_mod.local, '_last_local_transcription_outcome',
                        {'outcome': 'failed', 'batch_size': 4, 'retry_count': 2,
                         'retry_succeeded': False, 'device': 'cpu'})
    health = transcriber_mod.local.get_local_transcriber_health()
    assert health['available'] is False
    assert health['lastOutcome']['status'] == 'failed'


def test_health_ignores_an_outcome_from_another_device(monkeypatch):
    """A record from a device no longer configured says nothing about the
    device now in use."""
    _clear_outcome_state(monkeypatch)
    monkeypatch.setattr(transcriber_mod.local, '_last_local_transcription_outcome',
                        {'outcome': 'failed', 'device': 'cuda'})
    monkeypatch.setenv('WHISPER_DEVICE', 'cpu')
    health = transcriber_mod.local.get_local_transcriber_health()
    assert health['available'] is True
    assert health['lastOutcome'] is None


def test_transcribe_records_outcome_into_module_level_health_state(monkeypatch):
    """transcribe() itself keeps get_local_transcriber_health() current, not
    just the per-instance last_transcription_stats."""
    pipeline = _FakePipeline(failures=99)
    _patch_common(monkeypatch, pipeline)

    t = _fresh()
    t.transcribe('/nonexistent/audio.mp3')

    health = transcriber_mod.local.get_local_transcriber_health()
    assert health['available'] is False
    assert health['lastOutcome']['status'] == 'failed'


def test_recorded_outcome_survives_a_worker_without_the_module_global(monkeypatch):
    """The worker answering /system/status is not necessarily the worker that
    transcribed, so the outcome has to come back from shared state."""
    pipeline = _FakePipeline(failures=99)
    _patch_common(monkeypatch, pipeline)

    t = _fresh()
    t.transcribe('/nonexistent/audio.mp3')

    # Stand in for a second gunicorn worker: same DB, no in-process mirror.
    monkeypatch.setattr(transcriber_mod.local, '_last_local_transcription_outcome', None)

    health = transcriber_mod.local.get_local_transcriber_health()
    assert health['available'] is False
    assert health['lastOutcome']['status'] == 'failed'
    assert health['lastOutcome']['device'] == 'cuda'
    assert health['lastOutcome']['backend'] == transcriber_mod.local.WHISPER_BACKEND_LOCAL
    assert health['lastOutcome']['observedAt']


def test_shared_outcome_wins_over_an_older_in_process_mirror(monkeypatch):
    """Another worker's newer failure must not be masked by this worker's
    older success."""
    _clear_outcome_state(monkeypatch)
    monkeypatch.setenv('WHISPER_DEVICE', 'cpu')
    monkeypatch.setattr(transcriber_mod.local, '_last_local_transcription_outcome',
                        {'outcome': 'success', 'device': 'cpu',
                         'observed_at': '2026-01-01T00:00:00Z'})
    _db().set_setting(transcriber_mod.local.LOCAL_OUTCOME_SETTING, json.dumps(
        {'outcome': 'failed', 'device': 'cpu', 'backend': 'local',
         'observed_at': '2026-01-02T00:00:00Z'}))

    health = transcriber_mod.local.get_local_transcriber_health()
    assert health['available'] is False
    assert health['lastOutcome']['observedAt'] == '2026-01-02T00:00:00Z'


def test_unreadable_shared_outcome_falls_back_to_the_in_process_mirror(monkeypatch):
    _clear_outcome_state(monkeypatch)
    monkeypatch.setenv('WHISPER_DEVICE', 'cpu')
    monkeypatch.setattr(transcriber_mod.local, '_last_local_transcription_outcome',
                        {'outcome': 'failed', 'device': 'cpu',
                         'observed_at': '2026-01-01T00:00:00Z'})
    _db().set_setting(transcriber_mod.local.LOCAL_OUTCOME_SETTING, 'banana')

    health = transcriber_mod.local.get_local_transcriber_health()
    assert health['available'] is False


def test_health_follows_the_configured_backend(monkeypatch):
    """A local OOM exhaustion is not the API backend's health, and must not
    be reported as it once the backend setting points at an API."""
    _clear_outcome_state(monkeypatch)
    monkeypatch.setenv('WHISPER_DEVICE', 'cpu')
    monkeypatch.setattr(transcriber_mod.local, '_last_local_transcription_outcome',
                        {'outcome': 'failed', 'device': 'cpu',
                         'observed_at': '2026-01-01T00:00:00Z'})
    db = _db()
    try:
        db.set_setting('whisper_backend', transcriber_mod.local.WHISPER_BACKEND_LOCAL)
        local_health = transcriber_mod.remote.get_transcriber_health()
        assert local_health['backend'] == transcriber_mod.local.WHISPER_BACKEND_LOCAL
        assert local_health['available'] is False

        db.set_setting('whisper_backend', transcriber_mod.WHISPER_BACKEND_API)
        db.set_setting('whisper_api_base_url', 'http://whisper.invalid/v1')
        api_health = transcriber_mod.remote.get_transcriber_health()
        assert api_health['backend'] == transcriber_mod.WHISPER_BACKEND_API
        assert api_health['probed'] is False
        assert 'lastOutcome' not in api_health
    finally:
        db.set_setting('whisper_backend', transcriber_mod.local.WHISPER_BACKEND_LOCAL)
        db.set_setting('whisper_api_base_url', '')


def test_api_backend_health_uses_a_cached_probe_not_a_fresh_request(monkeypatch):
    """/system/status is polled, so the API reading comes from the probe
    cache rather than an outbound request per tick."""
    monkeypatch.setattr(transcriber_mod.remote, 'safe_get', _no_network)
    db = _db()
    try:
        db.set_setting('whisper_backend', transcriber_mod.WHISPER_BACKEND_API)
        db.set_setting('whisper_api_base_url', 'http://whisper.invalid/v1')
        transcriber_mod.remote._health_cache.set(
            'http://whisper.invalid/v1',
            {'available': False, 'instances': []})

        health = transcriber_mod.remote.get_transcriber_health()
        assert health['available'] is False
        assert health['probed'] is True
        assert health['instanceCount'] == 0
    finally:
        transcriber_mod.remote._health_cache.delete('http://whisper.invalid/v1')
        db.set_setting('whisper_backend', transcriber_mod.local.WHISPER_BACKEND_LOCAL)
        db.set_setting('whisper_api_base_url', '')


def test_health_reports_parakeet_backend(monkeypatch):
    _clear_outcome_state(monkeypatch)
    monkeypatch.setenv('WHISPER_DEVICE', 'cpu')
    monkeypatch.setattr(transcriber_mod.parakeet_transcriber, 'parakeet_available', lambda: True)
    db = _db()
    try:
        db.set_setting('whisper_backend', transcriber_mod.WHISPER_BACKEND_PARAKEET)
        health = transcriber_mod.remote.get_transcriber_health()
        assert health['backend'] == 'parakeet'
        assert health['available'] is True
        monkeypatch.setattr(transcriber_mod.parakeet_transcriber, 'parakeet_available', lambda: False)
        health = transcriber_mod.remote.get_transcriber_health()
        assert health['available'] is False
        assert 'onnx-asr' in health['reason']
    finally:
        db.set_setting('whisper_backend', transcriber_mod.local.WHISPER_BACKEND_LOCAL)


def test_health_ignores_other_backend_outcome(monkeypatch):
    _clear_outcome_state(monkeypatch)
    monkeypatch.setenv('WHISPER_DEVICE', 'cpu')
    monkeypatch.setattr(transcriber_mod.parakeet_transcriber, 'parakeet_available', lambda: True)
    transcriber_mod.local._record_local_transcription_outcome(
        {'outcome': 'success', 'backend': transcriber_mod.local.WHISPER_BACKEND_LOCAL, 'device': 'cpu'})
    health = transcriber_mod.local.get_local_transcriber_health('parakeet')
    assert health['lastOutcome'] is None
    assert health['available'] is True


def test_transcribe_routes_to_parakeet_decoder(monkeypatch, tmp_path):
    import wave
    wav = tmp_path / 'p.wav'
    with wave.open(str(wav), 'wb') as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(b'\x00\x00' * 1600)
    _clear_outcome_state(monkeypatch)
    monkeypatch.setenv('WHISPER_DEVICE', 'cpu')
    monkeypatch.setattr(transcriber_mod.local, '_require_local_transcription', lambda backend=None: None)
    seg = {'start': 0.0, 'end': 1.0, 'text': 'Hello there', 'words': []}
    decode = MagicMock(return_value=[seg])
    monkeypatch.setattr(transcriber_mod.parakeet_transcriber, 'decode', decode)
    monkeypatch.setattr(transcriber_mod.settings, 'parakeet_cpu_workers', lambda: 3)
    settings = {'backend': 'parakeet', 'language': 'en'}
    with patch.object(transcriber_mod.local.WhisperModelSingleton, 'get_batched_pipeline',
                      side_effect=AssertionError('faster-whisper must not load')):
        t = transcriber_mod.Transcriber()
        result = t.transcribe(str(wav), preprocessed=True, whisper_settings=settings)
    assert [s['text'] for s in result] == ['Hello there']
    decode.assert_called_once_with(str(wav), 'en', 3)
    assert t.last_transcription_stats['backend'] == 'parakeet'
    assert t.last_transcription_stats['model'] == 'nemo-parakeet-tdt-0.6b-v3'


@pytest.mark.parametrize('stored,expected', [(None, 1), ('4', 4), ('16', 16), ('0', 1), ('17', 16), ('-3', 1), ('abc', 1)])
def test_parakeet_cpu_workers_setting_clamps_to_its_range(monkeypatch, stored, expected):
    fake_db = MagicMock()
    fake_db.get_setting_int.side_effect = lambda key, default: default if stored is None else _to_int(stored, default)
    monkeypatch.setattr(transcriber_mod.settings.database, 'Database', lambda: fake_db)
    assert transcriber_mod.settings.parakeet_cpu_workers() == expected


def _to_int(raw, default):
    try:
        return int(float(raw))
    except ValueError:
        return default
