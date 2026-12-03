"""Tests for utils.safe_http trust-tier validation and redirect guards."""
import itertools
import time
from unittest.mock import MagicMock, patch

import pytest

from utils.safe_http import (
    URLTrust,
    ResponseDeadlineError,
    ResponseTooLargeError,
    read_response_capped,
    stream_to_file_capped,
    _reject_https_downgrade,
    _validate_for_tier,
    safe_get,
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


def _slow_chunks(chunk_size):
    for _ in itertools.count():
        time.sleep(0.02)
        yield b'x'


def test_read_response_capped_stops_a_slow_body_at_the_deadline():
    response = MagicMock()
    response.iter_content = _slow_chunks
    start = time.monotonic()
    with pytest.raises(ResponseDeadlineError):
        read_response_capped(response, 1_000_000, deadline=start + 0.2)
    assert time.monotonic() - start < 2.0


def test_read_response_capped_without_deadline_reads_to_the_end():
    response = MagicMock()
    response.iter_content = lambda chunk_size: itertools.islice(_slow_chunks(chunk_size), 3)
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
