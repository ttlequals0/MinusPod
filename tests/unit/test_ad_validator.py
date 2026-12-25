"""Unit tests for AdValidator class."""
import json
import logging
import pytest
import sys
import os

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..', 'src'))

from ad_detector.cue_boundary_snap import snap_ad_boundaries_to_cues
from ad_validator import AdValidator, Decision, ValidationResult, user_trimmed_keep_ranges
from audio_analysis.base import AudioAnalysisResult, AudioSegmentSignal
from audio_processor import AudioProcessor
from sponsor_service import SponsorService
from utils.markers import carve_fragment, learning_bounds, mark_distinct_merge, note_merged_members
from utils.text import word_boundary_re
from tests.unit.marker_test_utils import RegistryStub, registry_confirms
from config import (
    HOLD_REASON_MAX_DURATION, HOLD_REASON_NO_CUE, HOLD_REASON_TRANSCRIPT_DIFFERENTIAL,
    HOLD_REASON_UNCORROBORATED_TAIL,
    HOLD_REASON_ESTIMATED_PATTERN,
    HOLD_REASON_CUE_TEMPLATE_UNPROVEN, HOLD_REASON_CUE_LOW_CONFIDENCE,
    AUDIO_CUE_SOURCE_TEMPLATE,
)


def test_newer_confirmation_supersedes_only_reviewed_trim_audio():
    corrections = [
        {'start': 100.5, 'end': 101.2},
        {'start': 100.0, 'end': 160.0,
         'confirmed_span': {'start': 101.7, 'end': 160.0}},
    ]
    assert user_trimmed_keep_ranges(corrections) == [
        {'start': 100.0, 'end': 100.5},
        {'start': 101.2, 'end': 101.7},
    ]
    assert user_trimmed_keep_ranges(corrections[1:]) == [
        {'start': 100.0, 'end': 101.7},
    ]
    extended = [
        {'start': 101.4, 'end': 102.0,
         'confirmed_span': {'start': 100.4, 'end': 102.0}},
        corrections[1],
    ]
    assert user_trimmed_keep_ranges(extended) == [
        {'start': 100.0, 'end': 100.4},
    ]
    later_approved = [
        {'start': 100.0, 'end': 101.7}, corrections[1],
    ]
    result = AdValidator(
        episode_duration=600.0, confirmed_corrections=later_approved,
    ).validate([{
        'start': 100.0, 'end': 101.7, 'confidence': 0.2,
        'reason': 'A newly approved sponsor read',
        '_user_kept_by_trim': True,
    }])
    assert result.ads[0]['validation']['decision'] == Decision.ACCEPT.value


def test_auto_filed_confirm_neither_protects_nor_releases_audio():
    user_trim = {'start': 100.0, 'end': 160.0,
                 'confirmed_span': {'start': 110.0, 'end': 160.0}}
    auto = {'start': 90.0, 'end': 160.0, 'auto_filed': True,
            'confirmed_span': {'start': 105.0, 'end': 160.0}}

    assert user_trimmed_keep_ranges([auto]) == []
    assert user_trimmed_keep_ranges([auto, user_trim]) == [
        {'start': 100.0, 'end': 110.0}]


def test_auto_filed_confirm_holds_what_it_trims_off_a_fresh_detection():
    auto = {'start': 3492.9, 'end': 3680.7, 'auto_filed': True,
            'hold_reason': HOLD_REASON_ESTIMATED_PATTERN, 'correction_type': 'confirm',
            'confirmed_span': {'start': 3544.2, 'end': 3573.2}}
    detected = {'start': 3492.9, 'end': 3680.7, 'confidence': 0.95,
                'reason': 'Acme sponsor read', 'detection_stage': 'claude'}

    ads = AdValidator(episode_duration=4000.0,
                      confirmed_corrections=[auto]).validate([detected]).ads

    held = [(a['start'], a['end']) for a in ads if a.get('held_for_review')]
    assert held == [(3492.9, 3544.2), (3573.2, 3680.7)]
    assert all(a['hold_reason'] == HOLD_REASON_ESTIMATED_PATTERN
               and a['pass2_hold_remainder'] for a in ads if a.get('held_for_review'))
    assert [(a['start'], a['end']) for a in ads
            if a['validation']['decision'] == Decision.ACCEPT.value] == [(3544.2, 3573.2)]


def test_saved_trim_blocks_subsecond_render_merge():
    ranges = user_trimmed_keep_ranges([{
        'start': 100.0, 'end': 160.0,
        'confirmed_span': {'start': 100.0, 'end': 159.7},
    }])
    cuts = AudioProcessor().compute_applied_cuts(
        [{'start': 100.0, 'end': 159.7},
         {'start': 160.0, 'end': 190.0}],
        600.0, cut_barriers=ranges)
    assert [(cut['start'], cut['end']) for cut in cuts] == [
        (100.0, 159.7), (160.0, 190.0),
    ]


def _confirm_scans_for_far_ad(trims):
    corrections = [{'start': lo, 'end': lo + 60.0, 'confirmed_span': {'start': lo + 10.0, 'end': lo + 60.0}}
                   for lo in (100.0, 200.0, 400.0)[:trims]]
    validator = AdValidator(episode_duration=1000.0, confirmed_corrections=corrections)
    scans = []
    real = validator._matching_confirmed
    validator._matching_confirmed = lambda start, end, **kw: (
        scans.append((start, end)) or real(start, end, **kw))
    result = validator.validate([
        {'start': 105.0, 'end': 130.0, 'confidence': 0.95, 'reason': 'Acme sponsor read'},
        {'start': 600.0, 'end': 630.0, 'confidence': 0.95, 'reason': 'Acme sponsor read'}])
    return scans.count((600.0, 630.0)), [(a['start'], a['end']) for a in result.ads]


def test_trim_split_scans_confirms_only_for_ads_the_trim_overlaps():
    one_count, one_ads = _confirm_scans_for_far_ad(1)
    three_count, three_ads = _confirm_scans_for_far_ad(3)
    assert one_count == three_count
    assert one_ads == three_ads


class TestAdValidatorDuration:
    """Tests for ad duration validation."""

    def test_reject_too_short_ads(self, sample_transcript):
        """Ads shorter than MIN_AD_DURATION (7s) should be rejected."""
        validator = AdValidator(episode_duration=300.0, segments=sample_transcript)

        short_ad = {
            'start': 50.0,
            'end': 55.0,  # 5 seconds - below 7s minimum
            'confidence': 0.90,
            'reason': 'Quick sponsor mention'
        }

        result = validator.validate([short_ad])

        assert result.rejected == 1
        assert result.accepted == 0
        assert any('ERROR' in f for f in result.ads[0]['validation']['flags'])

    def test_too_long_ads_are_held_not_dropped(self, sample_transcript):
        """An ad past the ceiling whose only fault is length is held for review; outright rejection
        left no marker at all."""
        validator = AdValidator(episode_duration=600.0, segments=sample_transcript)

        long_ad = {
            'start': 100.0,
            'end': 450.0,  # 350 seconds - above the 300s ceiling
            'confidence': 0.70,
            'reason': 'Extended segment'
        }

        result = validator.validate([long_ad])

        ad = result.ads[0]
        assert ad['validation']['decision'] == Decision.REVIEW.value
        assert ad.get('held_for_review')
        assert any('Very long' in f for f in ad['validation']['flags'])

    def test_accept_long_ad_with_sponsor_confirmed(self, sample_transcript):
        """Long ads with sponsor confirmed in description should use higher limit."""
        # Episode description mentions BetterHelp
        description = '<strong>Sponsors:</strong> <a href="https://betterhelp.com/podcast">BetterHelp</a>'

        validator = AdValidator(
            episode_duration=1200.0,
            segments=sample_transcript,
            episode_description=description
        )

        long_ad = {
            'start': 100.0,
            'end': 500.0,  # 400 seconds - above 300s but below 900s confirmed limit
            'confidence': 0.90,
            'reason': 'BetterHelp sponsor read with extended testimonial'
        }

        result = validator.validate([long_ad])

        # Should not be rejected due to confirmed sponsor
        assert result.rejected == 0


class TestAdValidatorConfidence:
    """Tests for confidence-based validation."""

    def test_accept_high_confidence(self, sample_transcript):
        """Ads with confidence >= 0.85 should be accepted."""
        validator = AdValidator(episode_duration=300.0, segments=sample_transcript)

        high_conf_ad = {
            'start': 30.0,
            'end': 90.0,
            'confidence': 0.95,
            'reason': 'BetterHelp sponsor read'
        }

        result = validator.validate([high_conf_ad])

        assert result.accepted == 1
        assert result.ads[0]['validation']['decision'] == Decision.ACCEPT.value

    def test_review_medium_confidence(self, sample_transcript):
        """Ads with confidence between 0.3 and 0.85 may need review."""
        validator = AdValidator(episode_duration=300.0, segments=[])  # No transcript for verification

        medium_conf_ad = {
            'start': 100.0,
            'end': 150.0,
            'confidence': 0.50,
            'reason': 'Possible promotional content'
        }

        result = validator.validate([medium_conf_ad])

        # Could be review or accept depending on other factors
        assert result.ads[0]['validation']['adjusted_confidence'] <= 0.85

    def test_reject_low_confidence(self, sample_transcript):
        """Ads with confidence < 0.3 should be rejected."""
        validator = AdValidator(episode_duration=300.0, segments=sample_transcript)

        low_conf_ad = {
            'start': 100.0,
            'end': 120.0,
            'confidence': 0.20,
            'reason': 'Maybe an ad'
        }

        result = validator.validate([low_conf_ad])

        assert result.rejected == 1
        assert result.ads[0]['validation']['decision'] == Decision.REJECT.value


class TestAdValidatorDifferentialHold:
    """#541: an uncorroborated cross-fetch differential marker must survive
    validation as a held-for-review marker, not be silently accepted/cut."""

    def test_uncorroborated_differential_held_survives_validation(self):
        from config import HOLD_REASON_DIFFERENTIAL_UNCORROBORATED
        validator = AdValidator(episode_duration=300.0, segments=[])
        ad = {
            'start': 100.0,
            'end': 160.0,
            'confidence': 0.95,
            'reason': 'Audio differs across fetches; no other ad signal -- review',
            'detection_stage': 'dai_differential',
            'held_for_review': True,
            'was_cut': False,
            'hold_reason': HOLD_REASON_DIFFERENTIAL_UNCORROBORATED,
            'differential_uncorroborated': True,
        }
        result = validator.validate([ad])
        out = result.ads[0]
        # The validator pops incoming hold state and re-derives it from the
        # surviving differential_uncorroborated flag, so it lands as REVIEW+held.
        assert out['validation']['decision'] == Decision.REVIEW.value
        assert out['held_for_review'] is True
        assert out['hold_reason'] == HOLD_REASON_DIFFERENTIAL_UNCORROBORATED

    def test_corroborated_differential_not_held(self):
        # A differential cut marker with the flag already cleared (corroborated
        # by an overlapping marker) validates as a normal high-confidence ad.
        validator = AdValidator(episode_duration=300.0, segments=[])
        ad = {
            'start': 100.0,
            'end': 160.0,
            'confidence': 0.95,
            'reason': ('Dynamically inserted: audio differs across fetches '
                       '(corroborated by overlapping ad marker)'),
            'detection_stage': 'dai_differential',
        }
        result = validator.validate([ad])
        assert result.ads[0].get('held_for_review') is not True


class TestAdValidatorMerging:
    """Tests for ad merging behavior."""

    def test_merge_close_ads(self, sample_transcript):
        """Ads within MERGE_GAP_THRESHOLD (5s) should be merged."""
        validator = AdValidator(episode_duration=300.0, segments=sample_transcript)

        close_ads = [
            {'start': 30.0, 'end': 60.0, 'confidence': 0.90, 'reason': 'First ad segment'},
            {'start': 63.0, 'end': 90.0, 'confidence': 0.85, 'reason': 'Second ad segment'}  # 3s gap
        ]

        result = validator.validate(close_ads)

        # Should be merged into one ad
        assert len(result.ads) == 1
        assert result.ads[0]['start'] == 30.0
        assert result.ads[0]['end'] == 90.0
        assert 'Merged' in ' '.join(result.corrections)

    def test_no_merge_for_large_gap(self, sample_transcript):
        """Ads with gaps > MERGE_GAP_THRESHOLD should not be merged."""
        validator = AdValidator(episode_duration=300.0, segments=sample_transcript)

        separate_ads = [
            {'start': 30.0, 'end': 60.0, 'confidence': 0.90, 'reason': 'First ad'},
            {'start': 120.0, 'end': 150.0, 'confidence': 0.85, 'reason': 'Second ad'}  # 60s gap
        ]

        result = validator.validate(separate_ads)

        # Should remain as two separate ads
        assert len(result.ads) == 2


class TestAdValidatorPosition:
    """Tests for position-based confidence adjustments."""

    def test_position_boost_preroll(self):
        """Pre-roll position (first 5%) should get confidence boost."""
        validator = AdValidator(episode_duration=1000.0)

        # Ad at 2% position (pre-roll) with known sponsor name for boost
        preroll_ad = {
            'start': 10.0,
            'end': 70.0,
            'confidence': 0.75,
            'reason': 'BetterHelp promo with discount code'
        }

        result = validator.validate([preroll_ad])

        # Original confidence 0.75 + 0.10 (pre-roll) + 0.10 (sponsor name) = 0.95
        # Should be at least 0.85 after all adjustments
        assert result.ads[0]['validation']['adjusted_confidence'] >= 0.85

    def test_position_boost_postroll(self):
        """Post-roll position (last 5%) should get confidence boost."""
        validator = AdValidator(episode_duration=1000.0)

        # Ad at 96% position (post-roll) with known sponsor name
        postroll_ad = {
            'start': 960.0,
            'end': 1000.0,
            'confidence': 0.75,
            'reason': 'NordVPN end-of-show promo'
        }

        result = validator.validate([postroll_ad])

        # Original confidence 0.75 + 0.05 (post-roll) + 0.10 (sponsor name) = 0.90
        # Should be at least 0.80 after all adjustments
        assert result.ads[0]['validation']['adjusted_confidence'] >= 0.80


class TestAdValidatorBoundaries:
    """Tests for boundary clamping."""

    def test_clamp_negative_start(self, sample_transcript):
        """Negative start times should be clamped to 0."""
        validator = AdValidator(episode_duration=300.0, segments=sample_transcript)

        negative_start_ad = {
            'start': -10.0,
            'end': 60.0,
            'confidence': 0.90,
            'reason': 'Ad with negative start'
        }

        result = validator.validate([negative_start_ad])

        assert result.ads[0]['start'] == 0
        assert 'Clamped negative start' in ' '.join(result.corrections)

    def test_clamp_end_to_duration(self, sample_transcript):
        """End times beyond episode duration should be clamped."""
        validator = AdValidator(episode_duration=300.0, segments=sample_transcript)

        past_end_ad = {
            'start': 250.0,
            'end': 400.0,  # Beyond 300s episode duration
            'confidence': 0.90,
            'reason': 'Ad extending past end'
        }

        result = validator.validate([past_end_ad])

        assert result.ads[0]['end'] == 300.0
        assert 'Clamped end' in ' '.join(result.corrections)

    def test_automatic_snap_cannot_narrow_measured_dai_core(
            self, sample_transcript):
        validator = AdValidator(
            episode_duration=300.0, segments=sample_transcript)
        snapped_ad = {
            'start': 110.0,
            'end': 150.0,
            'confidence': 0.95,
            'reason': 'DAI candidate narrowed by cue snap',
            'detection_stage': 'dai_differential',
            'dai_core_spans': [{'start': 100.0, 'end': 160.0}],
        }

        result = validator.validate([snapped_ad])

        assert result.ads[0]['start'] == 100.0
        assert result.ads[0]['end'] == 160.0
        assert result.ads[0]['dai_core_spans'] == [
            {'start': 100.0, 'end': 160.0},
        ]
        assert 'Restored start' in ' '.join(result.corrections)
        assert 'Restored end' in ' '.join(result.corrections)


class TestAdValidatorResults:
    """Tests for validation result counts and structure."""

    def test_validation_result_counts(self, sample_transcript):
        """Verify accepted/reviewed/rejected counts are accurate."""
        validator = AdValidator(episode_duration=600.0, segments=sample_transcript)

        mixed_ads = [
            {'start': 30.0, 'end': 90.0, 'confidence': 0.95, 'reason': 'High conf ad'},
            {'start': 200.0, 'end': 205.0, 'confidence': 0.90, 'reason': 'Too short'},  # Rejected
            {'start': 300.0, 'end': 360.0, 'confidence': 0.15, 'reason': 'Low conf'}  # Rejected
        ]

        result = validator.validate(mixed_ads)

        total = result.accepted + result.reviewed + result.rejected
        assert total == len(result.ads)
        assert result.rejected >= 2  # At least the short and low-conf ads

    def test_empty_ads_list(self):
        """Empty ads list should return empty result."""
        validator = AdValidator(episode_duration=300.0)

        result = validator.validate([])

        assert result.ads == []
        assert result.accepted == 0
        assert result.reviewed == 0
        assert result.rejected == 0


class TestAdValidatorFalsePositives:
    """Tests for user-marked false positive handling."""

    def test_reject_overlapping_false_positive(self, sample_transcript):
        """Ads overlapping with user-marked false positives should be rejected."""
        false_positives = [
            {'start': 100.0, 'end': 150.0}  # User marked this as NOT an ad
        ]

        validator = AdValidator(
            episode_duration=300.0,
            segments=sample_transcript,
            false_positive_corrections=false_positives
        )

        overlapping_ad = {
            'start': 110.0,
            'end': 140.0,  # Within the false positive range
            'confidence': 0.95,
            'reason': 'High confidence but user says no'
        }

        result = validator.validate([overlapping_ad])

        assert result.rejected == 1
        assert 'false positive' in result.ads[0]['validation']['flags'][0].lower()

    def test_false_positive_match_survives_dai_core_restoration(
            self, sample_transcript):
        validator = AdValidator(
            episode_duration=300.0,
            segments=sample_transcript,
            false_positive_corrections=[{'start': 120.0, 'end': 140.0}],
        )
        narrowed_ad = {
            'start': 120.0,
            'end': 140.0,
            'confidence': 0.95,
            'reason': 'Automatically narrowed DAI candidate',
            'detection_stage': 'dai_differential',
            'dai_core_spans': [{'start': 100.0, 'end': 160.0}],
        }

        result = validator.validate([narrowed_ad])

        assert result.rejected == 1
        assert result.ads[0]['start'] == 100.0
        assert result.ads[0]['end'] == 160.0
        assert '_matches_false_positive_correction' not in result.ads[0]

    def test_false_positive_does_not_merge_with_nearby_real_ad(
            self, sample_transcript):
        validator = AdValidator(
            episode_duration=300.0,
            segments=sample_transcript,
            false_positive_corrections=[{'start': 120.0, 'end': 140.0}],
        )
        ads = [
            {
                'start': 120.0,
                'end': 140.0,
                'confidence': 0.95,
                'reason': 'Rejected detection',
            },
            {
                'start': 142.0,
                'end': 170.0,
                'confidence': 0.95,
                'reason': 'Nearby real sponsor ad',
            },
        ]

        result = validator.validate(ads)

        assert len(result.ads) == 2
        assert result.ads[0]['validation']['decision'] == Decision.REJECT.value
        assert result.ads[1]['validation']['decision'] == Decision.ACCEPT.value

    def test_dedup_keeps_fragment_that_does_not_restore_into_false_positive(
            self, sample_transcript):
        validator = AdValidator(
            episode_duration=300.0,
            segments=sample_transcript,
            false_positive_corrections=[{'start': 100.0, 'end': 180.0}],
            confirmed_corrections=[{
                'start': 190.0,
                'end': 200.0,
                'confirmed_span': {'start': 190.0, 'end': 200.0},
            }],
        )
        fragments = [
            {
                'start': 190.0,
                'end': 200.0,
                'confidence': 0.95,
                'reason': 'DAI fragment expanded into user-kept content',
                'dai_core_spans': [{'start': 100.0, 'end': 200.0}],
            },
            {
                'start': 190.0,
                'end': 200.0,
                'confidence': 0.95,
                'reason': 'DAI fragment within approved bounds',
            },
        ]

        result = validator.validate(fragments)

        assert len(result.ads) == 2
        assert result.accepted == 1
        assert result.rejected == 1
        assert result.ads[1]['start'] == 190.0
        assert result.ads[1]['end'] == 200.0


class TestAdValidatorReasonQuality:
    """Tests for reason quality checks."""

    def test_reject_not_an_ad_reason(self, sample_transcript):
        """Ads with reason indicating 'not an ad' should be rejected."""
        validator = AdValidator(episode_duration=300.0, segments=sample_transcript)

        not_ad = {
            'start': 100.0,
            'end': 150.0,
            'confidence': 0.80,
            'reason': 'This is not an advertisement, just regular show content'
        }

        result = validator.validate([not_ad])

        assert result.rejected == 1

    def test_penalize_vague_reason(self, sample_transcript):
        """Ads with vague reasons should have confidence penalized."""
        validator = AdValidator(episode_duration=300.0, segments=[])

        vague_ad = {
            'start': 100.0,
            'end': 150.0,
            'confidence': 0.70,
            'reason': 'advertisement'  # Very vague
        }

        result = validator.validate([vague_ad])

        # Confidence should be reduced from original
        assert result.ads[0]['validation']['adjusted_confidence'] < 0.70


class TestNotAdPatternsRegex:
    """Tests for NOT_AD_PATTERNS regex accuracy."""

    def test_transition_from_show_content_not_matched(self):
        """Regression: 'transition from show content' must NOT trigger rejection."""
        validator = AdValidator(episode_duration=600.0, segments=[])

        ad = {
            'start': 100.0,
            'end': 200.0,
            'confidence': 0.99,
            'reason': 'ZipRecruiter sponsor read - transition from show content to ad'
        }

        result = validator.validate([ad])

        assert result.rejected == 0, (
            "Reason containing 'transition from show content' should not be rejected"
        )

    def test_return_to_show_content_not_matched(self):
        """'return to show content' must NOT trigger rejection."""
        validator = AdValidator(episode_duration=600.0, segments=[])

        ad = {
            'start': 100.0,
            'end': 200.0,
            'confidence': 0.95,
            'reason': 'Ad segment before return to show content'
        }

        result = validator.validate([ad])

        assert result.rejected == 0, (
            "Reason containing 'return to show content' should not be rejected"
        )

    def test_is_show_content_still_matched(self):
        """'is show content' must still trigger rejection."""
        validator = AdValidator(episode_duration=600.0, segments=[])

        ad = {
            'start': 100.0,
            'end': 200.0,
            'confidence': 0.80,
            'reason': 'This segment is show content, not a sponsor'
        }

        result = validator.validate([ad])

        assert result.rejected == 1

    def test_appears_to_be_regular_content_still_matched(self):
        """'appears to be regular content' must still trigger rejection."""
        validator = AdValidator(episode_duration=600.0, segments=[])

        ad = {
            'start': 100.0,
            'end': 200.0,
            'confidence': 0.80,
            'reason': 'This appears to be regular content'
        }

        result = validator.validate([ad])

        assert result.rejected == 1

    def test_word_ending_in_no_not_matched(self):
        """Regression: 'Casino ad' must NOT read as 'no ad'."""
        validator = AdValidator(episode_duration=600.0, segments=[])

        for reason in ('Hard Rock Bet Casino ad followed by an audiobook promo',
                       'Mid-roll break including Hard Rock Bet Casino advertisement',
                       'Hard Rock Bet Casino sponsorship and audiobook promo'):
            ad = {
                'start': 100.0,
                'end': 200.0,
                'confidence': 0.99,
                'reason': reason,
            }

            result = validator.validate([ad])

            assert result.rejected == 0, f"{reason!r} should not be rejected"
            assert not any('not an ad' in f for f in result.ads[0]['validation']['flags'])

    def test_no_ad_still_matched(self):
        """'no ad' / 'no sponsor' as whole words must still trigger rejection."""
        validator = AdValidator(episode_duration=600.0, segments=[])

        for reason in ('There is no ad in this window',
                       'No sponsor read here, just the host'):
            ad = {
                'start': 100.0,
                'end': 200.0,
                'confidence': 0.80,
                'reason': reason,
            }

            result = validator.validate([ad])

            assert result.rejected == 1, f"{reason!r} should be rejected"

    def test_not_an_ad_still_matched(self):
        """'not an ad' must still trigger rejection."""
        validator = AdValidator(episode_duration=600.0, segments=[])

        ad = {
            'start': 100.0,
            'end': 200.0,
            'confidence': 0.80,
            'reason': 'This is not an advertisement'
        }

        result = validator.validate([ad])

        assert result.rejected == 1

    def test_false_positive_still_matched(self):
        """'false positive' must still trigger rejection."""
        validator = AdValidator(episode_duration=600.0, segments=[])

        ad = {
            'start': 100.0,
            'end': 200.0,
            'confidence': 0.80,
            'reason': 'Likely a false positive detection'
        }

        result = validator.validate([ad])

        assert result.rejected == 1


class TestConfirmedCorrections:
    """Tests for user-confirmed correction handling."""

    def test_confirmed_correction_force_accept(self):
        """Low-confidence ad overlapping confirmed correction gets ACCEPT at 1.0."""
        confirmed = [
            {'start': 100.0, 'end': 200.0}
        ]

        validator = AdValidator(
            episode_duration=600.0,
            segments=[],
            confirmed_corrections=confirmed
        )

        ad = {
            'start': 110.0,
            'end': 190.0,
            'confidence': 0.40,
            'reason': 'Low confidence sponsor mention'
        }

        result = validator.validate([ad])

        assert result.accepted == 1
        assert result.ads[0]['validation']['decision'] == Decision.ACCEPT.value
        assert result.ads[0]['validation']['adjusted_confidence'] == 1.0
        assert result.ads[0]['validation']['user_confirmed'] is True

    def test_confirmed_span_survives_small_redetection_drift_and_splice_veto(self):
        validator = AdValidator(
            episode_duration=12000.0,
            segments=[],
            confirmed_corrections=[{'start': 100.4, 'end': 290.4}],
            splice_veto_enabled=True,
            veto_min_cut_seconds=60.0,
        )
        ad = {
            'start': 100.38,
            'end': 290.36,
            'confidence': 0.97,
            'reason': 'Confirmed sponsor segment',
            'detection_stage': 'claude',
        }

        result = validator.validate([ad], audio_analysis={
            'splice_evidence': {'calibration': {'status': 'calibrated'}, 'events': []},
        })

        assert result.accepted == 1
        assert result.ads[0]['validation']['user_confirmed'] is True
        assert result.ads[0]['start'] == 100.4
        assert result.ads[0]['end'] == 290.36
        assert result.ads[0]['validation']['confirmed_span'] == {
            'start': 100.4, 'end': 290.36}
        assert not result.ads[0].get('held_for_review')

    def test_plain_confirm_clamps_boundary_drift_beyond_rounding(self):
        validator = AdValidator(
            episode_duration=12000.0,
            segments=[],
            confirmed_corrections=[{'start': 100.4, 'end': 290.4}],
            splice_veto_enabled=True,
            veto_min_cut_seconds=60.0,
        )
        ad = {
            'start': 100.34,
            'end': 290.4,
            'confidence': 0.97,
            'reason': 'Confirmed sponsor segment',
            'detection_stage': 'claude',
        }

        result = validator.validate([ad], audio_analysis={
            'splice_evidence': {'calibration': {'status': 'calibrated'}, 'events': []},
        })

        assert result.ads[0]['validation']['decision'] == Decision.ACCEPT.value
        assert result.ads[0]['validation']['user_confirmed'] is True
        assert (result.ads[0]['start'], result.ads[0]['end']) == (100.4, 290.4)

    def test_plain_confirm_does_not_authorize_restored_dai_edges(self):
        validator = AdValidator(
            episode_duration=300.0,
            segments=[],
            confirmed_corrections=[{'start': 120.0, 'end': 140.0}],
        )
        narrowed_ad = {
            'start': 120.0,
            'end': 140.0,
            'confidence': 0.4,
            'reason': 'Automatically narrowed DAI candidate',
            'detection_stage': 'dai_differential',
            'dai_core_spans': [{'start': 100.0, 'end': 160.0}],
        }

        result = validator.validate([narrowed_ad])

        assert (result.ads[0]['start'], result.ads[0]['end']) == (120.0, 140.0)
        assert result.ads[0]['dai_core_spans'] == [
            {'start': 120.0, 'end': 140.0}]
        assert result.ads[0]['validation']['user_confirmed'] is True
        assert '_pre_dai_restore_confirmed_correction' not in result.ads[0]

    def test_trimmed_confirm_remains_authoritative_after_dai_core_restoration(self):
        validator = AdValidator(
            episode_duration=300.0,
            segments=[],
            confirmed_corrections=[{
                'start': 120.0,
                'end': 140.0,
                'confirmed_span': {'start': 120.0, 'end': 140.0},
            }],
        )
        narrowed_ad = {
            'start': 120.0,
            'end': 140.0,
            'confidence': 0.4,
            'reason': 'Automatically narrowed DAI candidate',
            'detection_stage': 'dai_differential',
            'dai_core_spans': [{'start': 100.0, 'end': 160.0}],
        }

        result = validator.validate([narrowed_ad])

        assert result.accepted == 1
        assert result.ads[0]['start'] == 120.0
        assert result.ads[0]['end'] == 140.0
        assert result.ads[0]['dai_core_spans'] == [
            {'start': 120.0, 'end': 140.0}]
        assert result.ads[0]['validation']['user_confirmed'] is True

    def test_plain_confirm_blocks_unrelated_tail_extension(self):
        validator = AdValidator(
            episode_duration=200.0,
            segments=[],
            confirmed_corrections=[{'start': 160.0, 'end': 170.0}],
        )
        ad = {
            'start': 160.0,
            'end': 170.0,
            'confidence': 0.4,
            'reason': 'Low-confidence tail candidate',
        }

        result = validator.validate([ad])

        assert result.accepted == 1
        assert result.ads[0]['end'] == 170.0
        assert result.ads[0]['validation']['user_confirmed'] is True

    def test_trimmed_confirm_survives_trailing_extension(self):
        validator = AdValidator(
            episode_duration=200.0,
            segments=[],
            confirmed_corrections=[{
                'start': 160.0,
                'end': 170.0,
                'confirmed_span': {'start': 160.0, 'end': 170.0},
            }],
        )
        ad = {
            'start': 160.0,
            'end': 170.0,
            'confidence': 0.4,
            'reason': 'Human-trimmed tail ad',
        }

        out = validator.validate([ad]).ads[0]

        assert out['start'] == 160.0
        assert out['end'] == 170.0
        assert out['validation']['user_confirmed'] is True

    def test_auto_filed_span_keeps_trailing_extension_to_episode_end(self):
        validator = AdValidator(
            episode_duration=3654.27,
            segments=[{'start': 10.0, 'end': 12.0, 'text': 'Welcome to the show.'}],
            confirmed_corrections=[{
                'start': 3599.6,
                'end': 3650.92,
                'confirmed_span': {'start': 3599.6, 'end': 3650.92},
                'correction_type': 'confirm',
                'auto_filed': True,
                'hold_reason': 'dai_core',
            }],
        )
        ad = {
            'start': 3599.6,
            'end': 3650.92,
            'confidence': 0.9,
            'reason': 'Post-roll ad',
        }

        out = validator.validate([ad]).ads[0]

        assert (out['start'], out['end']) == (3599.6, 3654.27)
        assert out['validation']['decision'] == Decision.ACCEPT.value
        assert out['validation']['confirmed_span'] == {
            'start': 3599.6, 'end': 3654.27}
        assert 'INFO: Clamped to user-approved span' not in (
            out['validation']['flags'])
        assert not any(key.startswith('_trailing') for key in out)

    # A merged tail marker spanning a pass-2 release and an operator confirm.
    MERGED_TAIL_CONFIRMS = [
        {'start': 3587.62, 'end': 3653.7,
         'confirmed_span': {'start': 3599.6, 'end': 3650.92},
         'correction_type': 'confirm', 'auto_filed': True,
         'hold_reason': 'dai_core'},
        {'start': 3587.62, 'end': 3599.6, 'correction_type': 'confirm'},
    ]

    def _validate_merged_tail(self, confirms):
        validator = AdValidator(
            episode_duration=3654.27, segments=[{'start': 10.0, 'end': 12.0, 'text': 'Welcome to the show.'}],
            confirmed_corrections=confirms,
            false_positive_corrections=[{'start': 3555.94, 'end': 3564.85}])
        ad = {'start': 3564.0, 'end': 3653.7, 'confidence': 0.95,
              'reason': 'DAI ad', 'category': 'sponsor'}
        return validator.validate([ad]).ads

    def test_auto_filed_end_does_not_pin_a_merged_tail_before_episode_end(self):
        ads = self._validate_merged_tail(self.MERGED_TAIL_CONFIRMS)

        last = max(ads, key=lambda a: a['end'])
        assert (last['start'], last['end']) == (3599.6, 3654.27)
        assert last['validation']['decision'] == Decision.ACCEPT.value
        assert last['validation']['confirmed_span'] == {
            'start': 3599.6, 'end': 3654.27}
        assert [(a['start'], a['end']) for a in ads if a is not last] == [
            (3564.0, 3587.62), (3587.62, 3599.6)]

    def test_auto_filed_end_far_inside_the_tail_stays_held_not_cut(self):
        # Pass 2 trimmed 24 s off the detection: that remainder is held, never absorbed by the extension.
        validator = AdValidator(
            episode_duration=3654.27, segments=[{'start': 10.0, 'end': 12.0, 'text': 'Welcome to the show.'}],
            confirmed_corrections=[{
                'start': 3599.6, 'end': 3653.7,
                'confirmed_span': {'start': 3599.6, 'end': 3630.0},
                'correction_type': 'confirm', 'auto_filed': True, 'hold_reason': 'dai_core'}])
        ad = {'start': 3599.6, 'end': 3653.7, 'confidence': 0.95, 'reason': 'DAI ad', 'category': 'sponsor'}

        ads = validator.validate([ad]).ads

        assert [(a['start'], a['end'], bool(a.get('held_for_review'))) for a in ads] == [
            (3599.6, 3630.0, False), (3630.0, 3653.7, True)]

    def test_operator_end_still_pins_a_merged_tail(self):
        confirms = [dict(self.MERGED_TAIL_CONFIRMS[0], auto_filed=False),
                    self.MERGED_TAIL_CONFIRMS[1]]

        ads = self._validate_merged_tail(confirms)

        assert max(a['end'] for a in ads) == 3650.92

    def test_trailing_extension_takes_the_marker_that_ends_last(self):
        validator = AdValidator(episode_duration=3654.27, segments=[{'start': 10.0, 'end': 12.0, 'text': 'Welcome to the show.'}])
        tail = {'start': 3564.0, 'end': 3653.7}
        held = {'start': 3587.62, 'end': 3599.6, 'held_for_review': True}

        validator._extend_trailing_ad([tail, held], ValidationResult(ads=[]))

        assert tail['end'] == 3654.27
        assert held['end'] == 3599.6

    @staticmethod
    def _extend(segments, end=3650.92):
        validator = AdValidator(episode_duration=3654.27, segments=segments)
        tail = {'start': 3599.6, 'end': end}
        validator._extend_trailing_ad([tail], ValidationResult(ads=[]))
        return tail['end']

    def test_trailing_extension_needs_a_transcript(self):
        assert self._extend([]) == 3650.92

    def test_trailing_extension_stops_at_speech_after_the_ad(self):
        closing = {'start': 3651.5, 'end': 3653.9, 'text': 'Thanks for listening.',
                   'words': [{'start': 3651.5, 'end': 3652.4}, {'start': 3652.5, 'end': 3653.9}]}

        assert self._extend([closing]) == 3650.92

    def test_trailing_extension_ignores_the_ads_own_last_word(self):
        ad_end = {'start': 3646.38, 'end': 3651.22, 'text': 'Read more at the shop.',
                  'words': [{'start': 3646.4, 'end': 3650.0}, {'start': 3650.1, 'end': 3651.2}]}

        assert self._extend([ad_end]) == 3654.27

    def test_trailing_extension_ignores_word_timing_slop(self):
        late = {'start': 3651.0, 'end': 3651.3, 'text': 'shop.',
                'words': [{'start': 3651.1, 'end': 3651.3}]}

        assert self._extend([late]) == 3654.27

    def test_trailing_extension_stops_at_an_untimed_segment_after_the_ad(self):
        closing = {'start': 3652.0, 'end': 3654.0, 'text': 'Bye now.'}

        assert self._extend([closing]) == 3650.92

    def test_expanded_boundary_adjustment_survives_trailing_extension(self):
        validator = AdValidator(
            episode_duration=200.0,
            segments=[],
            confirmed_corrections=[{
                'start': 160.0,
                'end': 170.0,
                'confirmed_span': {'start': 140.0, 'end': 180.0},
            }],
        )
        ad = {
            'start': 140.0,
            'end': 180.0,
            'confidence': 0.4,
            'reason': 'Human-expanded tail ad',
        }

        out = validator.validate([ad]).ads[0]

        assert out['start'] == 140.0
        assert out['end'] == 180.0
        assert out['validation']['user_confirmed'] is True

    def test_expanded_boundary_adjustment_claims_only_one_split_marker(self):
        validator = AdValidator(
            episode_duration=300.0,
            segments=[],
            confirmed_corrections=[{
                'start': 160.0,
                'end': 170.0,
                'confirmed_span': {'start': 140.0, 'end': 180.0},
            }],
        )

        result = validator.validate([
            {'start': 140.0, 'end': 160.0, 'confidence': 0.95,
             'reason': 'First half', 'category': 'sponsor'},
            {'start': 160.0, 'end': 180.0, 'confidence': 0.95,
             'reason': 'Second half', 'category': 'promotion'},
        ], actions_map={'sponsor': 'remove', 'promotion': 'beep'})

        accepted = [ad for ad in result.ads
                    if ad['validation']['decision'] == Decision.ACCEPT.value]
        rejected = [ad for ad in result.ads
                    if ad['validation']['decision'] == Decision.REJECT.value]
        assert [(ad['start'], ad['end']) for ad in accepted] == [(140.0, 180.0)]
        assert len(rejected) == 1
        assert 'INFO: Duplicate of user-confirmed span' in (
            rejected[0]['validation']['flags'])

    def test_dai_core_restoration_clears_tail_expansion_provenance(self):
        validator = AdValidator(episode_duration=300.0, segments=[])
        ad = {
            'start': 100.0,
            'end': 150.0,
            'confidence': 0.95,
            'reason': 'DAI candidate narrowed by a snap',
            'dai_core_spans': [{'start': 100.0, 'end': 160.0}],
            'end_extended_by_content': True,
            'tail_splice_snap': {'original_end': 145.0, 'event_time': 150.0},
        }

        out = validator.validate([ad]).ads[0]

        assert out['end'] == 160.0
        assert 'end_extended_by_content' not in out
        assert 'tail_splice_snap' not in out

    def test_trimmed_confirm_clamps_wider_redetection(self):
        """A trimmed approval (confirmed_span) clamps a re-detected wider span
        so the trimmed-out content is never cut by a later reprocess."""
        confirmed = [
            {'start': 100.0, 'end': 200.0,
             'confirmed_span': {'start': 130.0, 'end': 200.0}}
        ]

        validator = AdValidator(
            episode_duration=600.0,
            segments=[],
            confirmed_corrections=confirmed
        )

        # Reprocess re-detects the full span including the show outro.
        ad = {'start': 100.0, 'end': 200.0, 'confidence': 0.95, 'reason': 'ad'}

        result = validator.validate([ad])

        assert result.accepted == 1
        out = result.ads[0]
        assert out['start'] == 130.0
        assert out['end'] == 200.0
        assert 'INFO: Clamped to user-approved span' in out['validation']['flags']

    def test_confirmed_span_restores_narrower_redetection(self):
        confirmed = [{
            'start': 100.0,
            'end': 200.0,
            'confirmed_span': {'start': 120.0, 'end': 180.0},
        }]
        validator = AdValidator(
            episode_duration=600.0,
            segments=[],
            confirmed_corrections=confirmed,
        )
        ad = {
            'start': 120.0,
            'end': 170.0,
            'confidence': 0.4,
            'reason': 'Narrower DAI re-detection',
            'detection_stage': 'dai_differential',
            'dai_core_spans': [{'start': 120.0, 'end': 170.0}],
        }

        out = validator.validate([ad]).ads[0]

        assert out['start'] == 120.0
        assert out['end'] == 180.0
        assert out['dai_core_spans'] == [{'start': 120.0, 'end': 170.0}]
        assert out['validation']['user_confirmed'] is True
        assert out['validation']['confirmed_span'] == {
            'start': 120.0, 'end': 180.0}
        assert 'INFO: Clamped to user-approved span' in (
            out['validation']['flags'])

    def test_confirmed_span_deduplicates_fragmented_redetection(self):
        validator = AdValidator(
            episode_duration=600.0,
            segments=[],
            confirmed_corrections=[{
                'start': 100.0,
                'end': 200.0,
                'confirmed_span': {'start': 120.0, 'end': 180.0},
            }],
        )

        result = validator.validate([
            {
                'start': 120.0,
                'end': 150.0,
                'confidence': 0.4,
                'reason': 'First DAI fragment',
                'detection_stage': 'dai_differential',
            },
            {
                'start': 150.0,
                'end': 180.0,
                'confidence': 0.4,
                'reason': 'Second DAI fragment',
                'detection_stage': 'dai_differential',
            },
        ])

        # The first fragment claims the approved span; the second stays in
        # the output as an audit-trail rejection rather than vanishing.
        assert result.accepted == 1
        assert result.rejected == 1
        assert len(result.ads) == 2
        accepted = next(
            ad for ad in result.ads
            if ad['validation']['decision'] == Decision.ACCEPT.value)
        assert accepted['start'] == 120.0
        assert accepted['end'] == 180.0
        rejected = next(
            ad for ad in result.ads
            if ad['validation']['decision'] == Decision.REJECT.value)
        assert 'INFO: Duplicate of user-confirmed span' in (
            rejected['validation']['flags'])

    def test_confirmed_span_dedup_ignores_kept_content_fragment(self):
        validator = AdValidator(
            episode_duration=600.0,
            segments=[],
            confirmed_corrections=[{
                'start': 100.0,
                'end': 180.0,
                'confirmed_span': {'start': 120.0, 'end': 180.0},
            }],
        )

        result = validator.validate([
            {
                'start': 100.0,
                'end': 118.0,
                'confidence': 0.4,
                'reason': 'Fragment in user-kept content',
                'detection_stage': 'dai_differential',
            },
            {
                'start': 120.0,
                'end': 150.0,
                'confidence': 0.4,
                'reason': 'Fragment in approved ad',
                'detection_stage': 'dai_differential',
            },
        ])

        assert len(result.ads) == 2
        assert result.ads[0]['start'] == 100.0
        assert result.ads[0]['end'] == 118.0
        assert 'user_confirmed' not in result.ads[0]['validation']
        assert result.ads[1]['start'] == 120.0
        assert result.ads[1]['end'] == 180.0
        assert result.ads[1]['validation']['user_confirmed'] is True

    def test_confirmed_span_dedup_ignores_false_positive_fragment(self):
        validator = AdValidator(
            episode_duration=600.0,
            segments=[],
            false_positive_corrections=[{'start': 115.0, 'end': 125.0}],
            confirmed_corrections=[{
                'start': 100.0,
                'end': 180.0,
                'confirmed_span': {'start': 120.0, 'end': 180.0},
            }],
        )

        result = validator.validate([
            {
                'start': 115.0,
                'end': 125.0,
                'confidence': 0.4,
                'reason': 'False-positive fragment',
                'detection_stage': 'dai_differential',
            },
            {
                'start': 125.0,
                'end': 180.0,
                'confidence': 0.4,
                'reason': 'Approved ad fragment',
                'detection_stage': 'dai_differential',
            },
        ])

        assert result.rejected == 1
        assert result.accepted == 1
        approved_ad = next(
            ad for ad in result.ads
            if ad['validation']['decision'] == Decision.ACCEPT.value)
        assert approved_ad['start'] == 120.0
        assert approved_ad['end'] == 180.0

    def test_newer_exact_correction_wins_over_older_trimmed_confirm(self):
        validator = AdValidator(
            episode_duration=600.0,
            segments=[],
            confirmed_corrections=[
                {
                    'start': 120.0,
                    'end': 180.0,
                    'confirmed_span': {'start': 125.0, 'end': 175.0},
                },
                {
                    'start': 100.0,
                    'end': 200.0,
                    'confirmed_span': {'start': 120.0, 'end': 180.0},
                },
            ],
        )

        out = validator.validate([
            {'start': 125.0, 'end': 175.0, 'confidence': 0.4, 'reason': 'ad'}
        ]).ads[0]

        assert out['start'] == 125.0
        assert out['end'] == 175.0
        assert out['validation']['user_confirmed'] is True

    def test_confirmed_span_metadata_is_clamped_to_episode_duration(self):
        validator = AdValidator(
            episode_duration=175.0,
            segments=[],
            confirmed_corrections=[{
                'start': 100.0,
                'end': 200.0,
                'confirmed_span': {'start': 120.0, 'end': 180.0},
            }],
        )
        ad = {
            'start': 100.0,
            'end': 175.0,
            'confidence': 0.95,
            'reason': 'Re-detected ad from a shorter fetch',
        }

        out = validator.validate([ad]).ads[0]

        assert out['start'] == 120.0
        assert out['end'] == 175.0
        assert out['validation']['confirmed_span'] == {
            'start': 120.0, 'end': 175.0}

    def test_trimmed_confirm_clips_dai_core_to_user_approved_span(self):
        confirmed = [
            {'start': 100.0, 'end': 160.0,
             'confirmed_span': {'start': 120.0, 'end': 140.0}}
        ]
        validator = AdValidator(
            episode_duration=600.0,
            segments=[],
            confirmed_corrections=confirmed,
        )
        ad = {
            'start': 100.0,
            'end': 160.0,
            'confidence': 0.95,
            'reason': 'Dynamically inserted ad',
            'detection_stage': 'dai_differential',
            'dai_core_spans': [{'start': 100.0, 'end': 160.0}],
            'end_extended_by_content': True,
            'tail_splice_snap': {'original_end': 150.0, 'event_time': 160.0},
        }

        out = validator.validate([ad]).ads[0]

        assert out['start'] == 120.0
        assert out['end'] == 140.0
        assert out['dai_core_spans'] == [{'start': 120.0, 'end': 140.0}]
        assert 'end_extended_by_content' not in out
        assert 'tail_splice_snap' not in out

    def test_plain_confirm_clamps_outside_audio(self):
        confirmed = [{'start': 100.0, 'end': 200.0}]

        validator = AdValidator(
            episode_duration=600.0,
            segments=[],
            confirmed_corrections=confirmed
        )

        ad = {'start': 98.0, 'end': 202.0, 'confidence': 0.95, 'reason': 'ad'}
        result = validator.validate([ad])

        assert result.accepted == 1
        assert result.ads[0]['start'] == 100.0
        assert result.ads[0]['end'] == 200.0
        assert result.ads[0]['validation']['confirmed_span'] == {
            'start': 100.0, 'end': 200.0}

    def test_plain_confirm_preserves_unapproved_low_confidence_audio(self):
        validator = AdValidator(
            episode_duration=600.0,
            segments=[],
            confirmed_corrections=[{'start': 100.0, 'end': 130.0}],
        )
        ad = {
            'start': 100.0,
            'end': 160.0,
            'confidence': 0.4,
            'reason': 'Wider low-confidence re-detection',
        }

        result = validator.validate([ad])

        assert [(a['start'], a['end']) for a in result.ads] == [
            (100.0, 130.0), (130.0, 160.0)]
        assert result.ads[0]['validation']['user_confirmed'] is True
        assert result.ads[1]['validation']['decision'] != Decision.ACCEPT.value
        assert not result.ads[1]['validation'].get('user_confirmed')

    def test_no_intersection_with_confirmed_span_is_not_auto_accepted(self):
        """A re-detection entirely inside user-kept content must not be
        auto-accepted at confidence 1.0; it falls through to normal validation."""
        confirmed = [
            {'start': 100.0, 'end': 200.0,
             'confirmed_span': {'start': 130.0, 'end': 200.0}}
        ]
        validator = AdValidator(
            episode_duration=600.0, segments=[],
            confirmed_corrections=confirmed
        )
        # Lies wholly in the trimmed-out (kept) zone 100-130.
        ad = {'start': 100.0, 'end': 128.0, 'confidence': 0.95, 'reason': 'ad'}
        result = validator.validate([ad])
        out = result.ads[0]
        # Judged on its own merits, not blessed by the correction.
        assert 'INFO: User confirmed as ad' not in out['validation']['flags']
        assert 'INFO: Clamped to user-approved span' not in out['validation']['flags']
        assert out['start'] == 100.0 and out['end'] == 128.0  # bounds untouched

    def test_trimmed_confirm_clamps_extension_beyond_reviewed_bounds(self):
        """Known ad audio is still cut when a new detection grows around it."""
        confirmed = [
            {'start': 100.0, 'end': 200.0,
             'confirmed_span': {'start': 130.0, 'end': 200.0}}
        ]
        validator = AdValidator(
            episode_duration=600.0, segments=[],
            confirmed_corrections=confirmed
        )
        # Merged with an adjacent new ad reaching 240s.
        ad = {
            'start': 100.0,
            'end': 240.0,
            'confidence': 0.95,
            'reason': 'ad',
            'merged_distinct_ads': True,
        }
        result = validator.validate([ad])
        out = result.ads[0]
        assert out['start'] == 130.0
        assert out['end'] == 200.0
        assert out['validation']['decision'] == Decision.ACCEPT.value
        assert out['validation']['user_confirmed'] is True
        assert 'INFO: User confirmed as ad' in out['validation']['flags']

    def test_df_wider_redetection_keeps_english_and_cuts_approved_ad(self):
        validator = AdValidator(
            episode_duration=5485.17,
            segments=[],
            confirmed_corrections=[{
                'start': 1361.654,
                'end': 1409.104,
                'confirmed_span': {'start': 1361.5, 'end': 1408.93},
            }],
        )
        ad = {
            'start': 1355.9,
            'end': 1408.93,
            'confidence': 0.95,
            'reason': 'Wider DAI re-detection after English show speech',
            'detection_stage': 'dai_differential',
            'dai_core_spans': [{'start': 1361.5, 'end': 1406.4}],
        }

        out = validator.validate([ad]).ads[0]

        assert out['start'] == 1361.5
        assert out['end'] == 1408.93
        assert out['validation']['decision'] == Decision.ACCEPT.value
        assert out['validation']['user_confirmed'] is True
        assert out['validation']['confirmed_span'] == {
            'start': 1361.5, 'end': 1408.93}

    def test_partial_confirm_does_not_authorize_adjacent_merged_ad(self):
        validator = AdValidator(
            episode_duration=600.0,
            segments=[],
            confirmed_corrections=[{'start': 100.0, 'end': 130.0}],
        )
        ads = [
            {'start': 100.0, 'end': 130.0, 'confidence': 0.95,
             'reason': 'Confirmed sponsor ad'},
            {'start': 132.0, 'end': 160.0, 'confidence': 0.95,
             'reason': 'New adjacent candidate'},
        ]

        approved, adjacent = validator.validate(ads).ads

        assert (approved['start'], approved['end']) == (100.0, 130.0)
        assert approved['validation']['user_confirmed'] is True
        assert (adjacent['start'], adjacent['end']) == (132.0, 160.0)
        assert adjacent['validation']['decision'] == Decision.ACCEPT.value
        assert not adjacent['validation'].get('user_confirmed')

    def test_partial_confirm_validates_wider_unmerged_detection_separately(self):
        validator = AdValidator(
            episode_duration=600.0,
            segments=[],
            confirmed_corrections=[{'start': 100.0, 'end': 130.0}],
        )
        ad = {
            'start': 100.0,
            'end': 160.0,
            'confidence': 0.95,
            'reason': 'Wider re-detection without merge metadata',
        }

        approved, outside = validator.validate([ad]).ads

        assert (approved['start'], approved['end']) == (100.0, 130.0)
        assert approved['validation']['user_confirmed'] is True
        assert (outside['start'], outside['end']) == (130.0, 160.0)
        assert not outside['validation'].get('user_confirmed')
        assert outside['_skip_pattern_learning'] is True

    def test_newer_trimmed_confirm_preferred_over_older_plain(self):
        """The newest correction is authoritative for the same range."""
        confirmed = [
            {'start': 100.0, 'end': 200.0,
             'confirmed_span': {'start': 130.0, 'end': 200.0}},
            {'start': 100.0, 'end': 200.0},
        ]
        validator = AdValidator(
            episode_duration=600.0, segments=[],
            confirmed_corrections=confirmed
        )
        ad = {'start': 100.0, 'end': 200.0, 'confidence': 0.95, 'reason': 'ad'}
        result = validator.validate([ad])
        out = result.ads[0]
        assert out['start'] == 130.0
        assert 'INFO: Clamped to user-approved span' in out['validation']['flags']

    def test_false_positive_wins_over_confirmed(self):
        """Segment with both corrections gets REJECT (false_positive priority)."""
        false_positives = [
            {'start': 100.0, 'end': 200.0}
        ]
        confirmed = [
            {'start': 100.0, 'end': 200.0}
        ]

        validator = AdValidator(
            episode_duration=600.0,
            segments=[],
            false_positive_corrections=false_positives,
            confirmed_corrections=confirmed
        )

        ad = {
            'start': 110.0,
            'end': 190.0,
            'confidence': 0.95,
            'reason': 'High confidence ad'
        }

        result = validator.validate([ad])

        assert result.rejected == 1
        assert result.ads[0]['validation']['decision'] == Decision.REJECT.value

    def test_no_confirmed_corrections_normal_flow(self):
        """Without confirmed corrections, normal validation applies."""
        validator = AdValidator(
            episode_duration=600.0,
            segments=[],
            confirmed_corrections=[]
        )

        ad = {
            'start': 100.0,
            'end': 200.0,
            'confidence': 0.40,
            'reason': 'Low confidence mention'
        }

        result = validator.validate([ad])

        # Low confidence with no boosts should not be accepted
        assert result.ads[0]['validation']['decision'] != Decision.ACCEPT.value


class TestAdValidatorVadGapVerification:
    """vad_gap-specific transcript verification: a vad_gap marker with no corroborating sponsor or
    ad-signal pattern in range must not be auto-cut (regression: such markers were ACCEPTed at 0.80)."""

    def test_vad_gap_with_no_signals_drops_below_cut_threshold(self):
        segments = [
            {'start': 2080.0, 'end': 2098.0,
             'text': 'And so Apple has been making moves recently.'},
        ]
        validator = AdValidator(episode_duration=8000.0, segments=segments)
        marker = {
            'start': 2081.8,
            'end': 2097.6,
            'confidence': 0.75,
            'reason': 'VAD gap with signoff and resume context',
            'detection_stage': 'vad_gap',
        }
        result = validator.validate([marker])
        assert result.ads[0]['validation']['decision'] != Decision.ACCEPT.value
        assert result.ads[0]['validation']['adjusted_confidence'] < 0.80

    def test_vad_gap_with_sponsor_in_range_keeps_confidence(self):
        # Sponsor branch returns early, so the vad_gap clamp never runs.
        segments = [
            {'start': 2080.0, 'end': 2098.0,
             'text': 'BetterHelp helps you find a therapist online.'},
        ]
        validator = AdValidator(episode_duration=8000.0, segments=segments)
        marker = {
            'start': 2081.8,
            'end': 2097.6,
            'confidence': 0.75,
            'reason': 'VAD gap with signoff and resume context',
            'detection_stage': 'vad_gap',
        }
        result = validator.validate([marker])
        assert result.ads[0]['validation']['adjusted_confidence'] >= 0.80

    def test_non_vad_gap_no_signals_not_penalized(self):
        # Claude-stage marker: vad_gap clamp must not apply.
        segments = [
            {'start': 100.0, 'end': 150.0,
             'text': 'Just regular conversation about the topic at hand.'},
        ]
        validator = AdValidator(episode_duration=8000.0, segments=segments)
        marker = {
            'start': 100.0,
            'end': 150.0,
            'confidence': 0.85,
            'reason': 'Identified by Claude as a paid read',
            'detection_stage': 'claude',
        }
        result = validator.validate([marker])
        # If the clamp fired it would drop to 0.79; without it the marker
        # stays at or above 0.85 (modulo position adjustments).
        assert result.ads[0]['validation']['adjusted_confidence'] > 0.79

    def test_large_adjacency_only_gap_is_held(self):
        from config import HOLD_REASON_LARGE_VAD_GAP

        validator = AdValidator(episode_duration=8000.0, segments=[])
        marker = {
            'start': 2000.0,
            'end': 2400.0,
            'confidence': 0.95,
            'reason': 'Large VAD gap adjacent to detected ad',
            'detection_stage': 'vad_gap',
            'vad_gap_requires_review': True,
        }

        ad = validator.validate([marker]).ads[0]

        assert ad['validation']['decision'] == Decision.REVIEW.value
        assert ad['held_for_review'] is True
        assert ad['hold_reason'] == HOLD_REASON_LARGE_VAD_GAP

    def test_large_gap_hold_does_not_merge_into_adjacent_ad(self):
        from config import HOLD_REASON_LARGE_VAD_GAP

        validator = AdValidator(episode_duration=500.0, segments=[])
        adjacent_ad = {
            'start': 40.0,
            'end': 50.0,
            'confidence': 0.95,
            'reason': 'Sponsor read',
            'detection_stage': 'claude',
        }
        gap = {
            'start': 50.0,
            'end': 170.0,
            'confidence': 0.75,
            'reason': 'VAD gap exceeds adjacency-only extension limit',
            'detection_stage': 'vad_gap',
            'vad_gap_requires_review': True,
            'held_for_review': True,
            'was_cut': False,
            'hold_reason': HOLD_REASON_LARGE_VAD_GAP,
        }

        result = validator.validate([adjacent_ad, gap])

        assert len(result.ads) == 2
        held = result.ads[1]
        assert held['start'] == 50.0
        assert held['end'] == 170.0
        assert held['held_for_review'] is True
        assert held['hold_reason'] == HOLD_REASON_LARGE_VAD_GAP

    def test_held_tail_gap_does_not_extend_into_transcript(self):
        from config import HOLD_REASON_LARGE_VAD_GAP

        validator = AdValidator(
            episode_duration=1000.0,
            segments=[{'start': 990.0, 'end': 1000.0,
                       'text': 'Thanks for listening to the show.'}],
        )
        marker = {
            'start': 870.0,
            'end': 990.0,
            'confidence': 0.75,
            'reason': 'Large VAD gap at episode tail',
            'detection_stage': 'vad_gap',
            'vad_gap_requires_review': True,
            'held_for_review': True,
            'was_cut': False,
            'hold_reason': HOLD_REASON_LARGE_VAD_GAP,
        }

        ad = validator.validate([marker]).ads[0]

        assert ad['end'] == 990.0
        assert ad['held_for_review'] is True
        assert ad['hold_reason'] == HOLD_REASON_LARGE_VAD_GAP


class TestPositionalPriorBoost:
    """Tests for learned positional prior boosts (issue #360)."""

    def _prior(self, zones):
        from positional_prior import LearnedZone, PositionalPrior
        return PositionalPrior(
            episodes_considered=10, median_duration=1000.0,
            zones=[LearnedZone(center=c, low=lo, high=hi, support=8, boost=b)
                   for c, lo, hi, b in zones])

    def test_in_zone_ad_gains_zone_boost(self):
        prior = self._prior([(0.30, 0.25, 0.35, 0.075)])
        validator = AdValidator(episode_duration=1000.0, segments=[],
                                positional_prior=prior)
        assert validator._apply_position_boost(0.80, 0.30) == pytest.approx(0.875)

    def test_boost_capped_at_one(self):
        prior = self._prior([(0.30, 0.25, 0.35, 0.075)])
        validator = AdValidator(episode_duration=1000.0, segments=[],
                                positional_prior=prior)
        assert validator._apply_position_boost(0.97, 0.30) == pytest.approx(1.0)

    def test_overlapping_zones_use_max_boost(self):
        prior = self._prior([(0.30, 0.25, 0.35, 0.05),
                             (0.40, 0.34, 0.46, 0.10)])
        validator = AdValidator(episode_duration=1000.0, segments=[],
                                positional_prior=prior)
        # 0.345 sits in both zones; the stronger boost wins.
        assert validator._apply_position_boost(0.80, 0.345) == pytest.approx(0.90)

    def test_no_boost_outside_learned_zones_even_in_global_preroll(self):
        prior = self._prior([(0.30, 0.25, 0.35, 0.075)])
        validator = AdValidator(episode_duration=1000.0, segments=[],
                                positional_prior=prior)
        # 0.01 sits in the global PRE_ROLL zone; learned prior replaces it.
        assert validator._apply_position_boost(0.80, 0.01) == pytest.approx(0.80)

    def test_none_prior_keeps_global_zone_behavior(self):
        validator = AdValidator(episode_duration=1000.0, segments=[])
        assert validator._apply_position_boost(0.80, 0.01) == pytest.approx(0.90)
        assert validator._apply_position_boost(0.80, 0.50) == pytest.approx(0.85)
        assert validator._apply_position_boost(0.80, 0.97) == pytest.approx(0.85)
        assert validator._apply_position_boost(0.80, 0.10) == pytest.approx(0.80)


class TestMaxAdDurationHold:
    """Per-feed max duration override hold rules (Phase C)."""

    def _ad(self, start, end, confidence=0.95, reason='BetterHelp sponsor read'):
        return {'start': start, 'end': end, 'confidence': confidence, 'reason': reason}

    def test_high_conf_over_cap_is_held(self):
        # conf 0.95, 300s ad, 240s override -> HELD (HIGH_CONFIDENCE_OVERRIDE ACCEPT suppressed)
        validator = AdValidator(episode_duration=3600.0, segments=[],
                                max_ad_duration_override=240.0)
        result = validator.validate([self._ad(100.0, 400.0, confidence=0.95)])
        ad = result.ads[0]
        assert ad.get('held_for_review') is True
        assert ad.get('hold_reason') == HOLD_REASON_MAX_DURATION
        assert ad['validation']['decision'] == Decision.REVIEW.value

    def test_very_long_high_conf_over_cap_is_held(self):
        # 700s ad at conf 0.95 (today: override-ACCEPT via HIGH_CONFIDENCE_OVERRIDE) + 240s cap -> HELD
        validator = AdValidator(episode_duration=3600.0, segments=[],
                                max_ad_duration_override=240.0)
        result = validator.validate([self._ad(100.0, 800.0, confidence=0.95)])
        ad = result.ads[0]
        assert ad.get('held_for_review') is True
        assert ad.get('hold_reason') == HOLD_REASON_MAX_DURATION
        assert ad['validation']['decision'] == Decision.REVIEW.value

    def test_duration_only_reject_over_cap_is_held(self):
        # 350s ad, conf 0.70 (>= REJECT_CONFIDENCE 0.30), no other errors -> HELD
        validator = AdValidator(episode_duration=3600.0, segments=[],
                                max_ad_duration_override=240.0)
        result = validator.validate([self._ad(100.0, 450.0, confidence=0.70,
                                              reason='sponsor read')])
        ad = result.ads[0]
        assert ad.get('held_for_review') is True
        assert ad.get('hold_reason') == HOLD_REASON_MAX_DURATION
        assert ad['validation']['decision'] == Decision.REVIEW.value

    def test_low_conf_over_cap_stays_reject(self):
        # conf 0.25 < REJECT_CONFIDENCE 0.30 -> REJECT, not held
        validator = AdValidator(episode_duration=3600.0, segments=[],
                                max_ad_duration_override=240.0)
        result = validator.validate([self._ad(100.0, 400.0, confidence=0.25)])
        ad = result.ads[0]
        assert not ad.get('held_for_review')
        assert ad['validation']['decision'] == Decision.REJECT.value

    def test_override_none_still_holds_a_long_ad(self):
        # No per-feed override: the global ceiling holds it just the same.
        validator = AdValidator(episode_duration=3600.0, segments=[])
        result = validator.validate([self._ad(100.0, 450.0, confidence=0.70,
                                              reason='sponsor read')])
        ad = result.ads[0]
        assert ad.get('held_for_review')
        assert ad['validation']['decision'] == Decision.REVIEW.value

    def test_confirm_corrected_over_cap_is_accepted(self):
        # Confirmed correction early-returns ACCEPT before hold rules run
        confirmed = [{'start': 100.0, 'end': 400.0}]
        validator = AdValidator(episode_duration=3600.0, segments=[],
                                confirmed_corrections=confirmed,
                                max_ad_duration_override=240.0)
        result = validator.validate([self._ad(100.0, 400.0, confidence=0.95)])
        ad = result.ads[0]
        assert not ad.get('held_for_review')
        assert ad['validation']['decision'] == Decision.ACCEPT.value

    def test_fp_corrected_over_cap_is_rejected_not_held(self):
        # FP correction early-returns REJECT before hold rules run
        fp = [{'start': 100.0, 'end': 400.0}]
        validator = AdValidator(episode_duration=3600.0, segments=[],
                                false_positive_corrections=fp,
                                max_ad_duration_override=240.0)
        result = validator.validate([self._ad(100.0, 400.0, confidence=0.95)])
        ad = result.ads[0]
        assert not ad.get('held_for_review')
        assert ad['validation']['decision'] == Decision.REJECT.value

    def test_stale_held_flags_popped_on_fp_path(self):
        # Stale held_for_review must be cleared even when FP short-circuits
        fp = [{'start': 100.0, 'end': 400.0}]
        validator = AdValidator(episode_duration=3600.0, segments=[],
                                false_positive_corrections=fp,
                                max_ad_duration_override=240.0)
        stale_ad = self._ad(100.0, 400.0)
        stale_ad['held_for_review'] = True
        stale_ad['hold_reason'] = HOLD_REASON_MAX_DURATION
        result = validator.validate([stale_ad])
        ad = result.ads[0]
        assert not ad.get('held_for_review')
        assert 'hold_reason' not in ad

    def test_stale_held_flags_popped_on_confirm_path(self):
        confirmed = [{'start': 100.0, 'end': 400.0}]
        validator = AdValidator(episode_duration=3600.0, segments=[],
                                confirmed_corrections=confirmed,
                                max_ad_duration_override=240.0)
        stale_ad = self._ad(100.0, 400.0)
        stale_ad['held_for_review'] = True
        stale_ad['hold_reason'] = HOLD_REASON_MAX_DURATION
        result = validator.validate([stale_ad])
        ad = result.ads[0]
        assert not ad.get('held_for_review')
        assert 'hold_reason' not in ad


class TestCueGatedApproval:
    """Per-feed cue-gated approval hold rules (Phase C)."""

    def _ad(self, start=100.0, end=160.0, confidence=0.95, reason='BetterHelp read', **kwargs):
        base = {'start': start, 'end': end, 'confidence': confidence, 'reason': reason}
        base.update(kwargs)
        return base

    def test_gate_on_no_evidence_is_held(self):
        # cue_gate_enabled + would-be ACCEPT + no cue evidence -> HELD
        validator = AdValidator(episode_duration=3600.0, segments=[],
                                cue_gate_enabled=True)
        result = validator.validate([self._ad()])
        ad = result.ads[0]
        assert ad.get('held_for_review') is True
        assert ad.get('hold_reason') == HOLD_REASON_NO_CUE
        assert ad['validation']['decision'] == Decision.REVIEW.value

    def test_gate_on_cue_snap_present_is_accepted(self):
        validator = AdValidator(episode_duration=3600.0, segments=[],
                                cue_gate_enabled=True)
        result = validator.validate([self._ad(cue_snap={'start': 98.0, 'end': 162.0})])
        ad = result.ads[0]
        assert not ad.get('held_for_review')
        assert ad['validation']['decision'] == Decision.ACCEPT.value

    def test_gate_on_detection_stage_cue_pair_is_accepted(self):
        validator = AdValidator(episode_duration=3600.0, segments=[],
                                cue_gate_enabled=True)
        result = validator.validate([self._ad(detection_stage='cue_pair')])
        ad = result.ads[0]
        assert not ad.get('held_for_review')
        assert ad['validation']['decision'] == Decision.ACCEPT.value

    def test_gate_on_manual_stage_is_accepted(self):
        # 'manual' is exempt from cue gating (human decision)
        validator = AdValidator(episode_duration=3600.0, segments=[],
                                cue_gate_enabled=True)
        result = validator.validate([self._ad(detection_stage='manual')])
        ad = result.ads[0]
        assert not ad.get('held_for_review')
        assert ad['validation']['decision'] == Decision.ACCEPT.value

    def test_gate_off_no_evidence_not_held(self):
        # Gate disabled -> no hold regardless of cue evidence
        validator = AdValidator(episode_duration=3600.0, segments=[],
                                cue_gate_enabled=False)
        result = validator.validate([self._ad()])
        ad = result.ads[0]
        assert not ad.get('held_for_review')
        assert ad['validation']['decision'] == Decision.ACCEPT.value

    def test_gate_on_below_threshold_is_plain_review_not_held(self):
        # Below min_cut_confidence -> REVIEW but NOT held (held == "would have been cut")
        validator = AdValidator(episode_duration=3600.0, segments=[],
                                cue_gate_enabled=True, min_cut_confidence=0.80)
        # confidence 0.50 -> no position boost without sponsor -> stays REVIEW
        ad_input = {'start': 500.0, 'end': 560.0, 'confidence': 0.50,
                    'reason': 'possible sponsor mention'}
        result = validator.validate([ad_input])
        ad = result.ads[0]
        assert not ad.get('held_for_review'), (
            "Below-threshold REVIEW should not be marked held"
        )
        assert ad['validation']['decision'] == Decision.REVIEW.value

    def test_rounding_boundary_no_cue_is_held_not_accepted(self):
        # Unrounded 0.7996 rounds to 0.800 == slider 0.80. The rounded value must not slip past the cue
        # gate as a plain ACCEPT: decision rounds too, so the gate sees ACCEPT and holds. Position 0.10
        # and a neutral reason avoid position/reason boosts.
        validator = AdValidator(episode_duration=3600.0, segments=[],
                                cue_gate_enabled=True, min_cut_confidence=0.80)
        result = validator.validate([self._ad(start=360.0, end=420.0,
                                              confidence=0.7996, reason='promotional read')])
        ad = result.ads[0]
        assert ad.get('held_for_review') is True, (
            "Rounded-up no-cue ad must be held, not silently accepted"
        )
        assert ad.get('hold_reason') == HOLD_REASON_NO_CUE
        assert ad['validation']['decision'] == Decision.REVIEW.value

    def test_rounding_boundary_cue_backed_is_accepted(self):
        # Same boundary but cue-backed -> allowed to ACCEPT via the fall-through.
        validator = AdValidator(episode_duration=3600.0, segments=[],
                                cue_gate_enabled=True, min_cut_confidence=0.80)
        result = validator.validate([self._ad(start=360.0, end=420.0,
                                              confidence=0.7996, reason='promotional read',
                                              cue_snap={'start': 358.0, 'end': 422.0})])
        ad = result.ads[0]
        assert not ad.get('held_for_review')
        assert ad['validation']['decision'] == Decision.ACCEPT.value


class TestMeasuredSplitFragmentDuration:
    """A measured split fragment is not judged by its own length."""

    def _ad(self, start, end, **kwargs):
        base = {'start': start, 'end': end, 'confidence': 0.95, 'category': 'sponsor',
                'detection_stage': 'claude', 'reason': 'Acme sponsor read'}
        base.update(kwargs)
        return base

    def _flags(self, ad):
        return AdValidator(episode_duration=3600.0, segments=[]).validate([ad]).ads[0]['validation']['flags']

    def test_fragment_gets_info_flag_not_error(self):
        flags = self._flags(self._ad(2260.23, 2266.46, _measured_split_fragment=True))
        assert any(f.startswith('INFO: Very short') and 'split detection' in f for f in flags)
        assert not any(f.startswith('ERROR:') and 'Very short' in f for f in flags)

    def test_fragment_is_not_rejected_for_duration(self):
        ad = AdValidator(episode_duration=3600.0, segments=[]).validate(
            [self._ad(2260.23, 2266.46, _measured_split_fragment=True)]).ads[0]
        assert ad['validation']['decision'] != Decision.REJECT.value

    def test_unflagged_short_marker_still_errors(self):
        flags = self._flags(self._ad(2260.23, 2266.46))
        assert any(f.startswith('ERROR: Very short') for f in flags)

    def test_flagged_sliver_still_errors(self):
        flags = self._flags(self._ad(2260.0, 2260.5, _measured_split_fragment=True))
        assert any(f.startswith('ERROR: Very short') for f in flags)


class TestCueMatchMarkers:
    """cue_match markers (#874): short by nature, cue-backed, rule 6 applies."""

    def _ad(self, start=100.0, end=104.0, **kwargs):
        base = {'start': start, 'end': end, 'confidence': 0.9,
                'reason': 'audio_cue_match', 'detection_stage': 'cue_match',
                'category': 'intro', 'cue_match': {'template_id': 7}}
        base.update(kwargs)
        return base

    def test_short_cue_match_has_no_very_short_error(self):
        ad = AdValidator(episode_duration=3600.0, segments=[]).validate([self._ad()]).ads[0]
        assert not any('Very short' in f for f in ad['validation']['flags'])

    def test_sliver_cue_match_still_errors(self):
        ad = AdValidator(episode_duration=3600.0, segments=[]).validate(
            [self._ad(end=100.1)]).ads[0]
        assert any('Very short' in f for f in ad['validation']['flags'])

    def test_cue_gate_accepts_cue_match(self):
        validator = AdValidator(episode_duration=3600.0, segments=[], cue_gate_enabled=True)
        assert not validator.validate([self._ad()]).ads[0].get('held_for_review')

    def test_hold_new_holds_unproven_cue_match_template(self):
        validator = AdValidator(episode_duration=3600.0, segments=[],
                                cue_only_safety='hold_new', cue_unproven_template_ids={7})
        ad = validator.validate([self._ad()]).ads[0]
        assert ad.get('held_for_review') is True
        assert ad.get('hold_reason') == HOLD_REASON_CUE_TEMPLATE_UNPROVEN

    def test_hold_new_passes_proven_cue_match_template(self):
        validator = AdValidator(episode_duration=3600.0, segments=[],
                                cue_only_safety='hold_new', cue_unproven_template_ids={8})
        assert not validator.validate([self._ad()]).ads[0].get('held_for_review')


class TestCueOnlySafetyHold:
    """Rule 6: cue-only run safety holds (hold_new / auto_cut)."""

    def _ad(self, confidence=0.87, t1=7, t2=8, start=100.0, end=160.0, **kwargs):
        base = {'start': start, 'end': end, 'confidence': confidence,
                'reason': 'audio_cue_pair', 'detection_stage': 'cue_pair',
                'cue_pair': {'start': {'template_id': t1}, 'end': {'template_id': t2}}}
        base.update(kwargs)
        return base

    def test_hold_new_holds_unproven_template(self):
        validator = AdValidator(episode_duration=3600.0, segments=[],
                                cue_only_safety='hold_new',
                                cue_unproven_template_ids={7})
        result = validator.validate([self._ad()])
        ad = result.ads[0]
        assert ad.get('held_for_review') is True
        assert ad.get('hold_reason') == HOLD_REASON_CUE_TEMPLATE_UNPROVEN

    def test_hold_new_passes_proven_templates(self):
        validator = AdValidator(episode_duration=3600.0, segments=[],
                                cue_only_safety='hold_new',
                                cue_unproven_template_ids=set())
        result = validator.validate([self._ad()])
        assert not result.ads[0].get('held_for_review')

    def test_auto_cut_holds_below_raised_floor(self):
        # start=360.0 -> position 0.10 sits in the no-boost gap between the
        # PRE_ROLL and MID_ROLL zones, so adjusted confidence == input.
        validator = AdValidator(episode_duration=3600.0, segments=[],
                                cue_only_safety='auto_cut',
                                cue_unproven_template_ids={7})
        held = validator.validate([self._ad(confidence=0.87, start=360.0, end=420.0)])
        assert held.ads[0]['hold_reason'] == HOLD_REASON_CUE_LOW_CONFIDENCE
        ok = validator.validate([self._ad(confidence=0.92, start=360.0, end=420.0)])
        assert not ok.ads[0].get('held_for_review')

    def test_no_safety_mode_means_no_rule6(self):
        validator = AdValidator(episode_duration=3600.0, segments=[])
        result = validator.validate([self._ad(confidence=0.87, start=360.0, end=420.0)])
        assert not result.ads[0].get('held_for_review')


class TestAudioCorroborationSource:
    """Layer 1 audio corroboration seam (docs/specs/2026-07-08-ad-splice-detection.md#11-vad_gap-clamp-bypass-with-audio-corroboration).
    audio_analysis is AudioAnalysisResult.to_dict(): {'signals': [{'start', 'end', 'signal_type',
    'confidence', 'duration', 'details'}, ...], 'loudness_baseline', 'analysis_time_seconds', 'errors'}"""

    def _validator(self, analysis):
        validator = AdValidator(episode_duration=10600.0, segments=[])
        validator._audio_analysis = analysis
        return validator

    def _transition_pair(self, start, end, avg_delta_db=15.0):
        return {
            'start': start, 'end': end,
            'signal_type': 'dai_transition_pair',
            'confidence': 0.95, 'duration': end - start,
            'details': {'avg_delta_db': avg_delta_db, 'start_direction': 'down',
                        'start_delta_db': avg_delta_db, 'end_delta_db': avg_delta_db,
                        'start_from_lufs': -16.0, 'start_to_lufs': -31.0,
                        'end_from_lufs': -31.0, 'end_to_lufs': -16.0},
        }

    def _volume_anomaly(self, start, end, deviation_db=-15.0):
        return {
            'start': start, 'end': end,
            'signal_type': 'volume_decrease',
            'confidence': 0.9, 'duration': end - start,
            'details': {'deviation_db': deviation_db, 'baseline_lufs': -16.0,
                        'direction': 'decrease'},
        }

    def test_validate_stores_audio_analysis_kwarg(self):
        validator = AdValidator(episode_duration=10600.0, segments=[])
        analysis = {'signals': [], 'loudness_baseline': -16.0}
        validator.validate([], audio_analysis=analysis)
        assert validator._audio_analysis is analysis

    def test_transition_pair_near_marker_start(self):
        ad = {'start': 10557.6, 'end': 10600.0}
        analysis = {'signals': [self._transition_pair(10557.4, 10599.6)]}
        assert self._validator(analysis)._audio_corroboration_source(ad) == 'transition_pair'

    def test_transition_pair_near_marker_end_only(self):
        # Pair end within 5s of the ad end; pair start far from both edges.
        ad = {'start': 500.0, 'end': 560.0}
        analysis = {'signals': [self._transition_pair(400.0, 557.0)]}
        assert self._validator(analysis)._audio_corroboration_source(ad) == 'transition_pair'

    def test_volume_anomaly_at_boundary(self):
        ad = {'start': 10557.6, 'end': 10600.0}
        analysis = {'signals': [self._volume_anomaly(10558.0, 10599.0)]}
        assert self._validator(analysis)._audio_corroboration_source(ad) == 'volume_anomaly'

    def test_volume_anomaly_below_12db_ignored(self):
        ad = {'start': 10557.6, 'end': 10600.0}
        analysis = {'signals': [self._volume_anomaly(10558.0, 10599.0, deviation_db=-8.0)]}
        assert self._validator(analysis)._audio_corroboration_source(ad) is None

    def test_signal_outside_window_ignored(self):
        ad = {'start': 10557.6, 'end': 10600.0}
        analysis = {'signals': [self._transition_pair(10500.0, 10550.0)]}
        assert self._validator(analysis)._audio_corroboration_source(ad) is None

    def test_no_analysis_returns_none(self):
        ad = {'start': 10557.6, 'end': 10600.0}
        validator = AdValidator(episode_duration=10600.0, segments=[])
        assert validator._audio_corroboration_source(ad) is None

    def test_transition_pair_outranks_volume_anomaly(self):
        ad = {'start': 10557.6, 'end': 10600.0}
        analysis = {'signals': [self._volume_anomaly(10558.0, 10599.0),
                                self._transition_pair(10557.4, 10599.6)]}
        assert self._validator(analysis)._audio_corroboration_source(ad) == 'transition_pair'


class TestVadGapClampBypass:
    """Regression: a DAI post-roll played ~15 dB quieter and Whisper VAD dropped it, so the vad_gap marker
    covering it (0.75 + 0.05 POST_ROLL boost = 0.80) was clamped to 0.79. A stored 15 dB transition pair
    at the boundary must bypass the clamp."""

    SEGMENTS = [
        {'start': 10520.0, 'end': 10545.0,
         'text': 'So that is our show for this week everybody.'},
        {'start': 10545.0, 'end': 10557.6,
         'text': 'Thanks for being here and we will see you next time on the show.'},
    ]

    def _marker(self):
        # Untranscribed 42.4s tail; start at 99.6% position (POST_ROLL).
        return {
            'start': 10557.6,
            'end': 10600.0,
            'confidence': 0.75,
            'reason': 'VAD gap at episode tail (42.4s untranscribed)',
            'detection_stage': 'vad_gap',
            'sponsor': None,
        }

    def _tail_transition_analysis(self):
        # Stored 15 dB transition pair bounding the tail (down into the quiet
        # DAI fill at 10557.4s, back up at 10599.6s).
        return {
            'signals': [{
                'start': 10557.4, 'end': 10599.6,
                'signal_type': 'dai_transition_pair',
                'confidence': 0.95, 'duration': 42.2,
                'details': {'avg_delta_db': 15.0, 'start_direction': 'down',
                            'start_delta_db': 15.2, 'end_delta_db': 14.8,
                            'start_from_lufs': -16.0, 'start_to_lufs': -31.2,
                            'end_from_lufs': -31.0, 'end_to_lufs': -16.2},
            }],
            'loudness_baseline': -16.0,
            'analysis_time_seconds': 4.2,
            'errors': [],
        }

    def test_corroborated_tail_marker_is_accepted(self):
        validator = AdValidator(episode_duration=10600.0, segments=self.SEGMENTS)
        result = validator.validate([self._marker()],
                                    audio_analysis=self._tail_transition_analysis())
        ad = result.ads[0]
        assert ad['validation']['decision'] == Decision.ACCEPT.value
        assert ad['validation']['adjusted_confidence'] == pytest.approx(0.80)
        assert ad['corroborated_by'] == 'transition_pair'

    def test_uncorroborated_tail_marker_clamped_to_review(self):
        validator = AdValidator(episode_duration=10600.0, segments=self.SEGMENTS)
        result = validator.validate([self._marker()])
        ad = result.ads[0]
        assert ad['validation']['decision'] == Decision.REVIEW.value
        assert ad['validation']['adjusted_confidence'] == pytest.approx(0.79)
        assert 'corroborated_by' not in ad

    def test_distant_analysis_signal_does_not_bypass_clamp(self):
        analysis = self._tail_transition_analysis()
        analysis['signals'][0]['start'] = 5000.0
        analysis['signals'][0]['end'] = 5060.0
        validator = AdValidator(episode_duration=10600.0, segments=self.SEGMENTS)
        result = validator.validate([self._marker()], audio_analysis=analysis)
        ad = result.ads[0]
        assert ad['validation']['decision'] == Decision.REVIEW.value
        assert ad['validation']['adjusted_confidence'] == pytest.approx(0.79)
        assert 'corroborated_by' not in ad

    def test_empty_text_vad_gap_skips_clamp_and_corroboration(self):
        # Empty-text vad_gap markers skip the clamp block entirely. That is
        # deliberate: uncorroborated tail markers are held via a direct
        # _audio_corroboration_source check, not via corroborated_by.
        segments = [
            {'start': 100.0, 'end': 130.0,
             'text': 'Welcome to the show everybody.'},
        ]
        validator = AdValidator(episode_duration=10600.0, segments=segments)
        result = validator.validate([self._marker()],
                                    audio_analysis=self._tail_transition_analysis())
        ad = result.ads[0]
        assert ad['validation']['adjusted_confidence'] == pytest.approx(0.80)
        assert 'corroborated_by' not in ad

    def test_stale_corroborated_by_popped_when_evidence_absent(self):
        marker = self._marker()
        marker['corroborated_by'] = 'transition_pair'
        validator = AdValidator(episode_duration=10600.0, segments=self.SEGMENTS)
        result = validator.validate([marker])
        assert 'corroborated_by' not in result.ads[0]


class TestUncorroboratedTailHold:
    """docs/specs/2026-07-08-ad-splice-detection.md#13-review-queue-visibility-for-uncorroborated-tail-markers:
    a vad_gap marker at the episode tail (end within 5s of EOF) that stays REVIEW and uncorroborated is
    held, so it reaches the pending-review UI instead of shipping silently."""

    SEGMENTS = [
        {'start': 10520.0, 'end': 10545.0,
         'text': 'So that is our show for this week everybody.'},
        {'start': 10545.0, 'end': 10557.6,
         'text': 'Thanks for being here and we will see you next time on the show.'},
    ]

    def _marker(self, confidence=0.75):
        return {
            'start': 10557.6,
            'end': 10600.0,
            'confidence': confidence,
            'reason': 'VAD gap at episode tail (42.4s untranscribed)',
            'detection_stage': 'vad_gap',
            'sponsor': None,
        }

    def _tail_transition_analysis(self):
        return {
            'signals': [{
                'start': 10557.4, 'end': 10599.6,
                'signal_type': 'dai_transition_pair',
                'confidence': 0.95, 'duration': 42.2,
                'details': {'avg_delta_db': 15.0, 'start_direction': 'down',
                            'start_delta_db': 15.2, 'end_delta_db': 14.8,
                            'start_from_lufs': -16.0, 'start_to_lufs': -31.2,
                            'end_from_lufs': -31.0, 'end_to_lufs': -16.2},
            }],
            'loudness_baseline': -16.0,
            'analysis_time_seconds': 4.2,
            'errors': [],
        }

    def test_uncorroborated_tail_review_is_held(self):
        validator = AdValidator(episode_duration=10600.0, segments=self.SEGMENTS)
        result = validator.validate([self._marker()])
        ad = result.ads[0]
        assert ad['validation']['decision'] == Decision.REVIEW.value
        assert ad.get('held_for_review') is True
        assert ad.get('hold_reason') == HOLD_REASON_UNCORROBORATED_TAIL

    def test_corroborated_tail_marker_not_held(self):
        validator = AdValidator(episode_duration=10600.0, segments=self.SEGMENTS)
        result = validator.validate([self._marker()],
                                    audio_analysis=self._tail_transition_analysis())
        ad = result.ads[0]
        assert ad['validation']['decision'] == Decision.ACCEPT.value
        assert not ad.get('held_for_review')

    def test_corroborated_below_threshold_review_not_held(self):
        # Corroboration bypasses the clamp but 0.60 + 0.05 = 0.65 < 0.80:
        # stays REVIEW yet is corroborated, so per docs/specs/2026-07-08-ad-splice-detection.md#13-review-queue-visibility-for-uncorroborated-tail-markers it is NOT held.
        validator = AdValidator(episode_duration=10600.0, segments=self.SEGMENTS)
        result = validator.validate([self._marker(confidence=0.60)],
                                    audio_analysis=self._tail_transition_analysis())
        ad = result.ads[0]
        assert ad['validation']['decision'] == Decision.REVIEW.value
        assert ad['corroborated_by'] == 'transition_pair'
        assert not ad.get('held_for_review')

    def test_mid_episode_vad_gap_review_not_held(self):
        segments = [
            {'start': 2080.0, 'end': 2098.0,
             'text': 'And so Apple has been making moves recently.'},
        ]
        validator = AdValidator(episode_duration=8000.0, segments=segments)
        marker = {
            'start': 2081.8, 'end': 2097.6, 'confidence': 0.75,
            'reason': 'VAD gap with signoff and resume context',
            'detection_stage': 'vad_gap',
        }
        result = validator.validate([marker])
        ad = result.ads[0]
        assert ad['validation']['decision'] == Decision.REVIEW.value
        assert not ad.get('held_for_review')

    def test_tail_review_non_vad_gap_not_held(self):
        validator = AdValidator(episode_duration=10600.0, segments=self.SEGMENTS)
        marker = {
            'start': 10557.6, 'end': 10600.0, 'confidence': 0.70,
            'reason': 'promotional read near the end',
            'detection_stage': 'claude',
        }
        result = validator.validate([marker])
        ad = result.ads[0]
        assert ad['validation']['decision'] == Decision.REVIEW.value
        assert not ad.get('held_for_review')


class TestDaiDifferentialCorroboration:
    """Layer 3: differential regions corroborate markers (vad_gap clamp bypass)."""

    _REGIONS = {'dai_differential': {'status': 'ok', 'regions': [
        {'start_s': 3500.0, 'end_s': 3552.0, 'kind': 'differential', 'corr': 0.0}]}}

    _SEGMENTS = [
        {'start': 3490.0, 'end': 3506.0,
         'text': 'so anyway that was quite the discussion earlier today'},
    ]

    def _marker(self):
        return {'start': 3505.0, 'end': 3548.0, 'confidence': 0.80,
                'reason': 'Untranscribed audio gap at episode tail',
                'detection_stage': 'vad_gap'}

    def test_source_returned_for_overlap(self):
        validator = AdValidator(episode_duration=3600.0, segments=self._SEGMENTS)
        validator._audio_analysis = self._REGIONS
        assert validator._audio_corroboration_source(self._marker()) == 'dai_differential'

    def test_no_source_without_overlap(self):
        validator = AdValidator(episode_duration=3600.0, segments=self._SEGMENTS)
        validator._audio_analysis = {'dai_differential': {'status': 'ok', 'regions': [
            {'start_s': 100.0, 'end_s': 160.0, 'kind': 'differential', 'corr': 0.0}]}}
        assert validator._audio_corroboration_source(self._marker()) is None

    def test_high_corr_region_does_not_corroborate(self):
        # 2.76.0: corroboration learns the measured-corr gate. corr 0.72 >
        # the 0.60 threshold means the audio mostly matched across fetches:
        # alignment noise, not proof of insertion.
        validator = AdValidator(episode_duration=3600.0, segments=self._SEGMENTS)
        validator._audio_analysis = {'dai_differential': {'status': 'ok', 'regions': [
            {'start_s': 3500.0, 'end_s': 3552.0, 'kind': 'differential', 'corr': 0.72}]}}
        assert validator._audio_corroboration_source(self._marker()) is None

    def test_low_corr_region_corroborates(self):
        validator = AdValidator(episode_duration=3600.0, segments=self._SEGMENTS)
        validator._audio_analysis = {'dai_differential': {'status': 'ok', 'regions': [
            {'start_s': 3500.0, 'end_s': 3552.0, 'kind': 'differential', 'corr': 0.3}]}}
        assert validator._audio_corroboration_source(self._marker()) == 'dai_differential'

    def test_corr_gate_threshold_is_threaded(self):
        # The caller threads the resolved differential_measured_corr_max
        # setting; a raised threshold admits a region the default rejects.
        validator = AdValidator(episode_duration=3600.0, segments=self._SEGMENTS,
                                differential_corr_max=0.75)
        validator._audio_analysis = {'dai_differential': {'status': 'ok', 'regions': [
            {'start_s': 3500.0, 'end_s': 3552.0, 'kind': 'differential', 'corr': 0.72}]}}
        assert validator._audio_corroboration_source(self._marker()) == 'dai_differential'

    def test_identical_regions_do_not_corroborate(self):
        validator = AdValidator(episode_duration=3600.0, segments=self._SEGMENTS)
        validator._audio_analysis = {'dai_differential': {'status': 'ok', 'regions': [
            {'start_s': 3500.0, 'end_s': 3552.0, 'kind': 'identical', 'corr': 0.98}]}}
        assert validator._audio_corroboration_source(self._marker()) is None

    def test_vad_gap_clamp_bypassed_with_differential(self):
        validator = AdValidator(episode_duration=3600.0, segments=self._SEGMENTS,
                                min_cut_confidence=0.80)
        result = validator.validate([self._marker()],
                                    audio_analysis=self._REGIONS)
        ad = result.ads[0]
        assert ad['corroborated_by'] == 'dai_differential'
        assert ad['validation']['adjusted_confidence'] >= 0.80

    def test_vad_gap_clamped_without_audio_analysis(self):
        validator = AdValidator(episode_duration=3600.0, segments=self._SEGMENTS,
                                min_cut_confidence=0.80)
        result = validator.validate([self._marker()])
        ad = result.ads[0]
        assert 'corroborated_by' not in ad
        assert ad['validation']['adjusted_confidence'] < 0.80


class TestMergeCloseAdsDifferentialBoundary:
    def test_close_ads_do_not_merge_across_differential_hold_boundary(self):
        # #541: a confident cut ad within MERGE_GAP_THRESHOLD of a held uncorroborated differential must
        # not fold into it, or differential_uncorroborated stays on the merged span and Rule 5 holds the
        # real ad forever. They stay separate.
        from config import HOLD_REASON_DIFFERENTIAL_UNCORROBORATED
        from ad_validator import ValidationResult
        validator = AdValidator(episode_duration=3600.0, segments=[])
        result = ValidationResult(ads=[])
        merged = validator._merge_close_ads([
            {'start': 100.0, 'end': 150.0, 'confidence': 0.95,
             'reason': 'Audio differs across fetches; no other ad signal -- review',
             'detection_stage': 'dai_differential',
             'held_for_review': True, 'was_cut': False,
             'hold_reason': HOLD_REASON_DIFFERENTIAL_UNCORROBORATED,
             'differential_uncorroborated': True},
            {'start': 154.0, 'end': 200.0, 'confidence': 0.90,
             'reason': 'BetterHelp sponsor read',
             'detection_stage': 'claude'},
        ], result)
        assert len(merged) == 2
        assert merged[0]['differential_uncorroborated'] is True
        assert 'differential_uncorroborated' not in merged[1]


def test_merge_never_crosses_held_boundary():
    """A held marker (any reason) must not merge with an adjacent non-held
    ad: on an auto-approve recut the fold would grow the marker past its
    trimmed confirm so the confirmed_span clamp never fires."""
    validator = AdValidator(episode_duration=300.0)
    result = ValidationResult(ads=[])
    ads = [
        {'start': 100.0, 'end': 160.0, 'confidence': 0.95,
         'held_for_review': True, 'hold_reason': 'reviewer_contradiction'},
        {'start': 162.0, 'end': 192.0, 'confidence': 0.95},
    ]
    merged = validator._merge_close_ads(ads, result)
    assert len(merged) == 2
    assert merged[0]['end'] == 160.0


def test_distinct_held_markers_never_merge_with_each_other():
    validator = AdValidator(episode_duration=300.0)
    result = ValidationResult(ads=[])
    ads = [
        {'start': 100.0, 'end': 150.0, 'confidence': 0.75,
         'held_for_review': True, 'hold_reason': 'large_vad_gap_extension',
         'vad_gap_requires_review': True},
        {'start': 152.0, 'end': 200.0, 'confidence': 0.75,
         'held_for_review': True, 'hold_reason': 'large_vad_gap_extension',
         'vad_gap_requires_review': True},
    ]

    merged = validator._merge_close_ads(ads, result)

    assert len(merged) == 2
    assert merged[0]['end'] == 150.0
    assert merged[1]['start'] == 152.0


def test_recut_keeps_approved_vad_hold_distinct():
    """A recut clears the hold but retains the VAD safety provenance."""
    validator = AdValidator(episode_duration=300.0, segments=[])
    result = ValidationResult(ads=[])
    ads = [
        {'start': 100.0, 'end': 150.0, 'confidence': 0.95,
         'vad_gap_requires_review': True, '_saved_was_cut': True},
        {'start': 152.0, 'end': 200.0, 'confidence': 0.95,
         '_saved_was_cut': True},
    ]

    merged = validator._merge_close_ads(ads, result)

    assert len(merged) == 2
    assert merged[0]['end'] == 150.0


def test_merge_preserves_vad_adjacency_extension_limit():
    validator = AdValidator(episode_duration=400.0, segments=[])
    result = ValidationResult(ads=[])
    ads = [
        {'start': 100.0, 'end': 150.0, 'confidence': 0.95,
         'vad_gap_adjacency_extension_seconds': 20.0},
        {'start': 152.0, 'end': 200.0, 'confidence': 0.95,
         'vad_gap_adjacency_extension_seconds': 20.0},
        {'start': 202.0, 'end': 250.0, 'confidence': 0.95,
         'vad_gap_adjacency_extension_seconds': 25.0},
    ]

    merged = validator._merge_close_ads(ads, result)

    assert len(merged) == 2
    assert merged[0]['end'] == 200.0
    assert merged[0]['vad_gap_adjacency_extension_seconds'] == 40.0
    assert merged[1]['start'] == 202.0


class TestRegistryConfirmsLongAds:
    """A multi-sponsor break naming two registry sponsors must not be rejected on length alone: the
    duration ceiling lifts on a "confirmed" sponsor, and the episode description (often sponsor-free)
    must not be the only source of confirmation."""

    ADS_TEXT = ("head to the money zone. Are you ready to upgrade your home for way "
                "less? Head to Wayfair.com right now to shop all things home. "
                "I've been wearing Warby Parker frames for years, buy one pair and "
                "get 20% off any additional pairs at warbyparker.com slash show.")

    def _segments(self):
        return [
            {'start': 0.0, 'end': 1690.0, 'text': 'ordinary show content ' * 20},
            {'start': 1692.8, 'end': 2066.3, 'text': self.ADS_TEXT},
            {'start': 2067.0, 'end': 3600.0, 'text': 'more show content ' * 20},
        ]

    def _ad(self):
        return {'start': 1692.8, 'end': 2066.3, 'confidence': 0.8,
                'reason': 'Wayfair, Warby Parker: ad break', 'detection_stage': 'claude'}

    # Both brands in ADS_TEXT are seed sponsors; 'warbyparker.com' matches the spaced name too.
    _REGISTRY = RegistryStub({'Wayfair': ('wayfair',),
                              'Warby Parker': ('warby parker', 'warbyparker')})

    def test_long_break_is_held_without_the_registry(self):
        v = AdValidator(3700.0, self._segments(), episode_description='',
                        min_cut_confidence=0.80)
        ad = v.validate([dict(self._ad(), reason='ad break')]).ads[0]
        assert ad['validation']['decision'] == 'REVIEW'
        assert ad.get('held_for_review')

    def test_the_registry_confirms_it_and_it_is_accepted(self):
        v = AdValidator(3700.0, self._segments(), episode_description='',
                        min_cut_confidence=0.80, sponsor_service=self._REGISTRY)
        ad = dict(self._ad(), reason='ad break')
        assert v._sponsor_confirmation_source(ad) == 'registry'
        result = v.validate([ad])
        assert result.ads[0]['validation']['decision'] == 'ACCEPT'

    def test_a_reason_named_sponsor_needs_spoken_framing(self):
        v = AdValidator(3700.0, self._segments(), episode_description='',
                        min_cut_confidence=0.80)
        assert v._sponsor_confirmation_source(self._ad()) is None

    def test_a_break_naming_no_known_sponsor_is_not_cut(self):
        segs = self._segments()
        segs[1]['text'] = 'just a very long stretch of ordinary conversation ' * 12
        v = AdValidator(3700.0, segs, episode_description='',
                        min_cut_confidence=0.80, sponsor_service=self._REGISTRY)
        ad = v.validate([self._ad()]).ads[0]
        assert ad['validation']['decision'] != 'ACCEPT'

    def test_the_reason_alone_cannot_lift_the_cap(self):
        """The transcript is the evidence; a model reason naming a brand is not
        enough, or a passing mention in prose would raise the ceiling."""
        segs = self._segments()
        segs[1]['text'] = 'ordinary conversation with no brand named at all ' * 12
        v = AdValidator(3700.0, segs, episode_description='',
                        min_cut_confidence=0.80, sponsor_service=self._REGISTRY)
        assert v._sponsor_confirmation_source(self._ad()) is None

    def test_a_registry_failure_does_not_break_validation(self):
        class Boom:
            def find_sponsor_in_text(self, text):
                raise RuntimeError('registry down')

        v = AdValidator(3700.0, self._segments(), episode_description='',
                        min_cut_confidence=0.80, sponsor_service=Boom())
        ad = dict(self._ad(), reason='ad break')
        assert v.validate([ad]).ads[0]['validation']['decision'] != 'ACCEPT'


class TestConfigurableDurationCeilings:
    """The ceilings are settings, not constants, so a show with long ad blocks
    can be tuned instead of losing every break to the default."""

    def _ad(self, seconds=400.0, confidence=0.75):
        """Confidence plus the pre-roll position boost sits above the cut slider
        but below the high-confidence override, which is the band the ceiling
        actually governs."""
        return {'start': 100.0, 'end': 100.0 + seconds, 'confidence': confidence,
                'reason': 'sponsor read for Acme with promo code'}

    def test_a_raised_ceiling_accepts_what_the_default_holds(self):
        assert AdValidator(episode_duration=3600.0, segments=[]).validate(
            [self._ad()]).ads[0].get('held_for_review')

        ad = AdValidator(episode_duration=3600.0, segments=[],
                         max_ad_duration=600.0).validate([self._ad()]).ads[0]
        assert ad['validation']['decision'] == Decision.ACCEPT.value
        assert not ad.get('held_for_review')

    def test_a_lowered_ceiling_holds_what_the_default_accepts(self):
        assert AdValidator(episode_duration=3600.0, segments=[]).validate(
            [self._ad(seconds=120.0)]).ads[0]['validation']['decision'] == (
                Decision.ACCEPT.value)

        ad = AdValidator(episode_duration=3600.0, segments=[],
                         max_ad_duration=60.0).validate(
            [self._ad(seconds=120.0)]).ads[0]
        assert ad.get('held_for_review')

    def test_a_very_confident_detection_still_rides_the_override(self):
        """Long-standing behavior, kept: past the ceiling a detection at or
        above the high-confidence override is cut anyway, bounded by the
        confirmed ceiling. The UI text says so."""
        ad = AdValidator(episode_duration=3600.0, segments=[],
                         max_ad_duration=60.0).validate(
            [self._ad(seconds=120.0, confidence=0.95)]).ads[0]
        assert ad['validation']['decision'] == Decision.ACCEPT.value

    def test_the_confirmed_ceiling_caps_the_high_confidence_override(self):
        # 400s at high confidence rides the override under the default 900s
        # ceiling, but not when the ceiling is below the ad's length.
        strong = {'start': 100.0, 'end': 500.0, 'confidence': 0.95,
                  'reason': 'long sponsor block'}
        assert AdValidator(episode_duration=3600.0, segments=[]).validate(
            [dict(strong)]).ads[0]['validation']['decision'] == Decision.ACCEPT.value

        ad = AdValidator(episode_duration=3600.0, segments=[],
                         max_ad_duration_confirmed=350.0).validate(
            [dict(strong)]).ads[0]
        assert ad.get('held_for_review')


class TestReasonDenyingAdContent:
    """A reason that says there is no ad content must not become a marker. The verification pass reads
    already-cut audio, where a pass-1 seam looks like a mid-sentence break, so a "no promotional copy is
    present" reason must be in the not-an-ad set."""

    REASON = ("Ad break cut into the advice segment: segment breaks off "
              "mid-sentence at 2980.9 and resumes at 2997.9 with the advice "
              "already in progress; no promotional copy is present in the "
              "transcript for this gap")

    def test_a_reason_denying_promotional_copy_is_rejected(self):
        ad = {'start': 3370.6, 'end': 3387.6, 'confidence': 0.8,
              'reason': self.REASON}
        result = AdValidator(3694.0, [], min_cut_confidence=0.80).validate([ad])
        v = result.ads[0]['validation']
        assert v['decision'] == Decision.REJECT.value
        assert any('not an ad' in f for f in v['flags'])

    def test_other_ways_of_denying_ad_content(self):
        for reason in ('contains no promotional content',
                       'no promotional language in this window',
                       'no sponsor names, URLs, or promo codes appear'):
            ad = {'start': 100.0, 'end': 160.0, 'confidence': 0.8, 'reason': reason}
            result = AdValidator(3694.0, [], min_cut_confidence=0.80).validate([ad])
            assert result.ads[0]['validation']['decision'] == Decision.REJECT.value, reason

    def test_a_real_read_mentioning_no_promo_code_survives(self):
        """The guard needs a content noun: an ad can legitimately be described
        as having no promo code."""
        ad = {'start': 100.0, 'end': 160.0, 'confidence': 0.9,
              'reason': 'Acme sponsor read with no promotional code offered'}
        result = AdValidator(3694.0, [], min_cut_confidence=0.80).validate([ad])
        assert result.ads[0]['validation']['decision'] == Decision.ACCEPT.value


def test_effective_threshold_is_clamped_to_the_hard_ceiling():
    """An inverted pair stored before validation existed, or a per-feed
    override above the global ceiling, must not make confirmation a penalty."""
    validator = AdValidator(3600.0, [], None, max_ad_duration=1200.0,
                            max_ad_duration_confirmed=600.0)
    assert validator.max_ad_duration == 600.0
    assert validator.max_ad_duration_confirmed == 600.0


class TestRegistryNeedsMoreThanOneMention:
    """A misdetected span of several minutes will often contain one organic
    brand mention; that is not a sponsor read."""

    _REGISTRY = RegistryStub({'Acme': ('acme',)})

    def _validator(self, ad_text):
        segments = [{'start': 0.0, 'end': 400.0, 'text': ad_text}]
        return AdValidator(3600.0, segments, episode_description='',
                           min_cut_confidence=0.80,
                           sponsor_service=self._REGISTRY)

    def test_a_single_passing_mention_does_not_confirm(self):
        v = self._validator('we talked about Acme once today and then moved on')
        assert registry_confirms(v, {'start': 0.0, 'end': 400.0}) is False

    def test_a_repeated_mention_confirms(self):
        v = self._validator('Acme protects you. Go to Acme dot com slash pod '
                            'for twenty percent off your first order')
        assert registry_confirms(v, {'start': 0.0, 'end': 400.0}) is True

    def test_one_mention_each_of_two_brands_does_not_confirm(self):
        """Summed across brands, two name-drops in a long span read as a
        sponsor read. One brand has to be named twice."""
        segments = [{'start': 0.0, 'end': 400.0,
                     'text': 'we moved the Slack thread into a Zoom call'}]
        v = AdValidator(3600.0, segments, episode_description='',
                        min_cut_confidence=0.80, sponsor_service=RegistryStub({'Slack': ('slack',), 'Zoom': ('zoom',)}))

        assert registry_confirms(v, {'start': 0.0, 'end': 400.0}) is False


def test_registry_confirmation_names_expected_advertiser_in_commercial_text(temp_db):
    temp_db.create_known_sponsor('Example Cloud')
    temp_db.create_known_sponsor('Widget Labs')
    registry = SponsorService(temp_db)
    segments = [
        {'start': 100.0, 'end': 120.0,
         'text': 'Widget Labs launched a product. Widget Labs issued a recall.'},
        {'start': 120.0, 'end': 140.0,
         'text': 'The Widget Labs report says visit example.com for details.'},
    ]
    validator = AdValidator(3600.0, segments, episode_description='',
                            sponsor_service=registry)
    candidate = {'start': 100.0, 'end': 140.0, 'sponsor': 'Example Cloud'}
    assert registry_confirms(validator, candidate) is False

    segments[0]['text'] = ('Example Cloud makes support simpler. '
                           'Visit examplecloud.com for a free trial.')
    segments[1]['text'] = 'Use code PODCAST at Example Cloud to save.'
    assert registry_confirms(validator, candidate) is True

    segments[0]['text'] = ('Example Cloud announced a filing. '
                           'Example Cloud shares rose on the news.')
    segments[1]['text'] = 'The hosts discuss the report and its impact.'
    assert registry_confirms(validator, candidate) is False

    segments[1]['text'] = 'See the link in our show notes for the report.'
    assert registry_confirms(validator, candidate) is False

    segments[1]['text'] = 'This next break is sponsored by Widget Labs.'
    assert registry_confirms(validator, candidate) is False

    segments[1]['text'] = 'Widget Labs offers a free trial this week.'
    assert registry_confirms(validator, candidate) is False


def test_description_confirmation_requires_expected_brand_and_local_pitch(temp_db):
    temp_db.create_known_sponsor('Example Cloud', aliases=['EC Support'])
    temp_db.create_known_sponsor('Widget Labs')
    segments = [
        {'start': 100.0, 'end': 120.0,
         'text': 'Example Cloud helps teams. Visit examplecloud.com today.'},
        {'start': 120.0, 'end': 140.0,
         'text': 'Widget Labs announced results. Widget Labs shares rose.'},
    ]
    validator = AdValidator(3600.0, segments, episode_description='',
                            sponsor_service=SponsorService(temp_db))
    validator._description_sponsor_re = word_boundary_re(('Example Cloud',))

    assert validator._sponsor_confirmation_source({
        'start': 100.0, 'end': 140.0, 'sponsor': 'Widget Labs',
        'reason': 'Sponsor read'}) is None
    assert validator._sponsor_confirmation_source({
        'start': 100.0, 'end': 120.0, 'sponsor': 'EC Support',
        'reason': 'Sponsor read'}) == 'transcript'

    segments[0]['text'] = ('Example Cloud announced results. '
                           'Example Cloud shares rose.')
    assert validator._sponsor_confirmation_source({
        'start': 100.0, 'end': 120.0, 'sponsor': 'EC Support',
        'reason': 'Sponsor read'}) is None


def test_commercial_signal_before_partial_segment_is_not_confirmation(temp_db):
    temp_db.create_known_sponsor('Example Cloud')
    text = ('Visit examplecloud.com today. Example Cloud announced results. '
            'Example Cloud shares rose.')
    words = [
        {'start': 100.0 + index if index < 3 else 120.0 + index - 3,
         'end': 100.5 + index if index < 3 else 120.5 + index - 3,
         'word': token}
        for index, token in enumerate(text.split())
    ]
    segments = [{'start': 100.0, 'end': 140.0, 'text': text, 'words': words}]
    validator = AdValidator(3600.0, segments, episode_description='',
                            sponsor_service=SponsorService(temp_db))
    validator._description_sponsor_re = word_boundary_re(('Example Cloud',))
    candidate = {'start': 115.0, 'end': 140.0, 'sponsor': 'Example Cloud',
                 'reason': 'Sponsor read'}

    assert registry_confirms(validator, candidate) is False
    assert validator._sponsor_confirmation_source(candidate) is None

    segments[0].pop('words')
    assert registry_confirms(validator, candidate) is False


def test_brand_mentions_before_partial_segment_do_not_confirm(temp_db):
    temp_db.create_known_sponsor('Example Cloud')
    text = ('Example Cloud announced results. Example Cloud helps teams. '
            'Use code PODCAST for a free trial.')
    words = [
        {'start': 100.0 + index if index < 4 else 120.0 + index - 4,
         'end': 100.5 + index if index < 4 else 120.5 + index - 4,
         'word': token}
        for index, token in enumerate(text.split())
    ]
    segments = [{'start': 100.0, 'end': 140.0, 'text': text, 'words': words}]
    validator = AdValidator(3600.0, segments, episode_description='',
                            sponsor_service=SponsorService(temp_db))
    candidate = {'start': 115.0, 'end': 140.0, 'sponsor': 'Example Cloud',
                 'reason': 'Sponsor read'}
    assert registry_confirms(validator, candidate) is False

    text = 'Example Cloud announced results. Visit widgetlabs.com for details.'
    segments[0]['text'] = text
    segments[0]['words'] = [
        {'start': 100.0 + index if index < 4 else 120.0 + index - 4,
         'end': 100.5 + index if index < 4 else 120.5 + index - 4,
         'word': token}
        for index, token in enumerate(text.split())
    ]
    validator._description_sponsor_re = word_boundary_re(('Example Cloud',))
    assert validator._sponsor_confirmation_source(candidate) is None

def _spans(result):
    return [(ad['start'], ad['end']) for ad in result.ads]


def test_auto_pattern_estimated_tail_is_held_without_full_independent_bounds():
    validator = AdValidator(3600.0, [], splice_veto_enabled=False)
    ad = {'start': 0.0, 'end': 175.0, 'confidence': 1.0,
          'reason': 'Acme sponsor read', 'sponsor': 'Acme',
          'detection_stage': 'fingerprint',
          'fingerprint_match_start': 0.0, 'fingerprint_match_end': 60.0,
          'has_estimated_pattern_member': True,
          'merged_distinct_ads': True,
          'merged_protected_start': 0.0, 'merged_protected_end': 90.0,
          'merged_member_spans': [
              {'start': 0.0, 'end': 60.0, 'stage': 'fingerprint',
               'fingerprint_match_start': 0.0, 'fingerprint_match_end': 60.0},
              {'start': 60.0, 'end': 90.0, 'stage': 'text_pattern',
               'span_estimated': True},
          ]}

    result = validator.validate([ad])
    assert _spans(result) == [(0.0, 90.0), (90.0, 175.0)]
    cut, held = result.ads
    assert cut['validation']['decision'] == Decision.ACCEPT.value
    assert not cut.get('held_for_review')
    assert held['validation']['decision'] == Decision.REVIEW.value
    assert held['hold_reason'] == HOLD_REASON_ESTIMATED_PATTERN

    # The fingerprint member counts only its match span, not the wider member.
    wider_fingerprint = {**ad, 'merged_member_spans': [
        {'start': 0.0, 'end': 175.0, 'stage': 'fingerprint',
         'fingerprint_match_start': 0.0, 'fingerprint_match_end': 60.0},
        ad['merged_member_spans'][1]]}
    result = validator.validate([wider_fingerprint])
    assert _spans(result) == [(0.0, 90.0), (90.0, 175.0)]
    assert result.ads[1]['hold_reason'] == HOLD_REASON_ESTIMATED_PATTERN


def test_validator_merge_preserves_estimated_pattern_risk():
    validator = AdValidator(3600.0, [], splice_veto_enabled=False)
    markers = [
        {'start': 0.0, 'end': 60.0, 'confidence': 1.0,
         'reason': 'Acme sponsor read', 'detection_stage': 'fingerprint',
         'fingerprint_match_start': 0.0, 'fingerprint_match_end': 60.0},
        {'start': 60.0, 'end': 117.0, 'confidence': 1.0,
         'reason': 'Acme intro phrase', 'detection_stage': 'text_pattern',
         'span_estimated': True, 'text_start': 60.0, 'text_end': 90.0,
         'has_estimated_pattern_member': True},
    ]

    result = validator.validate(markers)
    assert _spans(result) == [(0.0, 90.0), (90.0, 117.0)]
    assert result.ads[0]['validation']['decision'] == Decision.ACCEPT.value
    assert result.ads[1]['hold_reason'] == HOLD_REASON_ESTIMATED_PATTERN


def _claude_then_estimate(claude_confidence=0.96, estimated_end=3680.7):
    """A claude read merged with an auto pattern whose outro went unmatched."""
    ad = {'start': 3492.9, 'end': 3544.2, 'confidence': claude_confidence,
          'reason': 'Acme sponsor read', 'sponsor': 'Acme',
          'detection_stage': 'claude'}
    mark_distinct_merge(ad, {
        'start': 3544.56, 'end': estimated_end, 'confidence': 0.95,
        'detection_stage': 'text_pattern', 'span_estimated': True,
        'text_start': 3544.56, 'text_end': 3573.2,
        'has_estimated_pattern_member': True})
    ad['end'] = estimated_end
    ad['confidence'] = max(claude_confidence, 0.95)
    return [ad]


def test_estimated_tail_split_at_measured_claude_end():
    validator = AdValidator(3800.0, [], splice_veto_enabled=False)

    result = validator.validate(_claude_then_estimate())

    assert _spans(result) == [(3492.9, 3573.2), (3573.2, 3680.7)]
    cut, held = result.ads
    assert cut['validation']['decision'] == Decision.ACCEPT.value
    assert not cut.get('has_estimated_pattern_member')
    assert not cut.get('span_estimated')
    assert not cut.get('_skip_pattern_learning')
    assert held['validation']['decision'] == Decision.REVIEW.value
    assert held['held_for_review'] is True
    assert held['hold_reason'] == HOLD_REASON_ESTIMATED_PATTERN
    assert held['_skip_pattern_learning'] is True and held['_estimated_remainder'] is True
    assert held['reason'].endswith(' (estimated pattern remainder)')


def _unplaced_content_match(**extra):
    """A defined pattern's content match whose end is the window hull's, past the read."""
    return {'start': 78.4, 'end': 122.6, 'confidence': 0.9,
            'reason': 'Acme (pattern #7, content match)', 'sponsor': 'Acme',
            'detection_stage': 'text_pattern', 'pattern_id': 7, 'pattern_defined': True,
            'pattern_edge_unplaced': True, 'has_unplaced_pattern_member': True, **extra}


def test_unplaced_pattern_edge_is_held_even_for_a_defined_pattern():
    result = AdValidator(3600.0, [], splice_veto_enabled=False).validate([_unplaced_content_match()])
    (held,) = result.ads
    assert held['validation']['decision'] == Decision.REVIEW.value
    assert held['hold_reason'] == HOLD_REASON_ESTIMATED_PATTERN

    placed = AdValidator(3600.0, [], splice_veto_enabled=False).validate(
        [_unplaced_content_match(pattern_edge_unplaced=False, has_unplaced_pattern_member=False)])
    assert placed.ads[0]['validation']['decision'] == Decision.ACCEPT.value


def test_unplaced_hull_is_held_outside_an_absorbed_llm_read():
    ad = _unplaced_content_match()
    # A covered LLM ad is recorded as a member of the pattern marker (record_absorbed_detection).
    note_merged_members(ad, {'start': 80.0, 'end': 104.3, 'confidence': 0.95,
                             'detection_stage': 'claude', 'reason': 'Acme read'})

    result = AdValidator(3600.0, [], splice_veto_enabled=False).validate([ad])

    # The hull's 1.6 s before the read is too short to hold and stays in the audio.
    assert _spans(result) == [(80.0, 104.3), (104.3, 122.6)]
    cut, held = result.ads
    assert cut['validation']['decision'] == Decision.ACCEPT.value
    assert not cut.get('pattern_edge_unplaced')
    assert held['validation']['decision'] == Decision.REVIEW.value
    assert held['hold_reason'] == HOLD_REASON_ESTIMATED_PATTERN


def test_unplaced_hull_with_no_independent_member_is_held_whole():
    ad = _unplaced_content_match()
    note_merged_members(ad, {'start': 100.0, 'end': 130.0, 'confidence': 0.4,
                             'detection_stage': 'claude', 'reason': 'maybe an ad'})
    ad['end'] = 130.0

    result = AdValidator(3600.0, [], splice_veto_enabled=False).validate([ad])

    assert _spans(result) == [(78.4, 130.0)]
    assert result.ads[0]['hold_reason'] == HOLD_REASON_ESTIMATED_PATTERN


def _template_snap(**extra):
    return {'label': 'ad_break_end', 'source': AUDIO_CUE_SOURCE_TEMPLATE, 'cue_confidence': 0.9, **extra}


def test_template_cue_end_snap_counts_as_measured_end():
    ad = _claude_then_estimate(estimated_end=3680.7)[0]
    ad['cue_snap'] = {'end': _template_snap()}
    result = AdValidator(3800.0, [], splice_veto_enabled=False).validate([ad])

    assert _spans(result) == [(3492.9, 3680.7)]
    assert not result.ads[0].get('held_for_review')


def test_spectral_cue_end_snap_still_holds_remainder():
    ad = _claude_then_estimate(estimated_end=3680.7)[0]
    ad['cue_snap'] = {'end': {'label': 'ad_break_end', 'source': 'spectral', 'cue_confidence': 0.9}}
    result = AdValidator(3800.0, [], splice_veto_enabled=False).validate([ad])

    assert _spans(result) == [(3492.9, 3573.2), (3573.2, 3680.7)]
    assert result.ads[1]['hold_reason'] == HOLD_REASON_ESTIMATED_PATTERN


def test_template_cue_start_snap_counts_as_measured_start():
    ad = {'start': 1451.0, 'end': 1516.6, 'confidence': 0.96,
          'reason': 'Acme sponsor read', 'sponsor': 'Acme', 'detection_stage': 'claude'}
    mark_distinct_merge(ad, {
        'start': 1400.0, 'end': 1451.0, 'confidence': 0.95,
        'detection_stage': 'text_pattern', 'span_estimated': True,
        'text_start': 1420.0, 'text_end': 1451.0,
        'has_estimated_pattern_member': True})
    ad['start'] = 1400.0
    ad['cue_snap'] = {'start': _template_snap(label='ad_break_start')}
    validator = AdValidator(3800.0, [], splice_veto_enabled=False)
    control = validator.validate([{k: v for k, v in ad.items() if k != 'cue_snap'}])
    assert any(a.get('_estimated_remainder') for a in control.ads)
    result = validator.validate([ad])
    assert _spans(result) == [(1400.0, 1516.6)]
    assert not any(a.get('_estimated_remainder') for a in result.ads)


def test_estimated_tail_split_logs_one_info_line(caplog):
    validator = AdValidator(3800.0, [], splice_veto_enabled=False)

    with caplog.at_level(logging.INFO, logger='ad_validator'):
        validator.validate(_claude_then_estimate())

    split_lines = [r.message for r in caplog.records
                   if r.message.startswith('Split estimated pattern span')]
    assert split_lines == [
        'Split estimated pattern span 3492.9s-3680.7s: '
        'cut 3492.9s-3573.2s, held 3573.2s-3680.7s']


def test_estimated_split_log_says_none_when_remainders_are_short(caplog):
    ad = {'start': 100.0, 'end': 160.0, 'confidence': 0.95,
          'reason': 'Acme sponsor read', 'detection_stage': 'text_pattern',
          'span_estimated': True, 'text_start': 100.0, 'text_end': 104.0,
          'merged_protected_start': 103.0, 'merged_protected_end': 157.0,
          'merged_member_spans': [
              {'start': 103.0, 'end': 157.0, 'stage': 'claude',
               'confidence': 0.95}]}

    with caplog.at_level(logging.INFO, logger='ad_validator'):
        AdValidator(3600.0, [], splice_veto_enabled=False).validate([ad])

    assert [r.message for r in caplog.records
            if r.message.startswith('Split estimated pattern span')] == [
        'Split estimated pattern span 100.0s-160.0s: '
        'cut 103.0s-157.0s, held none']


_SPLIT_SNAP = {'max_boundary_shift_s': 60.0, 'snap_lead_s': 10.0,
               'snap_lag_s': 4.0, 'min_confidence': 0.65}


def _break_cue(start, end, confidence, remove_with_ad=True):
    return AudioSegmentSignal(start, end, 'audio_cue', confidence, {
        'source': AUDIO_CUE_SOURCE_TEMPLATE, 'template_id': 1,
        'label': 'ad-break boundary', 'cue_type': 'ad_break_boundary',
        'role': 'boundary', 'remove_with_ad': remove_with_ad})


def _intro_only_read_between_cues(after_confidence=0.714, after_removed=True):
    """A measured read merged with an intro-only pattern whose end is an estimate.

    Break cues bracket the read. Detection snaps edges before validation, while
    the end still sits at the estimate with no cue nearby, so only the start snaps.
    """
    ad = {'start': 332.7, 'end': 351.98, 'confidence': 0.99,
          'reason': 'Acme sponsor read', 'sponsor': 'Acme',
          'detection_stage': 'claude'}
    mark_distinct_merge(ad, {
        'start': 332.7, 'end': 394.32, 'confidence': 1.0,
        'detection_stage': 'text_pattern', 'span_estimated': True,
        'text_start': 332.7, 'text_end': 342.46,
        'has_estimated_pattern_member': True})
    ad['end'] = 394.32
    ad['confidence'] = 1.0
    analysis = AudioAnalysisResult(signals=[
        _break_cue(329.35, 331.41, 0.799),
        _break_cue(351.89, 353.95, after_confidence, after_removed)])
    snap_ad_boundaries_to_cues([ad], analysis, 60.0, snap_lead_s=10.0,
                               snap_lag_s=4.0, min_confidence=0.65)
    assert (ad['start'], ad['end']) == (329.3, 394.32)
    assert set(ad['cue_snap']) == {'start'}
    return ad, analysis.to_dict()


def test_estimated_split_end_snaps_over_removed_break_cue():
    ad, analysis = _intro_only_read_between_cues()
    validator = AdValidator(900.0, [], splice_veto_enabled=False,
                            cue_snap_settings=_SPLIT_SNAP)

    result = validator.validate([ad], audio_analysis=analysis)

    assert _spans(result) == [(329.3, 354.0), (354.0, 394.32)]
    cut, held = result.ads
    assert cut['validation']['decision'] == Decision.ACCEPT.value
    assert cut['cue_snap']['end']['cue_start'] == 351.89
    assert cut['cue_snap']['end']['remove_with_ad'] is True
    assert held['hold_reason'] == HOLD_REASON_ESTIMATED_PATTERN


@pytest.mark.parametrize('after_confidence, after_removed, settings', [
    (0.714, True, None),
    (0.60, True, _SPLIT_SNAP),
    (0.714, False, _SPLIT_SNAP),
])
def test_estimated_split_end_stays_measured_without_eligible_removed_cue(
        after_confidence, after_removed, settings):
    ad, analysis = _intro_only_read_between_cues(after_confidence, after_removed)
    validator = AdValidator(900.0, [], splice_veto_enabled=False,
                            cue_snap_settings=settings)

    result = validator.validate([ad], audio_analysis=analysis)

    assert _spans(result) == [(329.3, 351.98), (351.98, 394.32)]
    assert 'end' not in result.ads[0]['cue_snap']


def test_estimated_remainder_hold_log_gets_remainder_suffix(caplog):
    validator = AdValidator(3800.0, [], splice_veto_enabled=False)

    with caplog.at_level(logging.INFO, logger='ad_validator'):
        validator.validate(_claude_then_estimate())

    hold_lines = [r.message for r in caplog.records
                  if r.message.startswith('Holding ad 3573.2s')]
    assert hold_lines == [
        'Holding ad 3573.2s-3680.7s for review: '
        'estimated_pattern_bounds (remainder)']


def test_estimate_inside_measured_span_not_held():
    validator = AdValidator(3600.0, [], splice_veto_enabled=False)
    ad = {'start': 100.0, 'end': 200.0, 'confidence': 0.95,
          'reason': 'Acme sponsor read', 'detection_stage': 'claude',
          'has_estimated_pattern_member': True,
          'merged_distinct_ads': True,
          'merged_protected_start': 100.0, 'merged_protected_end': 200.0,
          'merged_member_spans': [
              {'start': 100.0, 'end': 200.0, 'stage': 'claude',
               'confidence': 0.95},
              {'start': 150.0, 'end': 160.0, 'stage': 'text_pattern',
               'span_estimated': True},
          ]}

    result = validator.validate([ad])

    assert _spans(result) == [(100.0, 200.0)]
    only = result.ads[0]
    assert only['validation']['decision'] == Decision.ACCEPT.value
    assert not only.get('has_estimated_pattern_member')
    assert not only.get('span_estimated')


def test_low_conf_claude_member_not_measured():
    validator = AdValidator(3800.0, [], splice_veto_enabled=False)

    result = validator.validate(_claude_then_estimate(claude_confidence=0.6))

    assert _spans(result) == [(3492.9, 3680.7)]
    assert result.ads[0]['hold_reason'] == HOLD_REASON_ESTIMATED_PATTERN


def test_split_skipped_for_user_confirmed():
    validator = AdValidator(
        3800.0, [], splice_veto_enabled=False,
        confirmed_corrections=[{'start': 3492.9, 'end': 3680.7,
                                'correction_type': 'confirm'}])

    result = validator.validate(_claude_then_estimate())

    assert _spans(result) == [(3492.9, 3680.7)]
    assert result.ads[0]['validation']['decision'] == Decision.ACCEPT.value
    assert not result.ads[0].get('held_for_review')


def test_rejected_tail_does_not_reject_measured_cut():
    validator = AdValidator(
        3800.0, [], splice_veto_enabled=False,
        false_positive_corrections=[{'start': 3573.2, 'end': 3680.7}])

    result = validator.validate(_claude_then_estimate())

    assert _spans(result) == [(3492.9, 3573.2), (3573.2, 3680.7)]
    decisions = [ad['validation']['decision'] for ad in result.ads]
    assert decisions == [Decision.ACCEPT.value, Decision.REJECT.value]


@pytest.mark.parametrize('gap_text,expected', [
    pytest.param('', [(100.0, 200.0), (200.0, 260.0)], id='silent_gap_bridged'),
    pytest.param('host chat', [(100.0, 140.0), (140.0, 260.0)], id='speech_gap_stops'),
])
def test_measured_cover_bridges_only_mergeable_gaps(gap_text, expected):
    segments = [{'start': 100.0, 'end': 140.0, 'text': 'sponsor read'},
                {'start': 140.0, 'end': 160.0, 'text': gap_text},
                {'start': 160.0, 'end': 260.0, 'text': 'sponsor read'}]
    validator = AdValidator(3600.0, segments, splice_veto_enabled=False)
    ad = {'start': 100.0, 'end': 140.0, 'confidence': 0.95,
          'reason': 'Acme sponsor read', 'detection_stage': 'claude'}
    mark_distinct_merge(ad, {'start': 160.0, 'end': 200.0, 'confidence': 0.95,
                             'detection_stage': 'claude'})
    mark_distinct_merge(ad, {'start': 180.0, 'end': 260.0,
                             'detection_stage': 'text_pattern',
                             'span_estimated': True, 'text_start': 180.0,
                             'text_end': 190.0})
    ad['end'] = 260.0
    ad['has_estimated_pattern_member'] = True

    assert _spans(validator.validate([ad])) == expected


def test_tail_approval_then_reprocess_cuts_measured_read():
    validator = AdValidator(
        3800.0, [], splice_veto_enabled=False,
        confirmed_corrections=[{'start': 3573.2, 'end': 3680.7,
                                'correction_type': 'confirm'}])

    result = validator.validate(_claude_then_estimate())

    by_span = {(ad['start'], ad['end']): ad for ad in result.ads}
    assert set(by_span) == {(3492.9, 3573.2), (3573.2, 3680.7)}
    tail = by_span[(3573.2, 3680.7)]
    assert tail['validation']['decision'] == Decision.ACCEPT.value
    assert tail['validation']['user_confirmed'] is True
    measured = by_span[(3492.9, 3573.2)]
    assert measured['validation']['decision'] == Decision.ACCEPT.value
    assert not measured.get('held_for_review')


def test_leading_estimated_remainder_is_held():
    validator = AdValidator(3600.0, [], splice_veto_enabled=False)
    ad = {'start': 100.0, 'end': 200.0, 'confidence': 0.95,
          'reason': 'Acme (pattern #7, outro)', 'sponsor': 'Acme',
          'detection_stage': 'text_pattern', 'span_estimated': True,
          'text_start': 170.0, 'text_end': 200.0,
          'has_estimated_pattern_member': True}
    mark_distinct_merge(ad, {'start': 170.0, 'end': 230.0, 'confidence': 0.95,
                             'detection_stage': 'claude'})
    ad['end'] = 230.0

    result = validator.validate([ad])

    assert _spans(result) == [(100.0, 170.0), (170.0, 230.0)]
    lead, cut = result.ads
    assert lead['hold_reason'] == HOLD_REASON_ESTIMATED_PATTERN
    assert cut['validation']['decision'] == Decision.ACCEPT.value
    assert not cut.get('held_for_review')


def test_short_estimated_remainder_dropped_not_held():
    validator = AdValidator(3800.0, [], splice_veto_enabled=False)

    result = validator.validate(_claude_then_estimate(estimated_end=3578.2))

    assert _spans(result) == [(3492.9, 3573.2)]
    assert result.ads[0]['validation']['decision'] == Decision.ACCEPT.value
    assert not result.ads[0].get('held_for_review')


def test_estimated_pattern_requires_contiguous_dai_coverage():
    validator = AdValidator(3600.0, [], splice_veto_enabled=False)
    ad = {'start': 100.0, 'end': 200.0, 'confidence': 0.95,
          'reason': 'Acme read', 'detection_stage': 'text_pattern',
          'span_estimated': True, 'text_start': 100.0, 'text_end': 130.0,
          'dai_core_spans': [
              {'start': 100.0, 'end': 145.0},
              {'start': 155.0, 'end': 200.0},
          ]}
    held = validator.validate([ad]).ads[0]
    assert held['hold_reason'] == HOLD_REASON_ESTIMATED_PATTERN

    ad['dai_core_spans'] = [{'start': 100.0, 'end': 200.0}]
    accepted = validator.validate([ad]).ads[0]
    assert accepted['validation']['decision'] == Decision.ACCEPT.value

def _outro_estimate(start=792.6, end=1002.8):
    """An outro-only pattern match whose estimated span absorbed a measured claude read."""
    ad = {'start': start, 'end': end, 'confidence': 0.95,
          'reason': 'Acme (pattern #7, outro)', 'sponsor': 'Acme',
          'detection_stage': 'text_pattern', 'span_estimated': True,
          'text_start': 985.0, 'text_end': 995.1,
          'has_estimated_pattern_member': True}
    mark_distinct_merge(ad, {'start': 815.6, 'end': 995.1, 'confidence': 0.96,
                             'detection_stage': 'claude'})
    ad['end'] = end
    return ad


_GAP_SEGMENTS = [{'start': 760.0, 'end': 792.6, 'text': 'and that is it for this part'},
                 {'start': 815.6, 'end': 995.1, 'text': 'brought to you by Acme'},
                 {'start': 1002.8, 'end': 1030.0, 'text': 'okay welcome back to the show'}]


def _silence(*spans, signals=()):
    return {'silence_spans': [{'start': a, 'end': b, 'duration': b - a} for a, b in spans],
            'signals': list(signals)}


# The lead's 0.4 s non-silent gap still leaves it over 95% silent.
_BOTH_SILENT = _silence((792.7, 803.0), (803.4, 815.5), (995.2, 1002.7))


def test_silent_estimated_remainders_cut_with_the_ad(caplog):
    validator = AdValidator(3600.0, _GAP_SEGMENTS, splice_veto_enabled=False)

    with caplog.at_level(logging.INFO, logger='ad_validator'):
        result = validator.validate([_outro_estimate()], audio_analysis=_BOTH_SILENT)

    assert _spans(result) == [(792.6, 1002.8)]
    only = result.ads[0]
    assert only['validation']['decision'] == Decision.ACCEPT.value
    assert not only.get('held_for_review')
    assert learning_bounds(only) == (815.6, 995.1)
    assert not [k for k in json.loads(json.dumps(only)) if k.startswith('_')]
    flags = only['validation']['flags']
    assert 'INFO: Silent estimated remainder cut with the ad (23.0s)' in flags
    assert 'INFO: Silent estimated remainder cut with the ad (7.7s)' in flags
    messages = [r.message for r in caplog.records]
    assert 'Cut silent estimated remainder 792.6s-815.6s with ad 815.6s-995.1s' in messages
    assert 'Cut silent estimated remainder 995.1s-1002.8s with ad 815.6s-995.1s' in messages
    assert not any(m.startswith('Holding ad') for m in messages)


def test_show_intro_cue_keeps_leading_remainder_held():
    intro = {'signal_type': 'audio_cue', 'start': 795.0, 'end': 810.0, 'confidence': 0.9,
             'details': {'role': 'non_ad', 'cue_type': 'show_intro', 'template_id': 3}}
    analysis = {**_BOTH_SILENT, 'signals': [intro]}
    validator = AdValidator(3600.0, _GAP_SEGMENTS, splice_veto_enabled=False)

    result = validator.validate([_outro_estimate()], audio_analysis=analysis)

    assert _spans(result) == [(792.6, 815.6), (815.6, 1002.8)]
    lead, cut = result.ads
    assert lead['hold_reason'] == HOLD_REASON_ESTIMATED_PATTERN
    assert lead['_estimated_remainder'] is True
    assert cut['validation']['decision'] == Decision.ACCEPT.value
    assert not cut.get('held_for_review')
    assert learning_bounds(cut) == (815.6, 995.1)


def test_partly_silent_remainder_is_held():
    analysis = _silence((792.7, 806.5), (995.2, 1002.7))
    validator = AdValidator(3600.0, _GAP_SEGMENTS, splice_veto_enabled=False)

    result = validator.validate([_outro_estimate()], audio_analysis=analysis)

    assert _spans(result) == [(792.6, 815.6), (815.6, 1002.8)]
    assert result.ads[0]['hold_reason'] == HOLD_REASON_ESTIMATED_PATTERN


def _remainder_with_silences(spans):
    ad = {'start': 90.0, 'end': 160.0, 'confidence': 0.95, 'reason': 'Acme read',
          'detection_stage': 'claude'}
    mark_distinct_merge(ad, {'start': 100.0, 'end': 160.0, 'confidence': 0.95,
                             'detection_stage': 'text_pattern', 'span_estimated': True,
                             'text_start': 100.0, 'text_end': 110.0,
                             'has_estimated_pattern_member': True})
    ad['start'], ad['end'] = 90.0, 170.0
    return AdValidator(3600.0, [{'start': 90.0, 'end': 160.0, 'text': 'Acme read'}],
                       splice_veto_enabled=False).validate(
        [ad], audio_analysis=_silence(*spans))


def test_sparse_silence_is_not_a_silent_remainder():
    # 0.3 s of silence every 0.8 s across the 10 s remainder, about 39%.
    spans = [(160.0 + i * 0.8, 160.3 + i * 0.8) for i in range(13)]
    assert _spans(_remainder_with_silences(spans)) == [(90.0, 160.0), (160.0, 170.0)]


def test_near_continuous_silence_is_a_silent_remainder():
    assert _spans(_remainder_with_silences([(160.0, 164.9), (165.1, 170.0)])) == [
        (90.0, 170.0)]


def _measured_with_estimate(lo, hi, confidence, reason, est_lo, est_hi, **kwargs):
    """A measured claude read merged with an auto pattern estimate reaching est_lo-est_hi."""
    ad = {'start': lo, 'end': hi, 'confidence': confidence, 'reason': reason,
          'detection_stage': 'claude'}
    text_lo = max(lo, est_lo)
    mark_distinct_merge(ad, {'start': est_lo, 'end': est_hi, 'confidence': 0.95,
                             'detection_stage': 'text_pattern', 'span_estimated': True,
                             'text_start': text_lo, 'text_end': text_lo + 10.0,
                             'has_estimated_pattern_member': True})
    ad['start'], ad['end'] = min(lo, est_lo), max(hi, est_hi)
    validator = AdValidator(3600.0, [{'start': lo, 'end': hi, 'text': 'a read'}],
                            splice_veto_enabled=False, **kwargs)
    return validator, ad


def test_absorbing_a_leading_silence_keeps_the_measured_decision():
    # At 545 s the position boost lifts 0.82 to 0.92, over the long-ad override; at 525 s
    # it gives 0.87 and a 475 s span would be held for max_duration.
    validator, ad = _measured_with_estimate(545.0, 1000.0, 0.82, 'Paid read',
                                            525.0, 1000.0)
    validator.segments = [{'start': 545.0, 'end': 1000.0,
                           'text': 'this episode is brought to you by Acme use promo code SHOW'}]

    result = validator.validate([ad], audio_analysis=_silence((525.0, 545.0)))

    assert _spans(result) == [(525.0, 1000.0)]
    assert result.ads[0]['validation']['decision'] == Decision.ACCEPT.value
    assert learning_bounds(result.ads[0]) == (545.0, 1000.0)


def test_silence_is_absorbed_past_the_confirmed_limit():
    validator, ad = _measured_with_estimate(1000.0, 1850.0, 0.95, 'Acme sponsor read',
                                            1840.0, 1950.0)

    result = validator.validate([ad], audio_analysis=_silence((1850.0, 1950.0)))

    assert _spans(result) == [(1000.0, 1950.0)]
    assert result.ads[0]['validation']['decision'] == Decision.ACCEPT.value
    assert not result.ads[0].get('held_for_review')
    assert result.ads[0]['silent_absorbed_spans'] == [{'start': 1850.0, 'end': 1950.0}]


def test_revalidated_absorbed_silence_does_not_count_toward_duration():
    validator, ad = _measured_with_estimate(1000.0, 1850.0, 0.95, 'Acme sponsor read',
                                            1840.0, 1950.0)
    cut = validator.validate([ad], audio_analysis=_silence((1850.0, 1950.0))).ads[0]
    saved = json.loads(json.dumps({k: v for k, v in cut.items() if k != 'validation'}))

    again = validator.validate([saved]).ads[0]

    assert (again['start'], again['end']) == (1000.0, 1950.0)
    assert again['validation']['decision'] == Decision.ACCEPT.value
    # Duration checks see the 850 s measured read, not the 950 s cut.
    assert not any('950.0s' in f for f in again['validation']['flags'])
    assert again.get('hold_reason') is None


def test_absorbed_silence_is_clipped_with_a_carved_fragment():
    marker = {'start': 1000.0, 'end': 1950.0,
              'silent_absorbed_spans': [{'start': 1850.0, 'end': 1950.0}]}
    assert carve_fragment(marker, 1000.0, 1900.0)['silent_absorbed_spans'] == [
        {'start': 1850.0, 'end': 1900.0}]
    assert 'silent_absorbed_spans' not in carve_fragment(marker, 1000.0, 1800.0)


def test_silence_is_absorbed_past_the_base_limit_after_a_vague_reason():
    validator, ad = _measured_with_estimate(1500.0, 1790.0, 0.92, 'possible ad',
                                            1780.0, 1805.0)

    result = validator.validate([ad], audio_analysis=_silence((1790.0, 1805.0)))

    assert _spans(result) == [(1500.0, 1805.0)]
    assert result.ads[0]['validation']['decision'] == Decision.ACCEPT.value


def test_override_does_not_block_absorption():
    validator = AdValidator(3600.0, _GAP_SEGMENTS, splice_veto_enabled=False,
                            max_ad_duration_override=200.0)

    result = validator.validate([_outro_estimate()], audio_analysis=_BOTH_SILENT)

    assert _spans(result) == [(792.6, 1002.8)]
    assert result.ads[0]['validation']['decision'] == Decision.ACCEPT.value
    assert not result.ads[0].get('held_for_review')


def test_silent_remainders_are_held_when_the_measured_cut_is_not_accepted(caplog):
    # A vague reason drops 0.85 below the 0.80 cut threshold, so the measured cut is REVIEW.
    validator, ad = _measured_with_estimate(545.0, 1000.0, 0.85, 'possible ad',
                                            525.0, 1020.0)

    with caplog.at_level(logging.INFO, logger='ad_validator'):
        result = validator.validate(
            [ad], audio_analysis=_silence((525.0, 545.0), (1000.0, 1020.0)))

    assert _spans(result) == [(525.0, 545.0), (545.0, 1000.0), (1000.0, 1020.0)]
    lead, cut, tail = result.ads
    assert cut['validation']['decision'] == Decision.REVIEW.value
    assert lead['hold_reason'] == tail['hold_reason'] == HOLD_REASON_ESTIMATED_PATTERN
    assert 'silent_absorbed_spans' not in cut
    assert not any(r.message.startswith('Cut silent') for r in caplog.records)


def test_silent_remainder_flags_do_not_return_on_revalidation():
    validator = AdValidator(3600.0, _GAP_SEGMENTS, splice_veto_enabled=False)
    cut = validator.validate([_outro_estimate()], audio_analysis=_BOTH_SILENT).ads[0]
    assert learning_bounds(cut) == (815.6, 995.1)
    saved = json.loads(json.dumps({k: v for k, v in cut.items() if k != 'validation'}))

    again = AdValidator(3600.0, _GAP_SEGMENTS, splice_veto_enabled=False).validate(
        [saved], audio_analysis=_BOTH_SILENT).ads[0]

    assert not any('Silent estimated remainder' in f for f in again['validation']['flags'])


def test_long_silent_remainder_is_cut():
    validator = AdValidator(3600.0, _GAP_SEGMENTS, splice_veto_enabled=False)

    result = validator.validate([_outro_estimate(start=770.6)],
                                audio_analysis=_silence((770.6, 815.6), (995.1, 1002.8)))

    assert _spans(result) == [(770.6, 1002.8)]
    assert result.ads[0]['validation']['decision'] == Decision.ACCEPT.value
    assert 'INFO: Silent estimated remainder cut with the ad (45.0s)' in (
        result.ads[0]['validation']['flags'])


def test_untranscribed_remainder_without_audio_analysis_is_held():
    validator = AdValidator(3600.0, _GAP_SEGMENTS, splice_veto_enabled=False)

    result = validator.validate([_outro_estimate()])

    assert _spans(result) == [(792.6, 815.6), (815.6, 995.1), (995.1, 1002.8)]


def test_silent_remainder_over_user_rejection_is_held():
    validator = AdValidator(3600.0, _GAP_SEGMENTS, splice_veto_enabled=False,
                            false_positive_corrections=[{'start': 790.0, 'end': 800.0}])

    result = validator.validate([_outro_estimate()], audio_analysis=_BOTH_SILENT)

    assert _spans(result)[0] == (792.6, 815.6)
    assert result.ads[0]['_estimated_remainder'] is True
    assert _spans(result)[-1] == (815.6, 1002.8)


class TestAdjustmentClampWithoutBypass:
    """A boundary adjustment clamps and accepts, but keeps the reviewer in
    the loop: its stored bounds can go stale on a drifting DAI timeline."""

    def test_adjustment_accepts_without_user_confirmed_flag(self):
        validator = AdValidator(
            episode_duration=600.0,
            segments=[],
            confirmed_corrections=[{
                'start': 100.0, 'end': 200.0,
                'confirmed_span': {'start': 130.0, 'end': 200.0},
                'correction_type': 'boundary_adjustment',
            }],
        )

        out = validator.validate(
            [{'start': 100.0, 'end': 200.0, 'confidence': 0.9,
              'reason': 'redetected ad'}]).ads[0]

        assert out['start'] == 130.0
        assert out['end'] == 200.0
        assert out['validation']['decision'] == Decision.ACCEPT.value
        assert 'user_confirmed' not in out['validation']

    def test_confirm_still_grants_the_bypass(self):
        validator = AdValidator(
            episode_duration=600.0,
            segments=[],
            confirmed_corrections=[{
                'start': 100.0, 'end': 200.0,
                'confirmed_span': {'start': 130.0, 'end': 200.0},
                'correction_type': 'confirm',
            }],
        )

        out = validator.validate(
            [{'start': 100.0, 'end': 200.0, 'confidence': 0.9,
              'reason': 'redetected ad'}]).ads[0]

        assert out['validation']['user_confirmed'] is True


class TestClampResidueValidatesSeparately:
    """Audio beyond both the reviewed bounds and the approved span is new
    territory: it validates as its own marker instead of vanishing."""

    def test_new_territory_past_the_confirm_gets_its_own_marker(self):
        validator = AdValidator(
            episode_duration=600.0,
            segments=[],
            confirmed_corrections=[{
                'start': 100.0, 'end': 200.0,
                'confirmed_span': {'start': 130.0, 'end': 200.0},
            }],
        )

        result = validator.validate(
            [{'start': 100.0, 'end': 240.0, 'confidence': 0.95,
              'reason': 'redetected ad plus a new back-to-back ad'}])

        spans = sorted((ad['start'], ad['end']) for ad in result.ads)
        assert (130.0, 200.0) in spans
        assert (200.0, 240.0) in spans
        residue = next(ad for ad in result.ads if ad['start'] == 200.0)
        assert 'beyond reviewed bounds' in residue['reason']
        # High confidence: the new ad is cut on its own merits.
        assert residue['validation']['decision'] == Decision.ACCEPT.value
        # The trimmed-out region 100-130 stays dropped.
        assert (100.0, 130.0) not in spans

    def test_residue_drops_the_parents_merge_bookkeeping(self):
        # The residue is narrower than the span those records describe.
        validator = AdValidator(
            episode_duration=600.0,
            segments=[],
            confirmed_corrections=[{
                'start': 100.0, 'end': 200.0,
                'confirmed_span': {'start': 130.0, 'end': 200.0},
            }],
        )

        result = validator.validate(
            [{'start': 100.0, 'end': 240.0, 'confidence': 0.95,
              'reason': 'redetected ad plus a new back-to-back ad',
              'merged_distinct_ads': True,
              'merged_protected_start': 100.0, 'merged_protected_end': 240.0,
              'merged_member_spans': [
                  {'start': 100.0, 'end': 200.0, 'stage': 'claude'}]}])

        residue = next(ad for ad in result.ads if ad['start'] == 200.0)
        assert not residue.keys() & {
            'merged_distinct_ads', 'merged_protected_start',
            'merged_protected_end', 'merged_member_spans'}

    def test_clamp_to_the_approved_span_narrows_the_merge_records(self):
        validator = AdValidator(
            episode_duration=600.0,
            segments=[],
            confirmed_corrections=[{
                'start': 100.0, 'end': 300.0,
                'confirmed_span': {'start': 100.0, 'end': 150.0},
            }],
        )

        out = validator.validate(
            [{'start': 100.0, 'end': 300.0, 'confidence': 0.9,
              'reason': 'redetected merged ad',
              'merged_distinct_ads': True,
              'merged_protected_start': 100.0, 'merged_protected_end': 300.0,
              'merged_member_spans': [
                  {'start': 100.0, 'end': 150.0, 'stage': 'claude'},
                  {'start': 160.0, 'end': 300.0, 'stage': 'claude'}]}]).ads[0]

        assert (out['start'], out['end']) == (100.0, 150.0)
        assert out['merged_member_spans'] == [
            {'start': 100.0, 'end': 150.0, 'stage': 'claude'}]
        assert (out['merged_protected_start'],
                out['merged_protected_end']) == (100.0, 150.0)


class TestPlainConfirmMultiFragment:
    """A plain confirmation accepts distinct supported pieces once."""

    def test_both_fragments_of_a_plain_confirm_auto_accept(self):
        validator = AdValidator(
            episode_duration=600.0,
            segments=[],
            confirmed_corrections=[{'start': 100.0, 'end': 160.0}],
        )

        result = validator.validate([
            {'start': 100.0, 'end': 118.0, 'confidence': 0.4,
             'reason': 'First fragment'},
            {'start': 125.0, 'end': 160.0, 'confidence': 0.4,
             'reason': 'Second fragment'},
        ])

        assert result.accepted == 2
        assert result.rejected == 0
        assert all(ad['validation']['user_confirmed'] is True
                   for ad in result.ads)

    @pytest.mark.parametrize('reverse', [False, True])
    def test_overlapping_redetections_share_approval_once(self, reverse):
        validator = AdValidator(
            episode_duration=600.0, segments=[],
            confirmed_corrections=[{'start': 100.0, 'end': 180.0}],
        )
        candidates = [
            {'start': 99.55, 'end': 150.0, 'confidence': 0.95,
             'reason': 'First ad proposal'},
            {'start': 140.0, 'end': 190.0, 'confidence': 0.95,
             'reason': 'Overlapping ad proposal'},
        ]
        result = validator.validate(list(reversed(candidates)) if reverse
                                    else candidates)

        approved = [ad for ad in result.ads
                    if ad['validation'].get('user_confirmed')]
        assert [(ad['start'], ad['end']) for ad in approved] == [
            (100.0, 150.0), (150.0, 180.0)]
        assert any(ad['validation']['decision'] == Decision.REJECT.value
                   for ad in result.ads)

    @pytest.mark.parametrize('reverse', [False, True])
    def test_overlapping_redetections_preserve_approved_union(self, reverse):
        validator = AdValidator(
            episode_duration=600.0, segments=[],
            confirmed_corrections=[{'start': 100.0, 'end': 200.0}],
        )
        candidates = [
            {'start': 95.0, 'end': 150.0, 'confidence': 0.95,
             'reason': 'First ad proposal'},
            {'start': 140.0, 'end': 205.0, 'confidence': 0.95,
             'reason': 'Second ad proposal'},
        ]
        result = validator.validate(list(reversed(candidates)) if reverse
                                    else candidates)

        approved = [ad for ad in result.ads
                    if ad['validation'].get('user_confirmed')]
        assert [(ad['start'], ad['end']) for ad in approved] == [
            (100.0, 150.0), (150.0, 200.0)]

    def test_short_approved_continuation_is_not_lost(self):
        validator = AdValidator(
            episode_duration=600.0, segments=[],
            confirmed_corrections=[{'start': 100.0, 'end': 200.0}],
        )
        result = validator.validate([
            {'start': 95.0, 'end': 195.0, 'confidence': 0.95,
             'reason': 'First ad proposal'},
            {'start': 190.0, 'end': 205.0, 'confidence': 0.95,
             'reason': 'Second ad proposal'},
        ])

        approved = [ad for ad in result.ads
                    if ad['validation'].get('user_confirmed')]
        assert [(ad['start'], ad['end']) for ad in approved] == [
            (100.0, 195.0), (195.0, 200.0)]

    @pytest.mark.parametrize('reverse', [False, True])
    def test_disjoint_redetections_keep_unseen_gap(self, reverse):
        validator = AdValidator(
            episode_duration=600.0, segments=[],
            confirmed_corrections=[{'start': 100.0, 'end': 180.0}],
        )
        candidates = [
            {'start': 99.55, 'end': 130.0, 'confidence': 0.95,
             'reason': 'First ad fragment'},
            {'start': 150.0, 'end': 190.0, 'confidence': 0.95,
             'reason': 'Second ad fragment'},
        ]
        result = validator.validate(list(reversed(candidates)) if reverse
                                    else candidates)

        approved = [ad for ad in result.ads
                    if ad['validation'].get('user_confirmed')]
        assert [(ad['start'], ad['end']) for ad in approved] == [
            (100.0, 130.0), (150.0, 180.0)]


class TestSponsorConfirmedIsEvidenceNotProse:
    """The duration allowance takes any confirmation, including the detection model's own reason; the
    stored sponsor_confirmed flag is read by the reviewer's reject floor, where one model's prose
    cannot outrank the other model's verdict."""

    def _validator(self, transcript):
        from utils.text import word_boundary_re
        segments = [{'start': 0.0, 'end': 60.0, 'text': transcript}]
        v = AdValidator(3600.0, segments, episode_description='')
        v._description_sponsor_re = word_boundary_re({'acme'})
        return v

    def _ad(self, reason):
        return {'start': 0.0, 'end': 60.0, 'confidence': 0.9, 'reason': reason}

    def test_a_reason_only_match_still_lifts_the_duration_ceiling(self):
        v = self._validator('nothing promotional in this stretch at all')
        ad = self._ad('Acme read, host delivered')

        assert v._sponsor_confirmation_source(ad) == 'reason'

    def test_a_reason_only_match_is_not_stored_as_confirmed(self):
        v = self._validator('nothing promotional in this stretch at all')
        ad = v._validate_ad(self._ad('Acme read, host delivered'))

        assert ad['validation']['sponsor_confirmed'] is False

    def test_a_transcript_match_is_stored_as_confirmed(self):
        v = self._validator('go to Acme dot com for twenty percent off')
        ad = v._validate_ad(self._ad('sponsor read'))

        assert ad['validation']['sponsor_confirmed'] is True


def _reviewer_reject(start=300.0, end=330.0, was_cut=True):
    return {'start': start, 'end': end, 'confidence': 0.97, 'reason': 'Acme sponsor read',
            'detection_stage': 'claude', 'was_cut': was_cut, 'source': 'reviewer',
            'reviewer_verdict': 'reject'}


def test_validator_preserves_standing_reviewer_reject():
    result = AdValidator(episode_duration=3600.0).validate([_reviewer_reject()])

    ad = result.ads[0]
    assert ad['validation']['decision'] == Decision.REJECT.value
    assert 'reviewer_reject_preserved' in ad['validation']['flags']
    assert not ad.get('held_for_review')
    assert ad['_reviewer_rejected'] is True
    assert result.rejected == 1


def test_validator_user_confirm_lifts_reviewer_reject():
    confirmed = [{'start': 300.0, 'end': 330.0, 'correction_type': 'confirm'}]
    ad = AdValidator(episode_duration=3600.0, confirmed_corrections=confirmed).validate(
        [_reviewer_reject()]).ads[0]

    assert ad['validation']['decision'] == Decision.ACCEPT.value
    assert ad['validation']['user_confirmed'] is True
    assert '_reviewer_rejected' not in ad


def test_validator_auto_filed_confirm_does_not_lift_reviewer_reject():
    confirmed = [{'start': 300.0, 'end': 330.0, 'correction_type': 'confirm',
                  'auto_filed': True}]
    ad = AdValidator(episode_duration=3600.0, confirmed_corrections=confirmed).validate(
        [_reviewer_reject()]).ads[0]

    assert ad['validation']['decision'] == Decision.REJECT.value
    assert not ad['validation'].get('user_confirmed')
    assert 'reviewer_reject_preserved' in ad['validation']['flags']


def test_reviewer_reject_does_not_merge_with_neighbor_cut():
    neighbor = {'start': 270.0, 'end': 298.0, 'confidence': 0.95,
                'reason': 'Acme promo', 'detection_stage': 'claude', 'was_cut': True}
    ads = AdValidator(episode_duration=3600.0).validate(
        [neighbor, _reviewer_reject(start=300.0)]).ads

    assert [(a['start'], a['end']) for a in ads] == [(270.0, 298.0), (300.0, 330.0)]
    assert ads[1]['validation']['decision'] == Decision.REJECT.value


def test_fresh_detections_never_stamped():
    fresh = [
        {'start': 100.0, 'end': 160.0, 'confidence': 0.95, 'reason': 'Acme sponsor read',
         'detection_stage': 'claude'},
        {'start': 400.0, 'end': 430.0, 'confidence': 0.4, 'reason': 'possible promo',
         'detection_stage': 'claude'},
    ]
    ads = AdValidator(episode_duration=3600.0).validate(fresh).ads

    assert all('_reviewer_rejected' not in a for a in ads)
    assert all('reviewer_reject_preserved' not in a['validation']['flags'] for a in ads)


class TestTranscriptDifferentialEvidence:
    """Upstream transcript gaps corroborate overlapping ads; a lone gap marker stays held."""

    CHAT = "and that's how we ended up moving the studio across town last spring"
    ECHO = 'DAI transition pair and volume anomaly indicate ad boundary'

    def _span(self, start=1250.0, end=1300.0, offset_confirmed=False):
        return {'start': start, 'end': end, 'words': 120,
                'offset_confirmed': offset_confirmed, 'text_preview': ''}

    def _validate(self, ad, spans, segments=None, analysis=None, duration=3600.0):
        segments = segments if segments is not None else [
            {'start': 1250.0, 'end': 1300.0, 'text': self.CHAT}]
        validator = AdValidator(duration, segments, episode_description='',
                                transcript_spans=spans)
        return validator.validate([ad], audio_analysis=analysis).ads[0]

    def _llm_ad(self, start=1250.0, end=1300.0):
        return {'start': start, 'end': end, 'confidence': 0.95, 'reason': self.ECHO,
                'detection_stage': 'claude'}

    def _stage_marker(self, start=1250.0, end=1300.0):
        return {'start': start, 'end': end, 'confidence': 0.75, 'sponsor': None,
                'reason': 'Upstream transcript omits this span',
                'detection_stage': 'transcript_differential', 'category': 'sponsor',
                'held_for_review': True, 'was_cut': False,
                'hold_reason': HOLD_REASON_TRANSCRIPT_DIFFERENTIAL,
                'transcript_differential_uncorroborated': True,
                'transcript_span': {'start': start, 'end': end}}

    def test_llm_ad_without_span_is_held_by_rule_7(self):
        ad = self._validate(self._llm_ad(), [])
        assert ad.get('hold_reason') == 'no_transcript_evidence'
        assert 'corroborated_by' not in ad

    @pytest.mark.parametrize('offset_confirmed', [False, True])
    def test_llm_ad_overlapping_span_is_corroborated_and_passes_rule_7(self, offset_confirmed):
        ad = self._validate(self._llm_ad(),
                            [self._span(1255.0, 1300.0, offset_confirmed=offset_confirmed)])
        assert ad['corroborated_by'] == 'transcript_differential'
        assert ad['transcript_corroborated'] is True
        assert ad['validation']['decision'] == Decision.ACCEPT.value
        assert not ad.get('held_for_review')

    def test_span_covering_under_half_the_ad_does_not_corroborate(self):
        ad = self._validate(self._llm_ad(), [self._span(1280.0, 1300.0)])
        assert 'corroborated_by' not in ad
        assert ad.get('hold_reason') == 'no_transcript_evidence'

    @pytest.mark.parametrize('offset_confirmed', [False, True])
    def test_uncorroborated_stage_marker_stays_held(self, offset_confirmed):
        ad = self._validate(self._stage_marker(),
                            [self._span(offset_confirmed=offset_confirmed)])
        assert ad['validation']['decision'] == Decision.REVIEW.value
        assert ad['held_for_review'] is True
        assert ad['hold_reason'] == HOLD_REASON_TRANSCRIPT_DIFFERENTIAL
        assert 'corroborated_by' not in ad

    def test_stage_marker_without_the_flag_stays_held(self):
        marker = self._stage_marker()
        for key in ('held_for_review', 'was_cut', 'hold_reason',
                    'transcript_differential_uncorroborated'):
            marker.pop(key)
        ad = self._validate(marker, [self._span()])
        assert ad['hold_reason'] == HOLD_REASON_TRANSCRIPT_DIFFERENTIAL

    def test_span_releases_rule_5_differential_hold(self):
        diff = {'start': 1250.0, 'end': 1300.0, 'confidence': 0.95,
                'reason': 'Audio differs across fetches; no other ad signal',
                'detection_stage': 'dai_differential', 'held_for_review': True,
                'was_cut': False, 'hold_reason': 'differential_uncorroborated',
                'differential_uncorroborated': True}
        held = self._validate(dict(diff), [])
        assert held['hold_reason'] == 'differential_uncorroborated'
        released = self._validate(dict(diff), [self._span()])
        assert not released.get('held_for_review')
        assert released['corroborated_by'] == 'transcript_differential'

    def test_span_releases_rule_4_tail_hold(self):
        segments = [{'start': 10520.0, 'end': 10557.6,
                     'text': 'So that is our show for this week everybody.'}]
        tail = {'start': 10557.6, 'end': 10600.0, 'confidence': 0.75,
                'reason': 'VAD gap at episode tail', 'detection_stage': 'vad_gap',
                'sponsor': None}
        held = self._validate(dict(tail), [], segments=segments, duration=10600.0)
        assert held['hold_reason'] == HOLD_REASON_UNCORROBORATED_TAIL
        released = self._validate(dict(tail), [self._span(10560.0, 10600.0)],
                                  segments=segments, duration=10600.0)
        assert not released.get('held_for_review')
        assert released['corroborated_by'] == 'transcript_differential'

    def test_existing_vad_gap_corroboration_is_kept(self):
        segments = [{'start': 10520.0, 'end': 10557.6,
                     'text': 'So that is our show for this week everybody.'}]
        tail = {'start': 10557.6, 'end': 10600.0, 'confidence': 0.75,
                'reason': 'VAD gap at episode tail', 'detection_stage': 'vad_gap',
                'sponsor': None}
        analysis = {'signals': [{'start': 10557.4, 'end': 10599.6,
                                 'signal_type': 'dai_transition_pair'}]}
        ad = self._validate(tail, [self._span(10560.0, 10600.0)], segments=segments,
                            analysis=analysis, duration=10600.0)
        assert ad['corroborated_by'] == 'transition_pair'
        assert ad['transcript_corroborated'] is True

    @pytest.mark.parametrize('confidence,offset_confirmed,expected_boost', [
        (0.6, False, 0.1), (0.6, True, 0.15)])
    def test_corroboration_raises_adjusted_confidence(self, confidence, offset_confirmed,
                                                      expected_boost):
        base = self._validate(dict(self._llm_ad(), confidence=confidence), [])
        boosted = self._validate(dict(self._llm_ad(), confidence=confidence),
                                 [self._span(offset_confirmed=offset_confirmed)])
        before = base['validation']['adjusted_confidence']
        assert boosted['validation']['adjusted_confidence'] == pytest.approx(
            min(0.95, before + expected_boost), abs=1e-3)

    def test_corroboration_boost_is_capped_and_never_lowers(self):
        capped = self._validate(dict(self._llm_ad(), confidence=0.9),
                                [self._span(offset_confirmed=True)])
        assert capped['validation']['adjusted_confidence'] <= 0.95
        base = self._validate(dict(self._llm_ad(), confidence=1.0), [])
        high = self._validate(dict(self._llm_ad(), confidence=1.0), [self._span()])
        assert (high['validation']['adjusted_confidence']
                == base['validation']['adjusted_confidence'])


def test_duration_estimated_edge_is_held_even_for_a_defined_pattern():
    # A user pattern's intro match: the end is start + avg_duration, not a measured edge.
    estimated = {'start': 600.0, 'end': 690.0, 'confidence': 0.9,
                 'reason': 'Acme (pattern #7, intro match)', 'sponsor': 'Acme',
                 'detection_stage': 'text_pattern', 'pattern_id': 7, 'pattern_defined': True,
                 'span_estimated': True, 'text_start': 600.0, 'text_end': 606.0}
    (held,) = AdValidator(3600.0, [], splice_veto_enabled=False).validate([estimated]).ads
    assert held['validation']['decision'] == Decision.REVIEW.value
    assert held['hold_reason'] == HOLD_REASON_ESTIMATED_PATTERN


def test_segment_alignment_is_computed_once_per_segment_across_members(monkeypatch):
    import ad_validator
    import text_pattern_matcher
    calls = []
    real = text_pattern_matcher.align_segment_words
    monkeypatch.setattr(text_pattern_matcher, 'align_segment_words',
                        lambda seg: calls.append(seg['text']) or real(seg))
    segments = [{'start': i * 10.0, 'end': i * 10.0 + 10.0, 'text': f'segment {i}',
                 'words': [{'word': 'segment', 'start': i * 10.0, 'end': i * 10.0 + 5.0},
                           {'word': f' {i}', 'start': i * 10.0 + 5.0, 'end': i * 10.0 + 10.0}]}
                for i in range(6)]
    validator = ad_validator.AdValidator(episode_duration=100.0, segments=segments,
                                         splice_veto_enabled=False)
    members = [{'start': 0.0, 'end': 30.0, 'span_estimated': True},
               {'start': 10.0, 'end': 40.0, 'span_estimated': True},
               {'start': 0.0, 'end': 60.0, 'span_estimated': True}]
    assert not any(validator._pattern_member_unmeasured(m) for m in members)
    assert sorted(calls) == sorted(f'segment {i}' for i in range(6))


def _one_edge_marker(**extra):
    """A closing-line-only pattern match: the span is just the phrase, the start is open."""
    return {'start': 78.48, 'end': 83.84, 'confidence': 0.9, 'sponsor': 'Acme',
            'reason': 'Acme (pattern #7, closing line "visit acme dot example" 81%)',
            'detection_stage': 'text_pattern', 'pattern_id': 7,
            'pattern_open_edge': 'start', **extra}


def _validate_one(ad):
    return AdValidator(3600.0, [], splice_veto_enabled=False).validate([ad]).ads[0]


def test_short_one_edge_match_is_held_for_review_not_rejected():
    ad = _validate_one(_one_edge_marker())
    flags = ad['validation']['flags']
    assert ad['validation']['decision'] == Decision.REVIEW.value
    assert ad['held_for_review'] is True
    assert ad['hold_reason'] == HOLD_REASON_ESTIMATED_PATTERN
    assert not any(f.startswith('ERROR') for f in flags)
    assert any('Very short' in f for f in flags)
    assert ad['pattern_open_edge'] == 'start'


def test_short_one_edge_match_below_the_cut_threshold_is_rejected():
    ad = _validate_one(_one_edge_marker(confidence=0.6))
    assert ad['validation']['adjusted_confidence'] == pytest.approx(0.7)
    assert ad['validation']['decision'] == Decision.REJECT.value
    assert not ad.get('held_for_review')


def test_short_one_edge_match_with_a_second_error_is_rejected():
    validator = AdValidator(3600.0, [], splice_veto_enabled=False,
                            false_positive_corrections=[{'start': 78.0, 'end': 84.0}])
    ad = validator.validate([_one_edge_marker(confidence=0.97)]).ads[0]
    assert ad['validation']['decision'] == Decision.REJECT.value
    assert not ad.get('held_for_review')


def test_short_llm_marker_is_still_rejected():
    ad = _validate_one({'start': 78.48, 'end': 83.84, 'confidence': 0.95,
                        'reason': 'Acme sponsor read', 'sponsor': 'Acme',
                        'detection_stage': 'claude'})
    assert ad['validation']['decision'] == Decision.REJECT.value
    assert not ad.get('held_for_review')


def test_short_text_pattern_marker_without_an_open_edge_is_still_rejected():
    marker = _one_edge_marker()
    del marker['pattern_open_edge']
    assert _validate_one(marker)['validation']['decision'] == Decision.REJECT.value


def test_long_enough_one_edge_marker_is_judged_normally():
    ad = _validate_one(_one_edge_marker(start=50.0, end=83.84))
    assert ad['validation']['decision'] == Decision.ACCEPT.value
    assert not ad.get('held_for_review')
