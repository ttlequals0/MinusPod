import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
VIEWS = ROOT / "static" / "js" / "views"


@pytest.fixture
def mock(monkeypatch):
    spec = importlib.util.spec_from_file_location("dev_mock", ROOT / "scripts" / "dev_mock.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    monkeypatch.setitem(mod.STATE, "mode", "normal")
    return mod


def culvert_health(mod):
    return mod.respond_culvert("GET", "/admin/v1/health", {})


def test_mock_health_has_instances_total(mock):
    assert culvert_health(mock)["instancesTotal"] == 412


def test_mock_legacy_mode_omits_instances_total(mock, monkeypatch):
    monkeypatch.setitem(mock.STATE, "mode", "legacy")
    assert "instancesTotal" not in culvert_health(mock)


def test_mock_empty_mode_zeroes_instances_total(mock):
    data = mock.emptied("culvert", "/admin/v1/health", culvert_health(mock))
    assert data["instancesTotal"] == 0


def test_mock_adsieve_stats_have_user_counts(mock):
    stats = mock.respond_adsieve("GET", "/v1/stats", {}, {})
    assert isinstance(stats["active_users"], int) and isinstance(stats["contributors"], int)


def read(name):
    return (VIEWS / name).read_text()


def test_views_show_the_new_stats():
    overview, adsieve, culvert = read("overview.js"), read("adsieve.js"), read("culvert.js")
    for src in (overview, adsieve):
        assert "stat('Users'" in src and "stat('Contributors'" in src and "active_users" in src
    assert "instancesTotal" in overview
    assert culvert.count("stat('Instances registered'") == 2 and culvert.count("instancesTotal") == 2


def test_tabbed_page_does_not_append_a_null_lead():
    src = (ROOT / "static" / "js" / "ui.js").read_text()
    assert "...(lead ? [lead] : [])" in src


def test_adsieve_totals_are_cached_and_hidden_when_not_configured():
    src = read("adsieve.js")
    assert "STATS_TTL_MS" in src and "statsCache" in src
    assert "'not_configured'" in src and "totals.hidden" in src


def test_culvert_card_shows_instances_without_metrics():
    src = read("overview.js")
    assert src.count("stat('Instances registered'") == 1 and "statGrid([instances])" in src

