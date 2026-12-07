"""GET /community-patterns/network-sponsors and /network-stats: the cached AdSieve lists, read only."""
import pytest

import community_contract
import community_network
from api import get_database
from community_client import Result
from tests.integration.openapi_conformance import assert_response_conforms
from tests.unit.test_community_network import SPONSORS, STATS, Client, age

SPONSORS_URL = '/api/v1/community-patterns/network-sponsors'
STATS_URL = '/api/v1/community-patterns/network-stats'
KEYS = ('community_consent', 'community_server_contract', 'community_network_stats', 'community_sponsors_fetched')


@pytest.fixture
def db(app_client):
    database = get_database()

    def reset():
        for key in KEYS:
            database.clear_setting(key)
        database.get_connection().execute('DELETE FROM community_sponsors')
        database.get_connection().commit()

    reset()
    yield database
    reset()


@pytest.fixture
def synced(db):
    db.set_setting('community_consent', 'receive', is_default=False)
    community_contract.store_contract(db, '0.17.0')
    community_network.refresh(db, Client())
    return db


def test_not_fetched_yet(app_client, db):
    db.set_setting('community_consent', 'receive', is_default=False)
    response = app_client.get(SPONSORS_URL)
    assert_response_conforms('get', '/community-patterns/network-sponsors', response)
    assert response.get_json() == {'status': 'not_fetched', 'fetchedAt': None, 'sponsors': []}
    stats = app_client.get(STATS_URL)
    assert_response_conforms('get', '/community-patterns/network-stats', stats)
    assert stats.get_json() == {'status': 'not_fetched', 'fetchedAt': None, 'stats': None}


def test_sync_off_and_old_server(app_client, synced):
    synced.set_setting('community_consent', 'neither', is_default=False)
    assert app_client.get(SPONSORS_URL).get_json()['status'] == 'sync_off'
    assert app_client.get(STATS_URL).get_json()['status'] == 'sync_off'
    synced.set_setting('community_consent', 'receive', is_default=False)
    community_contract.store_contract(synced, '0.16.0')
    assert app_client.get(SPONSORS_URL).get_json() == {'status': 'server_too_old', 'fetchedAt': None, 'sponsors': []}
    assert app_client.get(STATS_URL).get_json()['status'] == 'server_too_old'


def test_the_synced_list_and_stats(app_client, synced):
    response = app_client.get(SPONSORS_URL)
    assert_response_conforms('get', '/community-patterns/network-sponsors', response)
    data = response.get_json()
    assert data['status'] == 'ok' and data['fetchedAt']
    assert [s['name'] for s in data['sponsors']] == [s['name'] for s in SPONSORS['sponsors']]
    stats = app_client.get(STATS_URL)
    assert_response_conforms('get', '/community-patterns/network-stats', stats)
    assert stats.get_json()['stats']['patterns'] == STATS['patterns']


def test_active_users_is_served_when_the_server_reports_it(app_client, synced):
    age(synced)
    body = {**STATS, 'active_users': 42}
    community_network.refresh(synced, Client(stats=Result('ok', 200, body, None, None)))
    response = app_client.get(STATS_URL)
    assert_response_conforms('get', '/community-patterns/network-stats', response)
    stats = response.get_json()['stats']
    assert stats['activeUsers'] == 42 and stats['contributors'] == STATS['contributors']


def test_the_routes_are_read_only(app_client, synced):
    for url in (SPONSORS_URL, STATS_URL):
        for method in ('post', 'put', 'patch', 'delete'):
            assert getattr(app_client, method)(url).status_code in (404, 405, 400, 403)
    assert len(synced.get_community_sponsors()) == 3


def test_a_refresh_failure_keeps_serving_the_old_list(app_client, synced):
    age(synced)
    community_network.refresh(synced, Client(sponsors=Result('unavailable', 503, None, None, 'down')))
    assert len(app_client.get(SPONSORS_URL).get_json()['sponsors']) == 3
