"""Pairing codes: creation, claim outcomes, attempts, expiry, purge."""
from datetime import datetime, timedelta, timezone

import pytest

import database.device_tokens as device_tokens
import database.pairing_codes as pairing_codes
from database import Database
from tests.client_helpers import issue_device
from utils.time import ISO_FORMAT


@pytest.fixture
def db(tmp_path):
    Database._instance = None  # type: ignore[attr-defined]
    yield Database(data_dir=str(tmp_path))
    Database._instance = None  # type: ignore[attr-defined]


@pytest.fixture
def owner(db):
    return db.list_profiles()[0]['id']


@pytest.fixture
def clock(monkeypatch):
    state = {'now': datetime(2030, 1, 1, tzinfo=timezone.utc)}
    monkeypatch.setattr(pairing_codes, 'utc_now', lambda: state['now'])
    monkeypatch.setattr(pairing_codes, 'utc_now_iso', lambda: state['now'].strftime(ISO_FORMAT))
    monkeypatch.setattr(device_tokens, 'utc_now', lambda: state['now'])
    monkeypatch.setattr(device_tokens, 'utc_now_iso', lambda: state['now'].strftime(ISO_FORMAT))
    return state


def _claim(db, **kwargs):
    return db.pair_device(device_id='claimant', device_name='Claimant', app_id='app.example', **kwargs)


def _wrong(pin):
    return f'{(int(pin) + 1) % 10 ** 6:06d}'


def test_code_shape_and_hashed_storage(db, owner):
    made = db.create_pairing_code(owner)
    assert len(made['pin']) == 6 and made['pin'].isdigit() and len(made['qr_token']) == 43
    row = db.get_connection().execute("SELECT * FROM pairing_codes").fetchone()
    stored = ' '.join(str(v) for v in tuple(row))
    assert made['pin'] not in row['pin_hash'] and made['qr_token'] not in stored
    assert row['pin_hash'] != pairing_codes._digest(made['pin'])  # salted


def test_claim_by_pin_succeeds_once(db, owner):
    issue_device(db, owner, 'dev-9', name='Phone')
    made = db.create_pairing_code(owner, created_by_device_id='dev-9')
    status, info = _claim(db, username='OWNER', pin=made['pin'])
    assert status == 'ok' and (info['profile_id'], info['paired_by_device_id'], info['paired_via']) == (owner, 'dev-9', 'device')
    assert _claim(db, username='owner', pin=made['pin'])[0] == 'pairing_failed'


def test_claim_by_qr_token_succeeds_once(db, owner):
    made = db.create_pairing_code(owner)
    assert _claim(db, qr_token=made['qr_token'])[0] == 'ok'
    assert _claim(db, qr_token=made['qr_token'])[0] == 'pairing_failed'


def test_unknown_username_and_wrong_pin_are_indistinguishable(db, owner):
    made = db.create_pairing_code(owner)
    assert _claim(db, username='nobody1', pin=made['pin']) == ('pairing_failed', None)
    assert _claim(db, username='owner', pin=_wrong(made['pin'])) == ('pairing_failed', None)
    assert _claim(db, qr_token='x' * 43) == ('pairing_failed', None)
    assert _claim(db) == ('pairing_failed', None)


def test_wrong_pin_five_times_voids_the_code(db, owner):
    made = db.create_pairing_code(owner)
    for _ in range(5):
        assert _claim(db, username='owner', pin=_wrong(made['pin']))[0] == 'pairing_failed'
    assert _claim(db, username='owner', pin=made['pin'])[0] == 'code_void'
    assert _claim(db, qr_token=made['qr_token'])[0] == 'code_void'


def test_attempt_limit_comes_from_the_setting(db, owner):
    db.set_setting('client_pairing_max_attempts', '3', is_default=False)
    made = db.create_pairing_code(owner)
    for _ in range(3):
        _claim(db, username='owner', pin=_wrong(made['pin']))
    assert _claim(db, username='owner', pin=made['pin'])[0] == 'code_void'


def test_four_wrong_pins_then_the_right_one_still_works(db, owner):
    made = db.create_pairing_code(owner)
    for _ in range(4):
        _claim(db, username='owner', pin=_wrong(made['pin']))
    assert _claim(db, username='owner', pin=made['pin'])[0] == 'ok'


def test_expired_code_reports_expiry_for_right_and_wrong_pin(db, owner, clock):
    made = db.create_pairing_code(owner)
    clock['now'] += timedelta(minutes=10)
    assert _claim(db, username='owner', pin=made['pin'])[0] == 'code_expired'
    assert _claim(db, username='owner', pin=_wrong(made['pin']))[0] == 'code_expired'
    assert _claim(db, qr_token=made['qr_token'])[0] == 'code_expired'


def test_code_is_live_until_its_lifetime_passes(db, owner, clock):
    made = db.create_pairing_code(owner)
    clock['now'] += timedelta(minutes=9, seconds=59)
    assert _claim(db, qr_token=made['qr_token'])[0] == 'ok'


def test_lifetime_comes_from_the_setting(db, owner, clock):
    db.set_setting('client_pairing_code_minutes', '1', is_default=False)
    made = db.create_pairing_code(owner)
    assert made['expires_at'] == '2030-01-01T00:01:00Z'


def test_a_new_code_voids_the_previous_one(db, owner):
    old = db.create_pairing_code(owner)
    new = db.create_pairing_code(owner)
    assert _claim(db, qr_token=old['qr_token'])[0] == 'code_void'
    assert _claim(db, username='owner', pin=old['pin'])[0] in ('ok', 'pairing_failed')
    assert new['qr_token'] != old['qr_token']


def test_a_new_code_does_not_void_another_profiles_code(db, owner):
    other = db.create_profile('second', 'Second')['id']
    theirs = db.create_pairing_code(other)
    db.create_pairing_code(owner)
    assert _claim(db, qr_token=theirs['qr_token'])[0] == 'ok'


def test_void_codes_created_by_a_device(db, owner):
    issue_device(db, owner, 'dev-1', name='Phone')
    mine = db.create_pairing_code(owner, created_by_device_id='dev-1')
    assert db.void_pairing_codes_created_by(owner, 'dev-1') == 1
    assert db.void_pairing_codes_created_by(owner, 'dev-1') == 0
    assert _claim(db, qr_token=mine['qr_token'])[0] == 'code_void'


def test_purge_removes_finished_codes_after_24_hours(db, owner, clock):
    used = db.create_pairing_code(owner)
    _claim(db, qr_token=used['qr_token'])
    voided = db.create_pairing_code(owner)
    db.create_pairing_code(owner)  # voids the previous one
    db.get_connection().commit()
    clock['now'] += timedelta(hours=23)
    assert db.purge_finished_pairing_codes() == 0
    clock['now'] += timedelta(hours=2)
    assert db.purge_finished_pairing_codes() == 3
    assert db.get_connection().execute("SELECT COUNT(*) FROM pairing_codes").fetchone()[0] == 0
    assert voided['qr_token']


def test_pairing_available_tracks_profiles(db):
    assert db.pairing_available() is True
    db.get_connection().execute("DELETE FROM profiles")
    db.get_connection().commit()
    assert db.pairing_available() is False


def test_pair_device_leaves_the_code_live_when_the_device_limit_blocks_it(db, owner):
    db.set_setting('client_max_devices_per_profile', '1', is_default=False)
    issue_device(db, owner, 'dev-1', name='Phone')
    made = db.create_pairing_code(owner)
    with pytest.raises(device_tokens.DeviceTokenError):
        db.pair_device(qr_token=made['qr_token'], device_id='dev-2', device_name='Tablet', app_id='app.example')
    row = db.get_connection().execute(
        "SELECT used_at, voided_at, failed_attempts FROM pairing_codes ORDER BY id DESC LIMIT 1").fetchone()
    assert tuple(row) == (None, None, 0)
    db.set_setting('client_max_devices_per_profile', '2', is_default=False)
    status, issued = db.pair_device(qr_token=made['qr_token'], device_id='dev-2', device_name='Tablet',
                                    app_id='app.example', app_version='2.0')
    assert status == 'ok' and issued['app_version'] == '2.0'


def test_a_code_of_a_removed_device_is_void_and_a_removed_device_cannot_create_one(db, owner):
    issue_device(db, owner, 'dev-1', name='Phone')
    made = db.create_pairing_code(owner, created_by_device_id='dev-1')
    db.get_connection().execute("UPDATE device_tokens SET revoked_at = '2030-01-01T00:00:00Z'")
    db.get_connection().commit()
    assert _claim(db, qr_token=made['qr_token'])[0] == 'code_void'
    with pytest.raises(device_tokens.DeviceTokenError) as info:
        db.create_pairing_code(owner, created_by_device_id='dev-1')
    assert info.value.code == 'device_not_active'
