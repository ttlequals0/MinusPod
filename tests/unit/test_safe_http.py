"""Tests for utils.safe_http trust-tier validation and redirect guards."""
import itertools
import threading
import time
from unittest.mock import MagicMock, patch

import pytest

from utils import safe_http
from utils.safe_http import (
    URLTrust,
    ResponseDeadlineError,
    ResponseTooLargeError,
    read_response_capped,
    stream_to_file_capped,
    _reject_https_downgrade,
    _validate_for_tier,
    safe_get,
    safe_post,
)
from utils.url import SSRFError


def test_read_response_capped_accepts_under_cap():
    chunks = [b'a' * 100, b'b' * 100]
    response = MagicMock()
    response.iter_content = lambda chunk_size: iter(chunks)
    result = read_response_capped(response, 1000)
    assert len(result) == 200


def test_read_response_capped_rejects_over_cap():
    chunks = [b'a' * 60, b'b' * 60]
    response = MagicMock()
    response.iter_content = lambda chunk_size: iter(chunks)
    with pytest.raises(ResponseTooLargeError):
        read_response_capped(response, 100)


class _DripRaw:
    """Raw stream whose read1 yields one byte per call and advances a fake clock."""

    def __init__(self, clock, step, total=None):
        self.clock, self.step, self.total, self.calls = clock, step, total, 0

    def read1(self, amt, decode_content=True):
        self.calls += 1
        self.clock[0] += self.step
        if self.total is not None and self.calls > self.total:
            return b''
        return b'x'


def _drip_response(raw):
    response = MagicMock()
    response.raw = raw
    response.headers = {}
    response.iter_content = lambda chunk_size: iter(())
    return response


def _patched_clock(monkeypatch):
    clock = [0.0]
    monkeypatch.setattr('utils.safe_http.time.monotonic', lambda: clock[0])
    return clock


def test_read_response_capped_stops_a_drip_body_at_the_deadline(monkeypatch):
    clock = _patched_clock(monkeypatch)
    raw = _DripRaw(clock, step=19.0)
    response = _drip_response(raw)
    with pytest.raises(ResponseDeadlineError):
        read_response_capped(response, 1_000_000, deadline=60.0)
    assert raw.calls <= 5
    response.close.assert_called()


def test_read_response_capped_fast_body_with_deadline_is_unaffected(monkeypatch):
    clock = _patched_clock(monkeypatch)
    response = _drip_response(_DripRaw(clock, step=0.001, total=3))
    assert read_response_capped(response, 100, deadline=60.0) == b'xxx'


def test_read_response_capped_size_cap_holds_with_deadline(monkeypatch):
    clock = _patched_clock(monkeypatch)
    response = _drip_response(_DripRaw(clock, step=0.001))
    with pytest.raises(ResponseTooLargeError):
        read_response_capped(response, 5, deadline=60.0)
    response.close.assert_called()


def test_read_response_capped_drip_over_a_real_socket_hits_the_deadline():
    import socket
    import requests

    srv = socket.socket()
    srv.bind(('127.0.0.1', 0))
    srv.listen(1)
    stop = threading.Event()

    def serve():
        conn, _ = srv.accept()
        conn.recv(4096)
        conn.sendall(b'HTTP/1.1 200 OK\r\nContent-Length: 1048576\r\n\r\n')
        while not stop.is_set():
            try:
                conn.sendall(b'x')
            except OSError:
                break
            time.sleep(0.2)
        conn.close()

    threading.Thread(target=serve, daemon=True).start()
    try:
        response = requests.get(f'http://127.0.0.1:{srv.getsockname()[1]}/', stream=True, timeout=5)
        start = time.monotonic()
        with pytest.raises(ResponseDeadlineError):
            read_response_capped(response, 1048576, deadline=start + 1.0)
        assert time.monotonic() - start < 3.0
    finally:
        stop.set()
        srv.close()


def test_read_response_capped_without_deadline_reads_to_the_end():
    response = MagicMock()
    response.headers = {}
    response.iter_content = lambda chunk_size: iter([b'x', b'x', b'x'])
    assert read_response_capped(response, 100) == b'xxx'


def test_reject_https_downgrade_blocks():
    with pytest.raises(SSRFError):
        _reject_https_downgrade('https://a.example.com', 'http://b.example.com')


def test_reject_https_downgrade_allows_same_scheme():
    _reject_https_downgrade('https://a.example.com', 'https://b.example.com')
    _reject_https_downgrade('http://a.example.com', 'http://b.example.com')


def test_validate_for_tier_feed_rejects_private():
    with pytest.raises(SSRFError):
        _validate_for_tier('http://127.0.0.1/feed.xml', URLTrust.FEED_CONTENT)


def test_validate_for_tier_operator_allows_private():
    # validate_base_url on a private IP should pass
    _validate_for_tier('http://192.168.1.10/v1', URLTrust.OPERATOR_CONFIGURED)


def test_validate_for_tier_operator_rejects_metadata():
    with pytest.raises(SSRFError):
        _validate_for_tier('http://169.254.169.254/', URLTrust.OPERATOR_CONFIGURED)


def test_safe_get_rejects_initial_private_under_feed_trust():
    with pytest.raises(SSRFError):
        safe_get('http://192.168.1.1/art.jpg', URLTrust.FEED_CONTENT)


def test_safe_get_invokes_session_get():
    """End-to-end: a whitelisted URL actually reaches the session."""
    with patch('utils.safe_http._RevalidatingSession.get') as mock_get:
        mock_resp = MagicMock()
        mock_get.return_value = mock_resp
        result = safe_get('https://api.openrouter.ai/v1/models', URLTrust.OPERATOR_CONFIGURED)
        assert result is mock_resp
        mock_get.assert_called_once()


def test_rebuild_auth_strips_api_key_on_cross_host_redirect():
    """creds-5: a 3xx to a different host must not carry provider API keys."""
    import requests
    from utils.safe_http import _RevalidatingSession

    session = _RevalidatingSession(URLTrust.OPERATOR_CONFIGURED, max_redirects=3)
    original = requests.Request('GET', 'https://api.provider.example/v1').prepare()
    response = MagicMock()
    response.request = original
    response.url = 'https://api.provider.example/v1'

    redirected = requests.Request(
        'GET', 'https://attacker.example/v1',
        headers={'x-api-key': 'secret', 'api-key': 'secret2', 'x-goog-api-key': 'secret3',
                 'X-Instance-ID': 'secret4', 'Authorization': 'Bearer t'},
    ).prepare()

    session.rebuild_auth(redirected, response)

    assert 'x-api-key' not in redirected.headers
    assert 'api-key' not in redirected.headers
    assert 'x-goog-api-key' not in redirected.headers
    assert 'X-Instance-ID' not in redirected.headers
    assert 'Authorization' not in redirected.headers


def test_rebuild_auth_keeps_api_key_on_same_host_redirect():
    import requests
    from utils.safe_http import _RevalidatingSession

    session = _RevalidatingSession(URLTrust.OPERATOR_CONFIGURED, max_redirects=3)
    original = requests.Request('GET', 'https://api.provider.example/v1').prepare()
    response = MagicMock()
    response.request = original
    response.url = 'https://api.provider.example/v1'

    redirected = requests.Request(
        'GET', 'https://api.provider.example/v2',
        headers={'x-api-key': 'secret'},
    ).prepare()

    session.rebuild_auth(redirected, response)

    assert redirected.headers.get('x-api-key') == 'secret'


class _Body:
    def __init__(self, n_chunks, chunk=b'x' * 10):
        self._n = n_chunks
        self._chunk = chunk

    def iter_content(self, chunk_size=8192):
        for _ in range(self._n):
            yield self._chunk


def _fake_clock(monkeypatch, step):
    ticks = itertools.count(0, step)
    monkeypatch.setattr('utils.safe_http.time.monotonic', lambda: float(next(ticks)))


def test_stream_to_file_capped_raises_past_max_seconds(monkeypatch):
    _fake_clock(monkeypatch, 100)
    with pytest.raises(ResponseDeadlineError, match='bytes'):
        stream_to_file_capped(_Body(10), MagicMock(), 10_000, max_seconds=250)


def test_stream_to_file_capped_no_deadline_by_default(monkeypatch):
    _fake_clock(monkeypatch, 100)
    assert stream_to_file_capped(_Body(10), MagicMock(), 10_000) == 100


def test_stream_to_file_capped_progress_fires_at_interval_not_per_chunk(monkeypatch):
    _fake_clock(monkeypatch, 20)
    calls = []
    stream_to_file_capped(_Body(10), MagicMock(), 10_000,
                          progress=lambda total, elapsed: calls.append((total, elapsed)))
    assert 0 < len(calls) < 10
    assert calls[0][0] > 0


def _stalling_server(drip_headers):
    """Local server that accepts, then sends nothing or a header line every 0.1 s."""
    import socket

    srv = socket.socket()
    srv.bind(('127.0.0.1', 0))
    srv.listen(1)
    stop = threading.Event()

    def serve():
        try:
            conn, _ = srv.accept()
        except OSError:
            return
        conn.recv(4096)
        if drip_headers:
            conn.sendall(b'HTTP/1.1 200 OK\r\n')
        while not stop.is_set():
            try:
                if drip_headers:
                    conn.sendall(b'X-Drip: 1\r\n')
            except OSError:
                break
            time.sleep(0.1)
        conn.close()

    threading.Thread(target=serve, daemon=True).start()
    return f'http://127.0.0.1:{srv.getsockname()[1]}/', stop, srv


@pytest.mark.parametrize('drip_headers', [False, True])
def test_safe_get_deadline_covers_a_header_stall(drip_headers):
    url, stop, srv = _stalling_server(drip_headers)
    start = time.monotonic()
    try:
        with pytest.raises(ResponseDeadlineError):
            safe_get(url, URLTrust.OPERATOR_CONFIGURED, timeout=5, stream=True, deadline=start + 0.4)
        assert time.monotonic() - start < 2.0
    finally:
        stop.set()
        srv.close()


def test_safe_get_deadline_already_passed_does_not_connect():
    with patch('utils.safe_http._RevalidatingSession') as session:
        with pytest.raises(ResponseDeadlineError):
            safe_get('http://127.0.0.1:1/', URLTrust.OPERATOR_CONFIGURED, deadline=time.monotonic() - 1)
    session.return_value.get.assert_not_called()


def test_safe_get_with_deadline_returns_a_fast_response():
    with patch('utils.safe_http._RevalidatingSession') as session:
        session.return_value.get.return_value = 'resp'
        assert safe_get('http://127.0.0.1:1/', URLTrust.OPERATOR_CONFIGURED,
                        deadline=time.monotonic() + 30) == 'resp'
        assert session.return_value.get.call_args.kwargs['timeout'] <= 30


def test_deadline_expiry_leaves_the_session_to_the_worker():
    release = threading.Event()
    with patch('utils.safe_http._RevalidatingSession') as session:
        session.return_value.get.side_effect = lambda *a, **k: (release.wait(5), None)[1]
        with pytest.raises(ResponseDeadlineError):
            safe_get('http://127.0.0.1:1/', URLTrust.OPERATOR_CONFIGURED, deadline=time.monotonic() + 0.1)
        session.return_value.close.assert_not_called()
        release.set()
        for _ in range(100):
            if session.return_value.close.called:
                break
            time.sleep(0.01)
        session.return_value.close.assert_called_once()


def test_safe_post_refuses_a_deadline_with_a_shared_session():
    with pytest.raises(ValueError):
        safe_post('http://127.0.0.1:1/', URLTrust.OPERATOR_CONFIGURED, session=object(),
                  deadline=time.monotonic() + 1)


def test_deadline_calls_fail_fast_while_too_many_workers_are_stalled(monkeypatch):
    monkeypatch.setattr(safe_http, '_stalled_workers', safe_http._MAX_STALLED_WORKERS)
    with patch('utils.safe_http._RevalidatingSession') as session:
        with pytest.raises(ResponseDeadlineError, match='stalled'):
            safe_get('http://127.0.0.1:1/', URLTrust.OPERATOR_CONFIGURED, deadline=time.monotonic() + 5)
        session.return_value.get.assert_not_called()
        session.return_value.close.assert_called_once()


def test_an_abandoned_worker_is_counted_until_it_returns():
    release = threading.Event()
    before = safe_http._stalled_workers
    with patch('utils.safe_http._RevalidatingSession') as session:
        session.return_value.get.side_effect = lambda *a, **k: (release.wait(5), None)[1]
        with pytest.raises(ResponseDeadlineError):
            safe_get('http://127.0.0.1:1/', URLTrust.OPERATOR_CONFIGURED, deadline=time.monotonic() + 0.1)
        assert safe_http._stalled_workers == before + 1
        release.set()
        for _ in range(100):
            if safe_http._stalled_workers == before:
                break
            time.sleep(0.01)
        assert safe_http._stalled_workers == before


AMBIGUOUS_URLS = [
    'http://127.0.0.1\\@8.8.8.8/',
    'http://127.0.0.1:80\\@8.8.8.8:80/',
    'http://127.0.0.1\\@8.8.8.8',
    'http://127.0.0.1 @8.8.8.8/',
    'http://127.0.0.1\t@8.8.8.8/',
    'http://127.0.0.1\x00@8.8.8.8/',
]


@pytest.fixture
def no_network(monkeypatch):
    sent = []
    monkeypatch.setattr(safe_http.requests.Session, 'send', lambda self, *a, **k: sent.append(a) or None)
    return sent


@pytest.mark.parametrize('url', AMBIGUOUS_URLS)
@pytest.mark.parametrize('mode', ['pinned', 'unpinned', 'proxied'])
@pytest.mark.parametrize('trust', [URLTrust.FEED_CONTENT, URLTrust.OPERATOR_CONFIGURED])
def test_ambiguous_authority_is_refused_before_sending(monkeypatch, no_network, url, mode, trust):
    monkeypatch.setenv('SSRF_IP_PINNING', 'false' if mode == 'unpinned' else 'true')
    proxies = {'http': 'http://proxy.invalid:3128'} if mode == 'proxied' else None
    with pytest.raises(SSRFError):
        safe_get(url, trust, proxies=proxies, timeout=2)
    assert no_network == []


def test_the_validator_sees_the_url_the_sender_uses(monkeypatch):
    seen = []
    monkeypatch.setattr(safe_http, 'validate_url', lambda url, private_hosts=None: seen.append(url) or url)
    _validate_for_tier('HTTP://bücher.de:8080/a b?x=1', URLTrust.FEED_CONTENT)
    assert seen == ['http://xn--bcher-kva.de:8080/a%20b?x=1']


def test_a_redirect_location_with_a_backslash_authority_is_refused(monkeypatch):
    session = safe_http._RevalidatingSession(URLTrust.FEED_CONTENT, 3)
    response = MagicMock()
    response.url = 'https://example.com/'
    response.request.url = 'https://example.com/'
    response.headers = {'location': 'https://127.0.0.1\\@8.8.8.8/'}
    prepared = MagicMock()
    prepared.url = 'https://127.0.0.1/%5C@8.8.8.8/'
    prepared.headers = {}
    with pytest.raises(SSRFError):
        session.rebuild_auth(prepared, response)


@pytest.mark.parametrize('url', [
    'https://user:pw@example.com:8443/feed.xml', 'https://bücher.de/feed', 'http://[2606:4700::1111]:8080/x',
    'https://example.com/a\\b',
])
def test_ordinary_urls_pass_the_raw_check(monkeypatch, url):
    monkeypatch.setattr(safe_http, 'validate_url', lambda u, private_hosts=None: u)
    _validate_for_tier(url, URLTrust.FEED_CONTENT)


def _redirect(location, next_url):
    session = safe_http._RevalidatingSession(URLTrust.FEED_CONTENT, 3)
    response = MagicMock()
    response.url = 'https://example.com/start'
    response.request.url = 'https://example.com/start'
    response.headers = {'location': location}
    prepared = MagicMock()
    prepared.url = next_url
    prepared.headers = {}
    with patch('utils.safe_http._validate_for_tier'):
        session.rebuild_auth(prepared, response)


@pytest.mark.parametrize('location', [
    '/media/My Show.mp3', 'episodes/a b.mp3', '/My Show/a\\b.mp3', 'My Show/ep 1.mp3?x=a b',
])
def test_a_relative_redirect_with_spaces_or_a_later_backslash_is_followed(location):
    _redirect(location, 'https://example.com/media/x.mp3')


@pytest.mark.parametrize('location', [
    '//127.0.0.1\\@8.8.8.8/', '/\\127.0.0.1/', '\\\\127.0.0.1/', '\\/127.0.0.1/',
    'http://127.0.0.1\\@8.8.8.8/',
])
def test_an_ambiguous_redirect_authority_is_refused(location):
    with pytest.raises(SSRFError):
        _redirect(location, 'https://127.0.0.1/')


def test_safe_head_stops_at_its_total_deadline():
    release = threading.Event()
    with patch('utils.safe_http._RevalidatingSession') as session:
        session.return_value.head.side_effect = lambda *a, **k: (release.wait(5), None)[1]
        start = time.monotonic()
        with pytest.raises(ResponseDeadlineError):
            safe_http.safe_head('http://127.0.0.1:1/', URLTrust.OPERATOR_CONFIGURED, deadline=time.monotonic() + 0.1)
        assert time.monotonic() - start < 2.0
        release.set()


def test_custom_headers_refuse_a_plain_session():
    with pytest.raises(ValueError, match='custom_headers'):
        safe_post('http://127.0.0.1:1/', URLTrust.OPERATOR_CONFIGURED, session=MagicMock(),
                  custom_headers={'X-Key': 'v'})


def test_a_stalled_resolution_in_the_preflight_ends_at_the_deadline_when_one_is_given(monkeypatch):
    import time
    from utils import safe_http
    monkeypatch.setattr(safe_http, '_validate_for_tier', lambda url, trust, private_hosts=None: time.sleep(1.0))
    started = time.monotonic()
    for call in (safe_http.safe_get, safe_http.safe_head):
        with pytest.raises(safe_http.ResponseDeadlineError):
            call('https://stall.example.com/f.xml', safe_http.URLTrust.FEED_CONTENT, deadline=time.monotonic() + 0.2)
    assert time.monotonic() - started < 0.8
    time.sleep(1.0)
