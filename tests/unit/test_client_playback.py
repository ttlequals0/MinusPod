"""The playback object: one state per case, field presence, poll times, queue places and the query budget."""
import time
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest

from tests.app_bootstrap import bootstrap

bootstrap('client_playback_')

import database  # noqa: E402
import streaming_jit  # noqa: E402
from api import get_storage  # noqa: E402
from client_api import playback  # noqa: E402
from main_app import app  # noqa: E402
from processing_queue import set_processing_paused  # noqa: E402
from utils.episode_paths import episode_relative_path  # noqa: E402
from utils.time import ISO_FORMAT  # noqa: E402

SLUG = 'playback-example'
ORIGINAL = 'https://example.com/audio/{}.mp3'


@pytest.fixture
def db():
    d = database.Database()
    conn = d.get_connection()
    for table in ('auto_process_queue', 'processing_runs', 'stream_runs', 'listening_progress',
                  'client_processing_requests'):
        conn.execute(f'DELETE FROM {table}')  # noqa: S608
    conn.commit()
    if d.get_podcast_row(SLUG):
        d.delete_podcast(SLUG)
    d.create_podcast(SLUG, 'https://example.com/playback.xml', 'Playback Example')
    yield d
    set_processing_paused(False, d)
    for table in ('auto_process_queue', 'processing_runs', 'stream_runs', 'listening_progress'):
        conn.execute(f'DELETE FROM {table}')  # noqa: S608
    conn.commit()
    d.delete_podcast(SLUG)


def podcast_id(db):
    return db.get_podcast_row(SLUG)['id']


def put(db, ident, status='discovered', **columns):
    """An episode in the given state; columns are set directly."""
    db.upsert_episode(SLUG, ident, title=f'Episode {ident}', original_url=ORIGINAL.format(ident), status=status)
    if columns:
        sets = ', '.join(f'{c} = ?' for c in columns)
        conn = db.get_connection()
        conn.execute(f'UPDATE episodes SET {sets} WHERE podcast_id = ? AND episode_id = ?',  # noqa: S608
                     [*columns.values(), podcast_id(db), ident])
        conn.commit()
    return ident


def published(ident, version=0):
    return {'processed_file': episode_relative_path(ident, version), 'processed_version': version}


def queue(db, ident, priority=0):
    db.queue_episode_for_processing(SLUG, ident, ORIGINAL.format(ident), title=ident, priority=priority)


def run(db, ident):
    conn = db.get_connection()
    conn.execute("INSERT INTO processing_runs (run_id, podcast_id, episode_id, owner_pid, state) "
                 "VALUES (?, ?, ?, 1, 'running')", (f'run-{ident}', podcast_id(db), ident))
    conn.commit()


def processed_once(db, ident):
    """A completed run on record, as a reprocessed episode has."""
    db.get_connection().execute(
        "INSERT INTO processing_history (podcast_id, podcast_slug, podcast_title, episode_id, episode_title, "
        "processed_at, status) VALUES (?, ?, 'Playback Example', ?, 'Episode', '2026-01-01T00:00:00Z', 'completed')",
        (podcast_id(db), SLUG, ident))
    db.get_connection().commit()


def requested(db, *idents, profile_id=None):
    """The profile asked for these episodes, as a prepare call records it."""
    db.record_client_requests(profile_id or db.first_profile_id(), None, [(podcast_id(db), i) for i in idents], 'prepare')


def compute(db, *idents, profile_id=None):
    rows = [db.get_client_episode(podcast_id(db), i) for i in idents]
    return playback.compute_playback(db, rows, profile_id=profile_id or db.first_profile_id())


def one(db, ident, **kwargs):
    return compute(db, ident, **kwargs)[0]


def iso(seconds_ahead):
    return (datetime.now(timezone.utc) + timedelta(seconds=seconds_ahead)).strftime(ISO_FORMAT)


def test_ready_has_the_cut_its_numbers_and_the_publisher_url(db):
    put(db, 'aaaaaaaaaaa1', 'processed', **published('aaaaaaaaaaa1', 2), original_duration=1800.0, new_duration=1500.5)
    got = one(db, 'aaaaaaaaaaa1')
    assert got['state'] == 'ready'
    assert (got['mediaVersion'], got['provisional'], got['provisionalReason']) == (2, False, None)
    assert got['audioUrl'].endswith('/episodes/playback-example/aaaaaaaaaaa1-v2.mp3')
    assert (got['durationSeconds'], got['adSecondsRemoved']) == (1500.5, 299.5)
    assert got['publisherAudioUrl'] == ORIGINAL.format('aaaaaaaaaaa1')
    assert got['pollAfter'] == 300
    assert not {'replacesVersion', 'canRequest', 'queuePosition', 'waitReason', 'retryable'} & got.keys()


def test_the_first_plain_cut_is_version_zero(db):
    put(db, 'aaaaaaaaaaa2', 'processed', **published('aaaaaaaaaaa2', 0))
    got = one(db, 'aaaaaaaaaaa2')
    assert got['mediaVersion'] == 0 and got['audioUrl'].endswith('/aaaaaaaaaaa2.mp3')


def test_transcript_and_chapters_urls_follow_what_exists(db):
    put(db, 'aaaaaaaaaaa3', 'processed', **published('aaaaaaaaaaa3'))
    pid = db.get_connection().execute("SELECT id FROM episodes WHERE episode_id = 'aaaaaaaaaaa3'").fetchone()[0]
    assert not {'transcriptUrl', 'chaptersUrl'} & one(db, 'aaaaaaaaaaa3').keys()
    db.get_connection().execute(
        "INSERT INTO episode_details (episode_id, transcript_vtt, chapters_json) VALUES (?, 'WEBVTT', '{\"chapters\": []}')",
        (pid,))
    db.get_connection().commit()
    got = one(db, 'aaaaaaaaaaa3')
    assert got['transcriptUrl'].endswith('/aaaaaaaaaaa3.vtt')
    assert got['chaptersUrl'].endswith('/aaaaaaaaaaa3/chapters.json')


def test_known_ads_only_is_ready_and_provisional(db):
    put(db, 'aaaaaaaaaaa4', 'processed', **published('aaaaaaaaaaa4', 1), sb_state='watching',
        sb_note='early_patterns', processed_mode='patterns')
    got = one(db, 'aaaaaaaaaaa4')
    assert got['state'] == 'ready' and got['provisional'] is True and got['provisionalReason'] == 'known_ads_only'


def test_awaiting_approval_has_no_audio_urls(db):
    put(db, 'aaaaaaaaaaa5', 'processed', **published('aaaaaaaaaaa5'), approval_pending_at=iso(0))
    got = one(db, 'aaaaaaaaaaa5')
    assert got['state'] == 'awaiting_approval'
    assert not {'audioUrl', 'mediaVersion', 'provisional'} & got.keys()


def test_not_requested_and_audio_removed(db):
    put(db, 'aaaaaaaaaaa6')
    assert one(db, 'aaaaaaaaaaa6')['state'] == 'not_requested'
    put(db, 'aaaaaaaaaaa7')
    processed_once(db, 'aaaaaaaaaaa7')
    got = one(db, 'aaaaaaaaaaa7')
    assert got['state'] == 'audio_removed' and got['canRequest'] is True
    assert 'audioUrl' not in got and got['publisherAudioUrl']


def test_a_retained_original_is_not_audio_removed(db):
    put(db, 'aaaaaaaaaaa8', original_file='episodes/aaaaaaaaaaa8-original.mp3')
    processed_once(db, 'aaaaaaaaaaa8')
    assert one(db, 'aaaaaaaaaaa8')['state'] == 'not_requested'


def test_failed_is_retryable_until_the_ladder_ends_and_permanent_never(db):
    put(db, 'aaaaaaaaaaa9', 'failed', retry_count=1, updated_at='2020-01-01T00:00:00Z')
    assert (one(db, 'aaaaaaaaaaa9')['state'], one(db, 'aaaaaaaaaaa9')['retryable']) == ('failed', True)
    put(db, 'aaaaaaaaaab1', 'failed', retry_count=9)
    assert one(db, 'aaaaaaaaaab1')['retryable'] is False
    put(db, 'aaaaaaaaaab2', 'permanently_failed')
    assert (one(db, 'aaaaaaaaaab2')['state'], one(db, 'aaaaaaaaaab2')['retryable']) == ('failed', False)


def test_failed_then_queued_again_is_queued(db):
    put(db, 'aaaaaaaaaab3', 'failed', retry_count=2)
    queue(db, 'aaaaaaaaaab3')
    assert one(db, 'aaaaaaaaaab3')['state'] == 'queued'


def test_queue_position_is_zero_based_in_dequeue_order(db):
    for ident, priority in (('aaaaaaaaaab4', 0), ('aaaaaaaaaab5', 5), ('aaaaaaaaaab6', 0)):
        put(db, ident, 'pending')
        queue(db, ident, priority)
    requested(db, 'aaaaaaaaaab4', 'aaaaaaaaaab5', 'aaaaaaaaaab6')
    got = compute(db, 'aaaaaaaaaab4', 'aaaaaaaaaab5', 'aaaaaaaaaab6')
    assert [g['queuePosition'] for g in got] == [1, 0, 2]
    assert all(g['state'] == 'queued' and g['pollAfter'] == 30 for g in got)
    assert got[0]['stage'] is None and got[0]['progress'] is None


def test_a_pending_episode_without_a_queue_row_is_queued_with_no_place(db):
    put(db, 'aaaaaaaaaab7', 'pending')
    got = one(db, 'aaaaaaaaaab7')
    assert got['state'] == 'queued' and got['queuePosition'] is None


def test_processing_reports_the_published_job(db):
    put(db, 'aaaaaaaaaab8', 'processing')
    run(db, 'aaaaaaaaaab8')
    requested(db, 'aaaaaaaaaab8')
    job = type('Job', (), {'slug': SLUG, 'episode_id': 'aaaaaaaaaab8', 'stage': 'transcribing', 'progress': 42.5})()
    with patch('client_api.playback._running_jobs', return_value={(SLUG, 'aaaaaaaaaab8'): job}):
        got = one(db, 'aaaaaaaaaab8')
    assert (got['state'], got['stage'], got['progress'], got['pollAfter']) == ('processing', 'transcribing', 0.425, 5)
    assert got['queuePosition'] is None and 'replacesVersion' not in got


def test_processing_without_a_published_job_has_null_stage_and_progress(db):
    put(db, 'aaaaaaaaaab9', 'processing')
    got = one(db, 'aaaaaaaaaab9')
    assert got['state'] == 'processing' and got['stage'] is None and got['progress'] is None


def test_reprocess_of_an_upstream_feed_has_no_audio_url_and_names_the_replaced_cut(db):
    put(db, 'aaaaaaaaaac1', 'pending', **published('aaaaaaaaaac1', 3))
    processed_once(db, 'aaaaaaaaaac1')
    queue(db, 'aaaaaaaaaac1')
    got = one(db, 'aaaaaaaaaac1')
    assert got['state'] == 'queued' and got['replacesVersion'] == 3
    assert not {'audioUrl', 'mediaVersion'} & got.keys()
    run(db, 'aaaaaaaaaac1')
    db.get_connection().execute("DELETE FROM auto_process_queue")
    db.get_connection().execute("UPDATE episodes SET status = 'processing' WHERE episode_id = 'aaaaaaaaaac1'")
    db.get_connection().commit()
    got = one(db, 'aaaaaaaaaac1')
    assert got['state'] == 'processing' and got['replacesVersion'] == 3 and 'audioUrl' not in got


def test_reprocess_of_a_local_feed_keeps_serving_the_previous_cut(db):
    db.get_connection().execute("UPDATE podcasts SET feed_type = 'local' WHERE slug = ?", (SLUG,))
    db.get_connection().commit()
    put(db, 'aaaaaaaaaac2', 'processing', **published('aaaaaaaaaac2', 1), original_duration=100.0, new_duration=90.0)
    processed_once(db, 'aaaaaaaaaac2')
    run(db, 'aaaaaaaaaac2')
    got = one(db, 'aaaaaaaaaac2')
    assert got['state'] == 'processing' and got['replacesVersion'] == 1
    assert got['mediaVersion'] == 1 and got['audioUrl'].endswith('-v1.mp3') and got['durationSeconds'] == 90.0


def preview_episode(db, ident, run_state='streaming'):
    put(db, ident, 'streamed')
    db.get_connection().execute(
        "INSERT INTO stream_runs (podcast_id, episode_id, state) VALUES (?, ?, ?)", (podcast_id(db), ident, run_state))
    db.get_connection().commit()
    out_path, _ = streaming_jit.stream_paths(get_storage(), SLUG, ident)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(b'x' * 10)
    return out_path


def test_a_streamed_preview_is_provisional_and_a_full_run_in_progress_does_not_change_it(db):
    path = preview_episode(db, 'aaaaaaaaaac3')
    try:
        got = one(db, 'aaaaaaaaaac3')
        assert got['state'] == 'streaming_preview'
        assert (got['provisional'], got['provisionalReason'], got['mediaVersion']) == (True, 'preview', 0)
        assert got['audioUrl'].endswith('/aaaaaaaaaac3.mp3')
        run(db, 'aaaaaaaaaac3')
        assert one(db, 'aaaaaaaaaac3')['state'] == 'streaming_preview'
        queue(db, 'aaaaaaaaaac3')
        assert one(db, 'aaaaaaaaaac3')['state'] == 'streaming_preview'
    finally:
        path.unlink()


def test_a_streamed_episode_whose_preview_is_gone_is_not_a_preview(db):
    put(db, 'aaaaaaaaaac4', 'streamed')
    queue(db, 'aaaaaaaaaac4')
    assert one(db, 'aaaaaaaaaac4')['state'] == 'queued'


def test_passthrough_feed_and_episode_report_passthrough_first(db):
    put(db, 'aaaaaaaaaac5', 'failed')
    put(db, 'aaaaaaaaaac6', 'discovered', passthrough_enabled=1)
    assert one(db, 'aaaaaaaaaac6')['state'] == 'passthrough'
    assert one(db, 'aaaaaaaaaac6')['audioUrl'].endswith('/aaaaaaaaaac6.mp3')
    db.get_connection().execute("UPDATE podcasts SET passthrough_enabled = 1 WHERE slug = ?", (SLUG,))
    db.get_connection().commit()
    got = one(db, 'aaaaaaaaaac5')
    assert got['state'] == 'passthrough' and 'retryable' not in got and 'mediaVersion' not in got
    put(db, 'aaaaaaaaaac7', 'processed', **published('aaaaaaaaaac7', 1))
    got = one(db, 'aaaaaaaaaac7')
    assert got['state'] == 'passthrough' and got['mediaVersion'] == 1


def test_deferred_waits_for_a_service_with_no_end(db):
    put(db, 'aaaaaaaaaac8', 'deferred', deferred_service='llm')
    requested(db, 'aaaaaaaaaac8')
    got = one(db, 'aaaaaaaaaac8')
    assert (got['state'], got['waitReason'], got['waitUntil'], got['pollAfter']) == ('waiting', 'service_offline', None, 30)


def test_sponsorblock_wait_names_the_next_check(db):
    db.get_connection().execute("UPDATE podcasts SET feed_type = 'youtube' WHERE slug = ?", (SLUG,))
    db.get_connection().commit()
    put(db, 'aaaaaaaaaac9', 'discovered', sb_state='waiting', sb_next_check_at=iso(600))
    got = one(db, 'aaaaaaaaaac9')
    assert (got['state'], got['waitReason']) == ('waiting', 'sponsorblock')
    assert 590 <= got['pollAfter'] <= 601 and got['waitUntil'] > time.time() * 1000


def test_paused_processing_holds_a_queued_episode(db):
    put(db, 'aaaaaaaaaad1', 'pending')
    queue(db, 'aaaaaaaaaad1')
    set_processing_paused(True, db)
    got = one(db, 'aaaaaaaaaad1')
    assert (got['state'], got['waitReason'], got['waitUntil']) == ('waiting', 'paused', None)
    assert 'queuePosition' not in got


@pytest.mark.parametrize('reason,resumes_in,wait_reason', [
    ('manual_rate_limit', 900, 'rate_limited'),
    ('provider_rate_limit', 900, 'rate_limited'),
    ('provider_account_changed', None, 'rate_limited'),
    ('processing_paused', None, 'paused'),
    ('outside_schedule', 7200, 'outside_schedule'),
])
def test_each_hold_reason_maps_to_its_wait_reason(db, reason, resumes_in, wait_reason):
    resumes = iso(resumes_in) if resumes_in else None
    put(db, 'aaaaaaaaaad2', 'pending')
    queue(db, 'aaaaaaaaaad2')
    requested(db, 'aaaaaaaaaad2')
    held = {'blocked': True, 'phase': None, 'slot': None, 'reason': reason, 'resumesAt': resumes}
    with patch('main_app.pipeline.admission.admission_explanation', return_value=held):
        got = one(db, 'aaaaaaaaaad2')
    assert (got['state'], got['waitReason']) == ('waiting', wait_reason)
    if resumes:
        assert got['waitUntil'] > time.time() * 1000 and got['pollAfter'] > 30
    else:
        assert got['waitUntil'] is None and got['pollAfter'] == 30


def test_a_rate_limit_hold_does_not_touch_an_episode_that_is_not_queued(db):
    put(db, 'aaaaaaaaaad3', 'processed', **published('aaaaaaaaaad3'))
    held = {'blocked': True, 'phase': None, 'slot': None, 'reason': 'manual_rate_limit', 'resumesAt': iso(60)}
    with patch('main_app.pipeline.admission.admission_explanation', return_value=held):
        assert one(db, 'aaaaaaaaaad3')['state'] == 'ready'


def test_a_failing_admission_check_leaves_the_episode_queued(db):
    put(db, 'aaaaaaaaaad4', 'pending')
    queue(db, 'aaaaaaaaaad4')
    with patch('main_app.pipeline.admission.admission_explanation', side_effect=RuntimeError('boom')):
        assert one(db, 'aaaaaaaaaad4')['state'] == 'queued'


def test_an_unknown_wait_until_in_the_past_polls_at_the_queue_interval(db):
    assert playback._poll_after('waiting', int((time.time() - 5) * 1000), time.time(), True) == 30
    assert playback._poll_after('waiting', None, time.time(), True) == 30
    assert playback._poll_after('waiting', None, time.time(), False) == 300
    assert playback._poll_after('ready', None, time.time(), True) == 300


def test_can_request_follows_the_hook(db):
    put(db, 'aaaaaaaaaad5')
    processed_once(db, 'aaaaaaaaaad5')
    with patch.object(type(db), 'requests_remaining_today', return_value=0):
        assert one(db, 'aaaaaaaaaad5')['canRequest'] is False


def statements_during(db, work):
    seen = []
    conn = db.get_connection()
    conn.set_trace_callback(seen.append)
    try:
        work()
    finally:
        conn.set_trace_callback(None)
    return [s for s in seen if s.lstrip().upper().startswith(('SELECT', 'WITH'))]


def seed_many(db, count):
    idents = []
    for i in range(count):
        ident = f'{i:012x}'
        idents.append(ident)
        kind = i % 5
        if kind == 0:
            put(db, ident, 'processed', **published(ident, 1))
        elif kind == 1:
            put(db, ident, 'pending')
            queue(db, ident)
        elif kind == 2:
            put(db, ident, 'failed', retry_count=1)
        elif kind == 3:
            put(db, ident, 'deferred', deferred_service='llm')
        else:
            put(db, ident)
    return idents


def test_the_number_of_queries_does_not_depend_on_the_number_of_episodes(db):
    small = seed_many(db, 5)
    big = seed_many(db, 50)
    # The first call warms lazily built settings, so it is not counted.
    rows = {i: db.get_client_episode(podcast_id(db), i) for i in big}
    podcasts = {podcast_id(db): db.get_podcast_row(SLUG)}
    profile_id = db.first_profile_id()

    def playbacks(idents):
        def run():
            with app.test_request_context():
                return playback.compute_playback(
                    db, [rows[i] for i in idents], profile_id=profile_id, podcasts=podcasts)
        return run

    playbacks(small)()
    few = statements_during(db, playbacks(small))
    many = statements_during(db, playbacks(big))
    assert len(playbacks(big)()) == 50
    assert len(many) == len(few), (len(few), len(many))
    assert len(many) <= 28, many


def test_only_the_profile_that_requested_is_polled_quickly(db):
    put(db, 'aaaaaaaaaae1', 'pending')
    queue(db, 'aaaaaaaaaae1')
    put(db, 'aaaaaaaaaae2', 'processing')
    other = db.create_profile('listener2', 'Two')['id']
    requested(db, 'aaaaaaaaaae1', 'aaaaaaaaaae2')
    mine = compute(db, 'aaaaaaaaaae1', 'aaaaaaaaaae2')
    theirs = compute(db, 'aaaaaaaaaae1', 'aaaaaaaaaae2', profile_id=other)
    assert [g['pollAfter'] for g in mine] == [30, 5]
    assert [g['pollAfter'] for g in theirs] == [300, 300]


def test_a_finished_request_no_longer_speeds_up_polling(db):
    put(db, 'aaaaaaaaaae3', 'pending')
    queue(db, 'aaaaaaaaaae3')
    requested(db, 'aaaaaaaaaae3')
    db.get_connection().execute(
        "UPDATE episodes SET processed_at = '2099-01-01T00:00:00Z' WHERE episode_id = 'aaaaaaaaaae3'")
    db.get_connection().commit()
    assert one(db, 'aaaaaaaaaae3')['pollAfter'] == 300


def test_can_request_follows_the_daily_limit(db):
    put(db, 'aaaaaaaaaae4')
    processed_once(db, 'aaaaaaaaaae4')
    db.set_setting('client_requests_per_day', '1', is_default=False)
    try:
        assert one(db, 'aaaaaaaaaae4')['canRequest'] is True
        requested(db, 'aaaaaaaaaae3')
        assert one(db, 'aaaaaaaaaae4')['canRequest'] is False
    finally:
        db.set_setting('client_requests_per_day', '50', is_default=False)
