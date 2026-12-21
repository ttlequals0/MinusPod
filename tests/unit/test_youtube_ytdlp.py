import os
import stat
import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from utils.time import utc_now_iso
from youtube import ytdlp


@pytest.fixture(autouse=True)
def _reset_module_state():
    ytdlp._baked_version = None
    ytdlp._booted = False
    ytdlp._fallback_for = None
    ytdlp._warmup_thread = None
    yield
    ytdlp._baked_version = None
    ytdlp._booted = False
    ytdlp._fallback_for = None
    ytdlp._warmup_thread = None


class FakeStorage:
    def __init__(self, tmp_path):
        self.data_dir = tmp_path


def _fake_binary(path, version):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f'#!/bin/sh\nif [ "$1" = "--version" ]; then echo {version}; exit 0; fi\necho ok\n')
    path.chmod(0o755)


def test_ensure_copies_newer_baked_binary(tmp_path):
    baked = tmp_path / 'baked' / 'yt-dlp'
    _fake_binary(baked, '2026.10.26')
    storage = FakeStorage(tmp_path / 'data')
    db = MagicMock()
    with patch.object(ytdlp, 'BAKED_PATH', str(baked)):
        path = ytdlp.ensure_runtime_binary(storage, db)
    assert path == ytdlp.runtime_path(storage)
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o755
    assert ytdlp.binary_version(path) == '2026.10.26'


def test_ensure_never_downgrades_self_updated_copy(tmp_path):
    baked = tmp_path / 'baked' / 'yt-dlp'
    _fake_binary(baked, '2026.10.01')
    storage = FakeStorage(tmp_path / 'data')
    _fake_binary(ytdlp.runtime_path(storage), '2026.10.26')
    with patch.object(ytdlp, 'BAKED_PATH', str(baked)):
        ytdlp.ensure_runtime_binary(storage, MagicMock())
    assert ytdlp.binary_version(ytdlp.runtime_path(storage)) == '2026.10.26'


def test_ensure_falls_back_to_baked_when_runtime_cannot_execute(tmp_path):
    baked = tmp_path / 'baked' / 'yt-dlp'
    _fake_binary(baked, '2026.10.26')
    storage = FakeStorage(tmp_path / 'data')
    runtime = ytdlp.runtime_path(storage)
    _fake_binary(runtime, '2026.10.26')
    db = MagicMock()
    with patch.object(ytdlp, 'BAKED_PATH', str(baked)), \
            patch.object(ytdlp, 'binary_version', side_effect=lambda p: None if str(p) == str(runtime) else '2026.10.26'):
        path = ytdlp.ensure_runtime_binary(storage, db)
    assert str(path) == str(baked)
    db.set_setting.assert_any_call('youtube_ytdlp_last_error', ytdlp.RUNTIME_NOT_EXECUTABLE, is_default=False)


def test_trimmed_error_and_needs_update():
    err = 'WARNING: x\nERROR: [youtube] abc: Sign in to confirm you\'re not a bot. Use --cookies\n'
    assert ytdlp.trimmed_error(err).startswith('ERROR: [youtube] abc: Sign in')
    assert ytdlp.needs_update(err) is False
    assert ytdlp.needs_update('ERROR: Unable to extract uploader id; please report this issue') is True


def test_needs_update_counts_a_403_only_on_an_error_line():
    assert ytdlp.needs_update('WARNING: HTTP Error 403: Forbidden. Retrying (1/3)...\n') is False
    assert ytdlp.needs_update('[download] Got error: HTTP Error 403: Forbidden\nERROR: Requested format') is False
    assert ytdlp.needs_update('ERROR: unable to download video data: HTTP Error 403: Forbidden') is True
    assert ytdlp.needs_update('WARNING: unable to extract nsig function') is True


def _failure_db(last_check):
    db = MagicMock()
    db.get_setting.return_value = last_check
    return db


def _update_after_failure(last_check):
    with patch.object(ytdlp, 'update_binary') as update, \
            patch.dict(sys.modules, {'main_app': SimpleNamespace(storage=MagicMock())}):
        ytdlp.update_after_failure(_failure_db(last_check), MagicMock())
    return update


def test_update_after_failure_skips_within_the_cooldown():
    recent = (ytdlp.utc_now() - ytdlp.timedelta(minutes=5)).isoformat()
    _update_after_failure(recent).assert_not_called()


def test_update_after_failure_skips_when_auto_update_is_off():
    db = _failure_db(None)
    db.get_setting_bool.return_value = False
    with patch.object(ytdlp, 'update_binary') as update, \
            patch.dict(sys.modules, {'main_app': SimpleNamespace(storage=MagicMock())}):
        ytdlp.update_after_failure(db, MagicMock())
    update.assert_not_called()


def test_update_after_failure_runs_when_the_check_is_old_or_missing():
    old = (ytdlp.utc_now() - ytdlp.FAILURE_UPDATE_COOLDOWN - ytdlp.timedelta(minutes=1)).isoformat()
    _update_after_failure(old).assert_called_once()
    _update_after_failure(None).assert_called_once()


_SIGNED_STDERR = 'WARNING: x\nERROR: unable to download https://objects.example.com/x?X-Amz-Signature=S\n'


def test_trimmed_error_redacts_a_signed_url():
    assert ytdlp.trimmed_error(_SIGNED_STDERR) == (
        'ERROR: unable to download https://objects.example.com/x?<redacted>')


def test_a_failed_update_stores_the_error_redacted(tmp_path):
    storage = FakeStorage(tmp_path / 'data')
    _fake_binary(ytdlp.runtime_path(storage), '2026.10.26')
    db = MagicMock()
    failed = subprocess.CompletedProcess(['yt-dlp', '-U'], 1, stdout='', stderr=_SIGNED_STDERR)
    with patch.object(ytdlp, 'run', return_value=failed), \
            patch.object(ytdlp, 'binary_version', return_value='2026.10.26'):
        result = ytdlp.update_binary(storage, db, ytdlp.runtime_path(storage))
    assert 'X-Amz-Signature' not in result['error']
    stored = [c.args[1] for c in db.set_setting.call_args_list if c.args[0] == 'youtube_ytdlp_last_error']
    assert stored and all('X-Amz-Signature' not in value for value in stored)


def test_update_tick_respects_gates(tmp_path):
    db = MagicMock()
    db.get_setting_bool.side_effect = lambda k, d=False: {'youtube_enabled': False}.get(k, d)
    with patch.object(ytdlp, 'update_binary') as upd:
        ytdlp.update_tick(db)
    upd.assert_not_called()


def test_update_tick_spawns_nothing_when_throttle_not_due(tmp_path):
    db = MagicMock()
    db.get_setting_bool.return_value = True
    db.get_setting.return_value = utc_now_iso()
    ytdlp._booted = True
    stub = MagicMock(storage=FakeStorage(tmp_path))
    with patch.dict('sys.modules', {'main_app': stub}), \
            patch.object(ytdlp.subprocess, 'run') as spawn, \
            patch.object(ytdlp, 'ensure_runtime_binary') as ensure:
        ytdlp.update_tick(db)
    spawn.assert_not_called()
    ensure.assert_not_called()


def test_status_spawns_at_most_once_for_the_baked_version(tmp_path):
    db = MagicMock()
    db.get_setting.return_value = '2026.10.26'
    with patch.object(ytdlp, 'binary_version', return_value='2026.10.20') as probe:
        first = ytdlp.status(db)
        second = ytdlp.status(db)
    assert first == second == {'bakedVersion': '2026.10.20', 'version': '2026.10.26'}
    assert probe.call_count == 1


def test_update_binary_records_version(tmp_path):
    storage = FakeStorage(tmp_path / 'data')
    _fake_binary(ytdlp.runtime_path(storage), '2026.10.26')
    db = MagicMock()
    done = subprocess.CompletedProcess(['yt-dlp', '-U'], 0, stdout='Updated yt-dlp to stable@2026.10.27\n', stderr='')
    with patch.object(ytdlp, 'run', return_value=done), \
            patch.object(ytdlp, 'binary_version', return_value='2026.10.27'):
        result = ytdlp.update_binary(storage, db)
    assert result == {'updated': True, 'version': '2026.10.27', 'error': None}
    db.set_setting.assert_any_call('youtube_ytdlp_version', '2026.10.27', is_default=False)


def test_ensure_leaves_no_temp_files(tmp_path):
    baked = tmp_path / 'baked' / 'yt-dlp'
    _fake_binary(baked, '2026.10.26')
    storage = FakeStorage(tmp_path / 'data')
    with patch.object(ytdlp, 'BAKED_PATH', str(baked)):
        ytdlp.ensure_runtime_binary(storage, MagicMock())
    assert [p.name for p in ytdlp.runtime_dir(storage).iterdir()] == ['yt-dlp']


def test_update_tick_swallows_errors_and_records(tmp_path):
    db = MagicMock()
    db.get_setting_bool.return_value = True
    stub = MagicMock(storage=FakeStorage(tmp_path))
    with patch.dict('sys.modules', {'main_app': stub}), \
            patch.object(ytdlp, 'ensure_runtime_binary', side_effect=PermissionError('denied')):
        ytdlp.update_tick(db)
    db.set_setting.assert_any_call('youtube_ytdlp_last_error', 'denied', is_default=False)


def test_baked_fallback_is_decided_once_per_process(tmp_path):
    baked = tmp_path / 'baked' / 'yt-dlp'
    _fake_binary(baked, '2026.10.26')
    storage = FakeStorage(tmp_path / 'data')
    runtime = ytdlp.runtime_path(storage)
    _fake_binary(runtime, '2026.10.26')
    db = MagicMock()
    with patch.object(ytdlp, 'BAKED_PATH', str(baked)), \
            patch.object(ytdlp, 'binary_version', side_effect=lambda p: None if str(p) == str(runtime) else '2026.10.26') as probe:
        ytdlp.ensure_runtime_binary(storage, db)
        probes, writes = probe.call_count, db.set_setting.call_count
        assert str(ytdlp.ensure_runtime_binary(storage, db)) == str(baked)
    assert probe.call_count == probes and db.set_setting.call_count == writes


def test_update_reports_a_failed_version_probe(tmp_path):
    storage = FakeStorage(tmp_path / 'data')
    _fake_binary(ytdlp.runtime_path(storage), '2026.10.26')
    db = MagicMock()
    done = subprocess.CompletedProcess(['yt-dlp', '-U'], 0, stdout='ok\n', stderr='')
    with patch.object(ytdlp, 'run', return_value=done), \
            patch.object(ytdlp, 'binary_version', side_effect=['2026.10.26', None]):
        result = ytdlp.update_binary(storage, db, ytdlp.runtime_path(storage))
    assert result['updated'] is False and result['error'] == 'version probe failed after update'


def test_second_concurrent_update_returns_without_running(tmp_path):
    db = MagicMock()
    db.get_setting.return_value = '2026.10.26'
    with patch.object(ytdlp, 'run') as run:
        assert ytdlp._update_lock.acquire(blocking=False)
        try:
            result = ytdlp.update_binary(FakeStorage(tmp_path), db)
        finally:
            ytdlp._update_lock.release()
    assert result == {'updated': False, 'version': '2026.10.26', 'error': 'update already running'}
    run.assert_not_called()


def _warnings(caplog):
    return [r for r in caplog.records if r.levelname == 'WARNING' and r.name == ytdlp.logger.name]




def test_failed_update_logs_one_redacted_warning(tmp_path, caplog):
    storage = FakeStorage(tmp_path / 'data')
    _fake_binary(ytdlp.runtime_path(storage), '2026.10.26')
    failed = subprocess.CompletedProcess(['yt-dlp', '-U'], 1, stdout='', stderr=_SIGNED_STDERR)
    with caplog.at_level('INFO', logger=ytdlp.logger.name), \
            patch.object(ytdlp, 'run', return_value=failed), \
            patch.object(ytdlp, 'binary_version', return_value='2026.10.26'):
        result = ytdlp.update_binary(storage, MagicMock(), ytdlp.runtime_path(storage))
    warnings = _warnings(caplog)
    assert len(warnings) == 1
    message = warnings[0].getMessage()
    assert result['error'] in message and '2026.10.26' in message and 'X-Amz-Signature' not in message


def test_failed_version_probe_logs_one_warning(tmp_path, caplog):
    storage = FakeStorage(tmp_path / 'data')
    _fake_binary(ytdlp.runtime_path(storage), '2026.10.26')
    done = subprocess.CompletedProcess(['yt-dlp', '-U'], 0, stdout='ok\n', stderr='')
    with caplog.at_level('INFO', logger=ytdlp.logger.name), \
            patch.object(ytdlp, 'run', return_value=done), \
            patch.object(ytdlp, 'binary_version', side_effect=['2026.10.26', None]):
        ytdlp.update_binary(storage, MagicMock(), ytdlp.runtime_path(storage))
    warnings = _warnings(caplog)
    assert len(warnings) == 1 and 'version probe failed after update' in warnings[0].getMessage()


def test_current_binary_logs_an_info_line(tmp_path, caplog):
    storage = FakeStorage(tmp_path / 'data')
    _fake_binary(ytdlp.runtime_path(storage), '2026.10.26')
    done = subprocess.CompletedProcess(['yt-dlp', '-U'], 0, stdout='yt-dlp is up to date\n', stderr='')
    with caplog.at_level('INFO', logger=ytdlp.logger.name), \
            patch.object(ytdlp, 'run', return_value=done), \
            patch.object(ytdlp, 'binary_version', return_value='2026.10.26'):
        result = ytdlp.update_binary(storage, MagicMock(), ytdlp.runtime_path(storage))
    assert result['updated'] is False
    assert [r.getMessage() for r in caplog.records if r.levelname == 'INFO'] == ['yt-dlp is current (2026.10.26)']
    assert not _warnings(caplog)


def test_real_update_logs_updated_not_current(tmp_path, caplog):
    storage = FakeStorage(tmp_path / 'data')
    _fake_binary(ytdlp.runtime_path(storage), '2026.10.26')
    done = subprocess.CompletedProcess(['yt-dlp', '-U'], 0, stdout='Updated yt-dlp to stable@2026.10.27\n', stderr='')
    with caplog.at_level('INFO', logger=ytdlp.logger.name), \
            patch.object(ytdlp, 'run', return_value=done), \
            patch.object(ytdlp, 'binary_version', side_effect=['2026.10.26', '2026.10.27']):
        ytdlp.update_binary(storage, MagicMock(), ytdlp.runtime_path(storage))
    messages = [r.getMessage() for r in caplog.records]
    assert messages == ['yt-dlp updated 2026.10.26 -> 2026.10.27']


def _baked_path_in_subprocess(env_value):
    env = {k: v for k, v in os.environ.items() if k != 'MINUSPOD_YTDLP_PATH'}
    if env_value is not None:
        env['MINUSPOD_YTDLP_PATH'] = env_value
    env['PYTHONPATH'] = str(Path(__file__).resolve().parents[2] / 'src')
    out = subprocess.run([sys.executable, '-c', 'from youtube import ytdlp; print(ytdlp.BAKED_PATH)'],
                         env=env, capture_output=True, text=True, timeout=60)
    return out.stdout.strip()


def test_baked_path_defaults_to_the_image_location():
    assert _baked_path_in_subprocess(None) == '/usr/local/bin/yt-dlp'
    assert _baked_path_in_subprocess('') == '/usr/local/bin/yt-dlp'


def test_baked_path_follows_minuspod_ytdlp_path():
    assert _baked_path_in_subprocess('/opt/example/yt-dlp') == '/opt/example/yt-dlp'


def test_warmup_populates_the_cache_with_one_probe():
    with patch.object(ytdlp, 'binary_version', return_value='2026.10.20') as probe:
        ytdlp.start_baked_version_warmup().join(5)
        assert ytdlp.baked_version() == '2026.10.20'
    assert probe.call_count == 1


def test_concurrent_callers_share_one_probe():
    started, release = threading.Event(), threading.Event()

    def slow(_path):
        started.set()
        release.wait(5)
        return '2026.10.20'

    results = []
    with patch.object(ytdlp, 'binary_version', side_effect=slow) as probe:
        warm = ytdlp.start_baked_version_warmup()
        assert started.wait(5)
        waiter = threading.Thread(target=lambda: results.append(ytdlp.baked_version()))
        waiter.start()
        release.set()
        warm.join(5)
        waiter.join(5)
    assert results == ['2026.10.20']
    assert probe.call_count == 1


def test_warmup_swallows_a_raising_probe(caplog):
    with patch.object(ytdlp, 'binary_version', side_effect=RuntimeError('boom')):
        ytdlp.start_baked_version_warmup().join(5)
    assert 'warm-up failed' in caplog.text


def test_warmup_with_a_failed_probe_leaves_status_working():
    db = MagicMock()
    db.get_setting.return_value = None
    with patch.object(ytdlp, 'binary_version', return_value=None) as probe:
        ytdlp.start_baked_version_warmup().join(5)
        assert ytdlp.status(db) == {'bakedVersion': None, 'version': None}
    assert probe.call_count == 1


def test_status_after_warmup_makes_no_subprocess_call():
    db = MagicMock()
    db.get_setting.return_value = None
    with patch.object(ytdlp, 'binary_version', return_value='2026.10.20'):
        ytdlp.warm_baked_version()
    with patch.object(subprocess, 'run') as run:
        assert ytdlp.status(db)['bakedVersion'] == '2026.10.20'
    run.assert_not_called()


def test_warmup_starts_one_thread_per_process():
    with patch.object(ytdlp, 'binary_version', return_value='2026.10.20') as probe:
        first = ytdlp.start_baked_version_warmup()
        second = ytdlp.start_baked_version_warmup()
        first.join(5)
    assert second is first
    assert probe.call_count == 1
