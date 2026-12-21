"""Pattern server settings: registry, constraints, secret key and config transfer."""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..', 'src'))

import config_transfer  # noqa: E402
from config import SETTING_CONSTRAINTS  # noqa: E402
from database.settings import SETTINGS_REGISTRY, iter_seed_defaults, registry_default  # noqa: E402
from secrets_crypto import SECRET_SETTING_KEYS  # noqa: E402
from utils.community_tags import DEFAULT_SERVER_URL  # noqa: E402

NON_PORTABLE_KEYS = (
    'community_consent', 'community_instance_id', 'community_sync_cursor', 'community_sync_slot',
    'community_sync_full_pending', 'community_sync_last_success_at', 'community_sync_last_changed',
    'community_sync_retry_at', 'community_ad_scopes_version', 'community_sync_languages',
    'community_server_reachable', 'community_server_checked_at', 'community_server_contract', 'community_server_contract_checked_at',
    'community_server_hold_until', 'community_server_hold_since', 'community_server_changed',
)


def _document(settings):
    return {
        'format': config_transfer.FORMAT,
        'formatVersion': config_transfer.FORMAT_VERSION,
        'appVersion': '2.104.1',
        'exportedAt': '2026-12-03T00:00:00+00:00',
        'containsSecrets': False,
        'settings': settings,
        'feeds': [],
    }


def test_frequency_defaults_to_daily_and_rejects_other_values():
    spec = SETTINGS_REGISTRY['community_sync_frequency']
    assert spec.seeded and registry_default('community_sync_frequency') == 'daily'
    assert ('community_sync_frequency', 'daily') in iter_seed_defaults()
    assert not any(key == 'community_consent' for key, _ in iter_seed_defaults())
    constraint = SETTING_CONSTRAINTS['community_sync_frequency']
    assert constraint.payload_issue('frequency', 'weekly') == ('weekly', None)
    assert constraint.payload_issue('frequency', 'hourly')[1] is not None
    assert constraint.payload_issue('frequency', None)[1] is not None
    assert not constraint.stored_valid('monthly')


@pytest.mark.parametrize('url', [
    DEFAULT_SERVER_URL, 'https://pattern.example.com', 'http://localhost:8787', 'https://example.com/base/',
    'http://127.0.0.1:8787', 'http://[::1]:8787', 'http://LOCALHOST', 'https://example.com:65535',
])
def test_server_url_constraint_accepts_https_and_loopback_http(url):
    assert SETTING_CONSTRAINTS['community_server_url'].stored_valid(url)
    assert SETTING_CONSTRAINTS['community_server_url'].payload_issue('serverUrl', url) == (url, None)


@pytest.mark.parametrize('url', [
    'https://example.com/?x=1', 'https://example.com/#frag', 'ftp://example.com', 'file:///etc/passwd',
    'http://example.com', 'http://192.0.2.1', 'http://10.0.0.5', 'http://localhost.example.com',
    'https://example.com:0', 'https://example.com:65536', 'https://example.com:99999',
    'javascript:alert(1)', 'example.com', 'https://', '', None, 5, 'https://exa mple.com',
    'https://example.com:invalid', 'https://example.com:65536', 'https://example.com:0',
])
def test_server_url_constraint_rejects_query_and_other_schemes(url):
    constraint = SETTING_CONSTRAINTS['community_server_url']
    assert not constraint.stored_valid(url)
    assert constraint.payload_issue('serverUrl', url)[1] is not None


def test_server_url_defaults_to_the_public_server():
    assert DEFAULT_SERVER_URL == 'https://adsieve.minuspod.app'
    assert registry_default('community_server_url') == DEFAULT_SERVER_URL


def test_instance_id_is_a_secret_key():
    assert 'community_instance_id' in SECRET_SETTING_KEYS


def test_config_export_carries_url_and_frequency_only(temp_db):
    temp_db.set_setting('community_consent', 'contribute', is_default=False)
    temp_db.set_setting('community_sync_cursor', '42', is_default=False)
    temp_db.set_setting('community_sync_slot', '77', is_default=False)
    temp_db.set_setting('community_sync_last_success_at', '2026-12-03T00:00:00Z', is_default=False)
    temp_db.set_setting('community_server_hold_until', '2026-12-04T00:00:00Z', is_default=False)
    temp_db.set_setting('community_instance_id', 'a' * 64, is_default=False)
    settings = config_transfer.export_config(temp_db, '2.104.1')['settings']
    assert settings['community_server_url'] == DEFAULT_SERVER_URL
    assert settings['community_sync_frequency'] == 'daily'
    for key in NON_PORTABLE_KEYS:
        assert key not in settings, key
    assert 'a' * 64 not in repr(settings)


@pytest.mark.parametrize('key', NON_PORTABLE_KEYS)
def test_non_portable_keys_are_excluded(key):
    assert key not in config_transfer.PORTABLE_SETTINGS


def test_config_import_validates_url_and_frequency():
    config_transfer._validate_document(_document({
        'community_server_url': 'https://pattern.example.com', 'community_sync_frequency': 'weekly'}))
    with pytest.raises(config_transfer.ConfigTransferError):
        config_transfer._validate_document(_document({'community_server_url': 'https://example.com/?a=1'}))
    with pytest.raises(config_transfer.ConfigTransferError):
        config_transfer._validate_document(_document({'community_sync_frequency': 'hourly'}))


def test_config_import_resets_server_state_and_discards_old_writes(temp_db, monkeypatch):
    temp_db.set_setting('community_sync_cursor', '42', is_default=False)
    temp_db.set_setting('community_server_hold_until', '2099-01-01T00:00:00Z', is_default=False)
    temp_db.set_setting('community_sync_retry_at', '2099-01-01T00:00:00Z', is_default=False)
    temp_db.enqueue_outbox('vote', '{"vote": "up"}', community_id='a1b2c3d4-0000-4000-8000-000000000001')
    document = _document({'community_server_url': 'https://pattern.example.com'})
    preview = config_transfer.build_preview(temp_db, document, 'global')
    monkeypatch.setattr(config_transfer, '_after_feed_commit', lambda *_args: [])
    config_transfer.apply_config(temp_db, document, 'global', None, preview['previewToken'])
    assert temp_db.get_setting('community_sync_cursor') == '0'
    assert temp_db.get_setting('community_sync_full_pending') == '1'
    assert temp_db.get_setting('community_server_changed') == '1'
    assert temp_db.get_setting('community_sync_retry_at') is None
    assert temp_db.get_setting('community_server_hold_until') is None
    assert temp_db.count_pending_outbox() == 0


def test_config_import_of_the_default_url_clears_the_custom_value(temp_db, monkeypatch):
    temp_db.set_setting('community_server_url', 'https://pattern.example.com', is_default=False)
    temp_db.set_setting('community_sync_cursor', '42', is_default=False)
    document = _document({'community_server_url': DEFAULT_SERVER_URL})
    preview = config_transfer.build_preview(temp_db, document, 'global')
    monkeypatch.setattr(config_transfer, '_after_feed_commit', lambda *_args: [])
    config_transfer.apply_config(temp_db, document, 'global', None, preview['previewToken'])
    assert temp_db.get_customized_setting('community_server_url') is None
    assert temp_db.get_setting('community_sync_cursor') == '0'


def test_server_change_joins_the_settings_transaction(temp_db):
    import community_consent

    before = community_consent.server_url(temp_db)
    oid = temp_db.enqueue_outbox('vote', '{"vote": "up"}')
    with pytest.raises(RuntimeError):
        with temp_db.settings_transaction():
            community_consent.save_server_url(temp_db, 'https://pattern.example.com')
            raise RuntimeError('rollback')
    assert community_consent.server_url(temp_db) == before
    assert temp_db.get_setting('community_sync_full_pending') is None
    assert temp_db.list_outbox(ids=[oid])[0]['status'] == 'pending'


def test_config_import_of_retired_cron_key_changes_nothing(temp_db, monkeypatch):
    temp_db.set_setting('community_sync_cron', '0 4 * * 1', is_default=False)
    document = _document({'community_sync_cron': '0 1 * * *', 'community_sync_enabled': True})
    plan = config_transfer._validate_document(document)
    assert 'community_sync_cron' in plan['unknown']
    preview = config_transfer.build_preview(temp_db, document, 'global')
    monkeypatch.setattr(config_transfer, '_after_feed_commit', lambda *_args: [])
    config_transfer.apply_config(temp_db, document, 'global', None, preview['previewToken'])
    assert temp_db.get_setting('community_sync_cron') == '0 4 * * 1'
    assert temp_db.get_setting('community_sync_enabled') == 'false'


@pytest.mark.parametrize('url', ['https://user:pw@example.com', 'https://example.com/a/../b', 'https://example.com/./x'])
def test_server_url_constraint_rejects_credentials_and_dot_segments(url):
    assert not SETTING_CONSTRAINTS['community_server_url'].stored_valid(url)


def test_batch_limit_matches_the_frontend_constant():
    import pathlib
    import re
    from utils.community_tags import ADSIEVE_BATCH_LIMIT
    source = (pathlib.Path(__file__).parents[2] / 'frontend' / 'src' / 'api' / 'community.ts').read_text()
    assert int(re.search(r'ADSIEVE_BATCH_LIMIT = (\d+)', source)[1]) == ADSIEVE_BATCH_LIMIT


@pytest.fixture
def crypto(monkeypatch):
    import secrets_crypto
    monkeypatch.setenv('MINUSPOD_MASTER_PASSPHRASE', 'test-pass-settings')
    secrets_crypto.reset_cache()
    yield
    secrets_crypto.reset_cache()


def _contributing(db):
    import community_consent
    from utils.community_tags import CONSENT_CONTRIBUTE
    community_consent.apply_consent(db, CONSENT_CONTRIBUTE)
    return db.get_secret('community_instance_id')


def test_host_change_clears_the_instance_id_and_drops_to_receive(temp_db, crypto):
    import community_consent
    old_id = _contributing(temp_db)
    oid = temp_db.enqueue_outbox('vote', '{"vote": "up"}')
    assert old_id
    community_consent.save_server_url(temp_db, 'https://pattern.example.com')
    assert not temp_db.get_secret('community_instance_id')
    assert community_consent.get_consent(temp_db) == 'receive'
    assert temp_db.list_outbox(ids=[oid]) == []
    community_consent.apply_consent(temp_db, 'contribute')
    new_id = temp_db.get_secret('community_instance_id')
    assert new_id and new_id != old_id


def test_path_only_server_change_keeps_identity_and_consent(temp_db, crypto):
    import community_consent
    community_consent.save_server_url(temp_db, 'https://pattern.example.com/a')
    old_id = _contributing(temp_db)
    community_consent.save_server_url(temp_db, 'https://pattern.example.com/b')
    assert temp_db.get_secret('community_instance_id') == old_id
    assert community_consent.get_consent(temp_db) == 'contribute'


def test_host_change_leaves_receive_and_unanswered_consent_alone(temp_db):
    import community_consent
    community_consent.apply_consent(temp_db, 'receive')
    community_consent.save_server_url(temp_db, 'https://pattern.example.com')
    assert community_consent.get_consent(temp_db) == 'receive'
