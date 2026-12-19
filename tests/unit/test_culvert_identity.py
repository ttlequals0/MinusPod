"""Culvert identity: generation, encrypted storage, partial states, rotate and reset."""
import re

import pytest

import culvert_identity as ident
import secrets_crypto
from culvert_identity import IdentityState

HEX64 = re.compile(r'[0-9a-f]{64}')


@pytest.fixture
def db(temp_db, monkeypatch):
    monkeypatch.setenv('MINUSPOD_MASTER_PASSPHRASE', 'test-pass-culvert')
    secrets_crypto.reset_cache()
    yield temp_db
    secrets_crypto.reset_cache()


def _values(result):
    assert result.state is IdentityState.OK
    return result.identity


def test_missing_identity_is_reported_not_created(db):
    assert ident.load_identity(db) == (IdentityState.MISSING, None)
    assert db.get_setting(ident.ROUTE_TOKEN_KEY) is None


def test_ensure_generates_three_distinct_hex_values(db):
    identity = _values(ident.ensure_identity(db))
    values = list(identity)
    assert all(HEX64.fullmatch(v) for v in values) and len(set(values)) == 3
    assert _values(ident.load_identity(db)) == identity


def test_values_are_stored_encrypted(db):
    identity = _values(ident.ensure_identity(db))
    for key, value in zip(ident.IDENTITY_KEYS, identity, strict=True):
        raw = db.get_setting(key)
        assert raw != value and value not in raw and secrets_crypto.is_ciphertext(raw)
        assert db.get_secret(key) == value


def test_ensure_does_not_overwrite(db):
    first = _values(ident.ensure_identity(db))
    assert _values(ident.ensure_identity(db)) == first


@pytest.mark.parametrize('missing', ident.IDENTITY_KEYS)
def test_partial_set_is_reported_and_never_regenerated(db, missing):
    _values(ident.ensure_identity(db))
    db.clear_setting(missing)
    kept = {key: db.get_setting(key) for key in ident.IDENTITY_KEYS}
    assert ident.load_identity(db).state is IdentityState.PARTIAL
    assert ident.ensure_identity(db).state is IdentityState.PARTIAL
    assert {key: db.get_setting(key) for key in ident.IDENTITY_KEYS} == kept


def test_unreadable_value_is_reported_and_never_regenerated(db):
    _values(ident.ensure_identity(db))
    db.set_setting(ident.SLUG_KEY_KEY, 'enc:v1:not-a-real-envelope', is_default=False)
    before = {key: db.get_setting(key) for key in ident.IDENTITY_KEYS}
    assert ident.load_identity(db).state is IdentityState.UNREADABLE
    assert ident.ensure_identity(db).state is IdentityState.UNREADABLE
    assert {key: db.get_setting(key) for key in ident.IDENTITY_KEYS} == before


def test_malformed_plaintext_is_unreadable(db):
    _values(ident.ensure_identity(db))
    db.set_setting(ident.ROUTE_TOKEN_KEY, 'not-hex', is_default=False)
    assert ident.load_identity(db).state is IdentityState.UNREADABLE


def test_rotate_changes_only_the_instance_secret(db):
    before = _values(ident.ensure_identity(db))
    after = _values(ident.rotate_secret(db))
    assert after.route_token == before.route_token and after.slug_key == before.slug_key
    assert after.instance_secret != before.instance_secret and HEX64.fullmatch(after.instance_secret)


@pytest.mark.parametrize('prepare, state', [
    (lambda db: None, IdentityState.MISSING),
    (lambda db: db.clear_setting(ident.SLUG_KEY_KEY), IdentityState.PARTIAL),
])
def test_rotate_refuses_an_unusable_identity(db, prepare, state):
    if state is IdentityState.PARTIAL:
        ident.ensure_identity(db)
    prepare(db)
    with pytest.raises(ident.IdentityStateError) as exc:
        ident.rotate_secret(db)
    assert exc.value.state is state


def test_reset_changes_all_three(db):
    before = _values(ident.ensure_identity(db))
    after = _values(ident.reset_identity(db))
    assert not set(before) & set(after) and len(set(after)) == 3


def test_reset_replaces_a_partial_set(db):
    ident.ensure_identity(db)
    db.clear_setting(ident.ROUTE_TOKEN_KEY)
    assert ident.reset_identity(db).state is IdentityState.OK


def test_writes_roll_back_together(db, monkeypatch):
    calls = []
    real = db.set_secret

    def flaky(key, value):
        calls.append(key)
        if len(calls) == 2:
            raise RuntimeError('boom')
        real(key, value)

    monkeypatch.setattr(db, 'set_secret', flaky)
    with pytest.raises(RuntimeError):
        ident.ensure_identity(db)
    assert ident.load_identity(db).state is IdentityState.MISSING


def test_encryption_not_set_up_is_a_distinct_error(db, monkeypatch):
    monkeypatch.setattr(ident, 'crypto_available', lambda: False)
    for call in (ident.ensure_identity, ident.reset_identity, ident.rotate_secret):
        with pytest.raises(ident.CryptoUnavailableError):
            call(db)
    assert ident.load_identity(db).state is IdentityState.MISSING
