"""Background sender for queued AdSieve votes and submissions; never raises and never touches processing."""
import json
import logging
import threading
from datetime import timedelta

import community_client
import community_consent
import community_hold
import community_submit
import community_sync_engine
from community_submit import BAND_DUPLICATE, BAND_VARIANT, RESULT_REJECTED, dedupe
from database.error_text import redact_error
from utils.community_tags import CONSENT_CONTRIBUTE, PATTERN_SOURCE_COMMUNITY
from utils.time import ISO_FORMAT, utc_now, utc_now_iso

logger = logging.getLogger('podcast.community_outbox')

BACKOFF_SECONDS = (60, 300, 1800, 7200, 21600)
RETENTION = timedelta(days=30)
DONE_STATUSES = frozenset({'ok', 'created', 'variant', 'duplicate'})
_FAILED_STATUSES = frozenset({'rejected', 'refused'})
SUBMIT_RESULTS = frozenset({'created', 'variant', 'duplicate'})
_send_lock = threading.Lock()


def _can_send(db) -> bool:
    """Contribute consent, a stored instance ID and no pattern server hold."""
    return (community_consent.get_consent(db) == CONSENT_CONTRIBUTE
            and bool(db.get_secret(community_consent.INSTANCE_ID_KEY))
            and community_hold.active_hold(db)[0] is None)


def _retry_at(seconds: int) -> str:
    return (utc_now() + timedelta(seconds=seconds)).strftime(ISO_FORMAT)


def _result_record(result: community_client.Result) -> dict:
    """What a finished row keeps: the server's answer minus anything that could carry an identifier."""
    body = result.body or {}
    record = {'status': result.status, 'detail': result.detail}
    for key in ('result', 'community_id', 'variant_of', 'reasons', 'dropped_variants', 'vote', 'withdrawn'):
        if key in body:
            record[key] = body[key]
    return record


def _mark_gone(db, community_id: str | None) -> None:
    """A vote on a pattern the server no longer knows: note it on the local row."""
    row = db.find_pattern_by_community_id(community_id) if community_id else None
    if row and not row.get('community_removal_reason'):
        db.update_ad_pattern(row['id'], community_removal_reason='other')


def _note_reachable(db, reachable: bool) -> None:
    db.set_setting('community_server_reachable', '1' if reachable else '0', is_default=False)
    db.set_setting('community_server_checked_at', utc_now_iso(), is_default=False)


def _send(client, base: str, instance_id: str, row: dict) -> community_client.Result:
    body = json.loads(row['body'])
    if row['kind'] == 'vote':
        return client.vote(base, instance_id, row['community_id'], body)
    return client.submit_pattern(base, instance_id, body)


def _recheck_submit(db, row: dict) -> dict:
    """After the pre-send sync, band a queued submission again: a new duplicate becomes an upvote, a new variant gets its link."""
    body = json.loads(row['body'])
    pattern = db.get_ad_pattern_by_id(row['pattern_id']) if row.get('pattern_id') else None
    if body.get('variant_of') or pattern is None or pattern.get('source') == PATTERN_SOURCE_COMMUNITY:
        return row
    verdict = dedupe(db, body)
    if verdict['band'] == BAND_DUPLICATE:
        return {**row, 'kind': 'vote', 'community_id': verdict['communityId'], 'body': json.dumps({'vote': 'up'}),
                'recheck': BAND_DUPLICATE}
    if verdict['band'] == BAND_VARIANT:
        return {**row, 'body': json.dumps({**body, 'variant_of': verdict['communityId']}), 'recheck': BAND_VARIANT}
    return row


def _record_outcome(db, row: dict, result: community_client.Result) -> None:
    """Put a finished submission's result on its local pattern."""
    if row.get('recheck') == BAND_DUPLICATE:
        if result.status in DONE_STATUSES:
            community_submit.record_confirmed_existing(db, row['pattern_id'])
    elif row['kind'] == 'submit':
        if result.status in SUBMIT_RESULTS:
            community_submit.record_result(db, row, result.status, result.body)
        elif result.status in _FAILED_STATUSES:
            community_submit.record_result(db, row, RESULT_REJECTED, None)


def _settle(db, row: dict, result: community_client.Result, summary: dict) -> bool:
    """Record one outcome; False when the drain should stop."""
    if result.status in DONE_STATUSES:
        _note_reachable(db, True)
        record = _result_record(result)
        if row.get('recheck'):
            record['rechecked'] = row['recheck']
        db.finish_outbox(row['id'], 'done', result=record)
        _record_outcome(db, row, result)
        summary['sent'] += 1
        return True
    if result.status == 'rate_limited':
        until, _ = community_hold.record_hold(db, result.retry_at)
        db.finish_outbox(row['id'], 'pending', error='rate_limited', next_attempt_at=until)
        summary['deferred'] += 1
        return False
    if result.status in _FAILED_STATUSES or (result.status == 'not_found' and row['kind'] == 'vote'):
        if result.status == 'not_found':
            _mark_gone(db, row['community_id'])
        db.finish_outbox(row['id'], 'failed', result=_result_record(result), error=redact_error(result.detail, 200))
        _record_outcome(db, row, result)
        summary['failed'] += 1
        return True
    _note_reachable(db, False)
    delay = BACKOFF_SECONDS[min(max(row['attempts'], 1), len(BACKOFF_SECONDS)) - 1]
    db.finish_outbox(row['id'], 'pending', error=redact_error(result.detail or result.status, 200),
                     next_attempt_at=_retry_at(delay))
    summary['deferred'] += 1
    return False


def drain(db, *, client=community_client) -> dict:
    """Send every due row, one at a time, until the queue is empty, held or the server fails; never raises."""
    summary = {'sent': 0, 'failed': 0, 'deferred': 0}
    try:
        db.prune_outbox((utc_now() - RETENTION).strftime(ISO_FORMAT))
        base = community_sync_engine.server_url(db)
        synced = False
        while _can_send(db):
            rows = db.claim_due_outbox(utc_now_iso(), 1)
            if not rows:
                break
            row = rows[0]
            if row['kind'] == 'submit':
                if not synced:
                    community_sync_engine.sync_inline(db, client=client)
                    synced = True
                row = _recheck_submit(db, row)
            instance_id = db.get_secret(community_consent.INSTANCE_ID_KEY)
            if not instance_id:
                db.finish_outbox(row['id'], 'pending')
                break
            if not _settle(db, row, _send(client, base, instance_id, row), summary):
                break
    except Exception as exc:  # noqa: BLE001 - the sender must never take its caller down
        logger.warning('outbox drain failed: %s', type(exc).__name__)
    return summary


def _background_drain(db, client) -> None:
    try:
        drain(db, client=client)
    finally:
        _send_lock.release()


def outbox_tick(db, client=community_client) -> None:
    """Start the `adsieve-outbox` thread when a row is due and none runs; returns at once."""
    if not _can_send(db) or not db.has_due_outbox(utc_now_iso()):
        return
    if not _send_lock.acquire(blocking=False):
        return
    try:
        threading.Thread(target=_background_drain, args=(db, client), name='adsieve-outbox', daemon=True).start()
    except Exception:  # noqa: BLE001
        _send_lock.release()
        logger.warning('could not start the outbox thread')


def release_stranded(db) -> None:
    """Startup: rows a crashed sender left as sending go back to pending."""
    try:
        db.release_sending_outbox()
    except Exception as exc:  # noqa: BLE001
        logger.warning('could not release the outbox: %s', type(exc).__name__)
