"""Stream listener rows shared across workers, and the hold generator's use of them."""
import os
import time
import unittest.mock as mock

import pytest

import streaming_jit
from tests.conftest import _new_isolated_database
from tests.stream_helpers import seed_stream_run


class FakeClock:
    """Stands in for the time module: sleeping and advance() move it, nothing really waits."""

    def __init__(self):
        self.offset = 0.0

    def advance(self, seconds):
        self.offset += seconds

    def monotonic(self):
        return time.monotonic() + self.offset

    def time(self):
        return time.time() + self.offset

    def sleep(self, seconds):
        self.offset += seconds

    def __getattr__(self, name):
        return getattr(time, name)


def _add(db, listener_id, wanted, *, now, last_read_at=None, slug='s', episode_id='e'):
    db.upsert_stream_listener(listener_id, slug, episode_id, read_offset=0,
                              wanted_offset=wanted, last_read_at=last_read_at, now=now)


def test_summary_aggregates_live_rows_for_one_episode(temp_db):
    _add(temp_db, 'a', 100, now=1000.0, last_read_at=990.0)
    _add(temp_db, 'b', 500, now=1005.0, last_read_at=1001.0)
    _add(temp_db, 'c', 9999, now=1005.0, episode_id='other')
    summary = temp_db.stream_listener_summary('s', 'e', now=1010.0)
    assert summary == {'count': 2, 'wanted_offset': 500, 'last_read_at': 1001.0,
                       'connected_at': 1005.0}


def test_summary_of_an_unwatched_episode_is_empty(temp_db):
    assert temp_db.stream_listener_summary('s', 'e', now=1000.0) == {
        'count': 0, 'wanted_offset': 0, 'last_read_at': None, 'connected_at': None}


def test_an_update_moves_the_offsets_and_keeps_connected_at(temp_db):
    _add(temp_db, 'a', 100, now=1000.0)
    _add(temp_db, 'a', 700, now=1010.0, last_read_at=1009.0)
    row = dict(temp_db.get_connection().execute(
        "SELECT * FROM stream_listeners WHERE id = 'a'").fetchone())
    assert row['connected_at'] == 1000.0
    assert row['wanted_offset'] == 700
    assert row['last_read_at'] == 1009.0
    assert row['updated_at'] == 1010.0


def test_a_row_is_live_for_thirty_seconds_after_its_last_update(temp_db):
    _add(temp_db, 'a', 100, now=1000.0)
    assert temp_db.stream_listener_summary('s', 'e', now=1030.0)['count'] == 1
    assert temp_db.stream_listener_summary('s', 'e', now=1030.5)['count'] == 0


def test_stale_rows_are_deleted_and_live_ones_kept(temp_db):
    _add(temp_db, 'old', 100, now=1000.0)
    _add(temp_db, 'new', 100, now=1040.0)
    assert temp_db.delete_stale_stream_listeners(now=1050.0) == 1
    ids = [r['id'] for r in temp_db.get_connection().execute("SELECT id FROM stream_listeners")]
    assert ids == ['new']


def test_one_row_is_deleted_by_id(temp_db):
    _add(temp_db, 'a', 100, now=1000.0)
    _add(temp_db, 'b', 100, now=1000.0)
    temp_db.delete_stream_listener('a')
    assert temp_db.stream_listener_summary('s', 'e', now=1000.0)['count'] == 1


def test_a_row_written_by_one_connection_is_seen_by_another(temp_db):
    other = _new_isolated_database(str(temp_db.data_dir))
    _add(other, 'a', 4096, now=1000.0)
    assert temp_db.stream_listener_summary('s', 'e', now=1000.0)['wanted_offset'] == 4096
    other.delete_stream_listener('a')
    assert temp_db.stream_listener_summary('s', 'e', now=1000.0)['count'] == 0


def _hold(temp_dir, size=0, manifest=None, db=None):
    """A preview file of ``size`` bytes; ``manifest`` (state, error) seeds the stream row of feed 's', episode 'e'."""
    out = os.path.join(temp_dir, 'out.bin')
    with open(out, 'wb') as f:
        f.write(bytes(size))
    if manifest:
        if db.get_podcast_row('s') is None:
            db.create_podcast('s', 'local://s', feed_type='local')
        seed_stream_run(db, 's', 'e', manifest['state'], error=manifest.get('error'))
    return out, os.path.join(temp_dir, 'm.json')


@pytest.fixture(autouse=True)
def reader_can_wait(monkeypatch):
    """These tests drive the tail loop on bare files; episode state is covered in test_stream_reader_end.py."""
    monkeypatch.setattr(streaming_jit, '_reader_can_wait', lambda *a, **kw: True)


@pytest.fixture
def clock(monkeypatch):
    fake = FakeClock()
    monkeypatch.setattr(streaming_jit, 'time', fake)
    return fake


def _generator(temp_db, temp_dir, out, manifest, **kwargs):
    with mock.patch.object(streaming_jit, 'stream_paths', return_value=(out, manifest)):
        generator = streaming_jit.stream_hold_generator(None, temp_db, 's', 'e', **kwargs)
        yield from generator


def _drain(generator):
    return b''.join(generator)


def test_generator_registers_heartbeats_and_removes_its_row(temp_db, temp_dir, clock, monkeypatch):
    out, manifest = _hold(temp_dir, size=10)
    monkeypatch.setattr(streaming_jit, 'LISTENER_STALL_SECONDS', 30)
    writes = []
    real = temp_db.upsert_stream_listener
    temp_db.upsert_stream_listener = lambda *a, **kw: (writes.append(kw), real(*a, **kw))[1]
    try:
        assert _drain(_generator(temp_db, temp_dir, out, manifest)) == bytes(10)
    finally:
        del temp_db.upsert_stream_listener
    # Registered at once, then at most one write per heartbeat while it waited.
    assert writes[0]['wanted_offset'] == 0
    stamps = [w['now'] for w in writes]
    beat = streaming_jit.LISTENER_HEARTBEAT_SECONDS
    assert all(b - a >= beat - 1e-6 for a, b in zip(stamps, stamps[1:], strict=False))
    assert 3 <= len(writes) <= 5
    assert writes[-1]['wanted_offset'] == 10 and writes[-1]['read_offset'] == 10
    assert temp_db.stream_listener_summary('s', 'e', now=clock.time())['count'] == 0


def test_a_waiting_reader_stays_live(temp_db, temp_dir, clock, monkeypatch):
    out, manifest = _hold(temp_dir, size=0)
    monkeypatch.setattr(streaming_jit, 'LISTENER_STALL_SECONDS', 100)
    seen = []

    def watch(**kwargs):
        seen.append(temp_db.stream_listener_summary('s', 'e', now=clock.time())['count'])
        return None

    generator = _generator(temp_db, temp_dir, out, manifest)
    with mock.patch.object(streaming_jit, 'stream_in_flight', return_value=True):
        real_sleep = clock.sleep
        clock.sleep = lambda seconds: (watch(), real_sleep(seconds))[1]
        assert _drain(generator) == b''
    assert seen and set(seen) == {1}


def test_a_range_start_past_the_end_wants_that_offset(temp_db, temp_dir, clock, monkeypatch):
    out, manifest = _hold(temp_dir, size=100)
    monkeypatch.setattr(streaming_jit, 'LISTENER_STALL_SECONDS', 5)
    rows = []
    generator = _generator(temp_db, temp_dir, out, manifest, start=5000)
    real_sleep = clock.sleep

    def sleep(seconds):
        rows.extend(dict(r) for r in temp_db.get_connection().execute(
            "SELECT wanted_offset, read_offset, last_read_at FROM stream_listeners"))
        real_sleep(seconds)

    clock.sleep = sleep
    assert _drain(generator) == b''
    assert rows[0] == {'wanted_offset': 5000, 'read_offset': 0, 'last_read_at': None}


def test_read_offset_and_last_read_move_only_when_bytes_are_yielded(
        temp_db, temp_dir, clock, monkeypatch):
    out, manifest = _hold(temp_dir, size=10)
    monkeypatch.setattr(streaming_jit, 'LISTENER_STALL_SECONDS', 12)
    writes = []
    real = temp_db.upsert_stream_listener
    temp_db.upsert_stream_listener = lambda *a, **kw: (writes.append(kw), real(*a, **kw))[1]
    try:
        assert _drain(_generator(temp_db, temp_dir, out, manifest)) == bytes(10)
    finally:
        del temp_db.upsert_stream_listener
    assert writes[0]['last_read_at'] is None and writes[0]['read_offset'] == 0
    assert writes[-1]['last_read_at'] is not None and writes[-1]['read_offset'] == 10


@pytest.mark.parametrize('state,size,off,wanted', [
    ('paused', 100, 100, True),
    ('paused', 100, 5000, True),
    ('paused', 100, 50, False),
    ('waiting', 100, 100, True),
    ('waiting', 100, 50, True),
    ('waiting', 3_000_000, 0, False),
    ('waiting', 2_400_000, 0, True),
    ('streaming', 100, 100, False),
    ('error', 100, 100, False),
])
def test_resume_is_wanted_under_the_two_rules(state, size, off, wanted):
    manifest = {'state': state, 'stream_format': {'bitrate': '64k'}}
    assert streaming_jit._resume_wanted(manifest, size, off) is wanted


def test_a_paused_stream_is_resumed_the_moment_bytes_run_out(temp_db, temp_dir, clock):
    out, manifest = _hold(temp_dir, size=10, manifest={'state': 'paused'}, db=temp_db)
    calls = []

    def resume(db, storage, slug, episode_id, *, relay, source, allow_start):
        calls.append((relay, source, clock.monotonic()))
        seed_stream_run(temp_db, 's', 'e', 'done')
        return 'started'

    with mock.patch.object(streaming_jit, 'request_stream_start', side_effect=resume), \
         mock.patch.object(streaming_jit, 'stream_in_flight', return_value=False):
        got = _drain(_generator(temp_db, temp_dir, out, manifest, relay=True,
                                start_source={'original_url': 'u'}))
    assert got == bytes(10)
    assert len(calls) == 1
    assert calls[0][:2] == (True, {'original_url': 'u'})


def test_a_refused_resume_ends_a_paused_reader_after_the_bytes_that_exist(
        temp_db, temp_dir, clock):
    out, manifest = _hold(temp_dir, size=10, manifest={'state': 'paused'}, db=temp_db)
    with mock.patch.object(streaming_jit, 'request_stream_start', return_value=None) as ask, \
         mock.patch.object(streaming_jit, 'stream_in_flight', return_value=False):
        started = clock.monotonic()
        got = _drain(_generator(temp_db, temp_dir, out, manifest))
    assert got == bytes(10)
    assert ask.call_count == 1
    assert clock.monotonic() - started < 2.0


def test_a_paused_reader_waits_while_a_start_is_already_in_flight(temp_db, temp_dir, clock,
                                                                  monkeypatch):
    out, manifest = _hold(temp_dir, size=10, manifest={'state': 'paused'}, db=temp_db)
    monkeypatch.setattr(streaming_jit, 'LISTENER_STALL_SECONDS', 20)
    with mock.patch.object(streaming_jit, 'request_stream_start') as ask, \
         mock.patch.object(streaming_jit, 'stream_in_flight', return_value=True):
        assert _drain(_generator(temp_db, temp_dir, out, manifest)) == bytes(10)
    ask.assert_not_called()


def test_a_waiting_reader_keeps_asking_every_five_seconds_until_the_stall(
        temp_db, temp_dir, clock, monkeypatch):
    out, manifest = _hold(temp_dir, size=10, manifest={'state': 'waiting'}, db=temp_db)
    monkeypatch.setattr(streaming_jit, 'LISTENER_STALL_SECONDS', 60)
    asked_at = []

    def refuse(*args, **kwargs):
        asked_at.append(clock.monotonic())

    with mock.patch.object(streaming_jit, 'request_stream_start', side_effect=refuse), \
         mock.patch.object(streaming_jit, 'stream_in_flight', return_value=False):
        started = clock.monotonic()
        assert _drain(_generator(temp_db, temp_dir, out, manifest)) == bytes(10)
    assert clock.monotonic() - started > 60
    assert 10 <= len(asked_at) <= 13
    assert all(b - a >= 5.0 - 1e-6 for a, b in zip(asked_at, asked_at[1:], strict=False))


def test_an_errored_stream_gives_its_bytes_then_ends(temp_db, temp_dir, clock):
    out, manifest = _hold(temp_dir, size=10, manifest={'state': 'error', 'error': 'boom'}, db=temp_db)
    with mock.patch.object(streaming_jit, 'stream_in_flight', return_value=False):
        assert _drain(_generator(temp_db, temp_dir, out, manifest)) == bytes(10)
