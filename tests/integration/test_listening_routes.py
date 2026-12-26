"""Listening progress routes: auth, CSRF, token access, sync round trip and clearing."""
import time

import pytest
from werkzeug.security import generate_password_hash

from tests.app_bootstrap import bootstrap

bootstrap('listening_routes_', secret_key='listening-routes-secret', passphrase='listening-routes-passphrase')

import database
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
    d.listening_clear(NOW)
    d.get_connection().execute('DELETE FROM listening_progress')
    d.get_connection().commit()
    yield d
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
    assert set(reply) == {'cursor', 'serverTime', 'skipped'}
    assert client.post('/api/v1/listening/sync', json=body(pull='no'), headers=csrf).status_code == 400
