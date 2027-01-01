"""Per-device client tokens and device feed keys. Only SHA-256 hashes are stored."""

import hashlib
import logging
import re
import secrets
from datetime import timedelta

from database.client_settings import CLIENT_LIMITS
from database.feed_subscribers import parse_subscriber_token
from utils.time import ISO_FORMAT, parse_iso_utc, utc_now

logger = logging.getLogger(__name__)

TOKEN_PREFIX = 'mpd_'
TOKEN_PATTERN = re.compile(r'mpd_[A-Za-z0-9_-]{43}')
LAST_SEEN_REFRESH_SECONDS = 300
PAIRED_VIA = ('web', 'device')



def _paired_descendants(conn, profile_id: int, device_id: str) -> set[str]:
    """Device IDs paired by a device, directly or through others; revoked rows are walked too, and cycles end."""
    seen = {device_id}
    frontier = [device_id]
    while frontier:
        marks = ','.join('?' * len(frontier))
        children = [r['device_id'] for r in conn.execute(
            f"""SELECT device_id FROM device_tokens
                WHERE profile_id = ? AND paired_by_device_id IN ({marks})""",  # noqa: S608
            (profile_id, *frontier)).fetchall()]
        frontier = [d for d in dict.fromkeys(children) if d not in seen]
        seen.update(frontier)
    return seen - {device_id}


class DeviceTokenError(ValueError):
    """Issue refused; `code` is device_limit, profile_not_found or device_not_active."""

    def __init__(self, code: str, message: str | None = None):
        super().__init__(message or code)
        self.code = code


def hash_device_token(token: str) -> str:
    return hashlib.sha256(token.encode('utf-8')).hexdigest()


def _now_iso() -> str:
    return utc_now().strftime(ISO_FORMAT)


def _device_dict(row) -> dict:
    return {
        'id': row['id'], 'profile_id': row['profile_id'], 'device_id': row['device_id'],
        'device_name': row['device_name'], 'app_id': row['app_id'], 'app_version': row['app_version'],
        'token_prefix': row['token_prefix'], 'paired_via': row['paired_via'],
        'paired_by_device_id': row['paired_by_device_id'],
        'created_at': row['created_at'], 'last_seen_at': row['last_seen_at'],
    }


_DEVICE_COLUMNS = """id, profile_id, device_id, device_name, app_id, app_version, token_prefix, paired_via,
                     paired_by_device_id, created_at, last_seen_at"""


class DeviceTokenMixin:
    def issue_device_token(self, profile_id: int, device_id: str, device_name: str, app_id: str, *,
                           paired_via: str, paired_by_device_id: str | None = None,
                           app_version: str | None = None) -> dict:
        """Issue a token and feed key; the plaintexts are in the result and nowhere else.

        An active token for the same profile and device is replaced.
        """
        with self.transaction(immediate=True) as conn:
            return self._issue_in(conn, profile_id, device_id, device_name, app_id,
                                  paired_via=paired_via, paired_by_device_id=paired_by_device_id,
                                  app_version=app_version)

    def _issue_in(self, conn, profile_id: int, device_id: str, device_name: str, app_id: str, *,
                  paired_via: str, paired_by_device_id: str | None, app_version: str | None) -> dict:
        """issue_device_token inside the caller's open write transaction."""
        if paired_via not in PAIRED_VIA:
            raise ValueError('paired_via must be web or device')
        token = TOKEN_PREFIX + secrets.token_urlsafe(32)
        prefix = token[len(TOKEN_PREFIX):len(TOKEN_PREFIX) + 8]
        feed_key_id = secrets.token_hex(8)
        feed_secret = secrets.token_hex(32)
        now = _now_iso()
        limit = self.get_setting_int(*CLIENT_LIMITS['devicesPerProfile'][:2])
        if conn.execute("SELECT 1 FROM profiles WHERE id = ?", (profile_id,)).fetchone() is None:
            raise DeviceTokenError('profile_not_found', 'Profile not found')
        conn.execute(
            """UPDATE device_tokens SET revoked_at = ?
               WHERE profile_id = ? AND device_id = ? AND revoked_at IS NULL""",
            (now, profile_id, device_id))
        active = conn.execute(
            "SELECT COUNT(*) FROM device_tokens WHERE profile_id = ? AND revoked_at IS NULL",
            (profile_id,)).fetchone()[0]
        if active >= limit:
            raise DeviceTokenError('device_limit', f'At most {limit} devices are allowed per profile')
        cursor = conn.execute(
            """INSERT INTO device_tokens
               (profile_id, device_id, device_name, app_id, app_version, token_hash, token_prefix,
                feed_key_id, feed_key_hash, paired_via, paired_by_device_id, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (profile_id, device_id, device_name, app_id, app_version, hash_device_token(token), prefix,
             feed_key_id, hashlib.sha256(feed_secret.encode('ascii')).hexdigest(),
             paired_via, paired_by_device_id, now))
        return {'id': cursor.lastrowid, 'profile_id': profile_id, 'device_id': device_id,
                'device_name': device_name, 'app_id': app_id, 'app_version': app_version,
                'token_prefix': prefix, 'paired_via': paired_via,
                'paired_by_device_id': paired_by_device_id,
                'created_at': now, 'last_seen_at': None,
                'token': token, 'feed_key': f'{feed_key_id}.{feed_secret}'}

    def verify_device_token(self, token: str) -> dict | None:
        """The active device the token belongs to, else None. Stamps last seen at most every 5 minutes."""
        if not isinstance(token, str) or not TOKEN_PATTERN.fullmatch(token):
            return None
        row = self.get_connection().execute(
            f"SELECT {_DEVICE_COLUMNS} FROM device_tokens WHERE token_hash = ? AND revoked_at IS NULL",  # noqa: S608
            (hash_device_token(token),)).fetchone()
        if row is None:
            return None
        self._stamp_device_seen(row['id'], row['last_seen_at'])
        return _device_dict(row)

    def verify_device_feed_key(self, key: str) -> dict | None:
        """The active device a feed key belongs to, else None."""
        parsed = parse_subscriber_token(key)
        if parsed is None:
            return None
        key_id, secret = parsed
        row = self.get_connection().execute(
            f"SELECT {_DEVICE_COLUMNS}, feed_key_hash FROM device_tokens "  # noqa: S608
            "WHERE feed_key_id = ? AND revoked_at IS NULL", (key_id,)).fetchone()
        supplied = hashlib.sha256(secret.encode('ascii')).hexdigest()
        if row is None or not secrets.compare_digest(supplied, row['feed_key_hash']):
            return None
        return _device_dict(row)

    def _stamp_device_seen(self, row_id: int, last_seen_at: str | None) -> None:
        now = utc_now()
        last = parse_iso_utc(last_seen_at)
        if last is not None and (now - last).total_seconds() < LAST_SEEN_REFRESH_SECONDS:
            return
        stamp = now.strftime(ISO_FORMAT)
        cutoff = (now - timedelta(seconds=LAST_SEEN_REFRESH_SECONDS)).strftime(ISO_FORMAT)
        try:
            with self.transaction(immediate=True) as conn:
                conn.execute(
                    """UPDATE device_tokens SET last_seen_at = ?
                       WHERE id = ? AND (last_seen_at IS NULL OR last_seen_at <= ?)""",
                    (stamp, row_id, cutoff))
        except Exception as exc:
            logger.warning("Device last-seen stamp failed: %s", type(exc).__name__)

    def list_devices(self, profile_id: int) -> list[dict]:
        """Active devices of a profile, oldest first, each with the name of the device that paired it."""
        rows = self.get_connection().execute(
            f"""SELECT {_DEVICE_COLUMNS},
                       (SELECT p.device_name FROM device_tokens p
                        WHERE p.profile_id = device_tokens.profile_id
                          AND p.device_id = device_tokens.paired_by_device_id
                        ORDER BY p.id DESC LIMIT 1) AS paired_by_device_name
                FROM device_tokens WHERE profile_id = ? AND revoked_at IS NULL
                ORDER BY created_at, id""", (profile_id,)).fetchall()  # noqa: S608
        return [{**_device_dict(r), 'paired_by_device_name': r['paired_by_device_name']} for r in rows]

    def revoke_device(self, profile_id: int, device_id: str, *, with_paired: bool = False) -> dict | None:
        """Revoke a device, void the pairing code it made, and optionally the devices it paired.

        removed counts every device revoked, the target included. paired_devices lists
        every still-active device it paired, directly or through another device. None when no active device matches.
        """
        now = _now_iso()
        with self.transaction(immediate=True) as conn:
            if conn.execute(
                    "SELECT 1 FROM device_tokens WHERE profile_id = ? AND device_id = ? AND revoked_at IS NULL",
                    (profile_id, device_id)).fetchone() is None:
                return None
            descendants = _paired_descendants(conn, profile_id, device_id)
            targets = {device_id, *descendants} if with_paired else {device_id}
            marks = ','.join('?' * len(targets))
            removed = conn.execute(
                f"""UPDATE device_tokens SET revoked_at = ?
                    WHERE profile_id = ? AND revoked_at IS NULL AND device_id IN ({marks})""",  # noqa: S608
                (now, profile_id, *targets)).rowcount
            conn.execute(
                f"""UPDATE pairing_codes SET voided_at = ?
                    WHERE profile_id = ? AND used_at IS NULL AND voided_at IS NULL
                      AND created_by_device_id IN ({marks})""",  # noqa: S608
                (now, profile_id, *targets))
            marks = ','.join('?' * len(descendants))
            remaining = conn.execute(
                f"""SELECT {_DEVICE_COLUMNS} FROM device_tokens
                    WHERE profile_id = ? AND revoked_at IS NULL AND device_id IN ({marks})
                    ORDER BY created_at, id""", (profile_id, *descendants)).fetchall() if descendants else []  # noqa: S608
        return {'removed': removed, 'paired_devices': [_device_dict(r) for r in remaining]}

    def revoke_all_devices(self, profile_id: int) -> int:
        """Revoke every active device of a profile and void its live pairing codes; returns the device count."""
        now = _now_iso()
        with self.transaction(immediate=True) as conn:
            conn.execute(
                "UPDATE pairing_codes SET voided_at = ? WHERE profile_id = ? AND used_at IS NULL AND voided_at IS NULL",
                (now, profile_id))
            return conn.execute(
                "UPDATE device_tokens SET revoked_at = ? WHERE profile_id = ? AND revoked_at IS NULL",
                (now, profile_id)).rowcount
