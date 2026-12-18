"""Shared byte-poller behind the model prefetch commands."""
import threading

from utils import download_progress


def test_tree_bytes_counts_partial_files_and_ignores_missing_dirs(tmp_path):
    (tmp_path / 'a').mkdir()
    (tmp_path / 'a' / 'x.incomplete').write_bytes(b'x' * 7)
    (tmp_path / 'y').write_bytes(b'y' * 3)
    assert download_progress.tree_bytes(tmp_path) == 10
    assert download_progress.tree_bytes(tmp_path / 'missing') == 0


def test_report_progress_starts_at_zero_then_caps_done_at_the_total(tmp_path):
    (tmp_path / 'f').write_bytes(b'x' * 50)
    seen = threading.Event()
    calls = []

    def on_progress(done, total):
        calls.append((done, total))
        if total:
            seen.set()

    with download_progress.report_progress(tmp_path, lambda: 20, on_progress, poll_seconds=0.01):
        assert seen.wait(5)
    assert calls[0] == (0, None)
    assert calls[-1] == (20, 20)


def test_report_progress_looks_the_total_up_once_and_reports_none_when_unknown(tmp_path):
    lookups = []
    ticks = threading.Event()
    calls = []

    def on_progress(done, total):
        calls.append(total)
        if len(calls) > 3:
            ticks.set()

    with download_progress.report_progress(tmp_path, lambda: lookups.append(1), on_progress, poll_seconds=0.01):
        assert ticks.wait(5)
    assert len(lookups) == 1 and set(calls) == {None}


def test_report_progress_without_a_callback_just_runs_the_body(tmp_path):
    with download_progress.report_progress(tmp_path, lambda: 1 / 0, None):
        pass
