"""Marker-dict bookkeeping shared by the detector, validator, and reviewer."""
import copy
import hashlib
import json
import logging
import math
import uuid
from bisect import bisect_left, bisect_right
from collections.abc import Callable
from itertools import accumulate, pairwise

from config import (AD_CATEGORIES, CONFIRM_AUDIO_DURATION_TOLERANCE_SECONDS,
                    CORRECTION_MATCH_MIN_COVERAGE, CUE_MATCH_STAGE,
                    DESCRIPTION_CHAPTER_STAGE, EDGE_TOLERANCE,
                    HOLD_REASON_CUE_LOW_CONFIDENCE, HOLD_REASON_CUE_TEMPLATE_UNPROVEN, HOLD_REASON_NO_CUE,
                    HOLD_REASON_REVIEWER_REJECT_CONFLICT,
                    MERGE_GAP_THRESHOLD, RECUT_PRESERVED_HOLD_REASONS, REPEAT_STAGE, SEGMENT_CATEGORIES,
                    finite_number, measured_evidence, pass2_may_release,
                    is_keep_like, is_pending_review, repair_segment_category)
from utils.community_tags import PATTERN_SOURCE_LOCAL, PATTERN_SOURCE_SPONSORBLOCK
from utils.constants import EpisodeStatus
from utils.correction_guard import MIN_CORRECTION_SPAN_S
from utils.time import overlap_ratio

logger = logging.getLogger(__name__)


# DAI core: the region measured as differing across fetches; it answers whether the audio is an ad.
# DAI probes: sub-windows where correlation was computed; they answer whether an edge is measured.
# Read both only through dai_core_spans/dai_core_bounds and dai_probe_spans.
DAI_CORE_SPANS = 'dai_core_spans'
DAI_PROBE_SPANS = 'dai_probe_spans'
# Upstream transcript gap a transcript_differential marker came from.
TRANSCRIPT_SPAN = 'transcript_span'
TRANSCRIPT_DIFF_FLAG = 'transcript_differential_uncorroborated'
# Silence cut with an accepted measured ad; not part of its measured extent.
SILENT_ABSORBED_SPANS = 'silent_absorbed_spans'
# Probe geometry shared with differential_fetcher._probe_block.
DAI_PROBE_LEAD_S = 0.5
DAI_PROBE_REF_S = 4.0

NO_AUDIO_CORROBORATION = 'none'

COVERAGE_GAP_TOLERANCE = 3.0


def invalidate_tail_provenance(marker: dict, new_end: float) -> None:
    """Drop tail-growth eligibility when a stage selects a new end.

    Tail provenance describes how the current edge was reached; a newly selected end must
    earn any later sonic-tail extension from fresh evidence.
    """
    if marker.get('end') != new_end:
        marker.pop('end_extended_by_content', None)
        marker.pop('tail_splice_snap', None)


def is_sponsorblock_marker(marker: dict | None) -> bool:
    """True for a marker the SponsorBlock lookup produced."""
    marker = marker or {}
    return marker.get('source') == 'sponsorblock' or marker.get('detection_stage') == 'sponsorblock'


def learned_pattern_source(marker: dict | None) -> str:
    """The ad_patterns.source for a pattern learned from this marker."""
    return PATTERN_SOURCE_SPONSORBLOCK if is_sponsorblock_marker(marker) else PATTERN_SOURCE_LOCAL


def positive_duration(value) -> float | None:
    """Value as a positive finite float, or None."""
    number = finite_number(value)
    return number if number is not None and number > 0 else None


def timed_span(unit: dict) -> tuple[float, float] | None:
    """(start, end) of a timed word or segment, or None unless both edges are finite and ordered."""
    lo, hi = finite_number(unit.get('start')), finite_number(unit.get('end'))
    return (lo, hi) if lo is not None and hi is not None and hi >= lo else None


def speech_units(segments) -> list[tuple[float, float]]:
    """(start, end) of every timed word, or of the segment when it has none."""
    units = []
    for seg in segments or []:
        words = [span for span in (timed_span(w) for w in seg.get('words') or []) if span]
        units.extend(words or [span for span in (timed_span(seg),) if span])
    return units


SPEECH_SLOP_S = 0.25  # seconds; word timing slop at a gap's edges


def locked_gap_bridgeable(segments, start, end) -> bool:
    """Whether a short, speech-free gap beside a locked edge may be cut."""
    if not 0 < end - start < MERGE_GAP_THRESHOLD:
        return False
    spoken = [seg for seg in segments or [] if (seg.get('text') or '').strip()]
    return bool(spoken) and not any(
        lo < end - SPEECH_SLOP_S and hi > start + SPEECH_SLOP_S for lo, hi in speech_units(spoken))


class TimedWords:
    """A transcript's timed word spans in input order, shared by the word-edge lookups."""

    def __init__(self, segments):
        spans = (timed_span(w) for seg in segments or [] for w in seg.get('words') or [])
        self.spans = [span for span in spans if span]
        self._straddle_index = None

    def straddling(self, value: float, tol: float) -> tuple[float, float] | None:
        """First word, in input order, starting before value - tol and ending after value + tol."""
        if self._straddle_index is None:
            starts = [lo for lo, _hi in self.spans]
            ordered = all(a <= b for a, b in pairwise(starts))
            max_ends = list(accumulate((hi for _lo, hi in self.spans), max)) if ordered else None
            self._straddle_index = (starts, max_ends)
        starts, max_ends = self._straddle_index
        if max_ends is None:
            return next(((lo, hi) for lo, hi in self.spans
                         if lo < value - tol and hi > value + tol), None)
        # The first word ending past the edge straddles it if it also starts before it.
        first = bisect_right(max_ends, value + tol)
        return self.spans[first] if first < bisect_left(starts, value - tol) else None


def quote_edge_valid(marker: dict, edge: str) -> bool:
    quote_time = finite_number(marker.get(f'quote_{edge}'))
    edge_time = finite_number(marker.get(edge))
    return bool(marker.get(f'quote_aligned_{edge}')
                and quote_time is not None and edge_time is not None
                and abs(quote_time - edge_time) <= EDGE_TOLERANCE)


def invalidate_quote_alignment(marker: dict) -> None:
    for edge in ('start', 'end'):
        if marker.get(f'quote_aligned_{edge}') and not quote_edge_valid(marker, edge):
            marker.pop(f'quote_aligned_{edge}', None)
            marker.pop(f'quote_{edge}', None)


def word_timed_edge_valid(marker: dict, edge: str) -> bool:
    timed = finite_number(marker.get(f'word_timed_{edge}'))
    current = finite_number(marker.get(edge))
    return timed is not None and current is not None and abs(timed - current) <= EDGE_TOLERANCE


def inherit_edge(target: dict, source: dict, edge: str) -> None:
    """Move target's edge to source's, taking source's valid quote and word-timed provenance."""
    if quote_edge_valid(source, edge):
        target[f'quote_aligned_{edge}'] = source[f'quote_aligned_{edge}']
        target[f'quote_{edge}'] = source[f'quote_{edge}']
    if word_timed_edge_valid(source, edge):
        target[f'word_timed_{edge}'] = source[f'word_timed_{edge}']
    target[edge] = source[edge]


def invalidate_word_timed_edges(marker: dict) -> None:
    for edge in ('start', 'end'):
        if (f'word_timed_{edge}' in marker
                and not word_timed_edge_valid(marker, edge)):
            marker.pop(f'word_timed_{edge}', None)


def is_reviewer_rejected(marker: dict) -> bool:
    """Whether the reviewer rejected this marker outright (no hold)."""
    # was_cut is ignored so a reject wrongly saved as cut repairs on the next recut.
    return (marker.get('reviewer_verdict') == 'reject'
            and marker.get('source') == 'reviewer'
            and not marker.get('held_for_review'))


def covering_confirm(start, end, confirmed, *, where=None,
                     prefer_confirmed_span=False) -> dict | None:
    """First (newest) confirm covering >= CORRECTION_MATCH_MIN_COVERAGE of the range.

    Tests the original and confirmed_span; prefer_confirmed_span uses only the confirmed_span
    when present, so a stale wide original cannot match.
    """
    if start is None or end is None or end - start < 0.001:
        return None
    for corr in confirmed or []:
        if where is not None and not where(corr):
            continue
        span = corr.get('confirmed_span')
        for s in ((span or corr,) if prefer_confirmed_span else (corr, span)):
            if s and overlap_ratio(s['start'], s['end'], start, end) >= CORRECTION_MATCH_MIN_COVERAGE:
                return corr
    return None


def auto_confirm_releases(corr: dict, hold_reason) -> bool:
    """Whether an auto-filed confirm releases a hold: only one filed for the same hold reason."""
    return bool(corr.get('auto_filed')) and corr.get('hold_reason') == hold_reason


def user_confirms(confirmed: list[dict] | None) -> list[dict]:
    """The confirms and boundary adjustments a user filed, without pass-2 auto-filed ones."""
    return [c for c in confirmed or [] if not c.get('auto_filed')]


def confirm_audio_changed(corr: dict, episode_duration: float | None) -> bool:
    """True when a confirm's recorded download duration differs from the current audio beyond tolerance."""
    saved_duration = finite_number(corr.get('audio_duration'))
    current_duration = finite_number(episode_duration)
    return (saved_duration is not None and saved_duration > 0
            and current_duration is not None and current_duration > 0
            and abs(saved_duration - current_duration) > CONFIRM_AUDIO_DURATION_TOLERANCE_SECONDS)


def fresh_confirms(confirmed: list[dict] | None, episode_duration: float | None) -> list[dict]:
    """Confirmed corrections whose recorded audio duration still matches (or is unknown)."""
    return [c for c in confirmed or [] if not confirm_audio_changed(c, episode_duration)]


def explicit_override(marker: dict, confirmed: list[dict]) -> bool:
    """Whether a user (not auto-filed) confirm or boundary adjustment covers the marker."""
    return covering_confirm(marker['start'], marker['end'], user_confirms(confirmed)) is not None


def _reject_released_by_pass2(marker: dict, confirmed: list[dict]) -> bool:
    """Whether this reject was a hold that pass 2 corroborated and its auto-filed confirm released.

    A hold closed before the release applied was never cut, so its reject stands."""
    return (bool(marker.get('pass2_corroborated')) and not is_auto_closed(marker)
            and covering_confirm(
                marker['start'], marker['end'], confirmed, prefer_confirmed_span=True,
                where=lambda c: auto_confirm_releases(c, HOLD_REASON_REVIEWER_REJECT_CONFLICT)) is not None)


def reviewer_reject_stands(marker: dict, confirmed: list[dict]) -> bool:
    """Whether a reviewer reject survives: a user confirm or adjustment lifts it, or the pass-2 release of its hold."""
    return (is_reviewer_rejected(marker) and not explicit_override(marker, confirmed)
            and not _reject_released_by_pass2(marker, confirmed))


def reject_barriers(markers: list[dict], confirmed: list[dict]) -> list[dict]:
    """Standing reviewer-reject spans minus every user (not auto-filed) confirm or adjustment interval."""
    user = [(c.get('confirmed_span') or c) for c in user_confirms(confirmed)]
    rejects = [m for m in markers or [] if reviewer_reject_stands(m, confirmed)]
    return [{'start': lo, 'end': hi} for r in rejects
            for lo, hi in subtract_spans([(r['start'], r['end'])],
                                         [(s['start'], s['end']) for s in user])]


def added_spans(corr: dict) -> list[tuple[float, float]]:
    """The seconds a user's adjustment approved outside the ad's detected bounds."""
    span = corr.get('confirmed_span')
    if not isinstance(span, dict):
        return []
    bounds = [finite_number(v) for v in (span.get('start'), span.get('end'),
                                         corr.get('start'), corr.get('end'))]
    if None in bounds:
        return []
    lo, hi, start, end = bounds
    return subtract_spans([(lo, hi)] if hi > lo else [], [(start, end)])


def other_added_spans(corr: dict, confirmed: list[dict]) -> list[tuple[float, float]]:
    """Seconds added by user adjustments other than corr, whichever was saved last."""
    return [s for c in user_confirms(confirmed) if c is not corr for s in added_spans(c)]


def release_false_positives(false_positives: list[dict] | None, confirmed: list[dict] | None) -> list[dict]:
    """False positives tagged with 'released': seconds a user adjustment added to another ad.

    A false positive saved after the adjustment that lies wholly inside the added seconds keeps them."""
    adjustments = [(c.get('id'), added) for c in user_confirms(confirmed) if (added := added_spans(c))]
    out = []
    for fp in false_positives or []:
        released = []
        for adj_id, added in adjustments:
            later = isinstance(fp.get('id'), int) and isinstance(adj_id, int) and fp['id'] > adj_id
            for lo, hi in added:
                if later and lo <= fp['start'] and fp['end'] <= hi:
                    continue
                if min(hi, fp['end']) > max(lo, fp['start']):
                    released.append((max(lo, fp['start']), min(hi, fp['end'])))
        out.append({**fp, 'released': [list(r) for r in merge_runs(released)]} if released else fp)
    return out


def false_positive_barriers(false_positives: list[dict] | None) -> list[dict]:
    """Audio each false positive keeps out of the cut: its span minus the seconds released to an adjustment."""
    return [{'start': lo, 'end': hi} for fp in false_positives or []
            for lo, hi in subtract_spans([(fp['start'], fp['end'])], fp.get('released') or [])]


def false_positive_dismisses(fp: dict, start: float, end: float, threshold: float) -> bool:
    """Whether a false positive dismisses a marker: covers it and the marker is not only released seconds."""
    return (overlap_ratio(fp['start'], fp['end'], start, end) >= threshold
            and bool(subtract_spans([(start, end)], fp.get('released') or [])))


# Holds the operator opted a feed into (cue gating, cue-only safety); closing them would undo that choice.
NEVER_CLOSE_HOLD_REASONS = frozenset({
    HOLD_REASON_NO_CUE, HOLD_REASON_CUE_TEMPLATE_UNPROVEN, HOLD_REASON_CUE_LOW_CONFIDENCE,
})


def stored_hold_reason(marker: dict) -> str | None:
    """The reason of a pending hold, or of a hold that was closed automatically."""
    if marker.get('held_for_review'):
        return marker.get('hold_reason')
    return marker.get('closed_hold_reason')


def is_auto_closed(marker: dict) -> bool:
    """A hold closed automatically because holding is off: uncut and never reviewed."""
    return bool(marker.get('closed_hold_reason')) and not marker.get('was_cut', True)


def _hold_stays_open(marker: dict, false_positives, confirmed) -> bool:
    """Whether a pending hold must outlive the hold_for_review setting being off."""
    start, end = marker.get('start'), marker.get('end')
    if (not isinstance(start, (int, float)) or not isinstance(end, (int, float))
            or marker.get('approved') or marker.get('feed_cap_hold')
            or marker.get('hold_reason') in NEVER_CLOSE_HOLD_REASONS):
        return True
    # The approved span decides; a trimmed confirm's wider original must not keep the trimmed-off piece open.
    if covering_confirm(start, end, confirmed, prefer_confirmed_span=True) is not None:
        return True
    return any(overlap_ratio(fp['start'], fp['end'], start, end) >= CORRECTION_MATCH_MIN_COVERAGE
               for fp in false_positives)


def close_holds(markers, corrections=((), ())) -> int:
    """Close pending holds in place as uncut markers; corrections is (false_positives, confirmed)."""
    false_positives, confirmed = corrections or ((), ())
    closed = 0
    for marker in markers or []:
        if not is_pending_review(marker) or _hold_stays_open(marker, false_positives or (), confirmed or ()):
            continue
        marker['closed_hold_reason'] = marker.pop('hold_reason', None) or 'unknown'
        marker.update(held_for_review=False, was_cut=False)
        closed += 1
    return closed


def finalize_holds(markers, corrections, hold_for_review: bool, tag: str = '') -> int:
    """Close pending holds when the feed does not hold for review; returns how many closed."""
    closed = 0 if hold_for_review else close_holds(markers, corrections)
    if closed:
        logger.info(f"{tag} Closed {closed} held detection(s) as not cut (hold for review is off)".strip())
    return closed


def recut_hold_stands(marker: dict, confirmed: list[dict]) -> bool:
    """Whether a pending or closed reviewer or cut-share hold survives a recut."""
    reason = stored_hold_reason(marker)
    if (reason is None or marker.get('was_cut')
            or reason not in RECUT_PRESERVED_HOLD_REASONS or explicit_override(marker, confirmed)):
        return False
    return not (pass2_may_release({**marker, 'hold_reason': reason}) and covering_confirm(
        marker['start'], marker['end'], confirmed,
        where=lambda c: auto_confirm_releases(c, reason)) is not None)


def reviewer_edge_locked(marker: dict, edge: str) -> bool:
    """Whether a reviewer-validated bound forbids widening this edge."""
    locked = finite_number(marker.get(f'reviewer_locked_{edge}'))
    current = finite_number(marker.get(edge))
    if locked is None or current is None:
        return False
    if edge == 'start':
        return current >= locked - EDGE_TOLERANCE
    return current <= locked + EDGE_TOLERANCE


def precise_edge(marker: dict, edge: str) -> bool:
    """Whether a quote, word timing, or reviewer lock pins this edge."""
    return (quote_edge_valid(marker, edge) or word_timed_edge_valid(marker, edge)
            or reviewer_edge_locked(marker, edge))


def set_reviewer_locks(marker: dict, edges) -> None:
    """Lock the named edges at their current values and clear the others."""
    for edge in ('start', 'end'):
        marker.pop(f'reviewer_locked_{edge}', None)
    for edge in edges:
        marker[f'reviewer_locked_{edge}'] = marker[edge]


def drop_stale_reviewer_locks(marker: dict) -> None:
    """Drop a reviewer lock whose edge a merge has widened past."""
    for edge in ('start', 'end'):
        if f'reviewer_locked_{edge}' in marker and not reviewer_edge_locked(marker, edge):
            marker.pop(f'reviewer_locked_{edge}', None)


# Both-edges tolerance for treating two markers as the same span. Matches
# find_marker_in_list, the reject path, and the review listing, so every
# consumer agrees on what one span means.
BOUNDS_TOLERANCE_S = 0.5


def spans_match(a_start, a_end, b_start, b_end,
                tol: float = BOUNDS_TOLERANCE_S) -> bool:
    """Both edges within tol seconds."""
    if a_start is None or a_end is None or b_start is None or b_end is None:
        return False
    return abs(a_start - b_start) <= tol and abs(a_end - b_end) <= tol


def find_marker_in_list(markers, start, end, tol: float = BOUNDS_TOLERANCE_S):
    """Bounds match within tolerance against an already-loaded marker list."""
    for marker in markers or []:
        if spans_match(marker.get('start'), marker.get('end'), start, end, tol):
            return marker
    return None


HELD_WINDOW_TOLERANCE_S = 0.5


def held_window_blockers(markers, marker, default_was_cut, blocked_spans=()):
    """Spans a held marker's edges may not move into: decided neighbours and not-an-ad spans."""
    blockers = [(b['start'], b['end']) for b in blocked_spans or ()]
    for other in markers or ():
        if other is marker:
            continue
        o_start, o_end = finite_number(other.get('start')), finite_number(other.get('end'))
        if o_start is None or o_end is None:
            continue
        if (other.get('was_cut', default_was_cut) or other.get('approved')
                or is_keep_like(other.get('action_applied'))
                or (other.get('validation') or {}).get('decision') == 'REJECT'):
            blockers.append((o_start, o_end))
    return blockers


def _clamp_to_blockers(lo, hi, base_start, base_end, blockers):
    """lo/hi stopped at blockers past each edge, including blockers that overlap an edge."""
    for b_start, b_end in blockers:
        if b_start < base_start:
            lo = max(lo, min(b_end, base_start))
        if b_end > base_end:
            hi = min(hi, max(b_start, base_end))
    return lo, hi


def held_marker_window(markers, marker, episode_duration, default_was_cut,
                       proposal=None, blocked_spans=(), widen_s=0.0):
    """(min, max) seconds a human may set a held marker's edges to: the span (with a usable reviewer proposal)
    +/- tolerance, or widened by widen_s; decided, kept or blocked neighbours and the episode stop it."""
    cur_start, cur_end = float(marker['start']), float(marker['end'])
    base_start, base_end = cur_start, cur_end
    if widen_s > 0:
        for key, pick in (('reviewer_original_start', min), ('reviewer_original_end', max)):
            value = finite_number(marker.get(key))
            if value is not None:
                if key.endswith('start'):
                    base_start = pick(base_start, value)
                else:
                    base_end = pick(base_end, value)
    lo, hi = base_start - widen_s, base_end + widen_s
    if proposal is not None:
        lo, hi = min(lo, proposal[0]), max(hi, proposal[1])
    lo -= HELD_WINDOW_TOLERANCE_S
    hi += HELD_WINDOW_TOLERANCE_S
    # With widening off, the +/-0.5 s tolerance is not limited by neighbours; the proposal already stops at them.
    if widen_s > 0:
        blockers = held_window_blockers(markers, marker, default_was_cut, blocked_spans)
        lo, hi = _clamp_to_blockers(lo, hi, base_start, base_end, blockers)

    lo = max(lo, 0.0)
    if episode_duration and episode_duration > 0:
        hi = min(hi, float(episode_duration))
    return min(lo, cur_start), max(hi, cur_end)


def _proposal_overlaps(p_start, p_end, start, end):
    """True when a numeric proposal span overlaps [start, end]."""
    return (isinstance(p_start, (int, float)) and isinstance(p_end, (int, float))
            and p_end > p_start and p_end > start and p_start < end)


def usable_reviewer_proposal(marker, start, end, cap, blockers=(), duration=None):
    """A held marker's reviewer proposal clipped to what a human may confirm, else None."""
    # A hold stamps the raw proposal, which never passed the reviewer's clamp.
    p_start = marker.get('reviewer_proposed_start')
    p_end = marker.get('reviewer_proposed_end')
    if not _proposal_overlaps(p_start, p_end, start, end):
        return None
    p_start, p_end = _clamp_to_blockers(float(p_start), float(p_end), start, end, blockers)
    p_start = max(p_start, 0.0)
    if duration:
        p_end = min(p_end, float(duration))
    # An edge cut deep into the marker means the reviewer called that audio content: no proposal.
    if p_start > start + cap or p_end < end - cap:
        return None
    # A widening edge past the cap falls back to the marker's own edge.
    if p_start < start - cap:
        p_start = float(start)
    if p_end > end + cap:
        p_end = float(end)
    if p_end - p_start < MIN_CORRECTION_SPAN_S or (p_start == start and p_end == end):
        return None
    return p_start, p_end


def held_review_proposal(episode, markers, marker, false_positive_spans, cap):
    """The reviewer proposal a human may confirm on a held marker (clipped at neighbours), else None."""
    blockers = held_window_blockers(
        markers, marker, episode.get('status') == EpisodeStatus.PROCESSED,
        false_positive_spans)
    return usable_reviewer_proposal(
        marker, float(marker['start']), float(marker['end']), cap, blockers,
        finite_number(episode.get('original_duration')))


def held_review_window(episode, markers, marker, false_positive_spans, widen_s, cap):
    """(min, max) a human may set a held marker's edges to, for both the corrections validator and allowedBounds."""
    proposal = held_review_proposal(episode, markers, marker, false_positive_spans, cap)
    return held_marker_window(
        markers, marker, episode.get('original_duration'),
        episode.get('status') == EpisodeStatus.PROCESSED,
        proposal=proposal, blocked_spans=false_positive_spans,
        widen_s=widen_s)


def _valid_spans(marker: dict, key: str, extra_field: str | None = None,
                 optional_fields: tuple = ()) -> list[dict]:
    """Well-formed {start, end} spans under `key`, plus extra and present optional fields."""
    raw_spans = marker.get(key)
    if not isinstance(raw_spans, list):
        return []
    spans = []
    for raw in raw_spans:
        if not isinstance(raw, dict):
            continue
        start = finite_number(raw.get('start'))
        end = finite_number(raw.get('end'))
        if start is not None and end is not None and end > start:
            span = {'start': start, 'end': end}
            if extra_field is not None:
                span[extra_field] = raw.get(extra_field)
            span.update((f, raw[f]) for f in optional_fields if f in raw)
            spans.append(span)
    return spans


def _clip_spans(marker: dict, key: str, spans: list[dict], start: float,
                end: float, keep_empty: bool = False) -> None:
    """Store `spans` under `key` clipped into [start, end], dropping collapsed
    ones; `keep_empty` writes an empty list instead of removing the key."""
    if keep_empty and key not in marker:
        return
    clipped = []
    for span in spans:
        lo = max(start, span['start'])
        hi = min(end, span['end'])
        if hi > lo:
            span['start'], span['end'] = lo, hi
            clipped.append(span)
    if clipped or keep_empty:
        marker[key] = clipped
    else:
        marker.pop(key, None)


def _valid_dai_core_spans(marker: dict) -> list[dict[str, float]]:
    """Normalized measured DAI spans from a marker."""
    return _valid_spans(marker, DAI_CORE_SPANS)


def dai_probe_window(start: float, end: float) -> tuple[float, float]:
    """Window the fetcher correlates inside one differential block."""
    ref = min(DAI_PROBE_REF_S, end - start)
    lead = start + min(DAI_PROBE_LEAD_S, (end - start) - ref)
    return lead, lead + ref


def _normalize_legacy_probes(marker: dict) -> None:
    """Record probe spans on a marker saved before DAI probes existed: each core span's leading window."""
    if isinstance(marker.get(DAI_PROBE_SPANS), list):
        return
    probes = [{'start': s['start'],
               'end': min(s['end'], s['start'] + DAI_PROBE_LEAD_S
                          + min(DAI_PROBE_REF_S, s['end'] - s['start']))}
              for s in _valid_dai_core_spans(marker)]
    if probes:
        marker[DAI_PROBE_SPANS] = probes


def _expand_legacy_partial_cut(marker: dict) -> list[dict]:
    """Carved fragments for a marker saved with partial_cut_spans; [marker] otherwise."""
    covered = [(s['start'], s['end']) for s in _valid_spans(marker, 'partial_cut_spans')]
    marker.pop('partial_cut_spans', None)
    start, end = finite_number(marker.get('start')), finite_number(marker.get('end'))
    # A pending marker stays whole: carving would multiply pending counts and holds.
    if (marker.get('was_cut') or is_pending_review(marker) or not covered
            or start is None or end is None):
        return [marker]
    return carve_partly_cut(marker, start, end, covered) or [marker]


def ensure_hold_id(marker: dict) -> None:
    """Give a held marker a stable identity once; copies and carved fragments keep it."""
    if marker.get('held_for_review') and not marker.get('hold_id'):
        marker['hold_id'] = uuid.uuid4().hex[:12]


def _legacy_hold_id(marker: dict) -> str:
    """Derive a hold id from bounds and reason so repeated loads agree until it is saved."""
    key = f"{marker.get('start') or 0.0:.2f}-{marker.get('end') or 0.0:.2f}-{marker.get('hold_reason')}"
    return hashlib.sha1(key.encode(), usedforsecurity=False).hexdigest()[:12]


def normalize_loaded_markers(markers: list) -> list:
    """Bring persisted markers up to the current shape in place; returns the list."""
    expanded = []
    for marker in markers:
        if (isinstance(marker, dict) and marker.get('held_for_review')
                and not marker.get('hold_id')):
            marker['hold_id'] = _legacy_hold_id(marker)
        if not isinstance(marker, dict) or (
                DAI_CORE_SPANS not in marker and 'partial_cut_spans' not in marker):
            expanded.append(marker)
            continue
        _normalize_legacy_probes(marker)
        expanded.extend(_expand_legacy_partial_cut(marker))
    markers[:] = expanded
    return markers


def parse_ad_markers(raw) -> list[dict] | None:
    """Parsed and normalized ad_markers_json; None when absent, unreadable or not a list."""
    if not raw:
        return None
    try:
        markers = json.loads(raw)
    except (TypeError, ValueError):
        return None
    if not isinstance(markers, list):
        return None
    return normalize_loaded_markers(markers)


def normalize_sponsor_key(name: str) -> str:
    """The form sponsor names are compared in: stripped and lowercased."""
    return name.strip().lower()


def extract_marker_refs(markers) -> set[tuple[str, str]]:
    """Distinct ('pattern', id) and ('sponsor', stripped lowercase name) pairs named anywhere in parsed markers."""
    refs = set()
    stack = [markers]
    while stack:
        node = stack.pop()
        if isinstance(node, list):
            stack.extend(node)
        elif isinstance(node, dict):
            pattern_id, sponsor = node.get('pattern_id'), node.get('sponsor')
            if isinstance(pattern_id, int) and not isinstance(pattern_id, bool):
                refs.add(('pattern', str(pattern_id)))
            if isinstance(sponsor, str) and sponsor.strip():
                refs.add(('sponsor', normalize_sponsor_key(sponsor)))
            stack.extend(v for v in node.values() if isinstance(v, (list, dict)))
    return refs


def dai_core_spans(marker: dict) -> list[tuple[float, float]]:
    """(start, end) of a marker's measured DAI regions."""
    return [(s['start'], s['end']) for s in _valid_dai_core_spans(marker)]


def dai_probe_spans(marker: dict) -> list[tuple[float, float]]:
    """(start, end) windows of a marker's DAI regions that were measured."""
    return [(s['start'], s['end']) for s in _valid_spans(marker, DAI_PROBE_SPANS)]


def merge_dai_core_spans(target: dict, other: dict) -> None:
    """Carry measured DAI regions through a marker merge."""
    spans = _valid_dai_core_spans(target) + _valid_dai_core_spans(other)
    if not spans:
        return
    probes = _valid_spans(target, DAI_PROBE_SPANS) + _valid_spans(other, DAI_PROBE_SPANS)
    target[DAI_CORE_SPANS] = [{'start': lo, 'end': hi} for lo, hi in merge_runs(
        [(s['start'], s['end']) for s in spans], gap=EDGE_TOLERANCE)]
    target[DAI_PROBE_SPANS] = sorted(probes, key=lambda span: span['start'])


def silent_absorbed_spans(marker: dict) -> list[tuple[float, float]]:
    """(start, end) of the silence an accepted cut absorbed."""
    return [(s['start'], s['end']) for s in _valid_spans(marker, SILENT_ABSORBED_SPANS)]


def clip_dai_core_spans(marker: dict, start: float, end: float) -> None:
    """Clip a marker's DAI evidence and absorbed silence to a newly split/clamped range."""
    _clip_spans(marker, SILENT_ABSORBED_SPANS, _valid_spans(marker, SILENT_ABSORBED_SPANS),
                start, end)
    core = _valid_dai_core_spans(marker)
    _clip_spans(marker, DAI_CORE_SPANS, core, start, end)
    if DAI_CORE_SPANS in marker:
        _clip_spans(marker, DAI_PROBE_SPANS, _valid_spans(marker, DAI_PROBE_SPANS),
                    start, end, keep_empty=True)
    else:
        marker.pop(DAI_PROBE_SPANS, None)


def span_bounds(spans) -> tuple[float | None, float | None]:
    """Outer bounds of a span list, None/None when it holds nothing."""
    if not spans:
        return None, None
    return min(s['start'] for s in spans), max(s['end'] for s in spans)


def dai_core_bounds(marker: dict) -> tuple[float | None, float | None]:
    """Return the outer bounds of measured DAI evidence, if present."""
    return span_bounds(_valid_dai_core_spans(marker))

# Stages whose spans carry alignment-derived padding (especially tails), so the reviewer may
# trim them; every other stage is protected inside a merge (a duration-estimated text-pattern
# span protects only its matched text). A blacklist so unknown future stages stay protected.
UNPROTECTED_MEMBER_STAGES = frozenset({'dai_differential', 'vad_gap'})

# LLM- or heuristic-derived edges carry trimmable padding, so a proposal need only overlap such
# a member. Every other stage is measured (fingerprint, cue_pair, text_pattern, manual) and must
# stay covered (a duration-estimated text-pattern span only over its matched text).
COARSE_MEMBER_STAGES = frozenset({
    'claude', 'first_pass', 'verification', 'verification_miss',
    'heuristic_preroll', 'heuristic_postroll', 'language',
    # Complement of an LLM content label, so its edges are as coarse as the
    # label's.
    'keep_content',
})

# Heuristic roll guesses: their far edge is an estimate, so they are no independent evidence of a span.
ROLL_GUESS_STAGES = frozenset({'heuristic_preroll', 'heuristic_postroll'})

MERGED_MEMBER_SPANS = 'merged_member_spans'
# The marker's or member's own text-pattern span has an edge no phrase placed.
PATTERN_EDGE_UNPLACED = 'pattern_edge_unplaced'
# A text-pattern span that is only the matched phrase: 'start' or 'end' names the edge nothing placed.
PATTERN_OPEN_EDGE = 'pattern_open_edge'
# Some folded member had an unplaced edge; survives every merge.
HAS_UNPLACED_PATTERN_MEMBER = 'has_unplaced_pattern_member'
# Stages whose member spans name the pattern that produced them.
PATTERN_MEMBER_STAGES = frozenset({'fingerprint', 'text_pattern'})
# Every detection stage folded into a marker, including those that leave no member span.
MERGED_STAGES = 'merged_stages'

# Per-member evidence recorded at merge time, before merges move the edges.
_MEMBER_FIELDS = ('confidence', 'precise_start', 'precise_end',
                  'fingerprint_match_start', 'fingerprint_match_end',
                  'fingerprint_similarity', 'fingerprint_coverage',
                  'span_estimated', PATTERN_EDGE_UNPLACED, PATTERN_OPEN_EDGE, 'pattern_id', 'sponsor', 'category')

# Stages measured from audio or matched transcript text, not proposed by a model.
# dai_differential is not one: a cross-fetch diff earns the Inserted ads override row
# but never outranks a reviewer reject by itself.
MEASURED_EVIDENCE_STAGES = frozenset({
    'fingerprint', 'cue_pair', CUE_MATCH_STAGE, 'text_pattern', 'manual',
})

# Span-specific merge bookkeeping a split fragment must drop. MERGED_STAGES stays: stage evidence is not span-specific.
_MERGE_BOOKKEEPING_KEYS = ('merged_distinct_ads', 'merged_protected_start',
                           'merged_protected_end', MERGED_MEMBER_SPANS)


def _protected_bounds(marker: dict) -> tuple[float | None, float | None]:
    """Protected span one merge member contributes: its own recorded union
    when it was merged before, its span when its stage is anchored, else
    None/None."""
    if 'merged_protected_start' in marker:
        return (marker['merged_protected_start'],
                marker.get('merged_protected_end'))
    if marker.get('detection_stage') not in UNPROTECTED_MEMBER_STAGES:
        return marker['start'], marker['end']
    return None, None


def drop_closed_open_edge(marker: dict) -> None:
    """Clear PATTERN_OPEN_EDGE once a merge moved that edge past the matched phrase."""
    edge = marker.get(PATTERN_OPEN_EDGE)
    if not edge:
        return
    phrase = finite_number(marker.get('text_start' if edge == 'start' else 'text_end'))
    value = finite_number(marker.get(edge))
    if phrase is None or value is None:
        return
    moved = phrase - value if edge == 'start' else value - phrase
    if moved > EDGE_TOLERANCE:
        marker.pop(PATTERN_OPEN_EDGE)


def estimated_text_bounds(marker: dict) -> tuple[float, float] | None:
    """Matched-text bounds of a duration-estimated span, clipped to the span."""
    if not marker.get('span_estimated'):
        return None
    lo = finite_number(marker.get('text_start'))
    hi = finite_number(marker.get('text_end'))
    span_start = finite_number(marker.get('start'))
    span_end = finite_number(marker.get('end'))
    if lo is None or hi is None or span_start is None or span_end is None:
        return None
    lo = max(lo, span_start)
    # Text recorded past the span claims no audio rather than an inverted range.
    return lo, max(lo, min(hi, span_end))


def recorded_member_spans(marker: dict) -> list[dict]:
    """Normalized member spans recorded on a merged marker."""
    return _valid_spans(marker, MERGED_MEMBER_SPANS, 'stage', _MEMBER_FIELDS)


def protected_member_spans(marker: dict, fallback_start=None,
                           fallback_end=None) -> list[dict]:
    """Member-shaped spans a merged marker protects, legacy markers included.

    A marker persisted before member tracking has only its recorded union or the caller's
    original bounds; that becomes one stage-less member, counted as measured (expand-only).
    """
    members = recorded_member_spans(marker)
    if members:
        return members
    if 'merged_protected_start' in marker:
        start = marker.get('merged_protected_start')
        end = marker.get('merged_protected_end')
    else:
        start, end = fallback_start, fallback_end
    if start is None or end is None:
        return []
    return [{'start': start, 'end': end, 'stage': None}]


def clip_member_spans(marker: dict, start: float, end: float) -> None:
    """Clip recorded member spans to a range, dropping collapsed members."""
    spans = recorded_member_spans(marker)
    for span in spans:
        # A moved edge is no longer the one that was measured.
        for edge, moved in (('start', span['start'] < start),
                            ('end', span['end'] > end)):
            if moved and f'precise_{edge}' in span:
                span[f'precise_{edge}'] = False
    # keep_empty: the key's presence is what marks a tracked merge.
    _clip_spans(marker, MERGED_MEMBER_SPANS, spans, start, end, keep_empty=True)


def _clip_match(record: dict, lo: float, hi: float) -> bool:
    """Clip a record's fingerprint match into [lo, hi]; False when none of it is left."""
    match = _match_bounds(record)
    if match is None:
        return True
    match_lo, match_hi = max(match[0], lo), min(match[1], hi)
    if match_hi <= match_lo:
        record.pop('fingerprint_match_start', None)
        record.pop('fingerprint_match_end', None)
        return False
    record['fingerprint_match_start'], record['fingerprint_match_end'] = match_lo, match_hi
    return True


def clip_merge_spans(marker: dict, lo: float, hi: float) -> None:
    """Clamp every merge record and measured provenance a marker carries into [lo, hi]."""
    for key in ('merged_protected_start', 'merged_protected_end'):
        bound = marker.get(key)
        if bound is not None:
            marker[key] = min(max(bound, lo), hi)
    clip_member_spans(marker, lo, hi)
    if isinstance(marker.get(MERGED_MEMBER_SPANS), list):
        # A fingerprint member with no match left in range proves nothing here.
        marker[MERGED_MEMBER_SPANS] = [m for m in marker[MERGED_MEMBER_SPANS]
                                       if _clip_match(m, lo, hi)]
    _clip_match(marker, lo, hi)
    clip_dai_core_spans(marker, lo, hi)


MERGE_SPAN_KEYS = ('merged_protected_start', 'merged_protected_end', MERGED_MEMBER_SPANS,
                   'fingerprint_match_start', 'fingerprint_match_end',
                   SILENT_ABSORBED_SPANS, DAI_CORE_SPANS, DAI_PROBE_SPANS)
REVIEWER_ORIGINAL_MERGE = 'reviewer_original_merge'


def stash_merge_spans(marker: dict) -> None:
    """Keep the merge records as first detected, once, before a trim clips them."""
    if REVIEWER_ORIGINAL_MERGE not in marker:
        marker[REVIEWER_ORIGINAL_MERGE] = copy.deepcopy(
            {key: marker[key] for key in MERGE_SPAN_KEYS if key in marker})


def restore_merge_spans(marker: dict) -> None:
    """Undo clip_merge_spans using the stash, if the marker has one."""
    saved = marker.pop(REVIEWER_ORIGINAL_MERGE, None)
    if saved is None:
        return
    for key in MERGE_SPAN_KEYS:
        marker.pop(key, None)
    marker.update(saved)


def member_spans(marker: dict) -> list[dict]:
    """Member spans one merge member contributes to the target's list."""
    if 'merged_protected_start' in marker:
        if isinstance(marker.get(MERGED_MEMBER_SPANS), list):
            return recorded_member_spans(marker)
        # Tracked by a release that recorded only the union: all it knows is
        # one span, and an unknown stage stays measured.
        lo = marker['merged_protected_start']
        hi = marker.get('merged_protected_end')
        if lo is None or hi is None:
            return []
        return [{'start': lo, 'end': hi, 'stage': None}]
    lo, hi = _protected_bounds(marker)
    if lo is None or hi is None:
        return []
    if marker.get('span_estimated'):
        # An estimate protects only its matched text; without any it carries no evidence.
        text = estimated_text_bounds(marker)
        if text is None or text[1] <= text[0]:
            return []
        lo, hi = text
    stage = marker.get('detection_stage')
    member = {'start': lo, 'end': hi, 'stage': stage}
    if marker.get('span_estimated'):
        member['span_estimated'] = True
    if stage == 'text_pattern' and marker.get(PATTERN_EDGE_UNPLACED):
        member[PATTERN_EDGE_UNPLACED] = True
    if stage == 'text_pattern' and marker.get(PATTERN_OPEN_EDGE):
        member[PATTERN_OPEN_EDGE] = marker[PATTERN_OPEN_EDGE]
    # Labels let pattern learning tell a self-promo intro from the sponsor read after it.
    sponsor = marker.get('sponsor')
    if isinstance(sponsor, str) and sponsor.strip():
        member['sponsor'] = sponsor.strip()
    category = repair_segment_category(marker.get('category'))
    if category:
        member['category'] = category
    if stage in COARSE_MEMBER_STAGES:
        confidence = finite_number(marker.get('confidence'))
        if confidence is not None:
            member['confidence'] = confidence
        for edge in ('start', 'end'):
            member[f'precise_{edge}'] = (quote_edge_valid(marker, edge)
                                         or word_timed_edge_valid(marker, edge))
    elif stage == 'fingerprint':
        match_lo = finite_number(marker.get('fingerprint_match_start'))
        match_hi = finite_number(marker.get('fingerprint_match_end'))
        if match_lo is not None and match_hi is not None:
            member['fingerprint_match_start'] = match_lo
            member['fingerprint_match_end'] = match_hi
        for key in ('fingerprint_similarity', 'fingerprint_coverage'):
            value = finite_number(marker.get(key))
            if value is not None:
                member[key] = value
    if stage in PATTERN_MEMBER_STAGES and marker.get('pattern_id') is not None:
        member['pattern_id'] = marker['pattern_id']
    return [member]


def _take_coarse_edge(prior: dict, span: dict, edge: str, pick) -> None:
    """Widen prior's edge, taking the precise flag from the member that supplies it."""
    key = f'precise_{edge}'
    if span[edge] == prior[edge]:
        flag = bool(prior.get(key) or span.get(key))
    elif pick(prior[edge], span[edge]) == span[edge]:
        prior[edge] = span[edge]
        flag = bool(span.get(key))
    else:
        return
    if key in prior or key in span:
        prior[key] = flag


def member_label(member: dict) -> tuple[str | None, str | None]:
    """(lowercased sponsor, category) a member was recorded with."""
    return ((member.get('sponsor') or '').strip().lower() or None,
            member.get('category') or None)


def labels_compatible(a: tuple, b: tuple) -> bool:
    """Whether two member labels agree; a missing component matches anything."""
    return all(x is None or y is None or x == y for x, y in zip(a, b, strict=True))


def _coalesce_coarse_members(spans: list[dict]) -> list[dict]:
    """Union overlapping same-stage, compatibly labeled coarse members: two LLM windows over one ad are one member."""
    merged: list[dict] = []
    for span in spans:
        stage = span.get('stage')
        prior = next(
            (m for m in merged if m.get('stage') == stage
             and stage in COARSE_MEMBER_STAGES
             and labels_compatible(member_label(m), member_label(span))
             and span['start'] <= m['end'] and span['end'] >= m['start']),
            None) if stage in COARSE_MEMBER_STAGES else None
        if prior is None:
            merged.append(span)
            continue
        for key in ('sponsor', 'category'):
            if not prior.get(key) and span.get(key):
                prior[key] = span[key]
        _take_coarse_edge(prior, span, 'start', min)
        _take_coarse_edge(prior, span, 'end', max)
        # The weakest member bounds what the coalesced span proves; unknown is weakest.
        confidences = (finite_number(prior.get('confidence')),
                       finite_number(span.get('confidence')))
        if None in confidences:
            prior.pop('confidence', None)
        else:
            prior['confidence'] = min(confidences)
    return merged


def _widen(prior, new, pick):
    """The wider of two bounds, or whichever one of them is set."""
    if prior is None:
        return new
    if new is None:
        return prior
    return pick(prior, new)


def marker_stages(marker: dict) -> list[str]:
    """Detection stages that contributed to a marker, in first-seen order."""
    recorded = marker.get(MERGED_STAGES)
    members = marker.get(MERGED_MEMBER_SPANS)
    candidates = [marker.get('detection_stage')]
    if isinstance(recorded, list):
        candidates.extend(recorded)
    if isinstance(members, list):
        candidates.extend(m.get('stage') for m in members if isinstance(m, dict))
    return list(dict.fromkeys(s for s in candidates if isinstance(s, str) and s))


def merge_stages_unrecorded(marker: dict) -> bool:
    """Whether the marker shows a merge but not which stages merged."""
    if not any(key in marker for key in _MERGE_BOOKKEEPING_KEYS):
        return False
    if isinstance(marker.get(MERGED_STAGES), list):
        return False
    spans = marker.get(MERGED_MEMBER_SPANS)
    return not (isinstance(spans, list) and spans and all(
        isinstance(m, dict) and isinstance(m.get('stage'), str) and m['stage'] for m in spans))


def note_merged_members(target: dict, other: dict) -> None:
    """Record the protected members on any merge, distinct or overlapping.

    Call before the merge mutates target's span or stage. Always writes merged_protected_start/end
    and merged_member_spans (None/None and [] when no member is anchored) so the reviewer can
    tell a tracked merge from a pre-tracking legacy marker.
    """
    spans = _coalesce_coarse_members(member_spans(target) + member_spans(other))
    if other.get('has_estimated_pattern_member'):
        target['has_estimated_pattern_member'] = True
    if other.get(HAS_UNPLACED_PATTERN_MEMBER) or other.get(PATTERN_EDGE_UNPLACED):
        target[HAS_UNPLACED_PATTERN_MEMBER] = True
    merge_dai_core_spans(target, other)
    target[MERGED_MEMBER_SPANS] = spans
    stages = list(dict.fromkeys(marker_stages(target) + marker_stages(other)))
    if stages:
        target[MERGED_STAGES] = stages
    # A union already on the target only widens: a legacy bound has no member
    # span backing it.
    lo, hi = span_bounds(spans)
    target['merged_protected_start'] = _widen(
        target.get('merged_protected_start'), lo, min)
    target['merged_protected_end'] = _widen(
        target.get('merged_protected_end'), hi, max)


def measured_member_spans(marker: dict, min_conf: float, *,
                          include_dai_core: bool = True,
                          skip: Callable[[dict], bool] | None = None
                          ) -> list[tuple[float, float, bool]]:
    """Measured (start, end, is_anchor) spans of a marker, sorted by start.

    skip leaves out the members it returns True for.
    """
    # Anchors are independent member evidence: no DAI core, no estimate's own text.
    spans = ([(s['start'], s['end'], False) for s in _valid_dai_core_spans(marker)]
             if include_dai_core else [])
    # Same hard extents the reviewer uses: a fingerprint's whole matched run is measured.
    spans.extend((m['start'], m['end'], not m.get('span_estimated'))
                 for m in hard_members(marker, min_conf) if _is_evidence(m, min_conf)
                 and not (skip and skip(m)))
    return sorted(spans)


def _transcript_member(member: dict, min_conf: float) -> bool:
    """Whether a member is a confident LLM or heuristic span that can carry a precise edge."""
    confidence = finite_number(member.get('confidence'))
    return (member.get('stage') in COARSE_MEMBER_STAGES
            and member.get('stage') != 'keep_content'
            and confidence is not None and confidence >= min_conf)


def _is_evidence(member: dict, min_conf: float) -> bool:
    """A confident transcript member, or a measured member that is not an unmatched fingerprint."""
    return _transcript_member(member, min_conf) or (
        member.get('stage') in MEASURED_EVIDENCE_STAGES and not _unmatched_fingerprint(member))


def _match_bounds(member: dict) -> tuple[float, float] | None:
    """A member's recorded fingerprint match, or None when it has none."""
    match_lo = finite_number(member.get('fingerprint_match_start'))
    match_hi = finite_number(member.get('fingerprint_match_end'))
    return None if match_lo is None or match_hi is None else (match_lo, match_hi)


def _unmatched_fingerprint(member: dict) -> bool:
    return member.get('stage') == 'fingerprint' and _match_bounds(member) is None


def _hard_extent(member: dict, precise: list[dict]) -> tuple[float, float] | None:
    """A member's measured extent given the precise transcript members beside it."""
    lo, hi = member['start'], member['end']
    stage = member.get('stage')
    match = _match_bounds(member)
    if stage == 'fingerprint' and match is not None:
        # The whole matched run is measured; a precise transcript end inside the member can extend it.
        member_hi = hi
        lo, hi = max(lo, match[0]), min(hi, match[1])
        ends = [m['end'] for m in precise if m.get('precise_end')]
        if ends:
            hi = max(hi, min(member_hi, max(ends)))
    elif stage == 'text_pattern':
        # Segment-bounded edges are soft only past a precise edge that falls inside them.
        starts = [m['start'] for m in precise if m.get('precise_start') and lo < m['start'] < hi]
        ends = [m['end'] for m in precise if m.get('precise_end') and lo < m['end'] < hi]
        lo = min(starts, default=lo)
        hi = max(ends, default=hi)
    return (lo, hi) if hi > lo else None


def _hard_members(members: list[dict], min_conf: float) -> list[dict]:
    """Members clipped to their measured extent, empty ones dropped."""
    precise = [m for m in members if _transcript_member(m, min_conf)]
    hard = []
    for member in members:
        extent = _hard_extent(member, precise)
        if extent is not None:
            hard.append({**member, 'start': extent[0], 'end': extent[1]})
    return hard


def hard_member_spans(ad: dict, lo, hi, min_conf: float) -> list[dict]:
    """protected_member_spans with every member clipped to what it measured."""
    return _hard_members(protected_member_spans(ad, lo, hi), min_conf)


def hard_members(ad: dict, min_conf: float) -> list[dict]:
    """member_spans clipped to what each member measured."""
    return _hard_members(member_spans(ad), min_conf)


def edge_support(ad: dict, edge: str, min_conf: float, hard=None) -> dict:
    """The envelope edge and the outermost member edge that measures it."""
    candidates = []
    for member in hard_members(ad, min_conf) if hard is None else hard:
        if not _is_evidence(member, min_conf):
            continue
        stage = member.get('stage')
        transcript = stage in COARSE_MEMBER_STAGES
        precise = bool(transcript and member.get(f'precise_{edge}'))
        value = member[edge] if edge == 'end' else -member[edge]
        rank = (value, precise, finite_number(member.get('confidence')) or 0.0)
        candidates.append((rank, member[edge], 'transcript' if transcript else stage, precise))
    best = max(candidates, default=None)
    return {'envelope': finite_number(ad.get(edge)),
            'measured': None if best is None else best[1],
            'source': None if best is None else best[2],
            'precise': False if best is None else best[3]}


def reviewer_independent_spans(ad: dict, min_conf: float) -> list[tuple[float, float]]:
    """Measured spans a transcript-supported reviewer edge may not enter."""
    spans = [(m['start'], m['end']) for m in hard_members(ad, min_conf)
             if m.get('stage') in MEASURED_EVIDENCE_STAGES and not _unmatched_fingerprint(m)]
    pair = ad.get('cue_pair') or {}
    cue_lo = finite_number((pair.get('start') or {}).get('cue_end'))
    cue_hi = finite_number((pair.get('end') or {}).get('cue_start'))
    # Same 0.05 s pad cue_pair_ads puts inside each cue.
    if cue_lo is not None and cue_hi is not None and cue_hi - cue_lo > 0.1:
        spans.append((cue_lo + 0.05, cue_hi - 0.05))
    spans.extend(dai_probe_spans(ad))
    spans.extend(silent_absorbed_spans(ad))
    start, end = finite_number(ad.get('start')), finite_number(ad.get('end'))
    if ((ad.get('validation') or {}).get('user_confirmed')
            and start is not None and end is not None and end > start):
        spans.append((start, end))
    return spans


def transcript_gap_differs(a: dict, b: dict) -> bool:
    """Whether exactly one of two markers is a held transcript gap."""
    return bool(a.get(TRANSCRIPT_DIFF_FLAG)) != bool(b.get(TRANSCRIPT_DIFF_FLAG))


def union_cover(spans, start: float, end: float,
                gap_tol: float = COVERAGE_GAP_TOLERANCE,
                edge_tol: float = EDGE_TOLERANCE) -> tuple[float | None, float | None]:
    """Leftmost gap-tolerant run of spans in [start, end], edges snapped within edge_tol."""
    clipped = []
    for raw_lo, raw_hi in spans:
        lo, hi = finite_number(raw_lo), finite_number(raw_hi)
        if lo is None or hi is None:
            continue
        lo, hi = max(lo, start), min(hi, end)
        if hi > lo:
            clipped.append((lo, hi))
    if not clipped:
        return None, None
    lo, cursor = merge_runs(clipped, gap=gap_tol)[0]
    if lo <= start + edge_tol:
        lo = start
    if cursor >= end - edge_tol:
        cursor = end
    return lo, cursor


def merge_runs(spans, gap: float = 0.0, joins=None) -> list[list[float]]:
    """Sorted [lo, hi] runs of (lo, hi) spans; a span within gap of a run, or that joins accepts, extends it."""
    runs = []
    for lo, hi in sorted(spans):
        if runs and (lo <= runs[-1][1] + gap
                     or (joins is not None and joins(runs[-1][1], lo))):
            runs[-1][1] = max(runs[-1][1], hi)
        else:
            runs.append([lo, hi])
    return runs


def covered_seconds(spans, lo: float, hi: float) -> float:
    """Seconds of [lo, hi] the union of (start, end) spans covers."""
    return sum(b - a for a, b in merge_runs(
        (max(a, lo), min(b, hi)) for a, b in spans if min(b, hi) > max(a, lo)))


def is_deliberate_cut(ad: dict) -> bool:
    """True for a cut the operator asked for: a description chapter or a non-ad show segment."""
    category = ad.get('category')
    return (ad.get('detection_stage') == DESCRIPTION_CHAPTER_STAGE
            or (category in SEGMENT_CATEGORIES and category not in AD_CATEGORIES))


def has_independent_evidence(ad: dict) -> bool:
    """True when something other than a model's say-so backs the cut."""
    validation = ad.get('validation') or {}
    return bool(
        validation.get('user_confirmed')
        or measured_evidence(ad)
        or ad.get('corroborated_by')
        or (validation.get('audio_corroboration') or NO_AUDIO_CORROBORATION) != NO_AUDIO_CORROBORATION
        or is_sponsorblock_marker(ad)
        or ad.get('detection_stage') in ('dai_differential', REPEAT_STAGE)
        or dai_core_spans(ad))


def subtract_spans(pieces, spans):
    """Remove each (start, end) in spans from the (lo, hi) pieces."""
    for start, end in spans:
        pieces = [part for lo, hi in pieces
                  for part in ((lo, min(hi, start)), (max(lo, end), hi))
                  if part[1] > part[0]]
    return pieces


def overlaps_any_span(spans, start: float, end: float) -> bool:
    """True when a {'start', 'end'} span overlaps [start, end]; touching an edge does not count."""
    return any(span['start'] < end and span['end'] > start for span in spans or ())


def mark_distinct_merge(target: dict, other: dict) -> None:
    """The one primitive every distinct-ad merge site calls: records the protected-member union
    and sets merged_distinct_ads together, so no site sets the flag without the bookkeeping.
    Call before mutating target's span or stage."""
    note_merged_members(target, other)
    target['merged_distinct_ads'] = True


def carry_transcript_span(target: dict, other: dict) -> None:
    """Keep a folded-in marker's confirmed transcript span when the target has none."""
    if other.get(TRANSCRIPT_SPAN):
        target.setdefault(TRANSCRIPT_SPAN, other[TRANSCRIPT_SPAN])


def note_fold(target: dict, other: dict) -> None:
    """Bookkeeping every fold owes: touching or gapped spans are distinct ads
    and stay expand-only."""
    if other['start'] >= target['end']:
        mark_distinct_merge(target, other)
    else:
        note_merged_members(target, other)


def _pre_block_bounds(ad: dict) -> tuple[float, float]:
    """The marker's edges before a cue block moved or extended them; an edge edited since stays as is."""
    lo, hi = ad['start'], ad['end']
    record = (ad.get('cue_snap') or {}).get('start')
    if isinstance(record, dict) and record.get('block_anchor'):
        original = record.get('original')
        shift = record.get('shift_seconds')
        if (original is not None and shift is not None
                and abs(lo - (original + shift)) <= EDGE_TOLERANCE):
            lo = max(lo, original)
    block = ad.get('cue_block')
    if isinstance(block, dict):
        original, extended = block.get('original_end'), block.get('extended_end')
        if (original is not None and extended is not None
                and abs(hi - extended) <= EDGE_TOLERANCE):
            hi = min(hi, original)
    return (lo, hi) if hi > lo else (ad['start'], ad['end'])


def learning_bounds(ad: dict) -> tuple[float, float]:
    """The measured extent: the pre-block bounds minus absorbed silence at either edge."""
    start, end = _pre_block_bounds(ad)
    spans = silent_absorbed_spans(ad)
    lo, hi = start, end
    for a, b in sorted(spans):
        if a <= lo + EDGE_TOLERANCE and b > lo:
            lo = b
    for a, b in sorted(spans, key=lambda span: span[1], reverse=True):
        if b >= hi - EDGE_TOLERANCE and a < hi:
            hi = a
    return (lo, hi) if hi > lo else (start, end)


def is_roll_guess(ad: dict) -> bool:
    """True when every stage behind a marker is a heuristic pre- or post-roll guess."""
    stages = {m.get('stage') for m in member_spans(ad)} or {ad.get('detection_stage')}
    return stages <= ROLL_GUESS_STAGES


def carve_fragment(parent: dict, start: float, end: float) -> dict:
    """Copy of parent narrowed to [start, end], minus the merge bookkeeping that
    described the wider span."""
    fragment = {k: v for k, v in parent.items()
                if k not in _MERGE_BOOKKEEPING_KEYS}
    fragment['start'] = start
    fragment['end'] = end
    clip_dai_core_spans(fragment, start, end)
    return fragment


def is_carved(marker: dict) -> bool:
    """Whether the marker is a fragment carved from a wider detected span."""
    return 'carved_from' in marker


def carve_partly_cut(marker: dict, start: float, end: float, covered) -> list[dict]:
    """Cut fragments over covered, uncut remainders elsewhere in [start, end]; [] if none covered."""
    covered = [(lo, hi) for lo, hi in covered if hi - lo > EDGE_TOLERANCE]
    if not covered:
        return []
    uncovered = [(lo, hi) for lo, hi in subtract_spans([(start, end)], covered)
                 if hi - lo > EDGE_TOLERANCE]
    origin = marker.get('carved_from') or {'start': marker['start'], 'end': marker['end']}
    fragments = []
    for lo, hi, was_cut in sorted([(lo, hi, True) for lo, hi in covered]
                                  + [(lo, hi, False) for lo, hi in uncovered]):
        fragment = carve_fragment(marker, lo, hi)
        fragment['carved_from'] = dict(origin)
        fragment['was_cut'] = was_cut
        fragments.append(fragment)
    return fragments


# Verdict fields the winning record owns on a fold, absences included.
# A winner never inherits the loser's hold id or pass-2 outcome.
_FOLD_VERDICT_FIELDS = ('action_applied', 'held_for_review', 'hold_reason', 'hold_id', 'pass2_outcome',
                        'feed_cap_hold')


def _stayed_in_audio(marker: dict) -> bool:
    """A marker is uncut only when it says so. A missing or null was_cut predates
    the field and counts as cut, matching is_pending_review and count_not_cut."""
    was_cut = marker.get('was_cut', True)
    return was_cut is not None and not was_cut


def foldable_twin(markers, marker):
    """The uncut marker in markers naming the same span as marker; a cut marker
    never folds since its record must keep describing the removed audio."""
    if not isinstance(marker, dict) or not _stayed_in_audio(marker):
        return None
    return next(
        (m for m in markers
         if isinstance(m, dict) and m is not marker and _stayed_in_audio(m)
         and spans_match(m.get('start'), m.get('end'),
                         marker.get('start'), marker.get('end'))),
        None)


def _folded_validation(winner: dict, loser: dict) -> dict:
    """Validation for the folded marker: the winner's decision, the loser's
    fields where the winner has none, and the union of both flag lists."""
    won = winner.get('validation') or {}
    lost = loser.get('validation') or {}
    merged = {k: v for k, v in lost.items() if v is not None}
    merged.update({k: v for k, v in won.items() if v is not None})
    flags = list(lost.get('flags') or [])
    flags += [f for f in (won.get('flags') or []) if f not in flags]
    if flags:
        merged['flags'] = flags
    return merged


def _fold_rank(marker: dict) -> int:
    """Fold precedence: a keep or mark is a settled decision, a hold an open
    question a human still owes an answer to, and a reject or plain record
    neither."""
    if is_keep_like(marker.get('action_applied')):
        return 2
    if marker.get('held_for_review'):
        return 1
    return 0


def fold_marker_pair(target: dict, other: dict) -> None:
    """Fold two markers stored for one span into target, in place. Keep beats hold, hold beats
    rejected or plain; the loser fills fields the winner lacks (an orphaned hold reason
    becomes a validation flag)."""
    other_wins = _fold_rank(other) > _fold_rank(target)
    winner, loser = (other, target) if other_wins else (target, other)
    cleared = loser.get('hold_reason') if loser.get('held_for_review') else None
    merged = {k: v for k, v in loser.items() if v is not None}
    merged.update({k: v for k, v in winner.items() if v is not None})
    for field in _FOLD_VERDICT_FIELDS:
        if field in winner:
            merged[field] = winner[field]
        else:
            merged.pop(field, None)
    validation = _folded_validation(winner, loser)
    note = None
    if cleared and merged.get('held_for_review'):
        note = f'INFO: Pass 2 also held this span ({cleared})'
    elif cleared and merged.get('hold_cleared_reason', cleared) != cleared:
        note = f'INFO: A second hold was cleared on this span ({cleared})'
    elif cleared:
        merged['hold_cleared_reason'] = cleared
    if note:
        validation.setdefault('flags', []).append(note)
    if validation:
        merged['validation'] = validation
    target.clear()
    target.update(merged)


def collapse_duplicate_markers(markers):
    """Collapse markers stored twice for one span into one marker each.
    Returns ``(markers, folded_count)``; a clean list is left untouched."""
    collapsed = []
    folded = 0
    for marker in markers:
        twin = foldable_twin(collapsed, marker)
        if twin is None:
            collapsed.append(marker)
            continue
        fold_marker_pair(twin, marker)
        folded += 1
    return (collapsed, folded) if folded else (markers, 0)


def usable_span(start, end) -> bool:
    """Whether start and end are finite numbers with end after start."""
    return (isinstance(start, (int, float)) and isinstance(end, (int, float))
            and math.isfinite(start) and math.isfinite(end) and end > start)


def displayed_span(marker: dict) -> tuple[float, float] | None:
    """The span the episode page shows for a marker: the pre-trim range of a reviewer-adjusted one."""
    start, end = marker.get('start'), marker.get('end')
    if marker.get('reviewer_verdict') == 'adjust':
        start, end = marker.get('reviewer_original_start', start), marker.get('reviewer_original_end', end)
    # A null reviewer-original bound makes the span unusable, so the marker is skipped
    return (start, end) if usable_span(start, end) else None


def pattern_matched_span(marker: dict) -> tuple[float, float]:
    """The span the marker's pattern matched: its text span, else its fingerprint match, else the marker span."""
    for lo_key, hi_key in (('text_start', 'text_end'),
                           ('fingerprint_match_start', 'fingerprint_match_end'),
                           ('start', 'end')):
        lo, hi = finite_number(marker.get(lo_key)), finite_number(marker.get(hi_key))
        if lo is not None and hi is not None and hi > lo:
            return lo, hi
    return 0.0, 0.0


def covers_most_of_match(marker: dict, start: float, end: float) -> bool:
    """Whether [start, end] covers more than half of the span the marker's pattern matched."""
    lo, hi = pattern_matched_span(marker)
    return overlap_ratio(start, end, lo, hi) > 0.5


def is_rejected_marker(marker: dict, episode_status) -> bool:
    """Whether the episode page files the marker under rejected: REJECT or never cut, and neither held nor kept."""
    if is_pending_review(marker) or is_keep_like(marker.get('action_applied')):
        return False
    was_cut = marker.get('was_cut', episode_status == EpisodeStatus.PROCESSED)
    return (marker.get('validation') or {}).get('decision') == 'REJECT' or not was_cut


def marker_pattern_spans(marker: dict, pattern_id: int) -> list[tuple[float, float]]:
    """Displayed spans of a marker for the pattern: its own, and each merged member's, clipped to the marker."""
    outer = displayed_span(marker)
    if outer is None:
        return []
    spans = [outer] if marker.get('pattern_id') == pattern_id else []
    for member in marker.get(MERGED_MEMBER_SPANS) or []:
        if isinstance(member, dict) and member.get('pattern_id') == pattern_id:
            lo, hi = finite_number(member.get('start')), finite_number(member.get('end'))
            if lo is not None and hi is not None:
                clipped = (max(outer[0], lo), min(outer[1], hi))
                if usable_span(*clipped):
                    spans.append(clipped)
    return spans


def episode_markers(episode: dict | None) -> tuple[list[dict], EpisodeStatus]:
    """(marker dicts, status) of an episode row."""
    episode = episode or {}
    markers = [m for m in parse_ad_markers(episode.get('ad_markers_json')) or [] if isinstance(m, dict)]
    return markers, EpisodeStatus.from_api(episode.get('status'))


def own_marker_span(episode: dict | None, pattern_id: int) -> tuple[float, float] | None:
    """The earliest displayed span of the pattern's own accepted marker or merged member in an episode, or None."""
    markers, status = episode_markers(episode)
    return min((span for marker in markers if not is_rejected_marker(marker, status)
                for span in marker_pattern_spans(marker, pattern_id)), default=None)
