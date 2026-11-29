"""Transcript speech and gap lookups shared by the ad reviewer and the cut stages."""
from bisect import bisect_right
from itertools import accumulate
from typing import NamedTuple

from ad_detector.cue_boundary_snap import MIN_CUE_CONFIDENCE_FOR_SNAP, first_show_cue
from config import UNREVIEWABLE_GAP_SECONDS
from utils.ad_content import tail_may_be_ad
from utils.markers import (
    EDGE_TOLERANCE, TRANSCRIPT_SPAN, UNPROTECTED_MEMBER_STAGES, TimedWords, dai_core_bounds,
    edge_support, finite_number, member_spans, speech_units,
)
from utils.text import get_transcript_text_for_range, transcript_gaps


def negated_spans(spans) -> list[tuple[float, float]]:
    return [(-hi, -lo) for lo, hi in spans]


class EdgeIndex:
    """Speech units and timed words in one direction, sorted for end-edge queries."""

    def __init__(self, units, words):
        self.units = sorted(units)
        self.los = [lo for lo, _hi in self.units]
        self.max_his = list(accumulate((hi for _lo, hi in self.units), max))
        self.unit_his = sorted(hi for _lo, hi in self.units)
        self.words = set(words)
        self.word_his = sorted(hi for _lo, hi in self.words)


class TranscriptIndex:
    """A transcript's speech units and timed words, indexed once per review for edge lookups."""

    def __init__(self, segments):
        units, words = speech_units(segments), TimedWords(segments).spans
        self.end = EdgeIndex(units, words)
        # Start edges are end edges on the negated timeline.
        self.start = EdgeIndex(negated_spans(units), negated_spans(words))
        # Every wordless stretch; gaps keeps the unreviewable ones for prompts and the gap rule.
        self.short_gaps = transcript_gaps(
            [{'start': lo, 'end': hi} for lo, hi in self.end.units], EDGE_TOLERANCE)
        self.gaps = [(lo, hi) for lo, hi in self.short_gaps if hi - lo >= UNREVIEWABLE_GAP_SECONDS]


class SlotResume(NamedTuple):
    speech: float  # first show speech after the untranscribed audio
    end: float  # where the cut should end: speech, or the start of show music in the gap


def dai_slot_resume(ad: dict, index: TranscriptIndex, segments, min_conf: float,
                    cues=(), cue_min_confidence: float = MIN_CUE_CONFIDENCE_FOR_SNAP) -> SlotResume | None:
    """Where a cut over an inserted slot should end: the first speech after untranscribed audio that
    follows the last confident ad member, when no ad covers that speech. Show intro/outro music matched
    in that audio ends the cut at the music instead. None keeps the end."""
    _core_start, core_end = dai_core_bounds(ad)
    end = finite_number(ad.get('end'))
    if core_end is None or end is None:
        return None
    support = edge_support(ad, 'end', min_conf)
    member_end = support['measured']
    if (not support['precise'] or support['source'] != 'transcript'
            or member_end >= min(core_end, end) - EDGE_TOLERANCE):
        return None
    units = index.end
    first = bisect_right(units.max_his, member_end + EDGE_TOLERANCE)
    if first >= len(units.units):
        return None
    resume = units.units[first][0]
    if resume - member_end < UNREVIEWABLE_GAP_SECONDS or end - resume <= EDGE_TOLERANCE:
        return None
    if any(m['start'] < end and m['end'] > resume for m in member_spans(ad)
           if m.get('stage') not in UNPROTECTED_MEMBER_STAGES):
        return None
    transcript_end = finite_number((ad.get(TRANSCRIPT_SPAN) or {}).get('end'))
    if transcript_end is not None and transcript_end > resume + EDGE_TOLERANCE:
        return None
    sponsors = {m.get('sponsor') for m in (ad, *member_spans(ad))
                if isinstance(m.get('sponsor'), str)}
    if tail_may_be_ad(get_transcript_text_for_range(segments, resume, end), sponsors):
        return None
    music = first_show_cue(cues, member_end, resume, cue_min_confidence)
    return SlotResume(resume, resume if music is None else max(member_end, music.start))
