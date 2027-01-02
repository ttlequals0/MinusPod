"""The one check every path that writes a rollup row calls."""
import pytest

from database.listening_sessions import ListeningSessionMixin
from listening_sessions import MAX_ROLLUP_COUNT, MAX_ROLLUP_ROWS, check_rollup_row, rollup_time_bound

FIGURES = {'listened_ms': 5000, 'saved_by_speed_ms': 0, 'saved_by_trimming_ms': 0, 'skipped_ms': 0,
           'saved_by_ad_cuts_ms': 0, 'sessions': 1, 'episodes_finished': 0}


def test_a_good_row_passes_and_the_bounds_fit_in_63_bits():
    check_rollup_row('2026-02', 0b1111111111111111111111111111, FIGURES)
    assert MAX_ROLLUP_ROWS * max(rollup_time_bound(31), MAX_ROLLUP_COUNT) < 2 ** 63


@pytest.mark.parametrize('month', ['0000-05', '2026-00', '2026-13', '2026-5', 'abcd-ef', '10000-01'])
def test_a_bad_month_is_rejected(month):
    with pytest.raises(ValueError):
        check_rollup_row(month, 0, FIGURES)


@pytest.mark.parametrize('month, mask', [('2026-02', 1 << 28), ('2024-02', 1 << 29), ('2026-04', 1 << 30), ('2026-01', 1 << 31),
                                         ('2026-01', -1)])
def test_a_mask_past_the_month_is_rejected(month, mask):
    with pytest.raises(ValueError):
        check_rollup_row(month, mask, FIGURES)


def test_the_last_day_of_the_month_is_allowed():
    check_rollup_row('2024-02', 1 << 28, FIGURES)
    check_rollup_row('2026-01', 1 << 30, FIGURES)


@pytest.mark.parametrize('name, value', [('listened_ms', rollup_time_bound(28) + 1), ('skipped_ms', -1),
                                         ('sessions', MAX_ROLLUP_COUNT + 1), ('episodes_finished', 2 ** 62)])
def test_a_figure_past_its_bound_is_rejected(name, value):
    with pytest.raises(ValueError):
        check_rollup_row('2026-02', 0, {**FIGURES, name: value})


def test_both_write_paths_call_the_check():
    bad = {'show_key': 'k', 'month': '2026-02', 'days_mask': 1 << 30, **FIGURES}
    with pytest.raises(ValueError):
        ListeningSessionMixin.listening_merge_rollups(None, [{
            'showKey': 'k', 'month': '2026-02', 'daysMask': 1 << 30, 'listenedMs': 1, 'savedBySpeedMs': 0,
            'savedByTrimmingMs': 0, 'skippedMs': 0, 'savedByAdCutsMs': 0, 'sessions': 1, 'episodesFinished': 0}],
            profile_id=1)
    from database.listening_stats import ListeningStatsMixin
    with pytest.raises(ValueError):
        ListeningStatsMixin.listening_add_rollups(ListeningStatsMixin(), None, [bad], profile_id=1, import_id='x')
