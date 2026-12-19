"""pairing_tokens: hashed storage, expiry and the sticky IP flag, with the clock patched."""
import hashlib
from datetime import datetime, timedelta, timezone

import pytest

from tests.app_bootstrap import bootstrap

_test_data_dir = bootstrap('pairing_tokens_test_', secret_key='pairing-tokens-secret')

import pairing_tokens
from main_app import db as app_db

T0 = datetime(2026, 12, 19, 12, 0, 0, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    app_db.clear_setting(pairing_tokens.PAIRING_SETTING)
    monkeypatch.setattr(pairing_tokens, 'utc_now', lambda: T0)
    yield
    app_db.clear_setting(pairing_tokens.PAIRING_SETTING)


def test_only_the_hash_is_stored():
    token, expires_at = pairing_tokens.mint_token(app_db)
    raw = app_db.get_setting(pairing_tokens.PAIRING_SETTING)
    assert token not in raw
    assert hashlib.sha256(token.encode()).hexdigest() in raw
    assert expires_at == '2026-12-19T12:10:00Z'
    assert len(token) >= 43


def test_token_expires_after_ten_minutes(monkeypatch):
    token, _ = pairing_tokens.mint_token(app_db)
    assert pairing_tokens.token_expiry(app_db, token) == '2026-12-19T12:10:00Z'
    monkeypatch.setattr(pairing_tokens, 'utc_now', lambda: T0 + timedelta(minutes=10, seconds=1))
    assert pairing_tokens.token_expiry(app_db, token) is None
    assert pairing_tokens.token_expiry(app_db, 'unknown-token') is None


def test_expired_tokens_are_pruned_on_the_next_write(monkeypatch):
    old, _ = pairing_tokens.mint_token(app_db)
    monkeypatch.setattr(pairing_tokens, 'utc_now', lambda: T0 + timedelta(hours=1))
    pairing_tokens.mint_token(app_db)
    assert hashlib.sha256(old.encode()).hexdigest() not in app_db.get_setting(pairing_tokens.PAIRING_SETTING)


def test_live_tokens_are_capped():
    tokens = [pairing_tokens.mint_token(app_db)[0] for _ in range(pairing_tokens.MAX_LIVE_TOKENS + 3)]
    assert pairing_tokens.token_expiry(app_db, tokens[-1]) is not None
    stored = app_db.get_json_setting(pairing_tokens.PAIRING_SETTING)
    assert len(stored['tokens']) == pairing_tokens.MAX_LIVE_TOKENS


def test_ip_flag_is_set_by_ip_and_kept_by_name():
    assert pairing_tokens.ip_paired(app_db) is False
    pairing_tokens.record_address(app_db, 'name')
    assert pairing_tokens.ip_paired(app_db) is False
    pairing_tokens.record_address(app_db, 'ip')
    pairing_tokens.record_address(app_db, 'name')
    assert pairing_tokens.ip_paired(app_db) is True


def test_corrupt_stored_value_reads_as_empty():
    app_db.set_setting(pairing_tokens.PAIRING_SETTING, '[1, 2')
    assert pairing_tokens.ip_paired(app_db) is False
    assert pairing_tokens.token_expiry(app_db, 'x' * 43) is None


@pytest.mark.parametrize('env,supplied,ok', [
    ('s3cret', 's3cret', True), ('s3cret', 'other', False), ('s3cret', '', False), ('s3cret', None, False),
    ('  ', 'x', False), (None, 'x', False),
])
def test_secret_matches(monkeypatch, env, supplied, ok):
    if env is None:
        monkeypatch.delenv('MINUSPOD_APP_LAUNCHER_SECRET', raising=False)
    else:
        monkeypatch.setenv('MINUSPOD_APP_LAUNCHER_SECRET', env)
    assert pairing_tokens.secret_matches(supplied) is ok
