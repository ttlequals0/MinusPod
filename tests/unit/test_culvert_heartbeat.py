"""Culvert client heartbeat: text ping on the relay's advertised interval, pong tracking, dead-socket reconnect."""
import logging

import pytest

import culvert_client
from culvert_status import State
from tests.helper_fake_culvert import FakeRelay, Waiter, _no_proxy, running_client, wait_for, wait_state  # noqa: F401


@pytest.fixture(autouse=True)
def small_floor(monkeypatch):
    monkeypatch.setattr(culvert_client, 'HEARTBEAT_MIN_SECONDS', 1)


def test_pings_on_the_advertised_interval_and_pong_is_not_an_error():
    with FakeRelay() as relay, running_client(relay.url) as client:
        conn = relay.wait_conn(0)
        conn.send_ready(heartbeat={'intervalSeconds': 1})
        wait_state(client, State.CONNECTED)
        wait_for(lambda: len(conn.pings) >= 3, 6.0, 'three pings')
        gaps = [b - a for a, b in zip(conn.pings, conn.pings[1:], strict=False)]
        assert all(0.7 < gap < 1.6 for gap in gaps)
        assert client.status.snapshot().state == State.CONNECTED
        assert len(relay.conns) == 1


def test_no_ping_without_the_ready_field():
    with FakeRelay() as relay, running_client(relay.url) as client:
        conn = relay.wait_conn(0)
        conn.send_ready()
        wait_state(client, State.CONNECTED)
        conn.closed.wait(2.5)
        assert conn.pings == []


def test_missing_pongs_reconnect_and_log_without_secrets(caplog):
    caplog.set_level(logging.INFO, logger='podcast.culvert.client')
    with FakeRelay() as relay, running_client(relay.url, waiter=Waiter(instant_calls=1)) as client:
        conn = relay.wait_conn(0)
        conn.answer_pings = False
        conn.send_ready(heartbeat={'intervalSeconds': 1})
        wait_state(client, State.CONNECTED)
        relay.wait_conn(1, timeout=8.0).send_ready()
        assert len(conn.pings) == 2
        assert 'Culvert heartbeat unanswered' in caplog.text
        line = next(r.getMessage() for r in caplog.records if 'heartbeat' in r.getMessage())
        assert relay.url not in line and culvert_client.CONNECT_PATH not in line


@pytest.mark.parametrize('value, expected', [
    ({'intervalSeconds': 20}, 20),
    ({'intervalSeconds': 10**9}, 120),
    ({'intervalSeconds': 1}, 1),  # floor patched to 1 in this module
    ({'intervalSeconds': 0}, None),
    ({'intervalSeconds': -5}, None),
    ({'intervalSeconds': '20'}, None),
    ({'intervalSeconds': 2.5}, None),
    ({'intervalSeconds': True}, None),
    ({}, None),
    ('20', None),
    (None, None),
])
def test_heartbeat_interval_parsing(value, expected):
    frame = {'maxStreams': 4, 'windowBytes': 4096, 'chunkBytes': 512, 'heartbeat': value}
    assert culvert_client._limits_from_ready(frame).heartbeat_seconds == expected


def test_the_default_floor_is_ten_seconds(monkeypatch):
    monkeypatch.undo()
    frame = {'maxStreams': 4, 'windowBytes': 4096, 'chunkBytes': 512, 'heartbeat': {'intervalSeconds': 3}}
    assert culvert_client._limits_from_ready(frame).heartbeat_seconds == 10
