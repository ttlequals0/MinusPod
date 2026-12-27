"""Light and stream lanes: cheap runs and stream previews do not share the main lane's bound (#1213)."""
import json
import threading
import time

import pytest

from tests.app_bootstrap import bootstrap

_test_data_dir = bootstrap('lanes_test_')
from main_app import background, db
import main_app
from main_app.pipeline import admission
from processing_queue import ProcessingQueue, set_processing_paused
from config import LANE_LIGHT, LANE_MAIN, LANE_STREAM, resolve_run_lane
from tests.queue_helpers import pool, start_dispatcher

FEED = 'lane-feed'
PT_FEED = 'lane-passthrough-feed'


@pytest.fixture
def feeds():
    db.create_podcast(FEED, 'https://example.com/lane.xml', title='Lane')
    db.create_podcast(PT_FEED, 'https://example.com/lane-pt.xml', title='Lane PT')
    db.get_connection().execute("UPDATE podcasts SET passthrough_enabled = 1 WHERE slug = ?", (PT_FEED,))
    db.get_connection().commit()
    set_processing_paused(False, db)
    db.set_setting('stream_slots', '1')
    db.set_setting('stream_jit_enabled', 'true')
    ProcessingQueue().clear_all()
    yield
    ProcessingQueue().clear_all()
    set_processing_paused(False, db)
    db.set_setting('stream_slots', '1')
    db.set_setting('stream_jit_enabled', 'false')
    db.get_connection().execute("DELETE FROM auto_process_queue")
    db.get_connection().commit()
    db.delete_podcast(FEED)
    db.delete_podcast(PT_FEED)


def _enqueue(slug, episode_id, lane=None, **episode_fields):
    db.upsert_episode(slug, episode_id, title=episode_id, original_url='https://example.com/e.mp3')
    if episode_fields:
        db.get_connection().execute(
            "UPDATE episodes SET passthrough_enabled = ?, reprocess_mode = ? WHERE episode_id = ? "
            "AND podcast_id = (SELECT id FROM podcasts WHERE slug = ?)",
            (episode_fields.get('passthrough_enabled'), episode_fields.get('reprocess_mode'),
             episode_id, slug))
        db.get_connection().commit()
    db.upsert_episode_for_processing(slug, episode_id, 'https://example.com/e.mp3', title=episode_id, lane=lane)


# --- lane decision ---

@pytest.mark.parametrize('podcast,episode,expected', [
    ({'passthrough_enabled': 1}, {}, LANE_LIGHT),
    ({'passthrough_enabled': 0}, {'passthrough_enabled': 1}, LANE_LIGHT),
    ({'passthrough_enabled': 1}, {'passthrough_enabled': 0}, LANE_MAIN),
    ({'passthrough_enabled': 1}, {'passthrough_enabled': None}, LANE_LIGHT),
    ({'passthrough_enabled': 1}, {'passthrough_enabled': 0, 'reprocess_mode': 'recut'}, LANE_LIGHT),
    ({'passthrough_enabled': 0}, {'passthrough_enabled': 0}, LANE_MAIN),
    ({}, {'reprocess_mode': 'recut'}, LANE_LIGHT),
    ({}, {'reprocess_mode': 'full'}, LANE_MAIN),
    ({}, {'queue_lane': 'stream'}, LANE_STREAM),
    ({'passthrough_enabled': 1}, {'queue_lane': 'stream'}, LANE_STREAM),
    ({}, {'queue_lane': None, 'reprocess_mode': 'streaming'}, LANE_MAIN),
    ({'skip_ad_detection': 1}, {}, LANE_MAIN),
    ({'detection_mode': 'cue_only'}, {}, LANE_MAIN),
    ({}, None, LANE_MAIN),
    (None, None, LANE_MAIN),
])
def test_lane_decision(podcast, episode, expected):
    assert resolve_run_lane(podcast, episode) == expected


def test_admission_lane_reads_the_rows(feeds):
    _enqueue(FEED, 'standard')
    _enqueue(FEED, 'flagged', passthrough_enabled=1)
    _enqueue(FEED, 'recut', reprocess_mode='recut')
    _enqueue(PT_FEED, 'feedpt')
    _enqueue(FEED, 'preview', lane='stream')
    assert admission.resolve_admission_lane(FEED, 'preview') == LANE_STREAM
    assert admission.resolve_admission_lane(FEED, 'standard') == LANE_MAIN
    assert admission.resolve_admission_lane(FEED, 'flagged') == LANE_LIGHT
    assert admission.resolve_admission_lane(FEED, 'recut') == LANE_LIGHT
    assert admission.resolve_admission_lane(PT_FEED, 'feedpt') == LANE_LIGHT


def test_queue_row_and_row_lookup_agree(feeds):
    for slug, eid, fields in [(FEED, 'a1b2c3d4e5f6', {}), (FEED, 'f1', {'passthrough_enabled': 1}),
                              (FEED, 'r1', {'reprocess_mode': 'recut'}), (PT_FEED, 'p1', {})]:
        _enqueue(slug, eid, **fields)
    for row in db.get_pending_queued_episodes():
        assert (admission.resolve_admission_lane(row['podcast_slug'], row['episode_id'], queue_row=row)
                == admission.resolve_admission_lane(row['podcast_slug'], row['episode_id']))


def test_light_rows_need_no_provider_account(feeds):
    _enqueue(FEED, 'recut', reprocess_mode='recut')
    _enqueue(PT_FEED, 'feedpt')
    snapshot = {'detection': {'provider_key': 'p'}}
    gates = {'review': True, 'chapters_enabled': 'true'}
    for slug, eid in ((FEED, 'recut'), (PT_FEED, 'feedpt')):
        assert admission._active_phases_for_admission(slug, eid, snapshot=snapshot, gates=gates) == {}


# --- queue leases ---

def test_stream_run_takes_a_stream_slot_not_a_main_slot(feeds):
    queue = ProcessingQueue()
    assert queue.acquire(FEED, 's1', lane=LANE_STREAM)
    assert queue.slot_count(LANE_STREAM) == 1
    assert queue.slot_count(LANE_MAIN) == 0
    assert queue.get_current(LANE_STREAM) == [(FEED, 's1')]


def test_main_full_does_not_block_a_stream(feeds):
    queue = ProcessingQueue()
    assert queue.acquire(FEED, 'm1', main_limit=1, lane=LANE_MAIN)
    assert queue.acquire(FEED, 's1', main_limit=1, lane=LANE_STREAM)


def test_stream_full_does_not_block_main_or_light(feeds):
    queue = ProcessingQueue()
    assert queue.acquire(FEED, 's1', lane=LANE_STREAM)
    assert queue.acquire(FEED, 'm1', main_limit=1, lane=LANE_MAIN)
    assert queue.acquire(PT_FEED, 'l1', lane=LANE_LIGHT)


def test_stream_lane_full_refuses_a_second_stream(feeds):
    queue = ProcessingQueue()
    assert queue.acquire(FEED, 's1', lane=LANE_STREAM)
    assert queue.acquire(FEED, 's2', lane=LANE_STREAM) is None


def test_stream_slots_setting_sets_the_bound_without_a_restart(feeds):
    queue = ProcessingQueue()
    db.set_setting('stream_slots', '2')
    assert queue.acquire(FEED, 's1', lane=LANE_STREAM)
    assert queue.acquire(FEED, 's2', lane=LANE_STREAM)
    assert queue.acquire(FEED, 's3', lane=LANE_STREAM) is None
    db.set_setting('stream_slots', '3')
    assert queue.acquire(FEED, 's3', lane=LANE_STREAM)


def test_zero_stream_slots_refuses_every_stream(feeds):
    db.set_setting('stream_slots', '0')
    assert ProcessingQueue().acquire(FEED, 's1', lane=LANE_STREAM) is None


def test_paused_refuses_a_stream(feeds):
    set_processing_paused(True, db)
    assert ProcessingQueue().acquire(FEED, 's1', lane=LANE_STREAM) is None


def test_same_episode_is_refused_across_the_stream_and_main_lanes(feeds):
    queue = ProcessingQueue()
    assert queue.acquire(FEED, 's1', lane=LANE_STREAM)
    assert queue.acquire(FEED, 's1', main_limit=5, lane=LANE_MAIN) is None


def test_main_full_does_not_block_light(feeds):
    queue = ProcessingQueue()
    assert queue.acquire(FEED, 'm1', main_limit=1, lane=LANE_MAIN)
    assert queue.acquire(PT_FEED, 'l1', lane=LANE_LIGHT)


def test_light_full_does_not_block_main(feeds):
    queue = ProcessingQueue()
    assert queue.acquire(PT_FEED, 'l1', lane=LANE_LIGHT)
    assert queue.acquire(FEED, 'm1', main_limit=1, lane=LANE_MAIN)


def test_second_light_run_is_refused(feeds):
    queue = ProcessingQueue()
    assert queue.acquire(PT_FEED, 'l1', lane=LANE_LIGHT)
    assert queue.acquire(PT_FEED, 'l2', lane=LANE_LIGHT) is None


def test_same_episode_is_refused_across_lanes(feeds):
    queue = ProcessingQueue()
    assert queue.acquire(FEED, 'e1', main_limit=1, lane=LANE_MAIN)
    assert queue.acquire(FEED, 'e1', lane=LANE_LIGHT) is None
    assert queue.acquire(PT_FEED, 'e2', lane=LANE_LIGHT)
    assert queue.acquire(PT_FEED, 'e2', main_limit=5, lane=LANE_MAIN) is None


def test_main_limit_above_one_counts_main_runs_only(feeds):
    queue = ProcessingQueue()
    assert queue.acquire(PT_FEED, 'l1', lane=LANE_LIGHT)
    assert queue.acquire(FEED, 'm1', main_limit=2, lane=LANE_MAIN)
    assert queue.acquire(FEED, 'm2', main_limit=2, lane=LANE_MAIN)
    assert queue.acquire(FEED, 'm3', main_limit=2, lane=LANE_MAIN) is None


def test_lane_is_persisted_and_recounted_from_the_table(feeds):
    queue = ProcessingQueue()
    queue.acquire(FEED, 'm1', main_limit=1, lane=LANE_MAIN)
    queue.acquire(PT_FEED, 'l1', main_limit=1, lane=LANE_LIGHT)
    ProcessingQueue._instance = None
    fresh = ProcessingQueue()
    assert fresh.slot_count(LANE_MAIN) == 1
    assert fresh.slot_count(LANE_LIGHT) == 1
    assert fresh.slot_count() == 2
    assert fresh.get_current(LANE_MAIN) == [(FEED, 'm1')]
    assert fresh.get_current(LANE_LIGHT) == [(PT_FEED, 'l1')]


def test_lane_migration_adds_the_column_with_main_default():
    import sqlite3
    conn = sqlite3.connect(':memory:')
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE processing_runs (run_id TEXT PRIMARY KEY, state TEXT)")
    conn.execute("INSERT INTO processing_runs VALUES ('r1', 'running')")
    assert db._add_column_if_missing(conn, 'processing_runs', 'lane', "TEXT NOT NULL DEFAULT 'main'",
                                     db._get_table_columns(conn, 'processing_runs'))
    assert conn.execute("SELECT lane FROM processing_runs").fetchone()['lane'] == 'main'


# --- claim by lane ---

def test_claim_by_lane(feeds):
    _enqueue(FEED, 'std')
    _enqueue(FEED, 'rec', reprocess_mode='recut')
    _enqueue(PT_FEED, 'pt')
    light = db.claim_next_queued_episode(lane=LANE_LIGHT)
    assert light['episode_id'] in {'rec', 'pt'}
    other = db.claim_next_queued_episode(lane=LANE_LIGHT)
    assert {light['episode_id'], other['episode_id']} == {'rec', 'pt'}
    assert db.claim_next_queued_episode(lane=LANE_LIGHT) is None
    assert db.claim_next_queued_episode(lane=LANE_MAIN)['episode_id'] == 'std'
    assert db.claim_next_queued_episode(lane=LANE_MAIN) is None


def test_claim_by_lane_keeps_stream_rows_out_of_main_and_light(feeds):
    _enqueue(FEED, 'std')
    _enqueue(FEED, 'pv', lane='stream')
    _enqueue(PT_FEED, 'ptpv', lane='stream')
    assert db.has_claimable_queued_episode(lane=LANE_STREAM)
    streams = {db.claim_next_queued_episode(lane=LANE_STREAM)['episode_id'] for _ in range(2)}
    assert streams == {'pv', 'ptpv'}
    assert db.claim_next_queued_episode(lane=LANE_STREAM) is None
    assert db.claim_next_queued_episode(lane=LANE_LIGHT) is None
    assert db.claim_next_queued_episode(lane=LANE_MAIN)['episode_id'] == 'std'


def test_claim_without_a_lane_takes_any(feeds):
    _enqueue(PT_FEED, 'pt')
    assert db.claim_next_queued_episode()['episode_id'] == 'pt'


def test_claim_keeps_priority_order_within_a_lane(feeds):
    _enqueue(FEED, 'low')
    _enqueue(FEED, 'high')
    db.set_queue_row_priority(FEED, 'high', priority=50)
    assert db.claim_next_queued_episode(lane=LANE_MAIN)['episode_id'] == 'high'


def test_claim_lane_still_honours_the_blocked_exclusion(feeds):
    _enqueue(PT_FEED, 'pt1')
    _enqueue(PT_FEED, 'pt2')
    claimed = db.claim_next_queued_episode(exclude_episodes={(PT_FEED, 'pt1')}, lane=LANE_LIGHT)
    assert claimed['episode_id'] == 'pt2'
    assert db.claim_next_queued_episode(exclude_episodes={(PT_FEED, 'pt1')}, lane=LANE_LIGHT) is None


def test_claim_keeps_queue_order_across_feeds_within_a_lane(feeds):
    db.create_podcast('lane-feed-two', 'https://example.com/two.xml', title='Two')
    try:
        _enqueue(FEED, 'a1')
        _enqueue(FEED, 'a2')
        _enqueue('lane-feed-two', 'b1')
        order = [db.claim_next_queued_episode(lane=LANE_MAIN)['episode_id'] for _ in range(3)]
        assert order == ['a1', 'a2', 'b1']
    finally:
        db.get_connection().execute("DELETE FROM auto_process_queue")
        db.get_connection().commit()
        db.delete_podcast('lane-feed-two')


# --- dispatcher ---

def _drive(monkeypatch, max_episodes, timeout=5):
    """Run the dispatcher; every claimed run takes its lane's lease and finishes when released by the test."""
    registry = ProcessingQueue()
    release = threading.Event()

    def fake_wait(queue_id, slug, episode_id, run_ids):
        if not release.wait(timeout):
            return
        registry.release(run_ids.pop((slug, episode_id)))
        db.close_claimed_queue_row(queue_id, 'completed')

    thread, stop, started = start_dispatcher(
        monkeypatch, db, lambda: pool(max_episodes), fake_wait, main_limit=max_episodes)
    return started, release, stop, thread


def _wait_for(predicate, timeout=3):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return False


def _finish(release, stop, thread):
    release.set()
    stop.set()
    thread.join(5)


def test_dispatcher_starts_a_light_job_while_the_main_lane_is_full(feeds, monkeypatch):
    _enqueue(FEED, 'std1')
    _enqueue(FEED, 'std2')
    _enqueue(PT_FEED, 'pt1')
    started, release, stop, thread = _drive(monkeypatch, max_episodes=1)
    try:
        assert _wait_for(lambda: {s[2] for s in started} == {LANE_MAIN, LANE_LIGHT})
        time.sleep(0.3)
        assert sorted((s[1], s[2]) for s in started) == [('pt1', LANE_LIGHT), ('std1', LANE_MAIN)]
        pending = {r['episode_id'] for r in db.get_pending_queued_episodes()}
        assert pending == {'std2'}
    finally:
        _finish(release, stop, thread)


def test_dispatcher_starts_main_while_a_light_job_runs_and_serialises_light(feeds, monkeypatch):
    _enqueue(PT_FEED, 'pt1')
    _enqueue(PT_FEED, 'pt2')
    _enqueue(FEED, 'std1')
    started, release, stop, thread = _drive(monkeypatch, max_episodes=1)
    try:
        assert _wait_for(lambda: len(started) == 2)
        time.sleep(0.3)
        lanes = sorted(s[2] for s in started)
        assert lanes == [LANE_LIGHT, LANE_MAIN]
        assert {r['episode_id'] for r in db.get_pending_queued_episodes()} == {'pt2'}
        release.set()
        assert _wait_for(lambda: len(started) == 3)
    finally:
        _finish(release, stop, thread)


def test_dispatcher_does_not_start_a_standard_job_behind_a_full_main_lane(feeds, monkeypatch):
    registry = ProcessingQueue()
    held = registry.acquire(FEED, 'running', main_limit=1, lane=LANE_MAIN)
    _enqueue(FEED, 'std1')
    started, release, stop, thread = _drive(monkeypatch, max_episodes=1)
    try:
        time.sleep(0.5)
        assert started == []
    finally:
        _finish(release, stop, thread)
        registry.release(held)


def test_dispatcher_starts_a_stream_while_main_is_full_and_the_schedule_is_closed(feeds, monkeypatch):
    monkeypatch.setattr(background, 'is_schedule_closed', lambda *_: True)
    _enqueue(FEED, 'std1')
    _enqueue(FEED, 'pv1', lane='stream')
    started, release, stop, thread = _drive(monkeypatch, max_episodes=1)
    try:
        assert _wait_for(lambda: len(started) == 1)
        time.sleep(0.3)
        assert started == [(FEED, 'pv1', LANE_STREAM)]
        assert {r['episode_id'] for r in db.get_pending_queued_episodes()} == {'std1'}
    finally:
        _finish(release, stop, thread)


def test_dispatcher_holds_a_stream_while_processing_is_paused(feeds, monkeypatch):
    set_processing_paused(True, db)
    _enqueue(FEED, 'pv1', lane='stream')
    started, release, stop, thread = _drive(monkeypatch, max_episodes=1)
    try:
        time.sleep(0.5)
        assert started == []
    finally:
        _finish(release, stop, thread)


def test_dispatcher_starts_nothing_in_a_full_stream_lane(feeds, monkeypatch):
    registry = ProcessingQueue()
    held = registry.acquire(FEED, 'running', lane=LANE_STREAM)
    _enqueue(FEED, 'pv1', lane='stream')
    started, release, stop, thread = _drive(monkeypatch, max_episodes=1)
    try:
        time.sleep(0.5)
        assert started == []
    finally:
        _finish(release, stop, thread)
        registry.release(held)


def test_dispatcher_queues_a_stamped_row_as_a_normal_run_when_slots_are_zero(feeds, monkeypatch):
    db.set_setting('stream_slots', '0')
    _enqueue(FEED, 'pv1', lane='stream')
    started, release, stop, thread = _drive(monkeypatch, max_episodes=1)
    try:
        assert _wait_for(lambda: started == [(FEED, 'pv1', LANE_MAIN)])
        assert db.get_episode_state(FEED, 'pv1')['reprocess_mode'] is None
    finally:
        _finish(release, stop, thread)


# --- start_background_processing picks the lane ---

def _patched_start(monkeypatch):
    import main_app.processing as processing
    monkeypatch.setattr(processing, 'get_pool', lambda: pool(1))
    monkeypatch.setattr(processing, 'is_background_follower', lambda: False)
    monkeypatch.setattr(processing.threading, 'Thread', lambda **k: type('T', (), {'start': lambda self: None})())
    return processing


def _release_jobs():
    ProcessingQueue().clear_all()
    for job in main_app.status_service.get_status().jobs:
        main_app.status_service.complete_job(job.slug, job.episode_id)


def test_stream_start_ignores_a_closed_schedule_but_a_main_start_does_not(feeds, monkeypatch):
    processing = _patched_start(monkeypatch)
    monkeypatch.setattr(processing, 'is_schedule_closed', lambda *_: True)
    _enqueue(FEED, 'pv', lane='stream')
    _enqueue(FEED, 'std')
    try:
        assert processing.start_background_processing(
            FEED, 'pv', 'https://example.com/e.mp3', 't', 'p', 'd', None) == (True, 'started')
        assert ProcessingQueue().get_current(LANE_STREAM) == [(FEED, 'pv')]
        assert processing.start_background_processing(
            FEED, 'std', 'https://example.com/e.mp3', 't', 'p', 'd', None) == (False, 'outside_schedule')
    finally:
        _release_jobs()


def test_stream_start_is_refused_while_paused_or_draining(feeds, monkeypatch):
    processing = _patched_start(monkeypatch)
    _enqueue(FEED, 'pv', lane='stream')
    try:
        set_processing_paused(True, db)
        assert processing.start_background_processing(
            FEED, 'pv', 'https://example.com/e.mp3', 't', 'p', 'd', None) == (False, 'processing_paused')
        set_processing_paused(False, db)
        monkeypatch.setattr(processing.shutdown_event, 'is_set', lambda: True)
        assert processing.start_background_processing(
            FEED, 'pv', 'https://example.com/e.mp3', 't', 'p', 'd', None) == (False, 'shutdown_draining')
    finally:
        _release_jobs()


def test_stream_start_is_refused_on_a_rate_limit_hold(feeds, monkeypatch):
    processing = _patched_start(monkeypatch)
    monkeypatch.setattr(admission, '_required_providers_for_admission', lambda *a, **k: None)
    monkeypatch.setattr(processing, 'is_queue_paused', lambda *a, **k: True)
    _enqueue(FEED, 'pv', lane='stream')
    try:
        assert processing.start_background_processing(
            FEED, 'pv', 'https://example.com/e.mp3', 't', 'p', 'd', None) == (False, 'rate_limit_paused')
    finally:
        _release_jobs()


def test_stream_start_with_no_free_slot_reports_queue_busy_without_touching_main(feeds, monkeypatch):
    processing = _patched_start(monkeypatch)
    registry = ProcessingQueue()
    registry.acquire(FEED, 'other', lane=LANE_STREAM)
    _enqueue(FEED, 'pv', lane='stream')
    try:
        assert processing.start_background_processing(
            FEED, 'pv', 'https://example.com/e.mp3', 't', 'p', 'd', None) == (False, f'queue_busy:{FEED}:other')
        assert registry.slot_count(LANE_MAIN) == 0
    finally:
        _release_jobs()


def test_start_acquires_the_light_lane_for_passthrough(feeds, monkeypatch):
    import main_app.processing as processing
    monkeypatch.setattr(processing, 'get_pool', lambda: pool(1))
    monkeypatch.setattr(processing, 'is_background_follower', lambda: False)
    monkeypatch.setattr(processing.threading, 'Thread', lambda **k: type('T', (), {'start': lambda self: None})())
    registry = ProcessingQueue()
    registry.acquire(FEED, 'running', main_limit=1, lane=LANE_MAIN)
    try:
        started, reason = processing.start_background_processing(
            PT_FEED, 'pt1', 'https://example.com/e.mp3', 't', 'p', 'd', None)
        assert (started, reason) == (True, 'started')
        assert registry.get_current(LANE_LIGHT) == [(PT_FEED, 'pt1')]
        started, reason = processing.start_background_processing(
            PT_FEED, 'pt2', 'https://example.com/e.mp3', 't', 'p', 'd', None)
        assert started is False
        assert reason == f'queue_busy:{PT_FEED}:pt1'
        started, reason = processing.start_background_processing(
            FEED, 'std', 'https://example.com/e.mp3', 't', 'p', 'd', None)
        assert started is False
        assert reason == f'queue_busy:{FEED}:running'
    finally:
        registry.clear_all()
        for job in main_app.status_service.get_status().jobs:
            main_app.status_service.complete_job(job.slug, job.episode_id)


# --- accounting is lane-independent ---

def _run_passthrough_in_lane(lane, episode_id, tmp_path, monkeypatch):
    from unittest.mock import patch
    import main_app.processing as processing
    from main_app.pipeline import common, finalize, recut, transcribe
    audio = tmp_path / f'{episode_id}.mp3'
    audio.write_bytes(b'ID3' + b'\0' * 2048)
    registry = ProcessingQueue()
    run_id = registry.acquire(PT_FEED, episode_id, lane=lane, main_limit=5)
    assert run_id
    _enqueue(PT_FEED, episode_id)
    with patch.object(transcribe, '_download_episode_audio', return_value=str(audio)), \
         patch.object(recut, 'get_audio_codec', return_value='mp3'), \
         patch.object(processing.audio_processor, 'get_audio_duration', return_value=120.0), \
         patch.object(recut.passthrough_assets, 'import_upstream_assets', return_value={}), \
         patch.object(common, '_refresh_rss_for_slug'), \
         patch.object(finalize, '_refresh_rss_for_slug', create=True):
        processing._process_episode_background(
            PT_FEED, episode_id, 'https://example.com/e.mp3', 'T', 'P', None, None,
            cancel_event=threading.Event(), run_id=run_id)
    rows = db.get_connection().execute(
        "SELECT status, ads_detected, reprocess_number, input_tokens, output_tokens, llm_cost, "
        "audio_cues_detected, processing_stats_json FROM processing_history "
        "WHERE podcast_slug = ? AND episode_id = ?", (PT_FEED, episode_id)).fetchall()
    history = []
    for row in rows:
        entry = dict(row)
        stats = json.loads(entry.pop('processing_stats_json') or '{}')
        entry['stats_mode'] = stats.get('mode')
        entry['stats_keys'] = sorted(stats)
        history.append(entry)
    state = db.get_connection().execute(
        "SELECT state FROM processing_runs WHERE run_id = ?", (run_id,)).fetchone()['state']
    episode = db.get_episode(PT_FEED, episode_id)
    return [dict(r) for r in history], state, episode['status']


def test_light_lane_passthrough_records_what_a_main_lane_run_records(feeds, tmp_path, monkeypatch):
    light = _run_passthrough_in_lane(LANE_LIGHT, 'a1b2c3d4e5f6', tmp_path, monkeypatch)
    main = _run_passthrough_in_lane(LANE_MAIN, 'a1b2c3d4e5f7', tmp_path, monkeypatch)
    assert light == main
    history, state, status = light
    assert len(history) == 1 and history[0]['status'] == 'completed'
    assert history[0]['stats_mode'] == 'passthrough'
    assert state == 'finished'
    assert status == 'processed'


# --- explicit detection reprocess on a pass-through feed (#1215) ---

def _flag_override(slug, episode_id):
    db.get_connection().execute(
        "UPDATE episodes SET passthrough_enabled = 0, reprocess_mode = 'reprocess' WHERE episode_id = ? "
        "AND podcast_id = (SELECT id FROM podcasts WHERE slug = ?)", (episode_id, slug))
    db.get_connection().commit()


def test_overridden_run_is_main_in_python_sql_and_queue_row(feeds):
    _enqueue(PT_FEED, 'plain')
    _enqueue(PT_FEED, 'over')
    _flag_override(PT_FEED, 'over')
    assert admission.resolve_admission_lane(PT_FEED, 'plain') == LANE_LIGHT
    assert admission.resolve_admission_lane(PT_FEED, 'over') == LANE_MAIN
    for row in db.get_pending_queued_episodes():
        assert (admission.resolve_admission_lane(row['podcast_slug'], row['episode_id'], queue_row=row)
                == admission.resolve_admission_lane(row['podcast_slug'], row['episode_id']))
    assert db.claim_next_queued_episode(lane=LANE_MAIN)['episode_id'] == 'over'
    assert db.claim_next_queued_episode(lane=LANE_MAIN) is None
    assert db.claim_next_queued_episode(lane=LANE_LIGHT)['episode_id'] == 'plain'


def test_overridden_run_needs_provider_accounts(feeds):
    _enqueue(PT_FEED, 'over')
    _flag_override(PT_FEED, 'over')
    snapshot = {'detection': {'provider_key': 'p'}}
    gates = {'review': True, 'chapters_enabled': 'true'}
    assert admission._active_phases_for_admission(PT_FEED, 'over', snapshot=snapshot, gates=gates) != {}


# --- the claimed lane is carried through, not re-resolved ---

def test_claimed_light_row_starts_in_the_light_lane_even_if_the_flag_changes(feeds, monkeypatch):
    from unittest.mock import MagicMock
    _enqueue(PT_FEED, 'flip')
    queued = db.claim_next_queued_episode(lane=LANE_LIGHT)
    assert queued['episode_id'] == 'flip'
    _flag_override(PT_FEED, 'flip')
    assert admission.resolve_admission_lane(PT_FEED, 'flip') == LANE_MAIN
    start = MagicMock(return_value=(False, 'queue_busy'))
    monkeypatch.setattr('main_app.processing.start_background_processing', start)
    assert background._run_claimed_episode(queued, set(), LANE_LIGHT) == 'bounced'
    assert start.call_args.kwargs['lane'] == LANE_LIGHT


def test_start_with_a_claimed_lane_does_not_resolve_it_again(feeds, monkeypatch):
    import main_app.processing as processing
    monkeypatch.setattr(processing, 'get_pool', lambda: pool(1))
    monkeypatch.setattr(processing, 'is_background_follower', lambda: False)
    monkeypatch.setattr(processing.threading, 'Thread', lambda **k: type('T', (), {'start': lambda self: None})())
    monkeypatch.setattr(admission, 'resolve_admission_lane', lambda *a, **k: pytest.fail('resolved again'))
    registry = ProcessingQueue()
    try:
        assert processing.start_background_processing(
            FEED, 'std', 'https://example.com/e.mp3', 't', 'p', 'd', None, lane=LANE_LIGHT) == (True, 'started')
        assert registry.get_current(LANE_LIGHT) == [(FEED, 'std')]
    finally:
        registry.clear_all()
        for job in main_app.status_service.get_status().jobs:
            main_app.status_service.complete_job(job.slug, job.episode_id)


# --- SQL twin of the lane rule over the tri-state flag ---

@pytest.mark.parametrize('feed_slug', [FEED, PT_FEED])
@pytest.mark.parametrize('flag', [1, 0, None])
@pytest.mark.parametrize('mode', [None, 'recut', 'reprocess'])
def test_sql_lane_matches_python_lane(feeds, feed_slug, flag, mode):
    _enqueue(feed_slug, 'x1', passthrough_enabled=flag, reprocess_mode=mode)
    podcast = db.get_podcast_row(feed_slug)
    expected = resolve_run_lane(podcast, db.get_episode_state(feed_slug, 'x1'))
    for other in {LANE_MAIN, LANE_LIGHT, LANE_STREAM} - {expected}:
        assert not db.has_claimable_queued_episode(lane=other)
        assert db.claim_next_queued_episode(lane=other) is None
    assert db.has_claimable_queued_episode(lane=expected)
    assert db.claim_next_queued_episode(lane=expected)['episode_id'] == 'x1'


@pytest.mark.parametrize('feed_slug', [FEED, PT_FEED])
def test_a_stream_row_is_claimed_by_the_stream_lane_only(feeds, feed_slug):
    _enqueue(feed_slug, 'pv', lane='stream')
    for other in (LANE_MAIN, LANE_LIGHT):
        assert not db.has_claimable_queued_episode(lane=other)
        assert db.claim_next_queued_episode(lane=other) is None
    assert db.has_claimable_queued_episode(lane=LANE_STREAM)
    assert db.claim_next_queued_episode(lane=LANE_STREAM)['lane'] == 'stream'


def test_the_stream_lane_never_claims_an_ordinary_row(feeds):
    _enqueue(FEED, 'std')
    assert not db.has_claimable_queued_episode(lane=LANE_STREAM)
    assert db.claim_next_queued_episode(lane=LANE_STREAM) is None


def test_the_lane_column_reaches_the_queue_listings_and_admission(feeds):
    _enqueue(FEED, 'pv', lane='stream')
    _enqueue(FEED, 'std')
    assert admission.resolve_admission_lane(FEED, 'pv') == LANE_STREAM
    assert {r['episode_id']: r['queue_lane'] for r in db.get_pending_queued_episodes()} == {
        'pv': 'stream', 'std': None}
    pending, _ = db.list_queue_rows('pending')
    assert {r['episode_id']: r['queue_lane'] for r in pending} == {'pv': 'stream', 'std': None}
    for row in db.get_pending_queued_episodes():
        assert (admission.resolve_admission_lane(row['podcast_slug'], row['episode_id'], queue_row=row)
                == admission.resolve_admission_lane(row['podcast_slug'], row['episode_id']))


def test_an_ordinary_upsert_replaces_a_stream_lane(feeds):
    _enqueue(FEED, 'pv', lane='stream')
    db.upsert_episode_for_processing(FEED, 'pv', 'https://example.com/e.mp3', title='pv')
    assert db.get_queue_row_lane(FEED, 'pv') is None


def test_queue_row_without_an_episodes_row_follows_the_feed(feeds):
    db.upsert_episode_for_processing(PT_FEED, 'bare', 'https://example.com/e.mp3', title='bare')
    db.upsert_episode_for_processing(FEED, 'bare2', 'https://example.com/e.mp3', title='bare2')
    db.get_connection().execute("DELETE FROM episodes WHERE episode_id IN ('bare', 'bare2')")
    db.get_connection().commit()
    assert db.claim_next_queued_episode(lane=LANE_LIGHT)['episode_id'] == 'bare'
    assert db.claim_next_queued_episode(lane=LANE_MAIN)['episode_id'] == 'bare2'


def test_has_claimable_is_a_plain_read_of_the_lane(feeds):
    assert not db.has_claimable_queued_episode(lane=LANE_LIGHT)
    _enqueue(FEED, 'std')
    assert not db.has_claimable_queued_episode(lane=LANE_LIGHT)
    assert db.has_claimable_queued_episode(lane=LANE_MAIN)
    assert not db.has_claimable_queued_episode({(FEED, 'std')}, lane=LANE_MAIN)
    assert not db.get_connection().in_transaction


def test_dispatcher_does_not_open_a_claim_for_an_empty_lane(feeds, monkeypatch):
    calls = []
    real = db.claim_next_queued_episode
    monkeypatch.setattr(db, 'claim_next_queued_episode', lambda **kw: (calls.append(kw['lane']), real(**kw))[1])
    _enqueue(FEED, 'std1')
    started, release, stop, thread = _drive(monkeypatch, max_episodes=1)
    try:
        assert _wait_for(lambda: len(started) == 1)
        time.sleep(0.3)
        assert calls == [LANE_MAIN]
    finally:
        _finish(release, stop, thread)


def test_claim_still_orders_by_the_queue_index(feeds):
    _enqueue(FEED, 'std1')
    for lane in (LANE_MAIN, LANE_LIGHT):
        cte, params = db._ordered_pending(skip_dormant=True, lane=lane)
        plan = ' | '.join(row['detail'] for row in db.get_connection().execute(
            f"EXPLAIN QUERY PLAN {cte} SELECT q.id FROM ordered o JOIN auto_process_queue q ON q.id = o.id "  # noqa: S608
            "ORDER BY o.priority DESC, o.sort_created_at ASC, o.sort_id ASC LIMIT 1", params))
        assert 'idx_queue_status' in plan


def test_shutdown_stops_claims_in_both_lanes_and_lets_both_runs_end(feeds, monkeypatch):
    _enqueue(FEED, 'std1')
    _enqueue(PT_FEED, 'pt1')
    started, release, stop, thread = _drive(monkeypatch, max_episodes=1)
    try:
        assert _wait_for(lambda: len(started) == 2)
        _enqueue(FEED, 'std2')
        _enqueue(PT_FEED, 'pt2')
        stop.set()
        release.set()
        thread.join(5)
        assert not thread.is_alive()
        assert len(started) == 2
        assert {r['episode_id'] for r in db.get_pending_queued_episodes()} == {'std2', 'pt2'}
        assert _wait_for(lambda: ProcessingQueue().slot_count() == 0)
    finally:
        _finish(release, stop, thread)


def test_follower_stream_start_checks_rate_limit_hold_before_queue_only(feeds, monkeypatch):
    import main_app.processing as processing
    monkeypatch.setattr(processing, 'is_background_follower', lambda: True)
    monkeypatch.setattr(processing.admission, '_required_providers_for_admission',
                        lambda slug, eid: [('claude', 'primary')])
    monkeypatch.setattr(processing, 'enforce_provider_rate_limit', lambda *a, **k: None)
    monkeypatch.setattr(processing, 'is_queue_paused', lambda *a, **k: True)

    assert processing.start_background_processing(
        FEED, 'rl1', 'https://example.com/e.mp3', 't', 'p', 'd', None,
        lane=LANE_STREAM) == (False, 'rate_limit_paused')


def test_is_processing_filters_by_lane(feeds):
    queue = ProcessingQueue()
    try:
        assert queue.acquire(FEED, 'ep1', lane=LANE_MAIN) is not None
        assert queue.is_processing(FEED, 'ep1') is True
        assert queue.is_processing(FEED, 'ep1', lane=LANE_MAIN) is True
        assert queue.is_processing(FEED, 'ep1', lane=LANE_STREAM) is False
    finally:
        queue.clear_all()


def test_admission_explanation_skips_schedule_for_stream_lane_rows(feeds):
    closed_schedule = {'open': False, 'nextChangeAt': '2026-01-01T08:00:00Z'}
    stream_info = admission.admission_explanation(
        db, FEED, 'ep1', queue_row={'queue_lane': LANE_STREAM},
        paused=False, schedule=closed_schedule)
    main_info = admission.admission_explanation(
        db, FEED, 'ep1', queue_row={'queue_lane': LANE_MAIN},
        paused=False, schedule=closed_schedule)
    assert stream_info['reason'] != 'outside_schedule'
    assert main_info['blocked'] is True and main_info['reason'] == 'outside_schedule'


def test_cancelling_normal_run_on_streamed_episode_closes_queue_row(feeds):
    from utils.constants import CANCELED_ERROR_MESSAGE
    _enqueue(FEED, 'st1')
    claimed = db.claim_next_queued_episode(lane=LANE_MAIN)
    assert claimed is not None
    db.upsert_episode(FEED, 'st1', status='streamed', error_message=CANCELED_ERROR_MESSAGE)
    background._wait_for_claimed_episode(claimed['id'], FEED, 'st1')
    assert db.get_queue_row_status(claimed['id']) == 'completed'
