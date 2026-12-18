"""A saved Device change reaches the Parakeet backend in any process, and auto falls back to CPU."""
import logging
import types

import pytest

from tests.app_bootstrap import bootstrap
bootstrap('device_reload_')

import config
import parakeet_transcriber as pt
from utils import helper_model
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
    state = {'held': None}

    class Client:
        def ensure_loaded(self, backend, requested, request_extra=None, prepare=None, force=False):
            if state['held'] == requested and not force:
                return types.SimpleNamespace(fresh=False, device=requested['device'])
            state['held'] = None
            loads.append(requested['device'])
            if requested['device'] == 'cuda' and fake.broken:
                raise ModelLoadError('CUDA execution provider failed')
            state['held'] = dict(requested)
            return types.SimpleNamespace(fresh=True, device=requested['device'])

        def is_loaded(self, backend):
            return state['held'] is not None

        def terminate(self, reason='unload'):
            loaded, state['held'] = state['held'] is not None, None
            return loaded

    fake = types.SimpleNamespace(loads=loads, broken=False)
    monkeypatch.setattr(helper_model, 'helper_client', lambda: Client())
    monkeypatch.setattr(pt, '_restore_backup', lambda model_dir: None)
    monkeypatch.setattr(pt, '_fetch_model_files', lambda model_dir, quantization: (True, False))
    pt.ParakeetModelSingleton.unload_model()
    yield fake
    pt.ParakeetModelSingleton.unload_model()


def test_parakeet_picks_up_a_device_change_saved_elsewhere(parakeet, stored):
    first = pt.ParakeetModelSingleton.get_instance()
    stored['device'] = 'cuda'
    second = pt.ParakeetModelSingleton.get_instance()
    assert (first.device, second.device) == ('cpu', 'cuda')
    assert parakeet.loads == ['cpu', 'cuda']


def test_parakeet_transcription_in_progress_keeps_its_model(parakeet, stored):
    with config.pinned_whisper_device():
        assert pt.ParakeetModelSingleton.get_instance().fresh is True
        stored['device'] = 'cuda'
        assert pt.ParakeetModelSingleton.get_instance().fresh is False
    assert pt.ParakeetModelSingleton.get_instance().fresh is True
    assert parakeet.loads == ['cpu', 'cuda']


def test_parakeet_auto_falls_back_to_cpu_once_and_remembers(parakeet, stored, caplog):
    stored['device'] = 'auto'
    parakeet.broken = True
    with caplog.at_level(logging.WARNING, logger=pt.logger.name):
        info = pt.ParakeetModelSingleton.get_instance()
    assert info.device == 'cpu'
    assert sum('Device auto: the CUDA load failed' in r.getMessage() for r in caplog.records) == 1
    pt.ParakeetModelSingleton.unload_model()
    assert pt.ParakeetModelSingleton.get_instance().device == 'cpu'
    assert parakeet.loads == ['cuda', 'cpu', 'cpu']
    pt.ParakeetModelSingleton.mark_for_reload()
    assert config.resolve_whisper_device() == 'cuda'


def test_parakeet_explicit_cuda_still_fails_loudly(parakeet, stored):
    stored['device'] = 'cuda'
    parakeet.broken = True
    with pytest.raises(ModelLoadError):
        pt.ParakeetModelSingleton.get_instance()
