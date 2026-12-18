"""pid_stat reads /proc where mounted and psutil elsewhere, never mixing the two."""
import os
import types

import pytest

from utils import process_info


class _FakeProcess:
    def __init__(self, pid):
        if pid == 404:
            raise _FakePsutil.NoSuchProcess()
        self.pid = pid

    def create_time(self):
        return 1700000000.5

    def status(self):
        return 'zombie' if self.pid == 666 else 'running'


class _FakePsutil(types.SimpleNamespace):
    class Error(Exception):
        pass

    class NoSuchProcess(Error):
        pass


def _fake_psutil():
    return _FakePsutil(Process=_FakeProcess, Error=_FakePsutil.Error, STATUS_ZOMBIE='zombie')


@pytest.fixture
def no_proc(monkeypatch, tmp_path):
    monkeypatch.setattr(process_info, '_PROC_ROOT', str(tmp_path / 'noproc'))


@pytest.mark.skipif(not os.path.exists('/proc/self/stat'), reason='needs /proc')
def test_proc_source_matches_the_stat_file():
    start, state = process_info.pid_stat(os.getpid())
    fields = open(f'/proc/{os.getpid()}/stat').read().rpartition(')')[2].split()
    assert (start, state) == (float(fields[19]), fields[0])


def test_proc_source_is_used_even_when_psutil_is_importable(monkeypatch, tmp_path):
    (tmp_path / 'self').mkdir()
    (tmp_path / 'self' / 'stat').write_text('1 (x) S ' + ' '.join(['0'] * 30))
    (tmp_path / '7').mkdir()
    (tmp_path / '7' / 'stat').write_text('7 (a b) Z ' + ' '.join(str(i) for i in range(30)))
    monkeypatch.setattr(process_info, '_PROC_ROOT', str(tmp_path))
    monkeypatch.setattr(process_info, 'psutil', _fake_psutil())
    assert process_info.pid_stat(7) == (18.0, 'Z')
    assert process_info.pid_stat(8) is None


def test_psutil_fallback_when_proc_is_missing(monkeypatch, no_proc):
    monkeypatch.setattr(process_info, 'psutil', _fake_psutil())
    assert process_info.pid_stat(5) == (1700000000.5, 'S')
    assert process_info.pid_stat(666) == (1700000000.5, 'Z')
    assert process_info.pid_stat(404) is None


def test_none_without_proc_or_psutil(monkeypatch, no_proc):
    monkeypatch.setattr(process_info, 'psutil', None)
    assert process_info.pid_stat(os.getpid()) is None


def test_live_owner_with_same_source_start_is_not_declared_dead(monkeypatch, no_proc):
    import processing_queue
    monkeypatch.setattr(process_info, 'psutil', _fake_psutil())
    # Same source on both sides: an equal start time is a live owner.
    assert processing_queue._pid_start_time(5) == 1700000000.5
    assert processing_queue.ProcessingQueue._owner_proven_dead(os.getpid(), 1700000000.5) is False
