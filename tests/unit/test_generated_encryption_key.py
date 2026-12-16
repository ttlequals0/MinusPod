"""Generated encryption key: when it is created, who wins, and that it fails closed."""
import os
import stat
import threading

import pytest

import secrets_crypto


@pytest.fixture(autouse=True)
def _data_dir(tmp_path, monkeypatch):
    monkeypatch.setenv('DATA_DIR', str(tmp_path))
    monkeypatch.delenv('MINUSPOD_MASTER_PASSPHRASE', raising=False)
    secrets_crypto.reset_cache()
    yield
    secrets_crypto.reset_cache()


def test_fresh_install_creates_a_private_key_file(temp_db):
    assert secrets_crypto.passphrase_source() == 'none'
    assert secrets_crypto.ensure_generated_key(temp_db) is True
    path = secrets_crypto.key_file_path()
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert len(path.read_text().strip()) >= 43
    assert secrets_crypto.passphrase_source() == 'generated'
    assert secrets_crypto.is_available()


def test_generated_key_roundtrips_and_is_reused_on_the_next_boot(temp_db):
    secrets_crypto.ensure_generated_key(temp_db)
    envelope = secrets_crypto.encrypt(temp_db, 'sk-secret')
    first = secrets_crypto.key_file_path().read_text()
    secrets_crypto.reset_cache()
    assert secrets_crypto.ensure_generated_key(temp_db) is True
    assert secrets_crypto.key_file_path().read_text() == first
    assert secrets_crypto.decrypt(temp_db, envelope) == 'sk-secret'


@pytest.mark.parametrize('blocker', ['env', 'password', 'plaintext secret', 'ciphertext secret'])
def test_blockers_prevent_creation(temp_db, monkeypatch, blocker):
    if blocker == 'env':
        monkeypatch.setenv('MINUSPOD_MASTER_PASSPHRASE', 'from-env')
    elif blocker == 'password':
        temp_db.set_setting('app_password', 'hash')
    else:
        temp_db.set_setting('anthropic_api_key', 'sk-plaintext' if 'plain' in blocker else 'enc:v1:AAAA:BBBB')
    assert secrets_crypto.ensure_generated_key(temp_db) is (blocker == 'env')
    assert not secrets_crypto.key_file_path().exists()


def test_existing_key_file_is_never_replaced(temp_db):
    secrets_crypto.key_file_path().write_text('kept-key\n')
    assert secrets_crypto.ensure_generated_key(temp_db) is True
    assert secrets_crypto.key_file_path().read_text() == 'kept-key\n'


def test_env_wins_over_the_key_file(temp_db, monkeypatch):
    secrets_crypto.ensure_generated_key(temp_db)
    monkeypatch.setenv('MINUSPOD_MASTER_PASSPHRASE', 'from-env')
    assert secrets_crypto.master_passphrase() == ('from-env', 'env')


def test_missing_key_file_with_ciphertext_fails_closed(temp_db):
    temp_db.set_setting('anthropic_api_key', 'enc:v1:AAAA:BBBB')
    assert secrets_crypto.ensure_generated_key(temp_db) is False
    assert not secrets_crypto.is_available()
    with pytest.raises(secrets_crypto.CryptoUnavailableError):
        secrets_crypto.decrypt(temp_db, 'enc:v1:AAAA:BBBB')


def test_rotation_is_refused_for_a_generated_key(temp_db):
    secrets_crypto.ensure_generated_key(temp_db)
    current = secrets_crypto.master_passphrase()[0]
    with pytest.raises(secrets_crypto.CryptoUnavailableError):
        secrets_crypto.rotate(temp_db, current, 'new-passphrase')


def test_unwritable_data_dir_leaves_provider_keys_unencrypted(temp_db, monkeypatch):
    monkeypatch.setattr(secrets_crypto.os, 'replace', lambda *a, **k: (_ for _ in ()).throw(OSError('ro')))
    assert secrets_crypto.ensure_generated_key(temp_db) is False
    assert not secrets_crypto.is_available()
    assert not secrets_crypto.key_file_path().exists()
    assert not [p for p in os.listdir(secrets_crypto.key_file_path().parent) if p.endswith('.tmp')]


def test_racing_workers_agree_on_one_key(temp_db):
    results = []

    def worker():
        secrets_crypto.ensure_generated_key(temp_db)
        results.append(secrets_crypto.key_file_path().read_text())

    threads = [threading.Thread(target=worker) for _ in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(results) == 6 and len(set(results)) == 1


def test_a_missing_key_file_is_cached_briefly_then_noticed(temp_db, monkeypatch):
    assert secrets_crypto.passphrase_source() == 'none'
    secrets_crypto.key_file_path().write_text('late-key\n')
    assert secrets_crypto.passphrase_source() == 'none'
    clock = [secrets_crypto.time.monotonic()]
    monkeypatch.setattr(secrets_crypto.time, 'monotonic', lambda: clock[0] + secrets_crypto._MISS_TTL_SECONDS + 1)
    assert secrets_crypto.master_passphrase() == ('late-key', 'generated')


def test_ensure_sees_a_key_another_worker_created_past_a_cached_miss(temp_db):
    assert secrets_crypto.passphrase_source() == 'none'
    secrets_crypto.key_file_path().write_text('other-worker-key\n')
    assert secrets_crypto.ensure_generated_key(temp_db) is True
    assert secrets_crypto.key_file_path().read_text() == 'other-worker-key\n'
