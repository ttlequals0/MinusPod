"""Client listening routes: device-token auth, sync round trip, limits, per-profile isolation and clearing."""
import time
from types import SimpleNamespace

import pytest
from werkzeug.security import generate_password_hash

from tests.app_bootstrap import bootstrap
from tests.client_helpers import issue_device
from tests.integration.openapi_conformance import assert_response_conforms

bootstrap('listening_routes_', secret_key='listening-routes-secret', passphrase='listening-routes-passphrase')

import database
import listening_sync
from api import limiter
from main_app import app

PW = 'correct-password-123456'
NOW = int(time.time() * 1000)
SLUG = 'listening-example'
EPISODE = 'a1b2c3d4e5f6'
SYNC = '/api/v1/client/listening/sync'
UP_NEXT = '/api/v1/client/listening/up-next'


@pytest.fixture
def db():
    d = database.Database()
    conn = d.get_connection()
    conn.execute("DELETE FROM api_tokens")
    conn.execute("DELETE FROM device_tokens")
    conn.execute("DELETE FROM auth_failures")
    conn.execute("DELETE FROM profiles WHERE username != 'owner'")
    conn.execute("UPDATE profiles SET listening_purged_seq = 0, listening_items_purged_seq = 0")
    conn.commit()
    d.set_setting('app_password', generate_password_hash(PW, method='scrypt'))
    if not d.get_podcast_by_slug(SLUG):
        d.create_podcast(SLUG, 'https://example.com/listening.xml', 'Listening Example')
        d.upsert_episode(SLUG, EPISODE, title='First episode')
    app.config['TESTING'] = True
    limiter.enabled = False
    d.listening_clear(NOW, profile_id=d.first_profile_id())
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
    conn.execute("DELETE FROM device_tokens")
    conn.execute("DELETE FROM auth_failures")
    conn.execute("DELETE FROM profiles WHERE username != 'owner'")
    conn.commit()
    d.delete_podcast(SLUG)


@pytest.fixture
def session(db):
    client = app.test_client()
    assert client.post('/api/v1/auth/login', json={'password': PW}).status_code == 200
    return client, {'X-CSRF-Token': client.get_cookie('minuspod_csrf').value}


@pytest.fixture
def device(db):
    """Headers of a device token for (device id, profile id); one token per pair."""
    issued = {}

    def headers(device_id='phone', profile_id=None):
        profile_id = profile_id or db.first_profile_id()
        if (device_id, profile_id) not in issued:
            token = issue_device(db, profile_id, device_id, name=f'Device {device_id}',
                                 app_id='app.example.player')['token']
            issued[(device_id, profile_id)] = {'Authorization': f'Bearer {token}'}
        return issued[(device_id, profile_id)]

    return headers


@pytest.fixture
def client():
    return app.test_client()


def post(client, device, payload, profile_id=None, **kwargs):
    """Sync as the device named in the payload."""
    return client.post(SYNC, json=payload, headers=device(payload.get('deviceId', 'phone'), profile_id), **kwargs)


def body(**extra):
    entry = {'slug': SLUG, 'episodeId': EPISODE, 'positionSeconds': 12.5, 'played': False,
             'changedAt': NOW}
    return {'deviceId': 'phone', 'clientTime': NOW, 'progress': [entry], **extra}


def stored(db, profile_id=None):
    return db.get_listening_progress(SLUG, EPISODE, profile_id=profile_id or db.first_profile_id())


def count(db, table, profile_id=None):
    return db.get_connection().execute(
        f'SELECT COUNT(*) FROM {table} WHERE profile_id = ?',  # noqa: S608
        (profile_id or db.first_profile_id(),)).fetchone()[0]


def test_both_routes_need_a_device_token(client):
    assert client.post(SYNC, json=body()).status_code == 401
    assert client.get(UP_NEXT).status_code == 401


def test_a_session_cookie_without_a_token_is_401(session):
    client, csrf = session
    assert client.post(SYNC, json=body(), headers=csrf).status_code == 401
    assert client.get(UP_NEXT).status_code == 401


def test_an_api_token_is_401_on_the_client_path(session, client):
    admin, csrf = session
    token = admin.post('/api/v1/auth/tokens', json={'name': 'player'}, headers=csrf).get_json()['token']
    assert client.post(SYNC, json=body(), headers={'Authorization': f'Bearer {token}'}).status_code == 401


@pytest.mark.parametrize('method,path', [
    ('post', '/api/v1/listening/sync'), ('get', '/api/v1/listening/up-next'), ('delete', '/api/v1/listening'),
    ('get', f'/api/v1/feeds/{SLUG}/episodes/{EPISODE}/listening'),
])
def test_the_2x_paths_are_gone(session, method, path):
    client, csrf = session
    assert getattr(client, method)(path, headers=csrf).status_code == 404


def test_sync_then_read_back_round_trip(db, client, device):
    reply = post(client, device, body())
    assert_response_conforms('post', '/client/listening/sync', reply)
    reply = reply.get_json()
    assert reply['skipped'] == [] and reply['progress'] == [] and reply['hasMore'] is False
    entry = stored(db)
    assert entry['positionSeconds'] == 12.5 and entry['played'] is False and entry['stale'] is False
    other = post(client, device, body(deviceId='tablet', progress=[])).get_json()
    assert [e['episodeId'] for e in other['progress']] == [EPISODE]


def test_a_device_id_other_than_the_tokens_is_400_and_applies_nothing(db, client, device):
    resp = client.post(SYNC, json=body(deviceId='tablet'), headers=device('phone'))
    assert resp.status_code == 400 and resp.get_json()['code'] == 'device_mismatch'
    assert stored(db) is None


@pytest.mark.parametrize('payload', [
    {'clientTime': NOW}, {'deviceId': 'phone'}, {'deviceId': 'phone', 'clientTime': NOW, 'progress': 'x'},
])
def test_invalid_bodies_are_400_with_the_standard_error(client, device, payload):
    resp = client.post(SYNC, json=payload, headers=device())
    assert resp.status_code == 400 and resp.get_json()['status'] == 400 and resp.get_json()['error']


def test_more_than_500_progress_items_is_400(client, device):
    items = [body()['progress'][0]] * 501
    assert post(client, device, body(progress=items)).status_code == 400


def test_up_next_listing_has_each_episode_with_its_playback_object(client, device):
    ref = {'slug': SLUG, 'episodeId': EPISODE}
    post(client, device, body(upNext={'changedAt': NOW, 'items': [ref]}))
    resp = client.get(UP_NEXT, headers=device())
    assert_response_conforms('get', '/client/listening/up-next', resp)
    listing = resp.get_json()
    [item] = listing['items']
    assert (item['slug'], item['episodeId'], item['title'], item['showTitle']) == (
        SLUG, EPISODE, 'First episode', 'Listening Example')
    assert item['playback']['pollAfter'] >= 1 and item['showKey']
    assert listing['changedAt'] >= NOW


def test_episode_detail_has_no_listening_field(session, client, device):
    admin, csrf = session
    detail = f'/api/v1/feeds/{SLUG}/episodes/{EPISODE}'
    assert 'listening' not in admin.get(detail).get_json()
    post(client, device, body())
    assert 'listening' not in admin.get(detail).get_json()


def test_sync_with_pull_false_returns_only_the_cursor_and_skips(client, device):
    reply = post(client, device, body(pull=False)).get_json()
    assert set(reply) == {'cursor', 'serverTime', 'skipped', 'libraryId'}
    assert post(client, device, body(pull='no')).status_code == 400


def stat_day(**counters):
    return {'deviceId': '5be0', 'day': '2026-12-25', 'slug': SLUG, **counters}


def table_top(db, table, profile_id=None):
    return db.get_connection().execute(
        f'SELECT MAX(seq) FROM {table} WHERE profile_id = ?',  # noqa: S608
        (profile_id or db.first_profile_id(),)).fetchone()[0]


def test_statistics_and_items_round_trip_with_the_library_id(db, client, device):
    sent = body(progress=[], statistics={'cursor': 0, 'days': [stat_day(deviceId='phone', listened=1840, savedBySpeed=368)]},
                items={'cursor': 0, 'items': [
                    {'kind': 'star', 'id': f'{SLUG}/{EPISODE}', 'value': {}, 'changedAt': NOW}]})
    first = post(client, device, sent).get_json()
    assert first['statistics'] == {'cursor': table_top(db, 'listening_statistics'), 'days': [], 'hasMore': False}
    assert first['items'] == {'cursor': table_top(db, 'listening_items'), 'items': [], 'hasMore': False}
    other = post(client, device, {
        'deviceId': 'tablet', 'clientTime': NOW, 'statistics': {'cursor': 0}, 'items': {'cursor': 0}}).get_json()
    assert other['libraryId'] == first['libraryId']
    assert other['statistics']['days'] == [stat_day(deviceId='phone', listened=1840, savedBySpeed=368, savedByTrimming=0,
                                                    skipped=0, savedByAdCuts=0)]
    assert [{k: v for k, v in i.items() if k != 'changedAt'} for i in other['items']['items']] == [
        {'kind': 'star', 'id': f'{SLUG}/{EPISODE}', 'value': {}, 'deviceId': 'phone'}]


def post_raw(client, device, items):
    sent = '{"deviceId": "phone", "clientTime": %d, "items": {"items": %s}}' % (NOW, items)
    return client.post(SYNC, data=sent, headers={**device(), 'Content-Type': 'application/json'})


def test_a_body_nested_too_deeply_to_parse_is_400_and_writes_nothing(db, client, device):
    nested = '[' * 100_000 + ']' * 100_000
    resp = post_raw(client, device, '[{"kind": "star", "id": "x", "value": %s, "changedAt": %d}]' % (nested, NOW))
    assert resp.status_code == 400
    assert count(db, 'listening_items') == 0


def test_an_item_value_that_cannot_be_encoded_is_400_and_writes_nothing(db, client, device, monkeypatch):
    def refuse(*_args, **_kwargs):
        raise RecursionError

    monkeypatch.setattr(listening_sync, 'json', SimpleNamespace(dumps=refuse))
    resp = post_raw(client, device, '[{"kind": "star", "id": "x", "value": [1], "changedAt": %d}]' % NOW)
    assert resp.status_code == 400
    assert count(db, 'listening_items') == 0


def test_a_request_without_the_new_blocks_only_gains_the_library_id(client, device):
    reply = post(client, device, body()).get_json()
    assert set(reply) == {'cursor', 'serverTime', 'hasMore', 'skipped', 'progress', 'libraryId'}


def test_sync_progress_entries_carry_titles(db, client, device):
    post(client, device, body())
    other = post(client, device, body(deviceId='tablet', progress=[])).get_json()
    assert other['progress'][0]['title'] == 'First episode'
    assert other['progress'][0]['podcastTitle'] == 'Listening Example'
    assert 'title' not in stored(db)


def test_clearing_a_profile_clears_statistics_and_items_and_replaces_the_library_id(db, session, client, device):
    admin, csrf = session
    owner = db.first_profile_id()
    sent = body(statistics={'cursor': 0, 'days': [stat_day(listened=5)]},
                items={'cursor': 0, 'items': [{'kind': 'star', 'id': 'x', 'value': 1, 'changedAt': NOW}]})
    before = post(client, device, sent).get_json()['libraryId']
    assert admin.delete(f'/api/v1/profiles/{owner}/listening', headers=csrf).status_code == 204
    after = post(client, device, body(deviceId='tablet', progress=[], statistics={}, items={})).get_json()
    assert after['libraryId'] != before and after['statistics']['days'] == [] and after['items']['items'] == []
    assert stored(db) is None


def test_statistics_survive_deleting_the_feed_through_the_database(db, client, device):
    post(client, device, body(statistics={'days': [stat_day(listened=5)]}))
    db.delete_podcast(SLUG)
    assert count(db, 'listening_statistics') == 1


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
def test_invalid_statistics_and_items_are_400_with_the_standard_error(client, device, extra):
    resp = post(client, device, body(**extra))
    assert resp.status_code == 400 and resp.get_json()['status'] == 400


def test_a_value_at_the_limit_is_accepted_through_the_route(client, device):
    value = 'x' * (524_288 - 2)
    sent = body(items={'items': [{'kind': 'star', 'id': 'big', 'value': value, 'changedAt': NOW}]})
    assert post(client, device, sent).status_code == 200


def item_entry(value_text, ident='x'):
    return '[{"kind": "star", "id": "%s", "value": %s, "changedAt": %d}]' % (ident, value_text, NOW)


@pytest.mark.parametrize('token', ['NaN', 'Infinity', '-Infinity', '1e999'])
def test_a_non_finite_number_in_an_item_value_is_400_and_stores_nothing(db, client, device, token):
    for value in (token, f'[{token}]', f'{{"a": [1, {{"b": {token}}}]}}'):
        assert post_raw(client, device, item_entry(value)).status_code == 400
    assert count(db, 'listening_items') == 0


def test_item_values_deeper_than_64_levels_are_400_and_64_is_returned_intact(db, client, device):
    assert post_raw(client, device, item_entry('[' * 64 + ']' * 64)).status_code == 200
    value = db.get_connection().execute('SELECT value FROM listening_items').fetchone()[0]
    assert value == '[' * 64 + ']' * 64
    start = time.monotonic()
    for levels in (65, 5000):
        assert post_raw(client, device, item_entry('[' * levels + ']' * levels, ident='y')).status_code == 400
    assert time.monotonic() - start < 5
    assert count(db, 'listening_items') == 1


def test_a_full_item_store_is_413_with_nothing_applied_and_deleting_still_works(db, client, device, monkeypatch):
    monkeypatch.setattr(listening_sync, 'MAX_ITEM_ROWS', 1)
    assert post_raw(client, device, item_entry('1', ident='a')).status_code == 200
    sent = body(items={'items': [{'kind': 'star', 'id': 'b', 'value': 2, 'changedAt': NOW}]})
    full = post(client, device, sent)
    assert full.status_code == 413 and 'full' in full.get_json()['error'] and full.get_json()['code'] == 'limit_reached'
    assert_response_conforms('post', '/client/listening/sync', full, 413)
    assert count(db, 'listening_progress') == 0
    assert post_raw(client, device, '[{"kind": "star", "id": "a", "value": null, "changedAt": %d}]' % (NOW + 1)
                    ).status_code == 200


def test_a_full_statistics_store_saves_the_rest_and_lists_the_refused_days(db, client, device):
    db.set_setting('client_statistics_rows_per_profile', '1')
    ok = post(client, device, body(progress=[], statistics={'days': [stat_day(listened=1)]}))
    assert ok.status_code == 200 and 'statisticsRejected' not in ok.get_json()
    more = post(client, device, body(statistics={'cursor': 0, 'days': [stat_day(day='2026-12-24'), stat_day(listened=5)]}))
    assert more.status_code == 200
    assert more.get_json()['statisticsRejected'] == {'days': [0]}
    assert_response_conforms('post', '/client/listening/sync', more)
    assert stored(db)['positionSeconds'] == 12.5
    pulled = post(client, device, {'deviceId': 'tablet', 'clientTime': NOW, 'since': 0}).get_json()
    assert [p['positionSeconds'] for p in pulled['progress']] == [12.5]


def test_the_quota_413_names_the_store_and_is_not_the_body_size_error(db, client, device):
    db.set_setting('client_items_per_profile', '1')
    assert post_raw(client, device, item_entry('1', ident='a')).status_code == 200
    full = post_raw(client, device, item_entry('1', ident='b'))
    assert full.status_code == 413
    assert full.get_json()['error'] == 'The shared item store is full'
    assert post_raw(client, device, '[{"kind": "star", "id": "a", "value": null, "changedAt": %d}]' % (NOW + 1)
                    ).status_code == 200


@pytest.mark.parametrize('value', ['"\\ud800"', '["a", {"b": "\\udfff"}]'])
def test_an_item_value_with_a_lone_surrogate_is_400_and_stores_nothing(db, client, device, value):
    resp = post_raw(client, device, item_entry(value))
    assert resp.status_code == 400 and 'cannot be encoded' in resp.get_json()['error']
    assert count(db, 'listening_items') == 0


def second_profile(db):
    return db.create_profile('second-listener', 'Second')['id']


def test_two_profiles_sync_the_same_episode_and_each_reads_only_its_own(db, client, device):
    second = second_profile(db)
    owner = db.first_profile_id()
    ref = {'slug': SLUG, 'episodeId': EPISODE}
    one = body(upNext={'changedAt': NOW, 'items': [ref]},
               statistics={'days': [stat_day(listened=10)]},
               items={'items': [{'kind': 'star', 'id': 'mine', 'value': 1, 'changedAt': NOW}]})
    two = body(progress=[{**body()['progress'][0], 'positionSeconds': 99.0}], statistics={'days': [stat_day(listened=77)]},
               items={'items': [{'kind': 'star', 'id': 'theirs', 'value': 2, 'changedAt': NOW}]})
    assert post(client, device, one, owner).status_code == 200
    assert post(client, device, two, second).status_code == 200
    assert stored(db, owner)['positionSeconds'] == 12.5
    assert stored(db, second)['positionSeconds'] == 99.0
    assert client.get(UP_NEXT, headers=device('phone', owner)).get_json()['items'] != []
    assert client.get(UP_NEXT, headers=device('phone', second)).get_json()['items'] == []
    read = {'deviceId': 'tablet', 'clientTime': NOW, 'statistics': {'cursor': 0}, 'items': {'cursor': 0}}
    for profile, listened, item in ((owner, 10, 'mine'), (second, 77, 'theirs')):
        reply = post(client, device, read, profile).get_json()
        assert [d['listened'] for d in reply['statistics']['days']] == [listened]
        assert [i['id'] for i in reply['items']['items']] == [item]
        assert [e['positionSeconds'] for e in reply['progress']] == [12.5 if profile == owner else 99.0]
    assert post(client, device, read, owner).get_json()['libraryId'] != post(client, device, read, second).get_json()['libraryId']


def test_a_profile_at_its_item_limit_is_413_and_another_profile_still_syncs(db, client, device):
    second = second_profile(db)
    db.set_setting('client_items_per_profile', '1')
    assert post_raw(client, device, item_entry('1', ident='a')).status_code == 200
    assert post_raw(client, device, item_entry('1', ident='b')).status_code == 413
    sent = body(items={'items': [{'kind': 'star', 'id': 'b', 'value': 2, 'changedAt': NOW}]})
    assert post(client, device, sent, second).status_code == 200


def test_clearing_one_profile_leaves_the_other_unchanged(db, session, client, device):
    admin, csrf = session
    second = second_profile(db)
    owner = db.first_profile_id()
    sent = body(upNext={'changedAt': NOW, 'items': [{'slug': SLUG, 'episodeId': EPISODE}]},
                statistics={'days': [stat_day(listened=5)]},
                items={'items': [{'kind': 'star', 'id': 'x', 'value': 1, 'changedAt': NOW}]})
    post(client, device, sent, owner)
    post(client, device, sent, second)
    resp = admin.delete(f'/api/v1/profiles/{owner}/listening', headers=csrf)
    assert resp.status_code == 204
    assert stored(db, owner) is None
    assert count(db, 'listening_statistics', owner) == 0 and count(db, 'listening_items', owner) == 0
    assert client.get(UP_NEXT, headers=device('phone', owner)).get_json()['items'] == []
    assert stored(db, second)['positionSeconds'] == 12.5
    assert count(db, 'listening_statistics', second) == 1 and count(db, 'listening_items', second) == 1
    assert len(client.get(UP_NEXT, headers=device('phone', second)).get_json()['items']) == 1


def test_clearing_an_unknown_profile_is_404_and_a_device_token_is_rejected(db, session, client, device):
    admin, csrf = session
    assert admin.delete('/api/v1/profiles/9999/listening', headers=csrf).status_code == 404
    owner = db.first_profile_id()
    post(client, device, body())
    assert client.delete(f'/api/v1/profiles/{owner}/listening', headers=device()).status_code == 401
    assert stored(db) is not None


def test_two_devices_behind_one_address_have_their_own_rate_allowance_and_a_429_is_not_a_failed_attempt(
        db, client, device):
    limiter.enabled = True
    limiter.reset()
    environ = {'REMOTE_ADDR': '8.8.4.4'}
    try:
        phone = [post(client, device, body(progress=[]), environ_base=environ).status_code for _ in range(121)]
        assert phone[:120] == [200] * 120 and phone[120] == 429
        limited = post(client, device, body(progress=[]), environ_base=environ)
        assert limited.status_code == 429 and limited.headers['Retry-After'].isdigit()
        assert post(client, device, body(deviceId='tablet', progress=[]), environ_base=environ).status_code == 200
        assert db.get_connection().execute("SELECT COUNT(*) FROM auth_failures").fetchone()[0] == 0
    finally:
        limiter.reset()
        limiter.enabled = False


def test_the_sync_limit_is_counted_under_the_device_not_the_address(db, client, device):
    limiter.enabled = True
    limiter.reset()
    environ = {'REMOTE_ADDR': '8.8.4.5'}
    try:
        for device_id in ('phone', 'tablet'):
            assert post(client, device, body(deviceId=device_id, progress=[]), environ_base=environ).status_code == 200
        device_ids = {row['id'] for row in db.get_connection().execute(
            "SELECT id FROM device_tokens WHERE device_id IN ('phone', 'tablet')")}
        keys = {k for k in limiter.storage.storage if 'client-sync' in k}
        assert keys == {f'LIMITER/device:{i}/client-sync/120/1/minute' for i in device_ids}
    finally:
        limiter.reset()
        limiter.enabled = False


def item_request(device_id, kind, item_id, value, at=NOW, cursor=0):
    return body(deviceId=device_id, progress=[],
                items={'cursor': cursor, 'items': [{'kind': kind, 'id': item_id, 'value': value, 'changedAt': at}]})


def read_items(client, device, device_id='reader'):
    reply = post(client, device, body(deviceId=device_id, progress=[], items={'cursor': 0, 'items': []}))
    assert_response_conforms('post', '/client/listening/sync', reply)
    return {(i['kind'], i['id']): i['value'] for i in reply.get_json()['items']['items']}


def test_an_older_app_rewrites_an_item_and_the_unknown_field_survives(client, device):
    new = {'schema': 2, 'starredAt': 5, 'note': 'kept', 'future': {'a': [1, 2]}}
    post(client, device, item_request('new-app', 'star', 'show/ep', new))
    assert read_items(client, device)[('star', 'show/ep')] == new
    received = read_items(client, device, 'old-app')[('star', 'show/ep')]
    rewritten = {**received, 'starredAt': 9}
    post(client, device, item_request('old-app', 'star', 'show/ep', rewritten, at=NOW + 10))
    assert read_items(client, device)[('star', 'show/ep')] == {**new, 'starredAt': 9}


def test_a_schema_number_and_a_prefixed_app_kind_are_stored_unchanged(client, device):
    post(client, device, item_request('phone', 'x-example-queue-layout', 'main', {'schema': 3, 'rows': [1]}))
    assert read_items(client, device)[('x-example-queue-layout', 'main')] == {'schema': 3, 'rows': [1]}


def test_an_unprefixed_kind_the_spec_does_not_define_is_stored(client, device):
    assert post(client, device, item_request('phone', 'playlist-v9', 'p1', {'schema': 1})).status_code == 200
    assert read_items(client, device)[('playlist-v9', 'p1')] == {'schema': 1}


T = NOW - 60_000
EPISODES = ['b1b2c3d4e5f6', 'c1b2c3d4e5f6', 'd1b2c3d4e5f6', 'e1b2c3d4e5f6']


def ref(episode_id, slug=SLUG):
    return {'slug': slug, 'episodeId': episode_id}


def edit(action, episode_id=None, at=T, place=None, after=None):
    out = {'action': action, 'changedAt': at}
    if episode_id:
        out['episode'] = ref(episode_id)
    if place:
        out['place'] = place
    if after:
        out['after'] = ref(after)
    return out


@pytest.fixture
def episodes(db):
    for episode_id in EPISODES:
        db.upsert_episode(SLUG, episode_id, title=f'Episode {episode_id[0]}')
    conn = db.get_connection()
    conn.execute('DELETE FROM listening_up_next')
    conn.execute('DELETE FROM listening_up_next_state')
    conn.commit()
    return EPISODES


def send_edits(client, device, edits, device_id='phone'):
    reply = post(client, device, body(deviceId=device_id, progress=[], upNext={'edits': edits}))
    assert_response_conforms('post', '/client/listening/sync', reply)
    return reply


def listed(client, device):
    return [i['episodeId'] for i in client.get(UP_NEXT, headers=device()).get_json()['items']]


def set_list(client, device, ids, at=T):
    post(client, device, body(progress=[], upNext={'changedAt': at, 'items': [ref(i) for i in ids]}))


def test_up_next_items_and_edits_together_is_400(client, device):
    reply = post(client, device, body(upNext={'changedAt': NOW, 'items': [], 'edits': []}))
    assert reply.status_code == 400 and 'not both' in reply.get_json()['error']


@pytest.mark.parametrize('bad', [
    {'action': 'swap', 'changedAt': NOW},
    {'action': 'add', 'changedAt': NOW},
    {'action': 'add', 'changedAt': NOW, 'episode': ref(EPISODE), 'place': 'after'},
    {'action': 'add', 'changedAt': NOW, 'episode': ref(EPISODE), 'place': 'middle'},
    {'action': 'clear'},
])
def test_an_invalid_up_next_edit_is_400(client, device, bad):
    assert post(client, device, body(upNext={'edits': [bad]})).status_code == 400


def test_add_edits_place_next_last_and_after(client, device, episodes):
    a, b, c, d = episodes
    send_edits(client, device, [edit('add', a, T), edit('add', b, T + 1, 'last'), edit('add', c, T + 2, 'next'),
                                edit('add', d, T + 3, 'after', after=c)])
    assert listed(client, device) == [c, d, a, b]


def test_remove_move_and_clear(client, device, episodes):
    a, b, c, d = episodes
    set_list(client, device, [a, b, c, d])
    send_edits(client, device, [edit('remove', b, T + 1), edit('move', d, T + 2, 'next'),
                                edit('move', a, T + 3, 'after', after=d)])
    assert listed(client, device) == [d, a, c]
    send_edits(client, device, [edit('clear', at=T + 4)])
    assert listed(client, device) == []


def test_edits_naming_an_absent_episode_are_skipped_without_error(client, device, episodes):
    a, b, c, _ = episodes
    set_list(client, device, [a, b])
    reply = send_edits(client, device, [edit('remove', c, T + 1), edit('move', c, T + 2, 'next'),
                                        edit('add', c, T + 3, 'after', after=EPISODES[3])])
    assert reply.status_code == 200 and reply.get_json()['skipped'] == []
    assert listed(client, device) == [a, b]


def test_an_edit_for_an_episode_the_server_does_not_know_is_reported_and_skipped(client, device, episodes):
    a = episodes[0]
    reply = send_edits(client, device, [edit('add', a, T), edit('add', 'ffffffffffff', T + 1)])
    assert reply.get_json()['skipped'] == [{'slug': SLUG, 'episodeId': 'ffffffffffff', 'reason': 'unknown episode'}]
    assert listed(client, device) == [a]


def test_adding_a_present_episode_moves_it(client, device, episodes):
    a, b, c, _ = episodes
    set_list(client, device, [a, b, c])
    send_edits(client, device, [edit('add', a, T + 1, 'last')])
    assert listed(client, device) == [b, c, a]


def test_edits_from_two_devices_are_both_in_the_list_and_the_other_device_receives_it(client, device, episodes):
    a, b, c, _ = episodes
    set_list(client, device, [a, b])
    send_edits(client, device, [edit('add', c, T + 5, 'last')], device_id='phone')
    reply = send_edits(client, device, [edit('move', b, T + 3, 'next')], device_id='tablet')
    assert [i['episodeId'] for i in reply.get_json()['upNext']['items']] == [b, a, c]
    assert listed(client, device) == [b, a, c]
    other = post(client, device, body(deviceId='watch', progress=[])).get_json()
    assert [i['episodeId'] for i in other['upNext']['items']] == [b, a, c]


def test_edits_apply_in_timestamp_order_and_ties_keep_the_order_sent(client, device, episodes):
    a, b, _, _ = episodes
    send_edits(client, device, [edit('remove', a, T + 2), edit('add', a, T + 1, 'last')])
    assert listed(client, device) == []
    send_edits(client, device, [edit('add', a, T + 9), edit('add', b, T + 9, 'next')])
    assert listed(client, device) == [b, a]


def test_an_edit_older_than_the_stored_list_still_applies_and_the_newer_list_time_is_kept(db, client, device, episodes):
    a, b, _, _ = episodes
    set_list(client, device, [a], at=T + 5000)
    send_edits(client, device, [edit('add', b, T, 'last')], device_id='tablet')
    assert listed(client, device) == [a, b]
    state = db.listening_up_next_state(db.get_connection(), profile_id=db.first_profile_id())
    assert state['changedAt'] >= T + 5000 and state['deviceId'] == 'phone'
    set_list(client, device, [b], at=T + 2000)
    assert listed(client, device) == [a, b]


def test_a_full_replace_still_works_and_a_2x_shaped_request_is_unchanged(client, device, episodes):
    a, b, _, _ = episodes
    set_list(client, device, [a, b])
    set_list(client, device, [b], at=T + 10)
    assert listed(client, device) == [b]
    assert post(client, device, body(upNext={'changedAt': NOW})).status_code == 400


def test_a_newer_full_replace_wins_over_an_earlier_edit_and_an_older_replace_loses_to_it(client, device, episodes):
    a, b, c, _ = episodes
    send_edits(client, device, [edit('add', a, T + 100)])
    set_list(client, device, [b], at=T + 200)
    assert listed(client, device) == [b]
    send_edits(client, device, [edit('add', c, T + 300)], device_id='tablet')
    set_list(client, device, [a], at=T + 250)
    assert listed(client, device) == [b, c]


DAY_MS = 86_400_000


def real_now():
    return int(time.time() * 1000)


def put_item(client, device, item_id, value, device_id='phone', profile_id=None, cursor=0):
    reply = post(client, device, body(deviceId=device_id, progress=[], items={'cursor': cursor, 'items': [
        {'kind': 'star', 'id': item_id, 'value': value, 'changedAt': real_now() - 1000}]}), profile_id)
    assert reply.status_code == 200
    return reply.get_json()


def age_tombstones(db, item_id, days, profile_id=None):
    conn = db.get_connection()
    conn.execute("UPDATE listening_items SET changed_at = ? WHERE profile_id = ? AND id = ?",
                 (real_now() - days * DAY_MS, profile_id or db.first_profile_id(), item_id))
    conn.commit()


def purge(db, days=30):
    return db.listening_purge_markers(real_now(), days)


def test_a_marker_older_than_the_retention_is_purged_and_a_newer_one_is_kept(db, client, device):
    put_item(client, device, 'keep', {'schema': 1})
    for item_id in ('old', 'recent'):
        put_item(client, device, item_id, {'schema': 1})
        put_item(client, device, item_id, None)
    progress = body(progress=[{'slug': SLUG, 'episodeId': EPISODE, 'changedAt': real_now() - 1000, 'deleted': True}])
    assert post(client, device, progress).status_code == 200
    age_tombstones(db, 'old', 40)
    conn = db.get_connection()
    conn.execute("UPDATE listening_progress SET changed_at = ?", (real_now() - 40 * DAY_MS,))
    conn.commit()
    assert purge(db) == 2
    assert {r[0] for r in conn.execute("SELECT id FROM listening_items")} == {'keep', 'recent'}
    assert count(db, 'listening_progress') == 0
    assert purge(db) == 0


def test_totals_stay_correct_after_a_purge(db, client, device):
    put_item(client, device, 'live', {'schema': 1, 'n': 'x' * 10})
    put_item(client, device, 'gone', {'schema': 1})
    put_item(client, device, 'gone', None)
    age_tombstones(db, 'gone', 40)
    conn = db.get_connection()
    before = db.listening_item_totals(conn, profile_id=db.first_profile_id())
    purge(db)
    live, size, total = db.listening_item_totals(conn, profile_id=db.first_profile_id())
    assert (live, total) == (1, before[2] - 1) == (1, 1)
    assert size == conn.execute("SELECT SUM(length(CAST(value AS BLOB))) FROM listening_items WHERE profile_id = ?",
                                (db.first_profile_id(),)).fetchone()[0]


def test_an_old_cursor_gets_resync_with_the_full_state_and_a_recent_one_does_not(db, client, device):
    put_item(client, device, 'live', {'schema': 1})
    put_item(client, device, 'gone', {'schema': 1})
    stale = put_item(client, device, 'x', {'schema': 1}, device_id='tablet')['items']['cursor']
    put_item(client, device, 'gone', None)
    age_tombstones(db, 'gone', 40)
    purge(db)
    fresh = post(client, device, body(deviceId='watch', progress=[], items={'cursor': 0, 'items': []})).get_json()
    assert 'resync' not in fresh
    old = post(client, device, body(deviceId='tablet', since=stale, progress=[],
                                    items={'cursor': stale, 'items': []}))
    assert_response_conforms('post', '/client/listening/sync', old)
    reply = old.get_json()
    assert reply['resync'] is True
    assert {i['id'] for i in reply['items']['items']} == {'live', 'x'}
    current = post(client, device, body(deviceId='watch', since=fresh['cursor'], progress=[],
                                        items={'cursor': fresh['items']['cursor'], 'items': []})).get_json()
    assert 'resync' not in current


def sync_cursors(client, device, device_id, since=0, items=0):
    """Sync as a device with the given cursors; returns the reply."""
    return post(client, device, body(deviceId=device_id, since=since, progress=[],
                                     items={'cursor': items, 'items': []})).get_json()


def purge_one_marker(db, client, device, table):
    """Create and purge one old deletion marker in the named table."""
    if table == 'listening_items':
        put_item(client, device, 'gone', {'schema': 1})
        put_item(client, device, 'gone', None)
        age_tombstones(db, 'gone', 40)
    else:
        marker = body(progress=[{'slug': SLUG, 'episodeId': EPISODE, 'changedAt': real_now() - 1000, 'deleted': True}])
        assert post(client, device, marker).status_code == 200
        conn = db.get_connection()
        conn.execute("UPDATE listening_progress SET changed_at = ?", (real_now() - 40 * DAY_MS,))
        conn.commit()
    assert purge(db) == 1


@pytest.mark.parametrize('purged, stale_progress, stale_items', [
    ('listening_progress', True, False),
    ('listening_items', False, True),
])
def test_each_cursor_is_tested_against_the_horizon_of_its_own_table(
        db, client, device, purged, stale_progress, stale_items):
    put_item(client, device, 'live', {'schema': 1})
    old = sync_cursors(client, device, 'tablet')
    purge_one_marker(db, client, device, purged)
    fresh = sync_cursors(client, device, 'watch')
    progress_only_old = sync_cursors(client, device, 'tablet', since=old['cursor'], items=fresh['items']['cursor'])
    items_only_old = sync_cursors(client, device, 'tablet', since=fresh['cursor'], items=old['items']['cursor'])
    assert progress_only_old.get('resync', False) is stale_progress
    assert items_only_old.get('resync', False) is stale_items


def test_both_tables_purged_resyncs_either_old_cursor_and_not_a_fresh_one(db, client, device):
    put_item(client, device, 'live', {'schema': 1})
    old = sync_cursors(client, device, 'tablet')
    purge_one_marker(db, client, device, 'listening_progress')
    purge_one_marker(db, client, device, 'listening_items')
    fresh = sync_cursors(client, device, 'watch')
    assert sync_cursors(client, device, 'tablet', since=old['cursor'], items=fresh['items']['cursor']).get('resync')
    assert sync_cursors(client, device, 'tablet', since=fresh['cursor'], items=old['items']['cursor']).get('resync')
    assert 'resync' not in sync_cursors(client, device, 'tablet', since=fresh['cursor'], items=fresh['items']['cursor'])


def test_a_resync_pages_through_the_full_state_without_starting_over(db, client, device, monkeypatch):
    monkeypatch.setattr(listening_sync, 'PAGE_SIZE', 2)
    for n in range(5):
        put_item(client, device, f'live{n}', {'schema': 1})
    stale = put_item(client, device, 'x', {'schema': 1}, device_id='tablet')['items']['cursor']
    put_item(client, device, 'gone', None)
    age_tombstones(db, 'gone', 40)
    purge(db)
    seen, cursor, flags = set(), stale, []
    for _ in range(10):
        reply = post(client, device, body(deviceId='tablet', since=cursor, progress=[],
                                          items={'cursor': cursor, 'items': []})).get_json()
        flags.append(reply.get('resync', False))
        seen |= {i['id'] for i in reply['items']['items']}
        cursor = reply['items']['cursor']
        if not reply['items']['hasMore']:
            break
    assert flags[0] is True and not any(flags[1:]) and len(flags) > 1
    assert seen == {f'live{n}' for n in range(5)} | {'x'}


def test_a_new_device_with_cursor_zero_gets_everything_and_no_resync(db, client, device):
    put_item(client, device, 'gone', {'schema': 1})
    put_item(client, device, 'gone', None)
    age_tombstones(db, 'gone', 40)
    purge(db)
    reply = post(client, device, body(deviceId='newcomer', progress=[], items={'cursor': 0, 'items': []})).get_json()
    assert 'resync' not in reply


def test_the_retention_setting_applies_to_the_next_cleanup_without_a_restart(db, client, device, monkeypatch):
    import main_app.background as background
    monkeypatch.setattr(background.db, 'cleanup_old_episodes', lambda storage=None: (0, 0.0))
    monkeypatch.setattr(background.db, 'get_all_podcast_rows', lambda: [])
    put_item(client, device, 'gone', {'schema': 1})
    put_item(client, device, 'gone', None)
    age_tombstones(db, 'gone', 10)
    conn = db.get_connection()
    db.set_setting('client_event_retention_days', '30')
    background.run_cleanup()
    assert conn.execute("SELECT COUNT(*) FROM listening_items WHERE id = 'gone'").fetchone()[0] == 1
    db.set_setting('client_event_retention_days', '5')
    background.run_cleanup()
    assert conn.execute("SELECT COUNT(*) FROM listening_items WHERE id = 'gone'").fetchone()[0] == 0
    conn.execute("DELETE FROM settings WHERE key = 'client_event_retention_days'")
    conn.commit()


def test_two_profiles_markers_and_horizons_are_independent(db, client, device):
    second = db.create_profile('second-user', 'Second')['id']
    first = db.first_profile_id()
    stale = {}
    for profile_id in (first, second):
        stale[profile_id] = put_item(client, device, 'x', {'schema': 1}, device_id='tablet',
                                     profile_id=profile_id)['items']['cursor']
        put_item(client, device, 'gone', {'schema': 1}, profile_id=profile_id)
        put_item(client, device, 'gone', None, profile_id=profile_id)
    age_tombstones(db, 'gone', 40, profile_id=first)
    assert purge(db) == 1
    conn = db.get_connection()
    assert db.listening_purge_horizons(conn, profile_id=first)[1] > 0
    assert db.listening_purge_horizons(conn, profile_id=second) == (0, 0)
    assert count(db, 'listening_items', second) == 2
    for profile_id, expected in ((first, True), (second, False)):
        reply = post(client, device, body(deviceId='tablet', since=stale[profile_id], progress=[],
                                          items={'cursor': stale[profile_id], 'items': []}), profile_id).get_json()
        assert reply.get('resync', False) is expected


def test_edits_cannot_grow_the_list_past_the_cap_but_can_shrink_and_move_at_it(db, client, device, episodes, monkeypatch):
    monkeypatch.setattr(listening_sync, 'MAX_UP_NEXT', 3)
    a, b, c, d = episodes
    set_list(client, device, [a, b, c])
    full = post(client, device, body(progress=[], upNext={'edits': [edit('add', d, T + 1)]}))
    assert full.status_code == 413 and full.get_json()['code'] == 'limit_reached'
    assert listed(client, device) == [a, b, c]
    assert send_edits(client, device, [edit('add', a, T + 2, 'last'), edit('move', c, T + 3, 'next')]).status_code == 200
    assert listed(client, device) == [c, b, a]
    assert send_edits(client, device, [edit('remove', b, T + 4), edit('add', d, T + 5)]).status_code == 200
    assert listed(client, device) == [c, a, d]
    assert send_edits(client, device, [edit('clear', at=T + 6)]).status_code == 200
    assert listed(client, device) == []
