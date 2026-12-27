"""Hard timeout enforcement from outside the pipeline thread: child kill, then force-release after the grace."""
import logging
import os
import subprocess
import sys
import threading
import time
from contextlib import nullcontext
from unittest.mock import patch

import pytest

from tests.app_bootstrap import bootstrap

bootstrap('hard_timeout_enforcer_')

import processing_timeouts
import run_context
from api import get_status_service
from cancel import ProcessingCancelled, ProcessingOwnershipLost, _check_cancel, request_cancellation
from main_app import background, hard_timeout, processing
from main_app.pipeline import finalize
from processing_queue import ProcessingQueue
from utils import subprocess_registry
from utils.episode_paths import episode_relative_path
from whisper_pool import WhisperPool

SLUG = 'enforcer-feed'
OTHER = 'ep-other'
EPISODE_ID = 'aa11bb22cc33'
MESSAGE = 'Processing stopped at the hard timeout of 1s'
WAIT = 10


def _pool(max_episodes=2, enabled=False):
    state = {'enabled': enabled, 'backend': 'openai-api', 'max_requests': 4, 'max_episodes': max_episodes}
    return WhisperPool(lambda: dict(state))


@pytest.fixture
def db():
    handle = processing.db
    if handle.get_podcast_by_slug(SLUG):
        handle.delete_podcast(SLUG)
    handle.create_podcast(SLUG, 'https://example.com/feed.xml', 'Enforcer')
    ProcessingQueue().clear_all()
    yield handle
    for job in get_status_service().get_status().jobs:  # the stand-in bodies never complete their jobs
        if job.slug == SLUG:
            get_status_service().clear_if_matches(job.slug, job.episode_id)
    ProcessingQueue().clear_all()
    handle.delete_podcast(SLUG)
    handle.get_connection().execute("DELETE FROM auto_process_queue")
    handle.get_connection().commit()


@pytest.fixture
def short(monkeypatch):
    """Hard timeout 1 s and grace 0.4 s."""
    monkeypatch.setattr(processing_timeouts, 'get_hard_timeout', lambda: 1)
    monkeypatch.setattr(hard_timeout, 'HARD_TIMEOUT_GRACE_SECONDS', 0.4)
    monkeypatch.setattr(processing, 'get_pool', _pool)
    hard_timeout.reset()
    yield
    hard_timeout.reset()


@pytest.fixture
def children():
    procs = []
    yield procs
    for proc in procs:
        if proc.poll() is None:
            proc.kill()
        proc.wait(timeout=WAIT)


def _sleeper(run_id, children):
    """A tracked sleep child owned by run_id (None means untagged)."""
    proc = subprocess.Popen(['sleep', '60'])
    subprocess_registry.register(proc, run_id=run_id)
    children.append(proc)
    return proc


class TestTerminateRun:
    def test_kills_only_that_runs_children(self, children):
        mine = _sleeper('run-a', children)
        other = _sleeper('run-b', children)
        untagged = _sleeper(None, children)
        try:
            killed = subprocess_registry.terminate_run('run-a', timeout=2.0)
            assert killed == 1
            assert mine.wait(timeout=WAIT) is not None
            assert other.poll() is None
            assert untagged.poll() is None
        finally:
            for proc in (mine, other, untagged):
                subprocess_registry.unregister(proc)

    def test_escalates_to_sigkill_for_a_child_that_ignores_sigterm(self, children):
        proc = subprocess.Popen([sys.executable, '-c',
                                 'import signal,time;signal.signal(signal.SIGTERM,signal.SIG_IGN);'
                                 'print("ready",flush=True);time.sleep(60)'],
                                stdout=subprocess.PIPE)
        children.append(proc)
        assert proc.stdout.readline().strip() == b'ready'
        subprocess_registry.register(proc, run_id='run-stubborn')
        try:
            subprocess_registry.terminate_run('run-stubborn', timeout=0.3)
            assert proc.wait(timeout=WAIT) == -9
        finally:
            subprocess_registry.unregister(proc)

    def test_tracked_run_tags_the_current_run(self):
        seen = []
        real_register = subprocess_registry.register
        with patch.object(subprocess_registry, 'register',
                          side_effect=lambda proc, run_id=None: (seen.append(run_id), real_register(proc, run_id=run_id))), \
                patch.object(run_context, 'current_run_id', return_value='run-tag'):
            subprocess_registry.tracked_run(['true'])
            with subprocess_registry.tracked_popen(['true']) as proc:
                proc.wait()
        assert seen == ['run-tag', 'run-tag']

    def test_tracked_children_outside_a_run_are_untagged(self):
        seen = []
        real_register = subprocess_registry.register
        with patch.object(subprocess_registry, 'register',
                          side_effect=lambda proc, run_id=None: (seen.append(run_id), real_register(proc, run_id=run_id))):
            subprocess_registry.tracked_run(['true'])
        assert seen == [None]

    @pytest.mark.helper_spawn
    def test_the_transcription_helper_is_never_tagged(self):
        from transcriber.helper import HelperClient
        seen = []
        real_register = subprocess_registry.register
        client = HelperClient(command=['sleep', '60'])
        with patch.object(subprocess_registry, 'register',
                          side_effect=lambda proc, run_id=None: (seen.append(run_id), real_register(proc, run_id=run_id))), \
                patch.object(run_context, 'current_run_id', return_value='run-x'):
            proc = client._spawn()
        try:
            assert seen == [None]
            assert subprocess_registry.terminate_run('run-x', timeout=0.2) == 0
            assert proc.poll() is None
        finally:
            subprocess_registry.unregister(proc)
            proc.kill()
            proc.wait(timeout=WAIT)


class _Blocker:
    """A process_episode stand-in that blocks until released and records how it stopped."""

    def __init__(self):
        self.entered = threading.Event()
        self.release = threading.Event()
        self.outcome = []
        self.finished = threading.Event()
        self.checks = []

    def stuck(self, *args, **kwargs):
        self.entered.set()
        self.block_here()

    def block_here(self):
        self.release.wait(timeout=60)
        self.after_release()

    def after_release(self):
        try:
            _check_cancel(None, SLUG, EPISODE_ID)
        except BaseException as exc:
            self.outcome.append(type(exc))
            raise


def _start(db, episode_id, body, monkeypatch):
    monkeypatch.setattr(processing, 'process_episode', body)
    monkeypatch.setattr(processing, 'pattern_catalog_scope', lambda: nullcontext())
    monkeypatch.setattr(finalize, '_start_run_log', lambda *a, **k: None)
    monkeypatch.setattr(finalize, '_end_run_log', lambda *a, **k: None)
    db.upsert_episode(SLUG, episode_id, title='E', original_url='https://example.com/e.mp3',
                      status='processing')
    return processing.start_background_processing(
        SLUG, episode_id, 'https://example.com/e.mp3', 'E', 'Enforcer', None, None)


def _row(run_id):
    return ProcessingQueue()._database().get_connection().execute(
        "SELECT state FROM processing_runs WHERE run_id = ?", (run_id,)).fetchone()['state']


def _wait_until(predicate, what):
    deadline = time.monotonic() + WAIT
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.02)
    raise AssertionError(f'timed out waiting for {what}')


def _age_run(run_id, seconds):
    ctx = run_context.find_run(run_id)
    ctx.started_at = time.monotonic() - seconds


@pytest.fixture
def blocker(monkeypatch):
    holder = _Blocker()
    yield holder
    holder.release.set()


def _wait_gone(run_id):
    _wait_until(lambda: run_context.find_run(run_id) is None, 'the thread to exit')


class TestEnforcer:
    def test_a_run_under_the_limit_is_left_alone(self, db, short, blocker, monkeypatch, children):
        assert _start(db, EPISODE_ID, blocker.stuck, monkeypatch) == (True, 'started')
        assert blocker.entered.wait(WAIT)
        run_id = ProcessingQueue().active_run_id(SLUG, EPISODE_ID)
        child = _sleeper(run_id, children)
        try:
            assert hard_timeout.enforce_hard_timeouts() == 0
            assert child.poll() is None
            assert _row(run_id) == 'running'
        finally:
            subprocess_registry.unregister(child)
            blocker.release.set()
            _wait_gone(run_id)

    def test_a_run_owned_by_another_process_is_ignored(self, db, short, children):
        queue = ProcessingQueue()
        podcast_id = db.get_podcast_by_slug(SLUG)['id']
        conn = db.get_connection()
        conn.execute(
            "INSERT INTO processing_runs (run_id, podcast_id, episode_id, owner_pid, owner_pid_start, state, "
            "started_at) VALUES ('foreignrun', ?, ?, ?, 1, 'running', '2000-01-01T00:00:00Z')",
            (podcast_id, EPISODE_ID, os.getpid() + 100000))
        conn.commit()
        child = subprocess.Popen(['sleep', '60'])
        children.append(child)
        subprocess_registry.register(child, run_id='foreignrun')
        try:
            assert hard_timeout.enforce_hard_timeouts() == 0
            assert child.poll() is None
            assert _row('foreignrun') == 'running'
        finally:
            subprocess_registry.unregister(child)
            conn.execute("DELETE FROM processing_runs WHERE run_id = 'foreignrun'")
            conn.commit()
            assert queue.slot_count() == 0

    def test_kills_the_runs_child_and_the_run_then_fails_through_layer_one(
            self, db, short, monkeypatch, children):
        entered = threading.Event()
        outcome = []

        def body(*args, **kwargs):
            run_id = run_context.current().run_id
            child = _sleeper(run_id, children)
            entered.set()
            try:
                child.wait(timeout=60)
            finally:
                subprocess_registry.unregister(child)
            outcome.append(child.returncode)
            _check_cancel(None, SLUG, EPISODE_ID, run_id)

        assert _start(db, EPISODE_ID, body, monkeypatch) == (True, 'started')
        assert entered.wait(WAIT)
        run_id = ProcessingQueue().active_run_id(SLUG, EPISODE_ID)
        _age_run(run_id, 1.2)
        assert hard_timeout.enforce_hard_timeouts() == 0
        _wait_gone(run_id)
        episode = db.get_episode(SLUG, EPISODE_ID)
        assert outcome and outcome[0] < 0
        assert episode['status'] == 'failed'
        assert episode['retry_count'] == 1
        assert episode['error_message'] == MESSAGE
        assert _row(run_id) == 'finished'

    def test_force_releases_a_blocked_thread_after_the_grace(
            self, db, short, blocker, monkeypatch, caplog):
        assert _start(db, EPISODE_ID, blocker.stuck, monkeypatch) == (True, 'started')
        assert blocker.entered.wait(WAIT)
        run_id = ProcessingQueue().active_run_id(SLUG, EPISODE_ID)
        db.upsert_episode(SLUG, EPISODE_ID, retry_count=0)

        _age_run(run_id, 1.2)
        assert hard_timeout.enforce_hard_timeouts() == 0
        assert _row(run_id) == 'running'

        _age_run(run_id, 2.0)
        with caplog.at_level(logging.ERROR):
            assert hard_timeout.enforce_hard_timeouts() == 1

        assert _row(run_id) == 'interrupted'
        episode = db.get_episode(SLUG, EPISODE_ID)
        assert (episode['status'], episode['retry_count'], episode['error_message']) == ('failed', 1, MESSAGE)
        assert ProcessingQueue().slot_count() == 0
        errors = [r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR]
        assert len(errors) == 1
        assert f'{SLUG}:{EPISODE_ID}' in errors[0]
        assert 'block_here' in errors[0]
        assert 'run age' in errors[0]

        # the freed slot admits another episode
        assert _start(db, OTHER, lambda *a, **k: None, monkeypatch) == (True, 'started')

    def test_acts_once_per_run(self, db, short, blocker, monkeypatch, children):
        assert _start(db, EPISODE_ID, blocker.stuck, monkeypatch) == (True, 'started')
        assert blocker.entered.wait(WAIT)
        run_id = ProcessingQueue().active_run_id(SLUG, EPISODE_ID)
        child = _sleeper(run_id, children)
        kills = []
        real = subprocess_registry.terminate_run
        _age_run(run_id, 1.2)
        with patch.object(subprocess_registry, 'terminate_run',
                          side_effect=lambda rid, **k: (kills.append(rid), real(rid, **k))[1]):
            hard_timeout.enforce_hard_timeouts()
            hard_timeout.enforce_hard_timeouts()
            assert kills == [run_id]
            _age_run(run_id, 2.0)
            assert hard_timeout.enforce_hard_timeouts() == 1
            assert hard_timeout.enforce_hard_timeouts() == 0
            assert kills == [run_id]
        assert child.wait(timeout=WAIT) is not None
        subprocess_registry.unregister(child)
        rows = db.get_connection().execute(
            "SELECT COUNT(*) FROM processing_history WHERE podcast_slug = ? AND status = 'failed'",
            (SLUG,)).fetchone()[0]
        assert rows == 1

    def test_the_orphan_is_inert_when_released(self, db, short, blocker, monkeypatch):
        assert _start(db, EPISODE_ID, blocker.stuck, monkeypatch) == (True, 'started')
        assert blocker.entered.wait(WAIT)
        run_id = ProcessingQueue().active_run_id(SLUG, EPISODE_ID)
        _age_run(run_id, 2.0)
        assert hard_timeout.enforce_hard_timeouts() == 1
        orphan = run_context.find_run(run_id).thread

        # while the orphan lives its episode may not be restarted
        assert processing.start_background_processing(
            SLUG, EPISODE_ID, 'https://example.com/e.mp3', 'E', 'Enforcer', None, None
        ) == (False, 'already_processing')

        before = db.get_episode(SLUG, EPISODE_ID)
        newer = processing.storage.get_episode_path(SLUG, EPISODE_ID, version=3)
        newer.parent.mkdir(parents=True, exist_ok=True)
        newer.write_bytes(b'a newer run wrote this')

        blocker.release.set()
        orphan.join(timeout=WAIT)
        assert not orphan.is_alive()

        assert blocker.outcome == [ProcessingOwnershipLost]
        after = db.get_episode(SLUG, EPISODE_ID)
        for field in ('status', 'retry_count', 'error_message', 'processed_file', 'processed_version'):
            assert after[field] == before[field]
        assert newer.read_bytes() == b'a newer run wrote this'
        assert _row(run_id) == 'interrupted'

        # the orphan has exited, so the episode may run again
        assert not hard_timeout.has_live_orphan(SLUG, EPISODE_ID)
        assert _start(db, EPISODE_ID, lambda *a, **k: None, monkeypatch) == (True, 'started')

    def test_the_orphan_does_not_restore_old_markers_over_a_newer_run(self, db, short, monkeypatch):
        """The real orchestrator's failure path restores pre-run markers; an orphan must skip it."""
        old = [{'start': 1.0, 'end': 2.0, 'was_cut': True, 'reason': 'old'}]
        newer = [{'start': 5.0, 'end': 6.0, 'was_cut': True, 'reason': 'newer run'}]
        db.upsert_episode(SLUG, EPISODE_ID, title='E', original_url='https://example.com/e.mp3',
                          status='processing')
        processing.storage.save_combined_ads(SLUG, EPISODE_ID, old)
        assert db.get_episode(SLUG, EPISODE_ID)['ad_markers_json']
        entered, release, outcome = threading.Event(), threading.Event(), []

        def stuck(*args, **kwargs):
            entered.set()
            release.wait(timeout=60)
            try:
                _check_cancel(None, SLUG, EPISODE_ID)
            except BaseException as exc:
                outcome.append(type(exc))
                raise

        monkeypatch.setattr(processing, 'get_available_memory_gb', stuck)
        monkeypatch.setattr(processing, 'pattern_catalog_scope', lambda: nullcontext())
        monkeypatch.setattr(finalize, '_start_run_log', lambda *a, **k: None)
        monkeypatch.setattr(finalize, '_end_run_log', lambda *a, **k: None)
        assert processing.start_background_processing(
            SLUG, EPISODE_ID, 'https://example.com/e.mp3', 'E', 'Enforcer', None, None) == (True, 'started')
        try:
            assert entered.wait(WAIT)
            run_id = ProcessingQueue().active_run_id(SLUG, EPISODE_ID)
            _age_run(run_id, 2.0)
            assert hard_timeout.enforce_hard_timeouts() == 1
            orphan = run_context.find_run(run_id).thread
            processing.storage.save_combined_ads(SLUG, EPISODE_ID, newer)
            before = db.get_episode(SLUG, EPISODE_ID)['ad_markers_json']
            release.set()
            orphan.join(timeout=WAIT)
            assert not orphan.is_alive()
        finally:
            release.set()
        assert outcome == [ProcessingOwnershipLost]
        assert db.get_episode(SLUG, EPISODE_ID)['ad_markers_json'] == before
        assert 'newer run' in before

    def test_the_orphans_release_cannot_touch_a_newer_run(self, db, short, blocker, monkeypatch):
        assert _start(db, EPISODE_ID, blocker.stuck, monkeypatch) == (True, 'started')
        assert blocker.entered.wait(WAIT)
        run_id = ProcessingQueue().active_run_id(SLUG, EPISODE_ID)
        _age_run(run_id, 2.0)
        hard_timeout.enforce_hard_timeouts()
        orphan = run_context.find_run(run_id).thread
        newer_id = ProcessingQueue().acquire(SLUG, EPISODE_ID)
        assert newer_id and newer_id != run_id

        blocker.release.set()
        orphan.join(timeout=WAIT)

        assert _row(newer_id) == 'running'
        assert ProcessingQueue().active_run_id(SLUG, EPISODE_ID) == newer_id

    def test_manual_runs_are_covered_too(self, db, short, blocker, monkeypatch):
        """A Play or Reprocess goes through start_background_processing with no queue row or waiter."""
        assert _start(db, EPISODE_ID, blocker.stuck, monkeypatch) == (True, 'started')
        assert blocker.entered.wait(WAIT)
        run_id = ProcessingQueue().active_run_id(SLUG, EPISODE_ID)
        _age_run(run_id, 2.0)
        assert hard_timeout.enforce_hard_timeouts() == 1
        assert _row(run_id) == 'interrupted'
        assert db.get_episode(SLUG, EPISODE_ID)['error_message'] == MESSAGE


def _history_rows():
    return processing.db.get_connection().execute(
        "SELECT COUNT(*) FROM processing_history WHERE podcast_slug = ?", (SLUG,)).fetchone()[0]


def _cross_worker_cancel(run_id):
    """Set the durable cancel state without the local event, as another gunicorn worker does."""
    conn = ProcessingQueue()._database().get_connection()
    conn.execute("UPDATE processing_runs SET state = 'cancel_requested' WHERE run_id = ?", (run_id,))
    conn.commit()


class TestCancelRequestedRuns:
    def test_a_stuck_cancel_requested_run_is_released_after_the_grace_with_the_cancel_outcome(
            self, db, short, blocker, monkeypatch, caplog):
        assert _start(db, EPISODE_ID, blocker.stuck, monkeypatch) == (True, 'started')
        assert blocker.entered.wait(WAIT)
        run_id = ProcessingQueue().active_run_id(SLUG, EPISODE_ID)
        db.upsert_episode(SLUG, EPISODE_ID, retry_count=0)
        history_before = _history_rows()
        assert request_cancellation(SLUG, EPISODE_ID) == run_id
        assert _row(run_id) == 'cancel_requested'

        _age_run(run_id, 1.2)
        assert hard_timeout.enforce_hard_timeouts() == 0
        assert _row(run_id) == 'cancel_requested'

        _age_run(run_id, 2.0)
        with caplog.at_level(logging.ERROR):
            assert hard_timeout.enforce_hard_timeouts() == 1

        assert _row(run_id) == 'interrupted'
        episode = db.get_episode(SLUG, EPISODE_ID)
        assert (episode['status'], episode['retry_count'], episode['error_message']) == (
            'pending', 0, 'Canceled by user')
        assert _history_rows() == history_before
        assert ProcessingQueue().slot_count() == 0
        errors = [r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR]
        assert len(errors) == 1 and 'block_here' in errors[0]
        assert processing.start_background_processing(
            SLUG, EPISODE_ID, 'https://example.com/e.mp3', 'E', 'Enforcer', None, None
        ) == (False, 'already_processing')

        # a cancel pressed after the force-release changes nothing
        assert request_cancellation(SLUG, EPISODE_ID) is None
        assert _row(run_id) == 'interrupted'

    def test_a_published_replacement_is_not_reset_to_pending_by_the_enforcer(
            self, db, short, blocker, monkeypatch):
        assert _start(db, EPISODE_ID, blocker.stuck, monkeypatch) == (True, 'started')
        assert blocker.entered.wait(WAIT)
        run_id = ProcessingQueue().active_run_id(SLUG, EPISODE_ID)
        db.upsert_episode(SLUG, EPISODE_ID, processed_file=episode_relative_path(EPISODE_ID, 0),
                          processed_version=0, status='processing')
        assert request_cancellation(SLUG, EPISODE_ID) == run_id
        _age_run(run_id, 2.0)
        assert hard_timeout.enforce_hard_timeouts() == 1
        assert _row(run_id) == 'interrupted'
        episode = db.get_episode(SLUG, EPISODE_ID)
        assert (episode['status'], episode['error_message']) != ('pending', 'Canceled by user')
        assert episode['processed_file'] == episode_relative_path(EPISODE_ID, 0)

    def test_a_cancel_requested_run_that_stops_by_itself_is_left_alone(
            self, db, short, blocker, monkeypatch):
        assert _start(db, EPISODE_ID, blocker.stuck, monkeypatch) == (True, 'started')
        assert blocker.entered.wait(WAIT)
        run_id = ProcessingQueue().active_run_id(SLUG, EPISODE_ID)
        assert request_cancellation(SLUG, EPISODE_ID) == run_id
        _age_run(run_id, 1.2)
        assert hard_timeout.enforce_hard_timeouts() == 0
        blocker.release.set()
        _wait_gone(run_id)
        assert hard_timeout.enforce_hard_timeouts() == 0
        assert blocker.outcome == [ProcessingCancelled]
        assert _row(run_id) == 'interrupted'
        episode = db.get_episode(SLUG, EPISODE_ID)
        assert (episode['status'], episode['error_message']) == ('pending', 'Canceled by user')

    def test_acts_once_per_cancel_requested_run(self, db, short, blocker, monkeypatch, children):
        assert _start(db, EPISODE_ID, blocker.stuck, monkeypatch) == (True, 'started')
        assert blocker.entered.wait(WAIT)
        run_id = ProcessingQueue().active_run_id(SLUG, EPISODE_ID)
        child = _sleeper(run_id, children)
        kills = []
        real = subprocess_registry.terminate_run
        history_before = _history_rows()
        assert request_cancellation(SLUG, EPISODE_ID) == run_id
        with patch.object(subprocess_registry, 'terminate_run',
                          side_effect=lambda rid, **k: (kills.append(rid), real(rid, **k))[1]):
            _age_run(run_id, 1.2)
            hard_timeout.enforce_hard_timeouts()
            hard_timeout.enforce_hard_timeouts()
            _age_run(run_id, 2.0)
            assert hard_timeout.enforce_hard_timeouts() == 1
            assert hard_timeout.enforce_hard_timeouts() == 0
        # once for the cancel, once for the hard timeout, never per pass
        assert kills == [run_id, run_id]
        subprocess_registry.unregister(child)
        assert _history_rows() == history_before


class TestCancelKillsChildren:
    def test_a_cancel_kills_the_runs_child_and_the_episode_ends_cancelled_not_failed(
            self, db, short, monkeypatch, children):
        entered = threading.Event()
        survivor = _sleeper('other-run', children)

        def body(*args, **kwargs):
            child = _sleeper(run_context.current().run_id, children)
            entered.set()
            try:
                child.wait(timeout=60)
            finally:
                subprocess_registry.unregister(child)
            raise RuntimeError('ffmpeg exited with -15')

        db.upsert_episode(SLUG, EPISODE_ID, retry_count=0)
        assert _start(db, EPISODE_ID, body, monkeypatch) == (True, 'started')
        assert entered.wait(WAIT)
        run_id = ProcessingQueue().active_run_id(SLUG, EPISODE_ID)
        history_before = _history_rows()
        mine = children[-1]
        assert request_cancellation(SLUG, EPISODE_ID) == run_id
        assert mine.poll() is not None
        assert survivor.poll() is None
        _wait_gone(run_id)
        episode = db.get_episode(SLUG, EPISODE_ID)
        assert (episode['status'], episode['retry_count'], episode['error_message']) == (
            'pending', 0, 'Canceled by user')
        assert _row(run_id) == 'interrupted'
        assert _history_rows() == history_before
        subprocess_registry.unregister(survivor)

    def test_a_cross_worker_cancel_gets_its_child_killed_on_the_next_pass_once(
            self, db, short, blocker, monkeypatch, children):
        assert _start(db, EPISODE_ID, blocker.stuck, monkeypatch) == (True, 'started')
        assert blocker.entered.wait(WAIT)
        run_id = ProcessingQueue().active_run_id(SLUG, EPISODE_ID)
        mine = _sleeper(run_id, children)
        other = _sleeper('other-run', children)
        _cross_worker_cancel(run_id)
        assert mine.poll() is None
        kills = []
        real = subprocess_registry.terminate_run
        with patch.object(subprocess_registry, 'terminate_run',
                          side_effect=lambda rid, **k: (kills.append(rid), real(rid, **k))[1]):
            assert hard_timeout.enforce_hard_timeouts() == 0
            assert mine.poll() is not None
            assert other.poll() is None
            assert hard_timeout.enforce_hard_timeouts() == 0
        assert kills == [run_id]
        subprocess_registry.unregister(mine)
        subprocess_registry.unregister(other)


class _FastEvent(threading.Event):
    """An event whose timed waits return after a few ms, so poll loops run fast."""

    def wait(self, timeout=None):
        return super().wait(None if timeout is None else min(timeout, 0.005))


class TestAutoQueueSettlement:
    def test_waiter_follows_the_run_and_settles_the_queue_row_after_the_force_release(
            self, db, short, blocker, monkeypatch):
        monkeypatch.setattr(background, 'WAITER_POLL_SECONDS', 0.02)
        monkeypatch.setattr(background, 'shutdown_event', _FastEvent())
        db.upsert_episode(SLUG, EPISODE_ID, title='E', original_url='https://example.com/e.mp3')
        queue_id = db.upsert_episode_for_processing(SLUG, EPISODE_ID, 'https://example.com/e.mp3', title='E')
        claimed = db.claim_next_queued_episode()
        assert claimed and claimed['id'] == queue_id
        assert _start(db, EPISODE_ID, blocker.stuck, monkeypatch) == (True, 'started')
        assert blocker.entered.wait(WAIT)
        run_id = ProcessingQueue().active_run_id(SLUG, EPISODE_ID)

        waiter = threading.Thread(target=background._wait_for_claimed_episode,
                                  args=(queue_id, SLUG, EPISODE_ID), daemon=True)
        waiter.start()

        # past the 1 s hard timeout (and the old waiter cap) the waiter keeps following and does not requeue
        _age_run(run_id, 1.2)
        time.sleep(1.6)
        assert waiter.is_alive()
        assert db.get_queue_row_status(queue_id) == 'processing'

        _age_run(run_id, 2.0)
        assert hard_timeout.enforce_hard_timeouts() == 1
        waiter.join(timeout=WAIT)
        assert not waiter.is_alive()
        assert db.get_queue_row_status(queue_id) == 'failed'


class TestHost:
    def test_the_dispatcher_loop_runs_the_enforcer(self, db, short, monkeypatch):
        calls = []
        monkeypatch.setattr(hard_timeout, 'enforce_hard_timeouts', lambda: calls.append(1) or 0)
        monkeypatch.setattr(hard_timeout, 'ENFORCE_PERIOD_SECONDS', 0.0)
        monkeypatch.setattr(background, 'get_pool', lambda: _pool(enabled=True))
        monkeypatch.setattr(background, 'IDLE_WAIT_SECONDS', 0.02)
        stop = threading.Event()
        monkeypatch.setattr(background, 'shutdown_event', stop)
        thread = threading.Thread(target=background.background_queue_processor)
        thread.start()
        _wait_until(lambda: len(calls) >= 2, 'two enforcer passes')
        stop.set()
        thread.join(timeout=WAIT)
        assert not thread.is_alive()

    def test_a_failing_enforcer_does_not_stop_the_dispatcher(self, db, short, monkeypatch):
        calls = []

        def boom():
            calls.append(1)
            raise RuntimeError('db locked')

        monkeypatch.setattr(hard_timeout, 'enforce_hard_timeouts', boom)
        monkeypatch.setattr(hard_timeout, 'ENFORCE_PERIOD_SECONDS', 0.0)
        monkeypatch.setattr(background, 'get_pool', lambda: _pool(enabled=True))
        monkeypatch.setattr(background, 'IDLE_WAIT_SECONDS', 0.02)
        stop = threading.Event()
        monkeypatch.setattr(background, 'shutdown_event', stop)
        thread = threading.Thread(target=background.background_queue_processor)
        thread.start()
        _wait_until(lambda: len(calls) >= 2, 'two enforcer passes')
        stop.set()
        thread.join(timeout=WAIT)
        assert not thread.is_alive()
