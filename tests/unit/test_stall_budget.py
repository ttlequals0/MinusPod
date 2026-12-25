"""Stalled deadline workers are budgeted per destination host, with a global backstop."""
import threading
import time
from unittest.mock import patch

import pytest

from tests.app_bootstrap import bootstrap

bootstrap('stall_budget_test_')

from utils import safe_http  # noqa: E402
from utils.safe_http import ResponseDeadlineError, StallBudgetExceeded, URLTrust, safe_get, safe_head  # noqa: E402

TRUST = URLTrust.OPERATOR_CONFIGURED


class _FrozenClock:
    """The real time module with monotonic() pinned, so admission never sees a test deadline as spent."""

    def __init__(self):
        self._now = time.monotonic()

    def monotonic(self):
        return self._now

    def __getattr__(self, name):
        return getattr(time, name)


@pytest.fixture
def stalled_session():
    release = threading.Event()

    def block(*a, **k):
        release.wait()  # unbounded: a timeout would free the host budget mid-test and hand late.close() a bool
        return None

    # Frozen clock: a slow pre-flight on a loaded runner must not spend the 0.02 s deadline before a worker starts.
    with patch('utils.safe_http.time', _FrozenClock()), patch('utils.safe_http._validate_for_tier'), \
            patch('utils.safe_http._RevalidatingSession') as session:
        session.return_value.get.side_effect = block
        session.return_value.head.side_effect = block
        yield release
    release.set()


def _stall(url):
    with pytest.raises(ResponseDeadlineError) as info:
        safe_get(url, TRUST, deadline=time.monotonic() + 0.02)
    # A deadline spent before the worker started would stall nothing and leave the count short.
    assert isinstance(info.value, safe_http._WorkerAbandoned), info.value
    return info.value


def _drain(release):
    release.set()
    for _ in range(300):
        if safe_http._stalled_workers == 0:
            return
        time.sleep(0.01)


def test_the_budget_exception_is_a_deadline_error():
    assert issubclass(StallBudgetExceeded, ResponseDeadlineError)


def test_a_host_at_its_cap_fails_fast_and_other_hosts_are_unaffected(stalled_session):
    cap = safe_http._MAX_STALLED_PER_HOST
    for _ in range(cap):
        assert not isinstance(_stall('http://a.example.com/x'), StallBudgetExceeded)
    start = time.monotonic()
    with pytest.raises(StallBudgetExceeded):
        safe_get('http://A.example.com/y', TRUST, deadline=time.monotonic() + 5)
    assert time.monotonic() - start < 1.0
    assert not isinstance(_stall('http://b.example.com/x'), StallBudgetExceeded)
    _drain(stalled_session)


def test_safe_head_is_budgeted_by_host_too(stalled_session):
    for _ in range(safe_http._MAX_STALLED_PER_HOST):
        with pytest.raises(safe_http._WorkerAbandoned):
            safe_head('http://h.example.com/x', TRUST, deadline=time.monotonic() + 0.02)
    with pytest.raises(StallBudgetExceeded):
        safe_head('http://h.example.com/x', TRUST, deadline=time.monotonic() + 5)
    _drain(stalled_session)


def test_the_global_backstop_still_trips(stalled_session, monkeypatch):
    monkeypatch.setattr(safe_http, '_MAX_STALLED_WORKERS', 3)
    monkeypatch.setattr(safe_http, '_MAX_STALLED_PER_HOST', 2)
    for host in ('a', 'b'):
        _stall(f'http://{host}.example.com/x')
    _stall('http://c.example.com/x')
    with pytest.raises(StallBudgetExceeded):
        safe_get('http://d.example.com/x', TRUST, deadline=time.monotonic() + 5)
    _drain(stalled_session)


def test_counters_return_to_zero_when_abandoned_workers_finish(stalled_session):
    _stall('http://a.example.com/x')
    _stall('http://b.example.com/x')
    assert safe_http._stalled_workers == 2
    _drain(stalled_session)
    assert safe_http._stalled_workers == 0
    assert safe_http._stalled_by_host == {}


class TestCapacitySkipIsNotAFailure:
    URL = 'https://stalled.example.com/feed.xml'

    def _breaker(self):
        import rss_parser
        breaker = rss_parser._get_rss_circuit_breaker(self.URL)
        breaker.record_failure = lambda *a, **k: pytest.fail('capacity skip recorded a breaker failure')
        return breaker

    def test_fetch_feed_records_no_breaker_failure(self):
        from rss_parser import RSSParser
        self._breaker()
        with patch('rss_parser.safe_get', side_effect=StallBudgetExceeded('busy')):
            assert RSSParser().fetch_feed(self.URL) is None

    def test_fetch_feed_conditional_flags_the_skip_and_records_no_breaker_failure(self):
        from rss_parser import RSSParser
        self._breaker()
        meta = {}
        with patch('rss_parser.safe_get', side_effect=StallBudgetExceeded('busy')):
            assert RSSParser().fetch_feed_conditional(self.URL, meta=meta) == (None, None, None)
        assert meta['capacity_skip'] is True

    def test_a_real_deadline_still_counts_as_a_breaker_failure(self):
        import rss_parser
        from rss_parser import RSSParser
        breaker = rss_parser._get_rss_circuit_breaker('https://slowhost.example.com/f.xml')
        calls = []
        breaker.record_failure = lambda *a, **k: calls.append(1)
        with patch('rss_parser.safe_get', side_effect=ResponseDeadlineError('late')):
            RSSParser().fetch_feed('https://slowhost.example.com/f.xml')
        assert calls == [1]

    def test_the_refresh_counts_no_feed_failure(self, monkeypatch):
        import main_app.feeds as mf
        monkeypatch.setattr(mf.db, 'get_podcast_row', lambda slug: {
            'slug': slug, 'title': 'T', 'source_url': self.URL})
        monkeypatch.setattr(mf.db, 'update_podcast', lambda *a, **k: None)
        for name in ('is_local_feed', 'is_recents_feed', 'is_youtube_feed'):
            monkeypatch.setattr(mf, name, lambda p: False)
        monkeypatch.setattr(mf, '_parse_backoff_remaining', lambda p: 0.0)
        for name in ('start_feed_refresh', 'complete_feed_refresh', 'remove_feed_refresh'):
            monkeypatch.setattr(mf.status_service, name, lambda *a, **k: None)

        def skipped(*a, meta=None, **k):
            meta.update(capacity_skip=True)
            return None, None, None

        monkeypatch.setattr(mf.rss_parser, 'fetch_feed_conditional', skipped)
        failures = []
        monkeypatch.setattr(mf, '_record_refresh_failure', lambda *a, **k: failures.append(a))
        outcome = mf.refresh_rss_feed('stalled-feed', self.URL, force=True)
        assert (outcome.success, outcome.status) == (False, 'failed')
        assert failures == []

    def test_the_head_proxy_answers_as_for_an_upstream_timeout(self):
        from werkzeug.exceptions import ServiceUnavailable
        from main_app import routes
        for exc in (StallBudgetExceeded('busy'), ResponseDeadlineError('late')):
            with patch.object(routes, 'safe_head', side_effect=exc), \
                    patch.object(routes.db, 'get_podcast_by_slug', return_value=None), \
                    pytest.raises(ServiceUnavailable):
                routes._head_upstream('s', 'a1b2c3d4e5f6', 'https://stalled.example.com/a.mp3')
