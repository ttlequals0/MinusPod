"""Pattern server rate-limit hold. Separate keys so it never pauses the LLM queue."""
from datetime import timedelta

from rate_limit_hold import hold_is_active
from utils.time import parse_iso_utc, utc_now_iso

HOLD_UNTIL_KEY = 'community_server_hold_until'
HOLD_SINCE_KEY = 'community_server_hold_since'
BACKOFF_SECONDS = (60, 300, 1800, 7200, 21600)


def backoff_delay(attempts: int) -> timedelta:
    """Delay before retry number `attempts` (1-based); the last step repeats."""
    return timedelta(seconds=BACKOFF_SECONDS[min(max(attempts, 1), len(BACKOFF_SECONDS)) - 1])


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


def clear_hold(db) -> None:
    """End the hold early; the server's next 429 records it again."""
    with db.settings_transaction():  # a 429 landing between the two deletes would keep a hold with no start
        db.clear_setting(HOLD_UNTIL_KEY)
        db.clear_setting(HOLD_SINCE_KEY)
