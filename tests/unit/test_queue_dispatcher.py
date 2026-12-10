"""Dispatcher keeps up to max_episodes runs in flight; follower workers always enqueue."""
import signal
import threading
import time
from unittest.mock import MagicMock, patch

import pytest

from tests.app_bootstrap import bootstrap

_test_data_dir = bootstrap('dispatcher_test_')
from main_app import background, db
import main_app
from main_app.processing import start_background_processing
from processing_queue import ProcessingQueue, set_processing_paused
import whisper_pool
from whisper_pool import WhisperPool

SLUG = 'dispatch-feed'


def _pool(enabled, max_episodes):
    state = {'enabled': enabled, 'backend': 'openai-api',
             'max_requests': 4, 'max_episodes': max_episodes}
    return WhisperPool(lambda: dict(state))


@pytest.fixture
def feed():
    db.create_podcast(SLUG, 'https://example.com/feed.xml', title='Dispatch')
    set_processing_paused(False, db)
    ProcessingQueue().clear_all()
    set_processing_paused(False, db)
    yield
    ProcessingQueue().clear_all()
    for job in main_app.status_service.get_status().jobs:
        if job.slug == SLUG:
            main_app.status_service.complete_job(job.slug, job.episode_id)
    db.delete_podcast(SLUG)
    db.get_connection().execute("DELETE FROM auto_process_queue")
    db.get_connection().commit()


def _queue(n):
    for i in range(n):
        db.upsert_episode(SLUG, f'ep{i}', title=f'E{i}', original_url='https://example.com/e.mp3')
        db.upsert_episode_for_processing(SLUG, f'ep{i}', 'https://example.com/e.mp3', title=f'E{i}')


def _run_dispatcher(monkeypatch, pool_factory, sleep=0.2, on_claim=None,
                    idle_wait=0.05, timeout=5):
    """Run background_queue_processor against a fake claimed-episode wait, returning the observed peak concurrency.

    Each claim sleeps `sleep` seconds. on_claim(call_number), if given, runs once per claim (1-based) before
    the sleep under the peak-update lock, so it can mutate pool state mid-run.
    """
    monkeypatch.setattr(background, 'get_pool', pool_factory)
    registry = ProcessingQueue()
    run_ids = {}

    def fake_start(slug, episode_id, *a, **k):
        # The dispatcher bounds itself on the registry, so a fake start has to
        # take a real slot the way start_background_processing does.
        run_ids[(slug, episode_id)] = registry.acquire(slug, episode_id, limit=99)
        return True, 'started'

    monkeypatch.setattr('main_app.processing.start_background_processing', fake_start)
    running = {'n': 0, 'peak': 0}
    calls = {'n': 0}
    lock = threading.Lock()

    def fake_wait(queue_id, slug, episode_id):
        with lock:
            calls['n'] += 1
            if on_claim:
                on_claim(calls['n'])
            running['n'] += 1; running['peak'] = max(running['peak'], running['n'])
        time.sleep(sleep)
        with lock:
            running['n'] -= 1
        ProcessingQueue().release(run_ids.pop((slug, episode_id)))
        db.close_claimed_queue_row(queue_id, 'completed')

    monkeypatch.setattr(background, '_wait_for_claimed_episode', fake_wait)
    monkeypatch.setattr(background, 'IDLE_WAIT_SECONDS', idle_wait)
    stop = threading.Event()
    monkeypatch.setattr(background, 'shutdown_event', stop)
    t = threading.Thread(target=background.background_queue_processor); t.start()
    deadline = time.time() + timeout
    while time.time() < deadline and db.count_pending_queued_episodes():
        time.sleep(0.05)
    stop.set(); t.join(timeout)
    return running['peak']


def test_dispatcher_runs_up_to_max_episodes(feed, monkeypatch):
    """A started run's poll/verdict work happens on its own thread
    (_wait_for_claimed_episode), so that is what concurrency is bounded on."""
    _queue(3)
    peak = _run_dispatcher(monkeypatch, lambda: _pool(True, 2))
    assert peak == 2


def test_dispatcher_runs_one_at_a_time_when_inactive(feed, monkeypatch):
    _queue(3)
    peak = _run_dispatcher(monkeypatch, lambda: _pool(False, 4), sleep=0.1)
    assert peak == 1


def test_dispatcher_picks_up_a_larger_pool_between_passes(feed, monkeypatch):
    """pool.refresh() is called every pass, so a raised max_episodes takes
    effect on the next pass instead of needing a process restart."""
    _queue(5)
    state = {'enabled': True, 'backend': 'openai-api', 'max_requests': 4, 'max_episodes': 1}
    pool = WhisperPool(lambda: dict(state))

    def bump_max_episodes_on_third_claim(call_number):
        if call_number == 3:
            state['max_episodes'] = 2

    peak = _run_dispatcher(monkeypatch, lambda: pool, on_claim=bump_max_episodes_on_third_claim)
    assert peak == 2


def test_bounced_claim_backs_off_instead_of_spinning(feed):
    """A claim that bounces (queue busy) must not be reclaimed at full speed:
    the dispatcher should wait 30s, then 60s, growing before retrying."""
    _queue(1)
    waits = []
    calls = {'n': 0}

    def fake_wait(timeout=None):
        waits.append(timeout)
        calls['n'] += 1
        return calls['n'] >= 3

    stop = MagicMock()
    stop.is_set.side_effect = lambda: calls['n'] >= 3
    stop.wait.side_effect = fake_wait

    with patch.object(background, 'shutdown_event', stop), \
         patch.object(background, 'get_pool', lambda: _pool(False, 1)), \
         patch('main_app.processing.start_background_processing',
               return_value=(False, 'queue_busy:other:ep')):
        background.background_queue_processor()

    assert waits[:2] == [30, 60]


def test_skipped_claim_does_not_reset_ramped_backoff(feed, monkeypatch):
    """A gate-skipped claim between two bounces must not reset the backoff
    the first bounce already ramped (#parallel-whisper review)."""
    _queue(3)
    results = iter(['bounced', 'skipped', 'bounced'])
    monkeypatch.setattr(background, '_run_claimed_episode', lambda queued, running: next(results))

    waits = []
    calls = {'n': 0}

    def fake_wait(timeout=None):
        waits.append(timeout)
        calls['n'] += 1
        return calls['n'] >= 2

    stop = MagicMock()
    stop.is_set.side_effect = lambda: calls['n'] >= 2
    stop.wait.side_effect = fake_wait

    with patch.object(background, 'shutdown_event', stop), \
         patch.object(background, 'get_pool', lambda: _pool(False, 1)):
        background.background_queue_processor()

    assert waits == [30, 60]


def test_start_outside_leader_enqueues_only_while_active(feed, monkeypatch):
    monkeypatch.setattr('main_app.processing.get_pool', lambda: _pool(True, 2))
    monkeypatch.setattr(whisper_pool, '_is_leader', False)
    started, reason = start_background_processing(SLUG, 'ep-play', 'https://example.com/e.mp3', 'E', 'P', None, None)
    assert (started, reason) == (False, 'queue_only')


def test_durable_pause_blocks_new_processing(feed, monkeypatch):
    set_processing_paused(True, db)
    monkeypatch.setattr('main_app.processing.get_pool', lambda: _pool(False, 1))
    with patch('main_app.processing.threading.Thread') as thread:
        started, reason = start_background_processing(
            SLUG, 'ep-paused', 'https://example.com/e.mp3',
            'E', 'P', None, None)
    assert (started, reason) == (False, 'processing_paused')
    thread.assert_not_called()
    assert ProcessingQueue().is_processing(SLUG, 'ep-paused') is False


def test_follower_enqueues_even_with_the_pool_inactive(feed, monkeypatch):
    """Local backends load the model in-process, so a follower must never run one."""
    monkeypatch.setattr('main_app.processing.get_pool', lambda: _pool(False, 2))
    monkeypatch.setattr(whisper_pool, '_is_leader', False)
    with patch('main_app.processing.threading.Thread') as thread:
        started, reason = start_background_processing(SLUG, 'ep-play', 'https://example.com/e.mp3', 'E', 'P', None, None)
    assert (started, reason) == (False, 'queue_only')
    thread.assert_not_called()


def test_start_without_an_election_runs(feed, monkeypatch):
    monkeypatch.setattr('main_app.processing.get_pool', lambda: _pool(False, 2))
    monkeypatch.setattr(whisper_pool, '_is_leader', None)
    with patch('main_app.processing.threading.Thread') as thread:
        started, reason = start_background_processing(SLUG, 'ep-play', 'https://example.com/e.mp3', 'E', 'P', None, None)
    assert (started, reason) == (True, 'started')
    thread.assert_called_once()
    from processing_queue import ProcessingQueue
    ProcessingQueue().release(ProcessingQueue().active_run_id(SLUG, 'ep-play'))


def test_dispatcher_leaves_room_for_a_run_it_did_not_start(feed, monkeypatch):
    """A Play or Reprocess on the leader holds a registry slot the dispatcher
    never saw, so the bound has to come from the registry, not its own set."""
    _queue(3)
    db.create_podcast('other-feed', 'https://example.com/other.xml', title='Other')
    other_run = ProcessingQueue().acquire('other-feed', 'ep-play', limit=99)
    peak = _run_dispatcher(monkeypatch, lambda: _pool(True, 2), sleep=0.1)
    assert peak == 1
    ProcessingQueue().release(other_run)
    db.delete_podcast('other-feed')


def test_orphan_sweep_leaves_a_row_whose_slot_is_live(feed):
    """updated_at is only written at a stage change, so a long transcription
    looks stale while its run is very much alive."""
    db.upsert_episode(SLUG, 'ep-live', title='Live', original_url='https://example.com/e.mp3')
    queue_id = db.upsert_episode_for_processing(
        SLUG, 'ep-live', 'https://example.com/e.mp3', title='Live')
    db.claim_next_queued_episode()
    conn = db.get_connection()
    conn.execute("UPDATE auto_process_queue SET updated_at = datetime('now', '-120 minutes')"
                 " WHERE id = ?", (queue_id,))
    conn.commit()

    assert db.reset_orphaned_queue_items(
        stuck_minutes=65, exclude_running=[(SLUG, 'ep-live')]) == (0, 0)
    assert db.get_queue_row_status(queue_id) == 'processing'

    assert db.reset_orphaned_queue_items(stuck_minutes=65) == (1, 0)
    assert db.get_queue_row_status(queue_id) == 'pending'


def test_start_refreshes_the_pool_before_the_leader_gate(feed, monkeypatch):
    """A non-leader worker never refreshes on a loop, so the toggle it saw at
    boot would decide every start it handled."""
    state = {'enabled': False, 'backend': 'openai-api',
             'max_requests': 4, 'max_episodes': 2}
    pool = WhisperPool(lambda: dict(state))
    monkeypatch.setattr('main_app.processing.get_pool', lambda: pool)
    monkeypatch.setattr(whisper_pool, '_is_leader', False)
    state['enabled'] = True
    started, reason = start_background_processing(
        SLUG, 'ep-flip', 'https://example.com/e.mp3', 'E', 'P', None, None)
    assert (started, reason) == (False, 'queue_only')


def test_a_thread_that_will_not_start_frees_its_slot(feed, monkeypatch):
    """Nothing runs, so nothing would release the slot in its own finally;
    the caller has to be told to enqueue instead."""
    monkeypatch.setattr('main_app.processing.get_pool', lambda: _pool(False, 1))
    with patch('main_app.processing.threading.Thread') as thread:
        thread.return_value.start.side_effect = RuntimeError('no threads left')
        started, reason = start_background_processing(
            SLUG, 'ep-nothread', 'https://example.com/e.mp3', 'E', 'P', None, None)
    assert (started, reason) == (False, 'queue_busy')
    assert ProcessingQueue().is_processing(SLUG, 'ep-nothread') is False


def test_graceful_shutdown_stops_admission_and_drains(monkeypatch):
    main_app.shutdown_event.clear()
    main_app._shutdown_started = False
    main_app._previous_signal_handlers = {}
    monkeypatch.setenv('MINUSPOD_SHUTDOWN_DRAIN_SECONDS', '1')
    owned = iter([['run-1'], []])
    monkeypatch.setattr(
        main_app.processing_queue, 'owned_active_run_ids', lambda: next(owned, []))
    # The real shutdown closes the module-level helper client; keep that off later tests.
    monkeypatch.setattr(main_app.transcription_helper, '_client', MagicMock())

    with patch.object(main_app, 'terminate_all') as terminate_all, \
            pytest.raises(SystemExit):
        main_app.graceful_shutdown(signal.SIGTERM, None)

    assert main_app.shutdown_event.is_set()
    terminate_all.assert_called_once_with(timeout=5.0)
    main_app.shutdown_event.clear()
    main_app._shutdown_started = False


def test_claim_excludes_rows_whose_account_is_held(feed):
    """A held feed's queued rows are skipped so the dispatcher claims eligible
    work from another feed instead of stalling on the held head (#F03)."""
    db.create_podcast('healthy-feed', 'https://example.com/healthy.xml', title='Healthy')
    try:
        _queue(2)  # SLUG episodes (the "held" feed)
        db.upsert_episode('healthy-feed', 'h0', title='H0', original_url='https://example.com/h.mp3')
        db.upsert_episode_for_processing('healthy-feed', 'h0', 'https://example.com/h.mp3', title='H0')

        held = {(SLUG, 'ep0'), (SLUG, 'ep1')}
        claimed = db.claim_next_queued_episode(exclude_episodes=held)
        assert claimed is not None
        assert claimed['podcast_slug'] == 'healthy-feed'

        # With the healthy feed's row also excluded, nothing eligible remains.
        assert db.claim_next_queued_episode(
            exclude_episodes=held | {('healthy-feed', 'h0')}) is None
    finally:
        db.get_connection().execute("DELETE FROM auto_process_queue")
        db.get_connection().commit()
        db.delete_podcast('healthy-feed')


def test_paused_dispatcher_holds_without_claiming(feed, monkeypatch):
    """While new-work is paused the dispatcher must idle-wait, not claim and
    bounce (which would ramp the backoff and delay resume)."""
    set_processing_paused(True, db)
    _queue(2)
    try:
        peak = _run_dispatcher(monkeypatch, lambda: _pool(False, 1), timeout=1)
        assert peak == 0
        assert db.count_pending_queued_episodes() == 2
    finally:
        set_processing_paused(False, db)


def test_resume_lets_the_dispatcher_claim_promptly(feed, monkeypatch):
    """After resume the dispatcher claims on its next short idle pass, not
    after a ramped bounce backoff."""
    set_processing_paused(True, db)
    _queue(1)
    resumer = threading.Timer(0.2, lambda: set_processing_paused(False, db))
    resumer.start()
    try:
        _run_dispatcher(monkeypatch, lambda: _pool(False, 1), timeout=3)
        assert db.count_pending_queued_episodes() == 0
    finally:
        resumer.cancel()
        set_processing_paused(False, db)


def test_claim_excludes_individual_blocked_episodes(feed):
    """A blocked episode must not starve its feed's eligible siblings: the
    claim skips the excluded pair and returns the other row."""
    _queue(2)
    try:
        claimed = db.claim_next_queued_episode(exclude_episodes={(SLUG, 'ep0')})
        assert claimed is not None
        assert (claimed['podcast_slug'], claimed['episode_id']) == (SLUG, 'ep1')

        # ep1 is claimed and ep0 is blocked, so nothing eligible remains.
        assert db.claim_next_queued_episode(
            exclude_episodes={(SLUG, 'ep0')}) is None
    finally:
        db.get_connection().execute("DELETE FROM auto_process_queue")
        db.get_connection().commit()


def test_claim_excludes_pairs_across_feeds(feed):
    """Exclusion is by (slug, episode_id), so a same-named episode id on
    another feed is not swept up with it."""
    db.create_podcast('other-feed', 'https://example.com/other.xml', title='Other')
    try:
        _queue(1)
        db.upsert_episode('other-feed', 'ep0', title='O0',
                          original_url='https://example.com/o.mp3')
        db.upsert_episode_for_processing('other-feed', 'ep0',
                                         'https://example.com/o.mp3', title='O0')
        claimed = db.claim_next_queued_episode(exclude_episodes={(SLUG, 'ep0')})
        assert (claimed['podcast_slug'], claimed['episode_id']) == ('other-feed', 'ep0')
    finally:
        db.get_connection().execute("DELETE FROM auto_process_queue")
        db.get_connection().commit()
        db.delete_podcast('other-feed')


def _claim_one():
    _queue(1)
    return db.claim_next_queued_episode()


def test_waiter_stops_quietly_when_the_episode_was_deleted(feed, monkeypatch, caplog):
    queued = _claim_one()
    db.get_connection().execute(
        "DELETE FROM episodes WHERE episode_id = ?", (queued['episode_id'],))
    db.get_connection().commit()
    stop = MagicMock()
    stop.is_set.return_value = False
    stop.wait.return_value = False
    monkeypatch.setattr(background, 'shutdown_event', stop)
    with caplog.at_level('INFO'):
        background._wait_for_claimed_episode(queued['id'], SLUG, queued['episode_id'])
    assert db.get_queue_row_status(queued['id']) not in ('pending', 'failed')
    assert 'deleted while queued or processing' in caplog.text
    assert 'orphaned' not in caplog.text
    assert 'will auto-retry' not in caplog.text


def test_waiter_tolerates_a_queue_row_removed_with_the_episode(feed, monkeypatch, caplog):
    queued = _claim_one()
    conn = db.get_connection()
    conn.execute("DELETE FROM episodes WHERE episode_id = ?", (queued['episode_id'],))
    conn.execute("DELETE FROM auto_process_queue WHERE id = ?", (queued['id'],))
    conn.commit()
    stop = MagicMock()
    stop.is_set.return_value = False
    stop.wait.return_value = False
    monkeypatch.setattr(background, 'shutdown_event', stop)
    with caplog.at_level('INFO'):
        background._wait_for_claimed_episode(queued['id'], SLUG, queued['episode_id'])
    assert 'deleted while queued or processing' in caplog.text
    assert 'Auto-process error' not in caplog.text
