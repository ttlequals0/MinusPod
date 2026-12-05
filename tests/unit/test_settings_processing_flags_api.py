"""Settings PUT: served-RSS-affecting flags must clear feed etags on change."""
import os
import sys
import tempfile
from unittest.mock import patch

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..', 'src'))
os.environ.setdefault('MINUSPOD_DATA_DIR', tempfile.mkdtemp(prefix='settings-flags-api-test-'))

from api import get_database


pytestmark = pytest.mark.usefixtures('no_feed_fetch')


def _authed(client):
    with client.session_transaction() as sess:
        sess['authenticated'] = True
    client.get('/api/v1/auth/status')


def _csrf_headers(client):
    csrf = None
    for cookie in client._cookies.values():
        if cookie.key == 'minuspod_csrf':
            csrf = cookie.value
    return {'X-CSRF-Token': csrf} if csrf else {}


def test_only_expose_processed_default_change_clears_etags(app_client):
    db = get_database()
    _authed(app_client)
    db.set_setting('only_expose_processed_default', 'false', is_default=False)
    with patch.object(db, 'clear_all_podcast_etags') as clear:
        resp = app_client.put('/api/v1/settings/ad-detection', json={'onlyExposeProcessedDefault': True},
                              headers=_csrf_headers(app_client))
        assert resp.status_code == 200
        assert clear.call_count == 1
        resp = app_client.put('/api/v1/settings/ad-detection', json={'onlyExposeProcessedDefault': True},
                              headers=_csrf_headers(app_client))
        assert resp.status_code == 200
        assert clear.call_count == 1
    assert db.get_setting('only_expose_processed_default') == 'true'


def test_feed_itunes_block_defaults_on_and_change_rebuilds_feeds(app_client):
    db = get_database()
    _authed(app_client)
    headers = _csrf_headers(app_client)
    body = app_client.get('/api/v1/settings').get_json()
    assert body['feedItunesBlock']['value'] is True
    with patch('api.settings.ad_detection._rebuild_served_feeds') as rebuild:
        resp = app_client.put('/api/v1/settings/ad-detection', json={'feedItunesBlock': False}, headers=headers)
        assert resp.status_code == 200
        assert db.get_setting('feed_itunes_block') == 'false'
        assert rebuild.call_count == 1
        app_client.put('/api/v1/settings/ad-detection', json={'feedItunesBlock': False}, headers=headers)
        assert rebuild.call_count == 1
    assert app_client.get('/api/v1/settings').get_json()['feedItunesBlock']['value'] is False
    app_client.put('/api/v1/settings/ad-detection', json={'feedItunesBlock': True}, headers=headers)


def test_processing_defaults_round_trip_through_settings_api(app_client):
    """The three global defaults use their stored values after a PUT."""
    db = get_database()
    _authed(app_client)
    headers = _csrf_headers(app_client)
    response = app_client.put(
        '/api/v1/settings/ad-detection',
        json={'skipSecondPass': True, 'differentialFetchMode': 'off', 'chaptersMode': 'off'},
        headers=headers,
    )
    assert response.status_code == 200
    settings = app_client.get('/api/v1/settings').get_json()
    assert settings['skipSecondPass']['value'] is True
    assert settings['differentialFetchMode']['value'] == 'off'
    assert settings['chaptersMode']['value'] == 'off'

    db.set_setting('skip_second_pass', 'false', is_default=False)
    db.set_setting('differential_fetch_mode', 'auto', is_default=False)
    db.set_setting('chapters_mode', 'auto', is_default=False)


def test_skip_second_pass_rejects_non_boolean_without_changing_setting(app_client):
    db = get_database()
    db.set_setting('skip_second_pass', 'false', is_default=False)
    _authed(app_client)

    response = app_client.put(
        '/api/v1/settings/ad-detection',
        json={'skipSecondPass': 'true'},
        headers=_csrf_headers(app_client),
    )

    assert response.status_code == 400
    assert db.get_setting('skip_second_pass') == 'false'


def test_processing_defaults_reject_mixed_payload_before_any_write(app_client):
    db = get_database()
    db.set_setting('chapters_mode', 'generate', is_default=False)
    _authed(app_client)

    response = app_client.put(
        '/api/v1/settings/ad-detection',
        json={'chaptersMode': 'off', 'skipSecondPass': 'true'},
        headers=_csrf_headers(app_client),
    )

    assert response.status_code == 400
    assert db.get_setting('chapters_mode') == 'generate'
    db.set_setting('chapters_mode', 'auto', is_default=False)


def test_transcript_differential_enabled_round_trips(app_client):
    db = get_database()
    _authed(app_client)
    headers = _csrf_headers(app_client)

    response = app_client.put(
        '/api/v1/settings/ad-detection',
        json={'transcriptDifferentialEnabled': False},
        headers=headers,
    )
    assert response.status_code == 200
    settings = app_client.get('/api/v1/settings').get_json()
    assert settings['transcriptDifferentialEnabled']['value'] is False

    db.set_setting('transcript_differential_enabled', 'true', is_default=False)


def test_transcript_differential_enabled_rejects_non_boolean(app_client):
    db = get_database()
    db.set_setting('transcript_differential_enabled', 'true', is_default=False)
    _authed(app_client)

    response = app_client.put(
        '/api/v1/settings/ad-detection',
        json={'transcriptDifferentialEnabled': 'true'},
        headers=_csrf_headers(app_client),
    )

    assert response.status_code == 400
    assert db.get_setting('transcript_differential_enabled') == 'true'


def test_download_history_settings_round_trip(app_client):
    db = get_database()
    _authed(app_client)
    response = app_client.put(
        '/api/v1/settings/ad-detection',
        json={'downloadHistoryEnabled': False, 'downloadGeoLookupEnabled': True,
              'downloadHistoryRetentionDays': 30},
        headers=_csrf_headers(app_client),
    )
    assert response.status_code == 200
    settings = app_client.get('/api/v1/settings').get_json()
    assert settings['downloadHistoryEnabled']['value'] is False
    assert settings['downloadGeoLookupEnabled']['value'] is True
    assert settings['downloadHistoryRetentionDays']['value'] == 30
    db.set_setting('download_history_enabled', 'true', is_default=False)
    db.set_setting('download_geo_lookup_enabled', 'false', is_default=False)
    db.set_setting('download_history_retention_days', '90', is_default=False)


def test_download_history_settings_reject_bad_values(app_client):
    _authed(app_client)
    for body in ({'downloadHistoryEnabled': 'yes'}, {'downloadGeoLookupEnabled': 1},
                 {'downloadHistoryRetentionDays': 0}, {'downloadHistoryRetentionDays': '5'}):
        response = app_client.put(
            '/api/v1/settings/ad-detection', json=body,
            headers=_csrf_headers(app_client))
        assert response.status_code == 400, body


def test_enabling_geo_lookup_starts_one_lookup_immediately(app_client):
    db = get_database()
    _authed(app_client)
    db.set_setting('download_geo_lookup_enabled', 'false', is_default=False)

    def put(value):
        return app_client.put('/api/v1/settings/ad-detection',
                              json={'downloadGeoLookupEnabled': value},
                              headers=_csrf_headers(app_client))

    with patch('main_app.background._start_geo_lookup') as start:
        assert put(True).status_code == 200
        assert start.call_count == 1
        assert put(True).status_code == 200
        assert start.call_count == 1
        assert put(False).status_code == 200
        assert start.call_count == 1
    db.set_setting('download_geo_lookup_enabled', 'false', is_default=False)
