"""Transcript speech and gap lookups shared by the ad reviewer and the cut stages."""
from itertools import accumulate

from config import UNREVIEWABLE_GAP_SECONDS
from utils.markers import EDGE_TOLERANCE, TimedWords, speech_units
from utils.text import transcript_gaps


def _negated(spans) -> list[tuple[float, float]]:
    return [(-hi, -lo) for lo, hi in spans]


class _EdgeIndex:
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
        self.end = _EdgeIndex(units, words)
        # Start edges are end edges on the negated timeline.
        self.start = _EdgeIndex(_negated(units), _negated(words))
        # Every wordless stretch; gaps keeps the unreviewable ones for prompts and the gap rule.
        self.short_gaps = transcript_gaps(
            [{'start': lo, 'end': hi} for lo, hi in self.end.units], EDGE_TOLERANCE)
        self.gaps = [(lo, hi) for lo, hi in self.short_gaps if hi - lo >= UNREVIEWABLE_GAP_SECONDS]
