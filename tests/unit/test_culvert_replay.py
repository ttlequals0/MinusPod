"""Replay each vendored Culvert transcript, relay side, against the real client."""
import pytest

import culvert_client
from culvert_identity import Identity
from culvert_status import State
from tests.culvert_replay_table import PLAYED
from tests.helper_fake_culvert import (
    SLUG_KEY, ReplayRelay, Waiter, _no_proxy, load_transcript, wait_for, wait_state,  # noqa: F401
)
from culvert_client import CulvertClient


def _identity(headers):
    return Identity(headers['x-culvert-token'], headers['x-culvert-secret'], SLUG_KEY)


def _client(relay, waiter, spec, identity):
    client = CulvertClient(relay.url, identity, relay.dispatcher(), wait=waiter, rng=lambda: 0.5,
                           worker_limit=spec.get('worker_limit'))
    waiter.client = client
    return client


@pytest.mark.parametrize('name', sorted(PLAYED))
def test_replay(name, monkeypatch):
    spec = PLAYED[name]
    transcript = load_transcript(name)
    if 'protocol' in spec:
        monkeypatch.setattr(culvert_client, 'PROTOCOL_VERSION', spec['protocol'])
    relay = ReplayRelay(transcript)
    identity = _identity(relay.first_connect_headers)
    waiter = Waiter(instant_calls=spec.get('instant', 1))
    clients = [_client(relay, waiter, spec, identity) for _ in range(spec.get('clients', 1))]
    try:
        clients[0].start()
        if spec.get('clients', 1) == 2:
            wait_state(clients[0], State.CONNECTED)
            clients[1].start()
        relay.wait_done()
        relay.assert_clean()
        subject = clients[0]
        wait_state(subject, spec['state'])
        snapshot = subject.status.snapshot()
        if 'error' in spec:
            assert snapshot.last_error == spec['error']
        if spec.get('terminal'):
            wait_for(lambda: subject.terminal, what='the client to stop retrying')
            assert not waiter.delays
        if 'delay' in spec:
            assert waiter.delays[:1] == [spec['delay']]
        if spec.get('clients', 1) == 2:
            wait_state(clients[1], State.CONNECTED)
    finally:
        waiter.release()
        for client in clients:
            client.stop()
        relay.stop()
