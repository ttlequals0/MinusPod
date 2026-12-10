"""A selection of any size is cleaned in consecutive runs of 50 by one background worker."""
from tests.app_bootstrap import bootstrap
bootstrap('pattern_cleanup_selection_test_')

import json
import os
import sys
import threading
import time
from pathlib import Path
from unittest.mock import patch

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..', 'src'))

import pattern_cleanup  # noqa: E402
from pattern_cleanup import SELECTION_STATE_FILENAME, selection_view, start_selection_run  # noqa: E402
from tests.unit.test_pattern_cleanup_service import ORIGINAL_ROUTE  # noqa: E402


@pytest.fixture(autouse=True)
def route(temp_db):
    with patch.object(pattern_cleanup, 'resolve_route', return_value=ORIGINAL_ROUTE), \
            patch.object(pattern_cleanup, 'ensure_cleanup_supported', return_value=ORIGINAL_ROUTE), \
            patch.object(pattern_cleanup, 'llm_disabled', return_value=False):
        yield


class Batches:
    """Stands in for the run body: records each batch and finishes its run row."""

    def __init__(self, db, outcomes=None, gate=None):
        self.db, self.seen, self.outcomes, self.gate = db, [], outcomes or {}, gate

    def __call__(self, db, run_id, started_at, *, force, trigger, original_route=None, pattern_ids=None):
        self.seen.append(list(pattern_ids))
        if self.gate and len(self.seen) == 2:
            self.gate['entered'].set()
            self.gate['release'].wait(10)
        status = self.outcomes.get(len(self.seen), 'completed')
        db.finish_cleanup_run(run_id, status=status, reviewed=len(pattern_ids), suggested=0, skipped=0,
                              error='boom' if status == 'failed' else None)
        return {'status': status, 'reviewed': len(pattern_ids), 'error': 'boom' if status == 'failed' else None}


def _wait(db, until=lambda v: v['state'] != 'running'):
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        view = selection_view(db)
        if view and until(view):
            return view
        time.sleep(0.02)
    raise AssertionError(selection_view(db))


@pytest.mark.parametrize('count,sizes', [(51, [50, 1]), (120, [50, 50, 20]), (50, [50])])
def test_a_selection_runs_in_consecutive_batches_of_fifty(temp_db, count, sizes):
    fake = Batches(temp_db)
    ids = list(range(1, count + 1))
    with patch.object(pattern_cleanup, '_execute_run', fake):
        started = start_selection_run(temp_db, ids)
        view = _wait(temp_db)
    assert [len(batch) for batch in fake.seen] == sizes
    assert [i for batch in fake.seen for i in batch] == ids
    assert started['totalBatches'] == len(sizes) and started['runIds'] == [started['runIds'][0]]
    assert (view['state'], view['reason'], view['batchesDone'], view['patternsDone']) == (
        'finished', None, len(sizes), count)
    assert view['totalPatterns'] == count and len(view['runIds']) == len(sizes)
    runs = temp_db.get_cleanup_runs(limit=10)
    assert {r['trigger'] for r in runs} == {'manual'} and len(runs) == len(sizes)


def test_a_failed_batch_stops_the_rest_and_keeps_what_was_cleaned(temp_db):
    fake = Batches(temp_db, outcomes={2: 'failed'})
    with patch.object(pattern_cleanup, '_execute_run', fake):
        start_selection_run(temp_db, list(range(1, 121)))
        view = _wait(temp_db)
    assert len(fake.seen) == 2
    assert (view['state'], view['reason'], view['error']) == ('stopped', 'run_failed', 'boom')
    assert (view['batchesDone'], view['currentBatch'], view['patternsDone']) == (2, 2, 100)
    assert len(view['runIds']) == 2


def test_progress_is_readable_at_each_stage_and_counts_the_running_batch(temp_db):
    gate = {'entered': threading.Event(), 'release': threading.Event()}
    fake = Batches(temp_db, gate=gate)
    with patch.object(pattern_cleanup, '_execute_run', fake):
        started = start_selection_run(temp_db, list(range(1, 121)))
        assert (started['state'], started['currentBatch'], started['batchesDone']) == ('running', 1, 0)
        assert gate['entered'].wait(10)
        for pid in range(1, 8):
            temp_db.record_cleanup_check(
                temp_db.get_cleanup_runs(limit=1)[0]['id'],
                {'id': pid, 'scope': 'podcast', 'podcast_id': 'x'}, model_status='completed')
        mid = selection_view(temp_db)
        assert (mid['state'], mid['currentBatch'], mid['batchesDone'], mid['totalBatches']) == ('running', 2, 1, 3)
        assert mid['patternsDone'] == 57 and mid['totalPatterns'] == 120
        assert mid['currentRunId'] == temp_db.get_cleanup_runs(limit=1)[0]['id']
        assert pattern_cleanup.is_selection_running(temp_db)
        gate['release'].set()
        done = _wait(temp_db)
    assert (done['state'], done['batchesDone'], done['patternsDone'], done['finishedAt'] is not None) == (
        'finished', 3, 120, True)
    # The worker writes the finished state before it releases the selection lock.
    deadline = time.monotonic() + 10
    while pattern_cleanup.is_selection_running(temp_db) and time.monotonic() < deadline:
        time.sleep(0.02)
    assert not pattern_cleanup.is_selection_running(temp_db)


def test_a_run_holding_the_lock_between_batches_makes_the_selection_wait(temp_db):
    fake = Batches(temp_db)
    real = pattern_cleanup._begin_run
    refusals = {'left': 3}

    def busy_then_free(db, force, trigger):
        if refusals['left'] and fake.seen:
            refusals['left'] -= 1
            return None
        return real(db, force, trigger)
    with patch.object(pattern_cleanup, '_execute_run', fake), \
            patch.object(pattern_cleanup, '_begin_run', busy_then_free), \
            patch.object(pattern_cleanup, 'SELECTION_LOCK_POLL_SECONDS', 0.0):
        start_selection_run(temp_db, list(range(1, 61)))
        view = _wait(temp_db)
    assert refusals['left'] == 0 and view['state'] == 'finished' and len(fake.seen) == 2


def test_the_wait_for_the_lock_is_bounded(temp_db):
    fake = Batches(temp_db)
    real = pattern_cleanup._begin_run
    with patch.object(pattern_cleanup, '_execute_run', fake), \
            patch.object(pattern_cleanup, '_begin_run',
                         lambda db, force, trigger: None if fake.seen else real(db, force, trigger)), \
            patch.object(pattern_cleanup, 'SELECTION_LOCK_WAIT_SECONDS', 0.0):
        start_selection_run(temp_db, list(range(1, 61)))
        view = _wait(temp_db)
    assert (view['state'], view['reason'], view['batchesDone'], view['patternsDone']) == (
        'stopped', 'lock_timeout', 1, 50)
    assert len(fake.seen) == 1


def test_a_run_in_progress_refuses_the_selection(temp_db):
    with pattern_cleanup._lock_gate(temp_db):
        fd = pattern_cleanup._try_run_lock(temp_db)
    try:
        with patch.object(pattern_cleanup, '_execute_run') as run:
            assert start_selection_run(temp_db, list(range(1, 61))) is None
        run.assert_not_called()
        assert not pattern_cleanup.is_selection_running(temp_db)
    finally:
        fd.close()


def test_a_second_selection_is_refused_while_one_runs(temp_db):
    gate = {'entered': threading.Event(), 'release': threading.Event()}
    fake = Batches(temp_db, gate=gate)
    with patch.object(pattern_cleanup, '_execute_run', fake):
        start_selection_run(temp_db, list(range(1, 61)))
        assert gate['entered'].wait(10)
        assert start_selection_run(temp_db, list(range(1, 61))) is None
        gate['release'].set()
        _wait(temp_db)


def test_a_restart_mid_selection_reports_stopped_and_resumes_nothing(temp_db):
    path = Path(temp_db.data_dir) / SELECTION_STATE_FILENAME
    path.write_text(json.dumps({
        'state': 'running', 'reason': None, 'error': None, 'totalPatterns': 120, 'patternsDone': 50,
        'totalBatches': 3, 'batchesDone': 1, 'currentBatch': 2, 'currentRunId': 7, 'runIds': [6, 7],
        'startedAt': '2026-01-01T00:00:00Z', 'finishedAt': None}))
    with patch.object(pattern_cleanup, '_execute_run') as run:
        view = selection_view(temp_db)
    assert (view['state'], view['reason'], view['batchesDone'], view['patternsDone']) == (
        'stopped', 'interrupted', 1, 50)
    assert view['finishedAt'] is not None and json.loads(path.read_text())['state'] == 'stopped'
    run.assert_not_called()


def test_the_weekly_summary_never_shows_a_selection(temp_db):
    fake = Batches(temp_db)
    with patch.object(pattern_cleanup, '_execute_run', fake):
        start_selection_run(temp_db, list(range(1, 61)))
        _wait(temp_db)
    assert temp_db.get_cleanup_runs(limit=1, triggers=pattern_cleanup.SCHEDULED_TRIGGERS)[0]['trigger'] == 'manual'


def _running_state(**overrides):
    return {'state': 'running', 'reason': None, 'error': None, 'totalPatterns': 120, 'patternsDone': 50,
            'totalBatches': 3, 'batchesDone': 1, 'currentBatch': 2, 'currentRunId': 7, 'runIds': [6, 7],
            'startedAt': '2026-01-01T00:00:00Z', 'finishedAt': None, **overrides}


def test_a_worker_finishing_between_the_read_and_the_lock_check_keeps_its_end_state(temp_db):
    path = Path(temp_db.data_dir) / SELECTION_STATE_FILENAME
    path.write_text(json.dumps(_running_state()))
    real = pattern_cleanup._selection_lock

    def worker_finishes_first(db):
        pattern_cleanup._write_selection(db, _running_state(state='finished', batchesDone=3, patternsDone=120))
        return real(db)
    with patch.object(pattern_cleanup, '_selection_lock', worker_finishes_first):
        view = selection_view(temp_db)
    assert (view['state'], view['reason']) == ('finished', None)
    assert json.loads(path.read_text())['state'] == 'finished'


def test_two_interleaved_state_writes_both_land(temp_db):
    real_replace = os.replace
    nested = []

    def replace_after_a_second_write(src, dst):
        if not nested:
            nested.append(1)
            pattern_cleanup._write_selection(temp_db, _running_state(batchesDone=2))
        return real_replace(src, dst)
    with patch.object(pattern_cleanup.os, 'replace', replace_after_a_second_write):
        pattern_cleanup._write_selection(temp_db, _running_state(batchesDone=1))
    stored = json.loads((Path(temp_db.data_dir) / SELECTION_STATE_FILENAME).read_text())
    assert stored['batchesDone'] == 1
    assert [p.name for p in Path(temp_db.data_dir).glob('.pattern_cleanup.selection.json.*.tmp')] == []


def test_a_failed_status_rewrite_never_breaks_the_status_read(temp_db):
    path = Path(temp_db.data_dir) / SELECTION_STATE_FILENAME
    path.write_text(json.dumps(_running_state()))
    with patch.object(pattern_cleanup, '_write_selection', side_effect=FileNotFoundError('gone')):
        view = selection_view(temp_db)
    assert (view['state'], view['reason']) == ('stopped', 'interrupted')
