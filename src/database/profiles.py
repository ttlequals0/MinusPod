"""Client profiles: one per listener, each with its own devices."""

import re
import sqlite3
import uuid

from database.client_settings import client_limit
from database.listening import LISTENING_TABLES, SEQ_KEY
from utils.time import utc_now_iso

USERNAME_PATTERN = re.compile(r'[a-z0-9._-]{5,32}')
MAX_DISPLAY_NAME_LENGTH = 64


class ProfileError(ValueError):
    """Profile change refused; `code` is one of invalid_username, username_taken, profile_limit, last_profile, no_profile."""

    def __init__(self, code: str, message: str | None = None):
        super().__init__(message or code)
        self.code = code


def validate_username(username) -> str:
    """Lowercased username, or ProfileError('invalid_username')."""
    cleaned = username.strip().lower() if isinstance(username, str) else ''
    if not USERNAME_PATTERN.fullmatch(cleaned):
        raise ProfileError(
            'invalid_username', 'Username must be 5 to 32 characters: a-z, 0-9, dot, underscore or hyphen')
    return cleaned


def _clean_display_name(display_name, fallback: str) -> str:
    cleaned = display_name.strip() if isinstance(display_name, str) else ''
    return cleaned[:MAX_DISPLAY_NAME_LENGTH] or fallback


_PROFILE_COLUMNS = "id, username, display_name, created_at"


def _profile_dict(row) -> dict:
    return {'id': row['id'], 'username': row['username'],
            'display_name': row['display_name'], 'created_at': row['created_at']}


class ProfileMixin:
    def create_profile(self, username: str, display_name: str) -> dict:
        try:
            with self.transaction(immediate=True) as conn:
                profile_id = self.insert_profile(conn, username, display_name)
        except sqlite3.IntegrityError:
            raise ProfileError('username_taken', 'That username is already in use') from None
        return self.get_profile(profile_id)

    def insert_profile(self, conn, username: str, display_name: str) -> int:
        """Insert a profile inside the caller's write transaction and return its id."""
        name = validate_username(username)
        display = _clean_display_name(display_name, name)
        limit = client_limit(self, 'profiles')
        if conn.execute("SELECT COUNT(*) FROM profiles").fetchone()[0] >= limit:
            raise ProfileError('profile_limit', f'At most {limit} profiles are allowed')
        return conn.execute(
            "INSERT INTO profiles (username, display_name, created_at) VALUES (?, ?, ?)",
            (name, display, utc_now_iso())).lastrowid

    def list_profiles(self) -> list[dict]:
        rows = self.get_connection().execute(
            f"""SELECT {_PROFILE_COLUMNS},
                       (SELECT COUNT(*) FROM device_tokens d
                        WHERE d.profile_id = profiles.id AND d.revoked_at IS NULL) AS device_count
                FROM profiles ORDER BY id""").fetchall()  # noqa: S608
        return [{**_profile_dict(r), 'device_count': r['device_count']} for r in rows]

    def get_profile(self, profile_id: int) -> dict | None:
        row = self.get_connection().execute(
            f"SELECT {_PROFILE_COLUMNS} FROM profiles WHERE id = ?",  # noqa: S608
            (profile_id,)).fetchone()
        return _profile_dict(row) if row else None

    def update_profile(self, profile_id: int, *, username: str | None = None,
                       display_name: str | None = None) -> dict | None:
        """Change the username and/or display name; None when the profile does not exist."""
        new_name = validate_username(username) if username is not None else None
        try:
            with self.transaction(immediate=True) as conn:
                row = conn.execute("SELECT username, display_name FROM profiles WHERE id = ?",
                                   (profile_id,)).fetchone()
                if row is None:
                    return None
                conn.execute(
                    "UPDATE profiles SET username = ?, display_name = ? WHERE id = ?",
                    (new_name or row['username'],
                     row['display_name'] if display_name is None
                     else _clean_display_name(display_name, new_name or row['username']),
                     profile_id))
        except sqlite3.IntegrityError:
            raise ProfileError('username_taken', 'That username is already in use') from None
        return self.get_profile(profile_id)

    def delete_profile(self, profile_id: int) -> bool:
        """Delete a profile with its devices, pairing codes and listening data; the last profile cannot be deleted."""
        with self.transaction(immediate=True) as conn:
            if conn.execute("SELECT 1 FROM profiles WHERE id = ?", (profile_id,)).fetchone() is None:
                return False
            if conn.execute("SELECT COUNT(*) FROM profiles").fetchone()[0] <= 1:
                raise ProfileError('last_profile', 'The last profile cannot be deleted')
            # Explicit, not the FK cascade; the totals triggers run while the profile exists.
            for table in LISTENING_TABLES:
                conn.execute(f"DELETE FROM {table} WHERE profile_id = ?", (profile_id,))  # noqa: S608
            conn.execute("DELETE FROM pairing_codes WHERE profile_id = ?", (profile_id,))
            conn.execute("DELETE FROM client_processing_requests WHERE profile_id = ?", (profile_id,))
            conn.execute("DELETE FROM device_tokens WHERE profile_id = ?", (profile_id,))
            conn.execute("DELETE FROM profiles WHERE id = ?", (profile_id,))
        self.listening_remove_archive(profile_id, 'the profile was deleted')
        return True

    def erase_profile_data(self, profile_id: int) -> bool:
        """Erase a profile's listening data, follows and change-feed events; the profile, devices and limit counters stay."""
        with self.transaction(immediate=True) as conn:
            if conn.execute("SELECT 1 FROM profiles WHERE id = ?", (profile_id,)).fetchone() is None:
                return False
            for table in (*LISTENING_TABLES, 'profile_follows', 'client_events'):
                conn.execute(f"DELETE FROM {table} WHERE profile_id = ?", (profile_id,))  # noqa: S608
            # No tombstones remain: a new library id and horizons above every cursor make each device resync from empty.
            horizon = self.add_setting_int(conn, SEQ_KEY)
            conn.execute(
                "UPDATE profiles SET listening_library_id = ?, listening_purged_seq = ?, listening_items_purged_seq = ? "
                "WHERE id = ?", (uuid.uuid4().hex, horizon, horizon, profile_id))
        self.listening_remove_archive(profile_id, 'an erase')
        return True

    def first_profile_id(self, conn=None) -> int:
        """The lowest profile id, the owner of data that predates profiles."""
        row = (conn or self.get_connection()).execute("SELECT MIN(id) FROM profiles").fetchone()
        if row[0] is None:
            raise ProfileError('no_profile', 'There is no profile')
        return row[0]
