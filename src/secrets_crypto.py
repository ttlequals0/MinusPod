"""Authenticated-encryption wrapper for provider API keys.

Secrets live in the ``settings`` table as ``enc:v1:<b64(nonce)>:<b64(ciphertext_with_tag)>``.
The DEK is derived once per process (PBKDF2-HMAC-SHA256) from ``MINUSPOD_MASTER_PASSPHRASE``
and a random 16-byte salt stored as ``provider_crypto_salt``. Locked when the passphrase is
unset: check ``is_available()`` or handle ``CryptoUnavailableError``.

The passphrase comes from env, else from a key file generated once on a fresh install.
"""
import base64
import datetime
import fcntl
import logging
import os
import secrets
import struct
import threading
import time
import uuid
from pathlib import Path

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

from utils.db_backup import snapshot_database
from utils.paths import resolve_data_dir
from utils.sources import SOURCE_ENV, SOURCE_NONE

logger = logging.getLogger(__name__)

ENVELOPE_PREFIX = "enc:v1:"
_SALT_KEY = "provider_crypto_salt"
_PBKDF2_ITERATIONS = 600_000
_KEY_LEN = 32
_SALT_LEN = 16
_NONCE_LEN = 12

# API key settings that can have a custom request header set; its setting is named after the key.
HEADER_KEY_SETTINGS = (
    "anthropic_api_key", "openai_api_key", "typesafe_api_key", "systemone_api_key",
    "openrouter_api_key", "ollama_api_key", "secondary_provider_api_key", "whisper_api_key",
    "failover_llm_api_key", "failover_whisper_api_key",
)
REQUEST_HEADER_SETTINGS = {
    key: key.removesuffix("_api_key") + "_request_headers" for key in HEADER_KEY_SETTINGS}

# Settings keys that must always be stored encrypted.
# ``flask_secret_key`` and webhook HMAC secrets are tracked separately
# (bootstrap ordering requires them to read before crypto is available).
SECRET_SETTING_KEYS = frozenset(
    {
        "anthropic_api_key",
        "openai_api_key",
        "typesafe_api_key",
        "systemone_api_key",
        "openrouter_api_key",
        "ollama_api_key",
        "secondary_provider_api_key",
        "whisper_api_key",
        "failover_llm_api_key",
        "failover_whisper_api_key",
        "podcast_index_api_key",
        "podcast_index_api_secret",
        "youtube_api_key",
        "youtube_sb_user_id",
        "youtube_sb_user_id_generated",
        "email_smtp_password",
        "community_instance_id",
        "culvert_route_token",
        "culvert_instance_secret",
        "culvert_slug_key",
        "culvert_pending_secret",
        "gpodder_password",
        "abs_api_key",
        "client_poke_access_tokens",
        *REQUEST_HEADER_SETTINGS.values(),
    }
)

PASSPHRASE_ENV = "MINUSPOD_MASTER_PASSPHRASE"
SOURCE_GENERATED = "generated"
KEY_FILE_NAME = ".encryption_key"
_KEY_LOCK_NAME = ".encryption_key.lock"
KEY_BACKUP_ACK_SETTING = "encryption_key_backup_acknowledged"

_lock = threading.Lock()
_dek_cache: bytes | None = None
# (path, key or None for a miss, monotonic expiry); a hit never expires, a miss does so another worker's key is seen.
_key_file_cache: tuple[Path, str | None, float] | None = None
_MISS_TTL_SECONDS = 2.0


class CryptoUnavailableError(RuntimeError):
    """Raised when provider encryption is requested but not configured."""


class NoPassphraseError(ValueError):
    """Neither MINUSPOD_MASTER_PASSPHRASE nor a generated key file supplies a passphrase."""


def key_file_path() -> Path:
    return resolve_data_dir() / KEY_FILE_NAME


def _read_key_file() -> str | None:
    """The generated passphrase, or None; misses are cached briefly so an unkeyed install does not stat per call."""
    global _key_file_cache
    path = key_file_path()
    cached = _key_file_cache
    if cached is not None and cached[0] == path and (cached[1] is not None or time.monotonic() < cached[2]):
        return cached[1]
    try:
        value = path.read_text(encoding="utf-8").strip() or None
    except OSError:
        value = None
    _key_file_cache = (path, value, time.monotonic() + _MISS_TTL_SECONDS)
    return value


def master_passphrase() -> tuple[str | None, str]:
    """The encryption passphrase and its source: env always wins over the generated key file."""
    env = os.environ.get(PASSPHRASE_ENV)
    if env:
        return env, SOURCE_ENV
    generated = _read_key_file()
    if generated:
        return generated, SOURCE_GENERATED
    return None, SOURCE_NONE


MISSING_KEY_HELP = (
    "no encryption passphrase: set MINUSPOD_MASTER_PASSPHRASE, or put the generated key in the "
    "key file in the data directory"
)


def retire_generated_key() -> Path | None:
    """Rename the key file aside, never deleting it; None when there is none to retire."""
    global _key_file_cache
    path = key_file_path()
    if not path.exists():
        return None
    retired = path.with_name(
        f"{KEY_FILE_NAME}.retired-{datetime.datetime.now(datetime.timezone.utc):%Y%m%dT%H%M%SZ}")
    os.replace(path, retired)
    _key_file_cache = None
    return retired


def passphrase_source() -> str:
    return master_passphrase()[1]


def is_available() -> bool:
    return master_passphrase()[0] is not None


def ensure_generated_key(db) -> bool:
    """Create the key file on a fresh install; skipped with env, a password, a stored secret or a key file."""
    if is_available():
        return True
    if db.get_setting("app_password") or count_stored_secrets(db):
        return False
    global _key_file_cache
    path = key_file_path()
    lock_fd = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        lock_fd = os.open(str(path.parent / _KEY_LOCK_NAME), os.O_CREAT | os.O_RDWR, 0o600)
        fcntl.flock(lock_fd, fcntl.LOCK_EX)
        # Re-check under the lock, past any cached miss: another worker may have won, or a secret was saved.
        _key_file_cache = None
        if is_available():
            return True
        if db.get_setting("app_password") or count_stored_secrets(db):
            return False
        tmp = path.with_name(f".{KEY_FILE_NAME}.{uuid.uuid4().hex}.tmp")
        try:
            fd = os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(secrets.token_urlsafe(32) + "\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp, path)
            _key_file_cache = None
        finally:
            tmp.unlink(missing_ok=True)
    except OSError:
        logger.warning("could not create the generated encryption key; provider keys stay unencrypted", exc_info=True)
        return False
    finally:
        if lock_fd is not None:
            os.close(lock_fd)
    logger.info("generated an encryption key for provider API keys in the data directory")
    return True


def is_ciphertext(value: str | None) -> bool:
    return bool(value) and value.startswith(ENVELOPE_PREFIX)


def _has_ciphertext_secrets(db) -> bool:
    """True if any provider-secret row or stored device feed key still holds enc:v1: ciphertext."""
    return (any(is_ciphertext(db.get_setting(key)) for key in SECRET_SETTING_KEYS)
            or bool(db.get_connection().execute(
                "SELECT 1 FROM device_tokens WHERE feed_key_secret_enc LIKE ? LIMIT 1",
                (ENVELOPE_PREFIX + '%',)).fetchone()))


def _load_or_create_salt(db) -> bytes:
    existing = db.get_setting(_SALT_KEY)
    replace_corrupt = False
    if existing:
        try:
            salt = base64.b64decode(existing)
            if len(salt) == _SALT_LEN:
                return salt
        except (ValueError, TypeError):
            pass
        # Unusable salt row: regenerating would derive a different DEK and orphan existing
        # ciphertext, so fail closed while secrets exist (recoverable from a backup).
        if _has_ciphertext_secrets(db):
            raise CryptoUnavailableError(
                "provider_crypto_salt is corrupt but encrypted secrets still "
                "exist; refusing to regenerate the salt (that would make them "
                "permanently undecryptable). Restore the salt/DB from a backup."
            )
        logger.warning("provider_crypto_salt corrupt and no ciphertext present; regenerating")
        replace_corrupt = True
    elif _has_ciphertext_secrets(db):
        raise CryptoUnavailableError(
            "encrypted secrets exist but provider_crypto_salt is missing; "
            "refusing to mint a new salt. Restore from a backup."
        )
    candidate = base64.b64encode(secrets.token_bytes(_SALT_LEN)).decode("ascii")
    if replace_corrupt:
        stored = db.replace_setting_if_equal(_SALT_KEY, existing, candidate)
    else:
        stored = db.get_or_create_setting(_SALT_KEY, candidate, is_default=False)
    try:
        salt = base64.b64decode(stored)
    except (ValueError, TypeError) as exc:
        raise CryptoUnavailableError("provider_crypto_salt is invalid") from exc
    if len(salt) != _SALT_LEN:
        raise CryptoUnavailableError("provider_crypto_salt is invalid")
    return salt


def _derive_dek(db) -> bytes:
    global _dek_cache
    if _dek_cache is not None:
        return _dek_cache
    passphrase = master_passphrase()[0]
    if not passphrase:
        raise CryptoUnavailableError("MINUSPOD_MASTER_PASSPHRASE is not set and no generated key file exists")
    with _lock:
        if _dek_cache is not None:
            return _dek_cache
        salt = _load_or_create_salt(db)
        kdf = PBKDF2HMAC(
            algorithm=hashes.SHA256(),
            length=_KEY_LEN,
            salt=salt,
            iterations=_PBKDF2_ITERATIONS,
        )
        _dek_cache = kdf.derive(passphrase.encode("utf-8"))
    return _dek_cache


def reset_cache() -> None:
    """Test hook: clear the cached DEK."""
    global _dek_cache, _key_file_cache
    with _lock:
        _dek_cache = None
        _key_file_cache = None


def _seal(aead: AESGCM, plaintext: str) -> str:
    nonce = secrets.token_bytes(_NONCE_LEN)
    ct = aead.encrypt(nonce, plaintext.encode("utf-8"), None)
    return ENVELOPE_PREFIX + base64.b64encode(nonce).decode("ascii") + ":" + base64.b64encode(ct).decode("ascii")


def rotate(db, old_passphrase: str, new_passphrase: str) -> int:
    """Re-encrypt every ``enc:v1:`` row under a new passphrase + new salt.

    Decrypts all rows first, then writes the new ciphertexts and salt in one SQLite
    transaction so a mid-rotation crash leaves the database consistent.

    The caller must set ``MINUSPOD_MASTER_PASSPHRASE`` to ``new_passphrase`` before the
    next restart, or boot-time DEK derivation will not match. The new DEK is cached in
    this worker only; other workers fail to decrypt until the container restarts.
    """
    current, source = master_passphrase()
    if not current:
        raise CryptoUnavailableError("MINUSPOD_MASTER_PASSPHRASE is not set")
    # A rotation would leave the key file stale and unreadable ciphertext after the next restart.
    if source != SOURCE_ENV:
        raise CryptoUnavailableError("rotation needs MINUSPOD_MASTER_PASSPHRASE set to the current passphrase")
    if old_passphrase != current:
        raise ValueError("current passphrase mismatch")
    if not new_passphrase:
        raise ValueError("new passphrase required")
    if new_passphrase == old_passphrase:
        raise ValueError("new passphrase must differ from current")

    # Mandatory backup so a crash or operator mistake mid-rotation is recoverable.
    backup_path = _create_pre_migration_backup(db)
    logger.info("rotate: pre-rotation backup written to %s", backup_path)

    # Decrypt under the current DEK while it is still authoritative.
    plaintexts: dict[str, str] = {}
    for key, info in db.get_all_settings().items():
        val = info.get("value") if isinstance(info, dict) else None
        if key == _SALT_KEY or not is_ciphertext(val):
            continue
        plaintexts[key] = decrypt(db, val)
    device_plaintexts = {
        row['id']: decrypt(db, row['feed_key_secret_enc'])
        for row in db.get_connection().execute(
            "SELECT id, feed_key_secret_enc FROM device_tokens WHERE feed_key_secret_enc LIKE ?",
            (ENVELOPE_PREFIX + '%',)).fetchall()}

    new_salt = secrets.token_bytes(_SALT_LEN)
    new_dek = PBKDF2HMAC(
        algorithm=hashes.SHA256(),
        length=_KEY_LEN,
        salt=new_salt,
        iterations=_PBKDF2_ITERATIONS,
    ).derive(new_passphrase.encode("utf-8"))

    aead = AESGCM(new_dek)
    fresh_envelopes = {key: _seal(aead, plaintext) for key, plaintext in plaintexts.items()}
    fresh_devices = {row_id: _seal(aead, plaintext) for row_id, plaintext in device_plaintexts.items()}

    conn = db.get_connection()
    salt_b64 = base64.b64encode(new_salt).decode("ascii")
    with conn:
        for key, envelope in fresh_envelopes.items():
            conn.execute(
                """INSERT INTO settings (key, value, is_default, updated_at)
                   VALUES (?, ?, 0, strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
                   ON CONFLICT(key) DO UPDATE SET
                     value = excluded.value,
                     is_default = 0,
                     updated_at = excluded.updated_at""",
                (key, envelope),
            )
        conn.execute(
            """INSERT INTO settings (key, value, is_default, updated_at)
               VALUES (?, ?, 0, strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
               ON CONFLICT(key) DO UPDATE SET
                 value = excluded.value,
                 updated_at = excluded.updated_at""",
            (_SALT_KEY, salt_b64),
        )
        for row_id, envelope in fresh_devices.items():
            conn.execute("UPDATE device_tokens SET feed_key_secret_enc = ? WHERE id = ?", (envelope, row_id))

    global _dek_cache
    with _lock:
        _dek_cache = new_dek

    return len(fresh_envelopes) + len(fresh_devices)


def encrypt(db, plaintext: str) -> str:
    if plaintext is None:
        raise ValueError("plaintext required")
    dek = _derive_dek(db)
    nonce = secrets.token_bytes(_NONCE_LEN)
    ct = AESGCM(dek).encrypt(nonce, plaintext.encode("utf-8"), None)
    return (
        ENVELOPE_PREFIX
        + base64.b64encode(nonce).decode("ascii")
        + ":"
        + base64.b64encode(ct).decode("ascii")
    )


# File-format envelope for encrypted backups. The magic tag lets
# downstream tooling refuse to decrypt data that wasn't produced here.
_BACKUP_MAGIC = b"MPBK01\x00"
_BACKUP_MAGIC_V2 = b"MPBK02\x00"
_BACKUP_HEADER = struct.Struct(">7sI16s12sQ")
_BACKUP_BUFFER_SIZE = 1024 * 1024
_BACKUP_V2_PBKDF2_ITERATIONS = 600_000


def decrypt_bytes(db, envelope: bytes) -> bytes:
    """Decrypt a legacy MPBK01 envelope. Rejects data without the magic tag."""
    if not envelope.startswith(_BACKUP_MAGIC):
        raise ValueError("not a MinusPod encrypted-backup envelope")
    body = envelope[len(_BACKUP_MAGIC):]
    if len(body) < _NONCE_LEN + 16:
        raise ValueError("envelope too short")
    nonce = body[:_NONCE_LEN]
    ct = body[_NONCE_LEN:]
    dek = _derive_dek(db)
    return AESGCM(dek).decrypt(nonce, ct, None)


def encrypt_backup_file(source, destination, passphrase: str) -> None:
    """Encrypt a file as a self-contained, authenticated MPBK02 envelope."""
    if not passphrase:
        raise ValueError('backup passphrase is required')
    destination = Path(destination)
    tmp = destination.with_name(f'.{destination.name}.{uuid.uuid4().hex}.tmp')
    salt = secrets.token_bytes(_SALT_LEN)
    nonce = secrets.token_bytes(_NONCE_LEN)
    size = Path(source).stat().st_size
    header = _BACKUP_HEADER.pack(
        _BACKUP_MAGIC_V2, _BACKUP_V2_PBKDF2_ITERATIONS, salt, nonce, size
    )
    key = PBKDF2HMAC(
        algorithm=hashes.SHA256(), length=_KEY_LEN, salt=salt,
        iterations=_BACKUP_V2_PBKDF2_ITERATIONS,
    ).derive(passphrase.encode('utf-8'))
    encryptor = Cipher(algorithms.AES(key), modes.GCM(nonce)).encryptor()
    encryptor.authenticate_additional_data(header)
    try:
        fd = os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with open(source, 'rb') as src, os.fdopen(fd, 'wb') as dst:
            dst.write(header)
            while chunk := src.read(_BACKUP_BUFFER_SIZE):
                dst.write(encryptor.update(chunk))
            dst.write(encryptor.finalize())
            dst.write(encryptor.tag)
            dst.flush()
            os.fsync(dst.fileno())
        os.replace(tmp, destination)
    finally:
        tmp.unlink(missing_ok=True)


def decrypt_backup_file(source, destination, passphrase: str) -> None:
    """Verify an MPBK02 envelope before atomically publishing plaintext."""
    if not passphrase:
        raise ValueError('backup passphrase is required')
    source = Path(source)
    destination = Path(destination)
    if source.resolve() == destination.resolve():
        raise ValueError('backup source and destination must differ')
    if destination.exists():
        raise FileExistsError(f'backup destination already exists: {destination}')
    tmp = destination.with_name(f'.{destination.name}.{uuid.uuid4().hex}.tmp')
    try:
        with source.open('rb') as src:
            header = src.read(_BACKUP_HEADER.size)
            if len(header) != _BACKUP_HEADER.size:
                raise ValueError('backup header is truncated')
            magic, iterations, salt, nonce, plaintext_size = _BACKUP_HEADER.unpack(header)
            if magic != _BACKUP_MAGIC_V2:
                raise ValueError('not an MPBK02 backup')
            if iterations != _BACKUP_V2_PBKDF2_ITERATIONS:
                raise ValueError('unsupported backup KDF parameters')
            ciphertext_size = source.stat().st_size - len(header) - 16
            if ciphertext_size != plaintext_size:
                raise ValueError('backup length does not match its header')
            src.seek(-16, os.SEEK_END)
            tag = src.read(16)
            src.seek(len(header))
            key = PBKDF2HMAC(
                algorithm=hashes.SHA256(), length=_KEY_LEN, salt=salt,
                iterations=iterations,
            ).derive(passphrase.encode('utf-8'))
            decryptor = Cipher(algorithms.AES(key), modes.GCM(nonce, tag)).decryptor()
            decryptor.authenticate_additional_data(header)
            fd = os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            with os.fdopen(fd, 'wb') as dst:
                remaining = ciphertext_size
                while remaining:
                    chunk = src.read(min(_BACKUP_BUFFER_SIZE, remaining))
                    if not chunk:
                        raise ValueError('backup ciphertext is truncated')
                    remaining -= len(chunk)
                    dst.write(decryptor.update(chunk))
                dst.write(decryptor.finalize())
                dst.flush()
                os.fsync(dst.fileno())
        os.link(tmp, destination)
        tmp.unlink()
    except InvalidTag as exc:
        raise ValueError('backup authentication failed') from exc
    finally:
        tmp.unlink(missing_ok=True)


def decrypt(db, envelope: str) -> str:
    if not is_ciphertext(envelope):
        raise ValueError("not a v1 ciphertext envelope")
    body = envelope[len(ENVELOPE_PREFIX):]
    try:
        nonce_b64, ct_b64 = body.split(":", 1)
        nonce = base64.b64decode(nonce_b64)
        ct = base64.b64decode(ct_b64)
    except (ValueError, TypeError) as exc:
        raise ValueError("malformed ciphertext envelope") from exc
    dek = _derive_dek(db)
    return AESGCM(dek).decrypt(nonce, ct, None).decode("utf-8")


def _iter_plaintext_secret_rows(db):
    """Yield ``(key, value)`` pairs for known secret keys that still hold
    legacy plaintext (value present, envelope prefix absent)."""
    for key, info in db.get_all_settings().items():
        if key not in SECRET_SETTING_KEYS:
            continue
        value = info.get("value") if isinstance(info, dict) else None
        if not value or is_ciphertext(value):
            continue
        yield key, value


def count_stored_secrets(db) -> int:
    """Count known secret keys with any stored value, plaintext or ciphertext."""
    return sum(1 for key in SECRET_SETTING_KEYS if db.get_setting(key))


def count_plaintext_secrets(db) -> int:
    """Count secret keys still stored as plaintext, even when crypto is unavailable."""
    return sum(1 for _ in _iter_plaintext_secret_rows(db))


def _create_pre_migration_backup(db) -> str:
    """Snapshot the live SQLite database to the data dir's ``backups`` folder.

    The PID plus UUID suffix keeps workers racing in the same second from clobbering
    each other. Raises ``OSError`` if the backup cannot be written.
    """
    ts = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    suffix = f"{os.getpid()}-{uuid.uuid4().hex[:6]}"
    # Prefer the live DB's data dir so the snapshot lands beside the database it protects.
    base = Path(getattr(db, "data_dir", None) or resolve_data_dir())
    backup_dir = base / "backups"
    backup_dir.mkdir(parents=True, exist_ok=True)
    backup_path = backup_dir / f"pre-secret-migration-{ts}-{suffix}.db"
    return snapshot_database(db, backup_path)


def migrate_plaintext_secrets(db) -> dict:
    """Re-encrypt legacy plaintext rows in ``SECRET_SETTING_KEYS``.

    Idempotent: ``enc:v1:`` rows are skipped. A no-op with one WARN when crypto is
    unavailable. A pre-migration backup is written first; if it raises, the migration
    aborts and plaintext stays on disk.
    """
    result = {"migrated": 0, "skipped": 0, "backup_path": None}

    if not is_available():
        logger.warning(
            "plaintext secret migration skipped: no encryption key; set "
            "MINUSPOD_MASTER_PASSPHRASE and restart to encrypt provider keys at rest"
        )
        return result

    plaintext_rows = list(_iter_plaintext_secret_rows(db))
    if not plaintext_rows:
        return result

    try:
        result["backup_path"] = _create_pre_migration_backup(db)
    except OSError:
        logger.exception(
            "pre-migration backup failed; aborting to preserve plaintext rows"
        )
        return result

    for row in plaintext_rows:
        try:
            db.set_secret(row[0], row[1])
            result["migrated"] += 1
        except Exception:
            # No identifying data logged (CodeQL py/clear-text-logging); /system/status
            # reports plaintextSecretsCount so operators can see a failed row.
            logger.exception("failed to encrypt one legacy secret row")
            result["skipped"] += 1

    logger.warning(
        "plaintext secret migration complete: migrated=%d skipped=%d backup=%s",
        result["migrated"],
        result["skipped"],
        result["backup_path"],
    )
    return result
