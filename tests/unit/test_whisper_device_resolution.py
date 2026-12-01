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
    monkeypatch.setattr(config, '_customized_setting', lambda key: None)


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
    monkeypatch.setattr(config, '_customized_setting', lambda key: stored)
    assert resolve_whisper_device() == expected


@pytest.mark.parametrize('gpu,expected', [(True, 'cuda'), (False, 'cpu')])
def test_auto_follows_gpu_detection(monkeypatch, gpu, expected):
    monkeypatch.setattr(config, '_customized_setting', lambda key: 'auto')
    monkeypatch.setattr(config, 'cuda_available', lambda: gpu)
    assert resolve_whisper_device() == expected
