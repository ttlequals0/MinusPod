"""Cut summary line appended to served descriptions."""
import pytest

from tests.app_bootstrap import bootstrap

bootstrap('cut_summary_test_')

from cut_summary import append_cut_summary, format_cut_summary  # noqa: E402


def test_missing_result_gives_no_line():
    assert format_cut_summary(None, 100, 90) == ''
    assert format_cut_summary(2, None, 90) == ''
    assert format_cut_summary(2, 100, None) == ''


def test_zero_ads_says_no_ads_removed():
    assert format_cut_summary(0, 100, 100) == '<p>No ads removed</p>'


def test_single_ad_is_singular():
    assert format_cut_summary(1, 1000, 955) == '<p>1 ad removed (0:45)</p>'


@pytest.mark.parametrize('stats,expected', [
    ((3, 3000, 2748), '<p>3 ads removed (4:12)</p>'),
    ((2, 7200, 3538), '<p>2 ads removed (1:01:02)</p>'),
    ((2, 100, 99.4), '<p>2 ads removed (0:01)</p>'),
])
def test_many_ads_and_hour_format(stats, expected):
    assert format_cut_summary(*stats) == expected


def test_zero_seconds_with_ads_drops_the_duration():
    assert format_cut_summary(2, 100, 100) == '<p>2 ads removed</p>'
    assert format_cut_summary(2, 100, 120) == '<p>2 ads removed</p>'


def test_append_joins_with_blank_line():
    summary = format_cut_summary(0, 10, 10)
    assert append_cut_summary('<p>Notes</p>', summary) == '<p>Notes</p>\n\n<p>No ads removed</p>'
    assert append_cut_summary(None, summary) == '<p>No ads removed</p>'
