import importlib.util
import urllib.error
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "build_media_security_packages.py"
spec = importlib.util.spec_from_file_location("build_media_security_packages", SCRIPT)
bmsp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bmsp)

URL = "https://example.com/a"
BAR = "=" * 36


def http_error(code, headers=None):
    return urllib.error.HTTPError(URL, code, "x", headers or {}, None)


def ok(data):
    response = MagicMock()
    response.__enter__.return_value.read.return_value = data
    return response


@pytest.fixture(autouse=True)
def no_sleep():
    with patch.object(bmsp.time, "sleep") as sleep:
        yield sleep


def opener(side_effect):
    return patch.object(bmsp.urllib.request, "urlopen", side_effect=side_effect)


@pytest.mark.parametrize("first", [
    http_error(403),
    http_error(503),
    urllib.error.URLError("reset"),
    ConnectionResetError("reset"),
])
def test_retries_transient_failure_then_succeeds(first, no_sleep):
    with opener([first, ok(b"data")]) as opened:
        assert bmsp.download(URL) == b"data"
    assert opened.call_count == 2
    no_sleep.assert_called_once_with(10)


@pytest.mark.parametrize("error, attempts, calls", [
    (http_error(404), 5, 1),
    (http_error(503), 3, 3),
])
def test_stops_without_further_retries(error, attempts, calls):
    with opener(error) as opened:
        with pytest.raises(RuntimeError, match=URL):
            bmsp.download(URL, attempts=attempts)
    assert opened.call_count == calls


@pytest.mark.parametrize("header, delay", [
    ("7", 7),
    ("100000", bmsp.RETRY_AFTER_CAP_SECONDS),
    ("Wed, 21 Oct 2026 07:28:00 GMT", 10),
    ("-5", 10),
])
def test_retry_after_header(header, delay, no_sleep):
    with opener([http_error(429, {"Retry-After": header}), ok(b"x")]):
        assert bmsp.download(URL) == b"x"
    no_sleep.assert_called_once_with(delay)


def test_linear_backoff_without_retry_after(no_sleep):
    with opener([http_error(503), http_error(503), ok(b"x")]):
        bmsp.download(URL)
    assert [call.args[0] for call in no_sleep.call_args_list] == [10, 20]


def section(number, name, result, body="output"):
    return f"{BAR} {number}/9 {BAR}\ntest:         {name}\nstart time:   00:00\nresult:       {result}\n{body}\n"


def make_tree(tmp_path, text):
    logs = tmp_path / "src" / "debian" / "build" / "deb" / "meson-logs"
    logs.mkdir(parents=True)
    (logs / "testlog.txt").write_text(text)
    return tmp_path / "src"


def test_failure_prints_failing_sections_and_still_fails(tmp_path, capsys):
    source = make_tree(tmp_path, (
        section(1, "glib:ok", "exit status 0", "passing-detail")
        + section(2, "glib:skipped", "exit status 77", "skipped-detail")
        + section(3, "glib:asyncqueue", "killed by signal 6 SIGABRT", "assertion failed here")
        + section(4, "glib:ok2", "exit status 0", "passing-detail-2")
    ))
    with pytest.raises(Exception):
        bmsp.run(["sh", "-c", "echo build-output; exit 3"], cwd=source, log=tmp_path / "pkg.log", test_logs=source / "debian")
    out = capsys.readouterr().out
    assert "build-output" in out
    assert "assertion failed here" in out
    assert "glib:asyncqueue" in out
    assert "passing-detail" not in out
    assert "skipped-detail" not in out


def test_unparseable_log_falls_back_to_tail(tmp_path, capsys):
    lines = [f"line {number}" for number in range(bmsp.TEST_LOG_TAIL_LINES + 50)]
    source = make_tree(tmp_path, "\n".join(lines) + "\n")
    with pytest.raises(Exception):
        bmsp.run(["sh", "-c", "exit 1"], cwd=source, log=tmp_path / "pkg.log", test_logs=source / "debian")
    out = capsys.readouterr().out
    assert f"line {len(lines) - 1}" in out
    assert "line 49\n" not in out
    assert "line 50\n" in out


def test_no_testlog_still_fails_with_original_error(tmp_path, capsys):
    source = tmp_path / "src"
    (source / "debian").mkdir(parents=True)
    with pytest.raises(bmsp.subprocess.CalledProcessError) as raised:
        bmsp.run(["sh", "-c", "echo only-build-output; exit 7"], cwd=source, log=tmp_path / "pkg.log", test_logs=source / "debian")
    assert raised.value.returncode == 7
    out = capsys.readouterr().out
    assert "only-build-output" in out
    assert "testlog" not in out


def test_success_prints_no_testlog(tmp_path, capsys):
    source = make_tree(tmp_path, section(1, "glib:ok", "exit status 0", "passing-detail"))
    bmsp.run(["sh", "-c", "exit 0"], cwd=source, log=tmp_path / "pkg.log", test_logs=source / "debian")
    assert "passing-detail" not in capsys.readouterr().out


def test_non_build_command_failure_prints_no_testlog(tmp_path, capsys):
    source = make_tree(tmp_path, section(1, "glib:bad", "exit status 1", "failing-detail"))
    with pytest.raises(bmsp.subprocess.CalledProcessError):
        bmsp.run(["sh", "-c", "echo plain; exit 2"], cwd=source, log=tmp_path / "pkg.log")
    out = capsys.readouterr().out
    assert "plain" in out
    assert "failing-detail" not in out
