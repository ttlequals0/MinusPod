"""No merge or extension may bridge audio the feed keeps.

Markers whose category resolves to keep leave the ad list before refinement and
validation. The merges after that only measured speech in a gap, so two cuts on
either side of a kept outro became one marker over it.
"""
from unittest.mock import patch

import pytest

from tests.app_bootstrap import bootstrap

_test_data_dir = bootstrap('kept_span_merge_test_')

from ad_detector.boundaries import (
    merge_ads_across_short_content_gaps, merge_same_sponsor_ads, refine_ad_boundaries,
    snap_early_ads_to_zero,
)
from ad_validator import AdValidator, ValidationResult
from main_app.pipeline import detect, keep_rules
from roll_detector import detect_postroll, detect_preroll
from vad_gap_detector import detect_vad_gaps


def _ad(start, end, **extra):
    return {'start': start, 'end': end, 'confidence': 0.95, 'reason': 'Ad', **extra}


def _seg(start, end, text='Some words were said here.'):
    return {'start': start, 'end': end, 'text': text}


def _spans(ads):
    return [(a['start'], a['end']) for a in ads]


KEPT = [{'start': 42.0, 'end': 46.0, 'category': 'outro'}]


class TestFillerGapMerge:
    # 4 s of speech in the gap: under the 12 s threshold, so the gap reads as filler.
    ADS = [_ad(10.0, 40.0), _ad(48.0, 70.0)]
    SEGMENTS = [_seg(10.0, 40.0), _seg(42.0, 46.0), _seg(48.0, 70.0)]

    def test_merges_without_barriers(self):
        merged = merge_ads_across_short_content_gaps(
            [dict(a) for a in self.ADS], self.SEGMENTS, min_content_seconds=12.0)
        assert _spans(merged) == [(10.0, 70.0)]

    def test_kept_span_in_gap_blocks_merge(self):
        merged = merge_ads_across_short_content_gaps(
            [dict(a) for a in self.ADS], self.SEGMENTS, min_content_seconds=12.0,
            barriers=KEPT)
        assert _spans(merged) == [(10.0, 40.0), (48.0, 70.0)]

    def test_barrier_outside_gap_does_not_block(self):
        merged = merge_ads_across_short_content_gaps(
            [dict(a) for a in self.ADS], self.SEGMENTS, min_content_seconds=12.0,
            barriers=[{'start': 100.0, 'end': 110.0}])
        assert _spans(merged) == [(10.0, 70.0)]

    def test_barrier_touching_gap_edge_does_not_block(self):
        merged = merge_ads_across_short_content_gaps(
            [dict(a) for a in self.ADS], self.SEGMENTS, min_content_seconds=12.0,
            barriers=[{'start': 30.0, 'end': 40.0}])
        assert _spans(merged) == [(10.0, 70.0)]

    def test_blocked_pair_still_merges_with_its_other_neighbour(self):
        ads = [*self.ADS, _ad(72.0, 90.0)]
        segments = [*self.SEGMENTS, _seg(72.0, 90.0)]
        merged = merge_ads_across_short_content_gaps(
            ads, segments, min_content_seconds=12.0, barriers=KEPT)
        assert _spans(merged) == [(10.0, 40.0), (48.0, 90.0)]


class TestDeclinedMergeKeepsLengthBudget:
    """Without the kept span the first two ads merge, and the 300 s limit stops the third.
    Declining the first merge must not let the second and third merge over the speech at 261-269."""
    READ = 'Get it at acme.com today'
    KEPT = [{'start': 202.0, 'end': 206.0}]

    def _episode(self, text):
        ads = [_ad(10.0, 200.0, reason=text), _ad(208.0, 260.0, reason=text),
               _ad(270.0, 330.0, reason=text)]
        segments = [_seg(10.0, 200.0, text), _seg(202.0, 206.0, 'That was the show.'),
                    _seg(208.0, 260.0, text), _seg(261.0, 269.0, 'We talked about the weekend.'),
                    _seg(270.0, 330.0, text)]
        return ads, segments

    def test_filler_gap_merge(self):
        ads, segments = self._episode('Ad copy.')
        assert _spans(merge_ads_across_short_content_gaps(
            ads, segments, min_content_seconds=12.0)) == [(10.0, 260.0), (270.0, 330.0)]
        assert _spans(merge_ads_across_short_content_gaps(
            ads, segments, min_content_seconds=12.0, barriers=self.KEPT)) == [
            (10.0, 200.0), (208.0, 260.0), (270.0, 330.0)]

    def test_same_sponsor_merge(self):
        ads, segments = self._episode(self.READ)
        assert _spans(merge_same_sponsor_ads(
            ads, segments, min_content_seconds=12.0)) == [(10.0, 260.0), (270.0, 330.0)]
        assert _spans(merge_same_sponsor_ads(
            ads, segments, min_content_seconds=12.0, barriers=self.KEPT)) == [
            (10.0, 200.0), (208.0, 260.0), (270.0, 330.0)]

    def test_same_sponsor_merge_keeps_the_interrupted_sponsors(self):
        """After the declined merge the next ad still shares the first ad's sponsors, as the
        merged ad would; otherwise its chain ends early and 321-327 is merged over afresh."""
        both, acme, zeta = 'Get it at acme.com and zeta.com', 'Get it at acme.com', 'Try zeta.com'
        ads = [_ad(50.0, 240.0, reason=both), _ad(248.0, 290.0, reason=acme),
               _ad(296.0, 320.0, reason=zeta), _ad(328.0, 560.0, reason=zeta)]
        segments = [_seg(50.0, 240.0, both), _seg(242.0, 246.0, 'That was the show.'),
                    _seg(248.0, 290.0, acme), _seg(296.0, 320.0, zeta),
                    _seg(321.0, 327.0, 'We talked about the weekend.'), _seg(328.0, 560.0, zeta)]
        assert _spans(merge_same_sponsor_ads(
            [dict(a) for a in ads], segments, min_content_seconds=12.0)) == [
            (50.0, 320.0), (328.0, 560.0)]
        assert _spans(merge_same_sponsor_ads(
            [dict(a) for a in ads], segments, min_content_seconds=12.0,
            barriers=[{'start': 242.0, 'end': 246.0}])) == [
            (50.0, 240.0), (248.0, 320.0), (328.0, 560.0)]

    def test_speech_after_the_interrupted_merge_stays(self):
        ads, segments = self._episode('Ad copy.')
        segments = [*_body(0.0, 10.0, step=5.0), *segments, *_body(331.0, 3600.0)]
        for kept in ([], self.KEPT):
            with patch.object(detect.storage, 'save_combined_ads'):
                to_remove, _ = detect._refine_and_validate(
                    'test-show', 'ep1', [dict(a) for a in ads], segments, None, None, 3600.0,
                    0.80, 'Test Show', keep_ads=kept, apply_heuristic_rolls=False,
                    segment_actions={'outro': 'keep', 'sponsor': 'remove'},
                    corrections=([], []), hold_for_review=False)
            assert not any(a['start'] < 269.0 and a['end'] > 261.0 for a in to_remove), kept


class TestSameSponsorMerge:
    READ = 'Get it at acme.com today'
    ADS = [_ad(10.0, 40.0, reason=READ), _ad(48.0, 70.0, reason=READ)]
    SEGMENTS = [_seg(10.0, 40.0, READ), _seg(42.0, 46.0, 'That was the show.'),
                _seg(48.0, 70.0, READ)]

    def test_merges_without_barriers(self):
        merged = merge_same_sponsor_ads(
            [dict(a) for a in self.ADS], self.SEGMENTS, min_content_seconds=12.0)
        assert _spans(merged) == [(10.0, 70.0)]

    def test_kept_span_in_gap_blocks_merge(self):
        merged = merge_same_sponsor_ads(
            [dict(a) for a in self.ADS], self.SEGMENTS, min_content_seconds=12.0,
            barriers=KEPT)
        assert _spans(merged) == [(10.0, 40.0), (48.0, 70.0)]

    def test_kept_span_blocks_sponsor_in_gap_merge(self):
        """Speech naming the sponsor in the gap does not license a merge over kept audio."""
        segments = [_seg(10.0, 40.0, self.READ), _seg(42.0, 46.0, self.READ),
                    _seg(48.0, 70.0, self.READ)]
        merged = merge_same_sponsor_ads(
            [dict(a) for a in self.ADS], segments, min_content_seconds=12.0,
            barriers=KEPT)
        assert _spans(merged) == [(10.0, 40.0), (48.0, 70.0)]


class TestValidatorGapMerge:
    # 3 s gap with speech: under MERGE_GAP_THRESHOLD, so it merges regardless of speech.
    ADS = [_ad(100.0, 130.0), _ad(133.0, 160.0)]
    SEGMENTS = [_seg(100.0, 130.0), _seg(130.5, 132.5), _seg(133.0, 160.0)]
    KEEP = [{'start': 130.5, 'end': 132.5, 'category': 'outro'}]

    def _merge(self, kept_spans):
        validator = AdValidator(episode_duration=3600.0, segments=self.SEGMENTS,
                                kept_spans=kept_spans)
        return validator._merge_close_ads([dict(a) for a in self.ADS], ValidationResult(ads=[]))

    def test_merges_without_kept_span(self):
        assert _spans(self._merge(None)) == [(100.0, 160.0)]

    def test_kept_span_in_short_gap_blocks_merge(self):
        assert _spans(self._merge(self.KEEP)) == [(100.0, 130.0), (133.0, 160.0)]

    def test_trailing_extension_stops_at_kept_span(self):
        """A kept span after the last ad (music under a sign-off, no words) is not swallowed."""
        validator = AdValidator(episode_duration=3600.0, segments=[_seg(10.0, 20.0)],
                                kept_spans=[{'start': 3595.0, 'end': 3599.0}])
        tail = _ad(3550.0, 3590.0)
        validator._extend_trailing_ad([tail], ValidationResult(ads=[]))
        assert tail['end'] == 3590.0

    def test_leading_extension_stops_at_kept_span(self):
        validator = AdValidator(episode_duration=3600.0, segments=[_seg(40.0, 50.0)],
                                kept_spans=[{'start': 1.0, 'end': 4.0}])
        head = _ad(6.0, 40.0)
        validator._extend_leading_ad([head], ValidationResult(ads=[]))
        assert head['start'] == 6.0


def test_declined_merge_judges_each_ad_against_the_feed_length_cap():
    """Without the kept span the two ads merge into one 370 s marker over a 300 s feed cap
    and are held; with it each ad is judged, and cut, on its own."""
    ads = [_ad(100.0, 280.0), _ad(283.0, 470.0)]
    segments = [_seg(t, t + 9.0, f'Talk {t:.0f}.') for t in range(0, 3600, 10)]

    def validate(kept_spans):
        validator = AdValidator(episode_duration=3600.0, segments=segments,
                                max_ad_duration_override=300.0, kept_spans=kept_spans)
        return [(a['start'], a['end'], a['validation']['decision'])
                for a in validator.validate([dict(a) for a in ads]).ads]

    assert validate(None) == [(100.0, 470.0, 'REVIEW')]
    assert validate([{'start': 280.5, 'end': 282.5}]) == [
        (100.0, 280.0, 'ACCEPT'), (283.0, 470.0, 'ACCEPT')]


class TestVadGapAdjacency:
    # A 20 s untranscribed gap right after the ad: adjacency alone extends the ad over it.
    SEGMENTS = [_seg(0.0, 100.0), _seg(100.0, 130.0, 'Ad copy.'), _seg(150.0, 400.0)]

    def _run(self, kept_spans, segments=None):
        ad = _ad(100.0, 130.0)
        new = detect_vad_gaps(segments or self.SEGMENTS, [ad], 400.0, kept_spans=kept_spans)
        return ad, new

    def test_extends_without_kept_span(self):
        assert _spans([self._run(None)[0]]) == [(100.0, 150.0)]

    def test_extension_stops_at_kept_span(self):
        ad, _ = self._run([{'start': 138.0, 'end': 145.0}])
        assert _spans([ad]) == [(100.0, 138.0)]

    def test_kept_span_at_ad_edge_blocks_extension(self):
        ad, _ = self._run([{'start': 129.0, 'end': 135.0}])
        assert _spans([ad]) == [(100.0, 130.0)]

    def test_kept_span_in_slot_before_the_gap_blocks_extension(self):
        """The ad may end up to 1 s before the gap; kept audio in that slot also stops the extension."""
        ad = _ad(100.0, 129.2)
        detect_vad_gaps(self.SEGMENTS, [ad], 400.0, kept_spans=[{'start': 129.2, 'end': 130.0}])
        assert _spans([ad]) == [(100.0, 129.2)]

    def test_kept_span_in_slot_after_the_gap_blocks_extension(self):
        segments = [_seg(0.0, 100.0), _seg(120.0, 150.0, 'Ad copy.'), _seg(151.0, 400.0)]
        ad = _ad(120.8, 150.0)
        detect_vad_gaps(segments, [ad], 400.0, kept_spans=[{'start': 120.0, 'end': 120.8}])
        assert _spans([ad]) == [(120.8, 150.0)]

    def test_adjacency_cap_is_measured_on_the_whole_gap(self):
        """A 100 s gap fails the 60 s adjacency cap; a kept span inside it must not let a piece pass."""
        segments = [_seg(0.0, 100.0), _seg(100.0, 130.0, 'Ad copy.'), _seg(230.0, 400.0)]
        for kept in (None, [{'start': 170.0, 'end': 180.0}]):
            ad, new = self._run(kept, segments)
            assert _spans([ad]) == [(100.0, 130.0)]
            assert _spans(new) == [(130.0, 230.0)]
            assert new[0]['held_for_review'] is True


class TestVadEdgeGaps:
    # Speech 12 s-300 s in a 320 s episode: a 12 s head gap and a 20 s tail gap.
    SEGMENTS = [_seg(12.0, 300.0)]

    def _gaps(self, kept_spans):
        return _spans(detect_vad_gaps(self.SEGMENTS, [], 320.0, kept_spans=kept_spans))

    def test_marks_head_and_tail_without_kept_spans(self):
        assert self._gaps(None) == [(0.0, 12.0), (300.0, 320.0)]

    def test_kept_music_beds_are_not_marked(self):
        assert self._gaps([{'start': 0.0, 'end': 12.0}, {'start': 300.0, 'end': 320.0}]) == []

    def test_partly_kept_edge_gap_emits_no_piece(self):
        """No lead or remainder piece: a piece can pass gates the whole gap failed."""
        assert self._gaps([{'start': 0.0, 'end': 4.0}, {'start': 310.0, 'end': 320.0}]) == []
        assert self._gaps([{'start': 4.0, 'end': 6.0}, {'start': 304.0, 'end': 306.0}]) == []


class TestHeuristicRolls:
    AD_TEXT = 'Visit example.com and use code SAVE for a free trial.'

    def test_postroll_declines_over_kept_span(self):
        segments = [_seg(0.0, 500.0), _seg(500.0, 503.0, 'Thanks for listening.'),
                    _seg(503.0, 510.0, 'Write to us at the show.'),
                    _seg(512.0, 540.0, self.AD_TEXT)]
        assert detect_postroll(segments, [], 545.0)['start'] == 503.0
        assert detect_postroll(segments, [], 545.0,
                               kept_spans=[{'start': 503.0, 'end': 510.0}]) is None

    def test_preroll_declines_over_kept_span(self):
        segments = [_seg(0.0, 20.0, self.AD_TEXT), _seg(22.0, 30.0, 'A teaser of today.'),
                    _seg(30.0, 34.0, 'Welcome to the show.'), _seg(34.0, 500.0)]
        assert detect_preroll(segments, [])['end'] == 30.0
        assert detect_preroll(segments, [], kept_spans=[{'start': 22.0, 'end': 30.0}]) is None

    def test_kept_promo_does_not_create_a_preroll(self):
        """A kept self-promo full of ad indicators is no evidence; the covered zone stays covered."""
        segments = [_seg(0.0, 20.0, 'We talked about the weekend.'), _seg(20.0, 25.0, self.AD_TEXT),
                    _seg(25.0, 60.0, 'Our sponsor makes shoes.'),
                    _seg(60.0, 64.0, 'Welcome to the show.'), _seg(64.0, 500.0)]
        existing = [_ad(25.0, 60.0)]
        kept = [{'start': 20.0, 'end': 25.0}]
        assert detect_preroll(segments, existing) is None
        assert detect_preroll(segments, existing, kept_spans=kept) is None

    def test_kept_promo_does_not_create_a_postroll(self):
        segments = [_seg(0.0, 500.0), _seg(500.0, 503.0, 'Thanks for listening.'),
                    _seg(503.0, 540.0, 'Our sponsor makes shoes.'), _seg(540.0, 545.0, self.AD_TEXT),
                    _seg(545.0, 565.0, 'And that was the week.')]
        existing = [_ad(503.0, 540.0)]
        kept = [{'start': 540.0, 'end': 545.0}]
        assert detect_postroll(segments, existing, 566.0) is None
        assert detect_postroll(segments, existing, 566.0, kept_spans=kept) is None


def _words(start, text, step=0.5):
    return [{'word': w, 'start': start + i * step, 'end': start + (i + 1) * step}
            for i, w in enumerate(text.split())]


class TestRefineEdgesStopAtKeptAudio:
    def test_early_snap_does_not_cover_kept_intro(self):
        ad = _ad(14.0, 45.0)
        assert snap_early_ads_to_zero([dict(ad)])[0]['start'] == 0.0
        kept = [{'start': 0.5, 'end': 12.0}]
        assert snap_early_ads_to_zero([dict(ad)], barriers=kept)[0]['start'] == 14.0

    def test_start_phrase_inside_kept_span_does_not_move_start(self):
        promo = 'and this hour is brought to you by our own live tour'
        segments = [
            {'start': 90.0, 'end': 100.0, 'text': 'Show talk here.', 'words': _words(90.0, 'Show talk here.')},
            {'start': 100.0, 'end': 107.5, 'text': promo, 'words': _words(100.0, promo, 0.6)},
            {'start': 110.0, 'end': 140.0, 'text': 'Shoes for everyone.',
             'words': _words(110.0, 'Shoes for everyone.')},
        ]
        ad = _ad(110.0, 140.0)
        assert refine_ad_boundaries([dict(ad)], segments)[0]['start'] < 107.5
        kept = [{'start': 100.0, 'end': 107.5}]
        assert refine_ad_boundaries([dict(ad)], segments, barriers=kept)[0]['start'] == 110.0


def test_repeat_twins_do_not_merge_across_a_known_marker():
    """_validate_repeat_twins passes every known marker as a barrier to _refine_boundaries."""
    segments = [_seg(0.0, 100.0), _seg(100.0, 130.0), _seg(134.0, 141.0), _seg(150.0, 180.0)]
    twins = [_ad(100.0, 130.0), _ad(150.0, 180.0)]
    known = [_ad(134.0, 141.0)]
    merged = detect._refine_boundaries([dict(a) for a in twins], segments, keep_ads=[])
    assert _spans(merged) == [(100.0, 180.0)]
    kept_apart = detect._refine_boundaries([dict(a) for a in twins], segments, keep_ads=known)
    assert _spans(kept_apart) == [(100.0, 130.0), (150.0, 180.0)]


def _cuts(ads, segments, duration, keep, actions=None):
    actions = actions or {'outro': 'keep', 'intro': 'keep', 'sponsor': 'remove'}
    with patch.object(detect.storage, 'save_combined_ads'):
        to_remove, _ = detect._refine_and_validate(
            'test-show', 'ep1', [dict(a) for a in ads], segments, None, None, duration, 0.80,
            'Test Show', keep_ads=keep, apply_heuristic_rolls=True, segment_actions=actions,
            corrections=([], []), hold_for_review=False)
    return set(_spans(to_remove))


def _body(start, end, step=30.0):
    """Distinct show speech, one segment per step."""
    out, t, i = [], start, 0
    while t < end:
        out.append(_seg(t, min(t + step - 1.0, end), f'Show talk part {i} about topic {i * 7}.'))
        t += step
        i += 1
    return out


@pytest.mark.parametrize('ads, segments, kept, expected', [
    pytest.param([_ad(100.0, 130.0, category='sponsor')],
     [*_body(0.0, 100.0), _seg(100.0, 130.0, 'Shoes for everyone.'), *_body(230.0, 3600.0)],
     [{'start': 170.0, 'end': 180.0}], {(100.0, 130.0)}, id='mid_gap_adjacency_cap'),
    pytest.param([], _body(20.0, 3600.0), [{'start': 8.0, 'end': 12.0}], set(),
                 id='head_gap_lead_piece'),
    pytest.param([],
     [*_body(0.0, 3570.0), _seg(3570.0, 3580.0, 'Visit example.com for shoes.')],
     [{'start': 3588.0, 'end': 3592.0}], set(), id='tail_gap_lead_piece'),
])
def test_kept_span_never_adds_a_cut(ads, segments, kept, expected):
    """A kept span in a gap the detectors held whole adds no cut, not even a piece of the gap."""
    assert _cuts(ads, segments, 3600.0, []) == expected
    assert _cuts(ads, segments, 3600.0, kept) == expected


@pytest.mark.parametrize('kept', [
    pytest.param(None, id='no_kept_span'),
    pytest.param([{'start': 110.0, 'end': 120.0}], id='kept_clips_first_extension'),
    pytest.param([{'start': 122.0, 'end': 130.0}], id='kept_blocks_first_extension'),
])
def test_clipped_vad_extension_still_charges_the_adjacency_cap(kept):
    """Untranscribed audio on both sides of an ad: the first gap (30 s) passes the 60 s cap, so
    the second (45 s) is held. A kept span in the first gap must not free cap for the second."""
    segments = [*_body(0.0, 100.0), _seg(130.0, 160.0, 'Visit example.com for shoes.'),
                *_body(205.0, 3600.0)]
    ads = [_ad(130.0, 160.0, category='sponsor')]
    with patch.object(detect.storage, 'save_combined_ads'):
        to_remove, validated = detect._refine_and_validate(
            'test-show', 'ep1', ads, segments, None, None, 3600.0, 0.80, 'Test Show',
            keep_ads=kept or [], apply_heuristic_rolls=True,
            segment_actions={'outro': 'keep', 'sponsor': 'remove'},
            corrections=([], []), hold_for_review=True)
    cut_end = max(a['end'] for a in to_remove)
    assert cut_end == 160.0
    held = [(a['start'], a['end']) for a in validated if a.get('held_for_review')]
    assert held == [(160.0, 205.0)]


# Show tail: a sponsor thanks, a review ask and a brand spot, with two kept outros between them.
TAIL_SEGMENTS = [
    *_body(0.0, 2794.0),
    _seg(2794.06, 2796.86, 'So that was the market this week.'),
    _seg(2797.36, 2800.10, 'Thanks to everyone who wrote in.'),
    _seg(2800.74, 2803.00, 'Nothing here is investment advice.'),
    _seg(2803.20, 2806.00, 'Do your own research before you buy.'),
    _seg(2807.02, 2811.32, 'All investing happens at your own risk.'),
    _seg(2812.04, 2817.32, 'We also want to thank our sponsor Acme Funds.'),
    _seg(2818.42, 2827.88, 'Acme Funds lets you trade with low fees.'),
    _seg(2828.30, 2831.42, 'Open an account at acmefunds.example.'),
    _seg(2831.90, 2833.54, 'It takes five minutes.'),
    _seg(2834.18, 2835.74, 'No paperwork.'),
    _seg(2836.30, 2841.30, 'Our listeners get a month of free premium.'),
    _seg(2841.32, 2846.06, 'Use code SHOW for the offer.'),
    _seg(2846.72, 2851.60, 'You can reach us by email at the show address.'),
    _seg(2851.82, 2854.24, 'And please leave us a review.'),
    _seg(2854.92, 2857.34, 'Thank you for listening, all of you.'),
    _seg(2857.48, 2858.74, 'See you next week.'),
    _seg(2880.44, 2884.14, 'Wondering what things really cost?'),
    _seg(2885.06, 2888.26, 'Compare prices with Bestprice.'),
    _seg(2889.86, 2891.52, 'Bestprice. Know more.'),
]
TAIL_ADS = [
    _ad(2800.74, 2811.32, category='outro', reason='Closing disclaimer'),
    _ad(2812.04, 2846.06, category='sponsor', sponsor='Acme Funds', reason='Sponsor thanks'),
    _ad(2846.72, 2851.60, category='outro', reason='Closing contact information'),
    _ad(2851.82, 2854.24, category='interaction', reason='Request for reviews'),
    _ad(2854.92, 2858.74, category='outro', reason='Listener thank-you and sign-off'),
    _ad(2880.44, 2891.52, category='sponsor', sponsor='Bestprice', reason='Brand spot'),
]
TAIL_ACTIONS = {'outro': 'keep', 'intro': 'keep', 'sponsor': 'remove',
                'interaction': 'remove', 'self_promo': 'remove'}


@pytest.mark.parametrize('heuristic_rolls', [True, False])
def test_ads_between_kept_outros_stay_separate(heuristic_rolls):
    keep, remove = keep_rules._partition_keep_ads(
        [dict(a) for a in TAIL_ADS], TAIL_ACTIONS, None)
    assert _spans(keep) == [(2800.74, 2811.32), (2846.72, 2851.60), (2854.92, 2858.74)]

    with patch.object(detect.storage, 'save_combined_ads'):
        to_remove, validated = detect._refine_and_validate(
            'test-show', 'ep1', remove, TAIL_SEGMENTS, None, None, 2893.98, 0.80,
            'Test Show', keep_ads=keep, apply_heuristic_rolls=heuristic_rolls,
            segment_actions=TAIL_ACTIONS, corrections=([], []), hold_for_review=False)
    markers = sorted([*validated, *keep], key=lambda a: a['start'])
    carved = keep_rules._stamp_and_carve_cuts(
        'test-show', 'ep1', to_remove, markers, TAIL_ACTIONS, keep)

    # The 2.4 s review ask between the outros is too short to cut on its own.
    tail_end = 2858.74 if heuristic_rolls else 2880.44
    assert [(a['start'], a['end']) for a in carved if a['end'] > 2700] == [
        (2812.04, 2846.06), (tail_end, 2893.98)]
