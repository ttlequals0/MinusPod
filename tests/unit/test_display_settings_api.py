"""Display settings: date_format, time_format and week_start (registry, GET, PUT, reset, export)."""
import os
import sys
import tempfile

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..', 'src'))
os.environ.setdefault('MINUSPOD_DATA_DIR', tempfile.mkdtemp(prefix='display-settings-test-'))

from api import get_database
from config_transfer import PORTABLE_SETTINGS
from database.settings import AD_RESET_SETTING_KEYS, SETTINGS_REGISTRY

pytestmark = pytest.mark.usefixtures('no_feed_fetch')

# (db key, payload key, allowed values in order)
CASES = [
    ('date_format', 'dateFormat', ['auto', 'mdy', 'dmy', 'iso']),
    ('time_format', 'timeFormat', ['auto', '12h', '24h']),
    ('week_start', 'weekStart', ['auto', 'sunday', 'monday', 'saturday', 'friday']),
]
IDS = [case[1] for case in CASES]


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
    return client.put('/api/v1/settings/ad-detection', json=payload, headers=_headers(client))


@pytest.fixture(autouse=True)
def _restore():
    yield
    db = get_database()
    for key, _payload, _values in CASES:
        db.set_setting(key, 'auto', is_default=True)


@pytest.mark.parametrize('key,payload,values', CASES, ids=IDS)
def test_registry_spec(key, payload, values):
    spec = SETTINGS_REGISTRY[key]
    assert spec.default == 'auto' and spec.seeded
    assert spec.payload_key == payload
    assert [v for v in values + ['tuesday', 'AUTO', ''] if spec.validator(v)] == values
    assert key not in AD_RESET_SETTING_KEYS


@pytest.mark.parametrize('key,payload,values', CASES, ids=IDS)
def test_get_settings_exposes_default_and_defaults_block(app_client, key, payload, values):
    _authed(app_client)
    body = app_client.get('/api/v1/settings').get_json()
    assert body[payload] == {'value': 'auto', 'isDefault': True}
    assert body['defaults'][payload] == 'auto'


@pytest.mark.parametrize('key,payload,values', CASES, ids=IDS)
def test_every_allowed_value_round_trips(app_client, key, payload, values):
    for value in values:
        assert _put(app_client, {payload: value}).status_code == 200
        assert get_database().get_setting(key) == value
        assert app_client.get('/api/v1/settings').get_json()[payload]['value'] == value


@pytest.mark.parametrize('key,payload,values', CASES, ids=IDS)
def test_invalid_value_is_rejected_without_changing_the_setting(app_client, key, payload, values):
    assert _put(app_client, {payload: values[1]}).status_code == 200
    for bad in ('tuesday', 'bogus', 'AUTO x', 5, ['auto']):
        response = _put(app_client, {payload: bad})
        assert response.status_code == 400, bad
    assert get_database().get_setting(key) == values[1]


def test_week_start_tuesday_is_400(app_client):
    assert _put(app_client, {'weekStart': 'tuesday'}).status_code == 400


def test_invalid_display_value_persists_nothing_from_the_same_payload(app_client):
    db = get_database()
    db.set_setting('date_format', 'dmy', is_default=False)
    db.set_setting('week_start', 'monday', is_default=False)
    response = _put(app_client, {'dateFormat': 'iso', 'weekStart': 'tuesday'})
    assert response.status_code == 400
    assert db.get_setting('date_format') == 'dmy'
    assert db.get_setting('week_start') == 'monday'


@pytest.mark.parametrize('key,payload,values', CASES, ids=IDS)
def test_reset_restores_default(key, payload, values):
    db = get_database()
    db.set_setting(key, values[1], is_default=False)
    db.reset_setting(key)
    assert db.get_setting(key) == 'auto'


def test_saving_the_default_value_reports_is_default(app_client):
    assert _put(app_client, {'dateFormat': 'iso'}).status_code == 200
    assert app_client.get('/api/v1/settings').get_json()['dateFormat'] == {'value': 'iso', 'isDefault': False}
    assert _put(app_client, {'dateFormat': 'auto'}).status_code == 200
    assert app_client.get('/api/v1/settings').get_json()['dateFormat'] == {'value': 'auto', 'isDefault': True}


def test_ad_detection_reset_leaves_display_settings_alone(app_client):
    db = get_database()
    db.set_setting('date_format', 'iso', is_default=False)
    _authed(app_client)
    app_client.post('/api/v1/settings/ad-detection/reset', headers=_headers(app_client))
    assert db.get_setting('date_format') == 'iso'


def test_display_settings_are_portable_in_config_export():
    assert {'date_format', 'time_format', 'week_start'} <= PORTABLE_SETTINGS
