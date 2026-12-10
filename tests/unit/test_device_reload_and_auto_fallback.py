"""A saved Device change reaches the Parakeet backend in any process, and auto falls back to CPU."""
import logging
import types

import pytest

from tests.app_bootstrap import bootstrap
bootstrap('device_reload_')

import config
import parakeet_transcriber as pt
from utils.errors import ModelLoadError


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
