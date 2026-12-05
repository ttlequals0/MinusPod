"""POST /patterns/<id>/vote: local effects, the outbox write and the refusals."""
import json

import pytest

import secrets_crypto
from api import get_database
from tests.integration.fingerprint_helpers import csrf
from tests.integration.openapi_conformance import assert_response_conforms
from utils.community_tags import DISABLED_DOWNVOTED

CID = 'a1b2c3d4-0000-4000-8000-000000000001'
TEXT = 'This episode is brought to you by Acme. Visit acme dot com slash show for twenty percent off today.'
CONSENT_KEYS = ('community_consent',)


@pytest.fixture
def db(app_client, monkeypatch):
    monkeypatch.setenv('MINUSPOD_MASTER_PASSPHRASE', 'test-pass-vote')
    secrets_crypto.reset_cache()
    database = get_database()

    def reset():
        for key in CONSENT_KEYS:
            database.clear_setting(key)
        database.clear_secret('community_instance_id')
        database.discard_pending_outbox()
        database.delete_all_community_patterns()

    reset()
    yield database
    reset()
    secrets_crypto.reset_cache()


@pytest.fixture
def community_row(db):
    return db.create_ad_pattern(scope='global', text_template=TEXT, source='community', community_id=CID)


def contribute(client):
    resp = client.put('/api/v1/settings/community-sync', json={'consent': 'contribute'}, headers=csrf(client))
    assert resp.status_code == 200


def vote(client, pattern_id, **body):
    return client.post(f'/api/v1/patterns/{pattern_id}/vote', json=body, headers=csrf(client))


def pending(db):
    return [r for r in db.list_outbox() if r['status'] == 'pending']


def test_downvote_disables_and_enqueues(app_client, db, community_row):
    contribute(app_client)
    resp = vote(app_client, community_row, vote='down', reason='false_positive')
    assert resp.status_code == 200
    body = resp.get_json()
    assert body['community_vote'] == 'down' and body['community_vote_reason'] == 'false_positive'
    assert body['is_active'] is False and body['disabled_reason'] == DISABLED_DOWNVOTED
    queued = pending(db)
    assert len(queued) == 1 and queued[0]['community_id'] == CID
    assert json.loads(queued[0]['body']) == {'vote': 'down', 'reason': 'false_positive'}
    assert_response_conforms('post', '/patterns/{pattern_id}/vote', resp)


def test_a_new_vote_replaces_the_pending_one(app_client, db, community_row):
    contribute(app_client)
    vote(app_client, community_row, vote='up')
    vote(app_client, community_row, vote='down', reason='other')
    queued = pending(db)
    assert len(queued) == 1 and json.loads(queued[0]['body'])['vote'] == 'down'


def test_undo_reenables_only_downvoted_disable(app_client, db, community_row):
    contribute(app_client)
    vote(app_client, community_row, vote='down', reason='not_an_ad')
    body = vote(app_client, community_row, vote='undo').get_json()
    assert body['community_vote'] is None and body['community_vote_reason'] is None
    assert body['is_active'] is True and body['disabled_reason'] is None
    db.update_ad_pattern(community_row, is_active=0, disabled_reason='language_filtered')
    again = vote(app_client, community_row, vote='up').get_json()
    assert again['community_vote'] == 'up' and again['is_active'] is False
    assert again['disabled_reason'] == 'language_filtered'


def test_upvote_after_downvote_turns_the_pattern_back_on(app_client, db, community_row):
    contribute(app_client)
    vote(app_client, community_row, vote='down', reason='other')
    body = vote(app_client, community_row, vote='up').get_json()
    assert body['community_vote'] == 'up' and body['is_active'] is True


def test_vote_on_own_row_409(app_client, db):
    contribute(app_client)
    own = db.create_ad_pattern(scope='global', text_template=TEXT, source='local')
    resp = vote(app_client, own, vote='up')
    assert resp.status_code == 409 and resp.get_json()['code'] == 'not_adsieve'
    imported = db.create_ad_pattern(scope='global', text_template=TEXT + ' two', source='imported', community_id=CID)
    assert vote(app_client, imported, vote='up').get_json()['code'] == 'not_adsieve'
    assert pending(db) == []


def test_vote_without_contribute_409(app_client, db, community_row):
    resp = vote(app_client, community_row, vote='up')
    assert resp.status_code == 409 and resp.get_json()['code'] == 'consent_required'
    app_client.put('/api/v1/settings/community-sync', json={'consent': 'receive'}, headers=csrf(app_client))
    assert vote(app_client, community_row, vote='up').status_code == 409
    assert pending(db) == [] and db.get_ad_pattern_by_id(community_row)['community_vote'] is None


def test_reason_on_up_400(app_client, db, community_row):
    contribute(app_client)
    resp = vote(app_client, community_row, vote='up', reason='other')
    assert resp.status_code == 400 and resp.get_json()['code'] == 'invalid_reason'
    assert vote(app_client, community_row, vote='down', reason='because').status_code == 400
    assert vote(app_client, community_row, vote='sideways').status_code == 400
    assert pending(db) == []


def test_unknown_pattern_404(app_client, db):
    contribute(app_client)
    assert vote(app_client, 987654321, vote='up').status_code == 404


def test_list_and_get_carry_vote_and_edit_state(app_client, db, community_row):
    contribute(app_client)
    vote(app_client, community_row, vote='up')
    listed = next(p for p in app_client.get('/api/v1/patterns').get_json()['patterns'] if p['id'] == community_row)
    assert listed['community_vote'] == 'up' and listed['adsieveEditState'] == 'not_synced'
    single = app_client.get(f'/api/v1/patterns/{community_row}').get_json()
    assert single['adsieveEditState'] == 'not_synced' and 'community_variant_id' in single
    assert_response_conforms('get', '/patterns/{pattern_id}', app_client.get(f'/api/v1/patterns/{community_row}'))
