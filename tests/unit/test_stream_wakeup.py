"""The leader's idle waits end early when a follower queued a stream start."""
import threading
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from tests.app_bootstrap import bootstrap

bootstrap('stream_wakeup_')

from config import LANE_STREAM  # noqa: E402
from main_app import background, db  # noqa: E402
from processing_queue import ProcessingQueue  # noqa: E402

SLUG = 'wakeup'
EPISODE = 'abcdef123456'


class FakeEvent:
    """An event whose wait advances a fake clock instead of sleeping."""

    def __init__(self, clock):
        self.clock = clock
        self.waits = []
        self.set_after = None

    def wait(self, timeout=None):
        self.waits.append(timeout)
        self.clock.now += timeout
        return self.set_after is not None and len(self.waits) >= self.set_after


class Clock:
    now = 1000.0

    def monotonic(self):
        return self.now


@pytest.fixture
def clock():
    fake = Clock()
    with patch.object(background, 'time', SimpleNamespace(monotonic=fake.monotonic)):
        yield fake


@pytest.fixture(autouse=True)
def clean():
    db.delete_podcast(SLUG)
    ProcessingQueue().clear_all()
    yield
    ProcessingQueue().clear_all()
    db.delete_podcast(SLUG)


def test_the_wait_ends_within_a_second_of_a_pending_stream_request(clock):
    event = FakeEvent(clock)
    answers = iter([False, False, True])
    with patch.object(background.streaming_jit, 'streaming_enabled', return_value=True), \
         patch.object(background, '_stream_request_pending',
                      side_effect=lambda *a: next(answers)) as pending:
        result = background._idle_wait(event, 30.0, stream_cap=1)
    assert result is False
    assert event.waits == [background.STREAM_POLL_SECONDS] * 3
    assert pending.call_count == 3


def test_the_wait_keeps_its_full_length_when_nothing_is_pending(clock):
    event = FakeEvent(clock)
    with patch.object(background.streaming_jit, 'streaming_enabled', return_value=True), \
         patch.object(background, '_stream_request_pending', return_value=False):
        assert background._idle_wait(event, 5.0, stream_cap=1) is False
    assert sum(event.waits) == 5.0


def test_an_event_set_during_the_wait_ends_it():
    event = threading.Event()
    event.set()
    with patch.object(background.streaming_jit, 'streaming_enabled', return_value=True), \
         patch.object(background, '_stream_request_pending', return_value=False):
        assert background._idle_wait(event, 30.0, stream_cap=1) is True


@pytest.mark.parametrize('stream_cap,enabled', [(0, True), (2, False)])
def test_with_streaming_off_the_wait_is_one_plain_wait_and_asks_nothing(clock, stream_cap, enabled):
    event = FakeEvent(clock)
    with patch.object(background.streaming_jit, 'streaming_enabled', return_value=enabled), \
         patch.object(background, '_stream_request_pending') as pending:
        background._idle_wait(event, 30.0, stream_cap=stream_cap)
    assert event.waits == [30.0]
    pending.assert_not_called()


def test_zero_slots_do_not_even_read_the_switch(clock):
    event = FakeEvent(clock)
    with patch.object(background.streaming_jit, 'streaming_enabled') as enabled:
        background._idle_wait(event, 30.0, stream_cap=0)
    enabled.assert_not_called()


def test_a_stamped_queue_row_with_a_free_stream_slot_is_a_pending_request():
    db.create_podcast(SLUG, f'local://{SLUG}', feed_type='local')
    db.upsert_episode(SLUG, EPISODE, original_url=f'local://{EPISODE}', title='Episode',
                      status='discovered')
    db.upsert_episode(SLUG, EPISODE, reprocess_mode='streaming')
    assert background._stream_request_pending(1, ()) is False
    db.upsert_episode_for_processing(SLUG, EPISODE, f'local://{EPISODE}', 'Episode')
    assert background._stream_request_pending(1, ()) is True
    db.upsert_episode(SLUG, 'abcdef654321', original_url='local://x', title='Other', status='discovered')
    assert ProcessingQueue().acquire(SLUG, 'abcdef654321', lane=LANE_STREAM)
    assert background._stream_request_pending(1, ()) is False
    assert background._stream_request_pending(2, ()) is True


def test_an_unstamped_queue_row_is_not_a_stream_request():
    db.create_podcast(SLUG, f'local://{SLUG}', feed_type='local')
    db.upsert_episode(SLUG, EPISODE, original_url=f'local://{EPISODE}', title='Episode',
                      status='discovered')
    db.upsert_episode_for_processing(SLUG, EPISODE, f'local://{EPISODE}', 'Episode')
    assert background._stream_request_pending(1, ()) is False
