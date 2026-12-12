"""Background sender for queued AdSieve votes and submissions; never raises and never touches processing."""
import json
import logging
import threading
from datetime import timedelta

import community_client
import community_consent
import community_contract
import community_hold
import community_reachability
import community_submit
import community_sync_engine
from community_submit import BAND_DUPLICATE, BAND_VARIANT, RESULT_REJECTED, SUBMIT_RESULTS, dedupe, load_candidates
from database.error_text import redact_error
from utils.community_tags import PATTERN_SOURCE_COMMUNITY, PATTERN_SOURCE_SPONSORBLOCK, REJECT_SPONSORBLOCK
from utils.time import iso_after, utc_now_iso

logger = logging.getLogger('podcast.community_outbox')

RETENTION = timedelta(days=30)
DONE_STATUSES = SUBMIT_RESULTS | {'ok'}
_FAILED_STATUSES = frozenset({'rejected', 'refused'})
BAD_PAYLOAD_REASON = 'The saved submission could not be read, so it was not sent.'
_send_lock = threading.Lock()


def _may_send(db) -> bool:
    """Contribute consent, no pattern server hold and no contract mismatch."""
    return (community_consent.is_contributing(db) and community_hold.active_hold(db)[0] is None
            and not community_contract.writes_paused(db))


def _still_valid(db, base: str, instance_id: str) -> bool:
    """True while sending is allowed and the destination and identity are the ones the drain started with."""
    return (_may_send(db) and community_consent.server_url(db) == base
            and db.get_secret(community_consent.INSTANCE_ID_KEY) == instance_id)


def _can_send(db) -> bool:
    """While paused, a drain starts only to re-read the server's contract version."""
    if not community_consent.is_contributing(db) or community_hold.active_hold(db)[0] is not None:
        return False
    if community_contract.writes_paused(db) and not community_contract.check_due(db):
        return False
    return bool(db.get_secret(community_consent.INSTANCE_ID_KEY))


def _result_record(result: community_client.Result) -> dict:
    """What a finished row keeps: the server's answer minus anything that could carry an identifier."""
    body = result.body or {}
    record = {'status': result.status, 'detail': result.detail}
    for key in ('result', 'community_id', 'variant_of', 'reasons', 'dropped_variants', 'vote', 'withdrawn'):
        if key in body:
            record[key] = body[key]
    return record


def _vote_activity(row: dict) -> tuple[str, str | None] | None:
    """The ledger row for a sent up or down vote; the ledger outlives the outbox and the pattern."""
    if row['kind'] != 'vote':
        return None
    body = _load_body(row)
    return (f"vote_{body['vote']}", body.get('reason')) if body.get('vote') in ('up', 'down') else None


def _mark_gone(db, community_id: str | None) -> None:
    """A vote on a pattern the server no longer knows: note it on the local row."""
    row = db.find_pattern_by_community_id(community_id) if community_id else None
    if row and not row.get('community_removal_reason'):
        db.update_ad_pattern(row['id'], community_removal_reason='other')


class _BadPayload(Exception):
    """A queued body that can never be sent."""


def _load_body(row: dict) -> dict:
    try:
        return json.loads(row['body'])
    except ValueError as exc:
        raise _BadPayload from exc


def _send(client, base: str, instance_id: str, row: dict) -> community_client.Result:
    body = _load_body(row)
    if row['kind'] == 'vote':
        return client.vote(base, instance_id, row['community_id'], body)
    # Rows queued by an older build still carry the retired sponsor_tags key, which the server rejects.
    body.pop('sponsor_tags', None)
    return client.submit_pattern(base, instance_id, body)


def _is_sponsorblock_pattern(db, row: dict) -> bool:
    """True when a queued submission's pattern is SponsorBlock-learned, which never leaves the instance."""
    pattern = db.get_ad_pattern_by_id(row['pattern_id']) if row.get('pattern_id') else None
    return pattern is not None and pattern.get('source') == PATTERN_SOURCE_SPONSORBLOCK


def _recheck_submit(db, row: dict, candidates: dict) -> tuple[dict, str | None]:
    """Band a queued submission again after the pre-send sync; returns the row to send and the band that changed it, or None."""
    body = _load_body(row)
    pattern = db.get_ad_pattern_by_id(row['pattern_id']) if row.get('pattern_id') else None
    if body.get('variant_of') or pattern is None or pattern.get('source') == PATTERN_SOURCE_COMMUNITY:
        return row, None
    verdict = dedupe(db, body, load_candidates(db, body, candidates))
    if verdict['band'] == BAND_DUPLICATE:
        vote = {**row, 'kind': 'vote', 'community_id': verdict['communityId'], 'body': json.dumps({'vote': 'up'})}
        return vote, BAND_DUPLICATE
    if verdict['band'] == BAND_VARIANT:
        return {**row, 'body': json.dumps({**body, 'variant_of': verdict['communityId']})}, BAND_VARIANT
    return row, None


def _record_submission(db, row: dict, result: community_client.Result, rechecked: str | None) -> None:
    """Put a finished submission's result on its local pattern."""
    if rechecked == BAND_DUPLICATE:
        if result.status in DONE_STATUSES:
            community_submit.record_confirmed_existing(db, row['pattern_id'])
    elif row['kind'] == 'submit':
        if result.status in SUBMIT_RESULTS:
            community_submit.record_result(db, row, result.status, result.body)
        elif result.status in _FAILED_STATUSES:
            community_submit.record_result(db, row, RESULT_REJECTED, None)


def _settle(db, row: dict, result: community_client.Result, summary: dict, rechecked: str | None) -> bool:
    """Record one outcome; False when the drain should stop."""
    status = result.status
    community_reachability.note_result(db, result)
    if status == 'rate_limited':
        until, _ = community_hold.record_hold(db, result.retry_at)
        db.finish_outbox(row['id'], 'pending', error='rate_limited', next_attempt_at=until)
        summary['deferred'] += 1
        return False
    if status in DONE_STATUSES:
        record = _result_record(result)
        if rechecked:
            record['rechecked'] = rechecked
        db.finish_outbox(row['id'], 'done', result=record, activity=_vote_activity(row))
        summary['sent'] += 1
    elif status in _FAILED_STATUSES or (status == 'not_found' and row['kind'] == 'vote'):
        if status == 'not_found':
            _mark_gone(db, row['community_id'])
        db.finish_outbox(row['id'], 'failed', result=_result_record(result), error=redact_error(result.detail, 200))
        summary['failed'] += 1
    else:
        db.finish_outbox(row['id'], 'pending', error=redact_error(result.detail or status, 200),
                         next_attempt_at=iso_after(community_hold.backoff_delay(row['attempts'])))
        summary['deferred'] += 1
        return False
    _record_submission(db, row, result, rechecked)
    return True


def _unstick(db, row: dict, may_have_sent: bool) -> None:
    """After an abnormal exit a claimed row must not stay sending: back off if a send may have happened, else release."""
    try:
        current = db.list_outbox(ids=[row['id']])
        if not current or current[0]['status'] != 'sending':
            return
        if may_have_sent:
            db.finish_outbox(row['id'], 'pending', error='send_error',
                             next_attempt_at=iso_after(community_hold.backoff_delay(row['attempts'])))
        else:
            db.release_outbox(row['id'])
    except Exception as exc:  # noqa: BLE001
        logger.warning('could not settle a claimed outbox row: %s', type(exc).__name__)


def drain(db, *, client=community_client) -> dict:
    """Send due rows one at a time until the queue is empty, held or the server fails; never raises."""
    summary = {'sent': 0, 'failed': 0, 'deferred': 0}
    try:
        db.prune_outbox(iso_after(-RETENTION))
        instance_id = db.get_secret(community_consent.INSTANCE_ID_KEY)
        base = community_consent.server_url(db)
        if instance_id:
            community_contract.refresh(db, client)
        synced, candidates = False, {}
        while instance_id and _still_valid(db, base, instance_id):
            rows = db.claim_due_outbox(utc_now_iso(), 1)
            if not rows:
                break
            row, rechecked, sending = rows[0], None, False
            try:
                if row['kind'] == 'submit' and _is_sponsorblock_pattern(db, row):
                    db.finish_outbox(row['id'], 'failed', error=REJECT_SPONSORBLOCK)
                    summary['failed'] += 1
                    continue
                if row['kind'] == 'submit':
                    if not synced:
                        community_sync_engine.sync_inline(db, client=client)
                        synced = True
                    row, rechecked = _recheck_submit(db, row, candidates)
                if not _still_valid(db, base, instance_id):
                    db.release_outbox(row['id'])
                    break
                sending = True
                result = _send(client, base, instance_id, row)
                sending = False
                if not _settle(db, row, result, summary, rechecked):
                    break
            except _BadPayload:
                db.finish_outbox(rows[0]['id'], 'failed', error=BAD_PAYLOAD_REASON)
                summary['failed'] += 1
            except Exception:
                _unstick(db, rows[0], sending)
                raise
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
