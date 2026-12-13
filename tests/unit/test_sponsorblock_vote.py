import json
import os
import sys
import tempfile
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
import requests

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..', 'src'))
os.environ.setdefault('MINUSPOD_DATA_DIR', tempfile.mkdtemp(prefix='sb-vote-test-'))

from youtube import sponsorblock_vote as sbv  # noqa: E402

SLUG = 'yt-sb-vote'
EPISODE = 'a1b2c3d4e5f6'
USER_ID = 'u' * 40
SB = {'category': 'sponsor', 'was_cut': True, 'source': 'sponsorblock'}
MARKERS = [
    {**SB, 'start': 10.0, 'end': 40.0, 'sb_uuid': 'uuid-one'},
    {**SB, 'start': 100.0, 'end': 130.0, 'sb_uuid': 'uuid-two'},
    {**SB, 'start': 200.0, 'end': 230.0, 'sb_uuid': 'uuid-own'},
    {'start': 300.0, 'end': 330.0, 'category': 'sponsor', 'was_cut': True, 'detection_stage': 'llm'},
]
URL = f'/api/v1/feeds/{SLUG}/episodes/{EPISODE}/sponsorblock/vote'


def _authed(client):
    with client.session_transaction() as sess:
        sess['authenticated'] = True
    client.get('/api/v1/auth/status')


def _csrf(client):
    for cookie in client._cookies.values():
        if cookie.key == 'minuspod_csrf':
            return {'X-CSRF-Token': cookie.value}
    return {}


def _enable(db, on=True):
    db.set_setting('youtube_sb_vote_enabled', 'true' if on else 'false', is_default=False)


def _response(status=200, text='', headers=None):
    resp = MagicMock()
    resp.status_code, resp.text, resp.headers = status, text, headers or {}
    return resp


class _InlineThread:
    def __init__(self, target, args=(), **_):
        self.target, self.args = target, args

    def start(self):
        self.target(*self.args)


@pytest.fixture
def seeded(app_client):
    from api import get_database
    db = get_database()
    _authed(app_client)
    db.create_podcast(SLUG, 'youtube://playlist/PL1', title='YT', feed_type='youtube')
    db.upsert_episode(SLUG, EPISODE, title='Ep', status='processed', original_url='https://example.com/a.mp3')
    db.save_episode_details(SLUG, EPISODE, ad_markers=MARKERS)
    db.update_episode_sponsorblock(
        SLUG, EPISODE, youtube_video_id='vid12345678', sb_state='done',
        sb_segment_uuids=json.dumps(['uuid-one', 'uuid-two']),
        sb_submissions=json.dumps([{'start': 200, 'end': 230, 'status': 'submitted', 'uuid': 'uuid-own'}]))
    _enable(db)
    try:
        with patch('youtube.settings.sb_user_id', return_value=USER_ID):
            yield app_client, db
    finally:
        _enable(db, False)
        db.delete_podcast(SLUG)


def _votes(db):
    return sbv.votes_cast(db.get_episode(SLUG, EPISODE))


def test_send_vote_request_shape():
    with patch('youtube.sponsorblock_vote.safe_post', return_value=_response(200)) as post:
        outcome, retry = sbv.send_vote('abc', USER_ID, 'down')
    assert outcome == {'status': 'sent', 'httpStatus': 200, 'detail': None} and retry is None
    url = post.call_args.args[0]
    assert url.startswith('https://sponsor.ajay.app/api/voteOnSponsorTime?')
    assert 'UUID=abc' in url and f'userID={USER_ID}' in url and 'type=0' in url
    assert post.call_args.kwargs['headers']['X-CLIENT-NAME']


def test_send_vote_failures():
    with patch('youtube.sponsorblock_vote.safe_post', return_value=_response(403, f'banned {USER_ID}')):
        outcome, _ = sbv.send_vote('abc', USER_ID, 'up')
    assert outcome['status'] == 'failed' and outcome['httpStatus'] == 403 and USER_ID not in outcome['detail']
    with patch('youtube.sponsorblock_vote.safe_post', return_value=_response(429, '', {'Retry-After': '30'})):
        outcome, retry = sbv.send_vote('abc', USER_ID, 'up')
    assert outcome['httpStatus'] == 429 and retry == 30
    with patch('youtube.sponsorblock_vote.safe_post', side_effect=requests.ConnectionError('x')):
        outcome, _ = sbv.send_vote('abc', USER_ID, 'up')
    assert outcome == {'status': 'failed', 'httpStatus': None, 'detail': 'request failed: ConnectionError'}


def test_route_records_vote_and_repeat_is_noop(seeded):
    client, db = seeded
    with patch('youtube.sponsorblock_vote.safe_post', return_value=_response(200)) as post:
        resp = client.post(URL, json={'uuid': 'uuid-one', 'vote': 'up'}, headers=_csrf(client))
        again = client.post(URL, json={'uuid': 'uuid-one', 'vote': 'up'}, headers=_csrf(client))
        flipped = client.post(URL, json={'uuid': 'uuid-one', 'vote': 'down'}, headers=_csrf(client))
    assert resp.status_code == 200
    body = resp.get_json()
    assert body['uuid'] == 'uuid-one' and body['vote'] == 'up' and body['status'] == 'sent'
    assert body['origin'] == 'manual' and body['at']
    assert again.status_code == 200 and post.call_count == 2
    assert flipped.get_json()['vote'] == 'down' and _votes(db)['uuid-one']['vote'] == 'down'


def test_route_refusals(seeded):
    client, db = seeded
    post = lambda body: client.post(URL, json=body, headers=_csrf(client))
    with patch('youtube.sponsorblock_vote.safe_post') as send:
        assert post({'uuid': 'nope', 'vote': 'up'}).status_code == 404
        own = post({'uuid': 'uuid-own', 'vote': 'up'})
        assert own.status_code == 409 and own.get_json()['code'] == 'own_submission'
        assert post({'uuid': 'uuid-one', 'vote': 'maybe'}).status_code == 400
        assert post({'uuid': 'uuid-one', 'vote': ['up']}).status_code == 400
        assert post({'vote': 'up'}).status_code == 400
        _enable(db, False)
        off = post({'uuid': 'uuid-one', 'vote': 'up'})
        assert off.status_code == 409 and off.get_json()['code'] == 'vote_disabled'
        _enable(db)
        with patch('youtube.settings.sb_user_id', return_value=''):
            assert post({'uuid': 'uuid-one', 'vote': 'up'}).get_json()['code'] == 'no_user_id'
        assert client.post(f'/api/v1/feeds/{SLUG}/episodes/ffffffffffff/sponsorblock/vote',
                           json={'uuid': 'uuid-one', 'vote': 'up'}, headers=_csrf(client)).status_code == 404
    send.assert_not_called()


def test_route_failure_mapping_and_retry(seeded):
    client, db = seeded
    with patch('youtube.sponsorblock_vote.safe_post', return_value=_response(403, 'no')):
        resp = client.post(URL, json={'uuid': 'uuid-one', 'vote': 'up'}, headers=_csrf(client))
    assert resp.status_code == 502 and resp.get_json()['vote']['status'] == 'failed'
    assert _votes(db)['uuid-one']['httpStatus'] == 403
    with patch('youtube.sponsorblock_vote.safe_post', return_value=_response(429, '', {'Retry-After': '12'})):
        resp = client.post(URL, json={'uuid': 'uuid-one', 'vote': 'up'}, headers=_csrf(client))
    assert resp.status_code == 429 and resp.headers['Retry-After'] == '12'
    with patch('youtube.sponsorblock_vote.safe_post', return_value=_response(200)):
        assert client.post(URL, json={'uuid': 'uuid-one', 'vote': 'up'}, headers=_csrf(client)).status_code == 200
    assert _votes(db)['uuid-one']['status'] == 'sent'


def test_episode_json_exposes_vote_state(seeded):
    client, db = seeded
    with patch('youtube.sponsorblock_vote.safe_post', return_value=_response(200)):
        client.post(URL, json={'uuid': 'uuid-one', 'vote': 'up'}, headers=_csrf(client))
    ep = client.get(f'/api/v1/feeds/{SLUG}/episodes/{EPISODE}').get_json()
    assert ep['sponsorBlock']['voteAllowed'] is True and ep['sponsorBlock']['voteBlockReason'] is None
    assert ep['sponsorBlock']['votes']['uuid-one']['vote'] == 'up'
    by_uuid = {m['sb_uuid']: m for m in ep['adMarkers'] if m.get('sb_uuid')}
    assert by_uuid['uuid-one']['sbVote']['vote'] == 'up' and by_uuid['uuid-one']['sbOwn'] is False
    assert by_uuid['uuid-two']['sbVote'] is None
    assert by_uuid['uuid-own']['sbOwn'] is True
    _enable(db, False)
    ep = client.get(f'/api/v1/feeds/{SLUG}/episodes/{EPISODE}').get_json()
    assert ep['sponsorBlock']['voteAllowed'] is False and ep['sponsorBlock']['voteBlockReason'] == 'disabled'


def test_thumbs_up_upvotes_cut_segments_once(seeded):
    client, db = seeded
    with patch('youtube.sponsorblock_vote.threading', SimpleNamespace(Thread=_InlineThread)), \
            patch('youtube.sponsorblock_vote.safe_post', return_value=_response(200)) as post:
        resp = client.put(f'/api/v1/feeds/{SLUG}/episodes/{EPISODE}/rating', json={'rating': 'up'},
                          headers=_csrf(client))
        assert resp.status_code == 200
        sent = {u: r for u, r in _votes(db).items()}
        assert set(sent) == {'uuid-one', 'uuid-two'} and all(r['origin'] == 'auto' and r['vote'] == 'up'
                                                             for r in sent.values())
        client.put(f'/api/v1/feeds/{SLUG}/episodes/{EPISODE}/rating', json={'rating': 'up'}, headers=_csrf(client))
    assert post.call_count == 2


def test_thumbs_up_keeps_an_earlier_downvote(seeded):
    client, db = seeded
    with patch('youtube.sponsorblock_vote.safe_post', return_value=_response(200)):
        client.post(URL, json={'uuid': 'uuid-one', 'vote': 'down'}, headers=_csrf(client))
    with patch('youtube.sponsorblock_vote.threading', SimpleNamespace(Thread=_InlineThread)), \
            patch('youtube.sponsorblock_vote.safe_post', return_value=_response(200)):
        client.put(f'/api/v1/feeds/{SLUG}/episodes/{EPISODE}/rating', json={'rating': 'up'}, headers=_csrf(client))
    assert _votes(db)['uuid-one']['vote'] == 'down' and _votes(db)['uuid-two']['vote'] == 'up'


def test_thumbs_up_with_voting_off_sends_nothing(seeded):
    client, db = seeded
    _enable(db, False)
    with patch('youtube.sponsorblock_vote.threading', SimpleNamespace(Thread=_InlineThread)), \
            patch('youtube.sponsorblock_vote.safe_post') as post:
        assert client.put(f'/api/v1/feeds/{SLUG}/episodes/{EPISODE}/rating', json={'rating': 'up'},
                          headers=_csrf(client)).status_code == 200
    post.assert_not_called()
    assert _votes(db) == {}


def test_auto_upvote_failure_is_recorded_and_request_succeeds(seeded):
    client, db = seeded
    with patch('youtube.sponsorblock_vote.threading', SimpleNamespace(Thread=_InlineThread)), \
            patch('youtube.sponsorblock_vote.safe_post', side_effect=requests.Timeout('t')):
        resp = client.put(f'/api/v1/feeds/{SLUG}/episodes/{EPISODE}/rating', json={'rating': 'up'},
                          headers=_csrf(client))
    assert resp.status_code == 200
    assert {r['status'] for r in _votes(db).values()} == {'failed'}


def test_thumbs_up_skips_own_submission_and_uncut(seeded):
    client, db = seeded
    ep = db.get_episode(SLUG, EPISODE)
    assert sbv.cut_uuids(ep) == ['uuid-one', 'uuid-two', 'uuid-own']
    with patch('youtube.sponsorblock_vote.threading', SimpleNamespace(Thread=_InlineThread)), \
            patch('youtube.sponsorblock_vote.safe_post', return_value=_response(200)):
        client.put(f'/api/v1/feeds/{SLUG}/episodes/{EPISODE}/rating', json={'rating': 'up'}, headers=_csrf(client))
    assert 'uuid-own' not in _votes(db)


def test_thread_start_failure_does_not_break_rating(seeded):
    client, db = seeded
    with patch('youtube.sponsorblock_vote.threading', SimpleNamespace(Thread=MagicMock(side_effect=RuntimeError('no threads')))):
        resp = client.put(f'/api/v1/feeds/{SLUG}/episodes/{EPISODE}/rating', json={'rating': 'up'},
                          headers=_csrf(client))
    assert resp.status_code == 200


def test_confirm_upvotes_and_reject_offers_downvote(seeded):
    client, db = seeded
    corrections = f'/api/v1/episodes/{SLUG}/{EPISODE}/corrections'
    ad = {'start': 10.0, 'end': 40.0}
    with patch('youtube.sponsorblock_vote.threading', SimpleNamespace(Thread=_InlineThread)), \
            patch('youtube.sponsorblock_vote.safe_post', return_value=_response(200)) as post:
        resp = client.post(corrections, json={'type': 'confirm', 'original_ad': ad}, headers=_csrf(client))
        assert resp.status_code == 200, resp.get_json()
        assert post.call_count == 1 and _votes(db)['uuid-one']['origin'] == 'auto'
        rejected = client.post(corrections, json={'type': 'reject', 'original_ad': {'start': 100.0, 'end': 130.0}},
                               headers=_csrf(client))
    assert rejected.status_code == 200, rejected.get_json()
    assert rejected.get_json()['sponsorblockVoteOffer'] == {'uuid': 'uuid-two', 'category': 'sponsor'}
    _enable(db, False)
    again = client.post(corrections, json={'type': 'reject', 'original_ad': {'start': 10.0, 'end': 40.0}},
                        headers=_csrf(client))
    assert 'sponsorblockVoteOffer' not in again.get_json()


def test_migration_adds_column_without_touching_rows(tmp_path):
    from database import Database
    Database._instance = None
    try:
        db = Database(data_dir=str(tmp_path))
        db.create_podcast('mig', 'youtube://playlist/PL1', title='M', feed_type='youtube')
        db.upsert_episode('mig', 'ep1', title='Ep')
        db.update_episode_sponsorblock('mig', 'ep1', sb_submissions='[{"status": "submitted"}]')
        conn = db.get_connection()
        conn.execute('ALTER TABLE episodes DROP COLUMN sb_votes_cast')
        conn.commit()
        Database._instance = None
        db = Database(data_dir=str(tmp_path))
        row = db.get_episode('mig', 'ep1')
        assert 'sb_votes_cast' in row and row['sb_votes_cast'] is None
        assert row['sb_submissions'] == '[{"status": "submitted"}]'
        assert db.record_sponsorblock_vote('mig', 'ep1', 'u', {'vote': 'up', 'status': 'sent'})
        assert sbv.votes_cast(db.get_episode('mig', 'ep1'))['u']['vote'] == 'up'
    finally:
        Database._instance = None


def test_stats_endpoint(seeded):
    client, db = seeded
    db.update_episode_sponsorblock(
        SLUG, EPISODE, sb_votes_cast=json.dumps({
            'a': {'vote': 'up', 'status': 'sent'}, 'b': {'vote': 'down', 'status': 'sent'},
            'c': {'vote': 'up', 'status': 'failed'}}))
    db.upsert_episode(SLUG, 'b1b2c3d4e5f6', title='Waiting', status='discovered', original_url='https://example.com/b.mp3')
    db.update_episode_sponsorblock(SLUG, 'b1b2c3d4e5f6', sb_state='waiting')
    body = client.get('/api/v1/stats/sponsorblock').get_json()
    assert body['episodesWithMarks'] == 1 and body['segmentsUsed'] == 3
    assert body['secondsRemoved'] == 90.0
    assert body['segmentsByCategory'] == [{'category': 'sponsor', 'segments': 3, 'seconds': 90.0}]
    assert body['episodesWaiting'] == 1 and body['episodesWatching'] == 0 and body['episodesExhausted'] == 0
    assert body['submissions'] == {'submitted': 1, 'duplicate': 0, 'failed': 0}
    assert body['votes'] == {'up': 1, 'down': 1, 'failed': 1}
    assert body['votingEnabled'] is True and body['voteBlockReason'] is None
    _enable(db, False)
    assert client.get('/api/v1/stats/sponsorblock').get_json()['voteBlockReason'] == 'disabled'


def test_stats_endpoint_empty(app_client):
    _authed(app_client)
    body = app_client.get('/api/v1/stats/sponsorblock').get_json()
    assert body['segmentsUsed'] == 0 and body['segmentsByCategory'] == []
    assert body['votes'] == {'up': 0, 'down': 0, 'failed': 0}
