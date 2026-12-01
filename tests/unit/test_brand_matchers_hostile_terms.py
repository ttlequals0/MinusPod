"""Sponsor names and aliases are untrusted: every matcher built from them stays literal and fast."""
import re
import time

import pytest

from brand_matchers import brand_match_candidates, count_brand_occurrences, find_foreign_sponsors
from ad_validator import _sponsor_name_re
from pattern_cleanup import _phrase_re
from split_planning import brand_mention_offsets
from sponsor_normalize import segment_category_for

import sponsor_service
from sponsor_service import SponsorService, has_brand_evidence, has_sponsorship_cue
from systemone.adapter import _matched_sponsor_for_span
from text_pattern_matcher import TextPatternMatcher
from utils.text import word_boundary_re

TIME_LIMIT_S = 10.0
METACHARACTER_NAMES = [
    '(a+)+$', 'a|b|c', '.*', '[unclosed', '(unclosed', '\\', '\\b', '(?i)x', '(?P<n>x)', '?', '+', '*',
    '{1,}', '^$', 'Acme (Pty) Ltd.', 'C++', 'Liquid I.V.', 'a.b', '$1', '\\1', '(?=x)', '[a-z]+',
]
HOSTILE_TEXT = ('(a+)+$ a|b|c .* [unclosed (unclosed \\ \\b (?i)x ? + * {1,} ^$ Acme (Pty) Ltd. C++ '
                'Liquid I.V. a.b $1 \\1 (?=x) [a-z]+ ' + 'a' * 1000 + '!')
LONG_ALIASES = [f'alias-{i}-' + 'x' * 40 for i in range(2000)]
LONG_NAME = 'a' * 5000 + '(a+)+$'
BACKTRACK_TEXT = 'a' * 5000 + '!'
# The domain and code finders scan text, not names, and are quadratic in one unbroken word; a stored
# pattern is capped near 3500 characters, so that is the length pinned here.
PATTERN_SIZED_TEXT = 'a' * 3500 + '!'


def _timed(fn, *args, **kwargs):
    start = time.perf_counter()
    result = fn(*args, **kwargs)
    elapsed = time.perf_counter() - start
    assert elapsed < TIME_LIMIT_S, f'{fn.__name__} took {elapsed:.2f}s'
    return result


@pytest.mark.parametrize('term', METACHARACTER_NAMES)
def test_word_boundary_re_matches_metacharacters_literally(term):
    pattern = _timed(word_boundary_re, [term])
    assert pattern is not None
    assert _timed(pattern.search, f'say {term} now') is not None
    assert pattern.search('nothing relevant here') is None


def test_word_boundary_re_does_not_treat_terms_as_regex():
    assert word_boundary_re(['a.c']).search('abc') is None
    assert word_boundary_re(['a|b']).search('a') is None
    assert word_boundary_re(['(a+)+$']).search('aaaa') is None


def test_word_boundary_re_all_metacharacters_together():
    pattern = _timed(word_boundary_re, METACHARACTER_NAMES)
    _timed(pattern.findall, HOSTILE_TEXT)
    _timed(pattern.findall, BACKTRACK_TEXT)


def test_word_boundary_re_very_long_alternation_and_name():
    pattern = _timed(word_boundary_re, LONG_ALIASES)
    assert pattern.search('x ' + LONG_ALIASES[-1] + ' y') is not None
    _timed(pattern.findall, BACKTRACK_TEXT)
    _timed(pattern.findall, ' '.join(LONG_ALIASES[:500]))
    long_name = _timed(word_boundary_re, [LONG_NAME])
    _timed(long_name.findall, BACKTRACK_TEXT)
    assert long_name.search(LONG_NAME) is not None


def test_sponsor_name_re_is_literal_and_fast():
    pattern = _sponsor_name_re('(a+)+$')
    assert pattern.search('a (a+)+$ b') is not None
    assert _timed(pattern.search, BACKTRACK_TEXT) is None
    _timed(_sponsor_name_re(LONG_NAME).search, BACKTRACK_TEXT)


@pytest.mark.parametrize('term', METACHARACTER_NAMES)
def test_has_sponsorship_cue_escapes_name(term):
    assert has_sponsorship_cue(term, f'This show is sponsored by {term} today.')
    assert _timed(has_sponsorship_cue, term, HOSTILE_TEXT) in (True, False)
    _timed(has_sponsorship_cue, LONG_NAME, 'sponsored by ' + BACKTRACK_TEXT)


def test_has_sponsorship_cue_name_is_not_a_regex():
    assert not has_sponsorship_cue('a.c', 'sponsored by abc')
    assert not has_sponsorship_cue('.*', 'sponsored by anything')


@pytest.mark.parametrize('term', METACHARACTER_NAMES)
def test_has_brand_evidence_survives_metacharacters(term):
    assert _timed(has_brand_evidence, term, HOSTILE_TEXT, [term, LONG_NAME]) in (True, False)


def test_has_brand_evidence_long_alias_list():
    _timed(has_brand_evidence, LONG_NAME, PATTERN_SIZED_TEXT, LONG_ALIASES)


def test_segment_category_for_literal_name_in_label():
    overrides = {name.lower(): 'sponsor' for name in METACHARACTER_NAMES if len(name) >= 3}
    overrides[LONG_NAME] = 'sponsor'
    assert _timed(segment_category_for, 'ad for c++ today', overrides) == 'sponsor'
    assert segment_category_for('a.b', {'a.c': 'x', 'abc': 'x'}) is None
    _timed(segment_category_for, BACKTRACK_TEXT, overrides)
    big = {f'name {i} ' + 'y' * 40: 'sponsor' for i in range(5000)}
    _timed(segment_category_for, BACKTRACK_TEXT, big)


def test_phrase_re_escapes_words():
    pattern = _phrase_re(['(a+)+$', '[x', 'C++'])
    assert pattern.search('say (a+)+$   [x c++ now') is not None
    assert _timed(pattern.search, BACKTRACK_TEXT) is None
    _timed(_phrase_re(['a'] * 2000).search, BACKTRACK_TEXT)


def _segments(text):
    return [{'start': 0.0, 'end': 10.0, 'text': text}]


@pytest.mark.parametrize('term', METACHARACTER_NAMES)
def test_brand_bearing_bounds_matches_literally(term):
    row = {'name': term, 'aliases': [LONG_NAME]}
    start, end = _timed(TextPatternMatcher._brand_bearing_bounds, None,
                        _segments(f'brought to you by {term} here'), 0.0, 10.0, row)
    assert (start, end) in ((0.0, 10.0), (None, None))


def test_brand_bearing_bounds_long_alias_alternation():
    row = {'name': 'Acme', 'aliases': LONG_ALIASES}
    found = _timed(TextPatternMatcher._brand_bearing_bounds, None,
                   _segments(f'about {LONG_ALIASES[-1]} here'), 0.0, 10.0, row)
    assert found == (0.0, 10.0)
    assert _timed(TextPatternMatcher._brand_bearing_bounds, None, _segments(BACKTRACK_TEXT),
                  0.0, 10.0, row) == (None, None)
    assert TextPatternMatcher._brand_bearing_bounds(
        None, _segments('abc'), 0.0, 10.0, {'name': 'a.c', 'aliases': []}) == (None, None)


def test_brand_mention_offsets_split_planning():
    brands = [{'name': term, 'aliases': [LONG_NAME]} for term in METACHARACTER_NAMES]
    brands.append({'name': 'Acme', 'aliases': LONG_ALIASES})
    found = _timed(brand_mention_offsets, HOSTILE_TEXT + ' ' + LONG_ALIASES[5], brands)
    assert 'Acme' in found
    _timed(brand_mention_offsets, BACKTRACK_TEXT, brands)


def test_find_foreign_sponsors_literal_and_fast():
    sponsors = [{'name': term, 'aliases': [LONG_NAME], 'is_active': 1} for term in METACHARACTER_NAMES]
    sponsors.append({'name': 'Acme', 'aliases': LONG_ALIASES, 'is_active': 1})
    foreign = _timed(find_foreign_sponsors, 'we love c++ and ' + LONG_ALIASES[9], {'declared'}, sponsors)
    assert 'C++' in foreign and 'Acme' in foreign
    assert 'a.b' not in find_foreign_sponsors('axb', set(), sponsors)
    _timed(find_foreign_sponsors, BACKTRACK_TEXT, set(), sponsors)


def test_brand_candidates_and_count_are_literal():
    row = {'name': '(a+)+$', 'aliases': LONG_ALIASES}
    assert '(a+)+$' in brand_match_candidates(row)
    assert _timed(count_brand_occurrences, 'x (a+)+$ y (a+)+$', row) == 2
    assert _timed(count_brand_occurrences, BACKTRACK_TEXT, row) == 0


def test_systemone_matched_sponsor_for_span_escapes_terms():
    rows = [{'name': f'Brand{i}', 'candidates': [term, LONG_NAME]}
            for i, term in enumerate(METACHARACTER_NAMES)]
    rows.append({'name': 'Many', 'candidates': LONG_ALIASES})
    result = _timed(_matched_sponsor_for_span,
                    f'sponsored by {LONG_ALIASES[3]} and promo code', lambda: rows)
    assert result in ('Many', None)
    _timed(_matched_sponsor_for_span, HOSTILE_TEXT, lambda: rows)
    _timed(_matched_sponsor_for_span, BACKTRACK_TEXT, lambda: rows)


def test_sponsor_service_registry_matchers_survive_hostile_rows(temp_db):
    for term in METACHARACTER_NAMES:
        temp_db.create_known_sponsor(name=term, aliases=[LONG_NAME, 'plain alias'], category=None)
    temp_db.create_known_sponsor(name='Acme Many', aliases=LONG_ALIASES, category=None)
    service = SponsorService(temp_db)
    hostile = HOSTILE_TEXT + ' ' + LONG_ALIASES[7]
    service.brand_mention_offsets('warm the matcher cache')
    start = time.perf_counter()
    service.brand_mention_offsets('plain words ' * (len(hostile) // 12))
    baseline = time.perf_counter() - start
    start = time.perf_counter()
    found = service.brand_mention_offsets(hostile)
    # Relative to a benign text of the same length: a load spike slows both.
    assert time.perf_counter() - start < 20 * baseline + 0.5
    assert 'Acme Many' in found
    _timed(service.brand_mention_offsets, BACKTRACK_TEXT)


def test_punctuation_ending_brand_matches_cue_and_bounds():
    assert has_sponsorship_cue('Liquid I.V.', 'This episode is sponsored by Liquid I.V. today.')
    assert not has_sponsorship_cue('Acme', 'sponsored by Acmeville')
    row = {'name': 'Liquid I.V.', 'aliases': []}
    assert TextPatternMatcher._brand_bearing_bounds(
        None, _segments('try liquid i.v. now'), 0.0, 10.0, row) == (0.0, 10.0)


def test_brand_bounds_need_a_whole_word():
    row = {'name': 'Hims', 'aliases': []}
    assert TextPatternMatcher._brand_bearing_bounds(
        None, _segments('a few whims and fancies'), 0.0, 10.0, row) == (None, None)
    assert TextPatternMatcher._brand_bearing_bounds(
        None, _segments('try Hims today'), 0.0, 10.0, row) == (0.0, 10.0)


UNBROKEN_RUN = 'a' * 200000
BOUNDED_RES = [sponsor_service._URL_BRAND_RE, sponsor_service._DOTCOM_RE,
               sponsor_service._ANY_TLD_DOMAIN_RE, sponsor_service._PROMO_CODE_RE]


@pytest.mark.parametrize('regex', BOUNDED_RES, ids=lambda r: r.pattern[:30])
@pytest.mark.parametrize('run', [UNBROKEN_RUN, '9' * 200000, '-' * 200000, 'a ' * 100000])
def test_evidence_regexes_stay_linear_on_an_unbroken_run(regex, run):
    start = time.perf_counter()
    for _ in regex.finditer(run):
        pass
    assert time.perf_counter() - start < 5.0


def test_the_spoken_tld_regex_stays_linear_on_a_long_run_of_spaces():
    text = 'a' * 63 + ' ' * 15000 + 'b'
    start = time.perf_counter()
    assert sponsor_service._ANY_TLD_DOMAIN_RE.search(text) is None
    assert time.perf_counter() - start < 5.0


_OLD_RES = {
    '_URL_BRAND_RE': re.compile(r'(?:https?://)?(?:www\.)?([a-z0-9]+)(?:teams|\.com|\.tv|\.io|\.co|\.org)'),
    '_DOTCOM_RE': re.compile(r'([a-z]+)\s*(?:dot\s*com|\.com)'),
    '_ANY_TLD_DOMAIN_RE': re.compile(
        r'([a-z0-9-]+)\s*(?:\.|\s+dot\s+)(?:%s)(?![\w-])' % '|'.join(sorted(sponsor_service.DOMAIN_TLDS))),
    '_PROMO_CODE_RE': re.compile(
        r'\b(?:(?:promo|coupon|offer|discount|referral)\s+code|'
        r'(?:use|enter|with|using)\s+(?:the\s+)?code)\s+(?:is\s+)?([a-z0-9]+)'),
}
TRANSCRIPT_SENTENCES = [
    'this episode is brought to you by acme, go to acme.com slash show for ten percent off',
    'visit www.betacorp.com today and use code show at checkout',
    'head to gamma dot com and enter the code podcast20 for a free trial',
    'our friends at ventionteams make staffing easy, see ventionteams.io for details',
    'promo code is save10 at delta dot co and also at delta.org',
    'the co-founder said hello, then talked about his co founder dot net project',
    'go to https://example.tv/offer or referral code abc123 with epsilon.io',
    'we talked about weather and sports, nothing to see here',
    'use the code alpha at zeta.com, discount code beta99 at eta dot com',
]


@pytest.mark.parametrize('name', sorted(_OLD_RES))
def test_bounded_evidence_regexes_match_the_old_expressions_on_ordinary_text(name):
    new, old = getattr(sponsor_service, name), _OLD_RES[name]
    for sentence in TRANSCRIPT_SENTENCES:
        assert [m.groups() for m in new.finditer(sentence)] == [m.groups() for m in old.finditer(sentence)]
