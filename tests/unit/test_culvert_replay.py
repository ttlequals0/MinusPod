"""Replay each vendored Culvert transcript, relay side, against the real client."""
import pytest

import culvert_client
import culvert_identity
import secrets_crypto
from culvert_client import RotationOutcome
from culvert_identity import Identity
from culvert_status import State
from tests.culvert_replay_table import PLAYED
from tests.helper_fake_culvert import (
    SLUG_KEY, ReplayRelay, Waiter, _no_proxy, load_transcript, wait_for, wait_state,  # noqa: F401
)
from culvert_client import CulvertClient


def _identity(headers):
    return Identity(headers['x-culvert-token'], headers['x-culvert-secret'], SLUG_KEY)


def _client(relay, waiter, spec, identity, db=None):
    client = CulvertClient(relay.url, identity, relay.dispatcher(), wait=waiter, rng=lambda: 0.5,
                           worker_limit=spec.get('worker_limit'), db=db, rotate_timeout=5.0)
    waiter.client = client
    return client


@pytest.mark.parametrize('name', sorted(PLAYED))
def test_replay(name, monkeypatch, request):
    spec = PLAYED[name]
    transcript = load_transcript(name)
    db = None
    rotate_frame = next((s['frame'] for s in transcript['steps']
                         if s['actor'] == 'app' and s['kind'] == 'text' and s['frame']['type'] == 'rotate'), None)
    if 'protocol' in spec:
        monkeypatch.setattr(culvert_client, 'PROTOCOL_VERSION', spec['protocol'])
    relay = ReplayRelay(transcript)
    identity = _identity(relay.first_connect_headers)
    waiter = Waiter(instant_calls=spec.get('instant', 1))
    if 'rotate' in spec:
        db = request.getfixturevalue('temp_db')
        monkeypatch.setenv('MINUSPOD_MASTER_PASSPHRASE', 'test-pass-culvert')
        secrets_crypto.reset_cache()
        request.addfinalizer(secrets_crypto.reset_cache)
        for key, value in zip(culvert_identity.IDENTITY_KEYS, identity, strict=True):
            db.set_secret(key, value)
        monkeypatch.setattr(culvert_identity, '_new_value', lambda: rotate_frame['secret'])
    clients = [_client(relay, waiter, spec, identity, db) for _ in range(spec.get('clients', 1))]
    try:
        clients[0].start()
        if spec.get('clients', 1) == 2:
            wait_state(clients[0], State.CONNECTED)
            clients[1].start()
        if 'rotate' in spec:
            wait_state(clients[0], State.CONNECTED)
            assert clients[0].rotate_secret().outcome is RotationOutcome(spec['rotate'])
            if spec.get('reconnect'):
                culvert_client._close_normally(clients[0]._ws)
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
        if 'rotate' in spec:
            stored = culvert_identity.load_identity(db)
            promoted = spec['rotate'] == 'rotated'
            assert stored.pending is None and (stored.identity.instance_secret == rotate_frame['secret']) is promoted
            assert subject.identity == stored.identity
    finally:
        waiter.release()
        for client in clients:
            client.stop()
        relay.stop()
