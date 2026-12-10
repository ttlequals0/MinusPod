"""whisper_cpu_threads settings seed and round trip; the load request is in test_whisper_facade."""
import pytest

from tests.app_bootstrap import bootstrap
bootstrap('cpu_threads_')

import config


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
