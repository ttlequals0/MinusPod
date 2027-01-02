"""The library routes: follow, unfollow, route, match, resolve, feed details and the latest episodes."""
import logging
import threading
import time
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from werkzeug.security import generate_password_hash

from tests.app_bootstrap import bootstrap
from tests.client_helpers import issue_device, new_feeds_used_today
from tests.integration.openapi_conformance import assert_response_conforms

bootstrap('client_library_', secret_key='client-library-secret', passphrase='client-library-passphrase')

import database  # noqa: E402
import main_app.feeds as feeds_mod  # noqa: E402
import rss_parser  # noqa: E402
from api import limiter  # noqa: E402
from client_api import feed_add, library  # noqa: E402
from main_app import app  # noqa: E402
from database.client_requests import next_reset  # noqa: E402
from database.settings import instance_zone  # noqa: E402
from utils.safe_http import DEVICE_ADDED_FEED, URLTrust, feed_trust, validate_feed_source_url  # noqa: E402
from utils.source_guid import derived_guid  # noqa: E402

PW = 'correct-password-123456'
BASE = '/api/v1/client'
SHOW_PATH = '/client/library/shows/{showKey}'
NAMESPACE = 'xmlns:podcast="https://podcastindex.org/namespace/1.0" xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd"'


def feed_xml(title, guid=None, items=()):
    declared = f'<podcast:guid>{guid}</podcast:guid>' if guid else ''
    body = ''.join(f'<item><title>{t}</title><guid>{g}</guid><enclosure url="{u}" type="audio/mpeg" length="1"/></item>'
                   for t, g, u in items)
    return f'<?xml version="1.0"?><rss version="2.0" {NAMESPACE}><channel><title>{title}</title>{declared}{body}</channel></rss>'


class FakeWeb:
    """Stands in for the feed host: serves XML by address and records every fetch."""

    def __init__(self):
        self.feeds: dict[str, str] = {}
        self.permanent: dict[str, str] = {}
        self.fetched: list[str] = []
        self.delay = 0.0
        self.slow_only: str | None = None
        self.lock = threading.Lock()

    def __call__(self, url, etag=None, last_modified=None, timeout=30, podcast=None, meta=None, **kwargs):
        with self.lock:
            self.fetched.append(url)
        time.sleep(self.delay if self.slow_only is None or self.slow_only in url else 0)
        meta = {} if meta is None else meta
        meta.clear()
        if url not in self.feeds:
            meta.update(kind='connection', detail='Connection failed')
            return None, None, None
        if url in self.permanent:
            meta['permanent_url'] = self.permanent[url]
        return self.feeds[url], None, None


@pytest.fixture
def web(monkeypatch):
    fake = FakeWeb()
    monkeypatch.setattr(rss_parser.RSSParser, 'fetch_feed_conditional', fake)
    monkeypatch.setattr(feed_add, 'validate_feed_source_url', lambda url, podcast=None: url)
    monkeypatch.setattr(feed_add, 'start_refresh', lambda slug: None)
    return fake


@pytest.fixture
def db():
    d = database.Database()
    conn = d.get_connection()
    for table in ('api_tokens', 'device_tokens', 'auth_failures', 'client_events', 'client_feed_additions'):
        conn.execute(f'DELETE FROM {table}')  # noqa: S608
    conn.execute("DELETE FROM profiles WHERE username != 'owner'")
    conn.execute("DELETE FROM podcasts")
    conn.execute("UPDATE profiles SET match_allowance_remaining = 500, match_lease_until = NULL")
    conn.commit()
    d.set_setting('app_password', generate_password_hash(PW, method='scrypt'))
    d.set_setting('feed_auth_enabled', 'false', is_default=False)
    d.set_setting('client_new_feeds_per_day', '50', is_default=False)
    d.set_setting('client_device_can_add_show', 'true', is_default=False)
    feeds_mod.invalidate_feed_cache()
    app.config['TESTING'] = True
    limiter.enabled = False
    yield d
    limiter.enabled = True
    limiter.reset()
    d.set_setting('app_password', '')
    conn.execute("DELETE FROM podcasts")
    for table in ('api_tokens', 'device_tokens', 'auth_failures', 'client_events', 'client_feed_additions'):
        conn.execute(f'DELETE FROM {table}')  # noqa: S608
    conn.execute("DELETE FROM profiles WHERE username != 'owner'")
    conn.commit()
    feeds_mod.invalidate_feed_cache()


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


@pytest.fixture
def second(db, device):
    """Headers of a device of a second profile."""
    profile = db.create_profile('second.user', 'Second')
    return device('tablet', profile['id'])


def put_show(client, key, headers, **body):
    return client.put(f'{BASE}/library/shows/{key}', json=body, headers=headers)


def seed_feed(db, slug='example-show', url=None, title='Example Show', *, direct=False, guid=None, follow_for=None,
              route='minuspod'):
    """A feed row, optionally followed."""
    url = url or f'https://example.com/{slug}.xml'
    pid = db.create_podcast(slug, url, title, follow=False)
    updates = {'direct_enabled': 1} if direct else {}
    if guid:
        updates.update(source_guid=guid, source_guid_status='declared')
    if updates:
        db.update_podcast(slug, **updates)
    if follow_for:
        db.follow_show(follow_for, pid, route)
    return pid


def count_selects(db, call):
    """The number of SELECT statements the call makes on this thread's connection."""
    seen = []
    conn = db.get_connection()
    conn.set_trace_callback(lambda sql: seen.append(sql) if sql.lstrip().upper().startswith(('SELECT', 'WITH')) else None)
    try:
        call()
    finally:
        conn.set_trace_callback(None)
    return len(seen)


# --- library --------------------------------------------------------------------

def test_every_route_needs_a_device_token(client, db):
    for method, path in (('get', '/library'), ('put', '/library/shows/x'), ('delete', '/library/shows/x'),
                         ('post', '/library/shows/x/route'), ('post', '/library/match'), ('post', '/resolve'),
                         ('get', '/feeds/some-slug'), ('get', '/library/latest')):
        response = getattr(client, method)(f'{BASE}{path}')
        assert response.status_code == 401 and response.get_json()['code'] == 'invalid_token', path


def test_the_library_lists_followed_shows_as_library_shows(client, db, device):
    owner = db.first_profile_id()
    seed_feed(db, 'followed-show', follow_for=owner, guid='11111111-1111-4111-8111-111111111111')
    seed_feed(db, 'other-show')
    response = client.get(f'{BASE}/library', headers=device())
    assert_response_conforms('get', '/client/library', response)
    [show] = response.get_json()['shows']
    assert show['slug'] == 'followed-show' and show['showKey'] == '11111111-1111-4111-8111-111111111111'
    assert show['following'] is True and show['route'] == 'minuspod' and show['feedMode'] == 'standard'
    assert show['feedUrl'].endswith('/followed-show') and show['publisherFeedUrl'] == 'https://example.com/followed-show.xml'
    assert show['private'] is False and show['autoProcess'] is True and show['streaming'] is False


def test_a_direct_feed_has_no_feed_address_and_a_private_one_no_publisher_address(client, db, device):
    owner = db.first_profile_id()
    seed_feed(db, 'direct-show', direct=True, follow_for=owner, route='direct')
    pid = seed_feed(db, 'private-show', follow_for=owner)
    db.update_podcast('private-show', source_guid_status='private')
    assert pid
    shows = {s['slug']: s for s in client.get(f'{BASE}/library', headers=device()).get_json()['shows']}
    assert shows['direct-show']['feedUrl'] is None and shows['direct-show']['feedMode'] == 'direct'
    assert shows['direct-show']['route'] == 'direct' and shows['direct-show']['autoProcess'] is False
    assert shows['private-show']['private'] is True and shows['private-show']['publisherFeedUrl'] is None
    assert shows['private-show']['feedUrl']


def test_the_feed_address_carries_this_devices_own_key(client, db, device):
    db.set_setting('feed_auth_enabled', 'true', is_default=False)
    seed_feed(db, 'keyed-show', follow_for=db.first_profile_id())
    a = client.get(f'{BASE}/library', headers=device('phone-a')).get_json()['shows'][0]['feedUrl']
    b = client.get(f'{BASE}/library', headers=device('phone-b')).get_json()['shows'][0]['feedUrl']
    assert '?key=' in a and '?key=' in b and a != b


def test_a_long_or_control_character_address_is_not_passed_on(client, db, device):
    owner = db.first_profile_id()
    seed_feed(db, 'long-show', follow_for=owner)
    db.update_podcast('long-show', artwork_url='https://example.com/' + 'a' * 3000)
    [show] = client.get(f'{BASE}/library', headers=device()).get_json()['shows']
    assert show['artworkUrl'] is None and show['publisherFeedUrl'] == 'https://example.com/long-show.xml'
    db.update_podcast('long-show', artwork_url='https://example.com/a\x01.jpg')
    [show] = client.get(f'{BASE}/library', headers=device()).get_json()['shows']
    assert show['artworkUrl'] is None


def test_the_library_query_count_does_not_grow_with_the_number_of_shows(client, db, device):
    owner = db.first_profile_id()
    for n in range(2):
        seed_feed(db, f'few-{n}', follow_for=owner)
    headers = device()
    client.get(f'{BASE}/library', headers=headers)
    few = count_selects(db, lambda: client.get(f'{BASE}/library', headers=headers))
    for n in range(25):
        seed_feed(db, f'many-{n}', follow_for=owner)
    many = count_selects(db, lambda: client.get(f'{BASE}/library', headers=headers))
    assert len(client.get(f'{BASE}/library', headers=headers).get_json()['shows']) == 27
    assert many == few


def test_the_feed_route_reports_following_and_the_default_route(client, db, device):
    owner = db.first_profile_id()
    seed_feed(db, 'mine', follow_for=owner, route='direct')
    seed_feed(db, 'not-mine')
    seed_feed(db, 'not-mine-direct', direct=True)
    got = {slug: client.get(f'{BASE}/feeds/{slug}', headers=device()) for slug in ('mine', 'not-mine', 'not-mine-direct')}
    for response in got.values():
        assert_response_conforms('get', '/client/feeds/{slug}', response)
    assert [(got[s].get_json()['following'], got[s].get_json()['route']) for s in got] == [
        (True, 'direct'), (False, 'minuspod'), (False, 'direct')]
    missing = client.get(f'{BASE}/feeds/no-such', headers=device())
    assert missing.status_code == 404 and missing.get_json()['code'] == 'unknown_show'


# --- follow ---------------------------------------------------------------------

def test_following_an_existing_show_by_key_is_idempotent_and_defaults_to_minuspod(client, db, device, web):
    key = '22222222-2222-4222-8222-222222222222'
    seed_feed(db, 'known', guid=key)
    first = put_show(client, key, device())
    assert_response_conforms('put', SHOW_PATH, first)
    assert first.get_json()['route'] == 'minuspod' and first.get_json()['following'] is True
    assert put_show(client, key, device()).status_code == 200
    assert len(db.list_profile_follows(db.first_profile_id())) == 1
    assert web.fetched == []


def test_following_an_existing_direct_show_defaults_to_direct(client, db, device, web):
    key = '33333333-3333-4333-8333-333333333333'
    seed_feed(db, 'known-direct', guid=key, direct=True)
    assert put_show(client, key, device()).get_json()['route'] == 'direct'


def test_following_finds_an_existing_feed_by_its_address_when_the_key_is_unknown(client, db, device, web):
    seed_feed(db, 'by-address', url='https://example.com/by-address.xml')
    response = put_show(client, '44444444-4444-4444-8444-444444444444', device(), feedUrl='https://example.com/by-address.xml')
    assert response.status_code == 200 and response.get_json()['slug'] == 'by-address'
    assert web.fetched == []


def test_following_an_unknown_show_without_an_address_is_404(client, db, device, web):
    response = put_show(client, '55555555-5555-4555-8555-555555555555', device())
    assert response.status_code == 404 and response.get_json()['code'] == 'unknown_show'


def test_following_a_new_feed_fetches_it_once_and_adds_it_as_direct_with_the_servers_key(client, db, device, web):
    url = 'https://example.com/new.xml'
    web.feeds[url] = feed_xml('New Show')
    response = put_show(client, '66666666-6666-4666-8666-666666666666', device(), feedUrl=url)
    assert_response_conforms('put', SHOW_PATH, response)
    show = response.get_json()
    assert web.fetched == [url]
    assert show['showKey'] == derived_guid(url) != '66666666-6666-4666-8666-666666666666'
    assert show['feedMode'] == 'direct' and show['route'] == 'direct' and show['feedUrl'] is None
    assert show['slug'] == 'new-show' and show['following'] is True and 'routeRefused' not in show
    row = db.get_podcast_row('new-show')
    assert row['direct_enabled'] == 1 and row['source_guid_status'] == 'derived'
    assert [f['podcast_id'] for f in db.list_profile_follows(db.first_profile_id())] == [row['id']]
    assert new_feeds_used_today(db, db.first_profile_id()) == 1


def test_a_client_computed_key_equals_the_servers_for_a_declared_guid_and_for_none(client, db, device, web):
    guid = '77777777-7777-4777-8777-777777777777'
    seed_feed(db, 'admin-declared', guid=guid, url='https://example.com/declared.xml', follow_for=db.first_profile_id())
    plain = 'https://example.com/plain.xml'
    web.feeds[plain] = feed_xml('Plain')
    shows = {s['slug']: s for s in client.get(f'{BASE}/library', headers=device()).get_json()['shows']}
    assert shows['admin-declared']['showKey'] == guid
    assert put_show(client, derived_guid(plain), device(), feedUrl=plain).get_json()['showKey'] == derived_guid(plain)


def test_two_addresses_of_one_show_linked_by_a_redirect_end_as_one_feed(client, db, device, web):
    one, two = 'https://example.com/one.xml', 'https://mirror.example.org/two.xml'
    guid = '88888888-8888-4888-8888-888888888888'
    web.feeds[one] = feed_xml('Show', guid=guid)
    web.feeds[two] = feed_xml('Show', guid=guid)
    web.permanent[two] = one
    a = put_show(client, guid, device(), feedUrl=one).get_json()
    assert new_feeds_used_today(db, db.first_profile_id()) == 1
    b = put_show(client, '99999999-9999-4999-8999-999999999999', device(), feedUrl=two).get_json()
    assert a['slug'] == b['slug'] and b['showKey'] == derived_guid(one)
    assert db.get_connection().execute('SELECT COUNT(*) FROM podcasts').fetchone()[0] == 1
    assert new_feeds_used_today(db, db.first_profile_id()) == 1


def test_a_device_added_feed_keeps_the_key_of_its_own_address_whatever_it_redirects_to(client, db, device, web):
    old, new = 'https://example.com/old.xml', 'https://example.com/new-home.xml'
    web.feeds[old] = feed_xml('Moved')
    web.permanent[old] = new
    assert put_show(client, derived_guid(old), device(), feedUrl=old).get_json()['showKey'] == derived_guid(old)


def test_a_new_show_requested_through_minuspod_is_processed_even_with_auto_process_off(client, db, device, web):
    db.set_setting('auto_process_enabled', 'false')
    url = 'https://example.com/processed.xml'
    web.feeds[url] = feed_xml('Processed')
    show = put_show(client, derived_guid(url), device(), feedUrl=url, route='minuspod').get_json()
    assert show['route'] == 'minuspod' and show['feedMode'] == 'standard' and show['autoProcess'] is True
    assert show['feedUrl'] and 'routeRefused' not in show
    row = db.get_podcast_row('processed')
    assert row['auto_process_override'] == 'true' and not row['direct_enabled']
    db.set_setting('auto_process_enabled', 'true')


def test_a_new_show_requested_through_minuspod_stays_direct_when_the_setting_is_off(client, db, device, web):
    db.set_setting('client_device_can_add_show', 'false', is_default=False)
    url = 'https://example.com/refused.xml'
    web.feeds[url] = feed_xml('Refused')
    response = put_show(client, derived_guid(url), device(), feedUrl=url, route='minuspod')
    assert_response_conforms('put', SHOW_PATH, response)
    show = response.get_json()
    assert show['route'] == 'direct' and show['routeRefused'] is True and show['feedMode'] == 'direct'
    assert db.get_podcast_row('refused')['direct_enabled'] == 1


def test_a_bad_body_is_400(client, db, device, web):
    key = '12121212-1212-4121-8121-121212121212'
    assert put_show(client, key, device(), route='sideways', feedUrl='https://example.com/x.xml').status_code == 400
    assert put_show(client, key, device(), feedUrl=5).status_code == 400
    assert client.put(f'{BASE}/library/shows/{key}', data='[1]', content_type='application/json',
                      headers=device()).status_code == 400


# --- unfollow and route ----------------------------------------------------------

def test_unfollow_is_idempotent_and_leaves_the_feed(client, db, device):
    key = '13131313-1313-4131-8131-131313131313'
    pid = seed_feed(db, 'leaving', guid=key, follow_for=db.first_profile_id())
    db.update_podcast('leaving', direct_enabled=0)
    first = client.delete(f'{BASE}/library/shows/{key}', headers=device())
    again = client.delete(f'{BASE}/library/shows/{key}', headers=device())
    assert first.status_code == again.status_code == 204
    assert db.get_podcast_row('leaving')['id'] == pid and db.list_profile_follows(db.first_profile_id()) == []
    unknown = client.delete(f'{BASE}/library/shows/14141414-1414-4141-8141-141414141414', headers=device())
    assert unknown.status_code == 404 and unknown.get_json()['code'] == 'unknown_show'


def test_unfollowing_by_the_last_profile_retains_the_feed_and_its_mode(client, db, device):
    key = '15151515-1515-4151-8151-151515151515'
    seed_feed(db, 'retained', guid=key, follow_for=db.first_profile_id())
    db.update_podcast('retained', passthrough_enabled=1)
    assert client.delete(f'{BASE}/library/shows/{key}', headers=device()).status_code == 204
    row = db.get_podcast_row('retained')
    assert row is not None and row['passthrough_enabled'] == 1
    assert db.get_follower_counts([row['id']]) == {row['id']: 0}


def test_two_profiles_follow_one_feed_record(client, db, device, second):
    key = '16161616-1616-4161-8161-161616161616'
    seed_feed(db, 'shared', guid=key)
    assert put_show(client, key, device()).status_code == 200
    assert put_show(client, key, second, route='direct').status_code == 200
    assert db.get_connection().execute('SELECT COUNT(*) FROM podcasts').fetchone()[0] == 1
    assert client.get(f'{BASE}/library', headers=device()).get_json()['shows'][0]['route'] == 'minuspod'
    assert client.get(f'{BASE}/library', headers=second).get_json()['shows'][0]['route'] == 'direct'


def test_a_device_cannot_change_another_profiles_follow(client, db, device, second):
    key = '17171717-1717-4171-8171-171717171717'
    pid = seed_feed(db, 'private-to-owner', guid=key, follow_for=db.first_profile_id())
    assert client.delete(f'{BASE}/library/shows/{key}', headers=second).status_code == 204
    route = client.post(f'{BASE}/library/shows/{key}/route', json={'route': 'direct'}, headers=second)
    assert route.status_code == 404
    assert db.get_profile_follow(db.first_profile_id(), pid)['route'] == 'minuspod'
    assert client.get(f'{BASE}/library', headers=second).get_json()['shows'] == []


def test_setting_the_route_of_a_follow(client, db, device):
    key = '18181818-1818-4181-8181-181818181818'
    seed_feed(db, 'routed', guid=key, follow_for=db.first_profile_id())
    path = f'{BASE}/library/shows/{key}/route'
    direct = client.post(path, json={'route': 'direct'}, headers=device())
    assert_response_conforms('post', SHOW_PATH + '/route', direct)
    assert direct.get_json()['route'] == 'direct'
    back = client.post(path, json={'route': 'minuspod'}, headers=device())
    assert back.get_json()['route'] == 'minuspod' and 'routeRefused' not in back.get_json()
    assert client.post(path, json={'route': 'x'}, headers=device()).status_code == 400
    assert client.post(path, json={}, headers=device()).status_code == 400


def test_minuspod_on_a_direct_feed_starts_processing_and_keeps_history(client, db, device, web):
    key = '19191919-1919-4191-8191-191919191919'
    seed_feed(db, 'history', guid=key, direct=True, follow_for=db.first_profile_id(), route='direct')
    db.upsert_episode('history', 'aaaaaaaaaaa1', title='Old', original_url='https://example.com/old.mp3',
                      published_at='2026-01-01T00:00:00Z', status='discovered')
    db.set_setting('auto_process_enabled', 'false')
    show = client.post(f'{BASE}/library/shows/{key}/route', json={'route': 'minuspod'}, headers=device()).get_json()
    db.set_setting('auto_process_enabled', 'true')
    assert show['route'] == 'minuspod' and show['feedMode'] == 'standard' and show['autoProcess'] is True
    assert db.get_episode('history', 'aaaaaaaaaaa1')['title'] == 'Old'


def test_minuspod_on_a_direct_feed_is_refused_when_the_setting_is_off(client, db, device):
    db.set_setting('client_device_can_add_show', 'false', is_default=False)
    key = '20202020-2020-4202-8202-202020202020'
    seed_feed(db, 'stays-direct', guid=key, direct=True, follow_for=db.first_profile_id(), route='direct')
    show = client.post(f'{BASE}/library/shows/{key}/route', json={'route': 'minuspod'}, headers=device()).get_json()
    assert show['route'] == 'direct' and show['routeRefused'] is True and show['feedMode'] == 'direct'
    assert db.get_podcast_row('stays-direct')['direct_enabled'] == 1


# --- the daily allowance -----------------------------------------------------------

def test_the_daily_allowance_blocks_a_new_feed_before_any_fetch(client, db, device, web):
    db.set_setting('client_new_feeds_per_day', '1', is_default=False)
    urls = [f'https://example.com/cap-{n}.xml' for n in range(2)]
    for url in urls:
        web.feeds[url] = feed_xml(f'Cap {url[-5]}')
    assert put_show(client, derived_guid(urls[0]), device(), feedUrl=urls[0]).status_code == 200
    blocked = put_show(client, derived_guid(urls[1]), device(), feedUrl=urls[1])
    assert blocked.status_code == 429
    body = blocked.get_json()
    assert body['code'] == 'daily_request_limit' and isinstance(body['resetAt'], int) and 'Retry-After' in blocked.headers
    assert web.fetched == [urls[0]]
    assert db.get_connection().execute('SELECT COUNT(*) FROM podcasts').fetchone()[0] == 1


def test_a_show_the_server_has_never_counts_against_the_allowance(client, db, device, web):
    db.set_setting('client_new_feeds_per_day', '1', is_default=False)
    for n in range(3):
        seed_feed(db, f'have-{n}', guid=f'30303030-3030-4303-8303-30303030300{n}')
        assert put_show(client, f'30303030-3030-4303-8303-30303030300{n}', device()).status_code == 200
    assert new_feeds_used_today(db, db.first_profile_id()) == 0


def test_a_failed_fetch_gives_the_count_back(client, db, device, web):
    url = 'https://example.com/unreachable.xml'
    response = put_show(client, derived_guid(url), device(), feedUrl=url)
    assert response.status_code == 404 and response.get_json()['code'] == 'unknown_show'
    assert new_feeds_used_today(db, db.first_profile_id()) == 0


def test_concurrent_follows_of_new_feeds_never_pass_the_allowance(db, device, web):
    db.set_setting('client_new_feeds_per_day', '3', is_default=False)
    headers = device()
    urls = [f'https://example.com/race-{n}.xml' for n in range(8)]
    for n, url in enumerate(urls):
        web.feeds[url] = feed_xml(f'Race {n}')
    web.delay = 0.05
    statuses, barrier = [], threading.Barrier(8)

    def follow(url):
        barrier.wait()
        statuses.append(app.test_client().put(f'{BASE}/library/shows/{derived_guid(url)}', json={'feedUrl': url},
                                              headers=headers).status_code)

    threads = [threading.Thread(target=follow, args=(u,)) for u in urls]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    assert sorted(statuses) == [200] * 3 + [429] * 5
    assert db.get_connection().execute('SELECT COUNT(*) FROM podcasts').fetchone()[0] == 3
    assert new_feeds_used_today(db, db.first_profile_id()) == 3


# --- fetch safety --------------------------------------------------------------------

@pytest.mark.parametrize('url', [
    'http://127.0.0.1/feed.xml', 'http://169.254.169.254/latest/meta-data', 'http://10.0.0.5/feed.xml',
    'http://192.168.1.10/feed.xml', 'http://[::1]/feed.xml', 'ftp://8.8.4.4/feed.xml', 'file:///etc/passwd',
    'http://8.8.4.4:22/feed.xml', 'not a url'])
def test_an_internal_or_odd_address_is_refused_without_a_fetch(client, db, device, monkeypatch, url):
    fetched = []
    monkeypatch.setattr(rss_parser.RSSParser, 'fetch_feed_conditional', lambda *a, **k: fetched.append(a) or (None, None, None))
    response = put_show(client, '21212121-2121-4212-8212-212121212121', device(), feedUrl=url)
    assert response.status_code == 400
    assert fetched == [] and db.get_connection().execute('SELECT COUNT(*) FROM podcasts').fetchone()[0] == 0
    assert new_feeds_used_today(db, db.first_profile_id()) == 0
    text = response.get_data(as_text=True)
    assert '127.0.0.1' not in text and '169.254' not in text and '10.0.0.5' not in text and '192.168' not in text


def test_a_redirect_to_an_internal_address_is_refused_and_not_logged_with_the_address(client, db, device, monkeypatch, caplog):
    import requests
    import utils.safe_http as safe_http

    class Redirecting(requests.adapters.HTTPAdapter):
        def __init__(self, *args, **kwargs):
            super().__init__()

        def send(self, request, **kwargs):
            response = requests.Response()
            response.status_code = 302
            response.headers['Location'] = 'http://169.254.169.254/latest/meta-data'
            response.url = request.url
            response.request = request
            response.raw = SimpleNamespace(read=lambda *a, **k: b'', close=lambda: None, release_conn=lambda: None)
            return response

    monkeypatch.setattr(safe_http, 'PinnedHTTPAdapter', Redirecting)
    monkeypatch.setattr(feed_add, 'start_refresh', lambda slug: None)
    caplog.set_level(logging.DEBUG)
    response = put_show(client, '22222222-0000-4000-8000-222222222222', device(), feedUrl='http://8.8.4.4/redirect.xml')
    assert response.status_code == 400
    assert db.get_connection().execute('SELECT COUNT(*) FROM podcasts').fetchone()[0] == 0
    assert '169.254' not in response.get_data(as_text=True) + caplog.text


def test_errors_and_logs_carry_no_token_key_or_internal_address(client, db, device, monkeypatch, caplog):
    headers = device()
    token = headers['Authorization'].split()[1]

    def boom(self, url, *args, **kwargs):
        raise RuntimeError(f'failed for {url} with {token} at 10.1.2.3')

    monkeypatch.setattr(rss_parser.RSSParser, 'fetch_feed_conditional', boom)
    monkeypatch.setattr(feed_add, 'validate_feed_source_url', lambda url, podcast=None: url)
    caplog.set_level(logging.DEBUG)
    url = 'https://example.com/secret.xml?key=feedkey123456'
    response = put_show(client, derived_guid(url), headers, feedUrl=url)
    match = client.post(f'{BASE}/library/match', json={'shows': [{'feedUrl': url}]}, headers=headers)
    [item] = match.get_json()['results']
    # The match answer echoes the address the device itself sent; nothing else of the request may appear.
    everything = response.get_data(as_text=True) + item['error'] + caplog.text
    assert token not in everything and 'feedkey123456' not in everything and '10.1.2.3' not in everything


# --- match -------------------------------------------------------------------------

def test_a_match_follows_existing_feeds_and_adds_unknown_ones_as_direct(client, db, device, web):
    key = '23232323-2323-4232-8232-232323232323'
    seed_feed(db, 'has-it', guid=key, url='https://example.com/has-it.xml')
    seed_feed(db, 'by-url', url='https://example.com/by-url.xml')
    unknown = 'https://example.com/unknown.xml'
    web.feeds[unknown] = feed_xml('Unknown Show')
    response = client.post(f'{BASE}/library/match', headers=device(), json={'shows': [
        {'showKey': key, 'feedUrl': 'https://example.com/has-it.xml'},
        {'feedUrl': 'https://example.com/by-url.xml'},
        {'showKey': 'cccccccc-cccc-4ccc-8ccc-cccccccccccc', 'feedUrl': unknown},
        {'feedUrl': 'https://example.com/dead.xml', 'showKey': 'dddddddd-dddd-4ddd-8ddd-dddddddddddd'},
        {'nothing': True}, 'text']})
    assert_response_conforms('post', '/client/library/match', response)
    results = response.get_json()['results']
    assert [r['result'] for r in results] == ['followed_existing', 'followed_existing', 'added_direct', 'failed', 'failed', 'failed']
    assert results[0]['show']['slug'] == 'has-it' and results[0]['clientShowKey'] == key
    assert results[2]['show']['feedMode'] == 'direct' and results[2]['show']['showKey'] == derived_guid(unknown)
    assert results[2]['clientShowKey'] == 'cccccccc-cccc-4ccc-8ccc-cccccccccccc'
    assert results[3]['error'] == 'unreachable' and results[4]['error'] == 'invalid_url' and 'show' not in results[3]
    assert web.fetched == [unknown, 'https://example.com/dead.xml']
    assert {s['slug'] for s in client.get(f'{BASE}/library', headers=device()).get_json()['shows']} == {
        'has-it', 'by-url', 'unknown-show'}


def test_a_match_of_an_already_followed_show_keeps_its_route(client, db, device, web):
    key = '24242424-2424-4242-8242-242424242424'
    seed_feed(db, 'kept', guid=key, follow_for=db.first_profile_id(), route='direct')
    results = client.post(f'{BASE}/library/match', headers=device(),
                          json={'shows': [{'showKey': key, 'feedUrl': 'https://example.com/kept.xml'}]}).get_json()['results']
    assert results[0]['result'] == 'followed_existing' and results[0]['show']['route'] == 'direct'


def test_a_match_over_the_limit_is_400_and_an_empty_one_is_fine(client, db, device, web):
    assert client.post(f'{BASE}/library/match', json={'shows': [{'feedUrl': 'https://x.example.com/a'}] * 501},
                       headers=device()).status_code == 400
    assert client.post(f'{BASE}/library/match', json={}, headers=device()).status_code == 400
    assert client.post(f'{BASE}/library/match', json={'shows': []}, headers=device()).get_json() == {'results': []}


def test_two_addresses_of_one_show_in_a_match_end_as_one_feed(client, db, device, web):
    one, two = 'https://example.com/m1.xml', 'https://mirror.example.org/m2.xml'
    guid = '25252525-2525-4252-8252-252525252525'
    web.feeds[one] = feed_xml('Twin', guid=guid)
    web.feeds[two] = feed_xml('Twin', guid=guid)
    web.permanent[two] = one
    results = client.post(f'{BASE}/library/match', headers=device(),
                          json={'shows': [{'feedUrl': one}, {'feedUrl': two}]}).get_json()['results']
    assert [r['result'] for r in results] == ['added_direct', 'followed_existing']
    assert results[0]['show']['slug'] == results[1]['show']['slug']
    assert db.get_connection().execute('SELECT COUNT(*) FROM podcasts').fetchone()[0] == 1


def test_new_feeds_of_a_match_use_the_allowance_first_and_then_count_against_the_day(client, db, device, web):
    db.set_setting('client_new_feeds_per_day', '1', is_default=False)
    db.get_connection().execute('UPDATE profiles SET match_allowance_remaining = 3')
    db.get_connection().commit()
    urls = [f'https://example.com/first-{n}.xml' for n in range(5)]
    for n, url in enumerate(urls):
        web.feeds[url] = feed_xml(f'First {n}')
    first = client.post(f'{BASE}/library/match', headers=device(),
                        json={'shows': [{'feedUrl': u} for u in urls[:3]]}).get_json()['results']
    assert [r['result'] for r in first] == ['added_direct'] * 3
    assert new_feeds_used_today(db, db.first_profile_id()) == 0
    later = client.post(f'{BASE}/library/match', headers=device(),
                        json={'shows': [{'feedUrl': u} for u in urls[3:]]}).get_json()['results']
    assert [r['result'] for r in later] == ['added_direct', 'failed']
    assert later[1]['error'] == 'daily_limit'
    assert urls[4] not in web.fetched
    assert new_feeds_used_today(db, db.first_profile_id()) == 1


def test_a_match_of_500_unreachable_hosts_finishes_within_the_ceiling(client, db, device, web, monkeypatch):
    monkeypatch.setattr(feed_add, 'MATCH_CEILING_SECONDS', 1.5)
    monkeypatch.setattr(feed_add, 'MATCH_ITEM_SECONDS', 1.0)
    web.delay = 0.1
    shows = [{'feedUrl': f'https://host-{n}.example.com/feed.xml'} for n in range(500)]
    started = time.monotonic()
    response = client.post(f'{BASE}/library/match', json={'shows': shows}, headers=device())
    elapsed = time.monotonic() - started
    assert response.status_code == 200 and elapsed < 5
    results = response.get_json()['results']
    assert len(results) == 500 and {r['result'] for r in results} == {'failed'}
    assert {r['error'] for r in results} <= {'unreachable', 'timeout'} and 'timeout' in {r['error'] for r in results}
    assert [r['feedUrl'] for r in results] == [s['feedUrl'] for s in shows]


def test_stalled_fetches_never_exceed_the_bound_and_every_slot_is_free_soon_after_the_ceiling(monkeypatch):
    running, peak, started = [0], [0], []
    lock = threading.Lock()

    def stalling_fetch(parser, url, deadline_seconds=None):
        with lock:
            started.append(url)
            running[0] += 1
            peak[0] = max(peak[0], running[0])
        time.sleep(min(5.0, deadline_seconds))
        with lock:
            running[0] -= 1
        raise feed_add.FeedAddError(feed_add.TIMEOUT)

    monkeypatch.setattr(feed_add, 'fetch_feed', stalling_fetch)
    monkeypatch.setattr(feed_add, 'check_feed_url', lambda url: url)
    monkeypatch.setattr(feed_add, 'MATCH_ITEM_SECONDS', 0.2)
    monkeypatch.setattr(feed_add, 'MATCH_CEILING_SECONDS', 0.5)
    outcomes = []

    def match(tag):
        with app.app_context():
            outcomes.append(feed_add.fetch_many(None, [f'https://{tag}-{n}.example.com/f.xml' for n in range(20)], ord(tag)))

    threads = [threading.Thread(target=match, args=(t,)) for t in ('a', 'b', 'c')]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    assert len(outcomes) == 3 and peak[0] <= feed_add.MATCH_WORKERS
    assert all(isinstance(r, feed_add.FeedAddError) and r.category == 'timeout' for o in outcomes for r in o.values())
    time.sleep(feed_add.MATCH_ITEM_SECONDS + 0.1)
    assert feed_add._match_slots._value == feed_add.MATCH_WORKERS and running[0] == 0
    seen = len(started)
    time.sleep(0.5)
    assert len(started) == seen


def _post_match(headers, urls):
    return app.test_client().post(f'{BASE}/library/match', headers=headers, json={'shows': [{'feedUrl': u} for u in urls]})


def test_a_second_concurrent_match_of_one_profile_is_429_and_another_profile_is_not_held_up(client, db, device, second, web):
    web.delay, web.slow_only = 1.0, 'slow-'
    slow = [f'https://slow-{n}.example.com/f.xml' for n in range(12)]
    fast = [f'https://fast-{n}.example.com/f.xml' for n in range(2)]
    for url in fast:
        web.feeds[url] = feed_xml('Fast')
    holder = threading.Thread(target=_post_match, args=(device(), slow))
    holder.start()
    deadline = time.monotonic() + 5
    while not web.fetched and time.monotonic() < deadline:
        time.sleep(0.02)
    again = _post_match(device(), slow[:1])
    assert again.status_code == 429 and again.headers['Retry-After'] and again.get_json()['retryAfterSeconds'] >= 1
    started = time.monotonic()
    other = _post_match(second, fast)
    assert time.monotonic() - started < 0.9
    assert [r['result'] for r in other.get_json()['results']] == ['added_direct', 'added_direct']
    holder.join(30)
    assert feed_add._match_slots._value == feed_add.MATCH_WORKERS
    assert _post_match(device(), slow[:1]).status_code == 200


def test_every_match_slot_is_free_once_the_abandoned_fetches_have_really_ended(client, db, device, web, monkeypatch):
    monkeypatch.setattr(feed_add, 'MATCH_CEILING_SECONDS', 0.4)
    monkeypatch.setattr(feed_add, 'MATCH_ITEM_SECONDS', 0.3)
    web.delay = 1.5
    response = _post_match(device(), [f'https://stuck-{n}.example.com/f.xml' for n in range(10)])
    assert response.status_code == 200
    time.sleep(web.delay + 0.3)
    assert feed_add._match_slots._value == feed_add.MATCH_WORKERS


def test_a_plain_follow_is_not_starved_by_matches(client, db, device, web):
    for _ in range(feed_add.MATCH_WORKERS):
        assert feed_add._match_slots.acquire(blocking=False)
    try:
        url = 'https://follow.example.com/f.xml'
        web.feeds[url] = feed_xml('Followed')
        assert put_show(client, derived_guid(url), device(), feedUrl=url).status_code == 200
    finally:
        for _ in range(feed_add.MATCH_WORKERS):
            feed_add._match_slots.release()


def test_a_stalled_address_check_answers_timeout_at_the_deadline_and_frees_its_slot_when_it_ends(monkeypatch):
    monkeypatch.setattr(feed_add, 'MATCH_ITEM_SECONDS', 0.3)
    monkeypatch.setattr(feed_add, 'MATCH_CEILING_SECONDS', 0.6)
    monkeypatch.setattr(feed_add, 'check_feed_url', lambda url: time.sleep(1) or url)
    fetched = []
    monkeypatch.setattr(feed_add, 'fetch_feed', lambda parser, url, deadline_seconds=None: fetched.append(url))
    started = time.monotonic()
    with app.app_context():
        results = feed_add.fetch_many(None, [f'https://stall-{n}.example.com/f.xml' for n in range(6)], 1)
    assert time.monotonic() - started < feed_add.MATCH_CEILING_SECONDS + feed_add.MATCH_ITEM_SECONDS
    assert {r.category for r in results.values()} == {'timeout'} and fetched == []
    time.sleep(1.2)
    assert feed_add._match_slots._value == feed_add.MATCH_WORKERS


def test_a_second_match_of_a_profile_is_refused_until_the_first_matchs_workers_have_ended(client, db, device, web, monkeypatch):
    monkeypatch.setattr(feed_add, 'MATCH_ITEM_SECONDS', 0.2)
    monkeypatch.setattr(feed_add, 'MATCH_CEILING_SECONDS', 0.3)
    web.delay = 1.0
    url = 'https://late.example.com/f.xml'
    web.feeds[url] = feed_xml('Late')
    results = []
    holder = threading.Thread(target=lambda: results.append(_post_match(device(), [url])))
    holder.start()
    deadline = time.monotonic() + 5
    while not web.fetched and time.monotonic() < deadline:
        time.sleep(0.02)
    time.sleep(0.1)
    assert _post_match(device(), [url]).status_code == 429
    holder.join(10)
    time.sleep(1.0)
    assert results[0].status_code == 200
    web.delay = 0.0
    assert _post_match(device(), [url]).status_code == 200


def test_the_worker_wait_is_bounded_and_the_lease_outlasts_it_and_is_released_when_workers_end(client, db, device, web, monkeypatch):
    monkeypatch.setattr(feed_add, 'MATCH_ITEM_SECONDS', 0.4)
    monkeypatch.setattr(feed_add, 'MATCH_CEILING_SECONDS', 0.6)
    assert feed_add.match_lease_seconds() > feed_add.MATCH_CEILING_SECONDS + feed_add.MATCH_ITEM_SECONDS + 1 - 1e-9
    seen = []
    real = type(db).claim_match_lease
    monkeypatch.setattr(type(db), 'claim_match_lease', lambda self, pid, seconds: seen.append(seconds) or real(self, pid, seconds))
    monkeypatch.setattr(feed_add, 'check_feed_url', lambda url: time.sleep(1.5) or url)
    started = time.monotonic()
    response = _post_match(device(), [f'https://bound-{n}.example.com/f.xml' for n in range(4)])
    assert response.status_code == 200 and time.monotonic() - started < feed_add.MATCH_CEILING_SECONDS + feed_add.MATCH_ITEM_SECONDS + 1
    assert seen and seen[0] >= feed_add.MATCH_CEILING_SECONDS + feed_add.MATCH_ITEM_SECONDS + 1
    owner = db.first_profile_id()
    assert db.get_connection().execute("SELECT match_lease_until FROM profiles WHERE id = ?", (owner,)).fetchone()[0] is None
    time.sleep(1.7)


def test_a_stalled_lookup_keeps_its_slots_until_it_really_ends_and_one_profile_never_exceeds_its_bound(monkeypatch):
    monkeypatch.setattr(feed_add, 'MATCH_ITEM_SECONDS', 0.2)
    monkeypatch.setattr(feed_add, 'MATCH_CEILING_SECONDS', 0.3)
    running, peak, lock = [0], [0], threading.Lock()

    def lookup(url):
        with lock:
            running[0] += 1
            peak[0] = max(peak[0], running[0])
        time.sleep(1.0)
        with lock:
            running[0] -= 1
        raise feed_add.FeedAddError(feed_add.TIMEOUT)

    monkeypatch.setattr(feed_add, 'check_feed_url', lookup)
    with app.app_context():
        first = feed_add.fetch_many(None, [f'https://a-{n}.example.com/f.xml' for n in range(6)], 99)
        second = feed_add.fetch_many(None, [f'https://b-{n}.example.com/f.xml' for n in range(6)], 99)
    assert {r.category for r in (*first.values(), *second.values())} == {'timeout'}
    assert peak[0] <= feed_add.MATCH_PROFILE_SLOTS
    time.sleep(1.2)
    assert running[0] == 0 and feed_add._match_slots._value == feed_add.MATCH_WORKERS


def _allowance(db, profile_id):
    return db.get_connection().execute(
        "SELECT match_allowance_remaining FROM profiles WHERE id = ?", (profile_id,)).fetchone()[0]


def test_incomplete_matches_refund_only_feeds_that_were_not_created(client, db, device, web, monkeypatch):
    owner = db.first_profile_id()
    urls = [f'https://draw-{n}.example.com/f.xml' for n in range(8)]
    for url in urls:
        web.feeds[url] = feed_xml('Draw')
    web.delay = 0.3
    monkeypatch.setattr(feed_add, 'MATCH_CEILING_SECONDS', 0.2)
    monkeypatch.setattr(feed_add, 'MATCH_PROFILE_SLOTS', 1)
    starved = _post_match(device(), urls).get_json()['results']
    created = db.get_connection().execute('SELECT COUNT(*) FROM podcasts').fetchone()[0]
    assert 'timeout' in {r.get('error') for r in starved} and created < 8
    assert _allowance(db, owner) == 500 - created and new_feeds_used_today(db, owner) == 0
    time.sleep(0.6)


def test_600_new_shows_over_several_matches_take_500_from_the_allowance_and_the_rest_from_the_daily_limit(client, db, device, web):
    owner = db.first_profile_id()
    urls = [f'https://bulk-{n}.example.com/f.xml' for n in range(600)]
    for n, url in enumerate(urls):
        web.feeds[url] = feed_xml(f'Bulk {n}')
    first = _post_match(device(), urls[:300]).get_json()['results']
    second = _post_match(device(), urls[300:]).get_json()['results']
    kinds = [r['result'] for r in second]
    assert {r['result'] for r in first} == {'added_direct'}
    assert kinds.count('added_direct') == 250 and kinds.count('failed') == 50
    assert {r['error'] for r in second if r['result'] == 'failed'} == {'daily_limit'}
    assert _allowance(db, owner) == 0 and new_feeds_used_today(db, owner) == 50


def test_a_show_the_server_has_never_draws_from_the_allowance(client, db, device, web):
    owner = db.first_profile_id()
    seed_feed(db, 'have-it', url='https://have.example.com/f.xml')
    results = _post_match(device(), ['https://have.example.com/f.xml']).get_json()['results']
    assert results[0]['result'] == 'followed_existing'
    assert _allowance(db, owner) == 500 and new_feeds_used_today(db, owner) == 0


# --- events ---------------------------------------------------------------------------

def _event_types(client, headers, since):
    return [e['type'] for e in client.get(f'{BASE}/events', query_string={'since': since}, headers=headers).get_json()['events']]


def test_library_changed_is_sent_to_the_profile_on_follow_and_unfollow_only_once_each(client, db, device, second):
    key = '26262626-2626-4262-8262-262626262626'
    seed_feed(db, 'evented', guid=key)
    cursor = client.get(f'{BASE}/events', headers=device()).get_json()['cursor']
    other_cursor = client.get(f'{BASE}/events', headers=second).get_json()['cursor']
    put_show(client, key, device())
    put_show(client, key, device())
    assert _event_types(client, device(), cursor) == ['library_changed']
    assert _event_types(client, second, other_cursor) == []
    cursor = client.get(f'{BASE}/events', headers=device()).get_json()['cursor']
    client.post(f'{BASE}/library/shows/{key}/route', json={'route': 'direct'}, headers=device())
    assert _event_types(client, device(), cursor) == []
    client.delete(f'{BASE}/library/shows/{key}', headers=device())
    client.delete(f'{BASE}/library/shows/{key}', headers=device())
    assert _event_types(client, device(), cursor) == ['library_changed']


def test_episode_events_are_not_limited_to_followed_shows(client, db, device):
    pid = seed_feed(db, 'unfollowed-events')
    cursor = client.get(f'{BASE}/events', headers=device()).get_json()['cursor']
    db.upsert_episode('unfollowed-events', 'aaaaaaaaaaa1', title='E', original_url='https://example.com/e.mp3',
                      published_at='2026-01-01T00:00:00Z', status='discovered')
    db.record_episode_ready('unfollowed-events', 'aaaaaaaaaaa1', [], podcast_id=pid)
    assert _event_types(client, device(), cursor) == ['episode_ready']


# --- capabilities ----------------------------------------------------------------------

def test_capabilities_turn_on_direct_feeds_and_follow_the_device_setting(client, db, device):
    features = client.get(f'{BASE}/capabilities', headers=device()).get_json()['features']
    assert features['directFeeds'] is True and features['deviceCanAddProcessedShow'] is True
    db.set_setting('client_device_can_add_show', 'false', is_default=False)
    assert client.get(f'{BASE}/capabilities', headers=device()).get_json()['features']['deviceCanAddProcessedShow'] is False


# --- latest -----------------------------------------------------------------------------

def _episodes(db, slug, count, published='2026-03-01T00:00:00Z'):
    for n in range(count):
        db.upsert_episode(slug, f'{slug[0]}{n:011x}', title=f'{slug} {n}', original_url=f'https://example.com/{slug}/{n}.mp3',
                          published_at=published, status='discovered')


def test_latest_pages_across_followed_shows_with_equal_timestamps(client, db, device):
    owner = db.first_profile_id()
    seed_feed(db, 'alpha', follow_for=owner)
    seed_feed(db, 'bravo', follow_for=owner)
    seed_feed(db, 'charlie')
    _episodes(db, 'alpha', 4)
    _episodes(db, 'bravo', 4)
    _episodes(db, 'charlie', 3)
    db.upsert_episode('alpha', 'a0000000000f', title='Newest', original_url='https://example.com/n.mp3',
                      published_at='2026-04-01T00:00:00Z', status='discovered')
    seen, cursor, pages = [], None, 0
    while True:
        query = {'limit': 3, **({'cursor': cursor} if cursor else {})}
        response = client.get(f'{BASE}/library/latest', query_string=query, headers=device())
        assert_response_conforms('get', '/client/library/latest', response)
        body = response.get_json()
        seen += [(e['slug'], e['episodeId']) for e in body['episodes']]
        pages += 1
        cursor = body['nextCursor']
        if not cursor:
            break
    assert pages == 3 and len(seen) == len(set(seen)) == 9
    assert seen[0] == ('alpha', 'a0000000000f') and all(slug != 'charlie' for slug, _ in seen)
    assert all('playback' in e for e in body['episodes'])


def test_latest_rejects_a_bad_limit_and_cursor_and_is_empty_without_follows(client, db, device):
    assert client.get(f'{BASE}/library/latest', headers=device()).get_json() == {'episodes': [], 'nextCursor': None}
    assert client.get(f'{BASE}/library/latest?limit=0', headers=device()).status_code == 400
    assert client.get(f'{BASE}/library/latest?limit=201', headers=device()).status_code == 400
    assert client.get(f'{BASE}/library/latest?cursor=nope', headers=device()).status_code == 400


def test_latest_query_count_does_not_grow_with_the_page(client, db, device):
    owner = db.first_profile_id()
    seed_feed(db, 'counted', follow_for=owner)
    headers = device()
    _episodes(db, 'counted', 2)
    client.get(f'{BASE}/library/latest', headers=headers)
    few = count_selects(db, lambda: client.get(f'{BASE}/library/latest?limit=2', headers=headers))
    _episodes(db, 'counted', 40)
    many = count_selects(db, lambda: client.get(f'{BASE}/library/latest?limit=40', headers=headers))
    assert many == few


# --- resolve -----------------------------------------------------------------------------

def _resolve(client, headers, references):
    return client.post(f'{BASE}/resolve', json={'references': references}, headers=headers)


def test_resolve_finds_episodes_by_each_kind_of_reference(client, db, device, web):
    guid = '27272727-2727-4272-8272-272727272727'
    seed_feed(db, 'resolved', guid=guid, url='https://example.com/resolved.xml')
    parser = rss_parser.RSSParser()
    by_guid = parser.generate_episode_id('https://cdn.example.com/a.mp3', 'item-guid-1')
    by_enclosure = parser.generate_episode_id('https://cdn.example.com/b.mp3')
    for episode_id, url in ((by_guid, 'https://cdn.example.com/a.mp3'), (by_enclosure, 'https://cdn.example.com/b.mp3'),
                            ('bbbbbbbbbbbb', 'https://cdn.example.com/c.mp3')):
        db.upsert_episode('resolved', episode_id, title=episode_id, original_url=url,
                          published_at='2026-01-01T00:00:00Z', status='discovered')
    feed = 'https://example.com/resolved.xml'
    refs = [{'feedUrl': feed, 'itemGuid': 'item-guid-1'}, {'feedUrl': feed, 'enclosureUrl': 'https://cdn.example.com/b.mp3'},
            {'podcastGuid': guid, 'itemGuid': 'item-guid-1'}, {'podcastGuid': guid.upper(), 'enclosureUrl': 'https://cdn.example.com/b.mp3'},
            {'feedUrl': feed, 'itemGuid': 'changed-guid', 'enclosureUrl': 'https://cdn.example.com/c.mp3'},
            {'feedUrl': derived_guid(feed) and 'https://example.com/other.xml', 'itemGuid': 'item-guid-1'},
            {'feedUrl': feed, 'itemGuid': 'no-such-item'}, {'feedUrl': feed}, {'itemGuid': 'x'}, 'junk', {}]
    response = _resolve(client, device(), refs)
    assert_response_conforms('post', '/client/resolve', response)
    results = response.get_json()['results']
    assert [r['found'] for r in results] == [True, True, True, True, True, False, False, False, False, False, False]
    assert [results[i]['episode']['episodeId'] for i in range(5)] == [by_guid, by_enclosure, by_guid, by_enclosure, 'bbbbbbbbbbbb']
    episode = results[0]['episode']
    assert episode['showKey'] == guid and episode['slug'] == 'resolved' and episode['playback']['state'] == 'not_requested'
    assert web.fetched == []


def test_resolve_finds_a_feed_without_a_declared_guid_by_its_derived_key(client, db, device):
    seed_feed(db, 'derived', url='https://example.com/derived.xml')
    eid = rss_parser.RSSParser().generate_episode_id('https://cdn.example.com/d.mp3', 'g-d')
    db.upsert_episode('derived', eid, title='D', original_url='https://cdn.example.com/d.mp3',
                      published_at='2026-01-01T00:00:00Z', status='discovered')
    results = _resolve(client, device(), [{'podcastGuid': derived_guid('https://example.com/derived.xml'), 'itemGuid': 'g-d'},
                                          {'feedUrl': 'https://example.com/derived.xml', 'itemGuid': 'g-d'}]).get_json()['results']
    assert [r['found'] for r in results] == [True, True]


def test_resolve_reports_the_playback_state_of_a_direct_feed(client, db, device):
    seed_feed(db, 'resolved-direct', direct=True, url='https://example.com/rd.xml')
    eid = rss_parser.RSSParser().generate_episode_id('https://cdn.example.com/rd.mp3', 'g-rd')
    db.upsert_episode('resolved-direct', eid, title='RD', original_url='https://cdn.example.com/rd.mp3',
                      published_at='2026-01-01T00:00:00Z', status='discovered')
    [result] = _resolve(client, device(), [{'feedUrl': 'https://example.com/rd.xml', 'itemGuid': 'g-rd'}]).get_json()['results']
    assert result['episode']['playback']['state'] == 'direct'


def test_resolve_limits_and_query_count(client, db, device):
    headers = device()
    assert _resolve(client, headers, []).get_json() == {'results': []}
    assert _resolve(client, headers, [{}] * 501).status_code == 400
    assert client.post(f'{BASE}/resolve', json={'references': 'x'}, headers=headers).status_code == 400
    owner_feeds = []
    for n in range(12):
        slug = f'rq-{n}'
        seed_feed(db, slug, url=f'https://example.com/{slug}.xml')
        eid = rss_parser.RSSParser().generate_episode_id(f'https://cdn.example.com/{slug}.mp3', f'g-{n}')
        db.upsert_episode(slug, eid, title=slug, original_url=f'https://cdn.example.com/{slug}.mp3',
                          published_at='2026-01-01T00:00:00Z', status='discovered')
        owner_feeds.append({'feedUrl': f'https://example.com/{slug}.xml', 'itemGuid': f'g-{n}'})
    _resolve(client, headers, owner_feeds[:1])
    few = count_selects(db, lambda: _resolve(client, headers, owner_feeds[:2]))
    many = count_selects(db, lambda: _resolve(client, headers, owner_feeds))
    assert many == few
    assert all(r['found'] for r in _resolve(client, headers, owner_feeds).get_json()['results'])


# --- trust of an address a device supplies ---------------------------------------------------

PRIVATE_URL = 'http://10.0.0.5/feed.xml'


@pytest.fixture
def operator_allows_private_hosts(monkeypatch):
    monkeypatch.setenv('MINUSPOD_ALLOW_PRIVATE_FEED_HOSTS', 'true')


def test_a_device_gets_the_public_tier_while_the_admin_add_keeps_the_operators(client, db, device, monkeypatch,
                                                                              operator_allows_private_hosts):
    fetched = []
    monkeypatch.setattr(rss_parser.RSSParser, 'fetch_feed_conditional', lambda *a, **k: fetched.append(a) or (None, None, None))
    assert feed_trust() is URLTrust.OPERATOR_CONFIGURED and validate_feed_source_url(PRIVATE_URL) == PRIVATE_URL
    assert feed_trust({'device_added': 0}) is URLTrust.OPERATOR_CONFIGURED
    assert feed_trust(DEVICE_ADDED_FEED) is URLTrust.FEED_CONTENT
    with patch('socket.create_connection') as connect:
        put = put_show(client, '31313131-3131-4313-8313-313131313131', device(), feedUrl=PRIVATE_URL)
        match = client.post(f'{BASE}/library/match', json={'shows': [{'feedUrl': PRIVATE_URL}]}, headers=device())
    assert put.status_code == 400
    assert match.get_json()['results'][0]['error'] == 'blocked_address'
    assert fetched == [] and not connect.called
    assert db.get_connection().execute('SELECT COUNT(*) FROM podcasts').fetchone()[0] == 0


def test_the_fetch_of_a_device_feed_is_made_under_the_public_tier(client, db, device, monkeypatch,
                                                                  operator_allows_private_hosts):
    seen = []

    def spy(self, url, *a, podcast=None, **k):
        seen.append(feed_trust(podcast))
        return None, None, None

    monkeypatch.setattr(rss_parser.RSSParser, 'fetch_feed_conditional', spy)
    monkeypatch.setattr(feed_add, 'validate_feed_source_url', lambda url, podcast=None: url)
    put_show(client, '32323232-3232-4323-8323-323232323232', device(), feedUrl='https://example.com/x.xml')
    assert seen == [URLTrust.FEED_CONTENT]


# --- every later fetch of a device-added feed keeps the public tier --------------------------------------------

LATE = 'http://late.example.test/feed.xml'


@pytest.fixture
def late_private(monkeypatch, operator_allows_private_hosts):
    """A host that resolves to a private address, with the operator's private-host allowance on."""
    import socket
    import utils.url as url_mod
    monkeypatch.setattr(url_mod, '_resolve_with_retry',
                        lambda host, port, **k: [(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('10.0.0.5', port or 80))])
    sent = []
    monkeypatch.setattr('requests.adapters.HTTPAdapter.send', lambda self, request, **k: sent.append(request.url))
    return sent


def _seed_late(db, slug, *, device_added):
    seed_feed(db, slug, url=LATE)
    db.update_podcast(slug, device_added=int(device_added))


def _refresh_failure(db, slug):
    row = db.get_podcast_row(slug)
    return row['last_refresh_error_kind'], bool(row['last_refresh_error'])


def test_a_device_added_feed_on_a_host_that_later_resolves_private_is_refused_on_single_refresh(db, late_private):
    _seed_late(db, 'late-device', device_added=True)
    outcome = feeds_mod.refresh_rss_feed('late-device', LATE, force=True)
    assert not outcome.success and late_private == []
    assert _refresh_failure(db, 'late-device')[1] is True


def test_a_device_added_feed_is_refused_on_the_scheduled_refresh_and_an_administrators_is_not(db, late_private):
    _seed_late(db, 'late-device', device_added=True)
    _seed_late(db, 'late-admin', device_added=False)
    db.update_podcast('late-device', next_refresh_at='2001-01-01T00:00:00Z')
    feeds_mod._run_refresh_batch(False, slugs=['late-device'], label='test')
    assert late_private == [] and _refresh_failure(db, 'late-device')[1] is True
    feeds_mod.refresh_rss_feed('late-admin', LATE, force=True)
    assert late_private and late_private[0].startswith('http://late.example.test')


def test_a_device_added_feed_that_redirects_to_a_private_host_is_refused_on_refresh(db, monkeypatch,
                                                                                    operator_allows_private_hosts):
    import requests
    sent = []

    def send(self, request, **kwargs):
        sent.append(request.url)
        response = requests.Response()
        response.request, response.url = request, request.url
        if request.url.startswith('http://8.8.4.4'):
            response.status_code = 302
            response.headers['Location'] = 'http://10.0.0.5/private.xml'
        else:
            response.status_code = 404
        response.raw = SimpleNamespace(read=lambda *a, **k: b'', close=lambda: None, release_conn=lambda: None)
        return response

    monkeypatch.setattr('requests.adapters.HTTPAdapter.send', send)
    seed_feed(db, 'hop-device', url='http://8.8.4.4/feed.xml')
    seed_feed(db, 'hop-admin', url='http://8.8.4.4/other.xml')
    db.update_podcast('hop-device', device_added=1)
    assert not feeds_mod.refresh_rss_feed('hop-device', 'http://8.8.4.4/feed.xml', force=True).success
    assert sent == ['http://8.8.4.4/feed.xml']
    sent.clear()
    feeds_mod.refresh_rss_feed('hop-admin', 'http://8.8.4.4/other.xml', force=True)
    assert 'http://10.0.0.5/private.xml' in sent


def test_the_on_demand_fetch_and_the_direct_audio_redirect_use_the_public_tier_for_a_device_added_feed(db, late_private):
    _seed_late(db, 'late-direct', device_added=True)
    row = db.get_podcast_row('late-direct')
    with pytest.raises(Exception, match='.'):
        validate_feed_source_url('http://late.example.test/a.mp3', row)
    validate_feed_source_url('http://late.example.test/a.mp3', {**row, 'device_added': 0})


def test_an_administrator_edit_of_the_address_lifts_the_public_tier(db, monkeypatch, late_private):
    import api.feeds as feeds_api
    _seed_late(db, 'late-edit', device_added=True)
    db.set_setting('app_password', '')
    monkeypatch.setattr(feeds_api, '_validate_source_url', lambda value, podcast=None: (value, None))
    with patch.object(feeds_mod, 'refresh_rss_feed', return_value=None):
        response = app.test_client().patch('/api/v1/feeds/late-edit', json={'sourceUrl': 'http://late.example.test/new.xml'})
    assert response.status_code == 200
    row = db.get_podcast_row('late-edit')
    assert row['device_added'] == 0 and feed_trust(row) is URLTrust.OPERATOR_CONFIGURED


# --- the 429 over the allowance ------------------------------------------------------------------

def test_the_429_has_the_exact_message_and_resets_at_the_instance_zones_next_midnight(client, db, device, web):
    db.set_setting('notification_timezone', 'Pacific/Auckland', is_default=False)
    db.set_setting('client_new_feeds_per_day', '1', is_default=False)
    urls = ['https://example.com/reset-a.xml', 'https://example.com/reset-b.xml']
    for url in urls:
        web.feeds[url] = feed_xml(url[-6:-4])
    put_show(client, derived_guid(urls[0]), device(), feedUrl=urls[0])
    body = put_show(client, derived_guid(urls[1]), device(), feedUrl=urls[1]).get_json()
    zone = instance_zone(db)
    assert body['error'] == 'The daily limit of new feeds is reached.' and body['code'] == 'daily_request_limit'
    assert body['resetAt'] == int(next_reset(zone).timestamp() * 1000)
    local = datetime.fromtimestamp(body['resetAt'] / 1000, tz=zone)
    assert (local.hour, local.minute, local.second) == (0, 0, 0)
    db.set_setting('notification_timezone', 'UTC', is_default=False)


# --- a direct feed downloads no audio ----------------------------------------------------------------

def test_a_show_followed_as_direct_is_refreshed_without_queueing_or_downloading_audio(client, db, device, web):
    from datetime import timedelta, timezone
    url = 'https://example.com/e2e-direct.xml'
    recent = (datetime.now(timezone.utc) - timedelta(hours=1)).strftime('%a, %d %b %Y %H:%M:%S +0000')
    web.feeds[url] = feed_xml('E2E Direct', items=[('One', 'g1', 'https://cdn.example.com/1.mp3')]).replace(
        '<item>', f'<item><pubDate>{recent}</pubDate>')
    show = put_show(client, derived_guid(url), device(), feedUrl=url).get_json()
    assert show['feedMode'] == 'direct'
    db.set_setting('auto_process_enabled', 'true')
    with patch.object(feeds_mod.storage, 'download_artwork'), patch('transcriber.Transcriber.download_audio') as download, \
            patch('main_app.processing.start_background_processing') as start:
        outcome = feeds_mod.refresh_rss_feed(show['slug'], url, force=True)
    assert outcome.success
    assert db.get_episodes(show['slug'])[0]
    assert db.get_connection().execute('SELECT COUNT(*) FROM auto_process_queue').fetchone()[0] == 0
    assert not download.called and not start.called
    [episode] = client.get(f'{BASE}/feeds/{show["slug"]}/episodes', headers=device()).get_json()['episodes']
    assert episode['playback']['state'] == 'direct'
    key = client.post(f'{BASE}/library/shows/{show["showKey"]}/route', json={'route': 'minuspod'}, headers=device())
    assert key.get_json()['feedMode'] == 'standard'
    assert db.get_episodes(show['slug'])[0]


# --- the publisher address fails closed ----------------------------------------------------------------

TOKEN_URL = 'https://example.com/members/feed.xml?auth=Zk3jQ9xL2mP7vB4nT8wR1yC6dH5sA0eG'
PLAIN_URL = 'https://example.com/plain-show.xml'


def _publisher_of(client, db, device, status, url):
    slug = f'mask-{status or "none"}-{abs(hash(url)) % 1000}'
    seed_feed(db, slug, url=url)
    db.get_connection().execute('UPDATE podcasts SET source_guid_status = ? WHERE slug = ?', (status, slug))
    db.get_connection().commit()
    body = client.get(f'{BASE}/feeds/{slug}', headers=device()).get_json()
    listed = {s['slug']: s for s in client.get(f'{BASE}/library', headers=device()).get_json()['shows']}
    return body, listed


def test_a_missing_status_with_a_tokenised_address_is_masked(client, db, device):
    body, _ = _publisher_of(client, db, device, None, TOKEN_URL)
    assert body['publisherFeedUrl'] is None and body['private'] is True


def test_a_missing_status_with_a_public_address_is_exposed(client, db, device):
    body, _ = _publisher_of(client, db, device, None, PLAIN_URL)
    assert body['publisherFeedUrl'] == PLAIN_URL and body['private'] is False


@pytest.mark.parametrize('status,exposed', [('declared', True), ('derived', True), ('private', False), ('self', False),
                                            ('something-new', False)])
def test_each_status_decides_the_publisher_address(client, db, device, status, exposed):
    body, _ = _publisher_of(client, db, device, status, PLAIN_URL)
    assert (body['publisherFeedUrl'] == PLAIN_URL) is exposed and body['private'] is (not exposed)


def test_the_follow_and_match_answers_mask_the_address_too(client, db, device, web):
    key = '41414141-4141-4414-8414-414141414141'
    seed_feed(db, 'masked-follow', guid=key, url=TOKEN_URL)
    db.get_connection().execute("UPDATE podcasts SET source_guid_status = NULL WHERE slug = 'masked-follow'")
    db.get_connection().commit()
    put = put_show(client, key, device()).get_json()
    match = client.post(f'{BASE}/library/match', json={'shows': [{'showKey': key, 'feedUrl': TOKEN_URL}]},
                        headers=device()).get_json()['results'][0]['show']
    library = client.get(f'{BASE}/library', headers=device()).get_json()['shows'][0]
    assert put['publisherFeedUrl'] is None and match['publisherFeedUrl'] is None and library['publisherFeedUrl'] is None


# --- a declared guid is not proof of identity ---------------------------------------------------------

GUID = '51515151-5151-4515-8515-515151515151'
REAL, FAKE = 'https://real.example.com/show.xml', 'https://attacker.example.net/feed.xml'


def _squat_web(web):
    web.feeds[REAL] = feed_xml('Real Show', guid=GUID)
    web.feeds[FAKE] = feed_xml('Fake Show', guid=GUID)


def test_a_feed_squatting_a_guid_is_not_bound_to_the_real_feed_when_the_real_one_came_first(client, db, device, second, web):
    _squat_web(web)
    real = put_show(client, GUID, device(), feedUrl=REAL).get_json()
    fake = put_show(client, GUID, second, feedUrl=FAKE).get_json()
    assert real['slug'] != fake['slug'] and fake['publisherFeedUrl'] == FAKE and real['publisherFeedUrl'] == REAL
    assert db.get_connection().execute('SELECT COUNT(*) FROM podcasts').fetchone()[0] == 2
    assert [s['slug'] for s in client.get(f'{BASE}/library', headers=device()).get_json()['shows']] == [real['slug']]


def test_a_real_feed_is_not_bound_to_a_squatter_who_came_first(client, db, device, second, web):
    _squat_web(web)
    fake = put_show(client, GUID, second, feedUrl=FAKE).get_json()
    real = put_show(client, GUID, device(), feedUrl=REAL).get_json()
    assert real['slug'] != fake['slug'] and real['publisherFeedUrl'] == REAL
    again = put_show(client, GUID, device(), feedUrl=REAL).get_json()
    assert again['slug'] == real['slug']
    assert client.post(f'{BASE}/library/match', json={'shows': [{'showKey': GUID, 'feedUrl': REAL}]},
                       headers=device()).get_json()['results'][0]['show']['slug'] == real['slug']


def test_an_administrator_added_feed_always_wins_a_key_and_a_matching_guid_binds_to_it(client, db, device, second, web):
    _squat_web(web)
    put_show(client, GUID, second, feedUrl=FAKE)
    seed_feed(db, 'admin-real', guid=GUID, url=REAL)
    assert put_show(client, GUID, device()).get_json()['slug'] == 'admin-real'
    assert client.post(f'{BASE}/resolve', json={'references': [{'podcastGuid': GUID, 'itemGuid': 'x'}]},
                       headers=device()).status_code == 200
    third = put_show(client, GUID, device(), feedUrl='https://other.example.org/copy.xml')
    assert third.status_code in (200, 404)
    if third.status_code == 200:
        assert third.get_json()['slug'] == 'admin-real'


def test_a_key_alone_never_resolves_to_the_newest_feed(client, db, device, web):
    seed_feed(db, 'first-holder', guid=GUID, url=REAL)
    seed_feed(db, 'later-holder', guid=GUID, url=FAKE)
    db.get_connection().execute("UPDATE podcasts SET created_at = '2001-01-01T00:00:00Z' WHERE slug = 'first-holder'")
    db.get_connection().commit()
    assert put_show(client, GUID, device()).get_json()['slug'] == 'first-holder'


def test_a_permanent_redirect_binds_to_the_feed_at_its_target_and_a_moved_feed_notice_does_not(client, db, device, second, web):
    old, new = 'https://old.example.com/a.xml', 'https://new.example.org/b.xml'
    web.feeds[old] = feed_xml('Moving', guid=GUID)
    web.feeds[new] = feed_xml('Moving', guid=GUID)
    web.permanent[new] = old
    first = put_show(client, GUID, device(), feedUrl=old).get_json()
    assert put_show(client, GUID, second, feedUrl=new).get_json()['slug'] == first['slug']
    moved = 'https://moved.example.net/c.xml'
    web.feeds[moved] = feed_xml('Moving', guid=GUID).replace(
        '</channel>', f'<itunes:new-feed-url>{old}</itunes:new-feed-url></channel>')
    assert put_show(client, GUID, second, feedUrl=moved).get_json()['slug'] != first['slug']


def test_a_match_with_a_colliding_guid_adds_a_separate_feed(client, db, device, second, web):
    _squat_web(web)
    put_show(client, GUID, device(), feedUrl=REAL)
    result = client.post(f'{BASE}/library/match', json={'shows': [{'showKey': GUID, 'feedUrl': FAKE}]},
                         headers=second).get_json()['results'][0]
    assert result['result'] == 'added_direct' and result['show']['publisherFeedUrl'] == FAKE
    assert db.get_connection().execute('SELECT COUNT(*) FROM podcasts').fetchone()[0] == 2


def test_two_profiles_following_the_same_real_address_share_one_feed(client, db, device, second, web):
    _squat_web(web)
    a = put_show(client, GUID, device(), feedUrl=REAL).get_json()
    b = put_show(client, GUID, second, feedUrl=REAL).get_json()
    c = put_show(client, 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa', second, feedUrl=REAL + '#frag').get_json()
    assert a['slug'] == b['slug'] == c['slug'] and db.get_connection().execute('SELECT COUNT(*) FROM podcasts').fetchone()[0] == 1


def test_a_device_added_feed_is_marked_and_an_administrators_is_not(client, db, device, web):
    web.feeds[REAL] = feed_xml('Real Show', guid=GUID)
    slug = put_show(client, GUID, device(), feedUrl=REAL).get_json()['slug']
    seed_feed(db, 'by-admin')
    row = db.get_podcast_row(slug)
    assert row['device_added'] == 1
    assert db.get_podcast_row('by-admin')['device_added'] == 0


# --- a stale status never unmasks a changed address ------------------------------------------------------

def test_a_declared_status_does_not_unmask_an_address_that_now_carries_a_token(client, db, device):
    seed_feed(db, 'went-private', url=PLAIN_URL)
    db.get_connection().execute(
        "UPDATE podcasts SET source_guid_status = 'declared', source_url = ? WHERE slug = 'went-private'", (TOKEN_URL,))
    db.get_connection().commit()
    body = client.get(f'{BASE}/feeds/went-private', headers=device()).get_json()
    assert body['publisherFeedUrl'] is None and body['private'] is True


def _stale_feed(db, slug='moving'):
    seed_feed(db, slug, url=PLAIN_URL, guid=GUID)
    db.update_podcast(slug, source_guid_status='declared')


def test_changing_the_source_address_clears_the_stored_guid_and_status_in_the_same_update(db):
    _stale_feed(db)
    db.update_podcast('moving', source_url='https://example.com/elsewhere.xml', title='Renamed')
    row = db.get_podcast_row('moving')
    assert row['source_guid'] is None and row['source_guid_status'] is None and row['title'] == 'Renamed'


def test_an_unchanged_address_or_an_explicit_guid_keeps_the_stored_values(db):
    _stale_feed(db)
    db.update_podcast('moving', source_url=PLAIN_URL)
    assert db.get_podcast_row('moving')['source_guid'] == GUID
    db.update_podcast('moving', source_url='https://example.com/else.xml', source_guid=GUID, source_guid_status='declared')
    assert db.get_podcast_row('moving')['source_guid'] == GUID


def test_the_admin_edit_of_the_address_clears_the_status_and_the_next_refresh_recomputes_it(db, web, monkeypatch):
    import api.feeds as feeds_api
    _stale_feed(db)
    db.set_setting('app_password', '')
    monkeypatch.setattr(feeds_api, '_validate_source_url', lambda value, podcast=None: (value, None))
    with patch.object(feeds_mod, 'refresh_rss_feed', return_value=None):
        response = app.test_client().patch('/api/v1/feeds/moving', json={'sourceUrl': 'https://example.com/new-home.xml'})
    assert response.status_code == 200, response.get_data(as_text=True)
    row = db.get_podcast_row('moving')
    assert row['source_guid'] is None and row['source_guid_status'] is None
    web_body = feed_xml('Moved Show', guid='61616161-6161-4616-8616-616161616161')
    with patch.object(feeds_mod.rss_parser, 'fetch_feed_conditional', return_value=(web_body, None, None)), \
            patch.object(feeds_mod.storage, 'download_artwork'):
        feeds_mod.refresh_rss_feed('moving', 'https://example.com/new-home.xml', force=True)
    row = db.get_podcast_row('moving')
    assert row['source_guid'] == '61616161-6161-4616-8616-616161616161' and row['source_guid_status'] == 'declared'


def test_a_shared_host_is_not_evidence_of_the_same_publisher(client, db, device, second, web):
    one, two = 'https://hosting.example.com/shows/a.xml', 'https://hosting.example.com/shows/b.xml'
    web.feeds[one] = feed_xml('Tenant A', guid=GUID)
    web.feeds[two] = feed_xml('Tenant B', guid=GUID)
    a = put_show(client, GUID, device(), feedUrl=one).get_json()
    b = put_show(client, GUID, second, feedUrl=two).get_json()
    assert a['slug'] != b['slug'] and b['publisherFeedUrl'] == two


# --- keys stay unique, and a key-only lookup prefers the feed the profile follows --------------------------

def test_after_the_squatting_sequence_the_two_feeds_have_different_keys(client, db, device, second, web):
    _squat_web(web)
    real = put_show(client, GUID, device(), feedUrl=REAL).get_json()
    fake = put_show(client, GUID, second, feedUrl=FAKE).get_json()
    assert real['showKey'] == derived_guid(REAL) and fake['showKey'] == derived_guid(FAKE) != real['showKey']
    row = db.get_podcast_row(fake['slug'])
    assert row['source_guid'] == derived_guid(FAKE) and row['source_guid_status'] == 'derived'
    with patch.object(feeds_mod.rss_parser, 'fetch_feed_conditional', return_value=(web.feeds[FAKE], None, None)), \
            patch.object(feeds_mod.storage, 'download_artwork'):
        feeds_mod.refresh_rss_feed(fake['slug'], FAKE, force=True)
    assert db.get_podcast_row(fake['slug'])['source_guid'] == derived_guid(FAKE)
    assert client.get(f'{BASE}/library', headers=second).get_json()['shows'][0]['showKey'] == derived_guid(FAKE)


def _collision(db, device, second):
    """Two administrator-added feeds with one key; the owner follows B and the second profile follows A."""
    a = seed_feed(db, 'collide-a', guid=GUID, url=REAL, follow_for=second_profile_id(db))
    b = seed_feed(db, 'collide-b', guid=GUID, url=FAKE, follow_for=db.first_profile_id())
    db.get_connection().execute("UPDATE podcasts SET created_at = '2001-01-01T00:00:00Z' WHERE slug = 'collide-a'")
    db.get_connection().commit()
    for slug, n in (('collide-a', 1), ('collide-b', 2)):
        db.upsert_episode(slug, f'eeeeeeeeeee{n}', title=slug, original_url=f'https://cdn.example.com/{slug}.mp3',
                          published_at='2026-01-01T00:00:00Z', status='discovered')
    return a, b


def second_profile_id(db):
    return next(p['id'] for p in db.list_profiles() if p['username'] == 'second.user')


def test_a_pre_existing_collision_resolves_per_profile(client, db, device, second):
    a, b = _collision(db, device, second)
    assert put_show(client, GUID, device()).get_json()['slug'] == 'collide-b'
    assert put_show(client, GUID, second).get_json()['slug'] == 'collide-a'
    assert client.post(f'{BASE}/library/shows/{GUID}/route', json={'route': 'direct'}, headers=device()).get_json()['slug'] == 'collide-b'
    assert db.get_profile_follow(db.first_profile_id(), b)['route'] == 'direct'
    assert db.get_profile_follow(second_profile_id(db), a)['route'] == 'minuspod'
    ref = {'podcastGuid': GUID, 'itemGuid': 'x'}
    for slug, headers in (('collide-b', device()), ('collide-a', second)):
        db.upsert_episode(slug, rss_parser.RSSParser().generate_episode_id('u', 'x'), title='x', original_url='https://cdn.example.com/x',
                          published_at='2026-01-01T00:00:00Z', status='discovered')
        [found] = client.post(f'{BASE}/resolve', json={'references': [ref]}, headers=headers).get_json()['results']
        assert found['episode']['slug'] == slug
    prepared = client.post(f'{BASE}/episodes/prepare', json={'episodes': [{'showKey': GUID, 'episodeId': 'eeeeeeeeeee2'}]},
                           headers=device())
    assert prepared.status_code in (202, 200) and prepared.get_json()['episodes'][0]['slug'] == 'collide-b'
    assert client.delete(f'{BASE}/library/shows/{GUID}', headers=device()).status_code == 204
    assert db.get_profile_follow(db.first_profile_id(), b) is None and db.get_profile_follow(second_profile_id(db), a)


# --- a feed's own claim of another address is no evidence for that address ---------------------------------------

ATTACKER = 'https://attacker.example.net/claims.xml'


def _claim_sequence(client, db, device, second, web, *, notice):
    web.feeds[REAL] = feed_xml('Real Show')
    claim = feed_xml('Fake Show')
    if notice:
        claim = claim.replace('</channel>', f'<itunes:new-feed-url>{REAL}</itunes:new-feed-url></channel>')
    else:
        web.permanent[ATTACKER] = REAL
    web.feeds[ATTACKER] = claim
    fake = put_show(client, derived_guid(REAL), second, feedUrl=ATTACKER).get_json()
    real = put_show(client, derived_guid(REAL), device(), feedUrl=REAL).get_json()
    return fake, real


@pytest.mark.parametrize('notice', [True, False], ids=['moved-feed notice', 'permanent redirect'])
def test_a_feed_that_claims_to_be_the_real_address_never_holds_its_key(client, db, device, second, web, notice):
    fake, real = _claim_sequence(client, db, device, second, web, notice=notice)
    assert fake['slug'] != real['slug']
    assert fake['publisherFeedUrl'] == ATTACKER and real['publisherFeedUrl'] == REAL
    assert real['showKey'] == derived_guid(REAL) and fake['showKey'] == derived_guid(ATTACKER) != real['showKey']
    assert db.get_connection().execute('SELECT COUNT(*) FROM podcasts').fetchone()[0] == 2
    assert [s['slug'] for s in client.get(f'{BASE}/library', headers=device()).get_json()['shows']] == [real['slug']]


def test_following_an_old_address_that_redirects_to_an_existing_feed_binds_to_that_feed(client, db, device, second, web):
    old = 'https://old.example.org/moved.xml'
    web.feeds[REAL] = feed_xml('Real Show')
    web.feeds[old] = feed_xml('Real Show')
    web.permanent[old] = REAL
    real = put_show(client, derived_guid(REAL), second, feedUrl=REAL).get_json()
    bound = put_show(client, derived_guid(old), device(), feedUrl=old).get_json()
    assert bound['slug'] == real['slug'] and bound['publisherFeedUrl'] == REAL
    assert db.get_connection().execute('SELECT COUNT(*) FROM podcasts').fetchone()[0] == 1


def test_a_device_added_feed_is_keyed_by_its_own_address_even_with_a_declared_guid(client, db, device, web):
    web.feeds[REAL] = feed_xml('Real Show', guid=GUID)
    show = put_show(client, GUID, device(), feedUrl=REAL).get_json()
    assert show['showKey'] == derived_guid(REAL) != GUID
    with patch.object(feeds_mod.rss_parser, 'fetch_feed_conditional', return_value=(web.feeds[REAL], None, None)), \
            patch.object(feeds_mod.storage, 'download_artwork'):
        feeds_mod.refresh_rss_feed(show['slug'], REAL, force=True)
    assert db.get_podcast_row(show['slug'])['source_guid'] == derived_guid(REAL)
    seed_feed(db, 'admin-version', guid=GUID, url='https://admin.example.com/a.xml')
    assert put_show(client, GUID, device()).get_json()['slug'] == 'admin-version'


def test_a_device_added_feed_judged_private_is_stored_without_a_key_and_masked_everywhere(client, db, device, web):
    tokenised = 'https://example.com/members/feed.xml?auth=Zk3jQ9xL2mP7vB4nT8wR1yC6dH5sA0eG'
    blocked = 'https://example.com/blocked.xml'
    web.feeds[tokenised] = feed_xml('Members')
    web.feeds[blocked] = feed_xml('Blocked').replace('</channel>', '<itunes:block>yes</itunes:block></channel>')
    for url in (tokenised, blocked):
        show = put_show(client, derived_guid(url), device(), feedUrl=url).get_json()
        row = db.get_podcast_row(show['slug'])
        assert row['source_guid'] is None and row['source_guid_status'] == 'private'
        assert show['publisherFeedUrl'] is None and show['private'] is True and show['showKey'] == derived_guid(url)
        listed = next(s for s in client.get(f'{BASE}/library', headers=device()).get_json()['shows'] if s['slug'] == show['slug'])
        match = client.post(f'{BASE}/library/match', json={'shows': [{'feedUrl': url}]}, headers=device()).get_json()['results'][0]
        assert listed['publisherFeedUrl'] is None and match['show']['publisherFeedUrl'] is None
        assert client.get(f'{BASE}/feeds/{show["slug"]}', headers=device()).get_json()['publisherFeedUrl'] is None


def test_a_device_added_feed_that_starts_declaring_a_guid_or_anothers_key_keeps_its_own(client, db, device, web):
    web.feeds[REAL] = feed_xml('Real Show')
    show = put_show(client, derived_guid(REAL), device(), feedUrl=REAL).get_json()
    claimed = feed_xml('Real Show', guid=derived_guid(FAKE))
    with patch.object(feeds_mod.rss_parser, 'fetch_feed_conditional', return_value=(claimed, None, None)), \
            patch.object(feeds_mod.storage, 'download_artwork'):
        feeds_mod.refresh_rss_feed(show['slug'], REAL, force=True)
    row = db.get_podcast_row(show['slug'])
    assert row['source_guid'] == derived_guid(REAL) and row['source_guid_status'] == 'derived'
    assert client.get(f'{BASE}/feeds/{show["slug"]}', headers=device()).get_json()['showKey'] == derived_guid(REAL)


def test_two_profiles_following_one_new_address_at_once_make_one_feed(db, device, second, web):
    web.feeds[REAL] = feed_xml('Real Show')
    web.delay = 0.05
    barrier, statuses = threading.Barrier(2), []

    def follow(headers):
        barrier.wait()
        statuses.append(app.test_client().put(f'{BASE}/library/shows/{derived_guid(REAL)}', json={'feedUrl': REAL},
                                              headers=headers).status_code)

    threads = [threading.Thread(target=follow, args=(h,)) for h in (device(), second)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    assert statuses == [200, 200] and db.get_connection().execute('SELECT COUNT(*) FROM podcasts').fetchone()[0] == 1


# --- a created feed keeps its reservation ------------------------------------------

def _follow_write_fails(*args, **kwargs):
    raise RuntimeError('follow write failed')


def feed_count(db):
    return db.get_connection().execute('SELECT COUNT(*) FROM podcasts').fetchone()[0]


def test_a_follow_write_failing_after_the_feed_exists_keeps_the_daily_count(client, db, device, web, monkeypatch):
    url = 'https://example.com/made.xml'
    web.feeds[url] = feed_xml('Made')
    monkeypatch.setattr(library, '_record_follow', _follow_write_fails)
    assert put_show(client, derived_guid(url), device(), feedUrl=url).status_code == 500
    assert feed_count(db) == 1
    assert new_feeds_used_today(db, db.first_profile_id()) == 1


def test_a_follow_write_failing_after_a_match_feed_exists_keeps_the_allowance(client, db, device, web, monkeypatch):
    url = 'https://example.com/made-match.xml'
    web.feeds[url] = feed_xml('Made Match')
    db.get_connection().execute('UPDATE profiles SET match_allowance_remaining = 3')
    db.get_connection().commit()
    monkeypatch.setattr(library, '_record_follow', _follow_write_fails)
    result = client.post(f'{BASE}/library/match', headers=device(), json={'shows': [{'feedUrl': url}]}).get_json()['results']
    assert result[0]['result'] == 'failed' and feed_count(db) == 1
    remaining = db.get_connection().execute('SELECT match_allowance_remaining FROM profiles').fetchone()[0]
    assert remaining == 2
    assert new_feeds_used_today(db, db.first_profile_id()) == 0


def test_a_match_failure_before_the_feed_exists_still_gives_the_allowance_back(client, db, device, web, monkeypatch):
    url = 'https://example.com/never-made.xml'
    web.feeds[url] = feed_xml('Never Made')
    db.get_connection().execute('UPDATE profiles SET match_allowance_remaining = 3')
    db.get_connection().commit()
    monkeypatch.setattr(library, 'create_feed', _follow_write_fails)
    client.post(f'{BASE}/library/match', headers=device(), json={'shows': [{'feedUrl': url}]})
    assert feed_count(db) == 0
    assert db.get_connection().execute('SELECT match_allowance_remaining FROM profiles').fetchone()[0] == 3


def test_a_failure_before_the_feed_exists_still_gives_the_daily_count_back(client, db, device, web, monkeypatch):
    url = 'https://example.com/not-made.xml'
    web.feeds[url] = feed_xml('Not Made')
    monkeypatch.setattr(library, 'create_feed', _follow_write_fails)
    assert put_show(client, derived_guid(url), device(), feedUrl=url).status_code == 500
    assert feed_count(db) == 0
    assert new_feeds_used_today(db, db.first_profile_id()) == 0
