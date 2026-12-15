"""The max_uncorroborated_cut_share setting: default, GET, PUT round trip, validation, reset, resolver."""
import json

import pytest

from tests.app_bootstrap import bootstrap

_test_data_dir = bootstrap('cut_share_setting_test_', passphrase='cut-share-setting-passphrase')

import database  # noqa: E402
from config import resolve_max_uncorroborated_cut_share  # noqa: E402
from database.settings import SETTINGS_REGISTRY, registry_get_default  # noqa: E402
from main_app import app  # noqa: E402


@pytest.fixture
def client():
    app.config['TESTING'] = True
    with app.test_client() as c:
        yield c


@pytest.fixture
def db():
    db = database.Database()
    db.clear_setting('max_uncorroborated_cut_share')
    yield db
    db.clear_setting('max_uncorroborated_cut_share')


def _get(client):
    resp = client.get('/api/v1/settings')
    assert resp.status_code == 200
    return json.loads(resp.data)


def _put(client, value):
    return client.put('/api/v1/settings/ad-detection', data=json.dumps({'maxUncorroboratedCutShare': value}),
                      content_type='application/json')


def test_registry_default_is_50_percent():
    spec = SETTINGS_REGISTRY['max_uncorroborated_cut_share']
    assert spec.payload_key == 'maxUncorroboratedCutShare'
    assert registry_get_default('max_uncorroborated_cut_share') == 50.0


def test_get_exposes_default_and_value(client, db):
    data = _get(client)
    assert data['defaults']['maxUncorroboratedCutShare'] == 50.0
    assert data['maxUncorroboratedCutShare'] == {'value': 50.0, 'isDefault': True}


def test_put_round_trip_and_reset(client, db):
    assert _put(client, 35).status_code == 200
    assert _get(client)['maxUncorroboratedCutShare'] == {'value': 35.0, 'isDefault': False}
    assert resolve_max_uncorroborated_cut_share(db) == 35.0
    assert db.reset_setting('max_uncorroborated_cut_share') is True
    assert resolve_max_uncorroborated_cut_share(db) == 50.0


def test_zero_and_one_hundred_are_accepted(client, db):
    assert _put(client, 0).status_code == 200
    assert resolve_max_uncorroborated_cut_share(db) == 0.0
    assert _put(client, 100).status_code == 200


@pytest.mark.parametrize('value', [-1, 100.5, 'abc', None, True, float('nan')])
def test_put_rejects_out_of_range_and_non_numbers(client, db, value):
    assert _put(client, value).status_code == 400
    assert resolve_max_uncorroborated_cut_share(db) == 50.0


def test_resolver_fails_safe_to_the_default():
    class Broken:
        def get_setting_float(self, key, default):
            raise RuntimeError('db down')
    assert resolve_max_uncorroborated_cut_share(Broken()) == 50.0
    assert resolve_max_uncorroborated_cut_share(None) == 50.0
