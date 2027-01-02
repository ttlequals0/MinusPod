"""Client discovery routes: directory search, charts, YouTube search, feed preview, library search, people and share links."""
from unittest.mock import patch

import pytest
import requests
from werkzeug.security import generate_password_hash

from tests.app_bootstrap import bootstrap
from tests.client_helpers import issue_device
from tests.integration.openapi_conformance import assert_response_conforms

bootstrap('client_discovery_', secret_key='client-discovery-secret', passphrase='client-discovery-passphrase')

import database  # noqa: E402
import main_app.feeds as feeds_mod  # noqa: E402
from api import limiter  # noqa: E402
from api.podcast_search import DirectorySearchError  # noqa: E402
from client_api import charts  # noqa: E402
from utils.safe_http import URLTrust  # noqa: E402
from utils.source_guid import derived_guid  # noqa: E402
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
    charts.clear_cache()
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


TOP = '/client/podcast-search/top'


def chart_entries(count):
    return {'feed': {'entry': [{'id': {'attributes': {'im:id': str(100 + i)}}} for i in range(count)]}}


def chart_lookup(count, skip=()):
    return {'results': [{'collectionId': 100 + i, 'collectionName': f'Show {i}', 'artistName': f'Host {i}',
                         'feedUrl': f'https://feeds.example.com/show-{i}.xml', 'artworkUrl600': f'https://img.example.com/{i}.jpg',
                         'primaryGenreName': 'Comedy'} for i in range(count) if i not in skip]}


class FakeProvider:
    """Answers chart and lookup requests and records the address of each."""

    def __init__(self, count=3, skip=()):
        self.urls = []
        self.count, self.skip = count, skip

    def __call__(self, url, headers):
        self.urls.append(url)
        return chart_entries(self.count) if '/rss/toppodcasts/' in url else chart_lookup(self.count, self.skip)


@pytest.fixture
def itunes(monkeypatch):
    fake = FakeProvider()
    monkeypatch.setattr(charts, '_get_json', fake)
    monkeypatch.setattr(charts, 'resolve_search_provider', lambda: 'itunes')
    return fake


def test_charts_answer_with_show_previews_that_conform(client, db, device, itunes):
    """GET /client/podcast-search/top: charts by category from the configured provider."""
    response = client.get(f'{BASE}/podcast-search/top?limit=2', headers=device())
    assert_response_conforms('get', TOP, response)
    shows = response.get_json()['shows']
    assert [s['title'] for s in shows] == ['Show 0', 'Show 1']
    assert shows[0]['feedUrl'] == 'https://feeds.example.com/show-0.xml' and shows[0]['onServer'] is False
    assert shows[0]['showKey'] == derived_guid('https://feeds.example.com/show-0.xml')


def test_a_chart_fetches_only_from_the_fixed_hosts_with_validated_parts(client, db, device, itunes):
    client.get(f'{BASE}/podcast-search/top?category=1303&country=GB', headers=device())
    assert itunes.urls[0] == 'https://itunes.apple.com/gb/rss/toppodcasts/limit=100/genre=1303/json'
    assert itunes.urls[1].startswith('https://itunes.apple.com/lookup?entity=podcast&id=100,101,102')


@pytest.mark.parametrize('query', ['category=a/../b', 'category=' + 'a' * 41, 'category=%0d%0a', 'country=usa', 'country=u1',
                                   'country=http://evil.example', 'limit=0', 'limit=101', 'limit=x', 'category=Comedy'])
def test_a_chart_request_with_a_bad_category_country_or_limit_is_400_before_any_fetch(client, db, device, itunes, query):
    response = client.get(f'{BASE}/podcast-search/top?{query}', headers=device())
    assert response.status_code == 400 and response.get_json()['error']
    assert itunes.urls == []


def test_a_chart_is_kept_an_hour_for_each_provider_category_and_country(client, db, device, itunes, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(charts.time, 'monotonic', lambda: clock[0])
    get = lambda query='': client.get(f'{BASE}/podcast-search/top{query}', headers=device())  # noqa: E731
    get()
    get('?limit=2')
    assert len(itunes.urls) == 2
    get('?category=1303')
    get('?country=de')
    assert len(itunes.urls) == 6
    clock[0] += charts.CACHE_SECONDS - 1
    get()
    assert len(itunes.urls) == 6
    clock[0] += 2
    get()
    assert len(itunes.urls) == 8
    monkeypatch.setattr(charts, 'resolve_search_provider', lambda: 'podcastindex')
    monkeypatch.setattr(charts, '_get_podcast_index_credentials', lambda: ('key', 'secret'))
    monkeypatch.setattr(charts, '_get_json', lambda url, headers: {'feeds': [{'title': 'Trending', 'url': 'https://feeds.example.com/t.xml'}]})
    assert [s['title'] for s in get().get_json()['shows']] == ['Trending']


def test_the_chart_cache_has_a_bounded_size(client, db, device, itunes):
    for n in range(charts.CACHE_ENTRIES + 10):
        assert client.get(f'{BASE}/podcast-search/top?category={n}', headers=device()).status_code == 200
    assert len(charts._cache) <= charts.CACHE_ENTRIES


def test_a_show_without_a_feed_address_or_with_a_bad_one_is_left_out(client, db, device, monkeypatch):
    monkeypatch.setattr(charts, 'resolve_search_provider', lambda: 'itunes')
    rows = chart_lookup(4)['results']
    rows[1]['feedUrl'] = ''
    rows[2]['feedUrl'] = 'javascript:alert(1)'
    rows[3]['artworkUrl600'] = 'file:///etc/passwd'
    monkeypatch.setattr(charts, '_get_json', lambda url, headers: chart_entries(4) if 'rss' in url else {'results': rows})
    shows = client.get(f'{BASE}/podcast-search/top', headers=device()).get_json()['shows']
    assert [s['title'] for s in shows] == ['Show 0', 'Show 3'] and shows[1]['artworkUrl'] is None


def test_a_chart_show_already_on_the_server_reports_its_key(client, db, device, itunes):
    db.create_podcast('show-one', 'https://feeds.example.com/show-1.xml', 'Show 1')
    shows = client.get(f'{BASE}/podcast-search/top', headers=device()).get_json()['shows']
    assert [s['onServer'] for s in shows] == [False, True, False]
    assert shows[1]['showKey'] == derived_guid('https://feeds.example.com/show-1.xml')


def test_a_provider_failure_is_a_fixed_message_without_the_upstream_body_or_address(client, db, device, monkeypatch, caplog):
    monkeypatch.setattr(charts, 'resolve_search_provider', lambda: 'itunes')

    def refuse(url, **kwargs):
        raise requests.exceptions.ConnectionError('HTTPSConnectionPool(host=itunes.apple.com): secret-upstream-body 10.0.0.5')

    monkeypatch.setattr(charts, 'safe_get', refuse)
    with caplog.at_level('DEBUG'):
        response = client.get(f'{BASE}/podcast-search/top', headers=device())
    assert response.status_code == 502 and response.get_json()['error'] == charts.FAILED_MESSAGE
    assert_response_conforms('get', TOP, response, status=502)
    assert 'secret-upstream-body' not in response.get_data(as_text=True) + caplog.text and '10.0.0.5' not in caplog.text


def test_a_chart_request_uses_the_strict_public_tier_and_never_a_foreign_host(monkeypatch):
    seen = []

    def refuse(url, **kwargs):
        seen.append((url, kwargs['trust']))
        raise requests.exceptions.ConnectionError('down')

    monkeypatch.setattr(charts, 'safe_get', refuse)
    for url in ('https://itunes.apple.com/us/rss/toppodcasts/limit=1/json', 'http://127.0.0.1/x', 'https://evil.example/x'):
        with pytest.raises(DirectorySearchError):
            charts._get_json(url, {})
    assert seen == [('https://itunes.apple.com/us/rss/toppodcasts/limit=1/json', URLTrust.FEED_CONTENT)]


def test_a_podcastindex_chart_needs_credentials(client, db, device, monkeypatch):
    monkeypatch.setattr(charts, 'resolve_search_provider', lambda: 'podcastindex')
    monkeypatch.setattr(charts, '_get_podcast_index_credentials', lambda: ('', ''))
    response = client.get(f'{BASE}/podcast-search/top', headers=device())
    assert response.status_code == 503 and 'credentials' in response.get_json()['error']


def test_a_podcastindex_chart_sends_the_category_encoded_to_the_fixed_host(client, db, device, monkeypatch):
    urls = []
    monkeypatch.setattr(charts, 'resolve_search_provider', lambda: 'podcastindex')
    monkeypatch.setattr(charts, '_get_podcast_index_credentials', lambda: ('key', 'secret'))
    monkeypatch.setattr(charts, '_get_json', lambda url, headers: urls.append(url) or {'feeds': []})
    assert client.get(f'{BASE}/podcast-search/top?category=Arts%20%26%20Design', headers=device()).get_json() == {'shows': []}
    assert urls == ['https://api.podcastindex.org/api/1.0/podcasts/trending?max=100&cat=Arts%20%26%20Design']


def test_an_itunes_category_must_be_a_genre_id(client, db, device, itunes):
    assert client.get(f'{BASE}/podcast-search/top?category=Comedy', headers=device()).status_code == 400
