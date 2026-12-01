"""Sponsor routes: /sponsors/* and normalization endpoints."""
import json
import logging
import re

from flask import request

from api import (
    api, log_request, json_response, error_response,
    get_database, get_sponsor_service,
)
from config import SEGMENT_CATEGORIES

logger = logging.getLogger('podcast.api')


# ========== Sponsor Endpoints ==========

@api.route('/sponsors', methods=['GET'])
@log_request
def list_sponsors():
    """List all known sponsors. Optional ?tag=<tag> filter."""
    service = get_sponsor_service()
    include_inactive = request.args.get('include_inactive', 'false').lower() == 'true'
    tag = request.args.get('tag')

    if tag:
        sponsors = service.db.get_sponsors_by_tag(tag, active_only=not include_inactive)
    else:
        sponsors = service.db.get_known_sponsors(active_only=not include_inactive)

    # Parse JSON fields and attach pattern stats (one aggregate query for all)
    stats = service.db.get_sponsor_pattern_stats()
    result = []
    for s in sponsors:
        sponsor_data = _parse_sponsor_json(dict(s))
        _attach_pattern_stats(sponsor_data, stats.get(sponsor_data['id'], {}))
        result.append(sponsor_data)

    return json_response({'sponsors': result})


def _parse_sponsor_json(sponsor_data):
    """Deserialize the JSON-encoded aliases/common_ctas/tags columns in place."""
    if 'is_active' in sponsor_data:
        sponsor_data['is_active'] = bool(sponsor_data['is_active'])
    for field in ('aliases', 'common_ctas', 'tags'):
        if isinstance(sponsor_data.get(field), str):
            try:
                sponsor_data[field] = json.loads(sponsor_data[field])
            except json.JSONDecodeError:
                sponsor_data[field] = []
    return sponsor_data


def _attach_pattern_stats(sponsor_data, stats):
    """Set pattern_count / last_matched_at on a sponsor dict from a stats dict."""
    sponsor_data['pattern_count'] = stats.get('pattern_count', 0)
    sponsor_data['last_matched_at'] = stats.get('last_matched_at')
    return sponsor_data


@api.route('/sponsors/<int:sponsor_id>/tags', methods=['PUT'])
@log_request
def update_sponsor_tags(sponsor_id):
    """Update a sponsor's tags.

    Body: {tags: ['tag1', ...]}; each is validated against VALID_TAGS (includes 'universal')."""
    from utils.community_tags import valid_tags
    service = get_sponsor_service()
    sponsor = service.db.get_known_sponsor_by_id(sponsor_id)
    if not sponsor:
        return error_response('Sponsor not found', 404)
    data = request.get_json() or {}
    tags = data.get('tags')
    if not isinstance(tags, list):
        return error_response('tags must be a list of strings', 400)
    vt = valid_tags()
    bad = [t for t in tags if t not in vt]
    if bad:
        return error_response(f'unknown tags: {", ".join(bad)}', 400)
    service.db.update_known_sponsor(sponsor_id, tags=tags)
    service.invalidate_cache()
    return json_response({'sponsor_id': sponsor_id, 'tags': tags})


@api.route('/sponsors', methods=['POST'])
@log_request
def add_sponsor():
    """Add a new sponsor."""
    data = request.get_json()
    if not data or not data.get('name'):
        return error_response('Name is required', 400)

    segment = data.get('segment_category')
    if segment is not None and segment not in SEGMENT_CATEGORIES:
        return error_response('Invalid segment_category', 400)

    service = get_sponsor_service()

    # Check if sponsor already exists
    existing = service.db.find_sponsor_name_conflict(data['name'])
    if existing:
        return error_response(f"Sponsor '{data['name']}' already exists or is an alias of another sponsor", 409)

    sponsor_id = service.add_sponsor(
        name=data['name'],
        aliases=data.get('aliases', []),
        category=data.get('category'),
        segment_category=data.get('segment_category'),
    )

    return json_response({
        'message': 'Sponsor created',
        'id': sponsor_id
    }, 201)


@api.route('/sponsors/<int:sponsor_id>', methods=['GET'])
@log_request
def get_sponsor(sponsor_id):
    """Get a single sponsor by ID."""
    db = get_database()
    sponsor = db.get_known_sponsor_by_id(sponsor_id)

    if not sponsor:
        return error_response('Sponsor not found', 404)

    sponsor_data = _parse_sponsor_json(dict(sponsor))
    _attach_pattern_stats(sponsor_data, db.get_sponsor_pattern_stats_by_id(sponsor_id))

    return json_response(sponsor_data)


@api.route('/sponsors/<int:sponsor_id>', methods=['PUT'])
@log_request
def update_sponsor(sponsor_id):
    """Update a sponsor."""
    data = request.get_json()
    if not data:
        return error_response('No data provided', 400)
    segment = data.get('segment_category')
    if segment is not None and segment not in SEGMENT_CATEGORIES:
        return error_response('Invalid segment_category', 400)

    service = get_sponsor_service()

    # Check sponsor exists
    existing = service.db.get_known_sponsor_by_id(sponsor_id)
    if not existing:
        return error_response('Sponsor not found', 404)

    if isinstance(data.get('name'), str) and service.db.find_sponsor_name_conflict(data['name'], exclude_id=sponsor_id):
        return error_response(f"Sponsor '{data['name']}' already exists or is an alias of another sponsor", 409)

    success = service.update_sponsor(sponsor_id, **data)

    if success:
        return json_response({'message': 'Sponsor updated'})
    return error_response('No valid fields to update', 400)


@api.route('/sponsors/<int:sponsor_id>', methods=['DELETE'])
@log_request
def delete_sponsor(sponsor_id):
    """Permanently delete a sponsor. Linked patterns are unlinked, not deleted."""
    service = get_sponsor_service()

    deleted, unlinked = service.delete_sponsor(sponsor_id)

    if deleted:
        return json_response({'message': 'Sponsor deleted', 'unlinkedPatterns': unlinked})
    return error_response('Sponsor not found', 404)


# ========== Normalization Endpoints ==========

# Storage column -> v2 API field. Storage column names stay untouched
# so operators can still back up / restore the raw DB schema.
_LEGACY_TO_V2 = {'pattern': 'terms', 'replacement': 'canonical'}
_V2_TO_LEGACY = {v: k for k, v in _LEGACY_TO_V2.items()}


def _to_normalization_v2(row):
    if not row:
        return row
    out = dict(row)
    if 'is_active' in out:
        out['is_active'] = bool(out['is_active'])
    for legacy, v2 in _LEGACY_TO_V2.items():
        if legacy in out and v2 not in out:
            out[v2] = out.pop(legacy)
    return out


def _from_normalization_v2(data):
    if not data:
        return data
    out = dict(data)
    for v2, legacy in _V2_TO_LEGACY.items():
        if v2 in out and legacy not in out:
            out[legacy] = out.pop(v2)
    return out


@api.route('/sponsors/normalizations', methods=['GET'])
@log_request
def list_normalizations():
    """List all sponsor normalizations."""
    service = get_sponsor_service()
    category = request.args.get('category')
    include_inactive = request.args.get('include_inactive', 'false').lower() == 'true'

    raw = service.db.get_sponsor_normalizations(
        category=category,
        active_only=not include_inactive
    )
    normalizations = [_to_normalization_v2(r) for r in raw]

    return json_response({'normalizations': normalizations})


@api.route('/sponsors/normalizations', methods=['POST'])
@log_request
def add_normalization():
    """Add a new normalization: v2 ``{terms, canonical, category}``, or legacy
    ``{pattern, replacement}`` (accepted for back-compat, logged as deprecated)."""
    data = request.get_json()
    if not data:
        return error_response('No data provided', 400)

    if 'pattern' in data or 'replacement' in data:
        logger.info("Normalization endpoint received deprecated {pattern,replacement} fields; translate to {terms,canonical}")
    data = _from_normalization_v2(data)

    required = ['pattern', 'replacement', 'category']
    missing = [f for f in required if not data.get(f)]
    if missing:
        canonical_missing = [_LEGACY_TO_V2.get(f, f) for f in missing]
        return error_response(f"Missing required fields: {', '.join(canonical_missing)}", 400)

    if data['category'] not in ('sponsor', 'url', 'number', 'phrase'):
        return error_response("Category must be one of: sponsor, url, number, phrase", 400)

    try:
        re.compile(data['pattern'])
    except re.error as e:
        return error_response(f"Invalid regex in 'terms': {e}", 400)

    service = get_sponsor_service()

    norm_id = service.add_normalization(
        pattern=data['pattern'],
        replacement=data['replacement'],
        category=data['category']
    )

    return json_response({
        'message': 'Normalization created',
        'id': norm_id
    }, 201)


@api.route('/sponsors/normalizations/<int:norm_id>', methods=['PUT'])
@log_request
def update_normalization(norm_id):
    """Update a normalization: v2 ``{terms, canonical, category}`` or legacy ``{pattern, replacement, category}``."""
    data = request.get_json()
    if not data:
        return error_response('No data provided', 400)

    if 'pattern' in data or 'replacement' in data:
        logger.info("Normalization PUT received deprecated {pattern,replacement} fields")
    data = _from_normalization_v2(data)

    if 'pattern' in data:
        try:
            re.compile(data['pattern'])
        except re.error as e:
            return error_response(f"Invalid regex in 'terms': {e}", 400)

    if 'category' in data and data['category'] not in ('sponsor', 'url', 'number', 'phrase'):
        return error_response("Category must be one of: sponsor, url, number, phrase", 400)

    service = get_sponsor_service()
    success = service.update_normalization(norm_id, **data)

    if success:
        return json_response({'message': 'Normalization updated'})
    return error_response('Normalization not found or no valid fields', 404)


@api.route('/sponsors/normalizations/<int:norm_id>', methods=['DELETE'])
@log_request
def delete_normalization(norm_id):
    """Delete (deactivate) a normalization."""
    service = get_sponsor_service()

    success = service.delete_normalization(norm_id)

    if success:
        return json_response({'message': 'Normalization deleted'})
    return error_response('Normalization not found', 404)


# Tag vocabulary moved to src/api/tags.py
