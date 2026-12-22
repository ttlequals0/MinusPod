"""Parakeet transcriber: pure helpers and decode with a stubbed model (#834)."""
import errno
import fnmatch
import fcntl
import importlib.util
import json
import logging
import os
import re
import shutil
import socket
import sys
import threading
import time
import types
import wave
from pathlib import Path

import httpx
import huggingface_hub
import numpy as np
import pytest
from huggingface_hub.errors import HfHubHTTPError, OfflineModeIsEnabled

import config
import parakeet_transcriber as pt
from transcribe_helper import protocol
from transcribe_helper.parakeet_backend import ParakeetBackend, decode_windows
from utils import helper_model
from utils.errors import ModelLoadError

M = ' '  # onnx-asr replaces the SentencePiece marker with a space
MARK = '\u2581'


def test_plan_windows_two_windows_for_31s():
    plan = pt.plan_windows(31.0, 30.0, 2.0)
    assert plan == [(0.0, 30.0, 0.0, 29.0), (28.0, 31.0, 29.0, 31.0)]


def test_plan_windows_single_window_for_10s():
    assert pt.plan_windows(10.0, 30.0, 2.0) == [(0.0, 10.0, 0.0, 10.0)]


def test_plan_windows_cores_tile_to_total():
    plan = pt.plan_windows(100.0, 30.0, 2.0)
    assert plan[-1][3] == 100.0
    for a, b in zip(plan, plan[1:], strict=False):
        assert a[3] == b[2]


def test_words_from_tokens_markers_end_rule_and_offset():
    words = pt.words_from_tokens([M + 'Hel', 'lo', M + 'there', '.'], [0.0, 0.08, 0.5, 0.58], 10.0)
    assert [w['word'] for w in words] == ['Hello', 'there.']
    assert words[0] == {'word': 'Hello', 'start': 10.0, 'end': 10.5}
    assert words[1]['start'] == 10.5
    assert words[1]['end'] == pytest.approx(10.5 + 0.08 + 0.08)


def test_words_from_tokens_end_capped():
    words = pt.words_from_tokens([M + 'a', M + 'b'], [0.0, 5.0])
    assert words[0]['end'] == pt.PARAKEET_WORD_MAX_S


def test_drop_non_latin_words():
    words = [{'word': w} for w in ('hello', '\u043f\u0440\u0438\u0432\u0435\u0442', 'co-op', '2024', '$5')]
    kept, dropped = pt.drop_non_latin_words(words)
    assert dropped == 1
    assert [w['word'] for w in kept] == ['hello', 'co-op', '2024', '$5']


def _w(text, start, end):
    return {'word': text, 'start': start, 'end': end}


def test_group_segments_splits_on_punctuation():
    segs = pt.group_segments([_w('Hi.', 0, 0.5), _w('Bye', 0.6, 1.0)])
    assert [s['text'] for s in segs] == ['Hi.', 'Bye']
    assert segs[1]['start'] == 0.6 and segs[1]['end'] == 1.0


def test_group_segments_splits_on_pause():
    segs = pt.group_segments([_w('a', 0, 0.5), _w('b', 2.0, 2.5)])
    assert len(segs) == 2


def test_group_segments_caps_length():
    words = [_w('w', i * 0.5, i * 0.5 + 0.4) for i in range(80)]
    segs = pt.group_segments(words)
    assert len(segs) > 1
    assert all(s['end'] - s['start'] <= pt.PARAKEET_SEGMENT_MAX_S for s in segs)
    assert sum(len(s['words']) for s in segs) == 80


def _write_wav(path, seconds, rate=16000):
    data = (np.sin(np.arange(int(seconds * rate)) / 50) * 8000).astype('<i2')
    with wave.open(str(path), 'wb') as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes(data.tobytes())
    return data


def test_read_wav_float32_round_trip(tmp_path):
    path = tmp_path / 'a.wav'
    data = _write_wav(path, 0.5)
    samples, rate = pt.read_wav_float32(path)
    assert rate == 16000 and samples.dtype == np.float32
    np.testing.assert_allclose(samples, data / 32768.0)


def test_read_wav_float32_rejects_non_int16(tmp_path):
    path = tmp_path / 'b.wav'
    with wave.open(str(path), 'wb') as wf:
        wf.setnchannels(1)
        wf.setsampwidth(1)
        wf.setframerate(16000)
        wf.writeframes(b'\x80' * 100)
    with pytest.raises(ValueError):
        pt.read_wav_float32(path)


class _Result:
    def __init__(self, tokens, timestamps):
        self.tokens, self.timestamps = tokens, timestamps


class _InProcessHelper:
    """Helper-client stand-in that runs the real ParakeetBackend in this process."""

    def __init__(self):
        self.backend = None
        self.held = None

    @property
    def model(self):
        return self.backend._model

    def ensure_loaded(self, backend, requested, request_extra=None, prepare=None, force=False):
        if self.backend is not None and self.held == requested and not force:
            return types.SimpleNamespace(fresh=False, device=requested['device'])
        self.backend = self.held = None
        extra = prepare() if prepare else {}
        loader = ParakeetBackend()
        try:
            loader.load({**requested, **(request_extra or {}), **extra})
        except protocol.BackendError as e:
            err = ModelLoadError(str(e))
            err.model_file_error = e.model_file_error
            raise err from e
        self.backend, self.held = loader, dict(requested)
        return types.SimpleNamespace(fresh=True, device=requested['device'])

    def is_loaded(self, backend):
        return self.backend is not None

    def terminate(self, reason='unload'):
        loaded = self.backend is not None
        self.backend = self.held = None
        return loaded


@pytest.fixture(autouse=True)
def in_process_helper(monkeypatch):
    stand_in = _InProcessHelper()
    monkeypatch.setattr(helper_model, 'helper_client', lambda: stand_in)
    return stand_in


def _get():
    """Run get_instance and return the model the in-process helper loaded."""
    pt.ParakeetModelSingleton.get_instance()
    return helper_model.helper_client().model


def _decode(model, path, language='en', workers=1, device='cpu'):
    return decode_windows(model, str(path), language, workers, device, lambda: False, lambda done_s, total_s: None)


@pytest.fixture
def clean_singleton(monkeypatch, tmp_path):
    monkeypatch.setenv('HF_HOME', str(tmp_path))
    pt.ParakeetModelSingleton.unload_model()
    yield
    pt.ParakeetModelSingleton.unload_model()


class _Clock:
    def __init__(self):
        self.now = 1_000_000.0

    def __call__(self):
        return self.now


def _real_hub_call(*a, **k):
    pytest.fail('a test reached the real Hugging Face hub; stub it with _install_hub')


@pytest.fixture(autouse=True)
def no_real_hub(monkeypatch):
    """Fail any test that reaches the real hub or sends a real HTTP request; pytest.fail escapes except Exception."""
    for name in ('snapshot_download', 'hf_hub_download'):
        monkeypatch.setattr(huggingface_hub, name, _real_hub_call)
    monkeypatch.setattr(huggingface_hub.HfApi, 'model_info', _real_hub_call)
    monkeypatch.setattr(httpx.Client, 'send', _real_hub_call)
    monkeypatch.setattr(httpx.AsyncClient, 'send', _real_hub_call)
    monkeypatch.setattr(socket.socket, 'connect', _real_hub_call)
    monkeypatch.setattr(socket.socket, 'connect_ex', _real_hub_call)


def test_real_hub_calls_fail_the_test():
    for call in (lambda: huggingface_hub.snapshot_download('x/y'),
                 lambda: huggingface_hub.HfApi().model_info('x/y', timeout=1),
                 lambda: huggingface_hub.hf_hub_download('x/y', 'f.txt'),
                 lambda: socket.socket().connect(('192.0.2.1', 9)),
                 lambda: httpx.Client().get('https://example.com/')):
        with pytest.raises(pytest.fail.Exception):
            call()


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    fake = _Clock()
    monkeypatch.setattr(pt, '_clock', fake)
    monkeypatch.setattr(pt, '_last_failed_check', {})
    monkeypatch.setattr(pt.ParakeetModelSingleton, '_loaded_sha', None)
    monkeypatch.setattr(pt, '_rechecks_running', set())
    monkeypatch.setattr(pt, '_recheck_runner', lambda work: work())
    monkeypatch.setattr(pt, '_free_bytes', lambda path: 1 << 50)
    monkeypatch.setattr(pt, '_resolve_quantization', lambda device: None if device == 'cuda' else 'int8')
    monkeypatch.setattr(pt, '_updates_off', set())
    monkeypatch.setattr(pt, '_downloads_started', {})
    monkeypatch.delenv('HF_HUB_OFFLINE', raising=False)
    return fake


SHA_OLD, SHA_NEW = 'a' * 40, pt.PARAKEET_MODEL_REVISION
WEEK = 7 * 86400
HOUR = pt.PARAKEET_MODEL_RETRY_SECONDS
REPO_FILES = ['README.md', 'config.json', 'vocab.txt', 'encoder-model.onnx', 'encoder-model.onnx.data',
              'decoder_joint-model.onnx', 'encoder-model.int8.onnx', 'decoder_joint-model.int8.onnx']


class _Hub:
    """huggingface_hub stand-in shaped like the real one: model_info raises, snapshot_download may change nothing."""

    def __init__(self, sha=SHA_NEW, probe_error=None, write=None, snapshot_error=None, siblings=REPO_FILES):
        self.sha, self.probe_error, self.write, self.snapshot_error = sha, probe_error, write, snapshot_error
        self.siblings = siblings
        self.probes, self.snapshots = [], []

    def model_info(self, repo, revision=None, timeout=None):
        self.probes.append({'repo': repo, 'revision': revision, 'timeout': timeout})
        if self.probe_error:
            raise self.probe_error
        return types.SimpleNamespace(
            sha=self.sha, siblings=[types.SimpleNamespace(rfilename=n) for n in self.siblings])

    def snapshot_download(self, repo, revision=None, local_dir=None, allow_patterns=None):
        self.snapshots.append({'repo': repo, 'revision': revision, 'local_dir': local_dir,
                               'allow_patterns': allow_patterns})
        if self.write:
            self.write(Path(local_dir))
        if self.snapshot_error:
            raise self.snapshot_error
        return local_dir


def _install_hub(monkeypatch, hub):
    mod = types.ModuleType('huggingface_hub')
    mod.snapshot_download = hub.snapshot_download
    mod.HfApi = lambda: hub
    monkeypatch.setitem(sys.modules, 'huggingface_hub', mod)
    return hub


def _fake_modules(monkeypatch, load_model, preload=None, hub=None):
    hub = _install_hub(monkeypatch, hub or _Hub(write=lambda d: d.mkdir(parents=True, exist_ok=True)))
    onnx_asr = types.ModuleType('onnx_asr')
    onnx_asr.load_model = load_model
    ort = types.ModuleType('onnxruntime')
    if preload:
        ort.preload_dlls = preload
    monkeypatch.setitem(sys.modules, 'onnx_asr', onnx_asr)
    monkeypatch.setitem(sys.modules, 'onnxruntime', ort)
    return hub.snapshots


def _write_model_files(model_dir, quantization=None, sizes=None, skip=()):
    sfx = f'.{quantization}' if quantization else ''
    names = ['config.json', 'vocab.txt', f'encoder-model{sfx}.onnx', f'decoder_joint-model{sfx}.onnx']
    if not quantization:
        names.append('encoder-model.onnx.data')
    model_dir.mkdir(parents=True, exist_ok=True)
    for n in names:
        if n not in skip:
            (model_dir / n).write_bytes(b'x' * (sizes or {}).get(n, 4))
    return names


def test_get_instance_cuda_and_cpu_settings(monkeypatch, clean_singleton):
    seen = {}
    preloaded = []

    class _Loaded:
        def with_timestamps(self):
            return 'ts-model'

    def load_model(name, quantization=None, providers=None, path=None):
        seen.update(name=name, quantization=quantization, providers=providers)
        return _Loaded()

    snaps = _fake_modules(monkeypatch, load_model, preload=lambda: preloaded.append(1))
    monkeypatch.setattr(pt, 'resolve_whisper_device', lambda: 'cuda')
    assert _get() == 'ts-model'
    assert pt.ParakeetModelSingleton.is_loaded()
    assert seen == {'name': pt.PARAKEET_MODEL_NAME, 'quantization': None,
                    'providers': ['CUDAExecutionProvider', 'CPUExecutionProvider']}
    assert preloaded == [1]
    pt.ParakeetModelSingleton.mark_for_reload()
    monkeypatch.setattr(pt, 'resolve_whisper_device', lambda: 'cpu')
    _get()
    assert seen['quantization'] == 'int8' and seen['providers'] == ['CPUExecutionProvider']
    cuda_patterns, cpu_patterns = snaps[0]['allow_patterns'], snaps[1]['allow_patterns']
    assert 'encoder-model.onnx' in cuda_patterns and 'encoder-model.onnx?data' in cuda_patterns
    assert 'encoder-model?int8.onnx' in cpu_patterns and 'decoder_joint-model?int8.onnx?data' in cpu_patterns
    assert snaps[0]['repo'] == pt.PARAKEET_MODEL_REPO


def test_get_instance_wraps_load_failure(monkeypatch, clean_singleton):
    def boom(*a, **k):
        raise RuntimeError('no weights')

    _fake_modules(monkeypatch, boom)
    monkeypatch.setattr(pt, 'resolve_whisper_device', lambda: 'cpu')
    with pytest.raises(ModelLoadError, match='no weights'):
        _get()
    assert not pt.ParakeetModelSingleton.is_loaded()


def test_parakeet_available_follows_find_spec(monkeypatch):
    config.packages_installed.cache_clear()
    monkeypatch.setattr(importlib.util, 'find_spec', lambda name: None)
    assert pt.parakeet_available() is False
    assert 'onnx-asr' in pt.parakeet_unavailable_message()
    config.packages_installed.cache_clear()
    monkeypatch.setattr(importlib.util, 'find_spec', lambda name: object())
    assert pt.parakeet_available() is True
    config.packages_installed.cache_clear()


def test_words_from_tokens_length_mismatch_uses_shorter(caplog):
    with caplog.at_level('WARNING', logger='podcast.parakeet'):
        words = pt.words_from_tokens([M + 'a', M + 'b', M + 'c'], [0.0, 0.5])
    assert [w['word'] for w in words] == ['a', 'b']
    assert '3 tokens but 2 timestamps' in caplog.text


def test_get_instance_loads_into_plain_dir_under_hf_home(monkeypatch, tmp_path, clean_singleton):
    seen = {}

    class _Loaded:
        def with_timestamps(self):
            return 'ts-model'

    def load_model(name, quantization=None, providers=None, path=None):
        seen['path'] = path
        return _Loaded()

    snaps = _fake_modules(monkeypatch, load_model)
    monkeypatch.setattr(pt, 'resolve_whisper_device', lambda: 'cpu')
    _get()
    expected = str(tmp_path / 'parakeet' / pt.PARAKEET_MODEL_NAME)
    assert snaps[0]['local_dir'] == expected
    assert seen['path'] == expected
    assert os.path.isdir(expected)


def test_words_from_tokens_accepts_sentencepiece_marker_and_skips_specials():
    # A bare marker opens an empty word that is dropped when nothing fills it.
    words = pt.words_from_tokens([MARK + 'Hi', '<unk>', MARK, MARK + 'there', '<|en|>'],
                                 [0.0, 0.1, 0.2, 0.4, 0.5])
    assert [w['word'] for w in words] == ['Hi', 'there']


def test_words_from_tokens_bare_marker_starts_digit_word():
    words = pt.words_from_tokens([' to', ' ', '1', '4', ' inches', ' '], [0.0, 0.3, 0.4, 0.5, 0.8, 1.0])
    assert [w['word'] for w in words] == ['to', '14', 'inches']
    assert words[1]['start'] == 0.3
    assert words[0]['end'] == 0.3


def _ws(*pairs):
    return [{'word': w, 'start': t, 'end': t + 0.25} for w, t in pairs]


def test_merge_windows_drops_text_repeat_with_drifted_times():
    a = _ws(('so', 754.0), ('your', 755.3), ('whole', 755.6), ('body', 755.9))
    b = _ws(('your', 755.8), ('whole', 756.2), ('body', 756.5), ('can', 756.9), ('feel', 757.2))
    merged = pt._merge_windows([(0.0, 756.0, a), (756.0, 790.0, b)])
    assert ' '.join(w['word'] for w in merged) == 'so your whole body can feel'


def test_merge_windows_keeps_genuinely_new_leading_words():
    a = _ws(('your', 755.3), ('whole', 755.6), ('body', 755.9))
    b = _ws(('the', 756.2), ('difference', 756.6))
    merged = pt._merge_windows([(0.0, 756.0, a), (756.0, 790.0, b)])
    assert ' '.join(w['word'] for w in merged) == 'your whole body the difference'


def test_merge_windows_dedupes_past_a_drifted_earlier_word():
    a = _ws(('so', 754.0), ('your', 755.3), ('whole', 755.6), ('body', 755.9), ('can', 756.1))
    b = _ws(('uh', 755.9), ('can', 756.15), ('feel', 757.2))
    merged = pt._merge_windows([(0.0, 756.0, a), (756.0, 790.0, b)])
    assert [w['word'] for w in merged].count('can') == 1
    assert merged[-1]['word'] == 'feel'


# First download and the completion record, driven through _fetch_model_files.

def _mdir(tmp_path):
    return tmp_path / 'parakeet' / 'model'


def _fetch(tmp_path, quantization=None):
    return pt._fetch_model_files(str(_mdir(tmp_path)), quantization)[1]


def _record(model_dir, quantization='int8'):
    return json.loads(Path(pt._record_path(str(model_dir), quantization)).read_text())


def _rewrite_record(model_dir, edit, quantization=None):
    path = Path(pt._record_path(str(model_dir), quantization))
    path.write_text(json.dumps(edit(json.loads(path.read_text()))))


def _writing_hub(monkeypatch, tmp_path, quantization=None, **kw):
    return _install_hub(monkeypatch, _Hub(write=lambda d: _write_model_files(d, quantization), **kw))


@pytest.mark.parametrize('quantization', [None, 'int8'])
def test_fetch_skips_download_after_a_completed_fetch(tmp_path, monkeypatch, quantization):
    hub = _writing_hub(monkeypatch, tmp_path, quantization)
    _fetch(tmp_path, quantization)
    assert _fetch(tmp_path, quantization) is False
    assert len(hub.snapshots) == 1


def test_first_download_records_repo_sha_and_files(tmp_path, monkeypatch):
    hub = _writing_hub(monkeypatch, tmp_path)
    _fetch(tmp_path)
    assert hub.probes == [{'repo': pt.PARAKEET_MODEL_REPO, 'revision': SHA_NEW,
                          'timeout': pt.PARAKEET_MODEL_PROBE_TIMEOUT_SECONDS}]
    assert hub.snapshots[0]['revision'] == SHA_NEW and hub.snapshots[0]['local_dir'] == str(_mdir(tmp_path))
    record = _record(_mdir(tmp_path), None)
    assert record == {'repo': pt.PARAKEET_MODEL_REPO, 'sha': SHA_NEW,
                      'files': {n: 4 for n in _write_model_files(tmp_path / 'scratch')}}


def test_record_with_legacy_checked_at_still_validates(tmp_path, monkeypatch):
    hub = _writing_hub(monkeypatch, tmp_path)
    _fetch(tmp_path)
    _rewrite_record(_mdir(tmp_path), lambda r: {**r, 'checked_at': 123.0}, None)
    assert pt._fetch_model_files(str(_mdir(tmp_path)), None) == (True, False)
    assert len(hub.snapshots) == 1


def test_first_download_with_failed_probe_records_nothing_and_retries_after_the_hour(tmp_path, monkeypatch, clock):
    hub = _writing_hub(monkeypatch, tmp_path, probe_error=httpx.ConnectError('down'))
    _fetch(tmp_path)
    assert hub.snapshots[0]['revision'] == SHA_NEW
    assert not list(_mdir(tmp_path).glob('.minuspod-complete*'))
    _fetch(tmp_path)
    assert len(hub.probes) == 1
    clock.now += HOUR
    hub.probe_error = None
    _fetch(tmp_path)
    assert len(hub.probes) == 2 and _record(_mdir(tmp_path), None)['sha'] == SHA_NEW


def test_failed_probe_with_a_required_file_missing_writes_no_record(tmp_path, monkeypatch, caplog):
    _write_model_files(_mdir(tmp_path), skip=('vocab.txt',))
    hub = _install_hub(monkeypatch, _Hub(probe_error=httpx.ConnectError('down')))
    with caplog.at_level(logging.WARNING, logger=pt.logger.name):
        assert pt._fetch_model_files(str(_mdir(tmp_path)), None) == (False, False)
    assert not list(_mdir(tmp_path).glob('.minuspod-complete*'))
    assert len(hub.snapshots) == 1 and 'not recorded' in caplog.text


@pytest.mark.parametrize('quantization', [None, 'int8'])
def test_failed_probe_over_complete_files_records_them_without_sha_and_probes_once(
        tmp_path, monkeypatch, clock, caplog, quantization):
    _write_model_files(_mdir(tmp_path), quantization)
    hub = _install_hub(monkeypatch, _Hub(probe_error=httpx.ConnectError('down')))
    with caplog.at_level(logging.WARNING, logger=pt.logger.name):
        assert pt._fetch_model_files(str(_mdir(tmp_path)), quantization) == (True, False)
    record = _record(_mdir(tmp_path), quantization)
    assert 'sha' not in record
    assert hub.snapshots == [] and 'ConnectError' in caplog.text
    for _ in range(3):
        clock.now += HOUR
        assert _fetch(tmp_path, quantization) is False
    assert len(hub.probes) == 1


def test_first_download_missing_a_listed_file_records_nothing(tmp_path, monkeypatch, caplog):
    _install_hub(monkeypatch, _Hub(write=lambda d: _write_model_files(d, skip=('encoder-model.onnx.data',))))
    with caplog.at_level(logging.WARNING, logger=pt.logger.name):
        _fetch(tmp_path)
    assert not list(_mdir(tmp_path).glob('.minuspod-complete*'))
    assert 'not recorded' in caplog.text


def test_fetch_downloads_when_files_exist_without_a_completion_record(tmp_path, monkeypatch):
    _write_model_files(_mdir(tmp_path))
    hub = _install_hub(monkeypatch, _Hub())
    _fetch(tmp_path)
    assert len(hub.snapshots) == 1


@pytest.mark.parametrize('missing', ['vocab.txt', 'decoder_joint-model.onnx', 'encoder-model.onnx.data'])
def test_fetch_downloads_when_a_recorded_file_is_gone(tmp_path, monkeypatch, missing):
    hub = _writing_hub(monkeypatch, tmp_path)
    _fetch(tmp_path)
    (_mdir(tmp_path) / missing).unlink()
    _fetch(tmp_path)
    assert len(hub.snapshots) == 2


def test_fetch_downloads_when_a_file_was_truncated_on_disk(tmp_path, monkeypatch):
    hub = _install_hub(monkeypatch, _Hub(write=lambda d: _write_model_files(d, sizes={'encoder-model.onnx.data': 100})))
    _fetch(tmp_path)
    (_mdir(tmp_path) / 'encoder-model.onnx.data').write_bytes(b'x' * 40)
    _fetch(tmp_path)
    assert len(hub.snapshots) == 2


def test_fetch_records_nothing_when_the_download_left_files_missing(tmp_path, monkeypatch):
    hub = _install_hub(monkeypatch, _Hub())
    _fetch(tmp_path)
    _fetch(tmp_path)
    assert len(hub.snapshots) == 2
    assert not list(_mdir(tmp_path).glob('.minuspod-complete*'))


def test_get_instance_offline_uses_local_files(monkeypatch, tmp_path, clean_singleton):
    _write_model_files(tmp_path / 'parakeet' / pt.PARAKEET_MODEL_NAME, 'int8')
    loaded = types.SimpleNamespace(with_timestamps=lambda: 'ts-model')
    hub = _Hub(probe_error=httpx.ConnectError('down'))
    _fake_modules(monkeypatch, lambda *a, **k: loaded, hub=hub)
    monkeypatch.setattr(pt, 'resolve_whisper_device', lambda: 'cpu')
    assert _get() == 'ts-model'


def test_get_instance_offline_without_local_copy_fails(monkeypatch, clean_singleton):
    loaded = types.SimpleNamespace(with_timestamps=lambda: 'ts-model')
    hub = _Hub(probe_error=httpx.ConnectError('down'), snapshot_error=OSError('no network'))
    _fake_modules(monkeypatch, lambda *a, **k: loaded, hub=hub)
    monkeypatch.setattr(pt, 'resolve_whisper_device', lambda: 'cpu')
    with pytest.raises(ModelLoadError, match='no network'):
        _get()


def test_incomplete_local_copy_with_a_failed_download_raises_the_download_error(tmp_path, monkeypatch):
    _mdir(tmp_path).mkdir(parents=True)
    (_mdir(tmp_path) / 'encoder-model.int8.onnx').write_bytes(b'x')
    _install_hub(monkeypatch, _Hub(snapshot_error=OSError('no network')))
    with pytest.raises(OSError, match='no network'):
        _fetch(tmp_path, 'int8')
    assert not list(_mdir(tmp_path).glob('.minuspod-complete*'))


def test_completion_record_is_per_quantization(tmp_path, monkeypatch):
    hub = _writing_hub(monkeypatch, tmp_path, 'int8')
    _fetch(tmp_path, 'int8')
    _fetch(tmp_path, None)
    assert len(hub.snapshots) == 2


def test_unreadable_completion_record_means_download(tmp_path, monkeypatch):
    hub = _writing_hub(monkeypatch, tmp_path)
    _fetch(tmp_path)
    for rec in _mdir(tmp_path).glob('.minuspod-complete*'):
        rec.write_text('{not json')
    _fetch(tmp_path)
    assert len(hub.snapshots) == 2


@pytest.mark.parametrize('edit', [lambda r: {**r, 'repo': 'someone/else'}, lambda r: r['files']],
                         ids=['other-repo', 'old-format'])
def test_unusable_record_means_download(tmp_path, monkeypatch, edit):
    hub = _writing_hub(monkeypatch, tmp_path)
    _fetch(tmp_path)
    _rewrite_record(_mdir(tmp_path), edit)
    _fetch(tmp_path)
    assert len(hub.snapshots) == 2


@pytest.mark.parametrize('failing', ['replace', 'dump'])
def test_failed_record_write_leaves_no_temp_file_and_the_fetch_succeeds(tmp_path, monkeypatch, failing):
    def boom(*a, **k):
        raise OSError('read-only file system')

    target = (pt.os, 'replace') if failing == 'replace' else (pt.json, 'dump')
    hub = _writing_hub(monkeypatch, tmp_path)
    monkeypatch.setattr(*target, boom)
    _fetch(tmp_path)
    assert len(hub.snapshots) == 1
    assert not list(_mdir(tmp_path).glob('.minuspod-complete*'))


def test_file_vanishing_before_the_record_stat_does_not_fail_the_fetch(tmp_path, monkeypatch):
    hub = _writing_hub(monkeypatch, tmp_path)
    real = os.path.getsize

    def vanish(path):
        if str(path).endswith('vocab.txt'):
            raise FileNotFoundError(path)
        return real(path)
    monkeypatch.setattr(pt.os.path, 'getsize', vanish)
    _fetch(tmp_path)
    assert len(hub.snapshots) == 1
    assert not list(_mdir(tmp_path).glob('.minuspod-complete*'))






def test_skip_path_does_not_touch_the_hub(tmp_path, monkeypatch):
    _writing_hub(monkeypatch, tmp_path)
    _fetch(tmp_path)
    monkeypatch.delitem(sys.modules, 'huggingface_hub')
    monkeypatch.setattr(sys, 'meta_path', [])
    assert _fetch(tmp_path) is False


# Weekly re-check, driven end to end through get_instance with a synchronous runner.

def _live(tmp_path):
    return tmp_path / 'parakeet' / pt.PARAKEET_MODEL_NAME


def _tree(path):
    return {str(p.relative_to(path)): p.read_bytes() for p in sorted(path.rglob('*')) if p.is_file()}


def _load(monkeypatch, device='cpu', load_model=None):
    loaded = types.SimpleNamespace(with_timestamps=lambda: 'ts-model')
    onnx_asr = types.ModuleType('onnx_asr')
    onnx_asr.load_model = load_model or (lambda *a, **k: loaded)
    monkeypatch.setitem(sys.modules, 'onnx_asr', onnx_asr)
    monkeypatch.setitem(sys.modules, 'onnxruntime', types.ModuleType('onnxruntime'))
    monkeypatch.setattr(pt, 'resolve_whisper_device', lambda: device)
    pt.ParakeetModelSingleton.unload_model()
    return _get()


def _prime(monkeypatch, tmp_path, device='cpu'):
    q = None if device == 'cuda' else 'int8'
    _install_hub(monkeypatch, _Hub(write=lambda d: _write_model_files(d, q)))
    _load(monkeypatch, device)
    return _tree(_live(tmp_path))


def _prime_other_revision(monkeypatch, tmp_path, device='cpu'):
    before = _prime(monkeypatch, tmp_path, device)
    _rewrite_record(_live(tmp_path), lambda r: {**r, 'sha': SHA_OLD}, None if device == 'cuda' else 'int8')
    return before


def _warnings(caplog):
    return [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]


@pytest.fixture
def primed(monkeypatch, tmp_path, clean_singleton, clock):
    _prime(monkeypatch, tmp_path)
    _rewrite_record(_live(tmp_path), lambda r: {**r, 'sha': SHA_OLD}, 'int8')
    clock.now += WEEK
    return _tree(_live(tmp_path))




def test_load_that_is_not_due_makes_no_network_call(monkeypatch, tmp_path, clean_singleton, clock):
    _prime(monkeypatch, tmp_path)
    clock.now += 52 * WEEK
    hub = _install_hub(monkeypatch, _Hub())
    _load(monkeypatch)
    assert hub.probes == [] and hub.snapshots == []


@pytest.mark.parametrize('error', [
    httpx.ConnectError('https://huggingface.co/api/models/x?token=SECRET'),
    httpx.ReadTimeout('timed out reading ?token=SECRET'),
    HfHubHTTPError('503 for ?token=SECRET', response=httpx.Response(
        503, request=httpx.Request('GET', 'https://huggingface.co/api/models/x?token=SECRET'))),
    OfflineModeIsEnabled('offline'),
    RuntimeError('SECRET'),
], ids=['connect', 'timeout', 'http', 'offline', 'generic'])
def test_failed_probe_loads_the_local_copy_and_keeps_everything(monkeypatch, tmp_path, primed, caplog, error):
    hub = _install_hub(monkeypatch, _Hub(probe_error=error))
    with caplog.at_level(logging.INFO, logger=pt.logger.name):
        assert _load(monkeypatch) == 'ts-model'
    warnings = _warnings(caplog)
    assert len(warnings) == 1 and type(error).__name__ in warnings[0]
    assert 'SECRET' not in caplog.text
    assert hub.snapshots == []
    assert _tree(_live(tmp_path)) == primed


def test_probe_without_a_sha_counts_as_a_failed_check(monkeypatch, tmp_path, primed, caplog):
    _install_hub(monkeypatch, _Hub(sha=None))
    with caplog.at_level(logging.WARNING, logger=pt.logger.name):
        _load(monkeypatch)
    assert 'ValueError' in caplog.text
    assert _tree(_live(tmp_path)) == primed


def test_failed_check_is_not_retried_within_the_hour_but_is_after(monkeypatch, tmp_path, primed, clock):
    hub = _install_hub(monkeypatch, _Hub(probe_error=httpx.ConnectError('down')))
    _load(monkeypatch)
    clock.now += HOUR - 1
    _load(monkeypatch)
    assert len(hub.probes) == 1
    clock.now += 1
    _load(monkeypatch)
    assert len(hub.probes) == 2


def test_record_without_sha_goes_through_the_staged_download(monkeypatch, tmp_path, primed, clock, caplog):
    _rewrite_record(_live(tmp_path), lambda r: {k: v for k, v in r.items() if k != 'sha'}, 'int8')
    hub = _install_hub(monkeypatch, _Hub(write=lambda d: _write_model_files(
        d, 'int8', sizes={'vocab.txt': 9})))
    with caplog.at_level(logging.INFO, logger=pt.logger.name):
        _load(monkeypatch)
    assert [s['local_dir'] for s in hub.snapshots] == [f'{_live(tmp_path)}.staging']
    record = _record(_live(tmp_path))
    assert record['sha'] == SHA_NEW and record['files']['vocab.txt'] == 9
    assert 'adopting' not in caplog.text and not _warnings(caplog)




def test_pinned_revision_is_a_full_commit_id():
    assert re.fullmatch(r'[0-9a-f]{40}', pt.PARAKEET_MODEL_REVISION)


# Shared model directory: a switch must keep the other quantization.

class _PatternHub(_Hub):
    """Writes the repo files the allow_patterns select, like the real download."""

    def snapshot_download(self, repo, revision=None, local_dir=None, allow_patterns=None):
        self.snapshots.append({'repo': repo, 'revision': revision, 'local_dir': local_dir,
                               'allow_patterns': allow_patterns})
        Path(local_dir).mkdir(parents=True, exist_ok=True)
        for name in REPO_FILES:
            if any(fnmatch.fnmatchcase(name, pat) for pat in allow_patterns):
                (Path(local_dir) / name).write_bytes(b'x' * 4)
        return local_dir


def _both_quantizations(monkeypatch, tmp_path, int8_sha=SHA_OLD, fp32_sha=SHA_NEW):
    live = _live(tmp_path)
    _write_model_files(live, 'int8')
    _write_model_files(live, None, sizes={'encoder-model.onnx.data': 100})
    assert pt._record_model_files(str(live), 'int8', int8_sha)
    assert pt._record_model_files(str(live), None, fp32_sha)
    return live


def _snapshot_of(live, names):
    return {n: ((live / n).read_bytes(), (live / n).stat().st_ino) for n in names}


FP32_NAMES = ['encoder-model.onnx', 'encoder-model.onnx.data', 'decoder_joint-model.onnx']


def test_switch_carries_the_other_quantization_when_it_is_already_on_the_pin(monkeypatch, tmp_path, clean_singleton):
    live = _both_quantizations(monkeypatch, tmp_path)
    other_record = (live / '.minuspod-complete-fp32.json').read_bytes()
    before = _snapshot_of(live, FP32_NAMES)
    hub = _install_hub(monkeypatch, _PatternHub())
    _load(monkeypatch)
    assert len(hub.snapshots) == 1
    assert not any('encoder-model.onnx' == p or 'encoder-model.onnx?data' == p for p in hub.snapshots[0]['allow_patterns'])
    assert _record(live)['sha'] == SHA_NEW and pt._model_files_complete(str(live), 'int8', _record(live))
    assert (live / '.minuspod-complete-fp32.json').read_bytes() == other_record
    after = _snapshot_of(live, FP32_NAMES)
    assert after == before


def test_switch_moves_both_quantizations_when_the_other_is_off_the_pin_too(monkeypatch, tmp_path, clean_singleton):
    live = _both_quantizations(monkeypatch, tmp_path, fp32_sha=SHA_OLD)
    hub = _install_hub(monkeypatch, _PatternHub())
    _load(monkeypatch)
    assert len(hub.snapshots) == 1
    for q in ('int8', None):
        record = _record(live, q)
        assert record['sha'] == SHA_NEW and pt._model_files_complete(str(live), q, record)
    assert (live / 'encoder-model.onnx.data').stat().st_size == 4


def test_switch_without_another_quantization_downloads_only_its_own(monkeypatch, tmp_path, primed):
    hub = _install_hub(monkeypatch, _PatternHub())
    _load(monkeypatch)
    assert not any('onnx?data' in p and 'int8' not in p for p in hub.snapshots[0]['allow_patterns'] if p.startswith('encoder-model?data'))
    assert not (_live(tmp_path) / '.minuspod-complete-fp32.json').exists()


def test_failed_link_falls_back_to_a_copy(monkeypatch, tmp_path, clean_singleton):
    live = _both_quantizations(monkeypatch, tmp_path)
    before = _snapshot_of(live, FP32_NAMES)

    def no_link(*a, **k):
        raise OSError(errno.EXDEV, 'cross-device')
    monkeypatch.setattr(pt.os, 'link', no_link)
    _install_hub(monkeypatch, _PatternHub())
    _load(monkeypatch)
    after = _snapshot_of(live, FP32_NAMES)
    assert {n: v[0] for n, v in after.items()} == {n: v[0] for n, v in before.items()}
    assert all(after[n][1] != before[n][1] for n in FP32_NAMES)
    assert pt._model_files_complete(str(live), None, _record(live, None))


def test_combined_switch_without_space_for_both_downloads_changes_nothing(monkeypatch, tmp_path, clean_singleton, caplog):
    live = _both_quantizations(monkeypatch, tmp_path, fp32_sha=SHA_OLD)
    before = _tree(live)
    int8_only = sum(_record(live)['files'].values()) + pt.PARAKEET_MODEL_DISK_MARGIN_BYTES
    monkeypatch.setattr(pt, '_free_bytes', lambda path: int8_only)
    hub = _install_hub(monkeypatch, _PatternHub())
    with caplog.at_level(logging.WARNING, logger=pt.logger.name):
        _load(monkeypatch)
    assert hub.snapshots == [] and 'pinned revision' in caplog.text
    assert _tree(live) == before


def test_copy_fallback_without_space_leaves_the_directory_untouched(monkeypatch, tmp_path, clean_singleton, caplog):
    live = _both_quantizations(monkeypatch, tmp_path)
    before = _tree(live)
    int8_only = sum(_record(live)['files'].values()) + pt.PARAKEET_MODEL_DISK_MARGIN_BYTES
    monkeypatch.setattr(pt, '_free_bytes', lambda path: int8_only)
    monkeypatch.setattr(pt.os, 'link', lambda *a, **k: (_ for _ in ()).throw(OSError(errno.EXDEV, 'x')))
    hub = _install_hub(monkeypatch, _PatternHub())
    copied = []
    real_copy = shutil.copy2
    monkeypatch.setattr(pt.shutil, 'copy2', lambda *a, **k: copied.append(a) or real_copy(*a, **k))
    with caplog.at_level(logging.WARNING, logger=pt.logger.name):
        _load(monkeypatch)
    assert len(hub.snapshots) == 1 and copied == [] and 'pinned revision' in caplog.text
    assert _tree(live) == before and not Path(f'{live}.staging').exists()


# Prefetch performs the switch itself.

def _prefetch(monkeypatch, tmp_path, hub, device_q='int8'):
    monkeypatch.setattr(pt, '_expected_bytes', lambda q: None)
    _install_hub(monkeypatch, hub)
    return pt.prefetch_model(device_q)


def test_prefetch_switches_an_install_holding_another_revision(monkeypatch, tmp_path, primed):
    hub = _Hub(write=lambda d: _write_model_files(d, 'int8', sizes={'vocab.txt': 9}))
    assert _prefetch(monkeypatch, tmp_path, hub) is True
    assert [s['local_dir'] for s in hub.snapshots] == [f'{_live(tmp_path)}.staging']
    assert _record(_live(tmp_path))['sha'] == SHA_NEW


def test_prefetch_on_the_pin_makes_no_hub_call(monkeypatch, tmp_path, clean_singleton):
    _prime(monkeypatch, tmp_path)
    hub = _Hub()
    assert _prefetch(monkeypatch, tmp_path, hub) is True
    assert hub.probes == [] and hub.snapshots == []


@pytest.mark.parametrize('reason', ['offline', 'space', 'blocked'])
def test_prefetch_reports_a_usable_model_when_the_switch_is_refused(monkeypatch, tmp_path, primed, caplog, reason):
    hub = _Hub(write=lambda d: _write_model_files(d, 'int8'),
               probe_error=httpx.ConnectError('down') if reason == 'offline' else None)
    if reason == 'space':
        monkeypatch.setattr(pt, '_free_bytes', lambda path: 0)
    if reason == 'blocked':
        monkeypatch.setenv('HF_HUB_OFFLINE', '1')
    with caplog.at_level(logging.INFO, logger=pt.logger.name):
        assert _prefetch(monkeypatch, tmp_path, hub) is True
    assert hub.snapshots == [] and _tree(_live(tmp_path)) == primed
    assert 'pinned revision' in caplog.text


def test_prefetch_fails_without_a_model_and_without_the_hub(monkeypatch, tmp_path, clean_singleton):
    hub = _Hub(probe_error=httpx.ConnectError('down'), snapshot_error=httpx.ConnectError('down'))
    with pytest.raises(httpx.ConnectError):
        _prefetch(monkeypatch, tmp_path, hub)


# A worker that loaded the model before another worker switched it reloads at its next transcription.

def _loaded_counter(monkeypatch):
    loads = []
    loaded = types.SimpleNamespace(with_timestamps=lambda: 'ts-model')
    onnx_asr = types.ModuleType('onnx_asr')
    onnx_asr.load_model = lambda *a, **k: loads.append(1) or loaded
    monkeypatch.setitem(sys.modules, 'onnx_asr', onnx_asr)
    monkeypatch.setitem(sys.modules, 'onnxruntime', types.ModuleType('onnxruntime'))
    monkeypatch.setattr(pt, 'resolve_whisper_device', lambda: 'cpu')
    return loads


def test_worker_that_lost_the_lock_race_reloads_once_the_directory_is_on_the_pin(monkeypatch, tmp_path, primed):
    pt.ParakeetModelSingleton.unload_model()
    loads = _loaded_counter(monkeypatch)
    _install_hub(monkeypatch, _Hub(probe_error=httpx.ConnectError('down')))
    _get()
    assert loads == [1] and pt.ParakeetModelSingleton._loaded_sha == SHA_OLD
    _rewrite_record(_live(tmp_path), lambda r: {**r, 'sha': SHA_NEW}, 'int8')
    _get()
    assert loads == [1, 1] and pt.ParakeetModelSingleton._loaded_sha == SHA_NEW
    _get()
    _get()
    assert loads == [1, 1]


def test_worker_already_on_the_pin_does_not_reload_or_call_the_hub(monkeypatch, tmp_path, clean_singleton):
    _prime(monkeypatch, tmp_path)
    pt.ParakeetModelSingleton.unload_model()
    loads = _loaded_counter(monkeypatch)
    hub = _install_hub(monkeypatch, _Hub())
    _get()
    _get()
    _get()
    assert loads == [1] and hub.probes == []


# The switch to the pin runs before the helper loads, and falls back to the files on disk.

def _recording_loader(monkeypatch, tmp_path):
    seen = []
    loaded = types.SimpleNamespace(with_timestamps=lambda: 'ts-model')
    onnx_asr = types.ModuleType('onnx_asr')
    onnx_asr.load_model = lambda *a, **k: seen.append(_record(_live(tmp_path))['sha']) or loaded
    monkeypatch.setitem(sys.modules, 'onnx_asr', onnx_asr)
    monkeypatch.setitem(sys.modules, 'onnxruntime', types.ModuleType('onnxruntime'))
    monkeypatch.setattr(pt, 'resolve_whisper_device', lambda: 'cpu')
    pt.ParakeetModelSingleton.unload_model()
    return seen


def test_off_pin_install_switches_before_the_helper_loads(monkeypatch, tmp_path, primed, caplog):
    seen = _recording_loader(monkeypatch, tmp_path)
    hub = _install_hub(monkeypatch, _Hub(write=lambda d: _write_model_files(d, 'int8', sizes={'vocab.txt': 9})))
    with caplog.at_level(logging.INFO, logger=pt.logger.name):
        _get()
    assert seen == [SHA_NEW] and [s['local_dir'] for s in hub.snapshots] == [f'{_live(tmp_path)}.staging']
    assert not _warnings(caplog)
    assert 'switching to the pinned model revision before transcribing' in caplog.text
    assert re.search(r'about \d+(\.\d+)? MB', caplog.text) and 'switched' in caplog.text


def test_on_pin_install_makes_no_hub_call_on_load(monkeypatch, tmp_path, clean_singleton):
    _prime(monkeypatch, tmp_path)
    seen = _recording_loader(monkeypatch, tmp_path)
    hub = _install_hub(monkeypatch, _Hub())
    _get()
    assert seen == [SHA_NEW] and hub.probes == [] and hub.snapshots == []


def _refuse_with(reason, monkeypatch):
    if reason == 'offline':
        return _Hub(probe_error=httpx.ConnectError('down'))
    if reason == 'other-commit':
        return _Hub(sha='c' * 40)
    if reason == 'download-fails':
        return _Hub(snapshot_error=httpx.ReadTimeout('stalled'), write=lambda d: _write_model_files(d, 'int8'))
    if reason == 'no-space':
        monkeypatch.setattr(pt, '_free_bytes', lambda path: 0)
    if reason == 'hf-offline':
        monkeypatch.setenv('HF_HUB_OFFLINE', '1')
    if reason == 'no-locks':
        monkeypatch.setattr(pt, '_updates_off', {str(_live_dir(monkeypatch))})
    return _Hub(write=lambda d: _write_model_files(d, 'int8'))


def _live_dir(monkeypatch):
    return Path(pt._default_model_dir())


@pytest.mark.parametrize('reason', ['offline', 'other-commit', 'download-fails', 'no-space', 'hf-offline', 'no-locks'])
def test_switch_that_cannot_complete_loads_the_old_files_with_one_warning(
        monkeypatch, tmp_path, primed, clock, caplog, reason):
    seen = _recording_loader(monkeypatch, tmp_path)
    hub = _install_hub(monkeypatch, _refuse_with(reason, monkeypatch))
    with caplog.at_level(logging.INFO, logger=pt.logger.name):
        _get()
    warnings = _warnings(caplog)
    assert seen == [SHA_OLD] and len(warnings) == 1
    assert 'pinned revision' in warnings[0] and 'continues on the existing model files' in warnings[0]
    assert _tree(_live(tmp_path)) == primed and not Path(f'{_live(tmp_path)}.staging').exists()
    probes = len(hub.probes)
    caplog.clear()
    pt.ParakeetModelSingleton.unload_model()
    _get()
    assert len(hub.probes) == probes and not _warnings(caplog)
    clock.now += HOUR
    pt.ParakeetModelSingleton.unload_model()
    _get()
    assert len(_warnings(caplog)) == 1


def test_two_workers_starting_together_download_once_and_both_load_the_pin(monkeypatch, tmp_path, primed):
    live = str(_live(tmp_path))
    started, release = threading.Event(), threading.Event()

    def slow(d):
        started.set()
        assert release.wait(10)
        _write_model_files(d, 'int8')
    hub = _install_hub(monkeypatch, _Hub(write=slow))
    monkeypatch.setattr(pt, '_sleep', lambda seconds: time.sleep(0.01))
    results = []
    first = threading.Thread(target=lambda: results.append(pt._switch_before_load(live, 'int8')))
    first.start()
    assert started.wait(10)
    second = threading.Thread(target=lambda: results.append(pt._switch_before_load(live, 'int8')))
    second.start()
    time.sleep(0.1)
    assert second.is_alive() and results == []
    release.set()
    first.join(10)
    second.join(10)
    assert results == [True, True] and len(hub.snapshots) == 1
    assert _record(_live(tmp_path))['sha'] == SHA_NEW


def test_wait_for_another_workers_switch_expires_into_the_old_files(monkeypatch, tmp_path, primed, clock, caplog):
    live = str(_live(tmp_path))
    hub = _install_hub(monkeypatch, _Hub())
    monkeypatch.setattr(pt, '_sleep', lambda seconds: setattr(clock, 'now', clock.now + 600))
    with open(f'{live}.recheck.lock', 'a') as other, caplog.at_level(logging.WARNING, logger=pt.logger.name):
        fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert pt._switch_before_load(live, 'int8') is False
    assert hub.probes == [] and len(_warnings(caplog)) == 1 and 'did not finish' in _warnings(caplog)[0]
    assert _tree(_live(tmp_path)) == primed


@pytest.mark.parametrize('other', ['c' * 40, None], ids=['other-commit', 'no-sha'])
def test_hub_resolving_the_pin_to_another_commit_is_a_failed_probe(monkeypatch, tmp_path, primed, caplog, other):
    hub = _install_hub(monkeypatch, _Hub(sha=other, write=lambda d: _write_model_files(d, 'int8')))
    with caplog.at_level(logging.WARNING, logger=pt.logger.name):
        assert _load(monkeypatch) == 'ts-model'
    assert hub.snapshots == [] and 'ValueError' in caplog.text
    assert _tree(_live(tmp_path)) == primed


def test_switch_to_the_pin_probes_the_pin_and_needs_no_extra_reload(monkeypatch, tmp_path, primed, clock):
    marks = pt.ParakeetModelSingleton._marks_so_far()
    hub = _install_hub(monkeypatch, _Hub(write=lambda d: _write_model_files(d, 'int8', sizes={'vocab.txt': 9})))
    _load(monkeypatch)
    assert [p['revision'] for p in hub.probes] == [SHA_NEW]
    assert [s['revision'] for s in hub.snapshots] == [SHA_NEW]
    assert _record(_live(tmp_path))['sha'] == SHA_NEW
    assert pt.ParakeetModelSingleton._marks_so_far() == marks


def test_new_revision_with_complete_staging_is_swapped_in(monkeypatch, tmp_path, primed, clock):
    hub = _install_hub(monkeypatch, _Hub(sha=SHA_NEW, write=lambda d: _write_model_files(
        d, 'int8', sizes={'vocab.txt': 9})))
    _load(monkeypatch)
    live = _live(tmp_path)
    assert hub.snapshots[0]['revision'] == SHA_NEW
    assert hub.snapshots[0]['local_dir'] == f'{live}.staging'
    record = _record(live)
    assert record['sha'] == SHA_NEW and record['files']['vocab.txt'] == 9
    assert (live / 'vocab.txt').stat().st_size == 9
    assert not Path(f'{live}.staging').exists() and not Path(f'{live}.old').exists()
    hub2 = _install_hub(monkeypatch, _Hub(sha=SHA_NEW))
    _load(monkeypatch)
    assert hub2.probes == []


def _drop(d, name):
    (d / name).unlink()


@pytest.mark.parametrize('device,write,error', [
    ('cpu', None, None),
    ('cpu', lambda d: _write_model_files(d, 'int8', skip=('vocab.txt',)), None),
    ('cuda', lambda d: _write_model_files(d, skip=('encoder-model.onnx.data',)), None),
    ('cpu', lambda d: (_write_model_files(d, 'int8'), _drop(d, 'decoder_joint-model.int8.onnx')),
     httpx.ReadTimeout('stalled')),
    ('cpu', lambda d: (d.mkdir(parents=True), (d / 'vocab.txt').write_bytes(b'new')), httpx.ConnectError('down')),
], ids=['offline-returns-normally', 'missing-required', 'missing-listed-data-file', 'deletes-in-staging',
        'raises-midway'])
def test_incomplete_staging_leaves_live_byte_for_byte_and_loads_it(
        monkeypatch, tmp_path, clean_singleton, clock, caplog, device, write, error):
    before = _prime_other_revision(monkeypatch, tmp_path, device)
    before = _tree(_live(tmp_path))
    hub = _install_hub(monkeypatch, _Hub(write=write, snapshot_error=error))
    with caplog.at_level(logging.WARNING, logger=pt.logger.name):
        assert _load(monkeypatch, device) == 'ts-model'
    live = _live(tmp_path)
    assert len(hub.snapshots) == 1
    assert _tree(live) == before
    assert not Path(f'{live}.staging').exists() and not Path(f'{live}.old').exists()
    assert len(_warnings(caplog)) == 1
    _load(monkeypatch, device)
    assert len(hub.probes) == 1


def test_low_disk_skips_the_update_with_one_warning(monkeypatch, tmp_path, primed, caplog):
    needed = sum(_record(_live(tmp_path))['files'].values()) + pt.PARAKEET_MODEL_DISK_MARGIN_BYTES
    seen = []
    monkeypatch.setattr(pt, '_free_bytes', lambda path: seen.append(path) or needed - 1)
    hub = _install_hub(monkeypatch, _Hub(sha=SHA_NEW, write=lambda d: _write_model_files(d, 'int8')))
    with caplog.at_level(logging.WARNING, logger=pt.logger.name):
        _load(monkeypatch)
    assert hub.snapshots == [] and seen == [str(tmp_path / 'parakeet')]
    assert len(_warnings(caplog)) == 1 and 'pinned revision' in _warnings(caplog)[0]
    assert _tree(_live(tmp_path)) == primed
    _load(monkeypatch)
    assert len(hub.probes) == 1


def test_another_worker_holding_the_recheck_lock_is_waited_for_then_falls_back(
        monkeypatch, tmp_path, primed, clock, caplog):
    hub = _install_hub(monkeypatch, _Hub(write=lambda d: _write_model_files(d, 'int8')))
    staging = Path(f'{_live(tmp_path)}.staging')
    staging.mkdir()
    (staging / 'vocab.txt').write_bytes(b'in progress')
    monkeypatch.setattr(pt, '_sleep', lambda seconds: setattr(clock, 'now', clock.now + 600))
    with open(f'{_live(tmp_path)}.recheck.lock', 'a') as other:
        fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with caplog.at_level(logging.WARNING, logger=pt.logger.name):
            assert _load(monkeypatch) == 'ts-model'
    assert hub.probes == [] and len(_warnings(caplog)) == 1
    assert _tree(_live(tmp_path)) == primed
    assert (staging / 'vocab.txt').read_bytes() == b'in progress'


def test_one_recheck_at_a_time_in_a_process(monkeypatch, tmp_path, clean_singleton):
    _prime(monkeypatch, tmp_path)
    Path(f'{_live(tmp_path)}.old').mkdir()
    pending = []
    monkeypatch.setattr(pt, '_recheck_runner', pending.append)
    _install_hub(monkeypatch, _Hub())
    _load(monkeypatch)
    _load(monkeypatch)
    assert len(pending) == 1
    pending[0]()
    assert pt._rechecks_running == set() and not Path(f'{_live(tmp_path)}.old').exists()


def _lock_refused(path, mode):
    with open(path, 'a') as f:
        try:
            fcntl.flock(f, mode | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        return False


def test_swap_renames_under_the_exclusive_lock(monkeypatch, tmp_path, primed):
    lock = f'{_live(tmp_path)}.lock'
    real = os.rename
    seen = []

    def rename(src, dst):
        seen.append(_lock_refused(lock, fcntl.LOCK_SH))
        real(src, dst)
    monkeypatch.setattr(pt.os, 'rename', rename)
    _install_hub(monkeypatch, _Hub(sha=SHA_NEW, write=lambda d: _write_model_files(d, 'int8')))
    _load(monkeypatch)
    assert seen == [True, True]
    assert _record(_live(tmp_path))['sha'] == SHA_NEW


def test_failed_second_rename_rolls_back_to_the_live_copy(monkeypatch, tmp_path, primed, caplog):
    real = os.rename

    def rename(src, dst):
        if str(src).endswith('.staging'):
            raise OSError('busy')
        real(src, dst)
    monkeypatch.setattr(pt.os, 'rename', rename)
    _install_hub(monkeypatch, _Hub(sha=SHA_NEW, write=lambda d: _write_model_files(d, 'int8', sizes={'vocab.txt': 9})))
    with caplog.at_level(logging.WARNING, logger=pt.logger.name):
        assert _load(monkeypatch) == 'ts-model'
    live = _live(tmp_path)
    assert _tree(live) == primed
    assert not Path(f'{live}.staging').exists() and not Path(f'{live}.old').exists()
    assert len(_warnings(caplog)) == 1 and 'OSError' in _warnings(caplog)[0]


@pytest.mark.parametrize('leftover', ['partial', 'complete'])
def test_leftover_staging_from_a_crash_is_removed_before_the_next_download(
        monkeypatch, tmp_path, primed, clock, leftover):
    staging = Path(f'{_live(tmp_path)}.staging')
    if leftover == 'partial':
        staging.mkdir()
        (staging / 'vocab.txt').write_bytes(b'half')
    else:
        _write_model_files(staging, 'int8', sizes={'vocab.txt': 7})
        pt._record_model_files(str(staging), 'int8', SHA_NEW)
    at_start = []
    hub = _install_hub(monkeypatch, _Hub(sha=SHA_NEW, write=lambda d: (
        at_start.append(d.exists()), _write_model_files(d, 'int8', sizes={'vocab.txt': 9}))))
    _load(monkeypatch)
    assert at_start == [False] and len(hub.snapshots) == 1
    assert (_live(tmp_path) / 'vocab.txt').stat().st_size == 9


def test_crash_between_the_renames_restores_the_backup_on_the_next_load(
        monkeypatch, tmp_path, clean_singleton, clock, caplog):
    before = _prime(monkeypatch, tmp_path)
    live = _live(tmp_path)
    os.rename(live, f'{live}.old')
    _write_model_files(Path(f'{live}.staging'), 'int8', sizes={'vocab.txt': 9})
    hub = _install_hub(monkeypatch, _Hub())
    with caplog.at_level(logging.WARNING, logger=pt.logger.name):
        assert _load(monkeypatch) == 'ts-model'
    assert _tree(live) == before and not Path(f'{live}.old').exists()
    assert hub.probes == [] and hub.snapshots == []
    assert any('Restored' in m for m in _warnings(caplog))
    clock.now += WEEK
    _load(monkeypatch)
    assert not Path(f'{live}.staging').exists()


@pytest.mark.parametrize('backup', ['whole', 'partly-removed'])
def test_crash_after_the_swap_leaves_the_new_copy_live_and_the_backup_is_removed(
        monkeypatch, tmp_path, clean_singleton, clock, backup):
    before = _prime(monkeypatch, tmp_path)
    live = _live(tmp_path)
    old = Path(f'{live}.old')
    shutil.copytree(live, old)
    if backup == 'partly-removed':
        (old / 'vocab.txt').unlink()
    hub = _install_hub(monkeypatch, _Hub())
    assert _load(monkeypatch) == 'ts-model'
    assert _tree(live) == before and hub.probes == []
    assert not old.exists()


def test_hub_import_failure_during_a_due_check_still_loads(monkeypatch, tmp_path, primed, caplog):
    monkeypatch.setitem(sys.modules, 'huggingface_hub', None)
    with caplog.at_level(logging.WARNING, logger=pt.logger.name):
        assert _load(monkeypatch) == 'ts-model'
    assert len(_warnings(caplog)) == 1 and 'ModuleNotFoundError' in _warnings(caplog)[0]
    assert _tree(_live(tmp_path)) == primed


def test_runner_that_cannot_start_leaves_no_running_flag(monkeypatch, tmp_path, clean_singleton, caplog):
    _prime(monkeypatch, tmp_path)
    Path(f'{_live(tmp_path)}.old').mkdir()

    def refuse(work):
        raise RuntimeError("can't start new thread")
    monkeypatch.setattr(pt, '_recheck_runner', refuse)
    with caplog.at_level(logging.WARNING, logger=pt.logger.name):
        assert _load(monkeypatch) == 'ts-model'
    assert pt._rechecks_running == set() and 'RuntimeError' in caplog.text


def test_default_runner_starts_a_named_daemon_thread():
    seen = []
    thread = pt._start_thread(lambda: seen.append(threading.current_thread().daemon))
    thread.join()
    assert seen == [True] and thread.name == 'parakeet-model-recheck'


def _enolck(*a, **k):
    raise OSError(errno.ENOLCK, 'No locks available')


def test_flock_without_lock_support_lets_a_load_proceed_and_refuses_a_recheck(tmp_path, monkeypatch):
    monkeypatch.setattr(pt.fcntl, 'flock', _enolck)
    model = str(tmp_path / 'm')
    with pt._flock(model, '.lock', fcntl.LOCK_SH) as shared, pt._flock(model, '.lock', fcntl.LOCK_EX) as exclusive:
        assert shared is True and exclusive is True
    with pt._flock(model, '.recheck.lock', fcntl.LOCK_EX | fcntl.LOCK_NB) as held:
        assert held is False


def _infos_off(caplog):
    return [r.getMessage() for r in caplog.records if 'update checks are off' in r.getMessage()]


@pytest.mark.parametrize('failure', ['flock', 'open'])
def test_volume_without_lock_support_loads_the_old_files_and_warns_once_an_hour(
        monkeypatch, tmp_path, primed, clock, caplog, failure):
    if failure == 'flock':
        monkeypatch.setattr(pt.fcntl, 'flock', _enolck)
    else:
        real_open = os.open
        monkeypatch.setattr(pt.os, 'open', lambda p, *a, **k: (
            _enolck() if str(p).endswith('.lock') else real_open(p, *a, **k)))
    pending = []
    monkeypatch.setattr(pt, '_recheck_runner', pending.append)
    hub = _install_hub(monkeypatch, _Hub(sha=SHA_NEW, write=lambda d: _write_model_files(d, 'int8')))
    with caplog.at_level(logging.INFO, logger=pt.logger.name):
        for _ in range(3):
            assert _load(monkeypatch) == 'ts-model'
            clock.now += HOUR
    infos = _infos_off(caplog)
    assert len(infos) == 1 and ('file locks' in infos[0] if failure == 'flock' else 'lock file' in infos[0])
    assert 'until the process restarts' in infos[0]
    assert pending == [] and hub.probes == []
    assert len(_warnings(caplog)) == 3 and all('pinned revision' in w for w in _warnings(caplog))
    assert _tree(_live(tmp_path)) == primed


def test_lock_contention_does_not_turn_updates_off(monkeypatch, tmp_path, primed, clock, caplog):
    _install_hub(monkeypatch, _Hub())
    monkeypatch.setattr(pt, '_sleep', lambda seconds: setattr(clock, 'now', clock.now + 600))
    with open(f'{_live(tmp_path)}.recheck.lock', 'a') as other, caplog.at_level(logging.INFO, logger=pt.logger.name):
        fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
        _load(monkeypatch)
    assert _infos_off(caplog) == [] and pt._updates_off == set()


def _patch_stat_dev(monkeypatch, target):
    real = os.stat

    def fake(path, *a, **k):
        result = real(path, *a, **k)
        if str(path) == target:
            fields = list(result)
            fields[2] = result.st_dev + 1
            return os.stat_result(fields)
        return result
    monkeypatch.setattr(pt.os, 'stat', fake)


@pytest.mark.parametrize('blocker', ['symlink', 'mount', 'other-device'])
def test_model_dir_that_cannot_be_renamed_loads_the_old_files_with_one_warning(
        monkeypatch, tmp_path, primed, clock, caplog, blocker):
    live = str(_live(tmp_path))
    if blocker == 'symlink':
        monkeypatch.setattr(pt.os.path, 'islink', lambda p: str(p) == live)
    elif blocker == 'mount':
        monkeypatch.setattr(pt.os.path, 'ismount', lambda p: str(p) == live)
    else:
        _patch_stat_dev(monkeypatch, live)
    hub = _install_hub(monkeypatch, _Hub(sha=SHA_NEW, write=lambda d: _write_model_files(d, 'int8')))
    with caplog.at_level(logging.INFO, logger=pt.logger.name):
        assert _load(monkeypatch) == 'ts-model'
        clock.now += HOUR
        _load(monkeypatch)
    assert hub.probes == [] and hub.snapshots == []
    assert len(_warnings(caplog)) == 2 and 'pinned revision' in _warnings(caplog)[0]
    assert _tree(_live(tmp_path)) == primed


@pytest.mark.parametrize('code', [errno.EBUSY, errno.EXDEV, errno.ENOTDIR, errno.EPERM])
def test_first_rename_refused_turns_updates_off_for_the_process(monkeypatch, tmp_path, primed, clock, caplog, code):
    live = str(_live(tmp_path))
    real = os.rename

    def rename(src, dst):
        if str(src) == live:
            raise OSError(code, os.strerror(code))
        real(src, dst)
    monkeypatch.setattr(pt.os, 'rename', rename)
    hub = _install_hub(monkeypatch, _Hub(sha=SHA_NEW, write=lambda d: _write_model_files(d, 'int8')))
    with caplog.at_level(logging.WARNING, logger=pt.logger.name):
        assert _load(monkeypatch) == 'ts-model'
    assert len(_warnings(caplog)) == 1 and errno.errorcode[code] in _warnings(caplog)[0]
    assert _tree(_live(tmp_path)) == primed and not Path(f'{live}.staging').exists()
    clock.now += WEEK
    _load(monkeypatch)
    assert len(hub.probes) == 1 and len(hub.snapshots) == 1


class NoSuchFile(Exception):
    pass


class InvalidProtobuf(Exception):
    pass


class RuntimeException(Exception):
    pass


class Fail(Exception):
    pass


@pytest.mark.parametrize('error', [
    NoSuchFile('[ONNXRuntimeError] : 3 : NO_SUCHFILE : Load model failed. File does not exist'),
    InvalidProtobuf('[ONNXRuntimeError] : 7 : INVALID_PROTOBUF : Protobuf parsing failed.'),
    RuntimeException('[ONNXRuntimeError] : 6 : RUNTIME_EXCEPTION : Exception during initialization: '
                     'filesystem error: cannot get file size: No such file or directory'),
    Fail('[ONNXRuntimeError] : 1 : FAIL : Deserialize tensor w failed. GetExtDataFromTensorProto '
         'External initializer: w offset: 0 size to read: 64 does not match the file size: 10'),
    FileNotFoundError('vocab.txt'),
], ids=['no-such-file', 'invalid-protobuf', 'missing-external-data', 'truncated-external-data', 'file-not-found'])
def test_load_failure_from_a_recorded_copy_drops_the_record(monkeypatch, tmp_path, clean_singleton, caplog, error):
    _prime(monkeypatch, tmp_path)

    def broken(*a, **k):
        raise error
    with caplog.at_level(logging.WARNING, logger=pt.logger.name), pytest.raises(ModelLoadError):
        _load(monkeypatch, load_model=broken)
    assert not list(_live(tmp_path).glob('.minuspod-complete*'))
    assert len(_warnings(caplog)) == 1 and 'after the retry interval' in _warnings(caplog)[0]
    hub = _install_hub(monkeypatch, _Hub(write=lambda d: _write_model_files(d, 'int8')))
    assert _load(monkeypatch) == 'ts-model'
    assert [s['local_dir'] for s in hub.snapshots] == [str(_live(tmp_path))]


@pytest.mark.parametrize('value', ['1', 'ON', 'yes', 'True'])
def test_hub_offline_mode_loads_the_old_files_with_one_warning_and_imports_no_hub(
        monkeypatch, tmp_path, primed, clock, caplog, value):
    monkeypatch.setenv('HF_HUB_OFFLINE', value)
    monkeypatch.setitem(sys.modules, 'huggingface_hub', None)
    with caplog.at_level(logging.INFO, logger=pt.logger.name):
        assert _load(monkeypatch) == 'ts-model'
        _load(monkeypatch)
    assert len(_warnings(caplog)) == 1 and 'HF_HUB_OFFLINE' in _warnings(caplog)[0]
    clock.now += HOUR
    _load(monkeypatch)
    assert len(_warnings(caplog)) == 2


@pytest.mark.parametrize('leftover', ['.staging', '.old'])
def test_leftover_directory_is_cleaned_even_when_no_check_is_due(monkeypatch, tmp_path, clean_singleton, leftover):
    _prime(monkeypatch, tmp_path)
    extra = Path(f'{_live(tmp_path)}{leftover}')
    _write_model_files(extra, 'int8')
    hub = _install_hub(monkeypatch, _Hub())
    _load(monkeypatch)
    assert not extra.exists() and hub.probes == []


def test_download_running_past_the_warn_limit_logs_one_warning(monkeypatch, tmp_path, primed, clock, caplog):
    live = str(_live(tmp_path))

    def slow(d):
        clock.now += pt.PARAKEET_MODEL_DOWNLOAD_WARN_SECONDS
        pt._fetch_model_files(live, 'int8')
        pt._fetch_model_files(live, 'int8')
        _write_model_files(d, 'int8')
    _install_hub(monkeypatch, _Hub(sha=SHA_NEW, write=slow))
    with caplog.at_level(logging.WARNING, logger=pt.logger.name):
        _load(monkeypatch)
    assert len(_warnings(caplog)) == 1 and 'still running' in _warnings(caplog)[0]
    assert _record(_live(tmp_path))['sha'] == SHA_NEW


@pytest.mark.parametrize('error', [
    RuntimeException('[ONNXRuntimeError] : 6 : RUNTIME_EXCEPTION : CUDA failure 2: out of memory'),
    Fail('[ONNXRuntimeError] : 1 : FAIL : CUDA error cudaErrorNoDevice'),
    RuntimeException('[ONNXRuntimeError] : 6 : RUNTIME_EXCEPTION : libcudnn.so.9: cannot open shared '
                     'object file: No such file or directory'),
    MemoryError(),
], ids=['cuda-oom', 'cuda-device', 'missing-cuda-library', 'host-memory'])
def test_transient_load_failure_keeps_the_record(monkeypatch, tmp_path, clean_singleton, caplog, error):
    before = _prime(monkeypatch, tmp_path)

    def broken(*a, **k):
        raise error
    with caplog.at_level(logging.WARNING, logger=pt.logger.name), pytest.raises(ModelLoadError):
        _load(monkeypatch, load_model=broken)
    assert _tree(_live(tmp_path)) == before and _warnings(caplog) == []


def test_leftover_that_cannot_be_removed_is_retried_hourly_with_one_warning(
        monkeypatch, tmp_path, clean_singleton, clock, caplog):
    _prime(monkeypatch, tmp_path)
    live = str(_live(tmp_path))
    Path(f'{live}.old').mkdir()
    attempts = []
    monkeypatch.setattr(pt.shutil, 'rmtree', lambda path, ignore_errors=False: attempts.append(str(path)))
    hub = _install_hub(monkeypatch, _Hub())
    with caplog.at_level(logging.WARNING, logger=pt.logger.name):
        _load(monkeypatch)
        _load(monkeypatch)
    warnings = _warnings(caplog)
    assert len(warnings) == 1 and 'backup' in warnings[0]
    assert f'{pt.PARAKEET_MODEL_NAME}.old' in warnings[0] and str(tmp_path) not in warnings[0]
    assert hub.probes == []
    count = len(attempts)
    clock.now += HOUR
    _load(monkeypatch)
    assert len(attempts) > count


def _write_ramp_wav(path, seconds, rate=16000):
    """WAV whose sample value encodes its whole second, so a fake model can tell windows apart."""
    data = (np.arange(int(seconds * rate)) // rate * 100).astype('<i2')
    with wave.open(str(path), 'wb') as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes(data.tobytes())


class _OffsetModel:
    """Answers from the window's first sample, independent of call order or thread."""

    def __init__(self):
        self.threads = set()
        self.lock = threading.Lock()

    def recognize(self, chunk, sample_rate):
        with self.lock:
            self.threads.add(threading.current_thread().name)
        start = round(float(chunk[0]) * 32768 / 100)
        return _Result([M + f'a{start}', M + f'b{start}.'], [1.0, 15.0])


def test_decode_parallel_windows_match_sequential(tmp_path):
    path = tmp_path / 'long.wav'
    _write_ramp_wav(path, 200.0)
    seq_model = _OffsetModel()
    sequential = _decode(seq_model, path)

    par_model = _OffsetModel()
    parallel = _decode(par_model, path, workers=4)

    assert parallel == sequential
    assert [s['text'] for s in sequential][:4] == ['a0', 'b0.', 'a28', 'b28.']
    assert all(name.startswith('parakeet-window') for name in par_model.threads)
    assert seq_model.threads == {threading.current_thread().name}


def test_decode_stays_sequential_on_cuda(tmp_path):
    path = tmp_path / 'cuda.wav'
    _write_ramp_wav(path, 90.0)
    model = _OffsetModel()
    _decode(model, path, workers=4, device='cuda')
    assert model.threads == {threading.current_thread().name}


class _BarrierModel:
    """Every call waits until two calls are in flight at once; a lone call times out."""

    def __init__(self, fail_start=None):
        self.barrier = threading.Barrier(2, timeout=5)
        self.fail_start = fail_start

    def recognize(self, chunk, sample_rate):
        start = round(float(chunk[0]) * 32768 / 100)
        try:
            self.barrier.wait()
        except threading.BrokenBarrierError:
            pass  # the final odd window has no partner
        if start == self.fail_start:
            raise RuntimeError(f'window {start} failed')
        return _Result([M + f'w{start}.'], [1.0])


def test_decode_runs_windows_concurrently(tmp_path):
    path = tmp_path / 'pair.wav'
    _write_ramp_wav(path, 58.0)  # exactly two windows
    model = _BarrierModel()
    segs = _decode(model, path, workers=2)
    assert [s['text'] for s in segs] == ['w0.', 'w28.']
    assert not model.barrier.broken  # both calls met: they overlapped


def test_decode_window_failure_propagates_without_partial_transcript(tmp_path):
    path = tmp_path / 'fail.wav'
    _write_ramp_wav(path, 58.0)
    with pytest.raises(RuntimeError, match='window 28 failed'):
        _decode(_BarrierModel(fail_start=28), path, workers=2)


@pytest.fixture
def _workers_log(monkeypatch):
    monkeypatch.setattr(pt, '_logged_workers', 1)


def test_decode_logs_extra_ram_once_per_worker_change(tmp_path, caplog, _workers_log):
    path = tmp_path / 'log.wav'
    _write_ramp_wav(path, 90.0)
    with caplog.at_level('INFO', logger=pt.logger.name):
        _decode(_OffsetModel(), path, workers=4)
        _decode(_OffsetModel(), path, workers=4)
    lines = [r.getMessage() for r in caplog.records if 'windows at once' in r.getMessage()]
    assert len(lines) == 1 and '4 windows at once' in lines[0] and '1.2 GB' in lines[0]


@pytest.mark.parametrize('device,workers', [('cpu', 1), ('cuda', 4)])
def test_decode_does_not_log_without_parallel_workers(tmp_path, caplog, _workers_log, device, workers):
    path = tmp_path / 'quiet.wav'
    _write_ramp_wav(path, 90.0)
    with caplog.at_level('INFO', logger=pt.logger.name):
        _decode(_OffsetModel(), path, workers=workers, device=device)
    assert not any('windows at once' in r.getMessage() for r in caplog.records)


@pytest.mark.parametrize('workers', [1, 4])
def test_decode_window_memory_error_propagates_as_memory_error(tmp_path, workers):
    path = tmp_path / 'oom.wav'
    _write_ramp_wav(path, 90.0)

    class _OomModel:
        def recognize(self, chunk, sample_rate):
            if round(float(chunk[0]) * 32768 / 100) == 28:
                raise MemoryError
            return _Result([M + 'ok.'], [1.0])

    with pytest.raises(MemoryError):
        _decode(_OomModel(), path, workers=workers)


def test_concurrent_decodes_log_the_worker_change_once(caplog, _workers_log):
    barrier = threading.Barrier(8)

    def call():
        barrier.wait()
        pt._decode_workers(4, 'cpu')

    threads = [threading.Thread(target=call) for _ in range(8)]
    with caplog.at_level('INFO', logger=pt.logger.name):
        for t in threads:
            t.start()
        for t in threads:
            t.join()
    assert sum('windows at once' in r.getMessage() for r in caplog.records) == 1


# Public prefetch entry used by launchers.

def test_prefetch_downloads_into_the_cache_dir_and_reports_progress(tmp_path, monkeypatch):
    monkeypatch.setenv('HF_HOME', str(tmp_path / 'cache'))
    fetched = []

    def fake_fetch(model_dir, quantization):
        fetched.append((model_dir, quantization))
        Path(model_dir).mkdir(parents=True)
        (Path(model_dir) / 'vocab.txt').write_bytes(b'x' * 40)
        return True, False

    monkeypatch.setattr(pt, '_fetch_model_files', fake_fetch)
    monkeypatch.setattr(pt, '_expected_bytes', lambda q: 100)
    monkeypatch.setattr(pt, '_restore_backup', lambda d: None)
    calls = []
    assert pt.prefetch_model('int8', lambda done, total: calls.append((done, total)), poll_seconds=0.01) is True
    assert fetched == [(str(tmp_path / 'cache' / 'parakeet' / pt.PARAKEET_MODEL_NAME), 'int8')]
    assert calls[0] == (0, None)


def test_prefetch_reports_the_total_once_the_poller_knows_it(tmp_path, monkeypatch):
    monkeypatch.setenv('HF_HOME', str(tmp_path / 'cache'))
    seen = threading.Event()
    calls = []

    def on_progress(done, total):
        calls.append((done, total))
        if total:
            seen.set()

    def fake_fetch(model_dir, quantization):
        assert seen.wait(5), 'the poller never reported a total'
        return True, False

    monkeypatch.setattr(pt, '_fetch_model_files', fake_fetch)
    monkeypatch.setattr(pt, '_expected_bytes', lambda q: 100)
    monkeypatch.setattr(pt, '_restore_backup', lambda d: None)
    assert pt.prefetch_model('int8', on_progress, poll_seconds=0.01) is True
    assert calls[0] == (0, None) and calls[-1][1] == 100


def test_prefetch_reports_incomplete_copy_without_a_callback(tmp_path, monkeypatch):
    monkeypatch.setenv('HF_HOME', str(tmp_path / 'cache'))
    monkeypatch.setattr(pt, '_fetch_model_files', lambda d, q: (False, False))
    assert pt.prefetch_model(None) is False


def test_prefetch_downloads_the_pinned_revision(tmp_path, monkeypatch):
    monkeypatch.setenv('HF_HOME', str(tmp_path / 'cache'))
    hub = _install_hub(monkeypatch, _Hub(write=lambda d: _write_model_files(d, 'int8')))
    monkeypatch.setattr(pt, '_expected_bytes', lambda q: None)
    assert pt.prefetch_model('int8') is True
    assert [x['revision'] for x in hub.probes] == [SHA_NEW]
    assert [x['revision'] for x in hub.snapshots] == [SHA_NEW]


def test_expected_bytes_asks_for_the_pinned_revision(monkeypatch):
    seen = {}

    def model_info(repo, **kw):
        seen.update(kw)
        return types.SimpleNamespace(siblings=[])

    monkeypatch.setattr(huggingface_hub, 'HfApi', lambda: types.SimpleNamespace(model_info=model_info))
    pt._expected_bytes('int8')
    assert seen['revision'] == SHA_NEW


def test_expected_bytes_sums_selected_files_and_tolerates_hub_errors(monkeypatch):
    sibling = types.SimpleNamespace
    info = sibling(siblings=[sibling(rfilename='vocab.txt', size=3),
                             sibling(rfilename='encoder-model.int8.onnx', size=100),
                             sibling(rfilename='decoder_joint-model.int8.onnx', size=7),
                             sibling(rfilename='README.md', size=999)])
    monkeypatch.setattr(huggingface_hub, 'HfApi', lambda: sibling(model_info=lambda *a, **k: info))
    assert pt._expected_bytes('int8') == 110

    def broken():
        raise OSError('offline')

    monkeypatch.setattr(huggingface_hub, 'HfApi', broken)
    assert pt._expected_bytes('int8') is None
