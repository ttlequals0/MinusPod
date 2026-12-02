"""A saved Device change reaches both local backends in any process, and auto falls back to CPU."""
import logging
import types

import pytest

from tests.app_bootstrap import bootstrap
bootstrap('device_reload_')

import config
import parakeet_transcriber as pt
import transcriber
from transcriber import local
from utils.errors import ModelLoadError

Singleton = local.WhisperModelSingleton


class _FakeWhisper:
    attempts = []

    def __init__(self, model, device, compute_type):
        _FakeWhisper.attempts.append((device, compute_type))
        if device == 'cuda' and _FakeWhisper.cuda_broken:
            raise RuntimeError('CUDA driver version is insufficient')
        self.device = device


_FakeWhisper.cuda_broken = False


@pytest.fixture
def stored(monkeypatch):
    """Saved Device value, editable mid-test without calling any mark_for_reload."""
    value = {'device': 'cpu'}
    monkeypatch.setattr(config, '_db_customized_setting',
                        lambda key: value['device'] if key == 'whisper_device' else None)
    monkeypatch.setattr(config, 'cuda_available', lambda: True)
    config.reset_auto_cuda_failure()
    yield value
    config.reset_auto_cuda_failure()


@pytest.fixture
def whisper(monkeypatch, stored):
    _FakeWhisper.attempts = []
    _FakeWhisper.cuda_broken = False
    monkeypatch.setattr(local, 'WhisperModel', _FakeWhisper)
    monkeypatch.setattr(local, 'BatchedInferencePipeline', lambda model: ('pipeline', model))
    monkeypatch.setattr(local, 'ctranslate2', types.SimpleNamespace(get_cuda_device_count=lambda: 1))
    monkeypatch.setattr(local, '_LOCAL_IMPORT_ERROR', None)
    monkeypatch.setattr(local, 'clear_gpu_memory', lambda: None)
    monkeypatch.setattr(local, 'get_gpu_memory_info', lambda: None)
    monkeypatch.setattr(Singleton, 'get_configured_model', classmethod(lambda cls: 'small'))
    monkeypatch.setattr(transcriber.settings, '_get_whisper_compute_type', lambda: 'auto')
    Singleton.unload_model()
    yield
    Singleton.unload_model()


def test_whisper_picks_up_a_device_change_saved_elsewhere(whisper, stored):
    first = Singleton.get_instance()[0]
    stored['device'] = 'cuda'
    second = Singleton.get_instance()[0]
    assert (first.device, second.device) == ('cpu', 'cuda')


def test_whisper_transcription_in_progress_keeps_its_model(whisper, stored):
    with config.pinned_whisper_device():
        first = Singleton.get_instance()[0]
        stored['device'] = 'cuda'
        assert Singleton.get_instance()[0] is first
    assert Singleton.get_instance()[0] is not first


def test_whisper_auto_falls_back_to_cpu_once_and_remembers(whisper, stored, caplog):
    stored['device'] = 'auto'
    _FakeWhisper.cuda_broken = True
    with caplog.at_level(logging.WARNING, logger='transcriber'):
        model = Singleton.get_instance()[0]
    assert model.device == 'cpu'
    assert sum('Device auto: the CUDA load failed' in r.getMessage() for r in caplog.records) == 1
    cuda_attempts = [a for a in _FakeWhisper.attempts if a[0] == 'cuda']
    assert config.resolve_whisper_device() == 'cpu'
    Singleton.unload_model()
    assert Singleton.get_instance()[0].device == 'cpu'
    assert [a for a in _FakeWhisper.attempts if a[0] == 'cuda'] == cuda_attempts
    Singleton.mark_for_reload()
    assert config.resolve_whisper_device() == 'cuda'


def test_whisper_explicit_cuda_still_fails_loudly(whisper, stored):
    stored['device'] = 'cuda'
    _FakeWhisper.cuda_broken = True
    with pytest.raises(RuntimeError):
        Singleton.get_instance()
    assert not config._auto_cuda_failed.is_set()


def test_whisper_auto_fallback_repins_a_running_transcription(whisper, stored):
    stored['device'] = 'auto'
    _FakeWhisper.cuda_broken = True
    with config.pinned_whisper_device() as pinned:
        assert pinned == 'cuda'
        first = Singleton.get_instance()[0]
        assert config.resolve_whisper_device() == 'cpu'
        assert Singleton.get_instance()[0] is first


@pytest.fixture
def parakeet(monkeypatch, stored):
    loads = []

    def fake_load(cls, device):
        loads.append(device)
        if device == 'cuda' and fake_load.broken:
            raise ModelLoadError('CUDA execution provider failed')
        return types.SimpleNamespace(device=device), False, '/model', None

    fake_load.broken = False
    monkeypatch.setattr(pt.ParakeetModelSingleton, '_load', classmethod(fake_load))
    pt.ParakeetModelSingleton.unload_model()
    yield types.SimpleNamespace(loads=loads, load=fake_load)
    pt.ParakeetModelSingleton.unload_model()


def test_parakeet_picks_up_a_device_change_saved_elsewhere(parakeet, stored):
    first = pt.ParakeetModelSingleton.get_instance()
    stored['device'] = 'cuda'
    second = pt.ParakeetModelSingleton.get_instance()
    assert (first.device, second.device) == ('cpu', 'cuda')
    assert parakeet.loads == ['cpu', 'cuda']


def test_parakeet_transcription_in_progress_keeps_its_model(parakeet, stored):
    with config.pinned_whisper_device():
        first = pt.ParakeetModelSingleton.get_instance()
        stored['device'] = 'cuda'
        assert pt.ParakeetModelSingleton.get_instance() is first
    assert pt.ParakeetModelSingleton.get_instance() is not first


def test_parakeet_auto_falls_back_to_cpu_once_and_remembers(parakeet, stored, caplog):
    stored['device'] = 'auto'
    parakeet.load.broken = True
    with caplog.at_level(logging.WARNING, logger=pt.logger.name):
        model = pt.ParakeetModelSingleton.get_instance()
    assert model.device == 'cpu'
    assert sum('Device auto: the CUDA load failed' in r.getMessage() for r in caplog.records) == 1
    pt.ParakeetModelSingleton.unload_model()
    assert pt.ParakeetModelSingleton.get_instance().device == 'cpu'
    assert parakeet.loads == ['cuda', 'cpu', 'cpu']
    pt.ParakeetModelSingleton.mark_for_reload()
    assert config.resolve_whisper_device() == 'cuda'


def test_parakeet_explicit_cuda_still_fails_loudly(parakeet, stored):
    stored['device'] = 'cuda'
    parakeet.load.broken = True
    with pytest.raises(ModelLoadError):
        pt.ParakeetModelSingleton.get_instance()
