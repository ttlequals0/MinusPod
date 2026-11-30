"""transcript_gaps: uncovered stretches between transcript segments."""
from utils.text import transcript_gaps


def _seg(start, end):
    return {'start': start, 'end': end, 'text': 'x'}


def test_gap_at_or_over_the_minimum_is_reported():
    segs = [_seg(0.0, 10.0), _seg(18.0, 20.0), _seg(25.0, 30.0)]
    assert transcript_gaps(segs, 8.0) == [(10.0, 18.0)]


def test_a_long_segment_covers_later_short_ones():
    # Running max of ends: the 0-100 segment covers the 10-20 to 40-50 pause.
    segs = [_seg(0.0, 100.0), _seg(10.0, 20.0), _seg(40.0, 50.0), _seg(120.0, 130.0)]
    assert transcript_gaps(segs, 8.0) == [(100.0, 120.0)]


def test_no_segments_no_gaps():
    assert transcript_gaps([], 8.0) == []
    assert transcript_gaps([_seg(0.0, 5.0)], 1.0) == []


def test_unspaced_script_term_matches_inside_a_sentence():
    from utils.text import word_boundary_re
    assert word_boundary_re(['スクエアスペース']).search('今日のスポンサーはスクエアスペースです')
    assert word_boundary_re(['赞助商']).search('本期节目由赞助商提供')
    assert word_boundary_re(['สแควร์สเปซ']).search('วันนี้สปอนเซอร์คือสแควร์สเปซครับ')


def test_spaced_script_term_still_needs_word_boundaries():
    from utils.text import word_boundary_re
    assert word_boundary_re(['Ramp']).search('Try Ramp today')
    assert word_boundary_re(['Ramp']).search('Try Ramp.')
    assert not word_boundary_re(['Ramp']).search('the cramped room')
    assert not word_boundary_re(['Ramp']).search('Rampart')


def test_spaced_only_pattern_is_unchanged():
    from utils.text import word_boundary_re
    assert word_boundary_re(['Acme', 'Acme Cloud']).pattern == (
        r'(?<!\w)(?:Acme\ Cloud|Acme)(?!\w)')


def test_mixed_terms_each_get_their_own_treatment():
    from utils.text import word_boundary_re
    pattern = word_boundary_re(['Ramp', 'スクエアスペース'])
    assert pattern.search('今日はスクエアスペースです')
    assert pattern.search('Try Ramp today')
    assert not pattern.search('the cramped room')
