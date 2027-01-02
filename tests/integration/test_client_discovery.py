"""Client discovery routes: directory search, charts, YouTube search, feed preview, library search, people and share links."""
from unittest.mock import patch

import pytest
from werkzeug.security import generate_password_hash

from tests.app_bootstrap import bootstrap
from tests.client_helpers import issue_device
from tests.integration.openapi_conformance import assert_response_conforms

bootstrap('client_discovery_', secret_key='client-discovery-secret', passphrase='client-discovery-passphrase')

import database  # noqa: E402
import main_app.feeds as feeds_mod  # noqa: E402
from api import limiter  # noqa: E402
from api.podcast_search import DirectorySearchError  # noqa: E402
from main_app import app  # noqa: E402
from youtube.discovery import DiscoveryError  # noqa: E402

PW = 'correct-password-123456'
BASE = '/api/v1/client'

pytestmark = pytest.mark.usefixtures('no_feed_fetch')


@pytest.fixture
def db():
    d = database.Database()
    conn = d.get_connection()
    tables = ('api_tokens', 'device_tokens', 'auth_failures', 'client_events', 'client_feed_additions')
    for table in tables:
        conn.execute(f'DELETE FROM {table}')  # noqa: S608
    conn.execute("DELETE FROM profiles WHERE username != 'owner'")
    conn.execute('DELETE FROM podcasts')
    conn.commit()
    d.set_setting('app_password', generate_password_hash(PW, method='scrypt'))
    d.set_setting('feed_auth_enabled', 'false', is_default=False)
    feeds_mod.invalidate_feed_cache()
    app.config['TESTING'] = True
    limiter.enabled = False
    yield d
    limiter.enabled = True
    limiter.reset()
    d.set_setting('app_password', '')
    conn.execute('DELETE FROM podcasts')
    for table in tables:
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


def enable_limits():
    limiter.enabled = True
    limiter.reset()


RESULTS = [{'id': 1, 'title': 'Example Show', 'description': 'Comedy', 'artworkUrl': 'https://example.com/a.jpg',
            'feedUrl': 'https://example.com/feed.xml', 'author': 'Example', 'link': 'https://example.com'}]


def test_directory_search_is_the_admin_answer_under_a_device_token(client, db, device):
    """GET /client/podcast-search: a client mount of the existing handler."""
    with patch('api.podcast_search.search_directory', return_value=(RESULTS, 'itunes')) as search:
        mine = client.get(f'{BASE}/podcast-search?q=example', headers=device())
        admin = client.post('/api/v1/auth/login', json={'password': PW})
        assert admin.status_code == 200
        theirs = client.get('/api/v1/podcast-search?q=example')
    assert mine.status_code == 200 and mine.get_json() == theirs.get_json() == {'results': RESULTS, 'provider': 'itunes'}
    assert search.call_args.args == ('example',)


def test_directory_search_needs_a_device_token_and_a_query(client, db, device):
    assert client.get(f'{BASE}/podcast-search?q=example').status_code == 401
    blank = client.get(f'{BASE}/podcast-search?q=%20', headers=device())
    assert blank.status_code == 400 and blank.get_json()['error']


def test_a_directory_failure_keeps_the_fixed_message_in_the_client_error_shape(client, db, device):
    with patch('api.podcast_search.search_directory', side_effect=DirectorySearchError('Failed to reach iTunes', 502)):
        response = client.get(f'{BASE}/podcast-search?q=example', headers=device())
    assert response.status_code == 502 and response.get_json()['error'] == 'Failed to reach iTunes'
    assert_response_conforms('get', '/client/podcast-search', response, status=502)


def test_the_directory_search_answer_conforms(client, db, device):
    with patch('api.podcast_search.search_directory', return_value=(RESULTS, 'itunes')):
        assert_response_conforms('get', '/client/podcast-search', client.get(f'{BASE}/podcast-search?q=a', headers=device()))


def test_youtube_search_is_the_admin_answer_under_a_device_token(client, db, device):
    """GET /client/youtube/search: a client mount of the existing handler."""
    db.set_setting('youtube_enabled', 'true', is_default=False)
    rows = [{'kind': 'channel', 'id': 'UCabcdefghijklmnopqrstuv', 'title': 'Example', 'channelTitle': 'Example'}]
    with patch('api.youtube.discovery.search_sources', return_value=rows):
        mine = client.get(f'{BASE}/youtube/search?q=example', headers=device())
    assert mine.status_code == 200 and mine.get_json() == {'enabled': True, 'results': rows}
    assert_response_conforms('get', '/client/youtube/search', mine)
    db.set_setting('youtube_enabled', 'false', is_default=False)
    assert client.get(f'{BASE}/youtube/search?q=example', headers=device()).get_json() == {'enabled': False, 'results': []}


def test_a_youtube_failure_tells_a_device_nothing_from_the_lookup(client, db, device):
    db.set_setting('youtube_enabled', 'true', is_default=False)
    with patch('api.youtube.discovery.search_sources', side_effect=DiscoveryError('quota at https://internal.example/x')):
        response = client.get(f'{BASE}/youtube/search?q=example', headers=device())
    assert response.status_code == 502 and response.get_json()['error'] == 'Could not search YouTube'
    assert client.get(f'{BASE}/youtube/search?q=', headers=device()).status_code == 400
    db.set_setting('youtube_enabled', 'false', is_default=False)


def test_the_search_routes_share_one_allowance_per_device_of_30_a_minute(client, db, device):
    enable_limits()
    environ = {'REMOTE_ADDR': '8.8.4.4'}
    with patch('api.podcast_search.search_directory', return_value=(RESULTS, 'itunes')):
        codes = [client.get(f'{BASE}/podcast-search?q=a', headers=device(), environ_base=environ).status_code for _ in range(31)]
    assert codes[:30] == [200] * 30 and codes[30] == 429
    limited = client.get(f'{BASE}/youtube/search?q=a', headers=device(), environ_base=environ)
    assert limited.status_code == 429 and limited.get_json()['pollAfter'] == int(limited.headers['Retry-After'])
    assert client.get(f'{BASE}/library', headers=device(), environ_base=environ).status_code == 200
    with patch('api.podcast_search.search_directory', return_value=(RESULTS, 'itunes')):
        assert client.get(f'{BASE}/podcast-search?q=a', headers=device('tablet'), environ_base=environ).status_code == 200
