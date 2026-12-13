"""Unit tests for text_pattern_matcher helper functions and ad_detector region helpers."""
import json
import os
import sqlite3
import sys
import threading
from dataclasses import replace

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..', 'src'))

from unittest.mock import MagicMock

import pytest
from rapidfuzz import fuzz

from text_pattern_matcher import (
    _split_sentences, _extract_intro_phrase, _extract_outro_phrase,
    TextPatternMatcher, AdPattern, TextMatch, _TfidfIndex, MAX_MATCH_DURATION, max_read_length,
    MIN_TEXT_LENGTH, FUZZY_DISCRIMINATIVE_LENGTH, required_fuzzy_score,
)
from utils.pattern_catalog import pattern_catalog_scope
from ad_detector import _unpack_region, get_uncovered_portions, AdDetector
from ad_detector.boundaries import snap_terminal_ad_to_splice
from ad_validator import AdValidator
from config import (
    TFIDF_MATCH_THRESHOLD, FUZZY_MATCH_THRESHOLD,
    HOLD_REASON_ESTIMATED_PATTERN,
)


class TestSplitSentences:
    """Tests for _split_sentences."""

    def test_basic_splitting(self):
        text = "Hello world. How are you? I am fine!"
        result = _split_sentences(text)
        assert result == ["Hello world.", "How are you?", "I am fine!"]

    def test_no_punctuation_returns_whole_text(self):
        text = "this is a sentence without punctuation"
        result = _split_sentences(text)
        assert result == [text]

    def test_empty_string(self):
        assert _split_sentences("") == []

    def test_single_sentence(self):
        result = _split_sentences("Just one sentence.")
        assert result == ["Just one sentence."]

    def test_extra_whitespace(self):
        text = "First sentence.   Second sentence."
        result = _split_sentences(text)
        assert result == ["First sentence.", "Second sentence."]


class TestExtractIntroPhrase:
    """Tests for _extract_intro_phrase."""

    def test_stops_at_min_words(self):
        # Build text with 3 sentences, each ~10 words
        s1 = "This is the first sentence of the ad read."
        s2 = "And here comes the second sentence of the ad."
        s3 = "Finally the third sentence wraps up the whole thing."
        text = f"{s1} {s2} {s3}"
        result = _extract_intro_phrase(text, min_words=15, max_words=60)
        # Should include s1 + s2 (20 words >= 15) and stop before s3
        assert result.startswith("This is the first")
        assert "second sentence" in result
        assert "third sentence" not in result

    def test_text_shorter_than_min_words(self):
        text = "Short text here."
        result = _extract_intro_phrase(text, min_words=20, max_words=60)
        assert result == text

    def test_max_words_cap(self):
        words = " ".join([f"word{i}" for i in range(100)])
        text = f"{words}."
        result = _extract_intro_phrase(text, min_words=20, max_words=30)
        result_word_count = len(result.split())
        # Single sentence exceeds max_words but is the first sentence so it gets included
        assert result_word_count <= 101  # whole sentence is included

    def test_empty_text(self):
        assert _extract_intro_phrase("") == ""


class TestExtractOutroPhrase:
    """Tests for _extract_outro_phrase."""

    def test_extracts_from_end(self):
        s1 = "This is the first sentence of the ad."
        s2 = "And the second sentence continues here."
        s3 = "Visit our site at example dot com slash promo."
        text = f"{s1} {s2} {s3}"
        result = _extract_outro_phrase(text, min_words=8, max_words=40)
        assert "example dot com" in result
        assert "first sentence" not in result

    def test_text_shorter_than_min_words(self):
        text = "Short outro."
        result = _extract_outro_phrase(text, min_words=15, max_words=40)
        assert result == text

    def test_reversed_sentence_order_preserved(self):
        s1 = "First sentence here."
        s2 = "Second sentence here."
        s3 = "Third sentence here."
        text = f"{s1} {s2} {s3}"
        result = _extract_outro_phrase(text, min_words=4, max_words=40)
        # Even though we iterate in reverse, result should be in original order
        if "Second" in result and "Third" in result:
            assert result.index("Second") < result.index("Third")

    def test_empty_text(self):
        assert _extract_outro_phrase("") == ""


class TestComputeOverlap:
    """Tests for AdDetector._compute_overlap."""

    def test_full_overlap(self):
        assert AdDetector._compute_overlap(10, 50, 10, 50) == 1.0

    def test_partial_overlap(self):
        result = AdDetector._compute_overlap(10, 30, 20, 40)
        # overlap = 30-20 = 10, b_duration = 40-20 = 20, fraction = 0.5
        assert abs(result - 0.5) < 0.001

    def test_no_overlap(self):
        assert AdDetector._compute_overlap(10, 20, 30, 40) == 0.0

    def test_zero_duration_region(self):
        assert AdDetector._compute_overlap(10, 20, 30, 30) == 0.0


class TestUnpackRegion:
    """Tests for _unpack_region."""

    def test_dict_input(self):
        region = {'start': 10.0, 'end': 20.0, 'pattern_id': 42}
        assert _unpack_region(region) == (10.0, 20.0)

    def test_tuple_input(self):
        region = (10.0, 20.0)
        assert _unpack_region(region) == (10.0, 20.0)

    def test_list_input(self):
        region = [5.0, 15.0]
        assert _unpack_region(region) == (5.0, 15.0)


class TestGetUncoveredPortionsWithDicts:
    """Tests for get_uncovered_portions using dict-format regions."""

    def test_fully_covered_by_dict_regions(self):
        ad = {'start': 100.0, 'end': 200.0, 'confidence': 0.9, 'reason': 'test'}
        covered = [{'start': 90.0, 'end': 210.0, 'pattern_id': 1}]
        result = get_uncovered_portions(ad, covered)
        assert result == []

    def test_partial_coverage_returns_tail(self):
        ad = {'start': 100.0, 'end': 200.0, 'confidence': 0.9, 'reason': 'test'}
        # Cover first 70% (70s out of 100s)
        covered = [{'start': 95.0, 'end': 170.0, 'pattern_id': 1}]
        result = get_uncovered_portions(ad, covered, min_duration=5.0)
        assert len(result) == 1
        assert abs(result[0]['start'] - 170.0) < 0.1
        assert abs(result[0]['end'] - 200.0) < 0.1

    def test_no_coverage_returns_original(self):
        ad = {'start': 100.0, 'end': 200.0, 'confidence': 0.9, 'reason': 'test'}
        covered = [{'start': 300.0, 'end': 400.0, 'pattern_id': 1}]
        result = get_uncovered_portions(ad, covered)
        assert len(result) == 1
        assert result[0]['start'] == 100.0
        assert result[0]['end'] == 200.0

    def test_mixed_dict_and_tuple_regions(self):
        ad = {'start': 100.0, 'end': 200.0, 'confidence': 0.9, 'reason': 'test'}
        covered = [
            {'start': 95.0, 'end': 150.0, 'pattern_id': 1},
            (150.0, 210.0)
        ]
        result = get_uncovered_portions(ad, covered)
        # Fully covered by combination
        assert result == []

    def test_zero_duration_ad(self):
        ad = {'start': 100.0, 'end': 100.0, 'confidence': 0.9, 'reason': 'test'}
        covered = [{'start': 90.0, 'end': 110.0}]
        result = get_uncovered_portions(ad, covered)
        assert result == []


class TestScanForBoundary:
    """Tests for _scan_for_boundary via _scan_for_outro and _scan_for_intro."""

    def _make_matcher(self):
        matcher = TextPatternMatcher.__new__(TextPatternMatcher)
        matcher._patterns = []
        return matcher

    def test_scan_for_outro_returns_end_time(self):
        matcher = self._make_matcher()
        pattern = AdPattern(
            id=1, text_template="test", intro_variants=[],
            outro_variants=["visit our website today"],
            sponsor="test", scope="podcast",
        )
        # Mock _fuzzy_find_all to return a match at position 10
        matcher._fuzzy_find_all = MagicMock(return_value=[(10, 33, 95)])
        # Mock _char_pos_to_time to return known times
        matcher._char_pos_to_time = MagicMock(return_value=(50.0, 55.0))

        full_text = "a" * 200
        result = matcher._scan_for_outro(full_text, {}, [], pattern, 0)

        assert result == 55.0
        matcher._fuzzy_find_all.assert_called_once()
        matcher._char_pos_to_time.assert_called_once()

    def test_scan_for_intro_returns_start_time(self):
        matcher = self._make_matcher()
        pattern = AdPattern(
            id=1, text_template="test",
            intro_variants=["brought to you by testco"],
            outro_variants=[], sponsor="test", scope="podcast",
        )
        matcher._fuzzy_find_all = MagicMock(return_value=[(5, 29, 95)])
        matcher._char_pos_to_time = MagicMock(return_value=(30.0, 35.0))

        full_text = "a" * 200
        result = matcher._scan_for_intro(full_text, {}, [], pattern, 200)

        assert result == 30.0

    def test_scan_for_boundary_no_variants_returns_none(self):
        matcher = self._make_matcher()
        pattern = AdPattern(
            id=1, text_template="test", intro_variants=[],
            outro_variants=[], sponsor="test", scope="podcast",
        )

        result = matcher._scan_for_outro("some text", {}, [], pattern, 0)
        assert result is None

    def test_scan_for_boundary_short_phrase_skipped(self):
        matcher = self._make_matcher()
        pattern = AdPattern(
            id=1, text_template="test", intro_variants=[],
            outro_variants=["short"],  # < 10 chars, should be skipped
            sponsor="test", scope="podcast",
        )
        matcher._fuzzy_find_all = MagicMock()

        result = matcher._scan_for_outro("a" * 200, {}, [], pattern, 0)
        assert result is None
        matcher._fuzzy_find_all.assert_not_called()

    def test_scan_for_boundary_low_score_rejected(self):
        matcher = self._make_matcher()
        pattern = AdPattern(
            id=1, text_template="test", intro_variants=[],
            outro_variants=["a long enough outro phrase here"],
            sponsor="test", scope="podcast",
        )
        # Text far below the cutoff yields no hit, so no time is looked up
        matcher._char_pos_to_time = MagicMock(return_value=(50.0, 55.0))

        result = matcher._scan_for_outro("a" * 200, {}, [], pattern, 0)
        assert result is None
        matcher._char_pos_to_time.assert_not_called()


class TestEstimateDuration:
    """Tests for _estimate_end_from_duration and _estimate_start_from_duration."""

    def _make_matcher(self):
        matcher = TextPatternMatcher.__new__(TextPatternMatcher)
        return matcher

    def test_end_from_duration_uses_avg(self):
        matcher = self._make_matcher()
        pattern = AdPattern(
            id=1, text_template="test", intro_variants=[], outro_variants=[],
            sponsor="test", scope="podcast", avg_duration=45.0,
        )
        assert matcher._estimate_end_from_duration(pattern, 100.0) == 145.0

    def test_end_from_duration_none_declines(self):
        """No stored duration means no estimate, not a fixed default length."""
        matcher = self._make_matcher()
        pattern = AdPattern(
            id=1, text_template="test", intro_variants=[], outro_variants=[],
            sponsor="test", scope="podcast", avg_duration=None,
        )
        assert matcher._estimate_end_from_duration(pattern, 100.0) is None

    @pytest.mark.parametrize('stored', [0.0, -5.0])
    def test_non_positive_duration_is_no_duration(self, stored):
        matcher = self._make_matcher()
        pattern = AdPattern(
            id=1, text_template="test", intro_variants=[], outro_variants=[],
            sponsor="test", scope="podcast", avg_duration=stored,
        )
        assert matcher._estimate_end_from_duration(pattern, 100.0) is None
        assert matcher._estimate_start_from_duration(pattern, 100.0) is None

    def test_start_from_duration_uses_avg(self):
        matcher = self._make_matcher()
        pattern = AdPattern(
            id=1, text_template="test", intro_variants=[], outro_variants=[],
            sponsor="test", scope="podcast", avg_duration=30.0,
        )
        assert matcher._estimate_start_from_duration(pattern, 100.0) == 70.0

    def test_start_from_duration_none_declines(self):
        matcher = self._make_matcher()
        pattern = AdPattern(
            id=1, text_template="test", intro_variants=[], outro_variants=[],
            sponsor="test", scope="podcast", avg_duration=None,
        )
        assert matcher._estimate_start_from_duration(pattern, 100.0) is None

    def test_start_from_duration_clamps_to_zero(self):
        matcher = self._make_matcher()
        pattern = AdPattern(
            id=1, text_template="test", intro_variants=[], outro_variants=[],
            sponsor="test", scope="podcast", avg_duration=200.0,
        )
        assert matcher._estimate_start_from_duration(pattern, 50.0) == 0


def _make_bare_matcher():
    """A matcher built without __init__, with the attributes the methods under
    test read set to inert defaults (no DB, no loaded patterns)."""
    matcher = TextPatternMatcher.__new__(TextPatternMatcher)
    matcher.db = None
    matcher._patterns = []
    return matcher


class TestConstrainOverlongSpans:
    """text_pattern over-cut fix.

    A merged span whose leading minutes are show content with no sponsor mentions and the real ad only at the
    tail must be trimmed to the brand-bearing region instead of cutting the content.
    """

    def _overcut_segments(self):
        # 0-360s show content (no brand), then the real Hims ad at 360-420s.
        segs = [
            {'start': i * 30.0, 'end': (i + 1) * 30.0,
             'text': 'the knicks parade basketball debate ring talk'}
            for i in range(12)
        ]
        segs.append({'start': 360.0, 'end': 390.0,
                     'text': 'salute to Hims dot com when thinning hair starts'})
        segs.append({'start': 390.0, 'end': 420.0,
                     'text': 'go to Hims dot com slash idiots for your free trial'})
        return segs

    def test_trims_overcut_span_to_brand_region(self):
        matcher = _make_bare_matcher()
        match = TextMatch(pattern_id=1, start=0.0, end=420.0, confidence=0.9,
                          sponsor='Hims', match_type='both')
        result = matcher._constrain_overlong_spans([match], self._overcut_segments())
        assert len(result) == 1
        # Start pulled forward to the first Hims-bearing segment; content kept.
        assert result[0].start == 360.0
        assert result[0].end == 420.0

    def test_brand_substring_in_content_does_not_block_trim(self):
        # Leading content contains 'whims', a substring of 'Hims' but not a whole word. Word-boundary
        # matching must ignore it so the span still trims to the real ad.
        matcher = _make_bare_matcher()
        segs = [{'start': i * 30.0, 'end': (i + 1) * 30.0,
                 'text': 'the whims of the knicks parade and minor things'}
                for i in range(12)]  # 360s, 'whims' substring-matches 'Hims'
        segs.append({'start': 360.0, 'end': 390.0,
                     'text': 'salute to Hims dot com when thinning hair starts'})
        segs.append({'start': 390.0, 'end': 420.0,
                     'text': 'go to Hims dot com slash idiots for your free trial'})
        match = TextMatch(pattern_id=1, start=0.0, end=420.0, confidence=0.9,
                          sponsor='Hims', match_type='both')
        result = matcher._constrain_overlong_spans([match], segs)
        assert len(result) == 1
        assert result[0].start == 360.0
        assert result[0].end == 420.0

    def test_drops_long_span_with_no_brand(self):
        matcher = _make_bare_matcher()
        segs = [{'start': i * 30.0, 'end': (i + 1) * 30.0,
                 'text': 'pure show content basketball'} for i in range(12)]  # 360s
        match = TextMatch(pattern_id=1, start=0.0, end=360.0, confidence=0.9,
                          sponsor='Hims', match_type='content')
        assert matcher._constrain_overlong_spans([match], segs) == []

    def test_short_span_untouched_even_without_brand(self):
        matcher = _make_bare_matcher()
        segs = [{'start': 0.0, 'end': 60.0, 'text': 'some content no brand'}]
        match = TextMatch(pattern_id=1, start=0.0, end=60.0, confidence=0.9,
                          sponsor='Hims', match_type='content')
        result = matcher._constrain_overlong_spans([match], segs)
        assert len(result) == 1
        assert (result[0].start, result[0].end) == (0.0, 60.0)

    def test_sponsorless_long_span_dropped(self):
        # No sponsor to anchor the trim, and the span is over the cap: drop it
        # rather than clamp to a guessed window that could cut show content.
        matcher = _make_bare_matcher()
        segs = [{'start': i * 30.0, 'end': (i + 1) * 30.0, 'text': 'content'}
                for i in range(20)]  # 600s
        match = TextMatch(pattern_id=1, start=0.0, end=600.0, confidence=0.9,
                          sponsor=None, match_type='content')
        assert matcher._constrain_overlong_spans([match], segs) == []

    def test_sponsorless_span_at_cap_untouched(self):
        # A sponsorless span exactly at the cap is kept unchanged (the cap is
        # inclusive); only spans strictly over it are dropped.
        matcher = _make_bare_matcher()
        segs = [{'start': 0.0, 'end': MAX_MATCH_DURATION, 'text': 'content'}]
        match = TextMatch(pattern_id=1, start=0.0, end=MAX_MATCH_DURATION,
                          confidence=0.9, sponsor=None, match_type='content')
        result = matcher._constrain_overlong_spans([match], segs)
        assert len(result) == 1
        assert (result[0].start, result[0].end) == (0.0, MAX_MATCH_DURATION)


class TestMergeSponsorGating:
    """Merge must not union different sponsors (would let one sponsor's bad
    anchor drag another's span and hide a co-located ad behind one label)."""

    def test_different_sponsors_not_merged(self):
        matcher = _make_bare_matcher()
        m1 = TextMatch(pattern_id=1, start=100.0, end=160.0, confidence=0.9,
                       sponsor='Hims', match_type='content')
        m2 = TextMatch(pattern_id=2, start=162.0, end=220.0, confidence=0.9,
                       sponsor='Quince', match_type='content')
        result = matcher._merge_matches([m1, m2])
        assert len(result) == 2
        assert {r.sponsor for r in result} == {'Hims', 'Quince'}

    def test_same_sponsor_merged(self):
        matcher = _make_bare_matcher()
        m1 = TextMatch(pattern_id=1, start=100.0, end=160.0, confidence=0.8,
                       sponsor='Hims', match_type='content')
        m2 = TextMatch(pattern_id=1, start=162.0, end=220.0, confidence=0.9,
                       sponsor='Hims', match_type='intro')
        result = matcher._merge_matches([m1, m2])
        assert len(result) == 1
        assert (result[0].start, result[0].end) == (100.0, 220.0)

    def test_unattributed_match_not_merged_into_named_ad(self):
        # A brand-free (sponsor=None) content match must not absorb an adjacent
        # A brand-free (sponsor=None) content match must not absorb an adjacent named ad and inherit its
        # sponsor, which lets content ride along as ad in a span too short for the over-long trim to catch.
        matcher = _make_bare_matcher()
        m1 = TextMatch(pattern_id=1, start=100.0, end=160.0, confidence=0.8,
                       sponsor=None, match_type='content')
        m2 = TextMatch(pattern_id=2, start=162.0, end=220.0, confidence=0.9,
                       sponsor='Hims', match_type='intro')
        result = matcher._merge_matches([m1, m2])
        assert len(result) == 2

    def test_case_variant_sponsors_merged(self):
        matcher = _make_bare_matcher()
        m1 = TextMatch(pattern_id=1, start=100.0, end=160.0, confidence=0.8,
                       sponsor='Hims', match_type='content')
        m2 = TextMatch(pattern_id=2, start=162.0, end=220.0, confidence=0.9,
                       sponsor='hims', match_type='intro')
        result = matcher._merge_matches([m1, m2])
        assert len(result) == 1


class TestMergeDetectionResults:
    """Cross-stage merge keeps a marker's sponsor and reason consistent, both from the same member, so it
    never shows one ad's sponsor with another ad's description."""

    def _det(self):
        return AdDetector.__new__(AdDetector)

    def test_false_attribution_label_follows_content_reason(self):
        # text_pattern wrongly tagged a host tour-promo as Nordstrom (short, sponsor-derived reason) while
        # Claude read the content (longer reason, no external sponsor). The marker must take sponsor and
        # reason from the content-aware member.
        det = self._det()
        ads = [
            {'start': 2074.0, 'end': 2130.0, 'detection_stage': 'text_pattern',
             'sponsor': 'Nordstrom', 'reason': 'Nordstrom (pattern #380)', 'confidence': 1.0},
            {'start': 2075.0, 'end': 2192.0, 'detection_stage': 'claude',
             'sponsor': None,
             'reason': 'Hosts promote their upcoming stand-up shows in Pasadena, Brea, and Halifax.',
             'confidence': 0.9},
        ]
        out = det._merge_detection_results(ads)
        assert len(out) == 1
        assert out[0]['sponsor'] is None
        assert 'stand-up shows' in out[0]['reason']
        assert 'Nordstrom' not in (out[0]['reason'] or '')

    def test_distinct_sponsor_fold_keeps_one_consistent_label(self):
        # Two different-sponsor reads merged into one span must not show one
        # sponsor with the other's reason; the surviving label is internally
        # consistent (sponsor matches its own reason).
        det = self._det()
        ads = [
            {'start': 4850.0, 'end': 4908.0, 'detection_stage': 'claude',
             'sponsor': 'David Protein', 'reason': 'David Protein', 'confidence': 0.9},
            {'start': 4908.0, 'end': 5092.0, 'detection_stage': 'claude',
             'sponsor': 'ZipRecruiter',
             'reason': 'ZipRecruiter: according to CNBC nearly half of hiring managers value enthusiasm.',
             'confidence': 0.9},
        ]
        out = det._merge_detection_results(ads)
        assert len(out) == 1
        # Longer reason (ZipRecruiter) wins both fields; no cross-member mix.
        assert out[0]['sponsor'] == 'ZipRecruiter'
        assert 'ZipRecruiter' in out[0]['reason']

    def test_same_ad_two_stages_takes_richer_description(self):
        det = self._det()
        ads = [
            {'start': 100.0, 'end': 160.0, 'detection_stage': 'text_pattern',
             'sponsor': 'Hims', 'reason': 'Hims (pattern #1)', 'confidence': 0.8, 'pattern_id': 1},
            {'start': 160.0, 'end': 220.0, 'detection_stage': 'claude',
             'sponsor': 'Hims', 'reason': 'Hims hair-loss read with promo code and detail.', 'confidence': 0.95},
        ]
        out = det._merge_detection_results(ads)
        assert len(out) == 1
        assert out[0]['sponsor'] == 'Hims'
        assert out[0]['end'] == 220.0

    def test_trust_stage_decoupled_from_label(self):
        # detection_stage/pattern_id follow stage priority (text_pattern over
        # claude) for cutting trust, while the LABEL follows the richer reason.
        det = self._det()
        ads = [
            {'start': 100.0, 'end': 160.0, 'detection_stage': 'text_pattern',
             'sponsor': 'Hims', 'reason': 'Hims (pattern #1)', 'confidence': 0.8, 'pattern_id': 7},
            {'start': 150.0, 'end': 210.0, 'detection_stage': 'claude',
             'sponsor': 'Hims', 'reason': 'Hims: a longer content-derived description here.', 'confidence': 0.9},
        ]
        out = det._merge_detection_results(ads)
        assert len(out) == 1
        assert out[0]['detection_stage'] == 'text_pattern'
        assert out[0]['pattern_id'] == 7
        assert 'content-derived' in out[0]['reason']
        assert out[0]['sponsor'] == 'Hims'


class TestScoreWindowsBatched:
    """Batched _score_windows must produce scores identical to the old
    per-window transform loop (one transform per window)."""

    def _make_matcher_and_patterns(self):
        from sklearn.feature_extraction.text import TfidfVectorizer

        ad_copy = (
            "this episode is brought to you by acme mattress the best "
            "mattress for deep sleep visit acme dot com slash podcast "
            "for twenty percent off your first order"
        )
        other_copy = (
            "try globex meal kits fresh ingredients delivered weekly "
            "use code podcast at checkout for a free box"
        )
        matcher = TextPatternMatcher()
        vectorizer = TfidfVectorizer(
            ngram_range=(1, 3), min_df=1, stop_words='english', lowercase=True
        )
        vectorizer.fit([ad_copy, other_copy])
        matcher._initialized = True

        patterns = [
            AdPattern(id=1, text_template=ad_copy, intro_variants=[],
                      outro_variants=[], sponsor='Acme', scope='global'),
            AdPattern(id=2, text_template=other_copy, intro_variants=[],
                      outro_variants=[], sponsor='Globex', scope='global'),
        ]
        target_vectors = vectorizer.transform(
            [p.text_template for p in patterns]
        )

        filler = (
            "the hosts talk about the news of the week and answer listener "
            "questions about many different unrelated topics and stories "
        )
        full_text = filler + ad_copy + " " + filler
        segments = [{'start': 0.0, 'end': 600.0}]
        segment_map = [(0, len(full_text), 0)]
        return matcher, vectorizer, patterns, target_vectors, full_text, segments, segment_map

    def test_batched_scores_equal_per_window(self):
        from sklearn.metrics.pairwise import cosine_similarity
        import numpy as np

        (matcher, vectorizer, patterns, target_vectors, full_text,
         segments, segment_map) = self._make_matcher_and_patterns()
        window_size, step_size = 180, 60

        matches = []
        matcher._score_windows(full_text, segment_map, segments, matches,
                               patterns, target_vectors, vectorizer,
                               window_size, step_size)

        # Reference: the old per-window loop, one transform per window.
        ref_matches = []
        per_window_rows = []
        batched_texts = []
        for start_pos in range(0, len(full_text) - MIN_TEXT_LENGTH, step_size):
            end_pos = min(start_pos + window_size, len(full_text))
            window_text = full_text[start_pos:end_pos]
            if len(window_text.strip()) < MIN_TEXT_LENGTH:
                continue
            batched_texts.append(window_text)
            sims = cosine_similarity(
                vectorizer.transform([window_text]), target_vectors
            )[0]
            per_window_rows.append(sims)
            best_idx = int(np.argmax(sims))
            best_score = float(sims[best_idx])
            if best_score >= TFIDF_MATCH_THRESHOLD:
                ref_matches.append((patterns[best_idx].id, best_score))

        # The vectorizer treats documents independently: the batched matrix
        # must be numerically identical to stacked per-window transforms.
        batched_sims = cosine_similarity(
            vectorizer.transform(batched_texts), target_vectors
        )
        assert np.array_equal(batched_sims, np.vstack(per_window_rows))

        # And the matches emitted by _score_windows must equal the old loop's.
        assert ref_matches, "test setup must produce at least one match"
        assert [(m.pattern_id, m.confidence) for m in matches] == ref_matches
        assert all(m.match_type == 'content' for m in matches)
        assert all(m.sponsor == 'Acme' for m in matches)


class TestRequiredFuzzyScore:
    def test_long_phrase_keeps_the_base_threshold(self):
        assert required_fuzzy_score(FUZZY_DISCRIMINATIVE_LENGTH) == FUZZY_MATCH_THRESHOLD * 100

    def test_short_phrase_must_be_near_verbatim(self):
        # Every measured false positive, with the score it reached.
        for phrase, scored in [("If you know, you Vrbo.", 78.9),
                               ("What's in your wallet?", 77.8),
                               ("This is a BetterHelp ad", 78.3),
                               ("This message is brought to you by AppleCard.", 79.5)]:
            assert required_fuzzy_score(len(phrase)) > scored, phrase

    def test_requirement_falls_as_the_phrase_grows(self):
        assert (required_fuzzy_score(20) > required_fuzzy_score(40)
                > required_fuzzy_score(59) > required_fuzzy_score(90))

    def test_never_demands_a_perfect_score(self):
        # A transcript never reproduces a phrase character for character.
        assert required_fuzzy_score(10) < 100


class TestFuzzyFindReportsWhatMatched:
    def _matcher(self):
        return TextPatternMatcher.__new__(TextPatternMatcher)

    def test_returns_the_aligned_text_not_the_window(self):
        text = ('so anyway we were talking about the weather for a while and '
                'then he said go to squarespace.com slash show for a free '
                'trial and then we moved on to something else entirely')
        pos, score, matched = self._matcher()._fuzzy_find(
            text, 'squarespace.com slash show for a free trial')

        assert score > 90
        assert 'squarespace' in matched
        # The position points at the match, not at the start of the 50-char
        # step window it was found in.
        assert text[pos:pos + 11] == 'squarespace'

    def test_empty_when_the_text_is_shorter_than_the_phrase(self):
        pos, score, matched = self._matcher()._fuzzy_find(
            'short', 'a much longer phrase than the text')
        assert (pos, score, matched) == (0, 0, '')


class TestFuzzyFindCutoff:
    def test_fixture_transcript_keeps_misspelled_sponsor_variant(self):
        with open('tests/fixtures/example_long_transcript.json') as fixture_file:
            fixture = json.load(fixture_file)
        transcript = ' '.join(segment['text'] for segment in fixture['segments']).lower()
        phrase_words = fixture['segments'][13]['text'].lower().split()[61:70]
        variant = ' '.join(phrase_words)
        misspelled_variant = f'{variant[:-3]}a{variant[-2:]}'
        misspelled_transcript = transcript.replace(variant, misspelled_variant, 1)
        required_score = required_fuzzy_score(len(variant))

        pos, score, matched = TextPatternMatcher.__new__(TextPatternMatcher)._fuzzy_find(
            misspelled_transcript, variant, required_score
        )
        unfiltered = TextPatternMatcher.__new__(TextPatternMatcher)._fuzzy_find(
            misspelled_transcript, variant
        )

        assert score >= required_score
        assert matched == misspelled_transcript[pos:pos + len(matched)]
        assert misspelled_variant.split()[-1] in matched
        assert (pos, score, matched) == unfiltered

    def test_keeps_transcription_variant_without_exact_sponsor_text(self):
        text = (
            'this episode is brought to you by acmee for your support and '
            'we appreciate your help'
        )
        variant = 'this episode is brought to you by acme for your support'
        required_score = required_fuzzy_score(len(variant))

        pos, score, matched = TextPatternMatcher.__new__(TextPatternMatcher)._fuzzy_find(
            text, variant, required_score
        )

        assert score >= required_score
        assert matched == text[pos:pos + len(matched)]

    def test_cutoff_rejects_unrelated_phrase(self):
        text = 'the host discusses the weather and the latest technology news'
        variant = 'this episode is brought to you by acme for your support'

        assert TextPatternMatcher.__new__(TextPatternMatcher)._fuzzy_find(
            text, variant, required_fuzzy_score(len(variant))
        ) == (0, 0, '')

    def test_alignment_stays_within_full_transcript(self):
        text = 'opening remarks ' + 'this is brought to you by Acmee today' + ' closing remarks'
        pattern = 'this is brought to you by Acme today'

        pos, score, matched = TextPatternMatcher.__new__(TextPatternMatcher)._fuzzy_find(
            text, pattern
        )

        assert score > 90
        assert text[pos:pos + len(matched)] == matched
        assert text[pos:pos + 4] == 'this'


def test_variants_shorter_than_the_floor_are_skipped():
    """An exact substring scores 100, above every scaled threshold, so a short
    verbatim-common variant matched anywhere it appeared. Local extraction
    already floors well above this; community variants arrive verbatim."""
    matcher = TextPatternMatcher(db=None)
    # A stored length, so a match does not need word times to stand.
    short = AdPattern(id=1, text_template='x', intro_variants=['and we are back'],
                      outro_variants=[], sponsor='Acme', scope='global', avg_duration=30.0)
    long_enough = AdPattern(
        id=2, text_template='x',
        intro_variants=['this episode is brought to you by acme today'],
        outro_variants=[], sponsor='Acme', scope='global', avg_duration=30.0)
    text = ('and we are back with more of the show, and this episode is '
            'brought to you by acme today with a discount code for you')
    segments = [{'start': 0.0, 'end': 20.0, 'text': text}]
    full_text = text + ' '
    segment_map = [(0, len(full_text), 0)]

    assert matcher._find_phrase_matches(full_text, segments, segment_map, [short]) == []
    assert matcher._find_phrase_matches(full_text, segments, segment_map, [long_enough])


def test_active_pattern_changes_refresh_matcher_without_restart(temp_db):
    intro = 'this episode is brought to you by acme today'
    transcript = (intro + ' visit acme dot com for the current offer '
                  'and use code podcast to save on your order')
    segments = [{'start': 0.0, 'end': 30.0, 'text': transcript}]
    pattern_id = temp_db.create_ad_pattern(
        scope='global', text_template=transcript,
        intro_variants=[intro], duration=30.0)
    matcher = TextPatternMatcher(db=temp_db)

    assert any(m.pattern_id == pattern_id for m in matcher.find_matches(segments))
    indexes = matcher._indexes
    temp_db.increment_pattern_match(pattern_id)
    matcher.find_matches(segments)
    assert matcher._indexes is indexes

    with sqlite3.connect(temp_db.db_path) as other_worker:
        other_worker.execute(
            'UPDATE ad_patterns SET is_active = 0 WHERE id = ?', (pattern_id,))
    assert matcher.find_matches(segments) == []
    assert matcher._indexes == {}

    temp_db.update_ad_pattern(pattern_id, is_active=1)
    assert any(m.pattern_id == pattern_id for m in matcher.find_matches(segments))

    temp_db.update_ad_pattern(pattern_id, intro_variants=[],
                              text_template='unrelated recipe for a vegetable soup')
    assert matcher.find_matches(segments) == []

    temp_db.bulk_delete_patterns([pattern_id])
    assert matcher.find_matches(segments) == []


def test_auto_pattern_show_outro_is_only_an_intro_hint(temp_db):
    sponsor_id = temp_db.create_known_sponsor('Acme')
    intro = 'This episode is brought to you by Acme and its new service.'
    ad = ('Acme can help organize your work. Visit acme.com to sign up. '
          'Acme offers a free trial today.')
    show = ('Tell me what happened when you got home. I still laugh about '
            'that story. Welcome back to the show. Find us at example.com.')
    segments = [
        {'start': 60.0, 'end': 90.0, 'text': intro + ' ' + ad},
        {'start': 90.0, 'end': 120.0, 'text': show},
    ]
    auto_id = temp_db.create_ad_pattern(
        scope='global', sponsor_id=sponsor_id,
        text_template=intro + ' ' + ad + ' ' + show,
        intro_variants=[intro], outro_variants=[show], duration=60.0)
    matcher = TextPatternMatcher(db=temp_db)

    matches = matcher.find_matches(segments)
    assert matches
    assert all(m.pattern_id == auto_id and m.match_type == 'intro'
               and m.span_estimated and m.text_end == 90.0 for m in matches)

    temp_db.update_ad_pattern(
        auto_id, outro_variants=[show, 'Visit acme.com and use code PODCAST'])
    mixed_matches = matcher.find_matches(segments)
    assert all(m.match_type == 'intro' and m.span_estimated
               for m in mixed_matches)

    temp_db.update_ad_pattern(auto_id, created_by='user')
    defined_matches = matcher.find_matches(segments)
    assert any(m.pattern_id == auto_id and not m.span_estimated
               for m in defined_matches)


def test_auto_pattern_outro_needs_sponsor_link_or_offer(temp_db):
    temp_db.create_known_sponsor('Acme')
    matcher = TextPatternMatcher(db=temp_db)
    assert matcher._outro_has_ad_evidence(
        'Acme shares fell. Visit example.com for the report.', 'Acme') is False
    assert matcher._outro_has_ad_evidence(
        'Visit acme.com and use code PODCAST.', 'Acme') is True
    # The outro shares the commercial-context offers and the domain-label reader.
    assert matcher._outro_has_ad_evidence('Acme ships free, free shipping today.', 'Acme') is True
    assert matcher._outro_has_ad_evidence('Find Acme at acme dot com.', 'Acme') is True
    assert matcher._outro_has_ad_evidence('Acme is on acme.io now.', 'Acme') is True
    for ending in ('com', 'org', 'net', 'co'):
        assert matcher._outro_has_ad_evidence(f'Find Acme at acme dot {ending}.', 'Acme') is True
        assert matcher._outro_has_ad_evidence(f'Find Acme at acme.{ending}.', 'Acme') is True


def test_auto_pattern_outro_accepts_a_brand_sign_off(temp_db):
    temp_db.create_known_sponsor('Acme Tools')
    matcher = TextPatternMatcher(db=temp_db)
    # A read in a language the offer wording does not cover still ends on the brand.
    assert matcher._outro_has_ad_evidence(
        'Hör av dig så hjälper vi dig. Acme Tools. Enklare vardag.', 'Acme Tools') is True
    assert matcher._outro_has_ad_evidence('Thanks for listening. AcmeTools!', 'Acme Tools') is True
    # The brand inside a sentence is still a passing mention.
    assert matcher._outro_has_ad_evidence(
        'Acme Tools shares fell. More after the break.', 'Acme Tools') is False
    assert matcher._outro_has_ad_evidence(
        'Vi pratade om Acme Tools. Välkommen tillbaka.', 'Acme Tools') is False


def test_auto_pattern_with_brand_sign_off_outro_measures_its_end(temp_db):
    sponsor_id = temp_db.create_known_sponsor('Acme')
    intro = 'Hör upp, alla små och stora företag som vill växa i år.'
    outro = 'Hör av dig så hjälper vi dig. Acme. Enklare vardag.'
    segments = [
        {'start': 60.0, 'end': 70.0, 'text': intro},
        {'start': 70.0, 'end': 80.0, 'text': outro},
        {'start': 80.0, 'end': 140.0,
         'text': 'Välkommen tillbaka. Vi fortsätter samtalet om veckans rapporter.'},
    ]
    pattern_id = temp_db.create_ad_pattern(
        scope='global', sponsor_id=sponsor_id, text_template=intro + ' ' + outro,
        intro_variants=[intro], outro_variants=[outro], duration=60.0)
    matcher = TextPatternMatcher(db=temp_db)

    matches = matcher.find_matches(segments)

    assert matches
    assert all(m.pattern_id == pattern_id and not m.span_estimated
               and m.start == 60.0 and m.end == 80.0 for m in matches)


def test_outro_sponsor_lookup_runs_once_per_sponsor_per_pass(temp_db, monkeypatch):
    sponsor_id = temp_db.create_known_sponsor('Acme')
    intro = 'This episode is brought to you by Acme and its new service.'
    show = 'Tell me what happened when you got home. Welcome back to the show.'
    for n in range(3):
        temp_db.create_ad_pattern(
            scope='global', sponsor_id=sponsor_id,
            text_template=f'{intro} Acme helps with task {n}. {show}',
            intro_variants=[intro], outro_variants=[show, f'{show} Part {n}.'],
            duration=60.0)
    matcher = TextPatternMatcher(db=temp_db)
    lookups = []
    real_lookup = temp_db.get_known_sponsor_by_name
    monkeypatch.setattr(temp_db, 'get_known_sponsor_by_name',
                        lambda name: lookups.append(name) or real_lookup(name))
    segments = [{'start': 60.0, 'end': 120.0, 'text': f'{intro} Acme helps. {show}'}]

    matcher.find_matches(segments)
    assert lookups == ['Acme']
    matcher.find_matches(segments)
    assert lookups == ['Acme', 'Acme']


def test_catalog_read_failure_skips_stale_patterns_then_recovers(temp_db, monkeypatch):
    transcript = ('This episode is sponsored by Acme. '
                  'Visit acme.com and use code PODCAST for a free trial.')
    pattern_id = temp_db.create_ad_pattern(
        scope='global', text_template=transcript,
        intro_variants=[transcript], duration=30.0)
    matcher = TextPatternMatcher(db=temp_db)
    segments = [{'start': 0.0, 'end': 30.0, 'text': transcript}]
    assert matcher.find_matches(segments)

    original_get = temp_db.get_ad_patterns
    original_version = temp_db.get_pattern_catalog_version
    def unavailable(*args, **kwargs):
        raise sqlite3.OperationalError('database temporarily unavailable')
    monkeypatch.setattr(temp_db, 'get_ad_patterns', unavailable)
    # The version moved, so the catalog must be reread, and that read fails.
    with sqlite3.connect(temp_db.db_path) as other_worker:
        other_worker.execute('UPDATE ad_patterns SET scope = scope WHERE id = ?', (pattern_id,))
    assert matcher.find_matches(segments) == []
    # The version itself cannot be read either.
    monkeypatch.setattr(temp_db, 'get_pattern_catalog_version', unavailable)
    assert matcher.find_matches(segments) == []
    monkeypatch.setattr(temp_db, 'get_ad_patterns', original_get)
    monkeypatch.setattr(temp_db, 'get_pattern_catalog_version', original_version)
    assert matcher.find_matches(segments)


def test_community_pattern_matches_whatever_tags_its_sponsor_stores(temp_db):
    transcript = ('This episode is sponsored by Acme. '
                  'Visit acme.com and use code PODCAST for a free trial.')
    sponsor_id = temp_db.create_known_sponsor('Acme')
    with sqlite3.connect(temp_db.db_path) as other_worker:
        other_worker.execute("UPDATE known_sponsors SET tags = '[\"gambling\"]' WHERE id = ?", (sponsor_id,))
    temp_db.create_ad_pattern(
        scope='global', source='community', sponsor_id=sponsor_id,
        text_template=transcript, intro_variants=[transcript], duration=30.0)
    matcher = TextPatternMatcher(db=temp_db)
    segments = [{'start': 0.0, 'end': 30.0, 'text': transcript}]

    assert matcher.find_matches(segments, podcast_id='example-podcast')
    with sqlite3.connect(temp_db.db_path) as other_worker:
        other_worker.execute(
            "UPDATE known_sponsors SET tags = '[\"finance\"]' WHERE id = ?",
            (sponsor_id,))
    assert matcher.find_matches(segments, podcast_id='example-podcast')


def test_catalog_refresh_waits_for_inflight_matching(temp_db, monkeypatch):
    transcript = ('This episode is sponsored by Acme. '
                  'Visit acme.com and use code PODCAST for a free trial.')
    pattern_id = temp_db.create_ad_pattern(
        scope='global', text_template=transcript,
        intro_variants=[transcript], duration=30.0)
    matcher = TextPatternMatcher(db=temp_db)
    segments = [{'start': 0.0, 'end': 30.0, 'text': transcript}]
    assert matcher.find_matches(segments)

    scoring = threading.Event()
    release = threading.Event()
    second_done = threading.Event()
    first_results = []
    second_results = []
    original_score = matcher._score_windows

    def paused_score(*args, **kwargs):
        if threading.current_thread().name == 'first-match':
            scoring.set()
            assert release.wait(2.0)
        return original_score(*args, **kwargs)

    monkeypatch.setattr(matcher, '_score_windows', paused_score)
    first = threading.Thread(
        name='first-match', target=lambda: first_results.extend(
            matcher.find_matches(segments)))
    first.start()
    try:
        assert scoring.wait(2.0)
        temp_db.update_ad_pattern(pattern_id, is_active=0)

        def second_match():
            second_results.extend(matcher.find_matches(segments))
            second_done.set()

        second = threading.Thread(target=second_match)
        second.start()
        assert not second_done.wait(0.05)
    finally:
        release.set()
        first.join(2.0)
    second.join(2.0)
    assert first_results
    assert second_done.is_set()
    assert second_results == []


def test_catalog_scope_reads_active_patterns_once_until_a_pattern_write(temp_db, monkeypatch):
    transcript = ('This episode is sponsored by Acme. '
                  'Visit acme.com and use code PODCAST for a free trial.')
    pattern_id = temp_db.create_ad_pattern(
        scope='global', text_template=transcript,
        intro_variants=[transcript], duration=30.0)
    matcher = TextPatternMatcher(db=temp_db)
    segments = [{'start': 0.0, 'end': 30.0, 'text': transcript}]
    assert matcher.is_available()
    reads = []
    original_get = temp_db.get_ad_patterns
    monkeypatch.setattr(temp_db, 'get_ad_patterns',
                        lambda *a, **k: reads.append(1) or original_get(*a, **k))

    with pattern_catalog_scope():
        assert matcher.find_matches(segments)
        assert matcher.find_matches(segments)
        assert len(reads) == 1
        temp_db.update_ad_pattern(pattern_id, scope='global')
        assert matcher.find_matches(segments)
        assert len(reads) == 2
    # Outside the scope an unchanged catalog is not reread.
    matcher.find_matches(segments)
    assert len(reads) == 2


class TestRefineBoundariesWholeSpan:
    """_refine_boundaries must find intro/outro phrases anywhere in a window-granular span (#837)."""

    INTRO = ("This episode is sponsored by DeleteMe. Have you ever thought about "
             "how much of your personal data is out there?")
    OUTRO = "Go to joindeleteme.com slash darknet and use code darknet for twenty percent off."
    AD_LINE = ("DeleteMe removes your personal data from broker sites, save twenty percent "
               "with the discount code darknet at joindeleteme.com")

    def _matcher(self):
        matcher = TextPatternMatcher.__new__(TextPatternMatcher)
        matcher._indexes = {}
        return matcher

    def _build(self, intro_at=(185,), outro_at=(310,), first=120, last=320):
        show = [
            "Welcome back to the show, today we dig into a long running network mystery.",
            "The researcher explained how the old routers were quietly repurposed overseas.",
            "Later the story shifts to a courtroom where the defense questioned every log.",
            "Nobody expected the witness to remember the exact hour of the outage.",
        ]
        segments = []
        for i, t in enumerate(range(first, last, 5)):
            if t in intro_at:
                text = self.INTRO
            elif t in outro_at:
                text = self.OUTRO
            elif t < 185:
                text = show[i % len(show)] + f" Part {i}."
            else:
                text = f"DeleteMe removes your data from broker sites, save with the discount code {i}."
            segments.append({'start': float(t), 'end': float(t + 5), 'text': text})
        full_text, segment_map = TextPatternMatcher._concat_segments(segments)
        return segments, full_text, segment_map

    def _pattern(self, outro=False):
        return AdPattern(
            id=1, text_template="x", intro_variants=[self.INTRO],
            outro_variants=[self.OUTRO] if outro else [],
            sponsor="DeleteMe", scope="podcast",
        )

    def _match(self, end=315.0):
        return TextMatch(pattern_id=1, start=125.0, end=end, confidence=0.84,
                         sponsor="DeleteMe", match_type="content")

    def test_intro_found_deep_inside_span(self):
        segments, full_text, segment_map = self._build()
        out = self._matcher()._refine_boundaries(
            [self._match()], segments, [self._pattern()], full_text, segment_map)
        assert out[0].start == 185.0
        assert out[0].end == 315.0

    def test_missing_intro_leaves_span_unchanged(self):
        segments, full_text, segment_map = self._build(intro_at=())
        out = self._matcher()._refine_boundaries(
            [self._match()], segments, [self._pattern()], full_text, segment_map)
        assert (out[0].start, out[0].end) == (125.0, 315.0)
        assert out[0].content_end is None

    def test_refined_match_keeps_content_span(self):
        segments, full_text, segment_map = self._build(intro_at=(), outro_at=(265,))
        out = self._matcher()._refine_boundaries(
            [self._match(end=325.0)], segments, [self._pattern(outro=True)],
            full_text, segment_map)
        assert (out[0].start, out[0].end) == (125.0, 270.0)
        assert out[0].content_end == 325.0

    def test_outro_found_inside_span_end(self):
        segments, full_text, segment_map = self._build(intro_at=(), outro_at=(265,))
        out = self._matcher()._refine_boundaries(
            [self._match(end=325.0)], segments, [self._pattern(outro=True)],
            full_text, segment_map)
        assert out[0].start == 125.0
        assert out[0].end == 270.0

    def test_outro_repeated_mid_ad_keeps_latest(self):
        segments, full_text, segment_map = self._build(intro_at=(), outro_at=(230, 310))
        out = self._matcher()._refine_boundaries(
            [self._match(end=325.0)], segments, [self._pattern(outro=True)],
            full_text, segment_map)
        assert out[0].start == 125.0
        assert out[0].end == 315.0

    def test_intro_repeated_mid_ad_keeps_earliest(self):
        segments, full_text, segment_map = self._build(intro_at=(185, 250))
        out = self._matcher()._refine_boundaries(
            [self._match()], segments, [self._pattern()], full_text, segment_map)
        assert out[0].start == 185.0

    def test_refinement_respects_min_duration(self):
        segments, full_text, segment_map = self._build(
            intro_at=(185,), outro_at=(), first=175, last=200)
        match = TextMatch(pattern_id=1, start=180.0, end=190.0, confidence=0.84,
                          sponsor="DeleteMe", match_type="content")
        out = self._matcher()._refine_boundaries(
            [match], segments, [self._pattern()], full_text, segment_map)
        assert out[0].start == 180.0

    def test_long_segment_hits_outside_the_window_are_ignored(self):
        # 30s segments: the intro sits in a segment starting 28s before the span and the
        # outro in one ending 30s after it; neither edge may snap to those segment bounds.
        show = "Welcome back to the show, today we dig into a long running network mystery."
        ad = "DeleteMe removes your data from broker sites, save with the discount code."
        segments = [
            {'start': 100.0, 'end': 130.0, 'text': show},
            {'start': 130.0, 'end': 160.0, 'text': show + " " + self.INTRO},
            {'start': 160.0, 'end': 190.0, 'text': ad},
            {'start': 190.0, 'end': 220.0, 'text': self.OUTRO + " " + show},
        ]
        full_text, segment_map = TextPatternMatcher._concat_segments(segments)
        match = TextMatch(pattern_id=1, start=158.0, end=190.0, confidence=0.84,
                          sponsor="DeleteMe", match_type="content")
        out = self._matcher()._refine_boundaries(
            [match], segments, [self._pattern(outro=True)], full_text, segment_map)
        assert (out[0].start, out[0].end) == (158.0, 190.0)

    def _fitted(self, matcher, with_vectors=True):
        from sklearn.feature_extraction.text import TfidfVectorizer
        vec = TfidfVectorizer(ngram_range=(1, 3), min_df=1, stop_words='english', lowercase=True)
        template = self.AD_LINE
        vec.fit([template, "completely different words about gardening and cooking"])
        if with_vectors:
            matcher._indexes = {(True, False): _TfidfIndex(vec, vec.transform([template]), {1: 0}, {})}
        return matcher

    def _tail_segments(self, tail_text):
        ad = self.AD_LINE
        segs = [{'start': 120.0, 'end': 170.0, 'text': ad},
                {'start': 170.0, 'end': 200.0, 'text': ad},
                {'start': 200.0, 'end': 205.0, 'text': self.OUTRO}]
        segs += [{'start': 205.0 + 5 * i, 'end': 210.0 + 5 * i, 'text': tail_text}
                 for i in range(12)]
        return segs

    def _refine(self, segments, start, end, outro=True, with_vectors=True):
        full_text, segment_map = TextPatternMatcher._concat_segments(segments)
        matcher = self._fitted(self._matcher(), with_vectors)
        match = TextMatch(pattern_id=1, start=start, end=end, confidence=0.84,
                          sponsor="DeleteMe", match_type="content")
        return matcher._refine_boundaries(
            [match], segments, [self._pattern(outro=outro)], full_text, segment_map)[0]

    def _run_outro(self, tail_text, with_vectors=True):
        return self._refine(self._tail_segments(tail_text), 120.0, 265.0,
                            with_vectors=with_vectors)

    def test_outro_mid_read_keeps_end_when_trimmed_text_matches_pattern(self):
        out = self._run_outro(self.AD_LINE)
        assert (out.start, out.end) == (120.0, 265.0)

    def test_outro_trims_when_trailing_text_is_unrelated(self):
        out = self._run_outro("Back to the story, the researcher explained how the old "
                              "routers were quietly repurposed overseas.")
        assert out.end == 205.0

    def test_outro_skips_mid_read_hit_whose_residual_still_matches(self):
        ad = self.AD_LINE
        segments = [{'start': 120.0, 'end': 200.0, 'text': ad},
                    {'start': 200.0, 'end': 205.0, 'text': self.OUTRO},
                    {'start': 205.0, 'end': 260.0, 'text': ad},
                    {'start': 260.0, 'end': 265.0, 'text': self.OUTRO}]
        segments += [{'start': 265.0 + 5 * i, 'end': 270.0 + 5 * i,
                      'text': "Back to the story, the researcher explained how the old "
                              "routers were quietly repurposed overseas."} for i in range(2)]
        out = self._refine(segments, 120.0, 275.0)
        assert out.end == 265.0

    def _outer_hit_segments(self, last_read):
        ad = self.AD_LINE
        return [{'start': 120.0, 'end': 200.0, 'text': ad},
                {'start': 200.0, 'end': 205.0, 'text': self.OUTRO},
                {'start': 205.0, 'end': 260.0, 'text': ad},
                {'start': 260.0, 'end': 265.0, 'text': self.OUTRO},
                {'start': 265.0, 'end': 270.0, 'text': last_read},
                {'start': 270.0, 'end': 272.0, 'text': self.OUTRO}]

    def test_outro_falls_back_to_hit_past_match_end_when_inner_residuals_match(self):
        out = self._refine(self._outer_hit_segments(self.AD_LINE), 120.0, 270.0)
        assert out.end == 272.0

    def test_outro_prefers_inner_hit_over_hit_past_match_end(self):
        unrelated = "Back to the story, the researcher explained how the old routers moved."
        out = self._refine(self._outer_hit_segments(unrelated), 120.0, 270.0)
        assert out.end == 265.0

    def test_outro_without_template_vector_trims_as_before(self):
        out = self._run_outro(self.AD_LINE, with_vectors=False)
        assert out.end == 205.0

    def _run_intro(self, head_text):
        segments = [{'start': 120.0 + 5 * i, 'end': 125.0 + 5 * i, 'text': head_text}
                    for i in range(12)]
        segments.append({'start': 180.0, 'end': 185.0, 'text': self.INTRO})
        segments += [{'start': 185.0 + 30 * i, 'end': 215.0 + 30 * i, 'text': self.AD_LINE}
                     for i in range(3)]
        return self._refine(segments, 120.0, 275.0, outro=False)

    def test_intro_mid_read_keeps_start_when_trimmed_text_matches_pattern(self):
        out = self._run_intro(self.AD_LINE)
        assert (out.start, out.end) == (120.0, 275.0)

    def test_intro_trims_when_leading_text_is_unrelated(self):
        out = self._run_intro("Welcome back to the show, today we dig into a long running "
                              "network mystery.")
        assert out.start == 180.0

    def _residual_pattern(self):
        return AdPattern(id=1, text_template="x", intro_variants=[], outro_variants=[],
                         sponsor="DeleteMe", scope="podcast")

    def test_residual_excludes_the_segment_at_the_trim_point(self):
        segments = [{'start': 0.0, 'end': 10.0, 'text': "Back to the story about the routers."},
                    {'start': 10.0, 'end': 20.0, 'text': self.AD_LINE}]
        assert self._fitted(self._matcher())._residuals_match(
            self._residual_pattern(), segments, [(0.0, 10.0), (10.0, 20.0)]) == [False, True]

    def test_residual_keeps_only_the_words_on_the_dropped_side_of_a_word_time(self):
        text = "Back to the story about routers. " + self.AD_LINE
        tokens = text.split()
        segment = {'start': 0.0, 'end': float(len(tokens)), 'text': text,
                   'words': [{'word': ' ' + token, 'start': float(i), 'end': i + 0.9}
                             for i, token in enumerate(tokens)]}
        assert self._fitted(self._matcher())._residuals_match(
            self._residual_pattern(), [segment], [(0.0, 6.0)]) == [False]

    def test_fuzzy_find_all_returns_every_alignment_in_order(self):
        text = (f"{self.OUTRO.lower()} some unrelated filler about network routers "
                f"and courtrooms here {self.OUTRO.lower()} the end")
        matcher = self._matcher()
        hits = matcher._fuzzy_find_all(text, self.OUTRO.lower(), 90)
        assert len(hits) == 2
        assert hits[0][1] <= hits[1][0]
        assert text[hits[1][0]:hits[1][1]].startswith("go to joindeleteme")
        assert matcher._fuzzy_find_all(text, "completely different phrase about gardening tools", 90) == []


ACME_SHOW = [
    "Welcome back, today we dig into a long running network mystery from the nineties.",
    "The researcher explained how the old routers were quietly repurposed overseas.",
    "Later the story shifts to a courtroom where the defense questioned every log.",
    "Nobody expected the witness to remember the exact hour of the outage that night.",
    "The prosecutor then played a recording that nobody in the room had heard before.",
    "It turned out the tapes had been sitting in a basement archive for twenty years.",
]
ACME_READ = (
    "This episode is brought to you by Acme Mattress, the mattress built for deep sleep. "
    "Acme Mattress uses cooling foam layers and a hundred night trial so you can rest easy. "
    "Right now listeners get thirty percent off any Acme Mattress order this month. "
    "Go to acme mattress dot com slash podcast and use promo code podcast at checkout today."
)


def acme_read_segments(read_segments, seg_len, words=False):
    """Show content from 400s in seg_len segments, the read split over read_segments from 600s on."""
    segments = []
    read_words = ACME_READ.split()
    read_start = None
    t = 400.0
    while t < 800.0:
        if t >= 600.0 and read_start is None:
            read_start = t
        k = int(round((t - read_start) / seg_len)) if read_start is not None else -1
        if 0 <= k < read_segments:
            n = len(read_words)
            text = " ".join(read_words[k * n // read_segments:(k + 1) * n // read_segments])
        else:
            text = f"{ACME_SHOW[len(segments) % len(ACME_SHOW)]} Part {len(segments)}."
        segments.append({'start': t, 'end': t + seg_len, 'text': text})
        t += seg_len
    if words:
        for seg in segments:
            tokens = seg['text'].split()
            step = (seg['end'] - seg['start']) / len(tokens)
            seg['words'] = [{'word': ' ' + token, 'start': seg['start'] + i * step,
                             'end': seg['start'] + (i + 0.9) * step}
                            for i, token in enumerate(tokens)]
    return segments


class TestContentMatchRefinesInsideFewSegments:
    """A content match is the window hull; phrase refinement must narrow it to a read that
    sits inside a few segments, whose phrase segment the trim does not drop."""

    READ = ACME_READ
    _segments = staticmethod(acme_read_segments)

    def _matches(self, temp_db, segments):
        sponsor_id = temp_db.create_known_sponsor('Acme Mattress')
        temp_db.create_ad_pattern(
            scope='global', sponsor_id=sponsor_id, text_template=self.READ,
            intro_variants=[_extract_intro_phrase(self.READ)],
            outro_variants=[_extract_outro_phrase(self.READ)],
            duration=20.0)
        return TextPatternMatcher(db=temp_db).find_matches(segments)

    @staticmethod
    def _spans(matches):
        return [(round(m.start, 1), round(m.end, 1), m.span_estimated) for m in matches]

    def test_read_inside_two_segments_refines_to_its_phrases(self, temp_db):
        out = self._matches(temp_db, self._segments(2, 10.0))
        assert self._spans(out) == [(600.0, 620.0, False)]

    def test_word_timed_read_inside_two_segments_refines_to_its_phrases(self, temp_db):
        out = self._matches(temp_db, self._segments(2, 10.0, words=True))
        assert self._spans(out) == [(600.0, 620.0, False)]

    def test_read_inside_three_segments_refines_the_start_edge(self, temp_db):
        # The end already refined here; the start kept the window (582s).
        out = self._matches(temp_db, self._segments(3, 7.0))
        assert self._spans(out) == [(603.0, 624.0, False)]


class TestMaxReadLength:
    """How long a read of a pattern can take, from its learned length and its template."""

    WORDS_20 = ' '.join(['word'] * 20)

    def test_template_bounds_a_pattern_without_a_learned_length(self):
        assert max_read_length(None, self.WORDS_20) == 20.0
        assert max_read_length(None, '') == MAX_MATCH_DURATION

    def test_template_shorter_than_the_learned_length_does_not_bound_below_it(self):
        # A template learned from a read that was partly untranscribed or ran over music.
        assert max_read_length(60.0, self.WORDS_20) == 60.0
        assert max_read_length(5.0, self.WORDS_20) == 10.0

    @pytest.mark.parametrize('avg_duration, limit', [(None, MAX_MATCH_DURATION), (40.0, 80.0)])
    def test_template_written_without_spaces_has_no_word_count(self, avg_duration, limit):
        template = '本节目由我们的赞助商为您带来，现在下单即可享受八折优惠。' * 4
        assert max_read_length(avg_duration, template) == limit


class TestUnplacedContentEdges:
    """A content match edge no intro or outro phrase placed is where the window hull put it,
    which can run past the read into show talk; the match says which edges those are."""

    READ = ACME_READ
    # Absent from the episode; the outro still names the sponsor and an offer, so an auto
    # pattern keeps content matching.
    ABSENT_INTRO = "Today's show comes to you courtesy of our partners over at Acme Mattress"
    ABSENT_OUTRO = "Acme Mattress members always get free shipping, use code sleep"

    def _matches(self, temp_db, intros, outros):
        segments = acme_read_segments(4, 10.0)
        sponsor_id = temp_db.create_known_sponsor('Acme Mattress')
        temp_db.create_ad_pattern(
            scope='podcast', podcast_id='feed', sponsor_id=sponsor_id, text_template=self.READ,
            intro_variants=intros, outro_variants=outros, duration=40.0)
        return TextPatternMatcher(db=temp_db).find_matches(segments, podcast_id='feed')

    @staticmethod
    def _edges(matches):
        return [(m.start_unplaced, m.end_unplaced, m.span_estimated) for m in matches]

    def test_pattern_without_phrases_leaves_both_edges_unplaced(self, temp_db):
        out = self._matches(temp_db, [], [])
        assert self._edges(out) == [(True, True, False)]
        assert out[0].edge_unplaced
        assert out[0].start <= 600.0 and out[0].end >= 640.0

    def test_feed_pattern_whose_phrases_are_absent_leaves_both_edges_unplaced(self, temp_db):
        out = self._matches(temp_db, [self.ABSENT_INTRO], [self.ABSENT_OUTRO])
        assert self._edges(out) == [(True, True, False)]

    def test_placed_intro_with_an_absent_outro_leaves_only_the_end_unplaced(self, temp_db):
        out = self._matches(temp_db, [_extract_intro_phrase(self.READ)], [self.ABSENT_OUTRO])
        # The intro match guesses its end from the 40 s duration (estimated); the window hull
        # reaches past that guess, so the merged end is the window's.
        assert self._edges(out) == [(False, True, True)]
        assert out[0].start == 600.0 and out[0].end > 640.0

    def test_phrases_found_place_both_edges(self, temp_db):
        out = self._matches(temp_db, [_extract_intro_phrase(self.READ)],
                            [_extract_outro_phrase(self.READ)])
        assert self._edges(out) == [(False, False, False)]
        assert not out[0].edge_unplaced

    def test_defined_owner_of_a_merged_match_keeps_its_unplaced_edges_held(self, temp_db):
        segments = acme_read_segments(4, 10.0)
        sponsor_id = temp_db.create_known_sponsor('Acme Mattress')
        # Each pattern holds one half of the read, so windows over each half pick a different one.
        halves = ACME_READ.split('. ')
        defined_id = temp_db.create_ad_pattern(
            scope='global', sponsor_id=sponsor_id, text_template='. '.join(halves[:2]) + '.',
            created_by='user', intro_variants=[self.ABSENT_INTRO],
            outro_variants=[self.ABSENT_OUTRO], duration=40.0)
        auto_id = temp_db.create_ad_pattern(
            scope='podcast', podcast_id='feed', sponsor_id=sponsor_id,
            text_template='. '.join(halves[2:]), duration=40.0)

        out = TextPatternMatcher(db=temp_db).find_matches(segments, podcast_id='feed')

        assert [(m.pattern_id, m.defined) for m in out] == [(defined_id, True)]
        assert auto_id in out[0].absorbed_ids
        assert self._edges(out) == [(True, True, False)]
        detector = AdDetector.__new__(AdDetector)
        detector.pattern_service = None
        ads = []
        detector._add_pattern_match(out[0], 'text_pattern', 'content', ads, [], 'ep1')
        (held,) = AdValidator(3600.0, segments, splice_veto_enabled=False).validate(ads).ads
        assert held['pattern_defined'] is True
        assert held['hold_reason'] == HOLD_REASON_ESTIMATED_PATTERN

    @pytest.mark.parametrize('duration, gap, edges', [
        (40.0, 20.0, (False, False, False)),
        # Show talk between the phrases: the pair spans 160 s or 260 s of a 40 s read.
        (40.0, 140.0, (True, True, False)),
        (40.0, 240.0, (True, True, False)),
        # Shorter than the average is still the read: both phrases are in it.
        (150.0, 20.0, (False, False, False)),
        # The 60-word template, spoken slowly, bounds the read, with or without a learned
        # length. Below an average stretched by long LLM ads it lifts only to that average,
        # not to twice it.
        (None, 20.0, (False, False, False)),
        (None, 140.0, (True, True, False)),
        (100.0, 60.0, (False, False, False)),
        (100.0, 100.0, (True, True, False)),
    ])
    def test_phrase_pair_too_far_apart_for_the_read_leaves_both_edges_unplaced(
            self, temp_db, duration, gap, edges):
        out = self._phrase_pair_matches(temp_db, duration, gap)
        assert [(m.start, m.end) for m in out] == [(600.0, 620.0 + gap)]
        assert self._edges(out) == [edges]

    @pytest.mark.parametrize('gap', [20.0, 140.0, 250.0])
    def test_failed_refinement_leaves_both_edges_unplaced(self, temp_db, monkeypatch, gap):
        # Without refinement nothing checked the edges or the length between the phrases.
        def fail(*_args, **_kwargs):
            raise RuntimeError('refinement failed')
        monkeypatch.setattr(TextPatternMatcher, '_refine_edge', fail)
        out = self._phrase_pair_matches(temp_db, 40.0, gap)
        assert out and all(m.start_unplaced and m.end_unplaced for m in out)

    def _phrase_pair_matches(self, temp_db, duration, gap):
        """Matches of the read's intro line at 600 s and its outro line gap seconds later."""
        intro, outro = _extract_intro_phrase(self.READ), _extract_outro_phrase(self.READ)
        segments = []
        for n, t in enumerate(range(400, 1100, 10)):
            text = (intro if t == 600 else outro if t == 610 + gap
                    else f"{ACME_SHOW[n % len(ACME_SHOW)]} Part {n}.")
            segments.append({'start': float(t), 'end': t + 10.0, 'text': text})
        sponsor_id = temp_db.create_known_sponsor('Acme Mattress')
        temp_db.create_ad_pattern(
            scope='podcast', podcast_id='feed', sponsor_id=sponsor_id, text_template=self.READ,
            intro_variants=[intro], outro_variants=[outro], duration=duration)
        return TextPatternMatcher(db=temp_db).find_matches(segments, podcast_id='feed')

    @staticmethod
    def _merge(*matches):
        return TextPatternMatcher(db=None)._merge_matches(list(matches))

    def test_merge_takes_each_edge_from_the_match_that_supplies_it(self):
        content = TextMatch(pattern_id=1, start=595.0, end=650.0, confidence=0.8,
                            match_type='content', start_unplaced=True, end_unplaced=True)
        intro = TextMatch(pattern_id=1, start=600.0, end=640.0, confidence=0.9, match_type='intro')
        (merged,) = self._merge(content, intro)
        assert (merged.start, merged.end) == (595.0, 650.0)
        assert (merged.start_unplaced, merged.end_unplaced) == (True, True)

        (merged,) = self._merge(content, replace(intro, start=590.0, end=655.0))
        assert (merged.start_unplaced, merged.end_unplaced) == (False, False)

    def test_merge_of_two_matches_sharing_an_edge_keeps_it_placed(self):
        content = TextMatch(pattern_id=1, start=600.0, end=650.0, confidence=0.8,
                            match_type='content', start_unplaced=True, end_unplaced=True)
        intro = TextMatch(pattern_id=1, start=600.0, end=650.0, confidence=0.9, match_type='intro')
        (merged,) = self._merge(content, intro)
        assert (merged.start_unplaced, merged.end_unplaced) == (False, False)


class TestCharPosToTimeWordLevel:
    """_char_pos_to_time resolves word times inside long segments (#838)."""

    TOKENS = ["alpha", "bravo", "charlie", "delta", "echo", "foxtrot", "golf", "hotel", "india", "juliet"]

    def _segment(self, start=100.0, words=True, tokens=None, lead_space=True):
        tokens = tokens or self.TOKENS
        seg = {'start': start, 'end': start + 25.0, 'text': ' '.join(self.TOKENS)}
        if words:
            seg['words'] = [
                {'word': (' ' if lead_space else '') + t,
                 'start': start + i * 2.5, 'end': start + i * 2.5 + 2.0}
                for i, t in enumerate(tokens)
            ]
        return seg

    def _convert(self, segments, phrase):
        full_text, segment_map = TextPatternMatcher._concat_segments(segments)
        start_char = full_text.index(phrase)
        matcher = TextPatternMatcher.__new__(TextPatternMatcher)
        return matcher._char_pos_to_time(
            start_char, start_char + len(phrase), segment_map, segments)

    def test_phrase_start_and_end_use_word_times(self):
        segs = [self._segment()]
        assert self._convert(segs, "foxtrot golf") == (112.5, 117.0)

    def test_word_times_without_leading_space(self):
        segs = [self._segment(lead_space=False)]
        assert self._convert(segs, "foxtrot golf hotel") == (112.5, 119.5)

    def test_no_words_falls_back_to_segment_edges(self):
        segs = [self._segment(words=False)]
        assert self._convert(segs, "foxtrot golf") == (100.0, 125.0)

    def test_misaligned_words_fall_back_to_segment_edges(self):
        tokens = list(self.TOKENS)
        tokens[6] = "zulu"
        segs = [self._segment(tokens=tokens)]
        assert self._convert(segs, "foxtrot golf") == (100.0, 125.0)

    def test_phrase_spanning_two_segments(self):
        first = self._segment(start=100.0)
        second = self._segment(start=125.0)
        assert self._convert([first, second], "juliet alpha bravo") == (122.5, 125.0 + 2.5 + 2.0)


class TestCharPosToTimeSegmentSeparator:
    """A match edge on the space between two segments belongs to the segment that holds its words."""

    TOKENS = TestCharPosToTimeWordLevel.TOKENS

    def _segments(self, words=True):
        make = TestCharPosToTimeWordLevel()._segment
        return [make(start=100.0, words=words), make(start=125.0, words=words)]

    def _convert(self, segments, start_char, end_char):
        _, segment_map = TextPatternMatcher._concat_segments(segments)
        matcher = TextPatternMatcher.__new__(TextPatternMatcher)
        return matcher._char_pos_to_time(start_char, end_char, segment_map, segments)

    def test_start_on_separator_uses_next_segment_word_time(self):
        segs = self._segments()
        full_text, _ = TextPatternMatcher._concat_segments(segs)
        start_char = full_text.index(" alpha bravo")
        assert full_text[:start_char].endswith("juliet")
        assert self._convert(segs, start_char, start_char + len(" alpha bravo")) == (125.0, 129.5)

    def test_start_on_separator_without_words_uses_next_segment_start(self):
        segs = self._segments(words=False)
        full_text, _ = TextPatternMatcher._concat_segments(segs)
        start_char = full_text.index(" alpha bravo")
        start, _ = self._convert(segs, start_char, start_char + len(" alpha bravo"))
        assert start == 125.0

    def test_end_on_separator_uses_previous_segment_word_time(self):
        segs = self._segments()
        full_text, _ = TextPatternMatcher._concat_segments(segs)
        start_char = full_text.index("india juliet ")
        assert self._convert(segs, start_char, start_char + len("india juliet ")) == (120.0, 124.5)

    def test_end_on_separator_without_words_uses_previous_segment_end(self):
        segs = self._segments(words=False)
        full_text, _ = TextPatternMatcher._concat_segments(segs)
        start_char = full_text.index("india juliet ")
        _, end = self._convert(segs, start_char, start_char + len("india juliet "))
        assert end == 125.0

    def test_start_on_trailing_punctuation_uses_next_segment(self):
        segs = self._segments(words=False)
        segs[0]['text'] += '.'
        full_text, _ = TextPatternMatcher._concat_segments(segs)
        start_char = full_text.index(". alpha bravo")
        start, _ = self._convert(segs, start_char, start_char + len(". alpha bravo"))
        assert start == 125.0

    def test_intro_one_character_longer_than_the_transcript_stays_inside_the_read(self):
        """A comma the transcript lacks pushes the alignment onto a separator next to the read."""
        intro = ("Attention, all companies and other firms. Right now we are looking "
                 "for customers who want to solve really tricky logistics puzzles.")
        segs = [
            {'start': 200.0, 'end': 203.5, 'text': "The market looks set to open lower this Tuesday."},
            {'start': 212.0, 'end': 220.0, 'text': intro.replace("Attention,", "Attention")},
            {'start': 220.5, 'end': 226.0, 'text': "Sound like your business? Get in touch."},
        ]
        full_text, segment_map = TextPatternMatcher._concat_segments(segs)
        matcher = _make_bare_matcher()
        # The raw window, before _fuzzy_find tightens its edges.
        align = fuzz.partial_ratio_alignment(
            intro.lower(), full_text.lower(), score_cutoff=required_fuzzy_score(len(intro)))
        matched = full_text[align.dest_start:align.dest_end]
        assert matched != matched.strip()
        assert matcher._char_pos_to_time(
            align.dest_start, align.dest_end, segment_map, segs) == (212.0, 220.0)

    def test_outro_ending_before_the_last_segment_is_not_snapped_as_terminal(self):
        """An end timed from the sign-off after the read would reach EOF and let the terminal snap move the start."""
        read = ("Right now we are looking for customers who want to solve really tricky "
                "logistics puzzles. Sound like your business? Get in touch today")
        outro = read + "."
        episode_duration = 3600.0
        segs = [
            {'start': 3570.0, 'end': 3574.0, 'text': "The market looks set to open lower this Tuesday."},
            {'start': 3580.0, 'end': 3592.0, 'text': read},
            {'start': 3592.5, 'end': 3599.0, 'text': "Thanks for listening, see you next week."},
        ]
        full_text, segment_map = TextPatternMatcher._concat_segments(segs)
        matcher = _make_bare_matcher()
        # The raw window, before _fuzzy_find tightens its edges.
        align = fuzz.partial_ratio_alignment(
            outro.lower(), full_text.lower(), score_cutoff=required_fuzzy_score(len(outro)))
        assert full_text[align.dest_start:align.dest_end].endswith(' ')
        start, end = matcher._char_pos_to_time(align.dest_start, align.dest_end, segment_map, segs)
        assert (start, end) == (3580.0, 3592.0)

        # A deep silence in the untranscribed gap before the read: a safe snap target for a terminal marker.
        events = [{'time': 3577.0, 'end_time': 3578.4, 'type': 'digital_silence',
                   'depth_dbfs': -88.0, 'duration_s': 1.4}]

        def snap(marker_end):
            marker = {'start': start, 'end': marker_end, 'confidence': 0.9,
                      'reason': 'logistics ad read', 'detection_stage': 'text_pattern'}
            return snap_terminal_ad_to_splice([marker], segs, events, episode_duration, 30.0)[0]

        # Control: the end of the segment after the read is within the EOF tolerance, and that marker is snapped.
        assert snap(segs[2]['end'])['start'] == 3577.0

        snapped = snap(end)
        assert snapped['start'] == 3580.0
        assert 'terminal_snap' not in snapped


class TestFuzzyWindowTightening:
    """A stored phrase longer than the text it matches must not take characters from the segment next to it."""

    INTRO = ("Attention, all companies and other firms. Yes, right now we are looking "
             "for customers who want to solve really tricky logistics puzzles.")

    def _segments(self):
        spoken = self.INTRO.replace("Attention,", "Attention").replace("firms.", "firms").rstrip(".")
        return [
            # The first word starts a hair before its segment, so word times are not used here.
            {'start': 197.4, 'end': 202.9, 'text': "More on the market open in the morning show today at 8.15",
             'words': [{'word': ' More', 'start': 197.38, 'end': 198.3}]},
            {'start': 215.5, 'end': 225.7, 'text': spoken},
            {'start': 225.7, 'end': 227.4, 'text': "Does that sound like your business?"},
        ]

    def _find(self):
        segs = self._segments()
        full_text, segment_map = TextPatternMatcher._concat_segments(segs)
        intro = self.INTRO.lower()
        return segs, full_text.lower(), segment_map, intro, required_fuzzy_score(len(intro))

    def test_raw_window_starts_in_the_segment_before(self):
        """The condition the other tests depend on: surplus characters at the head of the window."""
        _, text, segment_map, intro, cutoff = self._find()
        align = fuzz.partial_ratio_alignment(intro, text, score_cutoff=cutoff)
        assert text[align.dest_start:align.dest_end].startswith("5 attention")
        assert align.dest_start < segment_map[1][0]

    def test_fuzzy_find_returns_the_spoken_text_only(self):
        segs, text, segment_map, intro, cutoff = self._find()
        pos, score, matched = _make_bare_matcher()._fuzzy_find(text, intro, cutoff)
        assert score >= cutoff
        assert pos == segment_map[1][0]
        assert matched == segs[1]['text'].lower()

    def test_fuzzy_find_all_returns_the_spoken_text_only(self):
        segs, text, segment_map, intro, cutoff = self._find()
        hits = _make_bare_matcher()._fuzzy_find_all(text, intro, cutoff)
        start = segment_map[1][0]
        assert [(lo, hi) for lo, hi, _ in hits] == [(start, start + len(segs[1]['text']))]

    def test_intro_time_is_the_read_not_the_sentence_before(self):
        segs, text, segment_map, intro, cutoff = self._find()
        matcher = _make_bare_matcher()
        pos, _, matched = matcher._fuzzy_find(text, intro, cutoff)
        assert matcher._phrase_start_time(0, pos, matched, segment_map, segs) == 215.5

    def test_exact_match_keeps_its_window(self):
        text = "one two three attention all companies and other firms four five six"
        phrase = "attention all companies and other firms"
        pos, score, matched = _make_bare_matcher()._fuzzy_find(text, phrase, 90)
        assert (pos, score, matched) == (text.index(phrase), 100.0, phrase)

    def test_misheard_word_at_the_edge_stays_in_the_match(self):
        text = "one two three attention all companies and other forms four five six"
        phrase = "attention all companies and other firms"
        pos, _, matched = _make_bare_matcher()._fuzzy_find(text, phrase, 90)
        assert (pos, matched) == (text.index("attention"), "attention all companies and other forms")


class TestPairedScanNearestOccurrence:
    """The paired scan takes the occurrence nearest the anchor, not the one the aligner happens to return."""

    INTRO = "Welcome back, everyone. Today we are talking about our friends at Acme Widgets, makers of fine widgets."
    OUTRO = "That is all for Acme Widgets. Visit acmewidgets.example today and use code SAVE, thanks for listening."
    OTHER_INTRO = "And before we go on, a quick word about gardening gloves from a company that makes them well"
    OTHER_OUTRO = "Thanks again to our friends at Acme Widgets, use the code SAVE at checkout for ten percent off."

    # The outro is read twice after the intro and both reads meet the cutoff. rapidfuzz returns
    # the second one; a one-character shift of the scan start moves its pick between the two.
    # "thing" stands in for a misheard word in a read.
    TWO_OUTROS = [
        (0.0, 25.0, "and then we also discussed the new bakery that opened downtown last week"),
        (25.0, 37.0, "Right."),
        (37.0, 54.0, "thing back, everyone. Today we are talking about our friends at Acme Widgets, makers of fine widgets."),
        (54.0, 66.0, "That is all for Acme Widgets. Visit acmewidgets.example today and use code SAVE, thanks for thing"),
        (66.0, 83.0, "Right."),
        (83.0, 95.0, "Use the code"),
        (95.0, 103.0, "Use the code"),
        (103.0, 120.0, "Use the code"),
        (120.0, 132.0, "and then we also discussed the new bakery that opened downtown last week"),
        (132.0, 140.0, "That is all for Acme Widgets Visit acmewidgetsexample today and use code SAVE thanks for listening"),
        (140.0, 145.0, "Use the code"),
    ]

    # Both reads of the intro are garbled in one word; the later one is nearer the outro.
    TWO_INTROS = [
        (0.0, 25.0, "ok then"),
        (25.0, 42.0, "Right."),
        (42.0, 44.0, "Thanks again to our friends at Acme Widgets use the code SAVE at checkout for ten percent off"),
        (44.0, 56.0, "And before we go on, a thing word about gardening gloves from a company that makes them well"),
        (56.0, 61.0, "And before we go on, thing quick word about gardening gloves from a company that makes them well"),
        (61.0, 63.0, "Use the code"),
        (63.0, 65.0, "Welcome back everyone Today we thing talking about our friends at Acme Widgets makers of fine widgets"),
        (65.0, 73.0, "Some filler talk about gardening and the weather in the spring season"),
        (73.0, 78.0, "and then we also discussed the new bakery that opened downtown last week"),
        (78.0, 80.0, "see you at six"),
        (80.0, 82.0, "and then we also discussed the new bakery that opened downtown last week"),
        (82.0, 90.0, "Right."),
        (90.0, 102.0, "Thanks again to our friends at Acme Widgets use the code SAVE at checkout for ten percent off"),
    ]

    @staticmethod
    def _build(rows):
        segs = [{'start': s, 'end': e, 'text': t} for s, e, t in rows]
        full_text, segment_map = TextPatternMatcher._concat_segments(segs)
        return segs, full_text.lower(), segment_map

    @staticmethod
    def _pattern(intro, outro):
        return AdPattern(
            id=1, text_template="", intro_variants=[intro], outro_variants=[outro],
            sponsor="Acme Widgets", scope="global",
        )

    def _outro_scan(self, rows, intro=None, outro=None):
        """Scan for the outro from where the first read of the intro ends."""
        segs, text, segment_map = self._build(rows)
        intro, outro = intro or self.INTRO, outro or self.OUTRO
        matcher = _make_bare_matcher()
        pos, _, matched = matcher._fuzzy_find(text, intro.lower(), required_fuzzy_score(len(intro)))
        assert matched
        return matcher._scan_for_outro(
            text, segment_map, segs, self._pattern(intro, outro), pos + len(matched)
        )

    def _intro_scan(self, rows, outro_segment, intro=None):
        """Scan for the intro back from the start of the segment holding the outro."""
        segs, text, segment_map = self._build(rows)
        intro = intro or self.OTHER_INTRO
        return _make_bare_matcher()._scan_for_intro(
            text, segment_map, segs, self._pattern(intro, self.OTHER_OUTRO),
            segment_map[outro_segment][0],
        )

    def test_layout_makes_the_aligner_return_the_farther_outro(self):
        """The condition the other tests depend on: two windows meet the cutoff and the aligner picks the later."""
        segs, text, segment_map = self._build(self.TWO_OUTROS)
        outro = self.OUTRO.lower()
        start = _make_bare_matcher()._fuzzy_find(text, self.INTRO.lower(), 0)[0]
        intro_end = start + len(segs[2]['text']) + 1
        region = text[intro_end:]
        align = fuzz.partial_ratio_alignment(outro, region, score_cutoff=required_fuzzy_score(len(outro)))
        hits = _make_bare_matcher()._fuzzy_find_all(region, outro, required_fuzzy_score(len(outro)))
        assert len(hits) == 2
        assert align.dest_start + intro_end > segment_map[8][0]

    def test_outro_scan_returns_the_first_outro_when_it_occurs_twice(self):
        assert self._outro_scan(self.TWO_OUTROS) == 66.0

    def test_outro_scan_prefers_the_nearer_occurrence_over_a_higher_score(self):
        rows = [
            (0.0, 10.0, "thing back, everyone. Today we are talking about our friends at Acme Widgets, makers of fine widgets."),
            (10.0, 20.0, "That is all for Acme Widgets. Visit acmewidgets.example today and use code SAVE, thanks for thing"),
            (20.0, 30.0, "Right."),
            (30.0, 40.0, "Use the code"),
            (40.0, 50.0, "and then we also discussed the new bakery that opened downtown last week"),
            (50.0, 60.0, "That is all for Acme Widgets Visit acmewidgetsexample today and use code SAVE thanks for listening"),
        ]
        assert self._outro_scan(rows) == 20.0

    def test_intro_scan_returns_the_later_intro_when_it_occurs_twice(self):
        assert self._intro_scan(self.TWO_INTROS, outro_segment=12) == 56.0

    def test_single_occurrence_keeps_its_time(self):
        rows = self.TWO_OUTROS[:9]
        assert self._outro_scan(rows) == 66.0
        rows = self.TWO_INTROS[:4] + self.TWO_INTROS[5:]
        assert self._intro_scan(rows, outro_segment=11) == 44.0

    def test_a_nearer_text_below_the_cutoff_is_ignored(self):
        near = "That is all for our friends. Visit the store this week and enjoy the sale, thanks for watching."
        assert fuzz.partial_ratio(self.OUTRO.lower(), near.lower()) < required_fuzzy_score(len(self.OUTRO))
        rows = [
            (0.0, 10.0, self.INTRO),
            (10.0, 20.0, near),
            (20.0, 30.0, "Use the code"),
            (30.0, 40.0, "Thanks for listening, that is all for Acme Widgets. Visit acmewidgets.example today and use code SAVE, thanks for listening."),
        ]
        assert self._outro_scan(rows) == 40.0

    def test_no_occurrence_returns_none(self):
        rows = [(0.0, 10.0, self.INTRO), (10.0, 20.0, "Use the code")]
        assert self._outro_scan(rows) is None

    def test_match_ends_at_the_first_outro(self):
        segs, text, segment_map = self._build(self.TWO_OUTROS)
        pattern = self._pattern(self.INTRO, self.OUTRO)
        matches = _make_bare_matcher()._find_phrase_matches(text, segs, segment_map, [pattern])
        intro_matches = [m for m in matches if m.match_type == "intro"]
        assert [(m.start, m.end, m.span_estimated) for m in intro_matches] == [(37.0, 66.0, False)]


def test_text_share_duration_ignores_a_bool():
    from text_pattern_matcher import text_share_duration
    assert text_share_duration(True, 'a', 'ab') is None
    assert text_share_duration(10.0, 'a', 'ab') == 5.0


def _worded(start, end, text):
    """A segment whose words are spread evenly over start-end."""
    tokens = text.split()
    step = (end - start) / len(tokens)
    return {'start': start, 'end': end, 'text': text,
            'words': [{'word': w, 'start': start + k * step, 'end': start + (k + 1) * step}
                      for k, w in enumerate(tokens)]}


class TestPhraseMatchWithoutDuration:
    """An intro-only or outro-only match on a pattern with no stored duration keeps to the
    word-timed matched text instead of guessing a fixed ad length."""
    INTRO = 'this episode is brought to you by acme widgets today'
    OUTRO = 'visit acme widgets dot example and use code save'

    TALK = 'and now back to the interview ' * 20

    def _matches(self, segments, avg_duration, intro=True, created_by='user'):
        full_text, segment_map = TextPatternMatcher._concat_segments(segments)
        pattern = AdPattern(
            id=7, text_template='x', sponsor='Acme', scope='podcast',
            intro_variants=[self.INTRO] if intro else [],
            outro_variants=[] if intro else [self.OUTRO],
            avg_duration=avg_duration, created_by=created_by)
        return _make_bare_matcher()._find_phrase_matches(full_text, segments, segment_map, [pattern])

    def _match(self, text, avg_duration, intro=True):
        if intro:
            segments = [_worded(100.0, 103.0, text), _worded(103.0, 300.0, self.TALK)]
        else:
            segments = [_worded(0.0, 197.0, self.TALK), _worded(197.0, 200.0, text)]
        matches = self._matches(segments, avg_duration, intro)
        assert len(matches) == 1
        return matches[0]

    def test_intro_only_without_duration_ends_at_the_matched_text(self):
        match = self._match(self.INTRO, None)
        assert (match.start, match.end, match.span_estimated) == (100.0, 103.0, False)
        assert match.length_anchor == 'start'

    def test_outro_only_without_duration_starts_at_the_matched_text(self):
        match = self._match(self.OUTRO, None, intro=False)
        assert (match.start, match.end, match.span_estimated) == (197.0, 200.0, False)
        assert match.length_anchor == 'end'

    def test_intro_only_with_duration_still_estimates_from_its_start(self):
        match = self._match(self.INTRO, 30.0)
        assert (match.start, match.end, match.span_estimated) == (100.0, 130.0, True)
        assert match.length_anchor == 'start'

    def test_outro_only_with_duration_still_estimates_up_to_its_end(self):
        match = self._match(self.OUTRO, 30.0, intro=False)
        assert (match.start, match.end, match.span_estimated) == (170.0, 200.0, True)
        assert match.length_anchor == 'end'

    def test_intro_only_without_duration_leaves_the_end_open(self):
        assert self._match(self.INTRO, None).open_edge == 'end'

    def test_outro_only_without_duration_leaves_the_start_open(self):
        assert self._match(self.OUTRO, None, intro=False).open_edge == 'start'

    @pytest.mark.parametrize('intro', [True, False])
    def test_a_stored_duration_leaves_no_edge_open(self, intro):
        assert self._match(self.INTRO if intro else self.OUTRO, 30.0, intro=intro).open_edge is None

    def test_both_phrases_leave_no_edge_open(self):
        segments = [_worded(100.0, 103.0, self.INTRO), _worded(103.0, 125.0, self.TALK),
                    _worded(125.0, 128.0, self.OUTRO), _worded(128.0, 300.0, self.TALK)]
        full_text, segment_map = TextPatternMatcher._concat_segments(segments)
        pattern = AdPattern(
            id=7, text_template='x', sponsor='Acme', scope='podcast',
            intro_variants=[self.INTRO], outro_variants=[self.OUTRO],
            avg_duration=None, created_by='user')
        matches = _make_bare_matcher()._find_phrase_matches(
            full_text, segments, segment_map, [pattern])
        assert matches
        assert all(m.open_edge is None for m in matches)

    def test_zero_length_intro_segment_without_duration_is_dropped(self):
        """Text with no timing of its own maps to the transcript end; with no duration to bound
        it, that would run the match over the show talk after the read."""
        segments = [{'start': 100.0, 'end': 100.0, 'text': self.INTRO},
                    {'start': 110.0, 'end': 300.0, 'text': self.TALK}]
        assert self._matches(segments, None) == []

    def test_zero_length_intro_segment_with_duration_keeps_its_estimate(self):
        segments = [{'start': 100.0, 'end': 100.0, 'text': self.INTRO},
                    {'start': 110.0, 'end': 300.0, 'text': self.TALK}]
        [match] = self._matches(segments, 30.0)
        assert (match.start, match.end, match.span_estimated) == (100.0, 130.0, True)

    def test_zero_length_outro_segment_without_duration_is_dropped(self):
        segments = [{'start': 0.0, 'end': 190.0, 'text': self.TALK},
                    {'start': 190.0, 'end': 190.0, 'text': self.OUTRO},
                    {'start': 200.0, 'end': 400.0, 'text': self.TALK}]
        assert self._matches(segments, None, intro=False) == []

    def test_phrase_across_a_long_gap_is_dropped(self):
        """Word-timed, but split by 150 s of untranscribed audio: no phrase runs that long."""
        words = self.INTRO.split()
        segments = [_worded(100.0, 102.0, ' '.join(words[:5])),
                    _worded(252.0, 255.0, ' '.join(words[5:])),
                    _worded(255.0, 400.0, self.TALK)]
        assert self._matches(segments, None) == []

    @pytest.mark.parametrize('seconds', [120.0, 28.0])
    @pytest.mark.parametrize('created_by', ['user', 'auto'])
    def test_phrase_without_word_times_is_dropped(self, seconds, created_by):
        """Without word times the span is the whole segment holding the phrase, mostly not the
        phrase; base marked its 90 s guess estimated (held for an auto pattern)."""
        segments = [{'start': 100.0, 'end': 100.0 + seconds, 'text': self.INTRO},
                    {'start': 100.0 + seconds, 'end': 400.0, 'text': self.TALK}]
        assert self._matches(segments, None, created_by=created_by) == []

    @pytest.mark.parametrize('gap_s', [25.0, 2.5])
    def test_phrase_with_a_pause_inside_is_kept_estimated(self, gap_s):
        """Word-timed, but with a pause between its words: the pause may be anything, so the
        span stays estimated (held for an auto pattern, as base's 90 s guess was)."""
        words = self.INTRO.split()
        segments = [_worded(100.0, 102.0, ' '.join(words[:5])),
                    _worded(102.0 + gap_s, 104.0 + gap_s, ' '.join(words[5:])),
                    _worded(104.0 + gap_s, 400.0, self.TALK)]
        [match] = self._matches(segments, None, created_by='auto')
        assert (match.start, match.end, match.span_estimated) == (100.0, 104.0 + gap_s, True)
        assert match.length_anchor == 'start'

    def test_phrase_with_short_pauses_is_not_estimated(self):
        words = self.INTRO.split()
        segments = [_worded(100.0, 102.0, ' '.join(words[:5])),
                    _worded(103.0, 105.0, ' '.join(words[5:])),
                    _worded(105.0, 400.0, self.TALK)]
        [match] = self._matches(segments, None, created_by='auto')
        assert (match.start, match.end, match.span_estimated) == (100.0, 105.0, False)

    def test_a_dropped_match_is_logged(self, caplog):
        segments = [{'start': 100.0, 'end': 128.0, 'text': self.INTRO},
                    {'start': 128.0, 'end': 400.0, 'text': self.TALK}]
        with caplog.at_level('INFO'):
            assert self._matches(segments, None) == []
        assert any('pattern 7' in r.getMessage() and 'word times' in r.getMessage()
                   for r in caplog.records)

    def test_phrase_crossing_two_segments_without_word_times_is_dropped(self):
        words = self.INTRO.split()
        segments = [{'start': 100.0, 'end': 128.0, 'text': ' '.join(words[:5])},
                    {'start': 128.0, 'end': 156.0, 'text': ' '.join(words[5:])},
                    {'start': 156.0, 'end': 400.0, 'text': self.TALK}]
        assert self._matches(segments, None) == []
