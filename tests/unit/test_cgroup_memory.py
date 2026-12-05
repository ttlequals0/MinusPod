"""Available memory honours the container cgroup limit."""
import pytest

from utils import gpu

GIB = 1024 ** 3
HOST_GB = 12.6


@pytest.fixture
def cg(tmp_path, monkeypatch):
    monkeypatch.setattr(gpu, '_CGROUP_ROOT', tmp_path / 'cgroup')
    monkeypatch.setattr(gpu, '_PROC_SELF_CGROUP', tmp_path / 'self_cgroup')
    (tmp_path / 'cgroup').mkdir()
    (tmp_path / 'self_cgroup').write_text('0::/\n')
    monkeypatch.setattr(gpu, '_host_available_memory_gb', lambda: HOST_GB)
    monkeypatch.setattr(gpu, '_cgroup_cap_logged', False)
    return tmp_path


def _v2(d, limit, current, inactive=None):
    d.mkdir(parents=True, exist_ok=True)
    (d / 'memory.max').write_text(f'{limit}\n')
    (d / 'memory.current').write_text(f'{current}\n')
    if inactive is not None:
        (d / 'memory.stat').write_text(f'anon 1\ninactive_file {inactive}\n')


def test_v2_limit_below_host(cg):
    _v2(cg / 'cgroup', 3221225472, 757989376)
    assert gpu.get_available_system_memory_gb() == pytest.approx(2.29, abs=0.01)


def test_v2_inactive_file_added_back(cg):
    _v2(cg / 'cgroup', 3 * GIB, GIB, inactive=GIB // 2)
    assert gpu.get_available_system_memory_gb() == pytest.approx(2.5)


def test_v2_max_uses_host(cg):
    _v2(cg / 'cgroup', 'max', 757989376)
    assert gpu.get_available_system_memory_gb() == HOST_GB


def test_v2_ancestor_limit_wins(cg):
    (cg / 'self_cgroup').write_text('0::/a/b\n')
    _v2(cg / 'cgroup' / 'a' / 'b', 'max', GIB)
    _v2(cg / 'cgroup' / 'a', 4 * GIB, GIB)
    assert gpu.get_available_system_memory_gb() == pytest.approx(3.0)


def test_v2_usage_above_limit_floors_at_zero(cg):
    _v2(cg / 'cgroup', GIB, 2 * GIB)
    assert gpu.get_available_system_memory_gb() == 0.0


def test_v1_limit(cg):
    v1 = cg / 'cgroup' / 'memory'
    v1.mkdir()
    (v1 / 'memory.limit_in_bytes').write_text(f'{3 * GIB}\n')
    (v1 / 'memory.usage_in_bytes').write_text(f'{GIB}\n')
    (v1 / 'memory.stat').write_text(f'total_inactive_file {GIB // 2}\n')
    assert gpu.get_available_system_memory_gb() == pytest.approx(2.5)


def test_v1_unlimited_sentinel(cg):
    v1 = cg / 'cgroup' / 'memory'
    v1.mkdir()
    (v1 / 'memory.limit_in_bytes').write_text('9223372036854771712\n')
    (v1 / 'memory.usage_in_bytes').write_text(f'{GIB}\n')
    assert gpu.get_available_system_memory_gb() == HOST_GB


def test_v1_limit_on_the_process_cgroup_path(cg):
    (cg / 'self_cgroup').write_text('5:cpu,memory:/docker/abc\n')
    leaf = cg / 'cgroup' / 'memory' / 'docker' / 'abc'
    leaf.mkdir(parents=True)
    (leaf / 'memory.limit_in_bytes').write_text(f'{2 * GIB}\n')
    (leaf / 'memory.usage_in_bytes').write_text(f'{GIB}\n')
    (cg / 'cgroup' / 'memory' / 'memory.limit_in_bytes').write_text('9223372036854771712\n')
    (cg / 'cgroup' / 'memory' / 'memory.usage_in_bytes').write_text(f'{GIB}\n')
    assert gpu.get_available_system_memory_gb() == pytest.approx(1.0)


def test_no_cgroup_files(cg):
    assert gpu._cgroup_available_bytes() is None
    assert gpu.get_available_system_memory_gb() == HOST_GB


def test_cap_logged_once(cg, caplog):
    _v2(cg / 'cgroup', 3 * GIB, GIB)
    with caplog.at_level('INFO', logger=gpu.logger.name):
        gpu.get_available_system_memory_gb()
        gpu.get_available_system_memory_gb()
    assert sum('Container memory limit' in r.message for r in caplog.records) == 1
