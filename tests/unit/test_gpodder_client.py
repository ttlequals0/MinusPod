"""gPodder client: stubbed transport, never raising."""
import base64
import json
from unittest.mock import patch

import pytest
import requests

import gpodder_client as gc
from utils.sync_http import normalize_server_url

BASE = 'https://sync.example.com'


class FakeResp:
    def __init__(self, status=200, body=b'{}'):
        self.status_code = status
        self._body = body
        self.headers = {}
        self.raw = None

    def iter_content(self, chunk_size=65536):
        yield self._body

    def close(self):
        pass


def _body(obj):
    return json.dumps(obj).encode()


@pytest.fixture
def post():
    with patch('utils.sync_http.safe_post') as m:
        m.return_value = FakeResp()
        yield m


@pytest.fixture
def get():
    with patch('utils.sync_http.safe_get') as m:
        m.return_value = FakeResp()
        yield m


@pytest.mark.parametrize('url', ['https://sync.example.com', 'http://192.168.1.5:8080',
                                 'http://localhost:8080', 'http://127.0.0.1', 'http://[::1]:80'])
def test_url_accepts(url):
    assert gc.valid_gpodder_server_url(url) is None


@pytest.mark.parametrize('url', ['http://sync.example.com', 'https://u:p@sync.example.com', 'ftp://x',
                                 'https://sync.example.com?a=1', 'https://sync.example.com#f', '',
                                 'http://169.254.169.254', 'https://', 'http://8.8.8.8'])
def test_url_refuses(url):
    assert gc.valid_gpodder_server_url(url)


def test_invalid_url_makes_no_request(post):
    r = gc.register_device('http://sync.example.com', 'alice', 'pw', 'dev')
    assert r.kind == 'invalid_url' and not r.ok
    post.assert_not_called()


def test_auth_header_utf8_and_no_redirects(post):
    gc.register_device(BASE, 'alice', 'p\u00e4ssw\u00f6rd', 'dev')
    kw = post.call_args.kwargs
    expected = 'Basic ' + base64.b64encode('alice:p\u00e4ssw\u00f6rd'.encode('utf-8')).decode()
    assert kw['headers']['Authorization'] == expected
    assert kw['max_redirects'] == 0
    assert kw['deadline'] is not None


@pytest.mark.parametrize('status,kind', [(200, 'ok'), (401, 'auth'), (403, 'auth'), (400, 'bad_request'),
                                         (404, 'not_found'), (301, 'redirect'), (308, 'redirect'), (429, 'retry'), (500, 'retry'), (503, 'retry')])
def test_status_kinds(get, status, kind):
    get.return_value = FakeResp(status, _body([]))
    r = gc.list_devices(BASE, 'alice', 'pw')
    assert r.kind == kind and r.status == status and r.ok == (kind == 'ok')


def test_connection_error_is_retry(get):
    get.side_effect = requests.ConnectionError('boom http://secret')
    r = gc.list_devices(BASE, 'alice', 'pw')
    assert r.kind == 'retry' and r.status is None and 'secret' not in r.detail


def test_timeout_is_retry(post):
    post.side_effect = requests.Timeout()
    assert gc.upload_changes(BASE, 'alice', 'pw', 'dev', [], []).kind == 'retry'


@pytest.mark.parametrize('urls,expected', [([[]], {}), ([], {}), ([['a', '']], {}), ([['a', 'a']], {}),
                                           ([['a', 'b']], {'a': 'b'}), ([['a', 'b'], ['c']], {'a': 'b'})])
def test_update_urls(post, urls, expected):
    post.return_value = FakeResp(200, _body({'timestamp': 1, 'update_urls': urls}))
    r = gc.upload_changes(BASE, 'alice', 'pw', 'dev', ['a'], [])
    assert r.ok and r.data == expected


def test_non_json_200_is_ok_empty(post):
    post.return_value = FakeResp(200, b'<html>')
    r = gc.upload_changes(BASE, 'alice', 'pw', 'dev', ['a'], [])
    assert r.ok and r.data == {}


def test_upload_payload(post):
    gc.upload_changes(BASE, 'alice', 'pw', 'dev', ['https://x/a'], ['https://x/b'])
    assert json.loads(post.call_args.kwargs['data']) == {'add': ['https://x/a'], 'remove': ['https://x/b']}


def test_register_retries_once_with_other(post):
    post.side_effect = [FakeResp(400), FakeResp(200)]
    r = gc.register_device(BASE, 'alice', 'pw', 'dev')
    assert r.ok and post.call_count == 2
    types = [json.loads(c.kwargs['data'])['type'] for c in post.call_args_list]
    assert types == ['server', 'other']


def test_register_400_twice_is_bad_request(post):
    post.return_value = FakeResp(400)
    assert gc.register_device(BASE, 'alice', 'pw', 'dev').kind == 'bad_request'
    assert post.call_count == 2


def test_list_devices_filters_and_ignores_extras(get):
    get.return_value = FakeResp(200, _body([{'id': 'a', 'caption': 'A', 'type': 'mobile', 'subscriptions': 3},
                                            'junk', {'caption': 'no id'}]))
    r = gc.list_devices(BASE, 'alice', 'pw')
    assert r.data == [{'id': 'a', 'caption': 'A', 'type': 'mobile'}]


def test_list_devices_non_list_is_empty_ok(get):
    get.return_value = FakeResp(200, _body({'x': 1}))
    r = gc.list_devices(BASE, 'alice', 'pw')
    assert r.ok and r.data == []


def test_path_is_encoded(post):
    gc.register_device(BASE + '/', 'al/ice', 'pw', 'a/b')
    url = post.call_args.args[0]
    assert url == f'{BASE}/api/2/devices/al%2Fice/a%2Fb.json'


def test_followed_redirect_error_is_redirect_not_retry(get):
    get.side_effect = requests.TooManyRedirects('Exceeded 0 redirects')
    r = gc.list_devices(BASE, 'alice', 'pw')
    assert r.kind == 'redirect' and not r.ok


@pytest.mark.parametrize('raw,expected', [
    ('https://Sync.Example.com/', 'https://sync.example.com'),
    ('HTTPS://sync.example.com//', 'https://sync.example.com'),
    ('https://sync.example.com:8443/Base/', 'https://sync.example.com:8443/Base'),
    ('http://[::1]:80/x/', 'http://[::1]:80/x'),
    ('https://sync.example.com', 'https://sync.example.com'),
])
def test_normalize_server_url(raw, expected):
    assert normalize_server_url(raw) == expected


@pytest.mark.parametrize('host', ['0.0.0.0', '0.1.2.3', '240.0.0.1', '255.255.255.255', '[::]', '[fd00:ec2::254]',
                                  '[::ffff:240.0.0.1]', '[::ffff:0.0.0.0]'])
def test_url_refuses_unspecified_reserved_and_metadata_literals(host):
    # These were accepted before the plain-HTTP check was shared with Audiobookshelf.
    assert gc.valid_gpodder_server_url(f'http://{host}')


@pytest.mark.parametrize('host', ['[::ffff:10.0.0.1]', '[::ffff:127.0.0.1]', '192.0.2.1'])
def test_url_still_accepts_mapped_private_literals(host):
    assert gc.valid_gpodder_server_url(f'http://{host}') is None
