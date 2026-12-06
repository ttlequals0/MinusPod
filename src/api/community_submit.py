"""AdSieve submission routes: queue a submission and read what the outbox did with it."""
import json

from flask import request

import community_consent
import community_hold
import community_outbox
import community_submit_queue
from api import api, coded_error_response, error_response, get_database, json_response, log_request

OUTBOX_LIST_LIMIT = 50


def _outbox_view(row: dict) -> dict:
    """What the UI needs from an outbox row; the stored body stays on the server."""
    return {
        'id': row['id'], 'kind': row['kind'], 'patternId': row['pattern_id'], 'status': row['status'],
        'result': _decode(row.get('result')), 'lastError': row.get('last_error'),
        'nextAttemptAt': row.get('next_attempt_at'),
    }


def _decode(raw):
    try:
        return json.loads(raw) if raw else None
    except ValueError:
        return None


def _consent_required():
    return coded_error_response('Sending to AdSieve needs Receive and contribute in Settings.', 409, 'consent_required')


@api.route('/community-patterns/submit', methods=['POST'])
@log_request
def submit_community_patterns():
    """Queue the chosen patterns for AdSieve; each is checked again first and the call returns at once."""
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return error_response('JSON body required', 400)
    try:
        items = community_submit_queue.parse_items(data.get('items'))
    except community_submit_queue.ItemError as exc:
        return error_response(str(exc), 400)
    db = get_database()
    if not community_consent.is_contributing(db):
        return _consent_required()
    hold_until = community_hold.active_hold(db)[0]
    outcomes = community_submit_queue.queue_items(db, items, hold_until=hold_until)
    held = None
    if hold_until:
        held = {'count': sum(o['outcome'] == community_submit_queue.OUTCOME_QUEUED for o in outcomes),
                'until': hold_until}
    return json_response({'items': outcomes, 'held': held}, 202)


@api.route('/community-patterns/hold/retry', methods=['POST'])
@log_request
def retry_community_hold():
    """End the AdSieve rate-limit hold early and start sending queued writes at once."""
    db = get_database()
    if not community_consent.is_contributing(db):
        return _consent_required()
    if community_hold.active_hold(db)[0] is None:
        return json_response({'cleared': False, 'released': 0})
    community_hold.clear_hold(db)
    released = db.release_rate_limited_outbox()
    community_outbox.outbox_tick(db)
    return json_response({'cleared': True, 'released': released})


@api.route('/community-patterns/outbox', methods=['GET'])
@log_request
def list_community_outbox():
    """Outbox rows by `ids` (comma separated), or the 50 newest."""
    raw = request.args.get('ids')
    ids = None
    if raw is not None:
        parts = [p for p in raw.split(',') if p.strip()]
        if not parts or len(parts) > OUTBOX_LIST_LIMIT or not all(p.strip().isdigit() for p in parts):
            return error_response('ids must be a comma separated list of up to 50 integers', 400)
        ids = [int(p) for p in parts]
    rows = get_database().list_outbox(ids=ids, limit=OUTBOX_LIST_LIMIT)
    return json_response({'items': [_outbox_view(r) for r in rows]})
