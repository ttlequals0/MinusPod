"""The fuzzy phrase search only runs for named sponsors and searches each unique phrase once."""
import json
import os
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..', 'src'))

from brand_matchers import compile_brand_matchers
from text_pattern_matcher import AdPattern, TextPatternMatcher
from transcriber.segments import drop_loop_cues, find_loop_runs

REPO = Path(__file__).resolve().parents[2]
SEED_DIR = REPO / 'patterns' / 'community'
CORPUS = REPO / 'benchmarks' / 'llm' / 'data' / 'corpus'

INTRO = 'this episode is brought to you by acme and its brand new service today'
OTHER_INTRO = 'a word from our friends at globex about their summer sale event'


def _pattern(pattern_id, sponsor, intro=INTRO):
    return AdPattern(id=pattern_id, text_template='x', intro_variants=[intro],
                     outro_variants=[], sponsor=sponsor, scope='global')


def _phrase_matches(matcher, text, patterns):
    full_text = text + ' '
    segments = [{'start': 0.0, 'end': 30.0, 'text': text}]
    return matcher._find_phrase_matches(
        full_text, segments, [(0, len(full_text), 0)], patterns)


def _matcher(rows=None):
    """A matcher whose sponsor lookups come from rows (name -> row); no registry cache."""
    db = MagicMock()
    db.get_known_sponsor_by_name.side_effect = lambda name: (rows or {}).get(name)
    registry = MagicMock()
    registry.brand_rows.return_value = []
    matcher = TextPatternMatcher(db=db, sponsor_service=registry)
    matcher._fuzzy_find = MagicMock(wraps=matcher._fuzzy_find)
    return matcher


def test_named_sponsor_is_searched():
    matcher = _matcher()
    text = INTRO + ' use the code podcast'
    assert _phrase_matches(matcher, text, [_pattern(1, 'Acme')])


def test_unnamed_sponsor_is_not_searched():
    matcher = _matcher()
    text = OTHER_INTRO + ' and more'
    matches = _phrase_matches(matcher, text, [_pattern(1, 'Acme', OTHER_INTRO)])
    assert matches == []
    matcher._fuzzy_find.assert_not_called()


def test_alias_named_in_transcript_is_searched():
    rows = {'Acme': {'name': 'Acme', 'aliases': json.dumps(['Globex'])}}
    matcher = _matcher(rows)
    matches = _phrase_matches(matcher, OTHER_INTRO + ' and more',
                              [_pattern(1, 'Acme', OTHER_INTRO)])
    assert [m.pattern_id for m in matches] == [1]


def test_pattern_without_sponsor_is_not_gated():
    matcher = _matcher()
    matches = _phrase_matches(matcher, OTHER_INTRO + ' and more',
                              [_pattern(1, None, OTHER_INTRO)])
    assert [m.pattern_id for m in matches] == [1]


def test_name_inside_another_word_does_not_count():
    matcher = _matcher()
    text = 'the acmeology department said ' + INTRO.replace('acme', 'acmeology')
    assert _phrase_matches(matcher, text, [_pattern(1, 'Acme')]) == []
    matcher._fuzzy_find.assert_not_called()


def test_sponsor_too_short_to_match_is_not_gated():
    matcher = _matcher()
    matches = _phrase_matches(matcher, OTHER_INTRO + ' and more',
                              [_pattern(1, 'XY', OTHER_INTRO)])
    assert [m.pattern_id for m in matches] == [1]


def test_shared_phrase_is_searched_once_with_same_matches():
    patterns = [_pattern(1, 'Acme'), _pattern(2, 'Acme')]
    text = INTRO + ' use the code podcast'
    fast = _matcher()
    slow = _matcher()
    slow._legacy_phrase_search = True

    fast_matches = _phrase_matches(fast, text, patterns)
    slow_matches = _phrase_matches(slow, text, patterns)

    assert fast_matches == slow_matches
    assert sorted(m.pattern_id for m in fast_matches) == [1, 2]
    assert fast._fuzzy_find.call_count == 1
    assert slow._fuzzy_find.call_count == 2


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
    sponsor_re = {}
    compared = 0
    for episode in sorted(p for p in CORPUS.iterdir() if (p / 'segments.json').exists()):
        segments = json.loads((episode / 'segments.json').read_text(encoding='utf-8'))
        segments = drop_loop_cues(segments, find_loop_runs(segments))
        full_text, segment_map = matcher._concat_segments(segments)
        lower = full_text.lower()
        assert matcher.is_available()
        patterns = matcher._filter_patterns_by_scope(None, None, None)

        matcher._legacy_phrase_search = True
        old = matcher._find_phrase_matches(full_text, segments, segment_map, patterns)
        old_full = matcher.find_matches(segments)
        matcher._legacy_phrase_search = False
        new = matcher._find_phrase_matches(full_text, segments, segment_map, patterns)
        new_full = matcher.find_matches(segments)

        named = set()
        for pattern in patterns:
            if pattern.sponsor not in sponsor_re:
                row = matcher._get_sponsor_row(pattern.sponsor)
                sponsor_re[pattern.sponsor] = compile_brand_matchers([row]).get(row['name'])
            regex = sponsor_re[pattern.sponsor]
            if regex is None or regex.search(lower):
                named.add(pattern.id)

        assert new == [m for m in old if m.pattern_id in named], episode.name
        if all(m.pattern_id in named for m in old):
            assert new_full == old_full, episode.name
        compared += 1
    assert compared >= 15
