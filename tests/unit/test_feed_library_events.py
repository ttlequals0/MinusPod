"""Feed Added, Feed Updated and Feed Removed notification events fire from the feed routes."""
import io
from unittest.mock import patch

import pytest

from tests.app_bootstrap import bootstrap

bootstrap('feed_library_events_test_')

import email_service
import webhook_service
from api import get_database
from webhook_service import (
    EVENT_FEED_ADDED,
    EVENT_FEED_REMOVED,
    EVENT_FEED_UPDATED,
    VALID_EVENTS,
)
from tests.unit.thread_fakes import SyncThread

LIBRARY_EVENTS = (EVENT_FEED_ADDED, EVENT_FEED_UPDATED, EVENT_FEED_REMOVED)
PRIVATE_URL = 'https://user:pass@example.com/private/feed.xml?token=abc'


def _authed(client):
    with client.session_transaction() as sess:
        sess['authenticated'] = True
    client.get('/api/v1/auth/status')


def _csrf(client):
    for cookie in client._cookies.values():
        if cookie.key == 'minuspod_csrf':
            return {'X-CSRF-Token': cookie.value}
    return {}


@pytest.fixture(autouse=True)
def _reset_alert_dedup():
    webhook_service._last_alert_time.clear()
    yield
    webhook_service._last_alert_time.clear()


@pytest.fixture
def fired():
    with patch.object(webhook_service, '_fire_alert_event', return_value=True) as fire:
        yield fire


@pytest.fixture
def feed():
    db = get_database()
    db.create_podcast('lib-events-show', PRIVATE_URL, 'Show Title')
    yield 'lib-events-show'
    db.delete_podcast('lib-events-show')


def _calls(fired, event):
    return [c for c in fired.call_args_list if c.args[0] == event]


def _no_secrets(context):
    text = repr(context)
    for leaked in ('pass', 'private', 'token', 'abc'):
        assert leaked not in text
    assert context['feed_url'] == 'https://example.com'


class TestRegistration:
    def test_events_valid_with_email_formatters_but_off_by_default(self):
        for event in LIBRARY_EVENTS:
            assert event in VALID_EVENTS
            assert event in email_service.FORMATTERS
            assert event not in email_service.DEFAULT_EVENTS
        assert set(email_service.FORMATTERS) == VALID_EVENTS

    def test_formatters_render(self):
        ctx = {'slug': 's', 'podcast_name': 'P', 'feed_type': 'subscribed',
               'feed_url': 'https://example.com', 'changed': ['title'],
               'previous_name': 'Old', 'timestamp': 't'}
        for event in LIBRARY_EVENTS:
            subject, rows, _ = email_service.FORMATTERS[event](ctx)
            assert subject == f'[MinusPod] {event}: P'
            assert all(len(r) == 2 for r in rows)


class TestDispatch:
    def _fire(self, **kwargs):
        webhook = {'enabled': True, 'events': list(LIBRARY_EVENTS), 'url': 'https://hooks.example.com/x'}
        with patch.object(webhook_service.threading, 'Thread', SyncThread), \
             patch.object(webhook_service, 'load_webhooks', return_value=[webhook]), \
             patch.object(webhook_service, '_prepare_and_dispatch') as dispatch, \
             patch.object(webhook_service.email_service, 'send_event_email') as email:
            for slug in ('show-a', 'show-b'):
                webhook_service.fire_feed_library_event(
                    EVENT_FEED_ADDED, slug, 'Show', 'subscribed', PRIVATE_URL, **kwargs)
        return dispatch, email

    def test_two_feeds_in_a_row_are_not_deduplicated(self):
        dispatch, email = self._fire()
        assert dispatch.call_count == 2
        assert email.call_count == 2
        _no_secrets(dispatch.call_args[0][1])

    def test_email_false_sends_webhook_only(self):
        dispatch, email = self._fire(email=False)
        assert dispatch.call_count == 2
        email.assert_not_called()


class TestFeedAdded:
    def test_subscribed_feed(self, app_client, fired):
        _authed(app_client)
        with patch('api.feeds.validate_feed_source_url'), patch('main_app.feeds.refresh_rss_feed'):
            resp = app_client.post('/api/v1/feeds', json={'sourceUrl': PRIVATE_URL, 'slug': 'lib-added'},
                                   headers=_csrf(app_client))
        assert resp.status_code == 201, resp.get_json()
        try:
            (call,) = _calls(fired, EVENT_FEED_ADDED)
            ctx = call.args[1]
            assert ctx['slug'] == 'lib-added'
            assert ctx['feed_type'] == 'subscribed'
            _no_secrets(ctx)
            assert call.kwargs['dedup'] is False
            assert call.kwargs['email'] is True
            assert resp.get_json()['feedUrl'] not in repr(ctx)
        finally:
            get_database().delete_podcast('lib-added')

    def test_local_feed(self, app_client, fired):
        _authed(app_client)
        resp = app_client.post('/api/v1/feeds', json={'feedType': 'local', 'title': 'Lib Local'},
                               headers=_csrf(app_client))
        assert resp.status_code == 201, resp.get_json()
        slug = resp.get_json()['slug']
        try:
            (call,) = _calls(fired, EVENT_FEED_ADDED)
            assert call.args[1]['feed_type'] == 'local'
            assert call.args[1]['podcast_name'] == 'Lib Local'
            assert call.args[1]['feed_url'] == ''
        finally:
            get_database().delete_podcast(slug)

    def test_recents_feed_is_silent(self, app_client, fired):
        _authed(app_client)
        app_client.post('/api/v1/feeds', json={'feedType': 'recents', 'title': 'Recents'},
                        headers=_csrf(app_client))
        assert not _calls(fired, EVENT_FEED_ADDED)

    def test_opml_import_fires_per_feed_without_email(self, app_client, fired):
        _authed(app_client)
        opml = ('<opml version="2.0"><body>'
                '<outline type="rss" text="Lib Opml One" xmlUrl="https://user:pass@example.com/private/a.xml?token=abc"/>'
                '<outline type="rss" text="Lib Opml Two" xmlUrl="https://user:pass@example.com/private/b.xml?token=abc"/>'
                '</body></opml>')
        with patch('api.feeds.validate_feed_source_url'), patch('main_app.feeds.refresh_rss_feed'):
            resp = app_client.post('/api/v1/feeds/import-opml', data={'opml': (io.BytesIO(opml.encode()), 'f.opml')},
                                   content_type='multipart/form-data', headers=_csrf(app_client))
        body = resp.get_json()
        assert body['imported'] == 2, body
        try:
            calls = _calls(fired, EVENT_FEED_ADDED)
            assert len(calls) == 2
            for call in calls:
                assert call.kwargs['email'] is False
                _no_secrets(call.args[1])
        finally:
            for item in body['feeds']['imported']:
                get_database().delete_podcast(item['slug'])

    def test_config_import_helper_skips_one_offs_and_email(self, fired):
        import config_transfer
        db = get_database()
        db.create_podcast('lib-cfg', PRIVATE_URL, 'Cfg Show')
        try:
            config_transfer._fire_feeds_added(db, ['lib-cfg', 'one-offs', 'missing-slug'])
        finally:
            db.delete_podcast('lib-cfg')
        (call,) = _calls(fired, EVENT_FEED_ADDED)
        assert call.args[1]['slug'] == 'lib-cfg'
        assert call.kwargs['email'] is False
        _no_secrets(call.args[1])


class TestFeedUpdated:
    def _patch(self, client, slug, body):
        with patch('main_app.feeds.refresh_rss_feed'):
            return client.patch(f'/api/v1/feeds/{slug}', json=body, headers=_csrf(client))

    def test_settings_only_save_is_silent(self, app_client, fired, feed):
        _authed(app_client)
        resp = self._patch(app_client, feed, {'networkIdOverride': 'example-network'})
        assert resp.status_code == 200, resp.get_json()
        assert not _calls(fired, EVENT_FEED_UPDATED)

    def test_unchanged_title_override_is_silent(self, app_client, fired, feed):
        _authed(app_client)
        self._patch(app_client, feed, {'titleOverride': 'Same'})
        fired.reset_mock()
        self._patch(app_client, feed, {'titleOverride': 'Same'})
        assert not _calls(fired, EVENT_FEED_UPDATED)

    def test_title_change_emits_with_previous_name(self, app_client, fired, feed):
        _authed(app_client)
        resp = self._patch(app_client, feed, {'titleOverride': 'Renamed Show'})
        assert resp.status_code == 200, resp.get_json()
        (call,) = _calls(fired, EVENT_FEED_UPDATED)
        ctx = call.args[1]
        assert ctx['changed'] == ['title']
        assert ctx['previous_name'] == 'Show Title'
        assert ctx['podcast_name'] == 'Renamed Show'
        assert call.kwargs['dedup'] is False
        _no_secrets(ctx)

    def test_description_change_omits_previous_name(self, app_client, fired, feed):
        _authed(app_client)
        self._patch(app_client, feed, {'descriptionOverride': 'New words'})
        (call,) = _calls(fired, EVENT_FEED_UPDATED)
        assert call.args[1]['changed'] == ['description']
        assert 'previous_name' not in call.args[1]

    def test_source_url_change_emits(self, app_client, fired, feed):
        _authed(app_client)
        with patch('api.feeds._validate_source_url', return_value=('https://example.org/new.xml', None)):
            resp = self._patch(app_client, feed, {'sourceUrl': 'https://example.org/new.xml'})
        assert resp.status_code == 200, resp.get_json()
        (call,) = _calls(fired, EVENT_FEED_UPDATED)
        assert call.args[1]['changed'] == ['source_url']
        assert call.args[1]['feed_url'] == 'https://example.org'


class TestFeedRemoved:
    def test_delete_emits_after_delete(self, app_client, fired):
        _authed(app_client)
        db = get_database()
        db.create_podcast('lib-removed', PRIVATE_URL, 'Gone Show')
        resp = app_client.delete('/api/v1/feeds/lib-removed', headers=_csrf(app_client))
        assert resp.status_code == 200, resp.get_json()
        assert db.get_podcast_by_slug('lib-removed') is None
        (call,) = _calls(fired, EVENT_FEED_REMOVED)
        assert call.args[1]['slug'] == 'lib-removed'
        assert call.args[1]['podcast_name'] == 'Gone Show'
        _no_secrets(call.args[1])

    def test_missing_feed_is_silent(self, app_client, fired):
        _authed(app_client)
        resp = app_client.delete('/api/v1/feeds/lib-never-existed', headers=_csrf(app_client))
        assert resp.status_code == 404
        assert not _calls(fired, EVENT_FEED_REMOVED)

    def test_failed_delete_is_silent(self, app_client, fired):
        _authed(app_client)
        db = get_database()
        db.create_podcast('lib-busy', PRIVATE_URL, 'Busy Show')
        try:
            with patch.object(type(db), 'delete_podcast', return_value=False):
                resp = app_client.delete('/api/v1/feeds/lib-busy', headers=_csrf(app_client))
            assert resp.status_code == 404
            assert not _calls(fired, EVENT_FEED_REMOVED)
        finally:
            db.delete_podcast('lib-busy')
