"""GET/PUT /settings/preferences: defaults, partial merge, validation, reset."""
import os
import sys
import tempfile

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..', 'src'))
os.environ.setdefault('MINUSPOD_DATA_DIR', tempfile.mkdtemp(prefix='ui-prefs-test-'))

import config_transfer
import ui_preferences
from api import get_database
from ui_preferences import PREFERENCES

pytestmark = pytest.mark.usefixtures('no_feed_fetch')

URL = '/api/v1/settings/preferences'


def _authed(client):
    with client.session_transaction() as sess:
        sess['authenticated'] = True
    client.get('/api/v1/auth/status')


def _headers(client):
    for cookie in client._cookies.values():
        if cookie.key == 'minuspod_csrf':
            return {'X-CSRF-Token': cookie.value}
    return {}


def _put(client, payload):
    _authed(client)
    return client.put(URL, json=payload, headers=_headers(client))


def _get(client):
    _authed(client)
    return client.get(URL).get_json()['preferences']


@pytest.fixture(autouse=True)
def _clean():
    get_database().set_setting(ui_preferences.SETTING_KEY, '{}', is_default=True)
    yield


def _good_values(key):
    pref = PREFERENCES[key]
    if pref.kind in ('enum', 'number_enum'):
        return list(pref.allowed)
    if pref.kind == 'bool':
        return [True, False]
    if pref.kind == 'int_range':
        return [pref.low, pref.high]
    return ['a' * pref.high, 'x']


def _bad_values(key):
    pref = PREFERENCES[key]
    if pref.kind == 'enum':
        return ['not-a-value', 1, True]
    if pref.kind == 'number_enum':
        return [99, '1', True]
    if pref.kind == 'bool':
        return ['true', 1, 'false']
    if pref.kind == 'int_range':
        return [pref.low - 1, pref.high + 1, '3', 2.5, True]
    return ['a' * (pref.high + 1), 5, True] + ([''] if pref.low else [])


def test_fresh_install_returns_every_default(app_client):
    assert _get(app_client) == {key: pref.default for key, pref in PREFERENCES.items()}
    assert len(PREFERENCES) == 14


def test_not_in_general_settings(app_client):
    _authed(app_client)
    body = app_client.get('/api/v1/settings').get_json()
    assert 'ui_preferences' not in body and 'uiPreferences' not in body and 'preferences' not in body


def test_partial_put_merges(app_client):
    assert _put(app_client, {'theme': 'dark'}).status_code == 200
    resp = _put(app_client, {'playbackRate': 1.5})
    assert resp.status_code == 200
    assert resp.get_json()['preferences']['theme'] == 'dark'
    prefs = _get(app_client)
    assert prefs['theme'] == 'dark' and prefs['playbackRate'] == 1.5
    assert prefs['dashboardView'] == 'podcasts'
    assert get_database().get_json_setting('ui_preferences') == {'playbackRate': 1.5, 'theme': 'dark'}


@pytest.mark.parametrize('key', list(PREFERENCES))
def test_every_allowed_value_round_trips(app_client, key):
    for value in _good_values(key):
        resp = _put(app_client, {key: value})
        assert resp.status_code == 200, (key, value, resp.get_json())
        assert _get(app_client)[key] == value


@pytest.mark.parametrize('key', list(PREFERENCES))
def test_bad_values_are_rejected_naming_the_key(app_client, key):
    for value in _bad_values(key):
        resp = _put(app_client, {key: value})
        assert resp.status_code == 400, (key, value)
        assert key in resp.get_json()['error']
    assert _get(app_client)[key] == PREFERENCES[key].default


def test_unknown_key_is_400_and_writes_nothing(app_client):
    resp = _put(app_client, {'theme': 'dark', 'sideCutout': 'fill'})
    assert resp.status_code == 400
    assert 'sideCutout' in resp.get_json()['error']
    assert _get(app_client)['theme'] == 'system'


def test_one_bad_key_writes_nothing(app_client):
    resp = _put(app_client, {'theme': 'dark', 'playbackRate': 9, 'dashboardView': 'episodes'})
    assert resp.status_code == 400
    assert 'playbackRate' in resp.get_json()['error']
    prefs = _get(app_client)
    assert prefs['theme'] == 'system' and prefs['dashboardView'] == 'podcasts'


def test_body_must_be_an_object(app_client):
    assert _put(app_client, ['theme']).status_code == 400


def test_null_resets_to_default_and_leaves_storage(app_client):
    _put(app_client, {'theme': 'dark', 'dashboardView': 'episodes'})
    resp = _put(app_client, {'theme': None})
    assert resp.status_code == 200
    assert resp.get_json()['preferences']['theme'] == 'system'
    assert get_database().get_json_setting('ui_preferences') == {'dashboardView': 'episodes'}


def test_null_for_unknown_key_is_400(app_client):
    assert _put(app_client, {'nope': None}).status_code == 400


def test_config_import_validates_preferences():
    assert 'ui_preferences' in config_transfer.PORTABLE_SETTINGS
    doc = {
        'format': config_transfer.FORMAT,
        'formatVersion': config_transfer.FORMAT_VERSION,
        'settings': {'ui_preferences': {'theme': 'dark', 'badKey': 1}},
        'feeds': [],
    }
    plan = config_transfer._validate_document(doc)
    assert plan['settings']['ui_preferences'] == {'theme': 'dark'}
    assert plan['unknown'] == ['ui_preferences.badKey']
    doc_bad = {
        'format': config_transfer.FORMAT,
        'formatVersion': config_transfer.FORMAT_VERSION,
        'settings': {'ui_preferences': {'theme': 'blue'}},
        'feeds': [],
    }
    bad_plan = config_transfer._validate_document(doc_bad)
    assert bad_plan['settings']['ui_preferences'] == {}
    assert bad_plan['unknown'] == ['ui_preferences.theme']


def test_surrogate_and_huge_int_are_400_and_number_enum_canonicalizes(app_client):
    assert _put(app_client, {'themeId': 'bad\ud800'}).status_code == 400
    assert _put(app_client, {'dashboardEpisodesPerPodcast': 10 ** 400}).status_code == 400
    resp = _put(app_client, {'transcriptContext': 1.0})
    assert resp.status_code == 200
    stored = get_database().get_json_setting('ui_preferences')
    assert stored['transcriptContext'] == 1 and type(stored['transcriptContext']) is int
