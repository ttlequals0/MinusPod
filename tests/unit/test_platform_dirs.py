"""Platform-aware data and cache directories, source path and open-files limit."""
import importlib.util
import resource
from pathlib import Path

import pytest

from utils import host, paths

ROOT = Path(__file__).resolve().parents[2]
DATA_VARS = ('DATA_DIR', 'DATA_PATH', 'MINUSPOD_DATA_DIR')


@pytest.fixture
def clean_env(monkeypatch, tmp_path):
    for var in (*DATA_VARS, 'HF_HOME'):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv('HOME', str(tmp_path / 'home'))
    return tmp_path / 'home'


def test_linux_defaults_are_the_docker_paths(monkeypatch, clean_env):
    assert paths.resolve_data_dir() == Path('/app/data')
    assert paths.resolve_cache_dir() == Path('/app/data/.cache')


def test_linux_cache_stays_put_when_only_the_data_dir_moves(monkeypatch, clean_env, tmp_path):
    monkeypatch.setenv('DATA_DIR', str(tmp_path / 'data'))
    assert paths.resolve_cache_dir() == Path('/app/data/.cache')


def test_darwin_defaults_use_library_dirs(monkeypatch, clean_env):
    monkeypatch.setattr(host, 'is_macos', lambda: True)
    assert paths.resolve_data_dir() == clean_env / 'Library/Application Support/MinusPod'
    assert paths.resolve_cache_dir() == clean_env / 'Library/Caches/MinusPod/huggingface'


@pytest.mark.parametrize('var', DATA_VARS)
def test_darwin_data_dir_env_still_wins(monkeypatch, clean_env, tmp_path, var):
    monkeypatch.setattr(host, 'is_macos', lambda: True)
    monkeypatch.setenv(var, str(tmp_path / 'chosen'))
    assert paths.resolve_data_dir() == tmp_path / 'chosen'


@pytest.mark.parametrize('platform', ['linux', 'darwin'])
def test_hf_home_wins_on_every_platform(monkeypatch, clean_env, tmp_path, platform):
    monkeypatch.setattr(host, 'is_macos', lambda: platform == 'darwin')
    monkeypatch.setenv('HF_HOME', str(tmp_path / 'hf'))
    assert paths.resolve_cache_dir() == tmp_path / 'hf'


def _load_conf():
    spec = importlib.util.spec_from_file_location('gunicorn_conf_dirs_test', ROOT / 'gunicorn.conf.py')
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_gunicorn_src_dir_derives_from_the_conf_location():
    assert _load_conf()._SRC_DIR == str(ROOT / 'src')


@pytest.mark.parametrize('soft,hard,expected', [
    (256, resource.RLIM_INFINITY, 10240),
    (256, 4096, 4096),
    (256, 100000, 10240),
    (20000, 100000, None),
    (resource.RLIM_INFINITY, resource.RLIM_INFINITY, None),
])
def test_nofile_limit_is_raised_only_when_low(monkeypatch, soft, hard, expected):
    mod = _load_conf()
    calls = []
    monkeypatch.setattr(mod.resource, 'getrlimit', lambda which: (soft, hard))
    monkeypatch.setattr(mod.resource, 'setrlimit', lambda which, value: calls.append(value))
    mod._raise_nofile_limit()
    assert calls == ([] if expected is None else [(expected, hard)])


@pytest.mark.parametrize('error', [ValueError, OSError])
def test_nofile_limit_errors_are_ignored(monkeypatch, error):
    mod = _load_conf()
    monkeypatch.setattr(mod.resource, 'getrlimit', lambda which: (256, 4096))

    def refuse(which, value):
        raise error('refused')

    monkeypatch.setattr(mod.resource, 'setrlimit', refuse)
    mod._raise_nofile_limit()
