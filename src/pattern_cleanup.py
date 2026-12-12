"""Scheduled review of learned patterns with approval and undo."""
from __future__ import annotations

import fcntl
import hashlib
import json
import logging
import math
import os
import re
import tempfile
import threading
from functools import partial

import run_context
import time
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path

from brand_matchers import count_brand_occurrences, get_sponsor_row_or_stub, normalize_aliases
from config import SEGMENT_CATEGORIES
from rapidfuzz import fuzz

from database import Database
from database.error_text import redact_error
from database.pattern_cleanup import CLEANUP_STATS_KINDS
from database.settings import registry_default
from llm_client import (
    LLMDisabledError, ProviderRateLimitedError, get_effective_provider_from_snapshot, llm_disabled,
)
from llm_capabilities import systemone_supported_phases
from llm_route import (
    LiveRoute, apply_failover, client_for_route, live_route_from, resolve_route,
    resolved_stage_slot, SLOT_SECONDARY,
)
from pattern_audio import (
    carry_audio_to_children, rebuild_audio_source, rebuild_pattern_audio, turned_off_audio_outcomes,
    unresolved_audio_outcomes,
)
from cleanup_shared import (
    MAX_REASONS, MAX_TOKENS, MIN_CONFIDENCE, NEW_PATTERNS_TRIGGER, PHASE, SCHEDULED_TRIGGERS,
    NEW_PATTERN_MAX_WAIT_S, auto_apply_in_effect,
    PatternCleanupCallError, SuggestionNotFoundError, SuggestionStaleError, SuggestionStateError,
    clamped_int as _clamped_int, next_invalid_marker, norm_name as _norm, short as _short,
)
from pattern_cleanup_hash import INVALID_MARKER, review_hash, stats_evidence_hash
from pattern_usage import UNUSED_DAYS_RANGE, is_unused
from pattern_variants import derive_intro_outro
from processing_queue import ProcessingQueue
import sponsor_cleanup
from sponsor_normalize import get_or_create_known_sponsor, sanitize_sponsor_name
from sponsor_service import (
    SponsorService, has_brand_evidence, learning_sponsor_blocked, prompt_sponsor_name, registry_name_set,
)
from text_pattern_matcher import MIN_TEXT_LENGTH, text_share_duration, word_timed_spans
from utils.constants import canonical_sponsor_key, names_the_show, sanitize_sponsor_label
from utils.cron import is_due, is_valid_expression
from utils.json_fields import decode_json_list
from utils.markers import usable_span
from utils.llm_call import call_llm, schema_format_for
from utils.llm_response import extract_json_object
from utils.pattern_catalog import invalidate_pattern_catalog_scope
from utils.pattern_edit import edit_state
from utils.pattern_merge import is_own, split_origin
from utils.pattern_similarity import canonicalize_for_dedupe, similarity
from utils.time import parse_iso_utc, utc_now, utc_now_iso

logger = logging.getLogger('podcast.pattern_cleanup')

_SPLIT_CHILD_FIELDS = (
    'scope', 'text_template', 'sponsor_id', 'sponsor', 'podcast_id', 'network_id',
    'dai_platform', 'intro_variants', 'outro_variants', 'source_language', 'category',
    'created_by', 'protected_from_sync', 'is_active', 'disabled_at', 'disabled_reason',
)
LOCK_FILENAME = '.pattern_cleanup.lock'
# Held briefly around every lock attempt so a status probe never makes a real start fail.
GATE_FILENAME = '.pattern_cleanup.gate.lock'
BATCH_SIZE_RANGE = (1, 200)
# A selection of patterns is cleaned in consecutive runs of this size, one request and one rate-limit charge.
SELECTION_BATCH_SIZE = 50
SELECTION_MAX_PATTERNS = 1000
SELECTION_LOCK_FILENAME = '.pattern_cleanup.selection.lock'
SELECTION_STATE_FILENAME = '.pattern_cleanup.selection.json'
# Between batches a scheduled run or new-patterns pass may hold the run lock; the selection waits this long.
SELECTION_LOCK_WAIT_SECONDS = 1800.0
SELECTION_LOCK_POLL_SECONDS = 5.0
CONTEXT_SECONDS = 45.0
RELOCATE_MIN_SCORE = 80
NEAR_SUBSTRING_MIN_SIMILARITY = 0.9
TRIM_MIN_WORDS = 5
TRIM_MIN_FRACTION = 0.10
# Alignment edges can wobble by a character at word boundaries.
OVERLAP_TOLERANCE_CHARS = 2
HIGH_FP_MIN = 2
# A sponsorless pattern of these categories is asked for its sponsor name.
NAMEABLE_CATEGORIES = ('sponsor', 'self_promo')
_MODEL_INPUT_FIELDS = (
    'text_template', 'sponsor_id', 'sponsor', 'category', 'intro_variants', 'outro_variants', 'is_active',
)
_STATS_INPUT_FIELDS = (
    *_MODEL_INPUT_FIELDS, 'created_at', 'last_matched_at',
    'confirmation_count', 'false_positive_count',
    # Also guards the pre-transaction source_context computed from the scanned snapshot.
    'podcast_id', 'created_from_episode_id',
)
# This many failed calls in a row means the route itself is broken, so the run stops.
MAX_CONSECUTIVE_CALL_ERRORS = 3
# A running row older than this is treated as dead rather than probed via the lock.
RUNNING_ROW_MAX_AGE = timedelta(hours=6)
# A new-patterns pass that ended on a call error or rate limit is not retried sooner than this.
NEW_PATTERNS_BACKOFF = timedelta(minutes=10)
# Longest a new-patterns model call may run, so one in flight when an episode starts ends soon.
NEW_PATTERNS_CALL_TIMEOUT = 60.0

REVIEW_SCHEMA = {
    "type": "object",
    "properties": {
        "action": {"type": "string", "enum": ["keep", "trim", "split", "rename"]},
        "text": {"type": ["string", "null"]},
        "sponsor": {"type": ["string", "null"]},
        "category": {"type": ["string", "null"], "enum": [*SEGMENT_CATEGORIES, None]},
        "pieces": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "text": {"type": "string"}, "sponsor": {"type": "string"},
                    "category": {"type": ["string", "null"], "enum": [*SEGMENT_CATEGORIES, None]},
                },
                "required": ["text", "sponsor"],
            },
        },
        "contaminated": {"type": "boolean"},
        "contamination_reason": {"type": ["string", "null"]},
        "confidence": {"type": "number"},
        "reasons": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["action", "confidence"],
}


class CleanupInProgressError(Exception):
    """Another cleanup run holds the lock."""


class UnsupportedCleanupRouteError(ValueError):
    pass


def unused_days_setting(db) -> int:
    return _clamped_int(db, 'pattern_cleanup_unused_days', UNUSED_DAYS_RANGE)


def _system_prompt(db) -> str:
    return db.get_setting('pattern_cleanup_prompt') or registry_default('pattern_cleanup_prompt')


def _decode_list(value) -> list:
    return decode_json_list(value) or []


def _before_snapshot(pattern: dict, context: str | None = None) -> dict:
    before = {
        'text_template': pattern.get('text_template'),
        'sponsor': pattern.get('sponsor'),
        'sponsor_id': pattern.get('sponsor_id'),
        'category': pattern.get('category'),
        'intro_variants': _decode_list(pattern.get('intro_variants')),
        'outro_variants': _decode_list(pattern.get('outro_variants')),
        'is_active': pattern.get('is_active'),
        'disabled_at': pattern.get('disabled_at'),
        'disabled_reason': pattern.get('disabled_reason'),
        'protected_from_sync': pattern.get('protected_from_sync'),
        # Refuse stale retire/flag decisions when counters change.
        'created_at': pattern.get('created_at'),
        'last_matched_at': pattern.get('last_matched_at'),
        'confirmation_count': pattern.get('confirmation_count'),
        'false_positive_count': pattern.get('false_positive_count'),
    }
    if context is not None:
        before['source_context'] = context
    return before


def _snapshot_fields(pattern: dict, fields: tuple[str, ...]) -> dict:
    return {field: _decode_list(pattern.get(field)) if field in (
        'intro_variants', 'outro_variants') else pattern.get(field) for field in fields}


def _suggestion_stale_fields(suggestion: dict) -> tuple[str, ...]:
    """Fields that must still match before approving; counters and disabled-state included."""
    fields = ['text_template', 'sponsor_id', 'sponsor']
    kind = suggestion['kind']
    payload = suggestion.get('payload') or {}
    if 'category' in (suggestion.get('before') or {}):
        fields.append('category')
    if kind == 'retire':
        fields.extend(('created_at', 'last_matched_at'))
    if kind == 'flag':
        fields.extend(('false_positive_count', 'confirmation_count'))
    if (kind == 'trim'
            or kind == 'flag' and payload.get('recommended') == 'trim'):
        fields.extend(('intro_variants', 'outro_variants'))
    elif (kind in ('retire', 'split')
            or kind == 'flag' and payload.get('recommended') != 'trim'):
        fields.extend(('is_active', 'disabled_at', 'disabled_reason'))
    return tuple(fields)


def _reject_stale_fields(suggestion: dict) -> tuple[str, ...]:
    """Reject only needs the fields that feed the review stamp; counters may have moved."""
    ignored = {
        'created_at', 'last_matched_at', 'false_positive_count',
        'confirmation_count', 'is_active', 'disabled_at', 'disabled_reason',
    }
    return tuple(field for field in _suggestion_stale_fields(suggestion)
                 if field not in ignored)


def _matches_snapshot(pattern: dict, snapshot: dict, fields: tuple[str, ...]) -> bool:
    if not isinstance(snapshot, dict):
        return False
    current = _snapshot_fields(pattern, fields)
    return all(field in snapshot and current[field] == snapshot[field] for field in fields)


def _suggestion_after_fields(suggestion: dict) -> tuple[str, ...]:
    kind = suggestion['kind']
    payload = suggestion.get('payload') or {}
    if kind == 'unnamed_sponsor':
        return ('sponsor_id', 'sponsor')
    if kind == 'rename':
        return ('sponsor_id', 'sponsor', 'category') if payload.get('category') else ('sponsor_id', 'sponsor')
    if kind == 'category':
        return ('category',)
    if kind in ('retire', 'split') or (
            kind == 'flag' and payload.get('recommended') != 'trim'):
        return ('is_active', 'disabled_at', 'disabled_reason')
    fields = ['text_template', 'intro_variants', 'outro_variants']
    if payload.get('sponsor'):
        fields.extend(('sponsor_id', 'sponsor'))
    if payload.get('category'):
        fields.append('category')
    return tuple(fields)


# Selection and stats

def is_reviewable(pattern: dict) -> bool:
    """An own pattern, or an AdSieve pattern the operator has edited."""
    return is_own(pattern) or edit_state(pattern) == 'edited'


def row_review_hash(row: dict) -> str:
    return review_hash(row.get('text_template'), row.get('sponsor'), row.get('category'))


def select_candidates(db, *, force: bool, batch_size: int) -> list[dict]:
    """Return learned patterns due for review after any run-level force reset."""
    out = []
    for row in db.get_cleanup_candidate_rows(force=force, batch_size=batch_size):
        if row.pop('has_pending_model', False) and not force:
            continue
        stamp = row.get('cleanup_reviewed_hash')
        if stamp == INVALID_MARKER or stamp == row_review_hash(row):
            continue
        out.append(row)
        if len(out) >= batch_size:
            break
    return out


def _suggestion(kind: str, confidence: float, reasons: list[str], payload: dict) -> dict:
    return {'kind': kind, 'confidence': confidence, 'reasons': reasons, 'payload': payload}


def _unnamed_sponsor_suggestion(db, pattern: dict) -> dict | None:
    """A suggestion when the pattern's sponsor, by name, alias or domain evidence, is absent from its text."""
    name = pattern.get('sponsor')
    text = pattern.get('text_template') or ''
    if not name or not text.strip():
        return None
    row = get_sponsor_row_or_stub(db, name)
    if (count_brand_occurrences(text, row)
            or has_brand_evidence(name, text, normalize_aliases(row.get('aliases')))):
        return None
    reason = ('The text does not contain the sponsor name, an alias, '
              'or a domain or promo code that matches it.')
    return _suggestion('unnamed_sponsor', 1.0, [reason], {'sponsor': name})


def stats_suggestions(db, pattern: dict, unused_days: int, now=None) -> list[dict]:
    """Retire, high-false-positive and unnamed-sponsor suggestions from stored data alone (no LLM)."""
    out = []
    if is_unused(pattern, unused_days, now):
        last = parse_iso_utc(pattern.get('last_matched_at'))
        reason = (f"No matches in {unused_days} days" if last
                  else f"Never matched in {unused_days} days")
        out.append(_suggestion('retire', 1.0, [reason], {
            'unused_days': unused_days,
            'last_matched_at': pattern.get('last_matched_at'),
            'created_at': pattern.get('created_at'),
            'confirmation_count': pattern.get('confirmation_count') or 0,
        }))
    fp = pattern.get('false_positive_count') or 0
    conf = pattern.get('confirmation_count') or 0
    if fp >= HIGH_FP_MIN and fp >= conf:
        out.append(_suggestion('flag', 1.0, [f"{fp} false positives against {conf} confirmations"], {
            'false_positive_count': fp, 'confirmation_count': conf, 'contaminated': False,
            'contamination_reason': None, 'recommended': 'disable',
        }))
    unnamed = _unnamed_sponsor_suggestion(db, pattern)
    if unnamed is not None:
        out.append(unnamed)
    return out


# Transcript context

def source_context(db, pattern: dict, cache: dict | None = None) -> str | None:
    """Transcript around the pattern in its source episode, span marked [[ ]]; None when unavailable.
    `cache` keeps decoded segments by (slug, episode_id) across one run."""
    slug, episode_id = pattern.get('podcast_id'), pattern.get('created_from_episode_id')
    template = (pattern.get('text_template') or '').strip()
    if not slug or not episode_id or not template:
        return None
    key = (slug, episode_id)
    if cache is not None and key in cache:
        segments = cache[key]
    else:
        try:
            segments = db.get_original_segments(slug, episode_id)
        except (TypeError, ValueError):
            segments = None
        if cache is not None:
            cache[key] = segments
    if not segments:
        return None

    offsets, parts, pos = [], [], 0
    for seg in segments:
        text = (seg.get('text') or '').strip()
        offsets.append((pos, pos + len(text)))
        parts.append(text)
        pos += len(text) + 1
    full = ' '.join(parts)
    lowered = full.lower()
    hay = lowered if len(lowered) == len(full) else full
    needle = template.lower() if hay is lowered else template
    align = fuzz.partial_ratio_alignment(needle, hay, score_cutoff=RELOCATE_MIN_SCORE)
    if not align:
        return None

    hit = [i for i, (s, e) in enumerate(offsets) if s < align.dest_end and e > align.dest_start]
    if not hit:
        return None
    start_t = float(segments[hit[0]].get('start') or 0.0) - CONTEXT_SECONDS
    end_t = float(segments[hit[-1]].get('end') or 0.0) + CONTEXT_SECONDS
    window = [i for i, seg in enumerate(segments)
              if float(seg.get('end') or 0.0) >= start_t and float(seg.get('start') or 0.0) <= end_t]
    lo, hi = offsets[window[0]][0], offsets[window[-1]][1]
    span_lo, span_hi = max(lo, align.dest_start), min(hi, align.dest_end)
    return f"{full[lo:span_lo]}[[{full[span_lo:span_hi]}]]{full[span_hi:hi]}"


# Review

def _snap_to_words(text: str, start: int, end: int) -> tuple[int, int]:
    while start > 0 and not text[start - 1].isspace():
        start -= 1
    while end < len(text) and not text[end].isspace():
        end += 1
    while start < end and text[start].isspace():
        start += 1
    while end > start and text[end - 1].isspace():
        end -= 1
    return start, end


def _phrase_re(words: list[str]) -> re.Pattern:
    return re.compile(r'(?<!\w)' + r'\s+'.join(map(re.escape, words)) + r'(?!\w)', re.IGNORECASE)


def _has_phrase(phrase: str | None, text: str) -> bool:
    """Whole-word, case-insensitive phrase match."""
    words = (phrase or '').split()
    return bool(words) and _phrase_re(words).search(text or '') is not None


def _tighten(original: str, start: int, end: int, frag: str) -> tuple[int, int]:
    """Shrink the window to the fragment's opening and closing words."""
    words = frag.split()
    window = original[start:end]
    n = min(3, len(words))
    first = _phrase_re(words[:n]).search(window) or _phrase_re(words[:1]).search(window)
    lasts = (list(_phrase_re(words[-n:]).finditer(window))
             or list(_phrase_re(words[-1:]).finditer(window)))
    if first and lasts and lasts[-1].end() > first.start():
        return start + first.start(), start + lasts[-1].end()
    return start, end


def _locate(fragment, original: str, language: str | None = None) -> tuple[int, int, str] | None:
    """(start, end, exact original window) when `fragment` is a near-substring of `original`."""
    if not isinstance(fragment, str):
        return None
    frag = ' '.join(fragment.split())
    if not frag or not original:
        return None
    lowered = original.lower()
    hay = lowered if len(lowered) == len(original) else original
    align = fuzz.partial_ratio_alignment(frag.lower() if hay is lowered else frag, hay)
    if not align:
        return None
    start, end = _snap_to_words(original, align.dest_start, align.dest_end)
    start, end = _tighten(original, start, end, frag)
    window = original[start:end]
    if similarity(canonicalize_for_dedupe(frag, language),
                  canonicalize_for_dedupe(window, language)) < NEAR_SUBSTRING_MIN_SIMILARITY:
        return None
    return start, end, window


def _clean_sponsor(raw, pattern: dict) -> str | None:
    slug = pattern.get('podcast_id')
    label = sanitize_sponsor_label(raw, show_name=pattern.get('podcast_title') or slug)
    if not label or names_the_show(label, slug):
        return None
    return sanitize_sponsor_name(label)


def _keeps_sponsor(pattern: dict, original: str, texts: list[str]) -> bool:
    """When the original names its sponsor, at least one kept text must too."""
    sponsor = pattern.get('sponsor')
    if not _has_phrase(sponsor, original):
        return True
    return any(_has_phrase(sponsor, t) for t in texts)


def _trim_keeps_sponsor(pattern: dict, original: str, kept: str, sponsors) -> bool:
    """A trim keeps the recorded sponsor, or some known sponsor when the text does not name it."""
    if _has_phrase(pattern.get('sponsor'), original):
        return _has_phrase(pattern.get('sponsor'), kept)
    if sponsors is None:
        sponsors = SponsorService(Database())
    return sponsors.find_sponsor_in_text(kept) is not None


def _validate_pieces(pieces, original: str, pattern: dict | None = None,
                     default_category: str | None = None) -> list[dict] | None:
    if not isinstance(pieces, list) or len(pieces) < 2:
        return None
    pattern = pattern or {}
    located = []
    for piece in pieces:
        if not isinstance(piece, dict):
            return None
        loc = _locate(piece.get('text'), original, pattern.get('source_language'))
        sponsor = _clean_sponsor(piece.get('sponsor'), pattern)
        if (loc is None or sponsor is None or len(loc[2]) < MIN_TEXT_LENGTH
                or not _has_phrase(sponsor, loc[2])):
            return None
        cleaned = {'text': loc[2], 'sponsor': sponsor}
        raw_category = piece.get('category') or default_category or pattern.get('category')
        if raw_category is not None:
            if raw_category not in SEGMENT_CATEGORIES:
                return None
            if raw_category != pattern.get('category'):
                cleaned['category'] = raw_category
        located.append((loc[0], loc[1], cleaned))
    located.sort(key=lambda item: item[0])
    for prev, nxt in zip(located, located[1:], strict=False):
        if nxt[0] < prev[1] - OVERLAP_TOLERANCE_CHARS:
            return None
    if not _keeps_sponsor(pattern, original, [item[2]['text'] for item in located]):
        return None
    return [item[2] for item in located]


def validate_review(pattern: dict, raw: dict, sponsors=None, *, trim_min_words: int = TRIM_MIN_WORDS) -> dict | None:
    """Gate the model answer; None means no suggestion. A trim removing under trim_min_words words and 10% is a keep."""
    original = pattern.get('text_template') or ''
    pid = pattern.get('id')
    raw_confidence = raw.get('confidence')
    if isinstance(raw_confidence, bool) or not isinstance(raw_confidence, (int, float)):
        logger.warning("pattern_cleanup: pattern %s review has invalid confidence", pid)
        return None
    try:
        confidence = float(raw_confidence)
    except OverflowError:
        logger.warning("pattern_cleanup: pattern %s review has invalid confidence", pid)
        return None
    if not math.isfinite(confidence) or not 0 <= confidence <= 1:
        logger.warning("pattern_cleanup: pattern %s review has invalid confidence", pid)
        return None
    if confidence < MIN_CONFIDENCE:
        logger.info("pattern_cleanup: pattern %s review dropped at confidence %.2f", pid, confidence)
        return None
    contaminated = raw.get('contaminated') is True
    raw_reasons = raw.get('reasons') if isinstance(raw.get('reasons'), list) else []
    reasons = [r for r in map(_short, raw_reasons) if r][:MAX_REASONS]
    verdict = {
        'action': 'keep', 'text': None, 'sponsor': None, 'category': None, 'pieces': [],
        'contaminated': contaminated,
        'contamination_reason': _short(raw.get('contamination_reason')) if contaminated else None,
        'confidence': round(confidence, 3), 'reasons': reasons,
    }
    proposed_category = raw.get('category')
    if proposed_category is not None:
        if proposed_category in SEGMENT_CATEGORIES:
            if proposed_category != pattern.get('category'):
                verdict['category'] = proposed_category
        else:
            logger.warning("pattern_cleanup: pattern %s review has invalid category %r",
                           pid, proposed_category)
    action = str(raw.get('action') or '').strip().lower()
    if action == 'keep':
        return verdict
    if action == 'trim':
        loc = _locate(raw.get('text'), original, pattern.get('source_language'))
        if loc is None or len(loc[2]) < MIN_TEXT_LENGTH:
            logger.warning("pattern_cleanup: pattern %s trim failed validation", pid)
            return verdict if contaminated else None
        sponsor = None
        if raw.get('sponsor') is not None:
            sponsor = _clean_sponsor(raw.get('sponsor'), pattern)
            if sponsor is None or not _has_phrase(sponsor, loc[2]):
                logger.warning("pattern_cleanup: pattern %s trim sponsor failed validation", pid)
                return verdict if contaminated else None
            if _norm(sponsor) == _norm(pattern.get('sponsor')):
                sponsor = None
        if sponsor is None and not _trim_keeps_sponsor(pattern, original, loc[2], sponsors):
            logger.warning("pattern_cleanup: pattern %s trim failed sponsor validation", pid)
            return verdict if contaminated else None
        total = len(original.split())
        removed = total - len(loc[2].split())
        if removed < trim_min_words and removed < total * TRIM_MIN_FRACTION:
            if sponsor is not None:
                verdict.update(action='rename', sponsor=sponsor)
            return verdict
        verdict.update(action='trim', text=loc[2], sponsor=sponsor)
        return verdict
    if action == 'split':
        pieces = _validate_pieces(
            raw.get('pieces'), original, pattern, default_category=verdict.get('category'))
        if pieces is None:
            logger.warning("pattern_cleanup: pattern %s split pieces failed validation", pid)
            return verdict if contaminated else None
        verdict.update(action='split', pieces=pieces)
        return verdict
    if action == 'rename':
        sponsor = _clean_sponsor(raw.get('sponsor'), pattern)
        if sponsor is None or not _has_phrase(sponsor, original):
            logger.warning("pattern_cleanup: pattern %s rename names a sponsor not in the text", pid)
            return verdict if contaminated else None
        if _norm(sponsor) == _norm(pattern.get('sponsor')):
            return verdict
        verdict.update(action='rename', sponsor=sponsor)
        return verdict
    logger.warning("pattern_cleanup: pattern %s review returned unknown action %r", pid, action)
    return verdict if contaminated else None


def _user_prompt(pattern: dict, context: str | None) -> str:
    sponsor = prompt_sponsor_name(pattern.get('sponsor'), pattern.get('sponsor_origin'))
    body = (f"Sponsor on record: {sponsor or 'unknown'}\n"
            f"Category on record: {pattern.get('category') or 'uncategorized'}\n\n"
            f"Pattern text:\n<<<\n{pattern.get('text_template') or ''}\n>>>\n\n")
    if not sponsor and pattern.get('category') in NAMEABLE_CATEGORIES:
        body += ('No sponsor is on record. If the text names the advertiser or the show being promoted, '
                 'use action "rename" and return that name as sponsor.\n\n')
    if context:
        return body + f"Transcript context:\n<<<\n{context}\n>>>"
    return body + "No transcript context is available; judge from the pattern text alone."


def review_pattern(pattern: dict, context: str | None, *, live: LiveRoute,
                   system_prompt: str | None = None, sponsors=None, auto: bool = False) -> dict | None:
    """One LLM review of a pattern, validated; None when the answer is unusable. auto: a queued new pattern's review."""
    if system_prompt is None:
        system_prompt = _system_prompt(Database())
    response, error = call_llm(
        llm_client=client_for_route(live.route),
        model=live.model,
        system_prompt=system_prompt,
        prompt=_user_prompt(pattern, context),
        llm_timeout=min(live.timeout, NEW_PATTERNS_CALL_TIMEOUT) if auto else live.timeout,
        max_retries=0 if auto else live.max_retries,
        max_tokens=MAX_TOKENS,
        slug=pattern.get('podcast_id') if pattern.get('scope') == 'podcast' else None,
        episode_id=None,
        call_label=f"pattern cleanup {pattern.get('id')}",
        phase_key=PHASE,
        route_phase=PHASE,
        provider=live.provider,
        credential_slot=live.credential_slot,
        response_format=schema_format_for(
            live.model, 'pattern_cleanup', REVIEW_SCHEMA,
            'Cleanup verdict for one learned ad pattern.', provider=live.provider),
    )
    if response is None:
        if isinstance(error, ProviderRateLimitedError):
            raise error
        raise PatternCleanupCallError(str(error) if error else 'no response')
    parsed, _ = extract_json_object(getattr(response, 'content', '') or '')
    if not isinstance(parsed, dict):
        logger.warning("pattern_cleanup: pattern %s review was not a JSON object", pattern.get('id'))
        return None
    return validate_review(pattern, parsed, sponsors, trim_min_words=1 if auto else TRIM_MIN_WORDS)


def review_sponsor(db, sponsor: dict, *, live: LiveRoute, claimed: set) -> dict | None:
    """One LLM review of a sponsor name, validated against the database; None when the answer is unusable."""
    response, error = call_llm(
        llm_client=client_for_route(live.route),
        model=live.model,
        system_prompt=sponsor_cleanup.SPONSOR_SYSTEM_PROMPT,
        prompt=sponsor_cleanup.build_prompt(db, sponsor),
        llm_timeout=live.timeout,
        max_retries=live.max_retries,
        max_tokens=MAX_TOKENS,
        slug=None,
        episode_id=None,
        call_label=f"pattern cleanup sponsor {sponsor['id']}",
        phase_key=PHASE,
        route_phase=PHASE,
        provider=live.provider,
        credential_slot=live.credential_slot,
        response_format=schema_format_for(
            live.model, 'pattern_cleanup_sponsor', sponsor_cleanup.SPONSOR_REVIEW_SCHEMA,
            'Cleanup verdict for one learned sponsor name.', provider=live.provider),
    )
    if response is None:
        if isinstance(error, ProviderRateLimitedError):
            raise error
        raise PatternCleanupCallError(str(error) if error else 'no response')
    parsed, _ = extract_json_object(getattr(response, 'content', '') or '')
    if not isinstance(parsed, dict):
        logger.warning("pattern_cleanup: sponsor %s review was not a JSON object", sponsor['id'])
        return None
    return sponsor_cleanup.validate_review(db, sponsor, parsed, claimed)


# Run

def _live_route(original_route) -> LiveRoute:
    return live_route_from(apply_failover(original_route))


def _suggestions_for(pattern: dict, stats: list[dict], verdict: dict | None) -> list[dict]:
    """Merge stats suggestions with the model's verdict."""
    out = list(stats)
    if verdict is None:
        return out
    flag = next((s for s in out if s['kind'] == 'flag'), None)
    reasons = list(verdict['reasons'])
    if verdict['contaminated'] and verdict['contamination_reason']:
        reasons.append(verdict['contamination_reason'])
    if verdict['contaminated']:
        if flag is None:
            flag = _suggestion('flag', verdict['confidence'], reasons, {
                'false_positive_count': pattern.get('false_positive_count') or 0,
                'confirmation_count': pattern.get('confirmation_count') or 0,
                'contaminated': True,
                'contamination_reason': verdict['contamination_reason'],
                'recommended': 'disable',
            })
            out.append(flag)
        else:
            flag['payload'].update(contaminated=True, recommended='disable',
                                   contamination_reason=verdict['contamination_reason'])
            flag['reasons'] += [reason for reason in reasons if reason not in flag['reasons']]
    action = verdict['action']
    category = verdict.get('category')
    if action == 'trim' and verdict['contaminated']:
        return out
    if action == 'rename' and verdict['contaminated']:
        return out
    if action == 'keep' and verdict['contaminated']:
        return out
    if action == 'trim' and flag is not None:
        flag['payload'].update(recommended='trim', trim_text=verdict['text'])
        if verdict.get('sponsor'):
            flag['payload']['sponsor'] = verdict['sponsor']
        if category:
            flag['payload']['category'] = category
        flag['reasons'] += [r for r in reasons if r not in flag['reasons']]
    elif action == 'trim':
        payload = {'text': verdict['text']}
        if verdict.get('sponsor'):
            payload['sponsor'] = verdict['sponsor']
        if category:
            payload['category'] = category
        out.append(_suggestion('trim', verdict['confidence'], reasons, payload))
    elif action == 'split':
        out.append(_suggestion('split', verdict['confidence'], reasons, {'pieces': verdict['pieces']}))
    elif action == 'rename':
        payload = {'sponsor': verdict['sponsor']}
        if category:
            payload['category'] = category
        out.append(_suggestion('rename', verdict['confidence'], reasons, payload))
    elif category:
        out.append(_suggestion('category', verdict['confidence'], reasons, {'category': category}))
    return out


def _record_invalid(db, pattern: dict, conn) -> None:
    """Count an unusable review; after INVALID_LIMIT the pattern is parked until a forced run."""
    marker = next_invalid_marker(pattern.get('cleanup_reviewed_hash'))
    db.stamp_pattern_cleanup_reviewed(pattern['id'], marker, conn=conn)


def _record_failure(db, pattern: dict) -> None:
    """Count a failed review like an unusable one so the pattern rotates back and parks."""
    try:
        with db.transaction(immediate=True) as conn:
            current = _pattern_on(conn, pattern['id'])
            if current is not None:
                _supersede_obsolete_model_pending(db, conn, current)
                if (_same_model_input(pattern, current)
                        and _same_review_metadata(pattern, current)):
                    _record_invalid(db, current, conn)
    except Exception as e:
        logger.warning("pattern_cleanup: pattern %s failure not recorded: %s", pattern['id'], e)
        db.clear_leaked_transaction(logger, 'pattern cleanup')


def _same_fields(expected: dict, current: dict, fields: tuple[str, ...]) -> bool:
    return _matches_snapshot(current, _snapshot_fields(expected, fields), fields)


def _same_model_input(expected: dict, current: dict) -> bool:
    return _same_fields(expected, current, _MODEL_INPUT_FIELDS)


def _same_suggestion_content(suggestion: dict, current: dict) -> bool:
    fields = [field for field in _suggestion_stale_fields(suggestion)
              if field not in ('false_positive_count', 'confirmation_count')]
    return _matches_snapshot(current, suggestion.get('before') or {}, tuple(fields))


def _obsolete_model_version(suggestion: dict, current: dict) -> bool:
    before = suggestion.get('before') or {}
    if 'category' not in before:
        return ('text_template' in before and 'sponsor' in before
                and review_hash(before.get('text_template'), before.get('sponsor'))
                != review_hash(current.get('text_template'), current.get('sponsor')))
    return ('text_template' in before and 'sponsor' in before
            and review_hash(before.get('text_template'), before.get('sponsor'), before.get('category'))
            != review_hash(current.get('text_template'), current.get('sponsor'), current.get('category')))


def _same_stats_input(expected: dict, current: dict) -> bool:
    return _same_fields(expected, current, _STATS_INPUT_FIELDS)


def _same_review_metadata(expected: dict, current: dict) -> bool:
    return all(expected.get(field) == current.get(field) for field in (
        'cleanup_reviewed_at', 'cleanup_reviewed_hash', 'cleanup_stats_reviewed'))


def _stats_evidence(kind: str, pattern: dict, payload: dict) -> str | None:
    if kind == 'retire':
        anchor = (payload.get('last_matched_at') or payload.get('created_at')
                  or pattern.get('created_at'))
        threshold = payload.get('unused_days')
        if anchor is None or threshold is None:
            return None
        evidence = {'inactive_since': anchor, 'unused_days': threshold}
    elif kind == 'flag':
        false_positives = payload.get('false_positive_count')
        if not isinstance(false_positives, int) or isinstance(false_positives, bool):
            return None
        evidence = {'false_positive_count': false_positives}
    elif kind == 'unnamed_sponsor':
        if not isinstance(payload.get('sponsor'), str):
            return None
        evidence = {'sponsor': payload['sponsor']}
    else:
        return None
    return stats_evidence_hash(kind, pattern.get('text_template'), pattern.get('sponsor'), evidence)


def _stats_acknowledgments(db, conn, pattern: dict) -> dict:
    acknowledgments = db.get_cleanup_stats_reviewed(pattern['id'], conn=conn)
    if acknowledgments is not None:
        return acknowledgments
    acknowledgments = {}
    for decision in db.get_cleanup_stat_decisions(pattern['id'], conn=conn):
        before = decision.get('before') or {}
        if ('text_template' not in before or 'sponsor' not in before
                or review_hash(before.get('text_template'), before.get('sponsor'))
                != review_hash(pattern.get('text_template'), pattern.get('sponsor'))):
            continue
        payload = decision.get('payload') or {}
        history_before = dict(before)
        history_before.setdefault('created_at', pattern.get('created_at'))
        history_before.setdefault('last_matched_at', payload.get('last_matched_at'))
        fingerprint = _stats_evidence(decision['kind'], history_before, payload)
        if fingerprint is not None:
            acknowledgments[decision['kind']] = fingerprint
    db.set_cleanup_stats_reviewed(pattern['id'], acknowledgments, conn=conn)
    return acknowledgments


def _acknowledge_stats_decision(db, conn, suggestion: dict, pattern: dict) -> None:
    kind = suggestion['kind']
    if kind not in CLEANUP_STATS_KINDS:
        return
    before = suggestion.get('before') or {}
    payload = suggestion.get('payload') or {}
    fingerprint = _stats_evidence(kind, before, payload)
    if fingerprint is None:
        return
    acknowledgments = _stats_acknowledgments(db, conn, pattern)
    acknowledgments[kind] = fingerprint
    db.set_cleanup_stats_reviewed(pattern['id'], acknowledgments, conn=conn)


def _decode_pending_rows(rows) -> list[dict]:
    decoded = []
    for row in rows:
        item = dict(row)
        for field in ('reasons', 'payload', 'before', 'applied'):
            item[field] = json.loads(item[field]) if item.get(field) else None
        decoded.append(item)
    return decoded


def _stats_only_suggestion(suggestion: dict) -> bool:
    if suggestion['kind'] in ('retire', 'unnamed_sponsor'):
        return True
    payload = suggestion.get('payload') or {}
    return (suggestion['kind'] == 'flag' and not payload.get('contaminated')
            and payload.get('recommended') != 'trim')


def _sets_sponsor(suggestion: dict) -> bool:
    """Whether a pending or proposed suggestion sets the pattern's sponsor."""
    payload = suggestion.get('payload') or {}
    if suggestion['kind'] == 'split':
        return any(piece.get('sponsor') for piece in payload.get('pieces') or [])
    return suggestion['kind'] in ('rename', 'trim', 'flag') and bool(payload.get('sponsor'))


def _pending_pattern_suggestions(conn, pattern_id: int) -> list[dict]:
    rows = conn.execute(
        "SELECT s.*, r.trigger AS run_trigger FROM pattern_cleanup_suggestions s "
        "LEFT JOIN pattern_cleanup_runs r ON r.id = s.run_id "
        "WHERE s.pattern_id = ? AND s.status = 'pending' AND s.superseded_at IS NULL",
        (pattern_id,)).fetchall()
    return _decode_pending_rows(rows)


def _supersede_obsolete_model_pending(db, conn, pattern: dict) -> None:
    for suggestion in _pending_pattern_suggestions(conn, pattern['id']):
        if (not _stats_only_suggestion(suggestion)
                and _obsolete_model_version(suggestion, pattern)):
            db.supersede_cleanup_suggestion(suggestion['id'], conn=conn)


def _is_false_positive_reason(reason: str) -> bool:
    return (isinstance(reason, str)
            and re.fullmatch(r'\d+ false positives against \d+ confirmations', reason) is not None)


def _run_stats_sweep(db, run_id: int, unused_days: int, segments_cache: dict) -> set[tuple[int, str]]:
    """Persist new statistical evidence independently from model-review eligibility."""
    changed = set()
    for scanned in db.get_cleanup_stats_rows():
        try:
            db.record_cleanup_check(run_id, scanned, stats_checked=True)
            changed |= _sweep_one_pattern(db, run_id, scanned, unused_days, segments_cache)
        except Exception:
            logger.exception("pattern_cleanup: stats sweep failed for pattern %s", scanned.get('id'))
            db.clear_leaked_transaction(logger, 'pattern cleanup stats sweep')
    return changed


def _stats_proposal_needs_write(kind: str, proposal: dict, pattern: dict,
                                acknowledgments: dict, pending: dict) -> bool:
    """Whether a new or updated stats-only suggestion of `kind` should be stored."""
    fingerprint = _stats_evidence(kind, pattern, proposal['payload'])
    if fingerprint is None or acknowledgments.get(kind) == fingerprint:
        return False
    existing = pending.get(kind)
    if existing is not None and not _stats_only_suggestion(existing):
        return False
    if existing is None:
        return True
    return (_stats_evidence(kind, existing.get('before') or {}, existing.get('payload') or {})
            != fingerprint
            or not _matches_snapshot(pattern, existing.get('before') or {},
                                     _suggestion_stale_fields(existing)))


def _flag_merge_plan(model_flag: dict | None, candidates: dict, pattern: dict,
                     acknowledgments: dict) -> dict | None:
    """None when the model flag's counters already match; else the fields to upsert."""
    if (model_flag is None or _stats_only_suggestion(model_flag)
            or not _same_suggestion_content(model_flag, pattern)):
        return None
    proposal = candidates.get('flag')
    payload = dict(model_flag.get('payload') or {})
    payload.update({
        'false_positive_count': pattern.get('false_positive_count') or 0,
        'confirmation_count': pattern.get('confirmation_count') or 0,
    })
    reasons = [reason for reason in model_flag.get('reasons') or []
               if not _is_false_positive_reason(reason)]
    fingerprint = _stats_evidence('flag', pattern, proposal['payload']) if proposal else None
    if proposal is not None and acknowledgments.get('flag') != fingerprint:
        reasons.extend(reason for reason in proposal['reasons'] if reason not in reasons)
    old_before = model_flag.get('before') or {}
    stale_fields = _suggestion_stale_fields(model_flag)
    if (_matches_snapshot(pattern, old_before, stale_fields)
            and payload == model_flag.get('payload') and reasons == model_flag.get('reasons')):
        return None
    return {
        'payload': payload, 'reasons': reasons,
        'confidence': max(model_flag.get('confidence') or 0,
                          proposal['confidence'] if proposal else 0),
        'source_context': old_before.get('source_context'),
    }


def _plan_stats_sweep(pattern: dict, candidates: dict, all_pending: list[dict],
                      acknowledgments: dict) -> tuple[set[int], dict | None, dict]:
    """What the stats sweep would change for `pattern`, without touching the DB: ids to
    delete, a flag-merge plan (or None), and the kinds that need a new or updated write."""
    pending = {item['kind']: item for item in all_pending if item['kind'] in CLEANUP_STATS_KINDS}
    to_delete = set()
    for existing in all_pending:
        if not _stats_only_suggestion(existing) and _obsolete_model_version(existing, pattern):
            to_delete.add(existing['id'])
            pending.pop(existing['kind'], None)
    for kind, existing in list(pending.items()):
        proposal = candidates.get(kind)
        if _stats_only_suggestion(existing) and (
                proposal is None or acknowledgments.get(kind) ==
                _stats_evidence(kind, pattern, proposal['payload'])):
            to_delete.add(existing['id'])
            pending.pop(kind)
    if any(_sets_sponsor(item) for item in all_pending if item['id'] not in to_delete):
        if 'unnamed_sponsor' in pending:
            to_delete.add(pending.pop('unnamed_sponsor')['id'])
        candidates = {k: v for k, v in candidates.items() if k != 'unnamed_sponsor'}
    flag_merge = _flag_merge_plan(pending.get('flag'), candidates, pattern, acknowledgments)
    to_write = {kind: proposal for kind, proposal in candidates.items()
               if _stats_proposal_needs_write(kind, proposal, pattern, acknowledgments, pending)}
    return to_delete, flag_merge, to_write


def _sweep_one_pattern(db, run_id: int, scanned: dict, unused_days: int,
                       segments_cache: dict) -> set[tuple[int, str]]:
    """One pattern's share of the stats sweep; a read-only precheck decides whether a
    write transaction (and the transcript lookup it would otherwise hold open) is needed."""
    changed = set()
    candidates = {item['kind']: item
                  for item in stats_suggestions(db, scanned, unused_days)}
    conn = db.get_connection()
    all_pending = _pending_pattern_suggestions(conn, scanned['id'])
    if not candidates and not all_pending:
        return changed
    # Read-only: a not-yet-backfilled cache (None) is treated as "nothing acknowledged",
    # which can only make this check over-eager about needing context, never under-eager.
    acknowledgments = db.get_cleanup_stats_reviewed(scanned['id'], conn=conn) or {}
    # _same_stats_input is checked again below with the fresh row; computed from `scanned`
    # here, which is safe because that guard proves text_template/sponsor/source fields match.
    to_delete, flag_merge, to_write = _plan_stats_sweep(scanned, candidates, all_pending, acknowledgments)
    if not to_delete and flag_merge is None and not to_write:
        return changed
    context = source_context(db, scanned, segments_cache) if to_write else None
    with db.transaction(immediate=True) as conn:
        current = _pattern_on(conn, scanned['id'])
        if current is None or not _same_stats_input(scanned, current):
            return changed
        acknowledgments = _stats_acknowledgments(db, conn, current)
        all_pending = _pending_pattern_suggestions(conn, current['id'])
        to_delete, flag_merge, to_write = _plan_stats_sweep(current, candidates, all_pending, acknowledgments)
        for suggestion_id in to_delete:
            db.supersede_cleanup_suggestion(suggestion_id, conn=conn)
        if flag_merge is not None:
            before = _before_snapshot(current, flag_merge['source_context'])
            db.upsert_cleanup_suggestion(
                run_id, current['id'], 'flag', flag_merge['confidence'], flag_merge['reasons'],
                flag_merge['payload'], before, conn=conn)
            changed.add((current['id'], 'flag'))
        for kind, proposal in to_write.items():
            before = _before_snapshot(current, context)
            db.upsert_cleanup_suggestion(
                run_id, current['id'], kind, proposal['confidence'], proposal['reasons'],
                proposal['payload'], before, conn=conn)
            changed.add((current['id'], kind))
    return changed


def _process_pattern(db, run_id: int, pattern: dict, unused_days: int, live: LiveRoute,
                     system_prompt: str, sponsors=None,
                     segments_cache: dict | None = None, auto: bool = False) -> tuple[set[str], bool]:
    """Return stored kinds and whether the review became stale. auto: a queued new pattern's pass."""
    context = source_context(db, pattern, segments_cache)
    with run_context.cleanup_review(run_id, pattern['id']):
        verdict = review_pattern(pattern, context, live=live, system_prompt=system_prompt,
                                 sponsors=sponsors, auto=auto)
    with db.transaction(immediate=True) as conn:
        current = _pattern_on(conn, pattern['id'])
        if current is None:
            return set(), True
        if not _same_model_input(pattern, current):
            _supersede_obsolete_model_pending(db, conn, current)
            return set(), True
        if not _same_review_metadata(pattern, current):
            return set(), True
        _supersede_obsolete_model_pending(db, conn, current)
        acknowledgments = db.get_cleanup_stats_reviewed(current['id'], conn=conn) or {}
        stats = [item for item in stats_suggestions(db, current, unused_days)
                 if acknowledgments.get(item['kind']) != _stats_evidence(
                     item['kind'], current, item['payload'])]
        suggestions = _suggestions_for(current, stats, verdict)
        pending = _pending_pattern_suggestions(conn, current['id'])
        if any(_sets_sponsor(item) for item in suggestions + pending):
            suggestions = [item for item in suggestions if item['kind'] != 'unnamed_sponsor']
            for item in pending:
                if item['kind'] == 'unnamed_sponsor':
                    db.supersede_cleanup_suggestion(item['id'], conn=conn)
        before = _before_snapshot(current, context)
        for s in suggestions:
            db.upsert_cleanup_suggestion(run_id, current['id'], s['kind'], s['confidence'],
                                         s['reasons'], s['payload'], before, conn=conn)
        if verdict is None:
            _record_invalid(db, current, conn)
        else:
            db.stamp_pattern_cleanup_reviewed(current['id'], row_review_hash(current), conn=conn)
    return {item['kind'] for item in suggestions}, False


def _record_sponsor_invalid(db, sponsor: dict, conn=None) -> None:
    """Count an unusable sponsor review; after INVALID_LIMIT the sponsor is parked until a forced run."""
    marker = next_invalid_marker(sponsor.get('cleanup_name_reviewed_hash'))
    db.stamp_sponsor_cleanup_reviewed(sponsor['id'], marker, conn=conn)


def _record_sponsor_failure(db, sponsor: dict) -> None:
    try:
        with db.transaction(immediate=True) as conn:
            current = sponsor_cleanup.get_sponsor(db, sponsor['id'], conn=conn)
            if current is not None and sponsor_cleanup.review_hash(current) == sponsor_cleanup.review_hash(sponsor):
                _record_sponsor_invalid(db, current, conn)
    except Exception as e:
        logger.warning("pattern_cleanup: sponsor %s failure not recorded: %s", sponsor['id'], e)
        db.clear_leaked_transaction(logger, 'pattern cleanup')


def _process_sponsor(db, run_id: int, sponsor: dict, live: LiveRoute, claimed: set) -> tuple[set[str], bool]:
    """Return stored kinds and whether the review became stale."""
    with run_context.cleanup_review(run_id, None):
        verdict = review_sponsor(db, sponsor, live=live, claimed=claimed)
    with db.transaction(immediate=True) as conn:
        current = sponsor_cleanup.get_sponsor(db, sponsor['id'], conn=conn)
        if (current is None or not current['is_active']
                or sponsor_cleanup.review_hash(current) != sponsor_cleanup.review_hash(sponsor)):
            return set(), True
        if verdict is None:
            _record_sponsor_invalid(db, current, conn)
            return set(), False
        if verdict['kind']:
            sponsor_cleanup.store_proposal(db, run_id, current, verdict, conn=conn)
        db.stamp_sponsor_cleanup_reviewed(current['id'], sponsor_cleanup.review_hash(current), conn=conn)
    return ({verdict['kind']} if verdict['kind'] else set()), False


@contextmanager
def _lock_gate(db):
    with open(Path(db.data_dir) / GATE_FILENAME, 'w') as gate:
        fcntl.flock(gate, fcntl.LOCK_EX)
        yield


def _try_run_lock(db, name: str = LOCK_FILENAME):
    """The named lock's fd when it was free, else None; call inside _lock_gate."""
    fd = open(Path(db.data_dir) / name, 'w')
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        fd.close()
        return None
    return fd


def running_cleanup_run(db) -> dict | None:
    """The live running run row, or None. Cheap by default: the run table alone answers the common
    idle case; the lock is only flocked to confirm a running row that still looks live."""
    runs = db.get_cleanup_runs(limit=1)
    if not runs or runs[0]['status'] != 'running':
        return None
    started = parse_iso_utc(runs[0]['started_at'])
    if started is not None and utc_now() - started > RUNNING_ROW_MAX_AGE:
        return None
    with _lock_gate(db):
        fd = _try_run_lock(db)
        if fd is None:
            return runs[0]
        fd.close()
        return None


def is_cleanup_running(db) -> bool:
    return running_cleanup_run(db) is not None


def ensure_cleanup_supported(db, original_route=None):
    try:
        original_route = original_route or resolve_route(PHASE)
        provider, model = original_route.provider_key, original_route.model_id
    except Exception:
        slot = resolved_stage_slot(db, PHASE)
        provider = (db.get_setting('secondary_provider') if slot == SLOT_SECONDARY
                    else get_effective_provider_from_snapshot({'llm_provider': db.get_setting('llm_provider')}))
        model = db.get_setting('pattern_cleanup_model')
        if model is None:
            model = db.get_setting('claude_model')
    supported = systemone_supported_phases(provider or '', model)
    if supported is not None and PHASE not in supported:
        raise UnsupportedCleanupRouteError(
            'Pattern cleanup requires a supported chat provider and model; System One does not support pattern cleanup')
    return original_route


def auto_review_can_run(db) -> bool:
    """Whether a queued pattern's automatic review can run: both switches on, an LLM provider set, a supported route."""
    if not auto_apply_in_effect(db) or llm_disabled():
        return False
    try:
        ensure_cleanup_supported(db)
    except UnsupportedCleanupRouteError:
        return False
    return True


def _begin_run(db, force: bool, trigger: str):
    """Return the lock, run identity, start time, and frozen route, or None if busy."""
    original_route = ensure_cleanup_supported(db)
    with _lock_gate(db):
        fd = _try_run_lock(db)
    if fd is None:
        return None
    try:
        # The lock is ours, so any row still marked running died with its process.
        db.fail_running_cleanup_runs('interrupted')
        started_at = utc_now_iso()
        run_id = db.create_cleanup_run(forced=force, trigger=trigger, started_at=started_at)
    except Exception:
        fd.close()
        raise
    return fd, run_id, started_at, original_route


def _finish(db, run_id: int, summary: dict, live: LiveRoute | None) -> None:
    """Persist the run outcome; a failed write is logged and the row marked failed best effort."""
    try:
        db.finish_cleanup_run(
            run_id, status=summary['status'], reviewed=summary['reviewed'],
            suggested=summary['suggested'], skipped=summary['skipped'], error=summary['error'],
            model=live.model if live else None, provider=live.provider if live else None,
            credential_slot=live.credential_slot if live else None,
            error_count=summary['errors'])
    except Exception as e:
        logger.warning("pattern_cleanup: run %s status write failed: %s", run_id, e)
        db.clear_leaked_transaction(logger, 'pattern cleanup')
        summary.update(status='failed', error=f'status write failed: {e}')
        try:
            db.finish_cleanup_run(run_id, status='failed', reviewed=summary['reviewed'],
                                  suggested=summary['suggested'], skipped=summary['skipped'],
                                  error=summary['error'], error_count=summary['errors'])
        except Exception as again:
            logger.warning("pattern_cleanup: run %s could not be marked failed: %s", run_id, again)


def sponsor_review_slots(batch_size: int) -> int:
    """Sponsors take a fifth of the batch (none when it is 1); the patterns fill whatever they leave."""
    return max(1, batch_size // 5) if batch_size >= 2 else 0


_STOP = object()
_FAILED = object()


def _guarded_review(db, run_id: int, counts: dict, streak: dict, label: str, item_id, review,
                    *, on_failure, on_disabled=lambda: None, on_rate_limited=lambda: None):
    """Run one review; return its result, _STOP when the provider is off, or _FAILED after a recorded failure."""
    try:
        result = review()
    except LLMDisabledError:
        # The provider became none mid-run: stop with what finished, as a normal completed run.
        db.clear_leaked_transaction(logger, 'pattern cleanup')
        on_disabled()
        logger.debug("pattern_cleanup: run %s stopped, the LLM provider is none", run_id)
        return _STOP
    except ProviderRateLimitedError:
        db.clear_leaked_transaction(logger, 'pattern cleanup')
        on_rate_limited()
        raise
    except Exception as e:
        counts['errors'] += 1
        logger.warning("pattern_cleanup: %s %s review failed: %s", label, item_id, e)
        db.clear_leaked_transaction(logger, 'pattern cleanup')
        on_failure(e)
        streak['call_errors'] = streak['call_errors'] + 1 if isinstance(e, PatternCleanupCallError) else 0
        if streak['call_errors'] >= MAX_CONSECUTIVE_CALL_ERRORS:
            raise PatternCleanupCallError(
                f"{streak['call_errors']} review calls failed in a row: {e}") from e
        return _FAILED
    streak['call_errors'] = 0
    return result


def _auto_applicable(suggestion: dict) -> bool:
    """A split or text-only trim stored by a new-patterns pass; a category or trim sponsor change waits for a person."""
    payload = suggestion.get('payload') or {}
    kind = suggestion['kind']
    items = payload.get('pieces') or [] if kind == 'split' else [payload]
    return (suggestion.get('run_trigger') == NEW_PATTERNS_TRIGGER and kind in ('split', 'trim')
            and not any('category' in item or (kind == 'trim' and item.get('sponsor')) for item in items))


def _names_registry_sponsor(db, pattern: dict, suggestion: dict) -> bool:
    """A new pattern's naming rename whose proposed sponsor is already in the registry; any other name waits for a person."""
    payload = suggestion.get('payload') or {}
    if (suggestion.get('run_trigger') != NEW_PATTERNS_TRIGGER or suggestion['kind'] != 'rename'
            or pattern.get('sponsor_id') is not None or 'category' in payload):
        return False
    name = (payload.get('sponsor') or '').strip().lower()
    return bool(name) and name in registry_name_set(SponsorService(db).get_sponsors())


def _sponsor_gate(db):
    """A check, built once per pass, that a piece sponsor passes the learning gates (no own-domain exemption)."""
    rows = SponsorService(db).get_sponsors()
    names, active = registry_name_set(rows), db.get_active_pattern_sponsors()
    return lambda sponsor: not learning_sponsor_blocked(sponsor, rows, names, active)


def _placed_spans(db, source: dict, parent_text: str, texts: list[str]):
    """(start, end) of each text from the source episode's word times, or None."""
    segments = db.get_original_segments(source['slug'], source['episode_id'])
    return word_timed_spans(segments, source['start'], source['end'], parent_text, texts)


def _auto_refusal(db, pattern: dict, suggestion: dict, sponsor_ok) -> tuple[str | None, tuple | None]:
    """(why an automatic apply must wait for a person or None, the (source, spans) it placed the pieces with)."""
    payload = suggestion['payload'] or {}
    pieces = payload.get('pieces') if suggestion['kind'] == 'split' else None
    recorded = canonical_sponsor_key(pattern.get('sponsor'))
    if pieces and not all(canonical_sponsor_key(p['sponsor']) == recorded or sponsor_ok(p['sponsor']) for p in pieces):
        return 'a piece sponsor fails the learning gates', None
    hard = decode_json_list(pattern.get('cleanup_hard_times'))
    if hard is None or not all(isinstance(t, (int, float)) and not isinstance(t, bool) for t in hard):
        return 'the dividers recorded when the pattern was learned are missing or unreadable', None
    source, _wanted = rebuild_audio_source(
        db, db.get_connection(), pattern['id'], prefer_text=pattern.get('text_template'))
    if source is None:
        return ('a recorded divider cannot be checked without the source episode' if hard else None), None
    spans = _placed_spans(db, source, pattern['text_template'],
                          [p['text'] for p in pieces] if pieces is not None else [payload['text']])
    if spans is None:
        return 'its edges cannot be placed from the source episode word times', None
    if hard:
        if (source['slug'], source['episode_id']) != (pattern.get('podcast_id'), pattern.get('created_from_episode_id')):
            return 'the source episode is not the one the dividers were recorded in', None
        if any(lo + 0.01 < t < hi - 0.01 for lo, hi in spans for t in hard):
            return 'a piece crosses a recorded divider', None
    return None, (source, spans)


def _reviewed_as_is(pattern: dict) -> bool:
    """Whether the model already reviewed this exact text, sponsor and category."""
    return pattern.get('cleanup_reviewed_hash') == row_review_hash(pattern)


def _apply_auto(db, pattern: dict, suggestion: dict, sponsor_ok) -> int:
    """Apply a new pattern's verdict unless it must wait for a person; 1 when applied."""
    try:
        refusal, placed = (None, None) if suggestion['kind'] == 'rename' else _auto_refusal(
            db, pattern, suggestion, sponsor_ok)
        if refusal:
            logger.info("pattern_cleanup: pattern %s verdict left for a person: %s", pattern['id'], refusal)
            return 0
        result = apply_suggestion(db, suggestion['id'], auto=True, placed=placed)
    except Exception as e:
        logger.warning("pattern_cleanup: auto-apply of suggestion %s on pattern %s failed: %s",
                       suggestion['id'], pattern['id'], e)
        db.clear_leaked_transaction(logger, 'pattern cleanup')
        return 0
    children = (result.get('applied') or {}).get('new_pattern_ids')
    logger.info("pattern_cleanup: auto-applied %s on pattern %s%s", suggestion['kind'], pattern['id'],
                f", child patterns {children}" if children else "")
    return 1


def _settle_new_pattern(db, pattern: dict, sponsor_ok) -> int:
    """Finish a queued pattern after its review; 1 when applied, and a deferred apply keeps it queued."""
    current = _pattern_on(db.get_connection(), pattern['id'])
    if current is None or not (_reviewed_as_is(current) or current.get('cleanup_reviewed_hash') == INVALID_MARKER):
        return 0
    pending = _pending_pattern_suggestions(db.get_connection(), pattern['id'])
    applied = 0
    if len(pending) == 1 and (_auto_applicable(pending[0]) or _names_registry_sponsor(db, current, pending[0])):
        if _busy_slots() > 0:
            logger.debug("pattern_cleanup: auto-apply on pattern %s deferred, an episode is processing",
                         pattern['id'])
            return 0
        applied = _apply_auto(db, current, pending[0], sponsor_ok)
    db.dequeue_cleanup_auto([pattern['id']])
    return applied


def _on_pattern_failure(db, run_id: int, pattern: dict, auto: bool, error: Exception) -> None:
    db.record_cleanup_check(run_id, pattern, model_status='failed')
    # A failed call leaves a queued pattern untouched so the next pass retries it.
    if not (auto and isinstance(error, PatternCleanupCallError)):
        _record_failure(db, pattern)


def _new_patterns_may_continue(db) -> bool:
    """Whether a new-patterns pass should review its next pattern: still in effect and no episode processing."""
    if not auto_apply_in_effect(db):
        return False
    if _busy_slots() > 0:
        logger.debug("pattern_cleanup: new-patterns pass stopped, an episode is processing")
        return False
    return True


def _execute_run(db, run_id: int, started_at: str, *, force: bool, trigger: str, original_route=None,
                 pattern_ids: list[int] | None = None) -> dict:
    """Body of a run; the caller holds the lock and created the run row. With `pattern_ids` it reviews only those."""
    start = time.monotonic()
    counts = {'reviewed': 0, 'suggested': 0, 'skipped': 0, 'errors': 0}
    auto = trigger == NEW_PATTERNS_TRIGGER
    auto_applied = 0
    suggestion_keys = set()
    original_live = None
    status, error = 'completed', None
    try:
        ensure_cleanup_supported(db, original_route)
        sponsor_ok = _sponsor_gate(db) if auto else None
        if force:
            db.reset_cleanup_force_state()
        batch_size = _clamped_int(db, 'pattern_cleanup_batch_size', BATCH_SIZE_RANGE)
        unused_days = unused_days_setting(db)
        segments_cache: dict = {}
        if pattern_ids is None:
            suggestion_keys.update(_run_stats_sweep(db, run_id, unused_days, segments_cache))
        db.supersede_orphaned_cleanup_suggestions()
        if original_route is None:
            original_route = resolve_route(PHASE)
        original_live = live_route_from(original_route)
        system_prompt = _system_prompt(db)
        sponsors = SponsorService(db)
        streak = {'call_errors': 0}
        due = ([] if pattern_ids is not None
               else sponsor_cleanup.select_sponsors(db, batch_size=sponsor_review_slots(batch_size)))
        claimed: set = set()
        for sponsor in due:
            live = _live_route(original_route)
            outcome = _guarded_review(
                db, run_id, counts, streak, 'sponsor', sponsor['id'],
                lambda: _process_sponsor(db, run_id, sponsor, live, claimed),
                on_failure=lambda error: _record_sponsor_failure(db, sponsor))
            if outcome is _STOP:
                break
            if outcome is _FAILED:
                continue
            stored, skipped = outcome
            counts['reviewed'] += 1
            suggestion_keys.update(('sponsor', sponsor['id'], kind) for kind in stored)
            counts['skipped'] += int(skipped)
        candidates = (db.get_cleanup_selection_rows(pattern_ids) if pattern_ids is not None
                      else select_candidates(db, force=force, batch_size=batch_size - len(due)))
        def run_pattern(pattern):
            live = _live_route(original_route)
            db.record_cleanup_check(run_id, pattern, model_status='running')
            return _guarded_review(
                db, run_id, counts, streak, 'pattern', pattern['id'],
                partial(_process_pattern, db, run_id, pattern, unused_days, live, system_prompt,
                        sponsors=sponsors, segments_cache=segments_cache, auto=auto),
                on_disabled=partial(db.record_cleanup_check, run_id, pattern, model_status='stale'),
                on_rate_limited=partial(db.record_cleanup_check, run_id, pattern, model_status='failed'),
                on_failure=partial(_on_pattern_failure, db, run_id, pattern, auto))

        for pattern in candidates:
            if auto and not _new_patterns_may_continue(db):
                break
            if not (auto and _reviewed_as_is(pattern)):
                outcome = run_pattern(pattern)
                if outcome is _STOP:
                    break
                if outcome is _FAILED:
                    if auto:
                        break
                    continue
                stored, skipped = outcome
                db.record_cleanup_check(run_id, pattern, model_status='stale' if skipped else 'completed')
                counts['reviewed'] += 1
                suggestion_keys.update((pattern['id'], kind) for kind in stored)
                counts['skipped'] += int(skipped)
                if skipped:
                    continue
            if auto:
                auto_applied += _settle_new_pattern(db, pattern, sponsor_ok)
    except LLMDisabledError:
        logger.debug("pattern_cleanup: run %s stopped, the LLM provider is none", run_id)
        db.clear_leaked_transaction(logger, 'pattern cleanup')
    except Exception as e:
        status, error = 'failed', str(e) or type(e).__name__
        logger.warning("pattern_cleanup: run %s failed: %s", run_id, error)
        db.clear_leaked_transaction(logger, 'pattern cleanup')

    counts['suggested'] = len(suggestion_keys)
    summary = {
        'runId': run_id, 'status': status, 'trigger': trigger, 'forced': force, **counts,
        'model': original_live.model if original_live else None,
        'provider': original_live.provider if original_live else None,
        'credentialSlot': original_live.credential_slot if original_live else None,
        'startedAt': started_at, 'finishedAt': utc_now_iso(),
        'durationMs': int((time.monotonic() - start) * 1000), 'error': error,
    }
    _finish(db, run_id, summary, original_live)
    logger.info("pattern_cleanup: run %s %s: %s", run_id, summary['status'], counts)
    if auto:
        logger.info("pattern_cleanup: new-patterns pass %s: reviewed %s, applied %s, left pending %s, still queued %s",
                    run_id, counts['reviewed'], auto_applied, db.count_pending_run_suggestions(run_id),
                    db.count_queued_cleanup_patterns())
    return summary


def run_cleanup(db, *, force: bool = False, trigger: str = 'schedule', pattern_ids: list[int] | None = None) -> dict:
    """Review one batch of learned patterns and store suggestions. Returns the run summary."""
    begun = _begin_run(db, force, trigger)
    if begun is None:
        raise CleanupInProgressError('a pattern cleanup run is already in progress')
    fd, run_id, started_at, original_route = begun
    try:
        return _execute_run(db, run_id, started_at, force=force, trigger=trigger,
                            original_route=original_route, pattern_ids=pattern_ids)
    finally:
        fd.close()


def start_cleanup_run(db, *, force: bool = False, trigger: str = 'schedule',
                      pattern_ids: list[int] | None = None) -> int | None:
    """Start a run in a daemon thread; the run id, or None when another run holds the lock. `pattern_ids` reviews only those."""
    begun = _begin_run(db, force, trigger)
    if begun is None:
        return None
    fd, run_id, started_at, original_route = begun

    def work():
        try:
            _execute_run(db, run_id, started_at, force=force, trigger=trigger,
                         original_route=original_route, pattern_ids=pattern_ids)
        except Exception:
            logger.exception("pattern_cleanup: run %s crashed", run_id)
        finally:
            fd.close()

    try:
        threading.Thread(target=work, name=f'pattern-cleanup-{run_id}', daemon=True).start()
    except Exception:
        fd.close()
        db.finish_cleanup_run(run_id, status='failed', reviewed=0, suggested=0, skipped=0,
                              error='could not start the run thread')
        raise
    return run_id


def _selection_lock(db):
    with _lock_gate(db):
        return _try_run_lock(db, SELECTION_LOCK_FILENAME)


def _write_selection(db, state: dict) -> None:
    """Replace the state file atomically; each write has its own temp file so writers cannot collide."""
    directory = Path(db.data_dir)
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=SELECTION_STATE_FILENAME + '.', suffix='.tmp')
    try:
        with os.fdopen(fd, 'w') as handle:
            handle.write(json.dumps(state))
        os.replace(tmp, directory / SELECTION_STATE_FILENAME)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _read_selection(db) -> dict | None:
    try:
        return json.loads((Path(db.data_dir) / SELECTION_STATE_FILENAME).read_text())
    except (OSError, ValueError):
        return None


def is_selection_running(db) -> bool:
    """Whether a worker is processing a selection, between its batches too."""
    fd = _selection_lock(db)
    if fd is None:
        return True
    fd.close()
    return False


def selection_view(db) -> dict | None:
    """Progress of the latest selection run, or None. A running state without a live worker is stopped."""
    state = _selection_state(db)
    if state is not None:
        state['error'] = redact_error(state.get('error'))
    return state


def _selection_state(db) -> dict | None:
    state = _read_selection(db)
    if state is None or state.get('state') != 'running':
        return state
    fd = _selection_lock(db)
    if fd is None:
        if state['batchesDone'] < (state['currentBatch'] or 0):
            state['patternsDone'] += db.count_cleanup_checks_done(state['currentRunId'])
        return state
    try:
        # Under the lock no worker is writing, and a worker that just finished wrote its end state first.
        state = _read_selection(db)
        if state is not None and state.get('state') == 'running':
            state.update(state='stopped', reason='interrupted', finishedAt=utc_now_iso())
            try:
                _write_selection(db, state)
            except OSError as e:
                logger.warning("pattern_cleanup: could not record the interrupted selection: %s", e)
        return state
    finally:
        fd.close()


def _begin_next_batch(db):
    """The next batch's run lock and row, waiting for a run in between; None when the wait runs out."""
    deadline = time.monotonic() + SELECTION_LOCK_WAIT_SECONDS
    while True:
        begun = _begin_run(db, False, 'manual')
        if begun is not None or time.monotonic() >= deadline:
            return begun
        time.sleep(SELECTION_LOCK_POLL_SECONDS)


def _run_selection(db, batches: list[list[int]], state: dict, begun, fd) -> None:
    """Worker body: one run per batch in order, stopping at a failed batch; always releases the selection lock."""
    try:
        for index, batch in enumerate(batches):
            if index:
                if llm_disabled():
                    state.update(state='stopped', reason='llm_disabled')
                    break
                begun = _begin_next_batch(db)
                if begun is None:
                    state.update(state='stopped', reason='lock_timeout')
                    break
            run_fd, run_id, started_at, original_route = begun
            state.update(currentBatch=index + 1, currentRunId=run_id)
            state['runIds'].append(run_id)
            _write_selection(db, state)
            try:
                summary = _execute_run(db, run_id, started_at, force=False, trigger='manual',
                                       original_route=original_route, pattern_ids=batch)
            finally:
                run_fd.close()
            state.update(batchesDone=index + 1, patternsDone=state['patternsDone'] + summary['reviewed'])
            if summary['status'] == 'failed':
                state.update(state='stopped', reason='run_failed', error=redact_error(summary['error']))
                break
        else:
            state['state'] = 'finished'
    except Exception as e:
        logger.exception("pattern_cleanup: selection stopped")
        state.update(state='stopped', reason='error', error=redact_error(str(e) or type(e).__name__))
    finally:
        state['finishedAt'] = utc_now_iso()
        try:
            _write_selection(db, state)
        finally:
            fd.close()


def start_selection_run(db, pattern_ids: list[int]) -> dict | None:
    """Clean the patterns in consecutive runs on one background worker.

    Returns the progress state, or None while a run or selection is in progress."""
    fd = _selection_lock(db)
    if fd is None:
        return None
    try:
        begun = _begin_run(db, False, 'manual')
    except Exception:
        fd.close()
        raise
    if begun is None:
        fd.close()
        return None
    batches = [pattern_ids[i:i + SELECTION_BATCH_SIZE] for i in range(0, len(pattern_ids), SELECTION_BATCH_SIZE)]
    state = {'state': 'running', 'reason': None, 'error': None, 'totalPatterns': len(pattern_ids),
             'patternsDone': 0, 'totalBatches': len(batches), 'batchesDone': 0, 'currentBatch': None,
             'currentRunId': None, 'runIds': [], 'startedAt': utc_now_iso(), 'finishedAt': None}
    shown = {**state, 'currentBatch': 1, 'currentRunId': begun[1], 'runIds': [begun[1]]}
    try:
        _write_selection(db, shown)
        threading.Thread(target=_run_selection, args=(db, batches, state, begun, fd),
                         name=f'pattern-cleanup-selection-{begun[1]}', daemon=True).start()
    except Exception:
        begun[0].close()
        fd.close()
        db.finish_cleanup_run(begun[1], status='failed', reviewed=0, suggested=0, skipped=0,
                              error='could not start the selection thread')
        raise
    return shown


def _busy_slots() -> int:
    return ProcessingQueue().slot_count()


def _schedule_reference(db):
    """The later of the last run's start and the moment scheduling was last enabled."""
    runs = db.get_cleanup_runs(limit=1, triggers=SCHEDULED_TRIGGERS)
    points = [parse_iso_utc(runs[0]['started_at']) if runs else None,
              parse_iso_utc(db.get_setting('pattern_cleanup_schedule_anchor'))]
    points = [p for p in points if p is not None]
    return max(points) if points else None


def pattern_cleanup_tick(db) -> int | None:
    """Start a background run when enabled, due by cron, and no episode is processing."""
    if llm_disabled() or not db.get_setting_bool('pattern_cleanup_enabled', default=False):
        return None
    cron = db.get_setting('pattern_cleanup_cron') or registry_default('pattern_cleanup_cron')
    if not is_valid_expression(cron):
        logger.warning("pattern_cleanup: invalid cron %r, using the default", cron)
        cron = registry_default('pattern_cleanup_cron')
    reference = _schedule_reference(db)
    if reference is not None and not is_due(cron, reference, utc_now()):
        return None
    if _busy_slots() > 0:
        logger.debug("pattern_cleanup: deferred, an episode is processing")
        return None
    run_id = start_cleanup_run(db, trigger='schedule')
    if run_id is None:
        logger.info("pattern_cleanup: skipped, another run is in progress")
    return run_id


def _new_patterns_backed_off(db) -> bool:
    """Whether the last new-patterns pass ended on an error or rate limit less than the backoff ago."""
    runs = db.get_cleanup_runs(limit=1, triggers=(NEW_PATTERNS_TRIGGER,))
    if not runs or not (runs[0]['status'] == 'failed' or runs[0].get('error_count')):
        return False
    started = parse_iso_utc(runs[0]['started_at'])
    return started is not None and utc_now() - started < NEW_PATTERNS_BACKOFF


def new_pattern_cleanup_tick(db) -> int | None:
    """Start a pass over the queue when its review can run and no episode is processing; release patterns it cannot
    review or that waited over NEW_PATTERN_MAX_WAIT_S."""
    queued = db.get_queued_cleanup_patterns()
    if not queued:
        return None
    if not auto_review_can_run(db):
        db.dequeue_cleanup_auto()
        logger.info("pattern_cleanup: the automatic review cannot run, so queued new patterns were released")
        return None
    now = time.time()
    expired = {row['id'] for row in queued if now - row['cleanup_queued'] > NEW_PATTERN_MAX_WAIT_S}
    if expired:
        logger.warning("pattern_cleanup: %s new patterns waited over %s hours for their review and were released "
                       "unreviewed", len(expired), NEW_PATTERN_MAX_WAIT_S // 3600)
    stale = expired | {row['id'] for row in queued
                       if not row['is_active'] or not is_own(row) or row['cleanup_reviewed_hash'] == INVALID_MARKER}
    if stale:
        db.dequeue_cleanup_auto(list(stale))
    ready = [row['id'] for row in queued if row['id'] not in stale]
    if not ready or _busy_slots() > 0 or _new_patterns_backed_off(db) or is_cleanup_running(db):
        return None
    batch_size = _clamped_int(db, 'pattern_cleanup_batch_size', BATCH_SIZE_RANGE)
    run_id = start_cleanup_run(db, trigger=NEW_PATTERNS_TRIGGER, pattern_ids=ready[:batch_size])
    if run_id is None:
        logger.debug("pattern_cleanup: new-patterns pass waits, another run is in progress")
    return run_id


# Approve, reject, undo

def _load(db, conn, suggestion_id: int, required_status: str) -> dict:
    suggestion = db.get_cleanup_suggestion(suggestion_id, conn=conn)
    if suggestion is None:
        raise SuggestionNotFoundError(f'suggestion {suggestion_id} not found')
    if suggestion['status'] != required_status:
        raise SuggestionStateError(
            f"suggestion {suggestion_id} is {suggestion['status']}, not {required_status}")
    return suggestion


def _pattern_on(conn, pattern_id: int) -> dict | None:
    row = conn.execute(
        "SELECT ap.*, ks.name AS sponsor FROM ad_patterns ap "
        "LEFT JOIN known_sponsors ks ON ks.id = ap.sponsor_id WHERE ap.id = ?",
        (pattern_id,)).fetchone()
    return dict(row) if row else None


def _apply_trim(db, conn, pattern: dict, text: str, sponsor_name: str | None = None,
                category: str | None = None) -> dict:
    intro, outro = derive_intro_outro(text)
    sponsor_id = pattern.get('sponsor_id')
    sponsor = pattern.get('sponsor')
    if sponsor_name:
        sponsor_name = _clean_sponsor(sponsor_name, pattern)
        if sponsor_name is None or not _has_phrase(sponsor_name, text):
            raise SuggestionStateError('the corrected sponsor is not present in the trimmed text')
        sponsor_id = get_or_create_known_sponsor(db, sponsor_name, conn=conn)
        if sponsor_id is None:
            raise SuggestionStateError(f'sponsor name {sponsor_name!r} is not valid')
        row = conn.execute("SELECT name FROM known_sponsors WHERE id = ?", (sponsor_id,)).fetchone()
        sponsor = row['name']
    updates = {'text_template': text, 'intro_variants': intro, 'outro_variants': outro}
    if sponsor_name:
        updates['sponsor_id'] = sponsor_id
        db._mark_sponsor_local(conn, sponsor_id)
    if category is not None:
        if category not in SEGMENT_CATEGORIES:
            raise SuggestionStateError('the category is invalid')
        updates['category'] = category
    db._update_ad_pattern_conn(conn, pattern['id'], **updates)
    db.stamp_pattern_cleanup_reviewed(
        pattern['id'], review_hash(text, sponsor,
                                  category if category is not None else pattern.get('category')), conn=conn)
    applied = {'new_pattern_ids': [], 'disabled_pattern_id': None, 'text': text,
               'previous_avg_duration': pattern.get('avg_duration'),
               **_audio_fields(db, conn, pattern['id'], pattern.get('text_template'))}
    if sponsor_name:
        applied['sponsor_id'] = sponsor_id
    return applied


def _audio_fields(db, conn, pattern_id: int, prefer_text: str | None) -> dict:
    """The source a trim or split rebuilds audio from; audio_unresolved marks audio that is on but has no source."""
    source, wanted = rebuild_audio_source(db, conn, pattern_id, prefer_text=prefer_text)
    return {'audio_source': source, **({'audio_unresolved': True} if wanted and source is None else {})}


def _apply_disable(db, conn, pattern: dict, reason: str) -> dict:
    db._update_ad_pattern_conn(conn, pattern['id'], is_active=0, disabled_reason=reason)
    db.stamp_pattern_cleanup_reviewed(
        pattern['id'], review_hash(pattern.get('text_template'), pattern.get('sponsor'),
                                   pattern.get('category')), conn=conn)
    return {'new_pattern_ids': [], 'disabled_pattern_id': pattern['id']}


def _apply_rename(db, conn, pattern: dict, name: str, category: str | None = None) -> dict:
    sponsor_id = get_or_create_known_sponsor(db, name, conn=conn)
    if sponsor_id is None:
        raise SuggestionStateError(f'sponsor name {name!r} is not valid')
    updates = {'sponsor_id': sponsor_id}
    if category is not None:
        if category not in SEGMENT_CATEGORIES:
            raise SuggestionStateError('the category is invalid')
        updates['category'] = category
    db._update_ad_pattern_conn(conn, pattern['id'], **updates)
    db._mark_sponsor_local(conn, sponsor_id)
    canonical = conn.execute("SELECT name FROM known_sponsors WHERE id = ?", (sponsor_id,)).fetchone()
    db.stamp_pattern_cleanup_reviewed(
        pattern['id'], review_hash(pattern.get('text_template'), canonical['name'],
                                   category if category is not None else pattern.get('category')), conn=conn)
    return {'new_pattern_ids': [], 'disabled_pattern_id': None, 'sponsor_id': sponsor_id}


def _apply_clear_sponsor(db, conn, pattern: dict) -> dict:
    db._update_ad_pattern_conn(conn, pattern['id'], sponsor_id=None)
    db.stamp_pattern_cleanup_reviewed(
        pattern['id'], review_hash(pattern.get('text_template'), None, pattern.get('category')), conn=conn)
    return {'new_pattern_ids': [], 'disabled_pattern_id': None, 'sponsor_id': None}


def _apply_split(db, conn, pattern: dict, pieces: list[dict]) -> dict:
    piece_origin, parent_origin = split_origin(pattern)
    new_ids = []
    new_states = []
    for piece in pieces:
        sponsor_id = get_or_create_known_sponsor(db, piece['sponsor'], conn=conn)
        if sponsor_id is None:
            raise SuggestionStateError(f"sponsor name {piece['sponsor']!r} is not valid")
        intro, outro = derive_intro_outro(piece['text'])
        new_id = db._create_ad_pattern_conn(
            conn,
            scope=pattern['scope'],
            text_template=piece['text'],
            sponsor_id=sponsor_id,
            podcast_id=pattern['podcast_id'],
            network_id=pattern['network_id'],
            dai_platform=pattern['dai_platform'],
            intro_variants=intro,
            outro_variants=outro,
            created_from_episode_id=pattern['created_from_episode_id'],
            created_by=pattern['created_by'] or 'auto',
            **piece_origin,
            source_language=pattern['source_language'],
            category=piece.get('category', pattern['category']),
        )
        if not new_id:
            raise RuntimeError('split did not create every pattern')
        db._mark_sponsor_local(conn, sponsor_id)
        child = _pattern_on(conn, new_id)
        db.stamp_pattern_cleanup_reviewed(
            new_id, review_hash(piece['text'], child['sponsor'], child.get('category')), conn=conn)
        new_ids.append(new_id)
        new_states.append({'id': new_id, 'fields': _snapshot_fields(child, _SPLIT_CHILD_FIELDS)})
    disabled_at = utc_now_iso()
    disabled_reason = f'Cleanup split into patterns: {new_ids}'
    db._update_ad_pattern_conn(conn, pattern['id'], is_active=0, disabled_at=disabled_at,
                               disabled_reason=disabled_reason, **parent_origin)
    db.stamp_pattern_cleanup_reviewed(
        pattern['id'], review_hash(pattern.get('text_template'), pattern.get('sponsor'),
                                   pattern.get('category')), conn=conn)
    return {
        'new_pattern_ids': new_ids, 'new_pattern_states': new_states,
        'disabled_pattern_id': pattern['id'], 'disabled_at': disabled_at,
        'disabled_reason': disabled_reason,
        **_audio_fields(db, conn, pattern['id'], pattern.get('text_template')),
    }


def _apply_kind(db, conn, kind: str, pattern: dict, payload: dict) -> dict:
    if kind == 'trim':
        return _apply_trim(db, conn, pattern, payload['text'], payload.get('sponsor'),
                           payload.get('category'))
    if kind == 'rename':
        return _apply_rename(db, conn, pattern, payload['sponsor'], payload.get('category'))
    if kind == 'split':
        return _apply_split(db, conn, pattern, payload['pieces'])
    if kind == 'unnamed_sponsor':
        return _apply_clear_sponsor(db, conn, pattern)
    if kind == 'category':
        category = payload.get('category')
        if category not in SEGMENT_CATEGORIES:
            raise SuggestionStateError('the category is invalid')
        db._update_ad_pattern_conn(conn, pattern['id'], category=category)
        db.stamp_pattern_cleanup_reviewed(
            pattern['id'], review_hash(pattern.get('text_template'), pattern.get('sponsor'), category),
            conn=conn)
        return {'category': category}
    if kind == 'retire':
        return _apply_disable(db, conn, pattern,
                              f"Cleanup: no matches in {payload.get('unused_days')} days")
    if kind == 'flag':
        if payload.get('recommended') == 'trim':
            if not payload.get('trim_text'):
                raise SuggestionStateError('flag recommends a trim but has no trim text')
            return _apply_trim(db, conn, pattern, payload['trim_text'], payload.get('sponsor'),
                               payload.get('category'))
        reason = ('Cleanup: contaminated' if payload.get('contaminated')
                  else 'Cleanup: false positives')
        return _apply_disable(db, conn, pattern, reason)
    raise SuggestionStateError(f'unknown suggestion kind {kind!r}')


def _is_stale(pattern: dict | None, suggestion: dict, fields: tuple[str, ...],
              need_active: bool = False) -> bool:
    return (pattern is None
            or not is_reviewable(pattern)
            or (need_active and not pattern['is_active'])
            or not _matches_snapshot(pattern, suggestion['before'] or {}, fields))


def _switch_off_audio(db, conn, pattern_id: int, applied: dict) -> None:
    """Turn the pattern's fingerprint off in the trim's transaction, since it still matches the cut text; a rebuild turns it on."""
    row = conn.execute("SELECT fingerprint FROM audio_fingerprints WHERE pattern_id = ? AND enabled = 1",
                       (pattern_id,)).fetchone()
    if row and db.set_fingerprint_enabled(pattern_id, False, conn=conn):
        applied.update(audio_disabled=True, audio_disabled_digest=hashlib.sha256(row['fingerprint']).hexdigest())


def _apply_in_transaction(db, conn, suggestion: dict, pattern: dict, auto: bool = False) -> dict:
    applied = _apply_kind(db, conn, suggestion['kind'], pattern, suggestion['payload'] or {})
    if applied.get('text') is not None:
        _switch_off_audio(db, conn, pattern['id'], applied)
    if auto:
        applied['auto'] = True
    applied['after'] = _snapshot_fields(
        _pattern_on(conn, pattern['id']), _suggestion_after_fields(suggestion))
    applied['applied_at'] = utc_now_iso()
    # Orders approvals on one pattern so undo can refuse out of order.
    applied['applied_seq'] = time.time_ns()
    _acknowledge_stats_decision(db, conn, suggestion, pattern)
    db.set_cleanup_suggestion_status(suggestion['id'], 'approved', applied=applied, conn=conn)
    db.supersede_pending(pattern['id'], conn=conn)
    return applied


def apply_suggestion(db, suggestion_id: int, *, auto: bool = False, placed: tuple | None = None) -> dict:
    """Approve: apply in one transaction; a stale suggestion is cleared and refused.

    auto: the new-patterns pass. placed: its (source, spans), used when the source is still the one resolved here."""
    with db.transaction(immediate=True) as conn:
        suggestion = _load(db, conn, suggestion_id, 'pending')
        pattern = _pattern_on(conn, suggestion['pattern_id'])
        stale = _is_stale(pattern, suggestion, _suggestion_stale_fields(suggestion), need_active=True)
        applied = None
        if stale:
            db.supersede_cleanup_suggestion(suggestion_id, conn=conn)
        else:
            applied = _apply_in_transaction(db, conn, suggestion, pattern, auto)
    # Raised after the block so the supersede commits.
    if applied is None:
        raise SuggestionStaleError()
    invalidate_pattern_catalog_scope()
    # Decoding audio stays out of the write transaction.
    source = applied.get('audio_source')
    spans = None
    if source and applied.get('text') is not None:
        texts, ids = [applied['text']], [pattern['id']]
    elif source and applied.get('new_pattern_ids'):
        texts, ids = [p['text'] for p in suggestion['payload']['pieces']], applied['new_pattern_ids']
    else:
        texts = ids = []
    if texts:
        try:
            found = placed[1] if placed and placed[0] == source else _placed_spans(
                db, source, pattern['text_template'], texts)
        except Exception as e:
            logger.warning(f"pattern_cleanup: could not place the pieces of pattern {pattern['id']}: {e}")
            found = None
        spans = dict(zip(ids, found, strict=True)) if found else None
    if applied.get('audio_unresolved'):
        outcomes = unresolved_audio_outcomes(pattern['id'])
        if applied.get('audio_disabled'):
            outcomes = turned_off_audio_outcomes(pattern['id'])
    elif applied.get('new_pattern_ids'):
        outcomes = carry_audio_to_children(db, source, applied['new_pattern_ids'], spans=spans)
        _fit_child_durations(db, outcomes)
    elif applied.get('text') is not None:
        outcomes = rebuild_pattern_audio(db, source, pattern['id'], applied['text'], spans=spans,
                                         include_off=bool(applied.get('audio_disabled')))
        if applied.get('audio_disabled') and any(r.stored for pid, r in outcomes if pid == pattern['id']):
            _switch_on_rebuilt_audio(db, suggestion_id, pattern['id'], applied)
    else:
        outcomes = []
    if applied.get('new_pattern_ids'):
        _share_child_durations(db, pattern, applied['new_pattern_ids'], suggestion['payload']['pieces'])
    if applied.get('text') is not None:
        _fit_duration(db, suggestion_id, pattern, applied, outcomes)
    if _changes_audio(applied):
        _record_audio_outcomes(db, suggestion_id, suggestion['kind'], pattern['id'],
                               bool(applied.get('audio_unresolved')), outcomes)
    result = db.get_cleanup_suggestion(suggestion_id)
    result['fingerprint_outcomes'] = outcomes
    return result


def _blob_digest(fingerprint: dict) -> str:
    return hashlib.sha256(fingerprint['fingerprint']).hexdigest()


def _merge_applied(db, suggestion_id: int, extra: dict, what: str) -> bool:
    """Merge extra into the suggestion's stored applied data; log and return False on failure."""
    try:
        db.merge_cleanup_suggestion_applied(suggestion_id, extra)
        return True
    except Exception as e:
        logger.warning(f"pattern_cleanup: could not {what} of suggestion {suggestion_id}: {e}")
        return False


def _switch_on_rebuilt_audio(db, suggestion_id: int, pattern_id: int, applied: dict) -> None:
    """Turn a rebuilt fingerprint on and clear the trim's record that it was off."""
    try:
        db.set_fingerprint_enabled(pattern_id, True)
    except Exception as e:
        logger.warning(f"pattern_cleanup: could not turn the rebuilt audio of pattern {pattern_id} on: {e}")
        return
    applied.update(audio_disabled=False, audio_disabled_digest=None)
    _merge_applied(db, suggestion_id, {'audio_disabled': False, 'audio_disabled_digest': None},
                   'clear the audio switch')


def _restore_stale_audio(db, pattern_id: int, applied: dict) -> bool:
    """Switch the audio back on only if this trim turned it off and it is still off and unchanged; True when done."""
    try:
        current = db.get_audio_fingerprint(pattern_id)
        if (current and not current['enabled']
                and _blob_digest(current) == applied.get('audio_disabled_digest')):
            return bool(db.set_fingerprint_enabled(pattern_id, True))
    except Exception as e:
        logger.warning(f"pattern_cleanup: could not turn the audio of pattern {pattern_id} back on: {e}")
    return False


def _changes_audio(applied: dict) -> bool:
    """Whether the applied suggestion trimmed or split a pattern, so its audio was rebuilt or carried."""
    return bool(applied.get('new_pattern_ids')) or applied.get('text') is not None


def _fingerprint_span(db, pattern_id: int) -> tuple[float, float] | None:
    """The (start, end) a pattern's fingerprint was taken from, or None."""
    fingerprint = db.get_audio_fingerprint(pattern_id, with_blob=False) or {}
    start, end = fingerprint.get('source_start'), fingerprint.get('source_end')
    return (start, end) if usable_span(start, end) else None


def _fit_child_durations(db, outcomes: list) -> None:
    """Give each split child with a fingerprint and no duration the duration of its own span."""
    for pid, result in outcomes:
        if not result.stored:
            continue
        try:
            span = _fingerprint_span(db, pid)
            if span and not (db.get_ad_pattern_by_id(pid) or {}).get('avg_duration'):
                db.update_ad_pattern(pid, avg_duration=span[1] - span[0], duration_samples=1)
        except Exception as e:
            logger.warning(f"pattern_cleanup: could not fit the duration of pattern {pid}: {e}")


def _share_child_durations(db, pattern: dict, child_ids: list, pieces: list[dict]) -> None:
    """Give each split child without a duration its text-length share of the parent's; runs after _fit_child_durations."""
    whole = pattern.get('text_template') or ''
    for pid, piece in zip(child_ids, pieces, strict=True):
        share = text_share_duration(pattern.get('avg_duration'), piece['text'], whole)
        if share is None:
            continue
        try:
            if not (db.get_ad_pattern_by_id(pid) or {}).get('avg_duration'):
                db.update_ad_pattern(pid, avg_duration=share, duration_samples=1)
        except Exception as e:
            logger.warning(f"pattern_cleanup: could not share the duration of pattern {pid}: {e}")


def _fit_duration(db, suggestion_id: int, pattern: dict, applied: dict, outcomes: list) -> None:
    """Shorten the stored duration after a trim: to the rebuilt fingerprint's span, else by the text ratio; never up."""
    current = db.get_ad_pattern_by_id(pattern['id'])
    previous = applied.get('previous_avg_duration')
    if not current or current.get('text_template') != applied['text'] or not isinstance(previous, (int, float)):
        return
    new = text_share_duration(previous, applied['text'], pattern.get('text_template') or '')
    span = _fingerprint_span(db, pattern['id']) if any(
        pid == pattern['id'] and result.stored for pid, result in outcomes) else None
    if span:
        new = span[1] - span[0]
    if new is None or not 0 < new < previous:
        return
    # Record first: undo restores the duration only while it still equals this value.
    if not _merge_applied(db, suggestion_id, {'fitted_avg_duration': new}, 'record the fitted duration'):
        return
    try:
        db.update_ad_pattern(pattern['id'], avg_duration=new)
    except Exception as e:
        logger.warning(f"pattern_cleanup: could not fit the duration of pattern {pattern['id']}: {e}")
        _merge_applied(db, suggestion_id, {'fitted_avg_duration': None}, 'correct the stored record')


def _record_audio_outcomes(db, suggestion_id: int, kind: str, pattern_id: int, unresolved: bool,
                           outcomes: list, *, undo: bool = False) -> None:
    """Log one line for the suggestion and keep its audio outcomes on the stored applied data."""
    key = 'undo_audio_outcomes' if undo else 'audio_outcomes'
    entries = [{'pattern_id': pid, 'stored': result.stored, 'reason': result.skipped_reason}
               for pid, result in outcomes]
    if unresolved and not entries:
        entries = [{'pattern_id': pattern_id, 'stored': False, 'reason': 'original_not_retained'}]
    summary = ', '.join(f"{e['pattern_id']}={'stored' if e['stored'] else e['reason']}" for e in entries) or 'none'
    logger.info(f"pattern_cleanup: suggestion {suggestion_id} {kind} on pattern {pattern_id} {key.replace('_', ' ')}: {summary}")
    _merge_applied(db, suggestion_id, {key: entries}, 'store the audio outcomes')


def reject_suggestion(db, suggestion_id: int) -> dict:
    """Reject: leave the pattern alone. A stale suggestion is still cleared, but stamps nothing."""
    with db.transaction(immediate=True) as conn:
        suggestion = _load(db, conn, suggestion_id, 'pending')
        pattern = _pattern_on(conn, suggestion['pattern_id'])
        fresh = not _is_stale(pattern, suggestion, _reject_stale_fields(suggestion))
        if fresh:
            _acknowledge_stats_decision(db, conn, suggestion, pattern)
        db.set_cleanup_suggestion_status(suggestion_id, 'rejected', conn=conn)
        if fresh:
            db.stamp_pattern_cleanup_reviewed(
                pattern['id'], review_hash(pattern.get('text_template'), pattern.get('sponsor'),
                                           pattern.get('category')),
                conn=conn)
    return db.get_cleanup_suggestion(suggestion_id)


def _has_later_approval(db, conn, suggestion: dict) -> bool:
    mine = (suggestion['applied'] or {}).get('applied_seq') or 0
    return any(
        other['id'] != suggestion['id'] and ((other['applied'] or {}).get('applied_seq') or 0) >= mine
        for other in db.get_approved_cleanup_suggestions(suggestion['pattern_id'], conn=conn))


def _restore_disabled_fields(db, conn, pattern_id: int, before: dict) -> None:
    db._update_ad_pattern_conn(conn, pattern_id, is_active=before.get('is_active', 1),
                               disabled_at=before.get('disabled_at'),
                               disabled_reason=before.get('disabled_reason'))


def _undo_split(db, conn, pattern: dict, before: dict, applied: dict) -> None:
    new_ids = applied.get('new_pattern_ids') or []
    after = applied.get('after')
    child_states = {item['id']: item['fields']
                    for item in applied.get('new_pattern_states', [])}
    if after is None or len(child_states) != len(new_ids):
        raise SuggestionStateError('the split predates safe undo snapshots')
    if not _matches_snapshot(pattern, after, ('is_active', 'disabled_at', 'disabled_reason')):
        raise SuggestionStateError('the split pattern changed after the split')
    for new_id in new_ids:
        piece = _pattern_on(conn, new_id)
        if (piece is None or not piece['is_active']
                or db.get_approved_cleanup_suggestions(new_id, conn=conn)):
            raise SuggestionStateError('a split piece changed after the split')
        expected = child_states.get(new_id)
        if not _matches_snapshot(piece, expected, _SPLIT_CHILD_FIELDS):
            raise SuggestionStateError('a split piece changed after the split')
    _restore_disabled_fields(db, conn, pattern['id'], before)
    if 'protected_from_sync' in before:
        db._update_ad_pattern_conn(conn, pattern['id'], protected_from_sync=before['protected_from_sync'] or 0)
    for new_id in new_ids:
        db.supersede_pending(new_id, conn=conn)
        db._update_ad_pattern_conn(conn, new_id, is_active=0, disabled_reason='Cleanup undo')


def _restore_trimmed_audio(db, pattern_id: int, source: dict | None, restored_text: str | None) -> list:
    """Rebuild the pre-trim fingerprint only when the trim replaced it with another span."""
    current = db.get_audio_fingerprint(pattern_id, with_blob=False)
    # A fingerprint with no recorded source was never replaced by the trim.
    if (not source or current is None or current['source_start'] is None
            or (current['source_start'], current['source_end']) == (source['start'], source['end'])):
        return []
    return rebuild_pattern_audio(db, source, pattern_id, restored_text, locate=False)


def undo_suggestion(db, suggestion_id: int) -> dict:
    """Undo an approved suggestion, restoring only the fields its kind changed."""
    with db.transaction(immediate=True) as conn:
        suggestion = _load(db, conn, suggestion_id, 'approved')
        pattern = _pattern_on(conn, suggestion['pattern_id'])
        if pattern is None:
            raise SuggestionStateError('the pattern no longer exists')
        if _has_later_approval(db, conn, suggestion):
            raise SuggestionStateError('undo the later approved suggestion on this pattern first')
        before = suggestion['before'] or {}
        applied = suggestion['applied'] or {}
        if suggestion['kind'] == 'split':
            _undo_split(db, conn, pattern, before, applied)
        elif applied.get('text') is not None:
            expected = applied.get('after')
            fields = _suggestion_after_fields(suggestion)
            if not _matches_snapshot(pattern, expected, fields):
                raise SuggestionStateError('the pattern changed after this suggestion was applied')
            updates = {
                'text_template': before.get('text_template'),
                'intro_variants': before.get('intro_variants') or [],
                'outro_variants': before.get('outro_variants') or [],
            }
            payload = suggestion.get('payload') or {}
            if payload.get('sponsor'):
                updates['sponsor_id'] = before.get('sponsor_id')
            if payload.get('category'):
                updates['category'] = before.get('category')
            # Restore only a duration the trim itself wrote and nothing has moved since.
            fitted = applied.get('fitted_avg_duration')
            current = pattern.get('avg_duration')
            if (isinstance(fitted, (int, float)) and 'previous_avg_duration' in applied
                    and isinstance(current, (int, float)) and math.isclose(current, fitted, abs_tol=1e-6)):
                updates['avg_duration'] = applied['previous_avg_duration']
            db._update_ad_pattern_conn(conn, pattern['id'], **updates)
        elif suggestion['kind'] in ('rename', 'unnamed_sponsor'):
            expected = applied.get('after')
            fields = _suggestion_after_fields(suggestion)
            if not _matches_snapshot(pattern, expected, fields):
                raise SuggestionStateError('the sponsor changed after this suggestion was applied')
            updates = {'sponsor_id': before.get('sponsor_id')}
            if (suggestion.get('payload') or {}).get('category'):
                updates['category'] = before.get('category')
            db._update_ad_pattern_conn(conn, pattern['id'], **updates)
        elif suggestion['kind'] == 'category':
            expected = applied.get('after')
            if not _matches_snapshot(pattern, expected, ('category',)):
                raise SuggestionStateError('the category changed after this suggestion was applied')
            db._update_ad_pattern_conn(conn, pattern['id'], category=before.get('category'))
        else:
            expected = applied.get('after')
            if not _matches_snapshot(
                    pattern, expected, ('is_active', 'disabled_at', 'disabled_reason')):
                raise SuggestionStateError('the pattern was re-enabled after this suggestion')
            _restore_disabled_fields(db, conn, pattern['id'], before)
        restored = _pattern_on(conn, pattern['id'])
        db.stamp_pattern_cleanup_reviewed(
            pattern['id'], review_hash(restored.get('text_template'), restored.get('sponsor'),
                                       restored.get('category')),
            conn=conn)
        _acknowledge_stats_decision(db, conn, suggestion, pattern)
        db.set_cleanup_suggestion_status(suggestion_id, 'undone', conn=conn)
    invalidate_pattern_catalog_scope()
    outcomes = []
    if suggestion['kind'] != 'split' and applied.get('text') is not None:
        outcomes = _restore_trimmed_audio(
            db, pattern['id'], applied.get('audio_source'), before.get('text_template'))
        if applied.get('audio_disabled') and _restore_stale_audio(db, pattern['id'], applied):
            _merge_applied(db, suggestion_id, {'audio_disabled': False, 'audio_disabled_digest': None},
                           'clear the audio switch')
    if _changes_audio(applied):
        _record_audio_outcomes(db, suggestion_id, suggestion['kind'], pattern['id'], False, outcomes, undo=True)
    result = db.get_cleanup_suggestion(suggestion_id)
    result['fingerprint_outcomes'] = outcomes
    return result
