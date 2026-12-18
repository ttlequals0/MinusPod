"""MLX Whisper helper backend with an injected fake mlx_whisper (mlx does not install off Apple silicon)."""
import threading
import types

import numpy as np
import pytest

from transcribe_helper import protocol
from transcribe_helper.mlx_whisper_backend import MlxWhisperBackend, convert_segments

REQ = {'model': 'small', 'repo': 'mlx-community/whisper-small-mlx'}


class FakeMlxWhisper:
    def __init__(self, result=None, error=None):
        self.calls = []
        self.result = result if result is not None else {'language': 'en', 'segments': []}
        self.error = error

    def transcribe(self, audio, **kwargs):
        self.calls.append((audio, kwargs))
        if self.error is not None:
            raise self.error
        return self.result


class FakeHub:
    def __init__(self, error=None):
        self.repos = []
        self.error = error

    def snapshot_download(self, repo_id):
        self.repos.append(repo_id)
        if self.error is not None:
            raise self.error
        return f'/cache/{repo_id}'


class FakeMx:
    def __init__(self):
        self.cleared = 0

    def clear_cache(self):
        self.cleared += 1


def backend(mlx=None, hub=None, mx=None):
    return MlxWhisperBackend(mlx or FakeMlxWhisper(), hub or FakeHub(), mx or FakeMx())


def decode(b, language='en', cancelled=lambda: False):
    frames = []
    b.decode({'audio_path': '/tmp/x.wav', 'language': language, 'options': {}}, frames.append, cancelled)
    return frames


def test_load_downloads_the_repo_then_warms_up_on_the_local_path():
    mlx, hub = FakeMlxWhisper(), FakeHub()
    info = backend(mlx, hub).load(REQ)
    assert hub.repos == ['mlx-community/whisper-small-mlx']
    audio, kwargs = mlx.calls[0]
    assert isinstance(audio, np.ndarray) and audio.dtype == np.float32
    assert kwargs['path_or_hf_repo'] == '/cache/mlx-community/whisper-small-mlx'
    assert info == {'device': 'gpu', 'compute_type': None, 'fallback': None, 'providers': None}


def test_load_failure_is_a_load_error_with_the_original_text():
    with pytest.raises(protocol.BackendError) as exc:
        backend(hub=FakeHub(error=OSError('offline and not cached'))).load(REQ)
    assert (exc.value.kind, exc.value.message) == ('load', 'offline and not cached')


def test_missing_modules_are_unavailable(monkeypatch):
    monkeypatch.setitem(__import__('sys').modules, 'mlx_whisper', None)
    with pytest.raises(protocol.BackendError) as exc:
        MlxWhisperBackend().load(REQ)
    assert exc.value.kind == 'unavailable'


def test_decode_runs_with_word_timestamps_and_the_requested_language():
    mlx = FakeMlxWhisper({'language': 'fr', 'segments': [{
        'start': 0.0, 'end': 1.5, 'text': ' Bonjour tout le monde ',
        'words': [{'word': ' Bonjour', 'start': 0.0, 'end': 0.5, 'probability': 0.9}]}]})
    b = backend(mlx)
    b.load(REQ)
    frames = decode(b, language=None)
    audio, kwargs = mlx.calls[-1]
    assert audio == '/tmp/x.wav'
    assert kwargs['word_timestamps'] is True and kwargs['language'] is None
    assert kwargs['path_or_hf_repo'].endswith('whisper-small-mlx')
    assert frames == [{'ev': 'result', 'language': 'fr', 'segments': [{
        'start': 0.0, 'end': 1.5, 'text': 'Bonjour tout le monde',
        'words': [{'word': ' Bonjour', 'start': 0.0, 'end': 0.5}]}]}]


@pytest.mark.parametrize('result', [{'segments': []}, {'language': 'en', 'segments': None}, {}])
def test_no_speech_output_is_an_empty_segment_list(result):
    b = backend(FakeMlxWhisper(result))
    b.load(REQ)
    assert decode(b)[0]['segments'] == []


def test_convert_drops_words_without_timing_and_keeps_float_times():
    out = convert_segments({'segments': [{'start': 1, 'end': 2, 'text': 'a b', 'words': [
        {'word': ' a', 'start': 1, 'end': 1.5}, {'word': ' b', 'start': None, 'end': 2}]}]})
    assert out == [{'start': 1.0, 'end': 2.0, 'text': 'a b', 'words': [{'word': ' a', 'start': 1.0, 'end': 1.5}]}]


def test_cancel_before_decode_raises_cancelled_without_running():
    mlx = FakeMlxWhisper()
    b = backend(mlx)
    b.load(REQ)
    calls = len(mlx.calls)
    with pytest.raises(protocol.Cancelled):
        decode(b, cancelled=lambda: True)
    assert len(mlx.calls) == calls


def test_decode_failure_propagates():
    mlx = FakeMlxWhisper()
    b = backend(mlx)
    b.load(REQ)
    mlx.error = RuntimeError('metal failed')
    with pytest.raises(RuntimeError, match='metal failed'):
        decode(b)


def test_decodes_run_one_at_a_time():
    active, peak, lock = [0], [0], threading.Lock()

    class Slow(FakeMlxWhisper):
        def transcribe(self, audio, **kwargs):
            with lock:
                active[0] += 1
                peak[0] = max(peak[0], active[0])
            threading.Event().wait(0.05)
            with lock:
                active[0] -= 1
            return {'segments': []}

    b = backend(Slow())
    b.load(REQ)
    threads = [threading.Thread(target=decode, args=(b,)) for _ in range(4)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert peak[0] == 1


def test_close_releases_the_model_and_clears_the_gpu_cache():
    mx = FakeMx()
    b = backend(mx=mx)
    b.load(REQ)
    b.close()
    assert mx.cleared == 1 and b._mlx_whisper is None
    b.close()


def test_load_imports_the_real_names_when_not_injected(monkeypatch):
    mlx_whisper = FakeMlxWhisper()
    hub = FakeHub()
    mx = types.ModuleType('mlx.core')
    for name, module in (('mlx_whisper', mlx_whisper), ('huggingface_hub', hub), ('mlx', types.ModuleType('mlx')),
                         ('mlx.core', mx)):
        monkeypatch.setitem(__import__('sys').modules, name, module)
    b = MlxWhisperBackend()
    b.load(REQ)
    assert hub.repos == [REQ['repo']] and b._mx is mx
