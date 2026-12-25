"""Boundary-refinement helpers for detected ads.

Pure functions over ad dicts and transcript segments. No DB, no LLM client.
Split out of ``ad_detector/__init__.py``.
"""
import copy
import logging
import math
import re
from typing import NamedTuple

from utils.markers import (
    carve_fragment,
    clip_dai_core_spans,
    clip_merge_spans,
    dai_core_spans,
    estimated_text_bounds,
    PATTERN_MEMBER_STAGES,
    EDGE_TOLERANCE,
    inherit_edge,
    invalidate_tail_provenance,
    invalidate_quote_alignment,
    invalidate_word_timed_edges,
    carry_transcript_span,
    mark_distinct_merge,
    note_fold,
    note_merged_members,
    overlaps_any_span,
    quote_edge_valid as _quote_edge_valid,
    recorded_member_spans,
    transcript_gap_differs,
    word_timed_edge_valid,
)
from utils.short_asks import floor_for, is_short_ask
from utils.segments import join_word_segments, word_spans, words_spell_text
from utils.text import get_transcript_text_for_range
from utils.time import overlap_seconds, ranges_overlap
from sponsor_context import domain_labels
from sponsor_service import SponsorService
from utils.ad_content import text_has_ad_content as _text_has_ad_content
from utils.constants import NON_BRAND_WORDS

from config import (
    SHORT_GAP_THRESHOLD,
    MAX_MERGED_DURATION,
    MIN_CONTENT_BETWEEN_ADS_SECONDS,
    BOUNDARY_EXTENSION_WINDOW, BOUNDARY_EXTENSION_MAX,
    BOUNDARY_EXTENSION_CONNECTOR_SKIP, BOUNDARY_EXTENSION_SKIP_MAX,
    CUE_MATCH_STAGE,
    is_edge_cue_snapped,
    AD_CONTENT_URL_PATTERNS,
    AD_CONTENT_PHONE_PATTERNS, AD_COPY_PHRASES, AD_OFFER_PHRASES,
    MIN_KEYWORD_LENGTH, MIN_UNCOVERED_TAIL_DURATION,
    TERMINAL_SNAP_EOF_TOLERANCE_SECONDS,
    AD_CATEGORIES,
    DEFAULT_SEGMENT_ACTION, normalize_segment_category, is_keep_like, is_known_ad,
    SEGMENT_OVERRIDE_CATEGORY, segment_override_action,
    MIN_AD_DURATION_FOR_REMOVAL,
    PATTERN_TAIL_OVERLAP_MAX_RATIO, PATTERN_TAIL_OVERLAP_MAX_SECONDS,
    PATTERN_TIGHTEN_MIN_EXCESS_SECONDS, PATTERN_TIGHTEN_MIN_CONFIDENCE,
    SEGMENT_CATEGORIES,
)

logger = logging.getLogger('podcast.claude')


# Early ad snapping threshold
# If an ad starts within this many seconds of the episode start, snap it to 0:00
# Pre-roll ads often have brief intro audio before detection kicks in
EARLY_AD_SNAP_THRESHOLD = 30.0

# An ad's own start/end quote this long, found in its reported span, keeps the
# span in place when the sponsor keywords are missing there (ASR misspelling).
MIN_POSITION_QUOTE_WORDS = 3


def _edge_locked(ad: dict, edge: str) -> bool:
    """Whether an edge is pinned by a cue snap, a valid quote or valid word timing.

    A cue-cut marker (#874) is bounded by the measured cue, so a return phrase
    after it must not pull the end into the host's speech.
    """
    return (ad.get('detection_stage') == CUE_MATCH_STAGE
            or is_edge_cue_snapped(ad, edge) or _quote_edge_valid(ad, edge)
            or word_timed_edge_valid(ad, edge))

# Transition phrases for intelligent ad boundary detection
# These are used to find precise start/end times using word timestamps

# Phrases that mark ad START (transition INTO ad)
AD_START_PHRASES = [
    "let's take a break",
    "take a quick break",
    "take a moment",
    "word from our sponsor",
    "brought to you by",
    "thanks to our sponsor",
    "thank our sponsor",
    "our sponsor for",
    "sponsored by",
    "a word from",
    "support comes from",
    "supported by",
    "speaking of",
    "but first",
    "first let me tell you",
    "i want to tell you about",
    "let me tell you about",
]
# The explicit sponsor intros, which may pull a word-timed start inward.
AD_SPONSOR_INTRO_PHRASES = [
    "word from our sponsor", "brought to you by", "thanks to our sponsor",
    "our sponsor for", "sponsored by", "support comes from",
]

# Phrases that mark ad END (transition OUT of ad, back to content)
AD_END_PHRASES = [
    "anyway",
    "alright",
    "all right",
    "back to",
    "so let's",
    "okay so",
    "now let's",
    "let's get back",
    "returning to",
    "where were we",
    "as i was saying",
    "moving on",
    "now back to",
    "back to the show",
]


# Common words that appear in ad reasons but are not brand names.
# Module-level alias preserved so existing in-file references and any
# external test introspection continue to work.
_NON_BRAND_WORDS = NON_BRAND_WORDS


def estimated_pattern_replaced_by_precise_ad(marker, claude_ads, action_map):
    if (marker.get('detection_stage') != 'text_pattern'
            or not marker.get('span_estimated')
            or marker.get('pattern_defined')):
        return False
    text = estimated_text_bounds(marker)
    if text is None or text[1] <= text[0]:
        return False
    matches = [ad for ad in claude_ads
               if ad.get('detection_stage') in (None, 'claude')
               and (ad.get('confidence') or 0) >= PATTERN_TIGHTEN_MIN_CONFIDENCE
               and all(_quote_edge_valid(ad, edge)
                       or word_timed_edge_valid(ad, edge)
                       for edge in ('start', 'end'))
               and ad['start'] <= text[0] + EDGE_TOLERANCE
               and ad['end'] >= text[1] - EDGE_TOLERANCE
               and (not marker.get('sponsor') or not ad.get('sponsor')
                    or marker['sponsor'].casefold() == ad['sponsor'].casefold())
               and (action_map is None
                    or effective_resolved_action(marker, action_map)
                    == effective_resolved_action(ad, action_map))]
    return len(matches) == 1


def _quote_words(text) -> list[str]:
    """Casefolded word tokens of a quote or transcript text, punctuation dropped."""
    return re.findall(r'[^\W_]+', str(text or '').casefold())


def align_ad_quote_bounds(ads: list[dict], segments: list[dict]) -> list[dict]:
    """Align exact ad-edge quotes to word times before detections merge."""
    memo = {}
    aligned = []
    for ad in ads:
        start = ad.get('start')
        end = ad.get('end')
        if (not isinstance(start, (int, float)) or not math.isfinite(start)
                or not isinstance(end, (int, float)) or not math.isfinite(end)
                or end <= start):
            aligned.append(ad)
            continue
        start_quote = _quote_words(ad.get('start_text'))
        end_quote = _quote_words(ad.get('end_text'))
        if not (4 <= len(start_quote) <= 30 and 4 <= len(end_quote) <= 30):
            aligned.append(ad)
            continue

        words = []
        for segment in segments:
            if segment['end'] < start - 60 or segment['start'] > end + 60:
                continue
            utterances = _timed_utterances(segment, memo)
            if utterances is None:
                words = []
                break
            words.extend(word for utterance in utterances
                         for word in utterance['words'])
        tokens = []
        for index, word in enumerate(words):
            parts = _quote_words(word['word'])
            tokens.extend((part, index, part_index, len(parts))
                          for part_index, part in enumerate(parts))

        def match(quote):
            hits = []
            for index in range(len(tokens) - len(quote) + 1):
                group = tokens[index:index + len(quote)]
                if (group[0][2] == 0
                        and group[-1][2] == group[-1][3] - 1
                        and [part[0] for part in group] == quote):
                    hits.append((group[0][1], group[-1][1]))
            return hits[0] if len(hits) == 1 else None

        first = match(start_quote)
        last = match(end_quote)
        if first is None or last is None or first[1] >= last[0]:
            aligned.append(ad)
            continue
        if any(words[index + 1]['start'] < words[index]['end'] - 0.05
               for lo, hi in (first, last) for index in range(lo, hi)):
            aligned.append(ad)
            continue
        if (first[0] > 0
                and words[first[0]]['start'] < words[first[0] - 1]['end'] - 0.05
                or last[1] + 1 < len(words)
                and words[last[1] + 1]['start'] < words[last[1]]['end'] - 0.05):
            aligned.append(ad)
            continue
        new_start = words[first[0]]['start']
        new_end = words[last[1]]['end']
        if (new_start < start - EDGE_TOLERANCE or new_end > end + EDGE_TOLERANCE
                or new_start - start > 60 or end - new_end > 60
                or new_end - new_start < MIN_AD_DURATION_FOR_REMOVAL):
            aligned.append(ad)
            continue
        aligned_ad = dict(ad, start=new_start, end=new_end,
                          quote_aligned_start=True, quote_aligned_end=True,
                          quote_start=new_start, quote_end=new_end)
        invalidate_word_timed_edges(aligned_ad)
        aligned.append(aligned_ad)
    return aligned


def refine_ad_boundaries(ads: list[dict], segments: list[dict],
                         barriers: list[dict] | None = None) -> list[dict]:
    """Refine ad boundaries using word timestamps and keyword detection.

    For each ad, look at the segment before/at the start for transition phrases,
    use word timestamps for exact phrase timing, and move the start to the phrase
    start; likewise find return-to-content phrases for the end.

    Args:
        ads: List of detected ad segments
        segments: List of transcript segments with word timestamps
        barriers: Spans an edge must not grow across, such as markers whose
            category the feed keeps

    Returns:
        List of ads with refined boundaries
    """
    if not ads or not segments:
        return ads
    memo = {}

    # Check if we have word timestamps
    if not segments[0].get('words'):
        logger.info("No word timestamps available, skipping boundary refinement")
        return ads

    # Build a lookup structure: for each segment, store its index
    # Segments are sorted by start time
    def find_segment_at_time(target_time: float) -> int:
        """Find the segment index that contains the target time."""
        for i, seg in enumerate(segments):
            if seg['start'] <= target_time <= seg['end']:
                return i
            # If target is between segments, return the earlier one
            if i > 0 and segments[i-1]['end'] < target_time < seg['start']:
                return i - 1
        # Default to last segment if past end
        return len(segments) - 1

    def find_phrase_in_words(words: list[dict], phrases: list[str], search_start: bool = True) -> dict | None:
        """Search for transition phrases in word list.

        Args:
            words: List of word dicts with 'word', 'start', 'end'
            phrases: List of phrases to search for
            search_start: True searches ad START phrases (first match); False
                searches ad END phrases (last match)

        Returns:
            Dict with 'start', 'end', 'phrase' if found, None otherwise
        """
        if not words:
            return None

        # Validate words have required timestamp fields and filter out invalid ones
        valid_words = []
        for w in words:
            word_text = w.get('word', '').strip()
            word_start = w.get('start')
            word_end = w.get('end')

            # Skip words missing timestamps
            if word_start is None or word_end is None:
                continue

            valid_words.append({
                'word': word_text,
                'start': word_start,
                'end': word_end
            })

        if not valid_words:
            logger.warning("No valid word timestamps found, skipping phrase detection")
            return None

        # Build text from validated words for phrase matching
        word_texts = [w['word'].lower() for w in valid_words]
        full_text = ' '.join(word_texts)

        matches = []
        for phrase in phrases:
            phrase_lower = phrase.lower()
            # Find phrase in the concatenated text
            idx = full_text.find(phrase_lower)
            if idx >= 0:
                # Map character position back to word index
                # Track cumulative character position including spaces
                char_count = 0
                start_word_idx = 0
                for i, wt in enumerate(word_texts):
                    # Check if phrase starts within this word
                    word_end_pos = char_count + len(wt)
                    if char_count <= idx < word_end_pos:
                        start_word_idx = i
                        break
                    # Move to next word (+1 for the space separator)
                    char_count = word_end_pos + 1

                # Find end word index based on phrase word count
                phrase_words = phrase_lower.split()
                end_word_idx = min(start_word_idx + len(phrase_words) - 1, len(valid_words) - 1)

                # Validate we have timestamps for both indices
                start_ts = valid_words[start_word_idx]['start']
                end_ts = valid_words[end_word_idx]['end']

                if start_ts is not None and end_ts is not None:
                    matches.append({
                        'start': start_ts,
                        'end': end_ts,
                        'phrase': phrase,
                        'word_idx': start_word_idx
                    })

        if not matches:
            return None

        # Return first match for start phrases, last match for end phrases
        if search_start:
            return min(matches, key=lambda m: m['word_idx'])
        else:
            return max(matches, key=lambda m: m['word_idx'])

    refined_ads = []
    for ad in ads:
        refined = ad.copy()
        original_start = ad['start']
        original_end = ad['end']

        # --- Refine START boundary ---
        # Look at the segment containing ad start AND the previous segment
        start_seg_idx = find_segment_at_time(original_start)

        # Collect words from current and previous segment
        search_words = []
        if start_seg_idx > 0:
            prev_seg = segments[start_seg_idx - 1]
            search_words.extend(prev_seg.get('words', []))
        current_seg = segments[start_seg_idx]
        search_words.extend(current_seg.get('words', []))

        # A word-timed line can begin with show speech before the sponsor cue.
        if (word_timed_edge_valid(ad, 'start')
                and not is_edge_cue_snapped(ad, 'start')
                and not _quote_edge_valid(ad, 'start')):
            inward_words = list(current_seg.get('words', []))
            if start_seg_idx + 1 < len(segments):
                inward_words.extend(segments[start_seg_idx + 1].get('words', []))
            inward_match = find_phrase_in_words(inward_words, AD_SPONSOR_INTRO_PHRASES)
            intro_start = None
            if inward_match:
                intro_start = next(
                    (utterance['start']
                     for seg in segments[start_seg_idx:start_seg_idx + 2]
                     for utterance in (_timed_utterances(seg, memo) or [])
                     if utterance['start'] <= inward_match['start']
                     < inward_match['end'] <= utterance['end']), None)
            if (intro_start is not None
                    and original_start < intro_start < original_end
                    and intro_start <= original_start + BOUNDARY_EXTENSION_WINDOW
                    and original_end - intro_start >= MIN_AD_DURATION_FOR_REMOVAL):
                refined['start'] = intro_start
                refined['word_timed_start'] = intro_start
                refined['start_refined'] = True
                refined['start_phrase'] = inward_match['phrase']

        # Search for start transition phrases (never move a cue-snapped edge)
        start_match = (None if _edge_locked(ad, 'start') else
                       find_phrase_in_words(search_words, AD_START_PHRASES, search_start=True))
        if start_match:
            new_start = start_match['start']
            # Only adjust if it moves start earlier (not later), and not across a barrier
            if new_start < original_start and not overlaps_any_span(
                    barriers, new_start, original_start):
                refined['start'] = max(0, new_start)
                refined['start_refined'] = True
                refined['start_phrase'] = start_match['phrase']
                logger.info(
                    f"Refined ad start: {original_start:.1f}s -> {refined['start']:.1f}s "
                    f"(found '{start_match['phrase']}')"
                )

        # --- Refine END boundary ---
        # Look at the segment containing ad end AND the next segment
        end_seg_idx = find_segment_at_time(original_end)

        # Collect words from current and next segment
        search_words = []
        current_seg = segments[end_seg_idx]
        search_words.extend(current_seg.get('words', []))
        if end_seg_idx < len(segments) - 1:
            next_seg = segments[end_seg_idx + 1]
            search_words.extend(next_seg.get('words', []))

        # A word-timed line can end with the host's return to the show.
        if (word_timed_edge_valid(ad, 'end')
                and not is_edge_cue_snapped(ad, 'end')
                and not _quote_edge_valid(ad, 'end')):
            return_end = None
            for seg in segments[max(0, end_seg_idx - 1):end_seg_idx + 1]:
                for utterance in _timed_utterances(seg, memo) or []:
                    if not utterance['start'] < original_end <= utterance['end'] + 0.05:
                        continue
                    words = [w for w in utterance['words'] if w['end'] <= original_end + 0.05]
                    index = _return_word_index({'words': words})
                    if index:
                        return_end = words[index - 1]['end']
            if (return_end is not None
                    and original_start < return_end < original_end
                    and return_end >= original_end - BOUNDARY_EXTENSION_WINDOW
                    and return_end - refined['start'] >= MIN_AD_DURATION_FOR_REMOVAL):
                refined['end'] = return_end
                refined['word_timed_end'] = return_end
                refined['end_refined'] = True
                refined['end_phrase'] = 'return to show'
                logger.info(
                    f"Refined ad end inward: {original_end:.1f}s -> {return_end:.1f}s "
                    f"(return to the show)")

        # Search for end transition phrases (never move a cue-snapped edge)
        end_match = (None if _edge_locked(ad, 'end') else
                     find_phrase_in_words(search_words, AD_END_PHRASES, search_start=False))
        if end_match:
            # For end phrases, we want the time AFTER the phrase (when content resumes)
            new_end = end_match['end']
            # Only adjust if it moves end later (not earlier), and not across a barrier
            if new_end > original_end and not overlaps_any_span(barriers, original_end, new_end):
                # Get episode duration from last segment
                max_duration = segments[-1]['end'] if segments else float('inf')
                refined['end'] = min(new_end, max_duration)
                refined['end_refined'] = True
                refined['end_phrase'] = end_match['phrase']
                logger.info(
                    f"Refined ad end: {original_end:.1f}s -> {refined['end']:.1f}s "
                    f"(found '{end_match['phrase']}')"
                )

        refined_ads.append(refined)

    return refined_ads


def snap_early_ads_to_zero(ads: list[dict], threshold: float = EARLY_AD_SNAP_THRESHOLD,
                           barriers: list[dict] | None = None) -> list[dict]:
    """Snap ads that start near the beginning of the episode to 0:00.

    Pre-roll ads often have a brief intro or music before the ad content is
    detected, so an ad starting within the threshold of the episode start is
    almost certainly a pre-roll that should start at 0:00.

    Args:
        ads: List of detected ad segments
        threshold: Maximum seconds from start to trigger snapping
        barriers: Spans the snapped ad must not cover; an ad with one before
            its start keeps its start

    Returns:
        List of ads with early ads snapped to 0:00
    """
    if not ads:
        return ads

    snapped = []
    for ad in ads:
        ad_copy = ad.copy()
        if (ad_copy['start'] > 0 and ad_copy['start'] <= threshold
                and not _quote_edge_valid(ad_copy, 'start')
                and not word_timed_edge_valid(ad_copy, 'start')
                and not overlaps_any_span(barriers, 0.0, ad_copy['start'])):
            original_start = ad_copy['start']
            ad_copy['start'] = 0.0
            ad_copy['start_snapped'] = True
            ad_copy['original_start'] = original_start
            logger.info(
                f"Snapped early ad to 0:00: {original_start:.1f}s -> 0.0s "
                f"(was within {threshold:.0f}s threshold)"
            )
        snapped.append(ad_copy)

    return snapped


def _timed_utterances(segment: dict, memo: dict | None = None) -> list[dict] | None:
    """Complete word-timed utterances, or None for unreliable timing; memo is one stage's id(segment) cache."""
    if memo is None:
        return _compute_timed_utterances(segment)
    if id(segment) not in memo:
        memo[id(segment)] = _compute_timed_utterances(segment)
    return memo[id(segment)]


def _compute_timed_utterances(segment: dict) -> list[dict] | None:
    """Return complete word-timed utterances, or None for unreliable timing."""
    words = segment.get('words')
    if not isinstance(words, list) or not words:
        return None
    timed = []
    previous_start = segment['start']
    for word in words:
        if not isinstance(word, dict) or not isinstance(word.get('word'), str):
            return None
        start, end = word.get('start'), word.get('end')
        if (not isinstance(start, (int, float))
                or not isinstance(end, (int, float))
                or not math.isfinite(start) or not math.isfinite(end)
                or start < previous_start - 0.05 or end < start
                or start < segment['start'] - 0.05
                or end > segment['end'] + 0.05
                or not word.get('word', '').strip()):
            return None
        timed.append(word)
        previous_start = start
    segment_text = segment.get('text')
    if not isinstance(segment_text, str):
        return None
    if not words_spell_text(timed, segment_text):
        return None
    utterances = []
    current = []
    abbreviations = {'mr.', 'mrs.', 'ms.', 'dr.', 'prof.', 'st.'}
    for word in timed:
        current.append(word)
        token = word['word'].strip().lower()
        if token.endswith(('.', '!', '?')) and token not in abbreviations:
            utterances.append(current)
            current = []
    if current:
        utterances.append(current)
    return [
        {
            'start': group[0]['start'], 'end': group[-1]['end'],
            'text': join_word_segments(group).lower(),
            'words': group,
            'terminal': group[-1]['word'].strip().endswith(('.', '!', '?')),
        }
        for group in utterances
    ]


def timed_line_segments(segments: list[dict]) -> list[dict]:
    """Split reliable word timing into transcript lines without losing words."""
    lines = []
    for seg in segments:
        # An already split line re-splits to itself; windows are built from split lines.
        utterances = None if seg.get('word_timed_line') else _timed_utterances(seg)
        if utterances is None:
            lines.append(seg.copy())
            continue
        for utterance in utterances:
            words = utterance['words']
            for offset in range(0, len(words), 25):
                group = words[offset:offset + 25]
                lines.append({
                    'start': group[0]['start'],
                    'end': group[-1]['end'],
                    'text': join_word_segments(group),
                    'words': group,
                    'word_timed_line': True,
                })
    return lines


def _timed_ad_evidence_end(utterance: dict,
                           boundary: float | None = None) -> float | None:
    """Locate the last ad indicator without inheriting the whole segment."""
    if _return_word_index(utterance) is not None:
        return None
    words = utterance['words']
    text, positions = word_spans([{'word': w['word'].lower()} for w in words])
    patterns = [*AD_CONTENT_URL_PATTERNS, *AD_CONTENT_PHONE_PATTERNS, *AD_COPY_PHRASES]
    last_index = None
    last_pattern = None
    for pattern in patterns:
        expression = (r'(?<!\w)' if pattern[0].isalnum() else '')
        expression += re.escape(pattern.lower()) + r'(?!\w)'
        for match in re.finditer(expression, text):
            for index, (_, stop) in enumerate(positions):
                if stop >= match.end():
                    if last_index is None or index >= last_index:
                        last_index = index
                        last_pattern = pattern
                    break
    for match in re.finditer(r'\b[a-z0-9-]+\s*\.\s*[a-z]{2,6}\b', text):
        for index, (_, stop) in enumerate(positions):
            if stop >= match.end():
                if last_index is None or index >= last_index:
                    last_index = index
                    last_pattern = 'domain'
                break
    if last_index is None:
        return None
    if last_pattern in {'slash', 'promo code', 'offer code'}:
        if last_index + 1 >= len(words):
            return None
        last_index += 1
    # A terminal sentence is not new ad evidence when its CTA ended before the cut.
    if boundary is not None and words[last_index]['end'] <= boundary:
        return None
    if utterance['terminal']:
        return utterance['end']
    if last_index + 1 < len(words):
        return None
    return words[last_index]['end']


def _return_word_index(utterance: dict) -> int | None:
    tokens = [re.sub(r'^\W+|\W+$', '', word['word'].lower())
              for word in utterance['words']]
    for index, token in enumerate(tokens):
        tail = ' '.join(tokens[index:])
        if any(tail.startswith(phrase + ' ') for phrase in AD_END_PHRASES):
            return index
        if token in {'now', 'okay', 'alright'}:
            if index == 0 or 'back' in tokens[index + 1:index + 6]:
                return index - 1 if index and tokens[index - 1] == 'and' else index
    return None


def _ad_outro_utterance(utterance: dict) -> bool:
    text = utterance['text']
    return bool(re.search(r'\b(?:we thank|thank you|thanks to)\b.*\b(?:support|sponsor)\b', text))


def _ad_connector_utterance(utterance: dict) -> bool:
    return utterance['text'].startswith(('thank you for ', 'we thank them '))


def _supported_ad_utterance(utterance: dict, prior_domains: set,
                            sponsors: set, boundary: float) -> bool:
    text = utterance['text']
    domains = domain_labels(text)
    has_phone = any(pattern in text for pattern in AD_CONTENT_PHONE_PATTERNS)
    has_offer = any(phrase in text for phrase in AD_OFFER_PHRASES)
    solicits = bool(re.search(
        r'\b(?:visit|go to|head to|try|call|sign up|use code|promo code|check out)\b',
        text))
    same_advertiser = bool(domains & (prior_domains | sponsors))
    if utterance['start'] < boundary < utterance['end'] and same_advertiser:
        return True
    return solicits and bool(domains or has_phone or has_offer)


def _bounded_transcript_text(segments: list[dict], start: float,
                             end: float, memo: dict | None = None) -> str:
    words = []
    for segment in segments:
        if segment['end'] <= start or segment['start'] >= end:
            continue
        timed = _timed_utterances(segment, memo)
        if timed is None:
            if start <= segment['start'] and segment['end'] <= end:
                words.append(segment.get('text') or '')
            continue
        words.extend(word['word'].strip() for utterance in timed
                     for word in utterance['words']
                     if word['end'] > start and word['start'] < end)
    return ' '.join(words)


def extend_ad_boundaries_by_content(ads: list[dict], segments: list[dict],
                                    extend_start: bool = True,
                                    podcast_name: str = None,
                                    barriers: list[dict] = None) -> list[dict]:
    """Extend ad boundaries by checking adjacent segments for ad-like content.

    Examines transcript text just before and after each ad boundary; if it holds
    ad indicators (sponsor names, URLs, promotional language) the boundary is
    extended to include it. This addresses DAI ads where detection cuts off ~5
    seconds early, missing the final call-to-action or URL mention.

    Args:
        ads: List of detected ad segments
        segments: List of transcript segments with 'start', 'end', 'text'
        extend_start: Also extend ad starts backwards (the post-reviewer tail
            pass sets this False so it only sweeps trailing CTAs)
        podcast_name: Show name, so the host's own site does not read as ad
            content at a boundary
        barriers: Markers the walk must not extend into (defaults to ``ads``);
            the tail pass passes the full marker set including kept and held

    Returns:
        List of ads with boundaries extended where ad content continues
    """
    memo = {}
    if not ads or not segments:
        return ads

    own_site = SponsorService.own_site_tokens(podcast_name)
    if barriers is None:
        barriers = ads
    extended = []
    for ad in ads:
        ad_copy = ad.copy()
        ad_start = ad['start']
        ad_end = ad['end']
        # Extension may not cross into another detection's span: the
        # neighbour is judged on its own (it may resolve to keep).
        prior_ends = [o['end'] for o in barriers
                      if o is not ad and o.get('end') is not None
                      and o['end'] <= ad_start]
        next_starts = [o['start'] for o in barriers
                       if o is not ad and o.get('start') is not None
                       and o['start'] >= ad_end]
        start_cap = max([ad_start - BOUNDARY_EXTENSION_MAX] + prior_ends)
        end_cap = min([ad_end + BOUNDARY_EXTENSION_MAX] + next_starts)

        # Get the ad's own text to extract sponsor names
        ad_text = _bounded_transcript_text(segments, ad_start, ad_end, memo).lower()
        ad_sponsors = extract_sponsor_names(ad_text, ad.get('reason'),
                                            exclude=own_site)
        ad_domains = domain_labels(ad_text)

        # Check timed words after the ad for a supported CTA continuation.
        if not _edge_locked(ad, 'end'):
            # A short sponsor thank-you can connect two supported CTA lines.
            new_end = ad_end
            skipped = 0
            skipped_time = 0.0
            accepted_domains = set()
            for seg in segments:
                if seg['end'] <= ad_end:
                    continue  # fully inside the ad; a straddler still counts
                if seg['start'] >= end_cap:
                    break  # segments are time-sorted
                utterances = _timed_utterances(seg, memo)
                if utterances is None:
                    break
                stop = False
                for utterance in utterances:
                    if utterance['end'] <= ad_end:
                        continue
                    if utterance['start'] >= end_cap:
                        break
                    return_index = _return_word_index(utterance)
                    if return_index == 0:
                        stop = True
                        break
                    evidence_end = _timed_ad_evidence_end(utterance, ad_end)
                    if (evidence_end is not None and evidence_end > ad_end
                            and _supported_ad_utterance(
                                utterance, ad_domains, ad_sponsors, ad_end)):
                        new_end = min(evidence_end, end_cap)
                        accepted_domains.update(domain_labels(
                            utterance['text']))
                        skipped = 0
                        skipped_time = 0.0
                    elif (skipped and accepted_domains
                          & domain_labels(utterance['text'])
                          and return_index is None
                          and utterance['text'].startswith((
                              'and we thank them', 'we thank them'))):
                        new_end = min(evidence_end or utterance['end'], end_cap)
                        skipped = 0
                        skipped_time = 0.0
                    elif (_ad_outro_utterance(utterance)
                          and return_index is None and new_end > ad_end):
                        new_end = min(utterance['end'], end_cap)
                        skipped = 0
                        skipped_time = 0.0
                    elif (_ad_connector_utterance(utterance)
                          and new_end > ad_end
                          and skipped_time + utterance['end']
                          - max(utterance['start'], ad_end)
                          <= BOUNDARY_EXTENSION_SKIP_MAX):
                        skipped += 1
                        skipped_time += utterance['end'] - max(
                            utterance['start'], ad_end)
                    else:
                        stop = True
                        break
                    if return_index is not None:
                        stop = True
                        break
                if stop:
                    break
                if (skipped > BOUNDARY_EXTENSION_CONNECTOR_SKIP
                        or skipped_time > BOUNDARY_EXTENSION_SKIP_MAX):
                    break
                continue

            if new_end > ad_end:
                logger.info(
                    f"Extended ad end by content: {ad_end:.1f}s -> {new_end:.1f}s "
                    f"(+{new_end - ad_end:.1f}s, sponsors: {ad_sponsors})"
                )
                ad_copy['end'] = new_end
                ad_copy['end_extended_by_content'] = True

        # Check text BEFORE ad start for continuation
        if extend_start and not _edge_locked(ad, 'start'):
            if ad_start > start_cap:
                new_start = ad_start
                # Walk backwards through segments
                for seg in reversed(segments):
                    if seg['end'] <= start_cap:
                        break  # reversed walk: everything earlier is further out
                    if seg['start'] >= ad_start:
                        continue  # fully inside the ad; a straddler still counts
                    utterances = _timed_utterances(seg, memo)
                    if utterances is None:
                        break
                    blocked = False
                    for utterance in reversed(utterances):
                        if utterance['start'] >= ad_start:
                            continue
                        if utterance['end'] <= start_cap:
                            break
                        evidence_end = _timed_ad_evidence_end(
                            utterance)
                        if (evidence_end is None
                                or _return_word_index(utterance) is not None
                                or not _supported_ad_utterance(
                                    utterance, ad_domains, ad_sponsors,
                                    ad_start)):
                            blocked = True
                            break
                        new_start = max(utterance['start'], start_cap)
                    if blocked or (seg['end'] <= ad_start and new_start == ad_start):
                        break

                if new_start < ad_start:
                    logger.info(
                        f"Extended ad start by content: {ad_start:.1f}s -> {new_start:.1f}s "
                        f"(-{ad_start - new_start:.1f}s, sponsors: {ad_sponsors})"
                    )
                    ad_copy['start'] = new_start
                    ad_copy['start_extended_by_content'] = True

        extended.append(ad_copy)

    return extended


def extract_sponsor_names(text: str, ad_reason: str = None,
                          exclude: set = None) -> set:
    """Extract potential sponsor names from transcript text and ad reason.

    Thin alias for SponsorService.extract_sponsors_from_transcript (the canonical
    implementation), kept because call sites and tests import this name.
    """
    return SponsorService.extract_sponsors_from_transcript(
        text, ad_reason, exclude=exclude)


# --- Timestamp validation (Fix 1: Claude hallucination correction) ---


def _extract_ad_keywords(ad: dict) -> list[str]:
    """Extract searchable brand/sponsor keywords from an ad's metadata.

    Uses the sponsor field first, then capitalized words from reason and end_text.
    Returns a lowercase deduplicated list (length >= MIN_KEYWORD_LENGTH).
    """
    keywords = set()

    # Primary: sponsor field (normalize stray/internal whitespace)
    sponsor = ' '.join((ad.get('sponsor') or '').split())
    if sponsor and sponsor.lower() not in {'unknown', 'none'}:
        keywords.add(sponsor.lower())

    # The brand the reason names, resolved by the same labeler that names the
    # marker. Kept alongside the broad sweep below, which casts wider but has
    # no notion of which advertiser the reason named first.
    reason_brand = SponsorService.extract_sponsor_from_reason(ad.get('reason'))
    if reason_brand and len(reason_brand) >= MIN_KEYWORD_LENGTH:
        keywords.add(reason_brand.lower())

    # Secondary: capitalized words from reason and end_text
    for field in ('reason', 'end_text'):
        text = ad.get(field, '')
        if not text:
            continue
        # Find capitalized words (likely brand names)
        caps = re.findall(r'\b[A-Z][a-zA-Z]{2,}\b', text)
        for word in caps:
            low = word.lower()
            if low not in _NON_BRAND_WORDS and len(low) >= MIN_KEYWORD_LENGTH:
                keywords.add(low)

    # For a multi-word sponsor, drop the individual words it decomposes into
    # (e.g. 'capital'/'one' from 'Capital One'); a lone common word like 'one'
    # otherwise relocates an ad onto unrelated editorial text.
    if ' ' in sponsor:
        constituents = set(sponsor.lower().split())
        keywords = {k for k in keywords if ' ' in k or k not in constituents}

    return list(keywords)


def _find_keyword_region(segments: list[dict], keywords: list[str],
                         window_start: float, window_end: float) -> dict | None:
    """Search window segments for keyword occurrences and return the best cluster.

    Clusters segments containing any keyword (merging when gap < 30s) and returns
    the cluster with the most hits as a dict with 'start' and 'end', or None.
    """
    if not keywords or not segments:
        return None

    # Find all segments containing any keyword
    matching_segments = []
    for seg in segments:
        if seg['start'] < window_start or seg['start'] > window_end:
            continue
        text_lower = seg.get('text', '').lower()
        hits = sum(1 for kw in keywords if kw in text_lower)
        if hits > 0:
            matching_segments.append({
                'start': seg['start'],
                'end': seg['end'],
                'hits': hits
            })

    if not matching_segments:
        return None

    # Cluster matching segments (merge if gap < 30s)
    matching_segments.sort(key=lambda x: x['start'])
    clusters = [{'start': matching_segments[0]['start'],
                 'end': matching_segments[0]['end'],
                 'hits': matching_segments[0]['hits']}]

    for seg in matching_segments[1:]:
        last = clusters[-1]
        if seg['start'] - last['end'] < 30.0:
            last['end'] = max(last['end'], seg['end'])
            last['hits'] += seg['hits']
        else:
            clusters.append({'start': seg['start'], 'end': seg['end'],
                             'hits': seg['hits']})

    # Return cluster with most keyword hits
    best = max(clusters, key=lambda c: c['hits'])
    return {'start': best['start'], 'end': best['end']}


def _quoted_at_position(ad: dict, reported_text: str) -> bool:
    """Whether the ad's own start or end quote occurs in its reported span.

    The LLM's anchor quote outranks a sponsor-name substring, which ASR can
    misspell at the real read and which can recur in another ad.
    """
    text = f" {' '.join(_quote_words(reported_text))} "
    for field in ('start_text', 'end_text'):
        quote = _quote_words(ad.get(field))
        if len(quote) >= MIN_POSITION_QUOTE_WORDS and f" {' '.join(quote)} " in text:
            return True
    return False


def validate_ad_timestamps(ads: list[dict], segments: list[dict],
                           window_start: float, window_end: float) -> list[dict]:
    """Validate and correct ad timestamps against actual transcript content.

    For each ad, checks whether its keywords (sponsor, brand names) or its own
    start/end quote appear at the reported position; if not, searches the window
    for where the keywords do and corrects the timestamps. Show segments (intro,
    outro, recap) are never moved: they name no sponsor, so their keywords are
    words from the reason or end quote that can recur anywhere in the show.
    """
    if not ads:
        return []

    validated = []
    for ad in ads:
        if normalize_segment_category(ad.get('category')) not in AD_CATEGORIES:
            validated.append(ad)
            continue

        keywords = _extract_ad_keywords(ad)

        # No extractable keywords: can't validate, pass through
        if not keywords:
            validated.append(ad)
            continue

        # Check if keywords exist at the reported position
        reported_text = get_transcript_text_for_range(
            segments, ad['start'], ad['end']
        ).lower()

        found_at_position = any(kw in reported_text for kw in keywords)

        if found_at_position or _quoted_at_position(ad, reported_text):
            # Timestamps look correct
            validated.append(ad)
            continue

        # Keywords not found at reported position: search the window
        region = _find_keyword_region(segments, keywords, window_start, window_end)

        if region is None:
            # Keywords not found anywhere in window: pass through unchanged
            # (let downstream filtering handle it)
            validated.append(ad)
            continue

        # Correct the timestamps. The end stops at the keyword region so a
        # move never reaches past the speech that justified it. llm_* keep the
        # model's own span, so a relocated ad reads as moved, not as reported.
        original_duration = ad['end'] - ad['start']
        corrected = ad.copy()
        corrected.setdefault('llm_start', ad['start'])
        corrected.setdefault('llm_end', ad['end'])
        corrected['start'] = region['start']
        corrected['end'] = min(region['start'] + original_duration,
                               region['end'], window_end)
        logger.info(
            f"Timestamp correction: ad '{ad.get('reason', '')[:50]}' "
            f"moved from {ad['start']:.1f}-{ad['end']:.1f}s "
            f"to {corrected['start']:.1f}-{corrected['end']:.1f}s "
            f"(keywords: {keywords})"
        )
        validated.append(corrected)

    return validated


# --- Region unpacking helper ---

def _unpack_region(region) -> tuple:
    """Extract (start, end) from a region dict or tuple."""
    if isinstance(region, dict):
        return region['start'], region['end']
    return region[0], region[1]


def tighten_pattern_regions(claude_ads: list[dict], pattern_matched_regions: list,
                            all_ads: list[dict], action_map,
                            slug=None, episode_id=None) -> None:
    """Snap an oversized pattern span to the one LLM detection inside it.

    A pattern span is minted from a stored average duration, so it can far
    overrun the actual read, while LLM edges are word-timestamped. Left
    oversized, its edges sit far from any splice evidence and the whole span gets
    held while the precise detection is dropped as covered. Mutates the region
    and its marker.
    """
    for region in pattern_matched_regions:
        marker = region_marker(region, all_ads)
        if marker and marker.get('span_estimated'):
            guessed = guessed_marker_edge(marker)
            if guessed is None:
                continue
            text_start, text_end = estimated_text_bounds(marker)
            estimated_end = guessed == 'end'
            anchors = [a for a in claude_ads
                       if (a.get('confidence') or 0) >= PATTERN_TIGHTEN_MIN_CONFIDENCE
                       and (action_map is None
                            or effective_resolved_action(a, action_map)
                            == DEFAULT_SEGMENT_ACTION)
                       and a['start'] <= text_start + 1.0
                       and a['end'] >= text_end - 1.0]
            if len(anchors) != 1:
                continue
            anchor = anchors[0]
            matched_seconds = text_end - text_start
            if estimated_end:
                new_end = max(text_end, anchor['end'])
                if (region['end'] - new_end < PATTERN_TIGHTEN_MIN_EXCESS_SECONDS
                        or (matched_seconds < MIN_AD_DURATION_FOR_REMOVAL
                            and anchor['end'] - text_end < MIN_AD_DURATION_FOR_REMOVAL)):
                    continue
                marker['end'] = region['end'] = new_end
            else:
                new_start = min(text_start, anchor['start'])
                if (new_start - region['start'] < PATTERN_TIGHTEN_MIN_EXCESS_SECONDS
                        or (matched_seconds < MIN_AD_DURATION_FOR_REMOVAL
                            and text_start - anchor['start'] < MIN_AD_DURATION_FOR_REMOVAL)):
                    continue
                marker['start'] = region['start'] = new_start
            logger.info(
                f"[{slug}:{episode_id}] Tightened estimated pattern marker "
                f"to LLM bound (pattern #{region.get('pattern_id')})")
            continue
        inside = [
            a for a in claude_ads
            if a['start'] >= region['start'] - 1.0
            and a['end'] <= region['end'] + 1.0
            and (a.get('confidence') or 0) >= PATTERN_TIGHTEN_MIN_CONFIDENCE
            and (action_map is None
                 or effective_resolved_action(a, action_map)
                 == DEFAULT_SEGMENT_ACTION)
        ]
        if len(inside) != 1:
            continue
        tight = inside[0]
        # A fragment below its cut minimum would get the whole pattern span rejected.
        if tight['end'] - tight['start'] < floor_for(tight, MIN_AD_DURATION_FOR_REMOVAL):
            continue
        excess = ((tight['start'] - region['start'])
                  + (region['end'] - tight['end']))
        if excess < PATTERN_TIGHTEN_MIN_EXCESS_SECONDS:
            continue
        for marker in all_ads:
            if region_matches_marker(region, marker):
                logger.info(
                    f"[{slug}:{episode_id}] Tightened pattern marker "
                    f"{region['start']:.1f}s-{region['end']:.1f}s to LLM "
                    f"bounds {tight['start']:.1f}s-{tight['end']:.1f}s "
                    f"(pattern #{region.get('pattern_id')}, "
                    f"overshoot {excess:.1f}s)")
                marker['start'], marker['end'] = tight['start'], tight['end']
                if is_short_ask(tight):
                    # The marker now is the flagged ask; downstream floors read its flag.
                    for key in ('category', 'short_ask', 'short_ask_origin'):
                        marker[key] = tight[key]
                break
        region['start'], region['end'] = tight['start'], tight['end']


def region_matches_marker(region: dict, marker: dict) -> bool:
    """True when a pattern region and a marker share pattern_id and bounds."""
    return (marker.get('pattern_id') == region.get('pattern_id')
            and abs(marker['start'] - region['start']) < 0.01
            and abs(marker['end'] - region['end']) < 0.01)


# Matched text this close to a span edge counts as matching that edge.
ESTIMATED_EDGE_SLACK_SECONDS = 1.0


def region_marker(region: dict, all_ads: list[dict]) -> dict | None:
    """The pattern marker a region was minted with, if it is still present."""
    return next((m for m in all_ads if region_matches_marker(region, m)), None)


def guessed_marker_edge(marker: dict) -> str | None:
    """Which edge of a duration-estimated pattern marker a stored average guessed.

    An estimated span matched only its intro (the end is start + avg_duration)
    or only its outro (the start is end - avg_duration). Returns 'end' or
    'start', or None when the span is not estimated, its matched text claims no
    audio inside it, or the text sits away from both edges (no side is known
    to be the matched one).
    """
    text = estimated_text_bounds(marker)
    if text is None:
        return None
    text_start, text_end = text
    if text_end <= text_start:
        return None
    end_guessed = text_end < marker['end'] - ESTIMATED_EDGE_SLACK_SECONDS
    start_guessed = text_start > marker['start'] + ESTIMATED_EDGE_SLACK_SECONDS
    if end_guessed == start_guessed:
        return None
    return 'end' if end_guessed else 'start'


def record_absorbed_detection(ad: dict, coverage_regions: list,
                              all_ads: list[dict]) -> None:
    """Record a covered LLM ad as a member of each pattern marker absorbing it."""
    stage = ad.get('detection_stage')
    member = dict(ad, detection_stage=stage if stage == 'keep_content' else 'claude')
    for region in coverage_regions:
        if not isinstance(region, dict):
            continue
        marker = region_marker(region, all_ads)
        if (marker is None or marker['start'] >= ad['end']
                or marker['end'] <= ad['start']):
            continue
        # Recorded before the merge step invalidates the ad's quote edges.
        note_merged_members(marker, member)
        clip_merge_spans(marker, marker['start'], marker['end'])


# --- Uncovered tail preservation (Fix 2) ---

def removal_coverage_regions(pattern_matched_regions: list, action_map) -> list:
    """Pattern regions eligible to shadow (trim) a Claude detection.

    A keep-resolving pattern region never cuts, so letting it cover a
    remove-resolving detection would trim the only marker that could remove the
    ad. Regions without category information (bare tuples, uncategorized
    patterns) resolve to the default remove action and stay eligible.
    """
    if action_map is None:
        return pattern_matched_regions
    return [
        region for region in pattern_matched_regions
        if not isinstance(region, dict)
        or effective_resolved_action(region, action_map)
        == DEFAULT_SEGMENT_ACTION
    ]


def weak_detection_extends_pattern(a: dict, b: dict) -> bool:
    """Whether one marker is a weak LLM detection overlapping the other and
    reaching past its edge.

    Weak is below PATTERN_TIGHTEN_MIN_CONFIDENCE; the other marker is a
    text-pattern or fingerprint marker. Only an overlap counts: validation never
    merges overlapping markers, but it re-merges touching or close
    same-category ones, so keeping those apart would only cost the pattern its stage.

    Folding the two would move the pattern's edge on weak evidence and cut the
    extension on the pattern's confidence.
    """
    for pattern, llm in ((a, b), (b, a)):
        if (pattern.get('detection_stage') in PATTERN_MEMBER_STAGES
                and llm.get('detection_stage') == 'claude'
                and (llm.get('confidence') or 0) < PATTERN_TIGHTEN_MIN_CONFIDENCE
                and llm['start'] < pattern['end'] and llm['end'] > pattern['start']
                and (llm['start'] < pattern['start'] - EDGE_TOLERANCE
                     or llm['end'] > pattern['end'] + EDGE_TOLERANCE)):
            return True
    return False


class GuessedEdges(NamedTuple):
    """Guessed pattern edges as (time, confidence a detection needs to pass it)."""
    ends: list[tuple[float, float]]
    starts: list[tuple[float, float]]


def estimated_region_edges(regions: list, all_ads: list[dict]) -> GuessedEdges:
    """Edges of pattern regions that a stored average duration guessed.

    Each edge comes with the confidence a detection needs for its audio past
    that edge to be kept however short. A pattern marker with a guessed edge
    is held unless a member at the cut bar measured it, so validation judges
    the detection's own confidence. A defined (user or community) pattern
    still asks PATTERN_TIGHTEN_MIN_CONFIDENCE, so a short tail past the guess
    below that bar stays dropped.
    """
    edges = GuessedEdges([], [])
    for region in regions:
        if not isinstance(region, dict):
            continue
        marker = region_marker(region, all_ads)
        guessed = guessed_marker_edge(marker) if marker else None
        if guessed is None:
            continue
        needed = (PATTERN_TIGHTEN_MIN_CONFIDENCE
                  if region.get('pattern_defined') else 0.0)
        if guessed == 'end':
            edges.ends.append((region['end'], needed))
        else:
            edges.starts.append((region['start'], needed))
    return edges


def get_uncovered_portions(ad: dict, covered_regions: list,
                           min_duration: float = None,
                           estimated_edges: GuessedEdges | None = None) -> list[dict]:
    """Find portions of an ad not covered by pattern-matched regions.

    Rather than binary "covered or not", returns the uncovered gaps (head,
    middle, tail) as separate ad segments.

    Args:
        ad: Ad dict with 'start' and 'end'
        covered_regions: List of region dicts or (start, end) tuples
        min_duration: Minimum duration of an uncovered portion to keep
            (defaults to MIN_UNCOVERED_TAIL_DURATION)
        estimated_edges: Guessed region edges from ``estimated_region_edges``.
            A gap that begins at a guessed end (or ends at a guessed start) is
            kept whatever its length when the ad is confident enough for that
            edge: the detection measured audio the pattern only assumed, so
            dropping it would let the guess overrule the measurement.

    Returns:
        List of ad copies for the uncovered portions; empty if fully covered;
        the original ad if >50% is uncovered.
    """
    if min_duration is None:
        min_duration = MIN_UNCOVERED_TAIL_DURATION

    ad_start = ad['start']
    ad_end = ad['end']
    ad_duration = ad_end - ad_start

    if ad_duration <= 0:
        return []

    # Clip covered regions to ad boundaries and collect
    clipped = []
    for region in covered_regions:
        cov_start, cov_end = _unpack_region(region)
        c_start = max(cov_start, ad_start)
        c_end = min(cov_end, ad_end)
        if c_start < c_end:
            clipped.append((c_start, c_end))

    if not clipped:
        # No overlap at all: return original ad
        return [ad]

    # Merge overlapping coverage regions
    clipped.sort()
    merged_coverage = [clipped[0]]
    for start, end in clipped[1:]:
        last_start, last_end = merged_coverage[-1]
        if start <= last_end:
            merged_coverage[-1] = (last_start, max(last_end, end))
        else:
            merged_coverage.append((start, end))

    # Calculate total covered duration
    total_covered = sum(end - start for start, end in merged_coverage)

    # If >50% uncovered, overlap is incidental: return original ad
    if total_covered / ad_duration <= 0.5:
        return [ad]

    # Identify uncovered gaps
    uncovered = []
    cursor = ad_start

    for cov_start, cov_end in merged_coverage:
        if cursor < cov_start:
            uncovered.append((cursor, cov_start))
        cursor = max(cursor, cov_end)

    # Trailing tail
    if cursor < ad_end:
        uncovered.append((cursor, ad_end))

    # Filter by minimum duration, except a gap past a guessed edge
    confidence = ad.get('confidence') or 0
    guessed = estimated_edges or GuessedEdges([], [])

    def _past_guess(s, e):
        return (any(abs(s - t) <= EDGE_TOLERANCE and confidence >= needed
                    for t, needed in guessed.ends)
                or any(abs(e - t) <= EDGE_TOLERANCE and confidence >= needed
                       for t, needed in guessed.starts))

    uncovered = [(s, e) for s, e in uncovered
                 if (e - s) >= min_duration or _past_guess(s, e)]

    if not uncovered:
        # Fully covered (no significant gaps)
        return []

    # Build ad copies for each uncovered portion
    return [carve_fragment(ad, start, end) for start, end in uncovered]


def _merge_ad_pair(current_ad: dict, next_ad: dict, gap_desc: str = "") -> None:
    """Fold ``next_ad`` into ``current_ad`` in place.

    Shared by both merge passes so their bookkeeping (end extension, confidence,
    reason, sponsor, cue evidence) stays consistent. Pass-specific fields
    (sponsor_names, gap text) are set by the caller; ``gap_desc`` is appended to
    the merged reason when set (filler-gap pass).
    """
    mark_distinct_merge(current_ad, next_ad)
    carry_transcript_span(current_ad, next_ad)
    # A fold is a union: a nested next_ad must not pull the measured end inward.
    extends = next_ad['end'] > current_ad['end']
    if extends:
        invalidate_tail_provenance(current_ad, next_ad['end'])
        inherit_edge(current_ad, next_ad, 'end')
        # Only the later fragment's tail-sweep flag describes the new end edge.
        if next_ad.get('end_extended_by_content'):
            current_ad['end_extended_by_content'] = True
        if next_ad.get('tail_splice_snap') is not None:
            snap = next_ad['tail_splice_snap']
            current_ad['tail_splice_snap'] = (
                dict(snap) if isinstance(snap, dict) else snap)
        if next_ad.get('end_text'):
            current_ad['end_text'] = next_ad['end_text']
    # Merged span stays cue-backed if either fragment is. Only a record that
    # describes a merged edge keeps its edge key; the rest is interior evidence.
    cur_snap = current_ad.get('cue_snap')
    next_snap = next_ad.get('cue_snap')
    cur = copy.deepcopy(cur_snap) if isinstance(cur_snap, dict) else {}
    nxt = copy.deepcopy(next_snap) if isinstance(next_snap, dict) else {}
    if cur or nxt:
        merged = cur
        if extends:
            merged.pop('end', None)
            if 'end' in nxt:
                merged['end'] = nxt.pop('end')
        if ('start' not in merged and 'start' in nxt
                and abs(next_ad['start'] - current_ad['start']) <= 0.05):
            merged['start'] = nxt.pop('start')
        for edge in ('start', 'end'):
            if edge in nxt:
                merged.setdefault('interior', {})[edge] = nxt[edge]
        current_ad['cue_snap'] = merged
    invalidate_quote_alignment(current_ad)
    invalidate_word_timed_edges(current_ad)
    current_ad['confidence'] = max(current_ad.get('confidence', 0.0),
                                   next_ad.get('confidence', 0.0))

    # Reason concat: keep both fragments' reasons plus any gap annotation.
    gap_note = f" ({gap_desc})" if gap_desc else ""
    if current_ad.get('reason') and next_ad.get('reason'):
        inner = f"; {gap_desc}" if gap_desc else ""
        current_ad['reason'] = f"{current_ad['reason']} (merged with: {next_ad['reason']}{inner})"
    elif next_ad.get('reason'):
        current_ad['reason'] = f"{next_ad['reason']}{gap_note}"

    # Sponsor field: do not let None overwrite a real value.
    if current_ad.get('sponsor') is None and next_ad.get('sponsor') is not None:
        current_ad['sponsor'] = next_ad['sponsor']

    if next_ad.get('detection_stage') == 'cue_pair' or current_ad.get('detection_stage') == 'cue_pair':
        current_ad['detection_stage'] = 'cue_pair'


def _gap_only_text(segments: list[dict], gap_start: float, gap_end: float) -> str:
    """Transcript text lying strictly inside a gap.

    get_transcript_text_for_range is inclusive at both ends, so asking for the
    span between two ads also returns their own boundary segments, which makes
    "does the gap mention the sponsor?" yes for any gap when both ads name it.
    Boundary-straddling segments are dropped rather than clipped (partial ad text
    would reintroduce the contamination); losing a little gap text only biases
    toward leaving ads separate.
    """
    return ' '.join(
        seg.get('text', '') for seg in segments
        if seg.get('start', 0.0) >= gap_start and seg.get('end', 0.0) <= gap_end
    )


# Phrases that mark transcript as ad copy rather than conversation. The
# generic ones in AD_CONTENT_PROMO_PHRASES ('visit', 'go to', 'check out') are
# left out on purpose: hosts say those while talking.
GAP_AD_COPY_PHRASES = ('use code', 'promo code', 'offer code', 'coupon', 'dot com',
                       'slash', 'percent off', 'free trial')
GAP_AD_COPY_MIN_SHARE = 0.5


def _gap_ad_copy_seconds(segments: list[dict], gap_start: float, gap_end: float,
                         sponsors: set) -> float:
    """Speech seconds inside a gap whose text carries an ad indicator."""
    names = {s.lower() for s in sponsors or ()}
    total = 0.0
    for seg in segments:
        if seg.get('start', 0.0) < gap_start or seg.get('end', 0.0) > gap_end:
            continue
        text = (seg.get('text') or '').lower()
        if not text.strip():
            continue
        markers = (*names, *AD_CONTENT_URL_PATTERNS, *AD_CONTENT_PHONE_PATTERNS,
                   *GAP_AD_COPY_PHRASES)
        if any(marker in text for marker in markers):
            total += seg['end'] - seg['start']
    return total


def _gap_blocked(barriers, gap_start: float, gap_end: float,
                 current_ad: dict, next_ad: dict) -> bool:
    """Whether a barrier (kept audio, or a known marker for repeat twins) lies in the gap.

    Callers check it last, where the pair would otherwise merge. The ads after the
    barrier then start their own marker, but the 300 s merged-length limit keeps
    counting from where the interrupted merge began, and the same-sponsor merge
    keeps the interrupted merge's sponsors, so a declined merge frees no budget.
    """
    if gap_end <= gap_start or not overlaps_any_span(barriers, gap_start, gap_end):
        return False
    logger.info(
        f"Not merging across a barrier: {current_ad['start']:.1f}s-{current_ad['end']:.1f}s + "
        f"{next_ad['start']:.1f}s-{next_ad['end']:.1f}s")
    return True


def merge_same_sponsor_ads(ads: list[dict], segments: list[dict], max_gap: float = 300.0,
                           podcast_name: str = None,
                           min_content_seconds: float = MIN_CONTENT_BETWEEN_ADS_SECONDS,
                           barriers: list[dict] | None = None
                           ) -> list[dict]:
    """Merge ads that mention the same sponsor.

    Handles Claude fragmenting a long ad or mislabeling part of it as another
    sponsor. Sharing a sponsor is necessary but not sufficient:
    - The gap must also be filler: less than ``min_content_seconds`` of speech,
      the discriminator merge_ads_across_short_content_gaps uses.
    - A gap with real speech merges only when that speech still mentions the
      sponsor, meaning the read never stopped.
    - If gap > max_gap: never merge.
    - A gap that a barrier overlaps never merges.

    A short gap alone is not enough: where a host name-drops a sponsor through
    the episode, it swallowed show content between mentions (two detections of
    1.9s and 2.6s, 83s apart, became one 88s span that was 95% conversation).

    Args:
        ads: List of detected ad segments (sorted by start time)
        segments: List of transcript segments
        max_gap: Maximum gap in seconds to consider for merging (default 5 minutes)
        podcast_name: Show name, used to drop the host's own site from the
            harvested tokens so it cannot look like a shared sponsor
        min_content_seconds: Speech in the gap at or above this leaves the ads
            separate unless the gap mentions the sponsor. <= 0 restores the
            old unconditional short-gap merge.
        barriers: Spans the merged ad must not cover, such as markers whose
            category the feed keeps.

    Returns:
        List of ads with same-sponsor segments merged
    """
    if not ads or len(ads) < 2 or not segments:
        return ads

    # SHORT_GAP_THRESHOLD imported from config.py

    # Sort ads by start time
    ads = sorted(ads, key=lambda x: x['start'])

    # Extract sponsor names for each ad (from transcript AND reason field)
    own_site = SponsorService.own_site_tokens(podcast_name)
    ad_sponsors = []
    for ad in ads:
        ad_text = get_transcript_text_for_range(segments, ad['start'], ad['end'])
        sponsors = extract_sponsor_names(ad_text, ad.get('reason'), exclude=own_site)
        ad_sponsors.append(sponsors)
        if sponsors:
            logger.debug(f"Ad {ad['start']:.1f}s-{ad['end']:.1f}s sponsors: {sponsors}")

    # Merge ads that share sponsors
    merged = []
    i = 0
    # Start and sponsors of the merge a barrier interrupted; see _gap_blocked.
    chain_start, chain_sponsors = None, set()
    while i < len(ads):
        current_ad = ads[i].copy()
        current_sponsors = ad_sponsors[i].copy()
        # Zero-length detections carry no ad audio: never a merge partner in
        # either direction, and never a reason to stop comparing the others.
        if current_ad['end'] <= current_ad['start']:
            merged.append(current_ad)
            i += 1
            continue
        span_start = current_ad['start'] if chain_start is None else chain_start
        current_sponsors |= chain_sponsors
        chain_start, chain_sponsors = None, set()
        skipped_empty = []

        # Look ahead for ads to merge
        j = i + 1
        while j < len(ads):
            next_ad = ads[j]
            next_sponsors = ad_sponsors[j]

            if next_ad['end'] <= next_ad['start']:
                skipped_empty.append(next_ad.copy())
                j += 1
                continue

            gap_start = current_ad['end']
            gap_end = next_ad['start']
            gap_duration = gap_end - gap_start

            # Skip if gap is too large
            if gap_duration > max_gap:
                break

            # A shared sponsor does not make a pattern match part of a
            # neighbour of another category (see _merge_detection_results).
            if pattern_match_category_differs(current_ad, next_ad):
                break

            # A held transcript gap is released only by the detection merge.
            if transcript_gap_differs(current_ad, next_ad):
                break

            # Find common sponsors
            common_sponsors = current_sponsors & next_sponsors

            if common_sponsors:
                should_merge = False
                merge_reason = ""

                content_gate = min_content_seconds > 0
                gap_content = (_content_duration_in_range(segments, gap_start, gap_end)
                               if content_gate else 0.0)

                if gap_duration <= SHORT_GAP_THRESHOLD and (
                        not content_gate or gap_content < min_content_seconds):
                    # Filler gap inside one break: music, silence, a stinger.
                    should_merge = True
                    merge_reason = (f"short gap ({gap_duration:.0f}s, "
                                    f"{gap_content:.0f}s content)")
                else:
                    # Real speech in the gap, or a long gap. Merge only when
                    # that speech is still about the sponsor, or reads like ad
                    # copy: URLs, codes, and offers in at least half of it.
                    gap_text = _gap_only_text(segments, gap_start, gap_end)
                    gap_sponsors = extract_sponsor_names(gap_text, exclude=own_site)
                    ad_copy = _gap_ad_copy_seconds(segments, gap_start, gap_end,
                                                   common_sponsors)

                    if common_sponsors & gap_sponsors:
                        should_merge = True
                        merge_reason = "sponsor in gap"
                    elif gap_content > 0 and ad_copy >= GAP_AD_COPY_MIN_SHARE * gap_content:
                        should_merge = True
                        merge_reason = (f"ad copy in gap ({ad_copy:.0f}s of "
                                        f"{gap_content:.0f}s)")
                    else:
                        logger.info(
                            f"Not merging same-sponsor ads across "
                            f"{gap_content:.0f}s of show content: "
                            f"{current_ad['start']:.1f}s-{current_ad['end']:.1f}s + "
                            f"{next_ad['start']:.1f}s-{next_ad['end']:.1f}s"
                        )

                if should_merge:
                    # Safety check: don't merge if result would be too long
                    # MAX_MERGED_DURATION imported from config.py
                    merged_duration = max(next_ad['end'], current_ad['end']) - span_start
                    if merged_duration > MAX_MERGED_DURATION:
                        logger.info(
                            f"Skipping merge: {current_ad['start']:.1f}s-{current_ad['end']:.1f}s + "
                            f"{next_ad['start']:.1f}s-{next_ad['end']:.1f}s would be {merged_duration:.0f}s "
                            f"(>{MAX_MERGED_DURATION:.0f}s max)"
                        )
                        break  # Don't merge, would create too-long ad
                    if _gap_blocked(barriers, gap_start, gap_end, current_ad, next_ad):
                        chain_start, chain_sponsors = span_start, current_sponsors
                        break

                    logger.info(
                        f"Merging same-sponsor ads: {current_ad['start']:.1f}s-{current_ad['end']:.1f}s + "
                        f"{next_ad['start']:.1f}s-{next_ad['end']:.1f}s "
                        f"(sponsor: {common_sponsors}, reason: {merge_reason})"
                    )
                    _merge_ad_pair(current_ad, next_ad)
                    # Same-sponsor-specific: record the shared sponsors.
                    current_ad['sponsor_names'] = list(common_sponsors)
                    current_sponsors = current_sponsors | next_sponsors
                    j += 1
                    continue

            # No merge possible, stop looking
            break

        merged.append(current_ad)
        # An empty detection inside the merged span is redundant; one past it
        # is still its own marker.
        merged.extend(z for z in skipped_empty if z['start'] > current_ad['end'])
        i = j if j > i + 1 else i + 1

    if len(merged) < len(ads):
        logger.info(f"Sponsor-based merge: {len(ads)} ads -> {len(merged)} ads")

    return merged


def merge_ads_across_short_content_gaps(
    ads: list[dict],
    segments: list[dict],
    min_content_seconds: float = MIN_CONTENT_BETWEEN_ADS_SECONDS,
    max_merged_seconds: float = MAX_MERGED_DURATION,
    false_positive_corrections: list[dict] | None = None,
    barriers: list[dict] | None = None,
) -> list[dict]:
    """Merge consecutive ads whose gap contains less than min_content_seconds of speech.

    Within one ad break, ads are sometimes separated by transition music or
    silence (~10s filler); collapsing those gaps cuts the break as one span.
    The discriminator is actual speech in the gap, not wall-clock duration:
    music and silence are untranscribed and contribute ~0.

    Args:
        ads: Detected ad segments (any order; sorted internally).
        segments: Transcript segments for the episode.
        min_content_seconds: Gap with less than this much speech -> merge.
            <= 0 disables the pass entirely (no merging).
        max_merged_seconds: Safety cap; skip merge if result would exceed this.
        false_positive_corrections: User FP ranges ({'start','end'}). Merging
            dilutes the validator's per-ad overlap ratio, so any merge whose
            component ad or resulting span intersects an FP range is skipped
            (the validator decides those spans un-merged).
        barriers: Spans the merged ad must not cover, such as markers whose
            category the feed keeps; a gap one overlaps never merges.

    Returns:
        Sorted list of ads with filler-gap pairs collapsed.
    """
    fp_ranges = [(c['start'], c['end']) for c in (false_positive_corrections or [])]

    def _overlaps_fp(start, end):
        return any(ranges_overlap(start, end, fs, fe) for fs, fe in fp_ranges)
    if not ads or len(ads) < 2:
        return sorted(ads, key=lambda x: x['start']) if ads else ads
    # Disabled, or no transcript to measure content with: never merge.
    # Without segments every gap would measure 0 content and over-merge.
    if min_content_seconds <= 0 or not segments:
        return sorted(ads, key=lambda x: x['start'])

    ads = sorted(ads, key=lambda x: x['start'])

    merged = []
    i = 0
    # Start of the merge a barrier interrupted; see _gap_blocked.
    chain_start = None
    while i < len(ads):
        current_ad = ads[i].copy()
        span_start = current_ad['start'] if chain_start is None else chain_start
        chain_start = None

        j = i + 1
        while j < len(ads):
            next_ad = ads[j]

            gap_start = current_ad['end']
            gap_end = next_ad['start']

            if gap_end <= gap_start:
                # Overlapping or touching; let deduplicate_window_ads handle these.
                break

            # A filler gap does not make a pattern match part of a neighbour
            # of another category (see _merge_detection_results).
            if pattern_match_category_differs(current_ad, next_ad):
                break

            if transcript_gap_differs(current_ad, next_ad):
                break

            # Measure actual show-content duration in the gap.
            content_seconds = _content_duration_in_range(segments, gap_start, gap_end)
            if content_seconds >= min_content_seconds:
                # Real show content between ads: do not merge.
                break

            # Safety: skip if result would be too long.
            merged_duration = next_ad['end'] - span_start
            if merged_duration > max_merged_seconds:
                logger.info(
                    f"Skipping filler-gap merge: {current_ad['start']:.1f}s-{current_ad['end']:.1f}s + "
                    f"{next_ad['start']:.1f}s-{next_ad['end']:.1f}s would be {merged_duration:.0f}s "
                    f"(>{max_merged_seconds:.0f}s max)"
                )
                break

            # FP-correction guard: never merge if a component ad or the merged
            # span touches a user FP range; merging would dilute the validator's
            # overlap ratio and cut/keep the wrong span.
            if (_overlaps_fp(current_ad['start'], current_ad['end'])
                    or _overlaps_fp(next_ad['start'], next_ad['end'])
                    or _overlaps_fp(current_ad['start'], next_ad['end'])):
                logger.info(
                    f"Skipping filler-gap merge near FP correction: "
                    f"{current_ad['start']:.1f}s-{next_ad['end']:.1f}s"
                )
                break

            if _gap_blocked(barriers, gap_start, gap_end, current_ad, next_ad):
                chain_start = span_start
                break

            logger.info(
                f"Merging across filler gap ({content_seconds:.1f}s content): "
                f"{current_ad['start']:.1f}s-{current_ad['end']:.1f}s + "
                f"{next_ad['start']:.1f}s-{next_ad['end']:.1f}s"
            )

            # Inner-edge silence_snap records are dropped with next_ad; the
            # shared helper carries next's cue_snap/cue_pair evidence forward.
            gap_desc = f"merged across {content_seconds:.0f}s filler gap"
            _merge_ad_pair(current_ad, next_ad, gap_desc=gap_desc)

            j += 1

        merged.append(current_ad)
        i = j if j > i + 1 else i + 1

    if len(merged) < len(ads):
        logger.info(f"Filler-gap merge: {len(ads)} ads -> {len(merged)} ads")

    return merged


def _content_duration_in_range(segments: list[dict], range_start: float, range_end: float) -> float:
    """Return total speech duration (seconds) for segments overlapping [range_start, range_end).

    Segments entirely outside the range contribute 0; partial overlaps are
    clipped to the range boundary.
    """
    total = 0.0
    for seg in segments:
        seg_start = seg.get('start', 0.0)
        seg_end = seg.get('end', 0.0)
        text = seg.get('text', '').strip()
        if not text:
            # Untranscribed gap (music/silence) contributes 0.
            continue
        total += overlap_seconds(seg_start, seg_end, range_start, range_end)
    return total


def resolve_category_action(category, action_map: dict[str, str]) -> str:
    """Resolve a marker's category to its feed-configured action.

    Only call with a non-None action_map; callers with no map treat every
    category as the same action.
    """
    return action_map.get(normalize_segment_category(category), DEFAULT_SEGMENT_ACTION)


def _pattern_overridden_action(action, marker: dict, known_pattern_action: str = 'remove') -> str | None:
    """A pattern-defined detection whose category resolves to keep or mark takes the Known ad patterns row.

    A row of 'category' leaves the category's action. Idempotent: applying the same row to its own
    result returns that result.
    """
    if (is_keep_like(action) and marker.get('pattern_defined')
            and known_pattern_action != SEGMENT_OVERRIDE_CATEGORY):
        return known_pattern_action
    return action


def effective_resolved_action(marker: dict,
                              action_map: dict[str, str] | None) -> str | None:
    """Marker's resolved action with the feed's Known ad patterns row applied,
    matching split_conflicting_action_span's precedence input."""
    if action_map is None:
        return None
    action = resolve_category_action(marker.get('category'), action_map)
    return _pattern_overridden_action(
        action, marker, segment_override_action(action_map, 'known_pattern'))


def pattern_match_category_differs(a: dict, b: dict) -> bool:
    """Whether one of two markers is a pattern match and the other names another category.

    A pattern match is evidence for its own span and category. Folded into a
    neighbour of another category it loses both, and its pattern_id, to
    whichever member wins the merge. A marker naming no known category
    conflicts with nothing.
    """
    a_category, b_category = a.get('category'), b.get('category')
    return (a_category in SEGMENT_CATEGORIES and b_category in SEGMENT_CATEGORIES
            and a_category != b_category
            and (a.get('detection_stage') in PATTERN_MEMBER_STAGES
                 or b.get('detection_stage') in PATTERN_MEMBER_STAGES))


def _full_fingerprint_match(marker: dict) -> bool:
    """An audio pattern match that measured both its edges, not a partial one."""
    return (marker.get('detection_stage') == 'fingerprint'
            and marker.get('fingerprint_partial') is False)


def fingerprint_match_crosses_neighbour_tail(last: dict, current: dict) -> bool:
    """Whether a full fingerprint match and a neighbour of another category overlap only by a short tail."""
    if not (pattern_match_category_differs(last, current)
            and (_full_fingerprint_match(last) or _full_fingerprint_match(current))
            and last['start'] <= current['start'] < last['end'] < current['end']):
        return False
    overlap = last['end'] - current['start']
    shorter = min(last['end'] - last['start'], current['end'] - current['start'])
    return (overlap <= PATTERN_TAIL_OVERLAP_MAX_SECONDS
            and overlap <= PATTERN_TAIL_OVERLAP_MAX_RATIO * shorter)


def _precisely_bounded_remove(marker: dict) -> bool:
    """A remove whose span was measured: a quote-aligned or word-timed edge, a full fingerprint, or DAI core spans."""
    return (any(_quote_edge_valid(marker, edge) or word_timed_edge_valid(marker, edge)
                for edge in ('start', 'end'))
            or _full_fingerprint_match(marker)
            or (marker.get('detection_stage') == 'dai_differential' and bool(dai_core_spans(marker))))


def _clip_estimated_keep(keep: dict, keep_action, other: dict, other_action) -> dict:
    """An estimated keep-like span contests a precise remove only over its matched text and measured keep members."""
    if (not is_keep_like(keep_action) or other_action != 'remove' or not keep.get('span_estimated')
            or not _precisely_bounded_remove(other)):
        return keep
    text = estimated_text_bounds(keep)
    if text is None or text[1] <= text[0]:
        logger.info(
            f"Not clipping estimated {keep.get('category')!r} keep "
            f"{keep['start']:.1f}s-{keep['end']:.1f}s: no matched text bounds")
        return keep
    spans = [text, *((m['start'], m['end']) for m in recorded_member_spans(keep)
                     if not m.get('span_estimated'))]
    lo = max(keep['start'], min(s for s, _ in spans))
    hi = min(keep['end'], max(e for _, e in spans))
    if (lo, hi) == (keep['start'], keep['end']):
        return keep
    logger.info(
        f"Clipping estimated {keep.get('category')!r} keep "
        f"{keep['start']:.1f}s-{keep['end']:.1f}s to {lo:.1f}s-{hi:.1f}s "
        f"against a precise remove")
    return carve_fragment(keep, lo, hi)


def _owns_over_keep(marker: dict, action, other_action) -> bool:
    return action in ('remove', 'beep') and is_keep_like(other_action) and is_known_ad(marker)


def _in_start_order(new_last, entries):
    """Fold new_last into entries when an entry now starts before it."""
    if new_last is not None and any(e['start'] < new_last['start'] for e in entries):
        return None, sorted([new_last, *entries], key=lambda a: a['start'])
    return new_last, entries


def split_conflicting_action_span(last: dict, current: dict,
                                  last_action: str | None = None,
                                  current_action: str | None = None,
                                  known_pattern_action: str = 'remove') -> tuple:
    """Resolve two adjacent-or-overlapping ads whose resolved actions differ.

    Never merges a keep-resolving detection into a remove-resolving one, and
    never lets a span nested inside the other collapse to nothing.

    Returns ``(updated_last_or_None, new_entries)``: ``new_entries`` replaces
    ``current`` in the merged list; ``updated_last`` (None when fully consumed)
    replaces ``last``.

    - No true overlap: both survive untouched.
    When actions are supplied, precedence is keep > beep > remove and the
    higher-priority action owns contested audio; without actions, ``current``
    owns it (historical behavior). ``known_pattern_action`` is the feed's Known
    ad patterns row, applied to a pattern-defined marker's keep-like action.
    """
    if current['start'] >= last['end']:
        return last, [current.copy()]

    def mark_measured_fragment(fragment, parent):
        if (parent.get('_measured_split_fragment')
                or parent['end'] - parent['start']
                >= MIN_AD_DURATION_FOR_REMOVAL):
            fragment['_measured_split_fragment'] = True
        return fragment

    def carve(parent, s, e):
        fragment = carve_fragment(parent, s, e)
        invalidate_quote_alignment(fragment)
        invalidate_word_timed_edges(fragment)
        fragment['reason'] = (
            'A larger detection was split at a conflicting action boundary.')
        fragment.pop('sponsor', None)
        fragment.pop('end_text', None)
        return mark_measured_fragment(fragment, parent)

    priority = {'remove': 0, 'beep': 1, 'keep': 2, 'mark': 2}
    # Shared with effective_resolved_action: a direct caller (or a test) may
    # hand in an action string not yet run through that resolver.
    effective_last_action = _pattern_overridden_action(last_action, last, known_pattern_action)
    effective_current_action = _pattern_overridden_action(current_action, current, known_pattern_action)
    last = _clip_estimated_keep(last, effective_last_action, current, effective_current_action)
    current = _clip_estimated_keep(current, effective_current_action, last, effective_last_action)
    if current['start'] >= last['end'] or current['end'] <= last['start']:
        return _in_start_order(last, [current.copy()])
    if ((last_action is None or current_action is None)
            and current['end'] > last['end']):
        # Legacy no-action behavior: the earlier marker owns a partial
        # overlap. Action-aware callers use explicit precedence below.
        return last, [carve(current, last['end'], current['end'])]
    # A known ad owns the contested audio; a keep never carves it.
    if _owns_over_keep(current, effective_current_action, effective_last_action):
        current_wins = True
    elif _owns_over_keep(last, effective_last_action, effective_current_action):
        current_wins = False
    else:
        current_wins = (
            effective_last_action is None
            or effective_current_action is None
            or (priority.get(effective_current_action, 0)
                >= priority.get(effective_last_action, 0))
        )
    if not current_wins:
        # A clipped keep can start after current, leaving current a head to keep.
        entries = [carve(current, lo, hi) for lo, hi in
                   ((current['start'], min(current['end'], last['start'])),
                    (max(current['start'], last['end']), current['end'])) if lo < hi]
        if not entries:
            logger.info(
                f"Dropping {current.get('category')!r} span "
                f"{current['start']:.1f}s-{current['end']:.1f}s nested inside "
                f"higher-priority {last.get('category')!r} span "
                f"{last['start']:.1f}s-{last['end']:.1f}s"
            )
        return _in_start_order(last, entries)

    if current['end'] <= last['end']:
        before = carve(last, last['start'], current['start'])
        after = carve(last, current['end'], last['end'])
        # Current keeps its own span, so its bookkeeping stays valid.
        current_copy = current.copy()
        clip_dai_core_spans(current_copy, current_copy['start'], current_copy['end'])
        new_last = before if before['start'] < before['end'] else None
        entries = [current_copy]
        if after['start'] < after['end']:
            entries.append(after)
        return new_last, entries

    shortened_last = carve(last, last['start'], current['start'])
    if shortened_last['end'] <= shortened_last['start']:
        shortened_last = None
    # Current keeps its own span, so its bookkeeping stays valid.
    return shortened_last, [current.copy()]


def deduplicate_window_ads(all_ads: list[dict], merge_threshold: float = 5.0,
                           action_map: dict[str, str] | None = None,
                           window_ids: list[int] | None = None) -> list[dict]:
    """Deduplicate and merge ads detected across multiple windows.

    An ad spanning two windows may be detected by both; this merges the
    overlapping detections.

    Args:
        all_ads: Combined list of ads from all windows
        merge_threshold: Seconds within which ads are considered overlapping
        action_map: Feed's resolved category->action map (see
            ``AdDetector._resolve_segment_action_map``). When given, two raw
            window detections whose categories resolve to different actions are
            never fused before categories are normalized. None treats every
            category as the same action.
        window_ids: Window index of each ad, parallel to ``all_ads``. Two
            non-overlapping ads from one window stay separate. None fuses them.

    Returns:
        Deduplicated list with overlapping ads merged
    """
    if not all_ads:
        return []

    if window_ids is None:
        windows = [None] * len(all_ads)
    else:
        if len(window_ids) != len(all_ads):
            raise ValueError("window_ids must be parallel to all_ads")
        windows = list(window_ids)

    # Sort by start time, keeping each ad's window with it
    order = sorted(range(len(all_ads)), key=lambda i: all_ads[i]['start'])
    all_ads = [all_ads[i] for i in order]
    windows = [windows[i] for i in order]

    # Merge overlapping ads; merged_windows[i] holds the windows behind merged[i]
    merged = [all_ads[0].copy()]
    merged_windows = [{windows[0]}]

    for current, current_window in zip(all_ads[1:], windows[1:], strict=True):
        last = merged[-1]
        same_window_neighbour = (
            current_window is not None
            and current['start'] >= last['end']
            and current_window in merged_windows[-1]
        )

        # Check for overlap (ads within threshold seconds are considered overlapping)
        if current['start'] <= last['end'] + merge_threshold and not same_window_neighbour:
            last_action = effective_resolved_action(last, action_map)
            current_action = effective_resolved_action(current, action_map)
            same_action = action_map is None or last_action == current_action
            if not same_action:
                group = merged_windows[-1] | {current_window}
                new_last, new_entries = split_conflicting_action_span(
                    last, current, last_action, current_action,
                    known_pattern_action=segment_override_action(action_map, 'known_pattern'))
                if new_last is None:
                    merged.pop()
                    merged_windows.pop()
                else:
                    merged[-1] = new_last
                    merged_windows[-1] = set(group)
                merged.extend(new_entries)
                merged_windows.extend(set(group) for _ in new_entries)
                logger.debug(
                    f"Not merging {last.get('category')!r} and "
                    f"{current.get('category')!r} (different resolved "
                    f"actions) at window-dedup"
                )
                continue
            note_fold(last, current)
            merged_windows[-1].add(current_window)
            # Merge: extend end time if current goes further
            if current['end'] > last['end']:
                inherit_edge(last, current, 'end')
                invalidate_quote_alignment(last)
                invalidate_word_timed_edges(last)
                if current.get('end_text'):
                    last['end_text'] = current['end_text']
            # Reason and sponsor stay a pair from the more confident member (equal: longer reason), so a
            # partial window's vague "continues in next window" note never overrides the complete detection.
            current_confidence = current.get('confidence', 0)
            last_confidence = last.get('confidence', 0)
            current_reason = current.get('reason', '')
            if current_reason and (
                    current_confidence > last_confidence
                    or (current_confidence == last_confidence
                        and len(current_reason) > len(last.get('reason', '')))):
                last['reason'] = current_reason
                last['sponsor'] = current.get('sponsor')
            # Keep higher confidence
            if current_confidence > last_confidence:
                last['confidence'] = current['confidence']
        else:
            merged.append(current.copy())
            merged_windows.append({current_window})

    if len(merged) < len(all_ads):
        logger.info(f"Window deduplication: {len(all_ads)} -> {len(merged)} ads")

    return merged


# --- Terminal boundary snap to splice evidence (spec 2.3b) ---

def snap_terminal_ad_to_splice(ads: list[dict], segments: list[dict],
                               splice_events: list[dict],
                               episode_duration: float,
                               window_s: float,
                               coverage_ads: list[dict] | None = None,
                               blocking_ads: list[dict] | None = None,
                               eof_tolerance_s: float = TERMINAL_SNAP_EOF_TOLERANCE_SECONDS,
                               podcast_name: str = None) -> list[dict]:
    """Snap a terminal ad's start back to the strongest deep-silence splice.

    DAI post-roll blocks often begin at an encoded silence a few seconds before
    the LLM or reviewer placed the marker start. For a marker ending within
    eof_tolerance_s of EOF, scan back up to window_s for
    digital_silence/deep_silence events and snap to the deepest one whose
    extension span is safe to cut: every transcribed segment in
    [event_time, old_start) must overlap a detected marker (ad-classified /
    pattern-matched) or read as ad content (sponsors, URLs, promo phrases).
    Untranscribed audio always passes; a content-classified sentence blocks the
    candidate.

    Returns a new list with snapped copies; other ads pass through.
    """
    memo = {}
    if not ads or not splice_events or episode_duration <= 0:
        return ads
    coverage = coverage_ads if coverage_ads is not None else ads
    own_site = SponsorService.own_site_tokens(podcast_name)
    out = []
    for ad in ads:
        ad_copy = ad.copy()
        if episode_duration - ad_copy['end'] <= eof_tolerance_s:
            candidates = [
                e for e in splice_events
                if e.get('type') in (
                    'digital_silence', 'deep_silence',
                    'dai_transition_silence')
                and e.get('time') is not None
                and ad_copy['start'] - window_s <= e['time'] < ad_copy['start']
            ]
            # Deepest first; the first candidate with a safe span wins.
            candidates.sort(key=lambda e: e['depth_dbfs']
                            if e.get('depth_dbfs') is not None else 0.0)
            ad_text = get_transcript_text_for_range(
                segments, ad_copy['start'], ad_copy['end']).lower()
            ad_sponsors = extract_sponsor_names(
                ad_text, ad_copy.get('reason'), exclude=own_site)
            for event in candidates:
                if any(
                        blocker.get('start') is not None
                        and blocker.get('end') is not None
                        and blocker['start'] < ad_copy['start']
                        and blocker['end'] > event['time']
                        for blocker in (blocking_ads or [])):
                    continue
                if _span_blocked_by_content(segments, coverage, ad_sponsors,
                                            event['time'], ad_copy['start'], memo=memo):
                    continue
                original_start = ad_copy['start']
                ad_copy['start'] = event['time']
                ad_copy['terminal_snap'] = {
                    'original_start': original_start,
                    'event_time': event['time'],
                    'event_type': event['type'],
                    'depth_dbfs': event.get('depth_dbfs'),
                }
                logger.info(
                    f"Terminal splice snap: ad start {original_start:.1f}s -> "
                    f"{event['time']:.1f}s ({event['type']}, "
                    f"depth {event.get('depth_dbfs')} dBFS)"
                )
                break
        out.append(ad_copy)
    return out


def transition_pair_silence_events(signals: list,
                                   silence_spans: list[dict],
                                   max_distance_s: float,
                                   min_silence_s: float,
                                   min_confidence: float = 0.9) -> list[dict]:
    """Derive precise terminal-boundary evidence from a coarse DAI pair.

    Transition pairs use five-second loudness frames, too coarse for a
    destructive snap; a nearby measured silence gives the precise boundary.
    Returns splice-shaped events so the terminal content guard can apply its
    existing transcript safety checks.
    """
    def is_finite_number(value):
        return (isinstance(value, (int, float))
                and not isinstance(value, bool)
                and math.isfinite(value))

    events = []
    for signal in signals or []:
        signal_type = (signal.get('signal_type') if isinstance(signal, dict)
                       else getattr(signal, 'signal_type', None))
        confidence = (signal.get('confidence', 0.0) if isinstance(signal, dict)
                      else getattr(signal, 'confidence', 0.0))
        transition_start = (signal.get('start') if isinstance(signal, dict)
                            else getattr(signal, 'start', None))
        if (signal_type != 'dai_transition_pair'
                or not is_finite_number(confidence)
                or confidence < min_confidence
                or not is_finite_number(transition_start)):
            continue

        candidates = []
        for span in silence_spans or []:
            if not isinstance(span, dict):
                continue
            start = span.get('start')
            end = span.get('end')
            if (not is_finite_number(start) or not is_finite_number(end)
                    or end <= start):
                continue
            raw_duration = span.get('duration')
            duration = (
                raw_duration
                if is_finite_number(raw_duration)
                else end - start
            )
            midpoint = (start + end) / 2.0
            distance = abs(midpoint - transition_start)
            if duration >= min_silence_s and distance <= max_distance_s:
                candidates.append((distance, midpoint, start, end, duration))
        if not candidates:
            continue

        _, midpoint, start, end, duration = min(candidates)
        events.append({
            'time': midpoint,
            'end_time': end,
            'type': 'dai_transition_silence',
            'depth_dbfs': None,
            'duration_s': duration,
            'transition_time': transition_start,
            'silence_start': start,
            'silence_end': end,
        })
    return events


def snap_extended_ad_tails_to_splice(ads: list[dict], segments: list[dict],
                                     splice_events: list[dict],
                                     window_s: float = BOUNDARY_EXTENSION_WINDOW,
                                     coverage_ads: list[dict] | None = None,
                                     podcast_name: str | None = None) -> list[dict]:
    """Finish a content-extended ad at a nearby forward splice boundary.

    The post-review tail sweep can recover a spoken CTA from transcript text, but
    a short untranscribed sonic logo may follow. Only markers the tail sweep
    already extended are eligible; from their new end, scan forward for strong
    silence splice evidence without crossing another marker or transcribed
    content. This keeps recovery narrow while stopping the final seconds of a DAI
    spot leaking into the processed episode.
    """
    memo = {}
    if not ads or not splice_events or window_s <= 0:
        return ads

    coverage = coverage_ads if coverage_ads is not None else ads
    own_site = SponsorService.own_site_tokens(podcast_name)
    out = []
    for ad in ads:
        ad_copy = ad.copy()
        if not ad_copy.get('end_extended_by_content'):
            out.append(ad_copy)
            continue

        original_end = ad_copy['end']
        barriers = []
        for marker in coverage:
            same_marker = marker is ad or (
                marker.get('start') == ad_copy.get('start')
                and marker.get('end') == original_end
            )
            if same_marker or marker.get('start') is None:
                continue
            if marker.get('end') is None or marker['end'] <= original_end:
                continue
            # An overlapping marker blocks immediately; a later marker caps
            # the scan at its start.
            barriers.append(max(original_end, marker['start']))
        end_cap = min([original_end + window_s] + barriers)
        candidates = [
            event for event in splice_events
            if event.get('type') in ('digital_silence', 'deep_silence')
            and event.get('time') is not None
            and original_end < event['time'] <= end_cap
        ]
        # The nearest strong splice is the conservative boundary. A later one
        # could be a pause inside untranscribed show music; depth only breaks a
        # same-time tie.
        candidates.sort(key=lambda event: (
            event['time'],
            event['depth_dbfs'] if event.get('depth_dbfs') is not None else 0.0,
        ))

        ad_text = get_transcript_text_for_range(
            segments, ad_copy['start'], original_end).lower()
        ad_sponsors = extract_sponsor_names(
            ad_text, ad_copy.get('reason'), exclude=own_site)
        for event in candidates:
            if _span_blocked_by_content(
                    segments, coverage, ad_sponsors,
                    original_end, event['time'],
                    allow_ad_content=False, memo=memo):
                continue
            ad_copy['end'] = event['time']
            ad_copy['tail_splice_snap'] = {
                'original_end': original_end,
                'event_time': event['time'],
                'event_type': event['type'],
                'depth_dbfs': event.get('depth_dbfs'),
            }
            logger.info(
                f"Tail splice snap: ad end {original_end:.1f}s -> "
                f"{event['time']:.1f}s ({event['type']}, "
                f"depth {event.get('depth_dbfs')} dBFS)"
            )
            break
        out.append(ad_copy)
    return out


def _span_blocked_by_content(segments: list[dict], ads: list[dict],
                             ad_sponsors: set,
                             span_start: float, span_end: float,
                             allow_ad_content: bool = True,
                             memo: dict | None = None) -> bool:
    """Block uncovered speech in a proposed splice interval."""
    sorted_markers = sorted(
        (marker for marker in ads
         if marker.get('start') is not None
         and marker.get('end') is not None),
        key=lambda marker: marker['start'])
    for seg in segments:
        seg_start = seg.get('start', 0.0)
        seg_end = seg.get('end', 0.0)
        if seg_end <= span_start or seg_start >= span_end:
            continue
        text = (seg.get('text') or '').strip()
        if not text and not seg.get('words'):
            continue
        # Only coverage inside the proposed extension matters. A long
        # transcript segment may continue into a later marker after the
        # candidate splice; that must not hide show speech before the splice.
        relevant_start = max(seg_start, span_start)
        relevant_end = min(seg_end, span_end)
        covered_until = relevant_start
        for marker in sorted_markers:
            marker_start = max(marker['start'], relevant_start)
            marker_end = min(marker['end'], relevant_end)
            if marker_end <= covered_until:
                continue
            if marker_start > covered_until:
                break
            covered_until = marker_end
            if covered_until >= relevant_end:
                break
        covered = covered_until >= relevant_end
        if covered:
            continue
        utterances = _timed_utterances(seg, memo)
        if utterances is None:
            if (allow_ad_content and relevant_start == seg_start
                    and relevant_end == seg_end
                    and _text_has_ad_content(text.lower(), ad_sponsors)):
                continue
            return True
        words = [word['word'].strip().lower()
                 for utterance in utterances for word in utterance['words']
                 if word['end'] > relevant_start and word['start'] < relevant_end]
        if words and not (allow_ad_content and _text_has_ad_content(
                ' '.join(words), ad_sponsors)):
            return True
    return False
