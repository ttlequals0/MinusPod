"""Client discovery routes: directory search, charts, YouTube search, feed preview, library search, people and share links."""
import io
import json
import socket
from types import SimpleNamespace
from unittest.mock import patch

import pytest
import requests
from werkzeug.security import generate_password_hash

from tests.app_bootstrap import bootstrap
from tests.client_helpers import issue_device
from tests.integration.openapi_conformance import assert_response_conforms

bootstrap('client_discovery_', secret_key='client-discovery-secret', passphrase='client-discovery-passphrase')

import database  # noqa: E402
import lookup_cache  # noqa: E402
import main_app.feeds as feeds_mod  # noqa: E402
from api import limiter  # noqa: E402
from api.podcast_search import DirectorySearchError  # noqa: E402
from client_api import charts, preview as preview_mod, search as search_mod  # noqa: E402
from client_api.feed_add import CATEGORY_TEXT  # noqa: E402
from utils.safe_http import URLTrust  # noqa: E402
from utils.source_guid import derived_guid  # noqa: E402
import rss_parser  # noqa: E402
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
    monkeypatch.setattr(lookup_cache, 'time', SimpleNamespace(time=lambda: clock[0]))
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
    assert len(charts._charts._cache) <= charts.CACHE_ENTRIES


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


PREVIEW = '/client/feeds/preview'
FEED_URL = 'https://feeds.example.com/show.xml'
NS = 'xmlns:podcast="https://podcastindex.org/namespace/1.0" xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd"'


def feed_xml(title='Preview Show', guid=None, items=6):
    declared = f'<podcast:guid>{guid}</podcast:guid>' if guid else ''
    rows = ''.join(
        f'<item><title>Episode {i}</title><guid>guid-{i}</guid><pubDate>Mon, {i + 1:02d} Jan 2026 10:00:00 GMT</pubDate>'
        f'<itunes:duration>{600 + i}</itunes:duration>'
        f'<enclosure url="https://cdn.example.com/{i}.mp3" type="audio/mpeg" length="1"/></item>' for i in range(items))
    return (f'<?xml version="1.0"?><rss version="2.0" {NS}><channel><title>{title}</title>{declared}'
            f'<itunes:author>Example Host</itunes:author><description>About the show</description>'
            f'<itunes:image href="https://cdn.example.com/art.jpg"/>{rows}</channel></rss>')


class FakeResponse:
    def __init__(self, body, status=200, content_type='application/rss+xml', history=(), url=FEED_URL):
        self._body = body if isinstance(body, bytes) else body.encode()
        self.status_code, self.history, self.url = status, list(history), url
        self.headers = {'Content-Type': content_type}

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.exceptions.HTTPError(f'{self.status_code} for secret-url', response=self)

    def iter_content(self, chunk_size=1):
        for i in range(0, len(self._body), chunk_size):
            yield self._body[i:i + chunk_size]

    def close(self):
        pass


@pytest.fixture
def served(monkeypatch):
    """Feed fetches by address; a missing address refuses the connection."""
    sent = []
    feeds = {}

    def get(url, **kwargs):
        sent.append((url, kwargs))
        if url not in feeds:
            raise requests.exceptions.ConnectionError('HTTPSConnectionPool(host=feeds.example.com): secret-detail')
        return feeds[url]() if callable(feeds[url]) else feeds[url]

    monkeypatch.setattr(preview_mod, 'safe_get', get)
    monkeypatch.setattr(preview_mod, 'check_feed_url', lambda url: url)
    get.feeds, get.sent = feeds, sent
    return get


def post_preview(client, device, url, **kwargs):
    return client.post(f'{BASE}/feeds/preview', json={'sourceUrl': url}, headers=device(), **kwargs)


def table_counts(db):
    conn = db.get_connection()
    return [conn.execute(f'SELECT COUNT(*) FROM {t}').fetchone()[0]  # noqa: S608
            for t in ('podcasts', 'episodes', 'profile_follows', 'auto_process_queue', 'client_feed_additions', 'client_events')]


def test_a_preview_returns_the_show_and_its_recent_episodes_and_stores_nothing(client, db, device, served):
    """POST /client/feeds/preview: show details and recent episodes for a feed URL, nothing stored or processed."""
    served.feeds[FEED_URL] = FakeResponse(feed_xml())
    before = table_counts(db)
    with patch('client_api.feed_add.start_refresh') as refresh:
        response = post_preview(client, device, FEED_URL)
    assert_response_conforms('post', PREVIEW, response)
    body = response.get_json()
    assert (body['title'], body['author'], body['description'], body['feedUrl']) == ('Preview Show', 'Example Host', 'About the show', FEED_URL)
    assert body['artworkUrl'] == 'https://cdn.example.com/art.jpg' and body['onServer'] is False
    assert body['showKey'] == derived_guid(FEED_URL)
    assert [e['title'] for e in body['episodes']] == [f'Episode {i}' for i in range(5, -1, -1)]
    assert all(len(e['episodeId']) == 12 and e['durationSeconds'] for e in body['episodes'])
    assert table_counts(db) == before
    refresh.assert_not_called()


def test_a_preview_lists_at_most_twenty_of_the_newest_items(client, db, device, served):
    served.feeds[FEED_URL] = FakeResponse(feed_xml(items=25))
    episodes = post_preview(client, device, FEED_URL).get_json()['episodes']
    assert len(episodes) == preview_mod.EPISODE_COUNT


def test_a_feed_the_server_already_holds_at_the_address_is_on_the_server_with_its_own_key(client, db, device, served):
    db.create_podcast('held-show', FEED_URL, 'Held')
    db.update_podcast('held-show', source_guid='0f1e2d3c-4b5a-4968-8776-655443322110', source_guid_status='declared')
    served.feeds[FEED_URL] = FakeResponse(feed_xml())
    body = post_preview(client, device, FEED_URL).get_json()
    assert body['onServer'] is True and body['showKey'] == '0f1e2d3c-4b5a-4968-8776-655443322110'


def test_a_declared_guid_of_an_unverified_feed_never_claims_a_show_on_the_server(client, db, device, served):
    held_guid = '0f1e2d3c-4b5a-4968-8776-655443322110'
    db.create_podcast('held-show', 'https://other.example.com/held.xml', 'Held')
    db.update_podcast('held-show', source_guid=held_guid, source_guid_status='declared')
    served.feeds[FEED_URL] = FakeResponse(feed_xml(guid=held_guid))
    body = post_preview(client, device, FEED_URL).get_json()
    assert body['onServer'] is False and body['showKey'] == derived_guid(FEED_URL) != held_guid


def test_an_address_judged_private_has_no_key(client, db, device, served):
    url = 'https://feeds.example.com:8443/member.xml'
    served.feeds[url] = FakeResponse(feed_xml(), url=url)
    body = post_preview(client, device, url).get_json()
    assert body['showKey'] is None and body['feedUrl'] == url


def hosts(monkeypatch, table):
    """Resolve names from a table, as the address of each."""
    def resolve(host, port):
        if host not in table:
            raise socket.gaierror(socket.EAI_NONAME, 'unknown')
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, '', (table[host], port))]

    monkeypatch.setattr('utils.url._resolve_with_retry', resolve)


REFUSED = ['http://127.0.0.1/feed.xml', 'http://localhost/feed.xml', 'http://[::1]/feed.xml', 'http://169.254.169.254/latest/meta-data/',
           'http://10.0.0.5/feed.xml', 'http://192.168.1.2/feed.xml', 'http://metadata.google.internal/feed.xml', 'file:///etc/passwd',
           'ftp://feeds.example.com/feed.xml']


@pytest.mark.parametrize('allow_private', ['', 'true'])
@pytest.mark.parametrize('url', REFUSED)
def test_a_preview_never_connects_to_a_local_address_even_when_the_operator_allowed_private_feed_hosts(
        client, db, device, monkeypatch, url, allow_private):
    monkeypatch.setenv('MINUSPOD_ALLOW_PRIVATE_FEED_HOSTS', allow_private)
    hosts(monkeypatch, {'localhost': '127.0.0.1', 'metadata.google.internal': '169.254.169.254', 'feeds.example.com': '93.184.216.34'})
    connects = []
    monkeypatch.setattr(socket, 'create_connection', lambda *a, **k: connects.append(a) or pytest.fail('connected'))
    monkeypatch.setattr(requests.adapters.HTTPAdapter, 'send', lambda *a, **k: connects.append(a) or pytest.fail('sent'))
    response = post_preview(client, device, url)
    assert response.status_code == 400 and response.get_json()['error'] in CATEGORY_TEXT.values()
    assert connects == []


@pytest.mark.parametrize('allow_private', ['', 'true'])
@pytest.mark.parametrize('target', ['http://169.254.169.254/latest/', 'http://127.0.0.1:8000/api/v1/health',
                                    'https://lan.example.com/feed.xml', 'http://[::1]/feed.xml'])
def test_a_redirect_to_a_local_address_is_refused_and_never_followed(client, db, device, monkeypatch, target, allow_private):
    monkeypatch.setenv('MINUSPOD_ALLOW_PRIVATE_FEED_HOSTS', allow_private)
    monkeypatch.setenv('SSRF_IP_PINNING', 'false')
    hosts(monkeypatch, {'feeds.example.com': '93.184.216.34', 'lan.example.com': '10.0.0.5'})
    sent = []

    def send(self, request, **kwargs):
        sent.append(request.url)
        reply = requests.Response()
        reply.status_code, reply.url, reply.request, reply.raw = 302, request.url, request, io.BytesIO(b'')
        reply.headers['Location'] = target
        reply._content = b''
        return reply

    monkeypatch.setattr(requests.adapters.HTTPAdapter, 'send', send)
    response = post_preview(client, device, FEED_URL)
    assert response.status_code == 400 and response.get_json()['error'] == CATEGORY_TEXT['blocked_address']
    assert sent == [FEED_URL]


def test_a_preview_asks_for_the_public_only_tier_with_its_own_small_bounds(client, db, device, served):
    served.feeds[FEED_URL] = FakeResponse(feed_xml())
    post_preview(client, device, FEED_URL)
    [(url, kwargs)] = served.sent
    assert url == FEED_URL and kwargs['trust'] is URLTrust.FEED_CONTENT and kwargs['stream'] is True
    assert kwargs['timeout'] == preview_mod.PREVIEW_TIMEOUT_SECONDS <= 10 and kwargs['max_redirects'] == preview_mod.PREVIEW_MAX_REDIRECTS
    assert kwargs['deadline'] is not None


def test_a_failing_preview_leaves_the_circuit_breaker_of_the_host_as_a_feed_refresh_sees_it(client, db, device, served):
    breaker = rss_parser._get_rss_circuit_breaker(FEED_URL)
    breaker.reset()
    for _ in range(12):
        assert post_preview(client, device, FEED_URL).status_code == 400
    assert breaker.state == 'closed' and breaker._failure_count == 0
    served.feeds[FEED_URL] = FakeResponse('<html>no</html>', content_type='text/html')
    assert post_preview(client, device, FEED_URL).status_code == 400
    served.feeds[FEED_URL] = FakeResponse(feed_xml())
    breaker.record_failure()
    breaker.record_failure()
    post_preview(client, device, FEED_URL)
    assert breaker._failure_count == 2
    breaker.reset()


def test_an_open_breaker_for_the_host_does_not_stop_a_preview(client, db, device, served):
    breaker = rss_parser._get_rss_circuit_breaker(FEED_URL)
    for _ in range(6):
        breaker.record_failure()
    served.feeds[FEED_URL] = FakeResponse(feed_xml())
    try:
        assert post_preview(client, device, FEED_URL).status_code == 200
    finally:
        breaker.reset()


def test_an_error_names_only_a_fixed_category_and_nothing_of_the_fetch(client, db, device, served, caplog):
    secret = 'https://feeds.example.com/private.xml?token=tok3n-s3cret'
    served.feeds[secret] = FakeResponse('<html>secret-upstream-body</html>', status=500)
    with caplog.at_level('DEBUG'):
        replies = [post_preview(client, device, secret), post_preview(client, device, 'https://feeds.example.com/nope.xml')]
    for reply in replies:
        assert reply.status_code == 400 and reply.get_json()['error'] in CATEGORY_TEXT.values()
        assert_response_conforms('post', PREVIEW, reply, status=400)
        for leak in ('tok3n', 'secret-upstream-body', 'secret-detail', 'HTTPSConnectionPool', '500'):
            assert leak not in reply.get_data(as_text=True)
    assert 'tok3n' not in caplog.text and 'secret-upstream-body' not in caplog.text and 'secret-detail' not in caplog.text


def test_a_body_over_the_size_cap_or_a_page_that_is_not_a_feed_is_refused(client, db, device, served, monkeypatch):
    monkeypatch.setattr(preview_mod, 'PREVIEW_MAX_BYTES', 2000)
    served.feeds[FEED_URL] = FakeResponse(feed_xml(items=20))
    assert post_preview(client, device, FEED_URL).get_json()['error'] == CATEGORY_TEXT['not_a_feed']
    monkeypatch.setattr(preview_mod, 'PREVIEW_MAX_BYTES', 5 * 1024 * 1024)
    served.feeds[FEED_URL] = FakeResponse('<html><body>hello</body></html>')
    assert post_preview(client, device, FEED_URL).get_json()['error'] == CATEGORY_TEXT['not_a_feed']


def test_a_slow_host_answers_the_timeout_category(client, db, device, served):
    def slow():
        raise requests.exceptions.ReadTimeout('timed out')

    served.feeds[FEED_URL] = slow
    assert post_preview(client, device, FEED_URL).get_json()['error'] == CATEGORY_TEXT['timeout']


def test_a_preview_needs_a_device_token_and_a_feed_address(client, db, device, served):
    assert client.post(f'{BASE}/feeds/preview', json={'sourceUrl': FEED_URL}).status_code == 401
    for body in ({}, {'sourceUrl': 5}, {'sourceUrl': 'https://example.com/' + 'a' * 2100}, {'sourceUrl': ''}, [FEED_URL]):
        assert client.post(f'{BASE}/feeds/preview', json=body, headers=device()).status_code == 400
    assert client.post(f'{BASE}/feeds/preview', data='not json', headers=device()).status_code == 400


def test_a_preview_counts_toward_the_search_allowance(client, db, device, served):
    enable_limits()
    served.feeds[FEED_URL] = lambda: FakeResponse(feed_xml(items=1))
    environ = {'REMOTE_ADDR': '8.8.4.4'}
    codes = [post_preview(client, device, FEED_URL, environ_base=environ).status_code for _ in range(31)]
    assert codes[:30] == [200] * 30 and codes[30] == 429
    assert_response_conforms('post', PREVIEW, post_preview(client, device, FEED_URL, environ_base=environ), status=429)


def seed_feed(db, slug, *, follow_for=None, url=None, channel_extras=None, route='minuspod'):
    pid = db.create_podcast(slug, url or f'https://example.com/{slug}.xml', slug.title(), follow=False)
    if channel_extras is not None:
        db.update_podcast(slug, channel_extras=json.dumps(channel_extras))
    if follow_for:
        db.follow_show(follow_for, pid, route)
    return pid


def person_tag(name, **attrs):
    shown = ''.join(f' {k}="{v}"' for k, v in attrs.items())
    return f'<podcast:person{shown}>{name}</podcast:person>'


def seed_episode(db, slug, episode_id, published, *, persons=(), raw=None, link=None, title=None):
    db.upsert_episode(slug, episode_id, title=title or f'Episode {episode_id}', original_url=f'https://cdn.example.com/{episode_id}.mp3',
                      published_at=published, status='discovered')
    extras = raw if raw is not None else (json.dumps({'x': ''.join(persons), 'ns': {}}) if persons else None)
    conn = db.get_connection()
    conn.execute('UPDATE episodes SET item_extras = ?, item_link = ? WHERE episode_id = ?', (extras, link, episode_id))
    conn.commit()


def feed_of(slug):
    return f'{BASE}/feeds/{slug}'


PEOPLE = '/client/people/episodes'


def people_get(client, device, query, **kwargs):
    return client.get(f'{BASE}/people/episodes?{query}', headers=device(), **kwargs)


@pytest.fixture
def people(db):
    owner = db.first_profile_id()
    seed_feed(db, 'first-show', follow_for=owner)
    seed_feed(db, 'second-show', follow_for=owner)
    seed_feed(db, 'hidden-show')
    ada = person_tag('Ada Example', role='host', href='https://example.com/ada', img='https://example.com/ada.jpg')
    seed_episode(db, 'first-show', 'aaaaaaaaaa01', '2026-03-01T00:00:00Z', persons=[ada, person_tag('Bo Other', role='guest')])
    seed_episode(db, 'first-show', 'aaaaaaaaaa02', '2026-01-01T00:00:00Z', persons=[person_tag('Bo Other')])
    seed_episode(db, 'second-show', 'bbbbbbbbbb01', '2026-02-01T00:00:00Z', persons=[person_tag('ADA EXAMPLE', href='https://example.com/ada')])
    seed_episode(db, 'second-show', 'bbbbbbbbbb02', '2026-02-15T00:00:00Z')
    seed_episode(db, 'hidden-show', 'cccccccccc01', '2026-02-20T00:00:00Z', persons=[ada])
    return owner


def test_a_person_search_returns_episodes_from_two_shows_and_none_from_a_show_the_profile_does_not_follow(client, db, device, people):
    """A person search returns episodes from two shows that name the same person, and none from a show that the profile does not follow."""
    response = people_get(client, device, 'name=ada%20example')
    assert_response_conforms('get', PEOPLE, response)
    body = response.get_json()
    assert [(e['slug'], e['episodeId']) for e in body['episodes']] == [('first-show', 'aaaaaaaaaa01'), ('second-show', 'bbbbbbbbbb01')]
    assert body['nextCursor'] is None
    assert body['episodes'][0]['persons'][0] == {'name': 'Ada Example', 'role': 'host', 'group': None,
                                                 'img': 'https://example.com/ada.jpg', 'href': 'https://example.com/ada'}


def test_a_person_search_is_exact_by_name_and_by_href(client, db, device, people):
    ids = lambda q: [e['episodeId'] for e in people_get(client, device, q).get_json()['episodes']]  # noqa: E731
    assert ids('name=Ada') == [] and ids('name=Example') == [] and ids('name=Ada%20Example%20') != []
    assert ids('href=https://example.com/ada') == ['aaaaaaaaaa01', 'bbbbbbbbbb01']
    assert ids('href=https://example.com/ad') == [] and ids('href=https://example.com/ADA') == []
    assert ids('name=bo%20other&href=https://example.com/ada') == []
    assert ids('name=ada%20example&href=https://example.com/ada') == ['aaaaaaaaaa01', 'bbbbbbbbbb01']


def test_a_person_search_of_one_profile_never_returns_a_show_only_another_profile_follows(client, db, device, people):
    other = db.create_profile('second.user', 'Second')['id']
    db.follow_show(other, db.get_podcast_row('hidden-show')['id'], 'minuspod')
    mine = people_get(client, device, 'name=ada%20example').get_json()['episodes']
    assert 'cccccccccc01' not in [e['episodeId'] for e in mine]
    theirs = client.get(f'{BASE}/people/episodes?name=ada%20example', headers=device('tablet', other)).get_json()['episodes']
    assert [e['episodeId'] for e in theirs] == ['cccccccccc01']


def test_a_person_search_needs_a_criterion_a_token_and_a_valid_page(client, db, device, people):
    assert client.get(f'{BASE}/people/episodes?name=x').status_code == 401
    for query in ('', 'name=', 'name=' + 'a' * 201, 'href=' + 'h' * 2049, 'name=x&limit=0', 'name=x&limit=201', 'name=x&cursor=junk'):
        response = people_get(client, device, query)
        assert response.status_code == 400 and response.get_json()['error'], query


def test_a_person_search_pages_with_a_cursor_and_a_bounded_scan(client, db, device, people, monkeypatch):
    first = people_get(client, device, 'name=bo%20other&limit=1').get_json()
    assert [e['episodeId'] for e in first['episodes']] == ['aaaaaaaaaa01'] and first['nextCursor']
    second = people_get(client, device, f'name=bo%20other&limit=1&cursor={first["nextCursor"]}').get_json()
    assert [e['episodeId'] for e in second['episodes']] == ['aaaaaaaaaa02']
    monkeypatch.setattr('client_api.search.PERSON_SCAN_LIMIT', 1)
    seen, cursor = [], ''
    for _ in range(5):
        page = people_get(client, device, 'name=bo%20other&limit=50' + cursor).get_json()
        seen += [e['episodeId'] for e in page['episodes']]
        if page['nextCursor'] is None:
            break
        cursor = f'&cursor={page["nextCursor"]}'
    assert seen == ['aaaaaaaaaa01', 'aaaaaaaaaa02']


def test_a_person_search_reads_at_most_the_scan_cap_of_episodes_in_a_fixed_number_of_queries(client, db, device, monkeypatch):
    owner = db.first_profile_id()

    def statements(tag, shows, episodes):
        for n in range(shows):
            seed_feed(db, f'count-{tag}-{n}', follow_for=owner)
            for m in range(episodes):
                seed_episode(db, f'count-{tag}-{n}', f'{tag}{n:02x}{m:08x}', f'2026-01-{m % 28 + 1:02d}T00:00:00Z', persons=[person_tag('Ada Example')])
        people_get(client, device, 'name=ada%20example&limit=5')
        seen = []
        conn = db.get_connection()
        conn.set_trace_callback(seen.append)
        try:
            response = people_get(client, device, 'name=ada%20example&limit=5')
        finally:
            conn.set_trace_callback(None)
        assert response.status_code == 200
        return len(seen)

    small = statements('a', 2, 3)
    large = statements('b', 8, 20)
    assert large == small


def test_entities_in_stored_item_extras_are_not_expanded(client, db, device):
    seed_feed(db, 'evil-show', follow_for=db.first_profile_id())
    lol = '<!DOCTYPE r [<!ENTITY a "lol"><!ENTITY b "&a;&a;&a;&a;&a;&a;&a;&a;&a;&a;"><!ENTITY c "&b;&b;&b;&b;&b;&b;&b;&b;&b;&b;">]>'
    xxe = '<!DOCTYPE r [<!ENTITY x SYSTEM "file:///etc/passwd">]>'
    seed_episode(db, 'evil-show', 'dddddddddd01', '2026-01-01T00:00:00Z', raw=json.dumps({'x': f'{lol}<podcast:person>&c;</podcast:person>', 'ns': {}}))
    seed_episode(db, 'evil-show', 'dddddddddd02', '2026-01-02T00:00:00Z', raw=json.dumps({'x': f'{xxe}<podcast:person>&x;</podcast:person>', 'ns': {}}))
    seed_episode(db, 'evil-show', 'dddddddddd03', '2026-01-03T00:00:00Z', raw=json.dumps({'x': person_tag('Fine Person'), 'ns': {}}))
    response = client.get(f'{BASE}/feeds/evil-show/episodes', headers=device())
    by_id = {e['episodeId']: e for e in response.get_json()['episodes']}
    assert by_id['dddddddddd01']['persons'] == [] and by_id['dddddddddd02']['persons'] == []
    assert [p['name'] for p in by_id['dddddddddd03']['persons']] == ['Fine Person']
    assert 'root:' not in response.get_data(as_text=True) and 'lollol' not in response.get_data(as_text=True)
    assert people_get(client, device, 'name=lol').get_json()['episodes'] == []


def test_a_person_url_that_is_not_http_is_returned_as_null_and_nothing_is_rewritten(client, db, device):
    seed_feed(db, 'urls-show', follow_for=db.first_profile_id())
    seed_episode(db, 'urls-show', 'eeeeeeeeee01', '2026-01-01T00:00:00Z',
                 persons=[person_tag('Odd Person', href='javascript:alert(1)', img='https://pics.example.org/a.png?k=1')])
    [person] = client.get(f'{BASE}/feeds/urls-show/episodes', headers=device()).get_json()['episodes'][0]['persons']
    assert person['href'] is None and person['img'] == 'https://pics.example.org/a.png?k=1'


def test_library_shows_carry_persons_podroll_and_funding_from_the_channel(client, db, device):
    """Persons, podroll and funding on the library show, read from the stored channel tags."""
    extras = {'persons': [{'name': 'Ada Example', 'role': 'host', 'group': None, 'img': None, 'href': 'https://example.com/ada'}],
              'podroll': [{'feedGuid': '11111111-1111-4111-8111-111111111111', 'feedUrl': 'https://other.example.com/feed.xml'}],
              'funding': [{'url': 'https://donate.example.com/x', 'text': 'Support the show'}]}
    seed_feed(db, 'rich-show', follow_for=db.first_profile_id(), channel_extras=extras)
    response = client.get(f'{BASE}/library', headers=device())
    assert_response_conforms('get', '/client/library', response)
    [show] = response.get_json()['shows']
    assert show['persons'] == extras['persons'] and show['podroll'] == extras['podroll'] and show['funding'] == extras['funding']
    bare = client.get(feed_of('rich-show'), headers=device())
    assert_response_conforms('get', '/client/feeds/{slug}', bare)


def test_stored_channel_fields_are_cleaned_again_before_they_are_returned(client, db, device):
    extras = {'persons': [{'name': 'Ok', 'href': 'file:///etc/passwd'}, {'name': ''}, 'junk'],
              'podroll': [{'feedUrl': 'javascript:1'}, {'feedGuid': 'g' * 500}],
              'funding': [{'url': 'ftp://x.example.com/', 'text': 't'}, {'url': 'https://donate.example.com/', 'text': 'x' * 900}]}
    seed_feed(db, 'dirty-show', follow_for=db.first_profile_id(), channel_extras=extras)
    [show] = client.get(f'{BASE}/library', headers=device()).get_json()['shows']
    assert show['persons'] == [{'name': 'Ok', 'role': None, 'group': None, 'img': None, 'href': None}]
    assert show['podroll'] == [{'feedGuid': 'g' * 100}]
    assert show['funding'] == [{'url': 'https://donate.example.com/', 'text': 'x' * 200}]


SEARCH = '/client/search'


def seed_transcript(db, slug, episode_id, text, *, cuts=None, version=None):
    db.save_episode_details(slug, episode_id, transcript_text=text)
    db.save_original_transcript(slug, episode_id, text)
    if cuts is not None:
        db.save_chapters_and_applied_cuts(slug, episode_id, '{"chapters": []}', cuts)
    if version is not None:
        db.upsert_episode(slug, episode_id, status='processed', processed_version=version,
                          processed_file=f'{slug}/{episode_id}_v{version}.mp3')
    db.index_episodes([(episode_id, slug)])


def timed(*lines):
    return '\n'.join(f'[00:{int(start) // 60:02d}:{start % 60:06.3f} --> 00:{int(start) // 60:02d}:{start % 60 + 4:06.3f}] {words}'
                     for start, words in lines)


def search_get(client, device, query, **kwargs):
    return client.get(f'{BASE}/search?{query}', headers=device(), **kwargs)


@pytest.fixture
def library(db):
    owner = db.first_profile_id()
    seed_feed(db, 'talk-show', follow_for=owner)
    seed_feed(db, 'other-show')
    seed_episode(db, 'talk-show', 'ffffffffff01', '2026-03-01T00:00:00Z', title='Lighthouse keepers')
    seed_episode(db, 'talk-show', 'ffffffffff02', '2026-02-01T00:00:00Z', title='Gardening')
    seed_episode(db, 'other-show', 'ffffffffff03', '2026-02-02T00:00:00Z', title='Lighthouse tour')
    seed_transcript(db, 'talk-show', 'ffffffffff02', timed((0, 'Welcome to the show'), (100, 'Today the lighthouse keeper speaks'),
                                                          (200, 'Goodbye')),
                    cuts=[{'start': 50.0, 'end': 80.0, 'replacement_duration': 0.0}], version=3)
    seed_transcript(db, 'other-show', 'ffffffffff03', timed((10, 'The lighthouse in another show')))
    return owner


def test_a_search_returns_title_hits_and_transcript_hits_with_a_position_on_the_current_cut(client, db, device, library):
    """GET /client/search: each transcript hit has a position in seconds on the current cut and the media version."""
    response = search_get(client, device, 'q=lighthouse')
    assert_response_conforms('get', SEARCH, response)
    hits = response.get_json()['hits']
    assert [(h['type'], h['episode']['episodeId']) for h in hits] == [('episode', 'ffffffffff01'), ('transcript', 'ffffffffff02')]
    spoken = hits[1]
    assert spoken['positionSeconds'] == 70.0 and spoken['mediaVersion'] == 3
    assert 'lighthouse' in spoken['snippet'].lower() and '\x02' not in spoken['snippet'] and '<' not in spoken['snippet']
    assert 'positionSeconds' not in hits[0] and hits[1]['episode']['slug'] == 'talk-show'


def test_a_position_inside_a_removed_span_is_the_first_moment_after_it(client, db, device, library):
    seed_episode(db, 'talk-show', 'ffffffffff04', '2026-01-05T00:00:00Z', title='Tides')
    seed_transcript(db, 'talk-show', 'ffffffffff04', timed((60, 'the lighthouse keeper is inside the cut')),
                    cuts=[{'start': 50.0, 'end': 80.0, 'replacement_duration': 0.0}], version=2)
    hit = next(h for h in search_get(client, device, 'q=lighthouse').get_json()['hits'] if h['episode']['episodeId'] == 'ffffffffff04')
    assert hit['positionSeconds'] == 50.0 and hit['mediaVersion'] == 2


def test_an_episode_with_no_cut_has_a_position_on_the_original_and_no_media_version(client, db, device, library):
    seed_transcript(db, 'talk-show', 'ffffffffff01', timed((30, 'a lighthouse appears')))
    hit = next(h for h in search_get(client, device, 'q=lighthouse').get_json()['hits']
               if h['type'] == 'transcript' and h['episode']['episodeId'] == 'ffffffffff01')
    assert hit['positionSeconds'] == 30.0 and 'mediaVersion' not in hit


def test_a_transcript_without_timing_or_without_a_matching_segment_has_a_hit_without_a_position(client, db, device, library):
    seed_transcript(db, 'talk-show', 'ffffffffff01', 'plain text about a lighthouse with no timing at all')
    hits = search_get(client, device, 'q=lighthouse').get_json()['hits']
    spoken = next(h for h in hits if h['type'] == 'transcript')
    assert 'positionSeconds' not in spoken and 'mediaVersion' not in spoken
    assert_response_conforms('get', SEARCH, search_get(client, device, 'q=lighthouse'))


def test_a_transcript_search_for_one_profile_returns_no_hit_from_a_show_that_only_another_profile_follows(client, db, device, library):
    """Transcript search for one profile returns no hit from a show that only another profile follows."""
    other = db.create_profile('second.user', 'Second')['id']
    db.follow_show(other, db.get_podcast_row('other-show')['id'], 'minuspod')
    mine = search_get(client, device, 'q=lighthouse').get_json()['hits']
    assert {h['episode']['slug'] for h in mine} == {'talk-show'}
    theirs = client.get(f'{BASE}/search?q=lighthouse', headers=device('tablet', other)).get_json()['hits']
    assert {h['episode']['slug'] for h in theirs} == {'other-show'}


@pytest.mark.parametrize('query', ['a" OR "b', '*', 'NEAR(', 'title:secret', '"unbalanced', 'a AND', '- b', '^x', '(', "it's", 'x" ) OR (y',
                                   '\\', '%', 'content_type:pattern', '{title body}: lighthouse', 'lighthouse*', '" "'])
def test_fts_operators_and_quotes_in_a_query_are_text_and_never_an_error(client, db, device, library, query):
    response = client.get(f'{BASE}/search', query_string={'q': query}, headers=device())
    assert response.status_code == 200, query
    assert all(h['episode']['slug'] == 'talk-show' for h in response.get_json()['hits'])


def test_an_operator_word_does_not_widen_a_search(client, db, device, library):
    assert search_get(client, device, 'q=zzzzqx%20OR%20lighthouse').get_json()['hits'] == []
    assert search_get(client, device, 'q=title%3Alighthouse').get_json()['hits'] == []


def test_a_search_needs_a_token_a_query_and_a_valid_limit(client, db, device, library):
    assert client.get(f'{BASE}/search?q=x').status_code == 401
    for query in ('', 'q=', 'q=%20%20', 'q=' + 'a' * 201, 'q=x&limit=0', 'q=x&limit=201', 'q=x&limit=abc'):
        response = search_get(client, device, query)
        assert response.status_code == 400 and response.get_json()['error'], query


def test_the_limit_bounds_the_hits_and_the_transcript_hits_are_capped(client, db, device, library, monkeypatch):
    for n in range(4):
        seed_episode(db, 'talk-show', f'ffffffffe{n:03d}', f'2026-01-1{n}T00:00:00Z', title=f'Episode {n}')
        seed_transcript(db, 'talk-show', f'ffffffffe{n:03d}', timed((5, 'the lighthouse again')))
    assert len(search_get(client, device, 'q=lighthouse&limit=3').get_json()['hits']) == 3
    monkeypatch.setattr('client_api.search.TRANSCRIPT_HIT_LIMIT', 2)
    kinds = [h['type'] for h in search_get(client, device, 'q=lighthouse&limit=50').get_json()['hits']]
    assert kinds.count('transcript') == 2 and kinds.count('episode') == 1


def statements_of(db, call):
    seen = []
    conn = db.get_connection()
    conn.set_trace_callback(lambda sql: seen.append(sql) if sql.lstrip().upper().startswith(('SELECT', 'WITH', 'INSERT', 'UPDATE')) and 'FROM settings' not in sql else None)
    try:
        call()
    finally:
        conn.set_trace_callback(None)
    return seen


def test_a_search_makes_a_fixed_number_of_queries_and_reads_the_transcripts_in_one(client, db, device, library):
    owner = library

    def grow(tag, shows, episodes):
        for n in range(shows):
            slug = f'grow-{tag}-{n}'
            seed_feed(db, slug, follow_for=owner)
            for m in range(episodes):
                ident = f'{tag}{n:02x}{m:08x}'
                seed_episode(db, slug, ident, f'2026-01-{m % 28 + 1:02d}T00:00:00Z', title='Lighthouse special')
                seed_transcript(db, slug, ident, timed((3 * m, 'lighthouse keeper speaks')))
        search_get(client, device, 'q=lighthouse&limit=200')
        return statements_of(db, lambda: search_get(client, device, 'q=lighthouse&limit=200'))

    small = grow('a', 2, 3)
    large = grow('b', 8, 15)
    assert len(large) == len(small)
    assert sum('original_transcript_text' in sql for sql in large) == sum('original_transcript_text' in sql for sql in small) == 1


def test_only_the_first_transcript_hits_get_a_position_and_each_transcript_is_read_alone(client, db, device, library, monkeypatch):
    seed_feed(db, 'many-show', follow_for=library)
    for n in range(30):
        seed_episode(db, 'many-show', f'eeeeeeee{n:03x}', f'2026-02-{n % 28 + 1:02d}T00:00:00Z', title=f'Episode {n}')
        seed_transcript(db, 'many-show', f'eeeeeeee{n:03x}', timed((5, 'the harbour lighthouse')))
    asked, yielded = [], [0]
    real = type(db).iter_transcripts_for_positions

    def counting(self, row_ids):
        asked.append(len(list(row_ids)))
        for item in real(self, row_ids):
            yielded[0] += 1
            yield item

    monkeypatch.setattr(type(db), 'iter_transcripts_for_positions', counting)
    hits = search_get(client, device, 'q=lighthouse&limit=200').get_json()['hits']
    hits = [h for h in hits if h['type'] == 'transcript']
    assert len(hits) == search_mod.TRANSCRIPT_HIT_LIMIT == 25
    assert asked == [search_mod.POSITION_LIMIT] and yielded[0] == search_mod.POSITION_LIMIT == 10
    assert sum('positionSeconds' in h for h in hits) == 10 and all('positionSeconds' in h for h in hits[:10])


def test_a_search_counts_toward_the_search_allowance(client, db, device, library):
    enable_limits()
    environ = {'REMOTE_ADDR': '8.8.4.4'}
    codes = [search_get(client, device, 'q=lighthouse', environ_base=environ).status_code for _ in range(31)]
    assert codes[:30] == [200] * 30 and codes[30] == 429


def test_the_library_list_with_the_new_fields_makes_a_fixed_number_of_queries(client, db, device):
    owner = db.first_profile_id()
    extras = {'persons': [{'name': 'Ada', 'role': None, 'group': None, 'img': None, 'href': None}],
              'podroll': [], 'funding': [{'url': 'https://donate.example.com/x', 'text': 'Help'}]}

    def library_statements(tag, shows):
        for n in range(shows):
            seed_feed(db, f'lib-{tag}-{n}', follow_for=owner, channel_extras=extras)
        client.get(f'{BASE}/library', headers=device())
        return len(statements_of(db, lambda: client.get(f'{BASE}/library', headers=device())))

    assert library_statements('a', 2) == library_statements('b', 12)


SHARE = '/client/feeds/{slug}/episodes/{episode_id}/share'


def share_get(client, device, slug='share-show', episode_id='aaaaaaaaaa01', query=''):
    return client.get(f'{BASE}/feeds/{slug}/episodes/{episode_id}/share{query}', headers=device())


@pytest.fixture
def shared(db):
    pid = seed_feed(db, 'share-show', follow_for=db.first_profile_id())
    db.update_podcast('share-show', website_url='https://example.com/the-show')
    seed_episode(db, 'share-show', 'aaaaaaaaaa01', '2026-03-01T00:00:00Z', link='https://example.com/the-show/episode-one')
    seed_episode(db, 'share-show', 'aaaaaaaaaa02', '2026-03-02T00:00:00Z')
    return pid


def test_a_share_link_is_the_publishers_episode_page_and_show_page(client, db, device, shared):
    """GET /client/feeds/{slug}/episodes/{id}/share: the publisher's public link for the show, the episode, or a timestamp."""
    response = share_get(client, device)
    assert_response_conforms('get', SHARE, response)
    assert response.get_json() == {'url': 'https://example.com/the-show/episode-one', 'showUrl': 'https://example.com/the-show'}
    assert share_get(client, device, query='?t=0').get_json()['url'] == 'https://example.com/the-show/episode-one'


def set_link(db, link):
    conn = db.get_connection()
    conn.execute("UPDATE episodes SET item_link = ? WHERE episode_id = 'aaaaaaaaaa01'", (link,))
    conn.commit()


def test_a_share_position_does_not_change_the_link(client, db, device, shared):
    plain = share_get(client, device).get_json()
    assert share_get(client, device, query='?t=120').get_json() == plain
    assert share_get(client, device, query='?t=754.9').get_json() == plain


def test_a_stored_link_with_a_fragment_is_returned_as_before(client, db, device, shared):
    set_link(db, 'https://example.com/the-show/episode-one#comments')
    plain = share_get(client, device).get_json()['url']
    assert share_get(client, device, query='?t=30').get_json()['url'] == plain
    assert plain is None


@pytest.mark.parametrize('query', ['?t=-1', '?t=abc', '?t=nan', '?t=inf'])
def test_an_invalid_share_position_is_400(client, db, device, shared, query):
    assert share_get(client, device, query=query).status_code == 400


def test_an_episode_without_a_stored_link_has_a_null_url_and_the_show_page(client, db, device, shared):
    body = share_get(client, device, episode_id='aaaaaaaaaa02').get_json()
    assert body == {'url': None, 'showUrl': 'https://example.com/the-show'}
    assert_response_conforms('get', SHARE, share_get(client, device, episode_id='aaaaaaaaaa02'))


def test_a_feed_whose_address_is_not_positively_public_has_no_share_link(client, db, device, shared):
    db.update_podcast('share-show', source_guid_status='private')
    assert share_get(client, device).get_json() == {'url': None, 'showUrl': None}
    db.update_podcast('share-show', source_guid_status='derived', source_url='https://feeds.example.com:8443/member.xml')
    assert share_get(client, device).get_json() == {'url': None, 'showUrl': None}


@pytest.mark.parametrize('link', [
    'http://localhost/ep', 'https://localhost:8000/api/v1/feeds/share-show/episodes/aaaaaaaaaa01.mp3',
    'https://pods.example.net/feeds/share-show?key=abcd1234', 'https://pods.example.net/ep?x=' + 'a1' * 32,
    'javascript:alert(1)', 'ftp://example.com/ep', 'https://example.com/' + 'p' * 2100, 'https://10.0.0.5/ep',
    'https://example.com/ep?token=Zx81kqPp20LmNn93aBcD', 'file:///etc/passwd'])
def test_a_link_of_this_server_or_with_a_key_or_not_http_is_never_passed_on(client, db, device, shared, link):
    db.set_setting('base_url', 'https://pods.example.net', is_default=False)
    db.get_connection().execute("UPDATE episodes SET item_link = ? WHERE episode_id = 'aaaaaaaaaa01'", (link,))
    db.get_connection().commit()
    db.update_podcast('share-show', website_url=link)
    body = share_get(client, device).get_json()
    assert body == {'url': None, 'showUrl': None}


def test_the_server_address_and_the_media_address_are_not_returned_as_the_publishers_link(client, db, device, shared):
    db.set_setting('base_url', 'https://pods.example.net', is_default=False)
    db.set_setting('media_base_url', 'https://media.example.org', is_default=False)
    for link in ('https://pods.example.net/show', 'https://PODS.example.net:8443/show', 'https://media.example.org/x'):
        db.get_connection().execute("UPDATE episodes SET item_link = ? WHERE episode_id = 'aaaaaaaaaa01'", (link,))
        db.get_connection().commit()
        assert share_get(client, device).get_json()['url'] is None, link
    db.set_setting('media_base_url', '', is_default=False)


def test_a_share_response_never_carries_a_feed_key_or_a_device_token(client, db, device, shared):
    db.set_setting('feed_auth_enabled', 'true', is_default=False)
    headers = device()
    response = client.get(f'{BASE}/feeds/share-show/episodes/aaaaaaaaaa01/share', headers=headers)
    text = response.get_data(as_text=True)
    assert headers['Authorization'].split()[1] not in text and 'key=' not in text and 'mpd_' not in text


def test_a_share_route_needs_a_token_and_a_known_episode_and_a_sound_position(client, db, device, shared):
    assert client.get(f'{BASE}/feeds/share-show/episodes/aaaaaaaaaa01/share').status_code == 401
    missing_feed = share_get(client, device, slug='no-such-show')
    assert missing_feed.status_code == 404 and missing_feed.get_json()['code'] == 'unknown_show'
    missing_episode = share_get(client, device, episode_id='ffffffffffff')
    assert missing_episode.status_code == 404 and missing_episode.get_json()['code'] == 'unknown_episode'
    for query in ('?t=-1', '?t=abc', '?t=nan'):
        assert share_get(client, device, query=query).status_code == 400, query


def test_the_share_route_is_in_the_library_allowance(client, db, device, shared):
    enable_limits()
    environ = {'REMOTE_ADDR': '8.8.4.4'}
    codes = [client.get(f'{BASE}/feeds/share-show/episodes/aaaaaaaaaa01/share', headers=device(), environ_base=environ).status_code
             for _ in range(61)]
    assert codes[:60] == [200] * 60 and codes[60] == 429
    assert client.get(f'{BASE}/library', headers=device(), environ_base=environ).status_code == 429


def test_a_preview_of_a_second_address_of_a_show_the_server_has_reports_it_on_the_server(client, db, device, served):
    db.create_podcast('held-show', 'https://other.example.com/held.xml', 'Held', follow=False)
    for i in range(3):
        db.upsert_episode('held-show', f'held-{i}', title=f'E{i}', original_url=f'https://cdn.example.com/{i}.mp3')
    served.feeds[FEED_URL] = FakeResponse(feed_xml())
    body = post_preview(client, device, FEED_URL).get_json()
    assert body['onServer'] is True and body['showKey'] == derived_guid('https://other.example.com/held.xml')


def test_a_preview_sharing_fewer_than_three_links_does_not_report_the_show(client, db, device, served):
    db.create_podcast('held-show', 'https://other.example.com/held.xml', 'Held', follow=False)
    for i in range(2):
        db.upsert_episode('held-show', f'held-{i}', title=f'E{i}', original_url=f'https://cdn.example.com/{i}.mp3')
    served.feeds[FEED_URL] = FakeResponse(feed_xml())
    assert post_preview(client, device, FEED_URL).get_json()['onServer'] is False
