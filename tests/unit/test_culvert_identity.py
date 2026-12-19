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
    result = ident.load_identity(db)
    assert result.state is IdentityState.MISSING and result.identity is None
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


def _stored(db):
    return {key: db.get_secret(key) for key in (*ident.IDENTITY_KEYS, ident.PENDING_SECRET_KEY)}


def test_begin_stores_a_pending_secret_and_leaves_the_identity_alone(db):
    before = _values(ident.ensure_identity(db))
    candidate = ident.begin_rotation(db)
    result = ident.load_identity(db)
    assert result.state is IdentityState.OK and result.identity == before
    assert result.pending == candidate and result.pending_state is ident.PendingState.PRESENT
    assert HEX64.fullmatch(candidate) and candidate != before.instance_secret
    raw = db.get_setting(ident.PENDING_SECRET_KEY)
    assert candidate not in raw and secrets_crypto.is_ciphertext(raw)


def test_without_a_pending_value_the_identity_is_ok(db):
    _values(ident.ensure_identity(db))
    result = ident.load_identity(db)
    assert result.state is IdentityState.OK and result.pending is None
    assert result.pending_state is ident.PendingState.NONE


def test_commit_promotes_the_pending_secret_only(db):
    before = _values(ident.ensure_identity(db))
    candidate = ident.begin_rotation(db)
    ident.commit_rotation(db, candidate)
    result = ident.load_identity(db)
    assert result.identity == before._replace(instance_secret=candidate)
    assert result.pending_state is ident.PendingState.NONE and db.get_setting(ident.PENDING_SECRET_KEY) is None


def test_commit_twice_is_a_no_op(db):
    _values(ident.ensure_identity(db))
    candidate = ident.begin_rotation(db)
    ident.commit_rotation(db, candidate)
    ident.commit_rotation(db, candidate)
    assert _values(ident.load_identity(db)).instance_secret == candidate


def test_commit_refuses_a_secret_that_is_not_the_pending_one(db):
    before = _values(ident.ensure_identity(db))
    ident.begin_rotation(db)
    stored = _stored(db)
    with pytest.raises(ident.RotationMismatchError):
        ident.commit_rotation(db, 'e' * 64)
    assert _stored(db) == stored and _values(ident.load_identity(db)) == before


def test_abort_clears_only_the_pending_secret(db):
    before = _values(ident.ensure_identity(db))
    ident.begin_rotation(db)
    ident.abort_rotation(db)
    result = ident.load_identity(db)
    assert result.identity == before and result.pending_state is ident.PendingState.NONE
    ident.abort_rotation(db)


def test_a_second_begin_is_refused_and_keeps_the_first_candidate(db):
    _values(ident.ensure_identity(db))
    first = ident.begin_rotation(db)
    with pytest.raises(ident.RotationPendingError) as exc:
        ident.begin_rotation(db)
    assert exc.value.pending_state is ident.PendingState.PRESENT
    assert ident.load_identity(db).pending == first


def test_an_unreadable_pending_value_is_reported_and_never_replaced(db):
    before = _values(ident.ensure_identity(db))
    db.set_setting(ident.PENDING_SECRET_KEY, 'enc:v1:not-a-real-envelope', is_default=False)
    result = ident.load_identity(db)
    assert result.state is IdentityState.OK and result.identity == before
    assert result.pending is None and result.pending_state is ident.PendingState.UNREADABLE
    with pytest.raises(ident.RotationPendingError) as exc:
        ident.begin_rotation(db)
    assert exc.value.pending_state is ident.PendingState.UNREADABLE
    assert db.get_setting(ident.PENDING_SECRET_KEY) == 'enc:v1:not-a-real-envelope'


def test_a_malformed_plaintext_pending_value_is_unreadable(db):
    _values(ident.ensure_identity(db))
    db.set_secret(ident.PENDING_SECRET_KEY, 'not-hex')
    assert ident.load_identity(db).pending_state is ident.PendingState.UNREADABLE


@pytest.mark.parametrize('step', [
    lambda db: ident.begin_rotation(db),
    lambda db: ident.commit_rotation(db, 'e' * 64),
    lambda db: ident.abort_rotation(db),
])
@pytest.mark.parametrize('prepare, state', [
    (lambda db: None, IdentityState.MISSING),
    (lambda db: (ident.ensure_identity(db), db.clear_setting(ident.SLUG_KEY_KEY)), IdentityState.PARTIAL),
    (lambda db: (ident.ensure_identity(db), db.set_setting(ident.ROUTE_TOKEN_KEY, 'not-hex', is_default=False)),
     IdentityState.UNREADABLE),
])
def test_rotation_steps_refuse_an_unusable_identity(db, step, prepare, state):
    prepare(db)
    before = _stored(db)
    with pytest.raises(ident.IdentityStateError) as exc:
        step(db)
    assert exc.value.state is state and _stored(db) == before


def test_reset_drops_a_pending_secret(db):
    _values(ident.ensure_identity(db))
    ident.begin_rotation(db)
    ident.reset_identity(db)
    assert ident.load_identity(db).pending_state is ident.PendingState.NONE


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
    for call in (ident.ensure_identity, ident.reset_identity, ident.begin_rotation,
                 lambda db: ident.commit_rotation(db, 'e' * 64), ident.abort_rotation):
        with pytest.raises(ident.CryptoUnavailableError):
            call(db)
    assert ident.load_identity(db).state is IdentityState.MISSING
