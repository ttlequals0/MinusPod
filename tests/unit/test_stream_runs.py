"""The stream_runs table: every transition moves the episode, the stream row and the queue row together."""
import shutil
from unittest.mock import patch

import pytest

from tests.app_bootstrap import bootstrap
from tests.stream_helpers import seed_stream_run

bootstrap('stream_runs_')

import streaming_jit  # noqa: E402
from main_app import db, storage  # noqa: E402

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
    ('error', True, 'streamed'), ('error', False, 'discovered')])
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


def test_a_request_that_cannot_start_withdraws_its_row_and_stamp():
    assert db.request_stream_run(SLUG, EPISODE, requested_at='2026-01-01T00:00:00Z', source='jit') is True
    assert db.get_episode_stream_state(SLUG, EPISODE)['reprocess_mode'] == 'streaming'
    db.withdraw_stream_request(SLUG, EPISODE, created=True, previous_mode=None)
    episode, run, _ = _records()
    assert run is None and episode['reprocess_mode'] is None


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
    db.record_stream_chunk(SLUG, EPISODE, output_seconds=30.0, ads_removed=0, ads_seconds=0.0, emitted_bytes=10)
    before = _records()
    with patch.object(type(db), '_queue_normal_run_in', side_effect=RuntimeError('disk full')), \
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


def test_a_failure_while_requesting_rolls_the_row_and_stamp_back():
    with patch.object(db, 'upsert_episode', side_effect=RuntimeError('disk full')), pytest.raises(RuntimeError):
        db.request_stream_run(SLUG, EPISODE, requested_at='2026-01-01T00:00:00Z', source='jit')
    episode, run, _ = _records()
    assert run is None and episode['reprocess_mode'] is None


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
