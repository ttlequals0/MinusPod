"""Profiles table: username rules, limits, cascade, first-profile migration."""
import pytest

from database import Database
from database.profiles import ProfileError, validate_username
from database.settings import SETTINGS_REGISTRY, server_id
from tests.client_helpers import issue_device, profile_by_username


@pytest.fixture
def db(tmp_path):
    Database._instance = None  # type: ignore[attr-defined]
    yield Database(data_dir=str(tmp_path))
    Database._instance = None  # type: ignore[attr-defined]


def _code(exc):
    return exc.value.code


def test_fresh_database_has_exactly_one_owner_profile(db):
    profiles = db.list_profiles()
    assert [(p['username'], p['display_name'], p['device_count']) for p in profiles] == [('owner', 'Owner', 0)]


def test_an_empty_profiles_table_gets_the_owner_even_with_the_gate_present(tmp_path):
    Database._instance = None  # type: ignore[attr-defined]
    first = Database(data_dir=str(tmp_path))
    conn = first.get_connection()
    conn.execute("DELETE FROM profiles")
    conn.commit()
    assert conn.execute("SELECT 1 FROM schema_migrations WHERE name = 'first_profile_v1'").fetchone()
    Database._instance = None  # type: ignore[attr-defined]
    again = Database(data_dir=str(tmp_path))
    assert [p['username'] for p in again.list_profiles()] == ['owner']
    Database._instance = None  # type: ignore[attr-defined]


def test_migration_on_an_existing_database_is_one_shot(tmp_path):
    Database._instance = None  # type: ignore[attr-defined]
    first = Database(data_dir=str(tmp_path))
    conn = first.get_connection()
    conn.execute("DROP TABLE client_processing_requests")
    conn.execute("DROP TABLE pairing_codes")
    conn.execute("DROP TABLE device_tokens")
    conn.execute("DROP TABLE profiles")
    conn.execute("DELETE FROM schema_migrations WHERE name = 'first_profile_v1'")
    conn.commit()
    Database._instance = None  # type: ignore[attr-defined]
    upgraded = Database(data_dir=str(tmp_path))
    assert [p['username'] for p in upgraded.list_profiles()] == ['owner']
    upgraded.create_profile('listener1', 'Listener')
    upgraded.get_connection().execute("DELETE FROM schema_migrations WHERE name = 'first_profile_v1'")
    upgraded.get_connection().commit()
    Database._instance = None  # type: ignore[attr-defined]
    again = Database(data_dir=str(tmp_path))
    assert sorted(p['username'] for p in again.list_profiles()) == ['listener1', 'owner']
    Database._instance = None  # type: ignore[attr-defined]


@pytest.mark.parametrize('name', ['abcd', 'a' * 33, 'has space', 'bad/char', '', 'Umlautäää'])
def test_invalid_usernames_are_rejected(name):
    with pytest.raises(ProfileError) as exc:
        validate_username(name)
    assert _code(exc) == 'invalid_username'


def test_username_is_stored_lowercase_and_unique_without_regard_to_case(db):
    created = db.create_profile('Alice_1', 'Alice')
    assert created['username'] == 'alice_1'
    with pytest.raises(ProfileError) as exc:
        db.create_profile('ALICE_1', 'Other')
    assert _code(exc) == 'username_taken'
    assert profile_by_username(db, 'alice_1')['id'] == created['id']


def test_update_profile(db):
    created = db.create_profile('alice.x', 'Alice')
    db.create_profile('bob.xyz', 'Bob')
    assert db.update_profile(created['id'], display_name='Alice B')['display_name'] == 'Alice B'
    assert db.update_profile(created['id'], username='Alice.Two')['username'] == 'alice.two'
    with pytest.raises(ProfileError) as exc:
        db.update_profile(created['id'], username='bob.xyz')
    assert _code(exc) == 'username_taken'
    assert db.update_profile(9999, display_name='x') is None


def test_profile_limit(db):
    db.set_setting('client_max_profiles', '2', is_default=False)
    db.create_profile('second', 'Second')
    with pytest.raises(ProfileError) as exc:
        db.create_profile('third1', 'Third')
    assert _code(exc) == 'profile_limit'
    assert len(db.list_profiles()) == 2


def test_last_profile_cannot_be_deleted(db):
    only = db.list_profiles()[0]
    with pytest.raises(ProfileError) as exc:
        db.delete_profile(only['id'])
    assert _code(exc) == 'last_profile'
    assert db.delete_profile(9999) is False


def test_deleting_a_profile_removes_its_devices_and_codes(db):
    other = db.create_profile('second', 'Second')
    issue_device(db, other['id'], 'dev-1', name='Phone')
    db.create_pairing_code(other['id'])
    assert db.delete_profile(other['id']) is True
    conn = db.get_connection()
    assert conn.execute("SELECT COUNT(*) FROM device_tokens").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM pairing_codes").fetchone()[0] == 0


def test_foreign_keys_are_enforced_on_the_connection(db):
    assert db.get_connection().execute("PRAGMA foreign_keys").fetchone()[0] == 1


def test_server_id_is_created_once_and_never_changes(db):
    first = server_id(db)
    assert len(first) == 36 and server_id(db) == first


def test_client_settings_registry():
    assert SETTINGS_REGISTRY['client_server_id'].run_state
    assert not SETTINGS_REGISTRY['client_server_id'].resettable
    assert all(SETTINGS_REGISTRY[k].payload_key is None for k in SETTINGS_REGISTRY if k.startswith('client_'))


@pytest.mark.parametrize('key,bad,good', [
    ('client_max_profiles', ['0', '501'], ['1', '500']),
    ('client_max_devices_per_profile', ['0', '101'], ['1', '100']),
    ('client_pairing_code_minutes', ['0', '61'], ['1', '60']),
    ('client_pairing_max_attempts', ['2', '11'], ['3', '10']),
])
def test_client_limit_ranges(key, bad, good):
    check = SETTINGS_REGISTRY[key].validator
    assert not any(check(v) for v in bad) and all(check(v) for v in good)
