"""Background job registry, run state, run hand-off and the /system/jobs routes."""
import json
import threading

import pytest

from tests.app_bootstrap import bootstrap
bootstrap('system_jobs_test_')

import system_jobs
from main_app import background
from tools import reviewer_calibration as calib
from youtube import download as yt_download, metadata as yt_metadata

JOBS_URL = '/api/v1/system/jobs'
LEAKY_KEY = 'sk-test-' + '1234567890abcdef'
LEAKY_URL = 'https://user:' + 'secret@example.com/v1?api_key=' + LEAKY_KEY
LEADER_TRIGGERS = ('stuck_processing_reset', 'failed_queue_retry',
                   'youtube_metadata_backfill', 'community_outbox_drain')


@pytest.fixture
def db(app_client):
    from api import get_database
    database = get_database()
    _reset(database)
    with app_client.session_transaction() as sess:
        sess['authenticated'] = True
    app_client.get('/api/v1/auth/status')
    yield database
    _reset(database)


def _reset(database):
    system_jobs._STATE.clear()
    system_jobs._dirty = False
    database.clear_setting(system_jobs.STATE_SETTING)
    database.clear_setting(system_jobs.CALIBRATION_SETTING)
    for name in system_jobs.JOBS:
        database.clear_setting(f'{system_jobs.REQUEST_PREFIX}{name}')


def test_registry_lists_the_planned_jobs_and_triggerable_flags():
    assert list(system_jobs.JOBS) == [
        'stuck_processing_reset', 'failed_queue_retry', 'queue_hygiene', 'requested_delete_sweep',
        'orphan_directory_sweep', 'offline_queue', 'rate_limit_hold', 'sponsorblock_watch',
        'youtube_metadata_backfill', 'community_outbox_drain', 'geo_lookup',
        'deferred_upgrade_steps', 'stream_settle', 'stream_file_sweep', 'reviewer_calibration']
    triggerable = {name for name, (_, flag) in system_jobs.JOBS.items() if flag}
    assert triggerable == {'stuck_processing_reset', 'failed_queue_retry', 'reviewer_calibration',
                           'youtube_metadata_backfill', 'community_outbox_drain'}
    assert set(system_jobs.LEADER_JOBS) == set(LEADER_TRIGGERS)


def test_record_run_alone_does_not_write_the_setting(db):
    system_jobs.record_run('geo_lookup', True)
    assert db.get_setting(system_jobs.STATE_SETTING) is None


def test_record_flush_read_round_trip(db):
    system_jobs.record_run('geo_lookup', True, '3 rows reset')
    system_jobs.record_run('offline_queue', False, 'x' * 500)
    system_jobs.flush(db)
    state = system_jobs.read_state(db)
    assert state['geo_lookup']['lastOk'] is True
    assert state['geo_lookup']['lastDetail'] == '3 rows reset'
    assert state['geo_lookup']['lastRunAt']
    assert state['offline_queue']['lastOk'] is False
    assert len(state['offline_queue']['lastDetail']) == system_jobs.DETAIL_MAX


def test_flush_writes_only_when_something_was_recorded(db):
    system_jobs.flush(db)
    assert db.get_setting(system_jobs.STATE_SETTING) is None


def test_flush_keeps_entries_from_an_earlier_leader(db):
    db.set_setting(system_jobs.STATE_SETTING, json.dumps(
        {'queue_hygiene': {'lastRunAt': 'earlier', 'lastOk': True, 'lastDetail': None}}))
    system_jobs.record_run('geo_lookup', True)
    system_jobs.flush(db)
    assert set(system_jobs.read_state(db)) == {'queue_hygiene', 'geo_lookup'}


def test_track_records_success_with_detail_and_failure_with_reraise(db):
    with system_jobs.track('failed_queue_retry') as run:
        run.detail = '2 rows reset'
    with pytest.raises(ValueError):
        with system_jobs.track('queue_hygiene'):
            raise ValueError('boom')
    system_jobs.flush(db)
    state = system_jobs.read_state(db)
    assert state['failed_queue_retry']['lastDetail'] == '2 rows reset'
    assert state['queue_hygiene']['lastOk'] is False
    assert 'boom' in state['queue_hygiene']['lastDetail']


def test_request_and_take_hand_off_including_a_duplicate(db):
    system_jobs.request_run(db, 'failed_queue_retry')
    first = db.get_setting('job_run_requested:failed_queue_retry')
    system_jobs.request_run(db, 'failed_queue_retry')
    system_jobs.request_run(db, 'community_outbox_drain')
    assert db.get_setting('job_run_requested:failed_queue_retry') == first
    assert system_jobs.take_requested(db) == ['failed_queue_retry', 'community_outbox_drain']
    assert system_jobs.take_requested(db) == []
    assert db.get_setting('job_run_requested:failed_queue_retry') is None


def test_status_payload_shape(app_client, db):
    system_jobs.record_run('geo_lookup', True, '1 looked up')
    system_jobs.flush(db)
    system_jobs.request_run(db, 'stuck_processing_reset')
    body = app_client.get(JOBS_URL).get_json()
    assert [j['name'] for j in body['jobs']] == list(system_jobs.JOBS)
    by_name = {j['name']: j for j in body['jobs']}
    assert set(by_name['geo_lookup']) == {
        'name', 'description', 'triggerable', 'lastRunAt', 'lastOk', 'lastDetail', 'requestedAt'}
    assert by_name['geo_lookup']['lastDetail'] == '1 looked up'
    assert by_name['geo_lookup']['triggerable'] is False
    assert by_name['stuck_processing_reset']['requestedAt']
    assert by_name['queue_hygiene']['lastRunAt'] is None
    assert by_name['queue_hygiene']['requestedAt'] is None


def test_calibration_status_comes_from_the_calibration_setting(app_client, db):
    db.set_setting(system_jobs.CALIBRATION_SETTING, json.dumps(
        {'model': 'm', 'agreement': 0.875, 'ran_at': '2026-01-02T03:04:05Z'}))
    job = {j['name']: j for j in app_client.get(JOBS_URL).get_json()['jobs']}['reviewer_calibration']
    assert job['lastRunAt'] == '2026-01-02T03:04:05Z'
    assert job['lastOk'] is True
    assert job['lastDetail'] == 'agreement 0.875'
    assert job['requestedAt'] is None


def _calibration_job(app_client, db, stored):
    db.set_setting(system_jobs.CALIBRATION_SETTING, json.dumps(stored))
    jobs = {j['name']: j for j in app_client.get(JOBS_URL).get_json()['jobs']}
    return jobs['reviewer_calibration']


def test_calibration_below_threshold_is_not_ok_and_counts_cases(app_client, db):
    cases = [{'agree': True}] * 5 + [{'agree': False}] * 3
    job = _calibration_job(app_client, db, {
        'agreement': 0.625, 'ran_at': '2026-01-02T03:04:05Z', 'cases': cases})
    assert job['lastOk'] is False
    assert job['lastDetail'] == '5 of 8 cases agreed, agreement 0.625'


def test_calibration_at_threshold_is_ok(app_client, db):
    cases = [{'agree': True}] * 6 + [{'agree': False}] * 2
    job = _calibration_job(app_client, db, {
        'agreement': 0.75, 'ran_at': '2026-01-02T03:04:05Z', 'cases': cases})
    assert job['lastOk'] is True
    assert job['lastDetail'] == '6 of 8 cases agreed, agreement 0.750'


def test_calibration_error_record_is_a_failed_run(app_client, db):
    job = _calibration_job(app_client, db, {
        'ran_at': '2026-01-02T03:04:05Z', 'error': 'RuntimeError: llm unreachable'})
    assert job['lastOk'] is False
    assert job['lastDetail'] == 'RuntimeError: llm unreachable'
    assert job['lastRunAt'] == '2026-01-02T03:04:05Z'


def test_runtime_state_is_not_exposed_through_settings_or_config_export(app_client, db):
    system_jobs.record_run('geo_lookup', True)
    system_jobs.flush(db)
    system_jobs.request_run(db, 'failed_queue_retry')
    for url in ('/api/v1/settings', '/api/v1/system/config-export'):
        text = app_client.get(url).get_data(as_text=True)
        assert system_jobs.STATE_SETTING not in text
        assert system_jobs.REQUEST_PREFIX not in text


@pytest.mark.parametrize('name', LEADER_TRIGGERS)
def test_run_hands_a_leader_job_off_and_a_duplicate_is_still_202(app_client, db, name):
    first = app_client.post(f'{JOBS_URL}/{name}/run')
    assert first.status_code == 202
    assert first.get_json() == {'name': name, 'requested': True}
    stamp = db.get_setting(f'job_run_requested:{name}')
    assert stamp
    assert app_client.post(f'{JOBS_URL}/{name}/run').status_code == 202
    assert db.get_setting(f'job_run_requested:{name}') == stamp


def test_run_unknown_job_is_404(app_client, db):
    assert app_client.post(f'{JOBS_URL}/no_such_job/run').status_code == 404


def test_run_job_that_is_not_triggerable_is_409(app_client, db):
    response = app_client.post(f'{JOBS_URL}/queue_hygiene/run')
    assert response.status_code == 409
    assert 'error' in response.get_json()
    assert db.get_setting('job_run_requested:queue_hygiene') is None


def test_run_calibration_runs_in_this_worker_with_force(app_client, db, monkeypatch):
    calls = []
    monkeypatch.setattr('api.system.trigger_reviewer_calibration',
                        lambda database, previous, **kw: calls.append((previous, kw)) or object())
    response = app_client.post(f'{JOBS_URL}/reviewer_calibration/run')
    assert response.status_code == 202
    assert calls == [(None, {'force': True})]
    assert db.get_setting('job_run_requested:reviewer_calibration') is None


def test_run_calibration_refused_is_409(app_client, db, monkeypatch):
    monkeypatch.setattr('api.system.trigger_reviewer_calibration', lambda *a, **kw: None)
    response = app_client.post(f'{JOBS_URL}/reviewer_calibration/run')
    assert response.status_code == 409
    assert 'error' in response.get_json()


def test_run_is_rate_limited(app_client, db):
    codes = [app_client.post(f'{JOBS_URL}/stuck_processing_reset/run').status_code for _ in range(7)]
    assert codes[:6] == [202] * 6
    assert codes[6] == 429


def _failed_row(database, slug, episode_id, retry_count, minutes_ago, attempts=1):
    database.create_podcast(slug, f'https://example.com/{slug}.xml', slug)
    database.upsert_episode(slug, episode_id, original_url=f'https://example.com/{episode_id}.mp3',
                            status='failed', retry_count=retry_count)
    conn = database.get_connection()
    conn.execute(
        """INSERT INTO auto_process_queue
           (podcast_id, episode_id, original_url, title, status, attempts, updated_at)
           VALUES (?, ?, ?, 'T', 'failed', ?, datetime('now', ?))""",
        (database.get_podcast_by_slug(slug)['id'], episode_id,
         f'https://example.com/{episode_id}.mp3', attempts, f'-{minutes_ago} minutes'))
    conn.commit()


def _statuses(database):
    rows = database.get_connection().execute(
        'SELECT episode_id, status FROM auto_process_queue').fetchall()
    return {r['episode_id']: r['status'] for r in rows}


def test_reset_failed_queue_items_default_keeps_backoff_window_and_limit(temp_db):
    _failed_row(temp_db, 'p-soon', 'a1b2c3d4e5f1', 0, 1)
    _failed_row(temp_db, 'p-old', 'a1b2c3d4e5f2', 0, 60 * 60)
    _failed_row(temp_db, 'p-over', 'a1b2c3d4e5f3', 5, 120)
    _failed_row(temp_db, 'p-due', 'a1b2c3d4e5f4', 0, 10)
    assert temp_db.reset_failed_queue_items(max_retries=4) == 1
    assert _statuses(temp_db) == {'a1b2c3d4e5f1': 'failed', 'a1b2c3d4e5f2': 'failed',
                                  'a1b2c3d4e5f3': 'failed', 'a1b2c3d4e5f4': 'pending'}


def test_reset_failed_queue_items_force_ignores_backoff_and_window_but_not_the_limit(temp_db):
    _failed_row(temp_db, 'p-soon', 'a1b2c3d4e5f1', 0, 1)
    _failed_row(temp_db, 'p-old', 'a1b2c3d4e5f2', 0, 60 * 60)
    _failed_row(temp_db, 'p-over', 'a1b2c3d4e5f3', 5, 120)
    assert temp_db.reset_failed_queue_items(max_retries=4, force=True) == 2
    assert _statuses(temp_db) == {'a1b2c3d4e5f1': 'pending', 'a1b2c3d4e5f2': 'pending',
                                  'a1b2c3d4e5f3': 'failed'}


class _Settings:
    def __init__(self, on_change):
        self.on_change = on_change

    def get_setting_bool(self, key, default=True):
        return self.on_change


@pytest.fixture
def calibration_gate(monkeypatch):
    monkeypatch.setattr(calib.provider_clients, 'llm_disabled', lambda: False)
    monkeypatch.setattr(calib, 'calibration_route_revision', lambda: ('rev-1', object()))
    monkeypatch.setattr(calib, '_calibration_worker', lambda db: None)
    calib._CALIBRATION_STATE.update(revision=None, route=None, running=False)
    yield
    calib._CALIBRATION_STATE.update(revision=None, route=None, running=False)


def test_calibration_force_skips_only_the_on_change_setting(calibration_gate):
    off = _Settings(False)
    assert calib.trigger_reviewer_calibration(off, None) is None
    thread = calib.trigger_reviewer_calibration(off, None, force=True)
    assert isinstance(thread, threading.Thread)
    thread.join(timeout=5)


def test_calibration_force_still_refuses_an_unchanged_revision_and_a_running_run(calibration_gate):
    on = _Settings(True)
    assert calib.trigger_reviewer_calibration(on, 'rev-1', force=True) is None
    calib._CALIBRATION_STATE['running'] = True
    assert calib.trigger_reviewer_calibration(on, None, force=True) is None


def test_run_requested_jobs_runs_each_job_records_and_flushes(db, monkeypatch):
    calls = []
    monkeypatch.setattr(background, 'reset_stuck_processing_episodes', lambda: calls.append('stuck'))
    monkeypatch.setattr(db, 'reset_failed_queue_items',
                        lambda **kw: calls.append(('retry', kw)) or 3)
    monkeypatch.setattr(background.community_outbox, 'outbox_tick',
                        lambda database: calls.append('outbox'))
    monkeypatch.setattr('youtube.metadata.backfill_tick',
                        lambda database, force=False: calls.append(('meta', force)))
    for name in LEADER_TRIGGERS:
        system_jobs.request_run(db, name)

    background.run_requested_jobs(db)

    assert ('retry', {'max_retries': background.MAX_EPISODE_RETRIES, 'force': True}) in calls
    assert ('meta', True) in calls and 'stuck' in calls and 'outbox' in calls
    state = system_jobs.read_state(db)
    assert set(state) == set(LEADER_TRIGGERS)
    assert state['failed_queue_retry']['lastDetail'] == '3 rows reset'
    assert system_jobs.take_requested(db) == []


def test_requested_runners_match_the_leader_triggerable_jobs():
    assert set(background.REQUESTED_RUNNERS) == set(system_jobs.LEADER_JOBS)


def test_run_requested_jobs_notes_a_failure_and_carries_on(db, monkeypatch):
    def boom():
        raise RuntimeError('db locked')
    monkeypatch.setattr(background, 'reset_stuck_processing_episodes', boom)
    monkeypatch.setattr(background.community_outbox, 'outbox_tick', lambda database: None)
    system_jobs.request_run(db, 'stuck_processing_reset')
    system_jobs.request_run(db, 'community_outbox_drain')
    background.run_requested_jobs(db)
    state = system_jobs.read_state(db)
    assert state['stuck_processing_reset']['lastOk'] is False
    assert 'db locked' in state['stuck_processing_reset']['lastDetail']
    assert state['community_outbox_drain']['lastOk'] is True


def test_run_tick_records_a_named_job_and_still_swallows_the_error(db):
    assert background._run_tick(lambda database: 7, 'rate_limit_hold_tick') == 7
    assert background._run_tick(lambda database: 1 / 0, 'offline_queue_tick') is None
    system_jobs.flush(db)
    state = system_jobs.read_state(db)
    assert state['rate_limit_hold']['lastOk'] is True
    assert state['offline_queue']['lastOk'] is False


def _store_raw(db, key, value):
    """Write past the write-time redaction, as an earlier build would have."""
    db.get_connection().execute(
        "INSERT OR REPLACE INTO settings (key, value, is_default) VALUES (?, ?, 0)", (key, value))
    db.get_connection().commit()


def _assert_clean(text):
    assert 'secret' not in text and LEAKY_KEY not in text


def test_track_failure_detail_is_redacted_when_stored_and_returned(app_client, db):
    with pytest.raises(ValueError):
        with system_jobs.track('queue_hygiene'):
            raise ValueError(f'fetch {LEAKY_URL} failed')
    system_jobs.flush(db)
    stored = db.get_setting(system_jobs.STATE_SETTING)
    assert 'ValueError' in stored
    _assert_clean(stored)
    body = app_client.get(JOBS_URL).get_json()
    job = {j['name']: j for j in body['jobs']}['queue_hygiene']
    assert 'ValueError' in job['lastDetail']
    _assert_clean(job['lastDetail'])


def test_record_run_redacts_a_direct_detail():
    system_jobs.record_run('queue_hygiene', False, f'OSError: {LEAKY_URL}')
    detail = system_jobs._STATE['queue_hygiene']['lastDetail']
    assert detail.startswith('OSError')
    _assert_clean(detail)


def test_previously_stored_job_detail_is_redacted_on_read(app_client, db):
    _store_raw(db, system_jobs.STATE_SETTING, json.dumps(
        {'queue_hygiene': {'lastRunAt': 'x', 'lastOk': False, 'lastDetail': f'OSError: {LEAKY_URL}'}}))
    job = {j['name']: j for j in app_client.get(JOBS_URL).get_json()['jobs']}['queue_hygiene']
    assert job['lastDetail'].startswith('OSError')
    _assert_clean(job['lastDetail'])


def test_previously_stored_calibration_error_is_redacted_on_read(app_client, db):
    _store_raw(db, system_jobs.CALIBRATION_SETTING,
               json.dumps({'ran_at': 'x', 'error': f'RuntimeError: {LEAKY_URL}'}))
    job = {j['name']: j for j in app_client.get(JOBS_URL).get_json()['jobs']}['reviewer_calibration']
    assert job['lastDetail'].startswith('RuntimeError')
    _assert_clean(job['lastDetail'])


def test_stream_maintenance_steps_are_registered_status_only():
    from main_app import background
    assert background._TICK_JOBS['stream_waiting_settle'] == 'stream_settle'
    for name in ('stream_settle', 'stream_file_sweep'):
        assert name in system_jobs.JOBS and not system_jobs.JOBS[name][1]


def test_flush_keeps_newer_other_worker_run_and_restores_on_error(db, monkeypatch):
    system_jobs.record_run('geo_lookup', True, 'first')
    system_jobs.flush(db)
    newer = {'geo_lookup': {'lastRunAt': '9999-01-01T00:00:00Z', 'lastOk': False, 'lastDetail': 'newer'}}
    db.set_setting(system_jobs.STATE_SETTING, json.dumps(newer), is_default=False)
    system_jobs.record_run('offline_queue', True)
    system_jobs.flush(db)
    state = system_jobs.read_state(db)
    assert state['geo_lookup']['lastRunAt'] == '9999-01-01T00:00:00Z'
    assert state['offline_queue']['lastOk'] is True

    system_jobs.record_run('rate_limit_hold', True)
    monkeypatch.setattr(db, 'merge_setting', lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError('locked')))
    with pytest.raises(RuntimeError, match='locked'):
        system_jobs.flush(db)
    assert system_jobs._dirty is True and 'rate_limit_hold' in system_jobs._STATE


def test_calibration_boolean_agreement_is_not_treated_as_ok(app_client, db):
    job = _calibration_job(app_client, db, {'agreement': True, 'ran_at': '2026-01-02T03:04:05Z'})
    assert job['lastOk'] is False


def test_queue_status_redacts_errors_and_ignores_paging_without_state(app_client, db):
    _failed_row(db, 'queue-redact-slug', 'a1b2c3d4e5ff', 1, 5)
    conn = db.get_connection()
    conn.execute("UPDATE auto_process_queue SET error_message = ? WHERE episode_id = ?",
                 (f'fetch {LEAKY_URL} failed', 'a1b2c3d4e5ff'))
    conn.commit()
    try:
        listed = app_client.get('/api/v1/system/queue?state=failed').get_json()
        msg = next(i['errorMessage'] for i in listed['items'] if i['episodeId'] == 'a1b2c3d4e5ff')
        _assert_clean(msg)
        default = app_client.get('/api/v1/system/queue?offset=bogus&limit=bogus')
        assert default.status_code == 200
    finally:
        db.delete_podcast('queue-redact-slug')


def test_queue_normal_run_in_keeps_higher_priority_on_conflict(temp_db):
    temp_db.create_podcast('prio-slug', 'https://example.com/prio.xml', 'Prio')
    temp_db.upsert_episode('prio-slug', 'a1b2c3d4e501', original_url='https://example.com/e.mp3', title='Ep')
    with temp_db.transaction(immediate=True) as conn:
        temp_db.queue_normal_run_in(conn, 'prio-slug', 'a1b2c3d4e501', priority=5)
        temp_db.queue_normal_run_in(conn, 'prio-slug', 'a1b2c3d4e501', priority=20)
        temp_db.queue_normal_run_in(conn, 'prio-slug', 'a1b2c3d4e501', priority=1)
    row = temp_db.get_connection().execute(
        "SELECT priority FROM auto_process_queue WHERE episode_id = 'a1b2c3d4e501'").fetchone()
    assert row['priority'] == 20


def test_youtube_metadata_force_records_real_error_and_preserves_other_langs(db, monkeypatch):
    rows = [
        {'slug': 'de-feed', 'episode_id': 'e1', 'youtube_video_id': 'vid1', 'original_url': 'u',
         'published_at': None, 'description': '', 'title': 'T1', 'language_override': 'de'},
        {'slug': 'en-feed', 'episode_id': 'e2', 'youtube_video_id': 'vid2', 'original_url': 'u',
         'published_at': None, 'description': '', 'title': 'T2', 'language_override': 'en'},
    ]
    stamps = []
    monkeypatch.setattr(yt_metadata.yt_settings, 'enabled', lambda _db: True)
    monkeypatch.setattr(db, 'get_youtube_episodes_missing_metadata', lambda _batch: rows)
    monkeypatch.setattr(yt_metadata, '_stamp', lambda _db, row, **fields: stamps.append((row['episode_id'], fields)))
    monkeypatch.setattr(yt_metadata, '_misses', {})
    monkeypatch.setattr(yt_metadata, '_future', None)
    monkeypatch.setattr(yt_metadata, '_next_run', None)

    def fetch(ids, lang=None):
        if lang == 'de':
            return {'vid1': {'id': 'vid1', 'description': 'Hallo'}}
        raise yt_download.DownloadError('network down')

    monkeypatch.setattr(yt_metadata, 'fetch_info', fetch)
    with pytest.raises(yt_download.DownloadError, match='network down'):
        yt_metadata.backfill_tick(db, force=True)
    assert stamps == [('e1', {'description': 'Hallo'})]
    assert 'vid1' not in yt_metadata._misses and yt_metadata._misses.get('vid2') == 1
    assert system_jobs._STATE['youtube_metadata_backfill']['lastOk'] is False
