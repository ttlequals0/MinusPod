"""gPodder change counter, pushed table, upgrade path and settings registration."""
import json

import pytest

import config_transfer
import secrets_crypto
from database import Database
from database.settings import SETTINGS_REGISTRY, registry_default
from utils.secret_writes import set_or_clear_secret

STATE_KEYS = (
    'gpodder_change_seq', 'gpodder_changed_at', 'gpodder_synced_seq', 'gpodder_identity',
    'gpodder_last_success_at', 'gpodder_last_error', 'gpodder_attempts',
    'gpodder_next_attempt_at', 'gpodder_device_registered', 'gpodder_last_check_at',
)


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setenv('MINUSPOD_MASTER_PASSPHRASE', 'test-pass-gpodder')
    secrets_crypto.reset_cache()
    Database._instance = None  # type: ignore[attr-defined]
    instance = Database(data_dir=str(tmp_path))
    yield instance
    Database._instance = None  # type: ignore[attr-defined]
    secrets_crypto.reset_cache()


def _seq(db):
    return db.get_setting_int('gpodder_change_seq')


def test_create_podcast_bumps_counter(db):
    before = _seq(db)
    db.create_podcast('alice-show', 'https://example.com/a.xml')
    assert _seq(db) == before + 1
    assert db.get_setting('gpodder_changed_at')


def test_create_podcast_rollback_leaves_counter(db):
    before = _seq(db)
    conn = db.get_connection()
    db.create_podcast('alice-show', 'https://example.com/a.xml', conn=conn)
    conn.rollback()
    assert _seq(db) == before


def test_delete_podcast_bumps_counter(db):
    db.create_podcast('alice-show', 'https://example.com/a.xml')
    before = _seq(db)
    assert db.delete_podcast('alice-show')
    assert _seq(db) == before + 1


def test_delete_missing_podcast_does_not_bump(db):
    before = _seq(db)
    assert not db.delete_podcast('missing')
    assert _seq(db) == before


def test_delete_podcast_uncommitted_rollback_leaves_counter(db):
    db.create_podcast('alice-show', 'https://example.com/a.xml')
    before = _seq(db)
    db.delete_podcast('alice-show', commit=False)
    db.get_connection().rollback()
    assert _seq(db) == before


def test_pushed_round_trip_and_idempotent_insert(db):
    added = [{'url': 'https://example.com/feed/a', 'server_url': 'https://example.com/feed/a/', 'slug': 'a'},
             {'url': 'https://example.com/feed/b', 'server_url': None, 'slug': 'b'}]
    db.gpodder_record_push('minuspod', added, [], [{'url': 'https://up.example.com/a.xml', 'slug': 'a'}])
    db.gpodder_record_push('minuspod', added, [], [])
    rows = db.gpodder_pushed_rows('minuspod')
    assert rows == [
        {'url': 'https://example.com/feed/a', 'server_url': 'https://example.com/feed/a/', 'kind': 'served', 'slug': 'a'},
        {'url': 'https://example.com/feed/b', 'server_url': None, 'kind': 'served', 'slug': 'b'},
        {'url': 'https://up.example.com/a.xml', 'server_url': None, 'kind': 'upstream_removed', 'slug': 'a'},
    ]
    assert db.gpodder_pushed_rows('phone') == []


def test_remove_deletes_only_served_row_for_that_device(db):
    url = 'https://example.com/feed/a'
    db.gpodder_record_push('minuspod', [{'url': url, 'server_url': None, 'slug': 'a'}], [], [{'url': url, 'slug': 'a'}])
    db.gpodder_record_push('phone', [{'url': url, 'server_url': None, 'slug': 'a'}], [], [])
    db.gpodder_record_push('minuspod', [], [url], [])
    assert [r['kind'] for r in db.gpodder_pushed_rows('minuspod')] == ['upstream_removed']
    assert len(db.gpodder_pushed_rows('phone')) == 1


def test_counts_and_clear(db):
    db.gpodder_record_push('minuspod', [{'url': 'u1', 'server_url': None, 'slug': 'a'},
                                        {'url': 'u2', 'server_url': None, 'slug': 'b'}], [], [{'url': 'u3', 'slug': 'c'}])
    db.gpodder_record_push('phone', [{'url': 'u1', 'server_url': None, 'slug': 'a'}], [], [])
    assert db.gpodder_pushed_counts() == {'minuspod': 2, 'phone': 1}
    db.gpodder_clear_pushed()
    assert db.gpodder_pushed_counts() == {}


def test_upgrade_creates_table_and_keeps_feeds(tmp_path):
    Database._instance = None  # type: ignore[attr-defined]
    db = Database(data_dir=str(tmp_path))
    db.create_podcast('alice-show', 'https://example.com/a.xml')
    conn = db.get_connection()
    conn.execute('DROP TABLE gpodder_pushed')
    conn.commit()
    Database._instance = None  # type: ignore[attr-defined]
    upgraded = Database(data_dir=str(tmp_path))
    assert upgraded.gpodder_pushed_rows('minuspod') == []
    assert upgraded.get_podcast_by_slug('alice-show') is not None
    Database._instance = None  # type: ignore[attr-defined]


def test_password_is_secret_and_stored_encrypted(db):
    assert 'gpodder_password' in secrets_crypto.SECRET_SETTING_KEYS
    assert SETTINGS_REGISTRY['gpodder_password'].secret
    set_or_clear_secret(db, 'gpodder_password', 'hunter2')
    assert secrets_crypto.is_ciphertext(db.get_setting('gpodder_password'))


def test_export_carries_user_settings_but_not_state(db):
    for key in STATE_KEYS:
        db.set_setting(key, '5', is_default=False)
    db.set_setting('gpodder_username', 'alice', is_default=False)
    settings = config_transfer.export_config(db, '2.98.2')['settings']
    assert settings['gpodder_username'] == 'alice'
    assert settings['gpodder_device_id'] == 'minuspod'
    assert not set(STATE_KEYS) & set(settings)


@pytest.mark.parametrize('key,good,bad', [
    ('gpodder_settle_seconds', '600', '601'),
    ('gpodder_full_check_hours', '0', '169'),
    ('gpodder_device_id', 'my-phone.1', 'bad id'),
    ('gpodder_target_devices', '["a","b"]', '"a"'),
    ('gpodder_target_devices', json.dumps([f'd{i}' for i in range(20)]), json.dumps([f'd{i}' for i in range(21)])),
    ('gpodder_enabled', 'true', 'yes'),
])
def test_validators(key, good, bad):
    validator = SETTINGS_REGISTRY[key].validator
    assert validator(good) and not validator(bad)


def test_registry_defaults():
    assert registry_default('gpodder_settle_seconds') == '30'
    assert registry_default('gpodder_full_check_hours') == '24'
    assert registry_default('gpodder_target_devices') == '[]'
    assert registry_default('gpodder_sync_youtube') == 'true'
    assert registry_default('gpodder_device_id') == 'minuspod'


def test_record_push_gone_slugs_delete_only_that_devices_upstream_rows(db):
    up = [{'url': 'https://up/a', 'slug': 'a'}, {'url': 'https://up/b', 'slug': 'b'}]
    db.gpodder_record_push('d1', [], [], up)
    db.gpodder_record_push('d2', [], [], up)
    db.gpodder_record_push('d1', [], [], [], ['a'])
    assert [r['slug'] for r in db.gpodder_pushed_rows('d1')] == ['b']
    assert len(db.gpodder_pushed_rows('d2')) == 2
