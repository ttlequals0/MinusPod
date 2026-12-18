"""Effective base URL: precedence, validation and every reader that used to read BASE_URL directly."""
import pytest
from flask import Flask

import base_url
from rss_parser import RSSParser
from utils.episode_paths import episode_ui_url
from api.auth_state import session_cookie_secure


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    monkeypatch.delenv('BASE_URL', raising=False)
    monkeypatch.delenv('MINUSPOD_APP_BASE_URL', raising=False)
    base_url._warned_app_values.clear()
    monkeypatch.delenv('UI_BASE_URL', raising=False)
    monkeypatch.delenv('SESSION_COOKIE_SECURE', raising=False)


def test_default_when_nothing_is_set(temp_db):
    assert base_url.effective_base_url(temp_db) == ('http://localhost:8000', 'default')


def test_saved_beats_default(temp_db):
    temp_db.set_setting('base_url', 'http://box.local:8000')
    assert base_url.effective_base_url(temp_db) == ('http://box.local:8000', 'saved')


def test_env_beats_saved(temp_db, monkeypatch):
    temp_db.set_setting('base_url', 'http://box.local:8000')
    monkeypatch.setenv('BASE_URL', 'https://pods.example.com')
    assert base_url.effective_base_url(temp_db) == ('https://pods.example.com', 'env')


@pytest.mark.parametrize('blank', ['', '   '])
def test_blank_env_counts_as_unset(temp_db, monkeypatch, blank):
    temp_db.set_setting('base_url', 'http://box.local:8000')
    monkeypatch.setenv('BASE_URL', blank)
    assert base_url.effective_base_url(temp_db) == ('http://box.local:8000', 'saved')


def test_app_beats_default(temp_db, monkeypatch):
    monkeypatch.setenv('MINUSPOD_APP_BASE_URL', 'http://mac.local:8000/')
    assert base_url.effective_base_url(temp_db) == ('http://mac.local:8000', 'app')


def test_saved_beats_app_and_env_beats_both(temp_db, monkeypatch):
    monkeypatch.setenv('MINUSPOD_APP_BASE_URL', 'http://mac.local:8000')
    temp_db.set_setting('base_url', 'http://box.local:8000')
    assert base_url.effective_base_url(temp_db) == ('http://box.local:8000', 'saved')
    monkeypatch.setenv('BASE_URL', 'https://pods.example.com')
    assert base_url.effective_base_url(temp_db) == ('https://pods.example.com', 'env')


@pytest.mark.parametrize('blank', ['', '   '])
def test_blank_app_value_counts_as_unset(temp_db, monkeypatch, blank):
    monkeypatch.setenv('MINUSPOD_APP_BASE_URL', blank)
    assert base_url.effective_base_url(temp_db) == ('http://localhost:8000', 'default')


def test_invalid_app_value_falls_back_with_one_warning(temp_db, monkeypatch, caplog):
    monkeypatch.setenv('MINUSPOD_APP_BASE_URL', 'ftp://mac.local')
    with caplog.at_level('WARNING', logger='base_url'):
        assert base_url.effective_base_url(temp_db) == ('http://localhost:8000', 'default')
        assert base_url.effective_base_url(temp_db) == ('http://localhost:8000', 'default')
    assert len([r for r in caplog.records if "MINUSPOD_APP_BASE_URL" in r.getMessage()]) == 1


def test_configured_base_url_returns_the_app_address(temp_db, monkeypatch):
    assert base_url.configured_base_url(temp_db) == ''
    monkeypatch.setenv('MINUSPOD_APP_BASE_URL', 'http://mac.local:8000')
    assert base_url.configured_base_url(temp_db) == 'http://mac.local:8000'


def test_saved_change_is_visible_without_a_restart(temp_db):
    temp_db.set_setting('base_url', 'http://one.local')
    assert base_url.get_base_url(temp_db) == 'http://one.local'
    temp_db.set_setting('base_url', 'http://two.local')
    assert base_url.get_base_url(temp_db) == 'http://two.local'


@pytest.mark.parametrize('value, expected', [
    ('http://your-server:8000', 'http://your-server:8000'),
    ('  https://pods.example.com/  ', 'https://pods.example.com'),
    ('https://example.com/minuspod/', 'https://example.com/minuspod'),
    ('HTTP://Example.com', 'HTTP://Example.com'),
])
def test_valid_values(value, expected):
    assert base_url.normalize_base_url(value) == (expected, None)


@pytest.mark.parametrize('value', [
    '', '   ', None, 5, 'example.com', 'ftp://example.com', 'http://', 'http:///path',
    'https://example.com?x=1', 'https://example.com/#frag', 'https://example.com#', 'https://example.com?',
    'https://user:pw@example.com', 'https://exa mple.com', 'http://host:99999', 'http://host:abc',
])
def test_invalid_values(value):
    url, problem = base_url.normalize_base_url(value)
    assert url is None and problem


def test_url_prefix_must_be_included(monkeypatch):
    monkeypatch.setattr(base_url.config, 'URL_PREFIX', '/minuspod')
    assert base_url.normalize_base_url('https://example.com')[0] is None
    assert base_url.normalize_base_url('https://example.com/minuspod/')[0] == 'https://example.com/minuspod'


# Readers keep producing the same URLs when the env var is set.

def test_rss_parser_uses_env(temp_db, monkeypatch):
    monkeypatch.setenv('BASE_URL', 'http://a.test')
    assert RSSParser()._resolved_base_url() == 'http://a.test'
    assert RSSParser(base_url='http://injected.test')._resolved_base_url() == 'http://injected.test'


def test_rss_parser_follows_saved_when_env_unset(temp_db):
    temp_db.set_setting('base_url', 'http://saved.test')
    assert RSSParser()._resolved_base_url() == 'http://saved.test'


def test_episode_ui_url(temp_db, monkeypatch):
    monkeypatch.setenv('BASE_URL', 'https://pods.example.com/')
    assert episode_ui_url('show', 'abc') == 'https://pods.example.com/ui/feeds/show/episodes/abc'
    monkeypatch.setenv('UI_BASE_URL', 'https://ui.example.com')
    assert episode_ui_url('show', 'abc') == 'https://ui.example.com/ui/feeds/show/episodes/abc'


def test_episode_ui_url_uses_saved_address(temp_db):
    temp_db.set_setting('base_url', 'http://saved.test')
    assert episode_ui_url('show', 'abc') == 'http://saved.test/ui/feeds/show/episodes/abc'


def test_public_feed_url_uses_env_then_saved(temp_db, monkeypatch):
    from api.feeds import _public_feed_url
    temp_db.set_setting('base_url', 'http://saved.test')
    assert _public_feed_url('show', None) == 'http://saved.test/show'
    monkeypatch.setenv('BASE_URL', 'https://pods.example.com')
    assert _public_feed_url('show', None) == 'https://pods.example.com/show'


def test_gpodder_does_not_publish_the_default(temp_db, monkeypatch):
    assert base_url.configured_base_url(temp_db) == ''
    temp_db.set_setting('base_url', 'https://pods.example.com')
    assert base_url.configured_base_url(temp_db) == 'https://pods.example.com'
    monkeypatch.setenv('BASE_URL', 'https://env.example.com')
    assert base_url.configured_base_url(temp_db) == 'https://env.example.com'


# Secure flag matrix: (SESSION_COOKIE_SECURE, env BASE_URL, saved, request scheme) -> decision.

@pytest.mark.parametrize('explicit, env, saved, scheme, configured, expected', [
    ('true', None, 'http://x.local', 'http', False, False),
    ('false', None, 'https://x.example.com', 'https', True, True),
    ('true', 'http://env.local', None, 'http', True, True),
    ('auto', 'http://env.local', 'https://x.example.com', 'https', False, False),
    (None, 'https://env.example.com', 'http://x.local', 'http', True, True),
    (None, None, 'http://x.local', 'https', True, True),
    (None, None, 'http://x.local', 'http', True, False),
    (None, None, 'https://x.example.com', 'http', False, True),
    ('auto', None, 'http://x.local', 'http', True, False),
    ('auto', None, 'https://x.example.com', 'http', True, True),
    (None, None, None, 'http', True, False),
    (None, None, None, 'https', False, True),
    ('auto', None, None, 'http', True, False),
    ('auto', None, None, 'https', True, True),
])
def test_cookie_secure_decision(temp_db, monkeypatch, explicit, env, saved, scheme, configured, expected):
    if explicit is not None:
        monkeypatch.setenv('SESSION_COOKIE_SECURE', explicit)
    if env is not None:
        monkeypatch.setenv('BASE_URL', env)
    if saved is not None:
        temp_db.set_setting('base_url', saved)
    with Flask(__name__).test_request_context('/', base_url=f'{scheme}://host.example'):
        assert session_cookie_secure(configured) is expected


def test_cookie_secure_outside_a_request_keeps_the_startup_value(temp_db):
    temp_db.set_setting('base_url', 'http://x.local')
    assert session_cookie_secure(True) is True


def test_cookie_secure_is_read_once_per_request(temp_db, monkeypatch):
    reads = []
    real = temp_db.get_setting
    monkeypatch.setattr(temp_db, 'get_setting', lambda key: (reads.append(key), real(key))[1])
    temp_db.set_setting('base_url', 'http://x.local')
    with Flask(__name__).test_request_context('/'), base_url.base_url_scope():
        assert session_cookie_secure(True) is False
        assert session_cookie_secure(True) is False
    assert reads == ['base_url']


def _feed_with_items(count):
    items = ''.join(
        f'<item><title>E{i}</title><guid>g{i}</guid><pubDate>Wed, 01 Jan 2025 00:00:00 +0000</pubDate>'
        f'<enclosure url="https://cdn.example.com/{i}.mp3" type="audio/mpeg" length="100" /></item>'
        for i in range(count))
    return ('<?xml version="1.0" encoding="UTF-8"?><rss version="2.0"><channel><title>T</title>'
            f'<link>https://example.com</link><description>d</description>{items}</channel></rss>')


def _count_base_url_reads(db, monkeypatch):
    reads = []
    real = db.get_setting
    monkeypatch.setattr(db, 'get_setting', lambda key: (reads.append(key), real(key))[1])
    return reads


def test_a_feed_build_reads_the_saved_address_once(temp_db, monkeypatch):
    temp_db.set_setting('base_url', 'http://saved.test')
    parser = RSSParser()
    reads = _count_base_url_reads(temp_db, monkeypatch)
    xml = parser.modify_feed(_feed_with_items(40), 'pod')
    assert xml.count('http://saved.test/episodes/pod/') >= 40
    assert reads.count('base_url') == 1


def test_a_scope_reads_once_and_a_write_is_seen_after_forgetting(temp_db, monkeypatch):
    temp_db.set_setting('base_url', 'http://one.test')
    reads = _count_base_url_reads(temp_db, monkeypatch)
    with base_url.base_url_scope():
        assert [base_url.get_base_url() for _ in range(5)] == ['http://one.test'] * 5
        temp_db.set_setting('base_url', 'http://two.test')
        base_url.forget_scoped_base_url()
        assert base_url.get_base_url() == 'http://two.test'
    assert reads.count('base_url') == 2
    assert base_url.get_base_url() == 'http://two.test'


def test_put_returns_and_reads_the_new_value_in_the_same_request(temp_db):
    from main_app import app
    from api import limiter
    app.config['TESTING'] = True
    limiter.enabled = False
    temp_db.set_setting('base_url', 'http://old.test')
    with app.test_request_context('/api/v1/settings/base-url', method='PUT',
                                  json={'baseUrl': 'http://new.test/'}):
        token = base_url.open_scope()
        try:
            assert base_url.get_base_url() == 'http://old.test'
            from api.settings.operations import update_base_url
            resp = update_base_url.__wrapped__() if hasattr(update_base_url, '__wrapped__') else update_base_url()
            body = resp.get_json() if hasattr(resp, 'get_json') else resp[0].get_json()
            assert body == {'baseUrl': {'value': 'http://new.test', 'source': 'saved'}}
            assert base_url.get_base_url() == 'http://new.test'
        finally:
            base_url.close_scope(token)
    limiter.enabled = True


def test_a_fresh_scope_sees_the_saved_value_and_scopes_do_not_leak(temp_db):
    temp_db.set_setting('base_url', 'http://one.test')
    with base_url.base_url_scope():
        assert base_url.get_base_url() == 'http://one.test'
    temp_db.set_setting('base_url', 'http://two.test')
    assert base_url.get_base_url() == 'http://two.test'
    with base_url.base_url_scope():
        assert base_url.get_base_url() == 'http://two.test'
    assert base_url._scope.get() is None


def test_a_background_thread_does_not_inherit_the_request_scope(temp_db):
    import threading
    temp_db.set_setting('base_url', 'http://one.test')
    seen = []
    with base_url.base_url_scope():
        base_url.get_base_url()
        temp_db.set_setting('base_url', 'http://two.test')
        thread = threading.Thread(target=lambda: seen.append(base_url.get_base_url()))
        thread.start()
        thread.join()
    assert seen == ['http://two.test']
