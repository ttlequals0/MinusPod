"""Client profiles: one per listener, each with its own devices."""

import re
import sqlite3

from database.client_settings import CLIENT_LIMITS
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


def _profile_dict(row) -> dict:
    result = {'id': row['id'], 'username': row['username'],
              'display_name': row['display_name'], 'created_at': row['created_at']}
    if 'device_count' in row.keys():
        result['device_count'] = row['device_count']
    return result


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
        limit = self.get_setting_int(*CLIENT_LIMITS['profiles'][:2])
        if conn.execute("SELECT COUNT(*) FROM profiles").fetchone()[0] >= limit:
            raise ProfileError('profile_limit', f'At most {limit} profiles are allowed')
        return conn.execute(
            "INSERT INTO profiles (username, display_name, created_at) VALUES (?, ?, ?)",
            (name, display, utc_now_iso())).lastrowid

    def list_profiles(self) -> list[dict]:
        rows = self.get_connection().execute(
            """SELECT p.id, p.username, p.display_name, p.created_at,
                      (SELECT COUNT(*) FROM device_tokens d
                       WHERE d.profile_id = p.id AND d.revoked_at IS NULL) AS device_count
               FROM profiles p ORDER BY p.id""").fetchall()
        return [_profile_dict(r) for r in rows]

    def get_profile(self, profile_id: int) -> dict | None:
        row = self.get_connection().execute(
            "SELECT id, username, display_name, created_at FROM profiles WHERE id = ?",
            (profile_id,)).fetchone()
        return _profile_dict(row) if row else None

    def get_profile_by_username(self, username: str) -> dict | None:
        row = self.get_connection().execute(
            "SELECT id, username, display_name, created_at FROM profiles WHERE username = ?",
            (username,)).fetchone()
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
            # Explicit so the cascade never depends on the connection's foreign_keys pragma
            # Items and statistics first so their totals triggers run while the profile still exists.
            for table in ('listening_items', 'listening_statistics', 'listening_totals', 'listening_progress',
                          'listening_up_next', 'listening_up_next_state'):
                conn.execute(f"DELETE FROM {table} WHERE profile_id = ?", (profile_id,))  # noqa: S608
            conn.execute("DELETE FROM pairing_codes WHERE profile_id = ?", (profile_id,))
            conn.execute("DELETE FROM device_tokens WHERE profile_id = ?", (profile_id,))
            conn.execute("DELETE FROM profiles WHERE id = ?", (profile_id,))
        return True

    def first_profile_id(self, conn=None) -> int:
        """The lowest profile id, the owner of data that predates profiles."""
        row = (conn or self.get_connection()).execute("SELECT MIN(id) FROM profiles").fetchone()
        if row[0] is None:
            raise ProfileError('no_profile', 'There is no profile')
        return row[0]

    def profile_count(self) -> int:
        return self.get_connection().execute("SELECT COUNT(*) FROM profiles").fetchone()[0]
