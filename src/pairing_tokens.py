"""Short-lived pairing tokens the Mac app mints so a phone can list feed addresses."""
import hashlib
import hmac
import json
import os
import secrets
from datetime import timedelta

from utils.time import ISO_FORMAT, epoch_to_iso, utc_now

PAIRING_SETTING = 'app_pairing'
TOKEN_TTL = timedelta(minutes=10)
MAX_LIVE_TOKENS = 20
ADDRESS_CHOICES = ('ip', 'name')


def launcher_secret() -> str | None:
    """MINUSPOD_APP_LAUNCHER_SECRET, or None when unset or blank (not running under the Mac app)."""
    value = (os.environ.get('MINUSPOD_APP_LAUNCHER_SECRET') or '').strip()
    return value or None


def secret_matches(supplied: str | None) -> bool:
    expected = launcher_secret()
    if expected is None or not supplied:
        return False
    return hmac.compare_digest(supplied.encode(), expected.encode())


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _load(raw: str | None) -> dict:
    try:
        state = json.loads(raw or '')
    except ValueError:
        state = None
    state = state if isinstance(state, dict) else {}
    tokens = state.get('tokens')
    return {'tokens': tokens if isinstance(tokens, dict) else {}, 'ipPaired': state.get('ipPaired') is True}


def _live(tokens: dict, cutoff: float) -> dict:
    return {h: exp for h, exp in tokens.items() if isinstance(exp, (int, float)) and exp > cutoff}


def mint_token(db) -> tuple[str, str]:
    """Store a new token's hash and return (token, expiry as ISO 8601 UTC)."""
    token = secrets.token_urlsafe(32)
    now = utc_now()
    expires = now + TOKEN_TTL

    def merge(raw):
        state = _load(raw)
        live = _live(state['tokens'], now.timestamp())
        newest = sorted(live.items(), key=lambda item: item[1])[-(MAX_LIVE_TOKENS - 1):]
        state['tokens'] = dict(newest)
        state['tokens'][_hash(token)] = expires.timestamp()
        return json.dumps(state)

    db.merge_setting(PAIRING_SETTING, merge)
    return token, expires.strftime(ISO_FORMAT)


def token_expiry(db, token: str) -> str | None:
    """Expiry (ISO 8601 UTC) of a live token, or None when unknown or expired."""
    expires = _live(_load(db.get_setting(PAIRING_SETTING))['tokens'], utc_now().timestamp()).get(_hash(token))
    return None if expires is None else epoch_to_iso(expires)


def mark_ip_paired(db) -> None:
    """Remember that a phone uses the IP address."""
    def merge(raw):
        state = _load(raw)
        state['ipPaired'] = True
        return json.dumps(state)

    db.merge_setting(PAIRING_SETTING, merge)


def ip_paired(db) -> bool:
    return _load(db.get_setting(PAIRING_SETTING))['ipPaired']
