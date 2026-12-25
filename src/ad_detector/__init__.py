"""Ad detection using Claude API with configurable prompts and model.

Package layout:
- ``boundaries``: pure functions that refine/merge/dedupe detected ads
- ``prompts``: prompt template constants, windowing, and JSON-response parsing
- this ``__init__``: the ``AdDetector`` class plus re-exports of every name
  external callers (production and tests) imported from the pre-split module
"""
import logging
import random
import re
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from itertools import groupby
from dataclasses import dataclass
from typing import NamedTuple

from audio_enforcer import AudioEnforcer
from cancel import STOP_EXCEPTIONS, _check_cancel
from llm_client import (
    get_llm_client, get_api_key, route_has_credential, LLMClient,
    is_connectivity_error, is_retryable_error, is_not_found_error, is_auth_error,
    is_rate_limit_error, is_limit_exceeded_error,
    is_permanent_request_rejection_status,
    get_effective_provider, model_matches_provider, LLMDisabledError,
    StructuralRateLimitError, ProviderRateLimitedError,
)
from llm_route import client_for_route, live_route_params
from run_context import raise_if_cancelled, route_for_phase, run_in_worker_thread
from sponsor_context import description_sponsor_re
from sponsor_normalize import segment_category_for
from transcript_differential import spans_overlapping
from utils.http import redact_log_text
from utils.language import get_pattern_language
from utils.llm_call import (
    LOSS_CONNECTIVITY, LOSS_SERVER_ERROR, _wait_past_breaker_cooldown,
    call_llm, call_llm_for_window, schema_format_for, window_loss_class, window_stop_signal,
)
from utils.markers import (
    is_sponsorblock_marker, learned_pattern_source,
    DAI_CORE_SPANS,
    DAI_PROBE_SPANS,
    HAS_UNPLACED_PATTERN_MEMBER,
    PATTERN_EDGE_UNPLACED,
    PATTERN_OPEN_EDGE,
    TRANSCRIPT_DIFF_FLAG,
    TRANSCRIPT_SPAN,
    carve_fragment,
    dai_probe_window,
    drop_closed_open_edge,
    estimated_text_bounds,
    finite_number,
    inherit_edge,
    invalidate_word_timed_edges,
    learning_bounds,
    merge_runs,
    COVERAGE_GAP_TOLERANCE,
    carry_transcript_span,
    note_fold,
    recorded_member_spans,
    subtract_spans,
)
from utils.prompt import (
    format_sponsor_block, render_prompt, apply_override, seed_sponsors_enabled,
    format_detection_notes_block, scrub_description, strip_comments_from_prompt
)
from utils.text import extract_text_from_segments, most_mentioned, truncate, word_boundary_re
from utils.short_asks import stamp_short_ask
from utils.time import overlap_ratio, ranges_overlap

from config import (
    LANGUAGE_RUN_MIN_SECONDS,
    AUDIO_CUE_SNAP_CONFIDENCE,
    AUDIO_CUE_SNAP_LEAD_SECONDS,
    AUDIO_CUE_SNAP_LAG_SECONDS,
    AUDIO_CUE_START_EDGE_ROLES,
    AUDIO_CUE_END_EDGE_ROLES,
    HOLD_REASON_DIFFERENTIAL_UNCORROBORATED,
    HOLD_REASON_TRANSCRIPT_DIFFERENTIAL,
    DEFAULT_SEGMENT_ACTION,
    normalize_segment_category,
    is_keep_like,
    is_known_ad,
    segment_override_action,
    SEGMENT_CATEGORIES,
    is_cue_backed,
    is_template_cue,
    MIN_OVERLAP_TOLERANCE,
    MAX_AD_DURATION_WINDOW,
    resolve_window_ad_cap,
    PATTERN_CORRECTION_OVERLAP_THRESHOLD,
    PATTERN_SEAM_OVERLAP_SECONDS,
    ModelNotConfiguredError,
    AD_DETECTION_PARALLEL_WINDOWS_DEFAULT,
    AD_DETECTION_PARALLEL_WINDOWS_MIN,
    AD_DETECTION_PARALLEL_WINDOWS_MAX,
    AD_DETECTION_MAX_FAILED_WINDOW_RATIO,
    resolve_stage_tunables,
    get_stage_tunable,
    resolve_env_backed_default,
    resolve_detection_mode,
    DETECTION_MODE_KEEP_CONTENT,
    KEEP_CONTENT_MIN_COVERAGE,
    KEEP_CONTENT_MAX_REMOVED_FRACTION,
    KEEP_CONTENT_EDGE_PAD_SECONDS,
    KEEP_CONTENT_MIN_GAP_SECONDS,
    KEEP_CONTENT_MIN_AD_SECONDS,
    KEEP_CONTENT_MAX_SINGLE_AD_FRACTION,
    KEEP_CONTENT_MAX_SINGLE_AD_SECONDS,
    coerce_bool_setting,
)
from ad_detector.cue_boundary_snap import _cue_role
from ad_detector.cue_pair_ads import synthesize_ads_from_cue_pairs
from ad_detector.keep_content import CONTENT_SYSTEM_PROMPT, invert_content_to_ads
from llm_capabilities import PASS_AD_DETECTION_1, PASS_AD_DETECTION_2
from pattern_cleanup import auto_review_can_run
from sponsor_service import (
    SponsorService, learning_sponsor_blocked, prompt_sponsor_name, registry_name_set)
from text_pattern_matcher import is_defined_pattern
from transcriber.segments import drop_loop_cues, find_loop_runs
from text_recurrence import format_recurrence_hint
from utils.constants import (
    INVALID_SPONSOR_VALUES,
    canonical_sponsor, is_brand_token,
    LEARNING_MIN_CONFIDENCE, LEARNING_MIN_CONFIDENCE_LONG,
    LEARNING_LONG_DURATION_THRESHOLD, LEARNING_MIN_PATTERN_DURATION,
    mentions_advertising,
    PATTERN_EVIDENCE_MAX_CHARS,
    sanitize_sponsor_label,
    SHORT_ASKS_PROMPT_SECTION,
    SHOW_SEGMENTS_PROMPT_SECTION,
)

# Re-exports: every symbol the pre-split ``ad_detector`` module exposed at
# the top level. Production code and tests do ``from ad_detector import X``
# for any of these; the package must keep that contract.
from .boundaries import (
    EARLY_AD_SNAP_THRESHOLD,
    AD_START_PHRASES,
    AD_END_PHRASES,
    _NON_BRAND_WORDS,
    timed_line_segments,
    _quote_edge_valid,
    align_ad_quote_bounds,
    estimated_pattern_replaced_by_precise_ad,
    invalidate_quote_alignment,
    refine_ad_boundaries,
    snap_early_ads_to_zero,
    extend_ad_boundaries_by_content,
    _text_has_ad_content,
    extract_sponsor_names,
    _extract_ad_keywords,
    _find_keyword_region,
    validate_ad_timestamps,
    _unpack_region,
    estimated_region_edges,
    get_uncovered_portions,
    record_absorbed_detection,
    region_matches_marker,
    weak_detection_extends_pattern,
    removal_coverage_regions,
    tighten_pattern_regions,
    merge_same_sponsor_ads,
    merge_ads_across_short_content_gaps,
    deduplicate_window_ads,
    _clip_estimated_keep,
    split_conflicting_action_span,
    effective_resolved_action,
    pattern_match_category_differs,
    fingerprint_match_crosses_neighbour_tail,
    resolve_category_action,
    _full_fingerprint_match,
)
from .prompts import (
    EpisodeSponsors,
    USER_PROMPT_TEMPLATE,
    create_windows,
    format_window_prompt,
    get_static_system_prompt,
    parse_ads_from_response,
    parse_id_ads_from_response,
    resolve_segment_id_ads,
    extract_json_ads_array,
    CATEGORY_REPAIR_JSON_SCHEMA,
    CATEGORY_REPAIR_MAX_TOKENS,
    AD_DETECTION_JSON_SCHEMA,
    json_object_list_instruction,
    ad_detection_json_schema,
    format_category_repair_prompt,
    log_assembled_system_prompt,
    parse_category_repair_response,
    SEGMENT_ID_SYSTEM_SECTION,
    AD_QUOTE_ANCHOR_SECTION,
)
# Source the JSON-array scanner directly from utils.llm_response instead of
# laundering it through prompts.py; re-exported below for backward-compat
# (tests import it as ad_detector._find_json_array_candidates).
from utils.llm_response import find_json_array_candidates as _find_json_array_candidates
from utils.llm_response import extract_json_object

# Public surface re-exported from the pre-split module. External callers
# (production and tests) import these names from ``ad_detector``; declaring them
# here keeps that contract explicit and marks the re-exports as intentional.
__all__ = [
    "AdDetector",
    "WindowResult",
    "_resolve_parallel_windows",
    "_resolve_max_failed_window_ratio",
    "_model_not_found_hint",
    # re-exported from .boundaries
    "EARLY_AD_SNAP_THRESHOLD",
    "AD_START_PHRASES",
    "AD_END_PHRASES",
    "_NON_BRAND_WORDS",
    "refine_ad_boundaries",
    "snap_early_ads_to_zero",
    "extend_ad_boundaries_by_content",
    "_text_has_ad_content",
    "extract_sponsor_names",
    "_extract_ad_keywords",
    "_find_keyword_region",
    "validate_ad_timestamps",
    "_unpack_region",
    "estimated_region_edges",
    "get_uncovered_portions",
    "merge_same_sponsor_ads",
    "merge_ads_across_short_content_gaps",
    "deduplicate_window_ads",
    # re-exported from .prompts
    "USER_PROMPT_TEMPLATE",
    "create_windows",
    "format_window_prompt",
    "get_static_system_prompt",
    "parse_ads_from_response",
    "extract_json_ads_array",
    "_find_json_array_candidates",
]

logger = logging.getLogger('podcast.claude')


def _interior_text(segments: list[dict], lo: float, hi: float) -> str:
    """Words centred strictly inside (lo, hi), plus untimed segments lying wholly inside it."""
    parts = []
    for seg in segments or []:
        if not (seg.get('start', 0.0) < hi and seg.get('end', 0.0) > lo):
            continue
        words = seg.get('words') or []
        if words:
            parts.extend(str(w.get('word', '')).strip() for w in words
                         if lo < (w.get('start', 0.0) + w.get('end', 0.0)) / 2 < hi)
        elif lo <= seg.get('start', 0.0) and seg.get('end', 0.0) <= hi:
            parts.append((seg.get('text') or '').strip())
    return ' '.join(p for p in parts if p)


# Member stages whose span a learned pattern already covers.
PATTERN_MATCH_STAGES = frozenset({'fingerprint', 'text_pattern'})


class WindowResult(NamedTuple):
    """Per-window output from a _run_windows worker.

    ``window_idx`` is the position in the original windows list; the detect loops
    use it to merge ads back in transcript order when futures finish out of order.
    """
    window_idx: int
    window_start: float
    window_end: float
    ads: list[dict]
    raw_response: str | None
    failed: bool
    last_error: Exception | None
    # Timestamp-format excerpt for category repair. Only set in timestamps mode;
    # segment_ids windows carry window_segments and format it if a repair runs.
    transcript_excerpt: str = ''
    window_segments: list[dict] | None = None
    # Addressing-mode compliance stats (random A/B tracking). ``addressing_mode``
    # is the effective mode this window rendered under; ``compliant`` is None when
    # excluded from the stats (LLM call failed, or the worker doesn't track it).
    addressing_mode: str = 'timestamps'
    compliant: bool | None = None
    # Yield and waste for this window (random A/B tracking). Compliance only says
    # the model used the requested shape. ``ads_proposed`` is the model's output
    # before filtering; ``dropped_invalid_ref`` is segment_ids-only (an invented
    # segment id is detectable and dropped, an invented timestamp is not).
    ads_proposed: int = 0
    dropped_invalid_ref: int = 0
    dropped_out_of_window: int = 0
    dropped_too_long: int = 0
    # What a failed window was lost to (utils.llm_call.window_loss_class);
    # None on a window that answered.
    loss_class: str | None = None


@dataclass
class AddressingStats:
    """One pass's addressing-mode sample (random addressing mode A/B).

    Compliance alone cannot separate the modes (both almost always clear it);
    the yield and waste counters show what each shape produced.

    ``dropped_invalid_ref`` has no timestamps-mode equivalent on purpose: an
    invented segment id is detectable and dropped, an invented timestamp survives
    into ``ads_kept``. Comparing kept counts without that column misleads.
    """

    windows_judged: int = 0
    windows_compliant: int = 0
    ads_proposed: int = 0
    ads_kept: int = 0
    dropped_invalid_ref: int = 0
    dropped_out_of_window: int = 0
    dropped_too_long: int = 0


def _resolve_parallel_windows() -> int:
    """Resolve the ad-detection parallel-window concurrency for this run.

    Reads the customized value from the DB (via the cached settings layer used on
    the LLM call path), falls back to the env-backed default in
    ENV_BACKED_SETTINGS, and clamps to the validated [1, 32] range so a bad DB
    row never breaks detection.
    """
    try:
        from llm_client import _get_cached_setting
        db_val = _get_cached_setting('ad_detection_parallel_windows')
    except Exception:
        db_val = None

    raw = db_val if db_val is not None else resolve_env_backed_default('ad_detection_parallel_windows')
    try:
        n = int(raw) if raw is not None else AD_DETECTION_PARALLEL_WINDOWS_DEFAULT
    except (ValueError, TypeError):
        n = AD_DETECTION_PARALLEL_WINDOWS_DEFAULT
    return max(
        AD_DETECTION_PARALLEL_WINDOWS_MIN,
        min(AD_DETECTION_PARALLEL_WINDOWS_MAX, n),
    )


def _resolve_max_failed_window_ratio() -> float:
    """Resolve the failed-window ratio that fails a pass, same seam as
    _resolve_parallel_windows: DB value wins, env-backed default otherwise,
    clamped to [0.0, 1.0] so a bad row cannot disable or over-trigger it."""
    try:
        from llm_client import _get_cached_setting
        db_val = _get_cached_setting('ad_detection_max_failed_window_ratio')
    except Exception:
        db_val = None

    raw = db_val if db_val is not None else resolve_env_backed_default(
        'ad_detection_max_failed_window_ratio')
    try:
        ratio = float(raw) if raw is not None else AD_DETECTION_MAX_FAILED_WINDOW_RATIO
    except (ValueError, TypeError):
        ratio = AD_DETECTION_MAX_FAILED_WINDOW_RATIO
    return max(0.0, min(1.0, ratio))


def _model_not_found_hint(last_error, model) -> str:
    """Return an actionable hint if the failure is a model-not-found error, else ''.

    A bad model ID won't recover on retry, and the provider's model list can be
    incomplete (e.g. OpenRouter aliases like openrouter/free are valid but absent
    from /v1/models). Callers treat a non-empty hint as "not retryable".
    """
    if not is_not_found_error(last_error):
        return ''
    return (
        f" model '{model}' not found on provider '{get_effective_provider()}'; "
        f"verify the model ID. The provider's advertised model list may be incomplete."
    )


def _windows_failed_response(stage: str, failed_windows: int, num_windows: int,
                              last_error, model, loss_classes=None, not_sent: int = 0) -> dict:
    """Build the failure response for a pass whose failed-window count hit the fail threshold.

    Surfaces the last error so callers can tell rate-limit from generic failure
    (#238). A model-not-found error gets an actionable hint and is marked
    non-retryable.
    """
    last_err_type = type(last_error).__name__ if last_error else 'Unknown'
    last_err_status = getattr(last_error, 'status_code', None)
    limit_exceeded = is_limit_exceeded_error(last_error) if last_error else False
    if not_sent:
        lead = f"{failed_windows}/{num_windows} {stage} windows failed and {not_sent} were not sent"
    elif failed_windows >= num_windows:
        lead = f"All {num_windows} {stage} windows failed"
    else:
        lead = f"{failed_windows}/{num_windows} {stage} windows failed"
    parts = [f"{lead} (last error: {last_err_type}"]
    if last_err_status:
        parts.append(f", status={last_err_status}")
    if last_error:
        if isinstance(last_error, StructuralRateLimitError):
            # Our own sanitized, actionable text (per-minute cap / daily quota).
            parts.append(f": {last_error}")
        elif limit_exceeded:
            # The billing/quota text is the actionable part ("Key limit
            # exceeded (monthly limit)..."); the #435 sanitization below
            # would mislabel it as a transient rate limit.
            parts.append(f": {last_error}")
        elif is_rate_limit_error(last_error):
            # Hide the raw provider 429 payload from the episode error message (#435).
            parts.append(": provider rate limit reached")
        else:
            parts.append(f": {last_error}")
    parts.append(")")
    not_found_hint = _model_not_found_hint(last_error, model)
    if not_found_hint:
        parts.append(not_found_hint)
    # Held 429 (#696): the provider reported a reset time; processing raises
    # a typed error so the episode defers and the queue pauses until then.
    rate_limited_hold = isinstance(last_error, ProviderRateLimitedError)
    provider_rejected = is_permanent_request_rejection_status(last_err_status)
    return {
        "ads": [],
        "status": "failed",
        "error": "".join(parts),
        "retryable": (
            not not_found_hint
            and not limit_exceeded
            and not rate_limited_hold
            and not provider_rejected
        ),
        # Lets processing raise a typed LimitExceededError so the episode
        # fails permanently instead of re-queuing on the 429 string (#491).
        "limit_exceeded": limit_exceeded,
        # Credential rejected; evaluated on the typed error before it is stringified.
        "auth_error": is_auth_error(last_error) if last_error else False,
        "rate_limited_hold": rate_limited_hold,
        "retry_after_seconds": getattr(last_error, 'retry_after_seconds', None),
        "provider_key": getattr(last_error, 'provider_key', None),
        "credential_slot": getattr(last_error, 'credential_slot', 'primary'),
        # Manual MinusPod caps (#747) must stay manual across the stage
        # boundary: a manual hold is never completion-probed, and defers even
        # when the 429-hold toggle is off.
        "manual": getattr(last_error, 'manual', False),
        # Lets the pipeline tell "endpoint down" from a bad response so the offline
        # queue (#482) defers only genuine outages. Includes CircuitBreakerOpen,
        # which arrives as last_error (call_llm_for_window breaks on it).
        "connectivity": is_connectivity_error(last_error) if last_error else False,
        "last_error_type": last_err_type,
        "last_error_status": last_err_status,
        "provider_rejected": provider_rejected,
        # Per-run stats (#519): "0/N answered" is the failure signal.
        "windows_total": num_windows,
        "windows_failed": failed_windows,
        "windows_failure_classes": loss_classes or {},
        # A pass stopped early is a partial failure: never a total outage.
        "stopped_early": bool(not_sent),
        "windows_not_sent": not_sent,
    }


# Min transcript fraction of a held differential span before a claude
# overlap may upgrade it to a cut (#541): tolerates segment edge bleed,
# while a transcribed ad read covers far more of its span.
DIFFERENTIAL_CLAUDE_UPGRADE_MIN_COVERAGE = 0.2

# Two accepted markers describing the same ad read (one Claude response
# emitting both 'Example segment' and 'Acme' for a single ad) fold into one
# when their overlap covers this much of the shorter span.
DUPLICATE_MARKER_OVERLAP_MIN_RATIO = 0.8


def _span_transcript_coverage(segments, start, end):
    """Fraction (0.0-1.0) of [start, end] covered by transcript segments."""
    span = end - start
    if span <= 0 or not segments:
        return 0.0
    covered = 0.0
    for seg in segments:
        covered += max(0.0, min(float(seg.get('end', 0.0)), end)
                       - max(float(seg.get('start', 0.0)), start))
    return min(1.0, covered / span)


def _window_seen_extent(window_segments, window_start, window_end):
    """The extent the model was shown: the window bounds the prompt prints,
    widened by any segment straddling an edge. A window carries every segment
    it overlaps, timestamps included, so that text is in front of it too."""
    if not window_segments:
        return window_start, window_end
    return (min(window_start, min(float(seg['start']) for seg in window_segments)),
            max(window_end, max(float(seg['end']) for seg in window_segments)))


def _clamp_ad_to_window(ad, seen_start, seen_end):
    """``ad`` narrowed to the bounds given, or the ad itself when it already
    fits. Length is not judged here: the raw refusal rules on it before the
    clamp, and the duration floors downstream rule on what survives."""
    start = max(float(ad['start']), seen_start)
    end = min(float(ad['end']), seen_end)
    if start == ad['start'] and end == ad['end']:
        return ad
    clamped = dict(ad, start=start, end=end)
    invalidate_quote_alignment(clamped)
    invalidate_word_timed_edges(clamped)
    return clamped


def dai_differential_ads(dai_differential, fp_pairs, corroborating_spans=None, *,
                         measured_corr_max=0.60, hold_min_seconds=10.0,
                         cue_marks=None, language_spans=None):
    """Detection candidates from cross-fetch differential regions (Layer 3).

    #541: a region overlapping ``corroborating_spans`` (markers from other
    stages) cuts at 0.95; an uncorroborated region is emitted held-for-review
    (never auto-cut, never dropped), so real transcript-less DAI ads surface for
    approval and spurious re-encode differentials never silently cut. The
    validator re-derives the hold from ``differential_uncorroborated`` and
    ``_merge_detection_results`` clears it on genuine overlap.

    2.76.0: a region is a candidate only when its measured ``corr`` is a number
    <= measured_corr_max (a high-corr "differential" mostly matched across
    fetches and is alignment noise; corr None, kind 'unknown', was never
    measured). The gate is per region (the fetcher emits regions per
    silence-delimited block); qualifying regions that touch are then merged into
    one candidate span, so a multi-block break jointly beats the hold floor while
    a borderline member neither vetoes the break nor rides along. Legacy
    differentials (pre-2.76.0) hard-coded corr 0.0, which still qualifies.
    Uncorroborated candidates shorter than hold_min_seconds (when > 0) are
    skipped: sub-floor differentials are re-roll noise and would flood review.
    Corroborated candidates cut regardless of duration.

    2.76.0 cue fusion: ``cue_marks`` are primary-audio template-cue times. An
    uncorroborated merged candidate whose start or end lies within
    [-AUDIO_CUE_SNAP_LEAD_SECONDS, +AUDIO_CUE_SNAP_LAG_SECONDS] of a cue mark
    (cue at t backs edge e when t - lead <= e <= t + lag) cuts like a
    stage-corroborated one: the show's own stinger at the edge is independent
    evidence of a real break. It carries ``cue_snap`` so the validator's cue gate
    (is_cue_backed) passes, and ignores the uncorroborated hold floor.

    fp_pairs: (start, end) false-positive spans to exclude.
    corroborating_spans: (start, end) ad spans from other stages.
    cue_marks: primary-audio template-cue times (floats).
    language_spans: (start, end) runs of speech recovered in a language other than the feed's;
        a region overlapping one cuts like a corroborated one.
    """
    ads = []
    corroborating_spans = corroborating_spans or []
    language_spans = language_spans or []
    cue_marks = [float(t) for t in (cue_marks or [])]

    candidates = []
    for region in (dai_differential or {}).get('regions', []):
        if region.get('kind') != 'differential':
            continue
        corr = region.get('corr')
        if not isinstance(corr, (int, float)) or corr > measured_corr_max:
            continue
        candidates.append((float(region['start_s']), float(region['end_s'])))
    candidates.sort()

    # Merge touching qualifying regions (end == next start within 0.05s,
    # covering the fetcher's 2-decimal rounding). Any non-candidate gap
    # keeps spans separate.
    spans = []
    for c_start, c_end in candidates:
        p_start, p_end = dai_probe_window(c_start, c_end)
        probe = {'start': p_start, 'end': p_end}
        if spans and abs(c_start - spans[-1][1]) <= 0.05:
            spans[-1][1] = c_end
            spans[-1][2].append(probe)
        else:
            spans.append([c_start, c_end, [probe]])

    for start, end, probes in spans:
        if _fp_excludes(start, end, fp_pairs):
            continue

        stage_overlap = any(ranges_overlap(cs, ce, start, end)
                            for cs, ce in corroborating_spans)
        ad = {
            'start': start,
            'end': end,
            'confidence': 0.95,
            'sponsor': None,
            'detection_stage': 'dai_differential',
            # A dynamically inserted block is a paid ad by definition.
            'category': 'sponsor',
            # Keep the measured cross-fetch region apart from the candidate's
            # mutable outer bounds: later merges may widen start/end with coarse
            # LLM spans, but the reviewer must not trim audio cross-fetch measured.
            DAI_CORE_SPANS: [{'start': start, 'end': end}],
            DAI_PROBE_SPANS: probes,
        }
        if stage_overlap:
            ad['reason'] = ('Dynamically inserted: audio differs across '
                            'fetches (corroborated by overlapping ad marker)')
        elif any(ranges_overlap(ls, le, start, end) for ls, le in language_spans):
            ad['reason'] = ('Dynamically inserted: audio differs across fetches '
                            'and the span holds speech in another language')
        elif any(t - AUDIO_CUE_SNAP_LEAD_SECONDS <= edge <= t + AUDIO_CUE_SNAP_LAG_SECONDS
                 for t in cue_marks for edge in (start, end)):
            ad['reason'] = ('Dynamically inserted: audio differs across '
                            'fetches (edge matches an ad-break cue)')
            ad['cue_snap'] = {'source': 'differential_cue_fusion'}
        else:
            if hold_min_seconds > 0 and (end - start) < hold_min_seconds:
                continue
            ad.update({
                'reason': ('Audio differs across fetches; no other ad signal '
                           '-- review'),
                'held_for_review': True,
                'was_cut': False,
                'hold_reason': HOLD_REASON_DIFFERENTIAL_UNCORROBORATED,
                'differential_uncorroborated': True,
            })
        ads.append(ad)
    return ads


def flagged_segment_runs(segments, is_member, min_seconds=LANGUAGE_RUN_MIN_SECONDS):
    """(start, end) of each run of consecutive is_member segments lasting min_seconds or more."""
    runs = (list(run) for member, run in groupby(segments, key=lambda seg: bool(is_member(seg))) if member)
    return [(run[0]['start'], run[-1]['end']) for run in runs
            if run[-1]['end'] - run[0]['start'] >= min_seconds]


def _fp_excludes(start, end, fp_pairs) -> bool:
    """A confirmed false positive covers more than half of [start, end)."""
    return any(overlap_ratio(fp_start, fp_end, start, end) > 0.5
               for fp_start, fp_end in fp_pairs or ())


def transcript_differential_ads(spans, fp_pairs=None):
    """Held markers for upstream transcript gaps; only _merge_detection_results releases one."""
    ads = []
    for span in spans or []:
        start, end = float(span['start']), float(span['end'])
        if _fp_excludes(start, end, fp_pairs):
            continue
        offset_confirmed = bool(span.get('offset_confirmed'))
        ad = {
            'start': start,
            'end': end,
            'confidence': 0.75 if offset_confirmed else 0.6,
            'sponsor': None,
            'detection_stage': 'transcript_differential',
            'category': 'sponsor',
            'reason': 'Upstream transcript omits this span',
            TRANSCRIPT_SPAN: {'start': start, 'end': end, 'words': span.get('words'),
                              'offset_confirmed': offset_confirmed},
            'held_for_review': True,
            'was_cut': False,
            'hold_reason': HOLD_REASON_TRANSCRIPT_DIFFERENTIAL,
            'transcript_differential_uncorroborated': True,
        }
        ads.append(ad)
    return ads


@dataclass(frozen=True)
class _HoldRelease:
    hold_reason: str
    stages: frozenset            # release outright
    coverage_stages: frozenset   # release only with Whisper coverage of the held span


DIFFERENTIAL_FLAG = 'differential_uncorroborated'
_HOLD_RELEASES = {
    DIFFERENTIAL_FLAG: _HoldRelease(
        HOLD_REASON_DIFFERENTIAL_UNCORROBORATED,
        frozenset({'fingerprint', 'text_pattern'}), frozenset({'claude'})),
    TRANSCRIPT_DIFF_FLAG: _HoldRelease(
        HOLD_REASON_TRANSCRIPT_DIFFERENTIAL,
        frozenset({'fingerprint', 'text_pattern', 'claude'}), frozenset()),
}


def _fingerprint_owner_index(pending, idx, current, last, current_action, last_action, action_map):
    """Index of a later full fingerprint ad that overlaps a non-known remove and reaches into the keep before it."""
    if (current_action not in ('remove', 'beep') or is_known_ad(current)
            or not is_keep_like(last_action) or current['start'] >= last['end']):
        return None
    limit = min(current['end'], last['end'])
    for j in range(idx, len(pending)):
        cand = pending[j]
        if cand['start'] >= limit:
            return None
        if (_full_fingerprint_match(cand) and effective_resolved_action(cand, action_map) == current_action
                and ranges_overlap(current['start'], current['end'], cand['start'], cand['end'])):
            return j
    return None


def _released_gap_keys(ads: list[dict]) -> set:
    """Spans of held transcript gaps that corroborating detections cover by half, singly or together."""
    stages = _HOLD_RELEASES[TRANSCRIPT_DIFF_FLAG].stages
    detections = [a for a in ads if not a.get(TRANSCRIPT_DIFF_FLAG)
                  and (_corroborating_stages(a) & stages or is_cue_backed(a))]
    keys = set()
    for gap in ads:
        if not gap.get(TRANSCRIPT_DIFF_FLAG):
            continue
        span = gap.get(TRANSCRIPT_SPAN) or gap
        lo, hi = float(span['start']), float(span['end'])
        if hi <= lo:
            continue
        one_span = [{'start': lo, 'end': hi}]
        if any(spans_overlapping(one_span, d['start'], d['end'], min_fraction_of='span')
               for d in detections):
            keys.add((lo, hi))
            continue
        # Pieces count together only when mostly inside the gap.
        pieces = sorted((max(d['start'], lo), min(d['end'], hi)) for d in detections
                        if spans_overlapping(one_span, d['start'], d['end'], min_fraction_of='query'))
        covered = sum(b - a for a, b in merge_runs(pieces))
        if covered >= 0.5 * (hi - lo):
            keys.add((lo, hi))
    return keys


def _corroborates_gap(marker: dict) -> bool:
    """Whether a marker carries a stage that can release a held transcript gap."""
    return bool(_corroborating_stages(marker) & _HOLD_RELEASES[TRANSCRIPT_DIFF_FLAG].stages
                or is_cue_backed(marker))


def _hold_released(flag: str, held: dict, other: dict, stages: set, segments=None) -> bool:
    """Whether other, contributing stages, corroborates the evidence-only held marker."""
    rule = _HOLD_RELEASES[flag]
    if stages & rule.stages or is_cue_backed(other):
        return True
    return bool(stages & rule.coverage_stages) and (
        _span_transcript_coverage(segments, held['start'], held['end'])
        >= DIFFERENTIAL_CLAUDE_UPGRADE_MIN_COVERAGE)


def _set_hold(marker: dict, flag: str, held: bool) -> None:
    if held:
        marker.update({flag: True, 'held_for_review': True, 'was_cut': False,
                       'hold_reason': _HOLD_RELEASES[flag].hold_reason})
    else:
        marker.pop(flag, None)
        # Other holds in _HOLD_RELEASES order; the first names the reason.
        remaining = [f for f in _HOLD_RELEASES if marker.get(f)]
        if remaining:
            marker.update({'held_for_review': True, 'was_cut': False,
                           'hold_reason': _HOLD_RELEASES[remaining[0]].hold_reason})
        else:
            for key in ('held_for_review', 'hold_reason', 'was_cut'):
                marker.pop(key, None)


def _advisory_pattern_span(ad: dict) -> bool:
    """A text_pattern span with a guessed or unplaced edge: it recognized an ad but corroborates nothing."""
    return ad.get('detection_stage') == 'text_pattern' and bool(
        ad.get('span_estimated') or ad.get(PATTERN_EDGE_UNPLACED))


def _corroborating_spans(ads: list[dict]) -> list[tuple[float, float]]:
    """Spans of markers that corroborate a differential region, leaving out advisory pattern spans."""
    return [(a['start'], a['end']) for a in ads if not _advisory_pattern_span(a)]


def _corroborating_stages(ad: dict) -> set:
    """Stages an ad contributes; an advisory text_pattern span contributes none."""
    stages = set(ad.get(_MEMBER_STAGES) or [])
    if not _advisory_pattern_span(ad):
        stages.add(ad.get('detection_stage'))
    return stages


# Roles eligible to corroborate a differential candidate's edge. Fusion checks
# both edges against one cue_marks list, so the set is the union of the
# start-edge and end-edge role sets (as in cue_boundary_snap and cue_pair_ads).
# 'non_ad' cues (show_intro/show_outro/content_transition) never snap or pair.
_CUE_FUSION_ELIGIBLE_ROLES = frozenset(AUDIO_CUE_START_EDGE_ROLES) | frozenset(AUDIO_CUE_END_EDGE_ROLES)


def _cue_fusion_inputs(audio_analysis, segments):
    """(cue_marks, pair_spans) for stage 2.5 cue fusion (2.76.0).

    cue_marks: start times of confident template cues (>= the snap confidence
    floor, an edge-appropriate ad role; the filters cue_boundary_snap trusts to
    move ad edges). pair_spans: (start, end) spans a bracketing cue pair would
    synthesize (cue_pair_ads defaults, empty existing-ads list), used as
    corroboration only and never added to the ad list; the opt-in synthesis in
    processing owns marker creation.

    audio_analysis is the AudioAnalysisResult from the pipeline; a serialized
    dict or None yields empty inputs (recut/API paths pass no analysis object).
    """
    if audio_analysis is None or not hasattr(audio_analysis, 'get_signals_by_type'):
        return [], []
    cue_marks = [
        float(c.start)
        for c in audio_analysis.get_signals_by_type('audio_cue')
        if c.confidence >= AUDIO_CUE_SNAP_CONFIDENCE and is_template_cue(c.details)
        and _cue_role(c) in _CUE_FUSION_ELIGIBLE_ROLES
    ]
    total_duration = float(segments[-1]['end']) if segments else 0.0
    pair_ads, _ = synthesize_ads_from_cue_pairs(
        [], audio_analysis, total_duration=total_duration)
    pair_spans = [(a['start'], a['end']) for a in pair_ads]
    return cue_marks, pair_spans


# Merge bookkeeping: how much audio the member that supplied the current
# category (resp. sponsor+reason label) covered. Stripped before markers
# are returned.
_CATEGORY_SPAN = '_category_span'
_LABEL_SPAN = '_label_span'
_MEMBER_STAGES = '_member_stages'


def _label_reach(entry: dict) -> float:
    """Audio a member's reason/sponsor label may claim: the full span, or just the
    matched-text extent when the span is duration-estimated. The label claim stays
    text-limited even after the span moves, unlike member protection, which only
    narrows while the span is still the estimate."""
    text = estimated_text_bounds(entry)
    if text is not None:
        return max(0.0, text[1] - text[0])
    if entry.get('span_estimated'):
        # No text bounds recorded: conservative half-span cap.
        return (entry['end'] - entry['start']) / 2
    return entry['end'] - entry['start']


def _with_category_span(entry: dict) -> dict:
    """Stamp a merge accumulator with the audio its own category and label
    cover, before a later member extends the end past what it classified."""
    if entry.get('category') in SEGMENT_CATEGORIES:
        entry[_CATEGORY_SPAN] = entry['end'] - entry['start']
    else:
        entry.pop(_CATEGORY_SPAN, None)
    entry[_LABEL_SPAN] = _label_reach(entry)
    return entry


# Users read "intro" and "outro" as the show's, so a phrase match names the ad's own lines.
_EVIDENCE_KIND_WORDS = {'intro': 'opening line', 'outro': 'closing line'}


def _pattern_match_evidence(match, kind: str) -> str:
    """Kind, quoted matched text, and score for the marker reason."""
    kind = _EVIDENCE_KIND_WORDS.get(kind, kind)
    pct = f'{match.confidence:.0%}'
    matched = (getattr(match, 'matched_text', None) or '').strip()
    if matched:
        return f'{kind} "{truncate(matched, PATTERN_EVIDENCE_MAX_CHARS)}" {pct}'
    return f'{kind} {pct}'


_SPONSOR_MATCH_STAGES = ('fingerprint', 'text_pattern')
LEARNABLE_STAGES = frozenset({'claude', 'sponsorblock'})
UNNAMED_LEARNING_CATEGORIES = frozenset({'sponsor', 'self_promo'})


def _known_sponsor_matchers(ads: list[dict],
                            episode_description: str | None) -> EpisodeSponsors | None:
    """Matchers for sponsors heard in ads and named in the description, or None."""
    audio_re = word_boundary_re(
        {ad['sponsor'] for ad in ads if ad.get('sponsor') and is_brand_token(ad['sponsor'])})
    summary_re = description_sponsor_re(episode_description)
    if audio_re is None and summary_re is None:
        return None
    return EpisodeSponsors(audio_re, summary_re)


def _phase_for_pass(pass_name: str) -> str:
    """Route-snapshot phase key for a detection pass_name."""
    if pass_name == PASS_AD_DETECTION_1:
        return 'detection'
    if pass_name == PASS_AD_DETECTION_2:
        return 'verification'
    logger.debug("Unknown pass_name for ad_detector: %r, defaulting to 'detection'", pass_name)
    return 'detection'


class AdDetector:
    """Detect advertisements in podcast transcripts using Claude API.

    Detection pipeline (3-stage):
    1. Audio fingerprint matching: identifies identical DAI-inserted ads
    2. Text pattern matching: identifies repeated sponsor reads via TF-IDF
    3. Claude API: analyzes remaining content for unknown ads

    The first two stages are free (no API cost) and detect ads seen before
    across episodes.
    """

    def __init__(self, api_key: str | None = None):
        self._api_key_override: str | None = api_key
        self._llm_client_override: LLMClient | None = None

        # Dependencies start as None and are built eagerly by ``initialize_client``
        # (called at the start of every real detection run) instead of lazy
        # @property accessors. Tests that need stubs overwrite them afterwards.
        self.db = None
        self.audio_fingerprinter = None
        self.text_pattern_matcher = None
        self.pattern_service = None
        self.sponsor_service = None

    @property
    def api_key(self) -> str | None:
        """Active API key. Resolves dynamically via get_api_key() unless overridden."""
        if self._api_key_override is not None:
            return self._api_key_override
        return get_api_key()

    @api_key.setter
    def api_key(self, value: str | None) -> None:
        self._api_key_override = value

    def _has_credential(self, phase: str) -> bool:
        """Whether the route this pass uses can authenticate; an explicit api_key override wins."""
        if self._api_key_override is not None:
            return bool(self._api_key_override)
        return route_has_credential(route_for_phase(phase))

    @property
    def _llm_client(self) -> LLMClient | None:
        """Current LLM client. Reads through ``get_llm_client`` on every access
        so that provider/base-URL changes via the settings API take effect
        immediately without restarting the worker."""
        if self._llm_client_override is not None:
            return self._llm_client_override
        if not self.api_key:
            return None
        return get_llm_client()

    @_llm_client.setter
    def _llm_client(self, value: LLMClient | None) -> None:
        self._llm_client_override = value

    def _ensure_deps(self):
        """Build the dependency objects (db, fingerprinter, matchers, services) once.

        Called by initialize_client() at the top of every real detection run and
        by the low-level getters (get_model / get_system_prompt / etc.), so
        callers reaching in through the API still see real DB values rather than
        the try/except fallback. One-shot: later calls are a no-op once self.db is
        non-None, which also preserves stubs tests assign after construction.
        """
        if self.db is not None:
            return
        from database import Database
        from audio_fingerprinter import AudioFingerprinter
        from text_pattern_matcher import TextPatternMatcher
        from pattern_service import PatternService
        self.db = Database()
        self.audio_fingerprinter = AudioFingerprinter(db=self.db)
        self.text_pattern_matcher = TextPatternMatcher(db=self.db)
        self.pattern_service = PatternService(db=self.db)
        self.sponsor_service = SponsorService(db=self.db)

    def initialize_client(self):
        """Surface LLM client init errors at the start of a detection run.

        Also builds the dependency objects on first call so the pipeline can use
        plain attributes without @property indirection.
        """
        self._ensure_deps()

        if not self.api_key:
            return
        try:
            client = get_llm_client()
            logger.info(f"LLM client initialized: {client.get_provider_name()}")
        except LLMDisabledError:
            return
        except Exception as e:
            logger.error(f"Failed to initialize LLM client: {e}")
            raise

    def get_available_models(self) -> list[dict]:
        """Get list of available models from LLM provider.

        ``self._llm_client.list_models()`` already caches per provider with a
        5-minute TTL (``_model_list_cache`` in llm_client.py), so no extra
        wrapping here. Currently-configured models always appear in the list,
        even if the API doesn't advertise them.
        """
        try:
            self.initialize_client()
            if not self._llm_client:
                return []

            models = self._llm_client.list_models()
            model_list = [
                {'id': m.id, 'name': m.name, 'created': m.created}
                for m in models
            ]
            return self._ensure_configured_models_present(model_list)
        except Exception as e:
            logger.error(f"Could not fetch models from API: {e}")
            return []

    def _ensure_configured_models_present(self, models_list: list[dict]) -> list[dict]:
        """Ensure currently-configured models always appear in the model list.

        If the API/wrapper doesn't advertise an actively configured model (e.g.
        first pass or verification), inject it so the settings UI shows it and
        keeps the selection. Only models that plausibly belong to the current
        provider are injected, so stale IDs from a previous provider (claude-*
        after switching to Ollama) don't pollute the dropdown.
        """
        existing_ids = {m['id'] for m in models_list}
        configured_models = []
        try:
            configured_models.append(self.get_model())
            configured_models.append(self.get_verification_model())
        except Exception:
            pass

        provider = get_effective_provider()

        for model_id in configured_models:
            if model_id and model_id not in existing_ids:
                if not model_matches_provider(model_id, provider):
                    logger.debug(
                        f"Skipping configured model '{model_id}' -- "
                        f"does not match current provider '{provider}'"
                    )
                    continue
                logger.info(f"Added configured model '{model_id}' to model list")
                models_list.insert(0, {
                    'id': model_id,
                    'name': model_id,
                    'created': None
                })
                existing_ids.add(model_id)

        return models_list

    def get_model(self) -> str:
        """This run's detection model, or the configured value outside a run."""
        route = route_for_phase('detection')
        if route:
            return route['configured_model']
        self._ensure_deps()
        try:
            model = self.db.get_setting('claude_model')
            if model:
                return model
        except Exception as e:
            logger.warning(f"Could not load model from DB: {e}")
        raise ModelNotConfiguredError('claude_model')

    def get_verification_model(self) -> str:
        """This run's verification model, or the configured value outside a run."""
        route = route_for_phase('verification')
        if route:
            return route['configured_model']
        self._ensure_deps()
        try:
            model = self.db.get_setting('verification_model')
            if model:
                return model
        except Exception:
            pass
        return self.get_model()

    def get_provider(self) -> str:
        """This run's detection provider, or the global effective provider outside a run."""
        route = route_for_phase('detection')
        return route['provider_key'] if route else get_effective_provider()

    def get_verification_provider(self) -> str:
        """This run's verification provider, or the global effective provider outside a run."""
        route = route_for_phase('verification')
        return route['provider_key'] if route else get_effective_provider()

    def _client_for_pass(self, pass_name: str, route: dict | None = None) -> LLMClient | None:
        """LLM client for a detection pass: `route` (else the run's routed
        provider) client, or the legacy override/global client outside a run."""
        return client_for_route(
            route or _phase_for_pass(pass_name), override=self._llm_client_override,
            fallback=lambda: get_llm_client() if self.api_key else None)

    def _apply_pass_override(self, rendered: str, setting_key: str) -> str:
        """Append the user's per-pass override (empty by default -> no change)."""
        try:
            override = strip_comments_from_prompt(self.db.get_setting(setting_key))
        except Exception:
            override = None
        return apply_override(rendered, override)

    def get_system_prompt(self) -> str:
        """Get system prompt from database or default, with dynamic sponsors substituted."""
        self._ensure_deps()
        prompt = None
        try:
            prompt = self.db.get_setting('system_prompt')
        except Exception as e:
            logger.warning(f"Could not load system prompt from DB: {e}")
        if not prompt:
            from utils.constants import DEFAULT_SYSTEM_PROMPT
            prompt = DEFAULT_SYSTEM_PROMPT
        prompt = strip_comments_from_prompt(prompt)
        return self._apply_pass_override(
            self._render_with_sponsors(prompt, 'seed_sponsors_detection'), 'system_prompt_override')

    def get_verification_prompt(self) -> str:
        """Get verification prompt from database or default, with dynamic sponsors substituted."""
        self._ensure_deps()
        prompt = None
        try:
            prompt = self.db.get_setting('verification_prompt')
        except Exception as e:
            logger.warning(f"Could not load verification prompt from DB: {e}")
        if not prompt:
            from database import DEFAULT_VERIFICATION_PROMPT
            prompt = DEFAULT_VERIFICATION_PROMPT
        prompt = strip_comments_from_prompt(prompt)
        return self._apply_pass_override(
            self._render_with_sponsors(prompt, 'seed_sponsors_verification'), 'verification_prompt_override')

    def _get_sponsor_list_safely(self) -> str:
        """Pull the dynamic sponsor list, returning empty string on any error."""
        try:
            if not self.sponsor_service:
                return ""
            return self.sponsor_service.get_claude_sponsor_list() or ""
        except Exception as e:
            logger.warning(f"Could not load dynamic sponsor list: {e}")
            return ""

    def _render_with_sponsors(self, prompt: str, toggle_key: str) -> str:
        """Substitute ``{sponsor_database}`` in a prompt with the dynamic sponsor
        block, or an empty string when the pass's seed-sponsors toggle is off.

        Prompts without the placeholder get no sponsor content (the user opted
        out by editing the placeholder away).
        """
        if seed_sponsors_enabled(self.db, toggle_key, logger):
            sponsor_block = format_sponsor_block(self._get_sponsor_list_safely())
        else:
            sponsor_block = ""
        return render_prompt(prompt, sponsor_database=sponsor_block)

    def _podcast_wants(self, slug: str, column: str, setting_key: str) -> bool:
        """Whether the per-feed bool `column` (else the `setting_key` global) is on; off when unreadable.

        One DB lookup per detect_ads() call, not per window.
        """
        if not slug or not self.db:
            return False
        try:
            return self.db.resolve_feed_bool(slug, column, setting_key)
        except Exception as e:
            logger.warning(f"Could not check {setting_key} for {slug}: {e}")
            return False

    def _window_ad_cap(self, slug, override):
        """Longest single window detection kept: the caller's override, else the feed's resolved cap."""
        if override is not None or not slug or not self.db:
            return override
        row = self.db.get_podcast_row(slug)
        return resolve_window_ad_cap(self.db, (row or {}).get('id'))

    def _resolve_segment_action_map(self, slug: str) -> dict[str, str] | None:
        """Resolve the feed's category->action map once per detection run, for the
        merge seam to gate on.

        Returns None when slug or db is unavailable, so callers treat every
        category as the same action (merge everything within 3s).
        """
        if not slug or not self.db:
            return None
        try:
            return self.db.resolve_segment_actions(slug)
        except Exception as e:
            logger.warning(f"Could not resolve segment actions for {slug}: {e}")
            return None

    def _resolve_addressing_mode(self) -> str:
        """'segment_ids', 'random', or 'timestamps'. Unknown values coerce to
        'timestamps' (validated at point of use; env/DB can bypass the API)."""
        try:
            value = (self.db.get_setting('ad_addressing_mode') or '')
        except Exception:
            value = ''
        value = value.strip().lower()
        return value if value in ('segment_ids', 'random') else 'timestamps'

    def _effective_addressing_mode(self, slug: str = None, episode_id: str = None) -> tuple[str, str]:
        """Resolve the configured addressing mode and this run's effective mode.

        Returns ``(configured_mode, effective_mode)``. ``configured_mode`` is what
        ``_resolve_addressing_mode()`` returns. For 'random', ``effective_mode`` is
        one ``random.choice(('timestamps', 'segment_ids'))`` draw made here per
        call; ``detect_ads`` and ``run_verification_detection`` each call this
        once per pass, so pass 1 and verification are independent samples.
        Otherwise effective_mode == configured_mode.
        """
        configured_mode = self._resolve_addressing_mode()
        if configured_mode != 'random':
            return configured_mode, configured_mode
        effective_mode = random.choice(('timestamps', 'segment_ids'))
        logger.info(f"[{slug}:{episode_id}] Addressing mode: random -> {effective_mode}")
        return configured_mode, effective_mode

    @staticmethod
    def _format_transcript_lines(window_segments, addressing_mode, min_gap_callout: float = 1.5):
        if addressing_mode == 'segment_ids':
            transcript_lines = []
            # prefix each segment with its ID and display long gaps between segments
            prev_end, gap_displayed = None, False
            for seg in window_segments or []:
                gap = max(0, seg['start'] - prev_end) if prev_end is not None else -1
                if gap >= min_gap_callout:
                    transcript_lines.append(
                        f"[gap of {gap:.1f}s (no transcript, likely silence, jingle, or unintelligible speech)]"
                        if not gap_displayed
                        else f"[gap {gap:.1f}s]")
                    gap_displayed = True
                transcript_lines.append(f"[{seg['sid']}] {seg['text']}")
                prev_end = seg['end']
            return transcript_lines
        return [f"[{seg['start']:.1f}-{seg['end']:.1f}] {seg['text']}"
                for seg in timed_line_segments(window_segments)]

    @staticmethod
    def _align_numeric_edges_to_word_lines(ads, window_segments):
        aligned = []
        for ad in ads:
            updated = ad.copy()
            for edge in ('start', 'end'):
                value = finite_number(updated.get(edge))
                if value is None:
                    continue
                matches = [line[edge] for line in window_segments
                           if line.get('word_timed_line')
                           and finite_number(line.get(edge)) is not None
                           and (value == line[edge]
                                or value == float(f"{line[edge]:.1f}"))]
                if len(matches) == 1:
                    updated[edge] = matches[0]
                    updated[f'word_timed_{edge}'] = matches[0]
            if updated['end'] <= updated['start']:
                aligned.append(ad)
                continue
            invalidate_quote_alignment(updated)
            invalidate_word_timed_edges(updated)
            aligned.append(updated)
        return aligned

    def _build_detection_system_prompt(self, slug: str, addressing_mode: str = 'timestamps') -> str:
        """Compose the system prompt for detection window calls.

        Appends SHOW_SEGMENTS_PROMPT_SECTION to get_system_prompt() when the
        podcast opted in, after override resolution, so a customized system_prompt
        still gets the show-segments instructions. Appends
        SEGMENT_ID_SYSTEM_SECTION when ``addressing_mode`` is 'segment_ids', after
        the show-segments section so both layer independently.
        """
        prompt = self.get_system_prompt()
        if self._podcast_wants(slug, 'detect_show_segments', 'detect_show_segments'):
            prompt = f"{prompt}\n\n{SHOW_SEGMENTS_PROMPT_SECTION}"
        if self._podcast_wants(slug, 'snip_short_asks', 'snip_short_asks'):
            prompt = f"{prompt}\n\n{SHORT_ASKS_PROMPT_SECTION}"
        if addressing_mode == 'segment_ids':
            prompt = f"{prompt}{SEGMENT_ID_SYSTEM_SECTION}"
        return f"{prompt}{AD_QUOTE_ANCHOR_SECTION}"

    _HINT_TIER1_CAP = 12
    _HINT_SNIPPET_CHARS = 90

    def _build_known_pattern_hint(self, podcast_slug: str) -> str:
        """Known-sponsor block for the pass-1 prompt. Defined patterns get
        category + opening snippet; auto-learned contribute names only.
        Never includes spans or timestamps (pass 1 stays blind to stage 2)."""
        if not podcast_slug:
            return ""
        self._ensure_deps()
        try:
            patterns = self.db.get_ad_patterns(podcast_id=podcast_slug, for_matching=True)
            sponsor_categories = self.db.get_sponsor_segment_categories()
        except Exception as e:
            logger.warning(f"Could not fetch patterns for hint ({podcast_slug}): {e}")
            return ""
        junk = ('unknown', 'advertisement detected', '')
        tier1, tier1_keys, names = [], set(), {}
        for p in patterns:
            sponsor = p.get('sponsor')
            if sponsor:
                sponsor = prompt_sponsor_name(sponsor, p.get('sponsor_origin'))
                if sponsor is None:
                    continue
            key = (sponsor or '').strip().lower()
            if key in junk:
                continue
            if is_defined_pattern(p) and len(tier1) < self._HINT_TIER1_CAP:
                snippet = truncate(p.get('intro_text') or p.get('outro_text') or '', self._HINT_SNIPPET_CHARS)
                category = sponsor_categories.get(key) or p.get('category') or 'sponsor'
                line = f"- {sponsor} ({category} read)."
                if snippet:
                    line += f' Opens like: "{snippet}"'
                tier1.append(line)
                tier1_keys.add(key)
            names.setdefault(key, sponsor)
        if not names:
            return ""
        # A sponsor-level category still reaches the prompt when every pattern
        # naming it is auto-learned, which the tier above leaves nameless.
        categorized = [
            f"- {name} ({sponsor_categories[key]} read)."
            for key, name in sorted(names.items())
            if key in sponsor_categories and key not in tier1_keys
        ]
        leftovers = sorted(name for key, name in names.items() if key not in sponsor_categories)
        parts = []
        if tier1 or categorized:
            parts.append("Known recurring ads on this feed:\n" + "\n".join(tier1 + categorized))
        if leftovers:
            parts.append(f"Previously detected sponsors for this podcast: {', '.join(leftovers)}")
        parts.append("Reads for the sponsors above are ads on this feed; "
                     "report them with the stated category.")
        return "\n".join(parts) + "\n"

    def _apply_sponsor_segment_categories(self, ads, slug, episode_id):
        """Stamp the operator's per-sponsor segment category onto ads naming that sponsor."""
        if not ads or not self.db:
            return ads
        try:
            overrides = self.db.get_sponsor_segment_categories()
        except Exception as e:
            logger.warning(f"[{slug}:{episode_id}] Could not load sponsor categories: {e}")
            return ads
        for ad in ads:
            category = segment_category_for(ad.get('sponsor'), overrides)
            if category and ad.get('category') != category:
                logger.info(
                    f"[{slug}:{episode_id}] Sponsor category: {ad.get('sponsor')} "
                    f"{ad.get('category') or 'unset'} -> {category} "
                    f"@ {ad['start']:.1f}s-{ad['end']:.1f}s")
                ad['category'] = category
        return ads

    def _call_llm_for_window(self, *, model, system_prompt, prompt, llm_timeout,
                              max_retries, slug, episode_id, window_label, pass_name,
                              response_schema=AD_DETECTION_JSON_SCHEMA,
                              json_object_key='ads'):
        """Thin wrapper over utils.llm_call.call_llm_for_window with per-stage tunables.

        ``pass_name`` selects which config keys (DETECTION_* vs VERIFICATION_*)
        supply temperature/max_tokens/reasoning, and is forwarded to the LLM
        client for per-pass fallback flag scoping. ``response_schema`` is sent
        only where schema output is enabled; in json_object mode the prompt
        instead asks for the array wrapped as {json_object_key: [...]}.
        """
        phase = _phase_for_pass(pass_name)
        live = live_route_params(phase, model, llm_timeout, max_retries)
        provider, credential_slot, model = live.provider, live.credential_slot, live.model
        llm_timeout, max_retries = live.timeout, live.max_retries
        max_tokens, temperature, reasoning = resolve_stage_tunables(
            phase, provider=provider, model=model)
        response_format = schema_format_for(
            model, 'ad_detection', response_schema,
            'Ad segments detected in this window.', provider=provider)
        if response_format.get('type') == 'json_object':
            prompt = prompt + json_object_list_instruction(json_object_key)

        return call_llm_for_window(
            llm_client=self._client_for_pass(pass_name, live.route),
            model=model,
            system_prompt=system_prompt,
            prompt=prompt,
            llm_timeout=llm_timeout,
            max_retries=max_retries,
            max_tokens=max_tokens,
            temperature=temperature,
            reasoning_effort=reasoning,
            slug=slug,
            episode_id=episode_id,
            window_label=window_label,
            pass_name=pass_name,
            phase_key=phase,
            provider=provider,
            credential_slot=credential_slot,
            stage_tunable_prefix=phase,
            response_format=response_format,
        )

    def _process_single_window(self, *, window_idx, window, total_windows,
                                model, system_prompt, description_section,
                                podcast_name, episode_title,
                                audio_enforcer, audio_analysis,
                                llm_timeout, max_retries,
                                slug, episode_id, pass_name,
                                window_label_prefix, validate_timestamps,
                                recurrence_spans=None,
                                addressing_mode='timestamps',
                                episode_sponsors=None,
                                max_window_ad_seconds=None):
        """Run one window through prompt-build + LLM call + parse + filter.

        Returns a ``WindowResult``. Thread-safe: writes nothing to shared instance
        state; DB / token-accumulator side effects go through
        ``_call_llm_for_window``, which uses lock-protected helpers.

        ``recurrence_spans``: optional pass-1-only text-recurrence spans, rendered
        into a hint appended after ``audio_context`` when it overlaps this window.

        ``addressing_mode``: 'timestamps' (default, unchanged rendering) or
        'segment_ids', which switches the transcript line format and passes the
        mode to ``format_window_prompt`` so it swaps the window-context rules
        instead of appending a conflicting second set. This is the effective mode
        for the run (random already resolved by the caller); it is stamped onto the
        returned WindowResult with whether the window complied with its contract,
        for the compliance stats.
        """
        window_segments = window['segments']
        window_start = window['start']
        window_end = window['end']

        transcript_lines = self._format_transcript_lines(window_segments, addressing_mode)
        audio_context = audio_enforcer.format_for_window(
            audio_analysis, window_start, window_end
        ) if audio_enforcer else ""
        recurrence_context = format_recurrence_hint(
            recurrence_spans or [], window_start, window_end)

        prompt = format_window_prompt(
            podcast_name=podcast_name,
            episode_title=episode_title,
            description_section=description_section,
            transcript_lines=transcript_lines,
            window_index=window_idx,
            total_windows=total_windows,
            window_start=window_start,
            window_end=window_end,
            audio_context=audio_context + recurrence_context,
            addressing_mode=addressing_mode,
        )

        window_label = f"{window_label_prefix} {window_idx + 1}"
        logger.info(
            f"[{slug}:{episode_id}] {window_label}/{total_windows}: "
            f"{window_start/60:.1f}-{window_end/60:.1f}min, "
            f"{len(window_segments)} segments"
        )

        response, last_error = self._call_llm_for_window(
            model=model, system_prompt=system_prompt, prompt=prompt,
            llm_timeout=llm_timeout, max_retries=max_retries,
            slug=slug, episode_id=episode_id,
            window_label=window_label,
            pass_name=pass_name,
            response_schema=ad_detection_json_schema(
                addressing_mode, short_ask=SHORT_ASKS_PROMPT_SECTION in system_prompt),
        )
        if response is None:
            logger.error(
                f"[{slug}:{episode_id}] {window_label}/{total_windows} failed after all retries, "
                f"skipping (error: {last_error})"
            )
            return WindowResult(
                window_idx=window_idx,
                window_start=window_start,
                window_end=window_end,
                ads=[],
                raw_response=None,
                failed=True,
                last_error=last_error,
                addressing_mode=addressing_mode,
                compliant=None,
                loss_class=window_loss_class(last_error),
            )

        response_text = response.content
        raw_block = (
            f"=== Window {window_idx + 1} "
            f"({window_start/60:.1f}-{window_end/60:.1f}min) ===\n{response_text}"
        )

        preview = response_text[:500] + ('...' if len(response_text) > 500 else '')
        logger.info(
            f"[{slug}:{episode_id}] {window_label} LLM response ({len(response_text)} chars): {preview}"
        )

        # Compliance (random A/B tracking): whether the response honored the
        # effective mode's contract. segment_ids: used_ids (id fields returned at
        # all, even if some ads are later dropped). timestamps: extraction produced
        # a parseable ads array, valid empty included. See compliance_meta in
        # parse_ads_from_response.
        dropped_invalid_ref = 0
        # The adapter stamps its own diagnostics, so this holds whichever provider answered after failover.
        classifier_confirmed = (getattr(response, 'diagnostics', None) or {}).get('provider') == 'systemone'
        if addressing_mode == 'segment_ids':
            id_ads, used_ids = parse_id_ads_from_response(
                response_text, slug, episode_id,
                sponsor_service=self.sponsor_service)
            compliant = used_ids
            if used_ids:
                window_ads = resolve_segment_id_ads(
                    id_ads, window_segments, slug, episode_id,
                    sponsor_service=self.sponsor_service,
                    episode_sponsors=episode_sponsors,
                    classifier_confirmed=classifier_confirmed)
                # Everything resolve_segment_id_ads discarded referenced a segment
                # id absent from this window: the hallucination this mode exists to
                # catch, so count it rather than lose it in the yield number.
                ads_proposed = len(id_ads)
                dropped_invalid_ref = max(0, ads_proposed - len(window_ads))
            else:
                logger.warning(
                    f"[{slug}:{episode_id}] {window_label}: model ignored "
                    f"segment-id contract, falling back to timestamp parsing")
                window_ads = parse_ads_from_response(
                    response_text, slug, episode_id,
                    sponsor_service=self.sponsor_service,
                    episode_sponsors=episode_sponsors,
                    segments=window_segments,
                    classifier_confirmed=classifier_confirmed)
                ads_proposed = len(window_ads)
                if validate_timestamps:
                    window_ads = validate_ad_timestamps(
                        window_ads, window_segments, window_start, window_end)
        else:
            compliance_meta = {}
            window_ads = parse_ads_from_response(
                response_text, slug, episode_id,
                sponsor_service=self.sponsor_service,
                compliance_meta=compliance_meta,
                episode_sponsors=episode_sponsors,
                segments=window_segments,
                classifier_confirmed=classifier_confirmed)
            compliant = not compliance_meta['extraction_failed']
            ads_proposed = len(window_ads)
            if validate_timestamps:
                window_ads = validate_ad_timestamps(
                    window_ads, window_segments, window_start, window_end)

        window_ads = align_ad_quote_bounds(window_ads, window_segments)
        window_ads = self._align_numeric_edges_to_word_lines(
            window_ads, window_segments)
        dropped_out_of_window = 0
        dropped_too_long = 0
        valid_window_ads = []
        seen_start, seen_end = _window_seen_extent(
            window_segments, window_start, window_end)
        for ad in window_ads:
            # Judged on the raw span: an over-long proposal is refused, not
            # trimmed to the window edge until it fits.
            duration = float(ad['end']) - float(ad['start'])
            if duration > (max_window_ad_seconds or MAX_AD_DURATION_WINDOW):
                dropped_too_long += 1
                logger.warning(
                    f"[{slug}:{episode_id}] {window_label} rejected ad: "
                    f"{ad['start']:.1f}s-{ad['end']:.1f}s "
                    f"({duration:.0f}s) - too long"
                )
                continue
            if not (seen_start - MIN_OVERLAP_TOLERANCE <= float(ad['start'])
                    <= seen_end + MIN_OVERLAP_TOLERANCE):
                dropped_out_of_window += 1
                logger.warning(
                    f"[{slug}:{episode_id}] {window_label} rejected ad: "
                    f"{ad['start']:.1f}s-{ad['end']:.1f}s "
                    f"({duration:.0f}s) - outside window"
                )
                continue
            # Inside the placement tolerance an edge belongs to an ad that
            # straddles the window, and the cross-window merge re-unions it.
            # Past the tolerance the model is extrapolating: cut it back.
            clamped = _clamp_ad_to_window(ad, seen_start - MIN_OVERLAP_TOLERANCE,
                                          seen_end + MIN_OVERLAP_TOLERANCE)
            if clamped is not ad:
                logger.info(
                    f"[{slug}:{episode_id}] {window_label} clamped ad "
                    f"{ad['start']:.1f}s-{ad['end']:.1f}s to its window: "
                    f"{clamped['start']:.1f}s-{clamped['end']:.1f}s"
                )
            valid_window_ads.append(clamped)

        # Stamp the LLM origin before the window-dedup merge records members:
        # a member span saved with no stage reads as measured evidence later
        # and freezes the reviewer's boundary trims (issue #750).
        llm_stage = ('verification' if pass_name == PASS_AD_DETECTION_2
                     else 'claude')
        short_asks_on = SHORT_ASKS_PROMPT_SECTION in system_prompt
        for ad in valid_window_ads:
            stamp_short_ask(ad, short_asks_on)
            ad.setdefault('detection_stage', llm_stage)
            # Mode is drawn per pass, so stamp per ad; llm_* are the pre-snap bounds.
            ad.setdefault('addressing_mode', addressing_mode)
            ad.setdefault('llm_start', ad['start'])
            ad.setdefault('llm_end', ad['end'])

        logger.info(
            f"[{slug}:{episode_id}] {window_label} found {len(valid_window_ads)} ads"
        )

        return WindowResult(
            window_idx=window_idx,
            window_start=window_start,
            window_end=window_end,
            ads=valid_window_ads,
            raw_response=raw_block,
            failed=False,
            last_error=None,
            transcript_excerpt='\n'.join(transcript_lines) if addressing_mode == 'timestamps' else '',
            window_segments=window_segments,
            addressing_mode=addressing_mode,
            compliant=compliant,
            ads_proposed=ads_proposed,
            dropped_invalid_ref=dropped_invalid_ref,
            dropped_out_of_window=dropped_out_of_window,
            dropped_too_long=dropped_too_long,
        )

    def _run_windows(self, windows, *, max_workers, progress_callback,
                     progress_base, progress_range, worker=None,
                     fail_fast=False, stop_when=None, **kwargs):
        """Execute one of the window loops sequentially or via thread pool.

        Returns the WindowResults in window-position order regardless of
        completion order.

        ``worker`` is the per-window callable (defaults to
        ``_process_single_window``); it receives ``window_idx``, ``window``,
        ``total_windows`` plus ``**kwargs`` and must return a WindowResult.

        ``progress_callback(stage, percent)`` is invoked once per completed
        window, stepping percent from ``progress_base`` through
        ``progress_base + progress_range``. A lock stops re-entrant calls from
        parallel workers corrupting the displayed count.

        ``fail_fast=True`` (keep-content path): on the first failed WindowResult,
        cancel not-yet-started windows and return early with the failure recorded.
        The caller aborts the whole run on any failure, so dispatching the rest
        only burns tokens (up to concurrency-x during an outage). In-flight
        windows may complete but are not waited on; positions never run or
        collected stay None. Default False leaves detection/verification unchanged.

        ``stop_when(failed_results)`` is asked after each failed window; True stops dispatching and
        returns only the windows that ran.
        """
        total = len(windows)
        if total == 0:
            return []

        progress_lock = threading.Lock()
        completed = [0]

        def _report_progress():
            if not progress_callback:
                return
            with progress_lock:
                completed[0] += 1
                done = completed[0]
            percent = progress_base + int((done / total) * progress_range)
            try:
                progress_callback(f"detecting:{done}/{total}", percent)
            except STOP_EXCEPTIONS:
                raise
            except Exception as e:
                logger.warning(f"progress_callback raised: {e}")

        if worker is None:
            worker = self._process_single_window

        stop_event = threading.Event()

        def _run_one(idx):
            raise_if_cancelled()
            with window_stop_signal(stop_event):
                return worker(
                    window_idx=idx, window=windows[idx], total_windows=total, **kwargs
                )

        # max_workers=1 preserves the original sequential semantics exactly,
        # including any per-call ordering side effects, since no executor
        # spins up.
        if max_workers <= 1:
            results = []
            failed_results = []
            for i in range(total):
                res = _run_one(i)
                results.append(res)
                _report_progress()
                if fail_fast and res.failed:
                    break
                if res.failed:
                    failed_results.append(res)
                    if stop_when and stop_when(failed_results):
                        break
            return results

        ordered = [None] * total
        failed_results = []
        with ThreadPoolExecutor(max_workers=max_workers,
                                thread_name_prefix='addet-window') as executor:
            futures = {executor.submit(run_in_worker_thread(_run_one), i): i
                       for i in range(total)}
            for fut in as_completed(futures):
                i = futures[fut]
                try:
                    ordered[i] = fut.result()
                    _report_progress()
                except STOP_EXCEPTIONS:
                    stop_event.set()
                    for pending in futures:
                        pending.cancel()
                    raise
                if fail_fast and ordered[i].failed:
                    # Queued windows must not dispatch; in-flight ones finish
                    # on executor exit but are not collected.
                    for pending in futures:
                        pending.cancel()
                    break
                if ordered[i].failed:
                    failed_results.append(ordered[i])
                    if stop_when and stop_when(failed_results):
                        stop_event.set()
                        for pending in futures:
                            pending.cancel()
                        break
        if stop_when:
            # In-flight windows finished on executor exit; keep them so a hold one raised still defers the episode.
            for fut, i in futures.items():
                if ordered[i] is None and fut.done() and not fut.cancelled():
                    ordered[i] = fut.result()
            return [res for res in ordered if res is not None]
        return ordered

    def _sweep_lost_windows(self, *, windows, lost_results, worker_kwargs,
                            slug, episode_id):
        """Retry windows lost to a transient outage after the breaker clears, via
        the same parallel path the main pass uses. Returns ``(recovered,
        hold_error)``: ``recovered`` is the non-failed WindowResults; ``hold_error``
        is a rate-limit hold met mid-sweep."""
        total_windows = len(windows)
        client = self._client_for_pass(worker_kwargs['pass_name'])
        retry_after = getattr(client, 'circuit_retry_after', None)
        remaining = retry_after() if callable(retry_after) else None
        if remaining is not None and remaining > 0 and not _wait_past_breaker_cooldown(remaining):
            return [], None

        recovered = []
        hold_error = None

        def _sweep_one(idx):
            return self._process_single_window(
                window_idx=idx, window=windows[idx], total_windows=total_windows,
                **worker_kwargs)

        def _handle(idx, fetch_result):
            nonlocal hold_error
            try:
                result = fetch_result()
            except ProviderRateLimitedError as e:
                logger.warning(
                    f"[{slug}:{episode_id}] Sweep: window {idx + 1}/{total_windows} "
                    "hit a rate-limit hold; deferring the episode"
                )
                if hold_error is None:
                    hold_error = e
                return
            if result.failed and isinstance(result.last_error, ProviderRateLimitedError):
                logger.warning(
                    f"[{slug}:{episode_id}] Sweep: window {idx + 1}/{total_windows} "
                    "hit a rate-limit hold; deferring the episode"
                )
                if hold_error is None:
                    hold_error = result.last_error
                return
            if not result.failed:
                logger.info(
                    f"[{slug}:{episode_id}] Window {idx + 1}/{total_windows} "
                    "recovered on sweep"
                )
                recovered.append(result)

        max_workers = min(_resolve_parallel_windows(), len(lost_results))
        if max_workers <= 1:
            for lost in lost_results:
                idx = lost.window_idx
                _handle(idx, lambda idx=idx: _sweep_one(idx))
                if hold_error is not None:
                    break
        else:
            # All lost windows are already dispatched once submitted, so a
            # hold surfacing on one future does not stop the others that are
            # in flight; whatever they recover is still collected below.
            with ThreadPoolExecutor(max_workers=max_workers,
                                    thread_name_prefix='addet-sweep') as executor:
                futures = {
                    executor.submit(run_in_worker_thread(_sweep_one), lost.window_idx):
                        lost.window_idx
                    for lost in lost_results
                }
                for fut in as_completed(futures):
                    try:
                        _handle(futures[fut], fut.result)
                    except STOP_EXCEPTIONS:
                        for pending in futures:
                            pending.cancel()
                        raise

        if hold_error is not None:
            return recovered, hold_error
        logger.warning(
            f"[{slug}:{episode_id}] Sweep: {len(recovered)} of "
            f"{len(lost_results)} lost windows recovered"
        )
        return recovered, None

    def _run_detection_pass(self, windows, *, pass_label, model, system_prompt,
                            description_section, podcast_name, episode_title,
                            audio_analysis, progress_callback,
                            progress_base, progress_range, slug, episode_id,
                            pass_name, window_label_prefix, validate_timestamps,
                            action_map=None, category_repair_enabled=False,
                            recurrence_spans=None, addressing_mode='timestamps',
                            episode_sponsors=None, max_window_ad_seconds=None):
        """Shared window orchestration for the detection and verification passes.

        Runs every window through ``_run_windows``, merges results in window order
        (window_idx restores transcript-time order after out-of-order futures),
        and deduplicates across windows.

        ``pass_label`` is 'Detection' or 'Verification'; its lowercase form is
        used in the failure log and the all-windows-failed envelope.

        ``action_map``, when given, gates window-boundary dedup so detections whose
        categories resolve to different actions are never fused (see
        ``deduplicate_window_ads``). None merges everything within the threshold.

        ``category_repair_enabled``: when True, a window with an ad missing
        "category" gets one follow-up LLM call for just those categories (see
        ``_repair_window_categories``). False makes no extra calls.

        ``recurrence_spans``: optional pass-1-only text-recurrence spans forwarded
        to ``_process_single_window``; other passes (e.g. verification) leave None.

        ``addressing_mode``: forwarded to ``_process_single_window``. Defaults to
        'timestamps', which renders exactly as before addressing modes existed.

        Returns ``(final_ads, all_raw_responses, failed_windows, failure_response,
        category_missing, category_total, category_repaired, window_losses,
        addressing)``. ``window_losses`` tallies failed windows by loss class;
        ``failure_response`` is the all-windows-failed envelope the caller must
        return as-is, or None. ``category_missing``/``category_total`` count raw
        LLM markers still missing "category" across non-failed windows before
        dedup, after repair ran; ``category_repaired`` is how many repair
        resolved. ``addressing`` is this pass's AddressingStats sample: failed
        windows are excluded and yield counters cover only judged windows.
        """
        all_raw_responses = []
        all_window_ads = []
        all_window_ids = []
        failed_windows = 0
        window_losses = {}
        last_error = None
        provider_error = None
        live = live_route_params(_phase_for_pass(pass_name))
        llm_timeout, max_retries = live.timeout, live.max_retries

        # Instantiate audio signal formatter if audio analysis available
        audio_enforcer = None
        if audio_analysis:
            audio_enforcer = AudioEnforcer()

        # Process windows (sequential when concurrency=1; otherwise
        # via ThreadPoolExecutor up to AD_DETECTION_PARALLEL_WINDOWS_MAX).
        parallel_windows = _resolve_parallel_windows()
        if parallel_windows > 1:
            logger.info(
                f"[{slug}:{episode_id}] {pass_label} running {len(windows)} windows "
                f"with concurrency={parallel_windows}"
            )

        max_failed_ratio = _resolve_max_failed_window_ratio()

        stopped_early = False

        def _pass_is_lost(failed_results):
            """True once the pass fails whatever the remaining windows return."""
            nonlocal stopped_early
            if any(isinstance(r.last_error, ProviderRateLimitedError) for r in failed_results):
                stopped_early = True
            elif len(failed_results) / len(windows) > max_failed_ratio:
                # Transient 5xx and connectivity losses may still recover in the sweep below.
                stopped_early = any(
                    (r.loss_class or window_loss_class(r.last_error))
                    not in (LOSS_SERVER_ERROR, LOSS_CONNECTIVITY) for r in failed_results)
            return stopped_early

        window_results = self._run_windows(
            windows,
            max_workers=parallel_windows,
            stop_when=_pass_is_lost,
            progress_callback=progress_callback,
            progress_base=progress_base,
            progress_range=progress_range,
            model=model,
            system_prompt=system_prompt,
            description_section=description_section,
            podcast_name=podcast_name,
            episode_title=episode_title,
            audio_enforcer=audio_enforcer,
            audio_analysis=audio_analysis,
            llm_timeout=llm_timeout,
            max_retries=max_retries,
            slug=slug,
            episode_id=episode_id,
            pass_name=pass_name,
            window_label_prefix=window_label_prefix,
            validate_timestamps=validate_timestamps,
            recurrence_spans=recurrence_spans,
            addressing_mode=addressing_mode,
            episode_sponsors=episode_sponsors,
            max_window_ad_seconds=max_window_ad_seconds,
        )

        category_repaired = 0
        hold_error = None
        addressing = AddressingStats()

        def _merge_window_result(result):
            """Fold a non-failed WindowResult into the pass totals; returns True when
            category repair hit a rate-limit hold (addressing stats already counted)."""
            nonlocal category_repaired, hold_error
            if result.compliant is not None:
                addressing.windows_judged += 1
                if result.compliant:
                    addressing.windows_compliant += 1
                addressing.ads_proposed += result.ads_proposed
                addressing.ads_kept += len(result.ads)
                addressing.dropped_invalid_ref += result.dropped_invalid_ref
                addressing.dropped_out_of_window += result.dropped_out_of_window
                addressing.dropped_too_long += result.dropped_too_long
            if category_repair_enabled:
                # _repair_window_categories no-ops when nothing here is
                # missing a category; checking first would just scan `ads`
                # twice for the same answer.
                window_label = f"{window_label_prefix} {result.window_idx + 1}"
                try:
                    category_repaired += self._repair_window_categories(
                        ads=result.ads,
                        transcript_excerpt=result.transcript_excerpt,
                        window_segments=result.window_segments,
                        model=model,
                        llm_timeout=llm_timeout,
                        max_retries=max_retries,
                        slug=slug,
                        episode_id=episode_id,
                        window_label=window_label,
                        pass_name=pass_name,
                    )
                except ProviderRateLimitedError as e:
                    # Same rule as a held window: the hold defers the episode.
                    hold_error = e
                    return True
            if result.raw_response:
                all_raw_responses.append(result.raw_response)
            all_window_ads.extend(result.ads)
            all_window_ids.extend([result.window_idx] * len(result.ads))

        loss_by_idx = {}
        for result in window_results:
            if result.failed:
                failed_windows += 1
                loss = result.loss_class or window_loss_class(result.last_error)
                window_losses[loss] = window_losses.get(loss, 0) + 1
                loss_by_idx[result.window_idx] = loss
                last_error = result.last_error
                status = getattr(result.last_error, 'status_code', None)
                if (provider_error is None
                        and is_permanent_request_rejection_status(status)):
                    provider_error = result.last_error
                # A held 429 in ANY window defers the whole episode (#696):
                # proceeding with the surviving windows would silently skip
                # the throttled span from ad coverage.
                if isinstance(result.last_error, ProviderRateLimitedError):
                    hold_error = result.last_error
                continue
            if _merge_window_result(result):
                break

        # An early stop leaves windows never sent; they are reported apart from the failed ones.
        not_sent = len(windows) - len(window_results) if stopped_early else 0
        if not_sent > 0:
            logger.warning(
                f"[{slug}:{episode_id}] {pass_label} stopped early: "
                f"{not_sent} of {len(windows)} windows not sent, the pass can no longer succeed"
            )

        # A window lost to a transient outage (5xx/connectivity) is worth one
        # more try once the breaker clears; other loss classes would not.
        if hold_error is None and 0 < failed_windows < len(windows):
            lost_results = [r for r in window_results if r.failed]
            if all(loss in (LOSS_SERVER_ERROR, LOSS_CONNECTIVITY)
                  for loss in loss_by_idx.values()):
                worker_kwargs = dict(
                    model=model, system_prompt=system_prompt,
                    description_section=description_section,
                    podcast_name=podcast_name, episode_title=episode_title,
                    audio_enforcer=audio_enforcer, audio_analysis=audio_analysis,
                    llm_timeout=llm_timeout, max_retries=max_retries,
                    slug=slug, episode_id=episode_id, pass_name=pass_name,
                    window_label_prefix=window_label_prefix,
                    validate_timestamps=validate_timestamps,
                    recurrence_spans=recurrence_spans,
                    addressing_mode=addressing_mode,
                    episode_sponsors=episode_sponsors,
                    max_window_ad_seconds=max_window_ad_seconds,
                )
                recovered_results, sweep_hold_error = self._sweep_lost_windows(
                    windows=windows, lost_results=lost_results,
                    worker_kwargs=worker_kwargs, slug=slug, episode_id=episode_id)
                for result in recovered_results:
                    failed_windows -= 1
                    old_loss = loss_by_idx[result.window_idx]
                    window_losses[old_loss] -= 1
                    if window_losses[old_loss] == 0:
                        del window_losses[old_loss]
                    if _merge_window_result(result):
                        break
                if sweep_hold_error is not None:
                    hold_error = sweep_hold_error

        if failed_windows > 0:
            logger.warning(
                f"[{slug}:{episode_id}] {failed_windows}/{len(windows)} windows "
                f"failed during {pass_label.lower()}"
            )
        if hold_error is not None:
            failure = _windows_failed_response(
                pass_label.lower(), failed_windows, len(windows),
                hold_error, model, window_losses, not_sent=not_sent)
            return ([], all_raw_responses, failed_windows, failure,
                    0, 0, 0, window_losses, AddressingStats())

        failure_ratio = failed_windows / len(windows) if windows else 0.0
        if not_sent or failed_windows >= len(windows) or (
                failure_ratio > max_failed_ratio):
            failure = _windows_failed_response(
                pass_label.lower(), failed_windows, len(windows),
                provider_error or last_error, model, window_losses, not_sent=not_sent)
            return ([], all_raw_responses, failed_windows, failure,
                    0, 0, 0, window_losses, AddressingStats())

        # Raw LLM markers with no "category": the merge seam leaves these
        # unset, so this counts what stays uncategorized end to end.
        category_total = len(all_window_ads)
        category_missing = sum(1 for ad in all_window_ads if 'category' not in ad)

        # Deduplicate ads across windows
        self._apply_sponsor_segment_categories(all_window_ads, slug, episode_id)
        final_ads = deduplicate_window_ads(all_window_ads, action_map=action_map,
                                           window_ids=all_window_ids)
        return (final_ads, all_raw_responses, failed_windows, None,
                category_missing, category_total, category_repaired,
                window_losses, addressing)

    def _repair_window_categories(self, *, ads, transcript_excerpt, model,
                                   llm_timeout, max_retries, slug, episode_id,
                                   window_label, pass_name=PASS_AD_DETECTION_1,
                                   window_segments=None):
        """One follow-up LLM call asking only for categories on ``ads`` missing one
        (prompt wording alone left most detections category-less on real episodes).

        Mutates ``ads`` in place, setting 'category' on entries the response
        resolves, and returns how many were repaired. Never raises: what it
        cannot repair stays uncategorized.
        """
        missing = [(i, ad) for i, ad in enumerate(ads) if 'category' not in ad]
        if not missing:
            return 0

        if not transcript_excerpt and window_segments:
            transcript_excerpt = '\n'.join(
                self._format_transcript_lines(window_segments, 'timestamps'))
        system_prompt, prompt = format_category_repair_prompt(transcript_excerpt, missing)
        phase = _phase_for_pass(pass_name)
        live = live_route_params(phase, model, llm_timeout, max_retries)
        provider, credential_slot, model = live.provider, live.credential_slot, live.model
        llm_timeout, max_retries = live.timeout, live.max_retries

        response, error = call_llm(
            llm_client=self._client_for_pass(pass_name, live.route),
            model=model,
            system_prompt=system_prompt,
            prompt=prompt,
            llm_timeout=llm_timeout,
            max_retries=max_retries,
            max_tokens=CATEGORY_REPAIR_MAX_TOKENS,
            slug=slug,
            episode_id=episode_id,
            call_label=f"{window_label} category repair",
            phase_key=phase,
            provider=provider,
            credential_slot=credential_slot,
            response_format=schema_format_for(
                model, 'segment_categories', CATEGORY_REPAIR_JSON_SCHEMA,
                'Category for each listed segment.',
                allow_provider_schema=True, provider=provider),
        )
        if response is None:
            # A rate-limit hold is queue-wide state, not a degraded window.
            if isinstance(error, ProviderRateLimitedError):
                raise error
            logger.warning(
                f"[{slug}:{episode_id}] {window_label} category repair call "
                f"failed, leaving {len(missing)} ad(s) uncategorized: {error}"
            )
            return 0

        resolved = parse_category_repair_response(response.content)
        repaired = 0
        for i, ad in missing:
            category = resolved.get(i)
            if category:
                ad['category'] = category
                repaired += 1
        if repaired < len(missing):
            logger.debug(
                f"[{slug}:{episode_id}] {window_label} category repair "
                f"resolved {repaired}/{len(missing)}"
            )
        if repaired == 0 and response.content:
            # No entries parsed and none rejected: the response is not the
            # shape asked for. Only Anthropic enforces the schema, so log what
            # arrived rather than reporting a bare zero.
            logger.warning(
                f"[{slug}:{episode_id}] {window_label} category repair "
                f"returned nothing usable for {len(missing)} segment(s); "
                f"raw response: {response.content[:300]!r}"
            )
        return repaired

    def detect_ads(self, segments: list[dict], podcast_name: str = "Unknown",
                   episode_title: str = "Unknown", slug: str = None,
                   episode_id: str = None, episode_description: str = None,
                   podcast_description: str = None,
                   detection_notes: str = None,
                   progress_callback=None,
                   audio_analysis=None,
                   positional_prior_hint: str = "",
                   recurrence_spans: list | None = None,
                   episode_sponsors: EpisodeSponsors | None = None,
                   action_map: dict[str, str] | None = None,
                   max_window_ad_seconds: float | None = None) -> dict | None:
        """Detect ad segments using Claude API with sliding window approach.

        Processes transcript in overlapping windows to ensure ads at chunk
        boundaries are not missed. Windows are 10 minutes with 3 minute overlap.

        Args:
            podcast_description: Podcast-level description for context
            progress_callback: Optional callback(stage, percent) to report progress
            positional_prior_hint: Pre-rendered learned ad-position scrutiny
                                   hint for the per-window prompt (issue #360)
            recurrence_spans: Optional cross-episode text-recurrence spans,
                                   rendered per-window.
            episode_sponsors: Matchers for sponsors already known for this
                              episode; a long window naming one passes the content gate.
            action_map: Caller-resolved category actions; resolved here when None.
            max_window_ad_seconds: Longest single window detection kept; None resolves the feed cap.
        """
        if not self._has_credential('detection'):
            logger.warning("Skipping ad detection - no API key")
            return {"ads": [], "status": "failed", "error": "No API key", "retryable": False,
                    "credential_not_configured": True}

        if not segments:
            logger.warning(f"[{slug}:{episode_id}] No transcript segments, skipping ad detection")
            return {"ads": [], "status": "no_segments", "error": "Empty transcript"}

        try:
            self.initialize_client()

            # Pre-detect non-English segments as automatic ads (DAI in other languages)
            foreign_language_ads = self._detect_foreign_language_ads(segments, slug, episode_id)
            if foreign_language_ads:
                logger.info(f"[{slug}:{episode_id}] Auto-detected {len(foreign_language_ads)} "
                           f"non-English segments as ads")

            # Resolved once per run, before windowing: 'segment_ids' stamps a global
            # index onto every segment so create_windows keeps per-window references.
            # 'random' draws its effective mode here too (see
            # _effective_addressing_mode).
            configured_mode, addressing_mode = self._effective_addressing_mode(
                slug=slug, episode_id=episode_id)
            detection_segments = timed_line_segments(segments)
            if addressing_mode == 'segment_ids':
                for sid, seg in enumerate(detection_segments):
                    seg['sid'] = sid

            # Create overlapping windows from transcript
            windows = create_windows(detection_segments)
            total_duration = segments[-1]['end']

            win_size = get_stage_tunable('window_size_seconds')
            win_overlap = get_stage_tunable('window_overlap_seconds')
            logger.info(f"[{slug}:{episode_id}] Processing {len(windows)} windows "
                       f"({win_size/60:.0f}min size, {win_overlap/60:.0f}min overlap) "
                       f"for {total_duration/60:.1f}min episode")

            # Get prompts and model
            system_prompt = self._build_detection_system_prompt(slug, addressing_mode)
            model = self.get_model()

            logger.info(f"[{slug}:{episode_id}] Using model: {model}")
            log_assembled_system_prompt(slug, episode_id, system_prompt)

            # Prepare description section (shared across windows)
            description_section = ""
            podcast_description = scrub_description(podcast_description, max_length=800)
            if podcast_description:
                description_section = f"Podcast Description:\n{podcast_description}\n\n"
                logger.info(f"[{slug}:{episode_id}] Including scrubbed podcast description ({len(podcast_description)} chars)")
            description_section += format_detection_notes_block(detection_notes)

            episode_description = scrub_description(episode_description, max_length=4000)
            if episode_description:
                description_section += f"Episode Description (this describes the actual content topics discussed; it may also list episode sponsors):\n{episode_description}\n"
                logger.info(f"[{slug}:{episode_id}] Including scrubbed episode description ({len(episode_description)} chars)")

            # Add podcast-specific known-pattern hint from ad_patterns
            sponsor_history = self._build_known_pattern_hint(slug)
            if sponsor_history:
                description_section += sponsor_history
                logger.info(f"[{slug}:{episode_id}] Including known-pattern hint: {sponsor_history.strip()}")

            # Add learned ad-break position hint (issue #360 experiment)
            if positional_prior_hint:
                description_section += positional_prior_hint
                logger.info(f"[{slug}:{episode_id}] Including positional prior hint: "
                            f"{positional_prior_hint.splitlines()[0]}")

            # Resolved once per run, before the window pass, so deduplicate_window_ads
            # can gate on it: window-boundary dedup is where a categorized detection
            # could be fused into an uncategorized one and lose its category.
            if action_map is None:
                action_map = self._resolve_segment_action_map(slug)

            # Gates the category repair pass and category-miss warning on whether
            # per-category actions are configured for this feed. Checks system_prompt
            # for SHOW_SEGMENTS_PROMPT_SECTION to avoid a second DB call.
            show_segments_enabled = SHOW_SEGMENTS_PROMPT_SECTION in system_prompt
            segment_categories_configured = show_segments_enabled or (
                action_map is not None
                and any(action != DEFAULT_SEGMENT_ACTION
                        for action in action_map.values())
            )

            (final_ads, all_raw_responses, failed_windows, failure,
             category_missing, category_total, category_repaired,
             window_losses, addressing) = self._run_detection_pass(
                windows,
                pass_label='Detection',
                model=model,
                system_prompt=system_prompt,
                description_section=description_section,
                podcast_name=podcast_name,
                episode_title=episode_title,
                audio_analysis=audio_analysis,
                progress_callback=progress_callback,
                progress_base=50,
                progress_range=30,
                slug=slug,
                episode_id=episode_id,
                pass_name=PASS_AD_DETECTION_1,
                window_label_prefix='Window',
                validate_timestamps=True,
                action_map=action_map,
                category_repair_enabled=segment_categories_configured,
                recurrence_spans=recurrence_spans,
                addressing_mode=addressing_mode,
                episode_sponsors=episode_sponsors,
                max_window_ad_seconds=self._window_ad_cap(slug, max_window_ad_seconds),
            )
            if failure is not None:
                return failure

            if category_repaired > 0:
                logger.info(
                    f"[{slug}:{episode_id}] Category repair pass resolved "
                    f"{category_repaired} missing segment categor"
                    f"{'y' if category_repaired == 1 else 'ies'} via follow-up call"
                )

            if segment_categories_configured and category_missing > 0:
                repair_note = (
                    f" (the repair pass resolved {category_repaired} of "
                    f"{category_repaired + category_missing} originally missing)"
                    if category_repaired > 0 else ""
                )
                logger.warning(
                    f"[{slug}:{episode_id}] {category_missing} of {category_total} "
                    f"LLM detections still returned no category after the repair "
                    f"pass{repair_note}; all defaulted to sponsor. "
                    f"Per-category actions may not apply as configured."
                )

            # Merge in foreign language ads (auto-detected non-English segments)
            if foreign_language_ads:
                final_ads = self._merge_detection_results(
                    final_ads + foreign_language_ads, segments=segments,
                    action_map=action_map, podcast_name=podcast_name)
                logger.info(f"[{slug}:{episode_id}] Merged {len(foreign_language_ads)} foreign language ads")

            total_ad_time = sum(ad['end'] - ad['start'] for ad in final_ads)
            logger.info(f"[{slug}:{episode_id}] Total after dedup: {len(final_ads)} ads ({total_ad_time/60:.1f} min)")

            for ad in final_ads:
                logger.info(f"[{slug}:{episode_id}] Ad: {ad['start']:.1f}s-{ad['end']:.1f}s "
                           f"({ad['end']-ad['start']:.0f}s) end_text='{(ad.get('end_text') or '')[:50]}'")

            # Addressing-mode sample (random addressing mode A/B tracking).
            # Only recorded when at least one window was judged; never
            # allowed to fail the pass.
            self._record_addressing_sample(
                slug, episode_id, 'detection', configured_mode, addressing_mode, addressing)

            return {
                "ads": final_ads,
                "status": "success",
                "raw_response": "\n\n".join(all_raw_responses),
                "prompt": f"Processed {len(windows)} windows",
                "model": model,
                "windows_total": len(windows),
                "windows_failed": failed_windows,
                "windows_failure_classes": window_losses,
            }

        except STOP_EXCEPTIONS:
            raise
        except Exception as e:
            logger.error(f"[{slug}:{episode_id}] Ad detection failed: {e}")
            return {"ads": [], "status": "failed", "error": redact_log_text(str(e)),
                    "retryable": is_retryable_error(e),
                    "model_not_configured": isinstance(e, ModelNotConfiguredError)}

    def _record_addressing_sample(self, slug, episode_id, stage, configured_mode,
                                  addressing_mode, addressing):
        """Log the addressing-mode A/B sample when a window was judged; never fails the pass."""
        if addressing.windows_judged <= 0:
            return
        try:
            self.db.record_addressing_log(
                slug, episode_id, stage, configured_mode,
                addressing_mode,
                addressing.windows_judged,
                addressing.windows_compliant,
                ads_proposed=addressing.ads_proposed,
                ads_kept=addressing.ads_kept,
                ads_dropped_invalid_ref=addressing.dropped_invalid_ref,
                ads_dropped_out_of_window=addressing.dropped_out_of_window,
                ads_dropped_too_long=addressing.dropped_too_long)
        except Exception as e:
            logger.warning(f"[{slug}:{episode_id}] addressing log write failed: {e}")

    def _process_keep_content_window(self, *, window_idx, window, total_windows,
                                     model, podcast_name, episode_title,
                                     description_section, llm_timeout,
                                     max_retries, slug, episode_id):
        """Run one keep-content window: prompt + LLM call + content-span parse.

        Returns a WindowResult whose ``ads`` holds the window-clamped content
        spans. Thread-safe: writes nothing to shared instance state.
        """
        transcript_lines = [
            f"[{s['start']:.1f}-{s['end']:.1f}] {s['text']}"
            for s in window['segments']
        ]
        prompt = format_window_prompt(
            podcast_name=podcast_name, episode_title=episode_title,
            description_section=description_section,
            transcript_lines=transcript_lines,
            window_index=window_idx, total_windows=total_windows,
            window_start=window['start'], window_end=window['end'],
            audio_context="",
        )
        response, last_error = self._call_llm_for_window(
            model=model, system_prompt=CONTENT_SYSTEM_PROMPT, prompt=prompt,
            llm_timeout=llm_timeout, max_retries=max_retries,
            slug=slug, episode_id=episode_id,
            window_label=f"Content {window_idx + 1}", pass_name=PASS_AD_DETECTION_1,
            json_object_key='content',
        )
        win_start, win_end = window['start'], window['end']
        if not response:
            return WindowResult(
                window_idx=window_idx, window_start=win_start,
                window_end=win_end, ads=[], raw_response=None,
                failed=True, last_error=last_error,
            )
        obj, _ = extract_json_object(response.content, slug, episode_id)
        items = obj.get('content') if isinstance(obj, dict) else None
        if not isinstance(items, list):
            items, _method = extract_json_ads_array(response.content, slug, episode_id)
        spans = []
        for item in items or []:
            try:
                s, e = float(item.get('start')), float(item.get('end'))
            except (TypeError, ValueError, AttributeError):
                continue
            # Clamp to this window's bounds and drop spans outside it: a
            # window-relative timestamp from a later window would land in the
            # episode head, masking that the window's real content went unlabeled.
            s = max(win_start, s)
            e = min(win_end, e)
            if e > s:
                spans.append({'start': s, 'end': e})
        # Per-window content count surfaces which window under-labeled when
        # the gates later reject the inversion.
        logger.info(
            f"[{slug}:{episode_id}] keep-content window {window_idx + 1}/{total_windows} "
            f"({win_start / 60:.1f}-{win_end / 60:.1f}min): {len(spans)} content span(s)")
        return WindowResult(
            window_idx=window_idx, window_start=win_start, window_end=win_end,
            ads=spans, raw_response=None, failed=False, last_error=None,
        )

    def _detect_keep_content_ads(self, segments, *, model, slug, episode_id,
                                 podcast_name, episode_title, description_section,
                                 llm_timeout, max_retries):
        """Keep-content mode: label show content, invert to ad spans.

        Returns the inverted ad list, or None if the content pass produced no
        spans or the safety gates failed (the caller then falls back to blacklist
        detection rather than risk deleting real show audio).
        """
        windows = create_windows(segments)
        total_duration = segments[-1]['end'] if segments else 0

        # Same parallel window runner as the blacklist detection pass;
        # concurrency=1 preserves the original sequential semantics.
        parallel_windows = _resolve_parallel_windows()
        if parallel_windows > 1:
            logger.info(
                f"[{slug}:{episode_id}] keep-content running {len(windows)} windows "
                f"with concurrency={parallel_windows}")
        # fail_fast: one failed window already aborts the whole inversion
        # below, so dispatching the remaining windows would only burn tokens.
        window_results = self._run_windows(
            windows,
            max_workers=parallel_windows,
            progress_callback=None,
            progress_base=0,
            progress_range=0,
            fail_fast=True,
            worker=self._process_keep_content_window,
            model=model,
            podcast_name=podcast_name,
            episode_title=episode_title,
            description_section=description_section,
            llm_timeout=llm_timeout,
            max_retries=max_retries,
            slug=slug,
            episode_id=episode_id,
        )

        content_spans = []
        for idx, result in enumerate(window_results):
            # A failed window means we don't know what is content there; cutting its
            # complement could delete real show audio the aggregate coverage gate
            # would not catch. Abort the inversion and fall back to blacklist. None
            # (cancelled/uncollected by fail_fast) aborts the same way.
            if result is None or result.failed:
                logger.warning(
                    f"[{slug}:{episode_id}] keep-content window {idx + 1} "
                    f"returned no response; aborting to blacklist")
                return None
            content_spans.extend(result.ads)

        ads, info = invert_content_to_ads(
            content_spans, total_duration,
            edge_pad=KEEP_CONTENT_EDGE_PAD_SECONDS, min_gap=KEEP_CONTENT_MIN_GAP_SECONDS,
            min_coverage=KEEP_CONTENT_MIN_COVERAGE,
            max_removed_fraction=KEEP_CONTENT_MAX_REMOVED_FRACTION,
            min_ad_seconds=KEEP_CONTENT_MIN_AD_SECONDS,
            max_single_ad_fraction=KEEP_CONTENT_MAX_SINGLE_AD_FRACTION,
            max_single_ad_seconds=KEEP_CONTENT_MAX_SINGLE_AD_SECONDS,
        )
        if ads is None:
            logger.warning(
                f"[{slug}:{episode_id}] keep-content gates failed: gate={info['failed_gate']} "
                f"raw_spans={len(content_spans)} merged_spans={info['merged_content_spans']} "
                f"coverage={info['coverage']:.2f} removed={info['removed_fraction']:.2f} "
                f"longest_cut={info['longest_cut_seconds']:.0f}s/{info['longest_cut_fraction']:.2f}; "
                f"falling back to blacklist")
        else:
            logger.info(
                f"[{slug}:{episode_id}] keep-content: raw_spans={len(content_spans)} "
                f"merged_spans={info['merged_content_spans']} coverage={info['coverage']:.2f} "
                f"removed={info['removed_fraction']:.2f} -> {len(ads)} ad spans")
        return ads

    def process_transcript(self, segments: list[dict], podcast_name: str = "Unknown",
                          episode_title: str = "Unknown", slug: str = None,
                          episode_id: str = None, episode_description: str = None,
                          audio_path: str = None,
                          podcast_id: str = None,
                          skip_patterns: bool = False,
                          podcast_description: str = None,
                          detection_notes: str = None,
                          progress_callback=None,
                          audio_analysis=None,
                          dai_differential=None,
                          cancel_event=None,
                          *,
                          ctx=None,
                          positional_prior_hint: str = "",
                          recurrence_spans: list | None = None,
                          keep_content: bool | None = None,
                          skip_llm: bool = False,
                          action_map: dict[str, str] | None = None,
                          transcript_spans: list | None = None,
                          max_window_ad_seconds: float | None = None,
                          loop_runs: list | None = None) -> dict:
        """Process transcript for ad detection using the three-stage pipeline.

        Stages: 1) audio fingerprint matching (if audio_path provided), 2) text
        pattern matching, 3) Claude API for remaining segments.

        Args:
            segments: Transcript segments
            podcast_name: Name of podcast
            episode_title: Title of episode
            slug: Podcast slug
            episode_id: Episode ID
            episode_description: Episode description
            audio_path: Path to audio file for fingerprinting
            podcast_id: Podcast ID for pattern scoping
            skip_patterns: If True, skip stages 1 & 2 (pattern DB), go directly to Claude
            podcast_description: Podcast-level description for context
            progress_callback: Optional callback(stage, percent) to report progress
            cancel_event: Optional threading.Event for cooperative cancellation
            ctx: Optional EpisodeContext supplying the immutable per-episode
                 fields (slug, episode_id, podcast_name, etc.). When provided,
                 its fields override the matching positional/keyword args.
            keep_content: Orchestrator-resolved keep-content flag (from
                 resolve_feed_processing_mode). None resolves the per-feed
                 detection mode from the DB, for callers outside the pipeline.
            skip_llm: cue_only preset. When True, stage 3 never runs (no
                 keep-content, no blacklist Claude call).
            recurrence_spans: Optional cross-episode text-recurrence spans,
                 forwarded to the blacklist detect_ads() call only; keep-content
                 mode does not receive it.
            action_map: Caller-resolved category actions; resolved once here
                 when None and shared with detect_ads().
            transcript_spans: Upstream transcript gaps from the pipeline stage.
            loop_runs: Whisper repetition runs of ``segments``, computed once per run by the
                 caller; found here when None.

        Returns:
            Dict with ads, status, and detection metadata
        """
        # Build db/matcher dependencies before the stage 1/2 gates below: they
        # silently skip on None matchers, so a cold detector would skip fingerprint
        # and text pattern matching if deps were only built at stage 3.
        self.initialize_client()

        podcast_db_id = None
        if ctx is not None:
            slug = ctx.slug
            episode_id = ctx.episode_id
            podcast_name = ctx.podcast_name
            episode_title = ctx.episode_title
            podcast_db_id = ctx.podcast_id
            # Pattern scoping inside this method uses the slug, regardless of
            # the ctx.podcast_id (which is the integer DB PK and means
            # something different to downstream reviewers).
            podcast_id = ctx.slug
            podcast_description = ctx.podcast_description
            detection_notes = ctx.detection_notes
            episode_description = ctx.episode_description
        elif self.db and slug:
            podcast_row = self.db.get_podcast_row(slug)
            podcast_db_id = podcast_row['id'] if podcast_row else None
        network_id = self.db.get_effective_network_id(slug) if self.db and slug else None
        dai_platform = self.db.get_effective_dai_platform(slug) if self.db and slug else None
        if action_map is None:
            action_map = self._resolve_segment_action_map(slug)
        all_ads = []
        pattern_matched_regions = []  # Regions covered by pattern matching
        detection_stats = {
            'fingerprint_matches': 0,
            'text_pattern_matches': 0,
            'claude_matches': 0,
            'dai_differential_matches': 0,
            'transcript_differential_matches': 0,
            'skip_patterns': skip_patterns
        }

        if skip_patterns:
            logger.info(f"[{slug}:{episode_id}] Full analysis mode: Skipping pattern DB (stages 1 & 2)")

        # Get false positive corrections for this episode to prevent re-proposing rejected ads
        false_positive_regions = []
        false_positive_texts = []
        if not skip_patterns and self.db:
            try:
                false_positive_regions = (
                    self.db.get_false_positive_corrections(podcast_db_id, episode_id)
                    if podcast_db_id is not None else [])
                if false_positive_regions:
                    logger.debug(f"[{slug}:{episode_id}] Found {len(false_positive_regions)} false positive regions to exclude")
            except Exception as e:
                logger.warning(f"[{slug}:{episode_id}] Failed to get false positive corrections: {e}")

            # Get cross-episode false positive texts for content matching
            try:
                fp_entries = self.db.get_podcast_false_positive_texts(slug)
                false_positive_texts = [e['text'] for e in fp_entries if e.get('text')]
                if false_positive_texts:
                    logger.debug(f"[{slug}:{episode_id}] Loaded {len(false_positive_texts)} cross-episode false positive texts")
            except Exception as e:
                logger.warning(f"[{slug}:{episode_id}] Failed to get cross-episode false positives: {e}")

        # (start, end) pairs of the same-episode false-positive regions; the
        # region list never changes after the fetch above.
        fp_pairs = [(fp['start'], fp['end']) for fp in false_positive_regions]

        # Stage 1: Audio Fingerprint Matching (skip if skip_patterns=True)
        if not skip_patterns and audio_path and self.audio_fingerprinter and self.audio_fingerprinter.is_available():
            try:
                logger.info(f"[{slug}:{episode_id}] Stage 1: Audio fingerprint matching")
                fp_matches = self.audio_fingerprinter.find_matches(
                    audio_path, cancel_event=cancel_event,
                    podcast_id=podcast_id, network_id=network_id,
                    episode_label=f"{slug}:{episode_id}",
                    dai_platform=dai_platform)

                fp_added = 0
                for match in fp_matches:
                    # Skip if this region was previously marked as false positive
                    if self._is_region_covered(match.start, match.end, fp_pairs):
                        logger.debug(f"[{slug}:{episode_id}] Skipping fingerprint match {match.start:.1f}s-{match.end:.1f}s (false positive)")
                        continue

                    self._add_pattern_match(
                        match, 'fingerprint', 'fingerprint',
                        all_ads, pattern_matched_regions, episode_id,
                    )
                    fp_added += 1

                detection_stats['fingerprint_matches'] = fp_added
                if fp_matches:
                    logger.info(f"[{slug}:{episode_id}] Fingerprint stage found {len(fp_matches)} ads")
            except Exception as e:
                logger.warning(f"[{slug}:{episode_id}] Fingerprint matching failed: {e}")

        # Cancel check between stages
        _check_cancel(cancel_event, slug, episode_id)

        # Stage 2: Text Pattern Matching (skip if skip_patterns=True)
        pattern_language = None
        if self.text_pattern_matcher and (not skip_patterns or false_positive_texts):
            pattern_language = get_pattern_language(self.db, slug=slug)
        if not skip_patterns and self.text_pattern_matcher:
            try:
                logger.info(f"[{slug}:{episode_id}] Stage 2: Text pattern matching")
                text_matches = self.text_pattern_matcher.find_matches(
                    drop_loop_cues(segments, find_loop_runs(segments) if loop_runs is None else loop_runs),
                    podcast_id=podcast_id,
                    network_id=network_id,
                    language=pattern_language,
                    dai_platform=dai_platform,
                )

                tp_added = 0
                for match in text_matches:
                    # Skip if already covered by fingerprint match
                    if self._is_region_covered(match.start, match.end, pattern_matched_regions):
                        continue

                    # Skip if this region was previously marked as false positive
                    if self._is_region_covered(match.start, match.end, fp_pairs):
                        logger.debug(f"[{slug}:{episode_id}] Skipping text pattern match {match.start:.1f}s-{match.end:.1f}s (false positive)")
                        continue

                    self._add_pattern_match(
                        match, 'text_pattern', match.match_type,
                        all_ads, pattern_matched_regions, episode_id,
                    )
                    tp_added += 1

                detection_stats['text_pattern_matches'] = tp_added
                if text_matches:
                    logger.info(f"[{slug}:{episode_id}] Text pattern stage found {len(text_matches)} ads")
            except Exception as e:
                logger.warning(f"[{slug}:{episode_id}] Text pattern matching failed: {e}")

        # Stage 2.5: Cross-fetch differential candidates (Layer 3). Not added to
        # pattern_matched_regions: overlapping Claude detections keep their
        # sponsor/reason and _merge_detection_results folds the spans. A region
        # overlapping an already-found marker (fingerprint/text_pattern/cue) cuts;
        # an uncorroborated one is held for review (#541). A region overlapping a
        # Claude ad is folded later, which clears the held flag, and is still
        # corroborated via the validator's audio-corroboration path.
        if dai_differential:
            corroborating_spans = _corroborating_spans(all_ads)
            # Cue fusion (2.76.0): template cues corroborate differential candidates
            # directly (cue_marks) and via bracketing pair spans. Pair spans join
            # corroborating_spans only; no cue_pair ads are minted here.
            try:
                cue_marks, pair_spans = _cue_fusion_inputs(
                    audio_analysis, segments)
            except Exception as e:
                logger.warning(
                    f"[{slug}:{episode_id}] Cue fusion extraction failed: {e}")
                cue_marks, pair_spans = [], []
            corroborating_spans.extend(pair_spans)
            # Deferred so create_windows imports without the DB stack.
            from database.settings import registry_get_default
            # Thresholds read at detection time so settings changes apply on
            # the next run without a restart; registry defaults when the
            # detector has no DB (test-only construction).
            corr_max_default = registry_get_default(
                'differential_measured_corr_max')
            hold_min_default = registry_get_default(
                'differential_hold_min_seconds')
            dd_ads = dai_differential_ads(
                dai_differential, fp_pairs,
                corroborating_spans=corroborating_spans,
                cue_marks=cue_marks,
                language_spans=flagged_segment_runs(segments, lambda seg: seg.get('retry_language')),
                measured_corr_max=(
                    self.db.get_setting_float(
                        'differential_measured_corr_max', corr_max_default)
                    if self.db else corr_max_default),
                hold_min_seconds=(
                    self.db.get_setting_float(
                        'differential_hold_min_seconds', hold_min_default)
                    if self.db else hold_min_default))
            all_ads.extend(dd_ads)
            detection_stats['dai_differential_matches'] = len(dd_ads)
            if dd_ads:
                logger.info(f"[{slug}:{episode_id}] Differential stage found {len(dd_ads)} ads")

        # Stage 2.6: upstream transcript gaps, held until the merge finds a releasing detection.
        if transcript_spans:
            td_ads = transcript_differential_ads(transcript_spans, fp_pairs)
            all_ads.extend(td_ads)
            detection_stats['transcript_differential_matches'] = len(td_ads)
            if td_ads:
                logger.info(f"[{slug}:{episode_id}] Transcript diff stage found {len(td_ads)} spans")

        # Cancel check between stages
        _check_cancel(cancel_event, slug, episode_id)

        # Stage 3: Claude API for remaining content
        logger.info(f"[{slug}:{episode_id}] Stage 3: "
                    f"{'LLM detection skipped' if skip_llm else 'Claude API detection'}")

        # Keep-content (whitelist) mode, opt-in per feed. If the content pass
        # produces nothing or trips the safety gates, fall through to blacklist
        # detection so real show audio is never silently deleted.
        result = None
        if skip_llm:
            # cue_only preset: stages 1/2/2.5 ran above; the LLM never does.
            result = {"ads": [], "status": "llm_skipped",
                      "raw_response": "", "prompt": "", "model": None}
        else:
            if keep_content is None:
                # Default for callers that don't pass the orchestrator-resolved mode
                # (e.g. the retry-detection API): resolve per-feed from the DB.
                # Idempotent guard; self.db is normally built by initialize_client()
                # above, and this preserves test stubs.
                self._ensure_deps()
                keep_content = (resolve_detection_mode(self.db, slug)
                                == DETECTION_MODE_KEEP_CONTENT)
            if keep_content:
                logger.info(f"[{slug}:{episode_id}] Stage 3: keep-content (whitelist) mode")
                try:
                    self.initialize_client()
                    model = self.get_model()
                    kc_desc = ""
                    if podcast_description:
                        kc_desc += f"Podcast Description:\n{podcast_description}\n\n"
                    kc_desc += format_detection_notes_block(detection_notes)
                    if episode_description:
                        kc_desc += f"Episode Description:\n{episode_description}\n"
                    kc_live = live_route_params('detection')
                    inverted = self._detect_keep_content_ads(
                        segments, model=model, slug=slug, episode_id=episode_id,
                        podcast_name=podcast_name, episode_title=episode_title,
                        description_section=kc_desc,
                        llm_timeout=kc_live.timeout, max_retries=kc_live.max_retries,
                    )
                    if inverted is not None:
                        result = {"ads": inverted, "status": "success",
                                  "raw_response": "", "prompt": "keep-content inversion",
                                  "model": model}
                except STOP_EXCEPTIONS:
                    raise
                except Exception as e:
                    logger.warning(f"[{slug}:{episode_id}] keep-content errored, "
                                   f"falling back to blacklist: {e}")

            # Blacklist default (or keep-content fallback): normal ad detection.
            if result is None:
                result = self.detect_ads(
                    segments, podcast_name, episode_title, slug, episode_id, episode_description,
                    podcast_description=podcast_description,
                    detection_notes=detection_notes,
                    progress_callback=progress_callback,
                    audio_analysis=audio_analysis,
                    positional_prior_hint=positional_prior_hint,
                    recurrence_spans=recurrence_spans,
                    episode_sponsors=_known_sponsor_matchers(
                        [ad for ad in all_ads
                         if ad.get('detection_stage') in _SPONSOR_MATCH_STAGES],
                        episode_description),
                    action_map=action_map,
                    max_window_ad_seconds=max_window_ad_seconds,
                )

        if result is None:
            result = {"ads": [], "status": "failed", "error": "Detection failed", "retryable": True}

        # LLM window accounting for the per-run stats report (#519). Absent
        # for keep-content runs, whose window count is not surfaced; the
        # stats table shows those as unknown rather than a fabricated 0/0.
        if 'windows_total' in result:
            detection_stats['windows_total'] = result['windows_total']
            detection_stats['windows_failed'] = (result.get('windows_failed', 0)
                                                 + result.get('windows_not_sent', 0))
            detection_stats['windows_failure_classes'] = result.get(
                'windows_failure_classes') or {}

        # Merge Claude detections with pattern matches
        claude_ads = result.get('ads', [])
        cross_episode_skipped = 0

        tighten_pattern_regions(claude_ads, pattern_matched_regions, all_ads,
                                action_map, slug, episode_id)

        superseded = [marker for marker in all_ads
                      if estimated_pattern_replaced_by_precise_ad(
                          marker, claude_ads, action_map)]
        if superseded:
            superseded_ids = {id(marker) for marker in superseded}
            all_ads = [marker for marker in all_ads
                       if id(marker) not in superseded_ids]
            pattern_matched_regions = [
                region for region in pattern_matched_regions
                if not any(region_matches_marker(region, marker)
                           for marker in superseded)]

        self._learn_pattern_durations(claude_ads, pattern_matched_regions)

        # Only remove-resolving regions may trim a detection: a keep-action
        # region never cuts, so covering a sponsor detection with one left
        # the ad in the audio with no marker to remove it (seen on a production episode).
        coverage_regions = removal_coverage_regions(
            pattern_matched_regions, action_map)

        estimated_edges = estimated_region_edges(coverage_regions, all_ads)
        for ad in claude_ads:
            uncovered_portions = get_uncovered_portions(
                ad, coverage_regions, estimated_edges=estimated_edges)

            if not uncovered_portions:
                # A covering pattern match rarely carries a category and defaults to
                # sponsor/remove; dropping the Claude ad would discard a keep-resolving
                # category (e.g. intro/outro), so keep it for the merge below.
                if (action_map is not None
                        and effective_resolved_action(ad, action_map)
                            != DEFAULT_SEGMENT_ACTION):
                    uncovered_portions = [ad]
                else:
                    logger.debug(f"[{slug}:{episode_id}] Claude ad {ad['start']:.1f}s-{ad['end']:.1f}s "
                                 f"fully covered by patterns")
                    record_absorbed_detection(ad, coverage_regions, all_ads)
                    continue

            # Trimmed: record the covered part as a member, then log the kept portions
            if not (len(uncovered_portions) == 1
                    and uncovered_portions[0]['start'] == ad['start']
                    and uncovered_portions[0]['end'] == ad['end']):
                record_absorbed_detection(ad, coverage_regions, all_ads)
                for portion in uncovered_portions:
                    logger.info(f"[{slug}:{episode_id}] Preserved uncovered portion: "
                                f"{portion['start']:.1f}s-{portion['end']:.1f}s "
                                f"(from Claude ad {ad['start']:.1f}s-{ad['end']:.1f}s)")

            for portion in uncovered_portions:
                # Mirrors the same-episode false-positive region check that
                # stages 1 and 2 already apply.
                if self._is_region_covered(
                    portion['start'], portion['end'], fp_pairs,
                ):
                    logger.debug(
                        f"[{slug}:{episode_id}] Skipping Claude portion "
                        f"{portion['start']:.1f}s-{portion['end']:.1f}s "
                        f"(same-episode false positive)"
                    )
                    continue

                # Cross-episode false positive check
                if false_positive_texts and self.text_pattern_matcher:
                    ad_text = self._get_segment_text(segments, portion['start'], portion['end'])
                    if ad_text and len(ad_text) >= 50:
                        is_fp, similarity = self.text_pattern_matcher.matches_false_positive(
                            ad_text, false_positive_texts, language=pattern_language
                        )
                        if is_fp:
                            logger.info(f"[{slug}:{episode_id}] Skipping portion "
                                        f"{portion['start']:.1f}s-{portion['end']:.1f}s "
                                        f"(cross-episode false positive, similarity={similarity:.2f})")
                            cross_episode_skipped += 1
                            continue

                # Keep-content (inverted) spans are complement-of-content, not
                # LLM-identified ad text, so preserve their stage to keep them
                # OUT of text-pattern learning (which is gated on 'claude').
                portion['detection_stage'] = (
                    'keep_content' if ad.get('detection_stage') == 'keep_content' else 'claude'
                )
                all_ads.append(portion)

        if cross_episode_skipped > 0:
            logger.info(f"[{slug}:{episode_id}] Skipped {cross_episode_skipped} detections due to cross-episode false positives")

        detection_stats['claude_matches'] = len([a for a in all_ads if a.get('detection_stage') == 'claude'])

        # Sort by start time
        all_ads.sort(key=lambda x: x['start'])

        # Merge overlapping ads
        all_ads = self._merge_detection_results(
            all_ads, segments=segments, action_map=action_map,
            podcast_name=podcast_name)

        # Log detection summary
        total = len(all_ads)
        fp_count = detection_stats['fingerprint_matches']
        tp_count = detection_stats['text_pattern_matches']
        cl_count = detection_stats['claude_matches']
        dd_count = detection_stats['dai_differential_matches']
        logger.info(
            f"[{slug}:{episode_id}] Detection complete: {total} ads "
            f"(fingerprint: {fp_count}, text: {tp_count}, "
            f"differential: {dd_count}, claude: {cl_count})"
        )

        # Pattern learning moved to main.py (after validation sets was_cut)

        result['ads'] = all_ads
        result['detection_stats'] = detection_stats
        return result

    def _add_pattern_match(self, match, detection_stage, reason_suffix,
                           all_ads, pattern_matched_regions, episode_id):
        """Append a stage-1/2 pattern match to the ad and matched-region lists
        and record it for metrics and promotion. ``reason_suffix`` names the
        match kind in the reason."""
        evidence = _pattern_match_evidence(match, reason_suffix)
        if match.sponsor:
            reason = f"{match.sponsor} (pattern #{match.pattern_id}, {evidence})"
        else:
            reason = f"Pattern #{match.pattern_id} ({evidence})"

        # getattr: FingerprintMatch has no span-estimation fields (audio
        # stage matches real audio, never estimates a boundary).
        span_estimated = getattr(match, 'span_estimated', False)
        entry = {
            'start': match.start,
            'end': match.end,
            'confidence': match.confidence,
            'reason': reason,
            'sponsor': match.sponsor,
            'detection_stage': detection_stage,
            'pattern_id': match.pattern_id,
            # Inherited from the matched pattern; None (pattern predates the
            # category column) stays unset through the merge seam.
            'category': match.category,
            # getattr: FingerprintMatch has no 'defined' field (audio stage
            # predates the trust-tier split); treat it as not tier-1.
            'pattern_defined': getattr(match, 'defined', False),
            'span_estimated': span_estimated,
            'text_start': getattr(match, 'text_start', None),
            'text_end': getattr(match, 'text_end', None),
            'content_end': getattr(match, 'content_end', None),
        }
        # Unmeasured whoever wrote the pattern, defined ones included: the validator holds it.
        if detection_stage == 'text_pattern' and span_estimated:
            entry['has_estimated_pattern_member'] = True
        if detection_stage == 'text_pattern' and getattr(match, 'open_edge', None):
            entry[PATTERN_OPEN_EDGE] = match.open_edge
        if getattr(match, 'edge_unplaced', False):
            entry[PATTERN_EDGE_UNPLACED] = True
            entry[HAS_UNPLACED_PATTERN_MEMBER] = True
        if detection_stage == 'fingerprint':
            entry['fingerprint_match_start'] = match.start
            entry['fingerprint_match_end'] = match.end
            entry['fingerprint_similarity'] = match.similarity
            entry['fingerprint_coverage'] = match.coverage
            entry['fingerprint_partial'] = match.partial
        all_ads.append(entry)
        pattern_matched_regions.append({
            'start': match.start,
            'end': match.end,
            'pattern_id': match.pattern_id,
            # Lets removal_coverage_regions resolve the region's action so a
            # keep-resolving match never shadows a remove-resolving detection.
            'category': match.category,
            'pattern_defined': getattr(match, 'defined', False),
            # Inputs to _learn_pattern_durations.
            'length_anchor': getattr(match, 'length_anchor', None),
            'text_start': getattr(match, 'text_start', None),
            'text_end': getattr(match, 'text_end', None),
        })
        if self.pattern_service and match.pattern_id:
            # A partial audio match found one ad of a composite pattern, not the whole pattern
            self.pattern_service.record_pattern_match(
                match.pattern_id, episode_id, promote=not getattr(match, 'partial', False))
            # getattr: FingerprintMatch has no 'absorbed_ids' field.
            for absorbed in getattr(match, 'absorbed_ids', []) or []:
                self.pattern_service.record_pattern_match(absorbed, episode_id)

    def _is_region_covered(self, start: float, end: float,
                           covered_regions: list) -> bool:
        """Check if a time region is substantially covered by existing detections."""
        for region in covered_regions:
            cov_start, cov_end = _unpack_region(region)
            if self._compute_overlap(cov_start, cov_end, start, end) > 0.5:
                return True
        return False

    def _learn_pattern_durations(self, claude_ads, pattern_matched_regions):
        """Update each pattern's avg_duration from Claude's boundaries.

        A single-edge region learns its length from its grounded edge, not the whole block the
        read opens or closes, but never less than its matched text.
        """
        if not self.pattern_service:
            return
        updated_patterns = set()
        for ad in claude_ads:
            for region in pattern_matched_regions:
                pid = region.get('pattern_id')
                if not pid or pid in updated_patterns:
                    continue
                overlap = self._compute_overlap(
                    ad['start'], ad['end'],
                    region['start'], region['end']
                )
                if overlap >= PATTERN_CORRECTION_OVERLAP_THRESHOLD:
                    anchor = region.get('length_anchor')
                    if anchor == 'start':
                        observed = max(ad['end'] - max(ad['start'], region['start']),
                                       region['text_end'] - region['start'])
                    elif anchor == 'end':
                        observed = max(min(ad['end'], region['end']) - ad['start'],
                                       region['end'] - region['text_start'])
                    else:
                        observed = ad['end'] - ad['start']
                    self.pattern_service.update_duration(pid, observed)
                    updated_patterns.add(pid)

    @staticmethod
    def _compute_overlap(a_start, a_end, b_start, b_end):
        """Return fraction of region B covered by region A (0.0-1.0)."""
        return overlap_ratio(a_start, a_end, b_start, b_end)

    def _get_segment_text(self, segments: list[dict], start: float, end: float) -> str:
        """Extract transcript text within a time range."""
        text_parts = []
        for seg in segments:
            # Include segment if it overlaps with the requested range
            if seg.get('end', 0) >= start and seg.get('start', 0) <= end:
                text_parts.append(seg.get('text', ''))
        return ' '.join(text_parts).strip()

    def _ad_passes_learning_filters(self, ad: dict, min_confidence: float) -> bool:
        """Apply basic eligibility filters before sponsor resolution.

        Returns True if the ad should proceed to sponsor extraction. Filters:
        was_cut, detection_stage in LEARNABLE_STAGES, confidence floor, and
        stricter confidence for long (>90s) detections.
        """
        # Learn from removed ads, or a keep/mark-action marker: it still
        # names a real ad read the feed chose to leave in, so it's worth
        # learning even though was_cut is False for it.
        if not ad.get('was_cut', False) and not is_keep_like(ad.get('action_applied')):
            logger.debug(f"Skipping pattern for uncut ad: {ad['start']:.1f}s-{ad['end']:.1f}s")
            return False

        if ad.get('_skip_pattern_learning'):
            return False

        # A category label names no sponsor; only a SponsorBlock sponsor or self-promo read is learned without one.
        if ad.get('label_sponsor') and not self._learns_unnamed(ad):
            return False

        if ad.get('detection_stage') not in LEARNABLE_STAGES:
            return False

        # Require high confidence
        confidence = ad.get('confidence', 0)
        if confidence < min_confidence:
            return False

        # For longer detections, require higher confidence to avoid learning
        # from merged multi-ad spans which contaminate patterns
        start, end = learning_bounds(ad)
        duration = end - start
        if duration > LEARNING_LONG_DURATION_THRESHOLD:
            # Read at call time (not cached) so settings changes apply on
            # the next run without a restart.
            min_confidence_long = (
                self.db.get_setting_float(
                    'learning_min_confidence_long', LEARNING_MIN_CONFIDENCE_LONG
                )
                if self.db else LEARNING_MIN_CONFIDENCE_LONG
            )
            if confidence < min_confidence_long:
                logger.debug(
                    f"Skipping pattern for long ad ({duration:.0f}s) with "
                    f"confidence {confidence:.2f} (threshold "
                    f"{min_confidence_long} for "
                    f">{LEARNING_LONG_DURATION_THRESHOLD:.0f}s ads)"
                )
                return False

        return True

    @classmethod
    def _learns_unnamed(cls, ad: dict) -> bool:
        """A SponsorBlock sponsor or self-promo marker learns a sponsorless pattern when no name was found."""
        return is_sponsorblock_marker(ad) and ad.get('category') in UNNAMED_LEARNING_CATEGORIES

    @staticmethod
    def _learning_candidates(ad: dict, min_piece_s: float) -> list[dict]:
        """The marker itself when a learnable stage found it, else the stretches of its claude members no pattern explains."""
        stage = ad.get('detection_stage')
        if stage in LEARNABLE_STAGES:
            return [ad]
        members = recorded_member_spans(ad)
        if not members:
            return []
        # Audio a pattern already explains is learned (and fingerprinted) there; cue pairs only bracket a break.
        explained = merge_runs([
            (max(m['start'], ad['start']), min(m['end'], ad['end'])) for m in members
            if m.get('pattern_id') is not None or m.get('stage') in PATTERN_MATCH_STAGES])
        candidates = []
        for member in members:
            if member.get('stage') != 'claude':
                continue
            lo, hi = max(member['start'], ad['start']), min(member['end'], ad['end'])
            if hi <= lo:
                continue
            # Touching spans leave the member whole: only a real overlap removes audio.
            pieces = subtract_spans([(lo, hi)], explained)
            whole = pieces == [(lo, hi)]
            pieces = [(p_lo, p_hi) for p_lo, p_hi in pieces if whole or p_hi - p_lo >= min_piece_s]
            if pieces and not whole:
                removed = [(round(a, 1), round(b, 1)) for a, b in explained if a < hi and b > lo]
                logger.info(
                    f"Learning {len(pieces)} piece(s) of claude member {lo:.1f}s-{hi:.1f}s after "
                    f"removing pattern-explained spans {removed}")
            for p_lo, p_hi in pieces:
                # The fragment keeps the parent's cut state and clipped DAI cores; reason names other members.
                candidate = carve_fragment(ad, p_lo, p_hi)
                for key in ('pattern_id', 'reason', 'cue_snap'):
                    candidate.pop(key, None)
                candidate.update(
                    detection_stage='claude', confidence=finite_number(member.get('confidence')) or 0.0,
                    # A cut-down member's sponsor may name a read that was removed.
                    sponsor=member.get('sponsor') if whole else None,
                    category=member.get('category') or ad.get('category'),
                    _member_of=(ad['start'], ad['end'], stage),
                    _cut_down=not whole, _member_sponsor=member.get('sponsor'))
                candidates.append(candidate)
        if not candidates:
            logger.debug(
                f"Skipping pattern learning for {stage} marker "
                f"{ad.get('start', 0.0):.1f}s-{ad.get('end', 0.0):.1f}s: no unexplained claude member")
        return candidates

    def _cut_down_piece_sponsor(self, piece: dict, segments: list[dict]) -> str | None:
        """The registry brand named most inside the piece, else the member's sponsor when the piece names it."""
        text = _interior_text(segments, piece['start'], piece['end'])
        if not text:
            return None
        # Members are recorded before the marker's label is sanitized, so "Multiple" can reach here.
        named = sanitize_sponsor_label(piece.get('_member_sponsor'))
        if self.sponsor_service:
            brand, count = most_mentioned(self.sponsor_service.brand_mention_offsets(text))
            # One passing mention (a common noun that is also a brand) is not the read's sponsor.
            if brand and (count >= 2 or (named and brand.lower() == named.lower())):
                return canonical_sponsor(brand)
        pattern = word_boundary_re([named]) if named else None
        if pattern is not None and pattern.search(text):
            return canonical_sponsor(named)
        return None

    def _resolve_sponsor_for_learning(self, ad: dict) -> str | None:
        """Resolve a usable sponsor name from an ad via 4-tier lookup.

        Tiers: 1) sponsor DB lookup on the raw sponsor field, 2) sponsor DB
        lookup on the reason text, 3) the raw sponsor if it looks valid, 4) a
        brand read out of the reason prose. Returns the canonical sponsor name,
        or None if no usable sponsor.
        """
        sponsor = None
        raw_sponsor = ad.get('sponsor')
        reason_text = ad.get('reason', '')

        # Tier 1: sponsor DB lookup on raw sponsor field
        if raw_sponsor and self.sponsor_service:
            sponsor = self.sponsor_service.find_sponsor_in_text(raw_sponsor)

        # Tier 2: sponsor DB lookup on reason text
        if not sponsor and reason_text and self.sponsor_service:
            sponsor = self.sponsor_service.find_sponsor_in_text(reason_text)

        # Tier 3: use raw sponsor if it looks valid
        if not sponsor and raw_sponsor:
            raw_lower = raw_sponsor.lower().strip()
            if raw_lower not in INVALID_SPONSOR_VALUES and len(raw_lower) >= 2:
                sponsor = raw_sponsor

        # Tier 4: read a brand out of the prose. Last because the model's own
        # sponsor field outranks a name scraped from its explanation. The old
        # tier 3 here repeated tier 2's DB lookup, so it could never add a hit.
        if not sponsor and reason_text:
            sponsor = SponsorService.extract_sponsor_from_reason(reason_text)

        if not sponsor:
            return None

        return canonical_sponsor(sponsor)

    def _sponsor_blocked_by_gates(
        self, sponsor: str, active_pattern_sponsors: set, registry_names: set,
        segments: list[dict], bounds: tuple[float, float],
    ) -> bool:
        """True when the learning sponsor gates (prefix of a known sponsor, unknown short word) reject it."""
        return learning_sponsor_blocked(
            sponsor, self.sponsor_service.get_sponsors() if self.sponsor_service else [],
            registry_names, active_pattern_sponsors,
            evidence_text=lambda: extract_text_from_segments(segments, *bounds))

    def _create_pattern_and_fingerprint(
        self, ad: dict, segments: list[dict], sponsor: str,
        podcast_id: str, episode_id: str | None, audio_path: str | None, queue_cleanup: bool = False,
        allow_unnamed: bool = False,
    ) -> bool:
        """Create a text pattern and optional audio fingerprint for an ad; a SponsorBlock marker stores source sponsorblock.

        Returns True if a pattern was created."""
        start, end = learning_bounds(ad)
        try:
            pattern_ids = self.text_pattern_matcher.create_patterns_from_ad(
                segments=segments,
                start=start,
                end=end,
                sponsor=sponsor,
                scope='podcast',
                podcast_id=podcast_id,
                episode_id=episode_id,
                category=ad.get('category'),
                ad=ad,
                queue_cleanup=queue_cleanup,
                source=learned_pattern_source(ad),
                allow_unnamed=allow_unnamed,
            )

            if pattern_ids:
                logger.info(
                    f"Created {len(pattern_ids)} pattern(s) from Claude detection: "
                    f"{start:.1f}s-{end:.1f}s, sponsor={sponsor}"
                )

                # Each pattern is fingerprinted against its own piece, so a
                # split span's audio still matches the pattern that covers it.
                if (audio_path and self.audio_fingerprinter
                        and self.audio_fingerprinter.is_available()):
                    for created in pattern_ids:
                        result = self.audio_fingerprinter.store_fingerprint(
                            pattern_id=created['id'],
                            audio_path=audio_path,
                            start=created['start'],
                            end=created['end'],
                            source_podcast_slug=podcast_id,
                            source_episode_id=episode_id,
                        )
                        if not result.stored:
                            logger.debug(
                                f"No fingerprint for pattern {created['id']}: "
                                f"{result.skipped_reason}")
                return True
        except Exception as e:
            logger.warning(f"Failed to create pattern from detection: {e}")
        return False

    def learn_from_detections(
        self, ads: list[dict], segments: list[dict], podcast_id: str,
        episode_id: str = None, audio_path: str = None
    ) -> int:
        """Create patterns from high-confidence Claude detections.

        Enables automatic pattern learning; only learns from Claude detections
        with high confidence and sponsor info.

        Args:
            ads: List of detected ads with confidence and detection_stage
            segments: Transcript segments for text extraction
            podcast_id: Podcast slug for scoping patterns
            episode_id: Episode ID for tracking pattern origin
            audio_path: Path to audio file for fingerprint storage

        Returns:
            Number of patterns created
        """
        self.initialize_client()

        if not self.text_pattern_matcher:
            return 0

        patterns_created = 0
        # Read at call time (not cached) so settings changes apply on the
        # next run without a restart.
        min_confidence = (
            self.db.get_setting_float('learning_min_confidence', LEARNING_MIN_CONFIDENCE)
            if self.db else LEARNING_MIN_CONFIDENCE
        )

        # Preload active pattern sponsors once so Gate B doesn't do N queries.
        try:
            active_pattern_sponsors = self.db.get_active_pattern_sponsors() if self.db else set()
        except Exception:
            active_pattern_sponsors = set()
        registry_names = (registry_name_set(self.sponsor_service.get_sponsors())
                          if self.sponsor_service else set())
        queue_cleanup = None

        min_piece_s = (
            self.db.get_setting_float('learning_min_pattern_duration', LEARNING_MIN_PATTERN_DURATION)
            if self.db else LEARNING_MIN_PATTERN_DURATION
        )
        for candidate in (c for ad in ads for c in self._learning_candidates(ad, min_piece_s)):
            if not self._ad_passes_learning_filters(candidate, min_confidence):
                continue

            unnamed = bool(candidate.get('label_sponsor'))
            if unnamed:
                sponsor = None
            elif candidate.get('_cut_down'):
                sponsor = self._cut_down_piece_sponsor(candidate, segments)
            else:
                sponsor = self._resolve_sponsor_for_learning(candidate)
            if not sponsor and not unnamed:
                continue

            if sponsor and self._sponsor_blocked_by_gates(sponsor, active_pattern_sponsors, registry_names,
                                                          segments, learning_bounds(candidate)):
                continue

            if candidate.get('_member_of'):
                lo, hi, stage = candidate['_member_of']
                logger.info(
                    f"Learning from claude member {candidate['start']:.1f}s-{candidate['end']:.1f}s "
                    f"of {stage} marker {lo:.1f}s-{hi:.1f}s, sponsor={sponsor}")
            if queue_cleanup is None:
                queue_cleanup = bool(self.db) and auto_review_can_run(self.db)
            if self._create_pattern_and_fingerprint(
                candidate, segments, sponsor, podcast_id, episode_id, audio_path, queue_cleanup,
                allow_unnamed=unnamed,
            ):
                patterns_created += 1

        if patterns_created > 0:
            logger.info(f"Learned {patterns_created} new patterns from detections")

        return patterns_created

    def _detect_foreign_language_ads(
        self, segments: list[dict], slug: str = None, episode_id: str = None
    ) -> list[dict]:
        """Auto-detect non-English segments as ads (DAI in other languages).

        Non-English segments are almost always dynamically inserted ads from ad
        networks targeting specific demographics, so they are flagged as ads.

        Args:
            segments: Transcript segments with optional is_foreign_language flag
            slug: Podcast slug for logging
            episode_id: Episode ID for logging

        Returns:
            List of ad markers for foreign language segments
        """
        foreign_ads = []
        for start, end in flagged_segment_runs(segments, lambda seg: seg.get('is_foreign_language')):
            logger.info(
                f"[{slug}:{episode_id}] Foreign language ad: "
                f"{start:.1f}s-{end:.1f}s ({end - start:.1f}s)"
            )
            foreign_ads.append({
                'start': start,
                'end': end,
                'confidence': 0.95,  # High confidence for language detection
                'reason': 'Non-English language segment (likely DAI ad)',
                'detection_stage': 'language',
                'category': 'sponsor',
                'end_text': '[Foreign language content]'
            })
        return foreign_ads

    def _merge_detection_results(self, ads: list[dict],
                                 segments: list[dict] | None = None,
                                 action_map: dict[str, str] | None = None,
                                 podcast_name: str | None = None) -> list[dict]:
        """Merge overlapping ads from different detection stages.

        segments, when given, lets the merge verify transcript coverage of a held
        differential span before a claude overlap may upgrade it to a cut (see the
        #541 block below). Without segments, claude overlaps never upgrade, which
        fails safe to held.

        action_map, when given, is the feed's resolved category->action map. It
        gates the adjacency merge below: candidates whose categories resolve to
        different actions are never folded together, and a contained-span overlap
        is split (split_conflicting_action_span) instead of collapsed. None treats
        every category as the same action.
        """
        if not ads:
            return []

        precise_ads = [ad for ad in ads if ad.get('detection_stage') == 'claude']
        ads = [ad for ad in ads
               if not estimated_pattern_replaced_by_precise_ad(
                   ad, precise_ads, action_map)]

        # Sort by start time
        ads = sorted(ads, key=lambda x: x['start'])

        released_gaps = _released_gap_keys(ads)
        known_pattern_action = segment_override_action(action_map, 'known_pattern')
        merged = [_with_category_span(ads[0].copy())]
        pending = ads[1:]
        idx = 0
        while idx < len(pending):
            current = pending[idx]
            idx += 1
            last = merged[-1]

            # Check for overlap (within 3 seconds)
            if current['start'] <= last['end'] + 3.0:
                last_action = effective_resolved_action(last, action_map)
                current_action = effective_resolved_action(current, action_map)
                same_action = action_map is None or last_action == current_action
                if not same_action:
                    owner_idx = _fingerprint_owner_index(
                        pending, idx, current, last, current_action, last_action, action_map)
                    if owner_idx is not None:
                        owner = pending[owner_idx]
                        # Only the measured part of the keep can displace the earlier removal.
                        last = _clip_estimated_keep(last, last_action, owner, current_action)
                        if owner['start'] < last['end'] and owner['end'] > last['start']:
                            merged[-1] = _with_category_span(last)
                            head_end = min(last['start'], owner['start'])
                            if current['start'] < head_end:
                                merged.insert(-1, _with_category_span(
                                    carve_fragment(current, current['start'], head_end)))
                            if current['start'] < owner['start']:
                                pending[idx - 1] = carve_fragment(current, owner['start'], current['end'])
                            pending.insert(idx - 1, pending.pop(owner_idx))
                            idx -= 1
                            continue
                    # Contested audio: never merge a keep-resolving marker into a
                    # remove-resolving one, and never let a nested shorter span (e.g.
                    # an intro/outro inside a remove match) collapse to nothing.
                    new_last, new_entries = split_conflicting_action_span(
                        last, current, last_action, current_action,
                        known_pattern_action=known_pattern_action)
                    if new_last is None:
                        merged.pop()
                    else:
                        # Re-stamp: a split narrows the span its category
                        # covers, and a stale figure would let a short member
                        # relabel it later.
                        merged[-1] = _with_category_span(new_last)
                    merged.extend(_with_category_span(e) for e in new_entries)
                    logger.debug(
                        f"Not merging {last.get('category')!r} and "
                        f"{current.get('category')!r} (different resolved "
                        f"actions) at {current['start']:.1f}s"
                    )
                    continue
                # The stage-priority merge below overwrites last's stage (e.g.
                # claude -> dai_differential); snapshot the sponsor and confidence
                # it carries now, for the junk-sponsor recovery and #541 fallback.
                last_stage_before_merge = last.get('detection_stage')
                last_sponsor_before_merge = last.get('sponsor')
                last_confidence_before_merge = last.get('confidence', 0)
                # An advisory text_pattern span contributes no stage toward corroboration.
                last_corroborating_stage = (
                    None if _advisory_pattern_span(last) else last_stage_before_merge)
                # A pattern match next to a marker of another category is a
                # different segment, not more of the same one: folded in, it
                # would lose its category, stage and pattern_id to whichever
                # member wins. Kept apart, it is cut on its own evidence. A seam
                # overlap counts as touching, and so does a full fingerprint match
                # that only crosses the neighbour's tail (a break jingle opening
                # the intro); real overlap still merges.
                if ((pattern_match_category_differs(last, current)
                        and current['start'] >= last['end'] - PATTERN_SEAM_OVERLAP_SECONDS)
                        or fingerprint_match_crosses_neighbour_tail(last, current)):
                    merged.append(_with_category_span(current.copy()))
                    continue
                # Adjacency is not corroboration (#541): a held differential
                # only merges with a non-differential marker on true overlap.
                if (bool(last.get(DIFFERENTIAL_FLAG)) != bool(current.get(DIFFERENTIAL_FLAG))
                        and current['start'] >= last['end']):
                    merged.append(_with_category_span(current.copy()))
                    continue
                # A pattern edge yields only to a confident LLM bound: folded in,
                # a weaker detection reaching past it would be cut on the
                # pattern's confidence. Kept apart, validation judges its own.
                if weak_detection_extends_pattern(last, current):
                    merged.append(_with_category_span(current.copy()))
                    continue
                # A held transcript gap folds only into a detection that releases it.
                td_last = bool(last.get(TRANSCRIPT_DIFF_FLAG))
                release_transcript = td_last != bool(current.get(TRANSCRIPT_DIFF_FLAG))
                if release_transcript:
                    held, other = (last, current) if td_last else (current, last)
                    span = held.get(TRANSCRIPT_SPAN) or held
                    if not ((float(span['start']), float(span['end'])) in released_gaps
                            and ranges_overlap(held['start'], held['end'], other['start'], other['end'])
                            and _corroborates_gap(other)):
                        merged.append(_with_category_span(current.copy()))
                        continue
                note_fold(last, current)
                carry_transcript_span(last, current)
                # The label goes to the member classifying the most audio,
                # ties to the incumbent. A member naming nothing, or naming
                # something outside the vocabulary, displaces nothing.
                cur_category = current.get('category')
                if cur_category in SEGMENT_CATEGORIES:
                    cur_span = current['end'] - current['start']
                    if cur_span > last.get(_CATEGORY_SPAN, 0.0):
                        last['category'] = cur_category
                        last[_CATEGORY_SPAN] = cur_span

                # Merge - prefer pattern-detected metadata
                if release_transcript and td_last:
                    # A gap only corroborates: the detection's edges win.
                    inherit_edge(last, current, 'start')
                    inherit_edge(last, current, 'end')
                    end_moved = True
                else:
                    end_moved = current['end'] > last['end'] and not release_transcript
                    if end_moved:
                        inherit_edge(last, current, 'end')
                # The closing words travel with the end they describe.
                if end_moved and current.get('end_text'):
                    last['end_text'] = current['end_text']
                invalidate_quote_alignment(last)
                invalidate_word_timed_edges(last)

                # Keep higher confidence
                if current.get('confidence', 0) > last.get('confidence', 0):
                    last['confidence'] = current['confidence']

                # A defined pattern's cut authority survives the fold (#541):
                # OR the flag so it is never lost to whichever member wins the stage.
                if current.get('pattern_defined'):
                    last['pattern_defined'] = True

                # Accumulate every stage folded in: the priority overwrite
                # below keeps only the winner, which would otherwise lose an
                # earlier corroborator's stage (#541).
                member_stages = last.setdefault(
                    _MEMBER_STAGES,
                    [last_corroborating_stage] if last_corroborating_stage else [])
                cur_stage = current.get('detection_stage')
                if _advisory_pattern_span(current):
                    cur_stage = None  # advisory span: recognition, not corroboration
                if cur_stage and cur_stage not in member_stages:
                    member_stages.append(cur_stage)

                # Prefer pattern detection stage over claude. This governs
                # cutting trust (stage + pattern_id) only; the sponsor LABEL is
                # decided below, tied to the reason, so the two never disagree.
                stage_priority = {'fingerprint': 0, 'dai_differential': 0,
                                  'text_pattern': 1, 'claude': 2,
                                  'transcript_differential': 3}
                if stage_priority.get(current.get('detection_stage'), 2) < stage_priority.get(last.get('detection_stage'), 2):
                    last['detection_stage'] = current['detection_stage']
                    last['pattern_id'] = current.get('pattern_id')
                    for key in ('fingerprint_match_start', 'fingerprint_match_end',
                                'fingerprint_partial'):
                        if key in current:
                            last[key] = current[key]
                    # These travel with the stage, or a later fold reads it as grounded.
                    last['span_estimated'] = current.get('span_estimated', False)
                    if current.get(PATTERN_EDGE_UNPLACED):
                        last[PATTERN_EDGE_UNPLACED] = True
                    if current.get(PATTERN_OPEN_EDGE):
                        last[PATTERN_OPEN_EDGE] = current[PATTERN_OPEN_EDGE]
                    for key in ('text_start', 'text_end'):
                        if key in current:
                            last[key] = current[key]
                    # A member without a content match must not erase the bound.
                    if current.get('content_end') is not None:
                        last['content_end'] = current['content_end']

                # Keep sponsor and reason as a pair from the same member, so a merged
                # marker never shows one ad's sponsor with another's description. The
                # pair goes to the member covering the largest span (as with category);
                # an exact tie goes to the longer reason.
                cur_reason = current.get('reason') or ''
                last_reason = last.get('reason') or ''
                cur_label_span = _label_reach(current)
                last_label_span = last.get(_LABEL_SPAN, 0.0)
                if (cur_label_span > last_label_span
                        or (cur_label_span == last_label_span
                            and len(cur_reason) > len(last_reason))):
                    last['reason'] = cur_reason
                    last['sponsor'] = current.get('sponsor')
                    last[_LABEL_SPAN] = cur_label_span

                # Recover from a junk primary sponsor (segment name / reasoning prose)
                # picked by the label rule above: try the other member's sponsor,
                # preferring higher confidence, before giving up to None. Skipped when
                # the primary sponsor is already None (a real "no sponsor" read).
                primary_sponsor = last.get('sponsor')
                if primary_sponsor and not sanitize_sponsor_label(primary_sponsor):
                    candidates = sorted(
                        [(last_sponsor_before_merge, last_confidence_before_merge),
                         (current.get('sponsor'), current.get('confidence', 0))],
                        key=lambda c: c[1], reverse=True
                    )
                    last['sponsor'] = next(
                        (s for s in (sanitize_sponsor_label(c[0]) for c in candidates) if s),
                        None
                    )

                # #541 hold upgrade: an independent-stage overlap always corroborates;
                # a claude overlap counts only with real transcript coverage (claude
                # saw the region as a prompt hint, so on an untranscribed span it can
                # only echo it). Handles the flag on either side of the fold.
                diff_is_last = bool(last.get(DIFFERENTIAL_FLAG))
                if diff_is_last != bool(current.get(DIFFERENTIAL_FLAG)):
                    diff_side = last if diff_is_last else current
                    other = current if diff_is_last else last
                    other_stage = (cur_stage
                                   if diff_is_last else last_corroborating_stage)
                    stages_seen = set(last.get(_MEMBER_STAGES) or []) | {other_stage}
                    _set_hold(last, DIFFERENTIAL_FLAG, not _hold_released(
                        DIFFERENTIAL_FLAG, diff_side, other, stages_seen, segments))
                if release_transcript and td_last:
                    _set_hold(last, TRANSCRIPT_DIFF_FLAG, False)
            else:
                merged.append(_with_category_span(current.copy()))

        # A released gap no neighbour folded stands down only when corroborating markers of its own
        # action form one unbroken run inside it; a hole keeps it held. Its edges drop as in a fold.
        for gap in [m for m in merged if m.get(TRANSCRIPT_DIFF_FLAG)]:
            span = gap.get(TRANSCRIPT_SPAN) or gap
            if (float(span['start']), float(span['end'])) not in released_gaps:
                continue
            owners = [m for m in merged if m is not gap and not m.get(TRANSCRIPT_DIFF_FLAG)
                      and ranges_overlap(gap['start'], gap['end'], m['start'], m['end'])
                      and _corroborates_gap(m)
                      and (action_map is None
                           or effective_resolved_action(m, action_map)
                           == effective_resolved_action(gap, action_map))]
            runs = merge_runs([(max(m['start'], gap['start']), min(m['end'], gap['end']))
                               for m in owners], gap=COVERAGE_GAP_TOLERANCE)
            if len(runs) == 1:
                carry_transcript_span(owners[0], gap)
                merged[:] = [m for m in merged if m is not gap]

        merged = self._merge_overlapping_accepted_duplicates(merged, action_map=action_map)

        # Single point that sanitizes a sponsor label and validates a category.
        # An unset one stays unset: stamping 'sponsor' made a real sponsor read
        # indistinguishable from one nothing classified.
        for marker in merged:
            marker['sponsor'] = sanitize_sponsor_label(
                marker.get('sponsor'), show_name=podcast_name)
            if marker.get('category') not in SEGMENT_CATEGORIES:
                marker.pop('category', None)
            marker.pop(_CATEGORY_SPAN, None)
            marker.pop(_LABEL_SPAN, None)
            marker.pop(_MEMBER_STAGES, None)
            drop_closed_open_edge(marker)

        return merged

    def _merge_overlapping_accepted_duplicates(self, markers: list[dict],
                                               action_map: dict[str, str] | None = None
                                               ) -> list[dict]:
        """Second pass: fold duplicate accepted (non-held) markers describing the
        same ad read into one union-span marker.

        The main sweep above compares a `current` ad only against the most recent
        `last` entry, so two markers that survive it separately but still overlap
        heavily (e.g. one Claude window response splitting a single read into two
        objects, such as an 'Example segment' + 'Acme' pair) can slip through as
        duplicates. Any pair overlapping >= DUPLICATE_MARKER_OVERLAP_MIN_RATIO of
        the shorter span's duration folds into one marker spanning their union;
        sponsor is the sanitized label of the higher-confidence contributor,
        falling back to the other's, else None.

        category: when action_map is given and the pair's resolved actions differ,
        the combined marker takes the keep-resolving side's category so contested
        audio is never cut; otherwise the higher-confidence contributor's.

        Held/pending markers are never touched: a hold means a human still needs
        to see that exact span, and folding it would destroy the review context.
        """
        if len(markers) < 2:
            return markers

        result = list(markers)
        changed = True
        while changed:
            changed = False
            for i in range(len(result)):
                a = result[i]
                if a.get('held_for_review'):
                    continue
                for j in range(i + 1, len(result)):
                    b = result[j]
                    if b.get('held_for_review'):
                        continue
                    # Same rule as the main sweep: a weak detection reaching past
                    # a pattern marker is judged on its own confidence.
                    if weak_detection_extends_pattern(a, b):
                        continue
                    a_dur = a['end'] - a['start']
                    b_dur = b['end'] - b['start']
                    shorter = min(a_dur, b_dur)
                    if shorter <= 0:
                        continue
                    overlap = max(0.0, min(a['end'], b['end']) - max(a['start'], b['start']))
                    if overlap / shorter < DUPLICATE_MARKER_OVERLAP_MIN_RATIO:
                        continue

                    a_conf = a.get('confidence', 0)
                    b_conf = b.get('confidence', 0)
                    primary, other = (a, b) if a_conf >= b_conf else (b, a)
                    sponsor = (sanitize_sponsor_label(primary.get('sponsor'))
                               or sanitize_sponsor_label(other.get('sponsor')))

                    combined = a.copy()
                    note_fold(combined, b)
                    carry_transcript_span(combined, b)
                    # The flag is the reviewer's gate on member protection.
                    if b.get('merged_distinct_ads'):
                        combined['merged_distinct_ads'] = True
                    inherit_edge(combined, a if a['start'] <= b['start'] else b, 'start')
                    inherit_edge(combined, a if a['end'] >= b['end'] else b, 'end')
                    invalidate_quote_alignment(combined)
                    invalidate_word_timed_edges(combined)
                    combined['confidence'] = max(a_conf, b_conf)
                    combined['sponsor'] = sponsor
                    combined['pattern_defined'] = bool(a.get('pattern_defined')) or bool(b.get('pattern_defined'))

                    category_source = primary
                    if action_map is not None:
                        a_action = effective_resolved_action(a, action_map)
                        b_action = effective_resolved_action(b, action_map)
                        if a_action != b_action:
                            if is_keep_like(a_action):
                                category_source = a
                            elif is_keep_like(b_action):
                                category_source = b
                            # Neither side is keep-like: fall back to the
                            # higher-confidence contributor (category_source default).
                    source_category = category_source.get('category')
                    if source_category in SEGMENT_CATEGORIES:
                        combined['category'] = source_category
                    else:
                        combined.pop('category', None)
                    result[i] = combined
                    del result[j]
                    changed = True
                    break
                if changed:
                    break

        return sorted(result, key=lambda x: x['start'])

    def run_verification_detection(self, segments: list[dict],
                                    podcast_name: str = "Unknown",
                                    episode_title: str = "Unknown",
                                    slug: str = None, episode_id: str = None,
                                    episode_description: str = None,
                                    podcast_description: str = None,
                                    detection_notes: str = None,
                                    progress_callback=None,
                                    audio_analysis=None,
                                    pass1_cuts: list[dict] | None = None,
                                    action_map: dict[str, str] | None = None,
                                    max_window_ad_seconds: float | None = None) -> dict:
        """Run ad detection with the verification prompt on processed audio.

        Same sliding window approach as detect_ads() but with the verification
        system prompt and verification model setting.

        Args:
            segments: Transcript segments from re-transcribed processed audio
            podcast_name: Name of podcast
            episode_title: Title of episode
            slug: Podcast slug
            episode_id: Episode ID
            episode_description: Episode description
            podcast_description: Podcast-level description for context
            progress_callback: Optional callback(stage, percent) to report progress
            pass1_cuts: Pass-1 cuts; their pattern and fingerprint sponsors feed the content gate
            action_map: Caller-resolved category actions; resolved here when None.
        """
        if not self._has_credential('verification'):
            logger.warning("Skipping verification detection - no API key")
            return {"ads": [], "status": "failed", "error": "No API key", "retryable": False,
                    "credential_not_configured": True}

        try:
            self.initialize_client()

            # Verification re-transcribes processed audio into a fresh segment list,
            # so ids are stamped independently of pass 1's. 'random' draws its own
            # effective mode here: a separate sample from pass 1's draw.
            configured_mode, addressing_mode = self._effective_addressing_mode(
                slug=slug, episode_id=episode_id)
            detection_segments = timed_line_segments(segments)
            if addressing_mode == 'segment_ids':
                for sid, seg in enumerate(detection_segments):
                    seg['sid'] = sid

            windows = create_windows(detection_segments)
            total_duration = segments[-1]['end'] if segments else 0

            logger.info(f"[{slug}:{episode_id}] Verification: Processing {len(windows)} windows "
                       f"for {total_duration/60:.1f}min processed audio")

            system_prompt = self.get_verification_prompt()
            if addressing_mode == 'segment_ids':
                system_prompt = f"{system_prompt}{SEGMENT_ID_SYSTEM_SECTION}"
            system_prompt = f"{system_prompt}{AD_QUOTE_ANCHOR_SECTION}"
            log_assembled_system_prompt(slug, episode_id, system_prompt,
                                        label="Verification system")
            model = self.get_verification_model()

            logger.info(f"[{slug}:{episode_id}] Verification using model: {model}")

            # Before the scrub: href sponsor links live in the raw description.
            # Every stage counts: merge priority can relabel a validated pattern cut.
            episode_sponsors = _known_sponsor_matchers(
                pass1_cuts or [], episode_description)

            # Prepare description section
            description_section = ""
            podcast_description = scrub_description(podcast_description, max_length=800)
            if podcast_description:
                description_section = f"Podcast Description:\n{podcast_description}\n\n"
            description_section += format_detection_notes_block(detection_notes)

            episode_description = scrub_description(episode_description, max_length=4000)
            if episode_description:
                description_section += (
                    f"Episode Description (this describes the actual content topics discussed; "
                    f"it may also list episode sponsors):\n{episode_description}\n"
                )

            sponsor_history = self._build_known_pattern_hint(slug)
            if sponsor_history:
                description_section += sponsor_history

            # Category actions must enter at the earliest merge seam. The default
            # verification prompt requires a category; non-default actions enable the
            # same repair pass as pass 1 for custom prompts or omitted fields.
            if action_map is None:
                action_map = self._resolve_segment_action_map(slug)
            segment_categories_configured = (
                action_map is not None
                and any(action != DEFAULT_SEGMENT_ACTION
                        for action in action_map.values())
            )

            # Verification stamps every surviving ad so the merge downstream
            # can distinguish first-pass from verification.
            (final_ads, all_raw_responses, failed_windows, failure,
             category_missing, category_total, category_repaired,
             window_losses, addressing) = self._run_detection_pass(
                windows,
                pass_label='Verification',
                model=model,
                system_prompt=system_prompt,
                description_section=description_section,
                podcast_name=podcast_name,
                episode_title=episode_title,
                audio_analysis=audio_analysis,
                progress_callback=progress_callback,
                progress_base=85,
                progress_range=10,
                slug=slug,
                episode_id=episode_id,
                pass_name=PASS_AD_DETECTION_2,
                window_label_prefix='Verification Window',
                validate_timestamps=False,
                action_map=action_map,
                category_repair_enabled=segment_categories_configured,
                addressing_mode=addressing_mode,
                episode_sponsors=episode_sponsors,
                max_window_ad_seconds=self._window_ad_cap(slug, max_window_ad_seconds),
            )
            if failure is not None:
                return failure

            if category_repaired > 0:
                logger.info(
                    f"[{slug}:{episode_id}] Verification category repair "
                    f"resolved {category_repaired} missing segment "
                    f"categor{'y' if category_repaired == 1 else 'ies'}"
                )
            if segment_categories_configured and category_missing > 0:
                logger.warning(
                    f"[{slug}:{episode_id}] Verification left "
                    f"{category_missing} of {category_total} detections "
                    f"uncategorized after repair; they default to sponsor, "
                    f"so per-category actions may not apply as configured."
                )

            # Single stamping point: dedup returns copies, so stamping the
            # final list covers every surviving ad.
            for ad in final_ads:
                ad['detection_stage'] = 'verification'

            if final_ads:
                total_ad_time = sum(ad['end'] - ad['start'] for ad in final_ads)
                logger.info(f"[{slug}:{episode_id}] Verification total: {len(final_ads)} ads "
                           f"({total_ad_time/60:.1f} min)")
            else:
                logger.info(f"[{slug}:{episode_id}] Verification: No additional ads found")

            self._record_addressing_sample(
                slug, episode_id, 'verification', configured_mode, addressing_mode, addressing)

            return {
                "ads": final_ads,
                "status": "success",
                "raw_response": "\n\n".join(all_raw_responses),
                "prompt": f"Verification: Processed {len(windows)} windows",
                "model": model,
                "segment_actions": action_map,
                "windows_total": len(windows),
                "windows_failed": failed_windows,
                "windows_failure_classes": window_losses,
            }

        except STOP_EXCEPTIONS:
            raise
        except Exception as e:
            logger.error(f"[{slug}:{episode_id}] Verification detection failed: {e}")
            return {"ads": [], "status": "failed", "error": redact_log_text(str(e)),
                    "retryable": is_retryable_error(e),
                    "model_not_configured": isinstance(e, ModelNotConfiguredError)}
