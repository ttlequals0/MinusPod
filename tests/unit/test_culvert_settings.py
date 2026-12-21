"""Culvert settings: defaults, URL validation and config transfer exclusion."""
import pytest

import config_transfer
from config import SETTING_CONSTRAINTS
from database.settings import SETTINGS_REGISTRY, iter_seed_defaults, registry_default
from secrets_crypto import SECRET_SETTING_KEYS
from utils.culvert_defaults import CULVERT_DEFAULT_SERVER_URL

IDENTITY_KEYS = ('culvert_route_token', 'culvert_instance_secret', 'culvert_slug_key')


def test_defaults():
    assert registry_default('culvert_enabled') == 'false'
    assert ('culvert_enabled', 'false') in iter_seed_defaults()
    assert registry_default('culvert_server_url') == CULVERT_DEFAULT_SERVER_URL == 'https://culvert.minuspod.app'
    assert SETTING_CONSTRAINTS['culvert_enabled'].payload_issue('enabled', True) == (True, None)
    assert SETTING_CONSTRAINTS['culvert_enabled'].payload_issue('enabled', 'yes')[1] is not None


@pytest.mark.parametrize('url', [
    CULVERT_DEFAULT_SERVER_URL, 'https://relay.example.com', 'https://relay.example.com:8443/base',
    'http://localhost:8787', 'http://127.0.0.1:8787', 'http://[::1]:8787',
])
def test_server_url_accepts_https_and_loopback_http(url):
    constraint = SETTING_CONSTRAINTS['culvert_server_url']
    assert constraint.stored_valid(url)
    assert constraint.payload_issue('serverUrl', url) == (url, None)


@pytest.mark.parametrize('url', [
    'http://relay.example.com', 'http://192.0.2.1', 'ftp://relay.example.com', 'relay.example.com', 'https://',
    'https://relay.example.com/?x=1', 'https://user:pw@relay.example.com', 'javascript:alert(1)', '', None, 5,
])
def test_server_url_rejects_other_values(url):
    constraint = SETTING_CONSTRAINTS['culvert_server_url']
    assert not constraint.stored_valid(url)
    assert constraint.payload_issue('serverUrl', url)[1] is not None


def test_server_url_validates_like_the_adsieve_url():
    assert SETTING_CONSTRAINTS['culvert_server_url'] == SETTING_CONSTRAINTS['community_server_url']


@pytest.mark.parametrize('key', IDENTITY_KEYS)
def test_identity_values_are_secret_hex_settings(key):
    assert key in SECRET_SETTING_KEYS and SETTINGS_REGISTRY[key].secret
    constraint = SETTING_CONSTRAINTS[key]
    assert constraint.stored_valid('ab' * 32) and not constraint.stored_valid('AB' * 32)
    assert not constraint.stored_valid('a' * 63)


@pytest.mark.parametrize('key', ('culvert_enabled', 'culvert_server_url') + IDENTITY_KEYS)
def test_culvert_settings_are_not_portable(key):
    assert key not in config_transfer.PORTABLE_SETTINGS


def test_config_export_omits_the_identity(temp_db):
    for key in IDENTITY_KEYS:
        temp_db.set_setting(key, 'a' * 64, is_default=False)
    settings = config_transfer.export_config(temp_db, '2.104.1')['settings']
    assert not any(key.startswith('culvert_') for key in settings)
    assert 'a' * 64 not in repr(settings)


def test_settings_api_does_not_list_the_identity(app_client, monkeypatch):
    import culvert_identity
    import secrets_crypto
    from api import get_database

    monkeypatch.setenv('MINUSPOD_MASTER_PASSPHRASE', 'test-pass-culvert')
    secrets_crypto.reset_cache()
    db = get_database()
    identity = culvert_identity.ensure_identity(db).identity
    try:
        body = app_client.get('/api/v1/settings').get_data(as_text=True)
    finally:
        for key in culvert_identity.IDENTITY_KEYS:
            db.clear_secret(key)
    assert identity is not None and not any(value in body for value in identity)
    assert 'culvert_' not in body
