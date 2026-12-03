"""The text matcher loads at most a fixed number of synced patterns per sponsor, ranked by recency."""
import json
from collections import Counter

import pytest

from community_export import check_readiness
from database.patterns import PATTERN_CATALOG_VERSION_SQL
from text_pattern_matcher import SYNCED_PATTERNS_PER_SPONSOR, TextPatternMatcher
from tests.unit.seed_corpus_support import (
    CORPUS, corpus_episodes, load_seed_patterns, load_segments, seed_catalog)

AD_COPY = ("this episode is brought to you by acme mattress the best mattress for deep sleep "
           "visit acme dot com slash podcast for twenty percent off your first order")
SEGMENTS = [{'start': 0.0, 'end': 60.0, 'text': AD_COPY + ' ' + AD_COPY}]
CAP = SYNCED_PATTERNS_PER_SPONSOR


def _day(n):
    return f'2026-01-{n:02d}T00:00:00Z'


def _synced(db, sponsor_id, confirmed=None, created=None, **kwargs):
    pattern_id = db.create_ad_pattern(
        scope='global', text_template=kwargs.pop('text_template', AD_COPY), sponsor_id=sponsor_id,
        source='community', created_by='community', community_last_confirmed_at=confirmed, **kwargs)
    if created:
        with db.transaction() as conn:
            conn.execute('UPDATE ad_patterns SET created_at = ? WHERE id = ?', (created, pattern_id))
    return pattern_id


def _loaded(matcher):
    matcher.find_matches(SEGMENTS)
    return {p.id for p in matcher._patterns}


@pytest.fixture
def sponsor_id(temp_db):
    return temp_db.create_known_sponsor('Acme')


def test_cap_is_ten():
    assert CAP == 10


def test_fifteen_synced_load_the_ten_most_recently_confirmed(temp_db, sponsor_id):
    ids = [_synced(temp_db, sponsor_id, confirmed=_day(day)) for day in range(1, 16)]
    assert _loaded(TextPatternMatcher(db=temp_db)) == set(ids[5:])


def test_local_operator_and_protected_patterns_are_not_capped_or_counted(temp_db, sponsor_id):
    synced = [_synced(temp_db, sponsor_id, confirmed=_day(day)) for day in range(1, 13)]
    local = temp_db.create_ad_pattern(scope='global', text_template=AD_COPY, sponsor_id=sponsor_id)
    operator = temp_db.create_ad_pattern(
        scope='global', text_template=AD_COPY, sponsor_id=sponsor_id, created_by='user')
    protected = _synced(temp_db, sponsor_id, confirmed=_day(1), protected_from_sync=1)
    imported = temp_db.create_ad_pattern(
        scope='global', text_template=AD_COPY, sponsor_id=sponsor_id, source='imported')
    loaded = _loaded(TextPatternMatcher(db=temp_db))
    assert loaded == set(synced[2:]) | {local, operator, protected, imported}


def test_patterns_without_a_sponsor_are_not_capped(temp_db):
    ids = [_synced(temp_db, None, confirmed=_day(day)) for day in range(1, 14)]
    assert _loaded(TextPatternMatcher(db=temp_db)) == set(ids)


def test_each_sponsor_has_its_own_cap(temp_db, sponsor_id):
    other = temp_db.create_known_sponsor('Globex')
    first = [_synced(temp_db, sponsor_id, confirmed=_day(day)) for day in range(1, 13)]
    second = [_synced(temp_db, other, confirmed=_day(day)) for day in range(1, 13)]
    assert _loaded(TextPatternMatcher(db=temp_db)) == set(first[2:]) | set(second[2:])


def test_never_confirmed_patterns_rank_after_confirmed_ones_then_by_created_date(temp_db, sponsor_id):
    confirmed = [_synced(temp_db, sponsor_id, confirmed=_day(day)) for day in range(1, 9)]
    old = _synced(temp_db, sponsor_id, created=_day(1))
    newer = _synced(temp_db, sponsor_id, created=_day(20))
    newest = _synced(temp_db, sponsor_id, created=_day(25))
    assert _loaded(TextPatternMatcher(db=temp_db)) == set(confirmed) | {newer, newest}
    assert old not in _loaded(TextPatternMatcher(db=temp_db))


def test_created_date_breaks_a_confirmed_tie(temp_db, sponsor_id):
    ids = [_synced(temp_db, sponsor_id, confirmed=_day(5), created=_day(day)) for day in range(1, 13)]
    assert _loaded(TextPatternMatcher(db=temp_db)) == set(ids[2:])


def test_full_ties_keep_the_higher_ids(temp_db, sponsor_id):
    ids = [_synced(temp_db, sponsor_id, confirmed=_day(5), created=_day(5)) for _ in range(13)]
    assert _loaded(TextPatternMatcher(db=temp_db)) == set(ids[3:])


def test_a_newer_synced_pattern_displaces_the_oldest_after_a_write(temp_db, sponsor_id):
    ids = [_synced(temp_db, sponsor_id, confirmed=_day(day)) for day in range(1, 11)]
    matcher = TextPatternMatcher(db=temp_db)
    assert _loaded(matcher) == set(ids)
    newer = _synced(temp_db, sponsor_id, confirmed=_day(20))
    assert _loaded(matcher) == set(ids[1:]) | {newer}


def test_reconfirming_a_pattern_moves_it_into_the_loaded_set(temp_db, sponsor_id):
    ids = [_synced(temp_db, sponsor_id, confirmed=_day(day)) for day in range(1, 12)]
    matcher = TextPatternMatcher(db=temp_db)
    assert _loaded(matcher) == set(ids[1:])
    temp_db.update_ad_pattern(ids[0], community_last_confirmed_at=_day(30))
    assert _loaded(matcher) == set(ids[2:]) | {ids[0]}


def test_protecting_a_pattern_loads_it_without_counting(temp_db, sponsor_id):
    ids = [_synced(temp_db, sponsor_id, confirmed=_day(day)) for day in range(1, 12)]
    matcher = TextPatternMatcher(db=temp_db)
    assert _loaded(matcher) == set(ids[1:])
    temp_db.set_pattern_protected(ids[0], True)
    assert _loaded(matcher) == set(ids)


@pytest.mark.parametrize('column, value', [('community_last_confirmed_at', _day(9)),
                                           ('protected_from_sync', 1)])
def test_catalog_version_moves_when_a_ranking_input_changes(temp_db, sponsor_id, column, value):
    pattern_id = _synced(temp_db, sponsor_id)
    before = temp_db.get_pattern_catalog_version()
    with temp_db.transaction() as conn:
        conn.execute(f'UPDATE ad_patterns SET {column} = ? WHERE id = ?', (value, pattern_id))  # noqa: S608
    assert temp_db.get_pattern_catalog_version() == before + 1


def test_an_existing_database_gets_the_widened_update_trigger(temp_db, sponsor_id):
    pattern_id = _synced(temp_db, sponsor_id)
    with temp_db.transaction() as conn:
        conn.execute('DROP TRIGGER pattern_catalog_patterns_update')
        conn.execute('CREATE TRIGGER pattern_catalog_patterns_update AFTER UPDATE OF id, scope '
                     'ON ad_patterns BEGIN UPDATE pattern_catalog_version SET version = version + 1 '
                     'WHERE id = 1; END')
        for statement in PATTERN_CATALOG_VERSION_SQL:
            conn.execute(statement)
    before = temp_db.get_pattern_catalog_version()
    with temp_db.transaction() as conn:
        conn.execute('UPDATE ad_patterns SET community_last_confirmed_at = ? WHERE id = ?',
                     (_day(3), pattern_id))
    assert temp_db.get_pattern_catalog_version() == before + 1


def test_each_language_is_capped_on_its_own_and_the_other_language_still_loads(temp_db, sponsor_id):
    spanish = [_synced(temp_db, sponsor_id, confirmed=_day(day), source_language='es')
               for day in range(10, 25)]
    english = [_synced(temp_db, sponsor_id, confirmed=_day(day), source_language='en')
               for day in range(1, 8)]
    unknown = [_synced(temp_db, sponsor_id, confirmed=_day(day)) for day in range(1, 13)]
    matcher = TextPatternMatcher(db=temp_db)
    assert _loaded(matcher) == set(spanish[5:]) | set(english) | set(unknown[2:])
    assert matcher.find_matches(SEGMENTS, language='en')


def test_only_pattern_id_is_never_capped_out(temp_db, sponsor_id):
    ids = [_synced(temp_db, sponsor_id, confirmed=_day(day)) for day in range(1, 13)]
    matcher = TextPatternMatcher(db=temp_db)
    assert _loaded(matcher) == set(ids[2:])
    assert matcher.find_matches(SEGMENTS, only_pattern_id=ids[0])
    assert {p.id for p in matcher._patterns} == set(ids[2:]) | {ids[0]}
    assert _loaded(matcher) == set(ids[2:])


def test_a_summary_is_logged_when_the_cap_drops_patterns(temp_db, sponsor_id, caplog):
    for day in range(1, 13):
        _synced(temp_db, sponsor_id, confirmed=_day(day))
    with caplog.at_level('INFO', logger='podcast.textmatch'):
        _loaded(TextPatternMatcher(db=temp_db))
    assert [r.getMessage() for r in caplog.records if 'per-sponsor cap' in r.getMessage()] == [
        '2 synced patterns skipped by the per-sponsor cap']


def test_nothing_is_logged_when_the_cap_drops_nothing(temp_db, sponsor_id, caplog):
    _synced(temp_db, sponsor_id, confirmed=_day(1))
    with caplog.at_level('INFO', logger='podcast.textmatch'):
        _loaded(TextPatternMatcher(db=temp_db))
    assert 'per-sponsor cap' not in caplog.text


def test_capped_out_patterns_stay_visible_to_everything_but_the_matcher(temp_db, sponsor_id):
    ids = [_synced(temp_db, sponsor_id, confirmed=_day(day)) for day in range(1, 16)]
    assert len(_loaded(TextPatternMatcher(db=temp_db))) == CAP
    assert {p['id'] for p in temp_db.get_ad_patterns(active_only=False)} == set(ids)
    ready, rejected, _, omitted, _tiers = check_readiness(ids, temp_db, unused_days=0)
    assert len(ready) + len(rejected) + len(omitted) == len(ids)


def test_no_seed_sponsor_has_more_patterns_than_the_cap():
    _, seeds = seed_catalog()
    per_sponsor = Counter(seed['sponsor'].casefold() for seed in seeds)
    assert len(seeds) >= 197
    assert max(per_sponsor.values()) <= CAP, per_sponsor.most_common(3)


def _shape(match):
    return (match.pattern_id, match.start, match.end, match.sponsor, match.match_type)


def test_capping_one_seed_sponsor_keeps_its_ad_found_and_changes_no_other_match(temp_db):
    assert load_seed_patterns(temp_db) >= 197
    baseline = TextPatternMatcher(db=temp_db)
    assert baseline.is_available()
    by_episode = {e.name: baseline.find_matches(load_segments(e)) for e in corpus_episodes()}
    # The seed sponsor with the most matches across the corpus gets 15 synced patterns.
    counts = Counter(m.sponsor for found in by_episode.values() for m in found if m.sponsor)
    sponsor = counts.most_common(1)[0][0]
    sponsor_id = temp_db.get_known_sponsor_by_name(sponsor)['id']
    seeds = [p for p in temp_db.get_ad_patterns(active_only=True) if p['sponsor_id'] == sponsor_id]
    copies_each = -(-15 // len(seeds))
    for copy in range(copies_each):
        for n, seed in enumerate(seeds):
            _synced(temp_db, sponsor_id, confirmed=_day(copy * len(seeds) + n + 1),
                    text_template=seed['text_template'], source_language=seed['source_language'],
                    intro_variants=json.loads(seed['intro_variants']),
                    outro_variants=json.loads(seed['outro_variants']), category=seed['category'])
    capped = TextPatternMatcher(db=temp_db)
    assert capped.is_available()
    assert sum(1 for p in capped._patterns if p.sponsor_id == sponsor_id) == CAP
    for name, before in by_episode.items():
        after = capped.find_matches(load_segments(CORPUS / name))
        others_after = [m for m in after if m.sponsor != sponsor]
        others_before = [m for m in before if m.sponsor != sponsor]
        assert [_shape(m) for m in others_after] == [_shape(m) for m in others_before], name
        # The extra documents shift TF-IDF weights slightly, so confidence is compared loosely.
        assert [m.confidence for m in others_after] == pytest.approx(
            [m.confidence for m in others_before], abs=1e-3), name
        if any(m.sponsor == sponsor for m in before):
            assert any(m.sponsor == sponsor for m in after), name
