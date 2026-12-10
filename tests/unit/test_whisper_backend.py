"""WhisperBackend load and decode against injected fakes; no model library is loaded."""
import sys
import types

import numpy as np
import pytest

from transcribe_helper import protocol, whisper_backend
from transcribe_helper.whisper_backend import WhisperBackend


class FakeWhisper:
    calls = []
    fail = None

    def __init__(self, model, **kwargs):
        FakeWhisper.calls.append({'model': model, **kwargs})
        if FakeWhisper.fail:
            err = FakeWhisper.fail(kwargs)
            if err:
                raise err


class FakePipeline:
    def __init__(self, model):
        self.model = model
        self.calls = []
        self.segments = []

    def transcribe(self, path, **kwargs):
        self.calls.append((path, kwargs))
        return FakeGen(self.segments), types.SimpleNamespace(language='en', language_probability=0.5)


class FakeGen:
    def __init__(self, segments):
        self._it = iter(segments)
        self.closed = False

    def __iter__(self):
        return self

    def __next__(self):
        return next(self._it)

    def close(self):
        self.closed = True


class FakeBase(FakeWhisper):
    segments = []
    last = None

    def transcribe(self, path, **kwargs):
        FakeBase.last = (path, kwargs)
        return FakeGen(self.segments), types.SimpleNamespace(language='de', language_probability=0.9)


def _seg(start, end, text, words=None):
    return types.SimpleNamespace(start=start, end=end, text=text, words=words)


def _word(word, start, end):
    return types.SimpleNamespace(word=word, start=start, end=end)


def _backend(cuda_count=1, model_cls=FakeWhisper):
    ct2 = types.SimpleNamespace(get_cuda_device_count=lambda: cuda_count)
    return WhisperBackend(ctranslate2=ct2, whisper_model=model_cls, pipeline_cls=FakePipeline)


def _req(**over):
    base = {'model': 'small', 'device': 'cpu', 'compute_type': 'int8', 'cpu_threads': 0,
            'fallback_cpu_threads': 0, 'device_auto': False}
    base.update(over)
    return base


@pytest.fixture(autouse=True)
def _reset():
    FakeWhisper.calls = []
    FakeWhisper.fail = None
    yield


def test_cpu_threads_only_on_cpu_and_only_when_positive():
    _backend().load(_req(cpu_threads=0))
    assert 'cpu_threads' not in FakeWhisper.calls[-1]
    _backend().load(_req(cpu_threads=6))
    assert FakeWhisper.calls[-1]['cpu_threads'] == 6
    _backend().load(_req(device='cuda', compute_type='float16', cpu_threads=6))
    assert 'cpu_threads' not in FakeWhisper.calls[-1]


def test_cuda_with_no_device_falls_back_to_cpu_and_reports_it():
    info = _backend(cuda_count=0).load(_req(device='cuda', compute_type='auto', fallback_cpu_threads=4))
    assert FakeWhisper.calls[-1]['device'] == 'cpu'
    assert FakeWhisper.calls[-1]['cpu_threads'] == 4
    assert info == {'device': 'cpu', 'compute_type': 'int8',
                    'fallback': {'from': 'cuda', 'reason': 'no_cuda_device'}, 'providers': None}


def test_auto_cuda_load_failure_retries_on_cpu():
    FakeWhisper.fail = lambda kw: RuntimeError('boom') if kw['device'] == 'cuda' else None
    info = _backend().load(_req(device='cuda', compute_type='auto', device_auto=True,
                                fallback_cpu_threads=3))
    assert FakeWhisper.calls[0]['device'] == 'cuda'
    assert FakeWhisper.calls[-1]['device'] == 'cpu'
    assert FakeWhisper.calls[-1]['cpu_threads'] == 3
    assert info['fallback'] == {'from': 'cuda', 'reason': 'cuda_load_failed'}
    assert info['compute_type'] == 'int8'
    assert info['device'] == 'cpu'


def test_auto_cuda_failure_with_a_failed_cpu_retry_is_flagged():
    FakeWhisper.fail = lambda kw: RuntimeError(f"boom {kw['device']}")
    with pytest.raises(protocol.BackendError) as ei:
        _backend().load(_req(device='cuda', compute_type='int8', device_auto=True))
    assert ei.value.auto_cuda_failed is True
    assert (ei.value.kind, ei.value.message, ei.value.exc_type) == ('other', 'boom cpu', 'RuntimeError')
    assert [c['device'] for c in FakeWhisper.calls] == ['cuda', 'cpu']


def test_failures_without_a_cuda_then_cpu_sequence_are_not_flagged():
    FakeWhisper.fail = lambda kw: RuntimeError('boom')
    for req in (_req(device='cuda', compute_type='int8', device_auto=False), _req(device='cpu')):
        with pytest.raises(protocol.BackendError) as ei:
            _backend().load(req)
        assert ei.value.auto_cuda_failed is False


def test_explicit_cuda_load_failure_does_not_fall_back():
    FakeWhisper.fail = lambda kw: RuntimeError('boom')
    with pytest.raises(protocol.BackendError) as ei:
        _backend().load(_req(device='cuda', compute_type='int8', device_auto=False))
    assert ei.value.kind == 'other'
    assert ei.value.message == 'boom'
    assert ei.value.exc_type == 'RuntimeError'
    assert all(c['device'] == 'cuda' for c in FakeWhisper.calls)


def test_cuda_auto_resolves_to_float16_and_loads_in_one_attempt():
    info = _backend(cuda_count=1).load(_req(device='cuda', compute_type='auto'))
    assert len(FakeWhisper.calls) == 1
    assert FakeWhisper.calls[0]['compute_type'] == 'float16' and FakeWhisper.calls[0]['device'] == 'cuda'
    assert (info['device'], info['compute_type'], info['fallback']) == ('cuda', 'float16', None)


def test_cpu_auto_resolves_to_int8_without_a_fallback_attempt():
    info = _backend().load(_req(device='cpu', compute_type='auto'))
    assert len(FakeWhisper.calls) == 1
    assert FakeWhisper.calls[0]['compute_type'] == 'int8' and FakeWhisper.calls[0]['device'] == 'cpu'
    assert (info['device'], info['compute_type'], info['fallback']) == ('cpu', 'int8', None)


@pytest.mark.parametrize('configured', ['auto', 'float16'])
def test_float16_failure_falls_back_to_int8_float16_first(configured):
    FakeWhisper.fail = lambda kw: RuntimeError('no fp16 support') if kw['compute_type'] == 'float16' else None
    info = _backend().load(_req(device='cuda', compute_type=configured))
    assert [c['compute_type'] for c in FakeWhisper.calls] == ['float16', 'int8_float16']
    assert info['compute_type'] == 'int8_float16' and info['fallback'] is None


@pytest.mark.parametrize('configured', ['auto', 'float16'])
def test_float16_failure_walks_the_chain_and_reports_the_type(configured):
    FakeWhisper.fail = lambda kw: RuntimeError('no f16') if kw['compute_type'] in ('float16', 'int8_float16') else None
    info = _backend().load(_req(device='cuda', compute_type=configured))
    assert [c['compute_type'] for c in FakeWhisper.calls] == ['float16', 'int8_float16', 'int8']
    assert info['compute_type'] == 'int8'
    assert info['fallback'] is None


def test_explicit_non_float16_cuda_failure_makes_one_attempt_and_keeps_the_text():
    FakeWhisper.fail = lambda kw: RuntimeError('unsupported')
    with pytest.raises(protocol.BackendError) as ei:
        _backend().load(_req(device='cuda', compute_type='int8_float16'))
    assert [c['compute_type'] for c in FakeWhisper.calls] == ['int8_float16']
    assert (ei.value.kind, ei.value.message, ei.value.exc_type) == ('other', 'unsupported', 'RuntimeError')


def test_load_oom_is_reported_with_the_canonical_wording():
    FakeWhisper.fail = lambda kw: RuntimeError('CUDA failed: out of memory')
    with pytest.raises(protocol.BackendError) as ei:
        _backend().load(_req(device='cuda', compute_type='float16'))
    assert ei.value.kind == 'oom'
    assert ei.value.message == protocol.LOAD_OOM_MESSAGE
    assert 'out of memory' not in ei.value.message.lower()


@pytest.mark.parametrize('module', ['ctranslate2', 'faster_whisper'])
def test_library_broken_at_import_is_unavailable(monkeypatch, module):
    def broken(name):
        if name == module:
            raise OSError('libcudnn.so.9: cannot open shared object file')
        return types.SimpleNamespace(get_cuda_device_count=lambda: 0, WhisperModel=FakeWhisper,
                                     BatchedInferencePipeline=FakePipeline)
    monkeypatch.setattr(whisper_backend.importlib, 'import_module', broken)
    with pytest.raises(protocol.BackendError) as ei:
        WhisperBackend().load(_req())
    assert ei.value.kind == 'unavailable'
    assert ei.value.exc_type == 'OSError' and 'libcudnn' in ei.value.message


def test_missing_library_is_unavailable(monkeypatch):
    monkeypatch.setitem(sys.modules, 'ctranslate2', None)
    with pytest.raises(protocol.BackendError) as ei:
        WhisperBackend().load(_req())
    assert ei.value.kind == 'unavailable'


def _loaded(segments, model_cls=FakeBase):
    model_cls.segments = segments
    backend = _backend(model_cls=model_cls)
    backend.load(_req())
    backend._pipeline.segments = segments
    return backend


def _run(backend, req, cancelled=lambda: False):
    frames = []
    backend.decode(req, frames.append, cancelled)
    return frames


def test_batched_decode_emits_info_segments_done_in_order():
    backend = _loaded([_seg(0.1 + 0.2, 1.0, ' hi ', [_word(' hi', 0.3, 0.5)]), _seg(1.0, 2.0, 'bare')])
    frames = _run(backend, {'mode': 'whisper_batched', 'audio_path': '/a.wav', 'language': 'en',
                            'options': {'batch_size': 8}})
    assert [f['ev'] for f in frames] == ['info', 'segment', 'segment', 'done']
    assert frames[0] == {'ev': 'info', 'language': 'en', 'language_probability': 0.5}
    assert frames[1]['text'] == ' hi '
    assert frames[1]['start'] == 0.1 + 0.2
    assert frames[1]['words'] == [{'word': ' hi', 'start': 0.3, 'end': 0.5}]
    assert frames[2]['words'] == []
    assert backend._pipeline.calls == [('/a.wav', {'language': 'en', 'batch_size': 8})]


def test_sequential_decode_uses_the_base_model():
    backend = _loaded([_seg(0.0, 1.0, 'x')])
    frames = _run(backend, {'mode': 'whisper_sequential', 'audio_path': '/a.wav', 'language': 'en',
                            'options': {'beam_size': 5}})
    assert FakeBase.last == ('/a.wav', {'language': 'en', 'beam_size': 5})
    assert frames[0]['language'] == 'de'
    assert backend._pipeline.calls == []


def test_only_present_options_are_forwarded():
    backend = _loaded([])
    _run(backend, {'mode': 'whisper_batched', 'audio_path': '/a.wav', 'options': {'batch_size': 4}})
    assert backend._pipeline.calls == [('/a.wav', {'batch_size': 4})]
    _run(backend, {'mode': 'whisper_batched', 'audio_path': '/a.wav'})
    assert backend._pipeline.calls[-1] == ('/a.wav', {})


def test_cancel_stops_between_segments_and_closes_the_generator():
    backend = _loaded([_seg(0, 1, 'a'), _seg(1, 2, 'b'), _seg(2, 3, 'c')])
    gens = []
    orig = backend._pipeline.transcribe

    def spy(path, **kw):
        out = orig(path, **kw)
        gens.append(out[0])
        return out
    backend._pipeline.transcribe = spy
    flags = iter([False, True])
    frames = []
    with pytest.raises(protocol.Cancelled):
        backend.decode({'mode': 'whisper_batched', 'audio_path': '/a.wav'}, frames.append,
                       lambda: next(flags))
    assert [f['ev'] for f in frames] == ['info', 'segment']
    assert gens[0].closed


def test_close_drops_references():
    backend = _loaded([])
    backend.close()
    assert backend._model is None and backend._pipeline is None


def _spy(backend):
    gens = []
    orig = backend._pipeline.transcribe

    def spy(path, **kw):
        out = orig(path, **kw)
        gens.append(out[0])
        return out
    backend._pipeline.transcribe = spy
    return gens


_BATCHED = {'mode': 'whisper_batched', 'audio_path': '/a.wav'}


def test_numpy_scalars_are_coerced_to_plain_floats():
    f64 = [np.float64(0.1 + 0.2), np.float64(1.0 / 3), np.float64(0.7), np.float64(2.5)]
    backend = _loaded([
        _seg(np.float32(0.5), np.float32(1.5), 'a', [_word('a', np.float32(0.5), np.float32(1.0))]),
        _seg(f64[0], f64[1], 'b', [_word('b', f64[2], f64[3])]),
    ])
    backend._pipeline.transcribe = lambda path, **kw: (
        FakeGen(backend._pipeline.segments),
        types.SimpleNamespace(language='en', language_probability=np.float32(0.25)))
    frames = _run(backend, _BATCHED)
    decoded = [protocol.decode_frame(protocol.encode_frame(f)) for f in frames]
    assert decoded[0]['language_probability'] == 0.25
    assert decoded[2]['start'] == float(f64[0]) and decoded[2]['end'] == float(f64[1])
    assert decoded[2]['words'] == [{'word': 'b', 'start': float(f64[2]), 'end': float(f64[3])}]
    assert type(frames[2]['start']) is float and type(frames[2]['words'][0]['end']) is float


def test_none_language_probability_stays_none():
    backend = _loaded([])
    backend._pipeline.transcribe = lambda path, **kw: (
        FakeGen([]), types.SimpleNamespace(language=None, language_probability=None))
    frames = _run(backend, _BATCHED)
    assert frames[0] == {'ev': 'info', 'language': None, 'language_probability': None}


def test_generator_is_closed_when_the_info_emit_fails():
    backend = _loaded([_seg(0, 1, 'a')])
    gens = _spy(backend)

    def emit(frame):
        raise BrokenPipeError('gone')
    with pytest.raises(BrokenPipeError):
        backend.decode(_BATCHED, emit, lambda: False)
    assert gens[0].closed


def test_generator_is_closed_when_iteration_raises_mid_stream():
    backend = _loaded([])

    class Exploding(FakeGen):
        def __next__(self):
            if self.closed or getattr(self, 'n', 0) >= 1:
                raise RuntimeError('decode blew up')
            self.n = 1
            return _seg(0, 1, 'a')
    gen = Exploding([])
    backend._pipeline.transcribe = lambda path, **kw: (
        gen, types.SimpleNamespace(language='en', language_probability=0.5))
    frames = []
    with pytest.raises(RuntimeError, match='decode blew up'):
        backend.decode(_BATCHED, frames.append, lambda: False)
    assert gen.closed
    assert [f['ev'] for f in frames] == ['info', 'segment']


def test_language_none_is_omitted_and_a_set_language_is_passed():
    backend = _loaded([])
    _run(backend, {**_BATCHED, 'language': None, 'options': {'batch_size': 2}})
    assert backend._pipeline.calls[-1] == ('/a.wav', {'batch_size': 2})
    _run(backend, {**_BATCHED, 'language': 'fr'})
    assert backend._pipeline.calls[-1] == ('/a.wav', {'language': 'fr'})


def test_auto_cuda_oom_falls_back_to_cpu():
    FakeWhisper.fail = lambda kw: RuntimeError('CUDA out of memory') if kw['device'] == 'cuda' else None
    info = _backend().load(_req(device='cuda', compute_type='auto', device_auto=True))
    assert FakeWhisper.calls[-1]['device'] == 'cpu'
    assert info['device'] == 'cpu'
    assert info['fallback'] == {'from': 'cuda', 'reason': 'cuda_load_failed'}


def test_explicit_cuda_oom_raises_oom_with_the_canonical_wording():
    FakeWhisper.fail = lambda kw: RuntimeError('CUDA out of memory')
    with pytest.raises(protocol.BackendError) as ei:
        _backend().load(_req(device='cuda', compute_type='int8', device_auto=False))
    assert ei.value.kind == 'oom'
    assert ei.value.message == protocol.LOAD_OOM_MESSAGE
    assert all(c['device'] == 'cuda' for c in FakeWhisper.calls)


@pytest.mark.parametrize('configured', ['auto', 'float16'])
def test_whole_float16_chain_failing_raises_the_last_error_text(configured):
    FakeWhisper.fail = lambda kw: RuntimeError(f"fail {kw['compute_type']}")
    with pytest.raises(protocol.BackendError) as ei:
        _backend().load(_req(device='cuda', compute_type=configured))
    types_tried = [c['compute_type'] for c in FakeWhisper.calls]
    assert types_tried == ['float16', 'int8_float16', 'int8', 'float32']
    assert ei.value.kind == 'other'
    assert ei.value.message == 'fail float32'
    assert ei.value.exc_type == 'RuntimeError'
    assert str(ei.value.__cause__.__cause__) == 'fail float16'


@pytest.mark.parametrize('configured,expected', [
    ('auto', 'int8'), ('float16', 'int8'), ('int8_float16', 'int8'),
    ('float32', 'float32'), ('int8_float32', 'int8_float32'), ('int8', 'int8')])
def test_cpu_retry_compute_type_mapping(configured, expected):
    FakeWhisper.fail = lambda kw: RuntimeError('boom') if kw['device'] == 'cuda' else None
    info = _backend().load(_req(device='cuda', compute_type=configured, device_auto=True))
    assert FakeWhisper.calls[-1]['device'] == 'cpu'
    assert FakeWhisper.calls[-1]['compute_type'] == expected
    assert info['compute_type'] == expected


def test_non_oom_load_failure_keeps_type_and_original_text():
    FakeWhisper.fail = lambda kw: ValueError('bad model file')
    with pytest.raises(protocol.BackendError) as ei:
        _backend().load(_req())
    assert (ei.value.kind, ei.value.message, ei.value.exc_type) == ('other', 'bad model file', 'ValueError')


def test_import_error_inside_the_constructor_is_other_not_unavailable():
    FakeWhisper.fail = lambda kw: ImportError('libcudnn missing')
    with pytest.raises(protocol.BackendError) as ei:
        _backend().load(_req())
    assert ei.value.kind == 'other'
    assert ei.value.message == 'libcudnn missing'
    assert ei.value.exc_type == 'ImportError'


def test_oom_text_on_a_cpu_load_is_other_with_the_text_intact():
    FakeWhisper.fail = lambda kw: MemoryError('out of memory allocating buffer')
    with pytest.raises(protocol.BackendError) as ei:
        _backend().load(_req(device='cpu'))
    assert ei.value.kind == 'other'
    assert ei.value.message == 'out of memory allocating buffer'
