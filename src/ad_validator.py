"""Post-detection validation for ad markers."""
import math
import re
import logging
from functools import lru_cache
from itertools import pairwise
from typing import ClassVar
from dataclasses import dataclass, field
from enum import Enum

from config import (
    RECUT_PRESERVED_HOLD_REASONS,
    CUE_MATCH_STAGE, DESCRIPTION_CHAPTER_STAGE,
    MIN_AD_DURATION, MIN_SPLIT_FRAGMENT_SECONDS, SHORT_AD_WARN, LONG_AD_WARN, MAX_AD_DURATION,
    MAX_AD_DURATION_CONFIRMED, LOW_CONFIDENCE,
    REJECT_CONFIDENCE, HIGH_CONFIDENCE_OVERRIDE, PRE_ROLL, MID_ROLL_1,
    POST_ROLL, MAX_AD_PERCENTAGE, MAX_ADS_PER_5MIN,
    MERGE_GAP_THRESHOLD, MAX_SILENT_GAP,
    SILENT_REMAINDER_MIN_COVERAGE,
    HOLD_REASON_MAX_DURATION, HOLD_REASON_NO_CUE,
    HOLD_REASON_NO_SPLICE, VETO_MIN_CUT_SECONDS, SPLICE_VETO_IDENTICAL_MIN_COVERAGE,
    HOLD_REASON_UNCORROBORATED_TAIL,
    HOLD_REASON_DIFFERENTIAL_UNCORROBORATED,
    HOLD_REASON_TRANSCRIPT_DIFFERENTIAL,
    HOLD_REASON_ESTIMATED_PATTERN, HOLD_REASON_CONFIRM_AUDIO_CHANGED,
    SPLICE_CORROBORATION_WINDOW_SECONDS,
    CORRECTION_MATCH_MIN_COVERAGE,
    is_cue_backed, is_template_cue, AUDIO_CUE_ROLE_NON_AD,
    CUE_ONLY_SAFETY_HOLD_NEW, CUE_ONLY_SAFETY_AUTO_CUT,
    CUE_ONLY_AUTOCUT_CONFIDENCE,
    HOLD_REASON_CUE_TEMPLATE_UNPROVEN, HOLD_REASON_CUE_LOW_CONFIDENCE,
    HOLD_REASON_LARGE_VAD_GAP, HOLD_REASON_NO_TRANSCRIPT_EVIDENCE, HOLD_REASON_TRANSCRIPT_LOOP,
    EVIDENCE_GATE_DAI_CORE_MIN_COVERAGE, measured_evidence, repair_segment_category,
    MAX_ADJACENT_AUTO_EXTENSION_SECONDS, MERGE_GAP_SECONDS, is_pending_review,
    REVIEWER_REJECT_PRESERVED_FLAG, is_keep_like, OVER_LENGTH_ACCEPT_CONFIDENCE,
)
from transcript_differential import spans_overlapping
from utils.markers import (
    carve_fragment,
    ensure_hold_id,
    clip_dai_core_spans,
    clip_merge_spans,
    COVERAGE_GAP_TOLERANCE,
    covering_confirm,
    confirm_audio_changed,
    false_positive_barriers,
    false_positive_dismisses,
    fresh_confirms,
    other_added_spans,
    user_confirms,
    EDGE_TOLERANCE,
    dai_core_bounds,
    dai_core_spans,
    drop_stale_reviewer_locks,
    find_marker_in_list,
    finite_number,
    inherit_edge,
    timed_span,
    invalidate_tail_provenance,
    invalidate_quote_alignment,
    invalidate_word_timed_edges,
    carry_transcript_span,
    mark_distinct_merge,
    measured_member_spans,
    HAS_UNPLACED_PATTERN_MEMBER,
    PATTERN_EDGE_UNPLACED,
    PATTERN_OPEN_EDGE,
    merge_runs,
    covered_seconds,
    NO_AUDIO_CORROBORATION,
    note_fold,
    overlaps_any_span,
    precise_edge,
    recorded_member_spans,
    SPEECH_SLOP_S,
    locked_gap_bridgeable,
    reviewer_edge_locked,
    reviewer_reject_stands,
    SILENT_ABSORBED_SPANS,
    learning_bounds,
    stored_hold_reason,
    subtract_spans,
    union_cover,
)
from differential_fetcher import differential_region_overlapping, identical_coverage
from brand_matchers import brand_match_candidates
from text_pattern_matcher import AD_TRANSITION_PHRASES, bounded_segment_texts, cached_segment_words
from transcriber.segments import LOOP_MIN_COVERAGE, drop_loop_cues, find_loop_runs, loop_coverage, loop_cues
from sponsor_context import (BARE_LINK_RE, BRAND_LINK_RE, COMMERCIAL_CONTEXT_RE, CTA_LINK_RE,
                             SPONSOR_FRAMING_RE, SPONSOR_IS_SPONSOR_RE, SPONSOR_MIN_MENTIONS,
                             SPONSOR_THANKS_RE, VANITY_LINK_RE, description_sponsor_re,
                             framed_sponsor_names, framed_with_link_or_offer,
                             local_commercial_context, names_vanity_link, registry_sponsor)
from sponsor_normalize import SPONSOR_SUBSTRING_PATTERNS
from sponsor_service import SponsorService
from utils.constants import (AUDIO_ECHO_RE, is_brand_token, is_non_brand_name,
                             mentions_advertising, squash_brand)
from utils.short_asks import floor_for
from utils.text import extract_text_from_segments, word_boundary_re
from utils.time import overlap_ratio
from ad_detector.boundaries import effective_resolved_action, pattern_match_category_differs
from ad_detector.cue_boundary_snap import show_cue_overlapping, snap_min_confidence, snap_split_edge
from audio_analysis.base import AudioSegmentSignal

CUE_MATCH_MIN_DURATION = 0.2  # seconds; sanity floor for cue_match markers
TRAILING_AD_MAX_GAP = 30.0  # seconds; a last ad ending this close to the file end runs to it
LEADING_AD_MAX_GAP = 5.0  # seconds; a first ad starting this close to the file start runs from it

logger = logging.getLogger(__name__)

_SPONSOR_SEPARATOR_RE = re.compile(r'[,;/:]|\band\b', re.IGNORECASE)
# A reason-derived "sponsor" headed by one of these is the audience, not an advertiser.
_AUDIENCE_WORDS = frozenset({'patrons', 'patron', 'listeners', 'listener', 'members',
                             'supporters', 'viewers', 'subscribers', 'you'})
_AUDIENCE_PHRASES = frozenset({'the show', 'our sponsors'})

# A held remainder is a new pending span: the hold's approval stamps and
# correction bookkeeping describe the released part, not it.
_REMAINDER_DROPPED_KEYS = (
    '_confirmed_correction', '_has_confirmed_correction_candidate',
    '_matches_false_positive_correction', '_saved_was_cut', 'pass2_corroborated',
    'pass2_corroborated_span', 'pass2_hold_review', 'pass2_reviewed_release',
    'pass2_released_spans', 'reviewer_saw_no_text',
)


@lru_cache(maxsize=512)
def _sponsor_name_re(sponsor: str) -> re.Pattern | None:
    """Whole-word matcher for one sponsor name, built once per name."""
    return word_boundary_re((sponsor,))


_SPACE_AROUND_PUNCT_RE = re.compile(r'\s*([^\w\s])\s*')


def _squash_spacing(text: str) -> str:
    """Lowercase `text`, collapse whitespace runs and drop whitespace beside punctuation."""
    text = _SPACE_AROUND_PUNCT_RE.sub(r'\1', text.lower())
    return ' '.join(text.split())


def user_trimmed_keep_ranges(corrections: list[dict]) -> list[dict]:
    """Return saved trim exclusions after newer approvals and other ads' added seconds take precedence."""
    protected = []
    newer_approvals = []
    for correction in corrections:
        # Pass-2 auto-approvals carry no user authority over excluded audio.
        if correction.get('auto_filed'):
            continue
        start = finite_number(correction.get('start'))
        end = finite_number(correction.get('end'))
        span = correction.get('confirmed_span')
        approved_start = finite_number(span.get('start')) if isinstance(span, dict) else None
        approved_end = finite_number(span.get('end')) if isinstance(span, dict) else None
        if start is None or end is None or end <= start:
            continue
        if approved_start is not None and approved_end is not None and approved_end > approved_start:
            for lo, hi in ((start, min(end, approved_start)),
                           (max(start, approved_end), end)):
                pieces = subtract_spans([(lo, hi)] if hi > lo else [],
                                        [*newer_approvals, *other_added_spans(correction, corrections)])
                protected.extend((a, b) for a, b in pieces)
            newer_approvals.append((approved_start, approved_end))
        else:
            newer_approvals.append((start, end))
    return [{'start': lo, 'end': hi} for lo, hi in merge_runs(protected)]


def hold_flag(reason: str) -> str:
    return f"INFO: Held for review ({reason})"


def _apply_hold(ad: dict, reason: str) -> str:
    """Set held_for_review state on the ad and return its hold flag text."""
    ad['held_for_review'] = True
    ad['hold_reason'] = reason
    ensure_hold_id(ad)
    return hold_flag(reason)


def hold_marker(ad: dict, reason: str) -> None:
    """Hold a marker for review with its flag and REVIEW decision."""
    validation = ad.setdefault('validation', {})
    validation.setdefault('flags', []).append(_apply_hold(ad, reason))
    validation['decision'] = Decision.REVIEW.value


def _audio_changed_hold(start: float, end: float) -> dict:
    """A held marker for confirmed audio saved against an earlier download."""
    flags: list[str] = []
    marker = {'start': start, 'end': end, 'detection_stage': 'manual', 'confidence': 1.0,
              'reason': 'User-confirmed ad from an earlier download; audio has changed',
              'was_cut': False, '_skip_pattern_learning': True,
              'validation': {'decision': Decision.REVIEW.value, 'adjusted_confidence': 1.0,
                             'flags': flags}}
    flags.append(_apply_hold(marker, HOLD_REASON_CONFIRM_AUDIO_CHANGED))
    return marker


def restore_uncovered_confirmed_spans(ads_to_remove, all_ads, confirmed, false_positives,
                                      trim_ranges, episode_duration,
                                      exclude_start_seconds=0.0):
    """Cut user-confirmed audio that no surviving marker covers."""
    claimed = [(ad['start'], ad['end']) for ad in ads_to_remove]
    fp_spans = [(fp['start'], fp['end']) for fp in false_positives or []]
    barriers = ([(r['start'], r['end']) for r in trim_ranges or []]
                + [(b['start'], b['end']) for b in false_positive_barriers(false_positives)]
                + [(m['start'], m['end']) for m in all_ads
                   if is_keep_like(m.get('action_applied'))])
    restored = []
    marker_count = len(all_ads)
    # Restoring is a user-authority action; pass-2 auto-approvals do not qualify.
    for corr in user_confirms(confirmed):
        if corr.get('correction_type') != 'confirm':
            continue
        span = corr.get('confirmed_span') or corr
        span_start = max(0.0, span['start'])
        span_end = (min(span['end'], episode_duration)
                    if episode_duration > 0 else span['end'])
        if span_end <= span_start:
            continue
        if any(overlap_ratio(start, end, span_start, span_end) >= CORRECTION_MATCH_MIN_COVERAGE
               for start, end in fp_spans):
            continue
        saved_duration = finite_number(corr.get('audio_duration'))
        audio_changed = confirm_audio_changed(corr, episode_duration)
        for lo, hi in subtract_spans([(span_start, span_end)], claimed + barriers):
            # The per-feed opening exclusion clips a saved confirm.
            lo = max(lo, exclude_start_seconds)
            if hi - lo < MERGE_GAP_SECONDS:
                continue
            if audio_changed:
                if find_marker_in_list(all_ads, lo, hi) is None:
                    all_ads.append(_audio_changed_hold(lo, hi))
                    logger.info(f"Held confirmed span {lo:.1f}s-{hi:.1f}s: saved against a "
                                f"{saved_duration:.1f}s download, audio is now {episode_duration:.1f}s")
                continue
            validation = {
                'decision': Decision.ACCEPT.value, 'adjusted_confidence': 1.0,
                'user_confirmed': True, 'confirmed_span': {'start': lo, 'end': hi},
                'flags': ['INFO: Restored user-confirmed span'],
            }
            marker = find_marker_in_list(all_ads, lo, hi)
            if marker is not None:
                prior = (marker.get('validation') or {}).get('decision')
                if prior:
                    validation['flags'].append(f"INFO: Restored over prior {prior}")
                marker.pop('held_for_review', None)
                marker.pop('hold_reason', None)
                if (marker['start'], marker['end']) != (lo, hi):
                    invalidate_tail_provenance(marker, hi)
                    marker.update(start=lo, end=hi)
                    invalidate_quote_alignment(marker)
                    invalidate_word_timed_edges(marker)
                # Stale wider evidence must not let a later clamp re-expand it.
                clip_merge_spans(marker, lo, hi)
            else:
                marker = {'start': lo, 'end': hi, 'detection_stage': 'manual',
                          'confidence': 1.0,
                          'reason': 'User-confirmed ad restored (no surviving detection)'}
                all_ads.append(marker)
            marker.update(was_cut=True, _skip_pattern_learning=True, validation=validation)
            restored.append(marker)
            claimed.append((lo, hi))
            overlapping = [m for m in all_ads if is_pending_review(m)
                           and m['start'] < hi and m['end'] > lo]
            # Approving a wider held marker must not re-confirm the restored audio.
            carved = []
            for held in overlapping:
                if lo <= held['start'] and held['end'] <= hi:
                    logger.info(
                        f"Restored confirmed span {lo:.1f}s-{hi:.1f}s consumed held marker "
                        f"{held['start']:.1f}s-{held['end']:.1f}s "
                        f"(hold_reason={held.get('hold_reason')})")
                carved.extend(carve_fragment(held, a, b) for a, b in
                              subtract_spans([(held['start'], held['end'])], [(lo, hi)])
                              if b - a >= MERGE_GAP_SECONDS)
            if overlapping:
                dropped = {id(m) for m in overlapping}
                all_ads[:] = [m for m in all_ads if id(m) not in dropped] + carved
            logger.info(
                f"Restored confirmed span {lo:.1f}s-{hi:.1f}s (no surviving candidate)")
    if len(all_ads) != marker_count or restored:
        all_ads.sort(key=lambda ad: ad['start'])
    if not restored:
        return ads_to_remove
    return sorted(ads_to_remove + restored, key=lambda ad: ad['start'])


def _vad_gap_adjacency_extension_seconds(ad: dict) -> float:
    """Return an ad's accumulated adjacency-only VAD extension."""
    value = ad.get('vad_gap_adjacency_extension_seconds', 0.0)
    return float(value) if isinstance(value, (int, float)) else 0.0


def _adopt_later_marker_end(target: dict, source: dict) -> None:
    """Extend a merged marker and carry provenance only from its new edge."""
    if source['end'] <= target['end']:
        return
    invalidate_tail_provenance(target, source['end'])
    inherit_edge(target, source, 'end')
    target.pop('vad_gap_original_end', None)
    invalidate_quote_alignment(target)
    invalidate_word_timed_edges(target)
    if source.get('end_extended_by_content'):
        target['end_extended_by_content'] = True
    if source.get('tail_splice_snap') is not None:
        snap = source['tail_splice_snap']
        target['tail_splice_snap'] = dict(snap) if isinstance(snap, dict) else snap
    drop_stale_reviewer_locks(target)


# Ends the INFO flag on a too-short one-edge pattern match; the reviewer drops it once the edge is placed.
ONE_EDGE_SHORT_TAIL = ', one edge unplaced'

# Ends the INFO flag on a short measured piece of a longer split detection.
SPLIT_FRAGMENT_SHORT_TAIL = ', part of a longer split detection'


class Decision(Enum):
    ACCEPT = "ACCEPT"
    REVIEW = "REVIEW"
    REJECT = "REJECT"


@dataclass
class ValidationResult:
    """Results from ad validation."""
    ads: list[dict]
    accepted: int = 0
    reviewed: int = 0
    rejected: int = 0
    warnings: list[str] = field(default_factory=list)
    corrections: list[str] = field(default_factory=list)


def _clip_reviewer_proposal(piece: dict) -> None:
    """Drop an inherited reviewer trim that misses the piece, else clamp it into the piece."""
    p_start = piece.get('reviewer_proposed_start')
    p_end = piece.get('reviewer_proposed_end')
    if p_start is None and p_end is None:
        return
    if (p_start is None or p_end is None
            or p_end <= piece['start'] or p_start >= piece['end']):
        piece.pop('reviewer_proposed_start', None)
        piece.pop('reviewer_proposed_end', None)
        return
    piece['reviewer_proposed_start'] = max(p_start, piece['start'])
    piece['reviewer_proposed_end'] = min(p_end, piece['end'])


class AdValidator:
    """Validates and corrects ad detection results after Claude detection, before audio processing.

    Catches errors (invalid boundaries, suspicious durations), flags low-confidence detections for review,
    auto-corrects common issues (merge close ads, clamp boundaries) and verifies ads against the transcript.
    """

    # Thresholds imported from config.py: MIN_AD_DURATION, SHORT_AD_WARN, LONG_AD_WARN, MAX_AD_DURATION,
    # MAX_AD_DURATION_CONFIRMED, LOW_CONFIDENCE, REJECT_CONFIDENCE, HIGH_CONFIDENCE_OVERRIDE, PRE_ROLL,
    # MID_ROLL_*, POST_ROLL, MAX_AD_PERCENTAGE, MAX_ADS_PER_5MIN, MERGE_GAP_THRESHOLD

    # Sponsor patterns for verification
    SPONSOR_PATTERNS = SPONSOR_SUBSTRING_PATTERNS

    AD_SIGNAL_PATTERNS = re.compile(
        r'promo\s*code|use\s+code\s+\w+|\.com\/\w+|'
        r'percent\s+off|free\s+(trial|shipping)|'
        r'link\s+in\s+(the\s+)?(show\s+)?notes|'
        r'sponsored\s+by|brought\s+to\s+you|'
        r'check\s+(them\s+)?out\s+at|visit\s+\w+\.com|'
        r'download\s+(the\s+)?app|sign\s+up\s+(today|now)',
        re.IGNORECASE
    )

    # Sources that are evidence from the span itself, unlike the model's reason.
    SPAN_CONFIRMATION_SOURCES = frozenset({'transcript', 'registry'})
    # LLM-detected stages whose cut needs ad language in its own transcript (#807).
    EVIDENCE_GATE_STAGES = frozenset({'claude', 'verification'})
    # Patterns any one of which in the span transcript is ad language.
    TRANSCRIPT_EVIDENCE_RES = (COMMERCIAL_CONTEXT_RE, SPONSOR_FRAMING_RE, SPONSOR_THANKS_RE,
                               SPONSOR_IS_SPONSOR_RE, BRAND_LINK_RE, BARE_LINK_RE, CTA_LINK_RE,
                               VANITY_LINK_RE)
    # "thanks to" is chat as often as a credit; the framing patterns above already cover the others.
    EVIDENCE_TRANSITION_PHRASES = tuple(
        p for p in AD_TRANSITION_PHRASES
        if p != 'thanks to' and 'brought to you by' not in p and 'sponsored by' not in p)
    # Transcript-detected stages whose long cuts need audio evidence.
    VETO_STAGES = ('claude', 'text_pattern')
    # Evidence-only stages: (hold reason, still uncorroborated). The merge clears a released region's
    # flag, and a released transcript gap takes the releasing stage, so one still on it holds.
    NEVER_SOLO_CUT_STAGES: ClassVar[dict] = {
        'dai_differential': (
            HOLD_REASON_DIFFERENTIAL_UNCORROBORATED,
            lambda ad: ad.get('differential_uncorroborated')
            and not ad.get('transcript_corroborated')),
        'transcript_differential': (HOLD_REASON_TRANSCRIPT_DIFFERENTIAL, lambda ad: True),
    }

    # Vague phrases that state uncertainty; a named brand does not excuse them.
    HEDGED_REASONS: ClassVar[tuple[str, ...]] = ('possible ad', 'likely ad')

    VAGUE_REASONS: ClassVar[list[str]] = [
        'advertisement', 'ad detected', 'sponsor', 'promotional content',
        *HEDGED_REASONS, 'advertisement segment'
    ]

    # Patterns that indicate Claude determined this is NOT an ad. The second branch only matches
    # "(show|episode|regular|actual) content" after assertion verbs (is, appears to be, etc.) or at
    # start-of-string, avoiding false positives like "transition from show content". The "no"/"not"
    # branches start at a word boundary: without it "Casino ad" matches "no ad" / "no sponsor".
    NOT_AD_PATTERNS = re.compile(
        r'\bnot\s+an?\s+(ad|advertisement|sponsor|promo|commercial)|'
        r'(?:^|(?:is|appears\s+to\s+be|seems\s+like|contains)\s+)(episode|show|regular|actual)\s+content|'
        r'this\s+is\s+(not|n\'t)\s+|'
        r'does\s+not\s+appear\s+to\s+be|'
        r'\bno\s+(ad|advertisement|sponsor)|'
        # The model also denies ad content in prose: "no promotional copy is
        # present in the transcript for this gap". A content noun is required
        # so a real read described as having "no promotional code" survives.
        r'\bno\s+promotional\s+(?:copy|content|language|material|pitch)|'
        r'false\s+positive',
        re.IGNORECASE
    )

    # Audio corroboration (ad-splice-detection Layer 1): stored-analysis
    # signals within this window of a marker edge corroborate the marker.
    CORROBORATION_WINDOW_S = 5.0
    CORROBORATION_MIN_VOLUME_STEP_DB = 12.0
    TAIL_EOF_WINDOW_S = 5.0  # marker end this close to EOF counts as tail
    LOOP_TOUCH_S = 5.0  # a loop this close to ad language is the same read

    def __init__(self, episode_duration: float, segments: list[dict] = None,
                 episode_description: str = None,
                 false_positive_corrections: list[dict] = None,
                 confirmed_corrections: list[dict] = None,
                 min_cut_confidence: float = 0.80,
                 positional_prior=None,
                 max_ad_duration_override: float = None,
                 cue_gate_enabled: bool = False,
                 cue_only_safety: str = None,
                 cue_unproven_template_ids: set = None,
                 splice_veto_enabled: bool = True,
                 veto_min_cut_seconds: float = VETO_MIN_CUT_SECONDS,
                 differential_corr_max: float = 0.60,
                 sponsor_service=None,
                 max_ad_duration: float = MAX_AD_DURATION,
                 max_ad_duration_confirmed: float = MAX_AD_DURATION_CONFIRMED,
                 podcast_name: str = None,
                 transcript_spans: list[dict] = None,
                 loop_runs: list[tuple[float, float, int]] = None,
                 kept_spans: list[dict] = None,
                 cue_snap_settings: dict | None = None,
                 opening_excluded: bool = False,
                 hold_for_review: bool = True):
        """Initialize validator.

        episode_duration is in seconds; segments are transcript dicts with start/end/text. false_positive_corrections /
        confirmed_corrections are start/end dicts for user-marked false positives (auto-reject) and confirmed ads
        (auto-accept). min_cut_confidence is the user's slider value. positional_prior is an optional PositionalPrior
        with this feed's learned ad-break zones, replacing the global position boosts. max_ad_duration_override is a
        per-feed cap in seconds (None = no cap). cue_gate_enabled holds ads without cue evidence for review.
        cue_only_safety is the cue-only run policy ('hold_new' or 'auto_cut'; None otherwise, where Rule 6 is inert);
        cue_unproven_template_ids are templates without enough paired history, consulted only under 'hold_new'.
        differential_corr_max is the resolved differential_measured_corr_max setting (threaded by the caller; no db
        handle here): a differential region corroborates a marker only at or under it. sponsor_service confirms a
        long ad names a real advertiser when the description lists none (optional). max_ad_duration is the length
        above which an ad needs a confirmed sponsor (per feed); max_ad_duration_confirmed the length above which even
        that does not help. transcript_spans are upstream transcript gaps (original timeline). loop_runs are the
        Whisper repetition runs of segments when the caller already computed them; found here when None.
        kept_spans are spans that must stay in the audio: the markers the feed keeps (partitioned out before
        validation) and, in pass 2, every hard-protected range (kept markers, user trims, false-positive corrections
        and reviewer rejects). No merge or edge extension may cover one.
        cue_snap_settings are the feed's cue snap knobs (snap_split_edge keywords); with them, an edge an
        estimated-span split creates snaps onto a removed break cue the way detection snaps the others.
        opening_excluded is True when the feed excludes its opening from ad detection; the leading rule then stays off.
        hold_for_review is the resolved setting; off, a confident LLM over-length ad is cut, not held.
        """
        self.hold_for_review = hold_for_review
        self._alignment_cache = {}  # id(segment) -> alignment; reset each validate run
        self.opening_excluded = opening_excluded
        self.podcast_name = podcast_name
        self._show_key = squash_brand(podcast_name or '')
        self.episode_duration = episode_duration
        self.segments = segments or []
        # Loop cues are no transcript evidence: marker text lookups skip them.
        self._loop_runs = find_loop_runs(self.segments) if loop_runs is None else loop_runs
        self._evidence_source = None   # the segments _evidence_cache was built from
        for lo, hi, n in self._loop_runs:
            logger.info(f"Transcript loop: {n} near-identical cues over {lo:.1f}-{hi:.1f}s")
        self.episode_description = episode_description or ""
        self._description_sponsor_re = description_sponsor_re(self.episode_description)
        self.false_positive_corrections = false_positive_corrections or []
        self.confirmed_corrections = fresh_confirms(confirmed_corrections, episode_duration)
        self.min_cut_confidence = min_cut_confidence
        self.positional_prior = positional_prior
        self.max_ad_duration_override = max_ad_duration_override
        self.cue_gate_enabled = cue_gate_enabled
        self.cue_only_safety = cue_only_safety
        self.cue_unproven_template_ids = cue_unproven_template_ids or set()
        self.splice_veto_enabled = splice_veto_enabled
        self.veto_min_cut_seconds = veto_min_cut_seconds
        self.differential_corr_max = differential_corr_max
        self.sponsor_service = sponsor_service
        self.transcript_spans = transcript_spans or []
        self.kept_spans = kept_spans or []
        self.cue_snap_settings = cue_snap_settings
        # A per-feed override or a pair stored before the API cross-check
        # existed can invert the two; confirming a sponsor must never lower
        # an ad's ceiling.
        if max_ad_duration > max_ad_duration_confirmed:
            logger.info(
                f"Confirmation threshold {max_ad_duration:.0f}s is above the "
                f"hard ceiling {max_ad_duration_confirmed:.0f}s; using the ceiling")
        self.max_ad_duration = min(max_ad_duration, max_ad_duration_confirmed)
        self.max_ad_duration_confirmed = max_ad_duration_confirmed
        self._audio_analysis = None
        self._audio_cue_cache = None
        self._variant_index = None

        if self.false_positive_corrections:
            logger.info(f"Loaded {len(self.false_positive_corrections)} false positive corrections")
        if self.confirmed_corrections:
            logger.info(f"Loaded {len(self.confirmed_corrections)} confirmed corrections")
        if self.positional_prior is not None:
            logger.info(f"Using learned positional prior: "
                        f"{len(self.positional_prior.zones)} zones")

    def _registry_confirms(self, ad: dict, texts: list[str]) -> bool:
        """Whether the ad's own audio names a sponsor from the registry.

        A repeated name confirms only the marker's advertiser, and only alongside promotional language.
        """
        if not self.sponsor_service:
            return False
        ad_text = ' '.join(texts)
        if not ad_text:
            return False
        try:
            found, mentions, confirmed = registry_sponsor(
                self.sponsor_service, texts, names_sponsor=self._names_sponsor,
                matches_expected=self._matches_expected_sponsor, expected=ad.get('sponsor'))
        except Exception as e:
            logger.debug(f"Sponsor registry lookup failed: {e}")
            return False
        if found is None:
            return False
        if mentions < SPONSOR_MIN_MENTIONS:
            logger.info(
                f"No registry sponsor named twice in "
                f"{ad['start']:.1f}s-{ad['end']:.1f}s; not treating as confirmed")
            return False
        if not confirmed:
            logger.info(
                f"Registry sponsor '{found}' repeated without commercial "
                f"language in {ad['start']:.1f}s-{ad['end']:.1f}s")
            return False
        logger.info(
            f"Registry sponsor '{found}' named {mentions}x in the ad audio "
            f"({ad['start']:.1f}s-{ad['end']:.1f}s); treating as confirmed")
        return True

    def _sponsor_variant_index(self) -> dict[str, list[set[str]]]:
        """Squashed name or alias to the variant sets of the registry rows carrying it."""
        if self._variant_index is None:
            index = {}
            for sponsor in self.sponsor_service.get_sponsors():
                variants = {squash_brand(name) for name in brand_match_candidates(sponsor)}
                for variant in variants:
                    index.setdefault(variant, []).append(variants)
            self._variant_index = index
        return self._variant_index

    def _matches_expected_sponsor(self, found: str, expected: str) -> bool:
        labels = {squash_brand(part) for part in _SPONSOR_SEPARATOR_RE.split(expected)}
        if squash_brand(found) in labels:
            return True
        if not self.sponsor_service or not hasattr(self.sponsor_service, 'get_sponsors'):
            return False
        return any(labels & variants
                   for variants in self._sponsor_variant_index().get(squash_brand(found), ()))

    def _named_sponsors(self, ad: dict) -> tuple[list[str], bool]:
        """(names, from_reason): the detection's sponsor field, else names its reason frames or labels."""
        def usable(names):
            return [name for name in names if name and not is_non_brand_name(name)
                    and is_brand_token(squash_brand(name))]
        field = usable(part.strip() for part in _SPONSOR_SEPARATOR_RE.split(ad.get('sponsor') or ''))
        if field:
            return field, False
        reason = ad.get('reason')
        names = (usable(framed_sponsor_names(reason))
                 or usable((SponsorService.extract_sponsor_from_reason(reason),)))
        return [name for name in names if not self._is_audience_or_show(name)], True

    def _is_audience_or_show(self, name: str) -> bool:
        key = ' '.join(name.lower().split())
        words = key.split()
        if key in _AUDIENCE_PHRASES or words[0] in _AUDIENCE_WORDS or words[-1] in _AUDIENCE_WORDS:
            return True
        show = self._show_key
        squashed = squash_brand(name)
        if not show or not squashed:
            return False
        # A long name the show title starts with is a truncated title; one brand word is not.
        return (show in squashed
                or (len(words) >= 3 and show.startswith(squashed)))

    @property
    def _evidence_segments(self) -> list[dict]:
        """Transcript cues outside loop runs; rebuilt only when ``segments`` is replaced."""
        if self._evidence_source is not self.segments:
            self._evidence_source = self.segments
            self._evidence_cache = drop_loop_cues(self.segments, self._loop_runs)
        return self._evidence_cache

    def _loop_dominated(self, ad: dict) -> bool:
        """A marker mostly inside a Whisper loop that no measured signal or human backs."""
        return bool(self._loop_runs
                    and not ad.get('_confirmed_correction')
                    and not ad.get('_has_confirmed_correction_candidate')
                    and not ad.get('_reviewer_rejected')
                    and not ad.get('_user_kept_by_trim')
                    and loop_coverage(self._loop_runs, ad['start'], ad['end']) >= LOOP_MIN_COVERAGE
                    and not measured_evidence(ad))

    def _loop_verdict(self, ad: dict) -> str | None:
        """'weak' when a sponsor mention outside the loops, or ad language or a sponsor inside them,
        hints at an ad; 'no_evidence' when nothing does; None when not loop-dominated or text-backed."""
        if not self._loop_dominated(ad) or self._has_transcript_ad_evidence(ad):
            return None
        sponsor = ad.get('sponsor')
        outside = ' '.join(self._bounded_text_segments(ad))
        looped = ' '.join(s.get('text', '') for s in loop_cues(self.segments, self._loop_runs)
                          if s['end'] > ad['start'] and s['start'] < ad['end'])
        if any((sponsor and self._names_sponsor(t, sponsor)) or self._registry_mentions(t)
               for t in (outside, looped)):
            return 'weak'
        return 'weak' if self._cue_has_ad_language(looped) else 'no_evidence'

    def _registry_mentions(self, text: str) -> int:
        try:
            return self.sponsor_service.count_sponsor_mentions(text) if self.sponsor_service else 0
        except Exception as e:
            logger.debug(f"Sponsor registry lookup failed: {e}")
            return 0

    def _trim_loop_marker(self, ad: dict) -> dict:
        """A loop-dominated marker with ad language outside the loops keeps the cues that carry
        it and the loop runs touching them; loops elsewhere in the span are not part of the cut."""
        start, end = ad['start'], ad['end']
        # A human's earlier decision is matched on the exact detected bounds: leave them alone.
        if (not self._loop_dominated(ad) or not self._has_transcript_ad_evidence(ad)
                or self._matching_confirmed(start, end) is not None
                or self._overlaps_false_positive(start, end)):
            return ad
        inside = [s for s in self._evidence_segments if s['end'] > start and s['start'] < end]
        carrying = ([s for s in inside if self._cue_has_ad_language(s.get('text', ''))]
                    or [s for s in inside if self._registry_mentions(s.get('text', ''))])
        if not carrying:
            return ad
        lo = max(start, min(s['start'] for s in carrying))
        hi = min(end, max(s['end'] for s in carrying))
        grown = True
        while grown:   # a read can run under several loops split by a few clean cues
            grown = False
            for a, b, _ in self._loop_runs:
                if a < lo and b >= lo - self.LOOP_TOUCH_S:
                    lo, grown = a, True
                if b > hi and a <= hi + self.LOOP_TOUCH_S:
                    hi, grown = b, True
        lo, hi = max(start, lo), min(end, hi)
        if lo - start <= EDGE_TOLERANCE and end - hi <= EDGE_TOLERANCE:
            return ad
        logger.info(f"Trimming {start:.1f}-{end:.1f}s to {lo:.1f}-{hi:.1f}s: ad language only there, loops elsewhere")
        return self._narrowed(ad, lo, hi, keep_members=True)

    def _cue_has_ad_language(self, text: str) -> bool:
        lowered = text.lower()
        return (any(pattern.search(text) for pattern in self.TRANSCRIPT_EVIDENCE_RES)
                or bool(self.AD_SIGNAL_PATTERNS.search(text))
                or any(phrase in lowered for phrase in self.EVIDENCE_TRANSITION_PHRASES))

    def _bounded_text_segments(self, ad: dict) -> list[str]:
        return bounded_segment_texts(self._evidence_segments, ad['start'], ad['end'])

    def _names_sponsor(self, text: str, sponsor: str) -> bool:
        name_re = _sponsor_name_re(sponsor)
        if name_re and name_re.search(text):
            return True
        if self.sponsor_service:
            try:
                return self.sponsor_service.mentions_brand(text, sponsor)
            except Exception as e:
                logger.debug(f"Sponsor registry lookup failed: {e}")
        return False

    def _sponsor_confirmation_source(self, ad: dict) -> str | None:
        """Where the ad's sponsor was confirmed: 'transcript' (a description or detection-named sponsor is
        advertised in the span), 'registry' (see _registry_confirms), 'reason' (only the detection model's own
        prose names it), or None. Prose is checked last: it is the one source the model wrote itself.
        """
        texts = self._bounded_text_segments(ad)
        if self._description_sponsor_re is not None:
            named = self._description_sponsor_re.search(' '.join(texts))
            if (named and (not ad.get('sponsor') or self._matches_expected_sponsor(
                    named.group(0), ad['sponsor']))
                    and local_commercial_context(
                        texts, named.group(0), names_sponsor=self._names_sponsor,
                        matches_expected=self._matches_expected_sponsor)):
                logger.info(f"Sponsor '{named.group(0)}' found in ad transcript, "
                            f"confirmed in description")
                return 'transcript'

        if self._registry_confirms(ad, texts):
            return 'registry'

        # A brand the detection named, advertised in the span, even when no registry row knows it.
        names, from_reason = self._named_sponsors(ad)
        for name in names:
            # Model prose is weaker than its label: the span must frame the name and read a link or offer.
            if from_reason:
                advertised = framed_with_link_or_offer(
                    texts, name, names_sponsor=self._names_sponsor,
                    matches_expected=self._matches_expected_sponsor)
            else:
                advertised = (local_commercial_context(
                    texts, name, names_sponsor=self._names_sponsor,
                    matches_expected=self._matches_expected_sponsor)
                    or (names_vanity_link(texts, name)
                        and self._names_sponsor(' '.join(texts), name)))
            if advertised:
                logger.info(f"Sponsor '{name}' named by the detection is advertised in the span")
                return 'transcript'

        if self._description_sponsor_re is not None:
            named = self._description_sponsor_re.search(ad.get('reason', ''))
            if named:
                logger.info(f"Sponsor '{named.group(0)}' confirmed in description "
                            f"for ad: {ad.get('reason', '')[:50]}")
                return 'reason'

        return None

    @staticmethod
    def _drop_duplicate_approved_spans(result):
        """Several candidates clamped to one user-approved span leave one marker."""
        seen = set()
        kept = []
        for ad in result.ads:
            validation = ad.get('validation') or {}
            approved = validation.get('confirmed_span')
            if (approved and validation.get('decision') == Decision.ACCEPT.value
                    and (ad['start'], ad['end']) == (approved['start'], approved['end'])):
                key = (ad['start'], ad['end'])
                if key in seen:
                    logger.info(
                        f"Dropping duplicate marker {ad['start']:.1f}s-{ad['end']:.1f}s: "
                        f"already covered by the same user-approved span")
                    result.accepted -= 1
                    continue
                seen.add(key)
            kept.append(ad)
        result.ads = kept

    def _overlaps_corrections(self, corrections: list[dict], start: float, end: float,
                               overlap_threshold: float = CORRECTION_MATCH_MIN_COVERAGE,
                               matches=None) -> bool:
        """Check if a time range (seconds) overlaps any correction ({'start','end'} dicts).

        overlap_threshold is the minimum overlap ratio (0.0-1.0) to count as a match.
        matches(corr, start, end, threshold) replaces the default ratio test.
        """
        if not corrections:
            return False

        segment_duration = end - start
        if segment_duration < 0.001:
            logger.warning(f"Skipping overlap check for near-zero duration segment: {segment_duration}")
            return False

        if matches is None:
            # Ratio is (segment AND correction) / segment_duration
            # i.e. fraction of the segment covered by the correction.
            def matches(corr, lo, hi, threshold):
                return overlap_ratio(corr['start'], corr['end'], lo, hi) >= threshold

        return any(matches(corr, start, end, overlap_threshold) for corr in corrections)

    def _overlaps_false_positive(self, start: float, end: float,
                                  overlap_threshold: float = CORRECTION_MATCH_MIN_COVERAGE) -> bool:
        """Check if a time range overlaps with any user-marked false positive."""
        return self._overlaps_corrections(
            self.false_positive_corrections, start, end, overlap_threshold, false_positive_dismisses)

    def _matching_confirmed(self, start: float, end: float,
                            skip_auto_filed: bool = False) -> dict | None:
        """Newest confirm covering the range, so callers can honor its confirmed_span."""
        return covering_confirm(
            start, end, self.confirmed_corrections,
            where=(lambda c: not c.get('auto_filed')) if skip_auto_filed else None)

    def validate(self, ads: list[dict],
                 audio_analysis: dict | None = None,
                 actions_map: dict[str, str] | None = None) -> ValidationResult:
        """Validate all ads and return a ValidationResult with validated ads and statistics.

        audio_analysis: stored audio-analysis dict (AudioAnalysisResult.to_dict() shape), used to
            corroborate heuristic markers with measured audio evidence.
        actions_map: resolved segment-category -> action map (see config.resolve_segment_category_actions_map);
            the merge step will not fold ads whose categories resolve to different actions.
        """
        self._audio_analysis = audio_analysis
        self._audio_cue_cache = None
        self._alignment_cache = {}
        # Rebuilt per run so a registry edit between runs is seen.
        self._variant_index = None

        if not ads:
            return ValidationResult(ads=[])

        result = ValidationResult(ads=[])
        chapter_ads = [self._force_accepted_chapter(ad) for ad in ads
                       if ad.get('detection_stage') == DESCRIPTION_CHAPTER_STAGE]
        ads = [ad for ad in ads if ad.get('detection_stage') != DESCRIPTION_CHAPTER_STAGE]

        # Make SHALLOW copies to avoid modifying originals. Callers rely on
        # this staying shallow: _validate_verification_ads attaches an
        # _orig_twin reference that must survive into the validated output.
        ads = [ad.copy() for ad in ads]
        for ad in ads:
            ad.pop('_user_kept_by_trim', None)
            # Stamped before the trim split so carved fragments inherit it.
            if reviewer_reject_stands(ad, self.confirmed_corrections):
                ad['_reviewer_rejected'] = True
        ads = [self._trim_loop_marker(ad) for ad in ads]
        self._trim_ranges = user_trimmed_keep_ranges(self.confirmed_corrections)
        for protected in self._trim_ranges:
            split_ads = []
            for ad in ads:
                lo = max(ad['start'], protected['start'])
                hi = min(ad['end'], protected['end'])
                if hi <= lo:
                    split_ads.append(ad)
                    continue
                matched = self._matching_confirmed(ad['start'], ad['end'])
                if matched is not None and matched.get('confirmed_span'):
                    split_ads.append(ad)
                    continue
                if ad['start'] < lo:
                    split_ads.append(carve_fragment(ad, ad['start'], lo))
                kept = carve_fragment(ad, lo, hi)
                kept['_user_kept_by_trim'] = True
                kept['_skip_pattern_learning'] = True
                kept.pop('_measured_split_fragment', None)
                split_ads.append(kept)
                if hi < ad['end']:
                    split_ads.append(carve_fragment(ad, hi, ad['end']))
            ads = split_ads

        ads = self._split_multi_release_holds(ads)

        # Human false-positive decisions apply to the detected span the user actually reviewed. Preserve that
        # match before measured DAI bounds restore portions removed by an automatic snap. Matching and
        # non-matching markers stay separate so a nearby real ad is not rejected as collateral damage in the
        # tiny-gap merge below.
        confirmed_candidates = {}
        plain_candidates = {}
        for ad in ads:
            ad['_matches_false_positive_correction'] = (
                self._overlaps_false_positive(ad['start'], ad['end']))
            pinned = ad.pop('_pinned_release_confirm', None)
            if ad.get('_user_kept_by_trim'):
                continue
            # An auto-filed confirm never outranks a standing reviewer reject.
            confirmed = (pinned if pinned is not None and not ad.get('_reviewer_rejected')
                         else self._matching_confirmed(
                             ad['start'], ad['end'],
                             skip_auto_filed=ad.get('_reviewer_rejected', False)))
            if confirmed is None:
                continue
            span = confirmed.get('confirmed_span')
            plain_key = None
            if span is None:
                if (confirmed.get('correction_type') != 'boundary_adjustment'
                        and not ad['_matches_false_positive_correction']):
                    start = max(ad['start'], confirmed['start'])
                    end = min(ad['end'], confirmed['end'])
                    if end > start:
                        plain_key = id(confirmed)
                        confirmed = dict(confirmed, confirmed_span={
                            'start': start, 'end': end})
                        span = confirmed['confirmed_span']
                if span is None:
                    # Multiple in-bounds fragments can share a plain approval.
                    ad['_confirmed_correction'] = confirmed
                    continue
            if not (ad['start'] < span['end']
                    and ad['end'] > span['start']):
                # Fragment lies wholly in trimmed-out (user-kept) content:
                # it still needs normal validation and must not consume the
                # approved-span match.
                continue
            # A re-detection can split one user-approved span into multiple markers. Give the correction to the
            # earliest eligible marker and suppress the others below so action partitioning cannot render
            # overlapping replacements.
            ad['_has_confirmed_correction_candidate'] = True
            # Judge false-positive overlap against the prospective restored
            # DAI bounds: a fragment whose restoration would reach into
            # audio the user rejected must not claim the approved span.
            core_start, core_end = dai_core_bounds(ad)
            restored_start = (
                min(ad['start'], core_start)
                if core_start is not None else ad['start'])
            restored_end = (
                max(ad['end'], core_end)
                if core_end is not None else ad['end'])
            restored_start = max(0.0, restored_start)
            if self.episode_duration > 0:
                restored_end = min(restored_end, self.episode_duration)
            if self._overlaps_false_positive(restored_start, restored_end):
                continue
            if plain_key is not None:
                plain_candidates.setdefault(plain_key, []).append((confirmed, ad))
                continue
            existing = confirmed_candidates.get(id(confirmed))
            if (existing is None
                    or (ad['start'], ad['end']) < (
                        existing[1]['start'], existing[1]['end'])):
                confirmed_candidates[id(confirmed)] = (confirmed, ad)

        selected_candidates = list(confirmed_candidates.values())
        plain_sources = []
        extra_approved_ads = []
        for candidates in plain_candidates.values():
            selected = []
            for confirmed, ad in sorted(candidates, key=lambda pair: pair[1]['start']):
                plain_sources.append((confirmed, ad))
                span = confirmed['confirmed_span']
                available = subtract_spans([(span['start'], span['end'])],
                                           [(prior['start'], prior['end']) for prior in selected])
                if available == [(span['start'], span['end'])]:
                    selected.append(span)
                    selected_candidates.append((confirmed, ad))
                    continue
                for lo, hi in available:
                    fragment = carve_fragment(ad, lo, hi)
                    fragment['_has_confirmed_correction_candidate'] = True
                    narrowed = dict(confirmed, confirmed_span={
                        'start': lo, 'end': hi})
                    selected.append(narrowed['confirmed_span'])
                    selected_candidates.append((narrowed, fragment))
                    extra_approved_ads.append(fragment)

        for confirmed, ad in selected_candidates:
            ad['_confirmed_correction'] = confirmed

        residue_ads = []
        for confirmed, ad in list(confirmed_candidates.values()) + plain_sources:
            if confirmed.get('confirmed_span') is None or '_orig_twin' in ad:
                continue
            # The clamp below discards audio outside the approved span. The part inside the reviewed bounds is
            # user-trimmed-out and stays dropped, but audio beyond both the reviewed bounds and the approved span
            # is new territory the human never saw: validate it as its own marker.
            span = confirmed['confirmed_span']
            seen_start = min(confirmed['start'], span['start'])
            seen_end = max(confirmed['end'], span['end'])
            reason = ad.get('hold_reason') or confirmed.get('hold_reason')
            if confirmed.get('auto_filed') and stored_hold_reason(ad) in RECUT_PRESERVED_HOLD_REASONS:
                # Validation cannot re-derive this hold, so a wider hold than the confirm was filed for stays held.
                seen_start, seen_end = min(seen_start, ad['start']), max(seen_end, ad['end'])
            if confirmed.get('auto_filed') and reason:
                residue_ads.extend(self._held_remainders(
                    ad, span, seen_start, seen_end, reason))
            for lo, hi in ((ad['start'], seen_start),
                           (seen_end, ad['end'])):
                if hi <= lo:
                    continue
                if hi - lo < MIN_AD_DURATION:
                    logger.info(
                        f"Dropping {lo:.1f}s-{hi:.1f}s beyond a confirmed span: "
                        f"too short to validate on its own")
                    continue
                # Clipped members let the estimated-remainder split judge it.
                residue = self._narrowed(
                    ad, lo, hi, keep_members=self._has_unmeasured_pattern_edge(ad))
                for key in ('_confirmed_correction',
                            '_has_confirmed_correction_candidate',
                            '_matches_false_positive_correction'):
                    residue.pop(key, None)
                residue['reason'] = (
                    f"{ad.get('reason', 'ad')} (beyond reviewed bounds)")
                residue['_skip_pattern_learning'] = True
                residue_ads.append(residue)
        if residue_ads or extra_approved_ads:
            ads.extend(residue_ads + extra_approved_ads)
            ads.sort(key=lambda a: a['start'])

        for ad in ads:
            confirmed = ad.get('_confirmed_correction')
            core_start, core_end = dai_core_bounds(ad)
            dai_will_expand = (
                (core_start is not None and core_start < ad['start'])
                or (core_end is not None and core_end > ad['end']))
            # Exact human-approved spans survive every automatic expansion, including tiny-gap merges and trailing
            # extension. A plain confirmation is carried only across measured DAI restoration; carrying it across
            # unrelated growth would authorize new audio.
            if (confirmed is not None
                    and (confirmed.get('confirmed_span') or dai_will_expand)):
                ad['_pre_dai_restore_confirmed_correction'] = confirmed

        # Step 1: Auto-correct boundaries
        ads = self._clamp_boundaries(ads, result)

        # Step 2: Remove invalid ads (start >= end after clamping)
        ads = [ad for ad in ads if ad['end'] > ad['start']]

        # Step 3: Merge tiny gaps
        ads = self._merge_close_ads(ads, result, actions_map=actions_map)

        # Step 3.5: Extend the first ad to the start and the last ad to the end of the episode if close
        ads = self._extend_leading_ad(ads, result)
        ads = self._extend_trailing_ad(ads, result)

        # Step 3.6: Cut measured audio, hold only an estimated remainder
        ads = self._split_estimated_remainders(ads, result)

        # Step 4: Validate each ad; silent remainders join only an accepted measured cut
        pending = list(ads)
        while pending:
            validated = self._validate_ad(pending.pop(0))
            if validated.get('_reviewer_rejected'):
                self._preserve_reviewer_reject(validated)
            result.ads.append(validated)

            decision = validated.get('validation', {}).get('decision', 'REVIEW')
            silent = validated.pop('_silent_absorbed', None)
            if silent and decision == Decision.ACCEPT.value:
                self._absorb_silent_remainders(validated, silent)
            elif silent:
                pending[:0] = silent
            if decision == Decision.ACCEPT.value:
                result.accepted += 1
            elif decision == Decision.REVIEW.value:
                result.reviewed += 1
            else:
                result.rejected += 1
        self._drop_duplicate_approved_spans(result)
        result.ads.sort(key=lambda a: a['start'])

        # Step 5: Check overall density
        self._check_ad_density(result)

        result.ads = sorted(result.ads + chapter_ads, key=lambda a: a['start'])
        result.accepted += len(chapter_ads)

        # Log summary
        logger.info(
            f"Validation complete: {result.accepted} accepted, "
            f"{result.reviewed} review, {result.rejected} rejected"
        )
        if result.corrections:
            logger.info(f"Corrections applied: {len(result.corrections)}")
        if result.warnings:
            for warning in result.warnings:
                logger.warning(f"Validation warning: {warning}")

        return result

    def _force_accepted_chapter(self, ad: dict) -> dict:
        """Accept a description-chapter marker as a user-authored cut, bypassing every gate."""
        marker = ad.copy()
        start = max(0.0, marker['start'])
        end = marker['end']
        if self.episode_duration > 0:
            end = min(end, self.episode_duration)
        marker.update(start=start, end=end, was_cut=True, _skip_pattern_learning=True)
        marker['validation'] = {
            'decision': Decision.ACCEPT.value, 'adjusted_confidence': 1.0,
            'original_confidence': marker.get('confidence', 1.0),
            'user_confirmed': True, 'confirmed_span': {'start': start, 'end': end},
            'flags': ['INFO: Description chapter trim'],
        }
        return marker

    @staticmethod
    def _preserve_reviewer_reject(ad: dict) -> None:
        """Force a standing reviewer reject to an uncut REJECT."""
        ad.pop('_saved_was_cut', None)
        ad.pop('held_for_review', None)
        ad.pop('hold_reason', None)
        validation = ad.setdefault('validation', {})
        validation['decision'] = Decision.REJECT.value
        validation.pop('user_confirmed', None)
        validation.pop('confirmed_span', None)
        flags = validation.setdefault('flags', [])
        if REVIEWER_REJECT_PRESERVED_FLAG not in flags:
            flags.append(REVIEWER_REJECT_PRESERVED_FLAG)

    def _validate_ad(self, ad: dict) -> dict:
        """Validate a single ad marker (start, end, confidence, reason); returns it with a 'validation' field."""
        flags = []
        corrections = []
        confidence = ad.get('confidence', 1.0)

        # Pop stale held/corroboration state, re-derived on every pass.
        remainder_reason = (ad.get('hold_reason') if ad.get('pass2_hold_remainder')
                            else None)
        ad.pop('held_for_review', None)
        ad.pop('hold_reason', None)
        ad.pop('feed_cap_hold', None)
        ad.pop('closed_hold_reason', None)
        ad.pop('corroborated_by', None)
        ad.pop('transcript_corroborated', None)

        duration, position = self._measured_extent(ad)

        # Check for user-marked false positives first (highest priority).
        # The internal flag records a match before DAI-core restoration; pop
        # it so validation-only bookkeeping is never persisted or returned.
        matched_false_positive = ad.pop(
            '_matches_false_positive_correction', False)
        pre_restore_confirmed = ad.pop(
            '_pre_dai_restore_confirmed_correction', None)
        confirmed = ad.pop('_confirmed_correction', None)
        trailing_extended_from = ad.pop('_trailing_extended_from', None)
        leading_extended_from = ad.pop('_leading_extended_from', None)
        duplicate_confirmed = ad.pop(
            '_has_confirmed_correction_candidate', False) and confirmed is None
        if ad.get('_user_kept_by_trim'):
            ad['validation'] = {
                'decision': Decision.REJECT.value,
                'adjusted_confidence': 0.0,
                'original_confidence': ad.get('confidence', 1.0),
                'flags': ['INFO: User excluded from ad boundary'],
                'corrections': corrections,
            }
            return ad
        if (matched_false_positive
                or self._overlaps_false_positive(ad['start'], ad['end'])):
            flags.append("INFO: User marked as false positive")
            logger.info(
                f"Auto-rejecting segment {ad['start']:.1f}s-{ad['end']:.1f}s: "
                f"overlaps with user-marked false positive"
            )
            # Return early with REJECT decision
            ad['validation'] = {
                'decision': Decision.REJECT.value,
                'adjusted_confidence': 0.0,
                'original_confidence': ad.get('confidence', 1.0),
                'flags': flags,
                'corrections': corrections
            }
            return ad

        if duplicate_confirmed:
            flags.append("INFO: Duplicate of user-confirmed span")
            ad['validation'] = {
                'decision': Decision.REJECT.value,
                'adjusted_confidence': 0.0,
                'original_confidence': ad.get('confidence', 1.0),
                'flags': flags,
                'corrections': corrections,
            }
            return ad

        # Check for user-confirmed corrections (second priority)
        confirmed = (pre_restore_confirmed or confirmed
                     or self._matching_confirmed(
                         ad['start'], ad['end'],
                         skip_auto_filed=ad.get('_reviewer_rejected', False)))
        if confirmed is not None:
            # A trimmed approval confirms exactly one sub-span as ad. A later
            # detection can be wider, but that must neither authorize the new
            # territory nor prevent the known-positive span from being cut.
            span = confirmed.get('confirmed_span')
            auto_accept = True
            if span:
                approved_start = max(0.0, span['start'])
                approved_end = span['end']
                if self.episode_duration > 0:
                    approved_end = min(approved_end, self.episode_duration)
                if (trailing_extended_from is not None and confirmed.get('auto_filed')
                        and 0 < ad['end'] - approved_end <= TRAILING_AD_MAX_GAP):
                    # Nobody chose a pass-2 approval's end, so it is a detected end like any other: the trailing
                    # rule's extension to the episode end stands. An operator-approved end still wins.
                    approved_end = max(approved_end, ad['end'])
                    span = {'start': span['start'], 'end': approved_end}
                if (leading_extended_from is not None and confirmed.get('auto_filed')
                        and 0 < approved_start - ad['start'] <= LEADING_AD_MAX_GAP):
                    # Same for a pass-2 approval's start and the leading rule's extension to the episode start.
                    approved_start = min(approved_start, ad['start'])
                    span = {'start': approved_start, 'end': span['end']}
                overlaps_approved = (
                    ad['start'] < approved_end and ad['end'] > approved_start)
                if not overlaps_approved or approved_end <= approved_start:
                    # The detection lies entirely inside user-kept content;
                    # do not auto-accept; let normal validation judge it.
                    auto_accept = False
                elif (approved_start, approved_end) != (ad['start'], ad['end']):
                    logger.info(
                        f"Clamping confirmed segment {ad['start']:.1f}s-{ad['end']:.1f}s "
                        f"to user-approved span {approved_start:.1f}s-{approved_end:.1f}s"
                    )
                    flags.append("INFO: Clamped to user-approved span")
                    invalidate_tail_provenance(ad, approved_end)
                    ad['start'] = approved_start
                    ad['end'] = approved_end
                    # Human trims are authoritative. A measured DAI core may have been clipped to the wider detected
                    # bounds earlier; keep it inside the approved span so the reviewer cannot later widen the marker
                    # back into user-kept content.
                    clip_merge_spans(ad, approved_start, approved_end)
            if auto_accept:
                approved = span or confirmed
                # Allow drift below the displayed precision, then clamp to approved bounds.
                tolerance = EDGE_TOLERANCE
                fully_authorized = (
                    ad['start'] >= approved['start'] - tolerance - 1e-9
                    and ad['end'] <= approved['end'] + tolerance + 1e-9
                )
                if not fully_authorized:
                    # A new detection may extend beyond the confirmed ad even
                    # without merge bookkeeping. Judge that wider marker
                    # normally; the human approved only a subset.
                    auto_accept = False
                    flags.append(
                        "INFO: User confirmation covers only part of segment")
            if auto_accept:
                approved_start = max(0.0, approved['start'])
                approved_end = approved['end']
                if self.episode_duration > 0:
                    approved_end = min(approved_end, self.episode_duration)
                ad['start'] = max(ad['start'], approved_start)
                ad['end'] = min(ad['end'], approved_end)
                invalidate_tail_provenance(ad, ad['end'])
                clip_merge_spans(ad, ad['start'], ad['end'])
                flags.append("INFO: User confirmed as ad")
                logger.info(
                    f"Auto-accepting segment {ad['start']:.1f}s-{ad['end']:.1f}s: "
                    f"overlaps with user-confirmed correction"
                )
                validation = {
                    'decision': Decision.ACCEPT.value,
                    'adjusted_confidence': 1.0,
                    'original_confidence': ad.get('confidence', 1.0),
                    'flags': flags,
                    'corrections': corrections
                }
                if confirmed.get('correction_type') != 'boundary_adjustment':
                    # Nested under the validator-owned result so an arbitrary detector/model field cannot forge this
                    # trust signal. An adjustment clamps bounds but keeps the reviewer in the loop: its stored bounds
                    # can go stale on a DAI feed whose ad timing drifts between fetches.
                    validation['user_confirmed'] = True
                # Carry the exact approved bounds through late reviewer and
                # tail mutations, including plain confirmations.
                validation['confirmed_span'] = {
                    'start': approved_start if span else ad['start'],
                    'end': approved_end if span else ad['end'],
                }
                ad['validation'] = validation
                return ad
            duration, position = self._measured_extent(ad)

        # Duration checks
        if ad.get('detection_stage') == CUE_MATCH_STAGE:
            # A stinger is short by nature; only a sliver is an error.
            if duration < CUE_MATCH_MIN_DURATION:
                flags.append(f"ERROR: Very short ({duration:.1f}s)")
        elif self._short_open_edge(ad, duration):
            flags.append(f"INFO: Very short ({duration:.1f}s){ONE_EDGE_SHORT_TAIL}")
        elif duration < floor_for(ad, MIN_AD_DURATION):
            if ad.get('_measured_split_fragment') and duration >= MIN_SPLIT_FRAGMENT_SECONDS:
                flags.append(f"INFO: Very short ({duration:.1f}s){SPLIT_FRAGMENT_SHORT_TAIL}")
            else:
                flags.append(f"ERROR: Very short ({duration:.1f}s)")
        elif duration < SHORT_AD_WARN:
            flags.append(f"WARN: Short duration ({duration:.1f}s)")

        # Check if sponsor is confirmed in episode description
        confirmation_source = self._sponsor_confirmation_source(ad)
        sponsor_confirmed = confirmation_source is not None
        max_duration = (self.max_ad_duration_confirmed if sponsor_confirmed
                        else self.max_ad_duration)

        if duration > max_duration:
            flags.append(f"ERROR: Very long ({duration:.1f}s)")
        elif duration > LONG_AD_WARN:
            if sponsor_confirmed:
                flags.append(f"INFO: Long ({duration:.1f}s) but sponsor confirmed")
            else:
                flags.append(f"WARN: Long duration ({duration:.1f}s)")

        # Confidence checks (on original confidence)
        if confidence < REJECT_CONFIDENCE:
            flags.append(f"ERROR: Very low confidence ({confidence:.2f})")
        elif confidence < LOW_CONFIDENCE:
            flags.append(f"WARN: Low confidence ({confidence:.2f})")

        # Position heuristics - adjust confidence
        confidence = self._apply_position_boost(confidence, position)

        # Reason quality - adjust confidence
        confidence = self._check_reason_quality(ad, confidence, flags)

        # Transcript verification - adjust confidence
        transcript_hits = self._transcript_hits(ad)
        confidence = self._verify_in_transcript(ad, confidence, flags, transcript_hits)
        if transcript_hits:
            ad['transcript_corroborated'] = True
            ad.setdefault('corroborated_by', 'transcript_differential')
            flags.append("INFO: Upstream transcript omits this span")
            boost = 0.15 if any(s.get('offset_confirmed') for s in transcript_hits) else 0.1
            confidence = max(confidence, min(0.95, confidence + boost))

        # Make decision based on adjusted confidence and flags
        decision = self._make_decision(confidence, flags, duration)

        # Measured on every long transcript-detected cut, held or not, so calibration sees them all.
        long_llm = (decision == Decision.ACCEPT and duration >= self.veto_min_cut_seconds
                    and ad.get('detection_stage') in self.VETO_STAGES
                    and isinstance((self._audio_analysis or {}).get('splice_evidence'), dict))
        corroboration = self._audio_corroboration_source(ad) if long_llm else None

        # Apply per-feed hold rules after the base decision.
        decision = self._apply_hold_rules(ad, decision, confidence, flags, duration,
                                          confirmation_source, corroboration)
        # Only a human decides what an auto-approval left of a hold.
        if remainder_reason and decision != Decision.REJECT:
            if not ad.get('held_for_review'):
                self._mark_held(ad, flags, remainder_reason)
            ad['hold_reason'] = remainder_reason
            decision = Decision.REVIEW

        ad['validation'] = {
            'decision': decision.value,
            'adjusted_confidence': round(confidence, 3),
            'original_confidence': ad.get('confidence', 1.0),
            'flags': flags,
            'corrections': corrections,
            # Read by the reviewer's reject floor: evidence only when the
            # transcript or the registry named the sponsor. The detection
            # model's own reason is not evidence against that same model.
            'sponsor_confirmed': confirmation_source in self.SPAN_CONFIRMATION_SOURCES,
        }
        if long_llm:
            ad['validation']['audio_corroboration'] = corroboration or NO_AUDIO_CORROBORATION

        return ad

    def _apply_position_boost(self, confidence: float, position: float) -> float:
        """Boost confidence for typical ad positions (position is 0.0-1.0 through the episode).

        A learned positional prior replaces the global zones entirely: positions are boosted only where this
        feed's own history supports it, and never outside.
        """
        if self.positional_prior is not None:
            # Adjacent zones can overlap by their margins; take the strongest.
            boosts = [zone.boost for zone in self.positional_prior.zones
                      if zone.low <= position <= zone.high]
            if boosts:
                return min(1.0, confidence + max(boosts))
            return confidence

        if PRE_ROLL[0] <= position <= PRE_ROLL[1]:
            # Pre-roll is very common - strong boost
            return min(1.0, confidence + 0.10)
        elif POST_ROLL[0] <= position <= POST_ROLL[1]:
            # Post-roll is common
            return min(1.0, confidence + 0.05)
        elif MID_ROLL_1[0] <= position <= MID_ROLL_1[1]:
            # Mid-roll positions are common
            return min(1.0, confidence + 0.05)
        return confidence

    def _check_reason_quality(self, ad: dict, confidence: float,
                               flags: list[str]) -> float:
        """Adjust confidence based on reason quality, appending warnings to `flags`; returns the new confidence."""
        reason = ad.get('reason', '').lower()

        # Check if reason indicates this is NOT an ad - auto-reject
        if self.NOT_AD_PATTERNS.search(reason):
            flags.append("ERROR: Reason indicates not an ad")
            logger.info(f"Auto-rejecting segment: reason indicates not an ad: {reason[:100]}")
            return 0.0  # Force rejection

        # Whole phrase only: "impossible ad" is not a hedge.
        hedged = any(re.search(rf'(?<![a-z]){re.escape(phrase)}', reason) for phrase in self.HEDGED_REASONS)

        # Vague reason = penalize. The phrases match as substrings ("sponsored" holds
        # "sponsor"), so a reason that also names its advertiser is not vague. This runs
        # before the sponsor boost: SPONSOR_PATTERNS matches inside ordinary words
        # ("keeps", "indeed", "himself"), so it cannot tell a named advertiser on its own.
        if hedged or (any(vague in reason for vague in self.VAGUE_REASONS)
                      and not self._reason_names_advertiser(ad.get('reason', ''))):
            flags.append("WARN: Vague reason")
            return max(0.0, confidence - 0.1)

        # Sponsor name in reason = boost
        if self.SPONSOR_PATTERNS.search(reason):
            return min(1.0, confidence + 0.1)

        return confidence

    @staticmethod
    def _reason_names_advertiser(reason: str) -> bool:
        """Whether the model's reason names a brand, not only the kind of segment."""
        brand = SponsorService.extract_sponsor_from_reason(reason)
        return bool(brand) and not is_non_brand_name(brand)

    def _verify_in_transcript(self, ad: dict, confidence: float,
                               flags: list[str], transcript_hits: list[dict] | None = None) -> float:
        """Verify ad content appears in transcript; returns the adjusted confidence.

        For ``detection_stage == 'vad_gap'`` markers without sponsor or ad-signal corroboration in range,
        confidence is clamped below ``self.min_cut_confidence`` so the marker routes to REVIEW. Warnings go to `flags`.
        """
        if not self.segments:
            # No segments: check vad_gap corroboration early. Untranscribed
            # audio can never show transcript signals (catch-22).
            if ad.get('detection_stage') == 'vad_gap':
                source = (self._audio_corroboration_source(ad)
                          or self._transcript_corroboration(ad, transcript_hits))
                if source is not None:
                    ad['corroborated_by'] = source
                    flags.append(f"INFO: Audio corroboration ({source})")
                else:
                    # No corroboration found - clamp confidence to force REVIEW
                    confidence = min(confidence, max(0.0, self.min_cut_confidence - 0.01))
            return confidence

        # Get transcript text for ad time range
        ad_text = self._get_text_in_range(ad['start'], ad['end'])

        if not ad_text:
            flags.append("WARN: No transcript text in ad range")
            # Tail markers with no transcript text defer corroboration check to
            # _apply_hold_rules via direct _audio_corroboration_source call.
            return confidence

        # Check for sponsor names
        if self.SPONSOR_PATTERNS.search(ad_text):
            return min(1.0, confidence + 0.1)

        # Check for ad signals
        if self.AD_SIGNAL_PATTERNS.search(ad_text):
            return min(1.0, confidence + 0.05)

        # No signals found - only flag if not already high confidence
        if confidence < 0.85:
            flags.append("WARN: No ad signals in transcript")

        # vad_gap markers: check audio corroboration when text exists but
        # patterns don't match. Set corroborated_by if source found, else clamp.
        if ad.get('detection_stage') == 'vad_gap':
            source = (self._audio_corroboration_source(ad)
                      or self._transcript_corroboration(ad, transcript_hits))
            if source is not None:
                ad['corroborated_by'] = source
                flags.append(f"INFO: Audio corroboration ({source})")
            else:
                # No corroboration found - clamp confidence to force REVIEW
                confidence = min(confidence, max(0.0, self.min_cut_confidence - 0.01))

        # Verify end_text exists in transcript
        end_text = ad.get('end_text', '')
        if end_text and len(end_text) > 5:
            if _squash_spacing(end_text) not in _squash_spacing(ad_text):
                flags.append("WARN: end_text not found in transcript")
                return max(0.0, confidence - 0.05)

        return confidence

    def _splice_events(self) -> list[dict]:
        """Events from the stored splice_evidence payload, [] when absent."""
        payload = (self._audio_analysis or {}).get('splice_evidence') or {}
        return payload.get('events') or []

    def _splice_calibrated(self) -> bool:
        """True when this feed's splice calibration status is 'calibrated'
        (spec 2.3c); cold-start and host_read feeds corroborate but never veto."""
        payload = (self._audio_analysis or {}).get('splice_evidence') or {}
        return payload.get('calibration', {}).get('status') == 'calibrated'

    def _cross_fetch_identical_coverage(self, ad: dict) -> float:
        """Identical coverage of the ad on a no_differential cross-fetch, else 0.0."""
        payload = (self._audio_analysis or {}).get('dai_differential')
        if not isinstance(payload, dict) or payload.get('status') != 'no_differential':
            return 0.0
        return identical_coverage(payload, ad['start'], ad['end'])

    @staticmethod
    def _splice_edges(ad: dict) -> list:
        """Edges to judge for splice evidence; a stored pre-extension edge counts only while inside the live span."""
        live_start, live_end = ad.get('start'), ad.get('end')
        if not isinstance(live_start, (int, float)) or not isinstance(live_end, (int, float)):
            return [live_start, live_end]
        orig_start = ad.get('vad_gap_original_start')
        orig_end = ad.get('vad_gap_original_end')
        start, end = live_start, live_end
        if isinstance(orig_start, (int, float)) and live_start <= orig_start <= live_end:
            start = orig_start
        if isinstance(orig_end, (int, float)) and live_start <= orig_end <= live_end:
            end = orig_end
        return [start, end]

    def _audio_corroboration_source(self, ad: dict) -> str | None:
        """Return the strongest stored-audio evidence source near the ad's boundaries, or None.

        Layer 1: DAI transition pairs, ad-break template cues (role non_ad excluded) and >= 12 dB volume
        anomalies within +-5s of the ad start or end. Layer 2 adds splice_evidence events (+-3s); layer 3
        adds dai_differential region overlap.
        """
        analysis = self._audio_analysis
        if not analysis:
            return None

        window = self.CORROBORATION_WINDOW_S

        def near_edge(t):
            return (abs(t - ad['start']) <= window
                    or abs(t - ad['end']) <= window)

        cue_hit = False
        volume_hit = False
        for sig in analysis.get('signals') or []:
            if not (near_edge(sig.get('start', 0.0)) or near_edge(sig.get('end', 0.0))):
                continue
            if sig.get('signal_type') == 'dai_transition_pair':
                return 'transition_pair'
            # A learned ad-break template firing at an edge is splice
            # evidence: the feed's own break stinger marks the boundary.
            # Intro/outro cues (role non_ad, #350) never count as one.
            details = sig.get('details') or {}
            if (sig.get('signal_type') == 'audio_cue'
                    and is_template_cue(details)
                    and details.get('role') != AUDIO_CUE_ROLE_NON_AD):
                cue_hit = True
            if sig.get('signal_type') in ('volume_increase', 'volume_decrease'):
                deviation = details.get('deviation_db') or 0.0
                if abs(deviation) >= self.CORROBORATION_MIN_VOLUME_STEP_DB:
                    volume_hit = True
        if cue_hit:
            return 'template_cue'
        if volume_hit:
            return 'volume_anomaly'

        # Layer 2: a splice-evidence event within +-3.0s of either boundary
        # (spec 2.3a). Tighter window than the transition/volume checks
        # because splice events are sharply localized.
        for event in self._splice_events():
            time = event.get('time')
            if time is None:
                continue
            end_time = event.get('end_time')
            end_time = end_time if end_time is not None else time
            # An edge the VAD adjacency rule moved is judged at its pre-extension position.
            for edge in self._splice_edges(ad):
                if edge is None:
                    continue
                if (time - SPLICE_CORROBORATION_WINDOW_SECONDS <= edge
                        <= end_time + SPLICE_CORROBORATION_WINDOW_SECONDS):
                    return 'splice_evidence'

        # Layer 3: a cross-fetch differential region overlapping the marker is the strongest corroboration
        # class (audio proven to differ). Same measured-corr gate as candidate minting (2.76.0): a high-corr
        # "differential" mostly matched across fetches and proves nothing; legacy stored regions (corr
        # hard-coded 0.0) still corroborate.
        if differential_region_overlapping(
                (self._audio_analysis or {}).get('dai_differential'),
                ad.get('start', 0.0), ad.get('end', 0.0),
                self.differential_corr_max):
            return 'dai_differential'
        return None

    def _transcript_hits(self, ad: dict) -> list[dict]:
        """Upstream gaps covering half the ad; a gap's own marker never counts."""
        if not self.transcript_spans or ad.get('detection_stage') == 'transcript_differential':
            return []
        return spans_overlapping(self.transcript_spans, ad['start'], ad['end'],
                                 min_fraction_of='query')

    def _transcript_corroboration(self, ad: dict, hits: list[dict] | None = None) -> str | None:
        """'transcript_differential' when an upstream gap corroborates the ad."""
        if hits is None:
            hits = self._transcript_hits(ad)
        return 'transcript_differential' if hits else None

    def _get_text_in_range(self, start: float, end: float) -> str:
        """Get transcript text within time range (via utils.text.extract_text_from_segments)."""
        return extract_text_from_segments(self._evidence_segments, start, end)

    def _make_decision(self, confidence: float, flags: list[str],
                        duration: float = 0.0) -> Decision:
        """Decide ACCEPT/REVIEW/REJECT from adjusted confidence and flags; duration (seconds) feeds
        the high-confidence override."""
        has_errors = any('ERROR' in f for f in flags)
        has_long_error = any('Very long' in f for f in flags)

        # High confidence (>0.9) overrides long-duration errors up to 15 minutes
        if has_long_error and confidence >= HIGH_CONFIDENCE_OVERRIDE:
            if duration <= self.max_ad_duration_confirmed:
                logger.info(
                    f"Accepting long ad ({duration:.1f}s) due to high confidence ({confidence:.2f})"
                )
                return Decision.ACCEPT

        # ERROR flags or very low confidence -> always reject
        if has_errors or confidence < REJECT_CONFIDENCE:
            return Decision.REJECT

        # Use user's slider threshold instead of hardcoded 0.85/0.60. Compare at
        # the same precision stored in adjusted_confidence so the downstream gate
        # (which reads the rounded value) can never re-cut a REVIEW ad.
        if round(confidence, 3) >= self.min_cut_confidence:
            return Decision.ACCEPT
        else:
            return Decision.REVIEW

    def _apply_hold_rules(self, ad: dict, decision: Decision, confidence: float,
                          flags: list[str], duration: float,
                          confirmation_source: str | None,
                          corroboration: str | None) -> Decision:
        """Apply per-feed hold rules after the base decision.

        A held ad gets decision=REVIEW with held_for_review=True so the gate keeps it in the audio.
        Returns the (possibly updated) decision.
        """
        # Adjacency is boundary evidence, not authority to classify an arbitrarily large untranscribed span.
        # This safety marker is stamped before validation so it cannot merge into the neighboring ad, then
        # re-derived here before generic duration holds choose another reason.
        # A span mostly inside a Whisper loop has no real transcript to judge it by.
        loop_verdict = self._loop_verdict(ad)
        if loop_verdict == 'weak' and decision != Decision.REJECT:
            self._mark_held(ad, flags, HOLD_REASON_TRANSCRIPT_LOOP)
            return Decision.REVIEW
        if loop_verdict == 'no_evidence':
            # Show speech under a loop: nothing to cut and nothing a reviewer could judge.
            logger.info(f"Dropping {ad['start']:.1f}-{ad['end']:.1f}s: inside a transcript loop "
                        f"with no ad evidence")
            flags.append("ERROR: Inside a transcript loop with no ad evidence")
            return Decision.REJECT

        if (ad.get('detection_stage') == 'vad_gap'
                and ad.get('vad_gap_requires_review')):
            self._mark_held(ad, flags, HOLD_REASON_LARGE_VAD_GAP)
            return Decision.REVIEW

        # A one-edge phrase match is not a complete ad: held for the reviewer's open edge, else rejected.
        if decision != Decision.REJECT and self._short_open_edge(ad, duration):
            if round(confidence, 3) < self.min_cut_confidence:
                return Decision.REJECT
            self._mark_held(ad, flags, HOLD_REASON_ESTIMATED_PATTERN)
            return Decision.REVIEW

        if (decision != Decision.REJECT
                and self._estimated_pattern_needs_hold(ad)):
            self._mark_held(ad, flags, HOLD_REASON_ESTIMATED_PATTERN)
            return Decision.REVIEW

        # Rule 1a: per-feed cap holds an ad that would otherwise be cut.
        if (self.max_ad_duration_override is not None
                and duration > self.max_ad_duration_override
                and decision == Decision.ACCEPT):
            self._mark_held(ad, flags, HOLD_REASON_MAX_DURATION)
            ad['feed_cap_hold'] = True
            return Decision.REVIEW

        # Rule 1b: a reject whose only fault is length is held, not dropped,
        # since a plain reject leaves no marker and a whole ad break vanished
        # with nothing to review. Low-confidence junk still rejects.
        if decision == Decision.REJECT and confidence >= REJECT_CONFIDENCE:
            error_flags = [f for f in flags if 'ERROR' in f]
            if error_flags and all('Very long' in f for f in error_flags):
                feed_capped = (self.max_ad_duration_override is not None
                               and duration > self.max_ad_duration_override)
                if not feed_capped and self._accept_confident_over_length(ad, duration):
                    flags.append("INFO: Accepted over-length ad (holds off, confident LLM detection)")
                    decision = Decision.ACCEPT
                else:
                    self._mark_held(ad, flags, HOLD_REASON_MAX_DURATION)
                    if feed_capped:
                        ad['feed_cap_hold'] = True
                    return Decision.REVIEW

        # Rule 5: evidence-only stages are held, never solo-cut (#541). Ordered before the cue
        # gate so the hold carries its specific reason.
        never_solo = self.NEVER_SOLO_CUT_STAGES.get(ad.get('detection_stage'))
        if decision != Decision.REJECT and never_solo and never_solo[1](ad):
            self._mark_held(ad, flags, never_solo[0])
            return Decision.REVIEW

        # Rule 7: an uncategorised or audio-only LLM span needs ad language in its transcript; skipped
        # without a transcript. Ordered before the cue gate and splice veto so the hold names the real fault.
        if (decision == Decision.ACCEPT and self.segments
                and ad.get('detection_stage') in self.EVIDENCE_GATE_STAGES
                and confirmation_source not in self.SPAN_CONFIRMATION_SOURCES
                and self._evidence_gate_triggered(ad)
                and not self._has_transcript_ad_evidence(ad)
                and not self._evidence_gate_exempt(ad)):
            logger.info(f"Holding {ad['start']:.1f}-{ad['end']:.1f}s: no ad language in the span "
                        f"transcript (category={ad.get('category')}, reason={(ad.get('reason') or '')[:80]!r})")
            self._mark_held(ad, flags, HOLD_REASON_NO_TRANSCRIPT_EVIDENCE)
            return Decision.REVIEW

        # Rule 2: cue-gated approval. Only applies to ACCEPT after rule 1.
        # is_cue_backed treats manual markers as exempt (human decision).
        if self.cue_gate_enabled and decision == Decision.ACCEPT:
            if not is_cue_backed(ad):
                self._mark_held(ad, flags, HOLD_REASON_NO_CUE)
                return Decision.REVIEW

        # Rule 6: cue-only run safety. Only set on cue_only runs; inert
        # otherwise. hold_new holds cue_pair and cue_match markers built from an
        # unproven template, auto_cut instead raises the auto-cut confidence floor.
        if (self.cue_only_safety and decision != Decision.REJECT
                and ad.get('detection_stage') in ('cue_pair', CUE_MATCH_STAGE)):
            pair = ad.get('cue_pair') or {}
            edge_templates = {
                (pair.get('start') or {}).get('template_id'),
                (pair.get('end') or {}).get('template_id'),
                (ad.get('cue_match') or {}).get('template_id'),
            } - {None}
            if (self.cue_only_safety == CUE_ONLY_SAFETY_HOLD_NEW
                    and edge_templates & self.cue_unproven_template_ids):
                self._mark_held(ad, flags, HOLD_REASON_CUE_TEMPLATE_UNPROVEN)
                return Decision.REVIEW
            if (self.cue_only_safety == CUE_ONLY_SAFETY_AUTO_CUT
                    and confidence < CUE_ONLY_AUTOCUT_CONFIDENCE):
                self._mark_held(ad, flags, HOLD_REASON_CUE_LOW_CONFIDENCE)
                return Decision.REVIEW

        # Rule 3: zero-splice-evidence veto (spec 2.3c). A long LLM/pattern cut with no splice event inside the
        # span or near either edge goes to the review queue instead of shipping silently. Calibrated feeds
        # only: cold-start evidence corroborates but never vetoes.
        if (self.splice_veto_enabled and decision == Decision.ACCEPT
                and duration >= self.veto_min_cut_seconds
                and ad.get('detection_stage') in self.VETO_STAGES
                and self._splice_calibrated()
                and corroboration is None):
            # A sponsor the span itself names stands in for audio evidence; model prose does not.
            if confirmation_source in self.SPAN_CONFIRMATION_SOURCES:
                flags.append(f"INFO: Splice veto waived, sponsor confirmed by {confirmation_source}")
                logger.info(f"Splice veto waived for {ad['start']:.1f}s-{ad['end']:.1f}s: "
                            f"sponsor confirmed by {confirmation_source}")
            # Nothing was inserted in this fetch pair, so baked-in audio cannot show a splice.
            elif ((coverage := self._cross_fetch_identical_coverage(ad))
                  >= SPLICE_VETO_IDENTICAL_MIN_COVERAGE):
                flags.append("INFO: Splice veto skipped, cross-fetch shows baked-in audio")
                logger.info(f"Splice veto skipped for {ad['start']:.1f}s-{ad['end']:.1f}s: "
                            f"cross-fetch found no inserted audio ({coverage:.0%} identical)")
            else:
                self._mark_held(ad, flags, HOLD_REASON_NO_SPLICE)
                return Decision.REVIEW

        # Rule 4: an uncorroborated vad_gap marker at the episode tail must surface in the
        # pending-review queue, not ship silently. Fires on REVIEW (clamp already routed it) and on
        # ACCEPT (the empty-text early-return left confidence unclamped, so 0.80 >= threshold but no
        # stored evidence justifies the cut). A corroborated tail cuts regardless. Calls the
        # corroboration helper directly so tails with no transcript text still count stored audio
        # evidence.
        if (decision in (Decision.REVIEW, Decision.ACCEPT)
                and ad.get('detection_stage') == 'vad_gap'
                and self.episode_duration > 0
                and self.episode_duration - ad['end'] <= self.TAIL_EOF_WINDOW_S
                and self._audio_corroboration_source(ad) is None
                and not ad.get('transcript_corroborated')):
            self._mark_held(ad, flags, HOLD_REASON_UNCORROBORATED_TAIL)
            return Decision.REVIEW

        return decision

    @staticmethod
    def _has_unmeasured_pattern_edge(ad: dict) -> bool:
        """Whether a pattern edge in this ad's span is a duration guess or an unplaced window edge."""
        return bool(ad.get('has_estimated_pattern_member') or ad.get('span_estimated')
                    or ad.get(HAS_UNPLACED_PATTERN_MEMBER))

    @classmethod
    def _evidence_gate_triggered(cls, ad: dict) -> bool:
        """A missing or unknown category, or a reason that only echoes audio signals."""
        reason = ad.get('reason') or ''
        audio_only = (bool(AUDIO_ECHO_RE.search(reason)) and not mentions_advertising(reason)
                      and 'based on transcript' not in reason.lower())
        return repair_segment_category(ad.get('category')) is None or audio_only

    def _has_transcript_ad_evidence(self, ad: dict) -> bool:
        """A registry brand, link, promo code, or sponsor or transition phrase in the span transcript."""
        text = ' '.join(self._bounded_text_segments(ad))
        if not text.strip():
            return False
        lowered = text.lower()
        if (any(pattern.search(text) for pattern in self.TRANSCRIPT_EVIDENCE_RES)
                or self.AD_SIGNAL_PATTERNS.search(text)
                or any(phrase in lowered for phrase in self.EVIDENCE_TRANSITION_PHRASES)):
            return True
        if self.sponsor_service:
            try:
                # One passing mention of a common-word brand is conversation, not a read.
                return self.sponsor_service.count_sponsor_mentions(text) >= SPONSOR_MIN_MENTIONS
            except Exception as e:
                logger.debug(f"Sponsor registry lookup failed: {e}")
        return False

    def _evidence_gate_exempt(self, ad: dict) -> bool:
        """Measured evidence that stands in for ad language: DAI core, a measured member, a differential, a transcript gap."""
        start, end = ad['start'], ad['end']
        covered = covered_seconds(dai_core_spans(ad), start, end)
        if end > start and covered / (end - start) >= EVIDENCE_GATE_DAI_CORE_MIN_COVERAGE:
            return True
        if measured_evidence(ad) or ad.get('transcript_corroborated'):
            return True
        return bool(differential_region_overlapping(
            (self._audio_analysis or {}).get('dai_differential'), start, end,
            self.differential_corr_max))

    @staticmethod
    def _short_open_edge(ad: dict, duration: float) -> bool:
        """A text-pattern span that is only one matched line and under the minimum ad length."""
        return (ad.get('detection_stage') == 'text_pattern' and bool(ad.get(PATTERN_OPEN_EDGE))
                and duration < floor_for(ad, MIN_AD_DURATION))

    @classmethod
    def _estimated_pattern_needs_hold(cls, ad: dict) -> bool:
        """An unmeasured pattern edge needs full independent coverage."""
        if not cls._has_unmeasured_pattern_edge(ad):
            return False
        start = finite_number(ad.get('start'))
        end = finite_number(ad.get('end'))
        if start is None or end is None or end <= start:
            return True
        return union_cover(dai_core_spans(ad), start, end,
                           gap_tol=EDGE_TOLERANCE) != (start, end)

    def _gap_merges(self, left_end: float, right_start: float) -> bool:
        """Whether the merge step folds two ads across this gap."""
        gap = right_start - left_end
        return (gap < MERGE_GAP_THRESHOLD or (
            gap < MAX_SILENT_GAP
            and not self._has_speech_in_range(left_end, right_start))
        ) and not self._must_stay_audio(left_end, right_start)

    def _must_stay_audio(self, start: float, end: float) -> bool:
        """Whether kept audio or a confident show intro/outro cue overlaps [start, end]."""
        return overlaps_any_span(self.kept_spans, start, end) or show_cue_overlapping(
            self._audio_cue_signals(), start, end, snap_min_confidence(self.cue_snap_settings))

    def _pattern_member_unmeasured(self, member: dict) -> bool:
        """Whether a split must not treat this member's span as measured (unplaced or estimated on coarse text)."""
        if member.get(PATTERN_EDGE_UNPLACED):
            return True
        return bool(member.get('span_estimated')) and self._segment_granular(
            member['start'], member['end'])

    def _segment_granular(self, start: float, end: float) -> bool:
        """Whether a text segment under start-end has no alignable words, so a phrase in it sits at its edges."""
        return any(
            (seg.get('text') or '').strip() and (span := timed_span(seg))
            and span[0] < end and span[1] > start
            and cached_segment_words(seg, self._alignment_cache) is None
            for seg in self.segments)

    def _measured_cover(self, spans: list[tuple[float, float]],
                        anchors: list[tuple[float, float]], start: float,
                        end: float) -> tuple[float | None, float | None]:
        """First anchored measured run, bridging gaps the merge step folds."""
        runs = merge_runs([(max(a, start), min(b, end)) for a, b in spans
                           if min(b, end) > max(a, start)],
                          gap=COVERAGE_GAP_TOLERANCE, joins=self._gap_merges)
        lo, hi = next(((lo, hi) for lo, hi in runs
                       if any(a < hi and b > lo for a, b in anchors)),
                      (None, None))
        if lo is None:
            return None, None
        if lo <= start + EDGE_TOLERANCE:
            lo = start
        if hi >= end - EDGE_TOLERANCE:
            hi = end
        return lo, hi

    def _narrowed(self, ad: dict, lo: float, hi: float, keep_members: bool) -> dict:
        """Copy of ad narrowed to [lo, hi], with stale edge provenance dropped."""
        piece = dict(ad)
        # A rejection of one piece must not reject the rest on a re-detection.
        if piece.get('_matches_false_positive_correction'):
            piece['_matches_false_positive_correction'] = (
                self._overlaps_false_positive(lo, hi))
        invalidate_tail_provenance(piece, hi)
        if keep_members:
            piece['start'], piece['end'] = lo, hi
            clip_merge_spans(piece, lo, hi)
        # Without surviving members the parent's merge records describe nothing here.
        if not keep_members or not recorded_member_spans(piece):
            piece = carve_fragment(piece, lo, hi)
        invalidate_quote_alignment(piece)
        invalidate_word_timed_edges(piece)
        return piece

    def _split_multi_release_holds(self, ads: list[dict]) -> list[dict]:
        """Give each auto-filed release of one hold its own piece of the marker."""
        # Releases of one hold share its id; rows filed before hold ids share its exact bounds.
        by_bounds, by_id = {}, {}
        for c in self.confirmed_corrections:
            if c.get('auto_filed') and c.get('confirmed_span'):
                by_bounds.setdefault((c['start'], c['end']), []).append(c)
                if c.get('hold_id'):
                    by_id.setdefault(c['hold_id'], []).append(c)
        out = []
        for ad in ads:
            if ad.get('_reviewer_rejected') or ad.get('_user_kept_by_trim'):
                out.append(ad)
                continue
            newest = self._matching_confirmed(ad['start'], ad['end'])
            if newest is None:
                out.append(ad)
                continue
            # Reused by the confirm matching in validate() instead of a second scan.
            ad['_pinned_release_confirm'] = newest
            if not newest.get('auto_filed'):
                out.append(ad)
                continue
            group = {id(c): c for c in [*by_bounds.get((newest['start'], newest['end']), []),
                                        *by_id.get(newest.get('hold_id'), [])]}
            releases = sorted(
                (c for c in group.values()
                 if c['confirmed_span']['start'] < ad['end']
                 and c['confirmed_span']['end'] > ad['start']),
                key=lambda c: c['confirmed_span']['start'])
            if len(releases) == 1:
                ad['_pinned_release_confirm'] = releases[0]
            if len(releases) < 2 or any(
                    a['confirmed_span']['end'] > b['confirmed_span']['start']
                    for a, b in pairwise(releases)):
                out.append(ad)
                continue
            # Cut at each release's end, so the gap before the next stays in one held piece.
            edges = [ad['start'], *(c['confirmed_span']['end'] for c in releases[:-1]), ad['end']]
            keep_members = self._has_unmeasured_pattern_edge(ad)
            for confirm, (lo, hi) in zip(releases, pairwise(edges), strict=True):
                piece = self._narrowed(ad, lo, hi, keep_members=keep_members)
                piece['_pinned_release_confirm'] = confirm
                out.append(piece)
        return out

    def _held_remainders(self, ad: dict, span: dict, seen_start: float,
                         seen_end: float, reason: str) -> list[dict]:
        """The audio an auto-filed confirm trimmed off a hold, kept held."""
        pieces = []
        for lo, hi in ((max(ad['start'], seen_start), span['start']),
                       (span['end'], min(ad['end'], seen_end))):
            if hi - lo < MIN_AD_DURATION:
                continue
            piece = self._narrowed(ad, lo, hi, keep_members=self._has_unmeasured_pattern_edge(ad))
            for key in _REMAINDER_DROPPED_KEYS:
                piece.pop(key, None)
            piece['held_for_review'] = True
            piece['hold_reason'] = reason
            piece['pass2_hold_remainder'] = True
            piece['_skip_pattern_learning'] = True
            _clip_reviewer_proposal(piece)
            pieces.append(piece)
        return pieces

    def _split_estimated_remainders(self, ads: list[dict],
                                    result: ValidationResult) -> list[dict]:
        """Cut what members measured; only the estimate's unmeasured remainder stays held."""
        out = []
        barriers = [(c['start'], c['end']) for c in (
            *false_positive_barriers(self.false_positive_corrections),
            *self._trim_ranges)]
        for ad in ads:
            # Without recorded members the whole span is the estimate; a pass-two
            # ad's original-coords twin cannot follow a split.
            if (not self._has_unmeasured_pattern_edge(ad)
                    or not recorded_member_spans(ad)
                    or ad.get('_confirmed_correction') is not None
                    or '_orig_twin' in ad):
                out.append(ad)
                continue
            measured = measured_member_spans(ad, self.min_cut_confidence,
                                             skip=self._pattern_member_unmeasured)
            spans = [(a, b) for a, b, _ in measured]
            anchors = [(a, b) for a, b, anchor in measured if anchor]
            lo, hi = self._measured_cover(spans, anchors, ad['start'], ad['end'])
            # No run holds independent evidence: the whole span stays one estimate.
            if lo is None:
                out.append(ad)
                continue
            # A template cue snap on an edge is a measurement of that edge.
            snaps = ad.get('cue_snap') or {}
            if is_template_cue(snaps.get('start')):
                lo = ad['start']
            if is_template_cue(snaps.get('end')):
                hi = ad['end']
            # Detection snapped the estimated edges; the edges this split creates snap here.
            lo, hi, split_snaps = self._snap_split_edges(ad, lo, hi, barriers)
            if (lo, hi) == (ad['start'], ad['end']):
                cut = ad
            else:
                remainder_spans = []
                silent = []
                # Each remainder shares an edge with the measured cut by construction.
                for a, b in ((ad['start'], lo), (hi, ad['end'])):
                    if b - a < MIN_AD_DURATION:
                        continue
                    remainder = self._narrowed(ad, a, b, keep_members=False)
                    remainder['_skip_pattern_learning'] = True
                    remainder['_estimated_remainder'] = True
                    remainder['reason'] = (
                        f"{ad.get('reason', 'ad')} (estimated pattern remainder)")
                    # Silence joins the cut only after the measured cut is accepted.
                    if self._silent_remainder(a, b, barriers):
                        silent.append(remainder)
                        continue
                    out.append(remainder)
                    remainder_spans.append(f"{a:.1f}s-{b:.1f}s")
                cut = self._narrowed(ad, lo, hi, keep_members=True)
                if silent:
                    cut['_silent_absorbed'] = silent
                silent_spans = ''.join(f", silent {r['start']:.1f}s-{r['end']:.1f}s"
                                       for r in silent)
                result.corrections.append(
                    f"Split estimated pattern span {ad['start']:.1f}s-"
                    f"{ad['end']:.1f}s at measured {lo:.1f}s-{hi:.1f}s")
                logger.info(
                    f"Split estimated pattern span {ad['start']:.1f}s-"
                    f"{ad['end']:.1f}s: cut {lo:.1f}s-{hi:.1f}s, "
                    f"held {', '.join(remainder_spans) or 'none'}{silent_spans}"
                )
            if split_snaps:
                cut['cue_snap'] = {**(cut.get('cue_snap') or {}), **split_snaps}
            cut.pop('has_estimated_pattern_member', None)
            cut.pop('span_estimated', None)
            cut.pop(HAS_UNPLACED_PATTERN_MEMBER, None)
            cut.pop(PATTERN_EDGE_UNPLACED, None)
            out.append(cut)
        out.sort(key=lambda a: a['start'])
        return out

    def _snap_split_edges(self, ad: dict, lo: float, hi: float,
                          barriers: list[tuple[float, float]]) -> tuple[float, float, dict]:
        """Snap a measured edge inside the estimated span onto a removed break cue beside it.

        Returns (lo, hi, cue_snap records). An edge stays inside the span and never
        crosses a rejected or user-trimmed range.
        """
        cues = self._audio_cue_signals() if self.cue_snap_settings else []
        records = {}
        if not cues:
            return lo, hi, records
        for edge, value, other, inside in (
                ('start', lo, hi, lambda v: v >= ad['start']),
                ('end', hi, lo, lambda v: v <= ad['end'])):
            if value == ad[edge]:
                continue
            snapped = snap_split_edge(edge, value, other, cues, **self.cue_snap_settings)
            if snapped is None or not inside(snapped[0]):
                continue
            a, b = sorted((value, snapped[0]))
            if any(x < b and y > a for x, y in barriers):
                continue
            records[edge] = snapped[1]
            logger.info(f"Cue snap (split {edge}): {value:.3f}s -> {snapped[0]:.3f}s "
                        f"(cue={snapped[1].get('label')}, conf={snapped[1]['cue_confidence']:.2f})")
            if edge == 'start':
                lo = snapped[0]
            else:
                hi = snapped[0]
        return lo, hi, records

    def _audio_cue_signals(self) -> list[AudioSegmentSignal]:
        """Stored audio cue signals as the objects the cue snap reads, built once per analysis."""
        if self._audio_cue_cache is not None:
            return self._audio_cue_cache
        cues = []
        for sig in (self._audio_analysis or {}).get('signals') or []:
            start, end = finite_number(sig.get('start')), finite_number(sig.get('end'))
            confidence = finite_number(sig.get('confidence'))
            if (sig.get('signal_type') == 'audio_cue'
                    and None not in (start, end, confidence)):
                cues.append(AudioSegmentSignal(start, end, 'audio_cue', confidence,
                                               sig.get('details') or {}))
        self._audio_cue_cache = cues
        return cues

    def _measured_extent(self, ad: dict) -> tuple[float, float]:
        """(duration, position) of the ad without the silence it absorbed."""
        lo, hi = learning_bounds(ad)
        position = lo / self.episode_duration if self.episode_duration > 0 else 0
        return hi - lo, position

    @staticmethod
    def _absorb_silent_remainders(ad: dict, silent: list[dict]) -> None:
        """Extend an accepted measured cut over its silent remainders, in place."""
        lo, hi = ad['start'], ad['end']
        for remainder in silent:
            a, b = remainder['start'], remainder['end']
            ad['validation']['flags'].append(
                f"INFO: Silent estimated remainder cut with the ad ({b - a:.1f}s)")
            logger.info(f"Cut silent estimated remainder {a:.1f}s-{b:.1f}s "
                        f"with ad {lo:.1f}s-{hi:.1f}s")
        new_end = max([hi, *(r['end'] for r in silent)])
        invalidate_tail_provenance(ad, new_end)
        ad['start'], ad['end'] = min([lo, *(r['start'] for r in silent)]), new_end
        # learning_bounds derives the measured extent from these, so patterns never grow the silence.
        ad[SILENT_ABSORBED_SPANS] = [{'start': r['start'], 'end': r['end']} for r in silent]
        invalidate_quote_alignment(ad)
        invalidate_word_timed_edges(ad)

    def _silent_remainder(self, start: float, end: float,
                          barriers: list[tuple[float, float]]) -> bool:
        """Whether audio analysis measured the remainder as silence, with no show cue or barrier in it."""
        # Untranscribed audio can be music, so only measured silence counts; no analysis holds.
        analysis = self._audio_analysis or {}
        if any(a < end and b > start for a, b in barriers):
            return False
        for sig in analysis.get('signals') or []:
            if (sig.get('signal_type') == 'audio_cue'
                    and (sig.get('details') or {}).get('role') == AUDIO_CUE_ROLE_NON_AD
                    and sig.get('start', end) < end and sig.get('end', start) > start):
                return False
        lo, hi = start + EDGE_TOLERANCE, end - EDGE_TOLERANCE
        spans = [(a, b) for a, b in ((finite_number(span.get('start')), finite_number(span.get('end')))
                                     for span in analysis.get('silence_spans') or [])
                 if a is not None and b is not None]
        return hi > lo and covered_seconds(spans, lo, hi) >= SILENT_REMAINDER_MIN_COVERAGE * (hi - lo)

    def _accept_confident_over_length(self, ad: dict, duration: float) -> bool:
        """With holds off, an LLM ad above 0.95 raw confidence and within the confirmed cap is cut, not held."""
        raw = ad.get('confidence')
        return (not self.hold_for_review
                and ad.get('detection_stage') in self.EVIDENCE_GATE_STAGES
                and isinstance(raw, (int, float)) and raw > OVER_LENGTH_ACCEPT_CONFIDENCE
                and duration <= self.max_ad_duration_confirmed)

    def _mark_held(self, ad: dict, flags: list[str], reason: str) -> None:
        """Set held_for_review state on the ad dict and append a flag entry."""
        flags.append(_apply_hold(ad, reason))
        # Split remainders keep the same hold_reason; tag the log line only.
        log_reason = reason
        if ad.get('_estimated_remainder'):
            log_reason = f"{reason} (remainder)"
        logger.info(
            f"Holding ad {ad['start']:.1f}s-{ad['end']:.1f}s for review: {log_reason}"
        )

    def _clamp_boundaries(self, ads: list[dict],
                          result: ValidationResult) -> list[dict]:
        """Clamp ad boundaries to the valid range, recording corrections in `result`."""
        for ad in ads:
            # Cue/silence snaps are advisory and may move inward before this validator runs. Measured DAI evidence
            # is not: restore any core portion an automatic snap crossed before the real file-range clamp. A later
            # human-confirmed trim stays authoritative and clips the core in _validate_ad.
            core_start, core_end = dai_core_bounds(ad)
            if core_start is not None:
                if (core_start < ad['start']
                        and not precise_edge(ad, 'start')):
                    result.corrections.append(
                        f"Restored start {ad['start']:.1f}s to measured DAI "
                        f"core {core_start:.1f}s")
                    ad['start'] = core_start
                if (core_end > ad['end']
                        and not precise_edge(ad, 'end')):
                    result.corrections.append(
                        f"Restored end {ad['end']:.1f}s to measured DAI "
                        f"core {core_end:.1f}s")
                    invalidate_tail_provenance(ad, core_end)
                    ad['end'] = core_end

            if ad['start'] < 0:
                original = ad['start']
                ad['start'] = 0
                result.corrections.append(f"Clamped negative start {original:.1f}s to 0")

            if self.episode_duration > 0 and ad['end'] > self.episode_duration:
                original = ad['end']
                ad['end'] = self.episode_duration
                result.corrections.append(
                    f"Clamped end {original:.1f}s to duration {self.episode_duration:.1f}s"
                )
            invalidate_quote_alignment(ad)
            invalidate_word_timed_edges(ad)
            # Merge records written before this clamp must not let the
            # reviewer re-expand an edge past the file.
            file_end = (self.episode_duration if self.episode_duration > 0
                        else math.inf)
            clip_merge_spans(ad, 0.0, file_end)
            # Only the physical episode bounds may truncate measured evidence.
            clip_dai_core_spans(ad, ad['start'], ad['end'])
        return ads

    def _extend_trailing_ad(self, ads: list[dict],
                            result: ValidationResult,
                            max_gap: float = TRAILING_AD_MAX_GAP) -> list[dict]:
        """Extend the last ad to the end of episode if it ends within max_gap seconds (default 30s).

        DAI post-roll ads often end slightly before the actual episode end. Corrections are recorded in `result`.
        """
        if not ads or self.episode_duration <= 0 or not self._has_transcript():
            return ads

        # The tail is the marker that ends last: a piece carved out of a wider marker can start later.
        last_ad = max(ads, key=lambda x: (x['end'], x['start']))

        # A held marker has not been approved for cutting. Extending it could
        # absorb post-gap speech that was not part of the reviewed span.
        if (last_ad.get('_user_kept_by_trim') or last_ad.get('held_for_review')
                or last_ad.get('vad_gap_requires_review')):
            return ads

        if precise_edge(last_ad, 'end'):
            return ads

        gap_to_end = self.episode_duration - last_ad['end']

        # Only extend if gap is positive and within threshold, and nobody speaks in it: the rule
        # covers inserted post-roll tails, not a closing line after the last ad.
        if (0 < gap_to_end <= max_gap and not self._speech_starts_after(last_ad['end'])
                and not self._must_stay_audio(last_ad['end'], self.episode_duration)):
            original_end = last_ad['end']
            last_ad['end'] = self.episode_duration
            # Read by _validate_ad: a pass-2 approval ending here keeps the extension.
            last_ad['_trailing_extended_from'] = original_end
            result.corrections.append(
                f"Extended trailing ad from {original_end:.1f}s to episode end "
                f"({self.episode_duration:.1f}s) - gap was {gap_to_end:.1f}s"
            )
            logger.info(
                f"Extended trailing ad to episode end: {original_end:.1f}s -> "
                f"{self.episode_duration:.1f}s (gap: {gap_to_end:.1f}s)"
            )

        return ads

    def _extend_leading_ad(self, ads: list[dict], result: ValidationResult,
                           max_gap: float = LEADING_AD_MAX_GAP) -> list[dict]:
        """Start the first ad at 0 when it starts within max_gap, speech-free before it, with a transcript and no opening exclusion."""
        if not ads or self.opening_excluded or not self._has_transcript():
            return ads
        first_ad = min(ads, key=lambda x: (x['start'], x['end']))
        # Held and kept markers are skipped as in the trailing rule. A precise start is extended on purpose: it marks the ad's first
        # word, and a pre-roll's music bed plays before it.
        if (first_ad.get('_user_kept_by_trim') or first_ad.get('held_for_review')
                or first_ad.get('vad_gap_requires_review')):
            return ads
        if (0 < first_ad['start'] <= max_gap and not self._speech_starts_before(first_ad['start'])
                and not self._must_stay_audio(0.0, first_ad['start'])):
            original_start = first_ad['start']
            first_ad['start'] = 0.0
            # Read by _validate_ad: a pass-2 approval starting here keeps the extension.
            first_ad['_leading_extended_from'] = original_start
            result.corrections.append(
                f"Extended leading ad from {original_start:.1f}s to episode start")
            logger.info(f"Extended leading ad to episode start: {original_start:.1f}s -> 0.0s")
        return ads

    def _has_transcript(self) -> bool:
        """Whether any segment has text; without one, silence cannot be told from a missing transcript."""
        return any((seg.get('text') or '').strip() for seg in self.segments)

    def _word_starts(self):
        """Start times of transcript words, or of whole segments that carry no word timing."""
        for seg in self.segments:
            if not (seg.get('text') or '').strip():
                continue
            words = [span for span in (timed_span(w) for w in seg.get('words') or []) if span]
            for start, _ in words or [span for span in (timed_span(seg),) if span]:
                yield start

    def _speech_starts_after(self, edge: float) -> bool:
        """Whether a word starts after `edge`, ignoring timing slop."""
        return any(start > edge + SPEECH_SLOP_S for start in self._word_starts())

    def _speech_starts_before(self, edge: float) -> bool:
        """Whether a word starts before `edge`, ignoring timing slop."""
        return any(start < edge - SPEECH_SLOP_S for start in self._word_starts())

    def _has_speech_in_range(self, start: float, end: float) -> bool:
        """Check if any transcript segments contain speech in the given range."""
        if not self.segments:
            return True  # Assume speech if no segments available
        for seg in self.segments:
            seg_start = seg.get('start', 0)
            seg_end = seg.get('end', 0)
            if seg_start < end and seg_end > start:
                text = seg.get('text', '').strip()
                if text and len(text) > 1:
                    return True
        return False

    def _merge_close_ads(self, ads: list[dict], result: ValidationResult,
                         actions_map: dict[str, str] | None = None) -> list[dict]:
        """Merge ads with tiny gaps, recording corrections in `result`.

        actions_map (segment-category -> action) blocks a merge across ads whose categories resolve to
        different actions.
        """
        if len(ads) < 2:
            return ads

        sorted_ads = sorted(ads, key=lambda x: x['start'])
        merged = [sorted_ads[0].copy()]

        def merge_original_twins(last: dict, current: dict) -> None:
            """Keep a pass-two marker's persisted twin aligned with its merge."""
            original = last.get('_orig_twin')
            current_original = current.get('_orig_twin')
            if original is None or current_original is None:
                return
            # The twin's span grows the same way, so it owes the same members.
            note_fold(original, current_original)
            original['start'] = min(original['start'], current_original['start'])
            original['end'] = max(original['end'], current_original['end'])
            drop_stale_reviewer_locks(original)
            if current.get('_measured_split_fragment'):
                original['_measured_split_fragment'] = True

        for current in sorted_ads[1:]:
            last = merged[-1]
            gap = current['start'] - last['end']

            # Pending-review markers are individual human decisions: never merge one with a cut marker or another hold,
            # since either fold can absorb content outside the reviewed span (on an auto-approve recut the marker would
            # outgrow its trimmed confirm so the confirmed_span clamp never fires and trimmed-out audio gets cut). A
            # false-positive match on only one side also blocks the fold (it must keep describing the rejected span),
            # as does a confirmed correction on either marker (a shared one must not authorize adjacent audio).
            if (last.get('_user_kept_by_trim')
                    or current.get('_user_kept_by_trim')
                    or last.get('held_for_review')
                    or current.get('held_for_review')
                    or last.get('vad_gap_requires_review')
                    or current.get('vad_gap_requires_review')
                    or bool(last.get('differential_uncorroborated'))
                    != bool(current.get('differential_uncorroborated'))
                    or bool(last.get('transcript_differential_uncorroborated'))
                    != bool(current.get('transcript_differential_uncorroborated'))
                    or last.get('_pre_dai_restore_confirmed_correction') is not None
                    or current.get('_pre_dai_restore_confirmed_correction') is not None
                    or bool(last.get('_matches_false_positive_correction'))
                    != bool(current.get('_matches_false_positive_correction'))):
                merged.append(current.copy())
                continue

            # Never fold ads whose categories resolve to different actions:
            # a merged span could only be cut or kept as a whole, silently
            # applying one category's action to the other's audio.
            if actions_map is not None:
                a_last = effective_resolved_action(last, actions_map)
                a_cur = effective_resolved_action(current, actions_map)
                if a_last != a_cur:
                    merged.append(current.copy())
                    continue

            # A pattern match keeps its own category and evidence next to a
            # marker of another category (see _merge_detection_results).
            if pattern_match_category_differs(last, current):
                merged.append(current.copy())
                continue

            # Recut path: never fold a previously-cut ad or a reviewer reject
            # into a marker without the same stamp; the fold would decide both
            # spans' fate as one.
            if (bool(last.get('_saved_was_cut')) != bool(current.get('_saved_was_cut'))
                    or bool(last.get('_reviewer_rejected'))
                    != bool(current.get('_reviewer_rejected'))):
                merged.append(current.copy())
                continue

            adjacency_extension = (
                _vad_gap_adjacency_extension_seconds(last)
                + _vad_gap_adjacency_extension_seconds(current)
            )
            # Each marker can satisfy the adjacency-only safety limit on its
            # own. Keep them distinct when their union would evade that cap.
            if adjacency_extension > MAX_ADJACENT_AUTO_EXTENSION_SECONDS:
                merged.append(current.copy())
                continue

            # A gap past a reviewer-locked edge stays in the audio, unless it is a short gap nobody speaks in.
            if gap > 0 and (reviewer_edge_locked(last, 'end')
                            or reviewer_edge_locked(current, 'start')) and not locked_gap_bridgeable(
                    self.segments, last['end'], current['start']):
                merged.append(current.copy())
                continue

            # Small gaps always merge; larger ones only across silence.
            if 0 <= gap and self._gap_merges(last['end'], current['start']):
                mark_distinct_merge(last, current)
                carry_transcript_span(last, current)
                merge_original_twins(last, current)
                _adopt_later_marker_end(last, current)
                if adjacency_extension:
                    last['vad_gap_adjacency_extension_seconds'] = adjacency_extension
                if current.get('reason') and current['reason'] != last.get('reason'):
                    last['reason'] = f"{last.get('reason', '')} + {current['reason']}"
                if current.get('confidence', 0) > last.get('confidence', 0):
                    last['confidence'] = current['confidence']
                if current.get('pattern_defined'):
                    last['pattern_defined'] = True
                if current.get('_measured_split_fragment'):
                    last['_measured_split_fragment'] = True
                result.corrections.append(
                    f"Merged ads with {gap:.1f}s gap" if gap < MERGE_GAP_THRESHOLD
                    else f"Merged ads across {gap:.1f}s silent gap")
            else:
                merged.append(current.copy())

        return merged

    def _check_ad_density(self, result: ValidationResult) -> None:
        """Check overall ad density for suspicious patterns, adding warnings to `result`."""
        if not result.ads or self.episode_duration <= 0:
            return

        # Calculate total ad time (excluding rejected)
        total_ad_time = sum(
            ad['end'] - ad['start'] for ad in result.ads
            if ad.get('validation', {}).get('decision') != Decision.REJECT.value
        )

        ad_percentage = total_ad_time / self.episode_duration

        if ad_percentage > MAX_AD_PERCENTAGE:
            result.warnings.append(
                f"High ad density: {ad_percentage:.1%} of episode "
                f"({total_ad_time:.0f}s of {self.episode_duration:.0f}s)"
            )

        # Check ads per 5-minute window
        for window_start in range(0, int(self.episode_duration), 300):
            window_end = min(window_start + 300, int(self.episode_duration))
            ads_in_window = sum(
                1 for ad in result.ads
                if ad['start'] >= window_start and ad['start'] < window_end
                and ad.get('validation', {}).get('decision') != Decision.REJECT.value
            )
            if ads_in_window > MAX_ADS_PER_5MIN:
                result.warnings.append(
                    f"Multiple ads ({ads_in_window}) in window "
                    f"{window_start // 60}-{window_end // 60} min"
                )
