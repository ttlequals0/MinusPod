"""The feed-key OPML address /opml/<mode>.opml is gone; the signed-in export is the only OPML route."""

import pytest

from tests.app_bootstrap import bootstrap

_test_data_dir = bootstrap('opmlurl_test_', secret_key='opmlurl-test-secret')

import database
from main_app import app, db as app_db
from utils.validation import is_valid_slug

KEY = 'e' * 64


def _set_auth(db, enabled, key=KEY):
    db.set_setting('feed_auth_enabled', 'true' if enabled else 'false',
                   is_default=False)
    db.set_setting('feed_auth_key', key or '', is_default=False)


@pytest.fixture(autouse=True)
def _bind_db_singleton():
    prev = database.Database._instance
    database.Database._instance = app_db
    if not app_db.get_podcast_by_slug('a-show'):
        app_db.create_podcast('a-show', 'https://up.example.com/a.xml', 'A Show')
    yield
    _set_auth(app_db, False)
    database.Database._instance = prev


@pytest.fixture
def client():
    app_db.set_setting('app_password', '')
    app.config['TESTING'] = True
    with app.test_client() as c:
        yield c


@pytest.fixture
def db():
    return app_db


@pytest.mark.parametrize('mode', ['modified', 'original'])
@pytest.mark.parametrize('auth', [True, False])
def test_the_opml_address_answers_404_with_and_without_a_key(client, db, mode, auth):
    _set_auth(db, auth)
    assert client.get(f'/opml/{mode}.opml').status_code == 404
    assert client.get(f'/opml/{mode}.opml?key={KEY}').status_code == 404
    assert client.head(f'/opml/{mode}.opml?key={KEY}').status_code == 404


@pytest.mark.parametrize('mode', ['modified', 'original'])
def test_the_signed_in_export_still_works(client, db, mode):
    _set_auth(db, True)
    resp = client.get(f'/api/v1/feeds/export-opml?mode={mode}')
    assert resp.status_code == 200
    assert '<opml' in resp.get_data(as_text=True)


def test_settings_carry_no_opml_address(client, db):
    _set_auth(db, True)
    payload = client.get('/api/v1/settings').get_json()
    assert not {k for k in payload if 'opml' in k.lower()}


def test_opml_slug_is_reserved():
    # No feed can shadow the retired /opml/ path.
    assert is_valid_slug('opml') is False
    assert is_valid_slug('a-show') is True
