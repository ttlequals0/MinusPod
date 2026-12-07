"""Pattern cleanup routes; see pattern_cleanup.py for the service. CSRF for POST/PUT is enforced globally (api/__init__.py), not per-route here."""
import logging

from flask import request

import pattern_cleanup
import sponsor_cleanup
from api import api, limiter, log_request, json_response, error_response, coded_error_response, get_database
from api.patterns import fingerprint_response_fields
from cleanup_shared import NEW_PATTERNS_TRIGGER, SCHEDULED_TRIGGERS
from llm_client import require_llm
from utils.int_ids import coerce_int_ids
from database.error_text import redact_error
from database.settings import registry_default, registry_get_default

logger = logging.getLogger('podcast.api')

KNOWN_KINDS = ('trim', 'split', 'rename', 'retire', 'flag', 'category', 'unnamed_sponsor')
KNOWN_STATUSES = ('pending', 'approved', 'rejected', 'undone')
SPONSOR_KINDS = sponsor_cleanup.KINDS


def cleanup_settings_view(db) -> dict:
    """Pattern cleanup settings in the API's camelCase form."""
    model = db.get_setting('pattern_cleanup_model')
    return {
        'enabled': db.get_setting_bool(
            'pattern_cleanup_enabled', registry_get_default('pattern_cleanup_enabled')),
        'autoApplyNew': db.get_setting_bool(
            'pattern_cleanup_auto_apply_new', registry_get_default('pattern_cleanup_auto_apply_new')),
        'cron': db.get_setting('pattern_cleanup_cron') or registry_default('pattern_cleanup_cron'),
        'batchSize': db.get_setting_int(
            'pattern_cleanup_batch_size', registry_get_default('pattern_cleanup_batch_size')),
        'unusedDays': db.get_setting_int(
            'pattern_cleanup_unused_days', registry_get_default('pattern_cleanup_unused_days')),
        'provider': db.get_setting('pattern_cleanup_provider') or '',
        'model': model or '',
        'modelMissing': model == '',
    }


def _camel_key(key: str) -> str:
    head, *rest = key.split('_')
    return head + ''.join(word.capitalize() for word in rest)


def _camelize(value):
    """Recursively camelCase dict keys; the API is camelCase everywhere, DB storage is not."""
    if isinstance(value, dict):
        return {_camel_key(k): bool(v) if k == 'is_active' and v is not None else _camelize(v)
                for k, v in value.items()}
    if isinstance(value, list):
        return [_camelize(v) for v in value]
    return value


def _pattern_summary_view(pattern: dict) -> dict:
    return {
        'id': pattern.get('id'),
        'sponsor': pattern.get('sponsor'),
        'scope': pattern.get('scope'),
        'networkId': pattern.get('network_id'),
        'podcastTitle': pattern.get('podcast_title'),
        'isActive': bool(pattern.get('is_active')),
        'confirmationCount': pattern.get('confirmation_count') or 0,
        'falsePositiveCount': pattern.get('false_positive_count') or 0,
        'lastMatchedAt': pattern.get('last_matched_at'),
        'createdAt': pattern.get('created_at'),
    }


def _common_view(s: dict, owner_key: str, owner_field: str) -> dict:
    return {
        'id': s['id'],
        'runId': s.get('run_id'),
        owner_key: s[owner_field],
        'kind': s['kind'],
        'status': s['status'],
        'confidence': s.get('confidence'),
        'reasons': s.get('reasons') or [],
        'payload': _camelize(s.get('payload') or {}),
        'before': _camelize(s.get('before')),
        'applied': _camelize(s.get('applied')),
        'createdAt': s.get('created_at'),
        'reviewedAt': s.get('reviewed_at'),
    }


def _suggestion_view(s: dict) -> dict:
    view = _common_view(s, 'patternId', 'pattern_id')
    if 'pattern' in s:
        view['pattern'] = _pattern_summary_view(s['pattern'])
    view.update(fingerprint_response_fields(s.get('fingerprint_outcomes') or []))
    return view


# Keys older stored suggestions still carry from when a merge also moved tags.
_RETIRED_PAYLOAD_KEYS = {'payload': 'gained_tags', 'applied': 'added_tags'}


def _without_retired_tag_keys(s: dict) -> dict:
    """A copy of the suggestion with the tag keys of old stored rows left out."""
    out = {**s}
    for section, key in _RETIRED_PAYLOAD_KEYS.items():
        if isinstance(s.get(section), dict):
            out[section] = {k: v for k, v in s[section].items() if k != key}
    before = s.get('before')
    if isinstance(before, dict):
        out['before'] = {k: ({a: b for a, b in v.items() if a != 'tags'} if isinstance(v, dict) else v)
                         for k, v in before.items()}
    return out


def _sponsor_suggestion_view(s: dict) -> dict:
    view = _common_view(_without_retired_tag_keys(s), 'sponsorId', 'sponsor_id')
    if 'sponsor' in s:
        view['sponsor'] = {'id': s['sponsor']['id'], 'name': s['sponsor']['name'],
                           'isActive': bool(s['sponsor']['is_active']),
                           'patternCount': s['sponsor']['pattern_count']}
    return view


def _run_view(r: dict) -> dict:
    return {
        'id': r['id'],
        'startedAt': r.get('started_at'),
        'finishedAt': r.get('finished_at'),
        'status': r.get('status'),
        'forced': bool(r.get('forced')),
        'trigger': r.get('trigger'),
        'model': r.get('model'),
        'provider': r.get('provider'),
        'credentialSlot': r.get('credential_slot'),
        'reviewedCount': r.get('reviewed_count') or 0,
        'suggestedCount': r.get('suggested_count') or 0,
        'skippedCount': r.get('skipped_count') or 0,
        'errorCount': r.get('error_count') or 0,
        'error': redact_error(r.get('error')),
    }


@api.route('/patterns/cleanup', methods=['GET'])
@log_request
def get_pattern_cleanup_status():
    db = get_database()
    latest = db.get_cleanup_runs(limit=1, triggers=SCHEDULED_TRIGGERS)
    finished = db.get_latest_finished_cleanup_run(triggers=SCHEDULED_TRIGGERS)
    view = cleanup_settings_view(db)
    running = pattern_cleanup.running_cleanup_run(db)
    view.update({
        'inProgress': running is not None or pattern_cleanup.is_selection_running(db),
        'run': {'id': running['id'], 'patternsDone': db.count_cleanup_checks_done(running['id'])} if running else None,
        'selection': pattern_cleanup.selection_view(db),
        'lastRun': latest[0]['started_at'] if latest else None,
        'lastError': redact_error((finished or {}).get('error')) or None,
        'lastSummary': _run_view(finished) if finished else None,
        'pending': db.get_cleanup_pending_counts(),
        'sponsorPending': db.get_sponsor_cleanup_pending_counts(),
    })
    return json_response(view)


def _selection_refusal(db, pattern_ids: list[int]):
    """An error response when a chosen pattern is missing or an AdSieve pattern the operator has not edited."""
    rows = db.get_ad_patterns_by_ids(pattern_ids)
    if any(i not in rows for i in pattern_ids):
        return coded_error_response('A chosen pattern does not exist', 400, 'pattern_not_found')
    if not all(pattern_cleanup.is_reviewable(rows[i]) for i in pattern_ids):
        return coded_error_response('Only your own patterns and edited AdSieve patterns can be reviewed', 400,
                                    'not_edited')
    return None


@api.route('/patterns/cleanup/run', methods=['POST'])
# A validation 400 does not consume the budget; only a started run or an in-progress conflict does.
@limiter.limit('6/hour', deduct_when=lambda response: response.status_code != 400)
@log_request
def run_pattern_cleanup():
    data = request.get_json(silent=True) if request.get_data() else {}
    if not isinstance(data, dict):
        return error_response('request body must be a JSON object', 400)
    force = data.get('force', False)
    if not isinstance(force, bool):
        return error_response('force must be a boolean', 400)
    pattern_ids = data.get('patternIds')
    if pattern_ids is not None:
        unique = coerce_int_ids(pattern_ids, strict=True)
        if unique is None or not 1 <= len(unique) <= pattern_cleanup.SELECTION_MAX_PATTERNS:
            return error_response(
                f'patternIds must be a list of 1 to {pattern_cleanup.SELECTION_MAX_PATTERNS} integers', 400)
        pattern_ids = unique
    require_llm('Pattern cleanup is unavailable while the LLM provider is set to None')
    db = get_database()
    if pattern_ids is not None:
        refusal = _selection_refusal(db, pattern_ids)
        if refusal is not None:
            return refusal
    if pattern_cleanup.is_selection_running(db):
        return error_response('cleanup_in_progress', 409)
    try:
        if pattern_ids is not None and len(pattern_ids) > pattern_cleanup.SELECTION_BATCH_SIZE:
            started = pattern_cleanup.start_selection_run(db, pattern_ids)
            run_id = started and started['runIds'][0]
        else:
            started = None
            run_id = pattern_cleanup.start_cleanup_run(
                db, force=force, trigger='manual', **({} if pattern_ids is None else {'pattern_ids': pattern_ids}))
    except pattern_cleanup.UnsupportedCleanupRouteError as error:
        return error_response(str(error), 400)
    if run_id is None:
        return error_response('cleanup_in_progress', 409)
    return json_response({'runId': run_id, **({'batches': started['totalBatches']} if started else {})}, 202)


@api.route('/patterns/cleanup/runs', methods=['GET'])
@log_request
def list_cleanup_runs():
    limit = max(1, min(100, request.args.get('limit', default=20, type=int) or 20))
    trigger = request.args.get('trigger')
    if trigger is not None and trigger not in (*SCHEDULED_TRIGGERS, NEW_PATTERNS_TRIGGER):
        return error_response('trigger must be schedule, manual or new_patterns', 400)
    runs = get_database().get_cleanup_runs(limit=limit, triggers=(trigger,) if trigger else SCHEDULED_TRIGGERS)
    return json_response({'runs': [_run_view(r) for r in runs]})


@api.route('/patterns/cleanup/suggestions', methods=['GET'])
@log_request
def list_cleanup_suggestions():
    status = request.args.get('status')
    kind = request.args.get('kind')
    if status is not None and status not in KNOWN_STATUSES:
        return error_response(f'status must be one of: {", ".join(KNOWN_STATUSES)}', 400)
    if kind is not None and kind not in KNOWN_KINDS:
        return error_response(f'kind must be one of: {", ".join(KNOWN_KINDS)}', 400)
    limit = max(1, min(200, request.args.get('limit', default=50, type=int) or 50))
    offset = max(0, request.args.get('offset', default=0, type=int) or 0)
    before_id = request.args.get('before_id', default=None, type=int)
    db = get_database()
    items = db.get_cleanup_suggestions(
        status=status, kind=kind, limit=limit, offset=offset, before_id=before_id)
    return json_response({'suggestions': [_suggestion_view(i) for i in items]})


def _resolve_suggestion_action(fn, suggestion_id, view=_suggestion_view):
    db = get_database()
    try:
        suggestion = fn(db, suggestion_id)
    except pattern_cleanup.SuggestionNotFoundError:
        return error_response('suggestion not found', 404)
    except pattern_cleanup.SuggestionStaleError:
        return error_response('stale_suggestion', 409)
    except pattern_cleanup.SuggestionStateError as e:
        return error_response('invalid_transition', 409, details=str(e) or None)
    return json_response(view(suggestion))


@api.route('/patterns/cleanup/suggestions/<int:suggestion_id>/approve', methods=['POST'])
@log_request
def approve_cleanup_suggestion(suggestion_id):
    return _resolve_suggestion_action(pattern_cleanup.apply_suggestion, suggestion_id)


@api.route('/patterns/cleanup/suggestions/<int:suggestion_id>/reject', methods=['POST'])
@log_request
def reject_cleanup_suggestion(suggestion_id):
    return _resolve_suggestion_action(pattern_cleanup.reject_suggestion, suggestion_id)


@api.route('/patterns/cleanup/suggestions/<int:suggestion_id>/undo', methods=['POST'])
@log_request
def undo_cleanup_suggestion(suggestion_id):
    return _resolve_suggestion_action(pattern_cleanup.undo_suggestion, suggestion_id)


@api.route('/patterns/cleanup/sponsor-suggestions', methods=['GET'])
@log_request
def list_sponsor_cleanup_suggestions():
    status = request.args.get('status')
    kind = request.args.get('kind')
    if status is not None and status not in KNOWN_STATUSES:
        return error_response(f'status must be one of: {", ".join(KNOWN_STATUSES)}', 400)
    if kind is not None and kind not in SPONSOR_KINDS:
        return error_response(f'kind must be one of: {", ".join(SPONSOR_KINDS)}', 400)
    limit = max(1, min(200, request.args.get('limit', default=50, type=int) or 50))
    offset = max(0, request.args.get('offset', default=0, type=int) or 0)
    before_id = request.args.get('before_id', default=None, type=int)
    items = get_database().get_sponsor_cleanup_suggestions(
        status=status, kind=kind, limit=limit, offset=offset, before_id=before_id)
    return json_response({'suggestions': [_sponsor_suggestion_view(i) for i in items]})


@api.route('/patterns/cleanup/sponsor-suggestions/<int:suggestion_id>/approve', methods=['POST'])
@log_request
def approve_sponsor_cleanup_suggestion(suggestion_id):
    return _resolve_suggestion_action(sponsor_cleanup.apply_suggestion, suggestion_id, _sponsor_suggestion_view)


@api.route('/patterns/cleanup/sponsor-suggestions/<int:suggestion_id>/reject', methods=['POST'])
@log_request
def reject_sponsor_cleanup_suggestion(suggestion_id):
    return _resolve_suggestion_action(sponsor_cleanup.reject_suggestion, suggestion_id, _sponsor_suggestion_view)


@api.route('/patterns/cleanup/sponsor-suggestions/<int:suggestion_id>/undo', methods=['POST'])
@log_request
def undo_sponsor_cleanup_suggestion(suggestion_id):
    return _resolve_suggestion_action(sponsor_cleanup.undo_suggestion, suggestion_id, _sponsor_suggestion_view)


@api.route('/patterns/cleanup/suggestions/bulk', methods=['POST'])
@log_request
def bulk_cleanup_suggestions():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return error_response('request body must be a JSON object', 400)
    ids = data.get('ids')
    action = data.get('action')
    if (not isinstance(ids, list) or not ids
            or any(not isinstance(i, int) or isinstance(i, bool) for i in ids)):
        return error_response('ids must be a non-empty array of integers', 400)
    if action not in ('approve', 'reject'):
        return error_response('action must be "approve" or "reject"', 400)
    db = get_database()
    fn = pattern_cleanup.apply_suggestion if action == 'approve' else pattern_cleanup.reject_suggestion
    results = []
    for sid in ids:
        try:
            suggestion = fn(db, sid)
            results.append({'id': sid, 'status': suggestion['status'],
                            **fingerprint_response_fields(suggestion.get('fingerprint_outcomes') or [])})
        except pattern_cleanup.SuggestionNotFoundError:
            results.append({'id': sid, 'error': 'not_found'})
        except pattern_cleanup.SuggestionStaleError:
            results.append({'id': sid, 'error': 'stale_suggestion'})
        except pattern_cleanup.SuggestionStateError:
            results.append({'id': sid, 'error': 'invalid_transition'})
    return json_response({'results': results})
