"""WHISPER_DEVICE validation: an unrecognized value transcribes on CPU (issue #605)."""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..', 'src'))

import config  # noqa: E402
from config import WHISPER_DEVICES, resolve_whisper_device  # noqa: E402


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    monkeypatch.delenv('WHISPER_DEVICE', raising=False)
    monkeypatch.setattr(config, '_db_customized_setting', lambda key: None)


@pytest.mark.parametrize('value,expected', [
    ('cuda', 'cuda'),
    ('cpu', 'cpu'),
    ('CUDA', 'cuda'),
    (' cuda ', 'cuda'),
])
def test_accepted_values_normalize(monkeypatch, value, expected):
    monkeypatch.setenv('WHISPER_DEVICE', value)
    assert resolve_whisper_device() == expected


@pytest.mark.parametrize('value', ['gpu', 'auto', 'nvidia', 'cuda:0', ''])
def test_unrecognized_values_fall_back_to_cpu(monkeypatch, value):
    # CTranslate2 takes only cpu/cuda from us; anything else killed model init
    # before this guard existed, leaving gaps in the transcript.
    monkeypatch.setenv('WHISPER_DEVICE', value)
    assert resolve_whisper_device() == 'cpu'


def test_unset_defaults_to_cpu():
    assert resolve_whisper_device() == 'cpu'


def test_unrecognized_value_is_logged(monkeypatch, caplog):
    monkeypatch.setenv('WHISPER_DEVICE', 'gpu')
    monkeypatch.setattr(config, '_warned_invalid_env', set())
    with caplog.at_level('WARNING'):
        resolve_whisper_device()
    assert 'gpu' in caplog.text
    assert 'cpu' in caplog.text


def test_every_accepted_value_is_one_ctranslate2_takes():
    assert set(WHISPER_DEVICES) == {'cpu', 'cuda'}


@pytest.mark.parametrize('stored,env,expected', [
    ('cuda', 'cpu', 'cuda'), ('cpu', 'cuda', 'cpu'), ('', 'cuda', 'cuda'), (None, 'cuda', 'cuda')])
def test_stored_setting_wins_over_env(monkeypatch, stored, env, expected):
    monkeypatch.setenv('WHISPER_DEVICE', env)
    monkeypatch.setattr(config, '_db_customized_setting', lambda key: stored)
    assert resolve_whisper_device() == expected


@pytest.mark.parametrize('gpu,expected', [(True, 'cuda'), (False, 'cpu')])
def test_auto_follows_gpu_detection(monkeypatch, gpu, expected):
    monkeypatch.setattr(config, '_db_customized_setting', lambda key: 'auto')
    monkeypatch.setattr(config, 'cuda_available', lambda: gpu)
    assert resolve_whisper_device() == expected


def test_a_change_mid_transcription_keeps_the_pinned_device(monkeypatch):
    saved = {'value': 'cpu'}
    monkeypatch.setattr(config, '_db_customized_setting', lambda key: saved['value'])
    with config.pinned_whisper_device() as device:
        saved['value'] = 'cuda'
        assert device == 'cpu'
        assert resolve_whisper_device() == 'cpu'
        with config.pinned_whisper_device() as nested:
            assert nested == 'cpu'
    assert resolve_whisper_device() == 'cuda'


def test_transcriber_entry_point_pins_the_device(monkeypatch):
    import transcriber
    saved = {'value': 'cpu'}
    monkeypatch.setattr(config, '_db_customized_setting', lambda key: saved['value'])
    seen = []

    def fake_transcribe(self, *args, **kwargs):
        seen.append(resolve_whisper_device())
        saved['value'] = 'cuda'
        seen.append(resolve_whisper_device())
        return []

    monkeypatch.setattr(transcriber.Transcriber, '_transcribe', fake_transcribe)
    transcriber.Transcriber().transcribe('/tmp/x.wav')
    assert seen == ['cpu', 'cpu']
    assert resolve_whisper_device() == 'cuda'


@pytest.mark.parametrize('key,env_var,env,seeded,saved', [
    ('gpu_transcribe_max_concurrent', 'GPU_TRANSCRIBE_MAX_CONCURRENT', '3', '1', '2'),
    ('whisper_device', 'WHISPER_DEVICE', 'cuda', 'cpu', 'auto'),
])
def test_seeded_row_defers_to_the_env_var_and_a_saved_value_wins(monkeypatch, key, env_var, env, seeded, saved):
    monkeypatch.setenv(env_var, env)
    read = config.get_env_backed_int if key == 'gpu_transcribe_max_concurrent' else config.get_env_backed_str
    convert = int if key == 'gpu_transcribe_max_concurrent' else str
    assert read(key, settings={key: {'value': seeded, 'is_default': True}}) == convert(env)
    assert read(key, settings={key: {'value': saved, 'is_default': False}}) == convert(saved)


def test_failover_runtime_config_follows_the_effective_device(monkeypatch):
    import failover
    monkeypatch.setattr(failover, 'resolve_whisper_device', lambda: 'cuda')
    assert failover._local_runtime_config({}, {'WHISPER_DEVICE': 'cpu'}, 'local')['device'] == 'cuda'
    assert failover._local_runtime_config({}, {}, 'parakeet') == {'device': 'cuda'}
