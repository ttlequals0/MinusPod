"""Short-lived pairing codes that let a new device claim a device token."""

import hashlib
import hmac
import secrets
from datetime import timedelta

from utils.time import ISO_FORMAT, utc_now

DEFAULT_CODE_MINUTES = 10
DEFAULT_MAX_ATTEMPTS = 5
FINISHED_RETENTION_HOURS = 24


def _now() -> str:
    return utc_now().strftime(ISO_FORMAT)


def _digest(*parts: str) -> str:
    return hashlib.sha256(''.join(parts).encode('utf-8')).hexdigest()


class PairingCodeMixin:
    def create_pairing_code(self, profile_id: int, *, created_by_device_id: str | None = None) -> dict:
        """Create a code for a profile and void its previous live one; the PIN and QR token are returned once."""
        pin = f'{secrets.randbelow(10 ** 6):06d}'
        salt = secrets.token_hex(16)
        qr_token = secrets.token_urlsafe(32)
        now = utc_now()
        minutes = self.get_setting_int('client_pairing_code_minutes', DEFAULT_CODE_MINUTES)
        expires_at = (now + timedelta(minutes=minutes)).strftime(ISO_FORMAT)
        created_at = now.strftime(ISO_FORMAT)
        with self.transaction(immediate=True) as conn:
            conn.execute(
                "UPDATE pairing_codes SET voided_at = ? WHERE profile_id = ? AND used_at IS NULL AND voided_at IS NULL",
                (created_at, profile_id))
            conn.execute(
                """INSERT INTO pairing_codes
                   (profile_id, pin_salt, pin_hash, qr_token_hash, created_by_device_id, created_at, expires_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (profile_id, salt, _digest(salt, pin), _digest(qr_token), created_by_device_id,
                 created_at, expires_at))
        self.purge_finished_pairing_codes()
        return {'pin': pin, 'qr_token': qr_token, 'expires_at': expires_at}

    def claim_pairing_code(self, *, username: str | None = None, pin: str | None = None,
                           qr_token: str | None = None) -> tuple[str, dict | None]:
        """Redeem a code by username and PIN, or by QR token.

        Returns ('ok', {profile_id, created_by_device_id}) and marks the code used, else
        ('pairing_failed' | 'code_expired' | 'code_void', None). A wrong PIN counts against the
        code, and the attempt that reaches the limit voids it.
        """
        max_attempts = self.get_setting_int('client_pairing_max_attempts', DEFAULT_MAX_ATTEMPTS)
        now = _now()
        with self.transaction(immediate=True) as conn:
            if qr_token:
                row = conn.execute(
                    "SELECT * FROM pairing_codes WHERE qr_token_hash = ? AND used_at IS NULL",
                    (_digest(qr_token),)).fetchone()
            elif username and pin:
                row = conn.execute(
                    """SELECT c.* FROM pairing_codes c JOIN profiles p ON p.id = c.profile_id
                       WHERE p.username = ? ORDER BY c.id DESC LIMIT 1""",
                    (username,)).fetchone()
            else:
                row = None
            if row is None or row['used_at'] is not None:
                return 'pairing_failed', None
            if row['voided_at'] is not None:
                return 'code_void', None
            if row['expires_at'] <= now:
                return 'code_expired', None
            if not qr_token:
                if not hmac.compare_digest(_digest(row['pin_salt'], str(pin)), row['pin_hash']):
                    attempts = row['failed_attempts'] + 1
                    conn.execute(
                        "UPDATE pairing_codes SET failed_attempts = ?, voided_at = ? WHERE id = ?",
                        (attempts, now if attempts >= max_attempts else None, row['id']))
                    return 'pairing_failed', None
            conn.execute("UPDATE pairing_codes SET used_at = ? WHERE id = ?", (now, row['id']))
            return 'ok', {'profile_id': row['profile_id'], 'created_by_device_id': row['created_by_device_id']}

    def void_pairing_codes_created_by(self, profile_id: int, device_id: str) -> int:
        with self.transaction(immediate=True) as conn:
            return conn.execute(
                """UPDATE pairing_codes SET voided_at = ?
                   WHERE profile_id = ? AND created_by_device_id = ? AND used_at IS NULL AND voided_at IS NULL""",
                (_now(), profile_id, device_id)).rowcount

    def purge_finished_pairing_codes(self, older_than_hours: int = FINISHED_RETENTION_HOURS) -> int:
        """Delete codes that were used, voided or expired more than older_than_hours ago."""
        cutoff = (utc_now() - timedelta(hours=older_than_hours)).strftime(ISO_FORMAT)
        with self.transaction(immediate=True) as conn:
            return conn.execute(
                "DELETE FROM pairing_codes WHERE COALESCE(used_at, voided_at, expires_at) < ?",
                (cutoff,)).rowcount

    def pairing_available(self) -> bool:
        return self.get_connection().execute("SELECT 1 FROM profiles LIMIT 1").fetchone() is not None
