"""transcript_gaps: uncovered stretches between transcript segments."""
import random
import re
import time

import pytest

from utils.text import transcript_gaps, word_boundary_re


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
    assert word_boundary_re(['スクエアスペース']).search('今日のスポンサーはスクエアスペースです')
    assert word_boundary_re(['赞助商']).search('本期节目由赞助商提供')
    assert word_boundary_re(['สแควร์สเปซ']).search('วันนี้สปอนเซอร์คือสแควร์สเปซครับ')


def test_spaced_script_term_still_needs_word_boundaries():
    assert word_boundary_re(['Ramp']).search('Try Ramp today')
    assert word_boundary_re(['Ramp']).search('Try Ramp.')
    assert not word_boundary_re(['Ramp']).search('the cramped room')
    assert not word_boundary_re(['Ramp']).search('Rampart')


_ENGLISH_CASES = [
    'Try Ramp today', 'Try Ramp.', 'the cramped room', 'Rampart', 'Ramp', 'ramp ramp',
    'Ramp2', '2Ramp', 'Ramp_x', '_Ramp', "Ramp's deal", "the 'Ramp'", '(Ramp)', 'Ramp-based',
    'Yahoo! news', 'Yahoo!news', 'RAMP and Acme Cloud', 'Acme Cloudy', 'xAcme Cloud', '',
]


def _old_re(terms):
    ordered = sorted({t.strip() for t in terms if t and t.strip()}, key=len, reverse=True)
    return re.compile(
        r'(?<!\w)(?:' + '|'.join(re.escape(t) for t in ordered) + r')(?!\w)', re.IGNORECASE)


@pytest.mark.parametrize('terms', [['Ramp'], ['Yahoo!'], ['Acme', 'Acme Cloud'], ['Ramp', 'Yahoo!']])
@pytest.mark.parametrize('text', _ENGLISH_CASES)
def test_english_matches_equal_the_old_expression(terms, text):
    new = [m.span() for m in word_boundary_re(terms).finditer(text)]
    assert new == [m.span() for m in _old_re(terms).finditer(text)]


def test_latin_term_next_to_unspaced_script_matches():
    pattern = word_boundary_re(['Squarespace'])
    assert pattern.search('Squarespaceです').group() == 'Squarespace'
    assert pattern.search('はSquarespaceです').group() == 'Squarespace'
    assert not pattern.search('Squarespaces')
    assert not word_boundary_re(['Ramp']).search('cramp社')


def test_term_mixing_latin_and_unspaced_script_keeps_its_latin_edge():
    pattern = word_boundary_re(['Ramp社'])
    assert pattern.search('今日はRamp社です')
    assert pattern.search('Ramp社です')
    assert not pattern.search('cramp社')


def test_mixed_terms_each_get_their_own_treatment():
    pattern = word_boundary_re(['Ramp', 'スクエアスペース'])
    assert pattern.search('今日はスクエアスペースです')
    assert pattern.search('Try Ramp today')
    assert not pattern.search('the cramped room')


def test_longest_term_wins_across_edge_groups():
    pattern = word_boundary_re(['Ramp', 'Ramp社'])
    assert pattern.search('Ramp社').group() == 'Ramp社'
    assert pattern.search('今日はRamp社です').group() == 'Ramp社'
    assert pattern.search('Ramp です').group() == 'Ramp'


def _random_words(rng, count, length=(3, 9)):
    letters = 'abcdefghijklmnopqrstuvwxyz'
    return [''.join(rng.choice(letters) for _ in range(rng.randint(*length))) for _ in range(count)]


def _best_of_three(pattern, text):
    best = float('inf')
    for _ in range(3):
        start = time.perf_counter()
        for _ in pattern.finditer(text):
            pass
        best = min(best, time.perf_counter() - start)
    return best


def test_large_term_set_is_not_much_slower_than_the_old_expression():
    rng = random.Random(7)
    terms = _random_words(rng, 300)
    text = ' '.join(_random_words(rng, 10000))
    old = _best_of_three(_old_re(terms), text)
    new = _best_of_three(word_boundary_re(terms), text)
    assert new <= 3 * old + 0.05


def test_same_terms_return_the_same_compiled_pattern():
    assert word_boundary_re(['Acme Corp', 'acme']) is word_boundary_re(['acme', 'Acme Corp ', 'acme'])


def test_rebuild_over_unchanged_sponsor_rows_is_much_cheaper_the_second_time():
    from brand_matchers import compile_brand_matchers
    from utils.text import _compile_word_boundary

    rows = [{'name': f'Cachetest Brand {i}', 'aliases': '[]'} for i in range(300)]
    _compile_word_boundary.cache_clear()
    start = time.perf_counter()
    first = compile_brand_matchers(rows)
    cold = time.perf_counter() - start
    start = time.perf_counter()
    second = compile_brand_matchers(rows)
    warm = time.perf_counter() - start
    assert all(second[name] is first[name] for name in first)
    assert warm * 5 < cold
