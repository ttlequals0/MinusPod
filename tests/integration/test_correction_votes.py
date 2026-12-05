"""A confirm votes on AdSieve patterns, per ad or by the episode thumbs up; a reject only offers a downvote."""
import json

import pytest

import secrets_crypto
from api import get_database
from tests.integration.fingerprint_helpers import csrf

SLUG = 'vote-corr-feed'
EPISODE = 'd1e2f3a4b5c6'
CID = 'a1b2c3d4-0000-4000-8000-000000000009'
TEXT = 'This episode is brought to you by Acme. Visit acme dot com slash show for twenty percent off today.'

pytestmark = pytest.mark.usefixtures('held_widen_sixty')


@pytest.fixture
def ep(app_client, monkeypatch):
    monkeypatch.setenv('MINUSPOD_MASTER_PASSPHRASE', 'test-pass-corr')
    secrets_crypto.reset_cache()
    db = get_database()
    db.create_podcast(SLUG, 'https://example.com/feed.xml', 'Vote Show')
    pattern_id = db.create_ad_pattern(scope='global', text_template=TEXT, source='community', community_id=CID)
    marker = {'start': 900.0, 'end': 960.0, 'confidence': 0.95, 'sponsor': 'Acme', 'reason': 'match',
              'category': 'sponsor', 'action_applied': 'remove', 'detection_stage': 'first_pass',
              'was_cut': True, 'pattern_id': pattern_id}
    db.upsert_episode(slug=SLUG, episode_id=EPISODE, original_url='https://example.com/ep.mp3', title='Ep',
                      original_duration=3600.0, status='processed')
    db.save_episode_details(SLUG, EPISODE, transcript_text='[00:00:00.000 --> 00:00:30.000] hi', ad_markers=[marker])
    app_client.pattern_id = pattern_id
    yield app_client
    db.delete_podcast(SLUG)
    db.clear_setting('community_consent')
    db.clear_secret('community_instance_id')
    db.discard_pending_outbox()
    db.delete_all_community_patterns()
    secrets_crypto.reset_cache()


def contribute(client):
    client.put('/api/v1/settings/community-sync', json={'consent': 'contribute'}, headers=csrf(client))


def correct(client, kind):
    return client.post(f'/api/v1/episodes/{SLUG}/{EPISODE}/corrections', headers=csrf(client),
                       json={'type': kind, 'original_ad': {'start': 900.0, 'end': 960.0,
                                                           'pattern_id': client.pattern_id}})


def queued(db):
    return [r for r in db.list_outbox() if r['status'] == 'pending']


def test_single_confirm_upvotes_once(ep):
    contribute(ep)
    db = get_database()
    assert correct(ep, 'confirm').status_code == 200
    assert db.get_ad_pattern_by_id(ep.pattern_id)['community_vote'] == 'up'
    assert [json.loads(r['body']) for r in queued(db)] == [{'vote': 'up'}]
    correct(ep, 'confirm')
    assert len(queued(db)) == 1


def rate(client, body=None):
    return client.put(f'/api/v1/feeds/{SLUG}/episodes/{EPISODE}/rating', json=body or {'rating': 'up'}, headers=csrf(client))


def test_thumbs_up_upvotes_the_matched_pattern_once(ep):
    contribute(ep)
    db = get_database()
    resp = rate(ep)
    assert resp.status_code == 200 and resp.get_json()['confirmedMarkers'] == 1
    assert db.get_ad_pattern_by_id(ep.pattern_id)['community_vote'] == 'up'
    assert [json.loads(r['body']) for r in queued(db)] == [{'vote': 'up'}]
    rate(ep)
    assert len(queued(db)) == 1


def test_two_markers_on_one_pattern_cast_one_vote(ep):
    contribute(ep)
    db = get_database()
    marker = {'start': 1200.0, 'end': 1260.0, 'confidence': 0.95, 'sponsor': 'Acme', 'reason': 'match',
              'category': 'sponsor', 'action_applied': 'remove', 'detection_stage': 'first_pass',
              'was_cut': True, 'pattern_id': ep.pattern_id}
    first = json.loads(db.get_episode(SLUG, EPISODE)['ad_markers_json'])
    db.save_episode_details(SLUG, EPISODE, ad_markers=[*first, marker])
    assert rate(ep).get_json()['confirmedMarkers'] == 2
    assert len(queued(db)) == 1


def test_thumbs_up_after_a_per_ad_confirm_does_not_vote_again(ep):
    contribute(ep)
    db = get_database()
    correct(ep, 'confirm')
    assert rate(ep).get_json()['confirmedMarkers'] == 0
    assert len(queued(db)) == 1


def test_thumbs_up_without_confirming_markers_sends_no_vote(ep):
    contribute(ep)
    db = get_database()
    assert rate(ep, {'rating': 'up', 'confirm_markers': False}).status_code == 200
    assert queued(db) == [] and db.get_ad_pattern_by_id(ep.pattern_id)['community_vote'] is None


def test_thumbs_down_and_removing_the_rating_send_no_vote(ep):
    contribute(ep)
    db = get_database()
    rate(ep, {'rating': 'down'})
    assert queued(db) == []
    rate(ep)
    ep.delete(f'/api/v1/feeds/{SLUG}/episodes/{EPISODE}/rating', headers=csrf(ep))
    assert db.get_ad_pattern_by_id(ep.pattern_id)['community_vote'] == 'up' and len(queued(db)) == 1


def test_thumbs_up_sends_no_vote_without_contribute(ep):
    ep.put('/api/v1/settings/community-sync', json={'consent': 'receive'}, headers=csrf(ep))
    db = get_database()
    assert rate(ep).status_code == 200
    assert queued(db) == [] and db.get_ad_pattern_by_id(ep.pattern_id)['community_vote'] is None


def test_thumbs_up_leaves_a_downvote_alone(ep):
    contribute(ep)
    db = get_database()
    ep.post(f'/api/v1/patterns/{ep.pattern_id}/vote', json={'vote': 'down', 'reason': 'other'}, headers=csrf(ep))
    before = len(queued(db))
    rate(ep)
    assert db.get_ad_pattern_by_id(ep.pattern_id)['community_vote'] == 'down' and len(queued(db)) == before


def test_thumbs_up_on_a_local_pattern_sends_no_vote(ep):
    contribute(ep)
    db = get_database()
    db.update_ad_pattern(ep.pattern_id, source='local')
    assert rate(ep).status_code == 200
    assert queued(db) == []


def test_a_failed_vote_does_not_fail_the_rating(ep, monkeypatch):
    contribute(ep)
    monkeypatch.setattr('api.patterns.upvote_confirmed_match', lambda *a, **k: (_ for _ in ()).throw(RuntimeError('down')))
    resp = rate(ep)
    assert resp.status_code == 200 and resp.get_json()['confirmedMarkers'] == 1


def test_confirm_does_not_override_downvote(ep):
    contribute(ep)
    db = get_database()
    ep.post(f'/api/v1/patterns/{ep.pattern_id}/vote', json={'vote': 'down', 'reason': 'other'}, headers=csrf(ep))
    correct(ep, 'confirm')
    row = db.get_ad_pattern_by_id(ep.pattern_id)
    assert row['community_vote'] == 'down' and row['community_vote_reason'] == 'other'


def test_reject_offers_and_sends_nothing(ep):
    contribute(ep)
    db = get_database()
    body = correct(ep, 'reject').get_json()
    assert body['adsieveVoteOffer'] == {'patternId': ep.pattern_id, 'communityId': CID, 'sponsor': None}
    assert queued(db) == [] and db.get_ad_pattern_by_id(ep.pattern_id)['community_vote'] is None


def test_reject_after_a_downvote_offers_nothing(ep):
    contribute(ep)
    ep.post(f'/api/v1/patterns/{ep.pattern_id}/vote', json={'vote': 'down', 'reason': 'other'}, headers=csrf(ep))
    assert 'adsieveVoteOffer' not in correct(ep, 'reject').get_json()


@pytest.mark.parametrize('kind', ['confirm', 'reject'])
def test_no_vote_and_no_offer_without_contribute(ep, kind):
    ep.put('/api/v1/settings/community-sync', json={'consent': 'receive'}, headers=csrf(ep))
    db = get_database()
    body = correct(ep, kind).get_json()
    assert 'adsieveVoteOffer' not in body and queued(db) == []
    assert db.get_ad_pattern_by_id(ep.pattern_id)['community_vote'] is None


def test_own_pattern_gets_no_vote_or_offer(ep):
    contribute(ep)
    db = get_database()
    db.update_ad_pattern(ep.pattern_id, source='local')
    assert 'adsieveVoteOffer' not in correct(ep, 'reject').get_json()
    correct(ep, 'confirm')
    assert queued(db) == []
