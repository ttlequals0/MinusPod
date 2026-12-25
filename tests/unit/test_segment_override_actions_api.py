"""Segment action override rows through the feeds API and configuration export and import."""
import json

import pytest

from tests.app_bootstrap import bootstrap

bootstrap('segment_override_actions_api_test_')

import config_transfer  # noqa: E402
from config_transfer import ConfigTransferError  # noqa: E402


def _authed(client):
    with client.session_transaction() as sess:
        sess['authenticated'] = True
    client.get('/api/v1/auth/status')


def _csrf_headers(client):
    cookie = client.get_cookie('minuspod_csrf')
    return {'X-CSRF-Token': cookie.value} if cookie else {}


@pytest.fixture
def seeded_feed(app_client):
    from api import get_database
    db = get_database()
    slug = 'segment-override-api-feed'
    db.create_podcast(slug, 'https://example.com/feed.xml', 'Segment Override API Test')
    yield {'slug': slug, 'db': db}
    db.delete_podcast(slug)


class TestFeedApi:
    def test_a_new_feed_has_no_override_rows(self, app_client, seeded_feed):
        _authed(app_client)
        feed = app_client.get(f"/api/v1/feeds/{seeded_feed['slug']}").get_json()
        assert feed['segmentOverrideActions'] is None

    def test_patch_stores_and_replaces_the_map(self, app_client, seeded_feed):
        slug, db = seeded_feed['slug'], seeded_feed['db']
        _authed(app_client)
        headers = _csrf_headers(app_client)
        r = app_client.patch(f'/api/v1/feeds/{slug}', headers=headers, json={
            'segmentOverrideActions': {'known_pattern': 'mark', 'inserted_ad': 'category'}})
        assert r.status_code == 200, r.get_data(as_text=True)
        assert app_client.get(f'/api/v1/feeds/{slug}').get_json()['segmentOverrideActions'] == {
            'known_pattern': 'mark', 'inserted_ad': 'category'}
        assert db.resolve_segment_actions(slug).overrides == {
            'known_pattern': 'mark', 'inserted_ad': 'category'}

        r = app_client.patch(f'/api/v1/feeds/{slug}', headers=headers, json={
            'segmentOverrideActions': {'inserted_ad': 'beep'}})
        assert r.status_code == 200, r.get_data(as_text=True)
        assert db.resolve_segment_actions(slug).overrides == {
            'known_pattern': 'remove', 'inserted_ad': 'beep'}

        r = app_client.patch(f'/api/v1/feeds/{slug}', headers=headers, json={'segmentOverrideActions': None})
        assert r.status_code == 200, r.get_data(as_text=True)
        assert db.get_podcast_by_slug(slug)['segment_override_actions'] is None

    def test_patch_leaves_the_category_map_alone(self, app_client, seeded_feed):
        slug, db = seeded_feed['slug'], seeded_feed['db']
        _authed(app_client)
        headers = _csrf_headers(app_client)
        app_client.patch(f'/api/v1/feeds/{slug}', headers=headers,
                         json={'segmentCategoryActions': {'sponsor': 'mark'}})
        app_client.patch(f'/api/v1/feeds/{slug}', headers=headers,
                         json={'segmentOverrideActions': {'known_pattern': 'keep'}})
        assert db.resolve_segment_actions(slug)['sponsor'] == 'mark'

    @pytest.mark.parametrize('value', [
        {'sponsor': 'remove'}, {'known_pattern': 'skip'}, 'remove', ['known_pattern'],
    ])
    def test_patch_rejects_bad_values(self, app_client, seeded_feed, value):
        _authed(app_client)
        r = app_client.patch(f"/api/v1/feeds/{seeded_feed['slug']}", headers=_csrf_headers(app_client),
                             json={'segmentOverrideActions': value})
        assert r.status_code == 400, r.get_data(as_text=True)


def _document(settings=None, feeds=None):
    return {
        'format': config_transfer.FORMAT,
        'formatVersion': config_transfer.FORMAT_VERSION,
        'appVersion': '2.105.5',
        'exportedAt': '2026-12-22T00:00:00+00:00',
        'containsSecrets': True,
        'settings': settings or {},
        'feeds': feeds or [],
    }


def _apply(db, document, scope='global'):
    preview = config_transfer.build_preview(db, document, scope)
    config_transfer.apply_config(db, document, scope, None, preview['previewToken'])
    return preview


def _global_rows(db):
    return json.loads(db.get_setting('segment_override_actions'))


class TestConfigTransfer:
    def test_export_carries_the_global_rows_and_a_feed_map(self, temp_db):
        temp_db.set_setting('segment_override_actions',
                            json.dumps({'known_pattern': 'beep', 'inserted_ad': 'category'}), is_default=False)
        temp_db.create_podcast('export-feed', 'https://example.com/feed.xml', 'Export')
        temp_db.update_podcast('export-feed', segment_override_actions=json.dumps({'known_pattern': 'mark'}))

        exported = config_transfer.export_config(temp_db, '2.105.5')
        assert exported['settings']['segment_override_actions'] == {
            'known_pattern': 'beep', 'inserted_ad': 'category'}
        assert 'dai_differential_overrides_keep' not in exported['settings']
        feed = next(f for f in exported['feeds'] if f['slug'] == 'export-feed')
        assert feed['settings']['segment_override_actions'] == {'known_pattern': 'mark'}

    def test_import_round_trips_the_rows(self, temp_db):
        _apply(temp_db, _document({'segment_override_actions': {'known_pattern': 'mark', 'inserted_ad': 'keep'}}))
        assert _global_rows(temp_db) == {'known_pattern': 'mark', 'inserted_ad': 'keep'}

    def test_a_partial_import_merges_over_the_destination(self, temp_db):
        temp_db.set_setting('segment_override_actions',
                            json.dumps({'known_pattern': 'beep', 'inserted_ad': 'remove'}), is_default=False)
        _apply(temp_db, _document({'segment_override_actions': {'inserted_ad': 'category'}}))
        assert _global_rows(temp_db) == {'known_pattern': 'beep', 'inserted_ad': 'category'}

    @pytest.mark.parametrize('legacy, expected', [(False, 'category'), (True, 'remove')])
    def test_an_older_export_maps_the_retired_switch(self, temp_db, legacy, expected):
        temp_db.set_setting('segment_override_actions',
                            json.dumps({'known_pattern': 'mark', 'inserted_ad': 'beep'}), is_default=False)
        preview = _apply(temp_db, _document({'dai_differential_overrides_keep': legacy}))
        assert preview['skippedUnknownSettings'] == []
        assert _global_rows(temp_db) == {'known_pattern': 'mark', 'inserted_ad': expected}

    def test_the_new_rows_win_over_the_retired_switch(self, temp_db):
        _apply(temp_db, _document({'dai_differential_overrides_keep': False,
                                   'segment_override_actions': {'inserted_ad': 'beep'}}))
        assert _global_rows(temp_db)['inserted_ad'] == 'beep'

    @pytest.mark.parametrize('value, message', [
        ({'sponsor': 'remove'}, "unknown override 'sponsor'"),
        ({'known_pattern': 'skip'}, "unknown action 'skip'"),
        ('remove', 'must be a dict'),
    ])
    def test_import_rejects_bad_rows(self, temp_db, value, message):
        with pytest.raises(ConfigTransferError, match=message):
            config_transfer.build_preview(temp_db, _document({'segment_override_actions': value}), 'global')

    def test_a_feed_map_imports(self, temp_db, monkeypatch):
        monkeypatch.setattr(config_transfer, '_after_feed_commit', lambda *_args: [])
        feed = {'slug': 'import-feed', 'feedType': 'subscribed',
                'settings': {'source_url': 'https://example.com/import.xml',
                             'segment_override_actions': {'inserted_ad': 'mark'}}}
        _apply(temp_db, _document(feeds=[feed]), scope='feeds')
        assert json.loads(temp_db.get_podcast_by_slug('import-feed')['segment_override_actions']) == {
            'inserted_ad': 'mark'}

    def test_a_bad_feed_map_is_rejected(self, temp_db):
        feed = {'slug': 'bad-feed', 'feedType': 'subscribed',
                'settings': {'source_url': 'https://example.com/bad.xml',
                             'segment_override_actions': {'known_pattern': 'skip'}}}
        with pytest.raises(ConfigTransferError, match="unknown action 'skip'"):
            _apply(temp_db, _document(feeds=[feed]), scope='feeds')
