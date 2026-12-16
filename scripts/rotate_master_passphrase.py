#!/usr/bin/env python3
"""Rotate the master passphrase with all MinusPod workers stopped."""

from __future__ import annotations

import getpass
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))

from database import Database
from maintenance_lock import acquire_offline_lock, release_lock
from secrets_crypto import (
    SOURCE_GENERATED, decrypt, is_ciphertext, master_passphrase, reset_cache, retire_generated_key, rotate,
)


def main() -> int:
    old, source = master_passphrase()
    if source != SOURCE_GENERATED:
        old = getpass.getpass('Current master passphrase: ')
    new = getpass.getpass('New master passphrase: ')
    confirm = getpass.getpass('Confirm new master passphrase: ')
    if not old or not new or new != confirm:
        print('passphrases are empty or do not match', file=sys.stderr)
        return 2
    lock_fd = None
    try:
        lock_fd = acquire_offline_lock()
        os.environ['MINUSPOD_MASTER_PASSPHRASE'] = old
        db = Database()
        count = rotate(db, old, new)
        os.environ['MINUSPOD_MASTER_PASSPHRASE'] = new
        reset_cache()
        for info in db.get_all_settings().values():
            value = info.get('value') if isinstance(info, dict) else None
            if is_ciphertext(value):
                decrypt(db, value)
        # Only after every row decrypts under the new passphrase; renamed, never deleted.
        retired = retire_generated_key() if source == SOURCE_GENERATED else None
    except Exception:
        print('rotation failed; the database was left unchanged or must be restored from the pre-rotation backup', file=sys.stderr)
        return 1
    finally:
        if lock_fd is not None:
            release_lock(lock_fd)
    print(f'rotated {count} encrypted settings')
    print('Update MINUSPOD_MASTER_PASSPHRASE before starting MinusPod')
    if retired is not None:
        print(f'The generated key file was renamed to {retired.name}; keep it to read backups made before this rotation')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
