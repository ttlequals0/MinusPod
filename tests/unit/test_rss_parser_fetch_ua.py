"""User-Agent header on the initial RSS fetch.

Some feed hosts reject the default python-requests UA with 403. fetch_feed must pass APP_USER_AGENT like
fetch_feed_conditional, or add_feed slug derivation fails on UA-strict hosts (the title fetch returns None).
"""
import logging
import re
import threading
import time

import requests
import pytest
from unittest.mock import MagicMock, patch

import defusedxml
defusedxml.defuse_stdlib()

from config import APP_USER_AGENT
import rss_parser
from rss_parser import RSSParser
from utils.circuit_breaker import CircuitBreaker, CircuitBreakerOpen
from utils.http import safe_url_for_log
from utils.url import SSRFError


def _ok_response(body: bytes = b"<rss><channel><title>X</title></channel></rss>"):
    resp = MagicMock()
    resp.status_code = 200
    resp.headers = {'Content-Type': 'application/rss+xml'}
    resp.raise_for_status = MagicMock()
    resp.iter_content = MagicMock(return_value=iter([body]))
    resp.content = body
    resp.text = body.decode('utf-8')
    return resp


class TestFetchFeedSendsAppUserAgent:
    def test_initial_fetch_passes_app_user_agent(self):
        rp = RSSParser()
        with patch('rss_parser.safe_get') as mock_get:
            mock_get.return_value = _ok_response()
            with patch('rss_parser.read_response_capped', return_value=b"<rss/>"):
                rp.fetch_feed('https://example.com/feed.xml')

        assert mock_get.called
        _, kwargs = mock_get.call_args
        headers = kwargs.get('headers') or {}
        assert headers.get('User-Agent') == APP_USER_AGENT, (
            "fetch_feed must pass APP_USER_AGENT to safe_get; otherwise "
            "UA-strict feed hosts (e.g. feeds.podcastindex.org) reject the "
            "request with 403 and slug derivation fails."
        )

    def test_gzip_retry_also_passes_user_agent(self):
        """The gzip-fallback retry path inside fetch_feed must keep the UA."""
        rp = RSSParser()
        captured_headers = []

        def fake_safe_get(*args, **kwargs):
            captured_headers.append(kwargs.get('headers') or {})
            if len(captured_headers) == 1:
                # First call: simulate the gzip-decode error.
                raise requests.exceptions.ContentDecodingError("bad gzip")
            return _ok_response()

        with patch('rss_parser.safe_get', side_effect=fake_safe_get):
            with patch('rss_parser.read_response_capped', return_value=b"<rss/>"):
                rp.fetch_feed('https://example.com/feed.xml')

        assert len(captured_headers) == 2
        # Both attempts carry the project UA; retry must not regress this.
        assert captured_headers[0].get('User-Agent') == APP_USER_AGENT
        assert captured_headers[1].get('User-Agent') == APP_USER_AGENT
        # Retry also forces identity encoding.
        assert captured_headers[1].get('Accept-Encoding') == 'identity'

    def test_gzip_retry_names_the_feed_it_retried(self, caplog):
        """Three of these landed in a day with no way to tell which origin
        produced them."""
        import requests

        rp = RSSParser()
        calls = []

        def fake_safe_get(*args, **kwargs):
            calls.append(1)
            if len(calls) == 1:
                raise requests.exceptions.ContentDecodingError("bad gzip")
            return _ok_response()

        with patch('rss_parser.safe_get', side_effect=fake_safe_get), \
             patch('rss_parser.read_response_capped', return_value=b"<rss/>"), \
             caplog.at_level(logging.WARNING):
            rp.fetch_feed('https://feeds.example.com/show.xml')

        gzip_warnings = [r.getMessage() for r in caplog.records
                         if 'Gzip decompression failed' in r.getMessage()]
        assert gzip_warnings
        # Compared as a whole field rather than a substring: the point is that
        # the scrubbed origin is reported, and a substring test would pass on
        # any message that merely contained it.
        logged_url = re.search(r'url=(\S+)', gzip_warnings[0]).group(1)
        assert logged_url == safe_url_for_log('https://feeds.example.com/show.xml')


class TestRSSCircuitProbeRelease:
    @pytest.mark.parametrize('method', ['fetch_feed', 'fetch_feed_conditional'])
    def test_ssrf_result_releases_half_open_probe(self, method):
        url = 'https://example.com/feed.xml'
        breaker = CircuitBreaker(
            'rss-example.com', failure_threshold=1, recovery_timeout=60)
        breaker.record_failure()
        breaker._last_failure_time = time.time() - 61
        rss_parser._rss_circuit_breakers['example.com'] = breaker

        with patch('rss_parser.safe_get', side_effect=SSRFError('blocked')):
            result = getattr(RSSParser(), method)(url)

        assert result is None or result == (None, None, None)
        breaker.check()

    @pytest.mark.parametrize('method', ['fetch_feed', 'fetch_feed_conditional'])
    @pytest.mark.parametrize('outcome', ['success', 'failure'])
    def test_expired_probe_cannot_complete_replacement_lease(self, method, outcome):
        url = 'https://example.com/feed.xml'
        breaker = CircuitBreaker(
            'rss-example.com', failure_threshold=1, recovery_timeout=60)
        breaker.record_failure()
        breaker._last_failure_time = time.time() - 61
        rss_parser._rss_circuit_breakers['example.com'] = breaker
        entered = threading.Event()
        release = threading.Event()

        def fetch(*args, **kwargs):
            entered.set()
            release.wait(timeout=2)
            if outcome == 'failure':
                raise requests.RequestException('offline')
            return _ok_response()

        with patch('rss_parser.safe_get', side_effect=fetch), \
             patch('rss_parser.read_response_capped', return_value=b'<rss/>'):
            worker = threading.Thread(target=getattr(RSSParser(), method), args=(url,))
            worker.start()
            assert entered.wait(timeout=2)
            with breaker._lock:
                breaker._half_open_probe_started = time.time() - 61
            current_token = breaker.check()
            release.set()
            worker.join(timeout=2)

        assert not worker.is_alive()
        with pytest.raises(CircuitBreakerOpen):
            breaker.check()
        breaker.release_probe(current_token)


class TestFeedFetchesHaveATotalDeadline:
    @staticmethod
    def _slow_response():
        resp = _ok_response()

        def slow(chunk_size=65536):
            while True:
                time.sleep(0.02)
                yield b'<rss>'

        resp.iter_content = slow
        return resp

    def test_fetch_feed_gives_up_when_the_body_never_ends(self, monkeypatch):
        monkeypatch.setattr(rss_parser, 'FEED_FETCH_DEADLINE_S', 0.2)
        with patch('rss_parser.safe_get', return_value=self._slow_response()) as get:
            start = time.monotonic()
            assert RSSParser().fetch_feed('https://example.com/slow-a.xml') is None
        assert time.monotonic() - start < 2.0
        assert get.call_args.kwargs['deadline'] is not None

    def test_fetch_feed_conditional_gives_up_when_the_body_never_ends(self, monkeypatch):
        monkeypatch.setattr(rss_parser, 'FEED_FETCH_DEADLINE_S', 0.2)
        with patch('rss_parser.safe_get', return_value=self._slow_response()) as get:
            start = time.monotonic()
            assert RSSParser().fetch_feed_conditional('https://example.com/slow-b.xml') == (None, None, None)
        assert time.monotonic() - start < 2.0
        assert get.call_args.kwargs['deadline'] is not None
