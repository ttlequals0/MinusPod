"""Transcriber failover (#806)."""
import json
import logging
import threading
from unittest.mock import MagicMock, patch

import pytest

from tests.app_bootstrap import bootstrap
bootstrap('transcriber_failover_test_')

import failover
import transcriber
import run_context
from run_log import RunLogRecorder
from transcriber import ServiceUnavailableError, Transcriber
from utils.errors import LocalTranscriptionUnavailableError, TranscriptionRejectedError

ACTIVE = {'backend': 'openai-api', 'api_base_url': 'http://a.example.com/v1', 'api_key': 'k1',
          'api_model': 'whisper-1', 'language': 'en', 'skip_flac_compression': True, 'raw_api_chunks': False,
          'api_timeout': 60, 'max_attempts': 1}
FAILOVER = {**ACTIVE, 'api_base_url': 'http://b.example.com/v1', 'api_key': 'k2', 'is_failover': True}

_CHUNK_SETTINGS = {'max_chunk_seconds': 100, 'concurrent_chunks': 1, 'chunk_overlap_seconds': 10}


@pytest.fixture
def t():
    tr = Transcriber.__new__(Transcriber)
    tr.last_transcription_stats = {}
    return tr


def _seg(start, end):
    return [{'start': start, 'end': end, 'text': 'x', 'words': []}]


def _chunk_path_for(start):
    """Unambiguous per-chunk extraction path, keyed on the chunk's own start
    time so no chunk's path is ever a substring of another's."""
    return f'/tmp/chunk_start_{start:.1f}_.flac'


def test_active_failover_uses_failover_settings_up_front(t):
    with patch.object(failover, 'is_active', return_value=True), \
            patch.object(failover, 'is_configured', return_value=True), \
            patch.object(transcriber.settings, '_get_failover_whisper_settings', return_value=FAILOVER), \
            patch.object(t, 'get_audio_duration', return_value=100.0), \
            patch.object(t, '_transcribe_chunked_parallel_api', return_value=_seg(0, 1)) as api:
        t.transcribe_chunked('/tmp/a.mp3')
    assert api.call_args.args[2]['api_base_url'] == 'http://b.example.com/v1'


@pytest.mark.parametrize('backend', ['local', 'parakeet', 'mlx-whisper'])
def test_short_silent_audio_does_not_fall_back_to_chunks(t, backend, caplog):
    with patch.object(transcriber.local, '_require_local_transcription'), \
            patch.object(transcriber.local, 'WhisperModelSingleton') as model, \
            patch.object(transcriber.parakeet_transcriber, 'decode', return_value=[]), \
            patch.object(transcriber.mlx_whisper_transcriber, 'decode', return_value=([], None)), \
            patch.object(transcriber.chunking, 'calculate_optimal_chunk_duration', return_value=(100, 'test')), \
            patch.object(transcriber, '_ChunkPrefetcher') as prefetch, \
            patch.object(t, 'get_audio_duration', return_value=43.1), \
            patch.object(t, 'preprocess_audio', return_value=None), \
            patch.object(t, '_record_local_stats'), caplog.at_level(logging.INFO):
        model.get_batched_pipeline.return_value.transcribe.return_value = (
            iter([]), MagicMock(language='en', language_probability=1.0))
        assert t.transcribe_chunked('/tmp/a.mp3', whisper_settings={'backend': backend}) == []
    prefetch.assert_not_called()
    assert 'Detected primary language' not in caplog.text
    if backend == 'parakeet':
        assert 'Parakeet' in caplog.text and '0 segments' in caplog.text


@pytest.mark.parametrize('api', [False, True])
@pytest.mark.parametrize('first, second, expected', [
    ([], [], []),
    ([], None, None),
    (_seg(0, 1), None, _seg(0, 1)),
])
def test_empty_chunk_merge_requires_successful_decodes(t, api, first, second, expected):
    with patch.object(failover, 'is_configured', return_value=False), \
            patch.object(transcriber.settings, '_get_chunk_settings', return_value=_CHUNK_SETTINGS), \
            patch.object(transcriber, 'CHUNK_DEFAULT_DURATION_SECONDS', 100), \
            patch.object(transcriber.ParakeetModelSingleton, 'get_instance'), \
            patch.object(transcriber.chunking, 'extract_audio_chunk', return_value='/tmp/c.flac'), \
            patch.object(transcriber.common, 'unlink_quiet'), \
            patch.object(t, '_transcribe_via_api' if api else 'transcribe', side_effect=[first, second]):
        if api:
            result = t._transcribe_chunked_parallel_api('/tmp/a.mp3', 180.0, ACTIVE)
        else:
            result = t._transcribe_chunked_local_body('/tmp/a.mp3', 180.0, {'backend': 'parakeet'})
    assert result == expected


def test_chunk_outage_reruns_failed_chunks_on_failover(t):
    calls = []

    def fake_via_api(path, settings, **kw):
        calls.append(settings['api_base_url'])
        if settings['api_base_url'].startswith('http://a.'):
            if path == _chunk_path_for(100.0):
                return _seg(0, 1)
            raise ServiceUnavailableError('whisper', 'down')
        return _seg(0, 1)

    with patch.object(failover, 'is_active', return_value=False), \
            patch.object(failover, 'is_configured', return_value=True), \
            patch.object(failover, 'trigger', return_value=True) as trig, \
            patch.object(transcriber.settings, '_get_failover_whisper_settings', return_value=FAILOVER), \
            patch.object(transcriber.settings, '_get_chunk_settings', return_value=_CHUNK_SETTINGS), \
            patch.object(transcriber.chunking, 'extract_audio_chunk',
                        side_effect=lambda path, start, end, **k: _chunk_path_for(start)), \
            patch.object(transcriber.common, 'unlink_quiet'), \
            patch.object(t, '_transcribe_via_api', side_effect=fake_via_api), \
            patch('transcriber.segments.filter_hallucinations', side_effect=lambda s: s):
        segs = t._transcribe_chunked_parallel_api('/tmp/a.mp3', 300.0, ACTIVE)
    assert segs
    trig.assert_called_once()
    assert any(u.startswith('http://b.') for u in calls)


@pytest.mark.parametrize('first, retried, expected', [
    (_seg(0, 1), _seg(0, 1), _seg(0, 1) + _seg(100, 101)),
    ([], [], []),
    ([], None, None),
])
def test_same_backend_switch_keeps_already_finished_chunk_results(t, first, retried, expected):
    """Chunk 0 succeeds on the primary before chunk 1's outage is seen;
    its result must not be re-fetched on the failover pass."""
    calls = []

    def fake_via_api(path, settings, **kw):
        calls.append((path, settings['api_base_url']))
        if settings['api_base_url'].startswith('http://a.'):
            if path == _chunk_path_for(0.0):
                return first
            raise ServiceUnavailableError('whisper', 'down')
        return retried

    with patch.object(failover, 'is_active', return_value=False), \
            patch.object(failover, 'is_configured', return_value=True), \
            patch.object(failover, 'trigger', return_value=True), \
            patch.object(transcriber.settings, '_get_failover_whisper_settings', return_value=FAILOVER), \
            patch.object(transcriber.settings, '_get_chunk_settings', return_value=_CHUNK_SETTINGS), \
            patch.object(transcriber.chunking, 'extract_audio_chunk',
                        side_effect=lambda path, start, end, **k: _chunk_path_for(start)), \
            patch.object(transcriber.common, 'unlink_quiet'), \
            patch.object(t, '_transcribe_via_api', side_effect=fake_via_api), \
            patch('transcriber.segments.filter_hallucinations', side_effect=lambda s: s):
        segs = t._transcribe_chunked_parallel_api('/tmp/a.mp3', 180.0, ACTIVE)
    assert segs == expected
    assert [c for c in calls if c[0] == _chunk_path_for(0.0)] == [
        (_chunk_path_for(0.0), 'http://a.example.com/v1')]


def test_in_flight_chunk_skips_upload_after_switch_event_set(t):
    """R6: a chunk already past extraction when another chunk's connectivity
    error triggers the switch must not waste an upload on a discarded pass."""
    chunk1_extraction_started = threading.Event()
    release_chunk1_extraction = threading.Event()
    chunk1_done = threading.Event()
    via_api_calls = []

    def fake_extract(path, start, end, **kw):
        if start == 100.0:
            chunk1_extraction_started.set()
            assert release_chunk1_extraction.wait(5)
        return _chunk_path_for(start)

    def fake_via_api(path, settings, **kw):
        via_api_calls.append(path)
        if path == _chunk_path_for(0.0):
            # Do not fail chunk 0 until chunk 1 is already inside extraction,
            # so the race is deterministic: chunk 1 must pass the first
            # checkpoint before switch_event exists to be set.
            assert chunk1_extraction_started.wait(5)
            raise ServiceUnavailableError('whisper', 'down')
        return _seg(0, 1)

    def fake_unlink(path):
        if path == _chunk_path_for(100.0):
            chunk1_done.set()

    ctx = transcriber._ChunkPlanContext('/tmp/a.mp3', None, '', 2, 1)
    results = [None, None]
    with patch.object(transcriber.chunking, 'extract_audio_chunk', side_effect=fake_extract), \
            patch.object(transcriber.common, 'unlink_quiet', side_effect=fake_unlink), \
            patch.object(t, '_transcribe_via_api', side_effect=fake_via_api):
        worker = threading.Thread(
            target=Transcriber._run_chunk_plan,
            args=(t, ctx, [(0, 0.0, 100.0), (1, 100.0, 200.0)], ACTIVE, results),
            kwargs={'stop_on_connectivity_error': True})
        worker.start()
        assert chunk1_extraction_started.wait(5)
        assert ctx.switch_event.wait(5)
        worker.join(5)
        assert not worker.is_alive()
        release_chunk1_extraction.set()
        assert chunk1_done.wait(5)

    assert _chunk_path_for(100.0) not in via_api_calls
    assert results[1] is None


def test_outage_without_failover_configured_propagates(t):
    with patch.object(failover, 'is_active', return_value=False), \
            patch.object(failover, 'is_configured', return_value=False), \
            patch.object(transcriber.settings, '_get_chunk_settings', return_value=_CHUNK_SETTINGS), \
            patch.object(transcriber.chunking, 'extract_audio_chunk', return_value='/tmp/c.flac'), \
            patch.object(transcriber.common, 'unlink_quiet'), \
            patch.object(t, '_transcribe_via_api', side_effect=ServiceUnavailableError('whisper', 'down')):
        with pytest.raises(ServiceUnavailableError):
            t._transcribe_chunked_parallel_api('/tmp/a.mp3', 300.0, ACTIVE)


def test_single_shot_outage_switches_to_failover_api(t):
    """A short episode (duration below the chunk size) never reaches the
    chunk plan, so the trigger handling has to wrap the single-shot call
    directly (#806 review)."""
    calls = []

    def fake_transcribe(audio_path, language_override=None, whisper_settings=None, **kw):
        calls.append(whisper_settings['api_base_url'])
        if whisper_settings['api_base_url'].startswith('http://a.'):
            raise ServiceUnavailableError('whisper', 'down')
        return _seg(0, 1)

    with patch.object(failover, 'is_configured', return_value=True), \
            patch.object(failover, 'trigger', return_value=True) as trig, \
            patch.object(transcriber.settings, '_get_failover_whisper_settings', return_value=FAILOVER), \
            patch.object(transcriber.settings, '_get_chunk_settings', return_value=_CHUNK_SETTINGS), \
            patch.object(t, 'transcribe', side_effect=fake_transcribe):
        segs = t._transcribe_chunked_parallel_api('/tmp/a.mp3', 50.0, ACTIVE)
    assert segs
    trig.assert_called_once()
    assert any(u.startswith('http://b.') for u in calls)


def test_single_shot_outage_without_failover_configured_propagates(t):
    with patch.object(failover, 'is_configured', return_value=False), \
            patch.object(transcriber.settings, '_get_chunk_settings', return_value=_CHUNK_SETTINGS), \
            patch.object(t, 'transcribe', side_effect=ServiceUnavailableError('whisper', 'down')):
        with pytest.raises(ServiceUnavailableError):
            t._transcribe_chunked_parallel_api('/tmp/a.mp3', 50.0, ACTIVE)


def test_backend_type_switch_reruns_whole_episode_locally(t):
    local_fo = {**FAILOVER, 'backend': 'local', 'local_model': 'base'}
    with patch.object(failover, 'is_active', return_value=False), \
            patch.object(failover, 'is_configured', return_value=True), \
            patch.object(failover, 'trigger', return_value=True), \
            patch.object(transcriber.settings, '_get_failover_whisper_settings', return_value=local_fo), \
            patch.object(transcriber.settings, '_get_chunk_settings', return_value=_CHUNK_SETTINGS), \
            patch.object(transcriber.chunking, 'extract_audio_chunk', return_value='/tmp/c.flac'), \
            patch.object(transcriber.common, 'unlink_quiet'), \
            patch.object(t, '_transcribe_via_api', side_effect=ServiceUnavailableError('whisper', 'down')), \
            patch.object(t, '_transcribe_chunked_local', return_value=_seg(0, 1)) as local:
        segs = t._transcribe_chunked_parallel_api('/tmp/a.mp3', 300.0, ACTIVE)
    assert segs and local.called
    assert transcriber.settings._local_model_override.get() is None  # reset after the run


def test_local_chunked_switches_backend_on_trigger_error(t):
    """A local-backend outage (missing stack) fails over to the API backend."""
    local_settings = {'backend': 'local', 'language': 'en', 'is_failover': False}
    with patch.object(failover, 'is_configured', return_value=True), \
            patch.object(failover, 'trigger', return_value=True) as trig, \
            patch.object(transcriber.settings, '_get_failover_whisper_settings', return_value=FAILOVER), \
            patch.object(transcriber.local, '_require_local_transcription',
                        side_effect=LocalTranscriptionUnavailableError('no local stack')), \
            patch.object(t, 'get_audio_duration', return_value=300.0), \
            patch.object(t, '_transcribe_chunked_parallel_api', return_value=_seg(0, 1)) as api:
        segs = t._transcribe_chunked_local('/tmp/a.mp3', 300.0, local_settings, None)
    assert segs
    trig.assert_called_once()
    assert api.call_args.args[2]['api_base_url'] == 'http://b.example.com/v1'


def test_local_chunked_does_not_switch_when_already_on_failover(t):
    """Already on the failover config: a further trigger error must not loop."""
    failover_local_settings = {'backend': 'local', 'language': 'en', 'is_failover': True}
    with patch.object(failover, 'is_configured', return_value=True), \
            patch.object(failover, 'trigger') as trig, \
            patch.object(transcriber.local, '_require_local_transcription',
                        side_effect=LocalTranscriptionUnavailableError('no local stack')):
        with pytest.raises(LocalTranscriptionUnavailableError):
            t._transcribe_chunked_local('/tmp/a.mp3', 300.0, failover_local_settings, None)
    trig.assert_not_called()


def test_failover_settings_language_inherits_active():
    db = MagicMock()
    values = {'failover_whisper_backend': 'openai-api', 'failover_whisper_api_base_url': 'http://b.example.com/v1',
              'failover_whisper_api_model': 'whisper-1', 'failover_whisper_language': '',
              'failover_whisper_api_timeout_seconds': '120', 'whisper_language': 'de',
              'whisper_max_attempts': '2'}
    db.get_setting.side_effect = values.get
    db.get_secret.return_value = 'k2'
    db.get_setting_float.side_effect = lambda k, d: float(values.get(k, d))
    with patch('database.Database', return_value=db):
        s = transcriber.settings._get_failover_whisper_settings()
    assert s['language'] == 'de' and s['api_key'] == 'k2' and s['is_failover'] is True


@pytest.mark.parametrize('override', [None, ''])
def test_standby_attempts_inherit_current_active_value(override):
    db = MagicMock()
    db.get_setting.return_value = None
    db.get_secret.return_value = ''
    db.get_setting_float.side_effect = lambda key, fallback: fallback
    db.get_setting_int.side_effect = lambda key, fallback: int(override) if override else fallback
    active = {**ACTIVE, 'backend': 'local', 'max_attempts': 3}
    with patch('database.Database', return_value=db), patch.object(transcriber.settings, '_get_whisper_settings', return_value=active):
        assert transcriber.settings._get_failover_whisper_settings()['max_attempts'] == 3
        active['max_attempts'] = 7
        assert transcriber.settings._get_failover_whisper_settings()['max_attempts'] == 7


def test_standby_attempts_override_active_backend_setting():
    db = MagicMock()
    db.get_setting.return_value = None
    db.get_secret.return_value = ''
    db.get_setting_float.side_effect = lambda key, fallback: fallback
    db.get_setting_int.return_value = 5
    with patch('database.Database', return_value=db), patch.object(
            transcriber.settings, '_get_whisper_settings', return_value={**ACTIVE, 'backend': 'local', 'max_attempts': 3}):
        assert transcriber.settings._get_failover_whisper_settings()['max_attempts'] == 5
    db.get_setting_int.assert_called_once_with('failover_whisper_max_attempts', 3)


def test_single_shot_trigger_failure_reraises_original_error(t):
    original = ServiceUnavailableError('whisper', 'down')
    with patch.object(failover, 'is_configured', return_value=True), \
            patch.object(failover, '_apply_transition', side_effect=RuntimeError('db locked')), \
            patch.object(transcriber.settings, '_get_chunk_settings', return_value=_CHUNK_SETTINGS), \
            patch.object(t, 'transcribe', side_effect=original):
        with pytest.raises(ServiceUnavailableError) as exc:
            t._transcribe_chunked_parallel_api('/tmp/a.mp3', 50.0, ACTIVE)
    assert exc.value is original


def test_second_pass_classifies_on_its_own_errors(t):
    """First-pass outages must not make a non-connectivity second-pass failure look like one."""
    def fake_via_api(path, settings, **kw):
        if settings['api_base_url'].startswith('http://a.'):
            raise ServiceUnavailableError('whisper', 'down')
        raise ValueError('bad audio')

    seen = []
    real = Transcriber._run_chunk_plan

    def spy(*args, **kw):
        out = real(*args, **kw)
        seen.append(list(out[1]))
        return out

    with patch.object(failover, 'is_active', return_value=False), \
            patch.object(failover, 'is_configured', return_value=True), \
            patch.object(failover, 'trigger', return_value=True), \
            patch.object(transcriber.settings, '_get_failover_whisper_settings', return_value=FAILOVER), \
            patch.object(transcriber.settings, '_get_chunk_settings', return_value=_CHUNK_SETTINGS), \
            patch.object(transcriber.chunking, 'extract_audio_chunk',
                        side_effect=lambda path, start, end, **k: _chunk_path_for(start)), \
            patch.object(transcriber.common, 'unlink_quiet'), \
            patch.object(Transcriber, '_run_chunk_plan', spy), \
            patch.object(t, '_transcribe_via_api', side_effect=fake_via_api):
        assert t._transcribe_chunked_parallel_api('/tmp/a.mp3', 300.0, ACTIVE) is None
    assert seen[1] == []


def test_selecting_standby_without_dispatch_does_not_record_use(t):
    ctx = run_context.begin('example-podcast', 'a1b2c3d4e5f6', run_id='r-wfo')
    try:
        with patch.object(t, '_transcribe_via_api', return_value=_seg(0, 1)):
            t.transcribe('/tmp/a.mp3', whisper_settings=ACTIVE)
            assert ctx.whisper_failover_used is False
            t.transcribe('/tmp/a.mp3', whisper_settings=FAILOVER)
        assert ctx.whisper_failover_used is False
    finally:
        run_context.end(ctx)


def test_local_failover_model_override_covers_chunk_sizing(t):
    local_fo = {'backend': 'local', 'language': 'en', 'is_failover': True, 'local_model': 'base'}
    seen = []

    def body(*a, **k):
        seen.append(transcriber.local.WhisperModelSingleton.get_configured_model())
        return _seg(0, 1)

    with patch.object(transcriber.local, '_require_local_transcription'), \
            patch.object(t, '_transcribe_chunked_local_body', side_effect=body):
        t._transcribe_chunked_local('/tmp/a.mp3', 300.0, local_fo, None)
    assert seen == ['base']
    assert transcriber.settings._local_model_override.get() is None


def test_failed_whisper_upload_records_usage_only_at_dispatch(t, tmp_path):
    audio = tmp_path / 'upload.wav'
    audio.write_bytes(b'audio' * 1024)
    ctx = run_context.begin('example-podcast', 'whisper-upload', run_id='whisper-upload')
    try:
        with patch.object(t, 'preprocess_audio', return_value=None), \
                patch.object(transcriber.remote, 'safe_post', return_value=None) as upload:
            assert t._transcribe_via_api(str(audio), {**FAILOVER, 'api_base_url': ''}) is None
            assert ctx.failover_usage() is None
            assert upload.call_count == 0
            t._transcribe_via_api(str(audio), FAILOVER)
            assert upload.call_count == 1
            assert ctx.failover_usage() == {'llm': [], 'whisper': True}
    finally:
        run_context.end(ctx)


def test_failed_local_standby_decode_records_actual_usage(t):
    model = MagicMock()
    model.transcribe.side_effect = ValueError('decode failed')
    ctx = run_context.begin('example-podcast', 'local-decode', run_id='local-decode')
    try:
        with patch.object(transcriber.settings, 'active_whisper_settings', return_value={
                'backend': 'local', 'language': 'en', 'is_failover': True}), \
                patch.object(transcriber.local, '_require_local_transcription'), \
                patch.object(transcriber.local, '_gpu_admission_acquire', return_value=False), \
                patch.object(transcriber, 'resolve_whisper_device', return_value='cpu'), \
                patch.object(transcriber.local.WhisperModelSingleton, 'get_instance', return_value=(model, None)), \
                patch.object(t, 'preprocess_audio', return_value=None):
            assert t._transcribe_sequential('/tmp/local.wav') is None
        model.transcribe.assert_called_once()
        assert ctx.failover_usage() == {'llm': [], 'whisper': True}
    finally:
        run_context.end(ctx)


@pytest.mark.parametrize('status', [408, 429])
def test_exhausted_timeout_or_throttle_dispatches_standby_once(t, status):
    used = []
    error = (ServiceUnavailableError('whisper', '408 after retries') if status == 408
             else TranscriptionRejectedError(429, 'retry deadline exceeded'))
    def api(path, settings, **kwargs):
        used.append(settings['api_base_url'])
        if not settings.get('is_failover'):
            raise error
        return _seg(0, 1)
    with patch.object(failover, 'is_active', return_value=False), \
            patch.object(failover, 'is_configured', return_value=True), \
            patch.object(failover, 'trigger', return_value=True) as trigger, \
            patch.object(transcriber.settings, '_get_failover_whisper_settings', return_value=FAILOVER), \
            patch.object(transcriber.settings, '_get_chunk_settings', return_value=_CHUNK_SETTINGS), \
            patch.object(transcriber.chunking, 'extract_audio_chunk', return_value='/tmp/chunk.wav'), \
            patch.object(transcriber.common, 'unlink_quiet'), \
            patch.object(t, '_transcribe_via_api', side_effect=api), \
            patch('transcriber.segments.filter_hallucinations', side_effect=lambda segments: segments):
        assert t._transcribe_chunked_parallel_api('/tmp/audio.wav', 100.0, ACTIVE)
    trigger.assert_called_once()
    assert used == [ACTIVE['api_base_url'], FAILOVER['api_base_url']]


def test_active_but_disabled_or_unconfigured_standby_uses_primary():
    with patch.object(failover, 'is_active', return_value=True), \
            patch.object(failover, 'is_configured', return_value=False), \
            patch.object(transcriber.settings, '_get_whisper_settings', return_value=ACTIVE), \
            patch.object(transcriber.settings, '_get_failover_whisper_settings') as standby:
        assert transcriber.settings.active_whisper_settings() is ACTIVE
    standby.assert_not_called()


def test_whisper_switch_writes_run_log_line(t, tmp_path):
    recorder = RunLogRecorder('example-podcast', 'a1b2c3d4e5f6', logging.INFO, tmp_path)
    ctx = run_context.begin('example-podcast', 'a1b2c3d4e5f6', run_id='switch-run')
    recorder.attach()
    def api(path, settings, **kwargs):
        if not settings.get('is_failover'):
            raise ServiceUnavailableError('whisper', '503 after retries')
        return _seg(0, 1)
    try:
        with patch.object(failover, 'is_active', return_value=False), \
                patch.object(failover, 'is_configured', return_value=True), \
                patch.object(failover, 'trigger', return_value=True), \
                patch.object(transcriber.settings, '_get_failover_whisper_settings', return_value=FAILOVER), \
                patch.object(transcriber.settings, '_get_chunk_settings', return_value=_CHUNK_SETTINGS), \
                patch.object(transcriber.chunking, 'extract_audio_chunk', return_value='/tmp/chunk.wav'), \
                patch.object(transcriber.common, 'unlink_quiet'), \
                patch.object(t, '_transcribe_via_api', side_effect=api), \
                patch('transcriber.segments.filter_hallucinations', side_effect=lambda segments: segments):
            assert t._transcribe_chunked_parallel_api('/tmp/audio.wav', 100.0, ACTIVE)
    finally:
        recorder.detach()
        run_context.end(ctx)
    messages = [json.loads(line)['msg'] for line in recorder.temp_path.read_text().splitlines()]
    recorder.discard()
    assert any('switching to failover transcriber openai-api http://b.example.com' in m
               for m in messages)
