"""The export and erase routes of a profile's data."""
import json
import time
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator
from werkzeug.security import generate_password_hash

from tests.app_bootstrap import bootstrap
from tests.client_helpers import issue_device
from tests.integration.openapi_conformance import assert_response_conforms

bootstrap('client_profile_data_', secret_key='client-profile-data-secret', passphrase='client-profile-data-passphrase')

import database  # noqa: E402
from api import limiter  # noqa: E402
from client_api.playback import show_key  # noqa: E402
from database.listening import LISTENING_TABLES  # noqa: E402
from main_app import app  # noqa: E402
from utils.source_guid import derived_guid  # noqa: E402

PW = 'correct-password-123456'
NOW = int(time.time() * 1000)
BASE = '/api/v1/client'
EXPORT = f'{BASE}/me/export'
DATA = f'{BASE}/me/data'
SCHEMA = json.loads((Path(__file__).resolve().parents[2] / 'docs/client-api/minuspod-import.schema.json').read_text())
PUBLIC = ('public-show', 'https://example.com/public.xml', 'Public Show')
PRIVATE = ('private-show', 'https://example.com/private.xml?token=abc123', 'Private Show')
GONE = ('unfollowed-show', 'https://example.com/unfollowed.xml', 'Unfollowed Show')
GUID = '11111111-2222-5333-8444-555555555555'
EPISODES = ('a1b2c3d4e5f6', 'b1b2c3d4e5f6', 'c1b2c3d4e5f6')
ERASED_TABLES = (*LISTENING_TABLES, 'profile_follows')


def wipe(d):
    conn = d.get_connection()
    for table in ('api_tokens', 'device_tokens', 'auth_failures', 'client_events', 'client_feed_additions',
                  'client_processing_requests', 'listening_progress', 'listening_up_next', 'listening_up_next_state',
                  'listening_statistics', 'listening_items', 'listening_totals', 'profile_follows'):
        conn.execute(f'DELETE FROM {table}')  # noqa: S608
    conn.execute("DELETE FROM profiles WHERE username != 'owner'")
    conn.execute("DELETE FROM podcasts")
    conn.commit()


@pytest.fixture
def db():
    d = database.Database()
    wipe(d)
    d.set_setting('app_password', generate_password_hash(PW, method='scrypt'))
    app.config['TESTING'] = True
    limiter.enabled = False
    yield d
    limiter.enabled = True
    limiter.reset()
    d.set_setting('app_password', '')
    wipe(d)


@pytest.fixture
def client():
    return app.test_client()


@pytest.fixture
def device(db):
    issued = {}

    def headers(device_id='phone', profile_id=None):
        profile_id = profile_id or db.first_profile_id()
        if (device_id, profile_id) not in issued:
            token = issue_device(db, profile_id, device_id, app_id='app.example.player')['token']
            issued[(device_id, profile_id)] = {'Authorization': f'Bearer {token}'}
        return issued[(device_id, profile_id)]

    return headers


def show_key_of(db, slug):
    return show_key(db.get_podcast_row(slug))


def seed_shows(db):
    """Three feeds, each with episodes; the first two followed by the owner."""
    for slug, url, title in (PUBLIC, PRIVATE, GONE):
        db.create_podcast(slug, url, title, follow=False)
    db.update_podcast(PUBLIC[0], source_guid=GUID, source_guid_status='declared', author='An Author')
    owner = db.first_profile_id()
    db.follow_show(owner, db.get_podcast_row(PUBLIC[0])['id'], 'minuspod')
    db.follow_show(owner, db.get_podcast_row(PRIVATE[0])['id'], 'direct')
    for slug in (PUBLIC[0], PRIVATE[0], GONE[0]):
        for n, episode_id in enumerate(EPISODES):
            db.upsert_episode(slug, episode_id, title=f'Episode {n}', original_url=f'https://cdn.example.com/{slug}/{n}.mp3',
                              published_at='2026-12-01T10:00:00Z')


def seed_listening(db, device, profile_id, device_id='phone'):
    """Progress on both audio kinds, Up Next, a star, a deleted item, and a daily counter for the profile."""
    public_key = show_key_of(db, PUBLIC[0])
    progress = [
        {'slug': PUBLIC[0], 'episodeId': EPISODES[0], 'positionSeconds': 120.5, 'durationSeconds': 3000.0,
         'played': False, 'processedVersion': 2, 'changedAt': NOW},
        {'slug': PUBLIC[0], 'episodeId': EPISODES[1], 'positionSeconds': 30.0, 'played': True, 'audio': 'publisher',
         'changedAt': NOW + 1},
        {'slug': GONE[0], 'episodeId': EPISODES[0], 'positionSeconds': 5.0, 'played': False, 'changedAt': NOW + 2},
        {'slug': PRIVATE[0], 'episodeId': EPISODES[2], 'positionSeconds': 7.0, 'played': False, 'changedAt': NOW + 3},
    ]
    sent = {'deviceId': device_id, 'clientTime': NOW, 'progress': progress,
            'upNext': {'changedAt': NOW, 'items': [{'slug': PUBLIC[0], 'episodeId': EPISODES[2]},
                                                   {'slug': PUBLIC[0], 'episodeId': EPISODES[0]}]},
            'statistics': {'days': [{'deviceId': device_id, 'day': '2026-12-25', 'slug': PUBLIC[0], 'listened': 600,
                                     'savedBySpeed': 60, 'savedByTrimming': 0, 'skipped': 3, 'savedByAdCuts': 20}]},
            'items': {'items': [
                {'kind': 'star', 'id': f'{public_key}/{EPISODES[0]}', 'value': {'schema': 1, 'starredAt': NOW},
                 'changedAt': NOW},
                {'kind': 'archive', 'id': f'{public_key}/{EPISODES[1]}', 'value': {'schema': 1, 'archivedAt': NOW},
                 'changedAt': NOW}]}}
    response = app.test_client().post(f'{BASE}/listening/sync', json=sent, headers=device(device_id, profile_id))
    assert response.status_code == 200, response.get_json()
    removal = {'deviceId': device_id, 'clientTime': NOW + 5, 'items': {'items': [
        {'kind': 'archive', 'id': f'{public_key}/{EPISODES[1]}', 'value': None, 'changedAt': NOW + 5}]}}
    assert app.test_client().post(f'{BASE}/listening/sync', json=removal,
                                  headers=device(device_id, profile_id)).status_code == 200


def seed_counters(db, profile_id):
    """A value in every limit counter of the profile."""
    conn = db.get_connection()
    pid = db.get_podcast_row(PUBLIC[0])['id']
    conn.execute("INSERT INTO client_feed_additions (profile_id, day, added) VALUES (?, '2026-12-31', 4)", (profile_id,))
    db.record_client_requests(profile_id, None, [(pid, EPISODES[0])], 'prepare')
    conn.execute("UPDATE profiles SET match_allowance_remaining = 123, match_lease_until = '2099-01-01T00:00:00Z' "
                 "WHERE id = ?", (profile_id,))
    conn.commit()


def counters(db, profile_id):
    conn = db.get_connection()
    profile = conn.execute("SELECT match_allowance_remaining, match_lease_until FROM profiles WHERE id = ?",
                           (profile_id,)).fetchone()
    return (
        conn.execute("SELECT day, added FROM client_feed_additions WHERE profile_id = ?", (profile_id,)).fetchall(),
        db.requests_used_today_by_profile().get(profile_id, 0),
        conn.execute("SELECT COUNT(*) FROM client_processing_requests WHERE profile_id = ?", (profile_id,)).fetchone()[0],
        profile['match_allowance_remaining'], profile['match_lease_until'])


def rows(db, profile_id):
    conn = db.get_connection()
    found = {table: conn.execute(f'SELECT COUNT(*) FROM {table} WHERE profile_id = ?', (profile_id,)).fetchone()[0]  # noqa: S608
             for table in ERASED_TABLES}
    found['client_events'] = conn.execute('SELECT COUNT(*) FROM client_events WHERE profile_id = ?',
                                          (profile_id,)).fetchone()[0]
    return found


@pytest.fixture
def seeded(db, device):
    """The owner and a second profile, each with data in every part."""
    seed_shows(db)
    owner = db.first_profile_id()
    other = db.create_profile('second.user', 'Second')['id']
    db.follow_show(other, db.get_podcast_row(GONE[0])['id'], 'direct')
    for profile_id in (owner, other):
        seed_listening(db, device, profile_id, 'phone' if profile_id == owner else 'tablet')
        db.record_client_event('library_changed', podcast_id=db.get_podcast_row(PUBLIC[0])['id'], profile_id=profile_id)
        seed_counters(db, profile_id)
    db.record_client_event('library_changed', podcast_id=db.get_podcast_row(PUBLIC[0])['id'])
    return owner, other


def stored_change(db, slug, episode_id):
    return db.get_listening_progress(slug, episode_id, profile_id=db.first_profile_id())['changedAt']


def item_change(db, kind):
    return db.get_connection().execute('SELECT changed_at FROM listening_items WHERE profile_id = ? AND kind = ?',
                                       (db.first_profile_id(), kind)).fetchone()[0]


def export(client, headers):
    response = client.get(EXPORT, headers=headers)
    assert response.status_code == 200, response.get_data(as_text=True)
    return response.get_json()


def test_both_routes_need_a_device_token(client, db):
    assert client.get(EXPORT).status_code == 401
    assert client.delete(DATA, json={'username': 'owner'}).status_code == 401
    bad = {'Authorization': 'Bearer mp_dev_not-a-token'}
    assert client.get(EXPORT, headers=bad).status_code == 401
    assert client.delete(DATA, json={'username': 'owner'}, headers=bad).status_code == 401


def test_an_export_validates_against_the_import_schema(client, db, device, seeded):
    body = export(client, device())
    assert list(Draft202012Validator(SCHEMA).iter_errors(body)) == []
    assert_response_conforms('get', '/client/me/export', client.get(EXPORT, headers=device()))


def test_an_export_holds_the_stored_values_of_every_part(client, db, device, seeded):
    body = export(client, device())
    public_key = show_key_of(db, PUBLIC[0])
    assert body['format'] == 'minuspod-import' and body['version'] == 1
    assert body['source']['app'] == 'minuspod' and isinstance(body['source']['exportedAt'], int)
    assert body['profile'] == {'username': 'owner'}
    shows = {s['title']: s for s in body['shows']}
    assert shows['Public Show'] == {
        'sourceId': public_key, 'title': 'Public Show', 'podcastGuid': GUID, 'author': 'An Author',
        'feedUrl': PUBLIC[1], 'subscribed': True, 'route': 'minuspod'}
    assert shows['Private Show']['route'] == 'direct' and shows['Private Show']['subscribed'] is True
    assert shows['Unfollowed Show']['subscribed'] is False and 'route' not in shows['Unfollowed Show']
    by_id = {e['sourceId']: e for e in body['episodes']}
    first = by_id[f'{public_key}/{EPISODES[0]}']
    assert first == {
        'sourceId': f'{public_key}/{EPISODES[0]}', 'showSourceId': public_key, 'title': 'Episode 0',
        'enclosureUrl': f'https://cdn.example.com/{PUBLIC[0]}/0.mp3', 'publishedAt': 1796119200000,
        'positionSeconds': 120.5, 'durationSeconds': 3000.0, 'played': False, 'audio': 'clean', 'mediaVersion': 2,
        'changedAt': stored_change(db, PUBLIC[0], EPISODES[0])}
    second = by_id[f'{public_key}/{EPISODES[1]}']
    assert second['played'] is True and second['audio'] == 'publisher' and 'mediaVersion' not in second
    assert body['upNext'] == [{'episodeSourceId': f'{public_key}/{EPISODES[2]}'},
                              {'episodeSourceId': f'{public_key}/{EPISODES[0]}'}]
    assert f'{public_key}/{EPISODES[2]}' in by_id
    assert body['items'] == [{'kind': 'star', 'id': f'{public_key}/{EPISODES[0]}',
                              'value': {'schema': 1, 'starredAt': NOW}, 'changedAt': item_change(db, 'star')}]
    assert 'sessions' not in body and 'rollups' not in body
    assert {e['showSourceId'] for e in body['episodes']} <= {s['sourceId'] for s in body['shows']}


def private_show(body):
    return next(s for s in body['shows'] if s['title'] == 'Private Show')


def test_a_private_address_is_in_the_export_of_a_follower(client, db, device, seeded):
    body = export(client, device())
    assert private_show(body)['feedUrl'] == PRIVATE[1]
    assert private_show(body)['podcastGuid'] == derived_guid(PRIVATE[1])
    assert any(e.get('enclosureUrl') == f'https://cdn.example.com/{PRIVATE[0]}/2.mp3' for e in body['episodes'])


def test_a_second_follower_of_a_private_feed_gets_the_address(client, db, device, seeded):
    _, other = seeded
    db.follow_show(other, db.get_podcast_row(PRIVATE[0])['id'], 'direct')
    assert private_show(export(client, device('tablet', other)))['feedUrl'] == PRIVATE[1]


def test_a_profile_with_only_progress_on_a_private_feed_gets_no_address(client, db, device, seeded):
    _, other = seeded
    body = export(client, device('tablet', other))
    assert 'feedUrl' not in private_show(body) and private_show(body)['subscribed'] is False
    text = json.dumps(body)
    assert 'token=abc123' not in text and f'{PRIVATE[0]}/' not in text


def test_the_library_list_masks_a_private_address_for_everyone(client, db, device, seeded):
    _, other = seeded
    db.follow_show(other, db.get_podcast_row(PRIVATE[0])['id'], 'direct')
    for headers in (device(), device('tablet', other)):
        assert 'token=abc123' not in json.dumps(client.get(f'{BASE}/library', headers=headers).get_json())


def test_a_public_address_is_in_every_export(client, db, device, seeded):
    _, other = seeded
    for headers in (device(), device('tablet', other)):
        body = export(client, headers)
        assert next(s for s in body['shows'] if s['title'] == 'Public Show')['feedUrl'] == PUBLIC[1]
        assert any(e.get('enclosureUrl') == f'https://cdn.example.com/{PUBLIC[0]}/0.mp3' for e in body['episodes'])


def test_an_export_holds_nothing_of_another_profile_a_device_or_a_counter(client, db, device, seeded):
    owner, other = seeded
    db.follow_show(other, db.get_podcast_row(GONE[0])['id'], 'minuspod')
    text = json.dumps(export(client, device()))
    assert 'second.user' not in text
    assert 'tablet' not in text and 'phone' not in text
    for secret in ('token_hash', 'feed_key', 'Bearer', 'match_allowance', 'match_lease', 'added', 'newFeeds'):
        assert secret not in text
    tablet = export(client, device('tablet', other))
    assert tablet['profile'] == {'username': 'second.user'}
    assert {s['title'] for s in tablet['shows']} >= {'Unfollowed Show'}


def test_an_empty_profile_exports_the_empty_form(client, db, device):
    body = export(client, device())
    assert list(Draft202012Validator(SCHEMA).iter_errors(body)) == []
    assert body['shows'] == [] and body.get('episodes', []) == [] and body.get('items', []) == []
    assert body.get('upNext', []) == []


def test_an_erase_removes_the_data_of_one_profile_only(client, db, device, seeded):
    owner, other = seeded
    before_other, before_counters = rows(db, other), counters(db, other)
    counters_owner = counters(db, owner)
    assert all(count > 0 for count in rows(db, owner).values())
    feeds = db.get_connection().execute('SELECT COUNT(*) FROM podcasts').fetchone()[0]
    episodes = db.get_connection().execute('SELECT COUNT(*) FROM episodes').fetchone()[0]
    response = client.delete(DATA, json={'username': 'owner'}, headers=device())
    assert response.status_code == 204 and response.get_data() == b''
    assert set(rows(db, owner).values()) == {0}
    assert rows(db, other) == before_other and counters(db, other) == before_counters
    assert counters(db, owner) == counters_owner
    assert db.get_connection().execute('SELECT COUNT(*) FROM client_events WHERE profile_id IS NULL').fetchone()[0] == 1
    assert db.get_connection().execute('SELECT COUNT(*) FROM podcasts').fetchone()[0] == feeds
    assert db.get_connection().execute('SELECT COUNT(*) FROM episodes').fetchone()[0] == episodes


def test_an_erase_keeps_the_profile_and_every_device(client, db, device, seeded):
    owner, _ = seeded
    second_device = device('watch')
    assert client.delete(DATA, json={'username': 'Owner'}, headers=device()).status_code == 204
    assert db.get_profile(owner)['username'] == 'owner'
    assert len(db.list_devices(owner)) == 2
    assert client.get(f'{BASE}/me', headers=device()).status_code == 200
    assert client.get(f'{BASE}/me', headers=second_device).status_code == 200


def test_an_erase_with_a_wrong_or_missing_username_deletes_nothing(client, db, device, seeded):
    owner, _ = seeded
    before = rows(db, owner)
    for payload in ({'username': 'second.user'}, {'username': ''}, {'username': 5}, {}, [], 'owner'):
        response = client.delete(DATA, json=payload, headers=device())
        assert response.status_code == 400, payload
        assert_response_conforms('delete', '/client/me/data', response, status=400)
    assert client.delete(DATA, headers=device()).status_code == 400
    assert rows(db, owner) == before


def test_an_export_after_an_erase_is_the_empty_form(client, db, device, seeded):
    assert client.delete(DATA, json={'username': 'owner'}, headers=device()).status_code == 204
    body = export(client, device())
    assert list(Draft202012Validator(SCHEMA).iter_errors(body)) == []
    assert body['profile'] == {'username': 'owner'}
    assert body['shows'] == [] and not body.get('episodes') and not body.get('upNext') and not body.get('items')


def sync(client, headers, **extra):
    sent = {'deviceId': 'phone', 'clientTime': NOW, 'since': 0, 'statistics': {'cursor': 0}, 'items': {'cursor': 0}, **extra}
    return client.post(f'{BASE}/listening/sync', json=sent, headers=headers).get_json()


def test_a_sync_after_an_erase_starts_clean(client, db, device, seeded):
    owner, _ = seeded
    headers = device()
    before = sync(client, headers)
    assert before['progress'] == [] or before['libraryId']
    cursor = before['cursor']
    assert client.delete(DATA, json={'username': 'owner'}, headers=headers).status_code == 204
    after = sync(client, headers, since=cursor)
    assert after['libraryId'] != before['libraryId']
    assert after['resync'] is True
    assert after['progress'] == [] and 'upNext' not in after
    assert after['statistics']['days'] == [] and after['items']['items'] == []
    fresh = sync(client, headers, since=after['cursor'])
    assert 'resync' not in fresh and fresh['libraryId'] == after['libraryId']
    assert rows(db, owner)['listening_progress'] == 0
