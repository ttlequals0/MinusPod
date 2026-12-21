"""Culvert client heartbeat: text ping on the relay's advertised interval, pong tracking, dead-socket reconnect."""
import logging
import queue
import threading
import time
from types import SimpleNamespace

import pytest
from websockets.exceptions import ConnectionClosed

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


class SlowWs:
    """Stand-in socket: send() is slow, recv() yields scripted messages then times out."""

    def __init__(self, send_delay=0.0):
        self.sent = []
        self.send_delay = send_delay
        self.inbound = queue.Queue()
        self.closed = threading.Event()
        self.gate = threading.Event()
        self.gate.set()

    def send(self, data):
        self.gate.wait(5.0)
        time.sleep(self.send_delay)
        self.sent.append(data)

    def recv(self, timeout=None):
        try:
            message = self.inbound.get(timeout=timeout)
        except queue.Empty:
            raise TimeoutError from None
        if message is None:
            raise ConnectionClosed(None, None)
        return message

    def close(self, *args):
        self.closed.set()


def make_session(ws, interval):
    limits = culvert_client._Limits(4, 4096, 512, 30, '', interval)
    return culvert_client._Session(ws, limits, lambda *a: None)


def test_ping_overtakes_a_backlog_without_reordering_streams():
    ws = SlowWs(send_delay=0)
    ws.gate.clear()  # hold the writer so the backlog exists when the ping is asked for
    session = make_session(ws, 1)
    streams = [SimpleNamespace(cancelled=False) for _ in range(2)]
    for i in range(40):
        for n, stream in enumerate(streams):
            session._out.put((stream, 's%d-%02d' % (n, i)))
    session._heartbeat(time.monotonic(), 1)
    ws.gate.set()
    wait_for(lambda: len(ws.sent) == 81, 5.0, 'backlog drained')
    assert 'ping' in ws.sent[:4]
    assert not ws.closed.is_set()
    frames = [m for m in ws.sent if m != 'ping']
    for n in range(2):
        assert [m for m in frames if m.startswith('s%d-' % n)] == ['s%d-%02d' % (n, i) for i in range(40)]
    session.abort()


def test_ping_is_sent_when_the_writer_is_idle():
    ws = SlowWs()
    session = make_session(ws, 1)
    session._heartbeat(time.monotonic(), 1)
    wait_for(lambda: ws.sent == ['ping'], 2.0, 'idle ping')
    session.abort()


def test_any_inbound_frame_clears_the_unanswered_mark():
    ws = SlowWs()
    session = make_session(ws, 1)
    session._heartbeat(time.monotonic(), 1)
    assert session._unanswered_since is not None
    ws.inbound.put('{"type":"ack","id":1,"bytes":10}')
    reader = threading.Thread(target=session.run_reader, daemon=True)
    reader.start()
    wait_for(lambda: session._unanswered_since is None, 2.0, 'mark cleared')
    ws.inbound.put(None)
    reader.join(2.0)
    session.abort()


def test_busy_connection_with_late_pong_is_not_closed():
    with FakeRelay() as relay, running_client(relay.url) as client:
        conn = relay.wait_conn(0)
        conn.send_ready(heartbeat={'intervalSeconds': 1})
        wait_state(client, State.CONNECTED)
        conn.answer_pings = False
        for i in range(3):
            conn.send({'type': 'ack', 'id': 99, 'bytes': 1})
            time.sleep(1.0)
        assert len(relay.conns) == 1 and not conn.closed.is_set()
