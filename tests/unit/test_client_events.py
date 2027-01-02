"""The change feed: the table, the emit points, visibility, the purge horizon and the helper that never raises."""
import sqlite3
from unittest.mock import MagicMock, patch

import pytest

from tests.app_bootstrap import bootstrap

bootstrap('client_events_test_')

import database  # noqa: E402
import offline_queue  # noqa: E402
from api.episodes import approval  # noqa: E402
from database.client_events import EVENT_TYPES  # noqa: E402
from main_app import db  # noqa: E402
from main_app.pipeline import failure, finalize  # noqa: E402
from utils.episode_paths import episode_relative_path  # noqa: E402
from utils.time import now_ms  # noqa: E402

SLUG = 'events-feed'
EP = 'a1b2c3d4e5f6'


@pytest.fixture(autouse=True)
def feed():
    db.create_podcast(SLUG, 'https://example.com/events.xml', 'Events Feed')
    db.upsert_episode(SLUG, EP, original_url='https://example.com/e.mp3', title='Episode', status='processing')
    db.get_connection().execute("DELETE FROM client_events")
    db.get_connection().commit()
    yield
    db.delete_podcast(SLUG)


@pytest.fixture
def second():
    profile = db.create_profile('second-user', 'Second')
    yield profile['id']
    db.delete_profile(profile['id'])


def events(profile_id=None, types=None):
    """Stored rows readable by a profile (all rows without one), oldest first."""
    if profile_id is None:
        rows = db.get_connection().execute("SELECT * FROM client_events ORDER BY id").fetchall()
    else:
        rows = db.list_client_events(profile_id, 0, db.client_events_head(), 1000)
    return [dict(r) for r in rows if types is None or r['type'] in types]


def kinds(profile_id=None):
    return [e['type'] for e in events(profile_id)]


def podcast_id():
    return db.get_podcast_row(SLUG)['id']


def publish(version, hold=False, episode=EP):
    approval_stamp = finalize._approval_stamp(SLUG, episode, hold)
    if hold:
        approval_stamp = {'approval_pending_at': '2027-01-01T00:00:00Z'}
    finalize._persist_episode_state(SLUG, episode, 1, 0, 1, 100.0, 90.0, version, approval=approval_stamp)


def test_table_has_the_contract_event_types_and_an_increasing_id():
    assert set(EVENT_TYPES) == {'episode_ready', 'requested_ready', 'version_changed', 'awaiting_approval',
                                'processing_failed', 'audio_removed', 'library_changed', 'wrap_ready'}
    first = db.record_client_event('episode_ready', slug=SLUG, episode_id=EP)
    second_id = db.record_client_event('wrap_ready', year=2026)
    assert second_id > first
    assert db.client_events_head() >= second_id


def test_the_helper_never_raises_and_returns_none_on_failure():
    assert db.record_client_event('not_a_type', slug=SLUG, episode_id=EP) is None
    with patch.object(database.Database, '_insert_client_event', side_effect=sqlite3.OperationalError('locked')):
        assert db.record_client_event('episode_ready', slug=SLUG, episode_id=EP) is None
        db.record_audio_removed(SLUG, [EP])
    assert events() == []


def test_a_caller_transaction_holds_the_event_until_it_commits():
    conn = db.get_connection()
    conn.execute("BEGIN IMMEDIATE")
    assert db.record_client_event('audio_removed', slug=SLUG, episode_id=EP, conn=conn)
    conn.rollback()
    assert events() == []


def test_first_cut_is_episode_ready_and_not_a_version_change():
    publish(0)
    assert kinds() == ['episode_ready']
    row = events()[0]
    assert row['podcast_id'] == podcast_id() and row['episode_id'] == EP and row['profile_id'] is None


def test_a_recut_is_a_version_change_and_not_episode_ready_again():
    publish(0)
    db.get_connection().execute("DELETE FROM client_events")
    db.get_connection().commit()
    publish(1)
    assert kinds() == ['version_changed']
    row = events()[0]
    assert (row['previous_version'], row['current_version']) == (0, 1)


def test_a_full_run_replacing_a_preview_is_ready_and_a_version_change():
    db.begin_stream_run(SLUG, EP, resuming=False, prior_status='discovered')
    publish(1)
    assert kinds() == ['episode_ready', 'version_changed']
    assert (events()[1]['previous_version'], events()[1]['current_version']) == (0, 1)


def test_the_previous_version_of_a_preview_is_the_version_the_preview_served():
    db.get_connection().execute("UPDATE episodes SET processed_version = 2 WHERE episode_id = ?", (EP,))
    db.get_connection().commit()
    db.begin_stream_run(SLUG, EP, resuming=False, prior_status='discovered')
    publish(3)
    changed = events(types={'version_changed'})[0]
    assert (changed['previous_version'], changed['current_version']) == (2, 3)


def test_a_failed_preview_run_is_not_a_previous_version():
    db.begin_stream_run(SLUG, EP, resuming=False, prior_status='discovered')
    db.stop_stream_run(SLUG, EP, 'error', 'the stream failed')
    publish(0)
    assert kinds() == ['episode_ready']


def test_requester_reads_requested_ready_and_everyone_else_episode_ready(second):
    owner = db.first_profile_id()
    db.record_client_requests(second, None, [(podcast_id(), EP)], 'prepare')
    publish(0)
    assert kinds() == ['episode_ready', 'requested_ready']
    assert kinds(second) == ['requested_ready']
    assert kinds(owner) == ['episode_ready']
    private = events(types={'requested_ready'})[0]
    assert private['profile_id'] == second and private['covers_event_id'] == events()[0]['id']


def test_a_request_already_finalized_does_not_notify_again(second):
    db.record_client_requests(second, None, [(podcast_id(), EP)], 'prepare')
    publish(0)
    db.get_connection().execute("DELETE FROM client_events")
    db.get_connection().commit()
    publish(1)
    assert kinds() == ['version_changed']


def test_an_approval_hold_is_awaiting_approval_then_approval_publishes(second):
    db.record_client_requests(second, None, [(podcast_id(), EP)], 'prepare')
    publish(0, hold=True)
    assert kinds() == ['awaiting_approval']
    with patch.object(approval, 'fire_event') as fired:
        assert approval._approve(db, SLUG, EP, 'Events Feed')
    fired.assert_called_once()
    assert kinds() == ['awaiting_approval', 'episode_ready', 'requested_ready']
    assert kinds(second) == ['awaiting_approval', 'requested_ready']


def test_approving_a_held_recut_also_reports_the_version_change():
    publish(0)
    publish(1, hold=True)
    assert kinds()[-1] == 'awaiting_approval'
    held = events(types={'awaiting_approval'})[0]
    assert (held['previous_version'], held['current_version']) == (0, 1)
    with patch.object(approval, 'fire_event'):
        assert approval._approve(db, SLUG, EP, 'Events Feed')
    assert kinds()[-1:] == ['version_changed']
    assert kinds().count('episode_ready') == 1
    assert kinds().count('version_changed') == 1
    assert (events(types={'version_changed'})[0]['previous_version'],
            events(types={'version_changed'})[0]['current_version']) == (0, 1)


def test_approving_a_held_recut_does_not_notify_a_requester_again(second):
    publish(0)
    db.record_client_requests(second, None, [(podcast_id(), EP)], 'prepare')
    publish(1, hold=True)
    with patch.object(approval, 'fire_event'):
        assert approval._approve(db, SLUG, EP, 'Events Feed')
    assert kinds().count('episode_ready') == 1
    assert 'requested_ready' not in kinds()
    assert kinds()[-1] == 'version_changed'


def test_approving_a_held_recut_of_an_episode_with_an_old_stream_run_and_no_events_is_a_version_change_only():
    publish(0)
    db.begin_stream_run(SLUG, EP, resuming=False, prior_status='discovered')
    db.retire_stream_run(SLUG, EP, published=True)
    db.get_connection().execute("DELETE FROM client_events")
    db.get_connection().commit()
    publish(1, hold=True)
    assert events(types={'awaiting_approval'})[0]['announced_ready'] == 0
    with patch.object(approval, 'fire_event'):
        assert approval._approve(db, SLUG, EP, 'Events Feed')
    assert kinds() == ['awaiting_approval', 'version_changed']


def test_a_hold_made_before_the_decision_was_recorded_falls_back_to_inference():
    publish(0)
    publish(1, hold=True)
    db.get_connection().execute("UPDATE client_events SET announced_ready = NULL")
    db.get_connection().commit()
    with patch.object(approval, 'fire_event'):
        assert approval._approve(db, SLUG, EP, 'Events Feed')
    assert kinds().count('episode_ready') == 1 and kinds()[-1] == 'version_changed'


def test_approving_a_held_first_cut_after_a_preview_is_ready_and_a_version_change(second):
    db.get_connection().execute("UPDATE episodes SET processed_version = 2 WHERE episode_id = ?", (EP,))
    db.get_connection().commit()
    db.begin_stream_run(SLUG, EP, resuming=False, prior_status='discovered')
    db.record_client_requests(second, None, [(podcast_id(), EP)], 'prepare')
    publish(3, hold=True)
    with patch.object(approval, 'fire_event'):
        assert approval._approve(db, SLUG, EP, 'Events Feed')
    assert kinds() == ['awaiting_approval', 'episode_ready', 'requested_ready', 'version_changed']
    assert (events(types={'version_changed'})[0]['previous_version'],
            events(types={'version_changed'})[0]['current_version']) == (2, 3)


def test_the_events_still_fire_the_webhook_as_before():
    with patch.object(finalize.common, '_refresh_rss_for_slug'), patch.object(finalize, 'fire_event') as fired:
        finalize._finalize_episode(SLUG, EP, 'Episode', SLUG, 1, 0, 1, 100.0, 90.0, 0.0, processed_version=0)
    assert fired.call_args.kwargs['event'] == finalize.EVENT_EPISODE_PROCESSED
    assert kinds() == ['episode_ready']


def test_an_emitter_failure_does_not_fail_the_run():
    with patch.object(database.Database, 'record_episode_ready', side_effect=RuntimeError('boom')):
        publish(0)
    assert db.get_episode(SLUG, EP)['status'] == 'processed'
    with patch.object(database.Database, '_insert_client_event', side_effect=sqlite3.OperationalError('x')):
        publish(1)
    assert db.get_episode(SLUG, EP)['processed_version'] == 1


def test_one_publication_writes_its_events_and_the_progress_marking_in_one_transaction():
    publish(0)
    seen = []
    conn = db.get_connection()
    conn.set_trace_callback(seen.append)
    try:
        finalize._record_publication_events(
            SLUG, EP, db.get_episode_cut_state(SLUG, EP), {'approval_pending_at': None}, 1, [])
    finally:
        conn.set_trace_callback(None)
    begins = [x for x in seen if x.strip().upper().startswith('BEGIN')]
    assert len(begins) == 1 and kinds() == ['episode_ready', 'version_changed']


def test_a_hold_still_marks_the_listening_progress_stale():
    with patch.object(database.Database, 'listening_version_changed') as marked:
        publish(1, hold=True)
    marked.assert_called_once()


def fail(error):
    data = db.get_episode(SLUG, EP)
    with patch('main_app.processing.status_service'):
        failure._handle_processing_failure(SLUG, EP, 'Episode', 'Events Feed', data, error, start_time=0.0)


def test_a_permanent_failure_is_processing_failed():
    fail(ValueError('unrecoverable'))
    assert db.get_episode(SLUG, EP)['status'] == 'permanently_failed'
    assert kinds() == ['processing_failed']


def test_a_transient_failure_that_will_retry_is_not_an_event():
    fail(ConnectionError('network down'))
    assert db.get_episode(SLUG, EP)['status'] == 'failed'
    assert kinds() == []


def test_a_deferred_episode_expiring_is_processing_failed():
    offline_queue.notify_expired_episodes(db, [{'podcast_id': podcast_id(), 'podcast_slug': SLUG, 'episode_id': EP,
                                               'title': 'Episode', 'error_message': 'offline'}])
    assert kinds() == ['processing_failed']


def test_audio_removal_is_reported_once_per_processed_episode_only():
    other = 'b2c3d4e5f6a1'
    db.upsert_episode(SLUG, EP, status='processed', processed_file=episode_relative_path(EP, 0))
    db.upsert_episode(SLUG, other, original_url='https://example.com/o.mp3', title='Streamed', status='streamed')
    storage = MagicMock()
    storage.cleanup_episode_files.return_value = 0
    assert db.delete_episodes(SLUG, [EP, other], storage) == (2, 0.0)
    assert kinds() == ['audio_removed']
    assert events()[0]['episode_id'] == EP
    assert db.get_episode(SLUG, EP)['status'] == 'discovered'


def test_retention_removing_audio_is_reported():
    db.upsert_episode(SLUG, EP, status='processed', processed_file=episode_relative_path(EP, 0))
    storage = MagicMock()
    storage.cleanup_episode_files.return_value = 0
    db.set_setting('retention_days', '30', is_default=False)
    db.get_connection().execute(
        "UPDATE episodes SET processed_at = '2020-01-01T00:00:00Z' WHERE episode_id = ?", (EP,))
    db.get_connection().commit()
    assert db.cleanup_old_episodes(storage=storage)[0] == 1
    assert kinds() == ['audio_removed']


def test_a_private_event_is_visible_only_to_its_profile(second):
    owner = db.first_profile_id()
    db.record_client_event('requested_ready', slug=SLUG, episode_id=EP, profile_id=second)
    db.record_client_event('wrap_ready', year=2026)
    assert kinds(second) == ['requested_ready', 'wrap_ready']
    assert kinds(owner) == ['wrap_ready']


def test_deleting_a_profile_removes_its_private_events(second):
    db.record_client_event('requested_ready', slug=SLUG, episode_id=EP, profile_id=second)
    db.delete_profile(second)
    assert events() == []
    db.create_profile('second-user', 'Second')


def test_the_purge_removes_old_events_and_records_the_highest_removed_id():
    old = db.record_client_event('episode_ready', slug=SLUG, episode_id=EP)
    db.get_connection().execute("UPDATE client_events SET at = ? WHERE id = ?", (now_ms() - 40 * 86_400_000, old))
    db.get_connection().commit()
    fresh = db.record_client_event('version_changed', slug=SLUG, episode_id=EP)
    assert db.client_events_purged_id() == 0
    assert db.purge_client_events(30) == 1
    assert db.client_events_purged_id() == old
    assert [e['id'] for e in events()] == [fresh]
    assert db.purge_client_events(30) == 0 and db.client_events_purged_id() == old


def test_a_shorter_retention_applies_on_the_next_purge():
    kept = db.record_client_event('episode_ready', slug=SLUG, episode_id=EP)
    db.get_connection().execute("UPDATE client_events SET at = ? WHERE id = ?", (now_ms() - 3 * 86_400_000, kept))
    db.get_connection().commit()
    assert db.purge_client_events(30) == 0
    assert db.purge_client_events(1) == 1

