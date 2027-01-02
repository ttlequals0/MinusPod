"""HTTP hints (Retry-After, max-age, error class) fetch_feed_conditional hands the adaptive scheduler."""
import itertools
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from unittest.mock import MagicMock, patch

import defusedxml
import pytest
import requests

defusedxml.defuse_stdlib()

import feed_schedule  # noqa: E402
from feed_problems import kind_for_status  # noqa: E402
from rss_parser import RSSParser  # noqa: E402
from utils.circuit_breaker import CircuitBreakerOpen  # noqa: E402
from utils.url import SSRFError  # noqa: E402

BODY = b"<rss><channel><title>X</title></channel></rss>"
_hosts = itertools.count()


@pytest.fixture
def url():
    # Fresh host per test: the per-host circuit breaker is process global.
    return f'https://hints{next(_hosts)}.example.com/feed.xml'


def _response(status=200, headers=None):
    resp = MagicMock()
    resp.status_code = status
    resp.headers = {'Content-Type': 'application/rss+xml', **(headers or {})}
    if status >= 400:
        resp.raise_for_status.side_effect = requests.exceptions.HTTPError(response=resp)
    return resp


def _fetch(url, response=None, error=None, etag=None):
    meta = {}
    with patch('rss_parser.safe_get', return_value=response, side_effect=error), \
            patch('rss_parser.read_response_capped', return_value=BODY):
        result = RSSParser().fetch_feed_conditional(url, etag=etag, meta=meta)
    return result, meta


def _http_date(seconds):
    return format_datetime(datetime.now(timezone.utc) + timedelta(seconds=seconds), usegmt=True)


@pytest.mark.parametrize('status', [429, 503])
@pytest.mark.parametrize('header,expected', [
    ('120', 120),
    (300, pytest.approx(300, abs=5)),
    ('99999999999', feed_schedule.RETRY_AFTER_MAX_SECONDS),
    (10 * 86400, feed_schedule.RETRY_AFTER_MAX_SECONDS),
    ('-5', None),
    ('0', None),
    ('soon', None),
    ('', None),
    (-60, None),
])
def test_retry_after_captured_and_bounded(url, status, header, expected):
    if isinstance(header, int):
        header = _http_date(header)
    result, meta = _fetch(url, _response(status, {'Retry-After': header}))
    assert result == (None, None, None)
    assert meta['status'] == status
    assert meta['retry_after'] == header
    assert feed_schedule.retry_after_seconds(meta['retry_after']) == expected


def test_retry_after_absent_on_429(url):
    _, meta = _fetch(url, _response(429))
    assert meta['status'] == 429
    assert meta['retry_after'] is None
    assert meta['kind'] == kind_for_status(429)


@pytest.mark.parametrize('cache_control,expected', [
    ('public, max-age=600', 600),
    ('max-age=86400', 86400),
    ('max-age=0', None),
    ('no-cache', None),
    ('max-age=abc', None),
    ('max-age=-5', None),
    (None, None),
])
def test_max_age_captured_on_200(url, cache_control, expected):
    headers = {'Cache-Control': cache_control} if cache_control else {}
    result, meta = _fetch(url, _response(200, headers))
    assert result[0] == BODY.decode()
    assert meta['status'] == 200
    assert meta['max_age'] == expected
    assert meta['retry_after'] is None
    assert 'kind' not in meta


def test_max_age_captured_on_304(url):
    result, meta = _fetch(url, _response(304, {'Cache-Control': 'max-age=1800'}), etag='"a"')
    assert result == (None, '"a"', None)
    assert meta == {'status': 304, 'max_age': 1800, 'retry_after': None}


@pytest.mark.parametrize('error,kind', [
    (requests.exceptions.ConnectionError('HTTPSConnectionPool: NameResolutionError getaddrinfo failed'), 'dns'),
    (requests.exceptions.ConnectionError('[Errno -2] Name or service not known'), 'dns'),
    (requests.exceptions.SSLError('certificate verify failed'), 'tls'),
    (requests.exceptions.ReadTimeout('read timed out'), 'timeout'),
    (requests.exceptions.ConnectTimeout('connect timed out'), 'timeout'),
    (requests.exceptions.ConnectionError('Connection refused'), 'connection'),
    (SSRFError('Blocked private IP: 10.0.0.1'), 'blocked_address'),
])
def test_network_errors_map_to_kind(url, error, kind):
    result, meta = _fetch(url, error=error)
    assert result == (None, None, None)
    assert meta['kind'] == kind
    assert 'status' not in meta
    assert 'http' not in meta['detail'].lower()


@pytest.mark.parametrize('podcast,logged', [(None, True), ({'device_added': 0}, True), ({'device_added': 1}, False)])
def test_the_log_names_the_blocked_address_only_for_a_feed_no_device_added(url, caplog, podcast, logged):
    with patch('rss_parser.safe_get', side_effect=SSRFError('Blocked private IP: 10.0.0.1')):
        RSSParser().fetch_feed_conditional(url, podcast=podcast)
    assert ('10.0.0.1' in caplog.text) is logged


def test_open_circuit_reports_connection(url):
    meta = {}
    with patch('rss_parser._get_rss_circuit_breaker') as get_breaker:
        get_breaker.return_value.check.side_effect = CircuitBreakerOpen('rss', 30)
        result = RSSParser().fetch_feed_conditional(url, meta=meta)
    assert result == (None, None, None)
    assert meta['kind'] == 'connection'


def test_each_fetch_starts_the_meta_it_is_given_empty(url):
    meta = {'status': 429, 'retry_after': '900', 'kind': 'rate_limited'}
    with patch('rss_parser.safe_get', return_value=_response(200)), \
            patch('rss_parser.read_response_capped', return_value=BODY):
        RSSParser().fetch_feed_conditional(url, meta=meta)
    assert meta == {'status': 200, 'max_age': None, 'retry_after': None}


def test_separate_meta_objects_never_share_values(url):
    first = _fetch(url, _response(429, {'Retry-After': '900'}))[1]
    second = _fetch(url + '2', _response(200))[1]
    assert first['retry_after'] == '900'
    assert second == {'status': 200, 'max_age': None, 'retry_after': None}


def test_open_circuit_meta_has_no_stale_http_facts(url):
    meta = {'status': 429, 'retry_after': '900'}
    with patch('rss_parser._get_rss_circuit_breaker') as get_breaker:
        get_breaker.return_value.check.side_effect = CircuitBreakerOpen('rss', 30)
        RSSParser().fetch_feed_conditional(url, meta=meta)
    assert 'retry_after' not in meta and 'status' not in meta


def test_gzip_retry_records_the_retry_response_headers(url):
    first = _response(200, {'Cache-Control': 'max-age=100'})
    retry = _response(200, {'Cache-Control': 'max-age=900'})
    meta = {}
    with patch('rss_parser.safe_get', side_effect=[first, retry]), \
            patch('rss_parser._read_capped_feed_body',
                  side_effect=[requests.exceptions.ContentDecodingError('bad gzip'), BODY]), \
            patch('rss_parser._mark_gzip_broken'):
        result = RSSParser().fetch_feed_conditional(url, meta=meta)
    assert result[0] == BODY.decode()
    assert meta['max_age'] == 900


def test_a_corrupt_gzip_body_read_via_read1_is_handled_not_raised(url):
    from urllib3.exceptions import DecodeError
    resp = _response()
    resp.raw.read1.side_effect = DecodeError('bad gzip')
    with patch('rss_parser.safe_get', return_value=resp):
        assert RSSParser().fetch_feed(url) is None


RELAY_URL = 'https://relay.example.com/example-podcast'
FETCHERS = [
    pytest.param('fetch_feed_conditional', 'Conditional fetch failed from ', id='conditional'),
    pytest.param('fetch_feed', 'Failed to fetch RSS feed from ', id='unconditional'),
]


def _fetch_relay(method, response):
    breaker = MagicMock()
    breaker.check.return_value = 7
    meta = {}
    kwargs = {'meta': meta} if method == 'fetch_feed_conditional' else {}
    with patch('rss_parser.safe_get', return_value=response), \
            patch('rss_parser._get_rss_circuit_breaker', return_value=breaker):
        getattr(RSSParser(), method)(RELAY_URL, **kwargs)
    return breaker, meta


def _parser_records(caplog):
    # Skip the unconditional fetch's start line
    return [r for r in caplog.records
            if r.name == 'rss_parser' and not r.getMessage().startswith('Fetching RSS feed')]


@pytest.mark.parametrize('method,prefix', FETCHERS)
def test_relay_offline_logs_info_and_spares_the_breaker(caplog, method, prefix):
    resp = _response(503, {'X-Culvert': 'offline', 'Retry-After': '300'})
    with caplog.at_level('INFO', logger='rss_parser'):
        breaker, _ = _fetch_relay(method, resp)
    breaker.record_failure.assert_not_called()
    breaker.release_probe.assert_called_once_with(7)
    records = [r for r in _parser_records(caplog) if 'relay' in r.getMessage()]
    assert [r.levelname for r in records] == ['INFO']
    assert 'offline behind the relay at' in records[0].getMessage()
    assert 'retry after 300s' in records[0].getMessage()
    assert not [r for r in _parser_records(caplog) if r.levelname == 'WARNING']


@pytest.mark.parametrize('method,prefix', FETCHERS)
def test_relay_offline_without_retry_after_omits_it(caplog, method, prefix):
    with caplog.at_level('INFO', logger='rss_parser'):
        _fetch_relay(method, _response(503, {'X-Culvert': 'offline'}))
    assert not [r for r in _parser_records(caplog) if 'retry after' in r.getMessage()]


@pytest.mark.parametrize('method,prefix', FETCHERS)
def test_other_relay_marker_warns_with_marker_and_spares_the_breaker(caplog, method, prefix):
    with caplog.at_level('INFO', logger='rss_parser'):
        breaker, _ = _fetch_relay(method, _response(504, {'X-Culvert': 'timeout'}))
    breaker.record_failure.assert_not_called()
    records = _parser_records(caplog)
    assert [r.levelname for r in records] == ['WARNING']
    assert 'answered 504 (timeout)' in records[0].getMessage()


@pytest.mark.parametrize('method,prefix', FETCHERS)
def test_503_without_marker_keeps_warning_and_breaker_failure(caplog, method, prefix):
    with caplog.at_level('INFO', logger='rss_parser'):
        breaker, _ = _fetch_relay(method, _response(503, {'Retry-After': '300'}))
    breaker.record_failure.assert_called_once()
    records = _parser_records(caplog)
    assert [r.levelname for r in records] == ['WARNING']
    assert records[0].getMessage().startswith(prefix)


def test_conditional_meta_records_the_relay_marker_and_offline_detail():
    _, meta = _fetch_relay('fetch_feed_conditional', _response(503, {'X-Culvert': 'offline', 'Retry-After': '300'}))
    assert meta['relay'] == 'offline'
    assert meta['retry_after'] == '300'
    assert meta['kind'] == kind_for_status(503)
    assert meta['detail'] == 'The source instance is offline'


def test_conditional_meta_without_marker_has_no_relay():
    _, meta = _fetch_relay('fetch_feed_conditional', _response(503, {'Retry-After': '300'}))
    assert 'relay' not in meta
    assert meta['detail'] == 'HTTP 503'
