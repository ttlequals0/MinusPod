"""Listening progress routes: auth, CSRF, token access, sync round trip and clearing."""
import time
from types import SimpleNamespace

import pytest
from werkzeug.security import generate_password_hash

from tests.app_bootstrap import bootstrap

bootstrap('listening_routes_', secret_key='listening-routes-secret', passphrase='listening-routes-passphrase')

import database
import listening_sync
from api import limiter
from main_app import app

PW = 'correct-password-123456'
NOW = int(time.time() * 1000)
SLUG = 'listening-example'
EPISODE = 'a1b2c3d4e5f6'


@pytest.fixture
def db():
    d = database.Database()
    conn = d.get_connection()
    conn.execute("DELETE FROM api_tokens")
    conn.commit()
    d.set_setting('app_password', generate_password_hash(PW, method='scrypt'))
    if not d.get_podcast_by_slug(SLUG):
        d.create_podcast(SLUG, 'https://example.com/listening.xml', 'Listening Example')
        d.upsert_episode(SLUG, EPISODE, title='First episode')
    app.config['TESTING'] = True
    limiter.enabled = False
    d.listening_clear(NOW, profile_id=1)
    conn.execute('DELETE FROM listening_progress')
    conn.commit()
    yield d
    conn.execute('DELETE FROM listening_statistics')
    conn.execute('DELETE FROM listening_items')
    conn.execute("DELETE FROM settings WHERE key IN ('client_items_per_profile', "
                 "'client_item_bytes_per_profile', 'client_statistics_rows_per_profile')")
    conn.commit()
    limiter.enabled = True
    d.set_setting('app_password', '')
    conn.execute("DELETE FROM api_tokens")
    conn.commit()
    d.delete_podcast(SLUG)


@pytest.fixture
def session(db):
    client = app.test_client()
    assert client.post('/api/v1/auth/login', json={'password': PW}).status_code == 200
    return client, {'X-CSRF-Token': client.get_cookie('minuspod_csrf').value}


@pytest.fixture
def token(db, session):
    client, csrf = session
    return client.post('/api/v1/auth/tokens', json={'name': 'player'}, headers=csrf).get_json()['token']


def body(**extra):
    entry = {'slug': SLUG, 'episodeId': EPISODE, 'positionSeconds': 12.5, 'played': False,
             'changedAt': NOW}
    return {'deviceId': 'phone', 'clientTime': NOW, 'progress': [entry], **extra}


def test_every_route_needs_auth(db):
    client = app.test_client()
    assert client.post('/api/v1/listening/sync', json=body()).status_code == 401
    assert client.get(f'/api/v1/feeds/{SLUG}/episodes/{EPISODE}/listening').status_code == 401
    assert client.get('/api/v1/listening/up-next').status_code == 401
    assert client.delete('/api/v1/listening').status_code == 401


def test_a_token_can_use_all_four_routes(token):
    auth = {'Authorization': f'Bearer {token}'}
    client = app.test_client()
    assert client.post('/api/v1/listening/sync', json=body(), headers=auth).status_code == 200
    assert client.get(f'/api/v1/feeds/{SLUG}/episodes/{EPISODE}/listening', headers=auth).status_code == 200
    assert client.get('/api/v1/listening/up-next', headers=auth).status_code == 200
    assert client.delete('/api/v1/listening', headers=auth).status_code == 200


def test_a_browser_session_needs_csrf_on_post_and_delete(session):
    client, csrf = session
    assert client.post('/api/v1/listening/sync', json=body()).status_code == 403
    assert client.delete('/api/v1/listening').status_code == 403
    assert client.post('/api/v1/listening/sync', json=body(), headers=csrf).status_code == 200
    assert client.delete('/api/v1/listening', headers=csrf).status_code == 200


def test_sync_then_get_round_trip(session):
    client, csrf = session
    reply = client.post('/api/v1/listening/sync', json=body(), headers=csrf).get_json()
    assert reply['skipped'] == [] and reply['progress'] == [] and reply['hasMore'] is False
    stored = client.get(f'/api/v1/feeds/{SLUG}/episodes/{EPISODE}/listening').get_json()
    assert stored['positionSeconds'] == 12.5 and stored['played'] is False and stored['stale'] is False
    other = client.post('/api/v1/listening/sync', json=body(deviceId='tablet', progress=[]), headers=csrf).get_json()
    assert [e['episodeId'] for e in other['progress']] == [EPISODE]


def test_get_is_404_with_the_standard_error_when_nothing_is_stored(session):
    client, _ = session
    missing = client.get(f'/api/v1/feeds/{SLUG}/episodes/{EPISODE}/listening')
    assert missing.status_code == 404 and missing.get_json()['status'] == 404
    assert client.get(f'/api/v1/feeds/{SLUG}/episodes/a1b2c3d4e5f7/listening').status_code == 404


@pytest.mark.parametrize('payload', [
    {'clientTime': NOW}, {'deviceId': 'd'}, {'deviceId': 'd', 'clientTime': NOW, 'progress': 'x'},
])
def test_invalid_bodies_are_400_with_the_standard_error(session, payload):
    client, csrf = session
    resp = client.post('/api/v1/listening/sync', json=payload, headers=csrf)
    assert resp.status_code == 400 and resp.get_json()['status'] == 400 and resp.get_json()['error']


def test_more_than_500_progress_items_is_400(session):
    client, csrf = session
    items = [body()['progress'][0]] * 501
    assert client.post('/api/v1/listening/sync', json=body(progress=items), headers=csrf).status_code == 400


def test_up_next_listing_resolves_titles(session):
    client, csrf = session
    ref = {'slug': SLUG, 'episodeId': EPISODE}
    client.post('/api/v1/listening/sync', json=body(upNext={'changedAt': NOW, 'items': [ref]}), headers=csrf)
    listing = client.get('/api/v1/listening/up-next').get_json()
    assert listing['items'] == [{**ref, 'title': 'First episode', 'podcastTitle': 'Listening Example'}]
    assert listing['changedAt'] >= NOW


def test_delete_with_a_slug_clears_that_feed_and_404s_for_an_unknown_one(session):
    client, csrf = session
    client.post('/api/v1/listening/sync', json=body(), headers=csrf)
    assert client.delete('/api/v1/listening?slug=missing', headers=csrf).status_code == 404
    assert client.delete(f'/api/v1/listening?slug={SLUG}', headers=csrf).get_json() == {'cleared': 1}
    assert client.get(f'/api/v1/feeds/{SLUG}/episodes/{EPISODE}/listening').status_code == 404


def test_episode_detail_carries_the_stored_progress_or_null(session):
    client, csrf = session
    detail = f'/api/v1/feeds/{SLUG}/episodes/{EPISODE}'
    assert client.get(detail).get_json()['listening'] is None
    client.post('/api/v1/listening/sync', json=body(), headers=csrf)
    stored = client.get(detail).get_json()['listening']
    assert stored == client.get(f'{detail}/listening').get_json() and stored['positionSeconds'] == 12.5


def test_sync_with_pull_false_returns_only_the_cursor_and_skips(session):
    client, csrf = session
    reply = client.post('/api/v1/listening/sync', json=body(pull=False), headers=csrf).get_json()
    assert set(reply) == {'cursor', 'serverTime', 'skipped', 'libraryId'}
    assert client.post('/api/v1/listening/sync', json=body(pull='no'), headers=csrf).status_code == 400


def stat_day(**counters):
    return {'deviceId': '5be0', 'day': '2026-12-25', 'slug': SLUG, **counters}


def table_top(db, table):
    return db.get_connection().execute(f'SELECT MAX(seq) FROM {table}').fetchone()[0]  # noqa: S608


def test_statistics_and_items_round_trip_with_the_library_id(session, db):
    client, csrf = session
    sent = body(progress=[], statistics={'cursor': 0, 'days': [stat_day(deviceId='phone', listened=1840, savedBySpeed=368)]},
                items={'cursor': 0, 'items': [
                    {'kind': 'star', 'id': f'{SLUG}/{EPISODE}', 'value': {}, 'changedAt': NOW}]})
    first = client.post('/api/v1/listening/sync', json=sent, headers=csrf).get_json()
    assert first['statistics'] == {'cursor': table_top(db, 'listening_statistics'), 'days': [], 'hasMore': False}
    assert first['items'] == {'cursor': table_top(db, 'listening_items'), 'items': [], 'hasMore': False}
    other = client.post('/api/v1/listening/sync', headers=csrf, json={
        'deviceId': 'tablet', 'clientTime': NOW, 'statistics': {'cursor': 0}, 'items': {'cursor': 0}}).get_json()
    assert other['libraryId'] == first['libraryId']
    assert other['statistics']['days'] == [stat_day(deviceId='phone', listened=1840, savedBySpeed=368, savedByTrimming=0,
                                                    skipped=0, savedByAdCuts=0)]
    assert [{k: v for k, v in i.items() if k != 'changedAt'} for i in other['items']['items']] == [
        {'kind': 'star', 'id': f'{SLUG}/{EPISODE}', 'value': {}, 'deviceId': 'phone'}]


def post_raw(client, csrf, items):
    sent = '{"deviceId": "phone", "clientTime": %d, "items": {"items": %s}}' % (NOW, items)
    return client.post('/api/v1/listening/sync', data=sent, headers={**csrf, 'Content-Type': 'application/json'})


def test_a_body_nested_too_deeply_to_parse_is_400_and_writes_nothing(session, db):
    client, csrf = session
    nested = '[' * 100_000 + ']' * 100_000
    resp = post_raw(client, csrf, '[{"kind": "star", "id": "x", "value": %s, "changedAt": %d}]' % (nested, NOW))
    assert resp.status_code == 400
    assert db.get_connection().execute('SELECT COUNT(*) FROM listening_items').fetchone()[0] == 0


def test_an_item_value_that_cannot_be_encoded_is_400_and_writes_nothing(session, db, monkeypatch):
    client, csrf = session

    def refuse(*_args, **_kwargs):
        raise RecursionError

    monkeypatch.setattr(listening_sync, 'json', SimpleNamespace(dumps=refuse))
    resp = post_raw(client, csrf, '[{"kind": "star", "id": "x", "value": [1], "changedAt": %d}]' % NOW)
    assert resp.status_code == 400
    assert db.get_connection().execute('SELECT COUNT(*) FROM listening_items').fetchone()[0] == 0


def test_a_request_without_the_new_blocks_only_gains_the_library_id(session):
    client, csrf = session
    reply = client.post('/api/v1/listening/sync', json=body(), headers=csrf).get_json()
    assert set(reply) == {'cursor', 'serverTime', 'hasMore', 'skipped', 'progress', 'libraryId'}


def test_sync_progress_entries_carry_titles(session):
    client, csrf = session
    client.post('/api/v1/listening/sync', json=body(), headers=csrf)
    other = client.post('/api/v1/listening/sync', json=body(deviceId='tablet', progress=[]), headers=csrf).get_json()
    assert other['progress'][0]['title'] == 'First episode'
    assert other['progress'][0]['podcastTitle'] == 'Listening Example'
    stored = client.get(f'/api/v1/feeds/{SLUG}/episodes/{EPISODE}/listening').get_json()
    assert 'title' not in stored


def test_delete_clears_statistics_and_items_and_replaces_the_library_id(session):
    client, csrf = session
    sent = body(statistics={'cursor': 0, 'days': [stat_day(listened=5)]},
                items={'cursor': 0, 'items': [{'kind': 'star', 'id': 'x', 'value': 1, 'changedAt': NOW}]})
    before = client.post('/api/v1/listening/sync', json=sent, headers=csrf).get_json()['libraryId']
    client.delete(f'/api/v1/listening?slug={SLUG}', headers=csrf)
    kept = client.post('/api/v1/listening/sync', json=body(deviceId='tablet', progress=[], statistics={}, items={}),
                       headers=csrf).get_json()
    assert kept['libraryId'] == before and len(kept['statistics']['days']) == 1 and len(kept['items']['items']) == 1
    client.delete('/api/v1/listening', headers=csrf)
    after = client.post('/api/v1/listening/sync', json=body(deviceId='tablet', progress=[], statistics={}, items={}),
                        headers=csrf).get_json()
    assert after['libraryId'] != before and after['statistics']['days'] == [] and after['items']['items'] == []


def test_statistics_survive_deleting_the_feed_through_the_database(session, db):
    client, csrf = session
    client.post('/api/v1/listening/sync', json=body(statistics={'days': [stat_day(listened=5)]}), headers=csrf)
    db.delete_podcast(SLUG)
    assert db.get_connection().execute('SELECT COUNT(*) FROM listening_statistics').fetchone()[0] == 1


@pytest.mark.parametrize('extra', [
    {'statistics': {'days': [stat_day(day='2026-1-1')]}},
    {'statistics': {'days': [stat_day(listened=-1)]}},
    {'statistics': {'days': [stat_day()] * 501}},
    {'statistics': {'days': [stat_day(slug='x' * 256)]}},
    {'items': {'items': [{'kind': 'Bad', 'id': 'x', 'value': 1, 'changedAt': NOW}]}},
    {'items': {'items': [{'kind': 'star', 'id': 'x', 'value': 'x' * 524_287, 'changedAt': NOW}]}},
    {'items': {'items': [{'kind': 'star', 'id': 'x', 'changedAt': NOW}]}},
    {'items': 'x'},
])
def test_invalid_statistics_and_items_are_400_with_the_standard_error(session, extra):
    client, csrf = session
    resp = client.post('/api/v1/listening/sync', json=body(**extra), headers=csrf)
    assert resp.status_code == 400 and resp.get_json()['status'] == 400


def test_a_value_at_the_limit_is_accepted_through_the_route(session):
    client, csrf = session
    value = 'x' * (524_288 - 2)
    sent = body(items={'items': [{'kind': 'star', 'id': 'big', 'value': value, 'changedAt': NOW}]})
    assert client.post('/api/v1/listening/sync', json=sent, headers=csrf).status_code == 200


def test_a_token_can_sync_statistics_and_items(token, db):
    auth = {'Authorization': f'Bearer {token}'}
    sent = body(statistics={'days': [stat_day(listened=5)]},
                items={'items': [{'kind': 'star', 'id': 'x', 'value': None, 'changedAt': NOW}]})
    reply = app.test_client().post('/api/v1/listening/sync', json=sent, headers=auth).get_json()
    assert reply['statistics']['cursor'] == table_top(db, 'listening_statistics')
    assert reply['items']['cursor'] == table_top(db, 'listening_items')


def item_entry(value_text, ident='x'):
    return '[{"kind": "star", "id": "%s", "value": %s, "changedAt": %d}]' % (ident, value_text, NOW)


@pytest.mark.parametrize('token', ['NaN', 'Infinity', '-Infinity', '1e999'])
def test_a_non_finite_number_in_an_item_value_is_400_and_stores_nothing(session, db, token):
    client, csrf = session
    for value in (token, f'[{token}]', f'{{"a": [1, {{"b": {token}}}]}}'):
        assert post_raw(client, csrf, item_entry(value)).status_code == 400
    assert db.get_connection().execute('SELECT COUNT(*) FROM listening_items').fetchone()[0] == 0


def test_item_values_deeper_than_64_levels_are_400_and_64_is_returned_intact(session, db):
    client, csrf = session
    assert post_raw(client, csrf, item_entry('[' * 64 + ']' * 64)).status_code == 200
    stored = db.get_connection().execute('SELECT value FROM listening_items').fetchone()[0]
    assert stored == '[' * 64 + ']' * 64
    start = time.monotonic()
    for levels in (65, 5000):
        assert post_raw(client, csrf, item_entry('[' * levels + ']' * levels, ident='y')).status_code == 400
    assert time.monotonic() - start < 5
    assert db.get_connection().execute('SELECT COUNT(*) FROM listening_items').fetchone()[0] == 1


def test_a_full_item_store_is_413_with_nothing_applied_and_deleting_still_works(session, db, monkeypatch):
    client, csrf = session
    monkeypatch.setattr(listening_sync, 'MAX_ITEM_ROWS', 1)
    assert post_raw(client, csrf, item_entry('1', ident='a')).status_code == 200
    sent = body(items={'items': [{'kind': 'star', 'id': 'b', 'value': 2, 'changedAt': NOW}]})
    full = client.post('/api/v1/listening/sync', json=sent, headers=csrf)
    assert full.status_code == 413 and 'full' in full.get_json()['error']
    assert db.get_connection().execute('SELECT COUNT(*) FROM listening_progress').fetchone()[0] == 0
    assert post_raw(client, csrf, '[{"kind": "star", "id": "a", "value": null, "changedAt": %d}]' % (NOW + 1)
                    ).status_code == 200


def test_a_full_statistics_store_is_413(session, db, monkeypatch):
    client, csrf = session
    db.set_setting('client_statistics_rows_per_profile', '1')
    ok = client.post('/api/v1/listening/sync', json=body(progress=[], statistics={'days': [stat_day(listened=1)]}),
                     headers=csrf)
    assert ok.status_code == 200
    more = client.post('/api/v1/listening/sync', json=body(statistics={'days': [stat_day(day='2026-12-24')]}),
                       headers=csrf)
    assert more.status_code == 413 and 'full' in more.get_json()['error']


def test_the_quota_413_names_the_store_and_is_not_the_body_size_error(session, db, monkeypatch):
    client, csrf = session
    db.set_setting('client_items_per_profile', '1')
    assert post_raw(client, csrf, item_entry('1', ident='a')).status_code == 200
    full = post_raw(client, csrf, item_entry('1', ident='b'))
    assert full.status_code == 413
    assert full.get_json()['error'] == 'The shared item store is full'
    assert post_raw(client, csrf, '[{"kind": "star", "id": "a", "value": null, "changedAt": %d}]' % (NOW + 1)
                    ).status_code == 200


@pytest.mark.parametrize('value', ['"\\ud800"', '["a", {"b": "\\udfff"}]'])
def test_an_item_value_with_a_lone_surrogate_is_400_and_stores_nothing(session, db, value):
    client, csrf = session
    resp = post_raw(client, csrf, item_entry(value))
    assert resp.status_code == 400 and 'cannot be encoded' in resp.get_json()['error']
    assert db.get_connection().execute('SELECT COUNT(*) FROM listening_items').fetchone()[0] == 0


def test_delete_listening_with_empty_slug_returns_400_and_preserves_data(session, db):
    client, csrf = session
    client.post('/api/v1/listening/sync', json=body(
        upNext={'changedAt': NOW, 'items': [{'slug': SLUG, 'episodeId': EPISODE}]}), headers=csrf)
    resp = client.delete('/api/v1/listening?slug=', headers=csrf)
    assert resp.status_code == 400
    assert client.get(f'/api/v1/feeds/{SLUG}/episodes/{EPISODE}/listening').status_code == 200
    assert len(client.get('/api/v1/listening/up-next').get_json()['items']) == 1


def test_get_listening_progress_returns_404_when_episode_row_missing(session, db):
    client, csrf = session
    client.post('/api/v1/listening/sync', json=body(), headers=csrf)
    db.get_connection().execute('DELETE FROM episodes WHERE episode_id = ?', (EPISODE,))
    db.get_connection().commit()
    assert client.get(f'/api/v1/feeds/{SLUG}/episodes/{EPISODE}/listening').status_code == 404
