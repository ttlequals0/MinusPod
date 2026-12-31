"""Processing summary block appended to served descriptions."""
import pytest

from tests.app_bootstrap import bootstrap

bootstrap('processing_summary_test_')

from config import PROCESSING_MODE_LABELS  # noqa: E402
from processing_summary import format_processing_summary  # noqa: E402


def test_missing_result_and_no_mode_gives_no_block():
    assert format_processing_summary(2, None, 90) == ''
    assert format_processing_summary(2, 100, None) == ''


def test_zero_ads_says_no_ads_removed():
    assert format_processing_summary(0, 100, 100) == '<p>No ads removed</p>'


def test_single_ad_is_singular():
    assert format_processing_summary(1, 1000, 955) == '<p>1 ad removed (45s)</p>'


@pytest.mark.parametrize('stats,expected', [
    ((3, 3000, 2748), '<p>3 ads removed (4m 12s)</p>'),
    ((2, 7200, 3538), '<p>2 ads removed (1h 1m 2s)</p>'),
    ((2, 100, 99.4), '<p>2 ads removed (1s)</p>'),
    ((1, 120, 60), '<p>1 ad removed (1m)</p>'),
    ((2, 7200, 3600), '<p>2 ads removed (1h)</p>'),
    ((2, 7200, 3595), '<p>2 ads removed (1h 5s)</p>'),
    ((2, 7200, 3540), '<p>2 ads removed (1h 1m)</p>'),
])
def test_many_ads_and_hour_format(stats, expected):
    assert format_processing_summary(*stats) == expected


@pytest.mark.parametrize('stats', [
    (1, 1000, 955),
    (3, 3000, 2748),
    (2, 7200, 3538),
])
def test_cut_line_contains_no_colon(stats):
    assert ':' not in format_processing_summary(*stats)


def test_zero_seconds_with_ads_drops_the_duration():
    assert format_processing_summary(2, 100, 100) == '<p>2 ads removed</p>'
    assert format_processing_summary(2, 100, 120) == '<p>2 ads removed</p>'


@pytest.mark.parametrize('mode,label', [
    ('standard', 'Standard'), ('keep_content', 'Keep content only'), ('cue_only', 'Cue-only'),
    ('sponsorblock', 'SponsorBlock'),
])
def test_cut_modes_get_both_lines(mode, label):
    assert format_processing_summary(3, 3000, 2748, mode) == f'<p>3 ads removed (4m 12s)<br>Mode: {label}</p>'
    assert format_processing_summary(0, 100, 100, mode) == f'<p>No ads removed<br>Mode: {label}</p>'


def test_passthrough_gets_the_mode_line_only():
    assert format_processing_summary(0, 100, 100, 'passthrough') == '<p>Mode: Pass-through</p>'
    assert format_processing_summary(0, None, None, 'passthrough') == '<p>Mode: Pass-through</p>'


def test_skip_detection_without_cuts_gets_the_mode_line_only():
    assert format_processing_summary(0, 100, 100, 'skip_detection') == '<p>Mode: Transcript and chapters only</p>'


def test_skip_detection_with_trim_cuts_gets_both_lines():
    assert format_processing_summary(1, 100, 90, 'skip_detection') == (
        '<p>1 ad removed (10s)<br>Mode: Transcript and chapters only</p>')


def test_mode_line_alone_needs_no_durations():
    assert format_processing_summary(0, None, None, 'standard') == '<p>Mode: Standard</p>'


def test_unknown_mode_is_ignored():
    assert format_processing_summary(0, 100, 100, 'bogus') == '<p>No ads removed</p>'


def test_every_label_is_ascii_and_distinct():
    labels = list(PROCESSING_MODE_LABELS.values())
    assert len(set(labels)) == len(labels) and all(label.isascii() for label in labels)
