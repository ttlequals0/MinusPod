"""whisper_cpu_threads reaches WhisperModel on CPU only, and 0 leaves the call unchanged."""
import types

import pytest

from tests.app_bootstrap import bootstrap
bootstrap('cpu_threads_')

import config
import transcriber
from transcriber import local

Singleton = local.WhisperModelSingleton


class _FakeWhisper:
    calls = []

    def __init__(self, model, **kwargs):
        _FakeWhisper.calls.append(kwargs)


@pytest.fixture
def whisper(monkeypatch):
    _FakeWhisper.calls = []
    monkeypatch.setattr(local, 'WhisperModel', _FakeWhisper)
    monkeypatch.setattr(local, 'BatchedInferencePipeline', lambda model: ('pipeline', model))
    monkeypatch.setattr(local, 'ctranslate2', types.SimpleNamespace(get_cuda_device_count=lambda: 1))
    monkeypatch.setattr(local, '_LOCAL_IMPORT_ERROR', None)
    monkeypatch.setattr(local, 'clear_gpu_memory', lambda: None)
    monkeypatch.setattr(local, 'get_gpu_memory_info', lambda: None)
    monkeypatch.setattr(Singleton, 'get_configured_model', classmethod(lambda cls: 'small'))
    monkeypatch.setattr(transcriber.settings, '_get_whisper_compute_type', lambda: 'int8')
    Singleton.unload_model()
    yield monkeypatch
    Singleton.unload_model()


def _load(monkeypatch, device, threads):
    monkeypatch.setattr(local, 'resolve_whisper_device', lambda: device)
    monkeypatch.setattr(transcriber.settings, '_get_whisper_cpu_threads', lambda: threads)
    Singleton.get_instance()
    return _FakeWhisper.calls[-1]


def test_zero_threads_passes_no_keyword(whisper):
    assert _load(whisper, 'cpu', 0) == {'device': 'cpu', 'compute_type': 'int8'}


def test_threads_are_passed_on_cpu(whisper):
    assert _load(whisper, 'cpu', 6)['cpu_threads'] == 6


def test_threads_are_never_passed_on_cuda(whisper):
    assert 'cpu_threads' not in _load(whisper, 'cuda', 6)


def test_changed_thread_count_reloads_the_model(whisper):
    first = _load(whisper, 'cpu', 0)
    second = _load(whisper, 'cpu', 8)
    assert 'cpu_threads' not in first and second['cpu_threads'] == 8
    assert len(_FakeWhisper.calls) == 2


def test_changing_threads_on_cuda_does_not_reload_the_model(whisper):
    _load(whisper, 'cuda', 0)
    _load(whisper, 'cuda', 8)
    assert len(_FakeWhisper.calls) == 1


def test_the_load_config_carries_no_threads_off_cpu(whisper):
    _load(whisper, 'cuda', 8)
    assert Singleton._load_config['cpu_threads'] == 0


def test_a_cuda_fallback_to_cpu_uses_the_configured_threads(whisper):
    whisper.setattr(local, 'ctranslate2', types.SimpleNamespace(get_cuda_device_count=lambda: 0))
    call = _load(whisper, 'cuda', 6)
    assert call['device'] == 'cpu' and call['cpu_threads'] == 6


def test_a_failed_cuda_load_on_auto_falls_back_to_cpu_with_the_configured_threads(whisper):
    class Flaky(_FakeWhisper):
        def __init__(self, model, **kwargs):
            if kwargs['device'] == 'cuda':
                raise RuntimeError('no cuda')
            super().__init__(model, **kwargs)
    whisper.setattr(local, 'WhisperModel', Flaky)
    whisper.setattr(local, 'whisper_device_is_auto', lambda: True)
    whisper.setattr(local, 'note_auto_cuda_failure', lambda: None)
    call = _load(whisper, 'cuda', 6)
    assert call['device'] == 'cpu' and call['cpu_threads'] == 6


@pytest.mark.parametrize('env,expected', [('6', 6), ('64', 64), ('0', 0), ('65', 0), ('-1', 0), ('many', 0), ('2.5', 0), (None, 0)])
def test_env_seed_falls_back_to_zero_when_invalid(monkeypatch, env, expected):
    if env is None:
        monkeypatch.delenv('WHISPER_CPU_THREADS', raising=False)
    else:
        monkeypatch.setenv('WHISPER_CPU_THREADS', env)
    assert config.get_env_backed_int('whisper_cpu_threads', settings={}) == expected


def test_config_export_import_round_trip():
    import config_transfer
    from database import Database
    assert 'whisper_cpu_threads' in config_transfer.PORTABLE_SETTINGS
    db = Database()
    db.set_setting('whisper_cpu_threads', '12', is_default=False)
    try:
        assert config_transfer.export_config(db, '2.0.0')['settings']['whisper_cpu_threads'] == 12
        config_transfer._validate_setting_value('whisper_cpu_threads', 12)
        for bad in (-1, 65, 'many'):
            with pytest.raises(config_transfer.ConfigTransferError):
                config_transfer._validate_setting_value('whisper_cpu_threads', bad)
    finally:
        db.reset_setting('whisper_cpu_threads')
