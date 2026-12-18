"""First-run Whisper backend: Parakeet when only its packages are installed, never over an explicit choice."""
import os
import sys
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..', 'src'))

import database.settings as settings_mod  # noqa: E402
from database.settings import registry_default  # noqa: E402
from transcriber import settings as transcriber_settings  # noqa: E402


def _installed(monkeypatch, *, whisper, parakeet):
    def fake(names):
        return whisper if 'faster_whisper' in names else parakeet
    monkeypatch.setattr(settings_mod, '_packages_installed', fake)


@pytest.fixture(autouse=True)
def _no_env(monkeypatch):
    monkeypatch.delenv('WHISPER_BACKEND', raising=False)


@pytest.mark.parametrize('whisper, parakeet, expected', [
    (True, True, 'local'),
    (True, False, 'local'),
    (False, True, 'parakeet'),
    (False, False, 'local'),
])
def test_unset_backend_follows_installed_packages(monkeypatch, whisper, parakeet, expected):
    _installed(monkeypatch, whisper=whisper, parakeet=parakeet)
    assert registry_default('whisper_backend') == expected


@pytest.mark.parametrize('env', ['local', 'openai-api', 'parakeet'])
def test_env_value_always_wins(monkeypatch, env):
    _installed(monkeypatch, whisper=False, parakeet=True)
    monkeypatch.setenv('WHISPER_BACKEND', env)
    assert registry_default('whisper_backend') == env


def test_invalid_env_value_falls_back_to_local(monkeypatch):
    _installed(monkeypatch, whisper=False, parakeet=True)
    monkeypatch.setenv('WHISPER_BACKEND', 'bogus')
    assert registry_default('whisper_backend') == 'local'


def _db_with(stored):
    db = MagicMock()
    db.get_setting.side_effect = lambda key: stored.get(key)
    db.get_secret.return_value = None
    db.get_setting_float.side_effect = lambda key, default: default
    return db


def test_runtime_settings_use_the_fallback_until_a_backend_is_stored(monkeypatch):
    _installed(monkeypatch, whisper=False, parakeet=True)
    with patch('database.Database', return_value=_db_with({})):
        assert transcriber_settings._get_whisper_settings()['backend'] == 'parakeet'
    with patch('database.Database', return_value=_db_with({'whisper_backend': 'local'})):
        assert transcriber_settings._get_whisper_settings()['backend'] == 'local'


@pytest.fixture
def darwin(monkeypatch):
    monkeypatch.setattr(settings_mod, '_is_macos', lambda: True)


@pytest.mark.parametrize('whisper, parakeet, expected', [
    (True, True, 'parakeet'),
    (False, True, 'parakeet'),
    (True, False, 'local'),
    (False, False, 'local'),
])
def test_darwin_prefers_parakeet_when_installed(monkeypatch, darwin, whisper, parakeet, expected):
    _installed(monkeypatch, whisper=whisper, parakeet=parakeet)
    assert registry_default('whisper_backend') == expected


def test_darwin_env_value_wins(monkeypatch, darwin):
    _installed(monkeypatch, whisper=True, parakeet=True)
    monkeypatch.setenv('WHISPER_BACKEND', 'local')
    assert registry_default('whisper_backend') == 'local'


def test_darwin_stored_value_wins(monkeypatch, darwin):
    _installed(monkeypatch, whisper=True, parakeet=True)
    with patch('database.Database', return_value=_db_with({'whisper_backend': 'local'})):
        assert transcriber_settings._get_whisper_settings()['backend'] == 'local'
    with patch('database.Database', return_value=_db_with({})):
        assert transcriber_settings._get_whisper_settings()['backend'] == 'parakeet'
