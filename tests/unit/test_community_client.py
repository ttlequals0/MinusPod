"""AdSieve HTTP client: vendored contract fixtures through a mocked transport, never raising."""
import json
import logging
import re
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlsplit

import pytest
import requests
from requests.models import Response

import community_client
import community_consent
from config import valid_server_url
from tests.unit.adsieve_fixtures import ADSIEVE
from utils import safe_http
from utils.pinned_transport import PinnedHTTPAdapter
from utils.safe_http import ResponseTooLargeError
from utils.url import SSRFError

FIXTURES = ADSIEVE
BASE = 'https://pattern.example.com'
INSTANCE_ID = 'e' * 64
OPERATIONS = ('get_changes', 'get_ad_scopes', 'get_shows', 'get_health', 'get_health_ready', 'submit_pattern', 'vote_pattern')
NOW = datetime(2026, 12, 3, 12, 0, 0, tzinfo=timezone.utc)


def _load(rel):
    return json.loads((FIXTURES / rel).read_text(encoding='utf-8'))


INDEX = [e for e in _load('index.json')['fixtures'] if e['operation_id'] in OPERATIONS]


class FakeResponse:
    def __init__(self, status=200, body=None, headers=None, raw=None):
        self.status_code = status
        self.headers = dict(headers or {})
        self._raw = raw if raw is not None else (json.dumps(body).encode('utf-8') if body is not None else b'')
        self.closed = False

    def iter_content(self, chunk_size=65536):
        for i in range(0, len(self._raw), chunk_size):
            yield self._raw[i:i + chunk_size]

    def close(self):
        self.closed = True


class Transport:
    def __init__(self, monkeypatch, response=None, error=None):
        self.calls = []
        self.response, self.error = response, error
        monkeypatch.setattr(community_client, 'safe_get', lambda url, trust, **kw: self._call('GET', url, kw))
        monkeypatch.setattr(community_client, 'safe_post', lambda url, trust, **kw: self._call('POST', url, kw))

    def _call(self, method, url, kw):
        self.calls.append({'method': method, 'url': url, **kw})
        if self.error:
            raise self.error
        return self.response


def _invoke(entry, request):
    op = entry['operation_id']
    instance_id = request['headers'].get('X-Instance-ID', '')
    if op == 'get_changes':
        return community_client.get_changes(BASE, request['query'].get('since', 0))
    if op == 'get_ad_scopes':
        return community_client.get_ad_scopes(BASE)
    if op == 'get_health':
        return community_client.get_health(BASE)
    if op == 'get_health_ready':
        return community_client.get_health_ready(BASE)
    if op == 'get_shows':
        return community_client.get_shows(BASE, request['path_params']['prefix'])
    if op == 'submit_pattern':
        return community_client.submit_pattern(BASE, instance_id, request['body'] or {})
    return community_client.vote(BASE, instance_id, request['path_params']['community_id'], request['body'] or {})


def _expected_status(response):
    status, body = response['status'], response.get('body') or {}
    if status == 200:
        return 'duplicate' if body.get('result') == 'duplicate' else 'ok'
    if status == 201:
        return body['result']
    return {410: 'cursor_expired', 422: 'rejected', 429: 'rate_limited', 404: 'not_found',
            400: 'refused', 411: 'refused', 413: 'refused', 503: 'unavailable'}[status]


@pytest.fixture(autouse=True)
def _fixed_now(monkeypatch):
    monkeypatch.setattr(community_client, 'utc_now', lambda: NOW)


@pytest.mark.parametrize('entry', INDEX, ids=lambda e: f"{e['operation_id']}/{e['status']}_{e['name']}")
def test_every_vendored_response_fixture_parses_to_the_expected_status(entry, monkeypatch):
    request, response = _load(entry['request']), _load(entry['response'])
    transport = Transport(monkeypatch, FakeResponse(response['status'], response.get('body'), response.get('headers')))
    result = _invoke(entry, request)
    if entry['operation_id'] == 'get_shows' and entry['status'] == 422:
        assert result.status == 'refused' and transport.calls == []  # the client never sends a bad prefix
        return
    assert result.status == _expected_status(response)
    assert result.http_status == response['status']
    assert len(result.detail) <= community_client.DETAIL_MAX
    assert transport.calls[0]['url'].startswith(BASE)
    if result.status == 'rate_limited':
        assert result.retry_at == response['body']['retry_at']
    if result.status in ('ok', 'created', 'variant', 'duplicate'):
        assert result.body == response['body']


@pytest.mark.parametrize('entry', [e for e in INDEX if e['request_kind'] == 'valid'],
                         ids=lambda e: f"{e['operation_id']}/{e['status']}_{e['name']}")
def test_request_fixtures_match_built_requests(entry, monkeypatch):
    request, response = _load(entry['request']), _load(entry['response'])
    transport = Transport(monkeypatch, FakeResponse(response['status'], response.get('body'), response.get('headers')))
    _invoke(entry, request)
    call = transport.calls[0]
    parts = urlsplit(call['url'])
    route = entry['route'].format(**request['path_params'])
    assert call['method'] == entry['method']
    assert parts.path == route
    expected_query = {k: str(v) for k, v in request['query'].items()}
    if entry['operation_id'] == 'get_changes':
        expected_query['limit'] = '100'  # the client always asks for full pages so the edge cache keys match
    assert {k: v[0] for k, v in parse_qs(parts.query).items()} == expected_query
    headers = call['headers']
    assert headers.get('X-Instance-ID') == request['headers'].get('X-Instance-ID')
    assert 'CF-Connecting-IP' not in headers and 'cf-connecting-ip' not in {h.lower() for h in headers}
    if entry['method'] == 'POST':
        assert json.loads(call['data']) == request['body']
        assert headers['Content-Type'] == 'application/json'
    else:
        assert 'data' not in call and 'json' not in call


def test_a_body_is_sent_as_raw_utf8_json_under_the_server_cap(monkeypatch):
    body = {'text': '\u5e7f\u544a' * 1750, 'sponsor': 'Acme'}
    transport = Transport(monkeypatch, FakeResponse(201, {'result': 'created'}))
    community_client.submit_pattern(BASE, INSTANCE_ID, body)
    call = transport.calls[0]
    assert isinstance(call['data'], bytes) and 'json' not in call
    assert call['headers']['Content-Type'] == 'application/json'
    assert b'\\u' not in call['data']
    assert json.loads(call['data'].decode('utf-8')) == body
    assert len(body['text']) == 3500
    assert len(call['data']) < 16 * 1024 < len(json.dumps(body).encode('ascii'))


def test_reads_never_carry_an_instance_id_and_changes_always_ask_for_100(monkeypatch):
    transport = Transport(monkeypatch, FakeResponse(200, {'changes': [], 'next': 0, 'has_more': False}))
    community_client.get_changes(BASE, 7)
    community_client.get_health(BASE)
    community_client.get_ad_scopes(BASE)
    community_client.get_shows(BASE, '87d9')
    for call in transport.calls:
        assert {h.lower() for h in call['headers']}.isdisjoint({'x-instance-id', 'cf-connecting-ip'})
        assert call['headers']['User-Agent'].startswith('MinusPod/')
        assert call['stream'] is True and call['timeout'] == community_client.TIMEOUT_S
    assert parse_qs(urlsplit(transport.calls[0]['url']).query) == {'since': ['7'], 'limit': ['100']}
    assert urlsplit(transport.calls[1]['url']).path == '/health'


def test_base_url_with_trailing_slash_and_path_prefix(monkeypatch):
    transport = Transport(monkeypatch, FakeResponse(200, {'status': 'ok'}))
    community_client.get_health('https://example.com/pattern/')
    assert transport.calls[0]['url'] == 'https://example.com/pattern/health'


GOOD_ID = 'a1b2c3d4-0000-4000-8000-000000000001'


@pytest.mark.parametrize('bad', ['.', '..', '../admin', GOOD_ID.upper(), GOOD_ID + '/', GOOD_ID + '\n', '', 'a' * 8,
                                 GOOD_ID + '/../x', None, 5])
def test_invalid_community_ids_send_no_request(bad, monkeypatch, caplog):
    transport = Transport(monkeypatch, FakeResponse(200, {'vote': 'up'}))
    result = community_client.vote(BASE, INSTANCE_ID, bad, {'vote': 'up'})
    assert transport.calls == [] and result.status == 'refused' and result.http_status is None
    assert INSTANCE_ID not in caplog.text


@pytest.mark.parametrize('bad', ['.', '..', '../x', '87D9', '87d', '87d9a', '87d9\n', '', 'zzzz', '87d9/', None, 5])
def test_invalid_show_prefixes_send_no_request(bad, monkeypatch):
    transport = Transport(monkeypatch, FakeResponse(200, {'shows': []}))
    result = community_client.get_shows(BASE, bad)
    assert transport.calls == [] and result.status == 'refused'


@pytest.mark.parametrize('url', ['http://example.com', 'http://192.0.2.1'])
def test_plain_http_to_a_public_host_sends_no_request(url, monkeypatch):
    transport = Transport(monkeypatch, FakeResponse(200, {'vote': 'up'}))
    assert community_client.vote(url, INSTANCE_ID, GOOD_ID, {'vote': 'up'}).status == 'refused'
    assert community_client.get_health(url).status == 'refused'
    assert transport.calls == []


@pytest.mark.parametrize('url', ['http://127.0.0.1:8787', 'http://[::1]:8787', 'http://localhost:8787'])
def test_plain_http_to_loopback_is_allowed(url, monkeypatch):
    transport = Transport(monkeypatch, FakeResponse(200, {'vote': 'up'}))
    assert community_client.vote(url, INSTANCE_ID, GOOD_ID, {'vote': 'up'}).status == 'ok'
    assert transport.calls[0]['url'].startswith(url)


def test_valid_vote_id_and_prefix_still_work(monkeypatch):
    transport = Transport(monkeypatch, FakeResponse(200, {'shows': [], 'vote': 'up'}))
    assert community_client.get_shows(BASE, '87d9').status == 'ok'
    assert community_client.vote(BASE, INSTANCE_ID, GOOD_ID, {'vote': 'up'}).status == 'ok'
    assert [urlsplit(c['url']).path for c in transport.calls] == ['/v1/shows/87d9', f'/v1/patterns/{GOOD_ID}/vote']


def test_an_empty_port_is_the_same_server_and_the_request_url_stays_well_formed(monkeypatch):
    transport = Transport(monkeypatch, FakeResponse(200, {'status': 'ok'}))
    assert valid_server_url('https://example.com:/') and community_consent.same_server('https://example.com:/', 'https://example.com/')
    assert community_client.get_health('https://example.com:/').status == 'ok'
    sent = transport.calls[0]['url']
    assert requests.Request('GET', sent).prepare().url == 'https://example.com/health'


@pytest.mark.parametrize('base', ['', 'ftp://example.com', 'https://user:pw@example.com', 'https://:pw@example.com',
                                  'https://example.com/a/../b', 'https://example.com/?x=1', 'example.com', None])
def test_invalid_base_urls_send_no_request(base, monkeypatch):
    transport = Transport(monkeypatch, FakeResponse(200, {'status': 'ok'}))
    for result in (community_client.get_health(base), community_client.get_changes(base, 0),
                   community_client.submit_pattern(base, INSTANCE_ID, {})):
        assert result.status == 'refused'
    assert transport.calls == []


def test_a_changes_page_with_a_newline_id_is_malformed(monkeypatch):
    page = {'changes': [{'op': 'upsert', 'community_id': GOOD_ID + '\n'}], 'next': 1, 'has_more': False}
    Transport(monkeypatch, FakeResponse(200, page))
    assert community_client.get_changes(BASE, 0).detail == 'malformed response'


def test_a_changes_page_larger_than_the_requested_limit_is_malformed(monkeypatch):
    changes = [{'op': 'remove', 'community_id': GOOD_ID}] * (community_client.CHANGES_PAGE_LIMIT + 1)
    Transport(monkeypatch, FakeResponse(200, {'changes': changes, 'next': 1, 'has_more': False}))
    assert community_client.get_changes(BASE, 0).detail == 'malformed response'


@pytest.mark.parametrize('error', [
    requests.ConnectionError('connection refused'), requests.Timeout('slow'), SSRFError('blocked'),
    OSError('network down'), RuntimeError('boom'), ResponseTooLargeError('big'),
])
def test_network_errors_return_error_never_raise(error, monkeypatch):
    Transport(monkeypatch, error=error)
    for result in (community_client.get_changes(BASE, 0), community_client.get_health(BASE),
                   community_client.submit_pattern(BASE, INSTANCE_ID, {'text_template': 'x'}),
                   community_client.vote(BASE, INSTANCE_ID, GOOD_ID, {'vote': 'up'})):
        assert result.status == 'error' and result.http_status is None
        assert type(error).__name__ in result.detail


def test_oversize_truncated_and_bad_json_bodies_return_error(monkeypatch):
    monkeypatch.setattr(community_client, 'SMALL_BODY_BYTES', 64)
    Transport(monkeypatch, FakeResponse(200, raw=b'{"x": "' + b'a' * 200 + b'"}'))
    assert community_client.get_ad_scopes(BASE).status == 'error'
    Transport(monkeypatch, FakeResponse(200, raw=b'{"changes": [', headers={'Content-Length': '500'}))
    assert community_client.get_health(BASE).status == 'error'
    Transport(monkeypatch, FakeResponse(200, raw=b'not json'))
    bad = community_client.get_health(BASE)
    assert (bad.status, bad.detail) == ('error', 'malformed response')
    Transport(monkeypatch, FakeResponse(200, raw=b''))
    assert community_client.get_health(BASE).status == 'error'
    Transport(monkeypatch, FakeResponse(503, raw=b'<html>down</html>'))
    down = community_client.get_health(BASE)
    assert (down.status, down.http_status, down.body) == ('unavailable', 503, None)


@pytest.mark.parametrize('body', [
    None, [], {}, {'changes': 'x', 'next': 1, 'has_more': False}, {'changes': [], 'next': True, 'has_more': False},
    {'changes': [], 'next': 1, 'has_more': 'no'},
    {'changes': [{'op': 'delete', 'community_id': 'a1b2c3d4-0000-4000-8000-000000000001'}], 'next': 1, 'has_more': False},
    {'changes': [{'op': 'upsert', 'community_id': 'not-a-uuid'}], 'next': 1, 'has_more': False},
    {'changes': ['x'], 'next': 1, 'has_more': False},
])
def test_malformed_changes_pages_are_errors(body, monkeypatch):
    Transport(monkeypatch, FakeResponse(200, raw=json.dumps(body).encode()))
    result = community_client.get_changes(BASE, 0)
    assert (result.status, result.detail) == ('error', 'malformed response') and result.body is None


def test_a_201_without_a_known_result_is_an_error(monkeypatch):
    Transport(monkeypatch, FakeResponse(201, {'result': 'strange'}))
    assert community_client.submit_pattern(BASE, INSTANCE_ID, {}).status == 'error'


@pytest.mark.parametrize('status, expected', [(401, 'error'), (403, 'error'), (302, 'error'), (500, 'unavailable'),
                                              (502, 'unavailable'), (409, 'error')])
def test_other_statuses(status, expected, monkeypatch):
    Transport(monkeypatch, FakeResponse(status, {'code': 'internal_error', 'message': 'x'}))
    assert community_client.get_health(BASE).status == expected


def _iso(dt):
    return dt.strftime('%Y-%m-%dT%H:%M:%SZ')


def test_rate_limited_uses_retry_at_then_header_then_default(monkeypatch):
    soon = NOW + timedelta(hours=5)
    body = {'code': 'rate_limited', 'message': 'cap', 'retry_at': _iso(soon)}
    Transport(monkeypatch, FakeResponse(429, body, {'Retry-After': '60'}))
    assert community_client.vote(BASE, INSTANCE_ID, GOOD_ID, {}).retry_at == _iso(soon)
    Transport(monkeypatch, FakeResponse(429, {'code': 'rate_limited'}, {'Retry-After': '120'}))
    assert community_client.vote(BASE, INSTANCE_ID, GOOD_ID, {}).retry_at == _iso(NOW + timedelta(seconds=120))
    Transport(monkeypatch, FakeResponse(429, {'code': 'rate_limited', 'retry_at': 'garbage'}, {'Retry-After': 'soon'}))
    assert community_client.vote(BASE, INSTANCE_ID, GOOD_ID, {}).retry_at == _iso(NOW + timedelta(hours=1))
    Transport(monkeypatch, FakeResponse(429, raw=b''))
    assert community_client.vote(BASE, INSTANCE_ID, GOOD_ID, {}).retry_at == _iso(NOW + timedelta(hours=1))


def test_rate_limited_reset_is_capped_at_48_hours(monkeypatch):
    far = {'code': 'rate_limited', 'retry_at': _iso(NOW + timedelta(days=30))}
    Transport(monkeypatch, FakeResponse(429, far))
    assert community_client.vote(BASE, INSTANCE_ID, GOOD_ID, {}).retry_at == _iso(NOW + timedelta(hours=48))
    Transport(monkeypatch, FakeResponse(429, {'code': 'rate_limited'}, {'Retry-After': '999999999'}))
    assert community_client.vote(BASE, INSTANCE_ID, GOOD_ID, {}).retry_at == _iso(NOW + timedelta(hours=48))


def test_instance_id_never_logged(monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)
    body = {'code': 'rejected', 'message': f'bad id {INSTANCE_ID}'}
    Transport(monkeypatch, FakeResponse(422, body))
    rejected = community_client.submit_pattern(BASE, INSTANCE_ID, {'text_template': 'x'})
    Transport(monkeypatch, error=requests.ConnectionError(f'failed for {INSTANCE_ID}'))
    failed = community_client.vote(BASE, INSTANCE_ID, GOOD_ID, {'vote': 'up'})
    assert INSTANCE_ID not in caplog.text
    assert INSTANCE_ID not in rejected.detail and INSTANCE_ID not in failed.detail
    assert '[redacted]' in rejected.detail
    assert any('POST /v1/patterns' in r.getMessage() for r in caplog.records)


def test_logs_carry_method_path_and_status_only(monkeypatch, caplog):
    caplog.set_level(logging.INFO)
    Transport(monkeypatch, FakeResponse(201, {'result': 'created', 'community_id': 'x'}))
    community_client.submit_pattern(BASE, INSTANCE_ID, {'text_template': 'secret pattern text'})
    lines = [r.getMessage() for r in caplog.records if r.name == 'community_client']
    assert lines == ['POST /v1/patterns 201']
    assert 'secret pattern text' not in caplog.text


def test_response_is_closed_after_reading(monkeypatch):
    response = FakeResponse(200, {'status': 'ok'})
    Transport(monkeypatch, response)
    community_client.get_health(BASE)
    assert response.closed


def test_source_json_lists_every_vendored_file():
    source = _load('source.json')
    vendored = {str(p.relative_to(FIXTURES)) for p in FIXTURES.rglob('*') if p.is_file() and p.name != 'source.json'}
    assert set(source['fixtures']) == vendored and len(source['fixtures']) == len(vendored)
    assert re.fullmatch(r'[0-9a-f]{40}', source['commit'])
    assert source['contract_version'] == _load('index.json')['contract_version'] == _load('openapi.json')['info']['version']
    for directory in OPERATIONS:
        assert any(f.startswith(directory + '/') for f in vendored)


def _redirect_response(request, status, location):
    resp = Response()
    resp.status_code = status
    resp.headers['Location'] = location
    resp._content = b''
    resp.url = request.url
    resp.request = request
    resp.raw = None
    return resp


@pytest.mark.parametrize('status', [302, 307])
@pytest.mark.parametrize('location', ['https://other.example.org/v1/x', 'https://pattern.example.com/elsewhere'])
@pytest.mark.parametrize('method', ['GET', 'POST'])
def test_redirects_are_never_followed(monkeypatch, caplog, status, location, method):
    caplog.set_level(logging.DEBUG)
    sent = []

    def fake_send(self, request, **kwargs):
        sent.append(request)
        return _redirect_response(request, status, location)

    monkeypatch.setattr(PinnedHTTPAdapter, 'send', fake_send)
    monkeypatch.setattr(safe_http, 'validate_base_url', lambda url: None)
    if method == 'GET':
        result = community_client.get_changes(BASE, 0)
    else:
        result = community_client.vote(BASE, INSTANCE_ID, GOOD_ID, {'vote': 'up'})
    assert len(sent) == 1
    assert sent[0].url.startswith(BASE)
    assert result.status in ('error', 'unavailable')
    assert INSTANCE_ID not in caplog.text and 'other.example.org' not in caplog.text
    assert INSTANCE_ID not in result.detail and 'other.example.org' not in result.detail


def test_health_probe_uses_the_checked_path_with_a_short_timeout_and_no_redirects(monkeypatch):
    transport = Transport(monkeypatch, FakeResponse(200, {'status': 'healthy'}))
    assert community_client.get_health(BASE, timeout=4).status == 'ok'
    call = transport.calls[0]
    assert call['timeout'] == 4 and call['max_redirects'] == 0 and call['stream'] is True


def test_ready_probe_uses_the_checked_path_with_a_short_timeout_and_no_redirects(monkeypatch):
    transport = Transport(monkeypatch, FakeResponse(200, {'status': 'ready'}))
    assert community_client.get_health_ready(BASE, timeout=4).status == 'ok'
    call = transport.calls[0]
    assert call['url'] == BASE.rstrip('/') + '/health/ready'
    assert call['timeout'] == 4 and call['max_redirects'] == 0 and call['stream'] is True


def test_ready_probe_rejects_a_body_without_a_status(monkeypatch):
    Transport(monkeypatch, FakeResponse(200, {'version': '1'}))
    assert community_client.get_health_ready(BASE).status == 'error'


def test_health_probe_cuts_a_slow_body_off_at_the_short_timeout(monkeypatch):
    seen = {}
    Transport(monkeypatch, FakeResponse(200, {'status': 'healthy'}))

    def capped(response, max_bytes, deadline):
        seen['left'] = deadline - time.monotonic()
        raise TimeoutError('slow')

    monkeypatch.setattr(community_client, 'read_response_capped', capped)
    result = community_client.get_health(BASE, timeout=4)
    assert result.status == 'error' and seen['left'] <= 4


def test_send_deadline_covers_a_header_stall():
    import socket
    import threading

    srv = socket.socket()
    srv.bind(('127.0.0.1', 0))
    srv.listen(1)
    stop = threading.Event()

    def serve():
        conn, _ = srv.accept()
        stop.wait(5)
        conn.close()

    threading.Thread(target=serve, daemon=True).start()
    start = time.monotonic()
    try:
        result = community_client._send('GET', f'http://127.0.0.1:{srv.getsockname()[1]}', '/v1/changes',
                                        timeout=5, deadline_s=0.4)
        assert result.status == 'error'
        assert time.monotonic() - start < 2.0
    finally:
        stop.set()
        srv.close()
