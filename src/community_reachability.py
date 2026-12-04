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
    """(reachable, fixed reason): True on an accepted 2xx, False on no answer or a 5xx, None otherwise (no request, 3xx, 4xx, malformed 2xx)."""
    if result.http_status is None:
        if result.status == 'refused':
            return None, None
        text = (result.detail or '').lower()
        return False, 'timed out' if 'timeout' in text or 'timed out' in text else 'could not connect'
    if result.http_status >= 500:
        return False, f'the server answered {result.http_status}'
    return (True, None) if result.http_status < 300 and result.status != 'error' else (None, None)


def judge_ready(result) -> tuple[bool | None, str | None]:
    """Verdict on a /health/ready answer: True only when ready, None when the answer says nothing about the database."""
    reachable, reason = classify(result)
    if result.http_status is None and result.status == 'refused':
        return False, 'the server address is not valid'
    body = result.body or {}
    if result.http_status == 503 and body.get('status') == 'not_ready':
        return False, DATABASE_DOWN
    if result.http_status is not None and result.http_status < 300 and result.status != 'ok':
        return False, 'unexpected health response'
    if reachable is not True:
        return reachable, reason
    health = body.get('status')
    if health == 'ready':
        return True, None
    return False, 'the server reports it is not healthy' if isinstance(health, str) else 'unexpected health response'


def note_ready(db, result, server: str) -> bool | None:
    """Record a /health/ready verdict for `server` and return it; None records nothing."""
    reachable, detail = judge_ready(result)
    if reachable is not None:
        note_reachable(db, reachable, detail=detail, server=server)
    return reachable


def note_liveness_failure(db, result, server: str) -> None:
    """Record a /health result only when it is a failure: a liveness answer never proves the database is up."""
    reachable, detail = classify(result)
    if reachable is False:
        note_reachable(db, False, detail=detail, server=server)


def note_result(db, result) -> None:
    """Record a sync or send result: up on a 2xx, down on no answer or a 5xx, otherwise nothing."""
    reachable, detail = classify(result)
    if reachable is not None:
        note_reachable(db, reachable, detail=detail)
