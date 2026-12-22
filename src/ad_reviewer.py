"""Opt-in LLM ad reviewer."""
import logging
import math
import re
import time
from bisect import bisect_left, bisect_right
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from typing import Literal
from collections.abc import Callable

from cancel import STOP_EXCEPTIONS
from config import (
    AD_CATEGORIES,
    CUE_MATCH_STAGE,
    normalize_segment_category,
    resolve_stage_tunables,
    UNREVIEWABLE_GAP_SECONDS,
    AD_REVIEWER_PARALLEL_ADS_DEFAULT,
    AD_REVIEWER_PARALLEL_ADS_MIN,
    AD_REVIEWER_PARALLEL_ADS_MAX,
    resolve_env_backed_default,
    HOLD_REASON_ESTIMATED_PATTERN,
    HOLD_REASON_REVIEWER_CONTRADICTION,
    HOLD_REASON_REVIEWER_BOUNDARY_CONFLICT,
    HOLD_REASON_REVIEWER_FAILED,
    HOLD_REASON_REVIEWER_INCONCLUSIVE_BOUNDS,
    HOLD_REASON_REVIEWER_REJECT_CONFLICT,
    AUDIO_CUE_ROLE_NON_AD,
    AUDIO_CUE_TYPE_CONTENT_TRANSITION,
    AUDIO_CUE_START_EDGE_ROLES,
    AUDIO_CUE_END_EDGE_ROLES,
    cue_snapped_from,
    is_pending_review,
    is_template_cue,
    measured_evidence,
    MIN_AD_DURATION,
    MIN_AD_DURATION_FOR_REMOVAL,
    MIN_CUT_CONFIDENCE,
    OVERRULED_TRIM_KEY,
    resolve_max_boundary_shift,
)
from ad_validator import ONE_EDGE_SHORT_TAIL, Decision, hold_flag
from audio_enforcer import content_anchors
from ad_detector.boundaries import timed_line_segments
from ad_detector.cue_boundary_snap import (
    MIN_CUE_CONFIDENCE_FOR_SNAP, _cue_role, cue_removal_enabled, is_confident_show_cue,
    cue_snap_edge_limit,
)
from text_pattern_matcher import is_defined_pattern
from database import DEFAULT_REVIEW_PROMPT, DEFAULT_RESURRECT_PROMPT
from utils.constants import SHORT_ASKS_REVIEW_SECTION
from utils.short_asks import floor_for
from llm_capabilities import PASS_REVIEWER_1, PASS_REVIEWER_2
from llm_route import (
    Route, SAME_AS_PASS, SLOT_PRIMARY, apply_failover, client_for_route,
    live_route_from, resolve_review_route, resolve_route,
)
from run_context import route_for_phase, run_in_worker_thread
from llm_audio import is_audio_rejection
from llm_client import (
    get_effective_provider,
    is_rate_limit_error,
    ProviderRateLimitedError,
    StructuralRateLimitError,
)
from database.error_text import redact_error
from reviewer_audio import (
    AudioAttempt, REASON_PROVIDER_ERROR, REASON_REJECTED, REASON_UNPARSEABLE, ReviewerAudioRun,
    audio_prompt_note,
)
from utils.http import redact_log_text
from utils.llm_call import call_llm, call_llm_for_window, schema_format_for
from utils.llm_response import extract_json_ads_array, extract_json_object
from utils.markers import (
    COARSE_MEMBER_STAGES, EDGE_TOLERANCE, PATTERN_OPEN_EDGE, carve_fragment, clip_merge_spans,
    dai_core_bounds, dai_core_spans, dai_probe_spans, edge_support,
    finite_number, hard_member_spans, hard_members, invalidate_tail_provenance,
    member_spans, precise_edge, reviewer_independent_spans, set_reviewer_locks, span_bounds, spans_match,
    silent_absorbed_spans, subtract_spans, timed_span, union_cover,
)
from utils.prompt import (
    format_sponsor_block, render_prompt, apply_override, seed_sponsors_enabled,
    format_detection_notes_block, scrub_description, strip_comments_from_prompt
)
from utils.text import (
    BOUNDARY_SNAP_TOLERANCE_S,
    get_timestamped_transcript_for_range,
    get_timestamped_words_for_range,
)
from utils.time import overlap_seconds
from utils.transcript_edges import TranscriptIndex, EdgeIndex, dai_slot_resume, negated_spans


Verdict = Literal["confirmed", "adjust", "reject", "resurrect", "inconclusive", "failure"]

# Structured-output schema for review calls (#694), gated like detection.
# Wrapped under "ads" so extract_json_ads_array parses the envelope unchanged.
AD_REVIEW_JSON_SCHEMA = {
    "type": "object",
    "properties": {
        "ads": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "is_ad": {"type": "boolean"},
                    "start": {"type": "number"},
                    "end": {"type": "number"},
                    "confidence": {"type": "number"},
                    "reason": {"type": "string"},
                },
                # An explicit reject carries only these two.
                "required": ["is_ad", "reason"],
            },
        },
    },
    "required": ["ads"],
}

logger = logging.getLogger(__name__)


def _review_failure_reason(error: Exception) -> str:
    """Show sanitized quota guidance without exposing raw provider payloads."""
    if isinstance(error, StructuralRateLimitError):
        return redact_log_text(f"Review unavailable: {error}")
    if is_rate_limit_error(error):
        return "Review unavailable: LLM rate limit reached"
    return "Review unavailable: LLM call failed"


def _skips_reviewer(ad, db=None) -> bool:
    """Human-confirmed ads, cue_match markers and full audio matches of the user's own non-ad segments skip the LLM."""
    return (bool((ad.get("validation") or {}).get("user_confirmed"))
            or ad.get("detection_stage") == CUE_MATCH_STAGE
            or _is_own_segment_match(ad, db))


def _pre_snap_edge(ad, edge):
    """The edge where it was before a template cue snap that still holds, else where it is now."""
    snapped_from = cue_snapped_from(ad, edge)
    return finite_number(ad.get(edge)) if snapped_from is None else snapped_from


def _is_own_segment_match(ad, db) -> bool:
    """A non-partial audio match of an active user-made pattern for a non-ad segment, such as an intro.

    Edges a template cue snap moved are judged pre-snap; every other case is reviewed."""
    if (db is None or ad.get('detection_stage') != 'fingerprint'
            or ad.get('merged_distinct_ads')
            or ad.get('fingerprint_partial') is None or ad['fingerprint_partial']
            or normalize_segment_category(ad.get('category')) in AD_CATEGORIES):
        return False
    start, end = (_pre_snap_edge(ad, edge) for edge in ('start', 'end'))
    match_lo = finite_number(ad.get('fingerprint_match_start'))
    match_hi = finite_number(ad.get('fingerprint_match_end'))
    pattern_id = ad.get('pattern_id')
    if (None in (start, end, match_lo, match_hi) or pattern_id is None
            or start < match_lo - EDGE_TOLERANCE or end > match_hi + EDGE_TOLERANCE):
        return False
    try:
        pattern = db.get_ad_pattern_by_id(pattern_id)
    except Exception as e:
        logger.warning(f"Pattern lookup failed for the {start:.1f}-{end:.1f}s marker, so it goes to the reviewer: {e}")
        return False
    return bool(pattern and pattern.get('is_active') and pattern.get('created_by') == 'user'
                and normalize_segment_category(pattern.get('category')) not in AD_CATEGORIES)


REVIEWER_FAILED_SUPPORTED_FLAG = 'INFO: Reviewer failed; bounds supported'


def abstain_hold_reason(verdict) -> str:
    """Hold reason for a review that abstained or failed on unsupported bounds."""
    if verdict.verdict == "failure":
        return HOLD_REASON_REVIEWER_FAILED
    return HOLD_REASON_REVIEWER_INCONCLUSIVE_BOUNDS


def inconclusive_bounds_supported(ad: dict, db) -> bool:
    """Whether independent evidence covers both edges of an abstained cut."""
    start = finite_number(ad.get('start'))
    end = finite_number(ad.get('end'))
    if start is None or end is None or end <= start:
        return False
    if (ad.get('validation') or {}).get('user_confirmed'):
        return True

    # A core counts only once a probe measured it; legacy cores fall back to the leading window.
    if (dai_probe_spans(ad) and union_cover(dai_core_spans(ad), start, end,
                                            gap_tol=EDGE_TOLERANCE) == (start, end)):
        return True

    pair = ad.get('cue_pair') or {}
    if (finite_number((pair.get('start') or {}).get('cue_end')) is not None
            and finite_number((pair.get('end') or {}).get('cue_start')) is not None
            and abs(start - (pair['start']['cue_end'] + 0.05)) <= EDGE_TOLERANCE
            and abs(end - (pair['end']['cue_start'] - 0.05)) <= EDGE_TOLERANCE):
        return True

    if all(cue_snapped_from(ad, edge) is not None for edge in ('start', 'end')):
        return True

    pattern_id = ad.get('pattern_id')
    # A merge reaching past the match is unmeasured; an absorbed detection inside it is not.
    protected_start = finite_number(ad.get('merged_protected_start'))
    protected_end = finite_number(ad.get('merged_protected_end'))
    if (pattern_id is None or db is None
            or ad.get('detection_stage') != 'fingerprint'
            or ad.get('merged_distinct_ads')
            or finite_number(ad.get('fingerprint_match_start')) is None
            or finite_number(ad.get('fingerprint_match_end')) is None
            or abs(start - ad['fingerprint_match_start']) > EDGE_TOLERANCE
            or abs(end - ad['fingerprint_match_end']) > EDGE_TOLERANCE
            or (protected_start is not None and protected_start
                < ad['fingerprint_match_start'] - EDGE_TOLERANCE)
            or (protected_end is not None and protected_end
                > ad['fingerprint_match_end'] + EDGE_TOLERANCE)):
        return False
    try:
        pattern = db.get_ad_pattern_by_id(pattern_id)
    except Exception:
        return False
    return bool(pattern and pattern.get('is_active') and is_defined_pattern(pattern))


# Verdict/reasoning contradiction guard (spec 1.4). Verdicts come from boundary arithmetic, so an
# unchanged span with not-an-ad reasoning ships as "confirmed": hold those for review, never auto-reject.
# Patterns are assertion-shaped regexes ("is not advertising"), not bare nouns, so an affirming
# reasoning ("not a false positive") does not trigger a hold.
_PLURAL_NEGATION_PATTERN = (
    r'\bnone\s+(?:of\s+(?:them|these|those)\s+)?(?:are|is)\s+'
    r'(?:an?\s+)?ads?\b'
    r'|\b(?:they|these|those)\s+are\s+not\s+'
    r'(?:an?\s+)?(?:ads?|advertis\w*)\b'
)

REVIEWER_CONTRADICTION_PATTERNS = (
    r'\bcontains?\s+no\s+advertis',            # "contain(s) no advertising content"
    r'\bis\s+not\s+(?:an?\s+)?(?:paid\s+)?advertis',  # "is not advertising"
    r'\bnot\s+an\s+ad\b',
    r'\bno\s+ad\s+content\b',
    r'\bcontains?\s+no\s+ad\b',
    r'\bis\s+a\s+false\s+positive\b',
    r'\bcontains?\s+only\s+the\s+(?:phrase|fragment|words?)\b',
    r'\btranscription\s+artifact\b',
    r'\b(?:is\s+|entirely\s+)organic\s+conversation\b',
    _PLURAL_NEGATION_PATTERN,
)

_CONTRADICTION_RES = tuple(re.compile(p) for p in REVIEWER_CONTRADICTION_PATTERNS)

# Affirmation guard: reasoning that asserts the span IS an ad is never a contradiction hold, even when a negation
# appears later in the prose ("that interview material is not advertising" refers to a sub-span the reviewer wants
# trimmed, not the candidate). Assertion-shaped, like the negations above.
#
# TODO(structural): this affirmation/negation/trim-language regex triad is a growing free-text heuristic. The
# durable fix is a structured verdict field (e.g. is_ad plus trim bounds) in the review prompt contract.
_ELLIPTICAL_AFFIRMATION_PATTERN = (
    r'^\s*(?:multiple|several)\s+(?:[\w-]+\s+){0,2}ads?(?!-)\b')

REVIEWER_AFFIRMATION_PATTERNS = (
    r'\bis\s+an?\s+ad\s+break\b',
    r'\bis\s+an?\s+(?:genuine\s+|real\s+|actual\s+|paid\s+|'
    r'dynamically\s+inserted\s+)?ad(?:vertisement)?(?!-)\b',
    r'\bare\s+(?:all\s+)?(?:genuine\s+|real\s+)?ads(?!-)\b',
    r'\bis\s+(?:genuine\s+|real\s+|paid\s+)?advertising\b',
    # Elliptical reviewer prose often begins with the classification rather
    # than a verb: "Multiple Norwegian ads ... adjusted start to exclude ...".
    # This is still an explicit affirmation when paired with trim language.
    _ELLIPTICAL_AFFIRMATION_PATTERN,
)

_AFFIRMATION_RES_BY_PATTERN = {
    pattern: re.compile(pattern) for pattern in REVIEWER_AFFIRMATION_PATTERNS
}
_AFFIRMATION_RES = tuple(
    _AFFIRMATION_RES_BY_PATTERN[p] for p in REVIEWER_AFFIRMATION_PATTERNS)
_ELLIPTICAL_AFFIRMATION_RE = _AFFIRMATION_RES_BY_PATTERN[
    _ELLIPTICAL_AFFIRMATION_PATTERN]

# Trim-language precheck: only spend the recovery LLM call when the
# reasoning describes a sub-span trim; plain "not an ad" skips it.
_TRIM_LANGUAGE_RE = re.compile(
    r'\btrim'
    r'|\bends?\s+at\b'
    r'|\bstarts?\s+at\b'
    r'|\bbegins?\s+at\b'
    r'|\b(?:must|should)\s+be\s+removed\b'
    r'|\bremoved?\s+from\b'
    r'|\bshould\s+move\b'
    r'|\bmove[sd]?\s+(?:to|back|forward)\b'
    r'|\bexcluded?\b',
    re.IGNORECASE,
)

# Elliptical openings ("Multiple ads ...") need stronger scoping than a generic word such as "excluded".
# When their prose also contains a negation, only an explicit edge adjustment shows the negation
# describes preserved context rather than the whole candidate.
_EXPLICIT_BOUNDARY_TRIM_RE = re.compile(
    r'\b(?:adjust(?:ed|ing)?|move[sd]?|shift(?:ed|ing)?|trim(?:med|ming)?)\s+'
    r'(?:the\s+)?(?:start|end|boundar(?:y|ies))\b'
    r'|\b(?:start|end|boundar(?:y|ies))\s+(?:was\s+)?'
    r'(?:adjusted|moved|shifted|trimmed)\b',
    re.IGNORECASE,
)

_WHOLE_CANDIDATE_NEGATION_RE = re.compile(
    _PLURAL_NEGATION_PATTERN
    + r'|\b(?:this|it|the\s+)?(?:entire\s+|whole\s+|full\s+)?'
    r'(?:candidate|span|segment|block)\s+(?:is|contains?)\s+'
    r'(?:not\s+(?:an?\s+ad|advertis\w*)|no\s+(?:ad|advertis\w*))\b'
    r'|\b(?:this|it)\s+is\s+not\s+(?:an?\s+ad|advertis\w*)\b',
    re.IGNORECASE,
)

# In-range slack for recovered trim bounds. A recovered edge may sit up to
# this far outside the original span (float noise from the model re-reading
# timestamps) and is clamped back in; anything further out is rejected.
_TRIM_RANGE_EPSILON_S = 0.5

_TRIM_RECOVERY_SYSTEM_PROMPT = (
    "A podcast ad reviewer returned a candidate ad span with unchanged "
    "boundaries while its reasoning says part of the span is not ad content. "
    "Read the reasoning and identify the sub-span that IS the ad.\n\n"
    "Return ONLY strict JSON, no explanation, no markdown:\n"
    '{"ad_start": FLOAT_SECONDS, "ad_end": FLOAT_SECONDS}\n'
    "Both values must be numeric seconds inside the original span. If the "
    "reasoning does not identify a specific ad sub-span, return "
    '{"ad_start": null, "ad_end": null}.'
)

# #694: nullable so the no-sub-span answer still validates.
TRIM_RECOVERY_JSON_SCHEMA = {
    "type": "object",
    "properties": {
        "ad_start": {"type": ["number", "null"]},
        "ad_end": {"type": ["number", "null"]},
    },
    "required": ["ad_start", "ad_end"],
}


def reasoning_affirms_ad(reasoning: str | None) -> bool:
    """True when reviewer reasoning asserts the candidate span is an ad."""
    if not reasoning:
        return False
    lowered = reasoning.lower()
    whole_negations = list(_WHOLE_CANDIDATE_NEGATION_RE.finditer(lowered))
    for regex in _AFFIRMATION_RES:
        for match in regex.finditer(lowered):
            # A broad positive phrase such as "are ads" can be a substring
            # of the explicit denial "none are ads". Ignore that occurrence,
            # but keep scanning in case a later assertion is affirmative.
            if any(neg.start() <= match.start() and match.end() <= neg.end()
                   for neg in whole_negations):
                continue
            if regex is _ELLIPTICAL_AFFIRMATION_RE:
                tail = lowered[match.end():]
                boundary_trim = _EXPLICIT_BOUNDARY_TRIM_RE.search(tail)
                scoped_trim = (
                    boundary_trim is not None
                    and _TRIM_LANGUAGE_RE.search(tail) is not None)
                if (any(neg.start() >= match.end() for neg in whole_negations)
                        and not scoped_trim):
                    continue
                contradiction_positions = [
                    found.start()
                    for contradiction in _CONTRADICTION_RES
                    if (found := contradiction.search(tail)) is not None
                ]
                if contradiction_positions:
                    if (not scoped_trim
                            or min(contradiction_positions) < boundary_trim.start()):
                        continue
            return True
    return False


def reasoning_contradicts_cut(reasoning: str | None) -> bool:
    """True when reviewer reasoning asserts the span is not an ad.

    An affirmation wins only when the prose also describes a boundary trim (the negation is then a note
    about a sub-span, handled by trim recovery). An affirmation plus negation with no trim language is a
    whole-span dispute ("is an ad for the show's own merch, which is not advertising") and must still hold.
    """
    if not reasoning:
        return False
    if reasoning_affirms_ad(reasoning) and _TRIM_LANGUAGE_RE.search(reasoning):
        return False
    lowered = reasoning.lower()
    return any(r.search(lowered) for r in _CONTRADICTION_RES)


def _adjusted_ad_copy(ad: dict, start: float, end: float,
                      original_start: float, original_end: float,
                      reasoning: str | None, confidence: float | None,
                      model: str | None, locked_edges=()) -> dict:
    """Copy of ``ad`` with adjusted bounds and the reviewer bookkeeping fields every adjust must stamp.

    Single seam so the boundary-delta adjust and affirmed-confirm trim-recovery paths cannot drift."""
    updated = dict(ad)
    invalidate_tail_provenance(updated, end)
    updated["start"] = start
    updated["end"] = end
    set_reviewer_locks(updated, locked_edges)
    # Persist the trim so re-validation cannot restore dropped core or member evidence.
    clip_merge_spans(updated, start, end)
    updated["reviewer_verdict"] = "adjust"
    updated["reviewer_moved"] = True
    updated["reviewer_original_start"] = original_start
    updated["reviewer_original_end"] = original_end
    updated["reviewer_reasoning"] = reasoning
    updated["reviewer_confidence"] = confidence
    updated["reviewer_model"] = model
    return updated


def stamp_reviewer_fields(ad: dict, verdict: "ReviewVerdict", replace: bool = False) -> None:
    """Copy the verdict fields onto an ad in place; replace also writes empty values over old ones."""
    ad['reviewer_verdict'] = verdict.verdict
    if replace or verdict.reasoning is not None:
        ad['reviewer_reasoning'] = verdict.reasoning
    if replace or verdict.confidence is not None:
        ad['reviewer_confidence'] = verdict.confidence
    if replace or verdict.model_used:
        ad['reviewer_model'] = verdict.model_used
    if verdict.audio_review:
        ad['audioReview'] = dict(verdict.audio_review)
    else:
        ad.pop('audioReview', None)
    if verdict.verdict == 'failure' and not verdict.inconclusive_hold:
        flags = ad.setdefault('validation', {}).setdefault('flags', [])
        if REVIEWER_FAILED_SUPPORTED_FLAG not in flags:
            flags.append(REVIEWER_FAILED_SUPPORTED_FLAG)


def mark_reviewer_hold(ad: dict, verdict: "ReviewVerdict", reason: str,
                       replace: bool = False) -> None:
    """Hold an ad dict for review on a reviewer verdict, in place."""
    stamp_reviewer_fields(ad, verdict, replace=replace)
    ad['was_cut'] = False
    ad['held_for_review'] = True
    ad['hold_reason'] = reason
    ad['source'] = 'reviewer'


def _boundary_conflict_hold(ad: dict, verdict: "ReviewVerdict") -> dict:
    """Keep the original span when a proposed trim crosses protected evidence."""
    held = dict(ad)
    mark_reviewer_hold(held, verdict, HOLD_REASON_REVIEWER_BOUNDARY_CONFLICT)
    held['reviewer_boundary_conflict'] = True
    held['reviewer_proposed_start'] = verdict.adjusted_start
    held['reviewer_proposed_end'] = verdict.adjusted_end
    if verdict.overruled_trim:
        held[OVERRULED_TRIM_KEY] = True
    return held


# Audio the clamp rules put back past a reviewer's trim is held, not cut, above both of these.
OVERRULED_HOLD_MIN_SECONDS = 10.0
OVERRULED_HOLD_MIN_WORDS = 10


def _words_in_span(segments, start: float, end: float) -> int:
    """Transcript words in [start, end): timed words by midpoint, an untimed segment pro rata by overlap."""
    total = 0
    for seg in segments or []:
        timed = [span for span in (timed_span(w) for w in seg.get('words') or []) if span]
        if timed:
            total += sum(1 for lo, hi in timed if start <= (lo + hi) / 2 < end)
        else:
            span = timed_span(seg)
            if span and span[1] > span[0]:
                overlap = max(0.0, min(span[1], end) - max(span[0], start))
                total += round(len((seg.get('text') or '').split()) * overlap / (span[1] - span[0]))
    return total


def _overruled_spans(final: tuple, proposed: tuple, segments) -> tuple:
    """Parts of the final span outside the reviewer's proposal, when they are big enough to hold."""
    spans = [(a, b) for a, b in subtract_spans([final], [proposed]) if b - a > EDGE_TOLERANCE]
    if sum(b - a for a, b in spans) <= OVERRULED_HOLD_MIN_SECONDS:
        return ()
    if sum(_words_in_span(segments, a, b) for a, b in spans) < OVERRULED_HOLD_MIN_WORDS:
        return ()
    return tuple(spans)


def _split_overruled(proposed: tuple, final: tuple, original: tuple, segments, prefix: str):
    """(bounds to cut, spans to hold, hold the whole span) when the clamp rules put back audio the reviewer trimmed."""
    if not _clamp_overrode(*proposed, *original, *final):
        return final, (), False
    overruled = _overruled_spans(final, proposed, segments)
    if not overruled:
        return final, (), False
    agreed = (max(final[0], proposed[0]), min(final[1], proposed[1]))
    if agreed[1] - agreed[0] < MIN_AD_DURATION_FOR_REMOVAL:
        # Nothing both sides agree on is worth cutting.
        return final, (), True
    logger.info(
        f"{prefix} Reviewer adjust overruled by clamp rules: holding "
        + ", ".join(f"{a:.1f}-{b:.1f}s ({b - a:.1f}s)" for a, b in overruled)
        + f"; cutting the agreed {agreed[0]:.1f}-{agreed[1]:.1f}s")
    return agreed, overruled, False


def overruled_trim_holds(ad: dict, verdict: "ReviewVerdict") -> list[dict]:
    """Held markers for the audio a reviewer trim excluded and the clamp rules put back."""
    if (verdict.inconclusive_hold or verdict.boundary_conflict
            or is_contradiction_hold(verdict.verdict, verdict.reasoning, verdict.structured_is_ad)):
        return []
    return [_boundary_conflict_hold(carve_fragment(ad, lo, hi), verdict)
            for lo, hi in verdict.overruled_spans]


def span_lacks_words(segments, start: float, end: float) -> bool:
    """True when the transcript has text, but none in a segment overlapping [start, end]."""
    worded = [seg for seg in segments or [] if (seg.get('text') or '').strip()]
    return bool(worded) and not any(seg['end'] > start and seg['start'] < end for seg in worded)


def reject_hold_evidence(ad: dict) -> str | None:
    """What a reviewer reject would discard on this ad, or None when the
    reviewer's own opinion is the only signal on the span."""
    return ', '.join(measured_evidence(ad)) or None


def is_contradiction_hold(verdict: str, reasoning: str | None,
                          structured_is_ad: bool | None = None) -> bool:
    """Single hold criterion shared by the reviewer pool split and both
    pass-1/pass-2 apply paths. Pure: no side effects. Structured is_ad=true
    overrides the prose heuristics; trim-bounds recovery remains open."""
    if verdict not in ('confirmed', 'adjust'):
        return False
    if structured_is_ad is True:
        return False
    return reasoning_contradicts_cut(reasoning)


def log_contradiction_event(verdict: "ReviewVerdict", *, model: str | None,
                            slug: str | None, episode_id: str | None) -> None:
    """Emit the contradiction-guard telemetry line for ``verdict``. Called
    only from the reviewer's accepted-pool loop, which sees every verdict
    once."""
    if verdict.verdict not in ('confirmed', 'adjust'):
        return
    if not reasoning_contradicts_cut(verdict.reasoning):
        return
    event = ("reviewer_contradiction_suppressed_by_structured"
             if verdict.structured_is_ad is True
             else "reviewer_contradiction_guard_fired")
    logger.info(
        "%s model=%s slug=%s episode_id=%s start=%.1f end=%.1f",
        event, model or "unknown", slug, episode_id,
        verdict.original_start, verdict.original_end)


def _resolve_reviewer_parallel_ads() -> int:
    """Resolve the reviewer parallel-ads concurrency for this run.

    DB-customized value wins over the env default; both fall back to ENV_BACKED_SETTINGS. Clamped to [1, 32].
    """
    try:
        from llm_client import _get_cached_setting
        db_val = _get_cached_setting('ad_reviewer_parallel_ads')
    except Exception:
        db_val = None

    raw = db_val if db_val is not None else resolve_env_backed_default('ad_reviewer_parallel_ads')
    try:
        n = int(raw) if raw is not None else AD_REVIEWER_PARALLEL_ADS_DEFAULT
    except (ValueError, TypeError):
        n = AD_REVIEWER_PARALLEL_ADS_DEFAULT
    return max(
        AD_REVIEWER_PARALLEL_ADS_MIN,
        min(AD_REVIEWER_PARALLEL_ADS_MAX, n),
    )


# How wide the resurrection band is below the user's min_cut_confidence
# (e.g. threshold 0.80 -> resurrection eligible if 0.60 <= confidence < 0.80).
RESURRECT_BAND_WIDTH = 0.20


# Tolerance for treating a returned ad as "boundaries unchanged": floats differing from the input by less
# than this count as confirmed, not adjust. Tight (0.1s) so genuine sub-second corrections from the LLM
# surface as adjust verdicts in the audit log; only true rounding noise rounds away.
_CONFIRMED_BOUNDARY_TOLERANCE_S = 0.1


def _bounds_unchanged(start, end, original_start, original_end) -> bool:
    """Whether both edges stay within the confirmed-boundary tolerance."""
    return spans_match(start, end, original_start, original_end,
                       tol=_CONFIRMED_BOUNDARY_TOLERANCE_S)


def _clamp_overrode(new_start, new_end, original_start, original_end,
                    clamped_start, clamped_end) -> bool:
    """Whether a valid, moved proposal was ruled on by the clamp."""
    return (new_end > new_start
            and not _bounds_unchanged(new_start, new_end,
                                      original_start, original_end)
            and not _bounds_unchanged(clamped_start, clamped_end,
                                      new_start, new_end))


# Silence a supported edge needs before the next (or after the previous) speech.
_SUPPORTED_EDGE_GAP_S = 0.3


def _edge_matches(value: float, new: float) -> bool:
    return abs(value - new) <= EDGE_TOLERANCE


def _edge_transcript_supported(index: TranscriptIndex, edge: str, new: float, old: float,
                               ad: dict | None = None) -> bool:
    """Whether an inward edge lands on a timed word edge with a pause past it, or on the
    word-aligned edge of the span the transcript differential confirmed."""
    span = (ad or {}).get('transcript_span') or {}
    aligned = span.get(edge)
    inward = new > old + EDGE_TOLERANCE if edge == 'start' else new < old - EDGE_TOLERANCE
    if (span.get('offset_confirmed') and isinstance(aligned, (int, float)) and inward
            and not _member_past_edge(ad, edge, aligned)
            and (_edge_matches(aligned, new) or _wordless_past_pinned_edge(index, edge, new, aligned, ad))):
        return True
    if edge == 'start':
        return _end_edge_supported(index.start, -new, -old)
    return _end_edge_supported(index.end, new, old)


def _member_past_edge(ad: dict, edge: str, aligned: float) -> bool:
    """Whether a merged member lies wholly beyond the aligned edge: a distinct ad the span never covered."""
    members = [m for m in ad.get('merged_member_spans') or []
               if isinstance(m.get('start'), (int, float)) and isinstance(m.get('end'), (int, float))]
    if edge == 'start':
        return any(m['end'] <= aligned + EDGE_TOLERANCE and m['start'] < aligned - EDGE_TOLERANCE
                   for m in members)
    return any(m['start'] >= aligned - EDGE_TOLERANCE and m['end'] > aligned + EDGE_TOLERANCE
               for m in members)


def _wordless_past_pinned_edge(index: TranscriptIndex, edge: str, new: float, aligned: float,
                               ad: dict) -> bool:
    """Whether new lies past an aligned edge a precise LLM member also pins, with no speech between."""
    if not any(m.get('stage') in COARSE_MEMBER_STAGES and m.get('stage') != 'keep_content'
               and m.get(f'precise_{edge}') and isinstance(m.get(edge), (int, float))
               and _edge_matches(m[edge], aligned)
               for m in ad.get('merged_member_spans') or []):
        return False
    # Starts run on the negated timeline, where the outward side is always later.
    sign, units = (-1, index.start) if edge == 'start' else (1, index.end)
    pinned, proposed = sign * aligned, sign * new
    before = bisect_left(units.los, proposed - EDGE_TOLERANCE)
    return proposed > pinned + EDGE_TOLERANCE and not (
        before > 0 and units.max_his[before - 1] > pinned + EDGE_TOLERANCE)


def _matching_ends(sorted_his: list[float], new: float) -> list[float]:
    """Sorted ends within EDGE_TOLERANCE of new, decided by _edge_matches like the old scan."""
    # Widened bisect window, then the exact abs() test: float rounding differs at the boundary.
    lo_i = bisect_left(sorted_his, new - 2 * EDGE_TOLERANCE)
    hi_i = bisect_right(sorted_his, new + 2 * EDGE_TOLERANCE)
    return [hi for hi in sorted_his[lo_i:hi_i] if _edge_matches(hi, new)]


def _end_edge_supported(ix: EdgeIndex, new: float, old: float) -> bool:
    matched = _matching_ends(ix.word_his, new)
    if new >= old - EDGE_TOLERANCE or not matched:
        return False
    at = matched[-1]
    after = bisect_right(ix.los, at - EDGE_TOLERANCE)
    gap = (ix.los[after] if after < len(ix.los) else math.inf) - at
    before = bisect_left(ix.los, at - EDGE_TOLERANCE)
    crossed = before > 0 and ix.max_his[before - 1] > at + EDGE_TOLERANCE
    return not crossed and gap >= _SUPPORTED_EDGE_GAP_S


def _supported_edge_floor(ad: dict, independent, edge: str, value: float,
                          lo_bound: float, hi_bound: float) -> float:
    """Where a supported edge stops: short of any independent span it would enter."""
    spans = list(independent)
    cores = dai_core_spans(ad)
    for p_lo, p_hi in dai_probe_spans(ad):
        if (p_hi > value) if edge == 'end' else (p_lo < value):
            # The unprobed rest of an entered block is unknown, so keep its whole region.
            spans += [(c_lo, c_hi) for c_lo, c_hi in cores if c_lo <= p_lo and p_hi <= c_hi]
    spans = [(max(lo, lo_bound), min(hi, hi_bound)) for lo, hi in spans]
    if edge == 'end':
        return max([value] + [hi for lo, hi in spans if hi > max(lo, value)])
    return min([value] + [lo for lo, hi in spans if lo < min(hi, value)])


def _speech_capped_floor(index: TranscriptIndex, independent, edge: str, proposed: float,
                         floor: float) -> float | None:
    """Unsupported-edge floor stopped at the word straddling it, or None to keep the floor."""
    if edge == 'start':
        capped = _end_capped_floor(index.start, negated_spans(independent), -proposed, -floor)
        return None if capped is None else -capped
    return _end_capped_floor(index.end, independent, proposed, floor)


def _end_capped_floor(ix: EdgeIndex, independent, proposed: float, floor: float) -> float | None:
    if floor <= proposed:
        return None
    first = bisect_left(ix.los, proposed - EDGE_TOLERANCE)
    straddler = None
    # Only units starting between the proposal and the floor can straddle the floor.
    for unit in ix.units[first:]:
        if unit[0] >= floor:
            break
        if unit[1] > floor:
            straddler = unit
            break
    # A segment without word timings may merge ad and show speech, so it never caps.
    if straddler is None or straddler not in ix.words:
        return None
    word_lo = straddler[0]
    snap = (ix.units[first] == straddler and word_lo - proposed < _SUPPORTED_EDGE_GAP_S
            and bool(_matching_ends(ix.unit_his, proposed)))
    capped = proposed if snap else max(word_lo, proposed)
    if any(overlap_seconds(lo, hi, capped, floor) > 0 for lo, hi in independent):
        return None
    return capped


def _timestamped_with_gaps(lines: list[dict], gaps, lo: float, hi: float,
                           closed: bool = False) -> str:
    """Timestamped transcript for [lo, hi] plus a note for each gap centred in it."""
    in_range = [ln for ln in lines if ln.get('end', 0.0) >= lo and ln.get('start', 0.0) <= hi]
    mine = [(g_lo, g_hi) for g_lo, g_hi in gaps
            if lo <= (g_lo + g_hi) / 2 < hi or (closed and (g_lo + g_hi) / 2 == hi)]
    if not mine:
        return get_timestamped_transcript_for_range(in_range, lo, hi)
    starts = [ln.get('start', 0.0) for ln in in_range]
    parts, cut = [], 0
    for g_lo, g_hi in mine:
        at = bisect_right(starts, g_lo)
        parts.append(get_timestamped_transcript_for_range(in_range[cut:at], lo, hi))
        parts.append(
            f"[{g_lo:.1f}-{g_hi:.1f}] (gap of {g_hi - g_lo:.1f}s - no transcript, likely silence, jingle, or unintelligible speech)"
            if cut == 0
            else f"[{g_lo:.1f}-{g_hi:.1f}] (gap {g_hi - g_lo:.1f}s)"
        )
        cut = at
    parts.append(get_timestamped_transcript_for_range(in_range[cut:], lo, hi))
    return '\n'.join(part for part in parts if part)


def _hold_inward_edges(start: float, end: float, start_limits, end_limits,
                       barriers) -> tuple[float, float]:
    """Keep each edge from moving inward past its limits, stopping at a barrier before one.

    Limits are (span edge, floor) pairs: the span edge triggers and filters barriers, the edge lands on floor.
    """
    for edge, floor in start_limits:
        if start > edge:
            start = max([floor] + [min(b['end'], start) for b in barriers
                                   if b['start'] < start and b['end'] > edge])
    for edge, floor in end_limits:
        if end < edge:
            end = min([floor] + [max(b['start'], end) for b in barriers
                                 if b['end'] > end and b['start'] < edge])
    return start, end


def _template_cue_record(ad: dict, edge: str) -> dict | None:
    """The labelled template cue this edge was snapped to, if any."""
    snap = ad.get('cue_snap')
    record = snap.get(edge) if isinstance(snap, dict) else None
    return record if isinstance(record, dict) and is_template_cue(record) else None


def _measured_edges(ad: dict, original_start: float, original_end: float) -> tuple[bool, bool]:
    """Which edges sit on a DAI core bound; a template cue snap is the more precise edge and opts out."""
    core_start, core_end = dai_core_bounds(ad)
    return (core_start is not None and abs(core_start - original_start) <= EDGE_TOLERANCE
            and _template_cue_record(ad, 'start') is None,
            core_end is not None and abs(core_end - original_end) <= EDGE_TOLERANCE
            and _template_cue_record(ad, 'end') is None)


def _non_ad_spans(audio_analysis) -> list[tuple[float, float]]:
    """Spans positively not an ad: confident template show intro/outro cues."""
    return [(cue.start, cue.end) for cue in _audio_cues(audio_analysis)
            if is_confident_show_cue(cue.details, cue.confidence)]


def _untranscribed_limits(index: TranscriptIndex, original_start: float,
                          original_end: float, ad: dict, non_ad=()) -> tuple[list, list]:
    """Edge limits from wordless stretches: interior gaps from UNREVIEWABLE_GAP_SECONDS, any length
    when the gap touches a measured edge or lies before the first or after the last speech unit.
    Only the part of a gap not covered by non-ad evidence holds an edge; slivers within EDGE_TOLERANCE are covered."""
    units = index.end.units
    start_measured, end_measured = _measured_edges(ad, original_start, original_end)
    # (stretch, minimum length) before clipping to the span.
    candidates = [((lo, hi), UNREVIEWABLE_GAP_SECONDS) for lo, hi in index.short_gaps]
    if any(lo < original_end and hi > original_start for lo, hi in units):
        candidates += [((original_start, units[0][0]), EDGE_TOLERANCE),
                       ((index.end.max_his[-1], original_end), EDGE_TOLERANCE)]
    inside = []
    for (lo, hi), min_len in candidates:
        lo, hi = max(lo, original_start), min(hi, original_end)
        if (start_measured and lo == original_start) or (end_measured and hi == original_end):
            min_len = EDGE_TOLERANCE
        if hi - lo >= min_len:
            inside += [(a, b) for a, b in subtract_spans([(lo, hi)], non_ad)
                       if b - a > EDGE_TOLERANCE]
    return [(lo, lo) for lo, _hi in inside], [(hi, hi) for _lo, hi in inside]


def _hold_barriers(barriers, ad: dict, non_ad) -> list:
    """Barriers for the reviewer's no-cross holds: hard barriers plus confident show cues, so no hold
    moves an edge back across one. A marker with a measured DAI core gets none of the show cues: its
    core floor decides the edges after the holds, and a show cue barrier could change which floor
    applies and leave the cut wider."""
    if dai_core_spans(ad):
        return list(barriers)
    return [*barriers, *({'start': lo, 'end': hi} for lo, hi in non_ad)]


def _silence_limits(ad: dict, original_start: float,
                    original_end: float) -> tuple[list, list]:
    """Edge limits from absorbed silence touching either edge."""
    spans = silent_absorbed_spans(ad)
    return ([(lo, min(lo, original_start)) for lo, _hi in spans
             if lo <= original_start + EDGE_TOLERANCE],
            [(hi, max(hi, original_end)) for _lo, hi in spans
             if hi >= original_end - EDGE_TOLERANCE])


def _audio_cues(audio_analysis) -> list:
    """Template and spectral cue signals, or [] when the analysis has none."""
    by_type = getattr(audio_analysis, 'get_signals_by_type', None)
    return by_type('audio_cue') if by_type else []


def _cue_snap_limits(ad: dict, original_start: float, original_end: float,
                     audio_analysis=None) -> tuple[list, list]:
    """Edge limits at snapped template cues, plus removable cues inside the span."""
    def cue_limit(edge: str) -> float | None:
        record = _template_cue_record(ad, edge)
        return None if record is None else cue_snap_edge_limit(record, edge)

    starts, ends = [], []
    lim = cue_limit('start')
    if lim is not None and original_start - EDGE_TOLERANCE <= lim < original_end:
        starts.append((lim, max(lim, original_start)))
    lim = cue_limit('end')
    if lim is not None and original_start < lim <= original_end + EDGE_TOLERANCE:
        ends.append((lim, min(lim, original_end)))

    for cue in _audio_cues(audio_analysis):
        details = cue.details or {}
        if (not is_template_cue(details) or not cue_removal_enabled(details)
                or cue.confidence < MIN_CUE_CONFIDENCE_FOR_SNAP):
            continue
        role = _cue_role(cue)
        record = {'remove_with_ad': True, 'cue_start': cue.start, 'cue_end': cue.end}
        if (role in AUDIO_CUE_START_EDGE_ROLES
                and original_start - EDGE_TOLERANCE <= cue.start < original_end):
            starts.append((cue.start, max(cue_snap_edge_limit(record, 'start'), original_start)))
        if (role in AUDIO_CUE_END_EDGE_ROLES
                and original_start < cue.end <= original_end + EDGE_TOLERANCE):
            ends.append((cue.end, min(cue_snap_edge_limit(record, 'end'), original_end)))
    return starts, ends


def _hold_inward_limits(ad: dict, start: float, end: float, original_start: float,
                        original_end: float, index: TranscriptIndex,
                        barriers, audio_analysis=None) -> tuple[float, float]:
    """Apply the transcript-gap, boundary-cue and absorbed-silence no-cross rules in one call."""
    non_ad = _non_ad_spans(audio_analysis)
    limits = (_untranscribed_limits(index, original_start, original_end, ad, non_ad),
              _cue_snap_limits(ad, original_start, original_end, audio_analysis),
              _silence_limits(ad, original_start, original_end))
    return _hold_inward_edges(start, end, [lim for st, _ in limits for lim in st],
                              [lim for _, en in limits for lim in en],
                              _hold_barriers(barriers, ad, non_ad))


def _floor_source(floor: float, proposed: float, core_edge: float) -> str:
    """Name what stopped a reviewer edge, for the DAI core clamp log."""
    if floor == proposed:
        return 'none'
    return 'DAI core' if floor == core_edge else 'independent span'


# How far a reviewer proposal may cut into a measured merge member before the
# ad is held. Tuned on its own: matching BOUNDARY_SNAP_TOLERANCE_S is chance.
_MEASURED_MEMBER_TOLERANCE_S = 3.0


def _member_conflict(member: dict, start: float, end: float) -> bool:
    """Whether a proposal drops the evidence one merge member carries."""
    # A coarse member only has to keep overlapping, since trimming its padding
    # is the reviewer's job. A measured one must stay covered.
    retained = min(end, member['end']) - max(start, member['start'])
    length = member['end'] - member['start']
    if member.get('stage') in COARSE_MEMBER_STAGES:
        # A sliver is not a surviving member: what is left has to be long
        # enough to be an ad, and at most half of a member shorter than that.
        floor = min(MIN_AD_DURATION_FOR_REMOVAL, length / 2)
    elif member.get('stage') is None:
        # Legacy union of unknown composition: any real intrusion is a conflict.
        floor = length - _CONFIRMED_BOUNDARY_TOLERANCE_S
    else:
        floor = max(length / 2, length - _MEASURED_MEMBER_TOLERANCE_S)
    return retained < floor


def _measured_member_floor(ad: dict, start: float, end: float, original_start: float,
                           original_end: float, min_conf: float,
                           members=None) -> tuple[float, float]:
    """Widen a proposal over every measured member extent it would cut into."""
    if members is None:
        members = hard_member_spans(ad, original_start, original_end, min_conf)
    # Coarse members are excluded: re-expanding to one would undo the trim just accepted.
    hard = [m for m in members if m.get('stage') not in COARSE_MEMBER_STAGES]
    p_start, p_end = span_bounds(hard)
    if p_start is None:
        return start, end
    return min(start, p_start), max(end, p_end)


def _meta_min_conf(episode_meta: dict) -> float:
    """The feed's cut confidence from episode_meta, or the default."""
    value = finite_number(episode_meta.get('min_cut_confidence'))
    return MIN_CUT_CONFIDENCE if value is None else value


# Prose/number consistency check on adjust verdicts: warn when the reasoning names a boundary figure
# further than the edge-proximity tolerance + 2s margin from the emitted boundary
# (observability only; see _warn_prose_boundary_mismatch).
_PROSE_BOUNDARY_WARN_GAP_S = BOUNDARY_SNAP_TOLERANCE_S + 2.0

# Explicit seconds figures next to boundary words in adjust reasoning, e.g.
# "the ad ends at 28.4s" / "starts at roughly 95s". (?!:) rejects clock-style
# times ("ends at 1:05") whose leading digit is not a seconds figure.
_PROSE_END_FIGURE_RE = re.compile(
    r'\b(?:ends?\s+(?:at|around|near|by)|until|through)\s+'
    r'(?:roughly\s+|about\s+|approximately\s+|around\s+)?'
    r'(\d+(?:\.\d+)?)(?!:)\s*s?\b',
    re.IGNORECASE,
)
_PROSE_START_FIGURE_RE = re.compile(
    r'\b(?:starts?|begins?)\s+(?:at|around|near)\s+'
    r'(?:roughly\s+|about\s+|approximately\s+|around\s+)?'
    r'(\d+(?:\.\d+)?)(?!:)\s*s?\b',
    re.IGNORECASE,
)


def _warn_prose_boundary_mismatch(
    reasoning: str | None,
    start: float,
    end: float,
    *,
    original_start: float | None = None,
    original_end: float | None = None,
    slug: str | None,
    episode_id: str | None,
) -> None:
    """Log when adjust reasoning names a boundary figure far from the reviewer's own proposed number (e.g. 28.4s vs
    a proposed end of 20.0s); callers pass the pre-clamp proposal so a later hold is not blamed on the reviewer.

    Observability only: auto-arbitrating between two model numbers would be guesswork. The regexes key on boundary
    words, not the sentence subject, so a figure landing on any real boundary is treated as context.
    """
    if not reasoning:
        return
    for regex, boundary, side in (
        (_PROSE_START_FIGURE_RE, start, "start"),
        (_PROSE_END_FIGURE_RE, end, "end"),
    ):
        for match in regex.finditer(reasoning):
            figure = float(match.group(1))
            if any(b is not None and abs(figure - b) <= _PROSE_BOUNDARY_WARN_GAP_S
                   for b in (start, end, original_start, original_end)):
                continue
            logger.warning(
                f"[{slug}:{episode_id}] Reviewer adjust prose/number "
                f"mismatch: reasoning names {side} {figure:.1f}s but "
                f"proposed {side} is {boundary:.1f}s "
                f"(reasoning: {reasoning[:120]!r})"
            )
            return


def _first_num(d: dict, keys: tuple, default: float) -> float:
    """Return the first finite numeric value among keys, else default.

    Skips None, booleans, NaN/Inf. The reviewer may carry the correction under a corrected_/adjusted_ key.
    """
    for k in keys:
        f = finite_number(d.get(k))
        if f is not None:
            return f
    return default


@dataclass
class ReviewVerdict:
    """Per-ad reviewer outcome."""
    pool: str  # "accepted" or "resurrection"
    pass_num: int  # 1 or 2
    verdict: Verdict
    original_start: float
    original_end: float
    adjusted_start: float | None = None
    adjusted_end: float | None = None
    reasoning: str | None = None
    confidence: float | None = None
    model_used: str = ""
    latency_ms: int = 0
    success: bool = True
    structured_is_ad: bool | None = None
    boundary_conflict: bool = False
    # The model gave bounds and the clamp ruled on them; no prose-only
    # trim is pending.
    proposal_clamped: bool = False
    # Set on a reject the evidence floor turned into a hold; the apply path
    # stamps it as the marker's hold_reason instead of dropping the ad.
    reject_hold_reason: str | None = None
    # That held reject judged a span the transcript had no words in.
    reject_saw_no_text: bool = False
    # Held because the review abstained or failed and no evidence backs the bounds.
    inconclusive_hold: bool = False
    # Adjust edges the model gave as numbers that survived the clamp; later stages may not widen them.
    locked_edges: tuple = ()
    addressing_mode: str | None = None
    # Audio the clamp rules put back after the reviewer trimmed it, held instead of cut; the flag covers a whole-span hold.
    overruled_spans: tuple = ()
    overruled_trim: bool = False
    # audioReview for the marker: {'state': 'used'|'failed', 'reason': str}; None when audio played no part.
    audio_review: dict | None = None


@dataclass
class ReviewResult:
    """Full output of one reviewer invocation over both pools.

    `accepted_after_review` is the post-reviewer cut list (adjustments applied, rejections removed,
    resurrections added); `verdicts` is the audit trail, one entry per ad evaluated; the `held_*` lists
    are ads a human must settle and are never cut.
    """
    accepted_after_review: list[dict] = field(default_factory=list)
    # One-edge pattern matches the reviewer did not reject or hold; the caller cuts those that reached full length.
    open_edge_reviewed: list[dict] = field(default_factory=list)
    rejected_by_reviewer: list[dict] = field(default_factory=list)
    resurrected: list[dict] = field(default_factory=list)
    verdicts: list[ReviewVerdict] = field(default_factory=list)
    held_by_contradiction: list[dict] = field(default_factory=list)
    held_by_boundary_conflict: list[dict] = field(default_factory=list)
    held_by_reject_evidence: list[dict] = field(default_factory=list)
    held_by_inconclusive: list[dict] = field(default_factory=list)


def _format_cue_section(*, audio_analysis, ad_start: float, ad_end: float,
                        cue_pair=None, cue_snap=None, silence_snap=None,
                        bucket_radius: float = 60.0) -> str:
    """Render audio cue context for the reviewer's per-ad user prompt (#350).

    Includes template cues within bucket_radius of the candidate boundaries (ground-truth markers), spectral
    cues in the same radius (weak evidence), the ``cue_pair`` block when the ad was synthesised from a
    bracketing cue pair (keep the ad even if the transcript looks light on promotion), and the ``cue_snap``
    block when boundary snap already shifted an edge to a cue (do not undo it). Empty string if nothing applies.
    """
    lines = []
    if audio_analysis is not None:
        cues = _audio_cues(audio_analysis)
        # Template cues: precise matches, treated as ground-truth markers.
        near_start_tmpl = []
        near_end_tmpl = []
        # Spectral cues: loudness bursts, weak evidence only.
        near_start_spec = []
        near_end_spec = []
        near_non_ad = []
        near_content_transition = []
        for cue in cues:
            if cue.confidence < 0.80:
                continue
            details = cue.details or {}
            label = details.get('label') or 'audio cue'
            role = _cue_role(cue)
            near_start_edge = (
                abs(cue.start - ad_start) <= bucket_radius
                or abs(cue.end - ad_start) <= bucket_radius
            )
            near_end_edge = (
                abs(cue.start - ad_end) <= bucket_radius
                or abs(cue.end - ad_end) <= bucket_radius
            )
            if role == AUDIO_CUE_ROLE_NON_AD:
                if not (near_start_edge or near_end_edge):
                    continue
                # content_transition may be an ad boundary; intro/outro never are.
                cue_type = (cue.details or {}).get('cue_type')
                if cue_type == AUDIO_CUE_TYPE_CONTENT_TRANSITION:
                    near_content_transition.append((cue, label))
                else:
                    near_non_ad.append((cue, label))
                continue
            template = is_template_cue(details)
            if near_start_edge:
                if template:
                    near_start_tmpl.append((cue, label))
                else:
                    near_start_spec.append(cue)
            if near_end_edge:
                if template:
                    near_end_tmpl.append((cue, label))
                else:
                    near_end_spec.append(cue)

        if near_start_tmpl or near_end_tmpl:
            lines.append("AUDIO CUE EVIDENCE:")
            for cue, label in near_start_tmpl:
                lines.append(
                    f"  - near AD START: \"{label}\" cue at "
                    f"{cue.start:.1f}s-{cue.end:.1f}s "
                    f"(confidence {cue.confidence:.0%})"
                )
            for cue, label in near_end_tmpl:
                lines.append(
                    f"  - near AD END: \"{label}\" cue at "
                    f"{cue.start:.1f}s-{cue.end:.1f}s "
                    f"(confidence {cue.confidence:.0%})"
                )
            lines.append(
                "These cues are show stingers / break jingles. Treat each as a "
                "ground-truth boundary marker for its side of the break -- do not "
                "pull a boundary across a cue without strong transcript evidence."
            )

        if near_start_spec or near_end_spec:
            lines.append("GENERIC AUDIO CUES NEARBY (weak evidence):")
            for cue in near_start_spec:
                lines.append(
                    f"  - near AD START: loudness burst at "
                    f"{cue.start:.1f}s-{cue.end:.1f}s "
                    f"(confidence {cue.confidence:.0%})"
                )
            for cue in near_end_spec:
                lines.append(
                    f"  - near AD END: loudness burst at "
                    f"{cue.start:.1f}s-{cue.end:.1f}s "
                    f"(confidence {cue.confidence:.0%})"
                )
            lines.append(
                "Do not move a boundary to one of these without transcript support."
            )

        if near_non_ad:
            lines.append("SHOW INTRO/OUTRO MARKERS NEARBY:")
            for cue, label in near_non_ad:
                lines.append(
                    f"  - \"{label}\" at {cue.start:.1f}s-{cue.end:.1f}s "
                    f"(the show's open/close, NOT an ad boundary)"
                )
            lines.append(
                "Do not anchor this ad's boundary to these markers; they are the "
                "show's own intro/outro, not break stingers. "
                "A pre-roll ad may end exactly where the intro starts; "
                "a post-roll ad may begin where the outro ends."
            )

        if near_content_transition:
            lines.append("CONTENT TRANSITION MARKERS NEARBY:")
            for cue, label in near_content_transition:
                lines.append(
                    f"  - \"{label}\" at {cue.start:.1f}s-{cue.end:.1f}s "
                    f"(a recurring content/segment transition, may or may not be an ad boundary)"
                )
            lines.append(
                "Prefer aligning a boundary to a marker when the transcript "
                "supports it, but a marker never forces a cut."
            )

        splice = getattr(audio_analysis, 'splice_evidence', None) or {}
        near_splice = []
        for event in splice.get('events', []):
            time = event.get('time')
            if time is None:
                continue
            end_time = event.get('end_time')
            end_time = end_time if end_time is not None else time
            near = any(
                abs(event_time - ad_edge) <= bucket_radius
                for ad_edge in (ad_start, ad_end)
                for event_time in (time, end_time)
            )
            if near:
                near_splice.append((event, time, end_time))
        if near_splice:
            lines.append("SPLICE EVIDENCE NEAR BOUNDARIES:")
            for event, time, end_time in near_splice:
                parts = [f"{event.get('duration_s', 0.0):.1f}s"]
                if event.get('depth_dbfs') is not None:
                    parts.append(f"depth {event['depth_dbfs']} dBFS")
                if event.get('loudness_step_lu') is not None:
                    parts.append(f"loudness step {event['loudness_step_lu']:+.1f} LU")
                if event.get('centroid_step_hz') is not None:
                    parts.append(f"centroid step {event['centroid_step_hz']:+.0f} Hz")
                if event.get('flatness_step') is not None:
                    parts.append(f"flatness step {event['flatness_step']:+.2f}")
                lines.append(
                    f"  - {event.get('type')} at {time:.1f}s-{end_time:.1f}s "
                    f"({', '.join(parts)})"
                )
            lines.append(
                "These are encoding artifacts typical of dynamic ad insertion. "
                "An untranscribed span next to one is likely inserted ad audio, "
                "not the show going quiet -- weigh that when the transcript "
                "inside the candidate is sparse or empty."
            )

        # Pre/post-roll position bias: an ad wholly outside the content span
        # (before the first intro or after the last outro) is expected to be
        # promotional, so lean toward keeping it.
        pre_roll_boundary, post_roll_boundary = content_anchors(audio_analysis)
        position_notes = []
        if pre_roll_boundary is not None and ad_end <= pre_roll_boundary:
            position_notes.append(
                f"before the show's intro marker at {pre_roll_boundary:.0f}s "
                f"(pre-roll zone)"
            )
        if post_roll_boundary is not None and ad_start >= post_roll_boundary:
            position_notes.append(
                f"after the show's outro marker at {post_roll_boundary:.0f}s "
                f"(post-roll zone)"
            )
        if position_notes:
            lines.append(
                "POSITION: this ad sits " + " and ".join(position_notes)
                + " -- promotional copy here is expected; lean toward keeping it."
            )
    if cue_pair:
        start_label = (cue_pair.get('start') or {}).get('label')
        end_label = (cue_pair.get('end') or {}).get('label')
        lines.append(
            f"CUE-PAIR ORIGIN: this ad was bracketed by matching cues "
            f"(start={start_label!r}, end={end_label!r}). The transcript inside "
            f"may be sparse on promotional language; keep the ad as long as any "
            f"sponsor or platform copy appears between the cues."
        )
    if cue_snap:
        moved = []
        for edge in ('start', 'end'):
            rec = cue_snap.get(edge)
            # A zero shift is a cue-pair edge that already sat on the cue, not a snap.
            if not rec or rec.get('shift_seconds') == 0:
                continue
            # candidates counts the chosen cue too
            ambig = ""
            if rec.get('ambiguous') and rec.get('candidates'):
                _n = rec['candidates'] - 1
                ambig = f" ({_n} other {'cue' if _n == 1 else 'cues'} nearby)"
            if edge == 'start':
                moved.append(
                    f"start snapped to \"{rec.get('label') or 'cue'}\" "
                    f"end (was {rec.get('original')}s){ambig}"
                )
            else:
                moved.append(
                    f"end snapped to \"{rec.get('label') or 'cue'}\" "
                    f"start (was {rec.get('original')}s){ambig}"
                )
        if moved:
            lines.append(
                "CUE SNAP APPLIED: " + "; ".join(moved) +
                ". Do not undo these snaps; they land the cut on the chime "
                "rather than mid-conversation."
            )
    if silence_snap:
        moved = []
        for edge in ('start', 'end'):
            rec = silence_snap.get(edge)
            if not rec:
                continue
            moved.append(
                f"{edge} snapped to silence midpoint "
                f"(was {rec['original']}s, silence {rec['silence_start']}s-{rec['silence_end']}s)"
            )
        if moved:
            lines.append(
                "SILENCE SNAP APPLIED: " + "; ".join(moved) +
                ". The edge sits in a silence gap deliberately; do not move it."
            )
    if not lines:
        return ""
    return "\n".join(lines) + "\n\n"


POLICY_LINE_CAP = 200
POLICY_SECTION_CAP = 1500
MAX_PROMPT_BARRIERS = 4
MAX_PROMPT_MEMBERS = 6


def _span_text(start, end) -> str:
    return f"{start:.1f}-{end:.1f}s"


def _fit_with_note(items: list[str], cap: int, sep: str, note_fmt: str,
                   base: int = 0, omitted: int = 0) -> list[str]:
    """Leading items that fit in cap once joined by sep, plus a note_fmt count of the rest."""
    kept, length = [], base
    for item in items:
        added = len(item) + (len(sep) if kept else 0)
        if length + added > cap:
            break
        kept.append(item)
        length += added
    # Drop items until the note fits; the note alone is kept even when it does not.
    while True:
        more = len(items) - len(kept) + omitted
        if not more:
            return kept
        note = note_fmt.format(more)
        if length + len(note) + (len(sep) if kept else 0) <= cap or not kept:
            return [*kept, note]
        popped = kept.pop()
        length -= len(popped) + (len(sep) if kept else 0)


def _capped_line(label: str, items: list[str], sep: str = '; ', omitted: int = 0) -> str:
    """label plus as many whole items as fit in POLICY_LINE_CAP, with a (+N more) note for the rest.

    omitted counts items the caller already left out; an oversized first item is truncated to fit.
    """
    prefix = f"{label}: "
    if items and len(prefix) + len(items[0]) > POLICY_LINE_CAP:
        more = len(items) - 1 + omitted
        note = f"{sep}(+{more} more)" if more else ''
        budget = max(POLICY_LINE_CAP - len(prefix) - 3 - len(note), 0)
        return f"{prefix}{items[0][:budget]}...{note}"
    parts = _fit_with_note(items, POLICY_LINE_CAP, sep, "(+{} more)",
                           base=len(prefix), omitted=omitted)
    return prefix + sep.join(parts) if parts else ''


def _protected_item(span: dict) -> str:
    text = _span_text(span['start'], span['end'])
    if span.get('kind') == 'user_reject':
        return f"user rejected {text}"
    category = span.get('category')
    return f"keep {text} ({category})" if category else f"keep {text}"


def _member_item(member: dict) -> str:
    stage = member.get('stage')
    text = _span_text(member['start'], member['end'])
    if stage == 'fingerprint':
        pattern = member.get('pattern_id')
        label = f"fingerprint pattern #{pattern}" if pattern is not None else 'fingerprint'
        match_lo = finite_number(member.get('fingerprint_match_start'))
        match_hi = finite_number(member.get('fingerprint_match_end'))
        if match_lo is None or match_hi is None:
            return f"{label} {text}"
        return f"{label} {text} (matched {_span_text(match_lo, match_hi)})"
    item = f"{stage} {text}"
    confidence = finite_number(member.get('confidence'))
    if confidence is not None:
        item += f" conf {confidence:.2f}"
    if stage in COARSE_MEMBER_STAGES:
        precise = [edge for edge in ('start', 'end') if member.get(f'precise_{edge}')]
        item += f" precise {','.join(precise)}" if precise else ' imprecise edges'
    return item


def _edge_item(ad: dict, edge: str, min_conf: float, hard: list[dict]) -> str:
    support = edge_support(ad, edge, min_conf, hard)
    if support['source'] == 'transcript' and not support['precise']:
        # A coarse transcript edge is not a measurement; fall back to an inner measured one.
        support = edge_support(ad, edge, min_conf, [
            m for m in hard if m.get('stage') not in COARSE_MEMBER_STAGES
            or m.get(f'precise_{edge}')])
    if support['measured'] is None:
        return f"{edge} unmeasured"
    precise = ', precise' if support['precise'] else ''
    return f"{edge} {support['measured']:.1f}s ({support['source']}{precise})"

OPEN_EDGE_RELEASED_FLAG = 'INFO: Reviewer placed the open edge'
# Open edge -> (matched line, verb for finding the ad's real edge).
_OPEN_EDGE_LINES = {'start': ('closing', 'begins'), 'end': ('opening', 'finishes')}


def _open_edge_framing(ad: dict, episode_meta: dict) -> str:
    """Prompt text for a one-edge pattern match: the matched line is known, the other edge is not."""
    edge = ad.get(PATTERN_OPEN_EDGE)
    if edge not in _OPEN_EDGE_LINES:
        return ''
    line, verb = _OPEN_EDGE_LINES[edge]
    text = (
        f"Only the {line} line of a known sponsor ad was matched here, so the ad's {edge} is unknown "
        f"and the span above is just that line. Find where the ad really {verb} in the transcript "
        f"and return it as {edge}; keep the other edge unless the line runs on.\n")
    barriers = episode_meta.get('hard_barriers') or []
    if edge == 'start':
        limits = [b['end'] for b in barriers if b['end'] <= ad['start'] + EDGE_TOLERANCE]
        limit, side = max(limits, default=None), 'before'
    else:
        limits = [b['start'] for b in barriers if b['start'] >= ad['end'] - EDGE_TOLERANCE]
        limit, side = min(limits, default=None), 'past'
    if limit is not None:
        text += f"Cut or protected audio ends the search at {limit:.1f}s; the {edge} cannot go {side} it.\n"
    return text


def clear_open_edge_hold(ad: dict) -> None:
    """Drop a one-edge match's validator hold, with the flag that announced it."""
    ad.pop(PATTERN_OPEN_EDGE, None)
    ad.pop('hold_reason', None)
    ad['held_for_review'] = False
    flags = (ad.get('validation') or {}).get('flags')
    if flags:
        flags[:] = [f for f in flags if f != hold_flag(HOLD_REASON_ESTIMATED_PATTERN)]


def settle_open_edge(ad: dict) -> bool:
    """Release a reviewed one-edge match whose span reached the minimum ad length; False leaves it held."""
    if float(ad['end']) - float(ad['start']) < floor_for(ad, MIN_AD_DURATION):
        return False
    clear_open_edge_hold(ad)
    ad['was_cut'] = True
    validation = ad.setdefault('validation', {})
    validation['decision'] = Decision.ACCEPT.value
    flags = validation.setdefault('flags', [])
    flags[:] = [f for f in flags if not f.endswith(ONE_EDGE_SHORT_TAIL)]
    if OPEN_EDGE_RELEASED_FLAG not in flags:
        flags.append(OPEN_EDGE_RELEASED_FLAG)
    return True


def _format_policy_section(ad: dict, episode_meta: dict, max_shift: float) -> str:
    """Effective category actions, nearby hard protection and member provenance for one ad."""
    start, end = float(ad.get('start', 0.0)), float(ad.get('end', 0.0))
    lines = []
    actions = episode_meta.get('effective_category_actions') or {}
    lines.append(_capped_line('Effective category actions', [
        f"{category}={action}" for category, action in actions.items()], ', '))
    # Only hard protection is listed; temporary holds are unresolved evidence.
    nearby = [span for span in episode_meta.get('protected_spans') or []
              if span['end'] >= start - max_shift and span['start'] <= end + max_shift]
    nearby.sort(key=lambda span: max(0.0, start - span['end'], span['start'] - end))
    listed = sorted(nearby[:MAX_PROMPT_BARRIERS], key=lambda span: span['start'])
    lines.append(_capped_line('Protected audio (never cut, do not cross)',
                              [_protected_item(span) for span in listed],
                              omitted=len(nearby) - len(listed)))
    members = [m for m in member_spans(ad) if m.get('stage')]
    if members:
        min_conf = _meta_min_conf(episode_meta)
        lines.append(f"Evidence envelope: {_span_text(start, end)}")
        lines.extend(_capped_line('Member', [_member_item(m)])
                     for m in members[:MAX_PROMPT_MEMBERS])
        if len(members) > MAX_PROMPT_MEMBERS:
            lines.append(f"(+{len(members) - MAX_PROMPT_MEMBERS} more members)")
        hard = hard_members(ad, min_conf)
        lines.append(_capped_line('Measured edges', [
            _edge_item(ad, 'start', min_conf, hard),
            _edge_item(ad, 'end', min_conf, hard)], ', '))
    # Each line costs its length plus a newline; the note tells the model the section is partial.
    kept = _fit_with_note([line for line in lines if line], POLICY_SECTION_CAP, '\n',
                          "(+{} more lines)", base=1)
    return ''.join(line + '\n' for line in kept) + '\n' if kept else ''


class AdReviewer:
    """Reviews detector + validator output before audio cuts are applied."""

    def __init__(
        self,
        db,
        llm_client=None,
        sponsor_service=None,
        sponsor_history_provider: Callable[[str], str] | None = None,
    ):
        self.db = db
        self._llm_client_override = llm_client
        self._active_route = None
        self._audio_run = None
        self.sponsor_service = sponsor_service
        self._sponsor_history_provider = sponsor_history_provider

    def _live_route(self) -> Route | None:
        """The resolved review route, switched to failover if one triggered since."""
        return apply_failover(self._active_route) if self._active_route else None

    def _client_for(self, route: Route | None):
        """An explicit override (tests, calibration) wins; otherwise `route`'s client."""
        return client_for_route(route, override=self._llm_client_override)

    @property
    def _llm_client(self):
        return self._client_for(self._live_route())

    def review(
        self,
        accepted_ads: list[dict],
        resurrection_eligible: list[dict],
        segments: list[dict],
        episode_meta: dict,
        pass_num: int,
        pass_model: str,
        pass_provider: str | None = None,
        open_edge_ads: list[dict] | None = None,
        original_audio_path: str | None = None,
    ) -> ReviewResult:
        """Run reviewer over both pools; returns ReviewResult (post-reviewer accepted list plus audit trail).

        accepted_ads are in the cut list (the reviewer may confirm, adjust or reject); resurrection_eligible were left
        out by the validator within the resurrection band (the reviewer may resurrect). segments share the ad
        coordinate space. pass_model / pass_provider apply when review_model / review_provider is ``same_as_pass``
        (omitted callers use the global effective provider). On catastrophic failure each accepted ad gets a
        synthetic failure verdict and the per-ad failure rule.
        open_edge_ads are held one-edge pattern matches, reviewed like accepted ads but never cut here.
        original_audio_path is the retained original in the ads' coordinates; with the audio switch on it
        supplies the clips attached to each review call.
        """
        try:
            return self._review_inner(
                accepted_ads, resurrection_eligible, segments,
                episode_meta, pass_num, pass_model, pass_provider, open_edge_ads,
                original_audio_path,
            )
        except (ProviderRateLimitedError, *STOP_EXCEPTIONS):
            raise
        except Exception as e:
            logger.error(
                f"[{episode_meta.get('slug')}:{episode_meta.get('episode_id')}] "
                f"Reviewer pass {pass_num} hit catastrophic failure: {e}",
                exc_info=True,
            )
            try:
                return self._fail_all(accepted_ads, e, episode_meta, pass_num)
            except Exception as settle_error:
                logger.warning(
                    f"[{episode_meta.get('slug')}:{episode_meta.get('episode_id')}] "
                    f"Reviewer pass {pass_num} failure rule failed ({settle_error}); "
                    f"holding every unconfirmed ad"
                )
                return self._fail_all(accepted_ads, e, episode_meta, pass_num,
                                      check_support=False)

    def _fail_all(self, accepted_ads, error, episode_meta, pass_num,
                  check_support=True) -> ReviewResult:
        """Apply the per-ad failure rule to every accepted ad after a batch failure."""
        result = ReviewResult()
        for ad in accepted_ads:
            if _skips_reviewer(ad, self.db):
                result.accepted_after_review.append(ad)
                continue
            verdict = ReviewVerdict(
                pool="accepted", pass_num=pass_num, verdict="failure",
                original_start=float(ad.get("start", 0.0)),
                original_end=float(ad.get("end", 0.0)),
                reasoning=_review_failure_reason(error), success=False,
                addressing_mode=ad.get("addressing_mode"),
            )
            result.verdicts.append(verdict)
            self._settle_abstained(result, verdict, ad, episode_meta, check_support)
        return result

    def _settle_abstained(self, result, verdict, ad, episode_meta,
                          check_support=True, kept=None) -> bool:
        """Hold a failed review on unsupported bounds; True when settled here."""
        if verdict.verdict != "failure":
            return False
        if check_support and inconclusive_bounds_supported(ad, self.db):
            (result.accepted_after_review if kept is None else kept).append(ad)
            return True
        logger.info(
            f"[{episode_meta.get('slug')}:{episode_meta.get('episode_id')}] "
            f"Reviewer unavailable; bounds unsupported @ "
            f"{verdict.original_start:.1f}-{verdict.original_end:.1f}s: held"
        )
        verdict.inconclusive_hold = True
        held = dict(ad)
        mark_reviewer_hold(held, verdict, abstain_hold_reason(verdict))
        result.held_by_inconclusive.append(held)
        return True

    def _review_inner(
        self,
        accepted_ads: list[dict],
        resurrection_eligible: list[dict],
        segments: list[dict],
        episode_meta: dict,
        pass_num: int,
        pass_model: str,
        pass_provider: str | None = None,
        open_edge_ads: list[dict] | None = None,
        original_audio_path: str | None = None,
    ) -> ReviewResult:
        open_edge_ads = open_edge_ads or []
        if not accepted_ads and not resurrection_eligible and not open_edge_ads:
            return ReviewResult()

        max_shift = resolve_max_boundary_shift(self.db)
        self._active_route = self._resolve_route(pass_provider, pass_model, pass_num)
        model = self._active_route.model_id
        self._audio_run = ReviewerAudioRun(
            self.db, slug=episode_meta.get('slug'), episode_id=episode_meta.get('episode_id'),
            original_path=original_audio_path)
        review_sponsor_block, resurrect_sponsor_block = self._sponsor_blocks()
        short_asks = bool(episode_meta.get('snip_short_asks'))
        review_prompt = self._render_review_prompt(
            max_shift, review_sponsor_block, short_asks=short_asks)
        resurrect_prompt = self._render_resurrect_prompt(
            resurrect_sponsor_block, short_asks=short_asks)

        result = ReviewResult(verdicts=[])

        parallel_ads = _resolve_reviewer_parallel_ads()
        if parallel_ads > 1 and (len(accepted_ads) + len(open_edge_ads) + len(resurrection_eligible)) > 1:
            logger.info(
                f"[{episode_meta.get('slug')}:{episode_meta.get('episode_id')}] "
                f"Reviewer pass {pass_num} running "
                f"{len(accepted_ads)}+{len(open_edge_ads)}+{len(resurrection_eligible)} ads with "
                f"concurrency={parallel_ads}"
            )

        # Accepted pool first. Position-indexed merge preserves input order so
        # verdicts list and downstream pattern-correction lookups match the
        # original sequential semantics.
        transcript_units = TranscriptIndex(segments)
        min_conf = _meta_min_conf(episode_meta)
        accepted_results = self._run_review_batch(
            accepted_ads,
            pool="accepted",
            pass_num=pass_num,
            segments=segments,
            transcript_units=transcript_units,
            episode_meta=episode_meta,
            system_prompt=review_prompt,
            model=model,
            max_shift=max_shift,
            max_workers=parallel_ads,
        )
        def pools():
            yield accepted_results, result.accepted_after_review, episode_meta.get('hard_barriers') or []
            # An open edge stops at cuts already accepted, before and after their review, as at kept audio.
            open_meta = {**episode_meta, 'hard_barriers': [
                *(episode_meta.get('hard_barriers') or []),
                *({'start': ad['start'], 'end': ad['end']}
                  for ad in (*accepted_ads, *result.accepted_after_review))]}
            yield self._run_review_batch(
                open_edge_ads,
                pool="accepted",
                pass_num=pass_num,
                segments=segments,
                transcript_units=transcript_units,
                episode_meta=open_meta,
                system_prompt=review_prompt,
                model=model,
                max_shift=max_shift,
                max_workers=parallel_ads,
            ), result.open_edge_reviewed, open_meta['hard_barriers']

        for results, kept, barriers in pools():
            for verdict, updated_ad in results:
                # Skipped ads (see _skips_reviewer) keep their bounds and cut decision; no ReviewVerdict is made
                # because ad_reviewer_log and totalReviews count LLM calls. validation.user_confirmed is the audit record.
                if verdict is None:
                    kept.append(updated_ad)
                    continue
                result.verdicts.append(verdict)
                log_contradiction_event(
                    verdict, model=verdict.model_used,
                    slug=episode_meta.get('slug'),
                    episode_id=episode_meta.get('episode_id'))
                if self._settle_abstained(result, verdict, updated_ad, episode_meta, kept=kept):
                    continue
                if verdict.verdict == "reject":
                    evidence = reject_hold_evidence(updated_ad)
                    if evidence:
                        # Measured evidence outranks one model's opinion, so a
                        # human rules on it. The apply path stamps the hold.
                        verdict.reject_hold_reason = (
                            HOLD_REASON_REVIEWER_REJECT_CONFLICT)
                        verdict.reject_saw_no_text = span_lacks_words(
                            segments, updated_ad['start'], updated_ad['end'])
                        logger.warning(
                            f"[{episode_meta.get('slug')}:{episode_meta.get('episode_id')}] "
                            f"Reviewer reject held @ "
                            f"{verdict.original_start:.1f}-{verdict.original_end:.1f}s: "
                            f"span carries {evidence}"
                        )
                        held = dict(updated_ad)
                        mark_reviewer_hold(held, verdict, HOLD_REASON_REVIEWER_REJECT_CONFLICT,
                                           replace=True)
                        if verdict.reject_saw_no_text:
                            held['reviewer_saw_no_text'] = True
                        result.held_by_reject_evidence.append(held)
                        continue
                    marked = dict(updated_ad)
                    stamp_reviewer_fields(marked, verdict, replace=True)
                    marked["was_cut"] = False
                    marked["source"] = "reviewer"
                    result.rejected_by_reviewer.append(marked)
                elif verdict.boundary_conflict:
                    result.held_by_boundary_conflict.append(
                        _boundary_conflict_hold(updated_ad, verdict))
                elif is_contradiction_hold(
                        verdict.verdict, verdict.reasoning,
                        verdict.structured_is_ad):
                    held = dict(updated_ad)
                    mark_reviewer_hold(held, verdict, HOLD_REASON_REVIEWER_CONTRADICTION,
                                       replace=True)
                    held["reviewer_contradiction"] = True
                    # Preserve the reviewer's proposed trim so the review UI can offer approving the trimmed span. An
                    # adjust verdict already carries adjusted_*; a confirmed one came back unchanged, so recover bounds from
                    # the reasoning prose with one follow-up call (on failure the hold ships without bounds). The persisted
                    # marker (via _apply_reviewer_verdict_to_ad in processing.py) keeps pass-1 boundaries; mirrored here so
                    # both hold sites share one shape.
                    if verdict.verdict == "confirmed":
                        recovered = self._recover_contradiction_trim(
                            verdict,
                            ad=updated_ad,
                            segments=segments,
                            model=model,
                            pass_num=pass_num,
                            slug=episode_meta.get('slug'),
                            episode_id=episode_meta.get('episode_id'),
                            min_conf=min_conf,
                        )
                        if recovered is not None:
                            # Recovery applies the member floor; a one-tap approve must not cross untranscribed audio.
                            verdict.adjusted_start, verdict.adjusted_end = _hold_inward_limits(
                                updated_ad, *recovered, verdict.original_start,
                                verdict.original_end, transcript_units,
                                barriers,
                                episode_meta.get('audio_analysis'))
                    if (verdict.adjusted_start is not None
                            and verdict.adjusted_end is not None):
                        held["reviewer_proposed_start"] = verdict.adjusted_start
                        held["reviewer_proposed_end"] = verdict.adjusted_end
                    logger.warning(
                        f"[{episode_meta.get('slug')}:{episode_meta.get('episode_id')}] "
                        f"Reviewer contradiction hold @ "
                        f"{verdict.original_start:.1f}-{verdict.original_end:.1f}s: "
                        f"verdict={verdict.verdict} but reasoning says not an ad: "
                        f"reasoning={verdict.reasoning[:80]!r}"
                    )
                    result.held_by_contradiction.append(held)
                elif (verdict.verdict == "confirmed"
                      and pass_num == 1
                      and not verdict.proposal_clamped
                      and reasoning_affirms_ad(verdict.reasoning)
                      and _TRIM_LANGUAGE_RE.search(verdict.reasoning or "")):
                    # Affirmed ad whose prose describes a trim the boundary arithmetic missed: recover the trim and apply it
                    # as an adjust, or accept unchanged on failure. Never a hold (the reviewer says this IS an ad). Pass 1
                    # only: the pass-2 apply path coerces every adjust back to confirmed, so recovery would buy nothing.
                    recovered = self._recover_contradiction_trim(
                        verdict,
                        ad=updated_ad,
                        segments=segments,
                        model=model,
                        pass_num=pass_num,
                        slug=episode_meta.get('slug'),
                        episode_id=episode_meta.get('episode_id'),
                        min_conf=min_conf,
                    )
                    if recovered is None:
                        kept.append(updated_ad)
                    elif self._proposal_conflicts_with_protection(
                            updated_ad, recovered[0], recovered[1],
                            verdict.original_start, verdict.original_end,
                            min_conf):
                        verdict.verdict = "adjust"
                        verdict.adjusted_start, verdict.adjusted_end = recovered
                        verdict.boundary_conflict = True
                        logger.warning(
                            f"[{episode_meta.get('slug')}:{episode_meta.get('episode_id')}] "
                            f"Reviewer boundary conflict @ "
                            f"{verdict.original_start:.1f}-{verdict.original_end:.1f}s: "
                            f"recovered {recovered[0]:.1f}-{recovered[1]:.1f}s retained for review"
                        )
                        result.held_by_boundary_conflict.append(
                            _boundary_conflict_hold(updated_ad, verdict))
                    else:
                        new_start, new_end = self._clamp_proposed_bounds(
                            updated_ad, recovered[0], recovered[1],
                            verdict.original_start, verdict.original_end,
                            max_shift,
                            episode_meta.get('slug'),
                            episode_meta.get('episode_id'),
                            segments=segments, transcript_units=transcript_units,
                            hard_barriers=barriers,
                            min_conf=min_conf,
                            audio_analysis=episode_meta.get('audio_analysis'))
                        (new_start, new_end), overruled, whole_hold = _split_overruled(
                            recovered, (new_start, new_end),
                            (verdict.original_start, verdict.original_end), segments,
                            f"[{episode_meta.get('slug')}:{episode_meta.get('episode_id')}] "
                            f"@ {verdict.original_start:.1f}-{verdict.original_end:.1f}s")
                        if whole_hold:
                            verdict.verdict = "adjust"
                            verdict.adjusted_start, verdict.adjusted_end = recovered
                            verdict.boundary_conflict = verdict.overruled_trim = True
                            result.held_by_boundary_conflict.append(
                                _boundary_conflict_hold(updated_ad, verdict))
                            continue
                        verdict.overruled_spans, verdict.overruled_trim = overruled, bool(overruled)
                        if _bounds_unchanged(new_start, new_end,
                                             verdict.original_start,
                                             verdict.original_end):
                            # Clamped back to the original: an adjust stamp
                            # would misreport it as moved.
                            kept.append(updated_ad)
                            continue
                        verdict.verdict = "adjust"
                        verdict.adjusted_start = new_start
                        verdict.adjusted_end = new_end
                        # Prose-recovered bounds are never locked and skip the transcript clamp.
                        trimmed = _adjusted_ad_copy(
                            updated_ad, new_start, new_end,
                            verdict.original_start, verdict.original_end,
                            verdict.reasoning, verdict.confidence,
                            verdict.model_used)
                        kept.append(trimmed)
                        logger.info(
                            f"[{episode_meta.get('slug')}:"
                            f"{episode_meta.get('episode_id')}] Affirmed "
                            f"confirm routed to trim recovery @ "
                            f"{verdict.original_start:.1f}-"
                            f"{verdict.original_end:.1f}s -> "
                            f"{new_start:.1f}-{new_end:.1f}s (applied as adjust)"
                        )
                else:
                    kept.append(updated_ad)

        resurrection_results = self._run_review_batch(
            resurrection_eligible,
            pool="resurrection",
            pass_num=pass_num,
            segments=segments,
            transcript_units=transcript_units,
            episode_meta=episode_meta,
            system_prompt=resurrect_prompt,
            model=model,
            max_shift=max_shift,
            max_workers=parallel_ads,
        )
        for verdict, updated_ad in resurrection_results:
            result.verdicts.append(verdict)
            if verdict.boundary_conflict:
                result.held_by_boundary_conflict.append(
                    _boundary_conflict_hold(updated_ad, verdict))
            elif verdict.verdict == "resurrect":
                marked = dict(updated_ad)
                marked["was_cut"] = True
                marked["reviewer_verdict"] = "resurrect"
                marked["reviewer_reasoning"] = verdict.reasoning
                marked["reviewer_confidence"] = verdict.confidence
                marked["reviewer_model"] = verdict.model_used
                marked["source"] = "reviewer"
                result.resurrected.append(marked)
                result.accepted_after_review.append(marked)

        self._flush_log(result.verdicts, episode_meta)
        self._audio_run.log_summary()
        return result

    def _run_review_batch(self, ads, *, pool, pass_num, segments,
                          episode_meta, system_prompt, model, max_shift,
                          max_workers, transcript_units=None):
        """Run _review_single across a list of ads, sequential or via thread
        pool depending on max_workers. Returns (verdict, updated_ad) pairs
        in input order regardless of completion order."""
        if not ads:
            return []

        def _run_one(idx):
            if pool == "accepted" and _skips_reviewer(ads[idx], self.db):
                return None, ads[idx]
            verdict, updated = self._review_single(
                ad=ads[idx],
                pool=pool,
                pass_num=pass_num,
                segments=segments,
                episode_meta=episode_meta,
                system_prompt=system_prompt,
                model=model,
                max_shift=max_shift,
                transcript_units=transcript_units,
            )
            verdict.addressing_mode = ads[idx].get("addressing_mode")
            return verdict, updated

        if max_workers <= 1 or len(ads) == 1:
            return [_run_one(i) for i in range(len(ads))]

        ordered = [None] * len(ads)
        with ThreadPoolExecutor(max_workers=max_workers,
                                thread_name_prefix='reviewer') as executor:
            futures = {executor.submit(run_in_worker_thread(_run_one), i): i
                       for i in range(len(ads))}
            for fut in as_completed(futures):
                idx = futures[fut]
                try:
                    ordered[idx] = fut.result()
                except STOP_EXCEPTIONS:
                    for pending in futures:
                        pending.cancel()
                    raise
        return ordered

    def _review_single(self, *, ad: dict, model: str, **kwargs) -> tuple[ReviewVerdict, dict]:
        """Review one ad, with audio clips attached when the run allows them.

        Always returns (verdict, ad); the verdict carries the audioReview outcome for the marker.
        """
        run = self._audio_run or ReviewerAudioRun.off()
        start, end = float(ad.get("start", 0.0)), float(ad.get("end", 0.0))
        live = live_route_from(self._live_route(), model)
        attempt = run.begin(live.route, live.provider, live.model, start, end)
        try:
            verdict, updated = self._judge_single(
                ad=ad, model=model, audio=attempt, live=live, **kwargs)
        finally:
            attempt.close()
        attempt.succeed()
        if attempt.reason == REASON_REJECTED:
            run.mark_rejected(live.route, live.provider, live.model, attempt.error)
        run.log_call(attempt, start, end)
        verdict.audio_review = attempt.marker_value()
        return verdict, updated

    def _dispatch_review(self, call, user_prompt, audio, slug, episode_id):
        """The review LLM call. With clips attached, any audio failure repeats the same review text only."""
        if not audio.attached:
            return call_llm_for_window(prompt=user_prompt, **call)
        reason, message = None, None
        try:
            response, error = call_llm_for_window(
                prompt=f"{user_prompt}\n\n{audio_prompt_note(audio.clips)}", audio=audio.clips, **call)
        except (ProviderRateLimitedError, *STOP_EXCEPTIONS):
            raise
        except Exception as e:
            response, error = None, e
        if response is not None:
            text = self._extract_response_text(response)
            if extract_json_ads_array(text, slug=slug, episode_id=episode_id)[0] is not None:
                return response, None
            reason = REASON_UNPARSEABLE
        elif isinstance(error, ProviderRateLimitedError):
            return response, error
        else:
            reason = REASON_REJECTED if is_audio_rejection(error) else REASON_PROVIDER_ERROR
            message = redact_error(error, 300)
        audio.fail(reason, message)
        return call_llm_for_window(prompt=user_prompt, **call)

    def _judge_single(
        self,
        *,
        ad: dict,
        pool: str,
        pass_num: int,
        segments: list[dict],
        episode_meta: dict,
        system_prompt: str,
        model: str,
        max_shift: int,
        audio: AudioAttempt,
        live,
        transcript_units=None,
    ) -> tuple[ReviewVerdict, dict]:
        """Review one ad. Always returns (verdict, ad). On failure or
        unparseable response, verdict.verdict is 'failure' and ad is the input
        unmodified."""
        original_start = float(ad.get("start", 0.0))
        original_end = float(ad.get("end", 0.0))

        user_prompt = self._build_user_prompt(
            ad=ad,
            segments=segments,
            episode_meta=episode_meta,
            pool=pool,
            max_shift=max_shift,
            transcript_units=transcript_units,
        )
        slug = episode_meta.get("slug")
        episode_id = episode_meta.get("episode_id")
        window_label = f"reviewer-pass{pass_num}-{pool}"

        pass_name = PASS_REVIEWER_1 if pass_num == 1 else PASS_REVIEWER_2
        provider, credential_slot, model = live.provider, live.credential_slot, live.model
        max_tokens, temperature, reasoning = resolve_stage_tunables(
            'reviewer', provider=provider, model=model)
        t0 = time.monotonic()
        call = dict(
            llm_client=self._client_for(live.route),
            model=model,
            system_prompt=system_prompt,
            llm_timeout=live.timeout,
            max_retries=live.max_retries,
            max_tokens=max_tokens,
            temperature=temperature,
            reasoning_effort=reasoning,
            slug=slug,
            episode_id=episode_id,
            window_label=window_label,
            pass_name=pass_name,
            phase_key='review',
            provider=provider,
            credential_slot=credential_slot,
            stage_tunable_prefix='reviewer',
            response_format=schema_format_for(
                model, 'ad_review', AD_REVIEW_JSON_SCHEMA,
                'Review verdicts for the candidate ad.', provider=provider),
        )
        response, error = self._dispatch_review(call, user_prompt, audio, slug, episode_id)
        latency_ms = int((time.monotonic() - t0) * 1000)

        if response is None:
            if isinstance(error, ProviderRateLimitedError):
                # A held 429 must defer the episode, not skip the review.
                raise error
            logger.warning(
                f"[{slug}:{episode_id}] Reviewer {window_label} "
                f"@ {original_start:.1f}s failed: {error}. Original "
                f"bounds retained."
            )
            return (
                ReviewVerdict(
                    pool=pool, pass_num=pass_num, verdict="failure",
                    original_start=original_start, original_end=original_end,
                    reasoning=_review_failure_reason(error),
                    model_used=model, latency_ms=latency_ms, success=False,
                ),
                ad,
            )

        text = self._extract_response_text(response)
        ads_returned, _method = extract_json_ads_array(
            text, slug=slug, episode_id=episode_id
        )
        if ads_returned is None:
            logger.warning(
                f"[{slug}:{episode_id}] Reviewer {window_label} "
                f"@ {original_start:.1f}s returned unparseable response "
                f"(text head: {text[:200]!r}). Original bounds retained."
            )
            return (
                ReviewVerdict(
                    pool=pool, pass_num=pass_num, verdict="failure",
                    original_start=original_start, original_end=original_end,
                    reasoning="Unparseable LLM response",
                    model_used=model, latency_ms=latency_ms, success=False,
                ),
                ad,
            )

        # Empty array carries the rejection signal in both pools: the LLM
        # decided this segment is not (or no longer) an ad to cut.
        if not ads_returned:
            verdict = "reject"
            return (
                ReviewVerdict(
                    pool=pool, pass_num=pass_num, verdict=verdict,
                    original_start=original_start, original_end=original_end,
                    reasoning=None, confidence=None,
                    model_used=model, latency_ms=latency_ms, success=True,
                ),
                ad,
            )

        # One or more elements: take the first. Multi-element responses are
        # not expected (one ad in, one ad out) but are handled defensively.
        kept = ads_returned[0]
        if not isinstance(kept, dict):
            logger.warning(
                f"[{slug}:{episode_id}] Reviewer {window_label} returned "
                f"non-object array element. Original bounds retained."
            )
            return (
                ReviewVerdict(
                    pool=pool, pass_num=pass_num, verdict="failure",
                    original_start=original_start, original_end=original_end,
                    reasoning="Array element is not an object",
                    model_used=model, latency_ms=latency_ms, success=False,
                ),
                ad,
            )

        raw_is_ad = kept.get("is_ad")
        structured_is_ad = raw_is_ad if isinstance(raw_is_ad, bool) else None
        if structured_is_ad is False:
            # Structured whole-span rejection wins over any returned bounds.
            return (
                ReviewVerdict(
                    pool=pool, pass_num=pass_num, verdict="reject",
                    original_start=original_start, original_end=original_end,
                    reasoning=kept.get("reason"), confidence=None,
                    model_used=model, latency_ms=latency_ms, success=True,
                    structured_is_ad=False,
                ),
                ad,
            )

        # Schema asks for start/end; fall back to corrected_/adjusted_ only when
        # the model omits them (some responses carry the correction there).
        start_keys = ("start", "corrected_start", "adjusted_start")
        end_keys = ("end", "corrected_end", "adjusted_end")
        new_start = _first_num(kept, start_keys, original_start)
        new_end = _first_num(kept, end_keys, original_end)
        reason = kept.get("reason")
        try:
            confidence = float(kept["confidence"]) if "confidence" in kept else None
        except (TypeError, ValueError):
            confidence = None

        min_conf = _meta_min_conf(episode_meta)
        members = (hard_member_spans(ad, original_start, original_end, min_conf)
                   if ad.get('merged_distinct_ads') else None)
        boundary_conflict = self._proposal_conflicts_with_protection(
            ad, new_start, new_end, original_start, original_end, min_conf,
            members=members)

        clamped_start, clamped_end = self._clamp_proposed_bounds(
            ad, new_start, new_end, original_start, original_end,
            max_shift, slug, episode_id, segments=segments,
            transcript_units=transcript_units,
            hard_barriers=episode_meta.get('hard_barriers'), min_conf=min_conf,
            members=members, audio_analysis=episode_meta.get('audio_analysis'),
            cue_min_confidence=(MIN_CUE_CONFIDENCE_FOR_SNAP if episode_meta.get('cue_min_confidence') is None
                                else episode_meta['cue_min_confidence']))

        proposal_clamped = _clamp_overrode(
            new_start, new_end, original_start, original_end,
            clamped_start, clamped_end)

        overruled, whole_hold = (), False
        if pool == "accepted" and not boundary_conflict:
            (clamped_start, clamped_end), overruled, whole_hold = _split_overruled(
                (new_start, new_end), (clamped_start, clamped_end), (original_start, original_end),
                segments, f"[{slug}:{episode_id}] @ {original_start:.1f}-{original_end:.1f}s")
            boundary_conflict = whole_hold

        # Verdict is derived from the boundary delta, not from the LLM.
        delta_start = clamped_start - original_start
        delta_end = clamped_end - original_end
        unchanged = _bounds_unchanged(
            clamped_start, clamped_end, original_start, original_end)
        # Log every non-zero LLM-proposed shift, even when rounded to
        # confirmed, so we can see the distribution of adjustments the model
        # is making vs the tolerance floor.
        if delta_start != 0 or delta_end != 0:
            disposition = "rounded to confirmed" if unchanged else "applied as adjust"
            logger.info(
                f"[{slug}:{episode_id}] Reviewer @ {original_start:.1f}-"
                f"{original_end:.1f}s proposed delta start={delta_start:+.2f}s "
                f"end={delta_end:+.2f}s ({disposition})"
            )
        if pool == "resurrection":
            verdict = "resurrect"
        elif unchanged:
            verdict = "confirmed"
        else:
            verdict = "adjust"

        if boundary_conflict:
            logger.warning(
                f"[{slug}:{episode_id}] Reviewer boundary conflict @ "
                f"{original_start:.1f}-{original_end:.1f}s: proposed "
                f"{new_start:.1f}-{new_end:.1f}s retained for review"
            )
            return (
                ReviewVerdict(
                    pool=pool, pass_num=pass_num, verdict="adjust",
                    original_start=original_start, original_end=original_end,
                    adjusted_start=new_start, adjusted_end=new_end,
                    reasoning=reason, confidence=confidence,
                    model_used=model, latency_ms=latency_ms, success=True,
                    structured_is_ad=structured_is_ad,
                    boundary_conflict=True,
                    overruled_trim=whole_hold,
                ),
                ad,
            )

        if verdict == "adjust":
            _warn_prose_boundary_mismatch(
                reason, new_start, new_end,
                original_start=original_start, original_end=original_end,
                slug=slug, episode_id=episode_id,
            )
            locked_edges = tuple(
                edge for edge, keys, proposed, clamped in (
                    ("start", start_keys, new_start, clamped_start),
                    ("end", end_keys, new_end, clamped_end))
                if _first_num(kept, keys, None) is not None
                and _edge_matches(clamped, proposed))
            updated = _adjusted_ad_copy(
                ad, clamped_start, clamped_end, original_start, original_end,
                reason, confidence, model, locked_edges)
            return (
                ReviewVerdict(
                    pool=pool, pass_num=pass_num, verdict="adjust",
                    original_start=original_start, original_end=original_end,
                    adjusted_start=clamped_start, adjusted_end=clamped_end,
                    reasoning=reason, confidence=confidence,
                    model_used=model, latency_ms=latency_ms, success=True,
                    structured_is_ad=structured_is_ad,
                    locked_edges=locked_edges,
                    overruled_spans=overruled,
                    overruled_trim=bool(overruled),
                ),
                updated,
            )

        return (
            ReviewVerdict(
                pool=pool, pass_num=pass_num, verdict=verdict,
                original_start=original_start, original_end=original_end,
                reasoning=reason, confidence=confidence,
                model_used=model, latency_ms=latency_ms, success=True,
                structured_is_ad=structured_is_ad,
                proposal_clamped=proposal_clamped,
            ),
            ad,
        )

    def _clamp_proposed_bounds(self, ad, new_start, new_end,
                               original_start, original_end, max_shift,
                               slug, episode_id, segments=None, transcript_units=None,
                               hard_barriers=None, min_conf=MIN_CUT_CONFIDENCE,
                               members=None, audio_analysis=None,
                               cue_min_confidence=MIN_CUE_CONFIDENCE_FOR_SNAP):
        """Clamp reviewer-proposed bounds: inverted-bounds fallback, per-edge
        shift cap, merged-span floor, final validity fallback. Single seam for
        every path that turns reviewer prose or deltas into marker bounds."""
        if new_end <= new_start:
            logger.warning(
                f"[{slug}:{episode_id}] Reviewer proposed inverted boundaries "
                f"({new_start:.1f}s >= {new_end:.1f}s) @ original "
                f"{original_start:.1f}-{original_end:.1f}s. Keeping original."
            )
            new_start, new_end = original_start, original_end

        clamped_start = self._clamp_to_cap(new_start, original_start, max_shift)
        clamped_end = self._clamp_to_cap(new_end, original_end, max_shift)
        if clamped_start != new_start or clamped_end != new_end:
            logger.info(
                f"[{slug}:{episode_id}] Reviewer adjust clamped from "
                f"{new_start:.1f}-{new_end:.1f} to "
                f"{clamped_start:.1f}-{clamped_end:.1f} (cap {max_shift}s)"
            )

        # A merged ad's [start, end] is the union of independent sub-ads. The reviewer must not pull a boundary
        # inward past a transcript-anchored member (it would drop a confirmed sub-ad), but differential/VAD members
        # carry alignment padding whose trimming is its job. Markers persisted before member tracking carry the flag
        # without the protected keys and keep the old blanket expand-only rule.
        if ad.get('merged_distinct_ads'):
            floor_start, floor_end = _measured_member_floor(
                ad, clamped_start, clamped_end, original_start, original_end, min_conf,
                members=members)
            if floor_start != clamped_start or floor_end != clamped_end:
                logger.info(
                    f"[{slug}:{episode_id}] Reviewer inward shrink clamped "
                    f"to protected members on merged ad @ "
                    f"{original_start:.1f}-{original_end:.1f}s: "
                    f"{clamped_start:.1f}-{clamped_end:.1f} -> "
                    f"{floor_start:.1f}-{floor_end:.1f}"
                )
            clamped_start, clamped_end = floor_start, floor_end

        # No edge moves inward across untranscribed audio or past a labelled boundary cue it
        # was snapped to; it stops at a hard barrier or a show cue before either.
        non_ad = _non_ad_spans(audio_analysis)
        barriers = _hold_barriers(hard_barriers or [], ad, non_ad)
        index = transcript_units or TranscriptIndex(segments)
        proposed = (clamped_start, clamped_end)
        clamped_start, clamped_end = _hold_inward_edges(
            clamped_start, clamped_end,
            *_untranscribed_limits(index, original_start, original_end, ad, non_ad), barriers)
        gap_start, gap_end = clamped_start, clamped_end
        clamped_start, clamped_end = _hold_inward_edges(
            clamped_start, clamped_end,
            *_cue_snap_limits(ad, original_start, original_end, audio_analysis),
            barriers)
        start_held_by = ('boundary cue' if clamped_start != gap_start
                         else 'untranscribed audio' if gap_start != proposed[0] else None)
        end_held_by = ('boundary cue' if clamped_end != gap_end
                       else 'untranscribed audio' if gap_end != proposed[1] else None)
        held_logged = not (start_held_by or end_held_by)

        # Probes and independent spans hold the floor; unsupported edges stop at the straddling word.
        core_start, core_end = dai_core_bounds(ad)
        if core_start is not None:
            floor_start = min(clamped_start, core_start)
            floor_end = max(clamped_end, core_end)
            # Only the probe windows of a region are measured, so an edge on a
            # transcript pause may cross the rest, stopping at independent evidence.
            independent = reviewer_independent_spans(ad, min_conf)
            cap_start = cap_end = None
            resume_capped = False
            if _edge_transcript_supported(index, 'start', clamped_start,
                                          original_start, ad):
                floor_start = _supported_edge_floor(
                    ad, independent, 'start', clamped_start, original_start, original_end)
            else:
                cap_start = _speech_capped_floor(
                    index, independent, 'start', clamped_start, floor_start)
                floor_start = floor_start if cap_start is None else cap_start
            if _edge_transcript_supported(index, 'end', clamped_end,
                                          original_end, ad):
                floor_end = _supported_edge_floor(
                    ad, independent, 'end', clamped_end, original_start, original_end)
            else:
                cap_end = _speech_capped_floor(
                    index, independent, 'end', clamped_end, floor_end)
                floor_end = floor_end if cap_end is None else cap_end
                slot_end = self._slot_resume_end(
                    ad, index, segments, min_conf, proposed[1], original_end,
                    clamped_start, original_start, members, audio_analysis, cue_min_confidence)
                if slot_end is not None and slot_end < floor_end:
                    floor_end, resume_capped = slot_end, True
            if ((floor_start, floor_end) != (clamped_start, clamped_end)
                    or floor_start > core_start or floor_end < core_end):
                start_source = ('spoken word cap' if cap_start is not None
                                else start_held_by
                                if start_held_by and floor_start == clamped_start
                                else _floor_source(floor_start, clamped_start, core_start))
                end_source = ('resumed speech' if resume_capped
                              else 'spoken word cap' if cap_end is not None
                              else end_held_by
                              if end_held_by and floor_end == clamped_end
                              else _floor_source(floor_end, clamped_end, core_end))
                logger.info(
                    f"[{slug}:{episode_id}] Reviewer trim vs DAI core "
                    f"{core_start:.1f}-{core_end:.1f}s: "
                    f"{proposed[0]:.1f}-{proposed[1]:.1f} -> "
                    f"{floor_start:.1f}-{floor_end:.1f} "
                    f"(start floored by {start_source}, end floored by {end_source})"
                )
                held_logged = True
            clamped_start, clamped_end = floor_start, floor_end
        if not held_logged:
            reasons = ' and '.join(dict.fromkeys(r for r in (start_held_by, end_held_by) if r))
            logger.info(
                f"[{slug}:{episode_id}] Reviewer trim stopped at {reasons}: "
                f"{proposed[0]:.1f}-{proposed[1]:.1f} -> {clamped_start:.1f}-{clamped_end:.1f}")

        # A widened edge never enters kept audio beyond the original span.
        for barrier in hard_barriers or []:
            if barrier['start'] < original_start and barrier['end'] > clamped_start:
                clamped_start = max(clamped_start, min(barrier['end'], original_start))
            if barrier['end'] > original_end and barrier['start'] < clamped_end:
                clamped_end = min(clamped_end, max(barrier['start'], original_end))

        # Absorbed silence stays with the cut: no edge moves inward across an edge-touching span,
        # but the floor stops at a hard barrier or show cue between the proposal and the span edge.
        clamped_start, clamped_end = _hold_inward_edges(
            clamped_start, clamped_end,
            *_silence_limits(ad, original_start, original_end), barriers)

        if clamped_end <= clamped_start:
            clamped_start, clamped_end = original_start, original_end
        return clamped_start, clamped_end

    @staticmethod
    def _slot_resume_end(ad, index, segments, min_conf, proposed_end, original_end,
                         start, original_start, members, audio_analysis, cue_min_confidence):
        """Where the shared slot rule ends an inward end proposal over an inserted slot, or None."""
        if (segments is None or proposed_end >= original_end - EDGE_TOLERANCE
                or precise_edge(ad, 'end') or (ad.get('validation') or {}).get('user_confirmed')):
            return None
        resume = dai_slot_resume(ad, index, segments, min_conf, _audio_cues(audio_analysis),
                                 cue_min_confidence)
        if resume is None or proposed_end > resume.speech + EDGE_TOLERANCE:
            return None
        # Never end before a protected member, whatever the rule returns.
        return _measured_member_floor(
            ad, start, resume.end, original_start, original_end, min_conf, members=members)[1]

    @staticmethod
    def _proposal_conflicts_with_protection(ad, start, end,
                                             original_start, original_end,
                                             min_conf=MIN_CUT_CONFIDENCE, members=None):
        """Return whether an inward proposal crosses measured member evidence."""
        if end <= start or not ad.get('merged_distinct_ads'):
            return False
        if members is None:
            members = hard_member_spans(ad, original_start, original_end, min_conf)
        return any(_member_conflict(m, start, end) for m in members)

    def _recover_contradiction_trim(
        self,
        verdict: "ReviewVerdict",
        *,
        ad: dict,
        segments: list[dict],
        model: str,
        pass_num: int,
        slug: str | None,
        episode_id: str | None,
        min_conf: float = MIN_CUT_CONFIDENCE,
    ) -> tuple[float, float] | None:
        """Recover machine-readable trim bounds from a prose-only trim.

        Fired only on a contradiction hold whose verdict derived as 'confirmed': the model returned the span unchanged
        while its reasoning described a trim in prose, so the hold carried no bounds the UI could one-tap approve. One
        small follow-up call through the shared call_llm seam turns the reasoning into {"ad_start": float, "ad_end":
        float}. Returns (start, end) strictly inside the original span, or None on failure; only a provider rate-limit
        hold propagates. The contradiction-hold caller only enriches the held marker (the ad stays held); the
        affirmed-confirm caller applies the result as an adjust.
        """
        # Merged spans: recovery may trim differential/VAD padding but must
        # not sever a transcript-anchored member. Legacy markers without
        # member tracking keep the old skip.
        if ad.get('merged_distinct_ads') and 'merged_protected_start' not in ad:
            logger.info(
                f"[{slug}:{episode_id}] Trim recovery skipped on legacy "
                f"merged ad @ {verdict.original_start:.1f}-"
                f"{verdict.original_end:.1f}s (no member tracking)"
            )
            return None
        reasoning = verdict.reasoning or ""
        if not _TRIM_LANGUAGE_RE.search(reasoning):
            return None
        o_start, o_end = verdict.original_start, verdict.original_end
        user_prompt = (
            f"Original candidate span: {o_start:.2f}s - {o_end:.2f}s\n"
            f"Reviewer reasoning:\n{reasoning}\n"
        )
        pass_name = PASS_REVIEWER_1 if pass_num == 1 else PASS_REVIEWER_2
        call_label = f"reviewer-pass{pass_num}-trim-recovery"
        live = live_route_from(self._live_route(), model)
        provider, credential_slot, model = live.provider, live.credential_slot, live.model
        try:
            response, error = call_llm(
                llm_client=self._client_for(live.route),
                model=model,
                system_prompt=_TRIM_RECOVERY_SYSTEM_PROMPT,
                prompt=user_prompt,
                llm_timeout=live.timeout,
                max_retries=0,
                max_tokens=300,
                slug=slug,
                episode_id=episode_id,
                call_label=call_label,
                pass_name=pass_name,
                phase_key='review',
                provider=provider,
                credential_slot=credential_slot,
                response_format=schema_format_for(
                    model, 'trim_recovery', TRIM_RECOVERY_JSON_SCHEMA,
                    'Ad sub-span inside the original candidate.', provider=provider),
            )
        except STOP_EXCEPTIONS:
            raise
        except Exception as e:
            # call_llm never raises by contract; belt-and-braces so a bug
            # there can never break the hold path.
            logger.warning(f"[{slug}:{episode_id}] {call_label} raised: {e}")
            return None
        if response is None:
            # A rate-limit hold is queue-wide state, not a degraded review.
            if isinstance(error, ProviderRateLimitedError):
                raise error
            logger.warning(
                f"[{slug}:{episode_id}] {call_label} failed: {error}. "
                f"Holding without proposed bounds."
            )
            return None
        obj, _method = extract_json_object(
            self._extract_response_text(response),
            slug=slug, episode_id=episode_id,
        )
        if not obj:
            # Explicit null (no sub-span identified) or unparseable response.
            return None
        start = _first_num(obj, ("ad_start",), math.nan)
        end = _first_num(obj, ("ad_end",), math.nan)
        if math.isnan(start) or math.isnan(end):
            return None
        if (start < o_start - _TRIM_RANGE_EPSILON_S
                or end > o_end + _TRIM_RANGE_EPSILON_S):
            logger.warning(
                f"[{slug}:{episode_id}] {call_label} out of range: "
                f"{start:.1f}-{end:.1f}s vs span {o_start:.1f}-{o_end:.1f}s. "
                f"Rejecting."
            )
            return None
        start = max(start, o_start)
        end = min(end, o_end)
        if end <= start:
            return None
        protection_conflict = self._proposal_conflicts_with_protection(
            ad, start, end, o_start, o_end, min_conf)
        if not protection_conflict:
            core_start, core_end = dai_core_bounds(ad)
            if core_start is not None:
                start = min(start, core_start)
                end = max(end, core_end)
        if (start - o_start) + (o_end - end) <= _CONFIRMED_BOUNDARY_TOLERANCE_S:
            return None
        trim_floor = floor_for(ad, MIN_AD_DURATION_FOR_REMOVAL)
        if end - start < trim_floor and not protection_conflict:
            logger.info(
                f"[{slug}:{episode_id}] {call_label} recovered trim "
                f"{start:.1f}-{end:.1f}s is {end - start:.1f}s, under the "
                f"{trim_floor:.0f}s floor for span "
                f"{o_start:.1f}-{o_end:.1f}s. Holding without bounds."
            )
            return None
        if not protection_conflict and ad.get('merged_distinct_ads'):
            # Same floor the boundary clamp applies.
            start, end = _measured_member_floor(ad, start, end, o_start, o_end, min_conf)
        logger.info(
            f"[{slug}:{episode_id}] {call_label} recovered proposed trim "
            f"{start:.1f}-{end:.1f}s from span {o_start:.1f}-{o_end:.1f}s"
        )
        return start, end

    @staticmethod
    def _clamp_to_cap(proposed: float, original: float, cap: int) -> float:
        delta = proposed - original
        if delta > cap:
            return original + cap
        if delta < -cap:
            return original - cap
        return proposed

    def _build_user_prompt(
        self,
        *,
        ad: dict,
        segments: list[dict],
        episode_meta: dict,
        pool: str,
        max_shift: int = 60,
        transcript_units=None,
    ) -> str:
        """Build the per-ad user prompt.

        Mirrors detection's minimal-prose shape (Podcast / Episode / description / Transcript) so the LLM
        emits a JSON array of ad segments rather than its own analysis schema. The candidate ad is called out
        inline in the transcript with brackets, as detection presents segments.
        """
        start = float(ad.get("start", 0.0))
        end = float(ad.get("end", 0.0))
        context_start = max(0.0, start - 60.0)
        context_end = end + 60.0
        context_segments = timed_line_segments([
            seg for seg in segments
            if seg['end'] >= context_start and seg['start'] <= context_end
        ])
        # Per-segment timestamps everywhere, context included (#695): the
        # system prompt's examples read trim boundaries out of context lines.
        # Same word-level gaps the clamp enforces.
        gaps = (transcript_units or TranscriptIndex(segments)).gaps
        before_text = _timestamped_with_gaps(context_segments, gaps, context_start, start)
        ad_text = _timestamped_with_gaps(context_segments, gaps, start, end, closed=True)
        if not ad_text:
            fallback = ad.get("end_text", "") or ""
            ad_text = f"[{start:.1f}-{end:.1f}] {fallback}" if fallback else ""
        after_text = _timestamped_with_gaps(context_segments, gaps, end, context_end)
        start_words = get_timestamped_words_for_range(
            segments, max(0.0, start - max_shift), start + max_shift)
        end_words = get_timestamped_words_for_range(
            segments, max(0.0, end - max_shift), end + max_shift)
        word_context = ''
        if start_words or end_words:
            word_context = (
                'Boundary word timing, use these timestamps (in seconds) for corrections:\n'
                f'Start edge:\n{start_words}\n'
                f'End edge:\n{end_words}\n'
            )

        podcast_name = episode_meta.get("podcast_name", "Unknown")
        episode_title = episode_meta.get("episode_title", "Unknown")
        episode_description = scrub_description(episode_meta.get("episode_description", ""), max_length=4000)
        podcast_description = scrub_description(episode_meta.get("podcast_description", ""), max_length=800)

        if self._sponsor_history_provider:
            try:
                history = self._sponsor_history_provider(episode_meta.get("slug"))
                if history:
                    podcast_description = (
                        podcast_description + "\n" + history
                        if podcast_description else history
                    )
            except Exception as e:
                logger.warning(f"sponsor history provider failed: {e}")

        notes_block = format_detection_notes_block(episode_meta.get("detection_notes"))
        description_section = notes_block
        if podcast_description or episode_description:
            description_section = (
                f"Podcast description: {podcast_description}\n"
                f"{notes_block}"
                f"Episode description: {episode_description}\n"
            )

        if pool == "resurrection":
            framing = (
                f"This segment was rejected for low confidence by the validator. "
                f"Decide whether it should be cut after all.\n"
                f"Original boundaries: {start:.2f}s - {end:.2f}s.\n"
            )
        else:
            framing = (
                f"This is the candidate ad to review.\n"
                f"Original boundaries: {start:.2f}s - {end:.2f}s.\n"
            )
        framing += _open_edge_framing(ad, episode_meta)

        cue_section = _format_cue_section(
            audio_analysis=episode_meta.get('audio_analysis'),
            ad_start=start,
            ad_end=end,
            cue_pair=ad.get('cue_pair'),
            cue_snap=ad.get('cue_snap'),
            silence_snap=ad.get('silence_snap'),
            bucket_radius=float(max_shift),
        )

        policy_section = _format_policy_section(ad, episode_meta, max_shift)

        return (
            f"Podcast: {podcast_name}\n"
            f"Episode: {episode_title}\n"
            f"{description_section}\n"
            f"{framing}\n"
            f"{cue_section}"
            f"{policy_section}"
            "Transcript (60s before, the candidate ad, 60s after; all lines "
            "carry [{start}-{end}] timestamp, in seconds):\n"
            f"{before_text}\n"
            f">>> CANDIDATE AD START [{start:.1f}s] >>>\n"
            f"{ad_text}\n"
            f"<<< CANDIDATE AD END [{end:.1f}s] <<<\n"
            f"{after_text}\n"
            f"{word_context}"
        )

    def _render_review_prompt(self, max_shift: int, sponsor_block: str,
                              short_asks: bool = False) -> str:
        prompt = self._read_setting("review_prompt") or DEFAULT_REVIEW_PROMPT
        prompt = strip_comments_from_prompt(prompt)
        rendered = render_prompt(
            prompt,
            sponsor_database=sponsor_block,
            max_boundary_shift_seconds=str(max_shift),
        )
        if "{max_boundary_shift_seconds}" not in prompt:
            rendered = (
                f"{rendered}\n\nBoundary cap: any start or "
                f"end must be within {max_shift} seconds of the "
                f"original detected boundaries."
            )
        if short_asks:
            rendered = f"{rendered}\n\n{SHORT_ASKS_REVIEW_SECTION}"
        return self._apply_pass_override(rendered, "review_prompt_override")

    def _render_resurrect_prompt(self, sponsor_block: str, short_asks: bool = False) -> str:
        prompt = self._read_setting("resurrect_prompt") or DEFAULT_RESURRECT_PROMPT
        prompt = strip_comments_from_prompt(prompt)
        rendered = render_prompt(prompt, sponsor_database=sponsor_block)
        if short_asks:
            rendered = f"{rendered}\n\n{SHORT_ASKS_REVIEW_SECTION}"
        return self._apply_pass_override(rendered, "resurrect_prompt_override")

    def _apply_pass_override(self, rendered: str, setting_key: str) -> str:
        """Append the user's per-pass override (empty by default -> no change)."""
        override = strip_comments_from_prompt(self._read_setting(setting_key))
        return apply_override(rendered, override)

    def _sponsor_list_or_empty(self) -> str:
        if not self.sponsor_service:
            return ""
        try:
            return self.sponsor_service.get_claude_sponsor_list() or ""
        except Exception as e:
            logger.warning(f"reviewer sponsor list lookup failed: {e}")
            return ""

    def _sponsor_blocks(self) -> tuple[str, str]:
        """(review_block, resurrect_block), fetching the sponsor list at
        most once. A prompt whose toggle is off gets an empty block."""
        review_on = seed_sponsors_enabled(self.db, 'seed_sponsors_reviewer', logger)
        resurrect_on = seed_sponsors_enabled(self.db, 'seed_sponsors_resurrect', logger)
        sponsor_list = (self._sponsor_list_or_empty()
                        if (review_on or resurrect_on) else "")
        block = format_sponsor_block(sponsor_list)
        return (block if review_on else "", block if resurrect_on else "")

    def _read_setting(self, key: str) -> str | None:
        try:
            return self.db.get_setting(key)
        except Exception:
            return None

    def _resolve_route(self, pass_provider: str | None, pass_model: str,
                       pass_num: int = 1):
        """Review route from the frozen run snapshot: an explicit slot uses the resolved review route as
        frozen (a mid-run change cannot re-route); same_as_pass inherits the invoking pass's full route
        (pass 1 detection, pass 2 verification). Outside a run, falls back to a live resolve_route.
        """
        review_entry = route_for_phase('review', apply_live_failover=False)
        gate = review_entry.get('gate') if review_entry else None
        if gate is not None:
            review_provider_setting = gate.get('review_provider') or SAME_AS_PASS
            if review_provider_setting != SAME_AS_PASS:
                slot = review_entry.get('credential_slot', SLOT_PRIMARY)
                return Route(
                    phase='review', provider_key=review_entry['provider_key'],
                    model_id=review_entry['configured_model'],
                    base_url=review_entry.get('base_url'),
                    slot=slot, credential_slot=slot,
                    account_id=review_entry.get('account_id'))
            invoking_phase = 'verification' if pass_num == 2 else 'detection'
            pass_entry = route_for_phase(invoking_phase, apply_live_failover=False) or {}
            if pass_entry:
                pass_provider = pass_entry['provider_key']
                pass_model = pass_entry['configured_model']
            pass_base_url = None
            pass_credential_slot = None
            if pass_entry.get('provider_key') == pass_provider:
                pass_base_url = pass_entry.get('base_url')
                pass_credential_slot = pass_entry.get('credential_slot')
            return resolve_review_route(
                review_provider_setting=review_provider_setting,
                review_model_setting=gate.get('review_model'),
                pass_provider=pass_provider, pass_model=pass_model,
                pass_base_url=pass_base_url,
                pass_credential_slot=pass_credential_slot)
        return resolve_route(
            'review', pass_provider=pass_provider or get_effective_provider(),
            pass_model=pass_model)

    @staticmethod
    def _extract_response_text(response) -> str:
        """Pull the response body text.

        ``LLMClient.messages_create`` returns an ``LLMResponse`` whose ``content`` is already a string; Anthropic
        SDK responses carry a list of TextBlocks. Handles both, falling through to ``response.text``. Never call
        ``str(response)``: a dataclass repr yields literal ``\\n`` sequences that look like JSON but break the parser.
        """
        content = getattr(response, "content", None)
        if isinstance(content, str):
            return content
        if isinstance(content, list) and content:
            first = content[0]
            if hasattr(first, "text"):
                return first.text
            if isinstance(first, dict) and "text" in first:
                return first["text"]
        text = getattr(response, "text", None)
        if isinstance(text, str):
            return text
        return ""

    def _flush_log(self, verdicts: list[ReviewVerdict], episode_meta: dict) -> None:
        """Write all ad_reviewer_log rows in one transaction. Failures here are
        logged and dropped - audit logging is not on the critical path."""
        if not verdicts:
            return
        episode_id = episode_meta.get("episode_id")
        podcast_id = episode_meta.get("podcast_id")
        rows = [
            (
                episode_id, podcast_id, v.pass_num, v.pool,
                v.original_start, v.original_end, v.verdict,
                v.adjusted_start, v.adjusted_end,
                v.reasoning, v.confidence, v.model_used,
                v.latency_ms, 1 if v.success else 0, v.addressing_mode,
            )
            for v in verdicts
        ]
        conn = None
        try:
            conn = self.db.get_connection()
            conn.executemany(
                """INSERT INTO ad_reviewer_log
                   (episode_id, podcast_id, pass, pool, original_start,
                    original_end, verdict, adjusted_start, adjusted_end,
                    reasoning, confidence, model_used, latency_ms, success,
                    addressing_mode)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                rows,
            )
            conn.commit()
        except Exception as e:
            if conn is not None:
                conn.rollback()
            logger.warning(f"reviewer log write failed: {e}")


def split_resurrection_pool(
    all_ads_with_validation: list[dict],
    ads_to_remove: list[dict],
    min_cut_confidence: float,
) -> list[dict]:
    """Identify ads eligible for resurrection; returns a fresh list of dicts (inputs not mutated).

    Eligible: in `all_ads_with_validation` but not in the cut list (`ads_to_remove`); confidence in
    ``[min_cut_confidence - RESURRECT_BAND_WIDTH, min_cut_confidence)``; and a validation decision with no
    stacked non-confidence rejection reasons (duration, transcript mismatch, density, FP corrections).
    """
    cut_keys = {(a.get("start"), a.get("end")) for a in ads_to_remove}
    band_low = max(0.0, min_cut_confidence - RESURRECT_BAND_WIDTH)
    band_high = min_cut_confidence
    eligible = []
    for ad in all_ads_with_validation:
        key = (ad.get("start"), ad.get("end"))
        if key in cut_keys:
            continue
        if ad.get('_user_kept_by_trim'):
            continue
        # Never resurrect a held ad: a duration-hold sits in the resurrection
        # band and a resurrect verdict would silently un-hold it.
        if ad.get("held_for_review"):
            continue
        validation = ad.get("validation") or {}
        confidence = validation.get("adjusted_confidence", ad.get("confidence"))
        try:
            confidence = float(confidence) if confidence is not None else 0.0
        except (TypeError, ValueError):
            continue
        if not (band_low <= confidence < band_high):
            continue
        if _has_disqualifying_reasons(validation):
            continue
        eligible.append(ad)
    return eligible


def split_open_edge_pool(all_ads_with_validation: list[dict]) -> list[dict]:
    """One-edge pattern matches the validator held for being too short; the reviewer looks for the open edge."""
    return [ad for ad in all_ads_with_validation
            if ad.get(PATTERN_OPEN_EDGE)
            and ad.get("detection_stage") == "text_pattern"
            and is_pending_review(ad)
            and ad.get("hold_reason") == HOLD_REASON_ESTIMATED_PATTERN
            and not ad.get("_user_kept_by_trim")]


def _has_disqualifying_reasons(validation: dict) -> bool:
    """Return True if validator flags indicate a non-confidence rejection.

    Matches the prefix scheme `ad_validator.py` emits into ``validation['flags']``: ERROR-level flags are structural
    issues the reviewer cannot fix (duration violations, "not an ad" marker) and "User marked as false positive" is a
    definitive opt-out. Confidence flags don't disqualify: second-guessing them is the reviewer's purpose.
    """
    flags = validation.get('flags') or []
    if isinstance(flags, str):
        flags = [flags]
    for flag in flags:
        text = str(flag)
        if text.startswith('ERROR:') and 'confidence' not in text.lower():
            return True
        if 'user marked as false positive' in text.lower():
            return True
    return False
