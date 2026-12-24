"""Audiobookshelf tables, the per-feed column, upgrade path and settings registration."""
import pytest

import config_transfer
import secrets_crypto
from database import Database
from tests.sync_helpers import sync_db
from database.settings import SETTINGS_REGISTRY, registry_default
from utils.secret_writes import set_or_clear_secret

STATE_KEYS = ('abs_enabled_at', 'abs_identity', 'abs_last_error', 'abs_last_success_at',
              'abs_next_attempt_at', 'abs_attempts')


@pytest.fixture
def db(tmp_path, monkeypatch):
    yield from sync_db(tmp_path, monkeypatch, passphrase='test-pass-abs-db')


def test_upgrade_creates_tables_and_column_and_loses_no_rows(tmp_path):
    Database._instance = None  # type: ignore[attr-defined]
    db = Database(data_dir=str(tmp_path))
    db.create_podcast('example-podcast', 'https://example.com/a.xml')
    conn = db.get_connection()
    conn.execute('DROP TABLE abs_podcasts')
    conn.execute('DROP TABLE abs_pushed')
    conn.execute('DROP TABLE abs_pending_trims')
    conn.execute('ALTER TABLE podcasts DROP COLUMN abs_sync_excluded')
    conn.commit()
    Database._instance = None  # type: ignore[attr-defined]
    upgraded = Database(data_dir=str(tmp_path))
    assert upgraded.abs_pending_trims(['subscribed']) == []
    assert upgraded.abs_podcast_rows() == [] and upgraded.abs_counts() == {'podcasts': 0, 'episodes': 0}
    podcast = upgraded.get_podcast_by_slug('example-podcast')
    assert podcast is not None and podcast['abs_sync_excluded'] == 0
    Database._instance = None  # type: ignore[attr-defined]


def test_upgrade_adds_the_applied_limit_to_existing_rows(tmp_path):
    Database._instance = None  # type: ignore[attr-defined]
    db = Database(data_dir=str(tmp_path))
    db.create_podcast('example-podcast', 'https://example.com/a.xml')
    db.abs_save_podcast('example-podcast', 'li_1', 'lib_p', 'https://pods.example.com/example-podcast')
    conn = db.get_connection()
    conn.execute('ALTER TABLE abs_podcasts DROP COLUMN max_episodes_to_keep')
    conn.commit()
    Database._instance = None  # type: ignore[attr-defined]
    upgraded = Database(data_dir=str(tmp_path))
    row = upgraded.abs_podcast_rows()[0]
    assert (row['library_item_id'], row['max_episodes_to_keep']) == ('li_1', None)
    upgraded.abs_set_max_episodes('example-podcast', 0)
    Database._instance = None  # type: ignore[attr-defined]
    assert Database(data_dir=str(tmp_path)).abs_podcast_rows()[0]['max_episodes_to_keep'] == 0
    Database._instance = None  # type: ignore[attr-defined]


def test_rows_survive_a_restart(tmp_path):
    Database._instance = None  # type: ignore[attr-defined]
    db = Database(data_dir=str(tmp_path))
    db.abs_save_podcast('example-podcast', 'li_1', 'lib_p', 'https://pods.example.com/example-podcast')
    db.abs_record_pushed('example-podcast', ['a1b2c3d4e5f6'])
    Database._instance = None  # type: ignore[attr-defined]
    again = Database(data_dir=str(tmp_path))
    assert again.abs_counts() == {'podcasts': 1, 'episodes': 1}
    Database._instance = None  # type: ignore[attr-defined]


def test_record_pushed_is_idempotent_and_drop_podcast_can_keep_history(db):
    db.abs_save_podcast('a', 'li_1', 'lib_p', 'https://x/a')
    db.abs_record_pushed('a', ['e1', 'e2'])
    db.abs_record_pushed('a', ['e1'])
    assert db.abs_counts()['episodes'] == 2
    db.abs_drop_podcast('a')
    assert db.abs_counts() == {'podcasts': 0, 'episodes': 2}
    db.abs_drop_podcast('a', with_pushed=True)
    assert db.abs_counts()['episodes'] == 0


def test_pushed_episode_ids_are_listed_per_podcast(db):
    assert db.abs_sent_keys('a') == set()
    db.abs_record_pushed('a', ['e1', 'e2'])
    db.abs_record_pushed('b', ['e3'])
    db.abs_record_existing('a', ['e3'])
    assert db.abs_sent_keys('a') == {('a', 'e1'), ('a', 'e2')}
    db.abs_drop_podcast('a', with_pushed=True)
    assert db.abs_sent_keys('a') == set()


def test_pending_trim_collects_episodes_resets_its_delay_and_goes_with_the_podcast(db):
    db.create_podcast('a', 'https://example.com/a.xml')
    db.abs_save_podcast('a', 'li_1', 'lib_p', 'https://x/a')
    db.abs_record_pushed('a', ['e0'])
    assert db.abs_pending_trims(['subscribed']) == []
    db.abs_record_pushed('a', ['e1'], trim=True)
    db.abs_delay_trim('a', 'trim_failed', '2999-01-01T00:00:00Z')
    row = db.abs_pending_trims(['subscribed'])[0]
    assert (row['library_item_id'], row['episode_ids'], row['attempts'], row['last_error']) == ('li_1', {'e1'}, 1, 'trim_failed')
    db.abs_record_pushed('a', ['e2'], trim=True)
    row = db.abs_pending_trims(['subscribed'])[0]
    assert (row['episode_ids'], row['attempts'], row['next_attempt_at'], row['last_error']) == ({'e1', 'e2'}, 0, None, None)
    assert db.abs_pending_trims(['local']) == [] and db.abs_pending_trims([]) == []
    db.abs_drop_podcast('a')
    db.abs_save_podcast('a', 'li_2', 'lib_p', 'https://x/a')
    assert db.abs_pending_trims(['subscribed']) == []


def test_podcast_rows_flag_a_deleted_feed(db):
    db.create_podcast('live', 'https://example.com/a.xml', 'Live Title')
    db.abs_save_podcast('live', 'li_1', 'lib_p', 'https://x/live')
    db.abs_save_podcast('gone', 'li_2', 'lib_p', 'https://x/gone')
    rows = {r['slug']: r for r in db.abs_podcast_rows()}
    assert not rows['live']['gone'] and rows['live']['title'] == 'Live Title' and rows['gone']['gone']


def test_api_key_is_secret_and_stored_encrypted(db):
    assert 'abs_api_key' in secrets_crypto.SECRET_SETTING_KEYS
    assert SETTINGS_REGISTRY['abs_api_key'].secret
    set_or_clear_secret(db, 'abs_api_key', 'example-token')
    assert secrets_crypto.is_ciphertext(db.get_setting('abs_api_key'))
    assert db.get_secret('abs_api_key') == 'example-token'


def test_export_carries_user_settings_and_the_key_but_not_run_state(db):
    for key in STATE_KEYS:
        db.set_setting(key, '5', is_default=False)
    db.set_setting('abs_library_id', 'lib_p', is_default=False)
    set_or_clear_secret(db, 'abs_api_key', 'example-token')
    settings = config_transfer.export_config(db, '2.98.2')['settings']
    assert settings['abs_library_id'] == 'lib_p' and settings['abs_remove_on_delete'] in (False, 'false')
    assert settings['abs_update_max_episodes'] in (False, 'false')
    assert 'abs_api_key' in settings
    assert not set(STATE_KEYS) & set(settings)


def test_run_state_is_registered_and_not_resettable():
    for key in STATE_KEYS:
        assert SETTINGS_REGISTRY[key].resettable is False


@pytest.mark.parametrize('key,good,bad', [
    ('abs_max_episodes_to_keep', '1000', '1001'),
    ('abs_max_episodes_to_keep', '0', '-1'),
    ('abs_enabled', 'true', 'yes'),
    ('abs_enforce_episode_limit', 'true', '1'),
    ('abs_remove_on_delete', 'false', '1'),
    ('abs_update_max_episodes', 'true', '1'),
])
def test_validators(key, good, bad):
    validator = SETTINGS_REGISTRY[key].validator
    assert validator(good) and not validator(bad)


def test_registry_defaults():
    assert registry_default('abs_enabled') == 'false'
    assert registry_default('abs_sync_subscribed') == 'true'
    assert registry_default('abs_sync_local') == 'false'
    assert registry_default('abs_max_episodes_to_keep') == '0'
    assert registry_default('abs_update_max_episodes') == 'false'
    assert registry_default('abs_enforce_episode_limit') == 'false'


def test_candidate_query_needs_a_kind_and_returns_nothing_for_an_empty_database(db):
    db.create_podcast('example-podcast', 'https://example.com/a.xml')
    assert db.abs_candidate_episodes('2026-01-01T00:00:00Z', []) == []
    assert db.abs_candidate_episodes('2026-01-01T00:00:00Z', ['subscribed']) == []
