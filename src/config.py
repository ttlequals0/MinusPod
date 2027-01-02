"""Centralized configuration constants: magic numbers and thresholds live here for tuning and consistency."""
import contextvars
import fnmatch
import importlib.util
import json
import logging
import math
import os
import re
import sqlite3
import string
import threading
from contextlib import contextmanager
from dataclasses import dataclass
from functools import cache, lru_cache
from typing import Any
from urllib.parse import urlparse, urlsplit

from utils.community_tags import CONSENTS, SYNC_FREQUENCIES
from utils.gpu import cuda_available
from utils.time import is_valid_timezone
from utils.url import host_matches

_tunable_logger = logging.getLogger(__name__)

_URL_PREFIX_RE = re.compile(r'^/[A-Za-z0-9_~-]+(/[A-Za-z0-9_~-]+)*$')
_URL_PREFIX_RESERVED = frozenset({'ui', 'api', 'episodes', 'health', 'opml', 'login'})


def normalize_url_prefix(raw: str) -> str:
    """Return the reverse-proxy path prefix as '/seg[/seg]' or '' when unset."""
    value = (raw or '').strip().rstrip('/')
    if not value:
        return ''
    if not value.startswith('/'):
        value = '/' + value
    if not _URL_PREFIX_RE.match(value):
        raise ValueError(
            f"MINUSPOD_URL_PREFIX must be one or more path segments such as /minuspod, got {raw!r}")
    first = value.split('/')[1]
    if first in _URL_PREFIX_RESERVED:
        raise ValueError(f"MINUSPOD_URL_PREFIX first segment {first!r} collides with an app route")
    return value


URL_PREFIX = normalize_url_prefix(os.environ.get('MINUSPOD_URL_PREFIX', ''))


def cookie_path() -> str:
    return URL_PREFIX or '/'

# ============================================================
# Confidence Thresholds (0.0 - 1.0 scale)
# ============================================================
CONFIDENCE_STRING_MAP = {
    'high': 0.95,
    'very high': 0.98,
    'medium': 0.75,
    'moderate': 0.75,
    'low': 0.50,
    'very low': 0.30,
}

LOW_CONFIDENCE = 0.50           # Warn/flag for review
REJECT_CONFIDENCE = 0.30        # Auto-reject as false positive
HIGH_CONFIDENCE_OVERRIDE = 0.90 # Override duration limits if above this
OVER_LENGTH_ACCEPT_CONFIDENCE = 0.95  # With holds off, an LLM over-length ad above this is cut, not held
MIN_CUT_CONFIDENCE = 0.80       # Minimum to actually remove from audio

# ============================================================
# Duration Limits (seconds)
# ============================================================
MIN_AD_DURATION = 7.0           # Reject if shorter (quick mentions ~10s minimum)
SHORT_AD_WARN = 30.0            # Warn if shorter than 30s
LONG_AD_WARN = 180.0            # Warn if longer than 3 min
DETECTION_NOTES_MAX_CHARS = 1000  # Per-feed detection notes cap
MAX_AD_DURATION = 300.0         # Needs a confirmed sponsor past this (5 min)
MAX_AD_DURATION_CONFIRMED = 900.0  # Allow 15 min if sponsor confirmed
MIN_UNCOVERED_TAIL_DURATION = 15.0  # Min seconds for an uncovered tail to be preserved

# Hold-reason constants (Phase C held-for-review). Stored in ad['hold_reason'].
HOLD_REASON_MAX_DURATION = 'max_duration'
HOLD_REASON_NO_CUE = 'no_cue_evidence'
HOLD_REASON_NO_SPLICE = 'no_splice_evidence'
HOLD_REASON_REVIEWER_CONTRADICTION = 'reviewer_contradiction'
HOLD_REASON_REVIEWER_BOUNDARY_CONFLICT = 'reviewer_boundary_conflict'
HOLD_REASON_REVIEWER_INCONCLUSIVE_BOUNDS = 'reviewer_inconclusive_bounds'
# The review call failed and no independent evidence backs the bounds.
HOLD_REASON_REVIEWER_FAILED = 'reviewer_failed'
HOLD_REASON_ESTIMATED_PATTERN = 'estimated_pattern_bounds'
# The reviewer rejected a span that carries measured evidence or a confirmed
# sponsor: a human decides, the reject alone does not drop it.
HOLD_REASON_REVIEWER_REJECT_CONFLICT = 'reviewer_reject_conflict'
HOLD_REASON_UNCORROBORATED_TAIL = 'uncorroborated_tail'
HOLD_REASON_DIFFERENTIAL_UNCORROBORATED = 'differential_uncorroborated'
# A standalone pass-2 detection that overlaps no pass-1 marker: too low a
# confidence to auto-cut, too high to silently discard (see
# _gate_verification_ads_by_confidence's fall-through in processing.py).
HOLD_REASON_VERIFICATION_MISS = 'verification_miss'
# No longer stamped: a pass-2 finding inside a kept span is dropped, not held.
# Kept so markers persisted under the old rule still resolve their hold reason.
HOLD_REASON_VERIFICATION_KEPT_CONFLICT = 'verification_kept_conflict'
HOLD_REASON_CUE_TEMPLATE_UNPROVEN = 'cue_template_unproven'
HOLD_REASON_CUE_LOW_CONFIDENCE = 'cue_low_confidence'
HOLD_REASON_LARGE_VAD_GAP = 'large_vad_gap_extension'
# An LLM span with no category or an audio-only reason whose transcript holds no ad language (#807).
HOLD_REASON_NO_TRANSCRIPT_EVIDENCE = 'no_transcript_evidence'
# A marker mostly inside a Whisper repetition loop: the transcript proves nothing there.
HOLD_REASON_TRANSCRIPT_LOOP = 'transcript_loop'
# An upstream-transcript-differential gap the LLM did not corroborate (2.98.0).
HOLD_REASON_TRANSCRIPT_DIFFERENTIAL = 'transcript_differential_unreviewed'
# A saved user confirm made against a download whose length differs from the current audio.
HOLD_REASON_CONFIRM_AUDIO_CHANGED = 'confirm_audio_changed'
# Uncorroborated cuts that together exceed the episode cut-share limit.
HOLD_REASON_HIGH_CUT_SHARE = 'high_cut_share'
# Default for max_uncorroborated_cut_share, percent of the episode; 0 disables the guard.
MAX_UNCORROBORATED_CUT_SHARE = 50.0
# Original durations further apart than this are different audio files, so a saved confirm's timestamps no longer apply.
CONFIRM_AUDIO_DURATION_TOLERANCE_SECONDS = 1.0
# Candidate-only holds whose rejected text must not seed cross-episode false-positive matching.
SNIPPET_EXCLUDED_HOLD_REASONS = frozenset({
    HOLD_REASON_DIFFERENTIAL_UNCORROBORATED, HOLD_REASON_TRANSCRIPT_DIFFERENTIAL,
    HOLD_REASON_TRANSCRIPT_LOOP, HOLD_REASON_HIGH_CUT_SHARE,
    HOLD_REASON_CONFIRM_AUDIO_CHANGED,
})
# Stages whose markers count as those holds even after hold_reason was popped.
SNIPPET_EXCLUDED_STAGE_REASONS = {
    'dai_differential': HOLD_REASON_DIFFERENTIAL_UNCORROBORATED,
    'transcript_differential': HOLD_REASON_TRANSCRIPT_DIFFERENTIAL,
}
# SQL fragment and params excluding those reasons from false-positive text reads.
SNIPPET_EXCLUDED_SQL = (
    f"(pc.source_hold_reason IS NULL OR pc.source_hold_reason NOT IN "
    f"({', '.join('?' * len(SNIPPET_EXCLUDED_HOLD_REASONS))}))")
SNIPPET_EXCLUDED_SQL_PARAMS = tuple(sorted(SNIPPET_EXCLUDED_HOLD_REASONS))
# Share of an evidence-gated span a measured DAI core must cover to stand in for transcript evidence.
EVIDENCE_GATE_DAI_CORE_MIN_COVERAGE = 0.5
# Holds only the reviewer stamps; recut validation cannot re-derive them.
REVIEWER_HOLD_REASONS = frozenset({
    HOLD_REASON_REVIEWER_CONTRADICTION,
    HOLD_REASON_REVIEWER_BOUNDARY_CONFLICT,
    HOLD_REASON_REVIEWER_INCONCLUSIVE_BOUNDS,
    HOLD_REASON_REVIEWER_FAILED,
    HOLD_REASON_REVIEWER_REJECT_CONFLICT,
})
# Holds recut validation cannot re-derive: the reviewer's, plus the cut-share guard's.
RECUT_PRESERVED_HOLD_REASONS = REVIEWER_HOLD_REASONS | {
    HOLD_REASON_HIGH_CUT_SHARE,
    HOLD_REASON_CONFIRM_AUDIO_CHANGED,
}
ALL_HOLD_REASONS = frozenset(v for k, v in globals().items() if k.startswith('HOLD_REASON_'))

# Segment categories (issue #565): what kind of content a marker spans. A
# marker may carry none: unset means no stage classified it, and only action
# resolution defaults (see normalize_segment_category). A manual add defaults to DEFAULT_SEGMENT_CATEGORY.
SEGMENT_CATEGORIES = ('sponsor', 'cross_promo', 'self_promo', 'interaction',
                      'intro', 'outro', 'recap')
DEFAULT_SEGMENT_CATEGORY = 'sponsor'
SEGMENT_ACTIONS = ('remove', 'beep', 'keep', 'mark')
DEFAULT_SEGMENT_ACTION = 'remove'


def is_keep_like(action: str | None) -> bool:
    """True for 'keep' or 'mark': both leave the audio in place."""
    return action in ('keep', 'mark')


# Segment action override rows: what happens to a marker whose category resolves to keep or mark when it
# is a defined-pattern match ('known_pattern') or overlaps a measured cross-fetch differential region
# ('inserted_ad'). 'category' leaves the category's own action.
SEGMENT_OVERRIDE_KEYS = ('known_pattern', 'inserted_ad')
SEGMENT_OVERRIDE_CATEGORY = 'category'
SEGMENT_OVERRIDE_ACTIONS = (SEGMENT_OVERRIDE_CATEGORY, 'remove', 'beep', 'mark', 'keep')
DEFAULT_SEGMENT_OVERRIDE_ACTIONS = {'known_pattern': 'remove', 'inserted_ad': 'remove'}


# Display names for the categories. Mirrors SEGMENT_CATEGORY_LABELS in
# frontend/src/utils/segmentCategory.ts; keep the two in sync.
SEGMENT_CATEGORY_LABELS = {
    'sponsor': 'Sponsor',
    'cross_promo': 'Cross-promo',
    'self_promo': 'Self-promo',
    'interaction': 'Interaction',
    'intro': 'Intro',
    'outro': 'Outro',
    'recap': 'Recap',
}


# Spelled-out forms a model reaches for instead of the canonical category.
SEGMENT_CATEGORY_ALIASES = {
    'self_promotion': 'self_promo',
    'selfpromo': 'self_promo',
    'cross_promotion': 'cross_promo',
    'crosspromo': 'cross_promo',
    'sponsorship': 'sponsor',
}


def repair_segment_category(value):
    """A known category from any spelling, or None.

    Spacing, case and hyphens vary between providers ("Cross-Promo"); the vocabulary does not. A position word
    like "pre-roll", or a bare "ad", is not a category and stays rejected.
    """
    if not isinstance(value, str):
        return None
    candidate = value.strip().lower().replace('-', '_').replace(' ', '_')
    candidate = SEGMENT_CATEGORY_ALIASES.get(candidate, candidate)
    return candidate if candidate in SEGMENT_CATEGORIES else None


def normalize_segment_category(value: Any) -> str:
    """Return value if it is a known segment category, else 'sponsor'.

    For resolving a per-category action, where an unknown category must resolve to something and 'sponsor' is
    the conservative choice (cut it). Do not use this to record or display a category: an unset one stays
    unset so 'sponsor' keeps meaning a real sponsor read.
    """
    return value if value in SEGMENT_CATEGORIES else DEFAULT_SEGMENT_CATEGORY


AD_CATEGORIES = ('sponsor', 'cross_promo', 'self_promo', 'interaction')


def _has_fingerprint_evidence(marker: dict) -> bool:
    """A merged-in fingerprint member counts; lazy import, utils imports this module."""
    from utils.markers import recorded_member_spans
    return any(span.get('stage') == 'fingerprint' for span in recorded_member_spans(marker))


def _validation(m: dict) -> dict:
    return m.get('validation') or {}


_KNOWN_AD_EVIDENCE = (
    ('user confirmed', lambda m: bool(_validation(m).get('user_confirmed')) or m.get('_confirmed_correction') is not None),
    ('reviewer confirmed', lambda m: m.get('reviewer_verdict') == 'confirmed'),
    ('fingerprint', lambda m: m.get('fingerprint_match_start') is not None or _has_fingerprint_evidence(m)),
    ('pattern', lambda m: bool(m.get('pattern_defined')
                               or (m.get('pattern_id') is not None and m.get('sponsor')))),
    ('known sponsor', lambda m: bool(m.get('sponsor_known') or _validation(m).get('sponsor_confirmed'))),
    ('verified span', lambda m: bool(_validation(m).get('confirmed_span'))),
    ('community mark', lambda m: m.get('source') == 'sponsorblock'),
)


def known_ad_evidence(marker: dict) -> list[str]:
    """Labels of the evidence that makes a marker a known ad, in table order."""
    return [label for label, hit in _KNOWN_AD_EVIDENCE if hit(marker)]


def is_known_ad(marker: dict) -> bool:
    """An ad-category marker with evidence beyond an LLM guess; it always cuts."""
    return (normalize_segment_category(marker.get('category')) in AD_CATEGORIES
            and bool(known_ad_evidence(marker)))


# Per-category community-sync acceptance (issue #565): which categories this
# install pulls from community sync. Defaults to every category, so an
# upgrade with an unset setting syncs exactly as it did before this feature.
# Sync-history copies kept for rollback; older ones are pruned.
COMMUNITY_SNAPSHOTS_KEEP_MIN = 1
COMMUNITY_SNAPSHOTS_KEEP_MAX = 3
DEFAULT_COMMUNITY_SYNC_CATEGORIES_JSON = json.dumps(list(SEGMENT_CATEGORIES))


def resolve_community_sync_categories(raw_json: str | None) -> list[str]:
    """Parse community_sync_categories JSON into accepted categories, falling back to every category on
    missing, blank or malformed input. An explicit empty list is kept (deliberate "accept nothing"), not
    treated as unset.
    """
    if not raw_json:
        return list(SEGMENT_CATEGORIES)
    try:
        parsed = json.loads(raw_json)
    except (TypeError, ValueError):
        return list(SEGMENT_CATEGORIES)
    if not isinstance(parsed, list):
        return list(SEGMENT_CATEGORIES)
    return [c for c in parsed if c in SEGMENT_CATEGORIES]


def resolve_jit_blocked_user_agents(raw_json: str | None) -> list[str]:
    """Parse jit_blocked_user_agents JSON into patterns, empty on bad input."""
    if not raw_json:
        return []
    try:
        parsed = json.loads(raw_json)
    except (TypeError, ValueError):
        return []
    if not isinstance(parsed, list):
        return []
    return [p.strip() for p in parsed if isinstance(p, str) and p.strip()]


def user_agent_is_jit_blocked(user_agent: str | None, patterns: list[str]) -> bool:
    """True when the agent matches a pattern. A leading '^' anchors to the
    start, which short agents like 'atc/' need so they cannot match mid-string.
    """
    if not user_agent or not patterns:
        return False
    low = user_agent.lower()
    for p in patterns:
        pat = p.lower()
        if pat.startswith('^'):
            if low.startswith(pat[1:]):
                return True
        elif pat in low:
            return True
    return False


def _merge_known_actions(merged: dict[str, str], parsed: dict, keys, actions) -> dict[str, str]:
    """Overlay the entries of `parsed` whose key and action are both known onto `merged`."""
    for key, action in parsed.items():
        if key in keys and action in actions:
            merged[key] = action
    return merged


def resolve_segment_category_actions_map(
        raw_json: str | None,
        baseline: dict[str, str] | None = None) -> dict[str, str]:
    """Parse segment_category_actions JSON and merge over `baseline` (default: every category at
    DEFAULT_SEGMENT_ACTION).

    Invalid JSON, non-dict payloads and unknown category/action pairs are ignored rather than clearing keys.
    Pass a prior result as `baseline` to layer another override on top.
    """
    merged = dict(baseline) if baseline is not None else {
        cat: DEFAULT_SEGMENT_ACTION for cat in SEGMENT_CATEGORIES}
    if not raw_json:
        return merged
    try:
        parsed = json.loads(raw_json)
    except (TypeError, ValueError):
        return merged
    if not isinstance(parsed, dict):
        return merged
    return _merge_known_actions(merged, parsed, SEGMENT_CATEGORIES, SEGMENT_ACTIONS)


def resolve_segment_override_actions_map(
        raw_json: str | dict | None,
        baseline: dict[str, str] | None = None) -> dict[str, str]:
    """Parse segment_override_actions JSON and merge it over `baseline` (default: DEFAULT_SEGMENT_OVERRIDE_ACTIONS).

    Invalid JSON, non-dict payloads and unknown key/action pairs are ignored. Pass a prior result as
    `baseline` to layer a per-feed override on top of the global map.
    """
    merged = dict(baseline) if baseline is not None else dict(DEFAULT_SEGMENT_OVERRIDE_ACTIONS)
    if not raw_json:
        return merged
    parsed = raw_json
    if not isinstance(parsed, dict):
        try:
            parsed = json.loads(raw_json)
        except (TypeError, ValueError):
            return merged
    if not isinstance(parsed, dict):
        return merged
    return _merge_known_actions(merged, parsed, SEGMENT_OVERRIDE_KEYS, SEGMENT_OVERRIDE_ACTIONS)


def segment_override_actions_error(value: dict) -> str | None:
    """The first unknown override row or action in `value`, as a message without a field prefix."""
    for key, action in value.items():
        if key not in SEGMENT_OVERRIDE_KEYS:
            return f"unknown override '{key}'"
        if action not in SEGMENT_OVERRIDE_ACTIONS:
            return f"unknown action '{action}' for '{key}'"
    return None


def inserted_ad_row_for_legacy_switch(keeps: bool) -> str:
    """The Inserted ads row the retired dai_differential_overrides_keep switch maps to."""
    return 'remove' if keeps else SEGMENT_OVERRIDE_CATEGORY


def legacy_switch_from_inserted_ad_row(row: str) -> bool:
    """The retired dai_differential_overrides_keep value derived from the Inserted ads row."""
    return row != SEGMENT_OVERRIDE_CATEGORY


class SegmentActions(dict):
    """A feed's category -> action map that also carries its resolved override rows in `overrides`.

    Behaves as the plain category map everywhere; code that applies the override rows reads them
    through segment_override_action, which falls back to DEFAULT_SEGMENT_OVERRIDE_ACTIONS for a plain dict.
    """

    def __init__(self, actions: dict[str, str], overrides: dict[str, str] | None = None):
        super().__init__(actions)
        self.overrides = resolve_segment_override_actions_map(overrides)


def segment_override_action(actions: dict | None, key: str) -> str:
    """The resolved override row `key` of a feed's action map."""
    overrides = getattr(actions, 'overrides', None) or DEFAULT_SEGMENT_OVERRIDE_ACTIONS
    return overrides.get(key, DEFAULT_SEGMENT_OVERRIDE_ACTIONS[key])


def overridden_keep_action(marker: dict, action: str | None, actions: dict | None,
                           differential_region=None) -> tuple[str | None, str | None, dict | None]:
    """Apply the override rows to a marker whose category resolves to `action`.

    Only a keep-like `action` is overridden. A defined-pattern match takes the 'known_pattern' row; a
    marker overlapping a measured differential region (`differential_region`, a zero-argument lookup
    returning the region or None, called only when that row can apply) takes the 'inserted_ad' row.
    A row set to 'category' does not apply, and the next rule is tried.

    Returns:
        The resulting action, the key of the row that decided it (None when no row applied) and the
        differential region that decided it (None unless the 'inserted_ad' row did).
    """
    if not is_keep_like(action):
        return action, None, None
    pattern_row = segment_override_action(actions, 'known_pattern')
    if marker.get('pattern_defined') and pattern_row != SEGMENT_OVERRIDE_CATEGORY:
        return pattern_row, 'known_pattern', None
    inserted_row = segment_override_action(actions, 'inserted_ad')
    if inserted_row != SEGMENT_OVERRIDE_CATEGORY and differential_region is not None:
        region = differential_region()
        if region is not None:
            return inserted_row, 'inserted_ad', region
    return action, None, None


# Ad chapters: segments left in the audio published as skippable chapters.
AD_CHAPTER_SNAP_SECONDS = 2.0
AD_CHAPTER_KINDS = frozenset({'ad', 'resume'})


def valid_ad_chapter_title_format(value) -> bool:
    """A title template must be non-empty and use only bare {category} or {label}
    fields; parsed rather than formatted so {category.foo} and friends are rejected."""
    if not isinstance(value, str) or not value.strip():
        return False
    try:
        fields = list(string.Formatter().parse(value))
    except ValueError:
        return False
    return all(name is None or (name in ('category', 'label') and not spec and not conv)
               for _, name, spec, conv in fields)


# Hold reasons pass-2 auto-approval may release when the verification pass independently re-detects the held
# span at cut confidence. A fail-closed allowlist: a new hold reason is not auto-approvable until added here.
# Out on purpose: no_cue_evidence (pass-2 ads never carry cue evidence, so approving would neutralize cue
# gating), max_duration (the auto-filed confirm would force-accept it past the validator's re-check on
# recut), verification_miss (pass 2 is the source of these holds; approving them would let it approve its own
# products). In: reviewer_boundary_conflict and estimated_pattern_bounds, where a pass-2 re-detection is the
# independent second opinion or measurement pass 1 could not make.
PASS2_AUTOAPPROVE_HOLD_REASONS = frozenset({
    HOLD_REASON_DIFFERENTIAL_UNCORROBORATED,
    HOLD_REASON_REVIEWER_BOUNDARY_CONFLICT,
    HOLD_REASON_REVIEWER_CONTRADICTION,
    HOLD_REASON_NO_SPLICE,
    HOLD_REASON_UNCORROBORATED_TAIL,
    HOLD_REASON_ESTIMATED_PATTERN,
})



# Marker flag on a hold for audio a reviewer trim excluded but the clamp rules put back; only an operator settles it.
OVERRULED_TRIM_KEY = 'reviewer_overruled_trim'


def _is_wordless_reject_hold(hold: dict) -> bool:
    """A reviewer reject hold over a span the transcript had no words in: the reject judged no speech."""
    return (hold.get('hold_reason') == HOLD_REASON_REVIEWER_REJECT_CONFLICT
            and hold.get('reviewer_saw_no_text') is True)


EDGE_TOLERANCE = 0.05


def finite_number(value) -> float | None:
    """Value as a finite float, or None when it is not one."""
    if isinstance(value, bool):  # float(True) == 1.0, not a timestamp
        return None
    try:
        number = float(value)
    except (OverflowError, TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def cue_snapped_from(ad: dict, edge: str) -> float | None:
    """The edge's value before a template cue snap that still holds, else None."""
    rec = (ad.get('cue_snap') or {}).get(edge)
    if not isinstance(rec, dict):
        return None
    value = finite_number(ad.get(edge))
    original = finite_number(rec.get('original'))
    shift = finite_number(rec.get('shift_seconds'))
    if (value is None or original is None or shift is None or rec.get('template_id') is None
            or rec.get('source') != AUDIO_CUE_SOURCE_TEMPLATE
            or abs(value - original - shift) > EDGE_TOLERANCE):
        return None
    return original


def _is_cue_backed_reject_hold(hold: dict) -> bool:
    """A reviewer reject hold with an edge still on a template ad-break cue; a remainder pass 2 left out never counts."""
    return (hold.get('hold_reason') == HOLD_REASON_REVIEWER_REJECT_CONFLICT
            and not hold.get('pass2_hold_remainder')
            and any(cue_snapped_from(hold, edge) is not None
                    and hold['cue_snap'][edge].get('cue_type') in AD_BREAK_CUE_TYPES
                    for edge in ('start', 'end')))


def _is_releasable_reject_hold(hold: dict) -> bool:
    """A reviewer reject hold a pass-2 re-detection may settle: wordless, or backed by an ad-break cue."""
    return _is_wordless_reject_hold(hold) or _is_cue_backed_reject_hold(hold)


def pass2_may_autoapprove(hold: dict) -> bool:
    """Whether a pass-2 re-detection may auto-approve this hold: the allowlist or a releasable reject."""
    if hold.get(OVERRULED_TRIM_KEY):
        return False
    return hold.get('hold_reason') in PASS2_AUTOAPPROVE_HOLD_REASONS or _is_releasable_reject_hold(hold)


# Holds a reviewed pass-2 subspan may release: the auto-approve set plus the reviewer
# abstentions and transcript gaps, where a review of the narrower span is the missing second look.
PASS2_REVIEWED_RELEASE_HOLD_REASONS = PASS2_AUTOAPPROVE_HOLD_REASONS | frozenset({
    HOLD_REASON_REVIEWER_INCONCLUSIVE_BOUNDS,
    HOLD_REASON_REVIEWER_FAILED,
    HOLD_REASON_TRANSCRIPT_DIFFERENTIAL,
})


def pass2_may_release(hold: dict) -> bool:
    """Whether a reviewed pass-2 subspan, or a pass-2 confirm on recut, may release this hold."""
    if hold.get(OVERRULED_TRIM_KEY):
        return False
    return hold.get('hold_reason') in PASS2_REVIEWED_RELEASE_HOLD_REASONS or _is_releasable_reject_hold(hold)

# Of those, the reasons a pass-2 ad may only corroborate by covering the held span, never by agreeing with the
# reviewer's stored proposal: that proposal is the trim the hold was created to block, so approving it would
# ship the measured member the hold protects.
PASS2_COVERAGE_ONLY_HOLD_REASONS = frozenset({
    HOLD_REASON_REVIEWER_BOUNDARY_CONFLICT,
})

# A pass-2 detection corroborates a differential hold (stamping it for
# auto-approval) only when at least this fraction of the pass-2 span lies
# inside the held span...
PASS2_DIFFERENTIAL_AUTOAPPROVE_MIN_AD_INSIDE = 0.5
# ...and the detection covers at least this fraction of the held span, so a short ad inside a long hold cannot
# approve the whole hold. Deliberately below 0.9: differential hold tails carry alignment padding the detection
# rightly excludes (a 240s hold with 24s of padding scored 0.899 and stayed audible), and the auto-approve
# confirm is trimmed to the corroborated span, so the uncovered remainder is never cut on this threshold.
PASS2_DIFFERENTIAL_AUTOAPPROVE_MIN_HOLD_COVERAGE = 0.75
# An estimated hold is approved on containment alone: the pass-2 ad must lie
# at least this far inside it, since the confirm is clipped to the ad anyway.
PASS2_ESTIMATED_AUTOAPPROVE_MIN_AD_INSIDE = 0.9
# An auto-approve confirm is filed trimmed only when the attested span is
# narrower than the hold by more than this per edge; smaller deltas are
# float noise, not a meaningful trim.
PASS2_AUTOAPPROVE_TRIM_SLACK_S = 0.5
# A pass-2 release of a differential hold widens to the measured cross-fetch core over audio
# with no transcript word in it; a word reaching this far or less into that audio is timing slop.
PASS2_DAI_RELEASE_WORD_SLOP_S = 0.25
# Wordless audio is not proof of an ad, so each edge moves at most this far.
PASS2_DAI_RELEASE_MAX_EXTEND_S = 15.0
# text_snippet prefix of pass-2 auto-filed confirms; those rows never become
# user keep ranges, so a machine trim cannot protect audio from later cuts.
PASS2_AUTOAPPROVE_SNIPPET_PREFIX = 'auto-approved: pass-2'
# pattern_corrections.origin values: a user decision vs a pass-2 auto-filed confirm.
CORRECTION_ORIGIN_USER = 'user'
CORRECTION_ORIGIN_AUTO_PASS2 = 'auto_pass2'

# Validation flag on a reviewer reject a recut kept out of the audio.
REVIEWER_REJECT_PRESERVED_FLAG = 'reviewer_reject_preserved'

# Second acceptance path: a contradiction hold carries the reviewer's own proposed ad sub-span. When the
# pass-2 detection and that proposal agree (IoU of the two sub-spans at or above this bar), two independent
# signals named the same audio; corroborate on the agreement instead of on coverage of the padded hold.
PASS2_AUTOAPPROVE_PROPOSED_IOU = 0.8


def is_cue_backed(ad) -> bool:
    """Single source of truth for the cue gate: an ad is exempt from cue-gated holding when it has an
    audio-cue snap, came from a cue pair or cue match, or is a manual (human) marker.

    Used by the validator hold rules and the pass-1 gate.
    """
    return (bool(ad.get('cue_snap'))
            or ad.get('detection_stage') in ('cue_pair', CUE_MATCH_STAGE, 'manual'))


def measured_evidence(ad) -> list[str]:
    """Every measured signal backing an ad: its own stage, the measured stages
    it merged in, a cue snap, and a validator-confirmed sponsor."""
    # Lazy: utils.markers imports this module at top level.
    from utils.markers import MEASURED_EVIDENCE_STAGES, recorded_member_spans
    stages = {ad.get('detection_stage')}
    stages.update(span.get('stage') for span in recorded_member_spans(ad))
    evidence = sorted(s for s in stages if s in MEASURED_EVIDENCE_STAGES)
    # A cue pair's snap records describe the same two cues the stage already counts.
    if 'cue_pair' not in evidence and (is_edge_cue_snapped(ad, 'start') or is_edge_cue_snapped(ad, 'end')):
        evidence.append('cue_snap')
    if (ad.get('validation') or {}).get('sponsor_confirmed'):
        evidence.append('sponsor_confirmed')
    return evidence


def is_edge_cue_snapped(ad, edge: str) -> bool:
    """True when the given edge ('start' or 'end') was snapped to a template
    cue. A cue-anchored edge is measured evidence; text heuristics (phrase
    refinement, content extension) must not move it."""
    return bool((ad.get('cue_snap') or {}).get(edge))


def is_pending_review(marker) -> bool:
    """A marker awaiting a human decision: held for review and not cut. Single source of truth for the
    pending-review bucket and count.

    Missing was_cut defaults to True (cut) here; the API defaults it by episode status instead, so a legacy
    marker without the field is never counted as a phantom pending review.
    """
    return bool(marker.get('held_for_review')) and not marker.get('was_cut', True)


def is_cut_marker(marker) -> bool:
    """A marker whose span was removed from the audio: cut, not keep-like and not pending review."""
    return (marker.get('was_cut') is True and not is_keep_like(marker.get('action_applied'))
            and not is_pending_review(marker))


def is_queued(pattern) -> bool:
    """A learned pattern waiting for its automatic cleanup review, so it takes no part in matching or sharing."""
    return bool(pattern and pattern.get('cleanup_queued'))


def refreshed_keep_like_action(marker, actions: dict[str, str] | None) -> str | None:
    """Re-resolve keep-like actions from feed config; preserve held or unmapped actions and never cut.

    The override rows apply as in processing: a defined-pattern match, or a marker stamped as
    overlapping a differential region, follows its row when that row is keep or mark.
    """
    action = marker.get('action_applied')
    category = marker.get('category')
    if (actions is not None and is_keep_like(action) and not is_pending_review(marker)
            and category in SEGMENT_CATEGORIES):
        resolved = overridden_keep_action(
            marker, actions.get(category, action), actions,
            differential_region=lambda: {} if marker.get('keep_overridden_by_differential') else None)[0]
        if is_keep_like(resolved):
            return resolved
    return action


def count_pending_review(markers) -> int:
    """Number of markers awaiting review; persisted as pending_review_count."""
    return sum(1 for m in markers if is_pending_review(m))


def count_not_cut(markers) -> int:
    """Number of markers that stayed in the audio and are not pending review (e.g. a rejected correction).

    Missing was_cut defaults to True (cut), matching is_pending_review. A keep/mark-action marker is
    intentionally left in the audio, not a miss, so it is excluded: it must never inflate the
    notification-facing not-cut/miss count.
    """
    return sum(1 for m in markers
               if not m.get('was_cut', True) and not is_pending_review(m)
               and not is_keep_like(m.get('action_applied')))


@lru_cache(maxsize=256)
def _parsed_skip_patterns(patterns_json):
    """Lowercased pattern tuple for patterns_json, cached so a feed's list is parsed once."""
    try:
        patterns = json.loads(patterns_json)
    except (ValueError, TypeError):
        return ()
    return tuple(str(p).lower() for p in patterns if p)


DESCRIPTION_CHAPTER_STAGE = 'description_chapter'
CHAPTER_TRIM_SOURCES = ('generated_chapter', 'upstream_chapter')


def _matches_skip_patterns(text, patterns_json):
    """Case-insensitive fnmatch of text against the pattern list encoded in patterns_json."""
    if not text or not patterns_json:
        return False
    low = text.lower()
    return any(fnmatch.fnmatch(low, p) for p in _parsed_skip_patterns(patterns_json))


def title_matches_skip_patterns(title, patterns_json):
    """Case-insensitive fnmatch against the feed's title skip list."""
    return _matches_skip_patterns(title, patterns_json)


def title_filtered(title, skip_json, include_json):
    """True when the title matches a skip pattern, or matches no pattern of a non-empty include list."""
    if title_matches_skip_patterns(title, skip_json):
        return True
    return bool(_parsed_skip_patterns(include_json)) and not _matches_skip_patterns(title, include_json)


def _description_plain_text(description):
    """Description HTML reduced to lowercase-ready plain text for matching."""
    from utils.prompt import strip_html  # lazy: utils imports audio, which imports config
    return re.sub(r'\s+', ' ', strip_html(description)).strip()


def description_matches_skip_patterns(description, patterns_json):
    """Case-insensitive fnmatch against the feed's description skip list, HTML stripped."""
    if not description or not patterns_json:
        return False
    return _matches_skip_patterns(_description_plain_text(description), patterns_json)


def duration_outside_feed_range(duration, podcast):
    """Compare known RSS duration against inclusive per-feed bounds."""
    if not isinstance(duration, (int, float)) or isinstance(duration, bool):
        return False
    if not math.isfinite(duration) or duration <= 0:
        return False
    podcast = podcast or {}
    minimum = podcast.get('min_duration_seconds')
    maximum = podcast.get('max_duration_seconds')
    return ((minimum is not None and duration < minimum)
            or (maximum is not None and duration > maximum))


def episode_matches_feed_filters(episode, podcast):
    """Apply title, description, and RSS-duration exclusions without downloading audio."""
    podcast = podcast or {}
    return (title_filtered(episode.get('title'), podcast.get('title_skip_patterns'),
                           podcast.get('title_include_patterns'))
            or description_matches_skip_patterns(episode.get('description'), podcast.get('description_skip_patterns'))
            or duration_outside_feed_range(episode.get('rss_duration'), podcast))

# Ad evidence thresholds
CONTENT_DURATION_THRESHOLD = 120.0  # Segments >= this without evidence are likely content
LOW_EVIDENCE_WARN_THRESHOLD = 60.0  # Warn for segments >= this without evidence

# Ad detector specific durations
SHORT_GAP_THRESHOLD = 120.0          # 2 minutes - gap between ads to merge
MAX_MERGED_DURATION = 300.0          # 5 minutes max for merged ads
MIN_CONTENT_BETWEEN_ADS_SECONDS = 12.0  # default threshold for cross-ad-break filler merge
MIN_OVERLAP_TOLERANCE = 120.0   # 2 min tolerance for boundary ads
MAX_AD_DURATION_WINDOW = 420.0  # 7 min max (longest reasonable sponsor read)

# ============================================================
# Position Windows (as fraction of episode duration 0.0 - 1.0)
# ============================================================
PRE_ROLL = (0.0, 0.05)          # First 5%
MID_ROLL_1 = (0.15, 0.85)       # Continuous mid-roll coverage
POST_ROLL = (0.95, 1.0)         # Last 5%

# ============================================================
# Positional Prior (issue #360, opt-in experiment)
# ============================================================
POSITIONAL_PRIOR_MIN_EPISODES = 5        # Feed needs this many learnable episodes
POSITIONAL_PRIOR_RECENT_EPISODES = 30    # Most-recent window so format changes age out
POSITIONAL_PRIOR_MIN_EPISODE_SECONDS = 60  # Trailers/bonus clips below this never feed learning
POSITIONAL_PRIOR_MIN_ZONE_SUPPORT = 0.60 # Zone must appear in >= 60% of considered episodes
POSITIONAL_PRIOR_CLUSTER_GAP = 0.05      # Normalized gap-merge threshold for 1D clustering
POSITIONAL_PRIOR_MAX_ZONE_SPAN = 0.10    # Max normalized cluster width; breaks drift chaining
POSITIONAL_PRIOR_ZONE_MARGIN = 0.03      # Padding around cluster min/max -> zone bounds
POSITIONAL_PRIOR_MAX_ZONES = 6
POSITIONAL_PRIOR_EVENT_DEDUPE_GAP = 0.02 # Events this close within an episode count once
POSITIONAL_PRIOR_MIN_LLM_CONFIDENCE = 0.85  # Untrusted-stage cuts below this never feed the prior
POSITIONAL_PRIOR_MIN_BOOST = 0.05        # Boost at the support gate, same as today's mid-roll boost
POSITIONAL_PRIOR_MAX_BOOST = 0.10        # Boost at 100% zone support, same as today's pre-roll boost
POSITIONAL_PRIOR_MAX_DURATION_RATIO = 2.0  # Prior skipped when episode/median length ratio exceeds this
POSITIONAL_PRIOR_HISTOGRAM_BUCKETS = 20  # Position-distribution bins for the UI panel (keep a divisor of 100 for clean axis labels)

# ============================================================
# Ad Limits
# ============================================================
MAX_AD_PERCENTAGE = 0.30        # 30% of episode is suspicious
MAX_ADS_PER_5MIN = 1            # More than 1 ad per 5 min is suspicious
MERGE_GAP_THRESHOLD = 5.0       # Merge ads within 5s
MAX_SILENT_GAP = 30.0           # Merge ads across silent gaps up to 30s
SILENT_REMAINDER_MIN_COVERAGE = 0.95  # Measured silence share an estimated remainder needs to be cut with its ad

# ============================================================
# Pattern Matching
# ============================================================
PODCAST_TO_NETWORK_THRESHOLD = 3   # Patterns needed for network promotion
NETWORK_TO_GLOBAL_THRESHOLD = 2    # Networks needed for global promotion
PROMOTION_SIMILARITY_THRESHOLD = 0.75  # TF-IDF similarity for pattern merging
SPONSOR_GLOBAL_THRESHOLD = 3       # Podcasts with same sponsor for global promotion
PATTERN_CORRECTION_OVERLAP_THRESHOLD = 0.5  # 50% overlap triggers duration correction
PATTERN_TIGHTEN_MIN_EXCESS_SECONDS = 15.0  # Pattern span overshoot before LLM bounds win
PATTERN_TIGHTEN_MIN_CONFIDENCE = 0.9       # LLM confidence needed to tighten a pattern span
# Overlap a pattern match may share with a neighbour of another category and still count as touching it:
# the fingerprint matcher places an alignment to within one second, and LLM edges are coarser still.
PATTERN_SEAM_OVERLAP_SECONDS = 1.0
# Overlap a full fingerprint match may share with the tail of a neighbour of another category and keep its own
# marker: both limits apply, the ratio against the shorter span. A longer overlap is the same audio and folds.
PATTERN_TAIL_OVERLAP_MAX_SECONDS = 5.0
PATTERN_TAIL_OVERLAP_MAX_RATIO = 0.2
# Minimum fraction of a span a user correction must cover to match it. Single source for the validator's
# force-accept checks and the auto-approve idempotency check in processing.py: a correction that would not
# force-accept a span at recut must never suppress filing a new confirm for it (stale confirms from a previous
# fetch's shifted DAI timeline routinely graze a new hold without covering it).
CORRECTION_MATCH_MIN_COVERAGE = 0.5

# Podcast name-search providers. iTunes needs no credentials and is the
# default for installs that never configured PodcastIndex; an explicit
# choice in Settings always wins (see resolve_search_provider).
SEARCH_PROVIDER_ITUNES = 'itunes'
SEARCH_PROVIDER_PODCASTINDEX = 'podcastindex'
PODCAST_SEARCH_PROVIDERS = (SEARCH_PROVIDER_ITUNES, SEARCH_PROVIDER_PODCASTINDEX)

# ============================================================
# Processing Limits
# ============================================================
MAX_EPISODE_RETRIES = 4         # Failed attempts before permanent failure (initial + 3 retries, 5m/15m/30m apart)
JIT_RETRY_COOLDOWN_SECONDS = 60 # Base cooldown between JIT retries (doubles per attempt)
WINDOW_SIZE_SECONDS = 600       # Claude processing window (10 min)
WINDOW_OVERLAP_SECONDS = 180    # Overlap between windows (3 min)

# ============================================================
# Background Processing (seconds)
# ============================================================
# Feed Refresh Failed alerting (#516). A failure only increments the per-feed counter when the previous counted
# failure is at least the interval old (client-poll refreshes would otherwise hit the threshold within minutes);
# the alert fires at the threshold, i.e. after 20+ minutes of continuous failure (30-45 min at the 15-minute
# scheduler cadence). The API gates lastRefreshError on the threshold so the UI marker matches.
FEED_REFRESH_FAILURE_ALERT_THRESHOLD = 3
FEED_REFRESH_FAILURE_COUNT_INTERVAL = 600  # Seconds between counted failures

# Shared-outage detection for refresh_all_feeds. When most feeds in a batch fail together (a network blip, not N
# unrelated publishers), skip per-feed failure counting so healthy feeds are not marked broken, and schedule one
# bounded retry instead of every feed's own retry logic firing in lockstep at the next 15-min tick.
FEED_REFRESH_OUTAGE_FRACTION = 0.5       # Failed/total ratio that trips outage mode
FEED_REFRESH_OUTAGE_MIN_FEEDS = 3        # Below this batch size, count failures per-feed as usual
FEED_REFRESH_OUTAGE_RETRY_BASE_SECONDS = 180   # Base delay before the one retry
FEED_REFRESH_OUTAGE_RETRY_JITTER_SECONDS = 90  # Random extra delay, avoids thundering-herd retries

# ============================================================
# Deferred-episode services
# ============================================================
# episodes.deferred_service names which hold owns a deferred row; NULL reads as DEFER_SERVICE_LLM.
DEFER_SERVICE_LLM = 'llm'
DEFER_SERVICE_WHISPER = 'whisper'
DEFER_SERVICE_SPONSORBLOCK = 'sponsorblock'

# ============================================================
# Text Pattern Matching Thresholds
# ============================================================
TFIDF_MATCH_THRESHOLD = 0.70         # TF-IDF similarity for content matching
FUZZY_MATCH_THRESHOLD = 0.75         # Fuzzy string match threshold
FINGERPRINT_MATCH_THRESHOLD = 0.65   # Audio fingerprint similarity threshold
FINGERPRINT_MATCH_STRICTNESS = FINGERPRINT_MATCH_THRESHOLD
FINGERPRINT_MIN_COVERAGE = 0.50      # Matched run over stored fingerprint length
FINGERPRINT_GAP_TOLERANCE_S = 3.5    # Mismatching stretch bridged inside one run
FINGERPRINT_MIN_AD_LENGTH_S = 5.0    # Shortest segment a fingerprint is stored for
FINGERPRINT_TIMEOUT_FACTOR = 0.05    # Whole-file fingerprint seconds per audio second
# Setting key: (default, lowest, highest); the API validation and the matcher clamp both read this
FINGERPRINT_SETTING_RANGES = {
    'fingerprint_match_strictness': (FINGERPRINT_MATCH_STRICTNESS, 0.65, 0.95),
    'fingerprint_min_coverage': (FINGERPRINT_MIN_COVERAGE, 0.10, 1.00),
    'fingerprint_gap_tolerance_s': (FINGERPRINT_GAP_TOLERANCE_S, 0.0, 15.0),
    'fingerprint_min_ad_length_s': (FINGERPRINT_MIN_AD_LENGTH_S, 3.0, 30.0),
}

# In-episode twin search: another copy of a cut ad in the same episode
REPEAT_STAGE = 'episode_repeat'
REPEAT_MIN_SOURCE_S = 10.0           # Shorter spans are jingles and stingers, not produced spots
REPEAT_MAX_SOURCE_S = 180.0          # Longer spans are host reads or whole breaks, which never repeat verbatim
REPEAT_MIN_COVERAGE = 0.70           # Share of the source a twin must reproduce; partial overlaps measure under 0.5
REPEAT_MIN_SIMILARITY = 0.85         # Bit similarity over the matched run; real twins measure 0.93 to 0.97
REPEAT_MAX_OVERLAP_S = 1.0           # A twin may touch a known marker by this much and still count as new

# ============================================================
# Ad Boundary Extension (content-based)
# ============================================================
# Timestamp Validation (Claude hallucination correction)
MIN_KEYWORD_LENGTH = 3              # Minimum keyword length for transcript search

BOUNDARY_EXTENSION_WINDOW = 10.0   # Seconds before/after ad to check for ad content
BOUNDARY_EXTENSION_MAX = 30.0      # Max seconds to extend a boundary
BOUNDARY_EXTENSION_CONNECTOR_SKIP = 2  # Max consecutive non-ad segments the end walk may skip
BOUNDARY_EXTENSION_SKIP_MAX = 8.0  # Max total seconds of non-ad content the end walk may skip
AD_CONTENT_URL_PATTERNS = ['.com', '.tv', '.co', '.org', '.net', '.io']
AD_CONTENT_PROMO_PHRASES = [
    'use code', 'percent off', 'visit', 'sign up', 'free trial',
    'promo code', 'check out', 'head to', 'go to', 'click the link',
    'dot com', 'slash', 'coupon', 'discount', 'offer code',
]
# Offer language, and the ad copy an extended edge may end on.
AD_OFFER_PHRASES = ('percent off', 'free trial', 'discount', 'coupon')
AD_COPY_PHRASES = ('dot com', 'slash', 'promo code', 'offer code', *AD_OFFER_PHRASES)
AD_CONTENT_PHONE_PATTERNS = ['1-800', '1 800', 'one eight hundred']

# ============================================================
# Volume Analysis (DAI ads)
# ============================================================
VOLUME_ANOMALY_THRESHOLD_DB = 3.0    # dB deviation from baseline to flag as anomaly

# ============================================================
# Transition Detection (DAI ads)
# ============================================================
TRANSITION_THRESHOLD_DB = 12.0       # Min dB jump between frames to flag (real DAI splices are 12+ dB)
MIN_TRANSITION_AD_DURATION = 15.0    # Min seconds for a valid transition-bounded ad
MAX_TRANSITION_AD_DURATION = 180.0   # Max seconds for a valid transition-bounded ad

# ============================================================
# Audio Cue Detection (issue #350, opt-in experiment)
# ============================================================
# Detects a short non-spoken cue (a "ding"/stinger) some shows play before an ad break, by band-passing the audio to
# the cue's frequency band and flagging brief loudness bursts above the speech baseline. Emitted as an
# ``audio_cue`` signal into the LLM prompt as a timing hint; never marks an ad on its own. Off by default,
# gated by the ``audio_cue_detection_enabled`` setting.
AUDIO_CUE_FREQ_MIN_HZ = 1500         # Low edge of the band a stinger lives in
AUDIO_CUE_FREQ_MAX_HZ = 8000         # High edge of that band
AUDIO_CUE_PROMINENCE_DB = 9.0        # dB above the in-band baseline to count as a burst
AUDIO_CUE_MIN_CONFIDENCE = 0.80      # Drop cues below this confidence (also the prompt floor)
AUDIO_CUE_MIN_DURATION = 0.10        # Min burst length (s); shorter is noise
AUDIO_CUE_MAX_DURATION = 2.0         # Max burst length (s); longer is content/music, not a ding
AUDIO_CUE_ONSET_LAG_SECONDS = 0.2    # ebur128 momentary loudness integrates over 400ms, so the
                                     # first above-threshold frame lags the true onset; pull the
                                     # reported start back by this much

# Per-feed template matcher (#350): ZNCC score floor for a learned cue to register. 0.75 balances cross-codec
# recurrences (which land 0.85-0.95 but can dip below 0.85 with background beds) against false positives
# (non-cue audio sits near 0.0). Tuneable via the audio_cue_template_score DB setting.
AUDIO_CUE_TEMPLATE_SCORE = 0.75
AUDIO_CUE_SCORE_MAX = 0.99              # Upper bound for cue score overrides
# Noise floor measured at 0.33-0.50; sub-floor thresholds pass noise as cue
# matches. Applied to cueTemplateScoreOverride (per-feed) and per-template
# scoreThreshold everywhere.
AUDIO_CUE_SCORE_MIN = 0.30
# Near-miss band: [max(MIN_FLOOR, threshold - DELTA), threshold). Advisory only (#350).
AUDIO_CUE_NEAR_MISS_DELTA = 0.2
AUDIO_CUE_NEAR_MISS_MIN_FLOOR = 0.5
AUDIO_CUE_NEAR_MISS_MAX_PER_TEMPLATE = 10


def resolve_near_miss_floor(threshold):
    """Near-miss floor = max(MIN_FLOOR, threshold - DELTA)."""
    return max(AUDIO_CUE_NEAR_MISS_MIN_FLOOR, threshold - AUDIO_CUE_NEAR_MISS_DELTA)
# Ad-affinity: hit = occurrence within TOLERANCE of a stored ad edge; PHASE_FRACTION splits start/end (#350).
AUDIO_CUE_AD_AFFINITY_TOLERANCE_SECONDS = 5.0
AUDIO_CUE_AD_AFFINITY_MIN_FRACTION = 0.6
AUDIO_CUE_AD_AFFINITY_PHASE_FRACTION = 0.8
# Voiceover-robust matching (#350): global formant-band (800-3400 Hz) attenuation in dB for saved-template matching,
# so a cue keys on its constant music bed despite a varying voiceover. 0.0 = off (default). A per-template
# formant_atten_db column overrides this; ~9-12 dB is typical for a music-bed cue. DB-settable via
# audio_cue_formant_atten_db.
AUDIO_CUE_FORMANT_ATTEN_DB = 0.0

# Cue boundary snap + cue-pair synthesis tunables (#350). All DB-settable so a
# show with a noisy cue or unusual break lengths can be tuned without a code
# change; the defaults match the values the feature shipped with.
AUDIO_CUE_SNAP_LEAD_SECONDS = 10.0      # Fallback; live value from audio_cue_snap_lead_seconds
AUDIO_CUE_SNAP_LAG_SECONDS = 4.0       # Fallback; live value from audio_cue_snap_lag_seconds
AUDIO_CUE_SNAP_CONFIDENCE = 0.80        # Min cue confidence to move an ad edge
AUDIO_CUE_BLOCK_REACH_SECONDS = 0.0     # Cue block reach; 0 = off, live value from audio_cue_block_reach_seconds
AUDIO_CUE_CAPTURE_MIN_SECONDS = 0.20    # Shortest cue a user may bracket (match-reliability floor)
AUDIO_CUE_CAPTURE_MAX_SECONDS = 10.0    # Longest cue a user may bracket
AUDIO_CUE_CAPTURE_MAX_INTRO_SECONDS = 60.0  # Longest show-intro stinger a user may bracket
AUDIO_CUE_CAPTURE_MAX_OUTRO_SECONDS = 60.0  # Longest show-outro stinger a user may bracket
# Issue #350 field data: a 9.8s ad-break capture matched far worse than
# 1.5-2.5s clips of the same cue. Beyond this threshold, long-template
# match quality degrades significantly; warn the user at save time.
AUDIO_CUE_CAPTURE_WARN_AD_SECONDS = 5.0
# Silence-snap tunables (Phase B). Per-feed opt-in via podcasts.silence_snap_enabled;
# these globals shape the detector. DB-settable (silence_snap_* setting keys);
# detection/snap logic consumes them in a later task.
SILENCE_SNAP_NOISE_DB = -50.0               # Amplitude (dBFS) below which audio counts as silence
SILENCE_SNAP_MIN_DURATION_SECONDS = 0.3     # Shortest sub-threshold span that counts as a silence
SILENCE_SNAP_MAX_DISTANCE_SECONDS = 2.0     # Farthest an ad edge may move to reach a silence
# ============================================================
# Splice-evidence detection (spec 2.1)
# ============================================================
# Encoding artifacts that mark DAI splice points. Evidence only: consumers corroborate, snap, veto and annotate
# prompts; nothing cuts on these alone. Defaults are cold-start values; per-feed calibration raises effective
# thresholds on splice-noisy feeds.
SPLICE_DIGITAL_SILENCE_DBFS = -80.0       # RMS below this is encoded digital silence
SPLICE_DIGITAL_SILENCE_MIN_SECONDS = 0.5  # Min run length for a digital_silence event
SPLICE_DEEP_SILENCE_DBFS = -70.0          # RMS below this is a deep silence
SPLICE_DEEP_SILENCE_MIN_SECONDS = 1.4     # Min run length for a deep_silence event
SPLICE_LOUDNESS_GATE_LUFS = -70.0         # Ignore momentary frames at/below this
SPLICE_LOUDNESS_STEP_MIN_LU = 5.0         # Min |step| to emit a loudness_step event
SPLICE_CENTROID_STEP_MIN_HZ = 300.0       # Min |centroid step| for a spectral_step event
SPLICE_FLATNESS_STEP_MIN = 0.10           # Min |flatness step| for a spectral_step event
SPLICE_STEP_SIDE_WINDOW_SECONDS = 5.0     # Side window for spectral aggregation
# Rows to fetch, not the calibrated threshold. Set above MIN_EPISODES because pre-schema rows pass the
# audio_analysis_json NOT NULL filter but lack the splice_evidence key, so more than MIN rows may be needed to
# gather MIN valid payloads.
SPLICE_CALIBRATION_RECENT_EPISODES = 10
SPLICE_CALIBRATION_MIN_EPISODES = 5       # Min VALID payloads for calibrated; below this: cold_start
SPLICE_CALIBRATION_MAX_FP_PER_HOUR = 1.0  # Target content false-positive event rate
# Minimum corroborated fraction of long LLM cuts for a feed to stay calibrated.
SPLICE_CALIBRATED_MIN_CORROBORATED = 0.5
SPLICE_HOST_READ_RECENT_EPISODES = 20  # Wider than 10: many episodes carry no long cut
SPLICE_CORROBORATION_WINDOW_SECONDS = 3.0  # Event-to-edge distance that corroborates a marker
VETO_MIN_CUT_SECONDS = 60.0  # Cuts at/over this from claude/text_pattern need splice evidence
SPLICE_VETO_IDENTICAL_MIN_COVERAGE = 0.95  # no_differential cut this identical skips the veto
TERMINAL_SNAP_WINDOW_SECONDS = 30.0        # Max backward scan from a terminal marker's start
TERMINAL_SNAP_EOF_TOLERANCE_SECONDS = 2.0  # Marker end within this of EOF counts as terminal
# Tail no-VAD re-transcription window (spec 1.2). An untranscribed tail whose length falls between min and max
# is re-run with vad_filter=False so quiet DAI post-rolls reach the LLM windows. DB-tunable via the
# tail_retranscribe_min_seconds / tail_retranscribe_max_seconds settings.
TAIL_RETRANSCRIBE_MIN_SECONDS = 10.0
TAIL_RETRANSCRIBE_MAX_SECONDS = 600.0
# Mid-episode holes re-transcribed without VAD: per-episode caps and the
# mean volume below which a hole is treated as silence.
HOLE_RETRANSCRIBE_MAX_HOLES = 20
HOLE_RETRANSCRIBE_MAX_SECONDS = 600.0
HOLE_RETRANSCRIBE_QUIET_DB = -45.0
# Pinned-language hole decodes below this word rate are retried with detection, kept at this probability or better.
HOLE_LANGUAGE_RETRY_MAX_WORDS_PER_SECOND = 0.5
HOLE_LANGUAGE_MIN_PROBABILITY = 0.8
# A retried decode needs at least this share of the pinned word count: a pinned decode of foreign speech is often a short translation.
HOLE_LANGUAGE_RETRY_MIN_WORD_RATIO = 0.5
# A run of other-language segments shorter than this is not a break (foreign-language ads, hole retry).
LANGUAGE_RUN_MIN_SECONDS = 5.0
# A stretch this long with no transcribed speech is audio the reviewer cannot
# see; no reviewer edge moves across it. The hole pass never uses a smaller gap.
UNREVIEWABLE_GAP_SECONDS = 8.0
# A podping host counts as active only if seen within this window, so a host
# that drops podping support decays back to uncovered (#579).
PODPING_HOST_ACTIVE_DAYS = 30
# Anyone can podping any IRI, so the host table is attacker-influenced input:
# cap the rows kept and the domains one flush may add.
PODPING_HOSTS_MAX_ROWS = 10000
PODPING_HOSTS_FLUSH_MAX_DOMAINS = 500
AUDIO_CUE_PAIR_CONFIDENCE = 0.85        # Min cue confidence to synthesize an ad from a pair
AUDIO_CUE_PAIR_MIN_BREAK_SECONDS = 30.0   # Shortest plausible cue-pair break
AUDIO_CUE_PAIR_MAX_BREAK_SECONDS = 480.0  # Longest plausible cue-pair break
# Backstop for short episodes: a pair spanning more than this fraction of the episode is almost certainly two
# unrelated breaks (or a mis-typed bumper near each end), so it is rejected even when the absolute
# MAX_BREAK_SECONDS cap would pass it. On a 6-minute episode the 480s absolute cap never bites; this does.
AUDIO_CUE_PAIR_MAX_BREAK_FRACTION = 0.5
# Max gap (s) between an LLM ad edge and a boundary-role template cue for that cue to be oriented as an ad
# entry or exit before cue-pair synthesis. Must exceed the teaser gap between an opening ad's end and the
# first content cue. 0 disables orientation (reverts to greedy left-to-right pairing).
AUDIO_CUE_PAIR_ORIENT_WINDOW_SECONDS = 20.0
# Cue-candidate recurrence (episode-page "find candidates" scan). A real cue repeats; a one-off sound does not.
# One Chromaprint fingerprint of the whole episode is searched for windows recurring at least MIN_COUNT times
# (loudness-independent, so it catches level-matched stings). SIMILARITY is the per-window bit-similarity
# (0-1, higher = stricter) two occurrences must reach. 0.73 from a threshold sweep on real ad-break stings:
# 0.72-0.75 behave identically on a clean episode, but a sting with more codec/level jitter can land just under
# 0.75 and be under-counted, so 0.73 buys headroom; 0.70 is a noise cliff (the candidate list triples and a
# non-ad cluster nearly ties the real sting), so do not go below ~0.72.
AUDIO_CUE_RECURRENCE_SIMILARITY = 0.73   # fingerprint bit-similarity to call two windows the same sound
AUDIO_CUE_RECURRENCE_MIN_COUNT = 3       # minimum occurrences to suggest a sound
# Verdict-labeled threshold suggestion: minimum reviewed detections before
# labels steer the suggestion.
AUDIO_CUE_SUGGEST_MIN_LABELED = 3
# Per-template verdict hints: minimum rejections before a hint fires, and the
# score band above the current threshold that reads as "just above threshold".
AUDIO_CUE_HINT_MIN_REJECTIONS = 3
AUDIO_CUE_HINT_NEAR_BAND = 0.10
# Cross-episode intro/outro detection (candidate scan). Intros/outros play once per episode, so within-episode
# recurrence cannot see them, but they recur across episodes. This episode's head and tail are compared with
# those of recent completed siblings; a segment is suggested only when it recurs in >= MIN_MATCHES of them, so
# one-off loud dialogue is never flagged.
AUDIO_CUE_XEP_HEAD_SECONDS = 180.0     # how much of the episode start to scan for an intro
AUDIO_CUE_XEP_TAIL_SECONDS = 120.0     # how much of the episode end to scan for an outro
AUDIO_CUE_XEP_MAX_SIBLINGS = 5         # most recent completed siblings to compare against
AUDIO_CUE_XEP_SIBLING_LOOKBACK = 30    # completed episodes to scan for ones with retained audio
AUDIO_CUE_XEP_MIN_MATCHES = 2          # a segment must recur in >= this many siblings
AUDIO_CUE_XEP_MIN_DURATION = 3.0       # ignore matches shorter than a real intro/outro
AUDIO_CUE_XEP_BODY_MIN_DURATION = 2.0  # body scan floor: bounded by the 2s probe window so 1.5-2.5s ad stings survive
AUDIO_CUE_XEP_MAX_PER_ZONE = 3         # most intro (and outro) candidates to surface per episode
AUDIO_CUE_XEP_SIMILARITY = AUDIO_CUE_RECURRENCE_SIMILARITY  # bit-similarity threshold for a cross-episode match
# Fingerprint self-repeat discovery internals (candidate scan). The probe window seeds LSH buckets; each
# bucket's first member anchors a full self-scan whose segment is grown to its true length and whole extent
# claimed, so a long recurring block surfaces as one candidate, not many fragments.
AUDIO_CUE_FP_WINDOW_SECONDS = 2.0        # LSH probe window (~16 subfingerprints)
AUDIO_CUE_FP_KEY_BITS = 6                # top bits sampled per keyed subfingerprint
AUDIO_CUE_FP_KEY_SAMPLES = 4             # subfingerprints sampled to form an LSH key
AUDIO_CUE_FP_MIN_GAP_SECONDS = 5.0       # occurrences closer than this are the same instance
AUDIO_CUE_FP_MAX_COUNT = 30              # >this many repeats is pervasive filler, not a cue
AUDIO_CUE_FP_MAX_LEN_SECONDS = 30.0      # cap on segment-length extension
AUDIO_CUE_FP_MAX_ANCHORS = 600           # cap on anchors scanned (bounds long-episode work)
AUDIO_CUE_FP_MAX_CANDIDATES = 10         # cap on candidates returned to the UI
# Music/speech discriminator for within-episode recurring candidates (#350). A common spoken phrase repeats like a
# sting but reads as speech: energy in the formant band, not tonal, gappy. A produced sting (even a bass jingle
# with voiceover) is tonal and/or sustained with energy outside the band. A recurring candidate is dropped only
# when all speech-like conditions hold, so musical cues are kept (a measured content-transition cue: speech-band
# ratio 0.32, flatness 0.0003, sustained 0.90 -> kept). Cross-episode intro/outro (often spoken) is exempt.
AUDIO_CUE_SPEECH_BAND_LO_HZ = 300.0      # formant-band lower edge for the energy ratio
AUDIO_CUE_SPEECH_BAND_HI_HZ = 3400.0     # formant-band upper edge
AUDIO_CUE_SPEECH_BAND_RATIO_MAX = 0.55   # formant-band energy share above this looks like talking
AUDIO_CUE_SPEECH_FLATNESS_MIN = 0.02     # spectral flatness above this is non-tonal (speech/noise)
AUDIO_CUE_SPEECH_SUSTAINED_MAX = 0.65    # sustained-energy fraction below this is gappy (speech)
# Generous loudness discovery profile for the capture-UI loud spots (template-free "jump to a loud spot" markers),
# separate from the precise live-detection band above. Ad-break sounds are often sustained bass/broadband stings,
# not short high-band dings, so this reaches lower in frequency, triggers on a smaller rise, captures the full
# attack/decay via a release threshold, and allows long sounds.
AUDIO_CUE_SCAN_FREQ_MIN_HZ = 500.0       # reach below the 1.5kHz live floor to catch bass stings
AUDIO_CUE_SCAN_PROMINENCE_DB = 6.0       # dB over baseline to START a candidate burst (vs 9 live)
AUDIO_CUE_SCAN_RELEASE_DB = 3.0          # extend the burst out to where it falls within this of baseline
AUDIO_CUE_SCAN_MAX_DURATION_SECONDS = 12.0  # allow sustained musical beds (live cap is 2s); candidate scan overrides to the longer per-type cap
# The recurrence scan decodes the whole episode (90s+ on a long show), so it
# runs in a background thread and the result is cached. A scan row older than
# this is treated as crashed/expired and reclaimable for a fresh run.
AUDIO_CUE_CANDIDATE_SCAN_STALE_SECONDS = 900
# Longest span a candidate dismissal may fingerprint; anything longer is not
# a cue and would make the request thread decode minutes of audio.
AUDIO_CUE_DISMISS_MAX_SPAN_SECONDS = 120.0

# Threshold auto-suggest (#350). The diagnostic sweep runs the matcher at a low
# floor across a few episodes; the helper gap-finds between the noise cluster and
# the signal cluster and proposes a global match-score value.
AUDIO_CUE_SUGGEST_FLOOR = 0.35          # sweep score floor (below the ~0.5 noise ceiling)
AUDIO_CUE_SUGGEST_MAX_EPISODES = 5      # picked episode + recent siblings to sweep
AUDIO_CUE_SUGGEST_MIN_GAP = 0.08        # smallest empty band that counts as clean separation
AUDIO_CUE_SUGGEST_MIN_SIGNAL = 3        # occurrences above the gap needed to trust the signal cluster
AUDIO_CUE_SUGGEST_BAND = (0.40, 0.95)   # suggested value must fall in this band
AUDIO_CUE_SUGGEST_MARGIN = 0.02         # keep the suggestion off both cluster edges
# A template peaking just under its threshold is mis-tuned, not absent. Both
# bounds stay tight: fewer episodes fires on noise, a wider band proposes a
# threshold down in the noise ceiling.
AUDIO_CUE_SUGGEST_NEAR_MISS_EPISODES = 3
AUDIO_CUE_SUGGEST_NEAR_MISS_BAND = 0.2
# The confidence a cue must reach to affect anything downstream (LLM prompt
# floor, hardcoded). Snap/pair use their own DB-settable floors; this is a
# display/annotation mirror only; do not rewire audio_enforcer from it here.
AUDIO_CUE_EFFECT_FLOOR = 0.80

# Keep-content (whitelist) detection mode, opt-in per feed, default blacklist. The LLM labels substantive show
# content and the complement is removed; it targets feeds with unrecognizable programmatic (DAI) ads where host
# content is easier to identify. The failure mode is silent content deletion (an under-labeled list cuts real
# show audio), so these gates abort to normal blacklist detection rather than trust a suspicious pass. Coverage
# and removed-fraction are complements at these defaults (0.55 + 0.45 = 1.0), so they enforce the same boundary
# unless tuned apart; keep both as independent knobs (max_removed can be stricter than 1 - min_coverage).
KEEP_CONTENT_MIN_COVERAGE = 0.55          # content must cover >= this fraction or abort
KEEP_CONTENT_MAX_REMOVED_FRACTION = 0.45  # inverted cuts may remove <= this or abort
KEEP_CONTENT_EDGE_PAD_SECONDS = 1.5       # grow each content span by this (keep a speech buffer)
KEEP_CONTENT_MIN_GAP_SECONDS = 8.0        # content spans closer than this are bridged (kept)
KEEP_CONTENT_MIN_AD_SECONDS = 1.0         # drop inverted ad slivers shorter than this
KEEP_CONTENT_MAX_SINGLE_AD_FRACTION = 0.25  # one cut > this fraction looks like a missing content window -> abort
KEEP_CONTENT_MAX_SINGLE_AD_SECONDS = 420.0  # absolute cap: one cut longer than this (7 min) -> abort (the fraction gate is too loose on multi-hour episodes)

DETECTION_MODE_BLACKLIST = 'blacklist'
DETECTION_MODE_KEEP_CONTENT = 'keep_content'
DETECTION_MODE_CUE_ONLY = 'cue_only'
DETECTION_MODES = (DETECTION_MODE_BLACKLIST, DETECTION_MODE_KEEP_CONTENT)


def resolve_detection_mode(db, slug):
    """Per-feed detection mode, defaulting to blacklist (today's behavior).

    Keep-content is deliberately per-feed only: no global default could silently flip every feed to
    content-cutting. An unknown value falls back to blacklist so a bad value can never enable content cutting.
    """
    mode = None
    try:
        if db and slug:
            mode = db.get_podcast_detection_mode(slug)
    except Exception:
        return DETECTION_MODE_BLACKLIST
    return mode if mode in DETECTION_MODES else DETECTION_MODE_BLACKLIST


# Per-feed processing mode: the effective pipeline behavior resolved from the podcasts columns
# direct_enabled, passthrough_enabled, skip_ad_detection and detection_mode. Columns stay independent for legacy
# per-field writes (issue #537), but a processingMode preset write canonicalizes all of them.
PROCESSING_MODE_DIRECT = 'direct'
PROCESSING_MODE_PASSTHROUGH = 'passthrough'
PROCESSING_MODE_SKIP_DETECTION = 'skip_detection'
PROCESSING_MODE_KEEP_CONTENT = 'keep_content'
PROCESSING_MODE_STANDARD = 'standard'
PROCESSING_MODE_CUE_ONLY = 'cue_only'
# Recorded only: a YouTube run that cut from SponsorBlock marks without the LLM; never a feed setting.
PROCESSING_MODE_SPONSORBLOCK = 'sponsorblock'
# Recorded only: a YouTube run that cut from saved patterns while SponsorBlock had no marks yet; never a feed setting.
PROCESSING_MODE_PATTERNS = 'patterns'

# Mode line labels for the served processing summary.
PROCESSING_MODE_LABELS = {
    PROCESSING_MODE_STANDARD: 'Standard',
    PROCESSING_MODE_KEEP_CONTENT: 'Keep content only',
    PROCESSING_MODE_SKIP_DETECTION: 'Transcript and chapters only',
    PROCESSING_MODE_PASSTHROUGH: 'Pass-through',
    PROCESSING_MODE_DIRECT: 'Direct',
    PROCESSING_MODE_CUE_ONLY: 'Cue-only',
    PROCESSING_MODE_SPONSORBLOCK: 'SponsorBlock',
    PROCESSING_MODE_PATTERNS: 'Known ads only',
}


def resolve_feed_processing_mode(podcast_row):
    """Effective processing mode from an already-fetched podcasts row.

    Precedence: direct > passthrough > skip_ad_detection > keep_content > cue_only > standard, the pipeline's
    historical branch order (passthrough returned before the skip check; a skipped detection stage never consulted
    detection_mode). Like resolve_detection_mode, only the exact 'keep_content' value opts in.
    """
    if not podcast_row:
        return PROCESSING_MODE_STANDARD
    if podcast_row.get('direct_enabled'):
        return PROCESSING_MODE_DIRECT
    if podcast_row.get('passthrough_enabled'):
        return PROCESSING_MODE_PASSTHROUGH
    if podcast_row.get('skip_ad_detection'):
        return PROCESSING_MODE_SKIP_DETECTION
    if podcast_row.get('detection_mode') == DETECTION_MODE_KEEP_CONTENT:
        return PROCESSING_MODE_KEEP_CONTENT
    if podcast_row.get('detection_mode') == DETECTION_MODE_CUE_ONLY:
        return PROCESSING_MODE_CUE_ONLY
    return PROCESSING_MODE_STANDARD


def is_direct_feed(podcast_row) -> bool:
    """True when the feed is in direct mode: listed and refreshed, never downloaded or processed."""
    return resolve_feed_processing_mode(podcast_row) == PROCESSING_MODE_DIRECT


def resolve_processing_mode(podcast_row, episode_row):
    """Effective mode for one episode from its tri-state passthrough_enabled: 1 forces pass-through (#746),
    0 (an explicit reprocess, #1215) lifts a pass-through feed to the next mode down, NULL inherits the feed.
    A direct feed processes nothing, so it wins over the episode flag."""
    flag = episode_row.get('passthrough_enabled') if episode_row else None
    mode = resolve_feed_processing_mode(podcast_row)
    if mode == PROCESSING_MODE_DIRECT:
        return mode
    if flag == 1:
        return PROCESSING_MODE_PASSTHROUGH
    if mode == PROCESSING_MODE_PASSTHROUGH and flag == 0:
        return resolve_feed_processing_mode({**podcast_row, 'passthrough_enabled': 0})
    return mode


# Processing lanes: a cheap run never waits behind a Whisper+LLM job. The main lane is bounded by max_episodes.
LANE_MAIN = 'main'
LANE_LIGHT = 'light'
# Streaming JIT previews run here, bounded by the stream_slots setting.
LANE_STREAM = 'stream'
# One light run at a time: a recut re-encodes with ffmpeg.
LIGHT_LANE_LIMIT = 1
# reprocess_mode of a standalone recut, which reuses the saved detections.
REPROCESS_MODE_RECUT = 'recut'


def resolve_run_lane(podcast_row, episode_row):
    """Lane for a run: the queue row's own (episode_row['queue_lane']) when set, light for a recut or pass-through run, else main."""
    queue_lane = (episode_row or {}).get('queue_lane')
    if queue_lane:
        return queue_lane
    if (episode_row or {}).get('reprocess_mode') == REPROCESS_MODE_RECUT:
        return LANE_LIGHT
    if resolve_processing_mode(podcast_row, episode_row) == PROCESSING_MODE_PASSTHROUGH:
        return LANE_LIGHT
    return LANE_MAIN


# Invariant: resolve_feed_processing_mode(updates) == mode for every entry
# below (guarded by test_round_trip_through_resolver).
PROCESSING_MODE_COLUMN_UPDATES = {
    PROCESSING_MODE_PASSTHROUGH: {
        'direct_enabled': 0, 'passthrough_enabled': 1, 'skip_ad_detection': 0, 'detection_mode': None},
    PROCESSING_MODE_SKIP_DETECTION: {
        'direct_enabled': 0, 'passthrough_enabled': 0, 'skip_ad_detection': 1, 'detection_mode': None},
    PROCESSING_MODE_KEEP_CONTENT: {
        'direct_enabled': 0, 'passthrough_enabled': 0, 'skip_ad_detection': 0,
        'detection_mode': DETECTION_MODE_KEEP_CONTENT},
    PROCESSING_MODE_STANDARD: {
        'direct_enabled': 0, 'passthrough_enabled': 0, 'skip_ad_detection': 0, 'detection_mode': None},
    PROCESSING_MODE_CUE_ONLY: {
        'direct_enabled': 0, 'passthrough_enabled': 0, 'skip_ad_detection': 0,
        'detection_mode': DETECTION_MODE_CUE_ONLY},
    PROCESSING_MODE_DIRECT: {
        'direct_enabled': 1, 'passthrough_enabled': 0, 'skip_ad_detection': 0, 'detection_mode': None},
}


# Low-ad-yield response policy: what to do when a pipeline run finishes with
# far less ad time removed than the feed usually yields. Values map to the
# reprocess modes the reprocess endpoint accepts.
LOW_AD_YIELD_ACTION_MODES = {
    'redetect': 'llm',
    'reprocess': 'reprocess',
    'full': 'full',
}
LOW_AD_YIELD_ACTION_NOTHING = 'nothing'
LOW_AD_YIELD_ACTIONS = (LOW_AD_YIELD_ACTION_NOTHING, *LOW_AD_YIELD_ACTION_MODES)


def resolve_low_ad_yield_action(db, podcast_row) -> str:
    """Per-feed low-ad-yield action if set, else the global setting.

    Unknown or unset values resolve to 'nothing' so a bad row cannot start reruns nobody asked for.
    """
    feed_value = (podcast_row or {}).get('low_ad_yield_action')
    if feed_value in LOW_AD_YIELD_ACTIONS:
        return feed_value
    try:
        value = db.get_setting('low_ad_yield_action')
    except Exception:
        return LOW_AD_YIELD_ACTION_NOTHING
    if value is None:
        value = resolve_env_backed_default('low_ad_yield_action')
    return value if value in LOW_AD_YIELD_ACTIONS else LOW_AD_YIELD_ACTION_NOTHING


# Episode run logs (#660): per-feed override values and the global bounds.
EPISODE_LOGS_ON = 'on'
EPISODE_LOGS_OFF = 'off'
EPISODE_LOGS_VALUES = (EPISODE_LOGS_ON, EPISODE_LOGS_OFF)
EPISODE_LOG_RETENTION_DAYS_DEFAULT = 30
EPISODE_LOG_RETENTION_DAYS_MIN = 0
EPISODE_LOG_RETENTION_DAYS_MAX = 365
EPISODE_LOG_LEVEL_DEBUG = 'debug'
EPISODE_LOG_LEVEL_INFO = 'info'
EPISODE_LOG_LEVELS = (EPISODE_LOG_LEVEL_DEBUG, EPISODE_LOG_LEVEL_INFO)

AUTO_PROCESS_MAX_AGE_HOURS_DEFAULT = 48
AUTO_PROCESS_MAX_AGE_HOURS_BOUNDS = (1, 720)
FEED_ADD_BACKFILL_COUNT_DEFAULT = 0
FEED_ADD_BACKFILL_COUNT_BOUNDS = (0, 25)

DOWNLOAD_HISTORY_RETENTION_DAYS_MIN = 1
DOWNLOAD_HISTORY_RETENTION_DAYS_MAX = 3650
DOWNLOAD_HISTORY_RETENTION_DAYS_DEFAULT = 90

# Days without a served-RSS request before a feed stops auto-processing new
# episodes; 0 turns dormancy off.
DORMANT_FEED_DAYS_MIN = 0
DORMANT_FEED_DAYS_MAX = 3650
DORMANT_FEED_DAYS_DEFAULT = 0
# Unfetched-episode retention: a processed episode no client has fetched is
# kept up to UNFETCHED_RETENTION_DAYS (0 = off) instead of the normal window,
# and a fetched one stays FETCHED_RETENTION_GRACE_DAYS past its first fetch.
UNFETCHED_RETENTION_DAYS_MIN = 0
UNFETCHED_RETENTION_DAYS_MAX = 3650
UNFETCHED_RETENTION_DAYS_DEFAULT = 0
FETCHED_RETENTION_GRACE_DAYS_MIN = 0
FETCHED_RETENTION_GRACE_DAYS_MAX = 365
FETCHED_RETENTION_GRACE_DAYS_DEFAULT = 3
# Minimum spacing between last_feed_request_at writes for one feed.
FEED_REQUEST_TOUCH_INTERVAL_SECONDS = 600

MAX_LLM_WINDOW_AD_MIN = 60
MAX_LLM_WINDOW_AD_MAX = 900
MAX_UNCORROBORATED_CUT_SHARE_MAX = 100.0


def _episode_log_setting(db, key):
    """One episode-log setting from the given handle, or None to use the
    env-backed default. The handle is the only source read."""
    try:
        raw = db.get_setting(key)
    except sqlite3.Error as err:
        _tunable_logger.warning("Could not read %s from the given handle: %s", key, err)
        return None
    return raw if raw is not None and str(raw).strip() != '' else None


def resolve_episode_log_retention_days(db) -> int:
    """Days to keep episode run logs; 0 disables run-log storage entirely."""
    raw = _episode_log_setting(db, 'episode_log_retention_days')
    if raw is None:
        raw = resolve_env_backed_default('episode_log_retention_days')
    try:
        days = int(raw)
    except (TypeError, ValueError):
        days = int(resolve_env_backed_default('episode_log_retention_days'))
    return max(EPISODE_LOG_RETENTION_DAYS_MIN,
               min(EPISODE_LOG_RETENTION_DAYS_MAX, days))


def resolve_episode_log_level(db) -> int:
    """Minimum level kept in a run log, as a logging level constant."""
    raw = _episode_log_setting(db, 'episode_log_level')
    if raw is None:
        raw = resolve_env_backed_default('episode_log_level')
    return (logging.INFO if str(raw).strip().lower() == EPISODE_LOG_LEVEL_INFO
            else logging.DEBUG)


def resolve_episode_log_storage(db, podcast_row) -> bool:
    """Whether this run's log is stored: retention 0 disables everything,
    otherwise the per-feed override wins and NULL follows the global on."""
    if resolve_episode_log_retention_days(db) <= 0:
        return False
    return (podcast_row or {}).get('episode_logs') != EPISODE_LOGS_OFF


def resolve_skip_second_pass(podcast_row, db=None):
    """Resolve the verification-pass opt-out, with a global fallback."""
    value = (podcast_row or {}).get('skip_second_pass')
    if value is not None:
        return bool(value)
    if not db:
        return False
    return db.get_setting_bool('skip_second_pass', False)


def resolve_transcript_differential(podcast_row, db=None):
    """Resolve the upstream-transcript differential opt-out, with a global fallback."""
    value = (podcast_row or {}).get('transcript_differential')
    if value is not None:
        return bool(value)
    if not db:
        return True
    return db.get_setting_bool('transcript_differential_enabled', True)


CUE_ONLY_SAFETY_HOLD_NEW = 'hold_new'
CUE_ONLY_SAFETY_AUTO_CUT = 'auto_cut'
CUE_ONLY_SAFETY_VALUES = (CUE_ONLY_SAFETY_HOLD_NEW, CUE_ONLY_SAFETY_AUTO_CUT)
CUE_ONLY_PROVEN_EPISODES = 3      # episodes with a paired match before a template auto-cuts
CUE_ONLY_AUTOCUT_CONFIDENCE = 0.90  # auto_cut safety floor, above the 0.85 pair floor


def resolve_skip_transcription(podcast_row):
    """Per-feed transcription opt-out; honored in cue_only, or per episode on a Chapter trim match."""
    return bool(podcast_row and podcast_row.get('skip_transcription'))


def skip_transcription_error(mode, trim_pattern):
    """Why skip_transcription cannot be on for this mode and Chapter trim pattern, else None."""
    if mode == PROCESSING_MODE_CUE_ONLY or (
            mode in (PROCESSING_MODE_STANDARD, PROCESSING_MODE_KEEP_CONTENT) and trim_pattern):
        return None
    return ('requires cue_only processing mode, or standard or keep-content mode '
            'with a Chapter trim pattern')


def resolve_cue_only_safety(podcast_row):
    """Per-feed cue-only safety policy; unknown or unset means hold_new."""
    value = (podcast_row or {}).get('cue_only_safety')
    return value if value in CUE_ONLY_SAFETY_VALUES else CUE_ONLY_SAFETY_HOLD_NEW


# Per-feed chapter mode (issue #560): whether to preserve publisher-embedded chapters (already remapped onto
# the cut timeline by the ffmpeg cut step, see audio_processor.py) instead of generating new ones with the
# chapter LLM, or to skip the chapter step entirely for the feed.
CHAPTERS_MODE_AUTO = 'auto'
CHAPTERS_MODE_GENERATE = 'generate'
CHAPTERS_MODE_OFF = 'off'
VALID_CHAPTERS_MODES = frozenset({CHAPTERS_MODE_AUTO, CHAPTERS_MODE_GENERATE, CHAPTERS_MODE_OFF})

# 'auto' preserves publisher chapters only when at least this many survive
# the cut; a single surviving chapter is just "the whole episode" and is not
# worth preserving over a generated chapter set.
MIN_PRESERVED_CHAPTERS = 2


def resolve_chapters_mode(podcast_row, db=None):
    """Resolve the feed chapter mode, falling back to the global mode."""
    from llm_client import llm_disabled  # late: llm_client imports config
    mode = (podcast_row or {}).get('chapters_mode')
    if mode not in VALID_CHAPTERS_MODES:
        global_mode = db.get_setting('chapters_mode') if db else None
        mode = global_mode if global_mode in VALID_CHAPTERS_MODES else CHAPTERS_MODE_AUTO
    # Generation needs a model, so generate falls back to auto while the LLM is off.
    return CHAPTERS_MODE_AUTO if mode == CHAPTERS_MODE_GENERATE and llm_disabled() else mode


def resolve_show_notes_chapters(podcast_row) -> bool:
    """Whether description timestamps become the feed's chapters; NULL means on."""
    value = (podcast_row or {}).get('show_notes_chapters')
    return value is None or bool(value)


# Chapter list in served descriptions (#720): per-feed 'on'/'off', NULL
# follows the global chapters_in_notes setting.
CHAPTERS_IN_NOTES_VALUES = EPISODE_LOGS_VALUES


def resolve_toggle(override, default: bool) -> bool:
    """An 'on'/'off' override wins; anything else follows the default."""
    return override == 'on' if override in EPISODE_LOGS_VALUES else default


def _resolve_feed_toggle(db, podcast_row, column, setting, default) -> bool:
    """Per-feed 'on'/'off' override in `column`, else the global `setting`."""
    override = (podcast_row or {}).get(column)
    if override in EPISODE_LOGS_VALUES:
        return resolve_toggle(override, default)
    # The global read is deferred so an override never costs a settings query.
    return db.get_setting_bool(setting, default)


def resolve_chapters_in_notes(db, podcast_row) -> bool:
    return _resolve_feed_toggle(db, podcast_row, 'chapters_in_notes',
                                'chapters_in_notes', False)


def resolve_review_links_in_notes(db, podcast_row) -> bool:
    return _resolve_feed_toggle(db, podcast_row, 'review_links_in_notes',
                                'review_links_in_notes', False)


def resolve_use_publisher_assets(db, podcast_row) -> bool:
    return _resolve_feed_toggle(db, podcast_row, 'use_publisher_assets',
                                'use_publisher_assets', False)


def resolve_processing_summary_in_notes(db, podcast_row) -> bool:
    return _resolve_feed_toggle(db, podcast_row, 'processing_summary_in_notes',
                                'processing_summary_in_notes', False)


def resolve_cue_template_score_with_source(db, podcast_id):
    """Per-feed cue match threshold with source tag ('override' or 'global')."""
    try:
        if db and podcast_id is not None:
            override = db.get_podcast_cue_score_override(podcast_id)
            if override is not None:
                return override, 'override'
    except Exception:
        pass
    try:
        if db:
            return db.get_setting_float('audio_cue_template_score', AUDIO_CUE_TEMPLATE_SCORE), 'global'
    except Exception:
        pass
    return AUDIO_CUE_TEMPLATE_SCORE, 'global'


def resolve_cue_template_score(db, podcast_id):
    """Per-feed cue match threshold, falling back to the global setting."""
    score, _ = resolve_cue_template_score_with_source(db, podcast_id)
    return score



# (override_col, setting_key, code_default, out_key) for the float cue knobs.
_CUE_FLOAT_KNOBS = [
    ('cue_pair_min_break_override',       'audio_cue_pair_min_break_seconds',  AUDIO_CUE_PAIR_MIN_BREAK_SECONDS,    'pair_min_break'),
    ('cue_pair_max_break_override',       'audio_cue_pair_max_break_seconds',  AUDIO_CUE_PAIR_MAX_BREAK_SECONDS,    'pair_max_break'),
    ('cue_pair_max_break_fraction_override', 'audio_cue_pair_max_break_fraction', AUDIO_CUE_PAIR_MAX_BREAK_FRACTION, 'pair_max_break_fraction'),
    ('cue_snap_confidence_override',      'audio_cue_snap_confidence',         AUDIO_CUE_SNAP_CONFIDENCE,           'snap_confidence'),
    ('cue_snap_lead_override',            'audio_cue_snap_lead_seconds',       AUDIO_CUE_SNAP_LEAD_SECONDS,         'snap_lead'),
    ('cue_snap_lag_override',             'audio_cue_snap_lag_seconds',        AUDIO_CUE_SNAP_LAG_SECONDS,          'snap_lag'),
    ('cue_block_reach_override',          'audio_cue_block_reach_seconds',     AUDIO_CUE_BLOCK_REACH_SECONDS,       'block_reach'),
]


def _feed_cue_overrides(db, podcast_id, caller):
    """Per-feed cue overrides, or {} when unset or unreadable."""
    try:
        if podcast_id is not None:
            return db.get_podcast_cue_settings_overrides(podcast_id)
    except Exception:
        _tunable_logger.warning('%s: override read failed; using globals', caller)
    return {}


def _cut_matches(db, overrides) -> bool:
    raw = overrides.get('cue_cut_matches_override')
    if raw is not None:
        return bool(raw)
    return db.get_setting_bool('audio_cue_cut_matches', default=False)


def resolve_cut_matches_default(db, podcast_id) -> bool:
    """Feed override else global default for cutting matched cue audio."""
    return _cut_matches(db, _feed_cue_overrides(db, podcast_id, 'resolve_cut_matches_default'))


def resolve_feed_cue_settings(db, podcast_id):
    """Resolve per-feed cue knobs in one DB read, returning effective values for the processing hot path.

    Priority: per-feed override > global DB setting > code default; with all overrides NULL the result is
    byte-identical to direct db.get_setting_* calls. Includes transition_snap_enabled as a plain bool (per-feed,
    no global tier). silence_snap_enabled is absent on purpose: resolve_silence_snap_enabled in the analyzer
    gates whether silence spans are collected at all.
    """
    if not db:
        result = {out_key: default for _, _, default, out_key in _CUE_FLOAT_KNOBS}
        result['create_from_pairs'] = False
        result['cut_matches'] = False
        result['transition_snap_enabled'] = False
        return result

    overrides = _feed_cue_overrides(db, podcast_id, 'resolve_feed_cue_settings')

    create_from_pairs_raw = overrides.get('cue_create_from_pairs_override')
    if create_from_pairs_raw is not None:
        create_from_pairs = bool(create_from_pairs_raw)
    else:
        create_from_pairs = db.get_setting_bool('audio_cue_create_from_pairs', default=False)

    result = {'create_from_pairs': create_from_pairs,
              'cut_matches': _cut_matches(db, overrides)}
    for override_col, setting_key, code_default, out_key in _CUE_FLOAT_KNOBS:
        raw = overrides.get(override_col)
        if raw is not None:
            result[out_key] = float(raw)
        else:
            result[out_key] = db.get_setting_float(setting_key, code_default)

    result['transition_snap_enabled'] = bool(overrides.get('transition_snap_enabled'))
    return result


def _resolve_override(db, podcast_id, col, coerce, default):
    """Read one per-feed override column and coerce it.

    ``coerce`` runs on the raw value when it is not None; ``default`` is returned when the column is absent,
    the podcast has no override row, or any DB error occurs. Fails open to ``default`` so a broken read can
    never enable behavior-changing flags.
    """
    try:
        if db and podcast_id is not None:
            raw = db.get_podcast_cue_settings_overrides(podcast_id).get(col)
            if raw is not None:
                return coerce(raw)
    except Exception:
        _tunable_logger.warning('%s: read failed; defaulting to %r', col, default)
    return default


def _resolve_snap_flag(db, podcast_id, col):
    """Per-feed opt-in flag: NULL/0 = off, 1 = on. Default False."""
    return _resolve_override(db, podcast_id, col, bool, False)


def resolve_silence_snap_enabled(db, podcast_id):
    """Per-feed silence-snap opt-in (Phase B). Default False."""
    return _resolve_snap_flag(db, podcast_id, 'silence_snap_enabled')


def resolve_precise_cut_edges(db):
    """Global default for the precise cut-edge steps (word-gap snap, sparse-hole
    repair, edge fade). Default False; fails closed."""
    try:
        return coerce_bool_setting(db.get_setting('precise_cut_edges')) if db else False
    except Exception:
        _tunable_logger.warning('precise_cut_edges: read failed; defaulting to False')
        return False


DIFFERENTIAL_FETCH_MODE_AUTO = 'auto'
DIFFERENTIAL_FETCH_MODE_ON = 'on'
DIFFERENTIAL_FETCH_MODE_OFF = 'off'
VALID_DIFFERENTIAL_FETCH_MODES = frozenset({
    DIFFERENTIAL_FETCH_MODE_AUTO,
    DIFFERENTIAL_FETCH_MODE_ON,
    DIFFERENTIAL_FETCH_MODE_OFF,
})


def resolve_differential_fetch_mode(db, podcast_id):
    """Resolve the per-feed mode, with the global mode as its fallback."""
    try:
        overrides = db.get_podcast_cue_settings_overrides(podcast_id)
        mode = overrides.get('differential_fetch_mode')
        if mode in VALID_DIFFERENTIAL_FETCH_MODES:
            return mode
        legacy = overrides.get('differential_fetch_enabled')
        if legacy is not None:
            return DIFFERENTIAL_FETCH_MODE_ON if legacy else DIFFERENTIAL_FETCH_MODE_OFF
        global_mode = db.get_setting('differential_fetch_mode')
        return global_mode if global_mode in VALID_DIFFERENTIAL_FETCH_MODES else DIFFERENTIAL_FETCH_MODE_AUTO
    except Exception:
        _tunable_logger.warning('differential fetch mode read failed; differential stage off')
        return DIFFERENTIAL_FETCH_MODE_OFF


def differential_fetch_effective(explicit, dai_platform=None, dai_likely=False):
    """Return the differential stage decision for a resolved mode."""
    if explicit in (DIFFERENTIAL_FETCH_MODE_ON, True):
        return True
    if explicit in (DIFFERENTIAL_FETCH_MODE_OFF, False):
        return False
    return bool(dai_platform or dai_likely)


def resolve_ad_detection_exclude_start_seconds(db, podcast_id) -> float:
    """Per-feed opening exclusion wins; NULL inherits the global setting."""
    override = _resolve_override(
        db, podcast_id, 'ad_detection_exclude_start_override', float, None)
    if override is not None:
        return override
    try:
        return float(db.get_setting_float('ad_detection_exclude_start_seconds', 0.0))
    except Exception:
        return 0.0


def resolve_max_ad_duration_override(db, podcast_id) -> float | None:
    """Per-feed max ad duration cap in seconds (Phase C held-for-review).

    Returns None when unset or on any error; None means no cap (the global MAX_AD_DURATION /
    MAX_AD_DURATION_CONFIRMED constants apply).
    """
    return _resolve_override(db, podcast_id, 'max_ad_duration_override', float, None)


def resolve_max_ad_duration(db, podcast_id) -> float:
    """Length past which an ad needs a confirmed sponsor: per-feed override, else the global setting, else the
    constant.
    """
    override = _resolve_override(
        db, podcast_id, 'max_ad_duration_reject_override', float, None)
    if override is not None:
        return override
    try:
        return float(db.get_setting_float('max_ad_duration_seconds',
                                          MAX_AD_DURATION))
    except Exception:
        return MAX_AD_DURATION


def resolve_splice_veto_enabled(db, podcast_id, global_default: bool) -> bool:
    """Whether the zero-splice-evidence veto applies to this feed.

    Per-feed override wins; NULL inherits `global_default`. The escape hatch exists for feeds that
    structurally cannot produce splice evidence, such as a host-read archive where nothing was ever
    dynamically inserted.
    """
    override = _resolve_override(db, podcast_id, 'splice_veto_enabled', bool, None)
    return global_default if override is None else override


AUTO_PROCESS_MAX_AGE_ERROR = 'must be an integer between {} and {}'.format(
    *AUTO_PROCESS_MAX_AGE_HOURS_BOUNDS)


def valid_auto_process_max_age(value) -> bool:
    """True for an int (not bool) inside the auto-process age bounds."""
    lo, hi = AUTO_PROCESS_MAX_AGE_HOURS_BOUNDS
    return isinstance(value, int) and not isinstance(value, bool) and lo <= value <= hi


FEED_ADD_BACKFILL_COUNT_ERROR = 'must be an integer between {} and {}'.format(
    *FEED_ADD_BACKFILL_COUNT_BOUNDS)


def valid_feed_add_backfill_count(value) -> bool:
    """True for an int (not bool) inside the add-feed backfill bounds."""
    lo, hi = FEED_ADD_BACKFILL_COUNT_BOUNDS
    return isinstance(value, int) and not isinstance(value, bool) and lo <= value <= hi


def resolve_download_history_retention_days(db) -> int:
    """Download history retention in days, clamped to the allowed range."""
    days = db.get_setting_int('download_history_retention_days',
                              DOWNLOAD_HISTORY_RETENTION_DAYS_DEFAULT)
    return min(max(days, DOWNLOAD_HISTORY_RETENTION_DAYS_MIN),
               DOWNLOAD_HISTORY_RETENTION_DAYS_MAX)


RSS_REFRESH_MINUTES_MIN = 5
RSS_REFRESH_MINUTES_MAX = 1440
RSS_REFRESH_MINUTES_DEFAULT = 15
ADAPTIVE_REFRESH_MAX_MINUTES_DEFAULT = 60


def _clamped_setting_int(db, key: str, default: int, lo: int, hi: int) -> int:
    return min(max(db.get_setting_int(key, default), lo), hi)


def resolve_refresh_floor_seconds(db) -> int:
    """The global refresh interval in seconds; the adaptive floor."""
    return 60 * _clamped_setting_int(db, 'rss_refresh_interval_minutes', RSS_REFRESH_MINUTES_DEFAULT,
                                     RSS_REFRESH_MINUTES_MIN, RSS_REFRESH_MINUTES_MAX)


def resolve_adaptive_refresh(db) -> tuple[bool, int, int]:
    """(enabled, max interval in seconds, floor in seconds); the max is never below the floor."""
    floor = resolve_refresh_floor_seconds(db)
    max_seconds = 60 * _clamped_setting_int(
        db, 'adaptive_refresh_max_minutes', ADAPTIVE_REFRESH_MAX_MINUTES_DEFAULT,
        RSS_REFRESH_MINUTES_MIN, RSS_REFRESH_MINUTES_MAX)
    return db.get_setting_bool('adaptive_refresh_enabled', True), max(max_seconds, floor), floor


def resolve_audio_analysis_enabled(db) -> bool:
    """Global audio analysis switch; an unreadable setting counts as on."""
    if db is None:
        return True
    try:
        return db.get_setting_bool('audio_analysis_enabled', default=True)
    except Exception as exc:
        _tunable_logger.warning(f"Failed to read audio_analysis_enabled: {exc}")
        return True


def resolve_dormant_feed_days(db) -> int:
    """Idle days before a feed goes dormant; 0 means off."""
    return _clamped_setting_int(db, 'dormant_feed_days', DORMANT_FEED_DAYS_DEFAULT,
                                DORMANT_FEED_DAYS_MIN, DORMANT_FEED_DAYS_MAX)


def resolve_unfetched_retention_days(db) -> int:
    """Days a never-fetched processed episode is kept; 0 means off."""
    return _clamped_setting_int(db, 'unfetched_retention_days', UNFETCHED_RETENTION_DAYS_DEFAULT,
                                UNFETCHED_RETENTION_DAYS_MIN, UNFETCHED_RETENTION_DAYS_MAX)


def resolve_fetched_retention_grace_days(db) -> int:
    """Days a fetched episode is kept past its first fetch."""
    return _clamped_setting_int(db, 'fetched_retention_grace_days', FETCHED_RETENTION_GRACE_DAYS_DEFAULT,
                                FETCHED_RETENTION_GRACE_DAYS_MIN, FETCHED_RETENTION_GRACE_DAYS_MAX)


def resolve_max_llm_window_ad_seconds(db) -> float:
    """Longest single ad one LLM detection window may report."""
    try:
        value = float(db.get_setting_float('max_llm_window_ad_seconds',
                                           MAX_AD_DURATION_WINDOW))
        return min(max(value, MAX_LLM_WINDOW_AD_MIN), MAX_LLM_WINDOW_AD_MAX)
    except Exception:
        return MAX_AD_DURATION_WINDOW


def resolve_max_uncorroborated_cut_share(db) -> float:
    """Percent of an episode uncorroborated cuts may remove before they are held; 0 disables."""
    try:
        value = float(db.get_setting_float('max_uncorroborated_cut_share',
                                           MAX_UNCORROBORATED_CUT_SHARE))
        return min(max(value, 0.0), MAX_UNCORROBORATED_CUT_SHARE_MAX)
    except Exception:
        return MAX_UNCORROBORATED_CUT_SHARE


def resolve_window_ad_cap(db, podcast_id) -> float:
    """Longest single LLM detection kept for a feed: the global window cap,
    raised by the feed's hold cap or reject override when larger."""
    return max(resolve_max_llm_window_ad_seconds(db),
               resolve_max_ad_duration_override(db, podcast_id) or 0,
               _resolve_override(db, podcast_id,
                                 'max_ad_duration_reject_override', float, None) or 0)


def resolve_max_ad_duration_confirmed(db) -> float:
    """Hard ceiling that even a confirmed sponsor cannot pass. Global only."""
    try:
        return float(db.get_setting_float('max_ad_duration_confirmed_seconds',
                                          MAX_AD_DURATION_CONFIRMED))
    except Exception:
        return MAX_AD_DURATION_CONFIRMED


REVIEW_MAX_BOUNDARY_SHIFT_DEFAULT = 60


def resolve_max_boundary_shift(db) -> int:
    """Seconds the reviewer may move one boundary of a candidate."""
    try:
        raw = db.get_setting('review_max_boundary_shift')
    except Exception:
        raw = None
    try:
        return (max(1, int(raw)) if raw is not None
                else REVIEW_MAX_BOUNDARY_SHIFT_DEFAULT)
    except (TypeError, ValueError):
        return REVIEW_MAX_BOUNDARY_SHIFT_DEFAULT


def global_hold_for_review(db) -> bool:
    """Global hold-for-review value; on until the upgrade migration recorded itself."""
    return coerce_bool_setting(db.get_setting('hold_for_review')) or not db.hold_for_review_upgrade_done()


def resolve_hold_for_review(db, slug_or_row) -> bool:
    """Whether uncertain detections are held for review: the feed's override, else the global setting."""
    row = slug_or_row if isinstance(slug_or_row, dict) else None
    slug = row.get('slug') if row else slug_or_row
    if row is None and slug is not None:
        row = db.get_podcast_row(slug)
    override = (row or {}).get('hold_for_review')
    return bool(override) if override is not None else global_hold_for_review(db)


def resolve_cue_gated_approval(db, podcast_id) -> bool:
    """Per-feed cue-gated approval opt-in (Phase C held-for-review). Default False."""
    return _resolve_snap_flag(db, podcast_id, 'cue_gated_approval')


_SILENCE_SNAP_DEFAULTS = {
    'noise_db': SILENCE_SNAP_NOISE_DB,
    'min_duration_seconds': SILENCE_SNAP_MIN_DURATION_SECONDS,
    'max_distance_seconds': SILENCE_SNAP_MAX_DISTANCE_SECONDS,
}


def resolve_silence_snap_tunables(db):
    """Global silence-snap tunables: noise floor, min duration, max snap distance.

    Returns a dict with keys noise_db, min_duration_seconds, max_distance_seconds. Global settings only (no
    per-feed override); falls back to code defaults when db is None or a read fails.
    """
    if not db:
        return dict(_SILENCE_SNAP_DEFAULTS)
    try:
        return {
            'noise_db': db.get_setting_float('silence_snap_noise_db', SILENCE_SNAP_NOISE_DB),
            'min_duration_seconds': db.get_setting_float(
                'silence_snap_min_duration_seconds', SILENCE_SNAP_MIN_DURATION_SECONDS
            ),
            'max_distance_seconds': db.get_setting_float(
                'silence_snap_max_distance_seconds', SILENCE_SNAP_MAX_DISTANCE_SECONDS
            ),
        }
    except Exception:
        _tunable_logger.warning('resolve_silence_snap_tunables: read failed; using defaults')
        return dict(_SILENCE_SNAP_DEFAULTS)


def resolve_tail_retranscribe_tunables(db):
    """Tail no-VAD re-transcription window: min/max untranscribed-tail length.

    Falls back to code defaults when db is None or a read fails.
    """
    defaults = {'min_seconds': TAIL_RETRANSCRIBE_MIN_SECONDS, 'max_seconds': TAIL_RETRANSCRIBE_MAX_SECONDS}
    if not db:
        return defaults
    try:
        return {
            'min_seconds': db.get_setting_float(
                'tail_retranscribe_min_seconds', TAIL_RETRANSCRIBE_MIN_SECONDS),
            'max_seconds': db.get_setting_float(
                'tail_retranscribe_max_seconds', TAIL_RETRANSCRIBE_MAX_SECONDS),
        }
    except Exception:
        _tunable_logger.warning(
            'resolve_tail_retranscribe_tunables: read failed; using defaults')
        return defaults


# Cue template types (#350): a fixed set chosen from a dropdown, never freeform text, so the LLM phrase is
# consistent and the matching role explicit. Maps type key -> (canonical phrase for LLM and UI, matching role).
# Roles: 'start' snaps an ad START edge and opens a cue pair; 'end' snaps an ad END edge and closes one;
# 'boundary' does both (default; also the role of the spectral fallback's role-less cues); 'non_ad' never
# snaps or pairs and only hints the model (intro/outro for show open/close, content_transition).
AUDIO_CUE_TYPES = {
    'ad_break_boundary': ('ad-break boundary', 'boundary'),
    'ad_break_start': ('ad-break start', 'start'),
    'ad_break_end': ('ad-break end', 'end'),
    'show_intro': ('show intro', 'non_ad'),
    'show_outro': ('show outro', 'non_ad'),
    # A jingle reused across non-ad transitions (intro, ad-exit, segment changes,
    # outro). non_ad so it never forces an ad cut; the prompt hints the model the
    # topic shifts there without claiming an ad boundary (#350).
    'content_transition': ('content transition', 'non_ad'),
}
# Cue type -> marker category for cut-matched-audio; absent types never cut.
CUE_CUT_CATEGORY = {
    'show_intro': 'intro',
    'show_outro': 'outro',
    'ad_break_boundary': 'sponsor',
    'ad_break_start': 'sponsor',
    'ad_break_end': 'sponsor',
}
# Cue types that mark an ad break. Explicit, so an unknown or missing type never counts as one.
AD_BREAK_CUE_TYPES = frozenset({'ad_break_boundary', 'ad_break_start', 'ad_break_end'})
CUE_MATCH_STAGE = 'cue_match'
AUDIO_CUE_TYPE_DEFAULT = 'ad_break_boundary'
AUDIO_CUE_TYPE_CONTENT_TRANSITION = 'content_transition'
# The two non_ad types that anchor where show content begins / ends. Audio
# before the first intro or after the last outro is biased toward pre/post-roll
# ads in the prompt (#350).
AUDIO_CUE_TYPE_SHOW_INTRO = 'show_intro'
AUDIO_CUE_TYPE_SHOW_OUTRO = 'show_outro'
# Per-type capture ceiling (seconds). Intro/outro stingers run longer than ad-break dings, so they get a higher
# ceiling; other types use the flat AUDIO_CUE_CAPTURE_MAX_SECONDS. Defaults only: the show-intro/outro ceilings
# are DB-settable via audio_cue_capture_max_intro/outro_seconds, read live in api/cue_templates.py.
AUDIO_CUE_CAPTURE_MAX_BY_TYPE = {
    AUDIO_CUE_TYPE_SHOW_INTRO: AUDIO_CUE_CAPTURE_MAX_INTRO_SECONDS,
    AUDIO_CUE_TYPE_SHOW_OUTRO: AUDIO_CUE_CAPTURE_MAX_OUTRO_SECONDS,
}


def audio_cue_type_label(cue_type):
    """Canonical LLM/UI phrase for a cue type (falls back to the default)."""
    return AUDIO_CUE_TYPES.get(cue_type, AUDIO_CUE_TYPES[AUDIO_CUE_TYPE_DEFAULT])[0]


def audio_cue_type_role(cue_type):
    """Matching role for a cue type (falls back to the default)."""
    return AUDIO_CUE_TYPES.get(cue_type, AUDIO_CUE_TYPES[AUDIO_CUE_TYPE_DEFAULT])[1]


# Single source of truth for the cue-role vocabulary consumers gate on, so snap / cue-pair / prompt rendering
# never re-type the role literals. AUDIO_CUE_ROLE_DEFAULT is the role assumed for a signal with no explicit role
# (the spectral fallback's cues, legacy signals); it must equal the default type's role.
AUDIO_CUE_ROLE_DEFAULT = audio_cue_type_role(AUDIO_CUE_TYPE_DEFAULT)  # 'boundary'
AUDIO_CUE_ROLE_NON_AD = 'non_ad'  # intro/outro: never snaps or pairs
AUDIO_CUE_ROLE_END = 'end'       # closer-only (ad exit): closes a cue pair
# Cue signal source: a precise template match vs the coarse spectral fallback.
# Only template cues may create ads or move ad edges; spectral cues are
# LLM-prompt evidence only. Centralized so the gate is never re-typed.
AUDIO_CUE_SOURCE_TEMPLATE = 'template'
AUDIO_CUE_SOURCE_SPECTRAL = 'spectral'


def is_template_cue(details):
    """True if a cue's ``details`` mark it as a precise template match."""
    return (details or {}).get('source') == AUDIO_CUE_SOURCE_TEMPLATE


def is_show_cue(details):
    """True if a cue's ``details`` mark a template show intro/outro (role non_ad)."""
    return is_template_cue(details) and (details or {}).get('role', AUDIO_CUE_ROLE_DEFAULT) == AUDIO_CUE_ROLE_NON_AD


def is_transition_cue(details):
    """True if a cue's ``details`` identify it as a content_transition type.

    Lets snap move ad edges for content_transition cues when allow_transition is on while keeping
    show_intro/show_outro excluded; both share the non_ad role, so the cue_type check is mandatory.
    """
    return (details or {}).get('cue_type') == AUDIO_CUE_TYPE_CONTENT_TRANSITION


# Roles eligible to move each ad edge. Snap uses them per edge; cue-pair uses
# the start set as openers and the end set as closers, so the all-boundary case
# behaves as before and a 'start' cue can only open while an 'end' can only close.
AUDIO_CUE_START_EDGE_ROLES = ('start', 'boundary')
AUDIO_CUE_END_EDGE_ROLES = ('end', 'boundary')

CUE_ONLY_REQUIRED_ROLES = ('start', 'end')


def cue_cuts_matches(cue_type, value, default) -> bool:
    """Effective cut flag: False for ineligible types, else own value, else the default."""
    if cue_type not in CUE_CUT_CATEGORY:
        return False
    return bool(default) if value is None else bool(value)


def cue_only_missing_roles(rows, *, cut_matches_default):
    """Required cue-only roles (start/end) with no enabled template in rows.

    An enabled template that cuts its own matches needs no start/end pair.
    """
    if any(r.get('enabled') and cue_cuts_matches(
            r.get('cue_type') or AUDIO_CUE_TYPE_DEFAULT, r.get('cut_matches'),
            cut_matches_default) for r in rows):
        return set()
    roles = {audio_cue_type_role(r.get('cue_type') or AUDIO_CUE_TYPE_DEFAULT)
             for r in rows if r.get('enabled')}
    return set(CUE_ONLY_REQUIRED_ROLES) - roles


def cue_only_missing_roles_for_feed(db, podcast_id, rows):
    """cue_only_missing_roles with the feed's resolved cut-matches default."""
    return cue_only_missing_roles(
        rows, cut_matches_default=resolve_cut_matches_default(db, podcast_id))


# ============================================================
# Audio Processing
# ============================================================
# A carved fragment shorter than this in either timeline is an edge sliver, never an ad.
MIN_SPLIT_FRAGMENT_SECONDS = 1.0
MIN_AD_DURATION_FOR_REMOVAL = 10.0   # Min ad duration to actually remove from audio
SHORT_CUT_KEEP_CONFIDENCE = 0.9      # Keep a shorter cut anyway at/above this confidence
                                     # (fingerprint-stage cuts are always kept)
POST_ROLL_TRIM_THRESHOLD = 30.0      # Threshold for trimming post-roll content
MERGE_GAP_SECONDS = 1.0              # Cuts separated by less than this merge into one
                                     # (distinct from the validator's MERGE_GAP_THRESHOLD)
RENDER_DRIFT_WARN_SECONDS = 1.0      # Warn when rendered duration diverges from marker arithmetic
SEGMENT_AD_COVERAGE_THRESHOLD = 0.8  # Drop a transcript segment when removed ads
                                     # cover more than this fraction of it

# ============================================================
# Subprocess Timeouts (seconds)
# ============================================================
FFPROBE_TIMEOUT = 30                 # ffprobe duration/metadata queries
FFMPEG_SHORT_TIMEOUT = 60            # Short ffmpeg operations
FFMPEG_LONG_TIMEOUT = 300            # Long ffmpeg operations (processing)
FFMPEG_CHUNK_TIMEOUT = 120           # Audio chunk extract (seek + transcode)
FPCALC_TIMEOUT = 60                  # Audio fingerprint generation
FPCALC_TIMEOUT_FULL = 120            # Fingerprint the entire episode
SUBPROCESS_VERSION_PROBE = 5         # ffmpeg -version, fpcalc -version

# ============================================================
# LLM Timeouts (seconds)
# ============================================================
LLM_TIMEOUT_DEFAULT = 120.0          # Anthropic / fast cloud APIs
LLM_TIMEOUT_LOCAL = 600.0            # Ollama / local models (10 min)
LLM_RETRY_MAX_RETRIES = 3            # Default retries for cloud APIs
LLM_RETRY_MAX_RETRIES_LOCAL = 2      # Fewer retries for local (each is slow)

# ============================================================
# Outbound HTTP
# ============================================================
# Podcast CDN chains are deep: Megaphone / Art19 / Acast / simplecast routinely chain 6-8 redirects per asset
# request (edge -> regional -> storage), and analytics bouncers add more; 5 was too tight and caused false "CDN
# not ready" errors. 3 stays on outbound APIs (LLM / PodcastIndex / webhook), where long chains signal a misconfig.
HTTP_MAX_REDIRECTS_FEED = 10         # RSS, audio, artwork, VTT, chapters
HTTP_MAX_REDIRECTS_API = 3           # LLM / PodcastIndex / webhook / pricing

# HTTP request timeouts (seconds). Tiered by how much the call is
# expected to do, so a slow network doesn't fail-fast a legitimate
# download nor let a hung API call pin a worker forever.
HTTP_TIMEOUT_PROBE = 5.0              # Short outbound: /version probes,
                                      # provider auth pings, webhook delivery
HTTP_TIMEOUT_API = 10.0               # Standard JSON API (LLM verify, PodcastIndex search)
HTTP_TIMEOUT_EXTERNAL = 15.0          # Third-party scraping (pricing sources)
HTTP_TIMEOUT_FETCH = 30.0             # RSS fetch, artwork / audio download
HTTP_TIMEOUT_WHISPER = 600            # Remote Whisper transcription upload
                                      # (multi-minute audio over slow network)
HTTP_TIMEOUT_CONNECTION_TEST = 30.0   # Whisper /test-connection probe: 1s WAV
                                      # upload + inference, may cold-load model
# Bounds on the operator-tunable override of HTTP_TIMEOUT_WHISPER (#593). The API validator and the
# point-of-use clamp share these so an env var or direct DB write cannot route around the range.
WHISPER_API_TIMEOUT_MIN = 30
WHISPER_API_TIMEOUT_MAX = 3600
# The test-connection probe follows the request timeout but stops here, so a
# hung backend cannot hold the settings page open for the full hour.
CONNECTION_TEST_TIMEOUT_CEILING = 120.0

# ============================================================
# Chunked Transcription (OOM prevention for long episodes)
# ============================================================
CHUNK_OVERLAP_SECONDS = 30           # Overlap between chunks for boundary alignment
CHUNK_MIN_DURATION_SECONDS = 300     # Minimum chunk size (5 minutes)
CHUNK_MAX_DURATION_SECONDS = 3600    # Maximum chunk size (60 minutes)
CHUNK_DEFAULT_DURATION_SECONDS = 1800  # Default if memory detection fails (30 minutes)

# API backend chunk duration (10 min = ~19MB WAV, under 25MB OpenAI API limit)
API_CHUNK_DURATION_SECONDS = 600

# Seconds without a local decode before the model is unloaded; the runtime setting overrides the default.
LOCAL_MODEL_IDLE_UNLOAD_SECONDS_DEFAULT = 1800
LOCAL_MODEL_IDLE_UNLOAD_SECONDS_MIN = 10
LOCAL_MODEL_IDLE_UNLOAD_SECONDS_MAX = 3600

# Whisper backend identifiers
WHISPER_BACKEND_LOCAL = 'local'
WHISPER_BACKEND_API = 'openai-api'
WHISPER_BACKEND_PARAKEET = 'parakeet'
WHISPER_BACKEND_MLX = 'mlx-whisper'
WHISPER_LOCAL_BACKENDS = (WHISPER_BACKEND_LOCAL, WHISPER_BACKEND_PARAKEET, WHISPER_BACKEND_MLX)
WHISPER_BACKENDS = (WHISPER_BACKEND_LOCAL, WHISPER_BACKEND_API, WHISPER_BACKEND_PARAKEET, WHISPER_BACKEND_MLX)
# Importable packages each local backend needs; remote-only installs ship neither.
WHISPER_LOCAL_PACKAGES = ('ctranslate2', 'faster_whisper')
PARAKEET_PACKAGES = ('onnx_asr',)
MLX_WHISPER_PACKAGES = ('mlx_whisper',)  # Apple silicon only
# Local backend -> (importable packages, human name).
LOCAL_BACKEND_INFO = {
    WHISPER_BACKEND_LOCAL: (WHISPER_LOCAL_PACKAGES, 'Local Whisper'),
    WHISPER_BACKEND_PARAKEET: (PARAKEET_PACKAGES, 'Parakeet'),
    WHISPER_BACKEND_MLX: (MLX_WHISPER_PACKAGES, 'MLX Whisper'),
}


@cache
def packages_installed(names: tuple[str, ...]) -> bool:
    """True when every named package is importable; a missing parent package counts as absent."""
    try:
        return all(importlib.util.find_spec(name) is not None for name in names)
    except (ImportError, ValueError):
        return False

# WHISPER_MODEL values the MLX backend runs, and the mlx-community repo each downloads.
MLX_WHISPER_MODEL_REPOS = {
    'tiny': 'mlx-community/whisper-tiny-mlx',
    'base': 'mlx-community/whisper-base-mlx',
    'small': 'mlx-community/whisper-small-mlx',
    'medium': 'mlx-community/whisper-medium-mlx',
    'large-v3': 'mlx-community/whisper-large-v3-mlx',
    'large-v3-turbo': 'mlx-community/whisper-large-v3-turbo',
    'turbo': 'mlx-community/whisper-large-v3-turbo',
}

PARAKEET_MODEL_NAME = 'nemo-parakeet-tdt-0.6b-v3'
PARAKEET_MODEL_REPO = 'istupakov/parakeet-tdt-0.6b-v3-onnx'  # Hub repo onnx-asr maps the model name to
# Commit of tag onnx-asr-v0.13; main's INT8 export garbles transcripts on some CPUs (onnx-asr#193)
PARAKEET_MODEL_REVISION = '96a516af41686ac16739edcdf3f3292d8cab5789'
PARAKEET_MODEL_RETRY_SECONDS = 3600  # Per-process wait after a failed check
PARAKEET_MODEL_PROBE_TIMEOUT_SECONDS = 10
PARAKEET_MODEL_DISK_MARGIN_BYTES = 256 * 1024 * 1024  # Free space beyond a second copy before an update
PARAKEET_MODEL_DOWNLOAD_WARN_SECONDS = 3600  # Warn once when a staged download runs longer
# Parakeet decode tuning (#834).
PARAKEET_WINDOW_S = 30.0  # No dropped speech at 30 s windows
PARAKEET_OVERLAP_S = 2.0
PARAKEET_SEGMENT_MAX_S = 25.0
PARAKEET_SEGMENT_PAUSE_S = 1.0  # Pause that starts a new segment
PARAKEET_WORD_MAX_S = 1.5  # Cap on a word's end past its start
PARAKEET_TOKEN_STEP_S = 0.08  # Token timestamp resolution


PARAKEET_CPU_WORKER_EXTRA_RAM_GB = 0.4  # Measured planning value: peak RAM per worker beyond the first (1.5 GB at 1, 2.6 GB at 4, 3.3 GB at 6)
# Parakeet ONNX quantization choices: 'auto' uses fp32 (None) on CUDA and int8 on CPU.
PARAKEET_QUANTIZATIONS = ('auto', 'int8', 'fp32')
PARAKEET_QUANTIZATION_DEFAULT = 'auto'

# Failover targets by API name (#806); shared by failover and webhook_service.
FAILOVER_API_TARGET_NAMES = {'llm-a': 'llm:primary', 'llm-b': 'llm:secondary', 'transcriber': 'whisper'}

# Whisper pool bounds. The settings registry validator, the POST /settings
# range check and the pool's own reader clamp all read these, so an env var
# or a direct DB write cannot route around the range.
WHISPER_POOL_MAX_REQUESTS_RANGE = (1, 64)
WHISPER_POOL_MAX_EPISODES_RANGE = (1, 16)

# Weekday keys of the processing schedule, indexed by datetime.weekday().
PROCESSING_SCHEDULE_DAY_KEYS = ('mon', 'tue', 'wed', 'thu', 'fri', 'sat', 'sun')

# Whisper compute-type values accepted by faster-whisper/CTranslate2.
# 'auto' resolves to float16 on CUDA and int8 on CPU at init time.
WHISPER_COMPUTE_TYPES = ('auto', 'float16', 'int8_float16', 'int8', 'float32')
WHISPER_COMPUTE_TYPE_DEFAULT = 'auto'
# Fallback order when float16 init fails on CUDA (CC < 7.0: Pascal/Maxwell).
WHISPER_COMPUTE_TYPE_FALLBACK_CHAIN = ('int8_float16', 'int8', 'float32')

# Devices CTranslate2 accepts from us. Anything else reaches it as an unknown
# device string and kills model init, so resolve_whisper_device() drops to CPU.
WHISPER_DEVICES = ('cpu', 'cuda')
WHISPER_DEVICE_CHOICES = ('auto', *WHISPER_DEVICES)  # whisper_device setting values; auto picks cuda when usable
WHISPER_DEVICE_DEFAULT = 'cpu'


def normalize_whisper_device(raw: str | None) -> str | None:
    """Canonical device for a WHISPER_DEVICE value, or None when unrecognized."""
    value = (raw or WHISPER_DEVICE_DEFAULT).strip().lower()
    return value if value in WHISPER_DEVICES else None


_PINNED_DEVICE: contextvars.ContextVar = contextvars.ContextVar('whisper_device_pin', default=None)


_auto_cuda_failed = threading.Event()  # A CUDA load failed under Device auto; per process, cleared on reload triggers


def note_auto_cuda_failure() -> None:
    """Remember a failed CUDA load under auto so later transcriptions start on CPU; re-pin a running one."""
    _auto_cuda_failed.set()
    if _PINNED_DEVICE.get() is not None:
        _PINNED_DEVICE.set('cpu')


def reset_auto_cuda_failure() -> None:
    _auto_cuda_failed.clear()


def whisper_device_is_auto() -> bool:
    return get_env_backed_str('whisper_device') == 'auto'


def _device_from_setting(raw):
    """Effective device for a stored or env value: auto follows GPU detection, an unrecognized value is CPU (#605)."""
    if raw is not None and str(raw).strip().lower() == 'auto':
        return 'cuda' if cuda_available() and not _auto_cuda_failed.is_set() else 'cpu'
    reset_auto_cuda_failure()
    device = normalize_whisper_device(raw)
    if device is not None:
        return device
    _tunable_logger.warning(
        "Whisper device %r is not one of %s; transcribing on CPU instead",
        raw, ', '.join(WHISPER_DEVICES))
    return WHISPER_DEVICE_DEFAULT


def resolve_whisper_device():
    """Effective device: the one pinned for this transcription, else the saved setting, else WHISPER_DEVICE."""
    pinned = _PINNED_DEVICE.get()
    if pinned is not None:
        return pinned
    return _device_from_setting(get_env_backed_str('whisper_device'))


@contextmanager
def pinned_whisper_device():
    """Resolve the device once; resolve_whisper_device() returns it inside the block."""
    if _PINNED_DEVICE.get() is not None:
        yield _PINNED_DEVICE.get()
        return
    token = _PINNED_DEVICE.set(resolve_whisper_device())
    try:
        yield _PINNED_DEVICE.get()
    finally:
        _PINNED_DEVICE.reset(token)


# VAD gap detector: catches audio regions Whisper's VAD dropped (sped-up
# disclaimers, distorted ad tails) that the transcript-based ad detectors
# never see. A "gap" is a span with no Whisper segment.
VAD_GAP_CONFIDENCE = 0.75                # emitted marker confidence
# Adjacency alone is insufficient evidence to classify an arbitrarily long
# untranscribed span as ad audio.
MAX_ADJACENT_AUTO_EXTENSION_SECONDS = 60.0

# Default base URL for OpenAI-compatible providers (single source of truth;
# the OPENAI_BASE_URL env var overrides). Used by get_effective_base_url, the
# LLMClient fallback, and the GET /settings defaults block.
DEFAULT_OPENAI_BASE_URL = 'http://localhost:8000/v1'

# OpenRouter API
OPENROUTER_BASE_URL = 'https://openrouter.ai/api/v1'
OPENROUTER_HTTP_REFERER = 'https://github.com/ttlequals0/minuspod'
OPENROUTER_APP_TITLE = 'MinusPod'

# OpenRouter router aliases. These are valid model IDs that route dynamically
# but are not returned by /api/v1/models, so they never show up in the model
# dropdown unless we inject them. (id, display_name) pairs.
OPENROUTER_ROUTER_ALIASES = (
    ('openrouter/free', 'OpenRouter: Free (routes to free models)'),
    ('openrouter/auto', 'OpenRouter: Auto (routes to best model for the prompt)'),
)

# ============================================================
# LLM Pricing Configuration
# ============================================================

# Map base URL domains to pricepertoken.com pricing page paths.
# Tuple is (url_type, slug) -> constructs: pricepertoken.com/{url_type}/{slug}
# None means provider has a native pricing API (handled separately).
PROVIDER_PRICING_SLUGS = {
    'api.anthropic.com':                  ('pricing-page/provider', 'anthropic'),
    'api.openai.com':                     ('pricing-page/provider', 'openai'),
    'generativelanguage.googleapis.com':  ('pricing-page/provider', 'google'),
    'api.mistral.ai':                     ('pricing-page/provider', 'mistral'),
    'api.deepseek.com':                   ('pricing-page/provider', 'deepseek'),
    'api.x.ai':                           ('pricing-page/provider', 'xai'),
    'api.perplexity.ai':                  ('pricing-page/provider', 'perplexity'),
    'api.groq.com':                       ('endpoints', 'groq'),
    'api.together.xyz':                   ('endpoints', 'together'),
    'api.fireworks.ai':                   ('endpoints', 'fireworks'),
    'openrouter.ai':                      None,  # Native API
}

# OpenAI-compatible gateways whose own /models list carries OpenRouter-format
# per-token pricing (pricing.prompt, pricing.completion, pricing.input_cache_read).
# Fetched with the OpenRouter parser from the given URL.
OPENROUTER_FORMAT_PRICING_URLS = {
    'llmtr.com': 'https://llmtr.com/v1/models',
}

# Pricing cache TTL (seconds) - how often to re-fetch pricing data
PRICING_CACHE_TTL = 86400  # 24 hours

# Memory safety margin - don't use all available memory
MEMORY_SAFETY_MARGIN = 0.7           # Use only 70% of available memory

# Whisper model memory profiles (approximate, in GB): (base_memory_gb, memory_per_minute_gb).
# Base = model weights + fixed overhead; per-minute = additional memory for audio processing (scales with duration).
WHISPER_MEMORY_PROFILES = {
    # Correct VRAM values from faster-whisper README (not PyTorch-based Whisper)
    # Format: (base_memory_gb, memory_per_minute_gb)
    'tiny': (1.0, 0.05),      # ~1GB VRAM
    'tiny.en': (1.0, 0.05),
    'base': (1.0, 0.05),      # ~1GB VRAM (was 1.5, corrected)
    'base.en': (1.0, 0.05),
    'small': (2.0, 0.10),     # ~2GB VRAM (was 2.5, corrected)
    'small.en': (2.0, 0.10),
    'medium': (4.0, 0.15),    # ~4GB VRAM (was 5.0, corrected)
    'medium.en': (4.0, 0.15),
    'large': (5.5, 0.25),     # ~5-6GB VRAM (was 10.0, corrected)
    'large-v1': (5.5, 0.25),
    'large-v2': (5.5, 0.25),
    'large-v3': (5.5, 0.25),
    'turbo': (5.0, 0.20),     # ~5GB VRAM (distilled large)
}
WHISPER_DEFAULT_PROFILE = (5.0, 0.20)  # Conservative default (medium-like)

# ============================================================
# LLM Provider Constants
# ============================================================
PROVIDER_ANTHROPIC = 'anthropic'
PROVIDER_OPENROUTER = 'openrouter'
PROVIDER_OPENAI_COMPATIBLE = 'openai-compatible'
PROVIDER_OLLAMA = 'ollama'
PROVIDER_TYPESAFE = 'typesafe'
PROVIDER_SYSTEMONE_COMPATIBLE = 'systemone-compatible'
PROVIDER_NONE = 'none'
TYPESAFE_BASE_URL = 'https://api.typesafe.ai/v1'
TYPESAFE_SYSTEMONE_URL = 'https://api.typesafe.ai/v1/systemone'
SYSTEMONE_COMPATIBLE_BASE_URL = ''
SYSTEMONE_PROVIDERS = (PROVIDER_TYPESAFE, PROVIDER_SYSTEMONE_COMPATIBLE)
KNOWN_PROVIDERS = frozenset((
    PROVIDER_ANTHROPIC, PROVIDER_OPENROUTER, PROVIDER_OPENAI_COMPATIBLE, PROVIDER_OLLAMA, *SYSTEMONE_PROVIDERS,
))

PRICING_OVERRIDE_REQUIRED = frozenset({'inputCostPerMtok', 'outputCostPerMtok'})
PRICING_OVERRIDE_OPTIONAL = frozenset({'cacheReadCostPerMtok'})
PROVIDERS_NON_ANTHROPIC = ('openai-compatible', 'ollama', *SYSTEMONE_PROVIDERS)
SYSTEMONE_TUNABLE_DEFAULTS = {
    PROVIDER_TYPESAFE: {
        'detectionEnter': 0.95,
        'detectionStay': 0.40,
        'categoryPass': True,
        'categoryContext': 2,
        'defaultCategory': 'sponsor',
        'requestDeadlineSeconds': 75.0,
        'maxConcurrentOperations': 4,
        'retryAfterMaxSeconds': 5.0,
        'maxQuestionsPerRequest': None,
        'maxRequestBytes': None,
        'maxPromptTokens': None,
        'maxChoiceOptions': 255,
    },
    PROVIDER_SYSTEMONE_COMPATIBLE: {
        'detectionEnter': 0.95,
        'detectionStay': 0.40,
        'categoryPass': True,
        'categoryContext': 2,
        'defaultCategory': 'sponsor',
        'requestDeadlineSeconds': 75.0,
        'maxConcurrentOperations': 4,
        'retryAfterMaxSeconds': 5.0,
        'maxQuestionsPerRequest': None,
        'maxRequestBytes': None,
        'maxPromptTokens': None,
        'maxChoiceOptions': None,
    },
}
SYSTEMONE_TUNABLE_PROFILE_KEYS = {
    ('primary', PROVIDER_TYPESAFE): 'systemone_tunables_primary_typesafe',
    ('primary', PROVIDER_SYSTEMONE_COMPATIBLE): 'systemone_tunables_primary_compatible',
    ('secondary', PROVIDER_TYPESAFE): 'systemone_tunables_secondary_typesafe',
    ('secondary', PROVIDER_SYSTEMONE_COMPATIBLE): 'systemone_tunables_secondary_compatible',
}

_ANTHROPIC_ADAPTIVE_ONLY_MODELS = (
    'claude-opus-4-7',
    'claude-opus-4-8',
    'claude-opus-5-6',
    'claude-sonnet-5-6',
    'claude-opus-5-5',
    'claude-sonnet-5-5',
    'claude-fable-5-1',
    'claude-mythos-5-1',
    'claude-opus-5',
    'claude-sonnet-5',
    'claude-fable-5',
    'claude-mythos-5',
    'claude-haiku-5-5',
)
_ANTHROPIC_DISABLED_THINKING_MODELS = (
    'claude-opus-4-7',
    'claude-opus-4-8',
    'claude-sonnet-5',
    'claude-opus-5',
    'claude-haiku-5-5',
)
_ANTHROPIC_NO_FORCED_TOOL_MODELS = (
    'claude-opus-5-6',
    'claude-sonnet-5-6',
    'claude-opus-5-5',
    'claude-sonnet-5-5',
    'claude-fable-5-1',
    'claude-mythos-5-1',
)


def _anthropic_model_matches(model: str | None, tokens: tuple[str, ...]) -> bool:
    if not model:
        return False
    lowered = model.lower()
    suffix = r'(?=$|-(?:\d{8}|latest)(?:$|[/]))'
    return any(re.search(re.escape(token) + suffix, lowered) for token in tokens)


def anthropic_model_requires_adaptive_thinking(model: str | None) -> bool:
    """Whether ``model`` rejects manual thinking budgets and uses adaptive effort."""
    return _anthropic_model_matches(model, _ANTHROPIC_ADAPTIVE_ONLY_MODELS)


def anthropic_model_allows_disabled_thinking(model: str | None) -> bool:
    """Whether adaptive thinking can be disabled for ``model`` at low effort."""
    return _anthropic_model_matches(model, _ANTHROPIC_DISABLED_THINKING_MODELS)


def anthropic_model_supports_forced_tools(model: str | None) -> bool:
    """Whether Anthropic accepts a forced tool choice for ``model``."""
    return not _anthropic_model_matches(model, _ANTHROPIC_NO_FORCED_TOOL_MODELS)

# ============================================================
# Model Configuration Errors
# ============================================================
class ModelNotConfiguredError(ValueError):
    """Raised when a resolver has no configured model to return."""

    def __init__(self, setting_key: str, message: str | None = None):
        # message: reconstructs this type after it crossed a dict boundary
        # (e.g. ad_detector's failure response) with the original text intact.
        self.setting_key = setting_key
        super().__init__(message or (
            f"No model configured for {setting_key}. Set it in Settings > "
            "AI models, or set OPENAI_MODEL and restart."
        ))


class CredentialNotConfiguredError(ModelNotConfiguredError):
    """Raised when the routed AI provider has no API key; never self-resolves on retry."""

    def __init__(self, message: str | None = None):
        super().__init__('api_key', message or (
            "No API key configured for the AI provider. Add one in Settings > AI models."
        ))


# ============================================================
# User-Agent Strings
# ============================================================
# Fallback defaults only; the live values are settings resolved through user_agent.py. Some CDNs refuse browser
# UAs below a rolling version floor, so this string ages out and needs bumping here and in the env-var docs.
BROWSER_USER_AGENT = (
    'Mozilla/5.0 (Windows NT 10.0; Win64; x64) '
    'AppleWebKit/537.36 (KHTML, like Gecko) '
    'Chrome/153.0.0.0 Safari/537.36'
)
# Application UA for RSS feeds and API requests
APP_USER_AGENT = 'PodcastAdRemover/1.0'

# Header-safe bound for an operator-supplied User-Agent.
USER_AGENT_MAX_LENGTH = 512


# ============================================================
# Model Name Normalization
# ============================================================

def normalize_model_key(name: str) -> str:
    """Normalize a model name into a match key for pricing lookups.

    Examples: 'Claude Sonnet 4.5', 'claude-sonnet-4-5-20250929' and 'anthropic/claude-sonnet-4-5' ->
    'claudesonnet45'; 'gpt-4o-2024-05-13' -> 'gpt4o'. Intentionally lossy (strips punctuation, hyphens); OpenRouter
    variants (:free, :extended) map to the same key as the base model.
    """
    # Strip provider prefix (anything before /)
    if '/' in name:
        name = name.split('/', 1)[1]
    # Strip OpenRouter variant suffixes (:free, :extended, :beta, :nitro, etc.)
    name = re.sub(r':[a-zA-Z]+$', '', name)
    # Strip date suffixes: YYYYMMDD or YYYY-MM-DD at end (2020-2039 range)
    name = re.sub(r'-?20[2-3]\d-?\d{2}-?\d{2}$', '', name)
    # Lowercase, remove everything non-alphanumeric
    return re.sub(r'[^a-z0-9]', '', name.lower())


_LITELLM_SOURCE = {'type': 'litellm'}


def _openrouter_source() -> dict:
    return {'type': 'openrouter_api', 'url': 'https://openrouter.ai/api/v1/models'}


def _get_pricing_source_mode() -> str:
    """Read pricing_source_mode from DB; fall back to 'auto' on any error."""
    try:
        from database import Database
        db = Database()
        val = db.get_setting('pricing_source_mode')
        if val in ('auto', 'litellm', 'free'):
            return val
    except Exception:
        pass
    return 'auto'


def get_pricing_sources(provider: str, base_url: str = '') -> list:
    """Ordered pricing-source chain for the active provider.

    Each element is a source dict: 'type' ('openrouter_api' | 'pricepertoken' | 'litellm' | 'free'), 'url' (fetch URL
    for openrouter_api and pricepertoken; an openrouter_api URL may be any OpenRouter-format model list) and optional 'provider_filter' (litellm_provider, litellm only). Fetch each
    source in order: the first source with a key wins, later sources only fill gaps. Address locality never implies
    cost; use pricing_source_mode='free' explicitly for self-hosted local models.
    """
    mode = _get_pricing_source_mode()
    if mode == 'free':
        return [{'type': 'free'}]
    if mode == 'litellm':
        return [dict(_LITELLM_SOURCE)]

    # mode == 'auto': pick by provider/domain.
    if provider == PROVIDER_OLLAMA:
        return [{'type': 'free'}]

    if provider == PROVIDER_OPENROUTER:
        return [_openrouter_source(), dict(_LITELLM_SOURCE)]

    if provider == PROVIDER_ANTHROPIC:
        return [
            {
                'type': 'pricepertoken',
                'url': 'https://pricepertoken.com/pricing-page/provider/anthropic',
            },
            {'type': 'litellm', 'provider_filter': PROVIDER_ANTHROPIC},
        ]

    # openai-compatible: resolve by base_url domain.
    domain = urlparse(base_url or '').hostname or ''

    for known_domain, models_url in OPENROUTER_FORMAT_PRICING_URLS.items():
        if host_matches(domain, known_domain):
            return [{'type': 'openrouter_api', 'url': models_url}, dict(_LITELLM_SOURCE)]

    for known_domain, slug_info in PROVIDER_PRICING_SLUGS.items():
        if host_matches(domain, known_domain):
            if slug_info is None:
                return [_openrouter_source(), dict(_LITELLM_SOURCE)]
            url_type, slug = slug_info
            return [
                {'type': 'pricepertoken',
                 'url': f'https://pricepertoken.com/{url_type}/{slug}'},
                dict(_LITELLM_SOURCE),
            ]

    # Unknown domain (including LAN/localhost): unfiltered LiteLLM.
    return [dict(_LITELLM_SOURCE)]


# ============================================================
# Per-Stage LLM Tunables (env > DB > default)
# ============================================================
# 5 stages * 4 keys + 1 global Ollama key + 2 global detection-window keys. Reasoning is split into a numeric token
# budget (Anthropic, extended thinking) and a string-enum effort level (OpenAI/OpenRouter/Ollama); only the key
# matching the active provider is read. get_stage_tunable() reads at call time so Settings UI changes apply without
# restart; out-of-range values log a warning and return the default.

STAGE_TUNABLE_DEFAULTS = {
    # ad detection (pass 1)
    'detection_temperature': 0.0,
    'detection_max_tokens': 4096,
    'detection_reasoning_budget': None,
    'detection_reasoning_level': None,
    # verification (ad detection pass 2)
    'verification_temperature': 0.0,
    'verification_max_tokens': 4096,
    'verification_reasoning_budget': None,
    'verification_reasoning_level': None,
    # reviewer (applies to both reviewer pass 1 and reviewer pass 2)
    'reviewer_temperature': 0.0,
    'reviewer_max_tokens': 4096,
    # Budget stays None: for Anthropic that means extended thinking off, which
    # is already cheaper than the 1024-token floor the range allows.
    'reviewer_reasoning_budget': None,
    # Unset: a default effort costs a rejected request plus a retry per reviewed ad on a non-reasoning model.
    # Operators who want the reviewer to think set it in Settings, where 'low' caps a verdict that otherwise
    # spent ~2k reasoning tokens on a 188-character answer.
    'reviewer_reasoning_level': None,
    # chapter generation: boundary detection
    'chapter_boundary_temperature': 0.1,
    # 4096 like detection: a reasoning model spends the budget on reasoning
    # before the "MM:SS Title" lines, and 1500 ran out on long windows, leaving
    # the answer empty (a retry without reasoning) or cut off (lost boundaries).
    'chapter_boundary_max_tokens': 4096,
    'chapter_boundary_reasoning_budget': None,
    'chapter_boundary_reasoning_level': None,
    # chapter generation: title generation
    'chapter_title_temperature': 0.3,
    'chapter_title_max_tokens': 500,
    'chapter_title_reasoning_budget': None,
    'chapter_title_reasoning_level': None,
    # chapter density (global, not per-stage). Replaces a hardcoded
    # min(duration / 600, 6) that capped every episode at 7 chapters.
    'chapter_target_seconds': 600,
    'chapter_window_seconds': 2700,
    'chapter_max_boundaries': 40,
    'chapter_min_duration_seconds': 180,
    # ollama context window (provider-scoped, not per-stage)
    'ollama_num_ctx': None,
    # detection window geometry (global, not per-stage)
    'window_size_seconds': WINDOW_SIZE_SECONDS,
    'window_overlap_seconds': WINDOW_OVERLAP_SECONDS,
}

STAGE_TUNABLE_ENV_VARS = {key: key.upper() for key in STAGE_TUNABLE_DEFAULTS}

# Legacy env-var aliases for backward compatibility.
STAGE_TUNABLE_ENV_ALIASES = {
    'detection_max_tokens': 'AD_DETECTION_MAX_TOKENS',
    'reviewer_max_tokens': 'REVIEW_MAX_TOKENS',
}

STAGE_TUNABLE_RANGES = {
    # temperatures
    'detection_temperature': (0.0, 2.0),
    'verification_temperature': (0.0, 2.0),
    'reviewer_temperature': (0.0, 2.0),
    'chapter_boundary_temperature': (0.0, 2.0),
    'chapter_title_temperature': (0.0, 2.0),
    # max_tokens
    'detection_max_tokens': (128, 32768),
    'verification_max_tokens': (128, 32768),
    'reviewer_max_tokens': (128, 32768),
    'chapter_boundary_max_tokens': (128, 32768),
    'chapter_title_max_tokens': (128, 32768),
    # chapter density. Cross-field constraints (min <= target <= window) are
    # enforced at the API layer, like the detection window pair below.
    'chapter_target_seconds': (120, 3600),
    'chapter_window_seconds': (600, 10800),
    'chapter_max_boundaries': (1, 200),
    'chapter_min_duration_seconds': (30, 900),
    # reasoning_budget (Anthropic extended thinking)
    'detection_reasoning_budget': (1024, 65536),
    'verification_reasoning_budget': (1024, 65536),
    'reviewer_reasoning_budget': (1024, 65536),
    'chapter_boundary_reasoning_budget': (1024, 65536),
    'chapter_title_reasoning_budget': (1024, 65536),
    # ollama context window
    'ollama_num_ctx': (512, 131072),
    # detection window geometry. Cross-field constraint (overlap < size) is
    # enforced at the API layer; the per-field bounds here are the static
    # envelope the resolver checks against.
    'window_size_seconds': (120, 10800),
    'window_overlap_seconds': (0, 1770),
}

STAGE_TUNABLE_REASONING_LEVELS = {"none", "low", "medium", "high"}


def _coerce_tunable(key: str, raw: Any, source_label: str) -> Any | None:
    """Coerce a stored or env value to int/float/enum. Returns None on bad value
    (caller treats None as 'use default')."""
    if raw is None:
        return None
    raw_str = str(raw).strip()
    if raw_str == "":
        return None

    if key.endswith('_reasoning_level'):
        normalized = raw_str.lower()
        if normalized in STAGE_TUNABLE_REASONING_LEVELS:
            return normalized
        _tunable_logger.warning(
            f"{source_label}={raw!r} is not a valid reasoning level; using default"
        )
        return None

    range_ = STAGE_TUNABLE_RANGES.get(key)
    if key.endswith('_temperature'):
        try:
            v: Any = float(raw_str)
        except ValueError:
            _tunable_logger.warning(f"{source_label}={raw!r} is not numeric; using default")
            return None
    else:
        try:
            v = int(raw_str)
        except ValueError:
            _tunable_logger.warning(f"{source_label}={raw!r} is not an integer; using default")
            return None

    if range_ is not None:
        lo, hi = range_
        if not (lo <= v <= hi):
            _tunable_logger.warning(
                f"{source_label}={v} is out of range [{lo}, {hi}]; using default"
            )
            return None
    return v


def get_stage_tunable(key: str, settings: dict | None = None) -> Any:
    """Resolve DB > env > default for a per-stage tunable.

    Same precedence as every other env-backed setting (issue #491): a Settings UI value wins, the env var supplies
    the default when none exists. Out-of-range or malformed values log a warning and fall to the next source, never
    an exception. settings is an optional pre-loaded {key: {'value', 'is_default'}} dict from
    db.get_all_settings(); when omitted, the lookup hits the shared 5s TTL cache in llm_client so per-window calls
    do not issue a fresh SQLite read each pass.
    """
    if key not in STAGE_TUNABLE_DEFAULTS:
        raise KeyError(f"Unknown stage tunable: {key!r}")
    default = STAGE_TUNABLE_DEFAULTS[key]

    # DB lookup first. Caller-supplied dict takes precedence; otherwise use
    # the shared TTL cache so stage code calling this on every window doesn't
    # hammer SQLite. 5s TTL still propagates Settings UI changes promptly.
    db_val: str | None = None
    if settings is not None:
        entry = settings.get(key)
        if isinstance(entry, dict):
            db_val = entry.get('value')
        elif hasattr(entry, 'value'):
            # SettingEntry dataclass (api.settings.common._settings_view wraps the
            # raw dict shape into typed entries). hasattr check keeps the
            # resolver pluggable to other entry shapes consumers add.
            db_val = entry.value
        else:
            db_val = entry
    else:
        try:
            from llm_client import _get_cached_setting
            db_val = _get_cached_setting(key)
        except Exception:
            db_val = None

    if db_val is not None and str(db_val).strip() != "":
        coerced = _coerce_tunable(key, db_val, f"settings[{key}]")
        if coerced is not None:
            return coerced

    env_name = STAGE_TUNABLE_ENV_VARS[key]
    env_val = os.environ.get(env_name)
    used_env = env_name
    if env_val is None:
        alias = STAGE_TUNABLE_ENV_ALIASES.get(key)
        if alias:
            env_val = os.environ.get(alias)
            if env_val is not None:
                used_env = alias
    if env_val is not None and env_val.strip() != "":
        coerced = _coerce_tunable(key, env_val, used_env)
        return coerced if coerced is not None else default

    return default


def stage_tunable_env_override(key: str) -> str | None:
    """Return the env-var name supplying this key's default, or None.

    Env no longer beats a UI-saved value (issue #491); the Settings UI shows this as informational provenance,
    not a lock.
    """
    if key not in STAGE_TUNABLE_DEFAULTS:
        return None
    env_name = STAGE_TUNABLE_ENV_VARS[key]
    if os.environ.get(env_name):
        return env_name
    alias = STAGE_TUNABLE_ENV_ALIASES.get(key)
    if alias and os.environ.get(alias):
        return alias
    return None


# Public mapping: payload key (camelCase) + DB key (snake_case) + kind tag used
# by the settings API to dispatch validation. Single source of truth; api/settings/ad_detection.py
# imports this rather than maintaining a parallel list.
STAGE_TUNABLE_PAYLOAD_KEYS = (
    ('detectionTemperature',           'detection_temperature',           'float'),
    ('detectionMaxTokens',             'detection_max_tokens',            'int'),
    ('detectionReasoningBudget',       'detection_reasoning_budget',      'budget'),
    ('detectionReasoningLevel',        'detection_reasoning_level',       'level'),
    ('verificationTemperature',        'verification_temperature',        'float'),
    ('verificationMaxTokens',          'verification_max_tokens',         'int'),
    ('verificationReasoningBudget',    'verification_reasoning_budget',   'budget'),
    ('verificationReasoningLevel',     'verification_reasoning_level',    'level'),
    ('reviewerTemperature',            'reviewer_temperature',            'float'),
    ('reviewerMaxTokens',              'reviewer_max_tokens',             'int'),
    ('reviewerReasoningBudget',        'reviewer_reasoning_budget',       'budget'),
    ('reviewerReasoningLevel',         'reviewer_reasoning_level',        'level'),
    ('chapterBoundaryTemperature',     'chapter_boundary_temperature',    'float'),
    ('chapterBoundaryMaxTokens',       'chapter_boundary_max_tokens',     'int'),
    ('chapterBoundaryReasoningBudget', 'chapter_boundary_reasoning_budget', 'budget'),
    ('chapterBoundaryReasoningLevel',  'chapter_boundary_reasoning_level',  'level'),
    ('chapterTitleTemperature',        'chapter_title_temperature',       'float'),
    ('chapterTitleMaxTokens',          'chapter_title_max_tokens',        'int'),
    ('chapterTitleReasoningBudget',    'chapter_title_reasoning_budget',  'budget'),
    ('chapterTitleReasoningLevel',     'chapter_title_reasoning_level',   'level'),
    ('chapterTargetSeconds',           'chapter_target_seconds',          'int'),
    ('chapterWindowSeconds',           'chapter_window_seconds',          'int'),
    ('chapterMaxBoundaries',           'chapter_max_boundaries',          'int'),
    ('chapterMinDurationSeconds',      'chapter_min_duration_seconds',    'int'),
    ('ollamaNumCtx',                   'ollama_num_ctx',                  'ollama_ctx'),
    ('windowSizeSeconds',              'window_size_seconds',             'int'),
    ('windowOverlapSeconds',           'window_overlap_seconds',          'int'),
)


HELD_WIDEN_MAX_SECONDS = 120.0


def resolve_held_widen_seconds(db) -> float:
    """Seconds a human may widen a held marker's edges past the reviewed span; 0.0 on a missing or invalid value."""
    try:
        value = float(db.get_setting('held_widen_seconds'))
    except Exception:
        return 0.0
    return value if 0.0 <= value <= HELD_WIDEN_MAX_SECONDS else 0.0


CUT_EDGE_PAUSE_DROP_DB_DEFAULT = 15.0
CUT_EDGE_PAUSE_DROP_DB_MIN = 6.0
CUT_EDGE_PAUSE_DROP_DB_MAX = 40.0
CUT_EDGE_CROSSFADE_MS_DEFAULT = 40.0
CUT_EDGE_CROSSFADE_MS_MIN = 0.0
CUT_EDGE_CROSSFADE_MS_MAX = 200.0


def resolve_cut_edge_pause_drop_db(db=None) -> float:
    """dB drop below local speech defining a cut-edge pause; defaults cleanly on missing or invalid values."""
    if not db:
        return CUT_EDGE_PAUSE_DROP_DB_DEFAULT
    try:
        value = float(db.get_setting('cut_edge_pause_drop_db'))
    except Exception:
        return CUT_EDGE_PAUSE_DROP_DB_DEFAULT
    if not (math.isfinite(value) and CUT_EDGE_PAUSE_DROP_DB_MIN <= value <= CUT_EDGE_PAUSE_DROP_DB_MAX):
        return CUT_EDGE_PAUSE_DROP_DB_DEFAULT
    return value


def resolve_edge_crossfade_s(db=None, *, precise_cut_edges: bool | None = None) -> float:
    """Equal-power cut crossfade in seconds when precise_cut_edges is enabled, else 0.0."""
    enabled = resolve_precise_cut_edges(db) if precise_cut_edges is None else bool(precise_cut_edges)
    if not enabled:
        return 0.0
    if not db:
        return CUT_EDGE_CROSSFADE_MS_DEFAULT / 1000.0
    try:
        ms = float(db.get_setting('cut_edge_crossfade_ms'))
    except Exception:
        return CUT_EDGE_CROSSFADE_MS_DEFAULT / 1000.0
    if not (math.isfinite(ms) and CUT_EDGE_CROSSFADE_MS_MIN <= ms <= CUT_EDGE_CROSSFADE_MS_MAX):
        return CUT_EDGE_CROSSFADE_MS_DEFAULT / 1000.0
    return ms / 1000.0


def resolve_chapter_geometry(settings: dict | None = None):
    """Read (target, window, max_boundaries, min_duration) for chapter density.

    Clamped so a stored combination that slipped past API validation, or an env override that never saw it,
    still yields workable geometry: target no larger than the window, min_duration no larger than target.
    """
    target = get_stage_tunable('chapter_target_seconds', settings=settings)
    window = get_stage_tunable('chapter_window_seconds', settings=settings)
    max_boundaries = get_stage_tunable('chapter_max_boundaries', settings=settings)
    min_duration = get_stage_tunable('chapter_min_duration_seconds', settings=settings)
    target = min(target, window)
    min_duration = min(min_duration, target)
    return target, window, max_boundaries, min_duration


def resolve_stage_reasoning(prefix: str, settings: dict | None = None,
                            provider: str | None = None, model: str | None = None):
    """Resolve the stage's reasoning value for its routed provider and model."""
    from llm_client import get_effective_provider  # lazy: llm_client imports config
    effective_provider = provider or get_effective_provider()
    if effective_provider == PROVIDER_ANTHROPIC:
        if model and anthropic_model_requires_adaptive_thinking(model):
            key = f'{prefix}_reasoning_level'
        else:
            key = f'{prefix}_reasoning_budget'
    else:
        key = f'{prefix}_reasoning_level'
    return get_stage_tunable(key, settings=settings)


REASONING_FALLBACK_LEVELS = ('auto', 'low', 'none')
DEFAULT_REASONING_FALLBACK_LEVEL = 'auto'


def resolve_reasoning_fallback_level() -> str:
    """Stored fallback level (auto, low or none); an invalid stored value gives the default."""
    from llm_client import _get_cached_setting  # lazy: llm_client imports config
    value = str(_get_cached_setting('reasoning_fallback_level') or '').strip().lower()
    return value if value in REASONING_FALLBACK_LEVELS else DEFAULT_REASONING_FALLBACK_LEVEL


def resolve_stage_tunables(prefix: str, settings: dict | None = None,
                           provider: str | None = None, model: str | None = None):
    """Resolve stage tunables using the routed provider and model."""
    max_tokens = get_stage_tunable(f'{prefix}_max_tokens', settings=settings)
    temperature = get_stage_tunable(f'{prefix}_temperature', settings=settings)
    reasoning = resolve_stage_reasoning(
        prefix, settings=settings, provider=provider, model=model)
    return max_tokens, temperature, reasoning


# Allowed encode bitrates for processed audio. Mirror any change in
# frontend/src/pages/settings/AudioSection.tsx.
ALLOWED_AUDIO_BITRATES = ('64k', '96k', '128k', '192k', '256k')
DEFAULT_AUDIO_BITRATE = '128k'

# libmp3lame -compression_level: 0 is slowest/best, 9 is fastest. 'default'
# omits the flag so ffmpeg's own default behavior is unchanged.
ALLOWED_AUDIO_ENCODER_COMPRESSION_LEVELS = ('default', '0', '1', '2', '3', '4', '5', '6', '7', '8', '9')
DEFAULT_AUDIO_ENCODER_COMPRESSION_LEVEL = 'default'
DEFAULT_AUDIO_REPLACEMENT_SOUND_ENABLED = True
DEFAULT_AUDIO_MP3_STREAM_COPY_ENABLED = False


# Ad-detection parallelism. Bounded ceiling protects against accidental
# fan-out into upstream LLM rate limits. Default of 4 was chosen as a
# conservative starting point for tier 1+ Anthropic / OpenRouter plans.
AD_DETECTION_PARALLEL_WINDOWS_DEFAULT = 4
AD_DETECTION_PARALLEL_WINDOWS_MIN = 1
AD_DETECTION_PARALLEL_WINDOWS_MAX = 32


# Above this failed-window ratio the whole detection pass fails (episode retried later) instead of publishing
# with blind spots. 1.0 disables. Parse-time default only: the runtime reads the DB-backed setting via
# ad_detector._resolve_max_failed_window_ratio.
AD_DETECTION_MAX_FAILED_WINDOW_RATIO_DEFAULT = '0.25'
AD_DETECTION_MAX_FAILED_WINDOW_RATIO = float(
    os.environ.get('AD_DETECTION_MAX_FAILED_WINDOW_RATIO',
                   AD_DETECTION_MAX_FAILED_WINDOW_RATIO_DEFAULT))


# Ad-reviewer parallelism. Tracks the same shape as the detector knob but
# is tuned separately because each reviewer call is one ad (not one
# transcript window), so the cost / latency profile is different.
AD_REVIEWER_PARALLEL_ADS_DEFAULT = 4
AD_REVIEWER_PARALLEL_ADS_MIN = 1
AD_REVIEWER_PARALLEL_ADS_MAX = 32


def _validate_audio_bitrate(value: str) -> bool:
    return value in ALLOWED_AUDIO_BITRATES


# Streaming JIT encodes (#1235), chunked at stream_chunk_seconds with
# lookahead. 'auto' follows the normal audio_bitrate setting.
STREAM_BITRATES = ('auto', '64k', '96k', '128k')
STREAM_BITRATE_DEFAULT = 'auto'
STREAM_CHUNK_SECONDS_DEFAULT = 60
STREAM_CHUNK_SECONDS_RANGE = (60, 600)
STREAM_SLOTS_DEFAULT = 1
STREAM_SLOTS_RANGE = (0, 8)
STREAM_HOLDS_PER_WORKER_DEFAULT = 4
STREAM_HOLDS_PER_WORKER_RANGE = (1, 64)


def _validate_stream_bitrate(value: str) -> bool:
    return value in STREAM_BITRATES


def _resolve_stream_int(db, key: str, default: int) -> int:
    try:
        stored = db.get_setting(key)
    except Exception:
        stored = None
    for candidate in (stored, resolve_env_backed_default(key)):
        if candidate is not None and SETTING_CONSTRAINTS[key].stored_valid(str(candidate).strip()):
            return int(str(candidate).strip())
    return default


def resolve_stream_slots(db) -> int:
    """Concurrent stream runs allowed (0 turns streaming off); read live so a change needs no restart."""
    return _resolve_stream_int(db, 'stream_slots', STREAM_SLOTS_DEFAULT)


def resolve_stream_holds_per_worker(db) -> int:
    """Stream connections one web worker holds at once; read live so a change needs no restart."""
    return _resolve_stream_int(db, 'stream_holds_per_worker', STREAM_HOLDS_PER_WORKER_DEFAULT)


def _validate_audio_encoder_compression_level(value: str) -> bool:
    return value in ALLOWED_AUDIO_ENCODER_COMPRESSION_LEVELS


def _validate_bool_string(value: str) -> bool:
    return str(value).strip().lower() in ('true', 'false', '1', '0', 'yes', 'no')


def _validate_low_ad_yield_action(value: str) -> bool:
    return value in LOW_AD_YIELD_ACTIONS


def _validate_episode_log_retention_days(value: str) -> bool:
    try:
        days = int(value)
    except (ValueError, TypeError):
        return False
    return EPISODE_LOG_RETENTION_DAYS_MIN <= days <= EPISODE_LOG_RETENTION_DAYS_MAX


def _validate_episode_log_level(value: str) -> bool:
    return value in EPISODE_LOG_LEVELS


def validate_user_agent(value: str) -> bool:
    """Non-empty printable ASCII within the length bound. CR/LF are rejected:
    this value is operator-supplied and goes straight into a request header."""
    if not isinstance(value, str):
        return False
    stripped = value.strip()
    if not stripped or len(stripped) > USER_AGENT_MAX_LENGTH:
        return False
    return all(' ' <= ch <= '~' for ch in stripped)


def _validate_badge_position(value: str) -> bool:
    from artwork_watermark import BADGE_POSITIONS  # lazy: keeps Pillow out of config import
    return value in BADGE_POSITIONS


# Truthy set shared by every boolean settings coercion. Mirror in
# frontend code if the wire format ever needs to accept more variants.
_TRUTHY_STRINGS = ('true', '1', 'yes')


def coerce_bool_setting(value) -> bool:
    """Coerce a raw setting value to bool the same way everywhere.

    Accepts native ``bool``, strings or anything string-coercible; True if the lowercased string form is in
    the truthy set, else False. Used by settings GET, PUT and the transcriber consumer so all four sites agree
    on the truthy/falsy boundary.
    """
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in _TRUTHY_STRINGS


def normalize_ad_chapters_enabled_compat(value, allow_null=False) -> tuple[bool | None, str | None]:
    """adChaptersEnabled to bool; accepts legacy 'on'/'off' strings, and
    null as a no-op when allow_null is set. (bool_or_None, error) on return.
    """
    if value is None and allow_null:
        return True, None
    if isinstance(value, bool):
        return value, None
    if isinstance(value, str) and value.lower() in ('on', 'off'):
        return value.lower() == 'on', None
    return None, "adChaptersEnabled must be true, false, 'on', or 'off'"


def apply_ad_chapter_compat(resolved: dict[str, str], data: dict,
                            allow_null: bool = False) -> tuple[dict[str, str] | None, str | None]:
    """Translate legacy chapter settings to keep/mark actions; `allow_null` treats cleared fields as absent."""
    if 'adChaptersEnabled' not in data and 'adChapterCategories' not in data:
        # None (not {}) tells the caller neither field was sent, vs. sent-but-unchanged.
        return None, None

    working = dict(resolved)
    changes: dict[str, str] = {}

    if 'adChapterCategories' in data:
        value = data['adChapterCategories']
        if value is None and allow_null:
            pass
        elif not isinstance(value, dict):
            return None, 'adChapterCategories must be an object'
        else:
            for cat, flag in value.items():
                if cat not in SEGMENT_CATEGORIES or not isinstance(flag, bool):
                    return None, (f"adChapterCategories: '{cat}' must be a known "
                                   "category with true or false")
            for cat, flag in value.items():
                if flag and working.get(cat) == 'keep':
                    working[cat] = changes[cat] = 'mark'
                elif not flag and working.get(cat) == 'mark':
                    working[cat] = changes[cat] = 'keep'

    if 'adChaptersEnabled' in data:
        enabled, error = normalize_ad_chapters_enabled_compat(data['adChaptersEnabled'], allow_null)
        if error:
            return None, error
        if not enabled:
            for cat in SEGMENT_CATEGORIES:
                if working.get(cat) == 'mark':
                    working[cat] = changes[cat] = 'keep'

    return changes, None


def ad_chapter_compat_view(resolved: dict[str, str]) -> tuple[bool, dict[str, bool]]:
    """GET-side adChaptersEnabled/adChapterCategories (spec 1.4), derived
    from an already resolved segment-actions map.
    """
    return (
        any(resolved.get(cat) == 'mark' for cat in SEGMENT_CATEGORIES),
        {cat: resolved.get(cat) == 'mark' for cat in SEGMENT_CATEGORIES},
    )


def _validate_parallel_windows(value: str) -> bool:
    try:
        n = int(value)
    except (ValueError, TypeError):
        return False
    return AD_DETECTION_PARALLEL_WINDOWS_MIN <= n <= AD_DETECTION_PARALLEL_WINDOWS_MAX


def _validate_failed_window_ratio(value: str) -> bool:
    return SETTING_CONSTRAINTS['ad_detection_max_failed_window_ratio'].stored_valid(value)


def _validate_reviewer_parallel(value: str) -> bool:
    try:
        n = int(value)
    except (ValueError, TypeError):
        return False
    return AD_REVIEWER_PARALLEL_ADS_MIN <= n <= AD_REVIEWER_PARALLEL_ADS_MAX


def _validate_llm_provider(value: str) -> bool:
    """Reject an unrecognized LLM_PROVIDER so a typo falls back safely
    instead of being adopted verbatim into the stored setting."""
    return value in (PROVIDER_ANTHROPIC, PROVIDER_OPENROUTER,
                      PROVIDER_OPENAI_COMPATIBLE, PROVIDER_OLLAMA,
                      PROVIDER_TYPESAFE, PROVIDER_SYSTEMONE_COMPATIBLE,
                      PROVIDER_NONE)


def _validate_positive_int(value: str) -> bool:
    """Loose boot-time gate for size caps; reads clamp to the MIN/MAX
    constants below, so an oversized env value degrades to the clamp
    rather than being discarded for the fallback default."""
    try:
        return int(value) > 0
    except (ValueError, TypeError):
        return False


QUEUE_ORDERS = ('queued', 'oldest_first', 'newest_first')

REPROCESS_CORRECTIONS_POLICY_SETTING = 'reprocess_corrections_policy'
REPROCESS_CORRECTIONS_KEEP = 'keep'
REPROCESS_CORRECTIONS_DELETE = 'delete'
REPROCESS_CORRECTIONS_AUTO = 'auto'
REPROCESS_CORRECTIONS_POLICIES = (
    REPROCESS_CORRECTIONS_KEEP,
    REPROCESS_CORRECTIONS_DELETE,
    REPROCESS_CORRECTIONS_AUTO,
)


def resolve_reprocess_corrections_policy(db) -> str:
    """Global policy for prior episode corrections on detection reruns."""
    try:
        value = db.get_setting(REPROCESS_CORRECTIONS_POLICY_SETTING)
    except Exception:
        return REPROCESS_CORRECTIONS_KEEP
    return value if value in REPROCESS_CORRECTIONS_POLICIES else REPROCESS_CORRECTIONS_KEEP


SESSION_LIFETIME_HOURS_MIN, SESSION_LIFETIME_HOURS_MAX = 1, 8760
SESSION_REMEMBER_DAYS_MIN, SESSION_REMEMBER_DAYS_MAX = 1, 365

_LOOPBACK_HOSTS = frozenset({'localhost', '127.0.0.1', '::1'})


def valid_server_url(value) -> bool:
    """True for an https URL (http for loopback) with a host and no credentials, query, fragment or dot segments."""
    if not isinstance(value, str) or not value or any(c in value for c in '?# \t\r\n'):
        return False
    try:
        parts = urlsplit(value)
        if parts.port == 0:  # above 65535 raises ValueError below
            return False
        scheme_ok = parts.scheme == 'https' or (parts.scheme == 'http' and parts.hostname in _LOOPBACK_HOSTS)
        return (scheme_ok and bool(parts.hostname) and not parts.username
                and parts.password is None and not {'.', '..'} & set(parts.path.split('/')))
    except ValueError:
        return False


@dataclass(frozen=True)
class SettingConstraint:
    """Declared limits of one setting: kind is int, float, bool, choice, url or pattern."""
    kind: str
    min: float | None = None
    max: float | None = None
    step: float | None = None
    options: tuple[str, ...] = ()
    null_resets: bool = False  # a null payload value resets the setting
    pattern: str = ''  # pattern kind: the whole lowercase value must match
    hint: str = ''  # pattern kind: how the error message describes a valid value

    def stored_valid(self, value) -> bool:
        """True when a stored or env string satisfies the constraint."""
        if self.kind == 'bool':
            return value in ('true', 'false')
        if self.kind == 'choice':
            return value in self.options
        if self.kind == 'url':
            return valid_server_url(value)
        if self.kind == 'pattern':
            return isinstance(value, str) and re.fullmatch(self.pattern, value) is not None
        try:
            n = int(value) if self.kind == 'int' else float(value)
        except (TypeError, ValueError):
            return False
        return self.min <= n <= self.max

    def payload_issue(self, field: str, raw):
        """(value, None) for an acceptable payload value, else (None, message)."""
        if self.kind == 'bool':
            if not isinstance(raw, bool):
                return None, f'{field} must be true or false'
            return raw, None
        if self.kind == 'choice':
            if raw not in self.options:
                return None, f"{field} must be one of: {', '.join(self.options)}"
            return raw, None
        if self.kind == 'url':
            if not valid_server_url(raw):
                return None, f'{field} must use HTTPS (HTTP only for loopback), without credentials, a query or a fragment'
            return raw, None
        if self.kind == 'pattern':
            folded = raw.strip().lower() if isinstance(raw, str) else None
            if folded is None or re.fullmatch(self.pattern, folded) is None:
                return None, f'{field} must be {self.hint}'
            return folded, None
        if self.kind == 'int':
            try:
                if isinstance(raw, bool) or (isinstance(raw, float) and not raw.is_integer()):
                    raise TypeError
                n = int(raw)
            except (TypeError, ValueError, OverflowError):
                return None, f'{field} must be an integer'
            if not self.min <= n <= self.max:
                return None, f'{field} must be between {self.min} and {self.max}'
            return n, None
        message = f'{field} must be a number between {self.min:g} and {self.max:g}'
        if isinstance(raw, bool) or not isinstance(raw, (int, float)):
            return None, message
        try:
            n = float(raw)
        except OverflowError:
            return None, message
        if not math.isfinite(n) or not self.min <= n <= self.max:
            return None, message
        return n, None

    def api_fields(self) -> dict:
        """The additive limits GET /settings reports beside value and isDefault."""
        fields = {}
        if self.kind in ('int', 'float'):
            fields['min'], fields['max'] = self.min, self.max
            if self.step is not None:
                fields['step'] = self.step
        elif self.kind == 'choice':
            fields['options'] = list(self.options)
        return fields


REVIEWER_AUDIO_PADDING_MIN = 5
REVIEWER_AUDIO_PADDING_MAX = 60
REVIEWER_AUDIO_PADDING_DEFAULT = 30


# To constrain an older setting: add its key here and give its SettingSpec
# constraint=SETTING_CONSTRAINTS[key].
SETTING_CONSTRAINTS = {
    'fingerprint_enabled': SettingConstraint('bool'),
    **{key: SettingConstraint('float', min=lo, max=hi, step=step)
       for (key, (_default, lo, hi)), step in zip(
           FINGERPRINT_SETTING_RANGES.items(), (0.05, 0.05, 0.5, 1.0), strict=True)},
    'session_lifetime_hours': SettingConstraint(
        'int', SESSION_LIFETIME_HOURS_MIN, SESSION_LIFETIME_HOURS_MAX, null_resets=True),
    'session_remember_days': SettingConstraint(
        'int', SESSION_REMEMBER_DAYS_MIN, SESSION_REMEMBER_DAYS_MAX, null_resets=True),
    'queue_order': SettingConstraint('choice', options=QUEUE_ORDERS),
    'reprocess_corrections_policy': SettingConstraint('choice', options=REPROCESS_CORRECTIONS_POLICIES),
    'parakeet_cpu_workers': SettingConstraint('int', 1, 16),
    'community_snapshots_keep': SettingConstraint(
        'int', COMMUNITY_SNAPSHOTS_KEEP_MIN, COMMUNITY_SNAPSHOTS_KEEP_MAX),
    'gpu_transcribe_max_concurrent': SettingConstraint('int', 1, 8),
    'gpodder_settle_seconds': SettingConstraint('int', 0, 600),
    'gpodder_full_check_hours': SettingConstraint('int', 0, 168),
    'abs_max_episodes_to_keep': SettingConstraint('int', 0, 1000),
    'whisper_cpu_threads': SettingConstraint('int', 0, 64),
    'stream_first_chunk_seconds': SettingConstraint('int', 0, 600),
    'stream_chunk_seconds': SettingConstraint('int', *STREAM_CHUNK_SECONDS_RANGE),
    'stream_slots': SettingConstraint('int', *STREAM_SLOTS_RANGE),
    'stream_holds_per_worker': SettingConstraint('int', *STREAM_HOLDS_PER_WORKER_RANGE),
    'community_consent': SettingConstraint('choice', options=CONSENTS),
    'community_instance_id': SettingConstraint('pattern', pattern=r'[0-9a-f]{64}', hint='64 hexadecimal characters'),
    'community_server_url': SettingConstraint('url'),
    'culvert_enabled': SettingConstraint('bool'),
    'culvert_server_url': SettingConstraint('url'),
    **{key: SettingConstraint('pattern', pattern=r'[0-9a-f]{64}', hint='64 hexadecimal characters')
       for key in ('culvert_route_token', 'culvert_instance_secret', 'culvert_slug_key',
                   'culvert_pending_secret')},
    'community_sync_frequency': SettingConstraint('choice', options=SYNC_FREQUENCIES),
    'community_sync_slot': SettingConstraint('int', 0, 10079),
    'tail_retranscribe_min_seconds': SettingConstraint('float', 0.0, 7200.0),
    'tail_retranscribe_max_seconds': SettingConstraint('float', 0.0, 7200.0),
    'whisper_device': SettingConstraint('choice', options=WHISPER_DEVICE_CHOICES),
    'reviewer_audio_enabled': SettingConstraint('bool'),
    'volume_threshold_db': SettingConstraint('float', 0.5, 24.0),
    'transition_threshold_db': SettingConstraint('float', 0.5, 24.0),
    'ad_detection_max_failed_window_ratio': SettingConstraint('float', 0.0, 1.0),
    'reviewer_calibration_on_change': SettingConstraint('bool'),
    'reviewer_audio_padding_seconds': SettingConstraint(
        'int', REVIEWER_AUDIO_PADDING_MIN, REVIEWER_AUDIO_PADDING_MAX),
}


def _validate_session_lifetime_hours(value: str) -> bool:
    return SETTING_CONSTRAINTS['session_lifetime_hours'].stored_valid(value)


def _validate_session_remember_days(value: str) -> bool:
    return SETTING_CONSTRAINTS['session_remember_days'].stored_valid(value)


def _validate_non_negative_int(value: str) -> bool:
    """Manual rate-limit gate: 0 means off, positive is a cap."""
    try:
        return int(value) >= 0
    except (ValueError, TypeError):
        return False


def validate_day_reset_timezone(value: str) -> bool:
    """IANA zone for a daily request cap's reset; UTC always passes, even without tzdata."""
    return value == 'UTC' or is_valid_timezone(value)


# Size-cap bounds (issue #491). Single owner shared by get_env_backed_int,
# the settings API validation, and the runtime consumers.
MAX_ARTWORK_BYTES_MIN = 64 * 1024
MAX_ARTWORK_BYTES_MAX = 50 * 1024 * 1024
MAX_RSS_BYTES_MIN = 1024 * 1024
MAX_AUDIO_DOWNLOAD_MB_MIN = 1
LOCAL_UPLOAD_MAX_MB_MIN = 1
LOCAL_UPLOAD_MAX_MB_MAX = 4096
LOCAL_UPLOAD_MAX_MB_DEFAULT = 1024
# Advisory threshold only; the download cap is the disk-fill guard, so
# values past 10 GB log a warning but are honored (no hard ceiling; a
# clamp would regress deployments that deliberately run above it).
MAX_AUDIO_DOWNLOAD_MB_ADVISORY = 10240


def _db_setting(key: str):
    """Settings point read for env-backed resolution; the late import dodges
    the database/api import cycle (processing_timeouts pattern)."""
    try:
        from database import Database
        return Database().get_setting(key)
    except Exception as e:
        # Warning, not debug: a failed read here silently reverts a
        # UI-customized value to its env/default for this call.
        _tunable_logger.warning("Could not read setting %s from DB, using env/default: %s", key, e)
        return None


def _db_customized_setting(key: str):
    """A value an operator saved; None for a missing row or one still at its seeded default."""
    try:
        from database import Database
        return Database().get_customized_setting(key)
    except Exception as e:
        _tunable_logger.warning("Could not read setting %s from DB, using env/default: %s", key, e)
        return None


def log_download_query_enabled() -> bool:
    """Whether download logs may include URL query strings. Off by default."""
    raw = _db_setting('log_download_query')
    if raw is None or str(raw).strip() == '':
        raw = resolve_env_backed_default('log_download_query')
    return coerce_bool_setting(raw)


def reviewer_audio_enabled(settings: dict = None) -> bool:
    """Whether the reviewer may attach audio clips; off unless an operator or env turned it on."""
    return coerce_bool_setting(_stored_or_env('reviewer_audio_enabled', settings))


def reviewer_audio_padding_seconds(settings: dict = None) -> int:
    """Seconds of padding either side of a reviewed span in its audio clip."""
    return get_env_backed_int('reviewer_audio_padding_seconds', settings=settings)


def _customized_value(key: str, settings: dict = None):
    """Value an operator saved, or None; a seeded default row defers to the env var, which seeded it at boot."""
    if settings is None:
        return _db_customized_setting(key)
    entry = settings.get(key)
    if isinstance(entry, dict):
        return None if entry.get('is_default') else entry.get('value')
    if getattr(entry, 'is_default', False):
        return None
    return getattr(entry, 'value', entry)


def _stored_or_env(key: str, settings: dict = None):
    """A saved value wins, then the validated env var, then the registry fallback."""
    raw = _customized_value(key, settings)
    if raw is None or str(raw).strip() == '':
        raw = resolve_env_backed_default(key)
    return raw


def get_env_backed_str(key: str, *, settings: dict = None) -> str:
    """Resolve an env-backed string setting: saved value > env var > fallback."""
    return str(_stored_or_env(key, settings)).strip()


def get_env_backed_int(key: str, *, floor: int = None, ceiling: int = None,
                       settings: dict = None) -> int:
    """Resolve an env-backed integer setting: saved value > env var > fallback.

    The single read path for the ENV_BACKED_SETTINGS integer keys: a Settings UI value wins, the env var seeds the
    default at boot, malformed stored values fall back to the validated registry default, and the result is
    clamped to the key's SETTING_CONSTRAINTS bounds, else [floor, ceiling]. settings is an optional pre-loaded
    dict from db.get_all_settings().
    """
    raw = _stored_or_env(key, settings)
    try:
        n = int(raw)
    except (TypeError, ValueError):
        n = int(resolve_env_backed_default(key))
    constraint = SETTING_CONSTRAINTS.get(key)
    if constraint is not None and constraint.kind == 'int':
        floor, ceiling = constraint.min, constraint.max
    if ceiling is not None:
        n = min(ceiling, n)
    if floor is not None:
        n = max(floor, n)
    return n


# Registry of settings whose default is an environment variable.
#
# Each tuple: (db_key, env_var, fallback_default, optional_validator)
#
# Behavior in src/database/schema/__init__.py _run_env_backed_settings_migration:
# - Every boot: rows with is_default=1 re-sync to the current env_var value; is_default=0 rows (customized via
#   UI) are never touched.
# - One-shot corrective migration on the first 2.5.23 boot: a row with is_default=1 but value != env_var was
#   customized without the flag, so is_default flips to 0 and the existing value is kept (never overwritten).
# - validator runs on the env_var value at boot; on failure the env_var is ignored and fallback_default is used.
ENV_BACKED_SETTINGS = (
    ('llm_provider', 'LLM_PROVIDER', 'anthropic', _validate_llm_provider),
    ('audio_bitrate', 'AUDIO_BITRATE', DEFAULT_AUDIO_BITRATE, _validate_audio_bitrate),
    (
        'audio_encoder_compression_level',
        'AUDIO_ENCODER_COMPRESSION_LEVEL',
        DEFAULT_AUDIO_ENCODER_COMPRESSION_LEVEL,
        _validate_audio_encoder_compression_level,
    ),
    ('skip_flac_compression', 'SKIP_FLAC_COMPRESSION', 'false', _validate_bool_string),
    ('whisper_device', 'WHISPER_DEVICE', WHISPER_DEVICE_DEFAULT, lambda value: normalize_whisper_device(value) is not None),
    ('gpu_transcribe_max_concurrent', 'GPU_TRANSCRIBE_MAX_CONCURRENT', '1',
     lambda value: SETTING_CONSTRAINTS['gpu_transcribe_max_concurrent'].stored_valid(value)),
    ('whisper_cpu_threads', 'WHISPER_CPU_THREADS', '0',
     lambda value: SETTING_CONSTRAINTS['whisper_cpu_threads'].stored_valid(value)),
    ('transcribe_raw_api_chunks', 'MINUSPOD_RAW_API_CHUNKS', 'false', _validate_bool_string),
    (
        'ad_detection_parallel_windows',
        'AD_DETECTION_PARALLEL_WINDOWS',
        str(AD_DETECTION_PARALLEL_WINDOWS_DEFAULT),
        _validate_parallel_windows,
    ),
    (
        'ad_detection_max_failed_window_ratio',
        'AD_DETECTION_MAX_FAILED_WINDOW_RATIO',
        AD_DETECTION_MAX_FAILED_WINDOW_RATIO_DEFAULT,
        _validate_failed_window_ratio,
    ),
    (
        'ad_reviewer_parallel_ads',
        'AD_REVIEWER_PARALLEL_ADS',
        str(AD_REVIEWER_PARALLEL_ADS_DEFAULT),
        _validate_reviewer_parallel,
    ),
    # Size caps (issue #491): previously env-only knobs. Units
    # match the historical env vars (bytes for artwork/RSS, MB for audio
    # download) so existing deployments keep working unchanged.
    ('session_lifetime_hours', 'SESSION_LIFETIME_HOURS', '24', _validate_session_lifetime_hours),
    ('session_remember_days', 'SESSION_REMEMBER_DAYS', '30', _validate_session_remember_days),
    ('max_artwork_bytes', 'MINUSPOD_MAX_ARTWORK_BYTES', str(25 * 1024 * 1024), _validate_positive_int),
    ('max_rss_bytes', 'MINUSPOD_MAX_RSS_BYTES', str(200 * 1024 * 1024), _validate_positive_int),
    ('max_audio_download_mb', 'MAX_AUDIO_DOWNLOAD_MB', '500', _validate_positive_int),
    # Deploy-posture booleans: env seeds the initial state so a fresh
    # deploy is fully configurable from compose; the UI wins after the
    # first edit like every other env-backed setting.
    ('auto_process_enabled', 'AUTO_PROCESS_ENABLED', 'true', _validate_bool_string),
    # On for a new install; the schema step pins an existing install's value before this default applies.
    ('feed_auth_enabled', 'FEED_AUTH_ENABLED', 'true', _validate_bool_string),
    ('stream_jit_enabled', 'STREAM_JIT_ENABLED', 'false', _validate_bool_string),
    ('stream_followup_enabled', 'STREAM_FOLLOWUP_ENABLED', 'true', _validate_bool_string),
    ('stream_bitrate', 'STREAM_BITRATE', STREAM_BITRATE_DEFAULT, _validate_stream_bitrate),
    ('stream_chunk_seconds', 'STREAM_CHUNK_SECONDS', str(STREAM_CHUNK_SECONDS_DEFAULT),
     lambda value: SETTING_CONSTRAINTS['stream_chunk_seconds'].stored_valid(value)),
    ('stream_first_chunk_seconds', 'STREAM_FIRST_CHUNK_SECONDS', '30',
     lambda value: SETTING_CONSTRAINTS['stream_first_chunk_seconds'].stored_valid(value)),
    ('stream_slots', 'STREAM_SLOTS', str(STREAM_SLOTS_DEFAULT),
     lambda value: SETTING_CONSTRAINTS['stream_slots'].stored_valid(value)),
    ('stream_holds_per_worker', 'STREAM_HOLDS_PER_WORKER', str(STREAM_HOLDS_PER_WORKER_DEFAULT),
     lambda value: SETTING_CONSTRAINTS['stream_holds_per_worker'].stored_valid(value)),
    ('artwork_watermark_enabled', 'ARTWORK_WATERMARK_ENABLED', 'false', _validate_bool_string),
    # Off unless the Mac app's server.env turns it on; sends listener IPs to an outside lookup service.
    ('download_geo_lookup_enabled', 'DOWNLOAD_GEO_LOOKUP_ENABLED', 'false', _validate_bool_string),
    ('allow_public_processing', 'MINUSPOD_ALLOW_PUBLIC_PROCESSING', 'true', _validate_bool_string),
    ('artwork_badge_position', 'ARTWORK_BADGE_POSITION', 'bottom-right', _validate_badge_position),
    # Gates the reviewer calibration self-test auto-run on review_model change.
    ('reviewer_calibration_on_change', 'REVIEWER_CALIBRATION_ON_CHANGE', 'true', _validate_bool_string),
    # Off by default: on, the reviewer sends audio clips of candidate ads to the LLM provider.
    ('reviewer_audio_enabled', 'REVIEWER_AUDIO_ENABLED', 'false', _validate_bool_string),
    ('reviewer_audio_padding_seconds', 'REVIEWER_AUDIO_PADDING_SECONDS',
     str(REVIEWER_AUDIO_PADDING_DEFAULT),
     lambda value: SETTING_CONSTRAINTS['reviewer_audio_padding_seconds'].stored_valid(value)),
    # Automatic response to a low-ad-yield pipeline run; per-feed overridable.
    ('low_ad_yield_action', 'LOW_AD_YIELD_ACTION', LOW_AD_YIELD_ACTION_NOTHING,
     _validate_low_ad_yield_action),
    # Two strings because hosts disagree: see user_agent.py.
    ('download_user_agent', 'DOWNLOAD_USER_AGENT', BROWSER_USER_AGENT,
     validate_user_agent),
    ('feed_user_agent', 'FEED_USER_AGENT', APP_USER_AGENT, validate_user_agent),
    # Off by default: an enclosure query string regularly carries a signed CDN
    # token or a per-listener tracking id, and logs outlive both.
    ('log_download_query', 'LOG_DOWNLOAD_QUERY', 'false', _validate_bool_string),
    # Episode run logs (#660): retention 0 turns the subsystem off.
    ('episode_log_retention_days', 'EPISODE_LOG_RETENTION_DAYS',
     str(EPISODE_LOG_RETENTION_DAYS_DEFAULT), _validate_episode_log_retention_days),
    ('episode_log_level', 'EPISODE_LOG_LEVEL', EPISODE_LOG_LEVEL_DEBUG,
     _validate_episode_log_level),
    # Manual per-provider request-rate limits (issue #747). 0 = unlimited
    # (off by default). Counted per provider account (primary/secondary) so
    # MinusPod self-throttles under a low-tier provider's hard limits.
    ('provider_requests_per_min', 'PROVIDER_REQUESTS_PER_MIN', '0',
     _validate_non_negative_int),
    ('provider_requests_per_day', 'PROVIDER_REQUESTS_PER_DAY', '0',
     _validate_non_negative_int),
    ('secondary_provider_requests_per_min', 'SECONDARY_PROVIDER_REQUESTS_PER_MIN',
     '0', _validate_non_negative_int),
    ('secondary_provider_requests_per_day', 'SECONDARY_PROVIDER_REQUESTS_PER_DAY',
     '0', _validate_non_negative_int),
    ('provider_requests_per_day_reset_timezone',
     'PROVIDER_REQUESTS_PER_DAY_RESET_TIMEZONE', 'UTC', validate_day_reset_timezone),
    ('secondary_provider_requests_per_day_reset_timezone',
     'SECONDARY_PROVIDER_REQUESTS_PER_DAY_RESET_TIMEZONE', 'UTC',
     validate_day_reset_timezone),
    ('provider_tokens_per_min', 'PROVIDER_TOKENS_PER_MIN', '0',
     _validate_non_negative_int),
    ('secondary_provider_tokens_per_min', 'SECONDARY_PROVIDER_TOKENS_PER_MIN',
     '0', _validate_non_negative_int),
)


_warned_invalid_env: set = set()


def env_backed_value_set(key: str) -> bool:
    """True when the registered key's env var is set to a valid value, so the env and not the fallback decides."""
    for db_key, env_var, _fallback, validator in ENV_BACKED_SETTINGS:
        if db_key == key:
            raw = os.environ.get(env_var)
            return raw is not None and (validator is None or bool(validator(raw)))
    return False


def resolve_env_backed_default(key: str) -> str | None:
    """Return the validated env_var value for a registered key, or its
    fallback default. Returns None if the key is not in ENV_BACKED_SETTINGS.
    """
    for db_key, env_var, fallback, validator in ENV_BACKED_SETTINGS:
        if db_key != key:
            continue
        raw = os.environ.get(env_var)
        if raw is None:
            return fallback
        if validator is not None and not validator(raw):
            if (env_var, raw) not in _warned_invalid_env:
                _warned_invalid_env.add((env_var, raw))
                _tunable_logger.warning("%s=%r is not valid; using %s", env_var, raw, fallback)
            return fallback
        return raw
    return None
