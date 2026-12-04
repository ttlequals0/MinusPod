"""The sync before a submission reads the delta only; scheduled and first syncs still look up shows."""
import json

import pytest

import community_consent
import community_outbox as outbox
import community_sync_engine as engine
import secrets_crypto
from community_client import Result
from database import Database
from tests.unit.test_community_outbox import CID, INSTANCE_ID, FakeClient
from tests.unit.test_community_sync_engine import page, pattern, upsert

GUID = '00000000-0000-4000-8000-0000000000aa'


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setenv('MINUSPOD_MASTER_PASSPHRASE', 'test-pass-presubmit')
    secrets_crypto.reset_cache()
    Database._instance = None  # type: ignore[attr-defined]
    instance = Database(data_dir=str(tmp_path))
    instance.set_setting('community_consent', 'contribute', is_default=False)
    community_consent.store_instance_id(instance, INSTANCE_ID)
    yield instance
    Database._instance = None  # type: ignore[attr-defined]
    secrets_crypto.reset_cache()


class Recorder(FakeClient):
    def get_shows(self, base_url, prefix):
        self.calls.append(('shows', base_url, None, None, prefix))
        return Result('unavailable', 503, None, None, 'down')


def _feed(db):
    db.create_podcast('example-podcast', 'https://example.com/feed.xml', 'The Daily Tech Show')
    db.get_connection().execute('UPDATE podcasts SET source_guid = ? WHERE slug = ?', (GUID, 'example-podcast'))
    db.get_connection().commit()


def _kinds(client):
    return [call[0] for call in client.calls]


def test_a_delta_sync_before_a_submit_reads_changes_and_skips_show_lookups(db):
    _feed(db)
    db.set_setting(community_consent.CURSOR_KEY, '5', is_default=False)
    db.enqueue_outbox('submit', json.dumps({'text_template': 'x'}), pattern_id=1)
    client = Recorder(Result('created', 201, {'result': 'created', 'community_id': CID}))
    outbox.drain(db, client=client)
    assert _kinds(client) == ['changes', 'submit']


def test_the_first_sync_before_a_submit_still_looks_up_shows(db):
    _feed(db)
    db.enqueue_outbox('submit', json.dumps({'text_template': 'x'}), pattern_id=1)
    client = Recorder(Result('created', 201, {'result': 'created', 'community_id': CID}))
    outbox.drain(db, client=client)
    assert 'shows' in _kinds(client)


def test_a_scheduled_sync_looks_up_shows_after_the_first(db):
    _feed(db)
    db.set_setting(community_consent.CURSOR_KEY, '5', is_default=False)
    client = Recorder()
    engine.sync_now(db, client=client)
    assert _kinds(client).count('shows') == 1


def test_a_submit_dedupes_against_a_pattern_that_arrives_in_the_delta(db):
    _feed(db)
    db.set_setting(community_consent.CURSOR_KEY, '5', is_default=False)
    arriving = pattern(1)
    local = db.create_ad_pattern(scope='global', text_template=arriving['text_template'], source='local')
    body = {'text_template': arriving['text_template'], 'sponsor': 'Acme', 'source_language': 'en'}
    oid = db.enqueue_outbox('submit', json.dumps(body), pattern_id=local)
    client = Recorder(Result('ok', 200, {'vote': 'up'}))
    client.get_changes = lambda base, since: (client.calls.append(('changes', base, None, None, since)),
                                              page([upsert(arriving)], next_=6))[1]
    outbox.drain(db, client=client)
    assert _kinds(client) == ['changes', 'vote']
    assert client.calls[1][3] == arriving['community_id']
    assert json.loads(db.list_outbox(ids=[oid])[0]['result'])['rechecked'] == 'duplicate'
