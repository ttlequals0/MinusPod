import server


def test_healthz_reports_version(make_dashboard, monkeypatch):
    monkeypatch.setattr(server, "VERSION", "1.2.3")
    r = make_dashboard().call("GET", "/healthz", cookie=None)
    assert r.status == 200
    assert r.json == {"status": "ok", "version": "1.2.3"}


def test_read_version_strips_file(tmp_path):
    f = tmp_path / "VERSION"
    f.write_text("0.1.0\n")
    assert server.read_version(f) == "0.1.0"


def test_read_version_falls_back_to_dev(tmp_path):
    assert server.read_version(tmp_path / "missing") == "dev"
    empty = tmp_path / "VERSION"
    empty.write_text("\n")
    assert server.read_version(empty) == "dev"


def test_shipped_version_file_is_read():
    assert server.VERSION != "dev"
