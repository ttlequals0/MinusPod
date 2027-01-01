"""Pattern routes: /patterns/* endpoints and corrections."""
import copy
import json
import logging
import math
import time
from datetime import datetime, timedelta, timezone
from itertools import combinations

from config import (
    DEFAULT_SEGMENT_CATEGORY, MIN_AD_DURATION, SEGMENT_CATEGORIES, SEGMENT_CATEGORY_LABELS,
    count_pending_review, is_keep_like, is_pending_review, is_queued, resolve_max_ad_duration_confirmed,
    resolve_held_widen_seconds, resolve_max_boundary_shift,
    SNIPPET_EXCLUDED_HOLD_REASONS, SNIPPET_EXCLUDED_SQL, SNIPPET_EXCLUDED_SQL_PARAMS,
    SNIPPET_EXCLUDED_STAGE_REASONS,
)
from utils import preview_cache
from database.ad_scope import PlatformScopeNotReady, UnknownPlatform, validate_platform_scope
from database.fingerprint_cleanup import delete_pattern_dependents
from database.fingerprint_matches import fingerprint_member_pattern_ids
from database.podcasts import MAX_NETWORK_ID_CHARS
from utils.markers import (
    clip_merge_spans, covers_most_of_match, find_marker_in_list, fresh_confirms, held_review_window, learned_pattern_source, learning_bounds,
    parse_ad_markers,
    recorded_member_spans, restore_merge_spans, spans_match, stash_merge_spans)
from utils.correction_guard import MIN_CORRECTION_SPAN_S
from utils.time import utc_now_iso, utc_now, parse_iso_datetime
from utils.community_tags import PATTERN_SOURCE_COMMUNITY, PATTERN_SOURCE_LOCAL, PATTERN_SOURCE_SPONSORBLOCK
from utils.constants import EpisodeStatus, canonical_sponsor_key
from utils.int_ids import coerce_int_ids
from utils.json_fields import decode_json_list
from community_text_rules import validate_name_chars, validate_sponsor_text, validate_text_fields
import community_consent
from community_export import SHOW_TIER_CATEGORIES, check_readiness
from community_submit import body_from_payload
from community_votes import VoteError, cast_vote, downvote_offer, upvote_confirmed_match
from pattern_cleanup import unused_days_setting
from sponsor_normalize import find_known_sponsor, get_or_create_known_sponsor
from pattern_service import PatternService, compute_pattern_trust
from youtube import sponsorblock_vote as sbv
from pattern_variants import derive_intro_outro, merge_variants
from pattern_clusters import merge_suggestions
from split_planning import build_split_pieces
from utils.pattern_edit import edit_state
from utils.pattern_merge import is_local_only, is_own, merge_refusal, merged_source, source_of
from utils.pattern_tiers import TIER_NAMES
from utils.pattern_scope import PATTERN_SCOPES, network_for_network_scope
from utils.pattern_similarity import VARIANT_THRESHOLD, canonicalize_for_dedupe, similarity
from utils.text import (
    BOUNDARY_SNAP_TOLERANCE_S, extract_timed_spans_in_range,
    parse_transcript_segments,
)
from pattern_audio import (
    EpisodeAudio, carry_audio_to_children, own_template_spans, rebuild_audio_source,
    store_pattern_audio, store_patterns_audio, timed_words, unresolved_audio_outcomes,
)
from text_pattern_matcher import (
    bounded_segment_texts, split_template_text, can_split_pattern, MAX_PATTERN_CHARS,
    TextPatternMatcher, text_share_duration,
)

from flask import request

from api import (
    api, limiter, log_request, json_response, error_response, coded_error_response,
    get_database, extract_transcript_segment, extract_sponsor_from_text,
)

logger = logging.getLogger('podcast.api')

NO_AUDIO_SUMMARY = {'state': 'none', 'available': False, 'matchCount': 0, 'meanSimilarity': None}
# 64-bit bound keeps an oversized id a 404 instead of an SQLite overflow.
PATTERN_ROUTE = '/patterns/<int(max=9223372036854775807):pattern_id>'
SLOW_CONFIRM_S = 1.0


# ========== Pattern & Correction Endpoints ==========

@api.route('/patterns', methods=['GET'])
@log_request
def list_patterns():
    """List ad patterns. Query: scope (all|global|network|platform|podcast, default all), podcast_id,
    network_id, active_only (bool; 'active' is a legacy alias), source (local|community|imported|sponsorblock).
    """
    from utils.community_tags import PATTERN_SOURCES
    db = get_database()

    scope = request.args.get('scope')
    podcast_id = request.args.get('podcast_id')
    network_id = request.args.get('network_id')
    active_only_param = request.args.get('active_only', request.args.get('active'))
    active_only = (active_only_param or 'false').lower() == 'true'
    source = request.args.get('source')
    if source and source not in PATTERN_SOURCES:
        source = None  # ignore garbage values rather than 400; preserves prior behavior

    patterns = db.get_ad_patterns(
        scope=scope,
        podcast_id=podcast_id,
        network_id=network_id,
        active_only=active_only,
        source=source,
    )
    now = utc_now()
    audio = db.get_audio_summaries([p['id'] for p in patterns])
    for pattern in patterns:
        pattern['audio'] = audio.get(pattern['id'], NO_AUDIO_SUMMARY)
        # Matcher-only join columns; the list response does not carry them.
        pattern.pop('sponsor_active', None)
        _normalise_flags(pattern)
        pattern['trust'] = compute_pattern_trust(pattern, now)
        pattern['can_split'] = can_split_pattern(pattern)
        pattern['adsieveEditState'] = edit_state(pattern)

    return json_response({'patterns': patterns})


@api.route('/patterns/stats', methods=['GET'])
@log_request
def get_pattern_stats():
    """Get pattern statistics for audit purposes."""
    db = get_database()
    patterns = db.get_ad_patterns(active_only=False)

    # Calculate stats
    stats = {
        'total': len(patterns),
        'active': 0,
        'inactive': 0,
        'by_scope': dict.fromkeys(PATTERN_SCOPES, 0),
        'no_sponsor': 0,
        'never_matched': 0,
        'stale_count': 0,
        'high_false_positive_count': 0,
        'stale_patterns': [],
        'no_sponsor_patterns': [],
        'high_false_positive_patterns': [],
    }

    stale_threshold = datetime.now(timezone.utc) - timedelta(days=30)

    for p in patterns:
        # Active/inactive
        if p.get('is_active', True):
            stats['active'] += 1
        else:
            stats['inactive'] += 1

        # By scope
        scope = p.get('scope', 'podcast')
        if scope in stats['by_scope']:
            stats['by_scope'][scope] += 1

        # No sponsor (Unknown); a show-tier pattern has none by design
        if not p.get('sponsor') and p.get('category') not in SHOW_TIER_CATEGORIES:
            stats['no_sponsor'] += 1
            stats['no_sponsor_patterns'].append({
                'id': p['id'],
                'scope': p.get('scope'),
                'podcast_name': p.get('podcast_name'),
                'created_at': p.get('created_at'),
                'text_preview': (p.get('text_template') or '')[:100]
            })

        # Never matched
        if p.get('confirmation_count', 0) == 0:
            stats['never_matched'] += 1

        # Stale (not matched in 30+ days)
        last_matched = p.get('last_matched_at')
        if last_matched:
            try:
                last_date = parse_iso_datetime(last_matched)
                if last_date < stale_threshold:
                    stats['stale_count'] += 1
                    stats['stale_patterns'].append({
                        'id': p['id'],
                        'sponsor': p.get('sponsor'),
                        'last_matched_at': last_matched,
                        'confirmation_count': p.get('confirmation_count', 0)
                    })
            except (ValueError, TypeError):
                pass

        # High false positives (more FPs than confirmations)
        fp_count = p.get('false_positive_count', 0)
        conf_count = p.get('confirmation_count', 0)
        if fp_count > 0 and fp_count >= conf_count:
            stats['high_false_positive_count'] += 1
            stats['high_false_positive_patterns'].append({
                'id': p['id'],
                'sponsor': p.get('sponsor'),
                'confirmation_count': conf_count,
                'false_positive_count': fp_count
            })

    # Limit list sizes for response
    stats['stale_patterns'] = stats['stale_patterns'][:20]
    stats['no_sponsor_patterns'] = stats['no_sponsor_patterns'][:20]
    stats['high_false_positive_patterns'] = stats['high_false_positive_patterns'][:20]

    return json_response(stats)


@api.route('/patterns/corrections/unresolved', methods=['GET'])
@log_request
def list_unresolved_corrections():
    return json_response(get_database().get_unresolved_corrections())


@api.route('/patterns/corrections/<int:correction_id>/assign', methods=['POST'])
@log_request
def assign_unresolved_correction(correction_id):
    data = request.get_json(silent=True) or {}
    slug = data.get('slug')
    if not isinstance(slug, str) or not slug or data.get('confirm') is not True:
        return error_response('slug and confirm=true are required', 400)
    result = get_database().assign_unresolved_correction(correction_id, slug)
    if result == 'missing':
        return error_response('Correction not found', 404)
    if result == 'assigned':
        return error_response('Correction was already assigned', 409)
    if result == 'invalid_feed':
        return error_response('Feed does not contain this episode', 400)
    return json_response({'assigned': True, 'correctionId': correction_id, 'slug': slug})


@api.route('/patterns/corrections/<int:correction_id>', methods=['DELETE'])
@log_request
def delete_unresolved_correction(correction_id):
    result = get_database().delete_unresolved_correction(correction_id)
    if result == 'missing':
        return error_response('Correction not found', 404)
    if result == 'assigned':
        return error_response('Assigned corrections cannot be deleted here', 409)
    return json_response({'deleted': True, 'correctionId': correction_id})


@api.route('/patterns/corrections/unresolved/bulk', methods=['POST'])
@log_request
def bulk_unresolved_corrections():
    data = request.get_json(silent=True) or {}
    correction_ids = data.get('correctionIds')
    action = data.get('action')
    if (not isinstance(correction_ids, list) or not 1 <= len(correction_ids) <= 500
            or len(set(correction_ids)) != len(correction_ids)
            or any(isinstance(item, bool) or not isinstance(item, int) or item < 1 for item in correction_ids)):
        return error_response('correctionIds must contain 1 to 500 unique positive integers', 400)
    if data.get('confirm') is not True:
        return error_response('confirm=true is required', 400)
    db = get_database()
    if action == 'delete':
        result = db.bulk_delete_unresolved_corrections(correction_ids)
    elif action == 'assign':
        slug = data.get('slug')
        if not isinstance(slug, str) or not slug:
            return error_response('slug is required for assignment', 400)
        result = db.bulk_assign_unresolved_corrections(correction_ids, slug)
    else:
        return error_response('action must be assign or delete', 400)
    if result == 'invalid_feed':
        return error_response('Feed does not prove every selected correction', 409)
    if result == 'stale':
        return error_response('Selected corrections changed. Refresh and try again.', 409)
    return json_response({'action': action, 'correctionIds': correction_ids})


@api.route('/patterns/health', methods=['GET'])
@log_request
def get_pattern_health():
    """Check pattern health: templates over reasonable lengths likely contain merged ads and
    will never match."""
    db = get_database()
    patterns = db.get_ad_patterns(active_only=True)

    # Thresholds for identifying problematic patterns
    OVERSIZED_THRESHOLD = 2500  # Chars - patterns this large rarely match
    VERY_OVERSIZED_THRESHOLD = 3500  # Chars - almost certainly contaminated

    issues = []
    for p in patterns:
        template = p.get('text_template', '')
        template_len = len(template) if template else 0

        if template_len > OVERSIZED_THRESHOLD:
            severity = 'critical' if template_len > VERY_OVERSIZED_THRESHOLD else 'warning'
            issues.append({
                'id': p['id'],
                'sponsor': p.get('sponsor'),
                'podcast_id': p.get('podcast_id'),
                'podcast_name': p.get('podcast_name'),
                'template_len': template_len,
                'confirmation_count': p.get('confirmation_count', 0),
                'severity': severity,
                'issue': 'oversized',
                'recommendation': 'delete' if severity == 'critical' else 'review'
            })

    # Sort by template_len descending (worst first)
    issues.sort(key=lambda x: x['template_len'], reverse=True)

    healthy_count = len(patterns) - len(issues)
    return json_response({
        'total_patterns': len(patterns),
        'healthy': healthy_count,
        'issues_count': len(issues),
        'critical_count': sum(1 for i in issues if i['severity'] == 'critical'),
        'warning_count': sum(1 for i in issues if i['severity'] == 'warning'),
        'issues': issues[:50]  # Limit response size
    })


@api.route('/patterns/contaminated', methods=['GET'])
@log_request
def get_contaminated_patterns():
    """Find patterns with multiple ad transition phrases (likely merged multi-sponsor ads) that could be split."""
    from text_pattern_matcher import find_transition_offsets

    db = get_database()
    patterns = db.get_ad_patterns(active_only=True)
    contaminated = []

    for pattern in patterns:
        text = pattern.get('text_template') or ''
        # Positions, not phrase-list entries: nested phrases scored a clean
        # pattern as contaminated, and the split it then recommended returned
        # "nothing to split", so the list never emptied.
        transition_count = len(find_transition_offsets(text))

        if transition_count > 1:
            contaminated.append({
                'id': pattern['id'],
                'sponsor': pattern.get('sponsor'),
                'podcast_id': pattern.get('podcast_id'),
                'text_length': len(pattern.get('text_template', '')),
                'transition_count': transition_count,
                'scope': pattern.get('scope')
            })

    return json_response({
        'count': len(contaminated),
        'patterns': contaminated
    })


@api.route(PATTERN_ROUTE + '/split', methods=['POST'])
@log_request
def split_pattern(pattern_id):
    """Split a contaminated multi-sponsor pattern into single-sponsor patterns.

    Uses TextPatternMatcher.split_pattern() to detect transition phrases; the original is
    disabled after a successful split.
    """

    db = get_database()
    matcher = TextPatternMatcher(db=db)
    before = db.get_ad_pattern_by_id(pattern_id)
    source, audio_wanted = rebuild_audio_source(
        db, db.get_connection(), pattern_id, prefer_text=(before or {}).get('text_template'))
    new_ids = matcher.split_pattern(pattern_id)

    if not new_ids:
        return error_response(
            f'Pattern {pattern_id} not found or has nothing to split',
            400
        )

    outcomes = (unresolved_audio_outcomes(pattern_id) if audio_wanted and source is None
                else carry_audio_to_children(db, source, new_ids))
    return json_response({
        'success': True,
        'original_pattern_id': pattern_id,
        'new_pattern_ids': new_ids,
        'message': f'Split into {len(new_ids)} patterns',
        **fingerprint_response_fields(outcomes),
    })


def _normalise_flags(pattern: dict) -> None:
    """The stored 0/1 and epoch columns as the booleans the API returns."""
    pattern['is_active'] = bool(pattern.get('is_active'))
    pattern['cleanup_queued'] = is_queued(pattern)


def _pattern_view(db, pattern: dict) -> dict:
    """A stored pattern row as the single-pattern routes return it."""
    _normalise_flags(pattern)
    pattern['audio'] = db.get_audio_summaries([pattern['id']]).get(pattern['id'], NO_AUDIO_SUMMARY)
    pattern['adsieveEditState'] = edit_state(pattern)
    return pattern


@api.route(PATTERN_ROUTE, methods=['GET'])
@log_request
def get_pattern(pattern_id):
    """Get a single pattern by ID."""
    db = get_database()

    pattern = db.get_ad_pattern_by_id(pattern_id)

    if not pattern:
        return error_response('Pattern not found', 404)

    return json_response(_pattern_view(db, pattern))


def _upgrade_incomplete_response():
    return coded_error_response(
        'Platform scope is not available yet: the patterns table upgrade has not completed. '
        'Check the startup log.', 409, 'patterns_upgrade_incomplete')


def _unknown_platform_error(dai_platform):
    return error_response(f"daiPlatform '{dai_platform}' is not a known ad platform", 400)


def _platform_scope_update(db, pattern, updates, given):
    """Validate a platform-scope change in place; returns an error response or None."""
    scope = updates.get('scope', pattern.get('scope'))
    if given is not None and scope != 'platform':
        return error_response("daiPlatform only applies to scope 'platform'", 400)
    if scope != 'platform' or not ('scope' in updates or given is not None):
        return None
    try:
        updates['dai_platform'] = validate_platform_scope(
            db, given if given is not None else pattern.get('dai_platform') or '')
    except PlatformScopeNotReady:
        return _upgrade_incomplete_response()
    except UnknownPlatform as e:
        if not isinstance(e.value, str):
            return error_response('daiPlatform must be a string', 400)
        return _unknown_platform_error(e.value.strip())
    return None


@api.route(PATTERN_ROUTE, methods=['PUT'])
@log_request
def update_pattern(pattern_id):
    """Update a pattern."""
    db = get_database()

    data = request.get_json()
    if not data:
        return error_response('No data provided', 400)

    pattern = db.get_ad_pattern_by_id(pattern_id)
    if not pattern:
        return error_response('Pattern not found', 404)

    # Allowed fields. Clients still pass `sponsor` (text); we resolve to
    # sponsor_id via the helper so all sponsor writes flow through one place.
    allowed = {'text_template', 'sponsor', 'intro_variants', 'outro_variants',
               'is_active', 'disabled_reason', 'scope', 'category'}

    updates = {k: v for k, v in data.items() if k in allowed}

    if 'scope' in updates and updates['scope'] not in PATTERN_SCOPES:
        return error_response(f"scope must be one of {', '.join(PATTERN_SCOPES)}", 400)

    platform_error = _platform_scope_update(db, pattern, updates, data.get('daiPlatform'))
    if platform_error:
        return platform_error

    if updates.get('scope') == 'network':
        given = data.get('networkId')
        if given is None:
            network_id = network_for_network_scope(db, pattern)
            if network_id is None:
                return error_response(
                    'Network scope needs a network: the pattern has no feed with a network, so send networkId', 400)
        else:
            network_id = given.strip() if isinstance(given, str) else ''
            if not network_id:
                return error_response('networkId must be a non-empty string', 400)
            if len(network_id) > MAX_NETWORK_ID_CHARS:
                return error_response(f'networkId must be at most {MAX_NETWORK_ID_CHARS} characters', 400)
        updates['network_id'] = network_id

    # Category decides the pattern's segment action at detection time
    # (e.g. cross_promo resolving to keep); null clears it back to the
    # default-remove path.
    if 'category' in updates:
        if updates['category'] is not None and \
                updates['category'] not in SEGMENT_CATEGORIES:
            return error_response('Invalid category', 400)

    if 'sponsor' in updates:
        sponsor_text = updates.pop('sponsor')
        if sponsor_text:
            sponsor_id = get_or_create_known_sponsor(db, sponsor_text)
            if sponsor_id is None:
                return error_response('Invalid sponsor name', 400)
            updates['sponsor_id'] = sponsor_id
        else:
            updates['sponsor_id'] = None

    if updates:
        # Auto-protect community patterns from being clobbered by the next
        # auto-sync when the user edits them in the UI.
        if (pattern.get('source') or PATTERN_SOURCE_LOCAL) == PATTERN_SOURCE_COMMUNITY:
            updates.setdefault('protected_from_sync', 1)
        db.update_ad_pattern(pattern_id, **updates)
        for sponsor_id in {pattern.get('sponsor_id'), updates.get('sponsor_id')}:
            db.mark_sponsor_local(sponsor_id)
        return json_response({'message': 'Pattern updated'})

    return error_response('No valid fields provided', 400)


@api.route(PATTERN_ROUTE, methods=['DELETE'])
@log_request
def delete_pattern(pattern_id):
    """Delete a pattern."""
    db = get_database()

    pattern = db.get_ad_pattern_by_id(pattern_id)
    if not pattern:
        return error_response('Pattern not found', 404)

    db.delete_ad_pattern(pattern_id)
    preview_cache.drop_cached_slices(pattern_id)
    return json_response({'message': 'Pattern deleted'})


@api.route('/patterns/deduplicate', methods=['POST'])
@log_request
def deduplicate_patterns():
    """Manually trigger pattern deduplication."""
    db = get_database()

    try:
        removed = db.deduplicate_patterns()
        return json_response({
            'message': f'Removed {removed} duplicate patterns',
            'removed_count': removed
        })
    except Exception:
        logger.exception("Deduplication failed")
        return error_response('Deduplication failed', 500)


@api.route('/patterns/merge-suggestions', methods=['GET'])
@log_request
def get_merge_suggestions():
    """Same-sponsor pattern clusters that could fold into one row (#399).
    Clusters are cached server-side per sponsor group; own (local and imported) patterns only."""
    db = get_database()
    patterns = db.get_ad_patterns(active_only=True, own_only=True)
    by_id = {p['id']: p for p in patterns}

    enriched = []
    for s in merge_suggestions(patterns):
        members = [by_id[i] for i in s['pattern_ids'] if i in by_id]
        # The variant arrays a fold would produce, so the UI can preview it
        # without recomputing anything.
        intro_variants, outro_variants = merge_variants(members)
        enriched.append({
            **s,
            'members': [
                {
                    'id': m['id'],
                    'text_template': (m.get('text_template') or '')[:300],
                    'confirmation_count': m.get('confirmation_count', 0),
                    'false_positive_count': m.get('false_positive_count', 0),
                    'category': m.get('category'),
                    'source': source_of(m),
                }
                for m in members
            ],
            'result_intro_variant_count': len(intro_variants),
            'result_outro_variant_count': len(outro_variants),
        })
    return json_response({'suggestions': enriched})


@api.route('/patterns/merge', methods=['POST'])
@log_request
def merge_patterns():
    """Merge multiple patterns into one. Body: {"keep_id": int, "merge_ids": [int, ...]}."""
    db = get_database()

    data = request.get_json()
    if not data:
        return error_response('No data provided', 400)

    keep_id = data.get('keep_id')
    merge_ids = data.get('merge_ids', [])

    if not keep_id or not merge_ids:
        return error_response('Missing keep_id or merge_ids', 400)

    # Validate patterns exist
    keep_pattern = db.get_ad_pattern_by_id(keep_id)
    if not keep_pattern:
        return error_response(f'Pattern {keep_id} not found', 404)

    # Fetch the folded rows once; every one must share the kept pattern's
    # sponsor (folding different sponsors would make the survivor match
    # unrelated ads). sponsor_id None == None is allowed.
    keep_sponsor_id = keep_pattern.get('sponsor_id')
    merge_patterns_list = []
    for merge_id in merge_ids:
        if merge_id == keep_id:
            continue
        pattern = db.get_ad_pattern_by_id(merge_id)
        if not pattern:
            return error_response(f'Pattern {merge_id} not found', 404)
        if pattern.get('sponsor_id') != keep_sponsor_id:
            return error_response('Cannot merge patterns with different sponsors', 400)
        merge_patterns_list.append(pattern)

    merge_id_list = [p['id'] for p in merge_patterns_list]
    if not merge_id_list:
        return error_response('No distinct patterns to merge', 400)
    refusal = merge_refusal(keep_pattern, *merge_patterns_list)
    if refusal:
        return error_response(refusal, 409)

    # Advisory only: warn (do not block) when the hand-picked set contains a
    # pair below the variant-similarity threshold. The user may be folding
    # genuinely different reads of the same sponsor on purpose.
    all_patterns = [keep_pattern] + merge_patterns_list
    canon = [
        canonicalize_for_dedupe(p.get('text_template') or '', p.get('source_language'))
        for p in all_patterns
    ]
    low_similarity = any(
        similarity(a, b) < VARIANT_THRESHOLD for a, b in combinations(canon, 2)
    )

    # Sum up confirmation and false positive counts
    total_confirmations = keep_pattern.get('confirmation_count', 0)
    total_false_positives = keep_pattern.get('false_positive_count', 0)
    for pattern in merge_patterns_list:
        total_confirmations += pattern.get('confirmation_count', 0)
        total_false_positives += pattern.get('false_positive_count', 0)

    # Fold every read's intro/outro into the kept row. Its text_template stays canonical, so
    # its audio fingerprint (keyed to that text) stays valid; folded templates become variants.
    # Computed before the transaction (pure, no DB writes).
    intro_variants, outro_variants = merge_variants(all_patterns)

    try:
        # One atomic transaction: the stat/variant update, corrections move, and
        # both deletes commit together, and the context manager rolls back on any
        # exception (api-settings-patterns-5).
        with db.transaction() as conn:
            db._update_ad_pattern_conn(conn, keep_id,
                confirmation_count=total_confirmations,
                false_positive_count=total_false_positives,
                intro_variants=intro_variants,
                outro_variants=outro_variants,
                source=merged_source(*all_patterns, default=source_of(keep_pattern)),
            )

            placeholders = ','.join('?' * len(merge_id_list))
            # Move corrections to kept pattern
            conn.execute(
                f'''UPDATE pattern_corrections
                    SET pattern_id = ?
                    WHERE pattern_id IN ({placeholders})''',  # noqa: S608  # identifiers allowlisted, values bound
                [keep_id] + merge_id_list
            )
            # A folded row's fingerprint is the audio hash of ITS read, not the
            # kept row's, so drop it rather than attach audio the kept row does
            # not describe. Explicit: the FK cascade is per-connection.
            delete_pattern_dependents(conn, merge_id_list)
            # Delete merged patterns
            conn.execute(
                f'''DELETE FROM ad_patterns WHERE id IN ({placeholders})''',  # noqa: S608  # identifiers allowlisted, values bound
                merge_id_list
            )
        preview_cache.drop_cached_slices(merge_id_list)

        resp = {
            'message': f'Merged {len(merge_id_list)} patterns into pattern {keep_id}',
            'kept_pattern_id': keep_id,
            'merged_count': len(merge_id_list),
            'total_confirmations': total_confirmations,
            'total_false_positives': total_false_positives,
            'intro_variant_count': len(intro_variants),
            'outro_variant_count': len(outro_variants),
        }
        if low_similarity:
            resp['warning'] = (
                'Some selected patterns are less than 75% similar; '
                'they may be different ad reads.'
            )
        return json_response(resp)
    except Exception:
        logger.exception("Pattern merge failed")
        return error_response('Merge failed', 500)


# First reason present across a request's patterns wins.
FINGERPRINT_SKIP_PRECEDENCE = (
    'audio_removed', 'fingerprint_exists', 'span_covers_multiple_patterns', 'span_not_found',
    'original_not_retained', 'audio_turned_off', 'segment_too_short', 'not_distinctive', 'fingerprint_failed',
)


def fingerprint_response_fields(outcomes):
    """fingerprintStored and, when false, the first skipped reason by precedence; empty when no pattern was involved."""
    if not outcomes:
        return {}
    if any(result.stored for _, result in outcomes):
        return {'fingerprintStored': True}
    reasons = {result.skipped_reason for _, result in outcomes}
    return {'fingerprintStored': False,
            'fingerprintSkippedReason': next(
                (r for r in FINGERPRINT_SKIP_PRECEDENCE if r in reasons), 'fingerprint_failed')}


def _reviewed_pattern_ids(marker, marker_pattern_id):
    """The marker's own pattern id and the pattern of every fingerprint member it merged."""
    ids = fingerprint_member_pattern_ids(marker) if marker else []
    return list(dict.fromkeys([*([marker_pattern_id] if marker_pattern_id else []), *ids]))


def _reject_fingerprint_matches(db, pattern_ids, slug, episode_id, start, end):
    """Reject the audio match each pattern recorded for the span; never raises."""
    for pattern_id in pattern_ids:
        try:
            db.mark_fingerprint_match_rejected(pattern_id, slug, episode_id, start, end)
        except Exception as e:
            logger.warning(f"Could not reject the fingerprint match of pattern {pattern_id}: {e}")


def _restore_rejected_matches(db, slug, episode_id, start, end):
    """Un-reject every audio match of the episode that the span covers, whatever its pattern; never raises."""
    try:
        db.unreject_fingerprint_matches_in_span(slug, episode_id, start, end)
    except Exception as e:
        logger.warning(f"Could not restore the rejected fingerprint matches of {slug}/{episode_id}: {e}")


def _validate_create_correction_input(data):
    """Parse and validate the `create` correction payload.
    Returns (parsed_dict, error_response); parsed_dict has start, end, sponsor_text,
    text_template, reason, scope."""
    start = data.get('start')
    end = data.get('end')
    sponsor_text, sponsor_error = _modal_sponsor(data)
    if sponsor_error:
        return None, sponsor_error
    text_template = (data.get('text_template') or '').strip()
    reason = data.get('reason') or ''
    scope = data.get('scope') or 'podcast'
    category = data.get('category')

    if start is None or end is None:
        return None, error_response('Missing start/end', 400)
    try:
        start = float(start)
        end = float(end)
    except (TypeError, ValueError):
        return None, error_response('start and end must be numbers', 400)
    if not (start >= 0 and end > start):
        return None, error_response('require 0 <= start < end', 400)
    if end - start < MIN_CORRECTION_SPAN_S:
        return None, error_response(
            f'An ad must be at least {MIN_CORRECTION_SPAN_S:g} second. Widen the selection.', 400)
    if not sponsor_text:
        return None, error_response('Sponsor is required', 400)
    if len(text_template) < 50:
        return None, error_response('text_template must be at least 50 characters', 400)
    if scope not in ('podcast', 'global'):
        return None, error_response("scope must be 'podcast' or 'global'", 400)
    if category is None:
        category = DEFAULT_SEGMENT_CATEGORY
    elif category not in SEGMENT_CATEGORIES:
        return None, error_response('Invalid category', 400)

    return {
        'start': start,
        'end': end,
        'sponsor_text': sponsor_text,
        'text_template': text_template,
        'reason': reason,
        'scope': scope,
        'category': category,
    }, None


def _insert_manual_marker(episode, start, end, sponsor_name, reason,
                          category=None):
    """Build the marker list with a new manual marker spliced in, sorted by start.
    The new marker's pattern_id is None; the caller backfills it after pattern creation."""
    markers = parse_ad_markers(episode.get('ad_markers_json')) or []
    # Synthesize a reason when the user left it blank so the EpisodeDetail row has
    # description text (otherwise a manual marker shows only a time range and badge).
    synthesized_reason = (
        reason.strip()
        if reason and reason.strip()
        else f"{sponsor_name}: manually added ad"
    )
    new_marker = {
        'start': start,
        'end': end,
        'sponsor': sponsor_name,
        'reason': synthesized_reason,
        'confidence': 1.0,
        'detection_stage': 'manual',
        'pattern_id': None,
    }
    # Absent stays absent: an unset category is not a category.
    if category is not None:
        new_marker['category'] = category
    markers.append(new_marker)
    markers.sort(key=lambda m: m.get('start', 0))
    return markers


def _segments_with_durations(segments, start, end, timed):
    """The segments with a duration each: their measured span in `timed`, else a text-length share of the rest of start-end."""
    own = (own_template_spans([seg['text'] for seg in segments], start, end, timed)
           if timed else [None] * len(segments))
    left = max(0.0, end - start - sum(span[1] - span[0] for span in own if span))
    unfound = ' '.join(seg['text'] for seg, span in zip(segments, own, strict=True) if not span)
    return [dict(seg, duration=(span[1] - span[0]) if span
                 else text_share_duration(left or None, seg['text'], unfound))
            for seg, span in zip(segments, own, strict=True)]


def _create_patterns_from_segments(
    db, segments, *, scope, podcast_id_str, network_id, episode_id,
    primary_sponsor, primary_sponsor_id=None, created_by=None,
    category=None, pattern_service=None, log_context, sponsor_from_reviewer=False,
):
    """Create (or dedupe-reuse) one ad_pattern per split_template_text segment.

    Shared by the manual-correction paths that guard against multi-sponsor text (#563):
    _submit_correction_create and _submit_correction_split. The segment whose
    text contains `primary_sponsor` (case-insensitive) is primary, reusing
    `primary_sponsor_id` if the caller resolved it; others use their own guessed sponsor.
    Segments over MAX_PATTERN_CHARS are skipped with a warning; segments matching an
    existing pattern (find_pattern_by_text) are reused, and `pattern_service` records the match.
    A guessed sponsor the segment text does not back as a brand gets no sponsor row. A segment
    whose sponsor equals the reviewer-typed name, or the primary segment with `primary_sponsor_id`, is vouched.
    A new pattern stores its segment's optional 'duration' (see _segments_with_durations).

    Returns (primary_id, all_ids) in segment order; (None, []) if every segment was skipped.
    """
    primary_sponsor_lower = primary_sponsor.lower()
    all_ids = []
    primary_id = None
    matcher = TextPatternMatcher(db=db)

    for seg in segments:
        seg_text = seg['text']
        if len(seg_text) > MAX_PATTERN_CHARS:
            logger.warning(
                f"Skipping auto-split segment: text length {len(seg_text)} "
                f"exceeds max {MAX_PATTERN_CHARS} chars for {log_context}"
            )
            continue

        is_primary_segment = primary_sponsor_lower in seg_text.lower()

        seg_sponsor = primary_sponsor if is_primary_segment else seg['sponsor']
        is_reviewer_name = sponsor_from_reviewer and (seg_sponsor or '').lower() == primary_sponsor_lower
        vouched = is_reviewer_name or (is_primary_segment and primary_sponsor_id is not None)

        existing = db.find_pattern_by_text(seg_text, podcast_id_str)
        if existing:
            pid = existing['id']
            if created_by == 'user' and vouched and seg_sponsor:
                db.mark_sponsor_local(
                    primary_sponsor_id if is_primary_segment and primary_sponsor_id is not None
                    else get_or_create_known_sponsor(db, seg_sponsor))
            if pattern_service:
                pattern_service.record_pattern_match(pid, episode_id)
        else:
            if seg_sponsor and not vouched and matcher.unbacked_new_brand(seg_sponsor, seg_text):
                logger.info(
                    f"Creating pattern without a sponsor: '{seg_sponsor}' has no brand "
                    f"evidence in its text ({log_context})"
                )
                seg_sponsor = None
            if is_primary_segment and primary_sponsor_id is not None:
                seg_sponsor_id = primary_sponsor_id
            else:
                seg_sponsor_id = (
                    get_or_create_known_sponsor(db, seg_sponsor) if seg_sponsor else None
                )
            seg_intro, seg_outro = derive_intro_outro(seg_text)
            create_kwargs = dict(
                scope=scope,
                text_template=seg_text,
                duration=seg.get('duration'),
                sponsor_id=seg_sponsor_id,
                podcast_id=podcast_id_str,
                network_id=network_id,
                intro_variants=seg_intro,
                outro_variants=seg_outro,
                created_from_episode_id=episode_id,
                category=category,
            )
            if created_by:
                create_kwargs['created_by'] = created_by
            pid = db.create_ad_pattern(**create_kwargs)
            if created_by == 'user' and vouched:
                db.mark_sponsor_local(seg_sponsor_id)
            logger.info(
                f"Created new pattern {pid} (sponsor: {seg_sponsor}) from "
                f"auto-split {log_context}"
            )

        all_ids.append(pid)
        if primary_id is None and is_primary_segment:
            primary_id = pid

    if not all_ids:
        return None, []

    if primary_id is None:
        primary_id = all_ids[0]

    extra = len(all_ids) - 1
    if extra > 0:
        logger.info(f"auto-split: created {extra} single-sponsor patterns")

    return primary_id, all_ids


def _submit_correction_create(db, slug, episode_id, data):
    """Handle a `create` correction: the user marked a brand-new ad the detector missed.
    Writes a marker to episode_details and a new ad_pattern with created_by='user'."""
    parsed, err = _validate_create_correction_input(data)
    if err is not None:
        return err
    start = parsed['start']
    end = parsed['end']
    sponsor_text = parsed['sponsor_text']
    text_template = parsed['text_template']
    reason = parsed['reason']
    scope = parsed['scope']
    category = parsed['category']

    episode = db.get_episode(slug, episode_id)
    if not episode:
        return error_response('Episode not found', 404)
    duration = episode.get('original_duration') or 0
    if duration and end > duration + 1:
        return error_response(
            f'end ({end}) exceeds episode duration ({duration})', 400
        )
    max_confirmed = resolve_max_ad_duration_confirmed(db)
    if end - start > max_confirmed:
        return error_response(
            f'An ad can be at most {max_confirmed:.0f} seconds. Shorten the selection.', 400)
    action = db.resolve_segment_actions(slug).get(category)
    if is_keep_like(action):
        label = SEGMENT_CATEGORY_LABELS[category]
        return error_response(
            f'{label} is set to {action.capitalize()} for this feed, so it would stay in. '
            'Change category or change it in Feed settings > Segment actions.', 409)

    podcast_id = db.get_podcast_row(slug)['id']
    stored = parse_ad_markers(episode.get('ad_markers_json')) or []
    existing = [m for m in stored
                if m.get('detection_stage') == 'manual'
                and spans_match(m.get('start'), m.get('end'), start, end)]
    # A rejected add loses its confirm row, so only a still-confirmed span is a retry.
    repeat = bool(existing) and any(
        spans_match(c['start'], c['end'], start, end)
        for c in fresh_confirms(db.get_confirmed_corrections(podcast_id, episode_id), duration))

    sponsor_id = get_or_create_known_sponsor(db, sponsor_text)
    if sponsor_id is None:
        return error_response('Invalid sponsor name', 400)
    sponsor_row = db.get_known_sponsor_by_id(sponsor_id)
    canonical_sponsor_name = sponsor_row['name'] if sponsor_row else sponsor_text

    # Re-adding a rejected span replaces its stale manual marker instead of stacking a second.
    if existing and not repeat:
        episode = dict(episode, ad_markers_json=json.dumps(
            [m for m in stored if not any(m is e for e in existing)]))
    markers = None if repeat else _insert_manual_marker(
        episode, start, end, canonical_sponsor_name, reason,
        category=category,
    )

    # Create the pattern(s); figure out podcast scope params from the episode row.
    podcast_id_str = episode.get('slug') if scope == 'podcast' else None
    network_id = episode.get('network_id') if scope == 'global' else None

    segments = split_template_text(text_template)
    timed = None  # the span's timed transcript, read once for the pieces' durations and audio

    if len(segments) == 1 and repeat and existing[0].get('pattern_id') is not None:
        new_pattern_id = existing[0]['pattern_id']
        pattern_ids = [new_pattern_id]
    elif len(segments) == 1:
        # Single-segment path matches pre-#563 behavior: manual patterns were born with empty
        # variant arrays (worse boundary placement than auto-created ones), so derive
        # intro/outro up front and never dedupe.
        intro_variants, outro_variants = derive_intro_outro(text_template)
        new_pattern_id = db.create_ad_pattern(
            scope=scope,
            text_template=text_template,
            sponsor_id=sponsor_id,
            podcast_id=podcast_id_str,
            network_id=network_id,
            intro_variants=intro_variants,
            outro_variants=outro_variants,
            created_from_episode_id=episode_id,
            duration=end - start,
            created_by='user',
            category=category,
        )
        pattern_ids = [new_pattern_id]
    else:
        try:
            timed = timed_words(db, slug, episode_id, start, end)
        except Exception as e:
            logger.warning(f"Could not read the timed transcript of {slug}/{episode_id}: {e}")
        new_pattern_id, pattern_ids = _create_patterns_from_segments(
            db, _segments_with_durations(segments, start, end, timed),
            scope=scope, podcast_id_str=podcast_id_str,
            network_id=network_id, episode_id=episode_id,
            primary_sponsor=canonical_sponsor_name, primary_sponsor_id=sponsor_id,
            created_by='user',
            category=category, sponsor_from_reviewer=True,
            log_context=f"create correction in {slug}/{episode_id}",
        )

    db.mark_sponsor_local(sponsor_id)

    # A repeat only re-resolves patterns; the marker and correction rows already exist.
    if not repeat:
        # Stamp the primary pattern_id onto the just-inserted marker, then persist.
        for m in markers:
            if (m.get('start') == start and m.get('end') == end
                    and m.get('detection_stage') == 'manual'
                    and m.get('pattern_id') is None):
                m['pattern_id'] = new_pattern_id
                break
        # pending_review_count omitted: manual markers are never held (held state is set only by the validator)
        db.save_episode_details(slug, episode_id, ad_markers=markers)

        db.create_pattern_correction(
            correction_type='create',
            pattern_id=new_pattern_id,
            episode_id=episode_id,
            original_bounds=None,
            corrected_bounds={'start': start, 'end': end},
            text_snippet=text_template[:500],
            sponsor_id=sponsor_id,
            podcast_id=podcast_id,
        )
        # An added ad is the user's newest decision: it outranks an earlier not-an-ad, a reviewer reject and the
        # validator's duration checks, as a confirm does.
        if db.delete_conflicting_corrections(podcast_id, episode_id, 'confirm', start, end):
            _restore_rejected_matches(db, slug, episode_id, start, end)
        db.create_pattern_correction(
            correction_type='confirm',
            episode_id=episode_id,
            original_bounds={'start': start, 'end': end},
            podcast_id=podcast_id,
        )

    logger.info(
        f"CORRECTION: type=create, episode={slug}/{episode_id}, "
        f"pattern_id={new_pattern_id}, sponsor='{canonical_sponsor_name}', "
        f"start={start}, end={end}, scope={scope}"
    )
    outcomes = store_patterns_audio(
        db, slug, episode_id, pattern_ids, start, end, text=text_template, timed=timed)
    return json_response({
        'message': 'New ad marker created',
        'pattern_id': new_pattern_id,
        'sponsor': canonical_sponsor_name,
        'patternIds': pattern_ids,
        **fingerprint_response_fields(outcomes),
    })


def _validate_split_points(raw, start, end):
    """Coerce and check split points. Returns (points, error_response)."""
    if not isinstance(raw, list) or not raw:
        return None, error_response('split_points must be a non-empty list', 400)
    try:
        points = sorted(float(p) for p in raw)
    except (TypeError, ValueError):
        return None, error_response('split_points must be numbers', 400)

    for p in points:
        if not (start < p < end):
            return None, error_response(
                f'split point {p} is not inside ({start}, {end})', 400)

    bounds = [start] + points + [end]
    for i in range(len(bounds) - 1):
        piece = bounds[i + 1] - bounds[i]
        if piece < MIN_AD_DURATION:
            return None, error_response(
                f'piece {bounds[i]:.1f}s-{bounds[i + 1]:.1f}s is {piece:.1f}s, '
                f'under the {MIN_AD_DURATION:.0f}s minimum ad duration', 400)
    return points, None


def _submit_correction_split(db, pattern_service, slug, episode_id,
                             original_ad, data):
    """Replace one marker with N single-sponsor ads (#563, option 1).

    Correction rows reuse boundary_adjustment and create because correction_type has a CHECK
    constraint SQLite cannot alter in place. The first row is recorded against its own piece
    so trim protection does not read the remainder as kept audio (#967).
    """
    original_start = original_ad.get('start')
    original_end = original_ad.get('end')
    points, err = _validate_split_points(
        data.get('split_points'), original_start, original_end)
    if err is not None:
        return err

    markers = _load_markers(db, slug, episode_id) or []
    marker = find_marker_in_list(markers, original_start, original_end)
    if marker is None:
        return error_response('No marker matches those boundaries', 404)

    overrides = data.get('pieces') or []
    if not isinstance(overrides, list):
        return error_response('pieces must be a list', 400)
    for i, override in enumerate(overrides):
        if not isinstance(override, dict):
            return error_response(f'pieces[{i}] must be an object', 400)
        sponsor_override = override.get('sponsor')
        if sponsor_override is not None and not isinstance(sponsor_override, str):
            return error_response(f'pieces[{i}].sponsor must be a string', 400)

    transcript = db.get_transcript_for_timestamps(slug, episode_id)
    spans = extract_timed_spans_in_range(
        transcript or '', original_start, original_end)
    pieces = build_split_pieces(spans, original_start, original_end, points)

    podcast = db.get_podcast_row(slug)
    podcast_id_str = slug if podcast else None

    new_markers = []
    pattern_ids = []
    for i, piece in enumerate(pieces):
        override = overrides[i] if i < len(overrides) else {}
        sponsor = (override.get('sponsor') or piece['sponsor'] or '').strip()
        piece_id = None
        if piece['text'] and sponsor:
            _, ids = _create_patterns_from_segments(
                db, [{'text': piece['text'], 'sponsor': sponsor,
                      'duration': piece['end'] - piece['start']}],
                scope='podcast', podcast_id_str=podcast_id_str,
                network_id=None, episode_id=episode_id,
                primary_sponsor=sponsor, created_by='user',
                pattern_service=pattern_service,
                sponsor_from_reviewer=bool((override.get('sponsor') or '').strip()),
                log_context=f"split piece {i + 1} in {slug}/{episode_id}",
            )
            piece_id = ids[0] if ids else None
            if piece_id is not None:
                pattern_ids.append(piece_id)

        split_marker = dict(marker)
        # Review bookkeeping belongs to the original span, not the pieces.
        for stale in ('reviewer_original_start', 'reviewer_original_end',
                      'reviewer_locked_start', 'reviewer_locked_end', 'approved'):
            split_marker.pop(stale, None)
        split_marker.update({
            'start': piece['start'],
            'end': piece['end'],
            'sponsor': sponsor or None,
            'reason': f"Split from {original_start:.1f}s-{original_end:.1f}s block",
            'pattern_id': piece_id,
        })
        # Each piece is narrower than the span the merge records describe.
        clip_merge_spans(split_marker, piece['start'], piece['end'])
        new_markers.append(split_marker)

        bounds = {'start': piece['start'], 'end': piece['end']}
        db.create_pattern_correction(
            correction_type='boundary_adjustment' if i == 0 else 'create',
            pattern_id=piece_id,
            episode_id=episode_id,
            original_bounds=bounds if i == 0 else None,
            corrected_bounds=bounds,
            text_snippet=piece['text'][:500],
            podcast_id=podcast['id'],
            addressing_mode=marker.get('addressing_mode'),
        )

    kept = [m for m in markers
            if not (m.get('start') == marker.get('start')
                    and m.get('end') == marker.get('end'))]
    combined = sorted(kept + new_markers, key=lambda m: m.get('start', 0))
    db.save_episode_details(slug, episode_id, ad_markers=combined,
                            pending_review_count=count_pending_review(combined))

    logger.info(
        f"CORRECTION: type=split, episode={slug}/{episode_id}, "
        f"{original_start:.1f}s-{original_end:.1f}s into {len(new_markers)} "
        f"ads, patterns={pattern_ids}"
    )
    return json_response({
        'message': f'Split into {len(new_markers)} ads',
        'markerCount': len(new_markers),
        'patternIds': pattern_ids,
    })


def _modal_sponsor(data):
    """(sponsor or None, error response or None) for the review modal's optional sponsor."""
    sponsor = data.get('sponsor')
    if sponsor is None:
        return None, None
    if not isinstance(sponsor, str):
        return None, error_response('sponsor must be a string', 400)
    return sponsor.strip() or None, None


def _mark_named_sponsor_local(db, sponsor_override):
    """The reviewer typed this sponsor, so an existing sync-created row for it becomes local; none is created."""
    sponsor_id = find_known_sponsor(db, sponsor_override) if sponsor_override else None
    if sponsor_id is not None:
        db.mark_sponsor_local(sponsor_id)


def _transcript_text_for_span(db, slug, episode_id, start, end, label):
    """Timestamped transcript text inside [start, end], or None with an info log when there is none."""
    span = f"{label} ad {start:.1f}-{end:.1f} in {slug}/{episode_id}"
    transcript = db.get_transcript_for_timestamps(slug, episode_id)
    if not transcript:
        logger.info(f"Not learning a pattern from {span}: the episode has no stored transcript")
        return None
    # Strict overlap: a neighbouring line that only touches the span is not part of the read.
    text = ' '.join(span['text'] for span in extract_timed_spans_in_range(transcript, start, end)
                    if span['end'] > start and span['start'] < end)
    if not text:
        logger.info(f"Not learning a pattern from {span}: the stored transcript has no timestamped text in the span")
        return None
    logger.info(f"The episode has no stored segments, so the stored transcript text is read for {span}")
    return text


def _learn_from_transcript_text(
    pattern_service, slug, episode_id, start, end, text, sponsor, label, *, category, sponsor_from_reviewer, ad,
    source=PATTERN_SOURCE_LOCAL,
):
    """Learn one pattern from transcript text when no segments are stored; several ads are declined, not split."""
    refusal = pattern_service.text_pattern_matcher().single_read_refusal(ad, sponsor, start, end)
    if refusal:
        logger.info(f"Not learning a pattern from {label} ad {start:.1f}-{end:.1f} in {slug}/{episode_id}: {refusal}")
        return []
    if len(split_template_text(text)) > 1:
        logger.info(f"Not learning a pattern from {label} ad {start:.1f}-{end:.1f} in {slug}/{episode_id}: "
                    f"the text holds several ads and cannot be split without segment timing")
        return []
    pattern_id = pattern_service.text_pattern_matcher().create_pattern_from_ad(
        [], start, end, sponsor=sponsor, scope='podcast', podcast_id=slug, episode_id=episode_id,
        category=category, ad_text=text, sponsor_from_reviewer=sponsor_from_reviewer,
        keep_disabled_off=True, source=source)
    if not pattern_id:
        logger.info(f"No pattern created for {label} ad in {slug}/{episode_id} "
                    f"({start:.1f}-{end:.1f}): pattern learning declined the span (reason above)")
        return []
    logger.info(f"Learned pattern {pattern_id} (sponsor: {sponsor}) from the transcript text of {label} ad "
                f"{start:.1f}-{end:.1f} in {slug}/{episode_id}")
    return [{'id': pattern_id, 'start': start, 'end': end}]


def _learn_new_patterns(
    db, pattern_service, slug, episode_id, start, end, original_ad, *, label, sponsor_override=None,
):
    """Learn new patterns from the reviewed span [start, end] the way the pipeline does.

    The reviewed marker is the pipeline's `ad` (its category keeps a self-promo from becoming a sponsor pattern,
    #565), a typed sponsor vouches for its own pieces, and a near-duplicate active pattern is reused. An episode
    without stored segments learns from its timestamped transcript text.

    Returns one {'id', 'start', 'end'} per pattern, the confirmed sponsor's piece first; callers link the first.
    """
    _mark_named_sponsor_local(db, sponsor_override)
    segments = db.get_original_segments(slug, episode_id)
    span_text = None
    if not segments:
        span_text = _transcript_text_for_span(db, slug, episode_id, start, end, label)
        if span_text is None:
            return []
    marker = _reviewed_marker(db, slug, episode_id, original_ad['start'], original_ad['end'])

    sponsor = sponsor_override or original_ad.get('sponsor')
    if not sponsor and label == 'confirmed':
        sponsor = extract_sponsor_from_text(original_ad.get('reason', ''))
    if not sponsor:
        sponsor = extract_sponsor_from_text(
            span_text if span_text is not None
            else ' '.join(bounded_segment_texts(segments, start, end, untimed_edges='whole')))
    if not sponsor:
        logger.info(
            f"Skipped pattern creation (no sponsor detected) for {label} ad in {slug}/{episode_id}"
        )
        return []

    ad = copy.deepcopy(marker) if marker else {}
    if marker:
        members_before = len(recorded_member_spans(marker))
        clip_merge_spans(ad, start, end)
        # One read left of several: nothing to divide. A coalesced or legacy merge keeps its flag, as in the pipeline.
        if len(recorded_member_spans(ad)) < 2 <= members_before:
            ad.pop('merged_distinct_ads', None)
    ad['start'], ad['end'] = start, end

    if span_text is not None:
        return _learn_from_transcript_text(
            pattern_service, slug, episode_id, start, end, span_text, sponsor, label,
            category=_marker_category(marker), sponsor_from_reviewer=bool(sponsor_override), ad=ad,
            source=learned_pattern_source(marker))

    learn_start, learn_end = learning_bounds(ad)
    try:
        pieces = pattern_service.text_pattern_matcher().create_patterns_from_ad(
            segments, learn_start, learn_end, sponsor=sponsor, scope='podcast',
            podcast_id=slug, episode_id=episode_id, category=_marker_category(marker),
            ad=ad, sponsor_from_reviewer=bool(sponsor_override), keep_disabled_off=True,
            user_confirmed=True, source=learned_pattern_source(marker),
        )
    except Exception as e:
        logger.warning(f"Pattern learning failed for {label} ad in {slug}/{episode_id}: {e}")
        pieces = []

    unique, seen = [], set()
    for piece in pieces:
        if piece['id'] not in seen:
            seen.add(piece['id'])
            unique.append(piece)
    if not unique:
        logger.info(
            f"No pattern created for {label} ad in {slug}/{episode_id} "
            f"({learn_start:.1f}-{learn_end:.1f}): pattern learning declined the span (reason above)"
        )
        return []
    logger.info(
        f"Learned pattern(s) {', '.join(str(p['id']) for p in unique)} (sponsor: {sponsor}) "
        f"from the words of {label} ad {learn_start:.1f}-{learn_end:.1f} in {slug}/{episode_id}"
    )
    # Canonical names, as create_patterns_from_ad compares them for sponsor_from_reviewer.
    wanted = canonical_sponsor_key(sponsor)
    patterns = db.get_ad_patterns_by_ids([piece['id'] for piece in unique]) if len(unique) > 1 else {}
    primary = next((piece for piece in unique
                    if canonical_sponsor_key((patterns.get(piece['id']) or {}).get('sponsor')) == wanted),
                   unique[0])
    return [primary, *(piece for piece in unique if piece is not primary)]


def _store_pieces_audio(db, slug, episode_id, pieces, force_id=None):
    """Fingerprint each pattern over its own piece, as the pipeline does; force only force_id."""
    episode_audio = EpisodeAudio(db, slug, episode_id)
    return [(piece['id'], store_pattern_audio(
        db, slug, episode_id, piece['id'], piece['start'], piece['end'],
        force=piece['id'] == force_id, episode_audio=episode_audio)) for piece in pieces]


def _held_window_for(db, slug, episode_id, episode, markers, marker, widen_s, cap, podcast=None):
    """held_review_window with the episode's false-positive spans looked up."""
    podcast_row = podcast or db.get_podcast_row(slug)
    fp_spans = (db.get_false_positive_corrections(podcast_row['id'], episode_id)
                if podcast_row else [])
    return held_review_window(episode, markers, marker, fp_spans, widen_s, cap)


def _validate_span_bounds(episode, adjusted_start, adjusted_end):
    """Error response for a reversed, tiny or off-episode hand-set span, else None (confirm-trim and adjust)."""
    try:
        start, end = float(adjusted_start), float(adjusted_end)
    except (TypeError, ValueError):
        return error_response('adjusted_start and adjusted_end must be numbers', 400)
    if not (math.isfinite(start) and math.isfinite(end)):
        return error_response('adjusted_start and adjusted_end must be numbers', 400)
    if end <= start:
        return error_response('adjusted_end must be greater than adjusted_start', 400)
    if end - start < MIN_CORRECTION_SPAN_S:
        return error_response(
            f'The adjusted span must be at least {MIN_CORRECTION_SPAN_S:g}s long.', 400)
    duration = episode.get('original_duration')
    if start < 0 or (isinstance(duration, (int, float)) and duration > 0 and end > duration):
        return error_response('Adjusted bounds must lie within the episode.', 400)
    return None


def drop_deleted_pattern_id(db, original_ad, slug, episode_id):
    """Clear original_ad's pattern id when that pattern is gone, so the marker is handled as one with no pattern."""
    pattern_id = original_ad.get('pattern_id')
    if pattern_id and db.get_ad_pattern_by_id(pattern_id) is None:
        logger.info(f"Marker's pattern {pattern_id} no longer exists in {slug}/{episode_id}; "
                    f"the correction treats the marker as having no pattern")
        original_ad['pattern_id'] = None


def _handle_confirm_correction(
    db, pattern_service, slug, episode_id, original_ad, data, addressing_mode=None,
    podcast=None, deferred_audio=None,
):
    """Handle correction_type='confirm'; podcast and pattern_service may be shared by a caller confirming many spans.

    deferred_audio: a list that receives this confirm's pieces so the caller fingerprints them off the request.
    adjusted_start/adjusted_end approve a trimmed span: the held marker's bounds move first so the recut cuts only the ad.
    """
    original_start = original_ad.get('start')
    original_end = original_ad.get('end')
    marker_pattern_id = original_ad.get('pattern_id')
    sponsor_override, sponsor_error = _modal_sponsor(data)
    if sponsor_error:
        return sponsor_error
    adjusted_start = data.get('adjusted_start')
    adjusted_end = data.get('adjusted_end')
    if (adjusted_start is None) != (adjusted_end is None):
        return error_response(
            'Both adjusted_start and adjusted_end are required for a trimmed confirm', 400)
    has_trim = adjusted_start is not None
    if has_trim:
        episode, markers = _load_episode_markers(db, slug, episode_id)
        bounds_error = _validate_span_bounds(episode, adjusted_start, adjusted_end)
        if bounds_error:
            return bounds_error
        adjusted_start, adjusted_end = float(adjusted_start), float(adjusted_end)
        # A trim stays inside the held marker's window (held_marker_window); with no held marker, the span +/-0.5 s.
        widen_s = resolve_held_widen_seconds(db)
        cap = resolve_max_boundary_shift(db)
        held_marker = None
        for m in markers or []:
            if _matches_held_marker(m, original_start, original_end, 0.5):
                held_marker = m
                break
        if held_marker is not None:
            win_start, win_end = _held_window_for(
                db, slug, episode_id, episode, markers, held_marker, widen_s, cap, podcast)
            p_start = held_marker.get('reviewer_proposed_start')
            p_end = held_marker.get('reviewer_proposed_end')
            # A proposal that misses the span has no usable window, so only the span itself is allowed.
            if (isinstance(p_start, (int, float)) and isinstance(p_end, (int, float))
                    and (p_end <= original_start or p_start >= original_end)
                    and (adjusted_start < win_start or adjusted_end > win_end)):
                return error_response(
                    f'Reviewer trim {p_start:.1f}-{p_end:.1f} does not overlap this '
                    f'held span {original_start:.1f}-{original_end:.1f}; '
                    'confirm or reject the whole span', 400)
        else:
            win_start, win_end = original_start - 0.5, original_end + 0.5
        if adjusted_start < win_start or adjusted_end > win_end:
            return error_response('Adjusted bounds must lie within the reviewed span', 400)
    # The span actually confirmed as ad content.
    eff_start = adjusted_start if has_trim else original_start
    eff_end = adjusted_end if has_trim else original_end
    # A confirmed correction force-accepts ahead of the validator's duration
    # checks, so the ceiling has to hold here.
    max_confirmed = resolve_max_ad_duration_confirmed(db)
    if eff_end - eff_start > max_confirmed:
        return error_response(
            f'Confirmed span exceeds the {max_confirmed:.0f}s maximum ad duration', 400)

    logger.info(
        f"CORRECTION: type=confirm, episode={slug}/{episode_id}, "
        f"pattern_id={marker_pattern_id}, start={original_start}, end={original_end}"
        + (f", trimmed to {eff_start}-{eff_end}" if has_trim else "")
    )

    t_start = time.monotonic()
    match_s = resolve_s = 0.0
    pattern_id = marker_pattern_id
    if marker_pattern_id:
        pieces = [{'id': marker_pattern_id, 'start': eff_start, 'end': eff_end}]
        _mark_named_sponsor_local(db, sponsor_override)
        pattern_service.record_pattern_match(marker_pattern_id, episode_id)
        match_s = time.monotonic() - t_start
        if has_trim:
            # A human-approved trim is at least as strong a signal as a
            # reviewer adjustment; narrow the pattern the same way.
            _maybe_rewrite_pattern_from_adjustment(
                db, pattern_service, marker_pattern_id, db.get_transcript_for_timestamps(slug, episode_id),
                original_start, original_end, adjusted_start, adjusted_end,
            )
    else:
        t_resolve_start = time.monotonic()
        pieces = _learn_new_patterns(
            db, pattern_service, slug, episode_id, eff_start, eff_end, original_ad,
            label='confirmed', sponsor_override=sponsor_override)
        pattern_id = pieces[0]['id'] if pieces else None
        resolve_s = time.monotonic() - t_resolve_start

    t_store_start = time.monotonic()
    if deferred_audio is not None:
        deferred_audio.extend(pieces)
        outcomes = []
    else:
        outcomes = _store_pieces_audio(db, slug, episode_id, pieces)
    t_end = time.monotonic()
    store_s = t_end - t_store_start
    total_s = t_end - t_start
    level = logging.INFO if total_s > SLOW_CONFIRM_S else logging.DEBUG
    if logger.isEnabledFor(level):
        other_s = total_s - match_s - resolve_s - store_s
        logger.log(
            level,
            f"[{slug}:{episode_id}] Confirm correction: record_match={match_s * 1000:.0f}ms "
            f"resolve_pattern={resolve_s * 1000:.0f}ms store_audio={store_s * 1000:.0f}ms "
            f"other={other_s * 1000:.0f}ms total={total_s * 1000:.0f}ms")

    podcast_id = (podcast or db.get_podcast_row(slug))['id']
    deleted = db.delete_conflicting_corrections(podcast_id, episode_id, 'confirm', original_start, original_end)
    if deleted:
        logger.info(f"Deleted {deleted} conflicting false_positive correction(s) for {slug}/{episode_id}")
        _restore_rejected_matches(db, slug, episode_id, original_start, original_end)

    db.create_pattern_correction(
        correction_type='confirm',
        pattern_id=pattern_id,
        episode_id=episode_id,
        original_bounds={'start': original_start, 'end': original_end},
        corrected_bounds={'start': eff_start, 'end': eff_end} if has_trim else None,
        text_snippet=data.get('notes'),
        podcast_id=podcast_id,
        addressing_mode=addressing_mode,
    )

    # adjusted_* are None exactly when there is no trim; the helper only
    # moves bounds when both are present.
    _mark_held_marker_approved(
        db, slug, episode_id, original_start, original_end,
        new_start=adjusted_start, new_end=adjusted_end,
    )

    _upvote_confirmed_pattern(db, marker_pattern_id)
    sbv.start_auto_upvote(db, slug, episode_id, (original_start, original_end))
    return json_response({'message': 'Correction recorded', 'pattern_id': pattern_id,
                          **fingerprint_response_fields(outcomes)})


def _upvote_confirmed_pattern(db, pattern_id):
    """Upvote the AdSieve pattern a recorded confirm matched. Never fails the confirm."""
    try:
        upvote_confirmed_match(db, pattern_id)
    except Exception as exc:  # noqa: BLE001 - a vote must never fail the correction
        logger.warning('AdSieve vote after a confirm failed: %s', type(exc).__name__)


def _handle_reject_correction(db, slug, episode_id, original_ad, addressing_mode=None,
                              count_pattern=True):
    """Handle correction_type='reject' (stored as 'false_positive')."""
    original_start = original_ad.get('start')
    original_end = original_ad.get('end')
    pattern_id = original_ad.get('pattern_id')

    logger.info(f"CORRECTION: type=reject, episode={slug}/{episode_id}, pattern_id={pattern_id}, start={original_start}, end={original_end}")

    rejected_text = None
    transcript = db.get_transcript_for_timestamps(slug, episode_id)
    if transcript:
        rejected_text = extract_transcript_segment(transcript, original_start, original_end)
        if rejected_text:
            logger.debug(f"Extracted {len(rejected_text)} chars of rejected text for cross-episode matching")

    # Resolve the matched held marker's hold_reason server-side, before
    # _clear_held_marker_on_reject pops it (the client payload has no hold_reason). A
    # cross-fetch or transcript-gap hold was only a hold candidate, never a confirmed false
    # positive of a real detector, so its text must not seed cross-episode FP matching.
    markers = _load_markers(db, slug, episode_id)
    reviewed_pattern_ids = _reviewed_pattern_ids(
        find_marker_in_list(markers, original_start, original_end) if markers else None, pattern_id)
    # Resolved before the unapprove below restores a trimmed marker's detected bounds.
    matched_markers = [m for m in markers or []
                       if _matches_held_marker(m, original_start, original_end, 0.5)]
    matched_marker = matched_markers[0] if matched_markers else None

    source_hold_reason = None
    if matched_marker is not None:
        source_hold_reason = matched_marker.get('hold_reason')
        if source_hold_reason not in SNIPPET_EXCLUDED_HOLD_REASONS:
            source_hold_reason = SNIPPET_EXCLUDED_STAGE_REASONS.get(
                matched_marker.get('detection_stage'), source_hold_reason)

    text_snippet = (None if source_hold_reason in SNIPPET_EXCLUDED_HOLD_REASONS
                    else rejected_text)

    if pattern_id and count_pattern:
        pattern = db.get_ad_pattern_by_id(pattern_id)
        if pattern:
            new_count = pattern.get('false_positive_count', 0) + 1
            db.update_ad_pattern(pattern_id, false_positive_count=new_count)
            logger.info(f"Incremented false_positive_count to {new_count} for pattern {pattern_id}")

    deleted = db.delete_conflicting_correction_rows(db.get_podcast_row(slug)['id'], episode_id, 'false_positive', original_start, original_end)
    if deleted:
        logger.info(f"Deleted {len(deleted)} conflicting confirm correction(s) for {slug}/{episode_id}")
        _unapprove_held_markers_of(db, slug, episode_id, deleted, markers)

    db.create_pattern_correction(
        correction_type='false_positive',
        pattern_id=pattern_id,
        episode_id=episode_id,
        original_bounds={'start': original_start, 'end': original_end},
        text_snippet=text_snippet,
        source_hold_reason=source_hold_reason,
        podcast_id=db.get_podcast_row(slug)['id'],
        addressing_mode=addressing_mode,
    )

    _clear_held_marker_on_reject(db, slug, episode_id, matched_markers, markers)

    _reject_fingerprint_matches(
        db, reviewed_pattern_ids, slug, episode_id, original_start, original_end)

    offer_ad = original_ad if count_pattern else {**original_ad, 'pattern_id': None}
    return json_response(_with_vote_offers(db, slug, episode_id, offer_ad, {'message': 'False positive recorded'}))


def _matches_held_marker(m, start, end, tol):
    """Tolerance-matched range comparison against a pending-review marker;
    shared by the reject and confirm review paths so both resolve the same
    marker for the same reviewed range."""
    m_start, m_end = m.get('start'), m.get('end')
    return (is_pending_review(m)
            and m_start is not None and m_end is not None
            and abs(m_start - start) <= tol
            and abs(m_end - end) <= tol)


def _load_episode_markers(db, slug, episode_id):
    """(episode row, parsed markers) from a single row load."""
    episode = db.get_episode(slug, episode_id) or {}
    return episode, parse_ad_markers(episode.get('ad_markers_json'))


def _load_markers(db, slug, episode_id):
    return _load_episode_markers(db, slug, episode_id)[1]


def _reviewed_marker(db, slug, episode_id, start, end):
    """The stored marker a confirm or adjust was made on, or None."""
    markers = _load_markers(db, slug, episode_id)
    return find_marker_in_list(markers, start, end) if markers else None


def _marker_category(marker):
    """The marker's segment category, or None (stores NULL, read as sponsor)."""
    category = (marker or {}).get('category')
    return category if category in SEGMENT_CATEGORIES else None


def _handle_recategorize_correction(db, slug, episode_id, original_ad, data):
    """Handle correction_type='recategorize': set one marker's category.

    Scoped to this episode's marker; a linked pattern keeps its own category (edited in the
    pattern detail modal) so one episode cannot recategorize every future match.
    """
    category = data.get('category')
    if category is not None and category not in SEGMENT_CATEGORIES:
        return error_response('Invalid category', 400)

    start = original_ad.get('start')
    end = original_ad.get('end')
    markers = _load_markers(db, slug, episode_id)
    marker = find_marker_in_list(markers, start, end) if markers else None
    if marker is None:
        return error_response('No detected ad matches those boundaries', 404)

    previous = marker.get('category')
    if category is None:
        marker.pop('category', None)
    else:
        marker['category'] = category
    db.save_episode_details(slug, episode_id, ad_markers=markers,
                            pending_review_count=count_pending_review(markers))
    logger.info(
        f"CORRECTION: type=recategorize, episode={slug}/{episode_id}, "
        f"{start:.1f}-{end:.1f}, category={previous!r} -> {category!r}")
    return json_response({
        'message': 'Category updated',
        'category': category,
        'previousCategory': previous,
    })


def _dismiss_held_markers(db, slug, episode_id, predicate, markers=None) -> int:
    """Demote held markers matching predicate to rejected, save once, return how many."""
    if markers is None:
        markers = _load_markers(db, slug, episode_id)
    if markers is None:
        return 0
    matched = [m for m in markers if predicate(m)]
    for m in matched:
        m['held_for_review'] = False
        m.pop('hold_reason', None)
        m.pop('approved', None)
        m['was_cut'] = False
        m.setdefault('validation', {})['decision'] = 'REJECT'
    if matched:
        db.save_episode_details(slug, episode_id, ad_markers=markers,
                                pending_review_count=count_pending_review(markers))
    return len(matched)


def _clear_held_marker_on_reject(db, slug, episode_id, matched, markers):
    """Demote the held markers the reject resolved to plain rejected markers and recompute
    pending_review_count; otherwise the review chip never clears."""
    _dismiss_held_markers(db, slug, episode_id,
                          lambda m: any(m is hit for hit in matched), markers)


def _unapprove_held_markers_of(db, slug, episode_id, deleted_rows, markers=None, tol=0.5):
    """Clear approved, and restore trimmed bounds, on held markers whose confirm the reject path just deleted."""
    if markers is None:
        markers = _load_markers(db, slug, episode_id)
    if not markers:
        return
    changed = False
    for row in deleted_rows:
        for b in (row.get('corrected_bounds'), row.get('original_bounds')):
            if not b:
                continue
            for m in markers:
                if m.get('approved') and _matches_held_marker(
                        m, float(b.get('start', 0)), float(b.get('end', 0)), tol):
                    m.pop('approved', None)
                    if m.get('reviewer_original_start') is not None:
                        m['start'] = m.pop('reviewer_original_start')
                    if m.get('reviewer_original_end') is not None:
                        m['end'] = m.pop('reviewer_original_end')
                    restore_merge_spans(m)
                    changed = True
    if changed:
        db.save_episode_details(slug, episode_id, ad_markers=markers,
                                pending_review_count=count_pending_review(markers))


def _mark_held_marker_approved(db, slug, episode_id, start, end, tol=0.5,
                               new_start=None, new_end=None):
    """Confirm-side mirror of the reject path (#509): mark the matching held marker
    approved=True so the UI can count approvals awaiting a recut across reloads. The marker
    stays pending (held_for_review, not was_cut) until a recut applies the correction.

    With new_start/new_end (approve-trimmed) the marker's boundaries move to the trimmed
    span first, as the reviewer adjust path does, so the recut cuts only the ad portion."""
    markers = _load_markers(db, slug, episode_id)
    if markers is None:
        return

    has_trim = new_start is not None and new_end is not None
    changed = False
    for m in markers:
        if _matches_held_marker(m, start, end, tol):
            if has_trim:
                # Keep the first original so a re-trimmed row still reports the span as first detected.
                if m.get('reviewer_original_start') is None:
                    m['reviewer_original_start'] = m.get('start')
                if m.get('reviewer_original_end') is None:
                    m['reviewer_original_end'] = m.get('end')
                m['start'] = new_start
                m['end'] = new_end
                stash_merge_spans(m)
                clip_merge_spans(m, new_start, new_end)
            m['approved'] = True
            m['reviewer_moved'] = False
            changed = True

    if not changed:
        return

    db.save_episode_details(slug, episode_id, ad_markers=markers,
                            pending_review_count=count_pending_review(markers))


def _unanchored_trim_bounds(transcript, original_start, original_end,
                            adjusted_start, adjusted_end, moved_epsilon=0.1):
    """Return the trimmed boundaries that do not land within snap tolerance of a transcript
    segment edge. Only boundaries the trim moved are checked; an empty transcript anchors
    nothing (every moved boundary is unanchored)."""
    segments = parse_transcript_segments(transcript or '')
    edges = [
        float(e) for seg in segments
        for e in (seg.get('start'), seg.get('end')) if e is not None
    ]
    unanchored = []
    for name, new, old in (('start', adjusted_start, original_start),
                           ('end', adjusted_end, original_end)):
        if abs(new - old) <= moved_epsilon:
            continue
        if not any(abs(e - new) <= BOUNDARY_SNAP_TOLERANCE_S for e in edges):
            unanchored.append((name, new))
    return unanchored


def _maybe_rewrite_pattern_from_adjustment(
    db, pattern_service, pattern_id, transcript,
    original_start, original_end, adjusted_start, adjusted_end,
):
    """Reviewer-trim auto-update: when the reviewer narrows the bounds by at least
    `min_trim_threshold` seconds and settings allow it, rewrite the pattern's
    text_template/variants from the new bounds. Community patterns are never auto-rewritten
    (pattern_service.rewrite_pattern_from_bounds).

    Anchor gate: the rewrite propagates cross-episode, so it fires only when every trimmed
    boundary lands within BOUNDARY_SNAP_TOLERANCE_S of a transcript segment edge. A
    mid-segment trim is logged and skipped (the episode-local correction still applies).
    """
    try:
        narrowed = (
            adjusted_start >= original_start
            and adjusted_end <= original_end
        )
        trim_seconds = (
            (adjusted_start - original_start) + (original_end - adjusted_end)
        )
        enabled = db.get_setting_bool(
            'update_patterns_from_reviewer_adjustments', default=True
        )
        threshold = db.get_setting_float(
            'min_trim_threshold', default=20.0
        )
        if enabled and narrowed and trim_seconds >= threshold and transcript:
            unanchored = _unanchored_trim_bounds(
                transcript, original_start, original_end,
                adjusted_start, adjusted_end,
            )
            if unanchored:
                detail = ', '.join(f"{n}={v:.1f}s" for n, v in unanchored)
                logger.info(
                    f"Pattern {pattern_id} rewrite skipped: trimmed "
                    f"boundary not anchored to a segment edge ({detail}, "
                    f"tolerance {BOUNDARY_SNAP_TOLERANCE_S:.1f}s)"
                )
                return
            rewritten = pattern_service.rewrite_pattern_from_bounds(
                pattern_id, transcript,
                original_start, original_end,
                adjusted_start, adjusted_end,
            )
            if rewritten:
                logger.info(
                    f"Pattern {pattern_id} auto-trimmed by {trim_seconds:.1f}s "
                    f"(threshold={threshold:.1f}s)"
                )
    except Exception as e:
        logger.warning(f"Reviewer-trim auto-update failed for pattern {pattern_id}: {e}")


def _handle_adjust_correction(db, pattern_service, slug, episode_id, original_ad, data,
                              addressing_mode=None):
    """Handle correction_type='adjust' (stored as 'boundary_adjustment')."""
    original_start = original_ad.get('start')
    original_end = original_ad.get('end')
    pattern_id = original_ad.get('pattern_id')

    adjusted_start = data.get('adjusted_start')
    adjusted_end = data.get('adjusted_end')
    if adjusted_start is None or adjusted_end is None:
        return error_response('Missing adjusted boundaries', 400)
    sponsor_override, sponsor_error = _modal_sponsor(data)
    if sponsor_error:
        return sponsor_error
    episode, markers = _load_episode_markers(db, slug, episode_id)
    bounds_error = _validate_span_bounds(episode, adjusted_start, adjusted_end)
    if bounds_error:
        return bounds_error
    adjusted_start, adjusted_end = float(adjusted_start), float(adjusted_end)
    # Above 0 an adjust approves a held marker at once, so it gets confirm's window; at 0 it waits for the recut.
    widen_s = resolve_held_widen_seconds(db)
    if widen_s > 0:
        cap = resolve_max_boundary_shift(db)
        for m in markers or []:
            if _matches_held_marker(m, original_start, original_end, 0.5):
                win_start, win_end = _held_window_for(
                    db, slug, episode_id, episode, markers, m, widen_s, cap)
                if adjusted_start < win_start or adjusted_end > win_end:
                    return error_response(
                        'Adjusted bounds must lie within the reviewed span', 400)
                break

    logger.info(f"CORRECTION: type=adjust, episode={slug}/{episode_id}, pattern_id={pattern_id}, "
                f"original={original_start:.1f}-{original_end:.1f}, adjusted={adjusted_start:.1f}-{adjusted_end:.1f}")

    adjusted_text = None
    transcript = db.get_transcript_for_timestamps(slug, episode_id)
    if transcript:
        adjusted_text = extract_transcript_segment(transcript, adjusted_start, adjusted_end)

    if pattern_id:
        pieces = [{'id': pattern_id, 'start': adjusted_start, 'end': adjusted_end}]
        _mark_named_sponsor_local(db, sponsor_override)
        pattern_service.record_pattern_match(pattern_id, episode_id)
        logger.info(f"Recorded adjustment as confirmation for pattern {pattern_id}")

        _maybe_rewrite_pattern_from_adjustment(
            db, pattern_service, pattern_id, transcript,
            original_start, original_end, adjusted_start, adjusted_end,
        )
    else:
        pieces = _learn_new_patterns(
            db, pattern_service, slug, episode_id, adjusted_start, adjusted_end, original_ad,
            label='adjusted', sponsor_override=sponsor_override)
        pattern_id = pieces[0]['id'] if pieces else None

    outcomes = _store_pieces_audio(db, slug, episode_id, pieces, force_id=pattern_id)
    for stored_id, result in outcomes:
        if result.stored:
            db.set_pattern_audio_removed(stored_id, False)

    # Judge conflicts against the adjusted bounds: they are the span the
    # user is asserting is ad. The pre-adjustment bounds can cover an
    # unrelated overlapping span whose rejection must survive.
    deleted = db.delete_conflicting_corrections(
        db.get_podcast_row(slug)['id'], episode_id, 'boundary_adjustment', adjusted_start, adjusted_end)
    if deleted:
        logger.info(
            f"Deleted {deleted} conflicting false_positive correction(s) "
            f"for {slug}/{episode_id}")
        _restore_rejected_matches(db, slug, episode_id, adjusted_start, adjusted_end)

    db.create_pattern_correction(
        correction_type='boundary_adjustment',
        pattern_id=pattern_id,
        episode_id=episode_id,
        original_bounds={'start': original_start, 'end': original_end},
        corrected_bounds={'start': adjusted_start, 'end': adjusted_end},
        text_snippet=adjusted_text,
        podcast_id=db.get_podcast_row(slug)['id'],
        addressing_mode=addressing_mode,
    )

    # A held marker moves and is approved like confirm+trim; a cut marker is not held and is left alone.
    if widen_s > 0:
        _mark_held_marker_approved(
            db, slug, episode_id, original_start, original_end,
            new_start=adjusted_start, new_end=adjusted_end,
        )

    return json_response({'message': 'Adjustment recorded', 'pattern_id': pattern_id,
                          **fingerprint_response_fields(outcomes)})


def _decision_needs_recut(db, slug, episode_id) -> bool:
    """Whether the decision just recorded can change the cuts or the ad chapters; any doubt answers True."""
    try:
        # Local imports: api/episodes imports this package, and publish pulls in the pipeline.
        from api.episodes import common
        from api.episodes.runs import _apply_needs_chapters_only
        from main_app.pipeline.publish import ad_chapters_would_change
        episode = db.get_episode(slug, episode_id)
        if (not episode
                or episode.get('status') != EpisodeStatus.PROCESSED
                or episode.get('pending_recut_at')):
            return True
        markers = common._markers_from_row(episode)
        if markers is None:
            return True
        if not _apply_needs_chapters_only(db, slug, episode_id, episode, markers):
            return True
        return ad_chapters_would_change(slug, episode_id, markers, episode=episode)
    except Exception as exc:  # noqa: BLE001 - failing safe means stamping
        logger.warning('[%s:%s] Recut check after a correction failed, stamping: %s',
                       slug, episode_id, exc)
        return True


def _with_marker_state(db, slug, episode_id, response, spans, recut_pending=True):
    """Add recut_pending and the marker's stored state, found at any of spans, to a 2xx correction body."""
    episode, markers = _load_episode_markers(db, slug, episode_id)
    marker = None
    for start, end in spans:
        marker = find_marker_in_list(markers, start, end, 0.5)
        if marker is not None:
            break
    body = response.get_json(silent=True)
    if marker is None or not isinstance(body, dict):
        return response
    body['recut_pending'] = recut_pending
    body['marker'] = {
        'start': marker.get('start'),
        'end': marker.get('end'),
        'approved': bool(marker.get('approved')),
        'was_cut': bool(marker.get(
            'was_cut', episode.get('status') == EpisodeStatus.PROCESSED)),
        'hold_reason': marker.get('hold_reason') if marker.get('held_for_review') else None,
    }
    return json_response(body, response.status_code)


def _with_vote_offers(db, slug, episode_id, original_ad, payload):
    """Add the AdSieve and SponsorBlock downvote offers to a reject payload. Never fails the correction."""
    offers = (('adsieveVoteOffer', lambda: downvote_offer(db, original_ad.get('pattern_id'))),
              ('sponsorblockVoteOffer', lambda: sbv.downvote_offer(
                  db, slug, episode_id, original_ad.get('start'), original_ad.get('end'))))
    for key, build in offers:
        try:
            offer = build()
        except Exception as exc:  # noqa: BLE001 - a vote must never fail the correction
            logger.warning('%s after a correction failed: %s', key, type(exc).__name__)
            continue
        if offer is not None:
            payload[key] = offer
    return payload


def _streamed_locked(db, slug, episode_id):
    """409 while the episode is a stream preview: its markers are provisional and not correctable."""
    episode = db.get_episode(slug, episode_id)
    if episode and episode.get('status') == EpisodeStatus.STREAMED:
        return error_response('Corrections are locked until the full processing run finishes', 409)
    return None


@api.route('/episodes/<slug>/<episode_id>/corrections', methods=['POST'])
@log_request
def submit_correction(slug, episode_id):
    """Submit a correction for a detected ad.

    Types: confirm (detection correct, bumps confirmation_count), reject (not an ad, bumps
    false_positive_count), adjust (ad with corrected boundaries), create (user marks an
    ad the detector missed).
    """
    db = get_database()

    locked = _streamed_locked(db, slug, episode_id)
    if locked:
        return locked

    data = request.get_json()
    if not data:
        return error_response('No data provided', 400)

    correction_type = data.get('type')
    if correction_type not in ('confirm', 'reject', 'adjust', 'create', 'split',
                               'recategorize'):
        return error_response('Invalid correction type', 400)

    # Get pattern service for recording corrections
    pattern_service = PatternService(db)

    # 'create' marks a brand-new ad on an episode the LLM missed. Boundaries
    # and metadata are top-level, not under `original_ad`. Branch out early
    # so the existing review-flow validation below stays simple.
    if correction_type == 'create':
        response = _submit_correction_create(db, slug, episode_id, data)
        if getattr(response, 'status_code', 500) < 400:
            db.mark_episode_pending_recut(slug, episode_id)
        return response

    original_ad = data.get('original_ad', {})
    original_start = original_ad.get('start')
    original_end = original_ad.get('end')

    if original_start is None or original_end is None:
        return error_response('Missing original ad boundaries', 400)
    try:
        original_start = original_ad['start'] = float(original_start)
        original_end = original_ad['end'] = float(original_end)
    except (TypeError, ValueError):
        return error_response('Original ad boundaries must be numbers', 400)
    if not (math.isfinite(original_start) and math.isfinite(original_end)):
        return error_response('Original ad boundaries must be numbers', 400)

    # A keep/mark marker is left in on purpose, so confirm/reject/adjust would
    # record a decision the cut can never honor (recategorize is exempt).
    # Unscoped by pending-review: a keep/mark marker clears its hold.
    current_markers = _load_markers(db, slug, episode_id)
    target_marker = find_marker_in_list(
        current_markers, original_start, original_end, 0.5)
    if (correction_type != 'recategorize'
            and target_marker is not None
            and is_keep_like(target_marker.get('action_applied'))):
        return error_response(
            'This segment is kept for this feed. Change its category to correct it.',
            409
        )

    count_pattern = True
    marker_pattern_id = (target_marker or {}).get('pattern_id')
    if correction_type == 'reject' and marker_pattern_id:
        covered = covers_most_of_match(target_marker, original_start, original_end)
        sent_id = original_ad.get('pattern_id')
        if not sent_id and covered:
            original_ad['pattern_id'] = marker_pattern_id
            logger.info(f"Reject in {slug}/{episode_id} adopts pattern {marker_pattern_id} from its marker")
        elif sent_id == marker_pattern_id and not covered:
            count_pattern = False
        if not covered and (not sent_id or sent_id == marker_pattern_id):
            logger.info(f"Reject in {slug}/{episode_id} covers half or less of pattern "
                        f"{marker_pattern_id}'s match; not counted against it")

    drop_deleted_pattern_id(db, original_ad, slug, episode_id)
    mode = (target_marker or {}).get('addressing_mode')
    if correction_type == 'confirm':
        response = _handle_confirm_correction(
            db, pattern_service, slug, episode_id, original_ad, data,
            addressing_mode=mode
        )
    elif correction_type == 'reject':
        response = _handle_reject_correction(
            db, slug, episode_id, original_ad, addressing_mode=mode, count_pattern=count_pattern)
    elif correction_type == 'adjust':
        response = _handle_adjust_correction(
            db, pattern_service, slug, episode_id, original_ad, data,
            addressing_mode=mode
        )
    elif correction_type == 'split':
        response = _submit_correction_split(
            db, pattern_service, slug, episode_id, original_ad, data
        )
    elif correction_type == 'recategorize':
        response = _handle_recategorize_correction(
            db, slug, episode_id, original_ad, data
        )
    else:
        # Unreachable: the guard above restricts the value. Kept so a future
        # type added to validation but not here returns 400, not a 500.
        return error_response('Invalid correction type', 400)

    # Stamp for a later bulk apply rather than doing the work now: one episode
    # often collects several decisions, and each should not rewrite its audio or
    # its chapters. The apply decides which of the two an episode needs.
    if getattr(response, 'status_code', 500) < 400:
        # A review decision that leaves the cuts and chapters as they are (a held
        # marker that was never cut, rejected) must not invite a pointless re-render.
        # 'split' always rewrites markers, so it keeps stamping.
        needs_recut = (correction_type not in ('confirm', 'reject', 'adjust', 'recategorize')
                       or _decision_needs_recut(db, slug, episode_id))
        if needs_recut:
            db.mark_episode_pending_recut(slug, episode_id)
        if correction_type in ('confirm', 'reject', 'adjust', 'recategorize'):
            spans = [(original_start, original_end)]
            try:
                spans.append((float(data['adjusted_start']), float(data['adjusted_end'])))
            except (KeyError, TypeError, ValueError):
                pass
            response = _with_marker_state(db, slug, episode_id, response, spans,
                                          recut_pending=needs_recut)
    return response


@api.route('/episodes/<slug>/<episode_id>/corrections/<int:correction_id>', methods=['DELETE'])
@log_request
def delete_episode_correction(slug, episode_id, correction_id):
    """Delete one correction row of this episode.

    Only the row goes: patterns, fingerprints, audio and stored markers are untouched, so the
    effect shows on the next redetect or recut, when the validator no longer sees the correction.
    """
    db = get_database()
    podcast = db.get_podcast_row(slug)
    if not podcast or not db.get_episode(slug, episode_id):
        return error_response('Episode not found', 404)
    locked = _streamed_locked(db, slug, episode_id)
    if locked:
        return locked
    if not db.delete_episode_correction(podcast['id'], episode_id, correction_id):
        return error_response('Correction not found', 404)
    logger.info(f"CORRECTION: type=delete, episode={slug}/{episode_id}, correction_id={correction_id}")
    return json_response({'deleted': True, 'correctionId': correction_id})


# ========== Import/Export Endpoints ==========

@api.route('/patterns/export', methods=['GET'])
@log_request
def export_patterns():
    """Export patterns as JSON for backup or sharing.

    Query: include_disabled and include_corrections (default false); ids (optional
    comma-separated; only those rows, intersected with the include_disabled filter).
    """
    db = get_database()

    include_disabled = request.args.get('include_disabled', 'false').lower() == 'true'
    include_corrections = request.args.get('include_corrections', 'false').lower() == 'true'
    ids_param = request.args.get('ids')

    # Get patterns
    patterns = db.get_ad_patterns(active_only=not include_disabled)

    if ids_param:
        try:
            wanted = {int(x) for x in ids_param.split(',') if x.strip()}
        except ValueError:
            return error_response('ids must be a comma-separated list of integers', 400)
        if wanted:
            patterns = [p for p in patterns if int(p['id']) in wanted]

    # Build export data
    export_data = {
        'version': '1.0',
        'exported_at': utc_now_iso(),
        'pattern_count': len(patterns),
        'patterns': []
    }

    for pattern in patterns:
        pattern_data = {
            'scope': pattern.get('scope'),
            'text_template': pattern.get('text_template'),
            'intro_variants': pattern.get('intro_variants'),
            'outro_variants': pattern.get('outro_variants'),
            'sponsor': pattern.get('sponsor'),
            'confirmation_count': pattern.get('confirmation_count', 0),
            'false_positive_count': pattern.get('false_positive_count', 0),
            'is_active': bool(pattern.get('is_active', True)),
            'created_at': pattern.get('created_at'),
            'source': pattern.get('source') or PATTERN_SOURCE_LOCAL,
        }
        # Unset stays absent (issue #565). An explicit null re-imports as a
        # present-and-None category, which _row_with_category exists to prevent.
        if pattern.get('category'):
            pattern_data['category'] = pattern['category']

        # Include network/podcast IDs for scoped patterns
        if pattern.get('network_id'):
            pattern_data['network_id'] = pattern['network_id']
        if pattern.get('podcast_id'):
            pattern_data['podcast_id'] = pattern['podcast_id']
        if pattern.get('dai_platform'):
            pattern_data['dai_platform'] = pattern['dai_platform']

        # Optionally include corrections
        if include_corrections:
            corrections = db.get_pattern_corrections(pattern_id=pattern['id'])
            if corrections:
                pattern_data['corrections'] = corrections

        export_data['patterns'].append(pattern_data)

    return json_response(export_data)


_IMPORT_MODES = ('merge', 'replace', 'supplement')


def _is_empty_replace_request(patterns, mode) -> bool:
    """Empty patterns with mode=replace would wipe the table; almost never
    what the caller meant, so the route returns a 400 instead."""
    return mode == 'replace' and not patterns


def _validate_import_items(db, patterns):
    """Validate up front so a malformed payload is rejected before any write.

    Replace-mode must not half-apply: deleting every pattern then failing on a bad item would
    leave an empty table. Validation plus a single transaction makes it all-or-nothing.
    Returns (valid_patterns, error_response_or_None).
    """
    valid_patterns = []
    for idx, pattern_data in enumerate(patterns):
        if not isinstance(pattern_data, dict):
            return None, error_response(
                f'patterns[{idx}] is not an object',
                400,
            )
        scope = pattern_data.get('scope')
        if scope not in PATTERN_SCOPES:
            return None, error_response(
                f'patterns[{idx}] has missing or invalid scope',
                400,
            )
        if scope == 'platform':
            try:
                pattern_data['dai_platform'] = validate_platform_scope(db, pattern_data.get('dai_platform'))
            except PlatformScopeNotReady:
                return None, _upgrade_incomplete_response()
            except UnknownPlatform:
                return None, error_response(
                    f'patterns[{idx}] has scope platform without a known dai_platform',
                    400,
                )
        # Category resolves to a segment action at detection time; an
        # unrecognized value would silently fall back to the default action.
        category = pattern_data.get('category')
        if category is not None and category not in SEGMENT_CATEGORIES:
            return None, error_response(
                f'patterns[{idx}] has invalid category',
                400,
            )
        valid_patterns.append(pattern_data)
    return valid_patterns, None


_IMPORT_TEXT_FIELDS = ('text_template', 'network_id', 'podcast_id', 'dai_platform')
def _import_source(pattern_data: dict) -> str:
    """sponsorblock survives an import; any other source (or an unknown one) imports as local, as before."""
    return PATTERN_SOURCE_SPONSORBLOCK if is_local_only(pattern_data) else PATTERN_SOURCE_LOCAL


_IMPORT_LIST_FIELDS = ('intro_variants', 'outro_variants')


def _decode_variants(value):
    """Variants as a list of strings, or None when unreadable. Older exports carry them JSON-encoded, some twice."""
    decoded = decode_json_list(value, 3)
    return decoded if decoded is not None and all(isinstance(v, str) for v in decoded) else None


def _known_sponsor_id(db, raw, known_ids):
    """Existing sponsor id for a raw import name, looked up once per distinct name in `known_ids`."""
    if raw not in known_ids:
        known_ids[raw] = find_known_sponsor(db, raw)
    return known_ids[raw]


def _import_row_reasons(db, row, known_ids, variants):
    """Reasons an import row is refused: hostile characters, or a new sponsor name that fails the name rule.

    `variants` maps each present variants field to its decoded list, or None when unreadable.
    """
    reasons = validate_text_fields(
        {field: row.get(field) for field in _IMPORT_TEXT_FIELDS},
        {field: variants.get(field) or [] for field in _IMPORT_LIST_FIELDS})
    if row.get('sponsor') is not None:
        reason = validate_name_chars(row['sponsor'], 'sponsor')
        if reason:
            reasons.append(reason)
        elif _known_sponsor_id(db, row['sponsor'], known_ids) is None:
            # A name the import would create gets the sync name rule, applied after sanitizing;
            # sync judges the raw name. Existing sponsors are not rechecked.
            reason = validate_sponsor_text(row['sponsor'], 'sponsor', sanitize=True)
            if reason:
                reasons.append(reason)
    return reasons


def _refuse_hostile_import_rows(db, rows, known_ids):
    """Split rows into (clean_rows, rejected, warnings); entries are {'index', 'reasons'} by upload position.

    A variants field that cannot be read is dropped with a warning; the rest of the row still imports.
    """
    clean_rows, rejected, warnings = [], [], []
    for index, row in enumerate(rows):
        variants = {field: _decode_variants(row[field])
                    for field in _IMPORT_LIST_FIELDS if row.get(field) is not None}
        reasons = _import_row_reasons(db, row, known_ids, variants)
        if reasons:
            rejected.append({'index': index, 'reasons': reasons})
            logger.warning(f"Import row {index} refused: {reasons!r}")
            continue
        notes = []
        for field, decoded in variants.items():
            if decoded is None:
                notes.append(f'{field} could not be read and was not imported')
            else:
                decoded = [v for v in decoded if v.strip()]
            row[field] = decoded
        if notes:
            warnings.append({'index': index, 'reasons': notes})
            logger.warning(f"Import row {index} imported without some fields: {notes!r}")
        clean_rows.append(row)
    return clean_rows, rejected, warnings


def _upsert_import_pattern(db, conn, pattern_data, existing, mode):
    """Apply one validated import item against an existing match (if any) on the caller's open
    transaction (no inner commit) so the whole import is atomic. Sponsor ids are
    pre-resolved into '_sponsor_id'. Returns 'imported', 'updated', or 'skipped'.
    """
    if existing:
        # A file row never edits a community row, so an equivalent one counts as present.
        if mode == 'supplement' or not is_own(existing):
            return 'skipped'
        # An exact match keeps its stored text and sponsor; an empty file value never clears a stored one.
        stored = {f: _decode_variants(existing.get(f)) or [] for f in _IMPORT_LIST_FIELDS}
        stored['category'] = existing.get('category')
        updates = {k: pattern_data.get(k) for k in stored
                   if pattern_data.get(k) and pattern_data.get(k) != stored[k]}
        if is_local_only(pattern_data) and not is_local_only(existing):
            updates['source'] = PATTERN_SOURCE_SPONSORBLOCK
        if updates:
            db._update_ad_pattern_conn(conn, existing['id'], **updates)
            return 'updated'
        return 'skipped'

    db._create_ad_pattern_conn(
        conn,
        scope=pattern_data.get('scope'),
        text_template=pattern_data.get('text_template'),
        sponsor_id=pattern_data.get('_sponsor_id'),
        podcast_id=pattern_data.get('podcast_id'),
        network_id=(pattern_data.get('network_id') or '').strip() or None,
        dai_platform=pattern_data.get('dai_platform'),
        intro_variants=pattern_data.get('intro_variants'),
        outro_variants=pattern_data.get('outro_variants'),
        category=pattern_data.get('category'),
        source=_import_source(pattern_data),
    )
    return 'imported'


def _import_row_key(row):
    """Identity of a pattern for import matching: resolved sponsor id, scope ids and whitespace-normalized text.

    A file row carries the id in '_sponsor_id'; a stored row in 'sponsor_id'.
    """
    return (row['_sponsor_id'] if '_sponsor_id' in row else row.get('sponsor_id'), row.get('scope'),
            (row.get('network_id') or '').strip() or None, row.get('podcast_id') or None,
            (row.get('dai_platform') or None) if row.get('scope') == 'platform' else None,
            ' '.join((row.get('text_template') or '').split()))


def _apply_pattern_imports(db, conn, valid_patterns, mode):
    """Apply the import on the caller's open transaction so replace-mode deletes and creates roll back together.

    Returns (imported, updated, skipped, kept, deleted_ids).
    """
    imported_count = 0
    updated_count = 0
    kept_count = 0
    skipped_count = 0
    deleted_ids = []

    # Only an identical pattern matches; sharing a sponsor does not.
    existing = db.get_ad_patterns(active_only=False)
    # Replace mode sees own rows only: community rows are neither deleted nor matched, so a colliding file row is added as local.
    if mode == 'replace':
        existing = [p for p in existing if is_own(p)]
    by_key = {}
    # An own row wins a key it shares with a community row, so the file updates the operator's own copy.
    # Among equals the lowest id wins, whatever order the query returned them in.
    for p in sorted(existing, key=lambda row: (not is_own(row), row['id'])):
        by_key.setdefault(_import_row_key(p), p)

    if mode == 'replace':
        # A pattern the file brings back is updated in place so its id, fingerprint and corrections stay.
        file_keys = {_import_row_key(p) for p in valid_patterns}
        by_key = {k: p for k, p in by_key.items() if k in file_keys}
        kept_ids = {p['id'] for p in by_key.values()}
        for p in existing:
            if p['id'] not in kept_ids:
                db._delete_ad_pattern_conn(conn, p['id'])
                deleted_ids.append(p['id'])
        kept_count = len(kept_ids)
        logger.info(f"Replace mode: kept {kept_count} patterns, deleted {len(deleted_ids)}")

    seen = set()

    for pattern_data in valid_patterns:
        key = _import_row_key(pattern_data)
        if key in seen:
            skipped_count += 1
            continue
        seen.add(key)
        match = by_key.get(key)
        result = _upsert_import_pattern(db, conn, pattern_data, match, mode)
        if result == 'imported':
            imported_count += 1
        elif result == 'updated':
            updated_count += 1
        else:
            skipped_count += 1

    return imported_count, updated_count, skipped_count, kept_count, deleted_ids


@api.route('/patterns/import', methods=['POST'])
@limiter.limit("3 per hour")
@log_request
def import_patterns():
    """Import patterns from JSON.

    Body: patterns (array) and mode: "merge" (default), "replace" (merge, then delete patterns the file
    lacks) or "supplement" (only add patterns not already stored).
    """
    db = get_database()
    data = request.get_json() or {}
    if not isinstance(data, dict):
        return error_response('No patterns provided', 400)

    # Inline mode validation so static analyzers see the bound check at the
    # request boundary. mode is constrained to one of three literal strings
    # before it flows anywhere else.
    raw_mode = data.get('mode', 'merge')
    if raw_mode == 'merge':
        mode = 'merge'
    elif raw_mode == 'replace':
        mode = 'replace'
    elif raw_mode == 'supplement':
        mode = 'supplement'
    else:
        return error_response('Invalid mode. Use "merge", "replace", or "supplement"', 400)

    patterns = data.get('patterns')
    if patterns is None:
        return error_response('No patterns provided', 400)

    if _is_empty_replace_request(patterns, mode):
        return error_response(
            'Empty patterns with mode=replace would wipe the table; '
            'use mode=merge or mode=supplement instead',
            400,
        )

    if not patterns:
        # No-op for merge / supplement on an empty list. mode is constrained
        # to a literal from the inline check above, so echoing it back is
        # safe even though it originated as user input.
        return json_response({
            'mode': mode,
            'imported': 0,
            'updated': 0,
            'skipped': 0,
            'kept': 0,
            'deleted': 0,
            'rejectedCount': 0,
            'rejected': [],
            'warnings': [],
            'message': 'No patterns in payload; nothing to do',
        })

    valid_patterns, err = _validate_import_items(db, patterns)
    if err is not None:
        return err

    known_ids = {}
    valid_patterns, rejected, warnings = _refuse_hostile_import_rows(db, valid_patterns, known_ids)
    if mode == 'replace' and rejected:
        return json_response({
            'error': (
                f'{len(rejected)} row(s) were refused, so mode=replace would delete patterns the file '
                'cannot restore. Nothing was changed. Use mode=merge to import the clean rows, '
                'or fix the listed rows and retry.'),
            'status': 400,
            'rejected': rejected,
        }, 400)

    # Resolve sponsor ids up front (this may create known_sponsors rows that commit
    # independently; an orphan is harmless if the import rolls back) so the atomic pattern
    # transaction has no inner commits and replace-mode is truly all-or-nothing.
    for pattern_data in valid_patterns:
        sponsor = pattern_data.get('sponsor')
        sponsor_id = _known_sponsor_id(db, sponsor, known_ids) if sponsor else None
        if sponsor and sponsor_id is None:
            sponsor_id = known_ids[sponsor] = get_or_create_known_sponsor(db, sponsor)
        pattern_data['_sponsor_id'] = sponsor_id

    conn = db.get_connection()
    try:
        conn.execute('BEGIN IMMEDIATE')
        imported_count, updated_count, skipped_count, kept_count, deleted_ids = _apply_pattern_imports(
            db, conn, valid_patterns, mode
        )
        conn.commit()
    except Exception:
        conn.rollback()
        logger.exception("Import failed; rolled back")
        return error_response('Import failed', 500)

    deleted_count = len(deleted_ids)
    preview_cache.drop_cached_slices(deleted_ids)

    logger.info(
        f"Import complete: {imported_count} imported, {updated_count} updated, "
        f"{skipped_count} skipped, {kept_count} kept, {deleted_count} deleted, {len(rejected)} refused")
    return json_response({
        'message': 'Import complete',
        'imported': imported_count,
        'updated': updated_count,
        'skipped': skipped_count,
        'kept': kept_count,
        'deleted': deleted_count,
        'rejectedCount': len(rejected),
        'rejected': rejected,
        'warnings': warnings,
    })


@api.route('/patterns/backfill-false-positives', methods=['POST'])
@log_request
def backfill_false_positive_texts():
    """Backfill text_snippet on false positive corrections that lack it, enabling
    cross-episode false positive matching."""
    db = get_database()
    conn = db.get_connection()

    # Get corrections without text
    cursor = conn.execute(f'''
        SELECT pc.id, pc.episode_id, pc.original_bounds, p.slug
        FROM pattern_corrections pc
        JOIN episodes e ON pc.podcast_id = e.podcast_id
                       AND pc.episode_id = e.episode_id
        JOIN podcasts p ON e.podcast_id = p.id
        WHERE pc.correction_type = 'false_positive'
        AND (pc.text_snippet IS NULL OR pc.text_snippet = '')
        AND {SNIPPET_EXCLUDED_SQL}
    ''', SNIPPET_EXCLUDED_SQL_PARAMS)  # noqa: S608 (SNIPPET_EXCLUDED_SQL is a fixed placeholder fragment)

    rows = cursor.fetchall()
    logger.info(f"Found {len(rows)} false positive corrections to backfill")

    updated = 0
    skipped = 0
    for row in rows:
        transcript = db.get_transcript_for_timestamps(row['slug'], row['episode_id'])
        if not transcript:
            skipped += 1
            continue

        bounds_str = row['original_bounds']
        if not bounds_str:
            skipped += 1
            continue

        try:
            bounds = json.loads(bounds_str)
            start, end = bounds.get('start'), bounds.get('end')
            if start is None or end is None:
                skipped += 1
                continue

            # Extract text
            text = extract_transcript_segment(transcript, start, end)
            if text and len(text) >= 50:
                conn.execute(
                    'UPDATE pattern_corrections SET text_snippet = ? WHERE id = ?',
                    (text, row['id'])
                )
                updated += 1
            else:
                skipped += 1
        except (json.JSONDecodeError, ValueError) as e:
            logger.warning(f"Failed to parse bounds for correction {row['id']}: {e}")
            skipped += 1

    conn.commit()
    logger.info(f"Backfill complete: {updated} updated, {skipped} skipped")

    return json_response({
        'message': 'Backfill complete',
        'updated': updated,
        'skipped': skipped
    })


# ========== Bulk operations + community ==========

def _resolve_bulk_target(db, data: dict, active_only_for_source: bool):
    """Shared validation for bulk-delete + bulk-disable; returns (ids, error_response).
    ids is None when error_response is set. User-supplied fields are coerced to their
    expected types before reaching a response or SQL query."""
    from utils.community_tags import PATTERN_SOURCES
    if not data.get('confirm'):
        return None, error_response('confirm: true is required', 400)
    try:
        expected = int(data['expected_count'])
    except (KeyError, TypeError, ValueError):
        return None, error_response('expected_count must be an integer', 400)

    raw_ids = data.get('ids')
    source = data.get('source')
    if raw_ids is not None and not isinstance(raw_ids, list):
        return None, error_response('ids must be a list of integers', 400)
    if not raw_ids and source not in PATTERN_SOURCES:
        return None, error_response('Provide either ids or a valid source', 400)

    if raw_ids:
        try:
            ids = [int(x) for x in raw_ids]
        except (TypeError, ValueError):
            return None, error_response('ids must contain only integers', 400)
    else:
        rows = db.get_patterns_by_source(source, active_only=active_only_for_source)
        ids = [int(r['id']) for r in rows]

    if len(ids) != expected:
        return None, error_response(
            f'expected_count mismatch (expected {expected}, matched {len(ids)})',
            400,
        )
    return ids, None


@api.route('/patterns/bulk-delete', methods=['POST'])
@log_request
def bulk_delete_patterns():
    """Hard-delete patterns. Body: {ids?, source?, confirm: true, expected_count: N}.

    Either `ids` or `source` is required. `expected_count` must match the number of matched
    rows or the call is rejected with 400 (fat-finger guard).
    """
    db = get_database()
    ids, err = _resolve_bulk_target(db, request.get_json() or {}, active_only_for_source=False)
    if err is not None:
        return err
    deleted = db.bulk_delete_patterns(ids)
    preview_cache.drop_cached_slices(ids)
    return json_response({'deleted': deleted, 'ids': ids})


@api.route('/patterns/bulk-disable', methods=['POST'])
@log_request
def bulk_disable_patterns():
    """Mark patterns is_active=0. Same shape and guards as bulk-delete."""
    db = get_database()
    ids, err = _resolve_bulk_target(db, request.get_json() or {}, active_only_for_source=True)
    if err is not None:
        return err
    disabled = db.bulk_disable_patterns(ids)
    return json_response({'disabled': disabled, 'ids': ids})


def _coerce_overrides(raw):
    """Validate and coerce the optional `overrides` body field.

    Expects ``{ "<pattern_id>": { sponsor?, sponsor_aliases? } }``. Drops keys that are not int-coercible, fields
    outside that set (a legacy `sponsor_tags` included) and mistyped values, so a malformed body cannot reach the
    export pipeline. Returns None when `raw` is None; raises ValueError when present but not a dict.
    """
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ValueError('overrides must be a JSON object keyed by pattern id')
    out = {}
    for k, v in raw.items():
        try:
            pid = int(k)
        except (TypeError, ValueError):
            continue
        if not isinstance(v, dict):
            continue
        cleaned = {}
        if isinstance(v.get('sponsor'), str):
            cleaned['sponsor'] = v['sponsor']
        aliases = v.get('sponsor_aliases')
        if isinstance(aliases, list) and all(isinstance(x, str) for x in aliases):
            cleaned['sponsor_aliases'] = aliases
        out[pid] = cleaned
    return out


def _coerce_tier_choices(raw):
    """Validate the optional `tiers` body field: pattern id -> sharing tier name."""
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ValueError('tiers must be a JSON object keyed by pattern id')
    out = {}
    for key, value in raw.items():
        try:
            pid = int(key)
        except (TypeError, ValueError):
            continue
        if value in TIER_NAMES:
            out[pid] = value
    return out


def _review_entries(ready_ids, ready):
    """What the review step shows for each ready pattern: the exact body and its dedupe band."""
    submissions, bands = [], []
    for pid, payload in zip(ready_ids, ready, strict=True):
        body = body_from_payload(payload)
        submissions.append({'id': pid, 'tier': body['tier'], 'body': body, 'base': payload['base']})
        bands.append({'id': pid, **payload['dedupe_band']})
    return submissions, bands


@api.route('/patterns/preview-export', methods=['POST'])
@log_request
def preview_export_to_community():
    """Dry-run which pattern ids pass the quality gates; warned ones stay in ``ready``, skipped ones only in ``omitted_count``."""
    body = request.get_json(silent=True) or {}
    ids = coerce_int_ids(body.get('ids'))
    if not ids:
        return error_response('ids required (non-empty list of integers)', 400)
    try:
        overrides = _coerce_overrides(body.get('overrides'))
    except ValueError as e:
        return error_response(str(e), 400)
    try:
        tier_choices = _coerce_tier_choices(body.get('tiers'))
    except ValueError as e:
        return error_response(str(e), 400)
    db = get_database()
    contributing = community_consent.is_contributing(db)
    ready, rejected, warnings, omitted, tiers = check_readiness(
        ids, db, overrides=overrides, unused_days=unused_days_setting(db), tier_choices=tier_choices,
        band=contributing)
    left_out_ids = {r['id'] for r in rejected} | {o['id'] for o in omitted}
    ready_ids = [i for i in ids if i not in left_out_ids]
    submissions, dedupe_bands = _review_entries(ready_ids, ready) if contributing else ([], [])
    return json_response({
        'ready': ready_ids,
        'submissions': submissions,
        'dedupe': dedupe_bands,
        'warnings': warnings,
        'tiers': tiers,
        'rejected': rejected,
        'omitted_count': len(omitted),
        'omitted_reasons': {reason: sum(1 for o in omitted if o['reason'] == reason)
                            for reason in ('disabled', 'unused', 'submitted', 'queued')},
        'ready_count': len(ready_ids),
        'warning_count': len(warnings),
        'rejected_count': len(rejected),
        'pattern_count': len(ready),
    })


@api.route(PATTERN_ROUTE + '/vote', methods=['POST'])
@log_request
def vote_on_pattern(pattern_id: int):
    """Vote up, down (with a reason) or undo on an AdSieve pattern; the write goes through the outbox."""
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return error_response('JSON body required', 400)
    db = get_database()
    try:
        pattern = cast_vote(db, pattern_id, data.get('vote'), data.get('reason'))
    except VoteError as exc:
        return coded_error_response(exc.message, exc.status, exc.code)
    return json_response(_pattern_view(db, pattern))


@api.route(PATTERN_ROUTE + '/protect', methods=['POST'])
@log_request
def protect_pattern(pattern_id: int):
    """Set protected_from_sync=1 on a community pattern."""
    db = get_database()
    pattern = db.get_ad_pattern_by_id(pattern_id)
    if not pattern:
        return error_response('pattern not found', 404)
    if (pattern.get('source') or PATTERN_SOURCE_LOCAL) != PATTERN_SOURCE_COMMUNITY:
        return error_response('only community patterns can be protected', 400)
    db.set_pattern_protected(pattern_id, True)
    return json_response({'pattern_id': pattern_id, 'protected_from_sync': 1})


@api.route(PATTERN_ROUTE + '/protect', methods=['DELETE'])
@log_request
def unprotect_pattern(pattern_id: int):
    """Set protected_from_sync=0 on a community pattern."""
    db = get_database()
    pattern = db.get_ad_pattern_by_id(pattern_id)
    if not pattern:
        return error_response('pattern not found', 404)
    db.set_pattern_protected(pattern_id, False)
    return json_response({'pattern_id': pattern_id, 'protected_from_sync': 0})
