"""Device tokens and device feed keys."""
from datetime import datetime, timedelta, timezone

import pytest

import database.device_tokens as device_tokens
import secrets_crypto
import sqlite3
from database import Database
from database.device_tokens import DeviceTokenError, hash_device_token
from tests.client_helpers import issue_device
from utils.db_backup import snapshot_database


@pytest.fixture
def db(tmp_path):
    Database._instance = None  # type: ignore[attr-defined]
    yield Database(data_dir=str(tmp_path))
    Database._instance = None  # type: ignore[attr-defined]


@pytest.fixture
def owner(db):
    return db.list_profiles()[0]['id']


def _issue(db, profile_id, device_id='dev-1', paired_by=None):
    return issue_device(db, profile_id, device_id, name=f'Name {device_id}', paired_by=paired_by)


def test_token_format_and_only_the_hash_is_stored(db, owner):
    issued = _issue(db, owner)
    token = issued['token']
    assert token.startswith('mpd_') and len(token) == 4 + 43
    assert issued['token_prefix'] == token[4:12]
    key_id, secret = issued['feed_key'].split('.')
    assert len(key_id) == 16 and len(secret) == 64
    row = db.get_connection().execute("SELECT * FROM device_tokens").fetchone()
    assert row['token_hash'] == hash_device_token(token)
    stored = ' '.join(str(v) for v in tuple(row))
    assert token not in stored and secret not in stored


def test_verify_returns_the_device_and_rejects_bad_tokens(db, owner):
    issued = _issue(db, owner)
    found = db.verify_device_token(issued['token'])
    assert found['profile_id'] == owner and found['device_id'] == 'dev-1' and found['id'] == issued['id']
    assert found['profile']['username'] == 'owner' and found['paired_by_device_name'] is None
    assert db.verify_device_token('mpd_' + 'x' * 43) is None
    assert db.verify_device_token('mp_' + issued['token'][4:]) is None
    assert db.verify_device_token('') is None


def test_reissue_replaces_the_active_token_for_the_same_device(db, owner):
    first = _issue(db, owner)
    second = _issue(db, owner)
    assert len(db.list_devices(owner)) == 1
    assert db.verify_device_token(first['token']) is None
    assert db.verify_device_token(second['token']) is not None
    assert db.verify_device_feed_key(first['feed_key']) is None


def test_reissue_does_not_touch_the_same_device_id_on_another_profile(db, owner):
    other = db.create_profile('second', 'Second')['id']
    on_other = _issue(db, other)
    _issue(db, owner)
    _issue(db, owner)
    assert db.verify_device_token(on_other['token']) is not None
    assert len(db.list_devices(other)) == 1


def test_device_limit(db, owner):
    db.set_setting('client_max_devices_per_profile', '2', is_default=False)
    _issue(db, owner, 'dev-1')
    _issue(db, owner, 'dev-2')
    with pytest.raises(DeviceTokenError) as exc:
        _issue(db, owner, 'dev-3')
    assert exc.value.code == 'device_limit'
    _issue(db, owner, 'dev-2')  # a replacement does not count against the limit
    assert len(db.list_devices(owner)) == 2


def test_unknown_profile_is_refused(db):
    with pytest.raises(DeviceTokenError) as exc, db.transaction(immediate=True) as conn:
        db._issue_in(conn, 9999, 'dev-1', 'Name', 'app.example', paired_via='web', paired_by_device_id=None,
                     app_version=None)
    assert exc.value.code == 'profile_not_found'


def test_feed_key_verifies_and_rejects_a_wrong_secret(db, owner):
    issued = _issue(db, owner)
    assert db.verify_device_feed_key(issued['feed_key'])['device_id'] == 'dev-1'
    key_id = issued['feed_key'].split('.')[0]
    assert db.verify_device_feed_key(f'{key_id}.{"0" * 64}') is None
    assert db.verify_device_feed_key('nonsense') is None


def test_revoke_rejects_the_token_and_feed_key(db, owner):
    issued = _issue(db, owner)
    assert db.revoke_device(owner, 'dev-1') == {'removed': 1, 'paired_devices': []}
    assert db.verify_device_token(issued['token']) is None
    assert db.verify_device_feed_key(issued['feed_key']) is None
    assert db.revoke_device(owner, 'dev-1') is None
    assert db.revoke_device(owner, 'missing') is None


def _claim(db, **kwargs):
    return db.pair_device(device_id='claimant', device_name='Claimant', app_id='app.example', **kwargs)


def _paired_tree(db, owner):
    _issue(db, owner, 'root')
    _issue(db, owner, 'child', paired_by='root')
    _issue(db, owner, 'grandchild', paired_by='child')
    _issue(db, owner, 'unrelated')


def test_revoke_without_with_paired_keeps_the_paired_devices_and_lists_them(db, owner):
    _paired_tree(db, owner)
    result = db.revoke_device(owner, 'root')
    assert result['removed'] == 1
    assert [d['device_id'] for d in result['paired_devices']] == ['child', 'grandchild']
    assert {d['device_id'] for d in db.list_devices(owner)} == {'child', 'grandchild', 'unrelated'}


def test_revoke_with_paired_is_transitive(db, owner):
    _paired_tree(db, owner)
    result = db.revoke_device(owner, 'root', with_paired=True)
    assert result['removed'] == 3 and result['paired_devices'] == []
    assert [d['device_id'] for d in db.list_devices(owner)] == ['unrelated']


def test_revoke_with_paired_reaches_through_a_revoked_intermediate(db, owner):
    _issue(db, owner, 'a')
    _issue(db, owner, 'b', paired_by='a')
    _issue(db, owner, 'c', paired_by='b')
    assert db.revoke_device(owner, 'b')['removed'] == 1
    result = db.revoke_device(owner, 'a', with_paired=True)
    assert result['removed'] == 2 and result['paired_devices'] == []
    assert db.list_devices(owner) == []


def test_revoke_with_paired_survives_a_pairing_cycle(db, owner):
    _issue(db, owner, 'b')
    _issue(db, owner, 'a', paired_by='b')
    _issue(db, owner, 'b', paired_by='a')
    assert db.revoke_device(owner, 'a', with_paired=True)['removed'] == 2


def test_revoke_voids_the_code_that_device_created(db, owner):
    _issue(db, owner, 'root')
    made = db.create_pairing_code(owner, created_by_device_id='root')
    db.revoke_device(owner, 'root')
    status, _ = _claim(db, qr_token=made['qr_token'])
    assert status == 'code_void'


def test_revoke_all_devices(db, owner):
    _issue(db, owner, 'a')
    _issue(db, owner, 'b')
    made = db.create_pairing_code(owner)
    assert db.revoke_all_devices(owner) == 2
    assert db.list_devices(owner) == []
    assert _claim(db, qr_token=made['qr_token'])[0] == 'code_void'


def test_list_devices_names_the_pairing_device(db, owner):
    _issue(db, owner, 'root')
    _issue(db, owner, 'child', paired_by='root')
    child = [d for d in db.list_devices(owner) if d['device_id'] == 'child'][0]
    assert child['paired_by_device_name'] == 'Name root' and child['paired_via'] == 'device'


def test_last_seen_is_stamped_at_most_every_300_seconds(db, owner, monkeypatch):
    issued = _issue(db, owner)
    clock = {'now': datetime(2030, 1, 1, tzinfo=timezone.utc)}
    monkeypatch.setattr(device_tokens, 'utc_now', lambda: clock['now'])

    def last_seen():
        return db.get_connection().execute("SELECT last_seen_at FROM device_tokens").fetchone()[0]

    db.verify_device_token(issued['token'])
    assert last_seen() == '2030-01-01T00:00:00Z'
    clock['now'] += timedelta(seconds=299)
    db.verify_device_token(issued['token'])
    assert last_seen() == '2030-01-01T00:00:00Z'
    clock['now'] += timedelta(seconds=1)
    db.verify_device_token(issued['token'])
    assert last_seen() == '2030-01-01T00:05:00Z'


def test_feed_key_stamps_last_seen_at_most_every_300_seconds(db, owner, monkeypatch):
    issued = _issue(db, owner)
    clock = {'now': datetime(2030, 1, 1, tzinfo=timezone.utc)}
    monkeypatch.setattr(device_tokens, 'utc_now', lambda: clock['now'])

    def last_seen():
        return db.get_connection().execute("SELECT last_seen_at FROM device_tokens").fetchone()[0]

    assert db.verify_device_feed_key(issued['feed_key'])['device_id'] == 'dev-1'
    assert last_seen() == '2030-01-01T00:00:00Z'
    clock['now'] += timedelta(seconds=299)
    db.verify_device_feed_key(issued['feed_key'])
    assert last_seen() == '2030-01-01T00:00:00Z'
    clock['now'] += timedelta(seconds=1)
    db.verify_device_feed_key(issued['feed_key'])
    assert last_seen() == '2030-01-01T00:05:00Z'


def test_a_wrong_feed_key_does_not_stamp_last_seen(db, owner):
    issued = _issue(db, owner)
    key_id = issued['feed_key'].split('.')[0]
    assert db.verify_device_feed_key(f'{key_id}.{"0" * 64}') is None
    assert db.get_connection().execute("SELECT last_seen_at FROM device_tokens").fetchone()[0] is None


def test_revoke_lists_a_device_paired_through_an_already_removed_device(db, owner):
    _issue(db, owner, 't')
    _issue(db, owner, 'r', paired_by='t')
    _issue(db, owner, 'g', paired_by='r')
    assert db.revoke_device(owner, 'r')['removed'] == 1
    result = db.revoke_device(owner, 't')
    assert result['removed'] == 1
    assert [d['device_id'] for d in result['paired_devices']] == ['g']


def test_revoke_lists_children_and_grandchildren(db, owner):
    _paired_tree(db, owner)
    result = db.revoke_device(owner, 'root')
    assert [d['device_id'] for d in result['paired_devices']] == ['child', 'grandchild']


def test_revoke_with_paired_leaves_nothing_listed_and_revokes_all(db, owner):
    _issue(db, owner, 't')
    _issue(db, owner, 'r', paired_by='t')
    _issue(db, owner, 'g', paired_by='r')
    db.revoke_device(owner, 'r')
    result = db.revoke_device(owner, 't', with_paired=True)
    assert result['removed'] == 2 and result['paired_devices'] == []
    assert db.list_devices(owner) == []


@pytest.fixture
def keyed(monkeypatch):
    monkeypatch.setenv('MINUSPOD_MASTER_PASSPHRASE', 'old-passphrase')
    secrets_crypto.reset_cache()
    yield monkeypatch
    secrets_crypto.reset_cache()


def test_the_feed_key_secret_is_stored_encrypted_beside_the_hash(db, owner, keyed):
    issued = _issue(db, owner)
    stored = db.get_connection().execute("SELECT feed_key_secret_enc FROM device_tokens").fetchone()[0]
    assert stored.startswith('enc:v1:') and issued['feed_key'].split('.')[1] not in stored
    assert db.device_feed_key(issued['id']) == issued['feed_key']
    assert db.verify_device_feed_key(issued['feed_key'])['id'] == issued['id']


def test_without_an_encryption_key_nothing_is_stored_and_links_stay_keyless(db, owner, monkeypatch):
    monkeypatch.delenv('MINUSPOD_MASTER_PASSPHRASE', raising=False)
    monkeypatch.setattr(secrets_crypto, 'key_file_path', lambda: db.data_dir / 'missing-key')
    secrets_crypto.reset_cache()
    issued = _issue(db, owner)
    assert db.get_connection().execute("SELECT feed_key_secret_enc FROM device_tokens").fetchone()[0] is None
    assert db.device_feed_key(issued['id']) is None
    assert db.verify_device_feed_key(issued['feed_key']) is not None


def test_rotation_reencrypts_the_device_secret_and_the_link_still_builds(db, owner, keyed):
    issued = _issue(db, owner)
    before = db.get_connection().execute("SELECT feed_key_secret_enc FROM device_tokens").fetchone()[0]
    assert secrets_crypto.rotate(db, 'old-passphrase', 'new-passphrase') == 1
    after = db.get_connection().execute("SELECT feed_key_secret_enc FROM device_tokens").fetchone()[0]
    assert after != before and after.startswith('enc:v1:')
    assert db.device_feed_key(issued['id']) == issued['feed_key']
    keyed.setenv('MINUSPOD_MASTER_PASSPHRASE', 'new-passphrase')
    secrets_crypto.reset_cache()
    assert db.device_feed_key(issued['id']) == issued['feed_key']
    keyed.setenv('MINUSPOD_MASTER_PASSPHRASE', 'old-passphrase')
    secrets_crypto.reset_cache()
    assert db.device_feed_key(issued['id']) is None


def test_a_backup_keeps_the_encrypted_secret(db, owner, keyed, tmp_path):
    issued = _issue(db, owner)
    copy = tmp_path / 'backup.db'
    snapshot_database(db, copy)
    row = sqlite3.connect(copy).execute("SELECT feed_key_secret_enc FROM device_tokens").fetchone()
    assert row[0].startswith('enc:v1:')
    assert secrets_crypto.decrypt(db, row[0]) == issued['feed_key'].split('.')[1]


def test_the_column_is_added_to_an_existing_database_without_touching_its_rows(tmp_path):
    Database._instance = None  # type: ignore[attr-defined]
    first = Database(data_dir=str(tmp_path))
    owner = first.list_profiles()[0]['id']
    issued = _issue(first, owner)
    first.get_connection().execute("ALTER TABLE device_tokens DROP COLUMN feed_key_secret_enc")
    first.get_connection().commit()
    Database._instance = None  # type: ignore[attr-defined]
    upgraded = Database(data_dir=str(tmp_path))
    row = upgraded.get_connection().execute("SELECT * FROM device_tokens").fetchone()
    assert row['feed_key_secret_enc'] is None and row['token_hash'] == hash_device_token(issued['token'])
    assert upgraded.verify_device_feed_key(issued['feed_key']) is not None
    Database._instance = None  # type: ignore[attr-defined]


def test_the_settings_revert_keeps_the_encryption_salt_that_device_ciphertext_depends_on(db, owner, keyed):
    from tests.conftest import _settings_snapshot, revert_leaked_settings
    db.clear_setting('provider_crypto_salt')
    secrets_crypto.reset_cache()
    before = _settings_snapshot(db)
    issued = _issue(db, owner)
    revert_leaked_settings(db, before, _settings_snapshot(db))
    secrets_crypto.reset_cache()
    assert db.get_setting('provider_crypto_salt')
    assert db.device_feed_key(issued['id']) == issued['feed_key']


def test_pairing_without_the_salt_row_but_with_ciphertext_stores_no_secret(db, owner, keyed, caplog):
    first = _issue(db, owner, 'dev-1')
    db.clear_setting('provider_crypto_salt')
    secrets_crypto.reset_cache()
    second = _issue(db, owner, 'dev-2')
    row = db.get_connection().execute(
        "SELECT feed_key_secret_enc FROM device_tokens WHERE device_id = 'dev-2'").fetchone()
    assert row[0] is None
    assert db.device_feed_key(second['id']) is None
    assert db.verify_device_feed_key(second['feed_key']) is not None
    assert db.device_feed_key(first['id']) is None
    assert second['feed_key'].split('.')[1] not in caplog.text
