"""A held stream reader ends promptly, and an unrunnable stream row is released, however the cause arises."""
import json
import os
import shutil
from unittest.mock import patch

import pytest

from tests.app_bootstrap import bootstrap

bootstrap('stream_reader_end_')

import config_transfer  # noqa: E402
import streaming_jit  # noqa: E402
from main_app import app, background, db, storage  # noqa: E402
from processing_queue import ProcessingQueue, set_processing_paused  # noqa: E402

SLUG = 'readerend'
EPISODE = 'abcdef123456'


class FakeClock:
    """Stands in for the time module: sleeping moves it, nothing really waits."""

    def __init__(self, on_sleep=None):
        self.offset = 0.0
        self.sleeps = 0
        self.on_sleep = on_sleep

    def monotonic(self):
        return 1000.0 + self.offset

    def time(self):
        return 1000.0 + self.offset

    def sleep(self, seconds):
        self.sleeps += 1
        self.offset += seconds
        if self.on_sleep:
            self.on_sleep(self.sleeps)


@pytest.fixture(autouse=True)
def clean():
    def wipe():
        ProcessingQueue().clear_all()
        db.delete_podcast(SLUG)
        shutil.rmtree(storage.get_podcast_dir(SLUG), ignore_errors=True)
        db.get_connection().execute("DELETE FROM stream_listeners")
        db.get_connection().commit()
    wipe()
    set_processing_paused(False, db)
    db.set_setting('stream_jit_enabled', 'true')
    db.set_setting('stream_slots', '1')
    yield
    wipe()
    db.set_setting('stream_jit_enabled', 'false')
    db.set_setting('stream_slots', '1')


def _stream_row_episode(slug=SLUG, override=None):
    """An episode with an unclaimed stream-lane queue row and the stream row its request created."""
    db.create_podcast(slug, f'local://{slug}', feed_type='local')
    if override is not None:
        db.update_podcast(slug, stream_jit_override=override)
    db.upsert_episode(slug, EPISODE, original_url=f'local://{EPISODE}', title='Episode', status='pending')
    db.upsert_episode_for_processing(slug, EPISODE, f'local://{EPISODE}', 'Episode', lane='stream')
    db.request_stream_run(slug, EPISODE, requested_at='2026-01-01T00:00:00Z', source='jit')


def _lane(slug=SLUG):
    return db.get_queue_row_lane(slug, EPISODE)


def _read_until_end(clock, limit=500):
    """Drain a hold generator on a fake clock; returns the bytes and the fake seconds it waited."""
    with patch.object(streaming_jit, 'time', clock):
        data = b''.join(streaming_jit.stream_hold_generator(storage, db, SLUG, EPISODE))
    return data, clock.offset


def test_a_stream_row_stays_while_a_stream_lane_can_run_it():
    _stream_row_episode()
    assert streaming_jit.release_unrunnable_streams(db) == 0
    assert _lane() == 'stream'


def test_a_release_turns_the_row_ordinary_and_drops_the_stream_row_that_never_started():
    _stream_row_episode()
    db.set_setting('stream_slots', '0')
    assert streaming_jit.release_unrunnable_streams(db) == 1
    assert db.get_stream_run(SLUG, EPISODE) is None
    assert db.claim_next_queued_episode(lane='main')['episode_id'] == EPISODE


def test_a_release_keeps_the_stream_row_of_a_stream_that_has_output():
    _stream_row_episode()
    db.update_stream_run(SLUG, EPISODE, output_seconds=10.0)
    db.set_setting('stream_slots', '0')
    assert streaming_jit.release_unrunnable_streams(db) == 1
    assert db.get_stream_run(SLUG, EPISODE)['output_seconds'] == 10.0


def test_settings_put_with_no_slots_releases_the_stream_row_and_leaves_a_normal_run_queued():
    _stream_row_episode()
    with app.test_client() as client:
        response = client.put('/api/v1/settings/ad-detection', data=json.dumps({'streamSlots': 0}),
                              content_type='application/json')
    assert response.status_code == 200
    assert _lane() is None
    assert db.has_open_queue_row(SLUG, EPISODE)


def test_settings_put_turning_streaming_off_releases_the_lane():
    _stream_row_episode()
    with app.test_client() as client:
        response = client.put('/api/v1/settings/ad-detection', data=json.dumps({'streamJitEnabled': False}),
                              content_type='application/json')
    assert response.status_code == 200
    assert _lane() is None


def test_a_feed_override_turned_off_releases_only_that_feeds_lane():
    other = 'readerend-other'
    _stream_row_episode(override=True)
    _stream_row_episode(other)
    try:
        with app.test_client() as client:
            response = client.patch(f'/api/v1/feeds/{SLUG}', data=json.dumps({'streamJitOverride': False}),
                                    content_type='application/json')
        assert response.status_code == 200
        assert _lane() is None
        assert _lane(other) == 'stream'
    finally:
        db.delete_podcast(other)


def test_the_override_decides_over_the_global_switch_both_ways():
    db.set_setting('stream_jit_enabled', 'false')
    _stream_row_episode(override=True)
    assert streaming_jit.release_unrunnable_streams(db) == 0
    assert _lane() == 'stream'
    db.update_podcast(SLUG, stream_jit_override=None)
    assert streaming_jit.release_unrunnable_streams(db) == 1
    assert _lane() is None


def test_a_config_import_that_zeroes_the_slots_releases_the_stream_row(monkeypatch):
    _stream_row_episode()
    document = {'format': config_transfer.FORMAT, 'formatVersion': config_transfer.FORMAT_VERSION,
                'appVersion': '2.98.2', 'exportedAt': '2026-10-08T00:00:00+00:00',
                'containsSecrets': False, 'settings': {'stream_slots': 0}, 'feeds': []}
    preview = config_transfer.build_preview(db, document, 'global')
    monkeypatch.setattr(config_transfer, '_after_feed_commit', lambda *_args: [])
    config_transfer.apply_config(db, document, 'global', None, preview['previewToken'])
    assert _lane() is None


def test_an_env_default_of_no_slots_at_restart_releases_the_stream_row(monkeypatch):
    _stream_row_episode()
    db.clear_setting('stream_slots')
    monkeypatch.setenv('STREAM_SLOTS', '0')
    assert streaming_jit.release_unrunnable_streams(db) == 1
    assert _lane() is None


def test_the_maintenance_tick_releases_unrunnable_stream_rows(monkeypatch):
    _stream_row_episode()
    db.set_setting('stream_jit_enabled', 'false')
    ticks = []
    monkeypatch.setattr(background, '_run_tick', lambda fn, name: (ticks.append(name), fn(db))[1])
    for name in ('reset_stuck_processing_episodes', '_start_geo_lookup',
                 'start_deferred_upgrade_steps', '_maybe_checkpoint_wal'):
        monkeypatch.setattr(background, name, lambda *a, **kw: None)
    background._run_maintenance_tick(ProcessingQueue())
    assert 'stream_release' in ticks
    assert _lane() is None


def test_the_release_probe_takes_no_write_lock_when_nothing_is_queued_for_a_stream():
    conn = db.get_connection()
    before = conn.total_changes
    assert db.release_unrunnable_stream_rows(all_feeds=True, global_on=False) == 0
    assert conn.total_changes == before


def test_a_held_reader_ends_at_once_when_the_slots_go_to_zero():
    _stream_row_episode()
    clock = FakeClock(on_sleep=lambda n: db.set_setting('stream_slots', '0') if n == 3 else None)
    data, waited = _read_until_end(clock)
    assert data == b''
    assert waited < 30 < streaming_jit.LISTENER_STALL_SECONDS


def test_a_held_reader_ends_once_the_stream_row_is_released():
    _stream_row_episode()
    clock = FakeClock(on_sleep=lambda n: db.release_unrunnable_stream_rows(True, False) if n == 3 else None)
    data, waited = _read_until_end(clock)
    assert data == b''
    assert waited < 30 < streaming_jit.LISTENER_STALL_SECONDS


def test_a_held_reader_keeps_waiting_while_the_run_can_still_start():
    _stream_row_episode()
    clock = FakeClock()
    with patch.object(streaming_jit, 'time', clock):
        reader = streaming_jit.stream_hold_generator(storage, db, SLUG, EPISODE)
        # Unstarted queued stream with zero bytes times out at SOURCE_START_SECONDS instead of hanging 15m.
        assert b''.join(reader) == b''
    assert streaming_jit.SOURCE_START_SECONDS <= clock.offset < streaming_jit.LISTENER_STALL_SECONDS

    # When a stream lease IS running, the reader waits up to LISTENER_STALL_SECONDS.
    clock_running = FakeClock()
    with patch.object(streaming_jit, 'time', clock_running), \
            patch.object(streaming_jit, 'stream_running', return_value=True):
        reader = streaming_jit.stream_hold_generator(storage, db, SLUG, EPISODE)
        assert b''.join(reader) == b''
    assert clock_running.offset >= streaming_jit.LISTENER_STALL_SECONDS


def test_a_missing_episode_may_not_stream():
    assert streaming_jit.episode_may_stream(db, storage, SLUG, EPISODE) is False


def test_a_start_for_a_missing_episode_is_refused_and_starts_nothing():
    db.create_podcast(SLUG, f'local://{SLUG}', feed_type='local')
    assert streaming_jit.request_stream_start(db, storage, SLUG, EPISODE, relay=False) is None
    assert db.get_episode_stream_state(SLUG, EPISODE) is None


def test_deleting_the_episode_ends_a_held_reader_and_removes_its_stream_files():
    _stream_row_episode()
    out_path, manifest_path = streaming_jit.stream_paths(storage, SLUG, EPISODE)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(b'abc')
    streaming_jit._write_manifest(manifest_path, {'state': 'streaming', 'done': False})
    db.upsert_stream_listener('lst', SLUG, EPISODE, read_offset=0, wanted_offset=0)

    def delete(n):
        if n == 3:
            db.delete_episode_rows(SLUG, [EPISODE], storage)

    data, waited = _read_until_end(FakeClock(on_sleep=delete))
    assert data == b'abc'
    assert waited < 30 < streaming_jit.LISTENER_STALL_SECONDS
    assert not out_path.exists() and not manifest_path.exists()
    assert db.stream_listener_summary(SLUG, EPISODE)['count'] == 0


def test_deleting_the_feed_removes_its_listener_rows_and_files():
    _stream_row_episode()
    out_path, _ = streaming_jit.stream_paths(storage, SLUG, EPISODE)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(b'abc')
    db.upsert_stream_listener('lst', SLUG, EPISODE, read_offset=0, wanted_offset=0)
    db.delete_podcast(SLUG)
    storage.cleanup_podcast_dir(SLUG)
    assert db.stream_listener_summary(SLUG, EPISODE)['count'] == 0
    assert not os.path.exists(out_path)
