"""Client discovery routes: directory search, charts, YouTube search, feed preview, library search, people and share links."""
import io
import socket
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
from client_api import charts, preview as preview_mod  # noqa: E402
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
