"""Whether the pattern server answers: one stored state with a fixed reason, written together."""
import community_consent
from utils.time import utc_now_iso

REACHABLE_KEY = community_consent.REACHABLE_KEY
CHECKED_AT_KEY = community_consent.REACHABLE_CHECKED_KEY
DETAIL_KEY = community_consent.REACHABLE_DETAIL_KEY
DATABASE_DOWN = "the server's database is not answering"


def note_reachable(db, reachable: bool, checked_at: str | None = None, detail: str | None = None,
                   server: str | None = None) -> None:
    """Write state, time and reason in one transaction; skipped when `server` is no longer the configured URL."""
    with db.settings_transaction():
        if server is not None and community_consent.server_url(db) != server:
            return
        db.set_setting(REACHABLE_KEY, '1' if reachable else '0', is_default=False)
        db.set_setting(CHECKED_AT_KEY, checked_at or utc_now_iso(), is_default=False)
        if detail and not reachable:
            db.set_setting(DETAIL_KEY, detail, is_default=False)
        elif db.get_setting(DETAIL_KEY) is not None:
            db.clear_setting(DETAIL_KEY)


def classify(result) -> tuple[bool | None, str | None]:
    """(reachable, fixed reason): None when no request was sent; any HTTP answer below 500 counts as up."""
    if result.http_status is None:
        if result.status == 'refused':
            return None, None
        text = (result.detail or '').lower()
        return False, 'timed out' if 'timeout' in text or 'timed out' in text else 'could not connect'
    if result.http_status >= 500:
        return False, f'the server answered {result.http_status}'
    return True, None


def judge_health(result, ok_status: str = 'healthy') -> tuple[bool, str | None]:
    """Up only on a 200 whose status is `ok_status` or on a 429, else down with a fixed reason."""
    reachable, reason = classify(result)
    if result.status == 'rate_limited':
        return True, None
    if reachable is None:
        return False, 'the server address is not valid'
    body = result.body or {}
    if result.status != 'ok':
        if ok_status == 'ready' and result.http_status == 503 and body.get('status') == 'not_ready':
            return False, DATABASE_DOWN
        if result.http_status is not None and result.http_status < 300:
            return False, 'unexpected health response'
        return False, reason or f'the server answered {result.http_status}'
    health = body.get('status')
    if health == ok_status:
        return True, None
    return False, 'the server reports it is not healthy' if isinstance(health, str) else 'unexpected health response'


def note_health(db, result, server: str, ok_status: str = 'healthy') -> None:
    """Record a /health or /health/ready result for `server`; a liveness answer never records reachable."""
    reachable, detail = judge_health(result, ok_status)
    if reachable and ok_status != 'ready':
        return
    note_reachable(db, reachable, detail=detail, server=server)


def note_result(db, result) -> None:
    """Record a sync or send result: up when the server answered, down only without an answer or on a server error."""
    reachable, detail = classify(result)
    if reachable is not None:
        note_reachable(db, reachable, detail=detail)
