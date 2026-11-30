"""Each distinct phrase is fuzzy searched once per transcript, with the same matches as searching every one."""
import json
import os
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..', 'src'))

from text_pattern_matcher import AdPattern, TextPatternMatcher
from transcriber.segments import drop_loop_cues, find_loop_runs

REPO = Path(__file__).resolve().parents[2]
SEED_DIR = REPO / 'patterns' / 'community'
CORPUS = REPO / 'benchmarks' / 'llm' / 'data' / 'corpus'

INTRO = 'this episode is brought to you by acme and its brand new service today'


def _pattern(pattern_id, intro=INTRO, outro=None):
    return AdPattern(id=pattern_id, text_template='x', intro_variants=[intro],
                     outro_variants=[outro] if outro else [], sponsor='Acme', scope='global')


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


def _seed_catalog():
    sponsors, patterns = {}, []
    for path in sorted(SEED_DIR.glob('*.json')):
        if path.name == 'index.json':
            continue
        patterns.append(json.loads(path.read_text(encoding='utf-8')))
    for seed in patterns:
        row = sponsors.setdefault(seed['sponsor'], {'aliases': [], 'tags': []})
        for alias in seed.get('sponsor_aliases') or []:
            if alias not in row['aliases']:
                row['aliases'].append(alias)
        for tag in seed.get('sponsor_tags') or []:
            if tag not in row['tags']:
                row['tags'].append(tag)
    return sponsors, patterns


@pytest.fixture
def seed_matcher(temp_db):
    sponsors, seeds = _seed_catalog()
    ids = {}
    for name, row in sponsors.items():
        existing = temp_db.get_known_sponsor_by_name(name)
        if existing:
            aliases = sorted({*json.loads(existing['aliases'] or '[]'), *row['aliases']})
            with temp_db.transaction() as conn:
                conn.execute('UPDATE known_sponsors SET aliases = ? WHERE id = ?',
                             (json.dumps(aliases), existing['id']))
            ids[name] = existing['id']
        else:
            ids[name] = temp_db.create_known_sponsor(name, aliases=row['aliases'], tags=row['tags'])
    for seed in seeds:
        temp_db.create_ad_pattern(
            scope=seed['scope'], text_template=seed['text_template'],
            sponsor_id=ids[seed['sponsor']],
            intro_variants=seed['intro_variants'], outro_variants=seed['outro_variants'],
            duration=seed.get('avg_duration'), created_by='community', source='community',
            source_language=seed.get('source_language'), category=seed.get('category'))
    return TextPatternMatcher(db=temp_db), len(seeds)


def test_seed_catalog_matches_are_identical_on_corpus_transcripts(seed_matcher):
    matcher, seed_count = seed_matcher
    assert seed_count >= 197
    assert matcher.is_available()
    compared = 0
    shared_search = TextPatternMatcher._phrase_search
    for episode in sorted(p for p in CORPUS.iterdir() if (p / 'segments.json').exists()):
        segments = json.loads((episode / 'segments.json').read_text(encoding='utf-8'))
        segments = drop_loop_cues(segments, find_loop_runs(segments))

        _search_every_phrase(matcher)
        every = matcher.find_matches(segments)
        del matcher._phrase_search
        assert matcher._phrase_search.__func__ is shared_search
        assert matcher.find_matches(segments) == every, episode.name
        compared += 1
    assert compared >= 15
