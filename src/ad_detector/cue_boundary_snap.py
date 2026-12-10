"""Snap detected ad edges to nearby audio cues (#350).

Many shows play a short ding or stinger right before an ad break and another
when content resumes. When the cue detector flags one within a small window of
an LLM-detected ad's ``start`` or ``end``, the edge snaps to the matching side
of the cue so the cut lands on the chime boundary, not a beat into the copy.

Both edges are bounded by ``max_boundary_shift_seconds`` (the setting the
reviewer pass honors) so a misfiring cue cannot warp the boundary past the
user-permitted amount. A text pattern ad whose outro phrase pulled the end
inside its content match keeps ``content_end``; an end cue between the refined
end and that bound is evidence the matched text already covered, so it may set
the end past the cap (#838).

Pure function over ad dicts and audio signals; no DB, no LLM, no IO.
"""
from __future__ import annotations

import logging

from config import (
    AUDIO_CUE_SNAP_CONFIDENCE,
    AUDIO_CUE_SNAP_LEAD_SECONDS,
    AUDIO_CUE_SNAP_LAG_SECONDS,
    AUDIO_CUE_ROLE_DEFAULT,
    AUDIO_CUE_ROLE_NON_AD,
    AUDIO_CUE_SOURCE_SPECTRAL,
    AUDIO_CUE_TYPE_SHOW_INTRO,
    AUDIO_CUE_TYPE_SHOW_OUTRO,
    AUDIO_CUE_START_EDGE_ROLES,
    AUDIO_CUE_END_EDGE_ROLES,
    is_show_cue,
    is_template_cue,
    is_transition_cue,
)

from utils.markers import finite_number

logger = logging.getLogger('podcast.claude.cue_snap')

# Aliases kept for callers that import these names directly.
DEFAULT_SNAP_LEAD_SECONDS = AUDIO_CUE_SNAP_LEAD_SECONDS
DEFAULT_SNAP_LAG_SECONDS = AUDIO_CUE_SNAP_LAG_SECONDS
# Padding outside removed cues, or spacing inside cues kept with content.
SNAP_GAP_SECONDS = 0.05
# Minimum cue confidence to consider for snapping (default; DB-settable via
# audio_cue_snap_confidence, which the caller threads in as min_confidence).
MIN_CUE_CONFIDENCE_FOR_SNAP = AUDIO_CUE_SNAP_CONFIDENCE


def snap_min_confidence(settings) -> float:
    """A feed's cue snap min confidence, or the default when it has no snap settings."""
    return (settings or {}).get('min_confidence', MIN_CUE_CONFIDENCE_FOR_SNAP)


def _cue_role(cue) -> str:
    """Matching role carried in a cue's details.

    Template cues carry their type's role ('start' / 'end' / 'boundary' /
    'non_ad'); spectral fallback and legacy signals default to 'boundary' to
    preserve their both-edges behavior.
    """
    return (cue.details or {}).get('role', AUDIO_CUE_ROLE_DEFAULT)


def cue_removal_enabled(details) -> bool:
    """Only ad-role cues may be removed with a detected break."""
    details = details or {}
    return (
        details.get('role', AUDIO_CUE_ROLE_DEFAULT) != AUDIO_CUE_ROLE_NON_AD
        and not is_transition_cue(details)
        and details.get('cue_type') not in ('show_intro', 'show_outro')
        and bool(details.get('remove_with_ad', True))
    )


def is_confident_show_cue(details, confidence, min_confidence=MIN_CUE_CONFIDENCE_FOR_SNAP) -> bool:
    """A template show intro or outro cue at or above the confidence floor; content_transition never counts."""
    return (is_template_cue(details)
            and (details or {}).get('cue_type') in (AUDIO_CUE_TYPE_SHOW_INTRO, AUDIO_CUE_TYPE_SHOW_OUTRO)
            and confidence >= min_confidence)


def first_show_cue(cues, start, end, min_confidence):
    """The earliest confident show intro/outro cue overlapping [start, end], or None; touching an edge does not count."""
    return min((c for c in cues if is_show_cue(c.details) and c.confidence >= min_confidence
                and c.start < end and c.end > start), key=lambda c: c.start, default=None)


def show_cue_overlapping(cues, start, end, min_confidence) -> bool:
    """True when a confident show intro/outro cue overlaps [start, end]; touching an edge does not count."""
    return first_show_cue(cues, start, end, min_confidence) is not None


def removed_cue_cap_allowance(start: float, end: float, removed: bool) -> float:
    """Allow the removed cue's length in the boundary-shift cap (#832)."""
    return (end - start) if removed else 0.0


def snap_record(original: float, proposed: float, cue, n_candidates: int = 1) -> dict:
    """Build snap audit; sets ambiguous/candidates when 2+ eligible cues."""
    details = cue.details or {}
    rec = {
        'original': round(original, 3),
        'cue_start': round(cue.start, 3),
        'cue_end': round(cue.end, 3),
        'cue_confidence': round(cue.confidence, 3),
        'shift_seconds': round(proposed - original, 3),
        'template_id': details.get('template_id'),
        'label': details.get('label'),
        'source': details.get('source', AUDIO_CUE_SOURCE_SPECTRAL),
        'cue_type': details.get('cue_type'),
        'remove_with_ad': cue_removal_enabled(details),
    }
    if n_candidates >= 2:
        rec['ambiguous'] = True
        rec['candidates'] = n_candidates
    return rec


def cue_snap_edge_limit(record: dict, edge: str) -> float | None:
    """Limit an edge stays on one side of, given its recorded cue snap.

    A kept cue stays outside the ad; a removed cue stays inside it, so the limit
    sits on the far side of a removed cue. Records from before 2.99.6 lack
    remove_with_ad and mean kept, so a missing key must read as kept.
    """
    if (edge == 'start') == bool(record.get('remove_with_ad')):
        key, offset = 'cue_start', -SNAP_GAP_SECONDS
    else:
        key, offset = 'cue_end', SNAP_GAP_SECONDS
    value = finite_number(record.get(key))
    return None if value is None else value + offset


def cue_start_edge(cue, removed: bool) -> float:
    """Start edge that keeps a cue out of the ad, or inside it when the cue is removed."""
    return max(0.0, cue.start - SNAP_GAP_SECONDS) if removed else cue.end + SNAP_GAP_SECONDS


def _start_proposal(cue, original_start: float, ad_end: float,
                    max_shift_s: float, cues, min_confidence) -> float | None:
    """Proposed start for an accepted start cue, else None."""
    if cue is None:
        return None
    removed = cue_removal_enabled(cue.details)
    proposed = cue_start_edge(cue, removed)
    shift = abs(proposed - original_start)
    # Removing the cue moves the edge to its far side, so widen the
    # cap by the cue's own length or a long sting gets rejected (#832).
    allowed = max_shift_s + removed_cue_cap_allowance(cue.start, cue.end, removed)
    if proposed < ad_end and 0.01 <= shift <= allowed:
        if proposed < original_start and show_cue_overlapping(
                cues, proposed, original_start, min_confidence):
            logger.info(f"Cue snap (start): {original_start:.3f}s -> {proposed:.3f}s skipped, "
                        f"would cut a show intro/outro cue")
            return None
        return proposed
    return None


def _end_proposal(cue, original_end: float, ad_start: float, content_end,
                  max_shift_s: float, cues, min_confidence):
    """(proposed_end, within_content_span) for an accepted end cue, else None."""
    if cue is None:
        return None
    removed = cue_removal_enabled(cue.details)
    proposed = cue.end + SNAP_GAP_SECONDS if removed else cue.start - SNAP_GAP_SECONDS
    shift = abs(proposed - original_end)
    allowed = max_shift_s + removed_cue_cap_allowance(cue.start, cue.end, removed)
    # The content match already covered a cue inside it, so the cap does not apply.
    in_span = content_end is not None and original_end < proposed <= content_end
    if proposed > ad_start and shift >= 0.01 and (shift <= allowed or in_span):
        if proposed > original_end and show_cue_overlapping(
                cues, original_end, proposed, min_confidence):
            logger.info(f"Cue snap (end): {original_end:.3f}s -> {proposed:.3f}s skipped, "
                        f"would cut a show intro/outro cue")
            return None
        return proposed, in_span
    return None


def snap_split_edge(
    edge: str,
    value: float,
    other: float,
    cues: list,
    max_boundary_shift_s: float,
    snap_lead_s: float = DEFAULT_SNAP_LEAD_SECONDS,
    snap_lag_s: float = DEFAULT_SNAP_LAG_SECONDS,
    min_confidence: float = MIN_CUE_CONFIDENCE_FOR_SNAP,
) -> tuple[float, dict] | None:
    """Snap one edge that a later split created, as detection would have.

    Picks and caps the cue like snap_ad_boundaries_to_cues, but moves the edge
    only when the picked cue is removed with the ad, so the cut can take in a
    break cue and never stops short of a kept one. ``other`` is the opposite
    edge. Returns (new_value, snap record), or None to keep the edge.
    """
    cues = [c for c in cues
            if c.confidence >= min_confidence and is_template_cue(c.details)]
    if edge == 'start':
        cue, n = _pick_cue_for_start(cues, value, other, snap_lead_s, snap_lag_s)
        proposed = _start_proposal(cue, value, other, max_boundary_shift_s,
                                  cues, min_confidence)
    else:
        cue, n = _pick_cue_for_end(cues, value, other, snap_lead_s, snap_lag_s,
                                   exclude_ids=set())
        proposal = _end_proposal(cue, value, other, None, max_boundary_shift_s,
                                cues, min_confidence)
        proposed = None if proposal is None else proposal[0]
    if proposed is None or not cue_removal_enabled(cue.details):
        return None
    return round(proposed, 3), snap_record(value, proposed, cue, n_candidates=n)


def snap_ad_boundaries_to_cues(
    ads: list[dict],
    audio_analysis_result,
    max_boundary_shift_s: float,
    snap_lead_s: float = DEFAULT_SNAP_LEAD_SECONDS,
    snap_lag_s: float = DEFAULT_SNAP_LAG_SECONDS,
    min_confidence: float = MIN_CUE_CONFIDENCE_FOR_SNAP,
    allow_transition: bool = False,
) -> list[dict]:
    """Snap ad edges to template cues, including ad cues unless opted out."""
    if not ads or not audio_analysis_result:
        return ads
    cues = audio_analysis_result.get_signals_by_type('audio_cue') if audio_analysis_result else []
    if not cues:
        return ads
    # Only template cues may move an ad edge. Spectral-fallback cues (no
    # 'source' key) are too coarse to trust for boundary placement; they stay
    # LLM-prompt evidence only, consistent with cue-pair synthesis.
    cues = [
        c for c in cues
        if c.confidence >= min_confidence and is_template_cue(c.details)
    ]
    if not cues:
        return ads

    for ad in ads:
        try:
            original_start = float(ad['start'])
            original_end = float(ad['end'])
        except (KeyError, TypeError, ValueError):
            continue

        used_cue_ids: set = set()
        new_snap: dict = {}

        # --- Start edge -------------------------------------------------
        start_cue, start_n = _pick_cue_for_start(
            cues, original_start, original_end, snap_lead_s, snap_lag_s,
            allow_transition=allow_transition,
        )
        new_start = original_start
        proposed_start = _start_proposal(start_cue, original_start, original_end,
                                         max_boundary_shift_s, cues, min_confidence)
        if proposed_start is not None:
            new_start = round(proposed_start, 3)
            new_snap['start'] = snap_record(
                original_start, proposed_start, start_cue, n_candidates=start_n)
            used_cue_ids.add(id(start_cue))
            logger.info(
                f"Cue snap (start): {original_start:.3f}s -> {new_start:.3f}s "
                f"(delta={new_start - original_start:+.3f}s, "
                f"cue={new_snap['start'].get('label') or 'spectral'}, "
                f"conf={start_cue.confidence:.2f})"
            )

        # --- End edge ---------------------------------------------------
        content_end = ad.get('content_end')
        end_cue, end_n = _pick_cue_for_end(
            cues, original_end, new_start, snap_lead_s, snap_lag_s,
            exclude_ids=used_cue_ids,
            allow_transition=allow_transition,
        )
        proposal = _end_proposal(end_cue, original_end, new_start, content_end,
                                 max_boundary_shift_s, cues, min_confidence)
        if proposal is None and content_end is not None and content_end > original_end:
            # Nothing usable in the lead/lag band: an end cue the text match
            # already covered may bound the edge instead (#838).
            end_cue, end_n = _pick_cue_for_end(
                cues, original_end, new_start, snap_lead_s, snap_lag_s,
                exclude_ids=used_cue_ids, allow_transition=allow_transition,
                window=(original_end, content_end),
            )
            proposal = _end_proposal(end_cue, original_end, new_start, content_end,
                                     max_boundary_shift_s, cues, min_confidence)
        new_end = original_end
        if proposal is not None:
            proposed_end, end_in_span = proposal
            new_end = round(proposed_end, 3)
            new_snap['end'] = snap_record(
                original_end, proposed_end, end_cue, n_candidates=end_n)
            if end_in_span:
                new_snap['end']['within_content_span'] = True
            logger.info(
                f"Cue snap (end): {original_end:.3f}s -> {new_end:.3f}s "
                f"(delta={new_end - original_end:+.3f}s, "
                f"cue={new_snap['end'].get('label') or 'spectral'}, "
                f"conf={end_cue.confidence:.2f})"
            )

        if new_snap:
            ad['start'] = new_start
            ad['end'] = new_end
            ad['cue_snap'] = {**(ad.get('cue_snap') or {}), **new_snap}

    return ads


def _transition_eligible(cue, role: str, allow_transition: bool) -> bool:
    """Return True if a non-ad-role cue may snap via the transition opt-in path."""
    return (
        allow_transition
        and role == AUDIO_CUE_ROLE_NON_AD
        and is_transition_cue(cue.details)
    )


def _pick_cue_for_start(
    cues: list, ad_start: float, ad_end: float | None,
    snap_lead_s: float, snap_lag_s: float,
    allow_transition: bool = False,
):
    """Find the best cue to snap ``ad_start`` to.

    Returns (best_cue, n_eligible), n_eligible being the cues that passed the
    window filter; at >= 2 the caller records an ambiguity flag.

    Selection key: (-round(abs(distance), 1), confidence): nearest first, ties
    (within 0.1s) broken by confidence. Confidence-first was fine in the old
    +/-4s window; at 10s a farther higher-confidence cue must not beat a nearer
    one (all candidates cleared the 0.80 floor).
    """
    low = ad_start - snap_lead_s
    high = ad_start + snap_lag_s
    eligible = []
    for cue in cues:
        role = _cue_role(cue)
        # Non-ad role is gated here: role alone blocks snap; the allow_transition
        # path widens eligibility only for content_transition (not show_intro/
        # show_outro, which share the role but must never snap).
        if role not in AUDIO_CUE_START_EDGE_ROLES:
            if not _transition_eligible(cue, role, allow_transition):
                continue
        cue_end = cue.end
        if cue_end < low or cue_end > high:
            continue
        if ad_end is not None and cue_end >= float(ad_end):
            continue
        eligible.append(cue)
    if not eligible:
        return None, 0
    best = max(eligible, key=lambda c: (-round(abs(c.end - ad_start), 1), c.confidence))
    return best, len(eligible)


def _pick_cue_for_end(
    cues: list, ad_end: float, ad_start: float,
    snap_lead_s: float, snap_lag_s: float,
    exclude_ids: set,
    allow_transition: bool = False,
    window: tuple[float, float] | None = None,
):
    """Find the best cue to snap ``ad_end`` to.

    Returns (best_cue, n_eligible), n_eligible being the cues that passed the
    window filter; at >= 2 the caller records an ambiguity flag.

    A cue whose START sits within ``[ad_end - lag, ad_end + lead]`` is a
    candidate: the resume-content stinger plays at the break boundary, so its
    start marks where content returns. Cues already used for this ad's start
    snap are excluded so one cue cannot collapse the ad to an instant, and cues
    starting before ``ad_start`` cannot bound the end edge.

    Selection key: (-round(abs(distance), 1), confidence): nearest first, ties
    (within 0.1s) broken by confidence. Confidence-first was fine in the old
    +/-4s window; at 10s a farther higher-confidence cue must not beat a nearer
    one (all candidates cleared the 0.80 floor).
    """
    # The end-side stinger can sit a beat before the LLM's end (snap_lag; the LLM
    # overshoots into post-break silence) or a beat after it (snap_lead; the LLM
    # cuts at the last word of the copy and the stinger follows).
    # window replaces the lag/lead band, e.g. with the content-match span.
    low, high = window or (ad_end - snap_lag_s, ad_end + snap_lead_s)
    eligible = []
    for cue in cues:
        if id(cue) in exclude_ids:
            continue
        role = _cue_role(cue)
        # Same gate as _pick_cue_for_start: transition behaves like 'boundary'
        # (both edges) so it is eligible here too.
        if role not in AUDIO_CUE_END_EDGE_ROLES:
            if not _transition_eligible(cue, role, allow_transition):
                continue
        cue_start = cue.start
        if cue_start < low or cue_start > high:
            continue
        if cue_start <= ad_start:
            continue
        eligible.append(cue)
    if not eligible:
        return None, 0
    best = max(eligible, key=lambda c: (-round(abs(c.start - ad_end), 1), c.confidence))
    return best, len(eligible)
