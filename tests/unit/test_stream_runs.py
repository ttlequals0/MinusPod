"""The stream_runs table: every transition moves the episode, the stream row and the queue row together."""
import shutil
import threading
from contextlib import nullcontext
from unittest.mock import patch

import pytest

from tests.app_bootstrap import bootstrap
from tests.stream_helpers import seed_stream_run

bootstrap('stream_runs_')

import streaming_jit  # noqa: E402
from cancel import ProcessingCancelled, ProcessingHardTimeout  # noqa: E402
from config import LANE_STREAM  # noqa: E402
from main_app import db, processing, storage  # noqa: E402
from main_app.pipeline import finalize  # noqa: E402
from processing_queue import ProcessingQueue  # noqa: E402

SLUG = 'runsfeed'
EPISODE = 'abcdef123456'


@pytest.fixture(autouse=True)
def clean():
    db.delete_podcast(SLUG)
    shutil.rmtree(storage.get_podcast_dir(SLUG), ignore_errors=True)
    db.create_podcast(SLUG, f'local://{SLUG}', feed_type='local')
    db.upsert_episode(SLUG, EPISODE, original_url=f'local://{EPISODE}', title='Episode', status='discovered')
    yield
    db.delete_podcast(SLUG)
    shutil.rmtree(storage.get_podcast_dir(SLUG), ignore_errors=True)


def _records():
    episode = db.get_episode_stream_state(SLUG, EPISODE)
    run = db.get_stream_run(SLUG, EPISODE)
    queue = db.get_connection().execute(
        "SELECT q.status FROM auto_process_queue q JOIN podcasts p ON p.id = q.podcast_id "
        "WHERE p.slug = ? AND q.episode_id = ?", (SLUG, EPISODE)).fetchone()
    return episode, run, (queue['status'] if queue else None)


def _assert_agree():
    """The three records never disagree: a streamed episode is waiting or has its normal run queued, and the reverse."""
    episode, run, queue = _records()
    open_queue = queue in ('pending', 'processing')
    if episode['status'] == 'streamed':
        assert open_queue or (run and run['state'] == 'waiting')
    if run and run['state'] == 'waiting':
        assert episode['status'] == 'streamed' and not open_queue
    if run and run['state'] in ('done', 'paused', 'error') and not run['retired']:
        assert open_queue and episode['status'] != 'processing'


def _running(produced=True):
    out_path, _ = streaming_jit.stream_paths(storage, SLUG, EPISODE)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(b'x' * 10 if produced else b'')
    db.begin_stream_run(SLUG, EPISODE, resuming=False, prior_status='discovered')
    return out_path


def test_begin_moves_the_row_and_the_episode_together():
    _running()
    episode, run, _ = _records()
    assert run['state'] == 'fetching' and run['prior_status'] == 'discovered'
    assert episode['status'] == 'processing'


@pytest.mark.parametrize('state,produced,status', [
    ('done', True, 'streamed'), ('paused', True, 'streamed'), ('paused', False, 'discovered'),
    ('error', True, 'discovered'), ('error', False, 'discovered')])
def test_concluding_a_stream_updates_all_three_records_at_once(state, produced, status):
    out_path = _running(produced)
    streaming_jit._conclude_stream(db, SLUG, EPISODE, out_path, state, error='boom' if state == 'error' else None)
    episode, run, queue = _records()
    assert (run['state'], episode['status'], queue) == (state, status, 'pending')
    assert (episode['retry_count'] or 0) == (1 if state == 'error' else 0)
    assert run['error'] == ('boom' if state == 'error' else None)
    _assert_agree()


def test_concluding_reopens_the_claimed_queue_row_instead_of_adding_one():
    out_path = _running()
    db.upsert_episode_for_processing(SLUG, EPISODE, f'local://{EPISODE}', 'Episode')
    claimed = db.claim_next_queued_episode()
    assert claimed and claimed['episode_id'] == EPISODE
    streaming_jit._conclude_stream(db, SLUG, EPISODE, out_path, 'done')
    assert _records()[2] == 'pending'
    assert db.get_connection().execute("SELECT COUNT(*) FROM auto_process_queue").fetchone()[0] == 1
    _assert_agree()


@pytest.mark.parametrize('state,produced,no_resume,kept', [
    ('done', True, False, True), ('paused', True, False, True),
    ('paused', True, True, False), ('error', True, False, False),
    ('done', False, False, False), ('paused', False, False, False)])
def test_followup_off_keeps_only_a_finished_or_abandoned_preview(state, produced, no_resume, kept):
    db.set_setting('stream_followup_enabled', 'false')
    out_path = _running(produced)
    db.upsert_episode_for_processing(SLUG, EPISODE, f'local://{EPISODE}', 'Episode', lane='stream')
    assert db.claim_next_queued_episode(lane='stream')['episode_id'] == EPISODE
    streaming_jit._conclude_stream(db, SLUG, EPISODE, out_path, state, no_resume=no_resume,
                                   error='boom' if state == 'error' else None)
    episode, run, queue = _records()
    assert run['state'] == state
    if kept:
        assert (episode['status'], queue) == ('streamed', 'completed')
        assert not db.has_open_queue_row(SLUG, EPISODE)
    else:
        assert queue == 'pending' and db.has_open_queue_row(SLUG, EPISODE)
        _assert_agree()


def test_followup_feed_override_beats_the_global_switch():
    out_path = _running()
    db.update_podcast(SLUG, stream_followup_override=0)
    streaming_jit._conclude_stream(db, SLUG, EPISODE, out_path, 'done')
    assert _records()[2] != 'pending'
    assert not db.has_open_queue_row(SLUG, EPISODE)


def test_entering_waiting_closes_the_queue_row_and_marks_the_episode_streamed():
    _running()
    db.upsert_episode_for_processing(SLUG, EPISODE, f'local://{EPISODE}', 'Episode')
    db.enter_stream_waiting(SLUG, EPISODE)
    episode, run, queue = _records()
    assert (run['state'], episode['status'], queue) == ('waiting', 'streamed', 'completed')
    _assert_agree()


def test_resuming_a_waiting_stream_leaves_the_row_waiting_until_the_run_begins():
    _running()
    db.enter_stream_waiting(SLUG, EPISODE)
    created = db.request_stream_run(SLUG, EPISODE, requested_at='2026-01-01T00:00:00Z', source='jit')
    assert created is False
    assert _records()[1]['state'] == 'waiting'
    db.begin_stream_run(SLUG, EPISODE, resuming=True, prior_status='discovered')
    episode, run, _ = _records()
    assert (run['state'], episode['status']) == ('fetching', 'processing')


def test_a_request_that_cannot_start_withdraws_its_row():
    assert db.request_stream_run(SLUG, EPISODE, requested_at='2026-01-01T00:00:00Z', source='jit') is True
    episode, run, _ = _records()
    assert run['state'] == 'fetching'
    assert db.get_episode(SLUG, EPISODE)['reprocess_requested_at'] == '2026-01-01T00:00:00Z'
    assert episode['reprocess_mode'] is None
    db.withdraw_stream_request(SLUG, EPISODE, created=True)
    assert _records()[1] is None


def test_a_request_never_withdraws_a_row_it_did_not_create():
    seed_stream_run(db, SLUG, EPISODE, 'waiting')
    created = db.request_stream_run(SLUG, EPISODE, requested_at='2026-01-01T00:00:00Z', source='jit')
    db.withdraw_stream_request(SLUG, EPISODE, created=created)
    assert _records()[1]['state'] == 'waiting'


@pytest.mark.parametrize('state,published,expected', [
    ('waiting', True, 'done'), ('paused', True, 'done'), ('waiting', False, 'error'),
    ('paused', False, 'error'), ('done', False, 'done')])
def test_retiring_closes_a_resumable_stream_and_keeps_a_finished_one(state, published, expected):
    seed_stream_run(db, SLUG, EPISODE, state)
    streaming_jit.retire_stream(db, SLUG, EPISODE, published=published)
    run = db.get_stream_run(SLUG, EPISODE)
    assert run['state'] == expected and run['retired']
    assert bool(run['error']) == (expected == 'error')


def test_a_failure_while_concluding_rolls_every_record_back():
    out_path = _running()
    db.record_stream_chunk(SLUG, EPISODE, output_seconds=30.0, ads_removed=0, ads_seconds=0.0)
    before = _records()
    with patch.object(type(db), 'queue_normal_run_in', side_effect=RuntimeError('disk full')), \
            pytest.raises(RuntimeError):
        streaming_jit._conclude_stream(db, SLUG, EPISODE, out_path, 'error', error='boom')
    after = _records()
    assert after == before
    assert after[0]['status'] == 'processing' and after[1]['state'] == 'streaming'
    assert (after[0]['retry_count'] or 0) == 0


def test_a_failure_while_entering_waiting_rolls_every_record_back():
    _running()
    db.upsert_episode_for_processing(SLUG, EPISODE, f'local://{EPISODE}', 'Episode')
    before = _records()
    with patch.object(db, 'upsert_episode', side_effect=RuntimeError('disk full')), pytest.raises(RuntimeError):
        db.enter_stream_waiting(SLUG, EPISODE)
    assert _records() == before


def test_a_failure_while_requesting_rolls_the_row_back():
    with patch.object(db, 'upsert_episode', side_effect=RuntimeError('disk full')), pytest.raises(RuntimeError):
        db.request_stream_run(SLUG, EPISODE, requested_at='2026-01-01T00:00:00Z', source='jit')
    assert _records()[1] is None


def test_the_sweep_repairs_a_row_whose_files_were_already_removed():
    db.upsert_episode(SLUG, EPISODE, status='processed', processed_at='2026-01-01T00:00:00Z')
    seed_stream_run(db, SLUG, EPISODE, 'done')
    removed, _ = streaming_jit.sweep_published_stream_files(storage, db, now=1800000000.0)
    assert removed == 1 and db.get_stream_run(SLUG, EPISODE) is None


def test_the_row_is_removed_with_its_episode_and_its_feed():
    db.upsert_episode(SLUG, EPISODE, status='streamed')
    seed_stream_run(db, SLUG, EPISODE, 'done')
    db.delete_episodes(SLUG, [EPISODE], storage)
    assert db.get_stream_run(SLUG, EPISODE) is None
    seed_stream_run(db, SLUG, EPISODE, 'done')
    db.delete_episode_rows(SLUG, [EPISODE], storage)
    assert db.get_stream_run(SLUG, EPISODE) is None
    seed_stream_run(db, SLUG, 'bbbbbbbbbbbb', 'done')
    db.delete_podcast(SLUG)
    assert db.get_connection().execute("SELECT COUNT(*) FROM stream_runs").fetchone()[0] == 0


def test_the_feed_render_reads_every_declared_size_in_one_query():
    other = 'fedcba654321'
    db.upsert_episode(SLUG, other, original_url=f'local://{other}', title='Other', status='discovered')
    seed_stream_run(db, SLUG, EPISODE, 'done', declared_size=100)
    seed_stream_run(db, SLUG, other, 'streaming', declared_size=200)
    seed_stream_run(db, SLUG, 'aaaaaaaaaaaa', 'fetching')
    sizes = db.get_stream_declared_sizes(db.get_podcast_row(SLUG)['id'])
    assert sizes == {EPISODE: 100, other: 200}


def test_concluding_turns_a_pending_stream_lane_row_into_an_ordinary_one():
    out_path = _running()
    db.upsert_episode_for_processing(SLUG, EPISODE, f'local://{EPISODE}', 'Episode', lane='stream')
    streaming_jit._conclude_stream(db, SLUG, EPISODE, out_path, 'done')
    assert db.get_queue_row_lane(SLUG, EPISODE) is None
    assert db.claim_next_queued_episode(lane='main')['episode_id'] == EPISODE


def test_concluding_reopens_a_claimed_stream_lane_row_as_an_ordinary_one():
    out_path = _running()
    db.upsert_episode_for_processing(SLUG, EPISODE, f'local://{EPISODE}', 'Episode', lane='stream')
    assert db.claim_next_queued_episode(lane='stream')['episode_id'] == EPISODE
    streaming_jit._conclude_stream(db, SLUG, EPISODE, out_path, 'done')
    assert db.get_queue_row_lane(SLUG, EPISODE) is None
    assert db.claim_next_queued_episode(lane='stream') is None


def test_releasing_a_stream_row_updates_the_stream_and_queue_rows_in_one_transaction():
    db.upsert_episode_for_processing(SLUG, EPISODE, f'local://{EPISODE}', 'Episode', lane='stream')
    db.request_stream_run(SLUG, EPISODE, requested_at='2026-01-01T00:00:00Z', source='jit')
    with patch.object(type(db), 'transaction', side_effect=RuntimeError('locked')), pytest.raises(RuntimeError):
        db.release_unrunnable_stream_rows(all_feeds=True, global_on=False)
    assert db.get_queue_row_lane(SLUG, EPISODE) == 'stream' and db.get_stream_run(SLUG, EPISODE) is not None
    assert db.release_unrunnable_stream_rows(all_feeds=True, global_on=False) == 1
    assert db.get_queue_row_lane(SLUG, EPISODE) is None and db.get_stream_run(SLUG, EPISODE) is None


def test_a_stream_reprocess_sets_no_reprocess_mode():
    from reprocess_modes import reset_episode_for_reprocess
    reset_episode_for_reprocess(db, SLUG, EPISODE, 'streaming')
    assert db.get_episode_stream_state(SLUG, EPISODE)['reprocess_mode'] is None
    reset_episode_for_reprocess(db, SLUG, EPISODE, 'full')
    assert db.get_episode_stream_state(SLUG, EPISODE)['reprocess_mode'] == 'full'


class _Fallthrough(Exception):
    pass


@pytest.mark.parametrize('lane,enabled,streams', [('stream', 'true', True), ('stream', 'false', False),
                                                   ('main', 'true', False), (None, 'true', False)])
def test_only_a_stream_lane_run_with_streaming_on_runs_the_stream_pipeline(lane, enabled, streams):
    from main_app import processing
    db.set_setting('stream_jit_enabled', enabled)
    try:
        with patch.object(streaming_jit, 'run_streaming_episode') as run, \
                patch.object(processing.db, 'get_podcast_by_slug', side_effect=_Fallthrough), \
                patch.object(processing.admission, '_resolve_or_load_route_snapshot', return_value=None), \
                patch.object(processing.admission, '_assert_route_snapshot_current'):
            try:
                processing.process_episode(SLUG, EPISODE, f'local://{EPISODE}', lane=lane)
                fell_through = False
            except _Fallthrough:
                fell_through = True
        assert run.called is streams and fell_through is (not streams)
    finally:
        db.set_setting('stream_jit_enabled', 'false')


@pytest.mark.parametrize('stop,state,status', [
    (ProcessingCancelled('cancelled'), 'cancelled', 'pending'),
    (ProcessingHardTimeout(100), 'error', 'failed')])
def test_a_stopped_stream_row_is_always_settled_with_the_episode_and_queue_by_the_run_handler(stop, state, status):
    db.upsert_episode_for_processing(SLUG, EPISODE, f'local://{EPISODE}', 'Episode', lane=LANE_STREAM)
    assert db.claim_next_queued_episode(lane=LANE_STREAM)['episode_id'] == EPISODE
    run_id = ProcessingQueue().acquire(SLUG, EPISODE, lane=LANE_STREAM)
    assert run_id

    def stream_run(*args, **kwargs):
        with patch.object(streaming_jit, '_start_or_follow_download', side_effect=stop):
            streaming_jit.run_streaming_episode(db, storage, None, None, SLUG, EPISODE, f'local://{EPISODE}',
                                                'Episode', 'Podcast', 'Description')

    try:
        with patch.object(processing, 'process_episode', side_effect=stream_run), \
                patch.object(processing, 'pattern_catalog_scope', return_value=nullcontext()), \
                patch.object(finalize, '_start_run_log', return_value=None), \
                patch.object(finalize, '_end_run_log'):
            processing._process_episode_background(
                SLUG, EPISODE, f'local://{EPISODE}', 'Episode', 'Podcast', None, None,
                cancel_event=threading.Event(), run_id=run_id, lane=LANE_STREAM)
        episode, run, queue = _records()
        assert (run['state'], episode['status']) == (state, status)
        assert queue != 'pending'  # the dispatcher closes the claimed row; the handler never requeues it
    finally:
        ProcessingQueue().clear_all()


def test_update_stream_run_with_no_fields_returns_false():
    seed_stream_run(db, SLUG, EPISODE, 'fetching')
    assert db.update_stream_run(SLUG, EPISODE) is False


def test_request_stream_run_preserves_existing_reprocess_and_withdraw_reverts_own_stamp():
    # Pre-existing manual reprocess metadata must not be overwritten.
    db.upsert_episode(SLUG, EPISODE, reprocess_mode='full',
                      reprocess_requested_at='2025-01-01T00:00:00Z', reprocess_source='manual')
    created = db.request_stream_run(SLUG, EPISODE, requested_at='2026-01-01T00:00:00Z', source='jit')
    assert created is True
    ep = db.get_episode(SLUG, EPISODE)
    assert ep['reprocess_source'] == 'manual'
    assert ep['reprocess_requested_at'] == '2025-01-01T00:00:00Z'
    db.withdraw_stream_request(SLUG, EPISODE, created=created,
                               requested_at='2026-01-01T00:00:00Z', source='jit')
    assert db.get_episode(SLUG, EPISODE)['reprocess_source'] == 'manual'

    # Unstamped episode gets stamped and reverted when withdrawn.
    db.upsert_episode(SLUG, EPISODE, reprocess_mode=None, reprocess_requested_at=None, reprocess_source=None)
    created = db.request_stream_run(SLUG, EPISODE, requested_at='2026-02-02T00:00:00Z', source='jit')
    assert db.get_episode(SLUG, EPISODE)['reprocess_source'] == 'jit'
    db.withdraw_stream_request(SLUG, EPISODE, created=created,
                               requested_at='2026-02-02T00:00:00Z', source='jit')
    ep_after = db.get_episode(SLUG, EPISODE)
    assert ep_after['reprocess_source'] is None and ep_after['reprocess_requested_at'] is None


def test_conclude_stream_error_at_max_retries_marks_permanently_failed_without_normal_queue():
    from config import MAX_EPISODE_RETRIES
    db.upsert_episode(SLUG, EPISODE, retry_count=MAX_EPISODE_RETRIES - 1)
    out_path = _running(produced=False)
    streaming_jit._conclude_stream(db, SLUG, EPISODE, out_path, 'error', error='fatal')
    ep = db.get_episode(SLUG, EPISODE)
    assert ep['retry_count'] == MAX_EPISODE_RETRIES
    assert ep['status'] == 'permanently_failed'
    assert not db.has_open_queue_row(SLUG, EPISODE)


def test_conclude_stream_error_without_count_failure_keeps_retries_and_status():
    from config import MAX_EPISODE_RETRIES
    db.upsert_episode(SLUG, EPISODE, retry_count=MAX_EPISODE_RETRIES - 1)
    out_path = _running(produced=False)
    streaming_jit._conclude_stream(db, SLUG, EPISODE, out_path, 'error', error='denied', count_failure=False)
    ep = db.get_episode(SLUG, EPISODE)
    assert ep['retry_count'] == MAX_EPISODE_RETRIES - 1
    assert ep['status'] != 'permanently_failed'
    assert db.get_stream_run(SLUG, EPISODE)['state'] == 'error'


def test_provider_admission_denial_does_not_spend_an_episode_retry():
    from config import MAX_EPISODE_RETRIES
    from main_app import processing
    db.set_setting('stream_jit_enabled', 'true')
    db.upsert_episode(SLUG, EPISODE, retry_count=MAX_EPISODE_RETRIES - 1)
    seed_stream_run(db, SLUG, EPISODE, 'fetching')
    with patch.object(processing.db, 'reserve_provider_spend',
                      return_value={'allowed': False, 'reason': 'daily cap exceeded', 'reservation_id': None}), \
            patch.object(processing.admission, '_resolve_or_load_route_snapshot', return_value=None), \
            patch.object(processing.admission, '_assert_route_snapshot_current'):
        assert processing.process_episode(SLUG, EPISODE, f'local://{EPISODE}', lane=LANE_STREAM) is False
    ep = db.get_episode(SLUG, EPISODE)
    assert ep['retry_count'] == MAX_EPISODE_RETRIES - 1
    assert ep['status'] != 'permanently_failed'


@pytest.mark.parametrize('updates', [
    {'skip_ad_detection': 1},
    {'detection_mode': 'cue_only'},
])
def test_process_episode_falls_through_for_ineligible_stream_modes(updates):
    from main_app import processing
    db.set_setting('stream_jit_enabled', 'true')
    db.update_podcast(SLUG, **updates)
    try:
        with patch.object(streaming_jit, 'run_streaming_episode') as run, \
                patch.object(processing.db, 'get_podcast_by_slug', side_effect=_Fallthrough), \
                patch.object(processing.admission, '_resolve_or_load_route_snapshot', return_value=None), \
                patch.object(processing.admission, '_assert_route_snapshot_current'):
            with pytest.raises(_Fallthrough):
                processing.process_episode(SLUG, EPISODE, f'local://{EPISODE}', lane=LANE_STREAM)
        run.assert_not_called()
    finally:
        db.set_setting('stream_jit_enabled', 'false')


def test_process_episode_stream_enforces_and_reconciles_provider_spend_budget():
    from main_app import processing
    db.set_setting('stream_jit_enabled', 'true')
    seed_stream_run(db, SLUG, EPISODE, 'fetching')
    try:
        # Denied budget concludes stream as error and skips run_streaming_episode.
        with patch.object(processing.db, 'reserve_provider_spend',
                          return_value={'allowed': False, 'reason': 'daily cap exceeded', 'reservation_id': None}), \
                patch.object(streaming_jit, 'run_streaming_episode') as run, \
                patch.object(processing.admission, '_resolve_or_load_route_snapshot', return_value=None), \
                patch.object(processing.admission, '_assert_route_snapshot_current'):
            result = processing.process_episode(SLUG, EPISODE, f'local://{EPISODE}', lane=LANE_STREAM)
        assert result is False
        run.assert_not_called()
        assert db.get_stream_run(SLUG, EPISODE)['state'] == 'error'

        # Granted reservation reconciles in finally.
        run_id = ProcessingQueue().acquire(SLUG, EPISODE, lane=LANE_STREAM)
        assert run_id is not None
        try:
            with patch.object(processing.db, 'reserve_provider_spend',
                              return_value={'allowed': True, 'reason': None, 'reservation_id': 'res-1'}), \
                    patch.object(processing.db, 'run_provider_spend_is_incomplete', return_value=False), \
                    patch.object(processing.db, 'get_run_provider_spend', return_value=0.12), \
                    patch.object(processing.db, 'reconcile_provider_spend') as reconcile, \
                    patch.object(streaming_jit, 'run_streaming_episode') as run, \
                    patch.object(processing.admission, '_resolve_or_load_route_snapshot', return_value=None), \
                    patch.object(processing.admission, '_assert_route_snapshot_current'):
                processing.process_episode(SLUG, EPISODE, f'local://{EPISODE}', lane=LANE_STREAM, run_id=run_id)
            run.assert_called_once()
            reconcile.assert_called_once_with('res-1', 0.12)
        finally:
            ProcessingQueue().clear_all()
    finally:
        db.set_setting('stream_jit_enabled', 'false')


def test_release_unrunnable_streams_releases_ineligible_modes_and_disabled_llm():
    db.set_setting('stream_jit_enabled', 'true')
    db.set_setting('stream_slots', '1')
    db.upsert_episode_for_processing(SLUG, EPISODE, f'local://{EPISODE}', 'Episode', lane=LANE_STREAM)
    db.update_podcast(SLUG, detection_mode='cue_only')
    try:
        assert streaming_jit.release_unrunnable_streams(db) == 1
        assert db.get_queue_row_lane(SLUG, EPISODE) is None
    finally:
        db.set_setting('stream_jit_enabled', 'false')


def test_reconcile_dead_owners_and_orphaned_stream_runs_recover_stuck_rows():
    from main_app import background
    podcast_id = db.get_podcast_row(SLUG)['id']
    # Case 1: dead processing_runs owner with preview -> paused.
    out_path = _running(produced=True)
    assert out_path.exists()
    conn = db.get_connection()
    conn.execute(
        "INSERT INTO processing_runs (run_id, podcast_id, episode_id, owner_pid, state, lane) "
        "VALUES ('dead-stream-1', ?, ?, 999999, 'running', 'stream')",
        (podcast_id, EPISODE))
    conn.commit()
    with patch.object(ProcessingQueue, '_owner_proven_dead', return_value=True):
        assert ProcessingQueue().reconcile_dead_owners() >= 1
    assert db.get_stream_run(SLUG, EPISODE)['state'] == 'paused'

    # Case 2: orphaned streaming row without preview -> error via reconcile_orphaned_stream_runs.
    out_path.unlink()
    seed_stream_run(db, SLUG, EPISODE, 'streaming')
    paused_n, errored_n = background.reconcile_orphaned_stream_runs()
    assert (paused_n, errored_n) == (0, 1)
    assert db.get_stream_run(SLUG, EPISODE)['state'] == 'error'
