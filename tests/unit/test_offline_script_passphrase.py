"""Offline restore, decrypt and rotate scripts resolve the passphrase like the app: env, else the key file."""
import sqlite3
import sys

import pytest

import secrets_crypto
from scripts import decrypt_backup, restore_backup, rotate_master_passphrase
from secrets_crypto import encrypt_backup_file

KEY = 'generated-key-value'


@pytest.fixture
def data_dir(tmp_path, monkeypatch):
    monkeypatch.setenv('DATA_DIR', str(tmp_path / 'data'))
    monkeypatch.delenv('MINUSPOD_MASTER_PASSPHRASE', raising=False)
    (tmp_path / 'data').mkdir()
    secrets_crypto.reset_cache()
    yield tmp_path
    secrets_crypto.reset_cache()


@pytest.fixture
def encrypted_backup(data_dir):
    source = data_dir / 'source.db'
    conn = sqlite3.connect(source)
    conn.execute('CREATE TABLE example (value TEXT)')
    conn.execute("INSERT INTO example VALUES ('kept')")
    conn.commit()
    conn.close()
    encrypted = data_dir / 'backup.db.enc'
    encrypt_backup_file(source, encrypted, KEY)
    return encrypted


@pytest.fixture(autouse=True)
def _no_lock(monkeypatch):
    monkeypatch.setattr(restore_backup, 'acquire_offline_lock', lambda *a, **k: None)
    monkeypatch.setattr(rotate_master_passphrase, 'acquire_offline_lock', lambda *a, **k: None)


def _run_restore(monkeypatch, src, dst):
    monkeypatch.setattr(sys, 'argv', ['restore_backup.py', str(src), str(dst)])
    return restore_backup.main()


def test_restore_uses_the_generated_key_file(data_dir, encrypted_backup, monkeypatch):
    secrets_crypto.key_file_path().write_text(KEY + '\n')
    assert _run_restore(monkeypatch, encrypted_backup, data_dir / 'out.db') == 0
    assert sqlite3.connect(data_dir / 'out.db').execute('SELECT value FROM example').fetchone()[0] == 'kept'


def test_restore_env_wins_over_a_different_key_file(data_dir, encrypted_backup, monkeypatch):
    secrets_crypto.key_file_path().write_text('fresh-install-key\n')
    monkeypatch.setenv('MINUSPOD_MASTER_PASSPHRASE', KEY)
    assert _run_restore(monkeypatch, encrypted_backup, data_dir / 'out.db') == 0


def test_restore_with_a_different_key_file_fails_without_publishing(data_dir, encrypted_backup, monkeypatch):
    secrets_crypto.key_file_path().write_text('fresh-install-key\n')
    assert _run_restore(monkeypatch, encrypted_backup, data_dir / 'out.db') == 1
    assert not (data_dir / 'out.db').exists()


def test_restore_raises_the_dedicated_error_without_a_passphrase(data_dir, encrypted_backup):
    with pytest.raises(secrets_crypto.NoPassphraseError):
        restore_backup.restore(encrypted_backup, data_dir / 'out.db', None)


def test_restore_without_any_passphrase_names_both_options(data_dir, encrypted_backup, monkeypatch, capsys):
    assert _run_restore(monkeypatch, encrypted_backup, data_dir / 'out.db') == 1
    err = capsys.readouterr().err
    assert 'MINUSPOD_MASTER_PASSPHRASE' in err and 'key file' in err


def test_decrypt_uses_the_generated_key_file(data_dir, encrypted_backup, monkeypatch):
    secrets_crypto.key_file_path().write_text(KEY + '\n')
    out = data_dir / 'plain.db'
    monkeypatch.setattr(sys, 'argv', ['decrypt_backup.py', str(encrypted_backup), str(out)])
    assert decrypt_backup.main() == 0
    assert out.read_bytes().startswith(b'SQLite format 3')


def test_decrypt_without_any_passphrase_names_both_options(data_dir, encrypted_backup, monkeypatch, capsys):
    monkeypatch.setattr(sys, 'argv', ['decrypt_backup.py', str(encrypted_backup), str(data_dir / 'plain.db')])
    assert decrypt_backup.main() == 3
    err = capsys.readouterr().err
    assert 'MINUSPOD_MASTER_PASSPHRASE' in err and 'key file' in err


def test_retire_renames_and_never_deletes(data_dir):
    path = secrets_crypto.key_file_path()
    path.write_text(KEY + '\n')
    retired = secrets_crypto.retire_generated_key()
    assert not path.exists() and retired.read_text() == KEY + '\n'
    assert secrets_crypto.passphrase_source() == 'none'
    assert secrets_crypto.retire_generated_key() is None


def _answers(monkeypatch, *values):
    queue = list(values)
    monkeypatch.setattr(rotate_master_passphrase.getpass, 'getpass', lambda prompt='': queue.pop(0))
    return queue


def test_rotation_from_a_generated_key_asks_only_for_the_new_passphrase(data_dir, temp_db, monkeypatch):
    monkeypatch.setattr(rotate_master_passphrase, 'Database', lambda: temp_db)
    assert secrets_crypto.ensure_generated_key(temp_db)
    temp_db.set_secret('anthropic_api_key', 'sk-secret')
    queue = _answers(monkeypatch, 'my-new-passphrase', 'my-new-passphrase')
    assert rotate_master_passphrase.main() == 0
    assert queue == []
    assert not secrets_crypto.key_file_path().exists()
    assert list(secrets_crypto.key_file_path().parent.glob('.encryption_key.retired-*'))
    monkeypatch.setenv('MINUSPOD_MASTER_PASSPHRASE', 'my-new-passphrase')
    secrets_crypto.reset_cache()
    assert temp_db.get_secret('anthropic_api_key') == 'sk-secret'


def test_failed_rotation_keeps_the_key_file(data_dir, temp_db, monkeypatch):
    monkeypatch.setattr(rotate_master_passphrase, 'Database', lambda: temp_db)
    assert secrets_crypto.ensure_generated_key(temp_db)
    monkeypatch.setattr(rotate_master_passphrase, 'rotate', lambda *a: (_ for _ in ()).throw(RuntimeError('boom')))
    _answers(monkeypatch, 'new-pass', 'new-pass')
    assert rotate_master_passphrase.main() == 1
    assert secrets_crypto.key_file_path().exists()


def test_rotation_with_an_env_passphrase_leaves_no_key_file_to_retire(data_dir, temp_db, monkeypatch):
    monkeypatch.setattr(rotate_master_passphrase, 'Database', lambda: temp_db)
    monkeypatch.setenv('MINUSPOD_MASTER_PASSPHRASE', 'old-pass')
    temp_db.set_secret('anthropic_api_key', 'sk-secret')
    queue = _answers(monkeypatch, 'old-pass', 'new-pass', 'new-pass')
    assert rotate_master_passphrase.main() == 0
    assert queue == []
