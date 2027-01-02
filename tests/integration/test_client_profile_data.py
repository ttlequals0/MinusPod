"""The export and erase routes of a profile's data."""
import codecs
import json
import shutil
import threading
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
import listening_rollup  # noqa: E402
import session_archive  # noqa: E402
from api import limiter  # noqa: E402
from client_api import profile_data  # noqa: E402
from client_api.playback import show_key  # noqa: E402
from database.listening import LISTENING_TABLES  # noqa: E402
from session_archive import archive_dir, export_session  # noqa: E402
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
                  'listening_statistics', 'listening_items', 'profile_follows',
                  'listening_session_parts', 'listening_sessions', 'listening_rollups', 'listening_rolled_ids',
                  'listening_wraps', 'listening_totals'):
        conn.execute(f'DELETE FROM {table}')  # noqa: S608
    conn.execute("DELETE FROM profiles WHERE username != 'owner'")
    conn.execute("DELETE FROM podcasts")
    conn.commit()
    shutil.rmtree(Path(d.data_dir) / session_archive.ARCHIVE_DIR, ignore_errors=True)
    shutil.rmtree(profile_data.export_dir(d.data_dir), ignore_errors=True)
    shutil.rmtree(Path(d.data_dir) / 'export-test', ignore_errors=True)
    for lock in Path(d.data_dir).glob('.export-*.lock'):
        lock.unlink()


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


REMOVED_KEY = '99999999-8888-4777-8666-555555555555'


def session_of(db, profile_id, number, slug, key, started_at, wall=600, **extra):
    return {'sessionId': f'{profile_id:08d}-0000-4000-8000-{number:012d}', 'slug': slug, 'episodeId': EPISODES[0],
            'showKey': key, 'showTitle': f'Show {slug}', 'episodeTitle': 'Episode 0', 'mediaVersion': None,
            'audio': 'clean', 'startedAt': started_at, 'utcOffsetMinutes': 0, 'wallSeconds': wall,
            'fromPositionSeconds': 0, 'toPositionSeconds': wall * 2, 'originalFromPositionSeconds': 0,
            'originalToPositionSeconds': wall * 2 + 60, 'speed': 2.0, 'trimSavedSeconds': 10, 'skippedSeconds': 5,
            'endReason': 'finished', **extra}


def seed_sessions(db, profile_id):
    """Four sessions (one of a feed that no longer exists), the oldest two rolled into a file, and a wrap row."""
    keys = (show_key_of(db, PUBLIC[0]), show_key_of(db, GONE[0]))
    day = 86_400_000
    sessions = [session_of(db, profile_id, 1, PUBLIC[0], keys[0], 1_797_000_000_000),
                session_of(db, profile_id, 2, 'removed-show', REMOVED_KEY, 1_797_000_000_000 + day),
                session_of(db, profile_id, 3, PUBLIC[0], keys[0], 1_797_000_000_000 + 3 * day),
                session_of(db, profile_id, 4, GONE[0], keys[1], 1_797_000_000_000 + 4 * day)]
    with db.transaction(immediate=True) as conn:
        db.listening_add_sessions(conn, sessions, profile_id=profile_id, device_id='phone')
    oldest = db.listening_oldest_sessions(db.get_connection(), 2, profile_id=profile_id)
    listening_rollup.archive_sessions(db.data_dir, db.get_profile(profile_id), oldest)
    with db.transaction(immediate=True) as conn:
        db.listening_roll_up(conn, [r['session_id'] for r in oldest], profile_id=profile_id)
    db.get_connection().execute(
        "INSERT OR REPLACE INTO listening_wraps (profile_id, year, version, body, announced) VALUES (?, 2026, 1, '{}', 1)",
        (profile_id,))
    db.get_connection().commit()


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
        seed_sessions(db, profile_id)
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
    body = response.get_json()
    response.close()
    return body


def test_the_export_names_the_profile_display_name(client, db, device, seeded):
    db.update_profile(db.first_profile_id(), display_name='Example Listener')
    try:
        body = export(client, device())
    finally:
        db.update_profile(db.first_profile_id(), display_name='Owner')
    assert body['profile'] == {'username': 'owner', 'displayName': 'Example Listener'}
    assert list(Draft202012Validator(SCHEMA).iter_errors(body)) == []


def test_both_routes_need_a_device_token(client, db):
    assert client.get(EXPORT).status_code == 401
    assert client.delete(DATA, json={'username': 'owner'}).status_code == 401
    bad = {'Authorization': 'Bearer mp_dev_not-a-token'}
    assert client.get(EXPORT, headers=bad).status_code == 401
    assert client.delete(DATA, json={'username': 'owner'}, headers=bad).status_code == 401


def test_an_export_validates_against_the_import_schema(client, db, device, seeded):
    body = export(client, device())
    assert list(Draft202012Validator(SCHEMA).iter_errors(body)) == []
    conforming = client.get(EXPORT, headers=device())
    assert_response_conforms('get', '/client/me/export', conforming)
    conforming.close()


def test_an_export_holds_the_stored_values_of_every_part(client, db, device, seeded):
    body = export(client, device())
    public_key = show_key_of(db, PUBLIC[0])
    assert body['format'] == 'minuspod-import' and body['version'] == 1
    assert body['source']['app'] == 'minuspod' and isinstance(body['source']['exportedAt'], int)
    assert body['profile'] == {'username': 'owner', 'displayName': 'Owner'}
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
    assert [x['sourceId'] for x in body['sessions']] == [f'{owner_id(db):08d}-0000-4000-8000-{n:012d}' for n in (3, 4)]
    assert {e['showSourceId'] for e in body['episodes']} <= {s['sourceId'] for s in body['shows']}


def owner_id(db):
    return db.first_profile_id()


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
    assert 'tablet' not in text
    # a session names the device id it came from, as the archive does; nothing else of a device is exported
    assert text.count('phone') == len(json.loads(text)['sessions'])
    for secret in ('token_hash', 'feed_key', 'Bearer', 'match_allowance', 'match_lease', 'added', 'newFeeds'):
        assert secret not in text
    tablet = export(client, device('tablet', other))
    assert tablet['profile'] == {'username': 'second.user', 'displayName': 'Second'}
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
    assert archive_dir(db.data_dir, owner).exists() and archive_dir(db.data_dir, other).exists()
    feeds = db.get_connection().execute('SELECT COUNT(*) FROM podcasts').fetchone()[0]
    episodes = db.get_connection().execute('SELECT COUNT(*) FROM episodes').fetchone()[0]
    response = client.delete(DATA, json={'username': 'owner'}, headers=device())
    assert response.status_code == 204 and response.get_data() == b''
    assert set(rows(db, owner).values()) == {0}
    assert not archive_dir(db.data_dir, owner).exists() and len(list(archive_dir(db.data_dir, other).glob('*.json'))) == 1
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
    assert body['profile'] == {'username': 'owner', 'displayName': 'Owner'}
    assert body['shows'] == [] and not body.get('episodes') and not body.get('upNext') and not body.get('items')
    assert body.get('sessions') == [] and body.get('rollups') == []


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


def stored_totals(db, profile_id):
    """Listened seconds from sessions, rolled months and counters as the statistics sum them, in milliseconds."""
    conn = db.get_connection()
    parts = conn.execute("SELECT COALESCE(SUM(listened_ms), 0) FROM listening_session_parts WHERE profile_id = ?",
                         (profile_id,)).fetchone()[0]
    rolled = conn.execute("SELECT COALESCE(SUM(listened_ms), 0) FROM listening_rollups WHERE profile_id = ?",
                          (profile_id,)).fetchone()[0]
    counted = conn.execute("SELECT COALESCE(SUM(listened), 0) FROM listening_statistics WHERE profile_id = ?",
                           (profile_id,)).fetchone()[0]
    return parts + rolled + counted * 1000


def test_export_has_sessions_and_rollups_and_validates_against_the_schema(client, db, device, seeded):
    owner, _ = seeded
    body = export(client, device())
    assert list(Draft202012Validator(SCHEMA).iter_errors(body)) == []
    conforming = client.get(EXPORT, headers=device())
    assert_response_conforms('get', '/client/me/export', conforming)
    conforming.close()
    stored = db.get_connection().execute(
        "SELECT * FROM listening_sessions WHERE profile_id = ? ORDER BY started_at, session_id", (owner,)).fetchall()
    assert body['sessions'] == [export_session(r) for r in stored] and len(stored) == 2
    public_key = show_key_of(db, PUBLIC[0])
    rollups = {r['sourceId']: r for r in body['rollups']}
    assert set(rollups) == {f'rollup:{public_key}:2026-12:local', f'rollup:{REMOVED_KEY}:2026-12:local',
                            f'counters:{public_key}:2026-12'}
    rolled = rollups[f'rollup:{REMOVED_KEY}:2026-12:local']
    assert rolled['showSourceId'] == REMOVED_KEY and rolled['sessions'] == 1 and rolled['episodesFinished'] == 1
    assert rolled['listenedSeconds'] == 600 and rolled['savedBySpeedSeconds'] == 590 and rolled['skippedSeconds'] == 5
    assert rollups[f'counters:{public_key}:2026-12'] == {
        'sourceId': f'counters:{public_key}:2026-12', 'showSourceId': public_key, 'month': '2026-12',
        'listenedSeconds': 600, 'savedBySpeedSeconds': 60, 'savedByTrimmingSeconds': 0, 'skippedSeconds': 3,
        'savedByAdCutsSeconds': 20}
    shows = {s['sourceId']: s for s in body['shows']}
    assert shows[REMOVED_KEY]['title'] == 'Show removed-show'
    assert {r['showSourceId'] for r in body['rollups']} | {s['showSourceId'] for s in body['sessions']} <= set(shows)
    exported = sum(r['wallSeconds'] for r in body['sessions']) + sum(r['listenedSeconds'] for r in body['rollups'])
    assert exported * 1000 == stored_totals(db, owner)


def test_export_counters_before_the_first_session_are_summed_per_show_and_month(client, db, device, seeded):
    owner, _ = seeded
    conn = db.get_connection()
    conn.execute("INSERT INTO listening_statistics (profile_id, device_id, day, slug, listened, saved_by_speed, "
                 "saved_by_trimming, skipped, saved_by_ad_cuts, seq) VALUES (?, 'watch', '2026-12-26', ?, 40, 0, 0, 0, 0, 999)",
                 (owner, PUBLIC[0]))
    conn.execute("INSERT INTO listening_statistics (profile_id, device_id, day, slug, listened, saved_by_speed, "
                 "saved_by_trimming, skipped, saved_by_ad_cuts, seq) VALUES (?, 'watch', '2026-11-30', 'deleted-feed', 7, 0, 0, 0, 0, 1000)",
                 (owner,))
    conn.commit()
    body = export(client, device())
    assert list(Draft202012Validator(SCHEMA).iter_errors(body)) == []
    rollups = {r['sourceId']: r for r in body['rollups']}
    assert rollups[f'counters:{show_key_of(db, PUBLIC[0])}:2026-12']['listenedSeconds'] == 640
    assert rollups['counters:deleted-feed:2026-11']['listenedSeconds'] == 7
    assert any(s['sourceId'] == 'deleted-feed' for s in body['shows'])
    assert sum(r['wallSeconds'] for r in body['sessions']) + sum(r['listenedSeconds'] for r in body['rollups']) \
        == stored_totals(db, owner) // 1000


def test_an_export_holds_the_sessions_of_the_caller_only(client, db, device, seeded):
    _, other = seeded
    text = json.dumps(export(client, device()))
    assert f'{other:08d}-0000-4000' not in text


def test_the_admin_clear_and_the_erase_leave_the_export_without_sessions(client, db, device, seeded):
    owner, _ = seeded
    db.listening_clear(NOW, profile_id=owner)
    body = export(client, device())
    assert body['sessions'] == [] and body['rollups'] == []
    assert list(Draft202012Validator(SCHEMA).iter_errors(body)) == []


def test_export_then_erase_leaves_profile_and_devices_and_no_listening_data(client, db, device, seeded):
    owner, _ = seeded
    assert export(client, device())['sessions']
    assert client.delete(DATA, json={'username': 'owner'}, headers=device()).status_code == 204
    assert {table: count for table, count in rows(db, owner).items() if table in LISTENING_TABLES} == dict.fromkeys(
        LISTENING_TABLES, 0)
    assert not archive_dir(db.data_dir, owner).exists()
    assert db.get_profile(owner) is not None and len(db.list_devices(owner)) == 1


def test_a_sync_after_an_erase_returns_no_sessions(client, db, device, seeded):
    headers = device()
    before = sync(client, headers, sessions={'cursor': 0})
    assert before['sessions']['sessions']
    assert client.delete(DATA, json={'username': 'owner'}, headers=headers).status_code == 204
    for cursor in (0, before['sessions']['cursor']):
        after = sync(client, headers, since=before['cursor'], sessions={'cursor': cursor})
        assert after['sessions']['sessions'] == []


STREAM_START = 1_797_000_000_000


def add_many_sessions(db, profile_id, count):
    """Sessions in groups of three that share a start time, so the keyset has ties to break."""
    key = show_key_of(db, PUBLIC[0])
    rows = [session_of(db, profile_id, n, PUBLIC[0], key, STREAM_START + (n // 3) * 1000, wall=60)
            for n in range(100, 100 + count)]
    with db.transaction(immediate=True) as conn:
        db.listening_add_sessions(conn, rows, profile_id=profile_id, device_id='phone')


def spooled(db, profile, page_size=100):
    """The export written to a file in a scratch folder; the folder is removed with the file."""
    directory = Path(db.data_dir) / 'export-test'
    path = profile_data.spool_export(db, profile, NOW, directory, page_size=page_size)
    try:
        return path.read_bytes()
    finally:
        path.unlink()
        directory.rmdir()


def test_the_spool_holds_one_page_of_sessions_and_equals_the_in_memory_export(db, device, monkeypatch):
    seed_shows(db)
    seed_sessions(db, db.first_profile_id())
    add_many_sessions(db, db.first_profile_id(), 2500)
    profile = db.get_profile(db.first_profile_id())
    fetched = []
    real = db.listening_export_sessions_page
    folder = Path(db.data_dir) / 'export-test'

    def counted(conn, **kwargs):
        written = sum(f.read_bytes().count(b'"startedAt"') for f in folder.glob('export-*.json'))
        assert written == sum(fetched), 'a page was read before the previous one was written'
        rows = real(conn, **kwargs)
        fetched.append(len(rows))
        return rows

    monkeypatch.setattr(db, 'listening_export_sessions_page', counted)
    streamed = spooled(db, profile)
    monkeypatch.undo()
    assert max(fetched) == 100 and len(fetched) == 26
    assert not db.get_connection().in_transaction
    text = codecs.getincrementaldecoder('utf-8')()
    body = json.loads(''.join(text.decode(streamed[i:i + 7]) for i in range(0, len(streamed), 7)))
    assert body == profile_data.build_export(db, profile, NOW)
    assert len(body['sessions']) == 2502 and list(Draft202012Validator(SCHEMA).iter_errors(body)) == []
    expected = [r['session_id'] for r in db.get_connection().execute(
        'SELECT session_id FROM listening_sessions WHERE profile_id = ? ORDER BY started_at, session_id',
        (profile['id'],))]
    assert [x['sourceId'] for x in body['sessions']] == expected
    assert REMOVED_KEY in {s['sourceId'] for s in body['shows']}


def leftovers(db):
    return list(profile_data.export_dir(db.data_dir).glob('export-*.json'))


def test_the_route_sends_the_file_and_removes_it_when_the_response_ends(client, db, device, seeded):
    response = client.get(EXPORT, headers=device())
    assert response.mimetype == 'application/json' and response.is_streamed
    data = response.get_data()
    assert int(response.headers['Content-Length']) == len(data)
    assert json.loads(data)['profile'] == {'username': 'owner', 'displayName': 'Owner'}
    response.close()
    assert leftovers(db) == []
    assert oct(profile_data.export_dir(db.data_dir).stat().st_mode & 0o777) == '0o700'


def test_an_abandoned_response_removes_the_file_and_frees_the_profile(client, db, device, seeded):
    response = client.get(EXPORT, headers=device())
    assert len(leftovers(db)) == 1
    next(response.iter_encoded())
    response.close()
    assert leftovers(db) == []
    second = client.get(EXPORT, headers=device())
    assert second.status_code == 200
    second.close()


def test_a_second_export_of_the_profile_is_429_while_one_runs_and_another_profile_is_not(client, db, device, seeded):
    owner, other = seeded
    first = client.get(EXPORT, headers=device())
    busy = client.get(EXPORT, headers=device())
    assert busy.status_code == 429 and busy.headers['Retry-After'] == '10'
    assert busy.get_json()['pollAfter'] == 10
    assert_response_conforms('get', '/client/me/export', busy, status=429)
    assert client.get(EXPORT, headers=device('tablet', other)).status_code == 200
    first.close()
    assert len(leftovers(db)) == 1
    again = client.get(EXPORT, headers=device())
    assert again.status_code == 200
    again.close()


def test_a_failed_write_is_500_with_no_file_and_no_lock_left(client, db, device, seeded, monkeypatch):
    def broken(*_args, **_kwargs):
        yield b'{"format":'
        raise OSError(28, 'No space left on device')

    monkeypatch.setattr(profile_data, '_pieces', broken)
    response = client.get(EXPORT, headers=device())
    assert response.status_code == 500 and 'could not be written' in response.get_json()['error']
    assert leftovers(db) == []
    monkeypatch.undo()
    ok = client.get(EXPORT, headers=device())
    assert ok.status_code == 200
    ok.close()


def test_the_snapshot_ends_when_the_spool_is_written_and_ignores_a_write_during_it(db, device, monkeypatch):
    seed_shows(db)
    owner = db.first_profile_id()
    add_many_sessions(db, owner, 30)
    real = db.listening_export_sessions_page
    state = {'calls': 0}

    def writing(conn, **kwargs):
        rows = real(conn, **kwargs)
        state['calls'] += 1
        if state['calls'] == 1:
            writer = threading.Thread(target=add_many_sessions, args=(db, owner, 40))
            writer.start()
            writer.join(timeout=30)
            assert not writer.is_alive()
        return rows

    monkeypatch.setattr(db, 'listening_export_sessions_page', writing)
    body = json.loads(spooled(db, db.get_profile(owner), page_size=10))
    monkeypatch.undo()
    assert len(body['sessions']) == 30
    assert db.listening_session_count(db.get_connection(), profile_id=owner) == 40
    assert not db.get_connection().in_transaction
