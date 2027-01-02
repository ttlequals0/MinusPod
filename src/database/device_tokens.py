"""Per-device client tokens and device feed keys. Only SHA-256 hashes are stored."""

import hashlib
import logging
import re
import secrets
from datetime import timedelta

from database.client_settings import client_limit
from database.feed_subscribers import parse_subscriber_token
from secrets_crypto import CryptoUnavailableError, decrypt, encrypt
from utils.time import ISO_FORMAT, parse_iso_utc, utc_now, utc_now_iso

logger = logging.getLogger(__name__)

TOKEN_PREFIX = 'mpd_'
TOKEN_PATTERN = re.compile(r'mpd_[A-Za-z0-9_-]{43}')
LAST_SEEN_REFRESH_SECONDS = 300
PAIRED_VIA = ('web', 'device')
_undecryptable_warned = False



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


def _device_dict(row) -> dict:
    return {
        'id': row['id'], 'profile_id': row['profile_id'], 'device_id': row['device_id'],
        'device_name': row['device_name'], 'app_id': row['app_id'], 'app_version': row['app_version'],
        'token_prefix': row['token_prefix'], 'paired_via': row['paired_via'],
        'paired_by_device_id': row['paired_by_device_id'],
        'created_at': row['created_at'], 'last_seen_at': row['last_seen_at'],
        'paired_by_device_name': row['paired_by_device_name'],
    }


# Columns of every device read (table aliased d); the last is the name of the device that paired it.
_DEVICE_COLUMNS = """d.id, d.profile_id, d.device_id, d.device_name, d.app_id, d.app_version, d.token_prefix,
                     d.paired_via, d.paired_by_device_id, d.created_at, d.last_seen_at,
                     (SELECT pb.device_name FROM device_tokens pb
                      WHERE pb.profile_id = d.profile_id AND pb.device_id = d.paired_by_device_id
                      ORDER BY pb.id DESC LIMIT 1) AS paired_by_device_name"""


# What an authenticated request needs besides the device: its sealed feed key and its profile (table aliased p).
_AUTH_COLUMNS = """d.feed_key_id, d.feed_key_secret_enc, p.username AS profile_username,
                   p.display_name AS profile_display_name, p.created_at AS profile_created_at"""


def _active_device(row) -> dict:
    """The device dict of an authenticated read, with its profile under 'profile' and its sealed feed key."""
    profile = {'id': row['profile_id'], 'username': row['profile_username'],
               'display_name': row['profile_display_name'], 'created_at': row['profile_created_at']}
    return {**_device_dict(row), 'profile': profile, 'sealed_feed_key': (row['feed_key_id'], row['feed_key_secret_enc'])}


class DeviceTokenMixin:
    def _issue_in(self, conn, profile_id: int, device_id: str, device_name: str, app_id: str, *,
                  paired_via: str, paired_by_device_id: str | None, app_version: str | None) -> dict:
        """Issue a token and feed key in the caller's write transaction, replacing an active token of the device."""
        if paired_via not in PAIRED_VIA:
            raise ValueError('paired_via must be web or device')
        token = TOKEN_PREFIX + secrets.token_urlsafe(32)
        prefix = token[len(TOKEN_PREFIX):len(TOKEN_PREFIX) + 8]
        feed_key_id = secrets.token_hex(8)
        feed_secret = secrets.token_hex(32)
        now = utc_now_iso()
        limit = client_limit(self, 'devicesPerProfile')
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
                feed_key_id, feed_key_hash, feed_key_secret_enc, paired_via, paired_by_device_id, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (profile_id, device_id, device_name, app_id, app_version, hash_device_token(token), prefix,
             feed_key_id, hashlib.sha256(feed_secret.encode('ascii')).hexdigest(), self._seal_feed_secret(feed_secret),
             paired_via, paired_by_device_id, now))
        row = conn.execute(f"SELECT {_DEVICE_COLUMNS} FROM device_tokens d WHERE d.id = ?",  # noqa: S608
                           (cursor.lastrowid,)).fetchone()
        return {**_device_dict(row), 'token': token, 'feed_key': f'{feed_key_id}.{feed_secret}'}

    def _seal_feed_secret(self, secret: str) -> str | None:
        """The secret encrypted for storage, or None when the server has no encryption key (links then carry no key)."""
        try:
            return encrypt(self, secret)
        except CryptoUnavailableError:
            return None

    def device_feed_key(self, row_id: int) -> str | None:
        """`id.secret` of an active device, or None when none is stored or it cannot be decrypted."""
        row = self.get_connection().execute(
            "SELECT feed_key_id, feed_key_secret_enc FROM device_tokens WHERE id = ? AND revoked_at IS NULL",
            (row_id,)).fetchone()
        return self.open_feed_key(row['feed_key_id'], row['feed_key_secret_enc']) if row else None

    def open_feed_key(self, key_id: str, sealed: str | None) -> str | None:
        """`id.secret` from a stored device key id and its encrypted secret, or None when it cannot be opened."""
        global _undecryptable_warned
        if not sealed:
            return None
        try:
            return f"{key_id}.{decrypt(self, sealed)}"
        except Exception:
            if not _undecryptable_warned:
                _undecryptable_warned = True
                logger.warning("Device feed keys cannot be decrypted; client links carry no key")
            return None

    def verify_device_token(self, token: str) -> dict | None:
        """The active device the token belongs to, with its profile under 'profile', else None. Stamps last seen at most every 5 minutes."""
        if not isinstance(token, str) or not TOKEN_PATTERN.fullmatch(token):
            return None
        row = self.get_connection().execute(
            f"""SELECT {_DEVICE_COLUMNS}, {_AUTH_COLUMNS}
                FROM device_tokens d JOIN profiles p ON p.id = d.profile_id
                WHERE d.token_hash = ? AND d.revoked_at IS NULL""",  # noqa: S608
            (hash_device_token(token),)).fetchone()
        if row is None:
            return None
        self._stamp_device_seen(row['id'], row['last_seen_at'])
        return _active_device(row)

    def verify_device_feed_key(self, key: str) -> dict | None:
        """The active device a feed key belongs to, with its profile under 'profile', else None. Stamps last seen at most every 5 minutes."""
        parsed = parse_subscriber_token(key)
        if parsed is None:
            return None
        key_id, secret = parsed
        row = self.get_connection().execute(
            f"""SELECT {_DEVICE_COLUMNS}, d.feed_key_hash, {_AUTH_COLUMNS}
                FROM device_tokens d JOIN profiles p ON p.id = d.profile_id
                WHERE d.feed_key_id = ? AND d.revoked_at IS NULL""",  # noqa: S608
            (key_id,)).fetchone()
        supplied = hashlib.sha256(secret.encode('ascii')).hexdigest()
        if row is None or not secrets.compare_digest(supplied, row['feed_key_hash']):
            return None
        self._stamp_device_seen(row['id'], row['last_seen_at'])
        return _active_device(row)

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
            f"""SELECT {_DEVICE_COLUMNS} FROM device_tokens d
                WHERE d.profile_id = ? AND d.revoked_at IS NULL
                ORDER BY d.created_at, d.id""", (profile_id,)).fetchall()  # noqa: S608
        return [_device_dict(r) for r in rows]

    def active_device_count(self, profile_id: int) -> int:
        return self.get_connection().execute(
            "SELECT COUNT(*) FROM device_tokens WHERE profile_id = ? AND revoked_at IS NULL",
            (profile_id,)).fetchone()[0]

    def revoke_device(self, profile_id: int, device_id: str, *, with_paired: bool = False) -> dict | None:
        """Revoke a device, void its pairing codes, and optionally the devices it paired; None when no active device matches."""
        now = utc_now_iso()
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
            self._void_created_by(conn, profile_id, targets, now)
            marks = ','.join('?' * len(descendants))
            remaining = conn.execute(
                f"""SELECT {_DEVICE_COLUMNS} FROM device_tokens d
                    WHERE d.profile_id = ? AND d.revoked_at IS NULL AND d.device_id IN ({marks})
                    ORDER BY d.created_at, d.id""", (profile_id, *descendants)).fetchall() if descendants else []  # noqa: S608
        return {'removed': removed, 'paired_devices': [_device_dict(r) for r in remaining]}

    def revoke_all_devices(self, profile_id: int) -> int:
        """Revoke every active device of a profile and void its live pairing codes; returns the device count."""
        now = utc_now_iso()
        with self.transaction(immediate=True) as conn:
            conn.execute(
                "UPDATE pairing_codes SET voided_at = ? WHERE profile_id = ? AND used_at IS NULL AND voided_at IS NULL",
                (now, profile_id))
            return conn.execute(
                "UPDATE device_tokens SET revoked_at = ? WHERE profile_id = ? AND revoked_at IS NULL",
                (now, profile_id)).rowcount
