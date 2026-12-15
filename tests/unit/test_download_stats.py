"""GET /stats/downloads aggregates over episode_downloads."""
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from database.downloads import client_name
from tests.integration.test_stats_lists_api import _authed

SLUG = 'example-podcast'
OTHER = 'other-podcast'
EPISODE = 'a1b2c3d4e5f6'
URL = '/api/v1/stats/downloads'
CASES = Path(__file__).resolve().parents[2] / 'frontend' / 'src' / 'utils' / 'userAgent.cases.json'


@pytest.fixture
def db(temp_db):
    for slug, title in ((SLUG, 'Example Podcast'), (OTHER, 'Other Podcast')):
        temp_db.create_podcast(slug, 'https://example.com/feed.xml', title)
        temp_db.upsert_episode(slug, EPISODE, original_url='https://example.com/e.mp3', title='E')
    return temp_db


def _dl(db, ip, agent, now, slug=SLUG, episode=EPISODE, key=None):
    db.record_download(slug, episode, ip, agent, subscriber_key_id=key, now=now)


def _get(app_client, query=''):
    _authed(app_client)
    return app_client.get(f'{URL}?{query}' if query else URL)


@pytest.mark.parametrize('case', json.loads(CASES.read_text()), ids=lambda c: repr(c['userAgent']))
def test_client_name_matches_frontend_cases(case):
    assert client_name(case['userAgent']) == case['client']


def test_empty_table(app_client, db):
    body = _get(app_client).get_json()
    assert body['totals'] == {'downloads': 0, 'requests': 0, 'uniqueClients': 0, 'uniqueEpisodes': 0}
    assert body['bySubscriber'] == body['byPodcast'] == body['byClient'] == body['byDay'] == []
    assert body['enabled'] is True and isinstance(body['retentionDays'], int)


def test_totals_and_subscribers(app_client, db):
    live = db.create_feed_subscriber_key(SLUG, 'Phone')
    dead = db.create_feed_subscriber_key(SLUG, 'Old')
    db.revoke_feed_subscriber_key(SLUG, dead['id'])
    _dl(db, '203.0.113.1', 'Overcast/3.0', '2026-10-14T10:00:00Z', key=live['id'])
    _dl(db, '203.0.113.1', 'Overcast/3.0', '2026-10-14T10:05:00Z', key=live['id'])
    _dl(db, '203.0.113.2', 'Overcast/4.0', '2026-10-15T10:00:00Z', key=live['id'])
    _dl(db, '203.0.113.3', 'Pocket Casts', '2026-10-15T11:00:00Z', key=dead['id'])
    _dl(db, '203.0.113.3', 'Pocket Casts', '2026-10-15T11:00:00Z', slug=OTHER)
    body = _get(app_client).get_json()
    assert body['totals'] == {'downloads': 4, 'requests': 5, 'uniqueClients': 3, 'uniqueEpisodes': 2}
    subs = {s['subscriberKeyId']: s for s in body['bySubscriber']}
    assert [s['subscriberKeyId'] for s in body['bySubscriber']][0] == live['id']
    assert subs[live['id']]['downloads'] == 2 and subs[live['id']]['requests'] == 3
    assert subs[live['id']]['distinctIps'] == 2 and subs[live['id']]['revoked'] is False
    assert subs[live['id']]['label'] == 'Phone' and subs[live['id']]['feedSlug'] == SLUG
    assert subs[live['id']]['feedTitle'] == 'Example Podcast'
    assert subs[live['id']]['lastSeenAt'] == '2026-10-15T10:00:00Z'
    assert subs[dead['id']]['revoked'] is True
    none = subs[None]
    assert none['downloads'] == 1 and none['label'] is None and none['feedSlug'] is None


def test_no_null_row_without_keyless_downloads(app_client, db):
    key = db.create_feed_subscriber_key(SLUG, 'Phone')
    _dl(db, '203.0.113.1', 'a', '2026-10-14T10:00:00Z', key=key['id'])
    ids = [s['subscriberKeyId'] for s in _get(app_client).get_json()['bySubscriber']]
    assert ids == [key['id']]


def test_top_ten_truncation_and_client_folding(app_client, db):
    for i in range(12):
        slug = f'pod-{i}'
        db.create_podcast(slug, 'https://example.com/feed.xml', f'Pod {i}')
        db.upsert_episode(slug, EPISODE, original_url='https://example.com/e.mp3', title='E')
        _dl(db, '203.0.113.9', f'App{i}/1.0', '2026-10-14T10:00:00Z', slug=slug)
    _dl(db, '203.0.113.9', 'App0/2.0', '2026-10-14T10:00:00Z', slug='pod-0')
    _dl(db, '203.0.113.9', '', '2026-10-14T10:00:00Z', slug='pod-1')
    body = _get(app_client).get_json()
    assert len(body['byPodcast']) == 10 and len(body['byClient']) == 10
    assert body['byPodcast'][0]['slug'] in ('pod-0', 'pod-1')
    assert body['byClient'][0] == {'client': 'App0', 'downloads': 2, 'requests': 2}
    assert len(body['bySubscriber']) == 1


def test_range_tz_and_slug_filters(app_client, db):
    _dl(db, '203.0.113.1', 'a', '2026-10-14T22:30:00Z')
    _dl(db, '203.0.113.2', 'a', '2026-10-15T21:30:00Z', slug=OTHER)
    body = _get(app_client, 'from=2026-10-14&to=2026-10-14').get_json()
    assert body['totals']['downloads'] == 1 and body['byDay'] == [{'date': '2026-10-14', 'downloads': 1}]
    # 22:30Z on the 14th is 00:30 on the 15th in Stockholm
    body = _get(app_client, 'tz=Europe/Stockholm&from=2026-10-14&to=2026-10-14').get_json()
    assert body['totals']['downloads'] == 0
    body = _get(app_client, 'tz=Europe/Stockholm&from=2026-10-15&to=2026-10-15').get_json()
    assert body['byDay'] == [{'date': '2026-10-15', 'downloads': 2}]
    body = _get(app_client, f'podcastSlug={OTHER}').get_json()
    assert body['totals']['downloads'] == 1 and [p['slug'] for p in body['byPodcast']] == [OTHER]


def test_invalid_date_is_400(app_client, db):
    assert _get(app_client, 'from=nope').status_code == 400
    assert _get(app_client, 'to=nope').status_code == 400


def test_by_day_is_continuous_without_leading_days(app_client, db):
    _dl(db, '203.0.113.1', 'a', '2026-10-14T10:00:00Z')
    _dl(db, '203.0.113.2', 'a', '2026-10-17T10:00:00Z')
    body = _get(app_client, 'to=2026-10-19').get_json()
    assert body['byDay'] == [{'date': d, 'downloads': n} for d, n in (
        ('2026-10-14', 1), ('2026-10-15', 0), ('2026-10-16', 0), ('2026-10-17', 1),
        ('2026-10-18', 0), ('2026-10-19', 0))]
    body = _get(app_client, 'from=2026-10-16&to=2026-10-17').get_json()
    assert [d['date'] for d in body['byDay']] == ['2026-10-16', '2026-10-17']
    body = _get(app_client, 'from=2026-10-12&to=2026-10-14').get_json()
    assert [(d['date'], d['downloads']) for d in body['byDay']] == [
        ('2026-10-12', 0), ('2026-10-13', 0), ('2026-10-14', 1)]


def test_by_day_caps_a_future_to_at_today(app_client, db):
    today = datetime.now(timezone.utc).date()
    start = today - timedelta(days=2)
    _dl(db, '203.0.113.1', 'a', f'{start.isoformat()}T10:00:00Z')
    far = (today + timedelta(days=30)).isoformat()
    body = _get(app_client, f'to={far}').get_json()
    assert [d['date'] for d in body['byDay']] == [
        (start + timedelta(days=i)).isoformat() for i in range(3)]


def test_by_day_empty_scope_is_empty(app_client, db):
    _dl(db, '203.0.113.1', 'a', '2026-10-14T10:00:00Z')
    assert _get(app_client, 'from=2026-11-01&to=2026-11-05').get_json()['byDay'] == []


@pytest.mark.parametrize('tz, stamp, local_day', [
    ('Asia/Kathmandu', '2026-10-14T18:14:59Z', '2026-10-14'),
    ('Asia/Kathmandu', '2026-10-14T18:15:00Z', '2026-10-15'),
    ('Asia/Kolkata', '2026-10-14T18:29:59Z', '2026-10-14'),
    ('Asia/Kolkata', '2026-10-14T18:30:00Z', '2026-10-15'),
    ('America/New_York', '2026-11-01T03:59:59Z', '2026-10-31'),
    ('America/New_York', '2026-11-01T04:00:00Z', '2026-11-01'),
    ('America/New_York', '2026-11-02T04:59:59Z', '2026-11-01'),
    ('America/New_York', '2026-11-02T05:00:00Z', '2026-11-02'),
])
def test_by_day_buckets_in_offset_and_dst_zones(app_client, db, tz, stamp, local_day):
    _dl(db, '203.0.113.1', 'a', stamp)
    body = _get(app_client, f'tz={tz}&to={local_day}').get_json()
    assert body['byDay'] == [{'date': local_day, 'downloads': 1}]


def test_by_subscriber_is_capped_at_fifty(app_client, db):
    for i in range(52):
        key = db.create_feed_subscriber_key(SLUG, f'key-{i}')
        for n in range(1 if i else 3):
            _dl(db, f'203.0.113.{i}.{n}', f'agent-{i}', '2026-10-14T10:00:00Z', key=key['id'])
    _dl(db, '198.51.100.1', 'a', '2026-10-14T10:00:00Z')
    rows = _get(app_client).get_json()['bySubscriber']
    assert len(rows) == 50 and rows[0]['label'] == 'key-0' and rows[0]['downloads'] == 3


def _block(db, *patterns):
    db.set_setting('jit_blocked_user_agents', json.dumps(list(patterns)), is_default=False)


def test_blocked_clients_are_listed_separately(app_client, db):
    _dl(db, '203.0.113.1', 'Overcast/3.0', '2026-10-14T10:00:00Z')
    _dl(db, '203.0.113.2', 'BadBot/1.0', '2026-10-14T10:00:00Z')
    _dl(db, '203.0.113.3', 'BadBot/2.0', '2026-10-14T10:00:00Z')
    before = _get(app_client).get_json()
    assert before['byBlockedClient'] == []
    _block(db, '^BadBot')
    after = _get(app_client).get_json()
    assert [c['client'] for c in after['byClient']] == ['Overcast']
    assert after['byBlockedClient'] == [{'client': 'BadBot', 'downloads': 2, 'requests': 2}]
    assert after['totals'] == before['totals']


def test_top_ten_applies_to_each_client_list(app_client, db):
    for i in range(12):
        _dl(db, f'203.0.113.{i}', f'Good{i}/1.0', '2026-10-14T10:00:00Z')
        _dl(db, f'198.51.100.{i}', f'Bad{i}/1.0', '2026-10-14T10:00:00Z')
    _block(db, '^Bad')
    body = _get(app_client).get_json()
    assert len(body['byClient']) == 10 and len(body['byBlockedClient']) == 10
    assert all(c['client'].startswith('Good') for c in body['byClient'])
    assert all(c['client'].startswith('Bad') for c in body['byBlockedClient'])
