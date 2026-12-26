"""Env-backed precedence is unchanged for every key that existed before the shared helper."""
import pytest

from tests.app_bootstrap import bootstrap
bootstrap('env_backed_upgrade_')

import config
from config import ENV_BACKED_SETTINGS, resolve_env_backed_default
from database import Database

_CANDIDATES = ('2', '3', '7', '5', '10', '0', '1', '4', 'true', 'false', '128k', '192k', 'bottom-left', 'top-right',
               '96k', '300', '240', 'nothing', 'redetect', 'debug', 'info', 'warning', 'openai-compatible', 'ollama',
               'ExampleAgent/1.0', 'OtherAgent/2.0', 'chunked', 'declared', 'America/Los_Angeles', 'Europe/Berlin',
               '64k', '60', '120')
_NEW_KEYS = {'gpu_transcribe_max_concurrent', 'whisper_device'}


def _first_valid(validator, *excluded):
    return next((c for c in _CANDIDATES if c not in excluded and (validator is None or validator(c))), None)


def _old_rule(row, key):
    """Before the shared helper: any stored row won, else the validated env var, else the fallback."""
    if row is not None and str(row['value']).strip() != '':
        return row['value']
    return resolve_env_backed_default(key)


@pytest.mark.parametrize('key,env_var,fallback,validator',
                         [e for e in ENV_BACKED_SETTINGS if e[0] not in _NEW_KEYS])
def test_precedence_matches_the_old_rule_except_the_masked_env_change(monkeypatch, key, env_var, fallback, validator):
    env_value = _first_valid(validator, fallback)
    saved = _first_valid(validator, env_value)
    assert env_value is not None and saved is not None
    monkeypatch.delenv(env_var, raising=False)

    def new(row):
        settings = {key: row} if row is not None else {}
        return config._stored_or_env(key, settings)

    def old(row):
        return _old_rule(row, key)

    saved_row = {'value': saved, 'is_default': False}
    assert new(saved_row) == old(saved_row) == saved

    monkeypatch.setenv(env_var, env_value)
    seeded = {'value': env_value, 'is_default': True}
    assert new(seeded) == old(seeded) == env_value
    assert new(None) == old(None) == env_value

    monkeypatch.delenv(env_var)
    assert new(None) == old(None) == fallback
    # Env removed while the process runs: the old rule kept the stale seeded value until the next boot
    # reset it to the fallback; the new rule returns what that boot returns.
    assert old(seeded) == env_value
    assert new(seeded) == fallback


@pytest.mark.parametrize('key,env_var', [('max_audio_download_mb', 'MAX_AUDIO_DOWNLOAD_MB'),
                                         ('llm_provider', 'LLM_PROVIDER'),
                                         ('auto_process_enabled', 'AUTO_PROCESS_ENABLED')])
def test_after_a_restart_with_the_env_var_removed_both_rules_resolve_the_fallback(monkeypatch, key, env_var):
    db = Database()
    entry = next(e for e in ENV_BACKED_SETTINGS if e[0] == key)
    value = _first_valid(entry[3], entry[2])
    monkeypatch.setenv(env_var, value)
    conn = db.get_connection()
    db._run_env_backed_settings_migration(conn)
    assert db.get_setting(key) == value
    monkeypatch.delenv(env_var)
    db._run_env_backed_settings_migration(conn)
    assert db.get_setting(key) == entry[2]
    assert str(config._stored_or_env(key)) == entry[2]
