"""Pattern server rate-limit hold. Separate keys so it never pauses the LLM queue."""
from rate_limit_hold import hold_is_active
from utils.time import parse_iso_utc, utc_now_iso

HOLD_UNTIL_KEY = 'community_server_hold_until'
HOLD_SINCE_KEY = 'community_server_hold_since'


def record_hold(db, retry_at_iso: str) -> tuple[str, bool]:
    """Stamp the hold, keeping the later reset; returns the effective reset and whether a new hold began."""
    current = db.get_setting(HOLD_UNTIL_KEY) or None
    new_time, current_time = parse_iso_utc(retry_at_iso), parse_iso_utc(current)
    if new_time is None:
        return (current or retry_at_iso), False
    if current_time and current_time > new_time:
        return current, False
    started = not hold_is_active(current)
    if started:
        db.set_setting(HOLD_SINCE_KEY, utc_now_iso(), is_default=False)
    db.set_setting(HOLD_UNTIL_KEY, retry_at_iso, is_default=False)
    return retry_at_iso, started


def active_hold(db) -> tuple[str | None, str | None]:
    """(until, since) while the hold is in the future, else (None, None)."""
    until = db.get_setting(HOLD_UNTIL_KEY) or None
    if not hold_is_active(until):
        return None, None
    return until, db.get_setting(HOLD_SINCE_KEY) or None


def clear_expired(db) -> bool:
    """Drop a hold whose reset has passed; True when one was cleared."""
    until = db.get_setting(HOLD_UNTIL_KEY) or None
    if until is None or hold_is_active(until):
        return False
    db.clear_setting(HOLD_UNTIL_KEY)
    db.clear_setting(HOLD_SINCE_KEY)
    return True
