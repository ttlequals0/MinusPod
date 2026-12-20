"""Text Pattern Matcher: TF-IDF (trigrams) content matching plus RapidFuzz intro/outro
phrase detection, for host-read ads that follow similar but not identical scripts.
"""
import contextlib
import fcntl
import functools
import hashlib
import logging
import math
import os
import re
import threading
import time
from dataclasses import dataclass, field, replace
import json
from pathlib import Path

from rapidfuzz import fuzz

from config import (
    LONG_AD_WARN,
    TFIDF_MATCH_THRESHOLD as TFIDF_THRESHOLD,
    FUZZY_MATCH_THRESHOLD as FUZZY_THRESHOLD,
    SEGMENT_CATEGORIES, MIN_AD_DURATION,
)
from brand_contamination import brand_mention_offsets, contaminating_brands
from brand_matchers import (
    count_brand_occurrences, brand_match_candidates,
    declared_sponsor_names_lower, first_brand_occurrence, get_sponsor_row_or_stub)
from utils.json_fields import decode_json_list
from utils.text import (
    extract_text_from_segments, is_plausible_sponsor_name, timed_spans_from_segments, transcript_gaps, word_boundary_re,
)
from sponsor_normalize import get_or_create_known_sponsor, is_known_sponsor_name, segment_category_for
from sponsor_context import COMMERCIAL_CONTEXT_RE, domain_labels
from sponsor_service import (
    SponsorService, has_brand_evidence, is_known_single_word_sponsor,
    registry_name_set)
from utils.constants import (
    MAX_PATTERN_CHARS,
    canonical_sponsor,
    canonical_sponsor_key,
    INVALID_SPONSOR_VALUES,
    squash_brand,
    LEARNING_BRAND_ONSET_FRACTION,
    LEARNING_MAX_PATTERN_DURATION,
    LEARNING_MIN_PATTERN_DURATION,
    LEARNING_SPLIT_DURATION_FACTOR,
    is_non_brand_name,
    sanitize_sponsor_label,
)
from utils.pattern_scope import pattern_passes_scope
from utils.language import get_pattern_language
from utils.markers import labels_compatible, member_label, positive_duration
from utils.atomic_json import write_bytes_atomic
from utils.pattern_catalog import scoped_catalog
from utils.pattern_merge import split_origin
from utils.community_tags import PATTERN_SOURCE_LOCAL
from utils.pattern_tiers import SHOW_ONLY_CATEGORIES
from utils.pattern_similarity import similarity, canonicalize_for_dedupe
from utils.shared_rules import _is_english, names_in_text
from utils.time import overlap_seconds, parse_iso_utc, utc_now_iso

logger = logging.getLogger('podcast.textmatch')

# Synced patterns loaded per sponsor; local, operator-created and protected ones are never capped.
SYNCED_PATTERNS_PER_SPONSOR = 10


def _recency_key(pattern: dict) -> tuple:
    """Sort key, best first: latest community confirmation, then creation, then id; unknown dates last."""
    confirmed = parse_iso_utc(pattern.get('community_last_confirmed_at'))
    created = parse_iso_utc(pattern.get('created_at'))
    return (confirmed is None, -(confirmed.timestamp() if confirmed else 0),
            created is None, -(created.timestamp() if created else 0), -pattern['id'])


def is_synced_row(pattern: dict) -> bool:
    """A community row the operator has not protected from sync."""
    return pattern.get('source') == 'community' and not pattern.get('protected_from_sync')


def cap_synced_patterns(patterns: list[dict], keep_id: int | None = None) -> list[dict]:
    """Keep the best SYNCED_PATTERNS_PER_SPONSOR synced patterns per sponsor and language (the language filter runs later); keep_id is never dropped."""
    groups: dict = {}
    for pattern in patterns:
        if not is_synced_row(pattern) or not pattern.get('sponsor_id'):
            continue
        groups.setdefault((pattern['sponsor_id'], pattern.get('source_language')), []).append(pattern)
    dropped = {id(p) for group in groups.values()
               for p in sorted(group, key=_recency_key)[SYNCED_PATTERNS_PER_SPONSOR:]
               if p['id'] != keep_id}
    return [p for p in patterns if id(p) not in dropped] if dropped else patterns


# Whisper often places a segment's first word before its start and last word after its end (p95 0.30-0.40 s);
# a rarer overshoot of up to about 1 s still declines the segment.
WORD_EDGE_TOLERANCE_S = 0.5


def cached_segment_words(segment, cache: dict):
    """align_segment_words(segment) memoised in `cache` by segment identity."""
    key = id(segment)
    if key not in cache:
        cache[key] = align_segment_words(segment)
    return cache[key]


def align_segment_words(segment):
    """Return (char_start, char_end, start, end) per word, or None if words do not align to the text.

    Zero-length words are valid; the first and last may sit up to WORD_EDGE_TOLERANCE_S outside the segment and are clamped."""
    words = segment.get('words')
    source = segment.get('text') or ''
    if not isinstance(words, list) or not words or not source:
        return None
    seg_start = segment.get('start', 0)
    seg_end = segment.get('end', 0)
    cursor = 0
    previous_end = -math.inf
    aligned = []
    last_index = len(words) - 1
    for index, word in enumerate(words):
        if not isinstance(word, dict):
            return None
        word_start = word.get('start')
        word_end = word.get('end')
        token = word.get('word')
        if (not isinstance(word_start, (int, float))
                or not isinstance(word_end, (int, float))
                or not isinstance(token, str) or not token.strip()
                or not all(map(math.isfinite, (word_start, word_end)))
                or word_end < word_start):
            return None
        start_slack = WORD_EDGE_TOLERANCE_S if index == 0 else 0.01
        end_slack = WORD_EDGE_TOLERANCE_S if index == last_index else 0.01
        if (word_start < seg_start - start_slack
                or word_end > seg_end + end_slack
                or word_start < previous_end - 0.01):
            return None
        match = re.compile(re.escape(token.strip()), re.IGNORECASE).search(source, cursor)
        if not match or re.search(r'\w', source[cursor:match.start()]):
            return None
        aligned.append((match.start(), match.end(),
                        max(seg_start, min(word_start, seg_end)),
                        max(seg_start, min(word_end, seg_end))))
        cursor = match.end()
        previous_end = word_end
    if re.search(r'\w', source[cursor:]):
        return None
    return aligned


def _word_time(aligned, offset, want_end):
    """Word start covering offset (next word in a gap) or end of the last word starting at or before it; None if absent."""
    if want_end:
        found = None
        for char_start, _ce, _ws, word_end in aligned:
            if char_start > offset:
                break
            found = word_end
        return found
    for _cs, char_end, word_start, _we in aligned:
        if offset < char_end:
            return word_start
    return None


def _tighten_window(phrase: str, text: str, start: int, end: int) -> tuple[int, int]:
    """Drop the characters at either edge of text[start:end] that the phrase does not account for.

    partial_ratio_alignment slides a window as long as the phrase. A phrase stored with
    punctuation the transcript lacks is longer than the text it matches, so the window runs
    a few characters into the segment before or after it. An edge character is dropped while
    that raises the similarity, which a character the phrase matched never does.
    """
    best = fuzz.ratio(phrase, text[start:end])
    for step in (1, -1):
        while end - start > 1:
            lo, hi = (start + 1, end) if step == 1 else (start, end - 1)
            score = fuzz.ratio(phrase, text[lo:hi])
            if score <= best:
                break
            start, end, best = lo, hi, score
    return start, end


def word_in_span(word_start, word_end, lo, hi, closed_end=True):
    """Whether a word or unit belongs to [lo, hi]: it must overlap the span, and one only touching an edge is its neighbour's.

    A zero-length one belongs where its time falls; on the end edge only when closed_end, so a word on a divider
    goes to the later piece, never both."""
    if word_end > word_start:
        return word_end > lo and word_start < hi
    return lo <= word_start < hi or (closed_end and word_start == hi)


def _segments_for_pattern_learning(segments, start, end, log_decline=False, untimed_edges='decline'):
    """Use timed words where available and decline ambiguous boundary text.

    Returns None when a segment's words cannot be used (log_decline: INFO, else DEBUG). untimed_edges is what an
    edge segment without word times does: 'decline' the span, keep it 'whole', or 'drop' it."""
    clipped = []
    kept_whole = []
    for segment in segments:
        seg_start = segment.get('start', 0)
        seg_end = segment.get('end', 0)
        if seg_end <= start or seg_start >= end:
            continue
        partial = seg_start < start or seg_end > end
        if not segment.get('words') and not partial:
            clipped.append(segment)
            continue
        if not segment.get('words') and untimed_edges != 'decline':
            if untimed_edges == 'whole':
                clipped.append(segment)
                kept_whole.append(f"{seg_start:.1f}-{seg_end:.1f}s")
            continue
        aligned = align_segment_words(segment)
        if aligned is None:
            reason = ('has words that do not align to its text' if segment.get('words')
                      else 'has no word timestamps')
            detail = f"{start:.1f}-{end:.1f}s: segment {seg_start:.1f}-{seg_end:.1f}s {reason}"
            if log_decline:
                logger.info(f"Not learning from {detail}")
            else:
                logger.debug(f"Cannot clip {detail}")
            return None
        source = segment['text']
        for index, (char_start, _ce, word_start, word_end) in enumerate(aligned):
            if (word_start < start - 0.01 or word_end > end + 0.01
                    or not word_in_span(word_start, word_end, start, end)):
                continue
            char_end = aligned[index + 1][0] if index + 1 < len(aligned) else len(source)
            clipped.append({
                'start': max(start, word_start),
                'end': min(end, word_end),
                'text': source[char_start:char_end].strip(),
            })
    if kept_whole and log_decline:
        logger.info(f"Learning {start:.1f}-{end:.1f}s from segment-level text: no word timestamps "
                    f"for segment(s) {', '.join(kept_whole)}")
    return clipped


def edge_read_labels(members, start, end):
    """(labeled members, intro label, outro label, bundled): bundled when the reads at the span's two ends name different things."""
    labeled = [m for m in members if member_label(m) != (None, None)]
    intro_label = outro_label = (None, None)
    if labeled:
        intro_label = member_label(next((m for m in labeled if m['start'] <= start + 1.0), labeled[0]))
        outro_label = member_label(next((m for m in reversed(labeled) if m['end'] >= end - 1.0), labeled[-1]))
    # A differing label only counts when both reads name it.
    return labeled, intro_label, outro_label, bool(labeled) and not labels_compatible(intro_label, outro_label)


def _dropped_untimed_edges(segments, start, end) -> tuple[bool, bool]:
    """Whether an overlapping segment without word times sticks out past the span's start, and past its end."""
    edges = [seg for seg in segments if not seg.get('words')
             and seg.get('end', 0) > start and seg.get('start', 0) < end]
    return (any(seg.get('start', 0) < start for seg in edges), any(seg.get('end', 0) > end for seg in edges))


# Leading sentences of the previous read shorter than this are dropped from a learned piece.
LEAD_TRIM_MAX_S = 10.0
# Silence after a leading segment that marks it as a separate read's tail, not this read's opening.
LEAD_TAIL_GAP_S = 1.0
# Longest such tail segment: a closing line, not an unbranded opening of the read itself.
LEAD_TAIL_MAX_S = 3.0
_SENTENCE_END_RE = re.compile(r'[.!?]["\')\]]*$')


def _sentences(units: list[dict]) -> list[dict]:
    """Group timed units (words, or whole untimed segments) into sentences."""
    sentences, current = [], []
    for unit in units:
        current.append(unit)
        if _SENTENCE_END_RE.search((unit.get('text') or '').strip()):
            sentences.append(current)
            current = []
    if current:
        sentences.append(current)
    return [{'start': group[0]['start'], 'end': group[-1]['end'],
             'text': ' '.join(u['text'] for u in group)} for group in sentences]


def _drop_paused_tail(sentences, segment_bounds, lo, sponsor_re):
    """Drop one short leading segment before the first sponsor sentence when a pause follows it."""
    first_named = next((x['start'] for x in sentences if sponsor_re.search(x['text'])), None)
    lead = min(((a, b) for a, b in segment_bounds if a >= lo - 0.01), default=None)
    if first_named is None or lead is None or lead[1] > first_named + 0.01:
        return sentences
    following = min((a for a, _ in segment_bounds if a >= lead[1] - 0.01), default=None)
    if (following is not None and following - lead[1] >= LEAD_TAIL_GAP_S
            and lead[1] - lead[0] <= LEAD_TAIL_MAX_S):
        return [x for x in sentences if x['end'] > lead[1] + 0.01]
    return sentences


def trim_piece_to_read(units, segment_bounds, lo, hi, sponsor_re, other_brand_res, handoff_re,
                       trim_lead: bool, min_s: float = 0.0,
                       closed_end: bool = True) -> tuple[float, float, str] | None:
    """A learned piece narrowed to its sponsor's own copy, or None when it never names the sponsor.

    trim_lead drops the previous read's tail (the segment fragment the piece starts
    inside, or leading segments set off by a pause); a handoff or another brand after
    the last sponsor sentence ends the piece. A trim leaving under min_s is skipped.
    closed_end is False for a split piece followed by another (see word_in_span).
    """
    sentences = untrimmed = _sentences([u for u in units
                                        if word_in_span(u['start'], u['end'], lo, hi, closed_end)])
    # Only a piece starting inside a segment carries the previous read's tail.
    straddled = next((seg_end for seg_start, seg_end in segment_bounds
                      if seg_start < lo - 0.01 < seg_end), None)
    if trim_lead and straddled is not None:
        lead = [x for x in sentences if x['end'] <= straddled + 0.01]
        if (lead and lead[-1]['end'] - lead[0]['start'] < LEAD_TRIM_MAX_S
                and not any(sponsor_re.search(x['text']) for x in lead)):
            sentences = sentences[len(lead):]
    elif trim_lead:
        sentences = _drop_paused_tail(sentences, segment_bounds, lo, sponsor_re)
    naming = [i for i, x in enumerate(sentences) if sponsor_re.search(x['text'])]
    if not naming:
        return None
    for i in range(naming[-1] + 1, len(sentences)):
        text = sentences[i]['text']
        if handoff_re.match(text) or any(other.search(text) for other in other_brand_res):
            sentences = sentences[:i]
            break
    if sentences[-1]['end'] - sentences[0]['start'] < min_s <= untrimmed[-1]['end'] - untrimmed[0]['start']:
        logger.info(f"Keeping learned piece {lo:.1f}-{hi:.1f}s untrimmed: the trim would leave "
                    f"{sentences[-1]['end'] - sentences[0]['start']:.1f}s, under the {min_s:.0f}s minimum")
        sentences = untrimmed
    return (sentences[0]['start'], sentences[-1]['end'],
            ' '.join(x['text'] for x in sentences))


def _unit_offsets(units, text) -> list[tuple[dict, int, int]] | None:
    """(unit, start, end) char offsets of the contiguous run of learning units whose
    whitespace-joined text is `text`, or None when no run is."""
    timed = [(unit, (unit.get('text') or '').strip()) for unit in units]
    timed = [(unit, unit_text) for unit, unit_text in timed if unit_text]
    lead = len(text) - len(text.lstrip())
    for first in range(len(timed)):
        if not text.startswith(timed[first][1], lead):
            continue
        out, pos = [], lead
        for unit, unit_text in timed[first:]:
            if text[pos:pos + len(unit_text)] != unit_text:
                break
            out.append((unit, pos, pos + len(unit_text)))
            pos += len(unit_text)
            gap = pos
            while pos < len(text) and text[pos].isspace():
                pos += 1
            if pos == len(text):
                return out
            if pos == gap:
                break
    return None


_WORD_CHAR = re.compile(r'\w')


def _piece_times(offsets, text, start, end) -> tuple[float, float] | None:
    """Start of the unit text[start:end] begins on and end of the one it ends on. An edge may cut
    a unit only where the cut-off part has no word character (a dropped comma or period); None
    when an edge splits a word, or the words of an untimed segment that holds several under one time."""
    first = next(((unit, lo) for unit, lo, hi in offsets if lo <= start < hi), None)
    last = next(((unit, hi) for unit, lo, hi in offsets if lo < end <= hi), None)
    if (first is None or last is None
            or _WORD_CHAR.search(text, first[1], start) or _WORD_CHAR.search(text, end, last[1])):
        return None
    return first[0]['start'], last[0]['end']


def word_timed_spans(segments, start, end, parent_text, texts) -> list[tuple[float, float]] | None:
    """(start, end) of each text, a slice of parent_text, from the words it starts and ends on in the word-timed
    segments over [start, end]; None unless every text is placed, no edge splits a word and the slices do not overlap."""
    units = _segments_for_pattern_learning(segments, start, end, untimed_edges='whole') if segments else None
    offsets = _unit_offsets(units, parent_text) if units else None
    if offsets is None:
        return None
    placed = []
    for text in texts:
        if not text or parent_text.count(text) != 1:
            return None
        lo = parent_text.find(text)
        times = _piece_times(offsets, parent_text, lo, lo + len(text))
        if times is None:
            return None
        times = (max(start, times[0]), min(end, times[1]))
        if times[1] <= times[0]:
            return None
        placed.append((lo, times))
    ordered = sorted(placed)
    if any(nxt[1][0] < prev[1][1] - 0.01 for prev, nxt in zip(ordered, ordered[1:], strict=False)):
        return None
    return [times for _lo, times in placed]


def bounded_segment_texts(segments, start, end, untimed_edges='decline') -> list[str]:
    """Text of each segment overlapping [start, end]; an edge keeps its in-span words, untimed_edges as above."""
    texts = []
    for seg in segments:
        seg_start, seg_end = seg.get('start', 0), seg.get('end', 0)
        if seg_start >= end or seg_end <= start:
            continue
        if seg_start >= start and seg_end <= end:
            texts.append(seg.get('text', ''))
        else:
            clipped = _segments_for_pattern_learning([seg], start, end, untimed_edges=untimed_edges)
            texts.append(' '.join(word['text'] for word in clipped) if clipped else '')
    return texts

def is_defined_pattern(pattern: dict) -> bool:
    """Tier-1 trust: user-created or community patterns; auto-learned are not."""
    return (pattern.get('created_by') == 'user'
            or pattern.get('source') == 'community')


# Minimum text length for pattern matching (characters)
MIN_TEXT_LENGTH = 50

# Common ad transition phrases (for detecting multi-sponsor contamination)
AD_TRANSITION_PHRASES = [
    "this episode is brought to you by",
    "this podcast is sponsored by",
    "support for this podcast comes from",
    "and now a word from",
    "brought to you by",
    "this episode is sponsored by",
    "today's episode is brought to you by",
    "today's sponsor is",
    "thanks to",
]

# MAX_PATTERN_CHARS is the single-ad guard in create_pattern_from_ad and the per-segment cap for split_template_text.

# Near-duplicate threshold for learning dedupe in create_pattern_from_ad.
# Applies to canonicalized text (see canonicalize_for_dedupe), not raw text.
LEARNING_DEDUPE_SIMILARITY_THRESHOLD = 0.9

# Words a sponsor guess after a transition phrase should never be (usually an
# article or filler). Compared case-folded (_guess_sponsor_from_segment). Credit
# verbs are included because show credits follow the read ("produced").
_SPONSOR_GUESS_SKIP_WORDS = {
    'the', 'our', 'a', 'an', 'and', 'today', 'this',
    'produced', 'hosted', 'edited', 'written', 'presented',
}

# Base vocabulary for TF-IDF - common terms in podcast ads
# These ensure the vectorizer recognizes ad-related words even without patterns
BASE_AD_VOCABULARY = [
    # Ad transition phrases
    "sponsor", "sponsored", "sponsorship", "brought", "thanks",
    "word", "break", "quick", "moment", "support", "supporters",
    # Call to action
    "promo", "code", "discount", "percent", "off", "free",
    "visit", "go", "check", "try", "sign", "offer", "deal",
    # Common ad phrases
    "mentioned", "today", "show", "episode", "podcast",
    # URLs and domains
    "dot", "com", "org", "net", "slash", "link", "click",
    # Money and value
    "money", "save", "savings", "price", "cost", "value",
    # Product types
    "service", "product", "app", "subscription", "trial",
]

# Paired boundary scanning
MAX_SCAN_CHARS = 4000                 # ~4 minutes of speech, cap for paired boundary scan

# Below this length a phrase is not discriminative on its own: partial_ratio
# scores the best substring alignment, so 20-odd common characters clear the
# base threshold somewhere in any long transcript.
FUZZY_DISCRIMINATIVE_LENGTH = 60


# Shortest variant eligible for fuzzy matching. An exact substring scores 100,
# above every scaled threshold, so a short verbatim-common phrase matched
# anywhere it appeared; local extraction already floors well above this.
MIN_FUZZY_VARIANT_CHARS = 20
# Sentence boundary followed by a capitalized word.
_CLAUSE_SPLIT_RE = re.compile(r'(?<=[.!?])\s+(?=[A-Z])')


def required_fuzzy_score(phrase_len: int) -> float:
    """Score a phrase of this length must reach to count as a match."""
    base = FUZZY_THRESHOLD * 100
    return min(98.0, base + max(0, FUZZY_DISCRIMINATIVE_LENGTH - phrase_len) * 0.5)

# Matches longer than this (s) are validated against the sponsor brand. The matcher
# emits the hull of all matched fragments with no cap, so a false-early anchor or
# chained merge can stretch a span minutes past the ad; one with no brand mention is
# over-cut. Reuses LONG_AD_WARN (longest reasonable single read).
MAX_MATCH_DURATION = LONG_AD_WARN

# Longest a lone intro or outro phrase can run as a match's span (no stored duration).
MAX_PHRASE_SPAN_S = 30.0
# A pause this long inside such a phrase keeps its span estimated, so it is held.
PHRASE_PAUSE_S = 2.0

# Seconds around a content match searched for the template's opening and closing phrases
ALIGN_PAD_S = 20.0

# A placed span may differ from the pattern's known ad length by this factor either way
KNOWN_LENGTH_FACTOR = 2

# Slowest steady read pace in words per second (5th percentile of labelled seed ads is just under 2).
MIN_READ_WORDS_PER_SECOND = 2.0

# Templates averaging more characters per token are written without spaces, so words cannot be counted.
MAX_CHARS_PER_WORD = 20


def _stored_variants(raw) -> list[str] | None:
    """A pattern's stored intro or outro phrases, non-string items dropped; None when the value
    is not a JSON list."""
    if raw in (None, '', 'null'):
        return []
    phrases = decode_json_list(raw)
    return None if phrases is None else [p for p in phrases if isinstance(p, str)]


def max_read_length(avg_duration: float | None, template: str = '') -> float:
    """Longest span a read can take, capped at MAX_MATCH_DURATION: the shorter of the learned and template limits."""
    limit = MAX_MATCH_DURATION
    # NULL or a non-positive average means no length has been learned
    learned = avg_duration if avg_duration and avg_duration > 0 else 0.0
    if learned:
        limit = min(limit, learned * KNOWN_LENGTH_FACTOR)
    words = len(template.split())
    if words and len(template) / words <= MAX_CHARS_PER_WORD:
        limit = min(limit, max(words / MIN_READ_WORDS_PER_SECOND * KNOWN_LENGTH_FACTOR, learned))
    return limit


def plausible_ad_length(start: float, end: float, avg_duration: float | None) -> bool:
    """Whether start-end is a plausible ad length for a pattern with this average duration."""
    length = end - start
    if length < MIN_AD_DURATION or length > max_read_length(avg_duration):
        return False
    return not avg_duration or avg_duration <= 0 or length >= avg_duration / KNOWN_LENGTH_FACTOR


# Proportional TF-IDF window sizing
WINDOW_SIZES = [500, 1000, 1500, 2500]
WINDOW_SIZE_TOLERANCE = 0.6


def _split_sentences(text: str) -> list:
    """Split text into sentences at sentence-ending punctuation."""
    return [s.strip() for s in re.split(r'(?<=[.!?])\s+', text) if s.strip()]


def _extract_intro_phrase(text: str, min_words: int = 20, max_words: int = 60) -> str:
    """Extract intro phrase ending at a sentence boundary."""
    sentences = _split_sentences(text)
    result_words = 0
    result_sentences = []
    for sentence in sentences:
        words = sentence.split()
        if result_words + len(words) > max_words and result_sentences:
            break
        result_sentences.append(sentence)
        result_words += len(words)
        if result_words >= min_words:
            break
    return " ".join(result_sentences).strip()


def _extract_outro_phrase(text: str, min_words: int = 15, max_words: int = 40) -> str:
    """Extract outro phrase starting at a sentence boundary."""
    sentences = _split_sentences(text)
    result_words = 0
    result_sentences = []
    for sentence in reversed(sentences):
        words = sentence.split()
        if result_words + len(words) > max_words and result_sentences:
            break
        result_sentences.append(sentence)
        result_words += len(words)
        if result_words >= min_words:
            break
    result_sentences.reverse()
    return " ".join(result_sentences).strip()


def _guess_sponsor_from_segment(segment: str) -> str | None:
    """Guess a sponsor name from the first word following a matched ad
    transition phrase in `segment`. Returns None if no phrase matches or the
    following word is filler (an article, "today", etc)."""
    segment_lower = segment.lower()
    for phrase in AD_TRANSITION_PHRASES:
        if phrase in segment_lower:
            idx = segment_lower.find(phrase)
            after = segment[idx + len(phrase):idx + len(phrase) + 30]
            words = after.strip().split()
            if words:
                candidate = words[0].strip('.,!?:')
                # Compare folded: sentence-initial words are capitalized, so a raw
                # compare let "The"/"Today" through. INVALID_SPONSOR_VALUES matches
                # what the detector and pattern creation reject.
                folded = candidate.lower()
                if (candidate
                        and folded not in _SPONSOR_GUESS_SKIP_WORDS
                        and folded not in INVALID_SPONSOR_VALUES):
                    return candidate.title()
    return None


def find_transition_offsets(text: str) -> list[int]:
    """Character offsets of AD_TRANSITION_PHRASES matches in `text`.

    Overlapping/nested matches ("brought to you by" inside "this episode is brought
    to you by") collapse to the earliest offset, extended to the longest phrase there.

    Shared with the split-candidates endpoint so the ad editor proposes exactly the
    dividers a split would use.
    """
    text_lower = text.lower()

    hits = []
    for phrase in AD_TRANSITION_PHRASES:
        idx = text_lower.find(phrase)
        while idx != -1:
            hits.append((idx, len(phrase)))
            idx = text_lower.find(phrase, idx + 1)

    # Earliest offset first; longest phrase first among ties, so the first
    # kept hit at a given start position is the one whose span is used to
    # absorb any nested/overlapping hits that follow.
    hits.sort(key=lambda h: (h[0], -h[1]))

    clusters: list[tuple[int, int]] = []
    for offset, length in hits:
        if clusters and offset < clusters[-1][1]:
            start, end = clusters[-1]
            clusters[-1] = (start, max(end, offset + length))
        else:
            clusters.append((offset, offset + length))

    return [start for start, _ in clusters]


def split_template_text(text: str) -> list[dict]:
    """Segment ad template text at AD_TRANSITION_PHRASES boundaries.

    Returns {'text': str, 'sponsor': Optional[str]} segments, one per sponsor block.
    Nested phrase matches dedupe to one split point (see find_transition_offsets).

    Under 2 split points returns the whole text as one segment with sponsor=None.
    Segments below MIN_TEXT_LENGTH are dropped (whole-text fallback if none remain).
    """
    split_offsets = find_transition_offsets(text)

    if len(split_offsets) < 2:
        return [{'text': text, 'sponsor': None}]

    segments = []
    for i, offset in enumerate(split_offsets):
        start = 0 if i == 0 else offset
        end = split_offsets[i + 1] if i + 1 < len(split_offsets) else len(text)
        segment_text = text[start:end].strip()

        if len(segment_text) < MIN_TEXT_LENGTH:
            continue

        segments.append({
            'text': segment_text,
            'sponsor': _guess_sponsor_from_segment(segment_text),
        })

    if not segments:
        return [{'text': text, 'sponsor': None}]

    return segments


def text_share_duration(duration, part: str, whole: str) -> float | None:
    """The share of `duration` that `part` takes of `whole` by text length; None without both."""
    if isinstance(duration, bool) or not isinstance(duration, (int, float)) or not whole:
        return None
    return duration * len(part) / len(whole)


def can_split_pattern(pattern: dict) -> bool:
    """Whether the pattern has at least two usable text pieces."""
    return bool(pattern.get('is_active')) and len(
        split_template_text(pattern.get('text_template') or '')) > 1


@dataclass
class TextMatch:
    """Represents a text pattern match."""
    pattern_id: int
    start: float
    end: float
    confidence: float
    sponsor: str | None = None
    match_type: str = "content"  # "content", "intro", "outro", "both"
    # Transcript text the phrase aligned to, quoted in the marker reason.
    matched_text: str | None = None
    # Segment category (#565) inherited from the matched pattern, so a
    # re-match of a pattern learned from e.g. a cross_promo marker carries
    # that category into the detection instead of falling back to 'sponsor'.
    category: str | None = None
    # Tier-1 trust (user-created or community pattern); see is_defined_pattern.
    defined: bool = False
    # pattern_ids of matches merged into this one, for match-credit recording.
    absorbed_ids: list = field(default_factory=list)
    # True when an edge came from duration estimation, not matched text
    # (see _estimate_start/end_from_duration); makes the span advisory.
    span_estimated: bool = False
    # 'start' (intro) or 'end' (outro): the only edge grounded in matched text.
    length_anchor: str | None = None
    # Edge neither phrase nor duration placed: 'start' (outro-only) or 'end' (intro-only).
    open_edge: str | None = None
    # Real matched-text time bounds, for capping label reach when
    # span_estimated is True. None when not applicable.
    text_start: float | None = None
    text_end: float | None = None
    # Content-match end before outro refinement pulled the end in, so an
    # end cue inside the matched text can still bound the ad (#838).
    content_end: float | None = None
    # Edge is still a TF-IDF window's, not placed by a phrase; the match is evidence, its extent is not.
    start_unplaced: bool = False
    end_unplaced: bool = False

    @property
    def edge_unplaced(self) -> bool:
        return self.start_unplaced or self.end_unplaced


@dataclass
class AdPattern:
    """Represents a learned ad pattern."""
    id: int
    text_template: str
    intro_variants: list[str]
    outro_variants: list[str]
    sponsor: str | None
    scope: str  # "global", "network", "platform", "podcast"
    podcast_id: str | None = None
    network_id: str | None = None
    dai_platform: str | None = None
    avg_duration: float | None = None
    sponsor_id: int | None = None
    source: str = 'local'  # "local", "community", "imported"
    source_language: str | None = None  # ISO 639-1 code of the transcript the pattern was learned from (#252)
    category: str | None = None  # Segment category (#565); None on a legacy/unmigrated row
    created_by: str | None = None  # 'user', 'auto', 'community'; feeds is_defined_pattern
    synced: bool = False  # community row not protected from sync; scored in its own TF-IDF space

    def __post_init__(self):
        self.avg_duration = positive_duration(self.avg_duration)

    @property
    def is_defined(self) -> bool:
        return is_defined_pattern({'created_by': self.created_by, 'source': self.source})


INDEX_CACHE_FORMAT = 2
INDEX_CACHE_PATH = Path('.cache') / 'text-matcher' / 'tfidf-index.npz'
INDEX_CACHE_LOCK_WAIT_S = 120.0


@dataclass
class _TfidfIndex:
    """One fitted vectorizer and the vectors of the patterns scored with it."""
    vectorizer: object
    vectors: object  # CSR, one row per templated pattern
    row_index: dict  # pattern id -> row
    buckets: dict    # window size -> array of rows (each pattern in its single closest bucket)
    members: list = field(default_factory=list)  # patterns in row order


def _group_key(pattern: AdPattern) -> tuple[bool, bool]:
    """(English stop words, synced): each group gets its own weights, so a synced catalog cannot move a local score."""
    return _is_english(pattern.source_language), pattern.synced


def _new_vectorizer(english: bool):
    from sklearn.feature_extraction.text import TfidfVectorizer
    return TfidfVectorizer(ngram_range=(1, 3), min_df=1, lowercase=True,
                           stop_words='english' if english else None)


def _assemble_index(vectorizer, vectors, members: list[AdPattern]) -> _TfidfIndex:
    """Row index and per-window-size row buckets over fitted vectors."""
    import numpy as np
    sizes: dict = {}
    for row, pattern in enumerate(members):
        tlen = len(pattern.text_template)
        size = min(WINDOW_SIZES, key=lambda ws: abs(ws - tlen))
        if abs(tlen - size) <= size * WINDOW_SIZE_TOLERANCE:
            sizes.setdefault(size, []).append(row)
    return _TfidfIndex(
        vectorizer, vectors, {p.id: row for row, p in enumerate(members)},
        {size: np.array(rows, dtype=np.int64) for size, rows in sizes.items()}, members)


def _fit_index(key: tuple[bool, bool], members: list[AdPattern]) -> _TfidfIndex:
    vectorizer = _new_vectorizer(key[0])
    templates = [p.text_template for p in members]
    # The base vocabulary keeps ad words in the vocabulary even when no pattern uses them.
    vectorizer.fit(templates + [' '.join(BASE_AD_VOCABULARY)])
    return _assemble_index(vectorizer, vectorizer.transform(templates), members)


def _cache_key(snapshot) -> dict:
    """What a saved index must match: one digest of the loaded catalog and index constants, plus format and sklearn."""
    import sklearn
    digest = hashlib.sha256(repr((BASE_AD_VOCABULARY, WINDOW_SIZES, WINDOW_SIZE_TOLERANCE, snapshot)).encode())
    return {'format': INDEX_CACHE_FORMAT, 'sklearn': sklearn.__version__, 'digest': digest.hexdigest()}


def _write_index_cache(path: Path, key: dict, indexes: dict) -> bool:
    """Save the fitted indexes as numpy arrays and one JSON blob (no pickle); False when the write failed."""
    import numpy as np
    arrays, groups = {}, []
    for i, (group, index) in enumerate(indexes.items()):
        vectors = index.vectors.tocsr()
        arrays.update({f'{i}_data': vectors.data, f'{i}_indices': vectors.indices,
                       f'{i}_indptr': vectors.indptr, f'{i}_idf': index.vectorizer.idf_})
        groups.append({'key': list(group), 'shape': list(vectors.shape), 'ids': [p.id for p in index.members],
                       'vocab': {t: int(n) for t, n in index.vectorizer.vocabulary_.items()}})
    arrays['meta'] = np.frombuffer(json.dumps({**key, 'groups': groups}).encode(), dtype=np.uint8)
    return write_bytes_atomic(path, lambda f: np.savez(f, **arrays))


def _read_index_cache(path: Path, key: dict, groups: dict) -> dict | None:
    """The cached indexes when the file matches `key` and the pattern ids of every group, else None."""
    import numpy as np
    from scipy import sparse
    with np.load(path, allow_pickle=False) as archive:
        meta = json.loads(archive['meta'].tobytes())
        if any(meta.get(k) != v for k, v in key.items()) or len(meta['groups']) != len(groups):
            return None
        indexes = {}
        for i, group in enumerate(meta['groups']):
            group_key = tuple(group['key'])
            members = groups.get(group_key)
            if members is None or group['ids'] != [p.id for p in members]:
                return None
            vectors = sparse.csr_matrix(
                (archive[f'{i}_data'], archive[f'{i}_indices'], archive[f'{i}_indptr']),
                shape=tuple(group['shape']))
            idf = archive[f'{i}_idf']
            if vectors.shape != (len(members), len(group['vocab'])) or len(idf) != len(group['vocab']):
                return None
            vectorizer = _new_vectorizer(group_key[0])
            vectorizer.vocabulary_ = group['vocab']
            vectorizer.idf_ = idf
            indexes[group_key] = _assemble_index(vectorizer, vectors, members)
    return indexes


@contextlib.contextmanager
def _index_cache_lock(path: Path):
    """Hold an exclusive lock beside the cache so one worker fits while the rest wait; yields False if it cannot be taken."""
    fd = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(path.with_suffix('.lock'), os.O_CREAT | os.O_RDWR, 0o600)
        deadline = time.monotonic() + INDEX_CACHE_LOCK_WAIT_S
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise TimeoutError('index cache lock wait expired') from None
                time.sleep(0.05)
    except Exception as e:
        logger.warning(f"Text matcher index cache lock unavailable; fitting without the cache: {e}")
        if fd is not None:
            os.close(fd)
        yield False
        return
    try:
        yield True
    finally:
        os.close(fd)


def _joined_word_runs(lowered: str) -> set[str]:
    """Runs of 2 to 5 consecutive words joined without spaces, so 'zip recruiter' yields 'ziprecruiter'."""
    words = re.findall(r'\w+', lowered)
    return {''.join(words[i:i + n]) for n in range(2, 6) for i in range(len(words) - n + 1)}


def _sponsor_named(candidates, text: str, lowered: str, joined_runs) -> bool:
    """Whether any candidate name is in the text as a whole word, or as the same letters split across whole words.

    `joined_runs` is a memoized callable, so the word runs are built only when a direct check fails.
    """
    hits = [c for c in candidates if not c.isascii() or c in lowered]
    if hits and names_in_text(hits, text):
        return True
    joined = None
    for squashed in {re.sub(r'\s+', '', c) for c in candidates} - {''}:
        if joined is None:
            joined = joined_runs()
        if squashed in joined:
            return True
    return False


class TextPatternMatcher:
    """Text pattern matching for repeated ad reads: TF-IDF cosine similarity, RapidFuzz
    intro/outro phrases and sponsor keyword spotting."""

    # (transcript, {(window size, step): windows}); replaced whole when the transcript changes.
    _window_cache = (None, {})

    def __init__(self, db=None, sponsor_service=None):
        """Args: db (loads patterns), sponsor_service (sponsor name lookups)."""
        self.db = db
        self._match_lock = threading.RLock()
        self._aligned_cache: dict[int, list | None] = {}
        self.sponsor_service = sponsor_service
        # One fitted index per (English stop words, synced) group; see _group_key.
        self._indexes: dict[tuple[bool, bool], _TfidfIndex] = {}
        self._patterns: list[AdPattern] = []
        self._initialized = False
        self._pattern_snapshot = None
        # Catalog version the loaded patterns were read at; None forces a read.
        self._catalog_version = None
        # Pattern the loaded catalog was exempted from the cap for (only_pattern_id), if any.
        self._catalog_exempt = None

    def _ensure_initialized(self):
        """Lazy initialization: check scikit-learn is present, then load the patterns."""
        if self._initialized:
            return

        try:
            import sklearn  # noqa: F401
            self._initialized = True

            # Load patterns if database available
            if self.db:
                self._load_patterns()

        except ImportError:
            logger.warning("scikit-learn not available - text pattern matching disabled")
            self._initialized = False

    def is_available(self) -> bool:
        """Check if text pattern matching is available."""
        with self._match_lock:
            self._ensure_initialized()
            return self._initialized

    @staticmethod
    def _matching_pattern_snapshot(patterns):
        """Track fields used by matching, excluding match counters."""
        fields = (
            'id', 'text_template', 'intro_variants', 'outro_variants',
            'sponsor_id', 'sponsor', 'scope', 'podcast_id', 'network_id', 'dai_platform',
            'avg_duration', 'source', 'source_language', 'category',
            'sponsor_segment_category', 'sponsor_active',
            'created_by', 'protected_from_sync',
        )
        return tuple(sorted(tuple(p.get(field) for field in fields)
                            for p in patterns))

    @staticmethod
    def _log_capped(skipped):
        if skipped:
            logger.info(f"{skipped} synced patterns skipped by the per-sponsor cap")

    def _load_patterns(self, patterns=None):
        with self._match_lock:
            return self._load_patterns_locked(patterns)

    def _load_patterns_locked(self, patterns=None):
        """Load ad patterns from database."""
        if not self.db:
            return

        try:
            if patterns is None:
                rows = self.db.get_ad_patterns(active_only=True, for_matching=True)
                patterns = cap_synced_patterns(rows)
                self._log_capped(len(rows) - len(patterns))
            self._patterns = []
            self._indexes = {}

            unreadable = []
            for p in patterns:
                intro_variants = _stored_variants(p.get('intro_variants'))
                outro_variants = _stored_variants(p.get('outro_variants'))
                # Variants that are not a JSON list stay out of matching (see the warning below).
                if intro_variants is None or outro_variants is None:
                    unreadable.append(p['id'])
                    continue

                self._patterns.append(AdPattern(
                    id=p['id'],
                    text_template=p.get('text_template', ''),
                    intro_variants=intro_variants,
                    outro_variants=outro_variants,
                    sponsor=p.get('sponsor'),
                    scope=p.get('scope', 'podcast'),
                    podcast_id=p.get('podcast_id'),
                    network_id=p.get('network_id'),
                    dai_platform=p.get('dai_platform'),
                    avg_duration=p.get('avg_duration'),
                    sponsor_id=p.get('sponsor_id'),
                    source=p.get('source') or 'local',
                    source_language=p.get('source_language'),
                    # The sponsor's operator-set category outranks the stored one.
                    category=p.get('sponsor_segment_category') or p.get('category'),
                    created_by=p.get('created_by'),
                    synced=is_synced_row(p),
                ))
            if unreadable:
                logger.warning(
                    f"Skipped {len(unreadable)} pattern(s) whose intro/outro variants are not a "
                    f"JSON list (ids {unreadable}): they do not match, and a global one blocks a "
                    f"new promotion of its sponsor until it is fixed or deleted")

            snapshot = self._matching_pattern_snapshot(patterns)
            groups: dict = {}
            for pattern in self._patterns:
                if pattern.text_template:
                    groups.setdefault(_group_key(pattern), []).append(pattern)
            if groups:
                self._indexes = self._cached_indexes(snapshot, groups)
                logger.info(f"Loaded {len(self._patterns)} text patterns")

            self._pattern_snapshot = snapshot
            return True
        except Exception as e:
            logger.error(f"Failed to load patterns: {e}")
            return False

    def _index_cache_path(self) -> Path:
        return Path(self.db.data_dir) / INDEX_CACHE_PATH

    def _cached_indexes(self, snapshot, groups: dict) -> dict:
        """The fitted indexes for `groups`: from the cache file when it matches this catalog, else fitted and saved."""
        path = self._index_cache_path()
        key = _cache_key(snapshot)
        with _index_cache_lock(path) as locked:
            if locked:
                try:
                    cached = _read_index_cache(path, key, groups)
                except FileNotFoundError:
                    cached = None
                except Exception as e:
                    logger.warning(f"Text matcher index cache unreadable; refitting: {e}")
                    cached = None
                if cached is not None:
                    logger.info("Loaded the text matcher index from the cache")
                    return cached
            indexes = {group: _fit_index(group, members) for group, members in groups.items()}
            if locked and not _write_index_cache(path, key, indexes):
                logger.warning("Text matcher index cache not saved")
            return indexes

    def find_matches(
        self,
        segments: list[dict],
        podcast_id: str = None,
        network_id: str = None,
        language: str | None = None,
        only_pattern_id: int | None = None,
        dai_platform: str | None = None,
    ) -> list[TextMatch]:
        with self._match_lock:
            return self._find_matches_locked(
                segments, podcast_id, network_id, language, only_pattern_id,
                dai_platform)

    def _refresh_catalog(self, only_pattern_id: int | None) -> bool:
        """Reload when the catalog version or cap exemption changed; False if the read failed."""
        try:
            version = self.db.get_pattern_catalog_version()
        except Exception as e:
            logger.warning(f"Pattern catalog version unavailable; rereading patterns: {e}")
            version = None
        if not isinstance(version, int):
            version = None
        elif version == self._catalog_version and only_pattern_id == self._catalog_exempt:
            return True

        def load():
            return self.db.get_ad_patterns(active_only=True, for_matching=True)

        try:
            # An unknown version is never cached; a known one keys the run's cached rows.
            rows = load() if version is None else scoped_catalog(id(self.db), load, version)
            patterns = cap_synced_patterns(rows, keep_id=only_pattern_id)
        except Exception as e:
            logger.warning(f"Pattern catalog refresh failed; skipping text matches: {e}")
            return False
        if self._matching_pattern_snapshot(patterns) != self._pattern_snapshot:
            if not self._load_patterns(patterns):
                return False
            self._log_capped(len(rows) - len(patterns))
        # Any later commit that changes the catalog moves the version past this value.
        self._catalog_version, self._catalog_exempt = version, only_pattern_id
        return True

    def _find_matches_locked(
        self,
        segments: list[dict],
        podcast_id: str = None,
        network_id: str = None,
        language: str | None = None,
        only_pattern_id: int | None = None,
        dai_platform: str | None = None,
    ) -> list[TextMatch]:
        """Search transcript segments ('start', 'end', 'text') for known ad patterns; returns TextMatch list.

        Args:
            podcast_id / network_id / dai_platform: Optional scope filters.
            language: Optional ISO 639-1 code. Patterns with a different source_language
                are excluded (#252); null means language-agnostic.
            only_pattern_id: Match just this pattern, still scored against the whole catalog.
        """
        if not self.is_available():
            return []
        if self.db and not self._refresh_catalog(only_pattern_id):
            return []
        if not self._patterns:
            return []

        matches = []

        # Build full transcript with segment mapping
        self._aligned_cache = {}
        full_text, segment_map = self._concat_segments(segments)

        if len(full_text.strip()) < MIN_TEXT_LENGTH:
            return []

        # Filter patterns by scope 
        applicable_patterns = self._filter_patterns_by_scope(
            podcast_id, network_id, dai_platform
        )

        # Filter by source_language (#252).
        if language:
            applicable_patterns = [
                p for p in applicable_patterns
                if not getattr(p, 'source_language', None) or p.source_language == language
            ]

        if only_pattern_id is not None:
            applicable_patterns = [p for p in applicable_patterns if p.id == only_pattern_id]

        if not applicable_patterns:
            return []

        # An auto-learned outro with no advertiser or call to action can be
        # show dialogue accidentally stored after the ad. Keep its intro as
        # advisory evidence, but do not let that outro or its template set a cut.
        content_patterns = []
        phrase_patterns = []
        sponsor_brands = {}
        for pattern in applicable_patterns:
            if pattern.is_defined or not pattern.outro_variants:
                content_patterns.append(pattern)
                phrase_patterns.append(pattern)
                continue
            trusted_outros = [
                phrase for phrase in pattern.outro_variants
                if self._outro_has_ad_evidence(phrase, pattern.sponsor, sponsor_brands)
            ]
            phrase_patterns.append(replace(pattern, outro_variants=trusted_outros))
            if len(trusted_outros) == len(pattern.outro_variants):
                content_patterns.append(pattern)

        # Strategy 1: TF-IDF content matching on sliding windows
        content_matches = self._find_content_matches(
            full_text, segments, segment_map, content_patterns
        )
        matches.extend(content_matches)

        # Strategy 2: Fuzzy intro/outro phrase matching
        phrase_matches = self._find_phrase_matches(
            full_text, segments, segment_map, phrase_patterns
        )
        matches.extend(phrase_matches)

        # Merge overlapping matches
        matches = self._merge_matches(matches)

        # Refine boundaries using intro/outro phrases
        matches = self._refine_boundaries(
            matches, segments, phrase_patterns, full_text, segment_map
        )

        # Trim/reject spans that ran past the real ad into show content
        matches = self._constrain_overlong_spans(matches, segments)

        logger.info(
            f"Stage 2 (text pattern) considered {len(applicable_patterns)} patterns "
            f"(of {len(self._patterns)} loaded), matched {len(matches)}"
        )
        return matches

    def _outro_has_ad_evidence(self, phrase: str, sponsor: str | None,
                               sponsor_brands: dict | None = None) -> bool:
        """Whether a clause of phrase names sponsor with an offer or its domain,
        or is the sponsor's name alone.

        sponsor_brands memoizes each sponsor's matcher for one detection pass.
        """
        if not sponsor:
            return False
        if sponsor_brands is None:
            sponsor_brands = {}
        if sponsor not in sponsor_brands:
            names = brand_match_candidates(self._get_sponsor_row(sponsor))
            sponsor_brands[sponsor] = (word_boundary_re(names),
                                       {squash_brand(name) for name in names})
        brand, squashed_names = sponsor_brands[sponsor]
        if brand is None:
            return False
        for clause in _CLAUSE_SPLIT_RE.split(phrase):
            if not brand.search(clause):
                continue
            # A sentence that is the brand and nothing else is a sign-off. The
            # offer wording below is English, so this is what a read in another
            # language has to show.
            if squash_brand(clause) in squashed_names:
                return True
            if COMMERCIAL_CONTEXT_RE.search(clause):
                return True
            if any(squash_brand(label) in squashed_names for label in domain_labels(clause)):
                return True
        return False

    def _filter_patterns_by_scope(
        self,
        podcast_id: str = None,
        network_id: str = None,
        dai_platform: str | None = None,
    ) -> list[AdPattern]:
        """Filter patterns by scope hierarchy.

        Scope rules:
        - Global patterns apply to all podcasts.
        - Network patterns apply to podcasts in the same network.
        - Platform patterns apply to podcasts on the same ad platform; no platform, no match.
        - Podcast patterns apply only to the specific podcast.
        """
        return [
            pattern for pattern in self._patterns
            if pattern_passes_scope(
                pattern.scope, pattern.network_id, pattern.podcast_id,
                podcast_id=podcast_id, network_id=network_id,
                pattern_platform=pattern.dai_platform, platform=dai_platform)
        ]

    def _find_content_matches(
        self,
        full_text: str,
        segments: list[dict],
        segment_map: list[tuple],
        patterns: list[AdPattern]
    ) -> list[TextMatch]:
        """Find matches using TF-IDF content similarity."""
        matches = []

        # The indexes cover ALL patterns; score only the applicable subset so wrong-scope or
        # wrong-language patterns cannot match and the pattern list stays aligned with each matrix.
        applicable_ids = {p.id for p in patterns}
        try:
            for index in self._indexes.values():
                bucketed_ids = set()
                for window_size, rows in index.buckets.items():
                    rows = [row for row in rows.tolist() if index.members[row].id in applicable_ids]
                    if not rows:
                        continue
                    sub_patterns = [index.members[row] for row in rows]
                    bucketed_ids.update(p.id for p in sub_patterns)
                    self._score_windows(
                        full_text, segment_map, segments, matches,
                        sub_patterns, index.vectors[rows], index.vectorizer,
                        window_size, window_size // 3
                    )
                # Applicable patterns outside every window bucket (e.g. templates shorter than
                # ~200 chars) still get TF-IDF matching, from the vectors computed at load.
                leftover = [
                    p for p in patterns
                    if p.id in index.row_index and p.id not in bucketed_ids
                ]
                if leftover:
                    rows = [index.row_index[p.id] for p in leftover]
                    self._score_windows(
                        full_text, segment_map, segments, matches,
                        leftover, index.vectors[rows], index.vectorizer,
                        1500, 500
                    )

        except ImportError:
            # ImportError propagates from _score_windows's local sklearn/numpy imports
            logger.warning("sklearn not available for content matching")
        except Exception as e:
            logger.error(f"Content matching failed: {e}")

        return matches

    def _window_texts(self, full_text, window_size, step_size):
        """(bounds, texts) of the sliding windows long enough to score, built once per transcript and size."""
        if self._window_cache[0] is not full_text:
            self._window_cache = (full_text, {})
        cache = self._window_cache[1]
        if (window_size, step_size) not in cache:
            cache[(window_size, step_size)] = self._build_windows(full_text, window_size, step_size)
        return cache[(window_size, step_size)]

    @staticmethod
    def _build_windows(full_text, window_size, step_size):
        window_bounds = []
        window_texts = []
        for start_pos in range(0, len(full_text) - MIN_TEXT_LENGTH, step_size):
            end_pos = min(start_pos + window_size, len(full_text))
            window_text = full_text[start_pos:end_pos]

            if len(window_text.strip()) < MIN_TEXT_LENGTH:
                continue

            window_bounds.append((start_pos, end_pos))
            window_texts.append(window_text)
        return window_bounds, window_texts

    def _score_windows(self, full_text, segment_map, segments, matches,
                       target_patterns, target_vectors, vectorizer, window_size, step_size):
        """Score sliding windows against a set of pattern vectors.

        Windows go through one batched transform; scores match per-window ones since
        TfidfVectorizer.transform treats each document independently.
        """
        from sklearn.metrics.pairwise import cosine_similarity
        import numpy as np

        def score_row(similarities, start_pos, end_pos, window_len):
            best_idx = np.argmax(similarities)
            best_score = similarities[best_idx]

            if best_score >= 0.4:
                pattern_preview = target_patterns[best_idx] if best_idx < len(target_patterns) else None
                if pattern_preview:
                    pattern_len = len(pattern_preview.text_template) if pattern_preview.text_template else 0
                    logger.debug(
                        f"Pattern match attempt: score={best_score:.3f} "
                        f"threshold={TFIDF_THRESHOLD} pattern_id={pattern_preview.id} "
                        f"sponsor={pattern_preview.sponsor} "
                        f"pattern_len={pattern_len} window_len={window_len}"
                    )

            if best_score >= TFIDF_THRESHOLD:
                pattern = target_patterns[best_idx] if best_idx < len(target_patterns) else None
                if pattern:
                    logger.info(
                        f"Pattern match found: score={best_score:.2f} "
                        f"pattern_id={pattern.id} sponsor={pattern.sponsor} "
                        f"scope={pattern.scope}"
                    )
                    start_time, end_time = self._char_pos_to_time(
                        start_pos, end_pos, segment_map, segments
                    )

                    matches.append(TextMatch(
                        pattern_id=pattern.id,
                        start=start_time,
                        end=end_time,
                        confidence=float(best_score),
                        sponsor=pattern.sponsor,
                        match_type="content",
                        category=pattern.category,
                        defined=pattern.is_defined,
                        start_unplaced=True,
                        end_unplaced=True,
                    ))

        window_bounds, window_texts = self._window_texts(full_text, window_size, step_size)

        if not window_texts:
            return

        try:
            window_matrix = vectorizer.transform(window_texts)
        except Exception as e:
            # A fitted TfidfVectorizer cannot fail per-document, so a batch
            # failure would hit every window individually too; skip scoring.
            logger.warning(f"Content window vectorization failed: {e}")
            return

        all_similarities = cosine_similarity(window_matrix, target_vectors)
        for i, (start_pos, end_pos) in enumerate(window_bounds):
            score_row(all_similarities[i], start_pos, end_pos,
                      len(window_texts[i]))

    def _phrase_search(self, text_lower: str):
        """Fuzzy search of one transcript that runs each distinct phrase once."""
        found = {}

        def find(phrase_lower, required_score):
            if phrase_lower not in found:
                found[phrase_lower] = self._fuzzy_find(text_lower, phrase_lower, required_score)
            return found[phrase_lower]
        return find

    @staticmethod
    def _sponsor_gated(pattern: AdPattern) -> bool:
        """Whether the fuzzy phrase search needs the pattern's sponsor in the transcript; sponsorless patterns never do."""
        return bool(pattern.sponsor) and pattern.category not in SHOW_ONLY_CATEGORIES \
            and not is_non_brand_name(pattern.sponsor)

    def _named_sponsors(self, full_text: str, lowered: str, gated: list[AdPattern]) -> set[str]:
        """Sponsors of the gated patterns whose name or alias the transcript says as a whole word."""
        sponsors = {p.sponsor for p in gated}
        if not sponsors:
            return sponsors
        rows = {}
        try:
            if self.db:
                rows = {row['name']: row for row in self.db.get_known_sponsors(active_only=False)}
        except Exception as e:
            logger.warning(f"Sponsor names unavailable; searching every phrase: {e}")
            return sponsors
        joined = functools.cache(lambda: _joined_word_runs(lowered))
        return {sponsor for sponsor in sponsors
                if _sponsor_named(brand_match_candidates(rows.get(sponsor) or {'name': sponsor}),
                                  full_text, lowered, joined)}

    def _find_phrase_matches(
        self,
        full_text: str,
        segments: list[dict],
        segment_map: list[tuple],
        patterns: list[AdPattern]
    ) -> list[TextMatch]:
        """Find matches using fuzzy intro/outro phrase detection."""
        matches = []

        try:
            full_text_lower = full_text.lower()
            find = self._phrase_search(full_text_lower)
            gated = [p for p in patterns if self._sponsor_gated(p)]
            gated_ids = {p.id for p in gated}
            named = self._named_sponsors(full_text, full_text_lower, gated)

            for pattern in patterns:
                if pattern.id in gated_ids and pattern.sponsor not in named:
                    continue
                # Check intro phrases
                for intro in pattern.intro_variants:
                    if len(intro) < MIN_FUZZY_VARIANT_CHARS:
                        continue

                    intro_lower = intro.lower()
                    required_score = required_fuzzy_score(len(intro_lower))
                    best_pos, best_score, matched = find(intro_lower, required_score)

                    if best_score >= required_score:
                        # Found intro - scan for paired outro or estimate from duration
                        start_time, intro_text_end = self._char_pos_to_time(
                            best_pos, best_pos + len(matched),
                            segment_map, segments
                        )
                        intro_end_pos = best_pos + len(matched)
                        scanned_end = self._scan_for_outro(
                            full_text_lower, segment_map, segments, pattern, intro_end_pos
                        )
                        # Only the intro is grounded: the ad's length runs from its start.
                        end_time, span_estimated = scanned_end, False
                        length_anchor = 'start' if scanned_end is None else None
                        open_edge = None
                        if end_time is None:
                            end_time = self._estimate_end_from_duration(pattern, start_time)
                            span_estimated = end_time is not None
                        if end_time is None:
                            # No stored duration to estimate from: keep to the matched text.
                            span_estimated = self._text_only_span(
                                pattern, start_time, intro_text_end, best_pos, intro_end_pos,
                                segment_map, segments)
                            if span_estimated is None:
                                continue
                            end_time = intro_text_end
                            open_edge = 'end'

                        matches.append(TextMatch(
                            pattern_id=pattern.id,
                            start=start_time,
                            end=end_time,
                            confidence=best_score / 100,
                            sponsor=pattern.sponsor,
                            match_type="intro",
                            category=pattern.category,
                            matched_text=matched,
                            defined=pattern.is_defined,
                            span_estimated=span_estimated,
                            text_start=start_time,
                            text_end=intro_text_end if span_estimated else end_time,
                            length_anchor=length_anchor,
                            open_edge=open_edge,
                        ))

                # Check outro phrases
                for outro in pattern.outro_variants:
                    if len(outro) < MIN_FUZZY_VARIANT_CHARS:
                        continue

                    outro_lower = outro.lower()
                    required_score = required_fuzzy_score(len(outro_lower))
                    best_pos, best_score, matched = find(outro_lower, required_score)

                    if best_score >= required_score:
                        outro_text_start, end_time = self._char_pos_to_time(
                            best_pos, best_pos + len(matched),
                            segment_map, segments
                        )
                        outro_start_pos = best_pos
                        scanned_start = self._scan_for_intro(
                            full_text_lower, segment_map, segments, pattern, outro_start_pos
                        )
                        # Only the outro is grounded: the ad's length runs up to its end.
                        start_time, span_estimated = scanned_start, False
                        length_anchor = 'end' if scanned_start is None else None
                        open_edge = None
                        if start_time is None:
                            start_time = self._estimate_start_from_duration(pattern, end_time)
                            span_estimated = start_time is not None
                        if start_time is None:
                            # No stored duration to estimate from: keep to the matched text.
                            span_estimated = self._text_only_span(
                                pattern, outro_text_start, end_time, best_pos, best_pos + len(matched),
                                segment_map, segments)
                            if span_estimated is None:
                                continue
                            start_time = outro_text_start
                            open_edge = 'start'

                        matches.append(TextMatch(
                            pattern_id=pattern.id,
                            start=start_time,
                            end=end_time,
                            confidence=best_score / 100,
                            sponsor=pattern.sponsor,
                            match_type="outro",
                            category=pattern.category,
                            matched_text=matched,
                            defined=pattern.is_defined,
                            span_estimated=span_estimated,
                            text_start=outro_text_start if span_estimated else start_time,
                            text_end=end_time,
                            length_anchor=length_anchor,
                            open_edge=open_edge,
                        ))

        except Exception as e:
            logger.error(f"Phrase matching failed: {e}")

        return matches

    @staticmethod
    def _concat_segments(segments) -> tuple[str, list[tuple[int, int, int]]]:
        """Join segment texts; map entries are (start_char, end_char, index)."""
        segment_map = []
        full_text = ""
        for i, seg in enumerate(segments):
            start_char = len(full_text)
            full_text += seg.get('text', '') + " "
            segment_map.append((start_char, len(full_text), i))
        return full_text, segment_map

    def _fuzzy_find(
        self, text: str, pattern: str, score_cutoff: float = 0
    ) -> tuple[int, float, str]:
        """Return the best partial-ratio alignment meeting score_cutoff."""
        try:
            if not text or not pattern or len(text) < len(pattern):
                return 0, 0, ''

            align = fuzz.partial_ratio_alignment(
                pattern, text, score_cutoff=score_cutoff
            )
            if not align:
                return 0, 0, ''
            start, end = _tighten_window(pattern, text, align.dest_start, align.dest_end)
            return start, align.score, text[start:end]

        except Exception:
            return 0, 0, ''

    def _fuzzy_find_all(
        self, text: str, phrase: str, score_cutoff: float
    ) -> list[tuple[int, int, float]]:
        """Return every non-overlapping alignment of phrase scoring >= score_cutoff."""
        hits = []
        try:
            work = [(0, text)]
            while work:
                offset, sub = work.pop()
                if len(sub) < len(phrase) or not phrase:
                    continue
                align = fuzz.partial_ratio_alignment(
                    phrase, sub, score_cutoff=score_cutoff
                )
                if not align:
                    continue
                start, end = _tighten_window(phrase, sub, align.dest_start, align.dest_end)
                hits.append((offset + start, offset + end, align.score))
                work.append((offset, sub[:align.dest_start]))
                work.append((offset + align.dest_end, sub[align.dest_end:]))
        except Exception:
            return []
        return sorted(hits)

    @staticmethod
    def _eligible_phrases(variants):
        """Lowercased variants long enough to fuzzy match, with their score cutoff."""
        for phrase in variants:
            if len(phrase) >= MIN_FUZZY_VARIANT_CHARS:
                lower = phrase.lower()
                yield lower, required_fuzzy_score(len(lower))

    def _scan_for_boundary(self, full_text, segment_map, segments, variants,
                           search_start, search_end, extract_time, anchor_at_start):
        """Time of the phrase variant occurrence nearest the anchor end of a text region, or None.

        Nearest means the first start when the anchor is the region start and the last end
        otherwise; the aligner's single pick can be a farther repeat, which stretches the span.
        """
        if not variants:
            return None

        search_region = full_text[search_start:search_end]
        hits = []
        for phrase_lower, required_score in self._eligible_phrases(variants):
            hits.extend(self._fuzzy_find_all(search_region, phrase_lower, required_score))

        if anchor_at_start:
            hits.sort(key=lambda h: (h[0], -h[2]))
        else:
            hits.sort(key=lambda h: (-h[1], -h[2]))

        for start, end, _ in hits:
            time = extract_time(search_start, start, search_region[start:end], segment_map, segments)
            if time is not None:
                return time
        return None

    def _phrase_end_time(self, region_start, pos, matched, seg_map, segs):
        """End time of the segment holding the end of a matched phrase."""
        abs_pos = region_start + pos + len(matched)
        _, end_time = self._char_pos_to_time(
            region_start + pos, abs_pos, seg_map, segs
        )
        return end_time

    def _phrase_start_time(self, region_start, pos, matched, seg_map, segs):
        """Start time of the segment holding the start of a matched phrase."""
        abs_pos = region_start + pos
        start_time, _ = self._char_pos_to_time(
            abs_pos, abs_pos + len(matched), seg_map, segs
        )
        return start_time

    def align_to_template(self, segments, match, template):
        """(start, end) of the template's opening and closing phrases near a match, or None when either is missing."""
        full_text, segment_map = self._concat_segments(segments)
        bounds = self._char_range(segment_map, segments, match.start - ALIGN_PAD_S, match.end + ALIGN_PAD_S)
        if bounds is None:
            return None
        region_start = bounds[0]
        region = full_text[region_start:bounds[1]].lower()
        intro, outro = _extract_intro_phrase(template).lower(), _extract_outro_phrase(template).lower()
        pos, _, matched = self._fuzzy_find(region, intro, required_fuzzy_score(len(intro)))
        if not matched:
            return None
        start = self._phrase_start_time(region_start, pos, matched, segment_map, segments)
        # The closing phrase is searched from the opening on, so an earlier repeat of it is not taken
        tail_start = region_start + pos
        end_pos, _, end_matched = self._fuzzy_find(region[pos:], outro, required_fuzzy_score(len(outro)))
        if not end_matched:
            return None
        end = self._phrase_end_time(tail_start, end_pos, end_matched, segment_map, segments)
        return (start, end) if None not in (start, end) and end > start else None

    def _scan_for_outro(self, full_text, segment_map, segments, pattern, search_from_pos):
        """Scan forward from intro match for a known outro variant."""
        search_end = min(search_from_pos + MAX_SCAN_CHARS, len(full_text))
        return self._scan_for_boundary(
            full_text, segment_map, segments, pattern.outro_variants,
            search_from_pos, search_end, self._phrase_end_time, anchor_at_start=True
        )

    def _scan_for_intro(self, full_text, segment_map, segments, pattern, search_to_pos):
        """Scan backward from outro match for a known intro variant."""
        search_start = max(0, search_to_pos - MAX_SCAN_CHARS)
        return self._scan_for_boundary(
            full_text, segment_map, segments, pattern.intro_variants,
            search_start, search_to_pos, self._phrase_start_time, anchor_at_start=False
        )

    def _text_only_span(self, pattern, start, end, start_char, end_char, segment_map, segments):
        """Whether a phrase-only span stays estimated; None (logged) to drop it.

        Dropped unless every touched segment has word times, the span is positive, within MAX_PHRASE_SPAN_S
        and not the transcript-end fallback. A PHRASE_PAUSE_S pause or a global pattern keeps it held, not cut.
        """
        aligned = []
        if not segments or end <= start:
            reason = 'its text has no positive timing'
        elif end > start + MAX_PHRASE_SPAN_S:
            reason = f'its text runs {end - start:.0f}s, longer than a phrase'
        elif end_char <= segment_map[-1][0] and end >= segments[-1]['end']:
            reason = 'its text timing fell back to the transcript end'
        else:
            aligned = [self._aligned_words(segments[idx]) for seg_start, seg_end, idx in segment_map
                       if seg_start < end_char and start_char < seg_end]
            reason = None if all(aligned) else 'its text has no word times'
        if reason:
            logger.info(f"Dropped a phrase-only match of pattern {pattern.id} at {start:.1f}s "
                        f"(no stored duration): {reason}")
            return None
        if pattern.scope == 'global' and not pattern.is_defined:
            return True
        words = [{'start': word_start, 'end': word_end} for words in aligned
                 for _cs, _ce, word_start, word_end in words
                 if word_start >= start - 0.01 and word_end <= end + 0.01]
        return bool(transcript_gaps(words, PHRASE_PAUSE_S))

    def _estimate_end_from_duration(self, pattern, start_time):
        """Ad end from the pattern's average duration; None when none is learned (NULL or non-positive)."""
        if pattern.avg_duration is None:
            return None
        return start_time + pattern.avg_duration

    def _estimate_start_from_duration(self, pattern, end_time):
        """Ad start from the pattern's average duration; None when none is learned."""
        if pattern.avg_duration is None:
            return None
        return max(0, end_time - pattern.avg_duration)

    def _aligned_words(self, seg):
        """The segment's word alignment from the per-run cache (tests build matchers without __init__)."""
        return cached_segment_words(seg, self.__dict__.setdefault('_aligned_cache', {}))

    def _word_time(self, seg, offset, want_end):
        """Word time for a segment offset using the per-run alignment cache."""
        aligned = self._aligned_words(seg)
        return _word_time(aligned, offset, want_end) if aligned else None

    def _char_pos_to_time(
        self,
        start_char: int,
        end_char: int,
        segment_map: list[tuple],
        segments: list[dict]
    ) -> tuple[float, float]:
        """Convert character positions to timestamps.

        Maps positions in the concatenated text back to word timestamps, falling back
        to segment edges when words are missing or misaligned. Upper bound is exclusive (<).
        """
        start_time = 0.0
        end_time = 0.0
        found_end = False

        # A fuzzy alignment one character off can start or end on a segment
        # separator; move that edge to the segment that holds its words.
        for seg_start, seg_end, seg_idx in segment_map:
            text = segments[seg_idx].get('text') or ''
            if (seg_start <= start_char < seg_end < end_char
                    and not re.search(r'\w', text[start_char - seg_start:])):
                start_char = seg_end
            if (start_char < seg_start <= end_char < seg_end
                    and not re.search(r'\w', text[:end_char - seg_start])):
                end_char = seg_start - 1

        for seg_start, seg_end, seg_idx in segment_map:
            seg = segments[seg_idx]
            # Start time: find segment containing start_char
            if seg_start <= start_char < seg_end:
                word_time = self._word_time(seg, start_char - seg_start, False)
                # A start word on the segment end would equal the next segment's start: keep the segment edge.
                start_time = (seg['start'] if word_time is None or word_time >= seg['end']
                              else word_time)

            # End time: find segment containing end_char
            # Use < for consistency with start_char boundary handling
            if seg_start <= end_char < seg_end or end_char == seg_end and seg_idx == len(segments) - 1:
                word_time = self._word_time(seg, end_char - 1 - seg_start, True) if end_char > seg_start else None
                # Words sharing one timestamp give no extent; keep the segment edge, not the transcript end.
                end_time = seg['end'] if word_time is None or word_time <= start_time else word_time
                found_end = True
                break

        # Fallback when no segment held end_char
        if segments and (not found_end or end_time < start_time):
            end_time = segments[-1]['end']

        return start_time, end_time

    def _merge_matches(self, matches: list[TextMatch]) -> list[TextMatch]:
        """Merge overlapping matches."""
        if not matches:
            return []

        # Sort by start time
        matches.sort(key=lambda m: m.start)

        merged = []
        current = matches[0]

        for match in matches[1:]:
            # Merge only same-sponsor matches within 5s (case-folded; both None counts).
            # Across sponsors one bad anchor drags another's span outward; merging an
            # unattributed match into a named ad lets brand-free content ride along.
            same_sponsor = (
                (current.sponsor or '').lower() == (match.sponsor or '').lower()
            )
            if same_sponsor and match.start <= current.end + 5.0:
                # Merge - a defined (tier-1) match wins ownership regardless
                # of confidence; otherwise keep higher confidence.
                if current.defined != match.defined:
                    best = current if current.defined else match
                    loser = match if current.defined else current
                else:
                    best = current if current.confidence >= match.confidence else match
                    loser = match if best is current else current
                # Any estimated edge on either side keeps the merged span
                # advisory; label reach is capped to the union of grounded
                # text only (None-safe: an estimated edge has no text bound).
                text_starts = [t for t in (current.text_start, match.text_start) if t is not None]
                text_ends = [t for t in (current.text_end, match.text_end) if t is not None]
                # Each merged edge is placed when the match supplying it placed it; sorted by
                # start, so only an equal start can come from both.
                start_unplaced = current.start_unplaced and (
                    current.start < match.start or match.start_unplaced)
                end_unplaced = (current.end_unplaced if current.end > match.end
                                else match.end_unplaced if match.end > current.end
                                else current.end_unplaced and match.end_unplaced)
                current = replace(
                    best,
                    start=min(current.start, match.start),
                    end=max(current.end, match.end),
                    confidence=max(current.confidence, match.confidence),
                    sponsor=best.sponsor or loser.sponsor,
                    match_type="both" if current.match_type != match.match_type else current.match_type,
                    category=best.category if best.defined else (current.category or match.category),
                    absorbed_ids=current.absorbed_ids + match.absorbed_ids + [loser.pattern_id],
                    span_estimated=current.span_estimated or match.span_estimated,
                    # Two matches grounded by the same edge keep it (the merged edge is the
                    # earlier intro start or the later outro end); otherwise no single edge.
                    length_anchor=(current.length_anchor
                                   if current.length_anchor == match.length_anchor else None),
                    open_edge=(current.open_edge
                               if current.open_edge == match.open_edge else None),
                    text_start=min(text_starts) if text_starts else None,
                    text_end=max(text_ends) if text_ends else None,
                    start_unplaced=start_unplaced,
                    end_unplaced=end_unplaced,
                )
            else:
                merged.append(current)
                current = match

        merged.append(current)
        return merged

    def _get_sponsor_row(self, sponsor):
        """Look up a known-sponsor row (name + aliases) for brand matching.

        Falls back to a name-only row when there is no DB or stored sponsor.
        """
        return get_sponsor_row_or_stub(self.db, sponsor)

    def unbacked_new_brand(self, sponsor, text):
        """Whether sponsor would be a new single-word row that text does not back as a brand."""
        if len(sponsor.split()) != 1:
            return False
        if is_known_single_word_sponsor(
                sponsor, registry_name_set(self.db.get_known_sponsors(active_only=True)),
                self.db.get_active_pattern_sponsors()):
            return False
        return not has_brand_evidence(sponsor, text)

    def _brand_bearing_bounds(self, segments, start, end, sponsor_row):
        """Return (first_start, last_end) of the segments overlapping
        [start, end] whose text mentions the sponsor brand as a whole word, or
        (None, None) if none do.

        Word-boundary matching so a short brand like 'Hims' does not match 'whims'
        and anchor the trim on show content. Bounds use min/max, so segment order
        does not matter.
        """
        brand_re = word_boundary_re(brand_match_candidates(sponsor_row))
        if brand_re is None:
            return None, None

        first = None
        last = None
        for seg in segments:
            if seg['end'] <= start or seg['start'] >= end:
                continue
            if brand_re.search(seg.get('text', '').lower()):
                first = seg['start'] if first is None else min(first, seg['start'])
                last = seg['end'] if last is None else max(last, seg['end'])
        return first, last

    def _constrain_overlong_spans(self, matches, segments):
        """Bound spans that ran past the real ad into show content.

        The matcher emits the hull of all matched fragments with no length cap, so a
        false-early anchor or chained merge can stretch a span minutes past the read.
        For each match over MAX_MATCH_DURATION:
        - with a sponsor: shrink to the brand-bearing region; drop if the brand never appears.
        - without a sponsor: drop it (nothing to anchor a trim; a guessed window could cut
          show content). A later stage can still catch a real ad here.
        Shorter spans are returned unchanged.

        Trimming only shrinks a span, so residual failures err toward leaving ad audio in:
        - a real >MAX_MATCH_DURATION read with the brand only mid-span loses its brand-free
          intro/outro from the cut;
        - a real long read whose brand is absent (ASR-garbled, unlisted form) is dropped;
        - a span chaining two same-sponsor reads keeps the interior show content (only
          the edges are bounded).
        """
        constrained = []
        sponsor_rows = {}
        for match in matches:
            if match.end - match.start <= MAX_MATCH_DURATION:
                constrained.append(match)
                continue

            if not match.sponsor:
                logger.info(
                    f"Dropping unattributed text_pattern span "
                    f"{match.start:.1f}-{match.end:.1f}s "
                    f"({match.end - match.start:.0f}s over cap, "
                    f"no sponsor to anchor a trim)"
                )
                continue

            if match.sponsor not in sponsor_rows:
                sponsor_rows[match.sponsor] = self._get_sponsor_row(match.sponsor)
            first, last = self._brand_bearing_bounds(
                segments, match.start, match.end, sponsor_rows[match.sponsor]
            )
            if first is None:
                logger.info(
                    f"Dropping text_pattern span {match.start:.1f}-{match.end:.1f}s: "
                    f"sponsor '{match.sponsor}' absent from "
                    f"{match.end - match.start:.0f}s span (over-cut into content)"
                )
                continue
            new_start = max(match.start, first)
            new_end = min(match.end, last)
            if (new_start, new_end) != (match.start, match.end):
                logger.info(
                    f"Trimming text_pattern span {match.start:.1f}-{match.end:.1f}s -> "
                    f"{new_start:.1f}-{new_end:.1f}s to '{match.sponsor}' brand region"
                )
            constrained.append(replace(match, start=new_start, end=new_end))
        return constrained

    @staticmethod
    def _char_range(segment_map, segments, start, end):
        """Char bounds in full_text of segments overlapping [start, end], or None."""
        spans = [(s, e) for s, e, i in segment_map
                 if segments[i]['end'] > start and segments[i]['start'] < end]
        return (spans[0][0], spans[-1][1]) if spans else None

    def _refine_edge(self, text_lower, segment_map, segments, variants,
                     lo_t, hi_t, extract_time, pattern, match, outro):
        """Phrase-hit time for one edge in [lo_t, hi_t], preferring the largest trim that leaves no pattern match."""
        bounds = self._char_range(segment_map, segments, lo_t, hi_t)
        if bounds is None:
            return None
        lo, hi = bounds
        region = text_lower[lo:hi]
        times = set()
        for phrase, cutoff in self._eligible_phrases(variants):
            for start, end, _ in self._fuzzy_find_all(region, phrase, cutoff):
                t = extract_time(lo, start, region[start:end], segment_map, segments)
                # Hits snap to 20-30s segment edges and _char_pos_to_time falls back
                # to 0.0, so only a time inside the requested window counts.
                if lo_t <= t <= hi_t:
                    times.add(t)
        if not times:
            return None
        pick = max if outro else min
        index = self._indexes.get(_group_key(pattern))
        if index is None or pattern.id not in index.row_index:
            return pick(times)
        inner = sorted((t for t in times if (t <= match.end if outro else t >= match.start)),
                       reverse=not outro)
        outer = [t for t in times if t not in inner]
        spans = [(t, match.end) if outro else (match.start, t) for t in inner]
        for t, still in zip(inner, self._residuals_match(pattern, segments, spans), strict=True):
            if not still:
                return t
        return pick(outer) if outer else None

    def _residuals_match(self, pattern, segments, spans) -> list[bool]:
        """Per (lo_t, hi_t) span, True when the text a trim drops still scores at or above the threshold.

        Bounds are exclusive: a segment that only touches the trim point is not dropped.
        """
        texts = [' '.join(bounded_segment_texts(segments, lo, hi)) if hi > lo else ''
                 for lo, hi in spans]
        live = [i for i, text in enumerate(texts) if text.strip()]
        result = [False] * len(spans)  # empty residual: nothing left to match, accept the trim
        if not live:
            return result
        index = self._indexes[_group_key(pattern)]
        row = index.row_index[pattern.id]
        scores = index.vectorizer.transform([texts[i] for i in live]).dot(
            index.vectors[row].T).toarray().ravel()
        for i, score in zip(live, scores, strict=True):
            if score >= TFIDF_THRESHOLD:
                logger.debug(
                    f"Residual text {spans[i][0]:.1f}-{spans[i][1]:.1f}s still matches "
                    f"pattern {pattern.id} ({score:.2f})"
                )
                result[i] = True
        return result

    def _refine_boundaries(
        self,
        matches: list[TextMatch],
        segments: list[dict],
        patterns: list[AdPattern],
        full_text: str,
        segment_map: list[tuple]
    ) -> list[TextMatch]:
        """Refine match boundaries using intro/outro phrases."""
        refined = []
        text_lower = full_text.lower()

        try:
            for match in matches:
                pattern = next(
                    (p for p in patterns if p.id == match.pattern_id),
                    None
                )

                if not pattern:
                    refined.append(match)
                    continue

                new_start = match.start
                new_end = match.end
                start_unplaced = match.start_unplaced
                end_unplaced = match.end_unplaced

                # Content spans are window-granular, so the phrase may sit well inside the span.
                intro = self._refine_edge(
                    text_lower, segment_map, segments, pattern.intro_variants,
                    match.start - 10.0, match.end, self._phrase_start_time,
                    pattern, match, outro=False
                )
                if intro is not None and match.end - intro >= MIN_AD_DURATION:
                    new_start = intro
                    start_unplaced = False
                outro = self._refine_edge(
                    text_lower, segment_map, segments, pattern.outro_variants,
                    match.start, match.end + 10.0, self._phrase_end_time,
                    pattern, match, outro=True
                )
                if outro is not None and outro - new_start >= MIN_AD_DURATION:
                    new_end = outro
                    end_unplaced = False

                changed = new_start != match.start or new_end != match.end
                if changed:
                    logger.info(
                        f"Refined text match {match.start:.1f}-{match.end:.1f}s -> "
                        f"{new_start:.1f}-{new_end:.1f}s via intro/outro phrase"
                    )
                # Phrases minutes apart can pair across show talk, so a span too long for the read is unplaced.
                if (not (start_unplaced or end_unplaced or match.span_estimated)
                        and new_end - new_start > max_read_length(
                            pattern.avg_duration, pattern.text_template)):
                    logger.info(
                        f"Text match {new_start:.1f}-{new_end:.1f}s (pattern {match.pattern_id}): "
                        f"{new_end - new_start:.0f}s between its phrases is longer than its read"
                    )
                    start_unplaced = end_unplaced = True
                elif start_unplaced or end_unplaced:
                    unplaced = ' and '.join(edge for edge, flag in (
                        ('start', start_unplaced), ('end', end_unplaced)) if flag)
                    logger.info(
                        f"Text match {new_start:.1f}-{new_end:.1f}s (pattern {match.pattern_id}): "
                        f"no phrase placed its {unplaced}, which stays at the matching window"
                    )
                refined.append(replace(
                    match, start=new_start, end=new_end,
                    content_end=match.end if new_end < match.end else None,
                    start_unplaced=start_unplaced, end_unplaced=end_unplaced))

        except Exception as e:
            # Nothing checked the edges or the length between the phrases: hold every match.
            logger.error(f"Boundary refinement failed: {e}")
            return [replace(m, start_unplaced=True, end_unplaced=True) for m in matches]

        return refined

    def _get_text_around_time(
        self,
        segments: list[dict],
        start: float,
        end: float
    ) -> str:
        """Get transcript text within a time range.

        Delegates to utils.text.extract_text_from_segments.
        """
        return extract_text_from_segments(segments, start, end)

    # Reuse centralized constant (superset of the old local set)
    INVALID_SPONSORS = INVALID_SPONSOR_VALUES

    def _pattern_duration_bounds(self) -> tuple[int, int]:
        """Configured [min, max] source-span duration for a learned pattern.

        isinstance, not int(): a MagicMock db converts to 1 and would cap spans at one second.
        """
        def read(key: str, fallback: int) -> int:
            value = self.db.get_setting_int(key, fallback) if self.db else None
            return int(value) if isinstance(value, int) and not isinstance(value, bool) else fallback

        return (read('learning_min_pattern_duration', LEARNING_MIN_PATTERN_DURATION),
                read('learning_max_pattern_duration', LEARNING_MAX_PATTERN_DURATION))

    def _registry(self):
        """The SponsorService backing brand lookups, built from db on first use."""
        if self.sponsor_service is None and self.db is not None:
            self.sponsor_service = SponsorService(self.db)
        return self.sponsor_service

    def _brand_rows(self) -> list[dict]:
        """Registry rows usable as brand matchers, from SponsorService's compiled
        cache so the length and junk-name filters are defined in one place."""
        registry = self._registry()
        if registry is None:
            return []
        try:
            return registry.brand_rows()
        except Exception as e:
            logger.debug(f"Sponsor registry lookup failed: {e}")
            return []

    def brand_patterns(self) -> dict:
        """The registry's compiled brand matchers, so split planning reuses them
        instead of recompiling one regex per brand per call."""
        registry = self._registry()
        if registry is None:
            return {}
        try:
            return registry.compiled_brand_patterns()
        except Exception as e:
            logger.debug(f"Sponsor registry lookup failed: {e}")
            return {}

    def _split_brands(self, sponsor: str, members: list[dict],
                      rows: list[dict]) -> list[dict]:
        """Brand matchers a split may cut on: the registry plus the names this
        marker's own merge members were labeled with."""
        brands = list(rows)
        seen = {(row.get('name') or '').strip().lower() for row in brands}
        for candidate in [sponsor] + [m.get('sponsor') for m in members]:
            name = (candidate or '').strip()
            if name and name.lower() not in seen and not is_non_brand_name(name):
                brands.append(get_sponsor_row_or_stub(None, name))
                seen.add(name.lower())
        return brands

    def _contaminating_brands(self, ad_text: str, sponsor: str,
                              rows: list[dict] = None) -> list[str]:
        """Registry brands other than `sponsor` that are read inside the span.
        Two mentions is the validator's bar for a real read, so a single passing
        name-drop does not block learning."""
        rows = self._brand_rows() if rows is None else rows
        if not rows:
            return []
        declared = (declared_sponsor_names_lower(self._get_sponsor_row(sponsor))
                    if sponsor else set())
        return contaminating_brands(ad_text, declared, rows, self.brand_patterns())

    def split_sources(self, marker: dict, sponsor: str = None,
                      rows: list[dict] = None) -> tuple[list[dict], list[float], list[dict]]:
        """Everything a split of `marker` may cut on: its recorded merge members,
        its measured DAI cut times, and the brands a divider may hand off between.
        Shared by pattern learning and the split editor so both see one set."""
        from split_planning import marker_split_sources

        members, cuts = marker_split_sources(marker or {})
        brands = self._split_brands(
            sponsor or (marker or {}).get('sponsor'), members,
            self._brand_rows() if rows is None else rows)
        return members, cuts, brands

    def create_patterns_from_ad(
        self,
        segments: list[dict],
        start: float,
        end: float,
        sponsor: str = None,
        scope: str = "podcast",
        podcast_id: str = None,
        network_id: str = None,
        episode_id: str = None,
        category: str = None,
        ad: dict = None,
        sponsor_from_reviewer: bool = False,
        keep_disabled_off: bool = False,
        queue_cleanup: bool = False,
        user_confirmed: bool = False,
        source: str = PATTERN_SOURCE_LOCAL,
        allow_unnamed: bool = False,
    ) -> list[dict]:
        """Learn from a detected span, splitting it when it holds several ads.

        A span over the ceiling, with several transition phrases or a second advertiser
        is usually back-to-back reads. Dividers come from the transcript and, for a
        source marker, its merge members and measured DAI cuts. Each piece goes through
        create_pattern_from_ad (all gates run). Returns one {'id', 'start', 'end'} per
        pattern so callers can key an audio fingerprint to its piece.

        sponsor_from_reviewer: a person typed `sponsor`; it vouches only for pieces of that sponsor.
        keep_disabled_off: passed on to create_pattern_from_ad for every piece.
        queue_cleanup: queue each newly inserted pattern for its automatic cleanup review; the caller checked it can run.
        user_confirmed: a person confirmed the span. An edge segment without word times is then learned whole, with
            times kept inside the span; otherwise it is dropped and the times follow the segments kept.
        source: stored on every created pattern (a SponsorBlock read stays sponsorblock).
        allow_unnamed: with no sponsor, learn one whole sponsorless pattern of the span's category; never split.
        """
        if not self.db:
            return []

        # Local import: split_planning imports this module for its phrase list.
        from split_planning import HANDOFF_RE, build_split_candidates, build_split_pieces, hard_divider_times

        reviewer_sponsor = canonical_sponsor_key(sponsor)

        def create(piece_start, piece_end, piece_sponsor,
                   from_split=False, piece_text=None, piece_category=category):
            vouched = (sponsor_from_reviewer and bool(reviewer_sponsor)
                       and canonical_sponsor_key(piece_sponsor) == reviewer_sponsor)
            piece_start, piece_end = max(piece_start, start), min(piece_end, end)
            pattern_id = self.create_pattern_from_ad(
                learning_segments, piece_start, piece_end, sponsor=piece_sponsor,
                scope=scope, podcast_id=podcast_id, network_id=network_id,
                episode_id=episode_id, category=piece_category,
                from_split=from_split, ad_text=piece_text, brand_rows=rows,
                sponsor_from_reviewer=vouched, keep_disabled_off=keep_disabled_off,
                source=source, allow_unnamed=allow_unnamed,
                cleanup_dividers=[t for t in dividers if piece_start < t < piece_end] if queue_cleanup else None)
            return ([{'id': pattern_id, 'start': piece_start, 'end': piece_end}]
                    if pattern_id else [])

        learning_segments = _segments_for_pattern_learning(
            segments, start, end, log_decline=True, untimed_edges='whole' if user_confirmed else 'drop')
        if learning_segments is None:
            return []
        if not user_confirmed:
            lead_dropped, trail_dropped = _dropped_untimed_edges(segments, start, end)
            kept = [seg for seg in learning_segments if (seg.get('text') or '').strip()]
            if (lead_dropped or trail_dropped) and not kept:
                logger.info(f"Not learning from {start:.1f}-{end:.1f}s: no segment lies inside the span")
                return []
            if lead_dropped:
                start = max(start, kept[0].get('start', start))
            if trail_dropped:
                end = min(end, kept[-1].get('end', end))
        segment_bounds = [(seg.get('start', 0.0), seg.get('end', 0.0)) for seg in segments
                          if seg.get('end', 0.0) > start and seg.get('start', 0.0) < end]
        cut_down = bool((ad or {}).get('_cut_down'))
        patterns = self.brand_patterns()

        def trimmed(piece_start, piece_end, piece_sponsor, trim_lead, others, closed_end=True):
            """The piece cut to its sponsor's copy, logged when it moves; None if never named."""
            sponsor_re = (patterns.get(canonical_sponsor(piece_sponsor))
                          or word_boundary_re([piece_sponsor]))
            if sponsor_re is None:
                return None
            other_res = [patterns[name] for name in others
                         if name != canonical_sponsor(piece_sponsor) and name in patterns]
            result = trim_piece_to_read(learning_segments, segment_bounds, piece_start, piece_end,
                                        sponsor_re, other_res, HANDOFF_RE, trim_lead,
                                        min_s=self._pattern_duration_bounds()[0],
                                        closed_end=closed_end)
            if result is None:
                logger.info(f"Learned piece {piece_start:.1f}-{piece_end:.1f}s never names "
                            f"{piece_sponsor}; not learned")
            elif (result[0], result[1]) != (piece_start, piece_end):
                logger.info(f"Trimmed learned piece {piece_start:.1f}-{piece_end:.1f}s to "
                            f"{result[0]:.1f}-{result[1]:.1f}s, the {piece_sponsor} copy")
            return result
        _, max_duration = self._pattern_duration_bounds()
        ad_text = self._get_text_around_time(learning_segments, start, end)
        # Registry rows once per span: every gate and divider source below
        # matches against the same list.
        rows = self._brand_rows()
        members, cuts, brands = self.split_sources(ad or {}, sponsor, rows)
        dividers = hard_divider_times(members, cuts, start, end) if queue_cleanup else []
        member_sponsors = {member_label(m)[0] for m in members} - {None}
        merged_distinct = bool((ad or {}).get('merged_distinct_ads'))
        labeled, intro_label, outro_label, bundled = edge_read_labels(members, start, end)
        contaminated = (len(member_sponsors) > 1 or bundled
                        or bool(self._contaminating_brands(ad_text, sponsor, rows)))
        # Brands another read in this span repeats: a sentence naming one is that read's copy.
        repeated = [name for name, offsets in
                    brand_mention_offsets(ad_text, rows, patterns).items()
                    if len(offsets) >= 2]
        if (end - start <= max_duration
                and len(find_transition_offsets(ad_text)) <= 1
                and not contaminated and not merged_distinct):
            if (ad or {}).get('_member_of') and sponsor:
                piece = trimmed(start, end, sponsor, cut_down, repeated)
                return create(piece[0], piece[1], sponsor, piece_text=piece[2]) if piece else []
            return create(start, end, sponsor, piece_text=ad_text)
        if allow_unnamed and not sponsor:
            logger.info(f"Not learning unnamed span {start:.1f}-{end:.1f}s: it needs splitting")
            return []

        spans = timed_spans_from_segments(learning_segments, start, end)
        times = [c['time'] for c in build_split_candidates(
            spans, start, end, members=members, brands=brands, cuts=cuts,
            compiled=patterns, segments=segments)]
        if not times:
            if merged_distinct:
                logger.info("Skipping pattern learning: merged ads have no reliable divider")
                return []
            if bundled:
                (a_sp, a_cat), (b_sp, b_cat) = intro_label, outro_label
                logger.info(
                    f"Skipping pattern learning: intro and outro come from different reads "
                    f"({a_cat}/{a_sp} vs {b_cat}/{b_sp}) and no divider was found")
                return []
            # Nothing to split on; create_pattern_from_ad logs why it declines.
            return create(start, end, sponsor, piece_text=ad_text)
        if any(span['start'] < cut < span['end']
               for cut in times for span in spans):
            logger.info("Skipping pattern learning: divider crosses untimed speech")
            return []

        pieces = build_split_pieces(spans, start, end, times, brands=brands,
                                    compiled=patterns, sponsor=sponsor)
        if bundled:
            logger.info(
                f"Splitting bundled span {start:.0f}-{end:.0f}s: intro from "
                f"{intro_label[1]}/{intro_label[0]}, outro from "
                f"{outro_label[1]}/{outro_label[0]}")
        # The caller's sponsor names the opening read only when the intro names it too.
        opening_sponsor = sponsor if not bundled or (
            intro_label[0] == member_label({'sponsor': sponsor})[0]) else None
        logger.info(
            f"Splitting {end - start:.0f}s span into {len(pieces)} pieces "
            f"for pattern learning"
        )
        created = []
        for index, piece in enumerate(pieces):
            # No divider sits near the span start, so the caller's sponsor names
            # the opening read; giving it to a later piece would mislabel it.
            piece_sponsor = piece['sponsor'] or (opening_sponsor if index == 0 else None)
            if not piece_sponsor:
                logger.debug(
                    f"Split piece {piece['start']:.0f}-{piece['end']:.0f}s has no "
                    f"sponsor of its own; not learned")
                continue
            # A self-promo piece keeps its own category rather than the span's.
            overlap, cover = max(
                ((overlap_seconds(m['start'], m['end'], piece['start'], piece['end']), m)
                 for m in labeled if m.get('category')),
                key=lambda pair: pair[0], default=(0.0, None))
            piece_category = cover['category'] if overlap > 0 else category
            bounds = trimmed(piece['start'], piece['end'], piece_sponsor,
                             index > 0 or cut_down, repeated,
                             closed_end=index == len(pieces) - 1)
            if bounds is None:
                continue
            created.extend(
                create(bounds[0], bounds[1],
                       canonical_sponsor(piece_sponsor),
                       from_split=True, piece_text=bounds[2],
                       piece_category=piece_category))
        return created

    def single_read_refusal(self, ad: dict, sponsor: str, start: float, end: float) -> str | None:
        """Why a marker (merged distinct ads, or end reads naming different sponsors) cannot be one read without timing."""
        members, _cuts, _brands = self.split_sources(ad or {}, sponsor, self._brand_rows())
        if (ad or {}).get('merged_distinct_ads'):
            return 'merged ads have no reliable divider'
        if edge_read_labels(members, start, end)[3]:
            return 'intro and outro come from different reads and cannot be divided without timing'
        return None

    def _clean_sponsor(self, sponsor: str | None, podcast_id: str) -> str | None:
        """The stored form of a sponsor name, or None (logged) when it cannot name a pattern."""
        # Validate sponsor name before creating pattern
        if not sponsor or len(sponsor.strip()) < 2:
            logger.warning(f"Rejecting pattern: invalid sponsor name '{sponsor}'")
            return None

        sponsor_lower = sponsor.lower().strip()
        if sponsor_lower in self.INVALID_SPONSORS:
            logger.warning(f"Rejecting pattern: generic/invalid sponsor '{sponsor}'")
            return None
        # Segment, structure, and show-name labels arrive here as sponsors when
        # the model has no advertiser to name. podcast_id is the feed slug, and
        # names_the_show compares with separators stripped, so it matches.
        clean_sponsor = sanitize_sponsor_label(sponsor, show_name=podcast_id)
        if clean_sponsor is None:
            logger.warning(
                f"Rejecting pattern: '{sponsor}' is a segment or structure "
                f"name, not an advertiser")
            return None
        # The normalized label is what is stored: a lead-in the model left on
        # ("Sponsored by Acme") would otherwise become the pattern's brand.
        return clean_sponsor

    def create_pattern_from_ad(
        self,
        segments: list[dict],
        start: float,
        end: float,
        sponsor: str = None,
        scope: str = "podcast",
        podcast_id: str = None,
        network_id: str = None,
        episode_id: str = None,
        category: str = None,
        from_split: bool = False,
        ad_text: str = None,
        brand_rows: list[dict] = None,
        sponsor_from_reviewer: bool = False,
        keep_disabled_off: bool = False,
        cleanup_dividers: list[float] | None = None,
        source: str = PATTERN_SOURCE_LOCAL,
        allow_unnamed: bool = False,
    ) -> int | None:
        """Create an ad pattern from a detected ad segment; returns its ID, or None if rejected.

        Args:
            scope: "global", "network" or "podcast"
            episode_id: Tracks pattern origin
            category: Segment category (#565) of the source marker; normalized, and
                None stores NULL (read back as 'sponsor').
            brand_rows: Registry brand rows already resolved by the caller; None looks them up.
            sponsor_from_reviewer: A person typed the sponsor; skips the brand evidence gate only.
            keep_disabled_off: A near-duplicate of a disabled own pattern declines instead of adding an
                active copy. Review corrections set it; the pipeline does not.
            source: The pattern source stored on a new row.
            allow_unnamed: No sponsor is needed; the sponsor-name gates are skipped and the row is sponsorless.
            cleanup_dividers: Queue a newly inserted row for its automatic cleanup review, storing these merge-member
                and DAI times (possibly none) for it; None leaves the row unqueued.
        """
        if not self.db:
            return None

        if allow_unnamed and not sponsor:
            sponsor = None
        else:
            sponsor = self._clean_sponsor(sponsor, podcast_id)
            if sponsor is None:
                return None
            if (not sponsor_from_reviewer and not is_plausible_sponsor_name(sponsor)
                    and not is_known_sponsor_name(self.db, sponsor)):
                logger.warning(f"Rejecting pattern: '{sponsor}' does not look like a brand name")
                return None

        # Reject contaminated multi-ad spans (upper) and short spans (lower): real
        # sponsor reads almost never fit in under 15 seconds (an 8 s span was the
        # canonical false positive).
        MIN_PATTERN_DURATION, MAX_PATTERN_DURATION = self._pattern_duration_bounds()
        duration = end - start
        if duration < MIN_PATTERN_DURATION:
            logger.info(
                f"Skipping pattern creation: duration {duration:.0f}s below "
                f"min {MIN_PATTERN_DURATION}s (likely a fragment or host mention, "
                f"not a sponsor read)"
            )
            return None
        # A piece cut at its own ad transitions has passed the contamination
        # screen, so it may run past the ceiling, but only so far: an undetected
        # transition would otherwise store a pattern of any length.
        ceiling = (MAX_PATTERN_DURATION * LEARNING_SPLIT_DURATION_FACTOR
                   if from_split else MAX_PATTERN_DURATION)
        if duration > ceiling:
            logger.info(
                f"Skipping pattern creation: duration {duration:.0f}s exceeds "
                f"max {ceiling:.0f}s (likely multi-ad contamination)"
            )
            return None

        # A split piece supplies its own text: build_split_pieces cuts on strict
        # overlap and this extractor includes a segment that merely touches the
        # boundary, so re-extracting would pull in the next piece's opening line.
        if ad_text is None:
            learning_segments = _segments_for_pattern_learning(segments, start, end,
                                                               log_decline=True)
            if learning_segments is None:
                return None
            ad_text = self._get_text_around_time(learning_segments, start, end)

        if len(ad_text) < MIN_TEXT_LENGTH:
            logger.debug("Ad text too short for pattern creation")
            return None

        # Sanity check on extracted text length to catch contaminated patterns
        if len(ad_text) > MAX_PATTERN_CHARS:
            logger.info(
                f"Skipping pattern creation: text length {len(ad_text)} exceeds "
                f"max {MAX_PATTERN_CHARS} chars (likely contaminated with multiple ads)"
            )
            return None

        # Extract intro and outro at sentence boundaries
        intro = _extract_intro_phrase(ad_text)
        outro = _extract_outro_phrase(ad_text)

        # Counts positions, not phrase-list entries: "this episode is brought
        # to you by" contains "brought to you by", so the commonest opener in
        # podcasting scored 2 and every read using it was rejected.
        transition_count = len(find_transition_offsets(ad_text))
        if transition_count > 1:
            logger.info(
                f"Skipping pattern creation: found {transition_count} ad transitions - "
                f"likely multi-ad contamination"
            )
            return None

        # Duration alone misses contaminated spans under the ceiling: a second
        # advertiser inside makes the template match neither brand's ad.
        foreign = self._contaminating_brands(ad_text, sponsor, brand_rows)
        if foreign:
            logger.info(
                f"Skipping pattern creation: span also reads "
                f"{', '.join(foreign)} - multi-brand contamination"
            )
            return None

        # Require the brand at least twice in ad_text (also covers "never appears").
        # Real ads repeat it (intro + outro); one mention is a host name-drop, which
        # once became a podcast-scoped pattern via record_verification_misses.
        #
        # Counts substrings, so URL-only brands pass ("DeleteMe" in joindeleteme.com),
        # across name, aliases and whitespace-stripped variants ('statefarm' vs 'State Farm').
        if sponsor:
            sponsor_row = self._get_sponsor_row(sponsor)
            occurrences = count_brand_occurrences(ad_text, sponsor_row)
            if occurrences < 2:
                logger.info(
                    f"Skipping pattern creation: sponsor '{sponsor}' (with aliases) "
                    f"appears only {occurrences}x in ad_text (need >=2) - likely "
                    f"a host name-drop or verification-pass false positive"
                )
                return None
            # A read names its advertiser early. A brand first appearing in
            # the back half usually means the span opens with a different
            # advertiser's read and the label is misattributed.
            onset = first_brand_occurrence(ad_text, sponsor_row)
            if onset is not None and onset > len(ad_text) * LEARNING_BRAND_ONSET_FRACTION:
                logger.info(
                    f"Skipping pattern creation: sponsor '{sponsor}' first appears "
                    f"{onset} of {len(ad_text)} chars in - the opening read "
                    f"likely belongs to a different advertiser"
                )
                return None

        # A bare dictionary word read as a brand would become a sponsor row that
        # later matches ordinary speech.
        if sponsor and not sponsor_from_reviewer and self.unbacked_new_brand(sponsor, ad_text):
            logger.warning(
                f"Rejecting pattern: '{sponsor}' is a new single-word sponsor with no "
                f"domain or promo code in the text backing it as a brand")
            return None

        # Only a span that passed every validation gate above may credit an
        # existing pattern's confirmation_count, and reuses a near-identical
        # existing pattern instead of inserting a duplicate (#565).
        try:
            # Own rows only (local and imported): a learned pattern never credits or reuses a community row.
            existing_patterns = (
                self.db.get_ad_patterns(podcast_id=podcast_id, own_only=True,
                                        active_only=not keep_disabled_off)
                if podcast_id else []
            )
        except Exception:
            existing_patterns = []
        # An active near-duplicate is reused before a disabled one declines.
        existing_patterns = sorted(existing_patterns, key=lambda row: not row.get('is_active', 1))
        for existing_pattern in existing_patterns:
            existing_text = existing_pattern.get('text_template') or ''
            if not existing_text:
                continue
            lang = existing_pattern.get('source_language')
            sim = similarity(canonicalize_for_dedupe(ad_text, lang), canonicalize_for_dedupe(existing_text, lang))
            if sim >= LEARNING_DEDUPE_SIMILARITY_THRESHOLD:
                if not existing_pattern.get('is_active', 1):
                    reason = existing_pattern.get('disabled_reason')
                    logger.info(
                        f"Near-duplicate of disabled pattern #{existing_pattern['id']} "
                        f"(sim {sim:.2f}{f', disabled: {reason}' if reason else ''}); "
                        f"not learning it again"
                    )
                    return None
                logger.info(
                    f"Near-duplicate of pattern #{existing_pattern['id']} "
                    f"(sim {sim:.2f}); updating stats instead of inserting"
                )
                try:
                    self.db.increment_pattern_match(existing_pattern['id'])
                except Exception as e:
                    logger.warning(f"Failed to record dedupe match: {e}")
                return existing_pattern['id']

        try:
            sponsor_id = (
                get_or_create_known_sponsor(self.db, sponsor) if sponsor else None
            )
            # The operator's per-sponsor category outranks the detector's label.
            category = (segment_category_for(sponsor, self.db.get_sponsor_segment_categories())
                        if sponsor else None) or category
            pattern_id = self.db.create_ad_pattern(
                scope=scope,
                text_template=ad_text,
                intro_variants=[intro] if intro else [],
                outro_variants=[outro] if outro else [],
                sponsor_id=sponsor_id,
                podcast_id=podcast_id,
                network_id=network_id,
                created_from_episode_id=episode_id,
                duration=duration,
                source_language=get_pattern_language(self.db, slug=podcast_id),
                category=category if category in SEGMENT_CATEGORIES else None,
                cleanup_queued=None if cleanup_dividers is None else int(time.time()),
                cleanup_hard_times=None if cleanup_dividers is None else json.dumps(cleanup_dividers),
                source=source,
            )

            logger.info(f"Created text pattern {pattern_id} for sponsor: {sponsor or category}")

            # Reload patterns
            self._load_patterns()

            return pattern_id

        except Exception as e:
            logger.error(f"Failed to create pattern: {e}")
            return None

    def split_pattern(self, pattern_id: int) -> list[int]:
        """Split a multi-sponsor pattern into separate patterns.

        Splits at each ad transition phrase into single-sponsor patterns and disables
        the original on success. Returns the new pattern IDs (empty if no split).
        """
        if not self.db:
            logger.error("Cannot split pattern: no database connection")
            return []

        pattern = self.db.get_ad_pattern_by_id(pattern_id)
        if not pattern or not can_split_pattern(pattern):
            return []

        text = pattern['text_template']
        segments = split_template_text(text)
        try:
            prepared = []
            for seg in segments:
                segment = seg['text']
                sponsor = seg['sponsor']
                if sponsor and self.unbacked_new_brand(sponsor, segment):
                    logger.info(
                        f"Split of pattern {pattern_id}: '{sponsor}' has no brand "
                        f"evidence, creating the piece without a sponsor")
                    sponsor = None
                intro = _extract_intro_phrase(segment)
                outro = _extract_outro_phrase(segment)
                prepared.append({
                    'text_template': segment,
                    'intro_variants': [intro] if intro else [],
                    'outro_variants': [outro] if outro else [],
                    'sponsor': sponsor,
                })

            with self.db.transaction(immediate=True) as conn:
                current = conn.execute(
                    "SELECT * FROM ad_patterns WHERE id = ?",
                    (pattern_id,)
                ).fetchone()
                if (not current or not current['is_active']
                        or current['text_template'] != text):
                    return []
                piece_origin, parent_origin = split_origin(dict(current))
                new_ids = []
                for piece in prepared:
                    sponsor = piece.pop('sponsor')
                    piece['sponsor_id'] = (
                        get_or_create_known_sponsor(self.db, sponsor, conn=conn)
                        if sponsor else None)
                    new_id = self.db._create_ad_pattern_conn(
                        conn,
                        scope=current['scope'],
                        duration=text_share_duration(
                            current['avg_duration'], piece['text_template'], text),
                        podcast_id=current['podcast_id'],
                        network_id=current['network_id'],
                        dai_platform=current['dai_platform'],
                        created_from_episode_id=current['created_from_episode_id'],
                        source_language=current['source_language'],
                        category=current['category'],
                        created_by=current['created_by'] or 'auto',
                        **piece_origin,
                        **piece,
                    )
                    if not new_id:
                        raise RuntimeError("Split did not create every pattern")
                    new_ids.append(new_id)
                self.db._update_ad_pattern_conn(
                    conn, pattern_id,
                    is_active=0,
                    disabled_at=utc_now_iso(),
                    disabled_reason=f"Split into patterns: {new_ids}",
                    **parent_origin,
                )
        except Exception:
            logger.exception("Failed to split pattern %s", pattern_id)
            return []

        self._load_patterns()
        return new_ids

    def matches_false_positive(
        self,
        text: str,
        false_positive_texts: list[str],
        threshold: float = 0.75,
        language: str | None = None,
    ) -> tuple[bool, float]:
        """Check if text is similar to any false positive.

        TF-IDF cosine similarity against previously rejected segment texts;
        threshold is the minimum score for a match; English stop words only for English
        (or no) language. Returns (is_match, highest_score).
        """
        if not text or not false_positive_texts or len(text) < MIN_TEXT_LENGTH:
            return False, 0.0

        try:
            from sklearn.feature_extraction.text import TfidfVectorizer
            from sklearn.metrics.pairwise import cosine_similarity

            # Fit on false positive texts + the candidate
            all_texts = false_positive_texts + [text]
            vectorizer = TfidfVectorizer(ngram_range=(1, 3),
                                         stop_words='english' if _is_english(language) else None)
            vectors = vectorizer.fit_transform(all_texts)

            # Compare candidate (last) against all false positives
            candidate_vec = vectors[-1]
            fp_vectors = vectors[:-1]

            similarities = cosine_similarity(candidate_vec, fp_vectors)[0]
            max_similarity = float(max(similarities)) if len(similarities) > 0 else 0.0

            return max_similarity >= threshold, max_similarity

        except ImportError:
            logger.warning("scikit-learn not available for false positive matching")
            return False, 0.0
        except Exception as e:
            logger.warning(f"False positive matching failed: {e}")
            return False, 0.0
