"""Anchor a cut at an ad-break cue and join the gaps between the ads that follow it.

Markers stay separate so attribution is kept; touching spans merge at cut time. Pure: no DB, LLM or IO.
"""
from __future__ import annotations

import copy
import logging

from config import (
    AUDIO_CUE_END_EDGE_ROLES,
    AUDIO_CUE_START_EDGE_ROLES,
    AUDIO_CUE_TYPE_DEFAULT,
    cue_cuts_matches,
    is_keep_like,
    is_pending_review,
    is_template_cue,
)
from ad_detector.cue_boundary_snap import (
    SNAP_GAP_SECONDS,
    _cue_role,
    cue_removal_enabled,
    show_cue_overlapping,
    snap_record,
)
from utils.markers import (
    EDGE_TOLERANCE,
    drop_stale_reviewer_locks,
    invalidate_quote_alignment,
    invalidate_tail_provenance,
    invalidate_word_timed_edges,
    is_reviewer_rejected,
)

logger = logging.getLogger('podcast.claude.cue_block')

ANCHOR_FLAG = 'INFO: Cut starts at the ad-break cue (block reach)'
JOIN_FLAG = 'INFO: Gap to the next ad cut (block reach)'

# Marker keys a block edit writes or drops; copied onto the saved marker that mirrors a cut.
_SYNC_KEYS = (
    'start', 'end', 'cue_snap', 'cue_block', '_skip_pattern_learning',
    'end_extended_by_content', 'tail_splice_snap',
    'quote_aligned_start', 'quote_start', 'quote_aligned_end', 'quote_end',
    'word_timed_start', 'word_timed_end', 'reviewer_locked_start', 'reviewer_locked_end',
)


def _span(item) -> tuple[float, float]:
    return float(item['start']), float(item['end'])


def _eligible(marker: dict) -> bool:
    """A marker that will be cut: not held, not keep-like, not rejected, and not a SponsorBlock mark."""
    return (not is_pending_review(marker)
            and not is_keep_like(marker.get('action_applied'))
            and not is_reviewer_rejected(marker)
            and not marker.get('sb_action'))


def _immovable(marker: dict) -> bool:
    """A human-approved span is the final authority on its edges."""
    return bool((marker.get('validation') or {}).get('user_confirmed'))


def _add_flag(marker: dict, note: str) -> None:
    flags = (marker.get('validation') or {}).get('flags')
    if isinstance(flags, list) and note not in flags:
        flags.append(note)


def _overlaps(spans, lo: float, hi: float) -> bool:
    return any(s < hi - EDGE_TOLERANCE and e > lo + EDGE_TOLERANCE for s, e in spans)


def sync_block_edit(source: dict, target: dict) -> None:
    """Copy the fields a block edit changed from a cut marker onto its saved master."""
    for key in _SYNC_KEYS:
        if key in source:
            target[key] = copy.deepcopy(source[key])
        else:
            target.pop(key, None)
    flags = (source.get('validation') or {}).get('flags') or []
    for note in (ANCHOR_FLAG, JOIN_FLAG):
        if note in flags:
            _add_flag(target, note)


def _move_start(marker: dict, proposed: float, cue, removed: bool) -> None:
    original = float(marker['start'])
    marker['start'] = round(proposed, 3)
    record = snap_record(original, proposed, cue)
    record['remove_with_ad'] = removed
    record['block_anchor'] = True
    marker['cue_snap'] = {**(marker.get('cue_snap') or {}), 'start': record}
    invalidate_quote_alignment(marker)
    invalidate_word_timed_edges(marker)
    drop_stale_reviewer_locks(marker)
    marker['_skip_pattern_learning'] = True
    _add_flag(marker, ANCHOR_FLAG)


def _extend_end(marker: dict, new_end: float, cue) -> None:
    block = marker.setdefault('cue_block', {})
    block.setdefault('original_end', float(marker['end']))
    block['cue_start'] = round(float(cue.start), 3)
    invalidate_tail_provenance(marker, new_end)
    marker['end'] = round(new_end, 3)
    invalidate_quote_alignment(marker)
    invalidate_word_timed_edges(marker)
    drop_stale_reviewer_locks(marker)
    marker['_skip_pattern_learning'] = True
    _add_flag(marker, JOIN_FLAG)


def anchor_cue_blocks(markers: list[dict], cues: list, settings: dict,
                      protected=()) -> list[dict]:
    """Anchor cuts at ad-break cues and join the gaps after them, in place.

    ``settings`` carries the resolved ``block_reach``, ``snap_confidence`` and ``cut_matches``;
    ``protected`` is spans (dicts with start/end) a block never crosses: kept audio, user rejects
    and trims, standing reviewer rejects. Returns one summary dict per changed block, each with the
    changed ``markers``, so the caller can mirror them onto saved masters.
    """
    reach = float(settings.get('block_reach') or 0.0)
    if reach <= 0 or not markers or not cues:
        return []
    min_confidence = settings['snap_confidence']
    cut_default = bool(settings.get('cut_matches'))

    template_cues = sorted((c for c in cues if is_template_cue(c.details)), key=lambda c: c.start)
    confident = [c for c in template_cues if c.confidence >= min_confidence]
    start_cues = [c for c in confident if _cue_role(c) in AUDIO_CUE_START_EDGE_ROLES]
    edge_cues = [c for c in confident
                 if _cue_role(c) in AUDIO_CUE_START_EDGE_ROLES + AUDIO_CUE_END_EDGE_ROLES]

    cut = sorted((m for m in markers if _eligible(m)), key=lambda m: m['start'])
    # Ineligible markers in the list (kept, rejected) are barriers; a held one is not.
    barriers = [_span(p) for p in protected]
    barriers += [_span(m) for m in markers
                 if not _eligible(m) and not is_pending_review(m)]

    def blocked(lo: float, hi: float, origin) -> bool:
        if hi - lo <= EDGE_TOLERANCE:
            return False
        if _overlaps(barriers, lo, hi) or show_cue_overlapping(cues, lo, hi, min_confidence):
            return True
        # A new cue ends this block or starts another; a duplicate match of the origin does not.
        return any(c is not origin and c.end > lo and c.start < hi
                   and not (c.start < origin.end and c.end > origin.start)
                   for c in edge_cues)

    blocks = []
    for cue in start_cues:
        cue_mid = (float(cue.start) + float(cue.end)) / 2.0
        host = next((m for m in cut if m['start'] <= cue_mid <= m['end']), None)
        changed: list[dict] = []
        if host is not None:
            tail = host
            old_start = new_start = float(host['start'])
        else:
            tail = next((m for m in cut if m['start'] > cue.start), None)
            if (tail is None or tail['start'] - cue.end > reach or _immovable(tail)
                    or blocked(cue.end, tail['start'], cue)):
                continue
            details = cue.details or {}
            removed = (cue_removal_enabled(details)
                       and cue_cuts_matches(details.get('cue_type', AUDIO_CUE_TYPE_DEFAULT),
                                            details.get('cut_matches'), cut_default))
            proposed = (max(0.0, cue.start - SNAP_GAP_SECONDS) if removed
                        else cue.end + SNAP_GAP_SECONDS)
            old_start = float(tail['start'])
            new_start = old_start
            if proposed < old_start - 0.01:
                _move_start(tail, proposed, cue, removed)
                new_start = tail['start']
                changed.append(tail)

        gaps = 0
        cur_end = float(tail['end'])
        following = [m for m in cut if m is not tail and m['start'] >= tail['start']]
        for nxt in following:
            if nxt['end'] <= cur_end:
                continue
            gap = nxt['start'] - cur_end
            if gap > EDGE_TOLERANCE:
                if (gap > reach or _immovable(tail) or blocked(cur_end, nxt['start'], cue)):
                    break
                _extend_end(tail, nxt['start'], cue)
                if not any(tail is m for m in changed):
                    changed.append(tail)
                gaps += 1
            cur_end = float(nxt['end'])
            tail = nxt

        if changed:
            summary = {'cue': cue, 'old_start': old_start, 'new_start': new_start,
                       'gaps_joined': gaps, 'markers': changed}
            blocks.append(summary)
            logger.info(
                f"Cue block: cue {cue.start:.1f}s, start {old_start:.1f}s -> "
                f"{new_start:.1f}s, {gaps} gap(s) joined")
    return blocks
