import fcntl
import logging
import sys
import threading
import time
import types
import wave

import numpy as np
import pytest

import config
import parakeet_transcriber as pt
from transcribe_helper import protocol
from transcribe_helper.parakeet_backend import ParakeetBackend, decode_windows

M = ' '  # onnx-asr replaces the SentencePiece marker with a space


class _Result:
    def __init__(self, tokens, timestamps):
        self.tokens, self.timestamps = tokens, timestamps


def _write_wav(path, seconds, rate=16000):
    data = (np.sin(np.arange(int(seconds * rate)) / 50) * 8000).astype('<i2')
    with wave.open(str(path), 'wb') as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes(data.tobytes())


def _write_ramp_wav(path, seconds, rate=16000):
    data = (np.arange(int(seconds * rate)) // rate * 100).astype('<i2')
    with wave.open(str(path), 'wb') as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes(data.tobytes())


def _never():
    return False


def _noop(done_s, total_s):
    pass


def _decode(model, path, language='en', workers=1, device='cpu', cancelled=_never, on_window=_noop):
    return decode_windows(model, str(path), language, workers, device, cancelled, on_window)


class _FakeModel:
    def __init__(self):
        self.calls = []

    def recognize(self, chunk, sample_rate):
        self.calls.append(len(chunk) / sample_rate)
        if len(self.calls) == 1:
            return _Result([M + 'one', M + 'edge'], [1.0, 28.5])
        return _Result([M + 'edge', M + 'two.', M + '\u043f\u0440\u0438'], [0.5, 2.0, 2.5])


def test_decode_dedupes_overlap_and_offsets(tmp_path):
    path = tmp_path / 'c.wav'
    _write_wav(path, 31.0)
    model = _FakeModel()
    words = [w for s in _decode(model, path) for w in s['words']]
    assert [w['word'] for w in words] == ['one', 'edge', 'two.']
    assert words[1]['start'] == 28.5
    assert words[2]['start'] == 30.0
    assert model.calls == [30.0, 3.0]


def test_decode_keeps_non_latin_for_auto(tmp_path):
    path = tmp_path / 'd.wav'
    _write_wav(path, 3.0)
    model = types.SimpleNamespace(
        recognize=lambda chunk, sample_rate: _Result([M + '\u043f\u0440\u0438'], [0.1]))
    assert _decode(model, path, 'auto')[0]['text'] == '\u043f\u0440\u0438'
    assert _decode(model, path, 'en') == []


def _boundary_model(first_ts, second_ts, first_word='edge', second_word='edge'):
    calls = []

    def recognize(chunk, sample_rate):
        calls.append(1)
        if len(calls) == 1:
            return _Result([M + 'one', M + first_word], [1.0, first_ts])
        return _Result([M + second_word, M + 'two.'], [second_ts - 28.0, 31.5 - 28.0])

    return types.SimpleNamespace(recognize=recognize)


@pytest.mark.parametrize('first_ts,second_ts', [(28.96, 29.04), (29.04, 28.96)])
def test_decode_boundary_word_emitted_once(tmp_path, first_ts, second_ts):
    path = tmp_path / 'e.wav'
    _write_wav(path, 33.0)
    words = [w['word'] for s in _decode(_boundary_model(first_ts, second_ts), path) for w in s['words']]
    assert words == ['one', 'edge', 'two.']


def test_decode_boundary_dedupe_ignores_case_and_punctuation(tmp_path):
    path = tmp_path / 'e.wav'
    _write_wav(path, 33.0)
    words = [w['word'] for s in _decode(_boundary_model(28.96, 29.04, 'Edge,', 'edge'), path)
             for w in s['words']]
    assert len(words) == 3 and sum(w.casefold().strip(',.') == 'edge' for w in words) == 1


def test_decode_window_of_space_prefixed_tokens_splits_into_segments(tmp_path):
    path = tmp_path / 'f.wav'
    _write_wav(path, 30.0)
    toks = [' a', ' b', ' c', ' d', ' e', ' f', ' g.', ' h', ' i', ' j', ' k', ' l.']
    stamps = [i * 2.0 for i in range(12)]
    model = types.SimpleNamespace(recognize=lambda chunk, sample_rate: _Result(toks, stamps))
    segs = _decode(model, path)
    assert [len(s['words']) for s in segs] == [7, 5]
    assert [w['start'] for w in segs[1]['words']] == stamps[7:]


class _OffsetModel:
    def __init__(self):
        self.threads = set()
        self.lock = threading.Lock()

    def recognize(self, chunk, sample_rate):
        with self.lock:
            self.threads.add(threading.current_thread().name)
        start = round(float(chunk[0]) * 32768 / 100)
        return _Result([M + f'a{start}', M + f'b{start}.'], [1.0, 15.0])


class _SeamModel:
    """Window starting at s emits m<s> late in the window and m<s-28> again at its start (the overlap re-decode)."""

    def __init__(self, seam=False, foreign=False):
        self.seam, self.foreign = seam, foreign

    def recognize(self, chunk, sample_rate):
        start = round(float(chunk[0]) * 32768 / 100)
        toks, stamps = [M + f'a{start}'], [1.0]
        if self.foreign:
            toks.append(M + '\u043f\u0440\u0438')
            stamps.append(5.0)
        if self.seam:
            if start:
                toks.append(M + f'm{start - 28}')
                stamps.append(0.5)
            if len(chunk) / sample_rate > 29:
                toks.append(M + f'm{start}')
                stamps.append(28.5)
        return _Result(toks, stamps)


def _flat_words(segments):
    return [w['word'] for s in segments for w in s['words']]


def _naive_words(model, path):
    samples, rate = pt.read_wav_float32(path)
    plan = pt.plan_windows(len(samples) / rate, config.PARAKEET_WINDOW_S, pt.PARAKEET_OVERLAP_S)
    return [w for window in plan for w in pt._decode_window(model, samples, rate, window)[2]]


_EQUALITY_CASES = [
    (False, False, 'en'), (True, False, 'en'), (False, True, 'en'), (False, True, None),
    (False, True, 'auto'), (True, True, 'en'),
]


def _reference_decode(model, path, language):
    """The pre-helper in-process decode: sequential windows, merge, script filter, grouping."""
    samples, rate = pt.read_wav_float32(path)
    plan = pt.plan_windows(len(samples) / rate, config.PARAKEET_WINDOW_S, pt.PARAKEET_OVERLAP_S)
    words = pt._merge_windows([pt._decode_window(model, samples, rate, window) for window in plan])
    if language in pt._ENGLISH:
        words, _ = pt.drop_non_latin_words(words)
    return pt.group_segments(words)


@pytest.mark.parametrize('workers,device', [(1, 'cpu'), (4, 'cpu'), (4, 'cuda')])
@pytest.mark.parametrize('seam,foreign,language', _EQUALITY_CASES)
def test_decode_windows_matches_the_old_decode_output(tmp_path, workers, device, seam, foreign, language):
    path = tmp_path / 'long.wav'
    _write_ramp_wav(path, 200.0)
    old_model = _SeamModel(seam, foreign) if (seam or foreign) else _OffsetModel()
    new_model = _SeamModel(seam, foreign) if (seam or foreign) else _OffsetModel()
    old = _reference_decode(old_model, path, language)
    assert _decode(new_model, path, language=language, workers=workers, device=device) == old
    assert len(old) > 4


def test_equality_cases_exercise_dedupe_and_the_script_filter(tmp_path):
    path = tmp_path / 'long.wav'
    _write_ramp_wav(path, 200.0)
    seam = _SeamModel(seam=True)
    assert len(_flat_words(_decode(seam, path))) < len(_naive_words(seam, path))
    foreign = _SeamModel(foreign=True)
    naive = _naive_words(foreign, path)
    assert any(w['word'] == '\u043f\u0440\u0438' for w in naive)
    assert '\u043f\u0440\u0438' not in _flat_words(_decode(foreign, path, language='en'))
    assert '\u043f\u0440\u0438' not in _flat_words(_decode(foreign, path, language=None))
    assert _flat_words(_decode(foreign, path, language='auto')).count('\u043f\u0440\u0438') > 0


def test_decode_windows_output_survives_the_json_pipe_unchanged(tmp_path):
    class _OnnxShapedModel:
        # onnx_asr builds timestamps as (step * np.asarray(indices)).tolist(): plain Python floats
        def recognize(self, chunk, sample_rate):
            start = round(float(chunk[0]) * 32768 / 100)
            stamps = (0.08 * np.asarray([12, 187, 360])).tolist()
            return _Result([M + f'a{start}', M + f'b{start}', M + f'c{start}.'], stamps)

    path = tmp_path / 'long.wav'
    _write_ramp_wav(path, 90.0)
    segments = _decode(_OnnxShapedModel(), path, workers=2)
    assert all(type(w[k]) is float for s in segments for w in s['words'] for k in ('start', 'end'))
    assert protocol.decode_frame(protocol.encode_frame({'ev': 'result', 'segments': segments}))['segments'] == segments


def test_exception_in_a_pool_window_propagates(tmp_path):
    def recognize(chunk, sample_rate):
        raise MemoryError('window')

    path = tmp_path / 'three.wav'
    _write_ramp_wav(path, 80.0)
    with pytest.raises(MemoryError):
        _decode(types.SimpleNamespace(recognize=recognize), path, workers=3)


def test_on_window_done_s_never_decreases_across_workers(tmp_path):
    class _SlowEarlyModel:
        def recognize(self, chunk, sample_rate):
            start = round(float(chunk[0]) * 32768 / 100)
            time.sleep(max(0.0, 0.3 - start / 200))
            return _Result([M + 'x'], [1.0])

    path = tmp_path / 'long.wav'
    _write_ramp_wav(path, 150.0)
    seen = []
    _decode(_SlowEarlyModel(), path, workers=4, on_window=lambda done, total: seen.append(done))
    assert len(seen) > 3 and seen == sorted(seen)


def test_cancel_between_windows_stops_before_the_next_window(tmp_path):
    path = tmp_path / 'three.wav'
    _write_ramp_wav(path, 80.0)
    model = _FakeModel()
    with pytest.raises(protocol.Cancelled):
        _decode(model, path, cancelled=lambda: len(model.calls) >= 1)
    assert len(model.calls) == 1


def test_cancel_skips_windows_queued_in_the_cpu_pool(tmp_path):
    path = tmp_path / 'three.wav'
    _write_ramp_wav(path, 80.0)
    model = _FakeModel()
    with pytest.raises(protocol.Cancelled):
        _decode(model, path, workers=2, cancelled=lambda: True)
    assert model.calls == []


def test_on_window_reports_max_end_so_far(tmp_path):
    path = tmp_path / 'three.wav'
    _write_ramp_wav(path, 80.0)
    seen = []
    _decode(_OffsetModel(), path, on_window=lambda done, total: seen.append((done, total)))
    plan = pt.plan_windows(80.0, config.PARAKEET_WINDOW_S, pt.PARAKEET_OVERLAP_S)
    assert seen == [(end, 80.0) for _, end, _, _ in plan]


def test_decode_workers_takes_the_device(monkeypatch):
    def boom():
        raise AssertionError('settings read')

    monkeypatch.setattr(pt, 'resolve_whisper_device', boom)
    assert pt._decode_workers(4, 'cuda') == 1
    assert pt._decode_workers(4, 'cpu') == 4


def test_backend_decode_emits_progress_then_result(tmp_path):
    path = tmp_path / 'two.wav'
    _write_ramp_wav(path, 58.0)
    backend = ParakeetBackend()
    backend._model = _OffsetModel()
    frames = []
    backend.decode({'mode': 'parakeet', 'audio_path': str(path), 'language': 'en',
                    'options': {'workers': 1, 'device': 'cpu'}}, frames.append, _never)
    assert [f['ev'] for f in frames] == ['progress', 'progress', 'result']
    assert frames[-1]['segments'] == _decode(_OffsetModel(), path)


# Load tests with fake onnx_asr and onnxruntime modules injected.

def _loaded_with_providers(providers):
    session = types.SimpleNamespace(get_providers=lambda: providers)
    return types.SimpleNamespace(
        with_timestamps=lambda: types.SimpleNamespace(asr=types.SimpleNamespace(_encoder=session)))


def _backend(load_model, preload=None, severity=None):
    onnx_asr = types.SimpleNamespace(load_model=load_model)
    ort = types.SimpleNamespace()
    if preload:
        ort.preload_dlls = preload
    if severity:
        ort.set_default_logger_severity = severity
    return ParakeetBackend(onnx_asr=onnx_asr, onnxruntime=ort)


def _req(tmp_path, device='cpu'):
    return {'device': device, 'model_dir': str(tmp_path / 'parakeet' / 'model'),
            'quantization': None if device == 'cuda' else 'int8'}


def _load_on(tmp_path, loaded, device):
    return _backend(lambda *a, **k: loaded).load(_req(tmp_path, device))


def _provider_records(caplog):
    return [r for r in caplog.records if 'CUDA' in r.getMessage() and r.levelno >= logging.WARNING]


def test_load_cuda_and_cpu_settings(tmp_path):
    seen = {}
    preloaded = []

    class _Loaded:
        def with_timestamps(self):
            return 'ts-model'

    def load_model(name, quantization=None, providers=None, path=None):
        seen.update(name=name, quantization=quantization, providers=providers, path=path)
        return _Loaded()

    backend = _backend(load_model, preload=lambda: preloaded.append(1))
    req = _req(tmp_path, 'cuda')
    info = backend.load(req)
    assert seen == {'name': pt.PARAKEET_MODEL_NAME, 'quantization': None, 'path': req['model_dir'],
                    'providers': ['CUDAExecutionProvider', 'CPUExecutionProvider']}
    assert preloaded == [1]
    assert info == {'device': 'cuda', 'compute_type': None, 'fallback': None, 'providers': None}
    info = _backend(load_model).load(_req(tmp_path, 'cpu'))
    assert seen['quantization'] == 'int8' and seen['providers'] == ['CPUExecutionProvider']
    assert info['compute_type'] == 'int8' and info['device'] == 'cpu'


def test_load_wraps_failure(tmp_path):
    def boom(*a, **k):
        raise RuntimeError('no weights')

    with pytest.raises(protocol.BackendError, match='no weights') as err:
        _backend(boom).load(_req(tmp_path))
    assert err.value.kind == 'load' and err.value.exc_type == 'RuntimeError'
    assert err.value.model_file_error is False


@pytest.mark.parametrize('missing', ['onnx_asr', 'onnxruntime'])
def test_missing_library_is_a_load_error_with_the_import_message(tmp_path, monkeypatch, missing):
    monkeypatch.setitem(sys.modules, 'onnx_asr', types.SimpleNamespace(load_model=lambda *a, **k: None))
    monkeypatch.setitem(sys.modules, 'onnxruntime', types.SimpleNamespace())
    monkeypatch.setitem(sys.modules, missing, None)
    with pytest.raises(protocol.BackendError, match=missing) as err:
        ParakeetBackend().load(_req(tmp_path))
    assert err.value.kind == 'load' and err.value.exc_type == 'ModuleNotFoundError'
    assert err.value.model_file_error is False


def test_model_file_error_is_flagged_on_the_backend_error(tmp_path):
    def missing(*a, **k):
        raise FileNotFoundError('vocab.txt')

    with pytest.raises(protocol.BackendError) as err:
        _backend(missing).load(_req(tmp_path))
    assert err.value.model_file_error is True and err.value.exc_type == 'FileNotFoundError'


def test_preload_failure_is_not_a_model_file_error(tmp_path):
    def missing_dll():
        raise FileNotFoundError('libcudnn.so')

    backend = _backend(lambda *a, **k: _loaded_with_providers(['CPUExecutionProvider']), preload=missing_dll)
    with pytest.raises(protocol.BackendError, match='libcudnn') as err:
        backend.load(_req(tmp_path, 'cuda'))
    assert err.value.kind == 'load' and err.value.model_file_error is False


def test_load_reports_the_encoder_providers(tmp_path):
    info = _load_on(tmp_path, _loaded_with_providers(['CUDAExecutionProvider', 'CPUExecutionProvider']), 'cuda')
    assert info['providers'] == ['CUDAExecutionProvider', 'CPUExecutionProvider']


def test_cuda_in_use_logs_no_fallback_warning(tmp_path, caplog):
    with caplog.at_level(logging.DEBUG, logger='podcast.parakeet'):
        _load_on(tmp_path, _loaded_with_providers(['CUDAExecutionProvider', 'CPUExecutionProvider']), 'cuda')
    assert _provider_records(caplog) == []


def test_cpu_fallback_on_cuda_logs_one_warning(tmp_path, caplog):
    with caplog.at_level(logging.DEBUG, logger='podcast.parakeet'):
        _load_on(tmp_path, _loaded_with_providers(['CPUExecutionProvider']), 'cuda')
    records = _provider_records(caplog)
    assert [r.levelno for r in records] == [logging.WARNING]
    assert 'CPUExecutionProvider' in records[0].getMessage()


@pytest.mark.parametrize('providers', [None, [1, 2], 'CPUExecutionProvider'], ids=['none', 'non-strings', 'string'])
def test_unexpected_provider_list_never_fails_the_load(tmp_path, providers):
    info = _load_on(tmp_path, _loaded_with_providers(providers), 'cuda')
    assert info['device'] == 'cuda' and info['providers'] is None


def test_cpu_device_never_checks_providers(tmp_path, caplog):
    with caplog.at_level(logging.DEBUG, logger='podcast.parakeet'):
        _load_on(tmp_path, _loaded_with_providers(['CPUExecutionProvider']), 'cpu')
    assert _provider_records(caplog) == []


def test_missing_session_attribute_logs_one_debug_and_loads(tmp_path, caplog):
    loaded = types.SimpleNamespace(with_timestamps=lambda: types.SimpleNamespace())
    with caplog.at_level(logging.DEBUG, logger='podcast.parakeet'):
        info = _load_on(tmp_path, loaded, 'cuda')
    assert info['providers'] is None
    unreadable = [r for r in caplog.records if 'providers' in r.getMessage().lower()
                  and 'could not' in r.getMessage().lower()]
    assert [r.levelno for r in unreadable] == [logging.DEBUG]


def test_load_sets_ort_severity_before_loading(tmp_path):
    order = []
    loaded = types.SimpleNamespace(with_timestamps=lambda: 'ts-model')
    backend = _backend(lambda *a, **k: order.append('load') or loaded,
                       severity=lambda level: order.append(('severity', level)))
    backend.load(_req(tmp_path))
    assert order == [('severity', 3), 'load']


def test_load_tolerates_onnxruntime_without_severity_api(tmp_path):
    loaded = types.SimpleNamespace(with_timestamps=lambda: 'ts-model')
    assert _backend(lambda *a, **k: loaded).load(_req(tmp_path))['device'] == 'cpu'


def _lock_refused(path, mode):
    with open(path, 'a') as f:
        try:
            fcntl.flock(f, mode | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        return False


def test_load_holds_the_shared_lock_while_reading_files(tmp_path):
    req = _req(tmp_path)
    lock = f"{req['model_dir']}.lock"
    seen = []
    loaded = types.SimpleNamespace(with_timestamps=lambda: 'ts-model')

    def load_model(*a, **k):
        seen.append((_lock_refused(lock, fcntl.LOCK_EX), _lock_refused(lock, fcntl.LOCK_SH)))
        return loaded

    _backend(load_model).load(req)
    assert seen == [(True, False)]
    assert _lock_refused(lock, fcntl.LOCK_EX) is False

