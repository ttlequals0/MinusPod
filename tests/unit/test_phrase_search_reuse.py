"""Each distinct phrase is fuzzy searched once per transcript, with the same matches as searching every one."""
import os
import sys
from unittest.mock import MagicMock


sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..', 'src'))

from text_pattern_matcher import AdPattern, TextPatternMatcher

INTRO = 'this episode is brought to you by acme and its brand new service today'


def _pattern(pattern_id, intro=INTRO, outro=None):
    # A stored length, so a phrase match does not need word times to stand.
    return AdPattern(id=pattern_id, text_template='x', intro_variants=[intro],
                     outro_variants=[outro] if outro else [], sponsor='Acme', scope='global',
                     avg_duration=30.0)


def _phrase_matches(matcher, text, patterns):
    full_text = text + ' '
    segments = [{'start': 0.0, 'end': 30.0, 'text': text}]
    return matcher._find_phrase_matches(
        full_text, segments, [(0, len(full_text), 0)], patterns)


def _search_every_phrase(matcher):
    """Replace the shared search with one that repeats every alignment."""
    matcher._phrase_search = lambda text: (
        lambda phrase, score: matcher._fuzzy_find(text, phrase, score))
    return matcher


def _matcher():
    matcher = TextPatternMatcher(db=None)
    matcher._fuzzy_find = MagicMock(wraps=matcher._fuzzy_find)
    return matcher


def test_shared_phrase_is_searched_once_with_same_matches():
    patterns = [_pattern(1), _pattern(2), _pattern(3)]
    text = INTRO + ' use the code podcast'
    shared = _matcher()
    repeated = _search_every_phrase(_matcher())

    shared_matches = _phrase_matches(shared, text, patterns)
    repeated_matches = _phrase_matches(repeated, text, patterns)

    assert shared_matches == repeated_matches
    assert sorted(m.pattern_id for m in shared_matches) == [1, 2, 3]
    assert shared._fuzzy_find.call_count == 1
    assert repeated._fuzzy_find.call_count == 3


def test_distinct_phrases_are_each_searched():
    other = 'a word from our friends at globex about their summer sale event'
    matcher = _matcher()
    matches = _phrase_matches(matcher, INTRO + ' ' + other,
                              [_pattern(1), _pattern(2, other)])
    assert sorted(m.pattern_id for m in matches) == [1, 2]
    assert matcher._fuzzy_find.call_count == 2


def test_intro_and_outro_with_the_same_text_share_one_search():
    matcher = _matcher()
    matches = _phrase_matches(matcher, INTRO + ' use the code podcast',
                              [_pattern(1, INTRO, INTRO)])
    assert sorted(m.match_type for m in matches) == ['intro', 'outro']
    assert matcher._fuzzy_find.call_count == 1
