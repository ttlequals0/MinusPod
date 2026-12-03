"""Guard 5: a merge never combines a local pattern with a community one."""
import json

import pattern_clusters
from pattern_service import PatternService
from text_pattern_matcher import TextPatternMatcher
from utils.pattern_merge import is_own, merge_refusal, split_origin

TEXT = ('this episode is brought to you by acme widgets the easiest way to order widgets online '
        'visit acme widgets dot com slash show for ten percent off your first order today')
INTRO = 'this episode is brought to you by acme widgets'


def _row(db, source, text=TEXT, **kw):
    extra = {'community_id': f'c-{text[:4]}-{kw.get("n", 0)}'} if source == 'community' else {}
    kw.pop('n', None)
    return db.create_ad_pattern(scope='global', text_template=text, source=source,
                                sponsor_id=kw.pop('sponsor_id', None), **extra, **kw)


def _state(db):
    return [dict(r) for r in db.get_connection().execute('SELECT * FROM ad_patterns ORDER BY id')]


def test_predicate():
    assert merge_refusal({'source': 'local'}, {'source': 'local'}) is None
    assert merge_refusal({'source': 'community'}, {'source': 'community', 'protected_from_sync': 1}) is None
    assert merge_refusal({'source': 'local'}, {'source': 'community'}) is not None
    assert merge_refusal({}, {'source': 'local'}) is None
    assert is_own({}) and is_own({'source': 'local'}) and is_own({'source': 'imported'})
    assert not is_own({'source': 'community'})


def test_imported_and_local_merge_but_neither_merges_with_community():
    assert merge_refusal({'source': 'local'}, {'source': 'imported'}) is None
    assert merge_refusal({'source': 'imported'}, {'source': 'imported'}) is None
    assert merge_refusal({'source': 'imported'}, {'source': 'community'}) is not None
    assert merge_refusal({'source': 'local'}, {'source': 'imported'}, {'source': 'community'}) is not None


def test_split_of_an_imported_parent_keeps_its_source_and_protection():
    piece, parent = split_origin({'source': 'imported', 'protected_from_sync': 1})
    assert piece == {'source': 'imported', 'protected_from_sync': 1} and parent == {}
    assert split_origin({'source': 'local'})[0]['source'] == 'local'


def test_merge_similar_patterns_same_source_merges_and_cross_source_refuses(temp_db):
    a, b = _row(temp_db, 'local'), _row(temp_db, 'local', text=TEXT + ' now')
    assert PatternService(temp_db).merge_similar_patterns([a, b]) is not None
    c, d = _row(temp_db, 'local', text=TEXT + ' two'), _row(temp_db, 'community', text=TEXT + ' two', n=1)
    before = _state(temp_db)
    assert PatternService(temp_db).merge_similar_patterns([c, d]) is None
    assert _state(temp_db) == before


def test_promotion_never_folds_a_community_row(temp_db):
    community = _row(temp_db, 'community', n=2)
    local = temp_db.create_ad_pattern(scope='podcast', podcast_id='example-podcast', text_template=TEXT)
    assert PatternService(temp_db).promote_pattern(local, 'global') is True
    rows = {r['id']: r for r in _state(temp_db)}
    assert rows[community]['is_active'] == 1 and rows[community]['disabled_reason'] is None


def test_deduplicate_keeps_a_local_and_a_community_copy(temp_db):
    _row(temp_db, 'local'), _row(temp_db, 'community', n=3)
    assert temp_db.deduplicate_patterns() == 0
    assert len(_state(temp_db)) == 2
    _row(temp_db, 'local')
    assert temp_db.deduplicate_patterns() == 1
    assert sorted(r['source'] for r in _state(temp_db)) == ['community', 'local']


def test_deduplicate_keeps_community_stats_separate(temp_db):
    local, community = _row(temp_db, 'local'), _row(temp_db, 'community', n=4)
    temp_db.get_connection().execute('UPDATE ad_patterns SET confirmation_count = 9 WHERE id = ?', (community,))
    temp_db.get_connection().commit()
    temp_db.deduplicate_patterns()
    counts = {r['id']: r['confirmation_count'] for r in _state(temp_db)}
    assert counts[community] == 9 and counts[local] == 0


def test_merge_suggestions_never_cluster_across_sources():
    base = {'sponsor_id': 5, 'sponsor': 'Acme', 'text_template': TEXT, 'confirmation_count': 0, 'false_positive_count': 0}
    pattern_clusters._CACHE.clear()
    mixed = [{**base, 'id': 1, 'source': 'local'}, {**base, 'id': 2, 'source': 'community'}]
    assert pattern_clusters.merge_suggestions(mixed) == []
    same = [{**base, 'id': 1, 'source': 'local'}, {**base, 'id': 3, 'source': 'local'}]
    assert [s['pattern_ids'] for s in pattern_clusters.merge_suggestions(same)] == [[1, 3]]
    pattern_clusters._CACHE.clear()
    own = [{**base, 'id': 1, 'source': 'local'}, {**base, 'id': 4, 'source': 'imported'}]
    assert [s['pattern_ids'] for s in pattern_clusters.merge_suggestions(own)] == [[1, 4]]


def test_find_pattern_by_text_and_dedupe_treat_imported_as_own(temp_db):
    imported = _row(temp_db, 'imported')
    assert temp_db.find_pattern_by_text(TEXT)['id'] == imported
    _row(temp_db, 'local')
    assert temp_db.deduplicate_patterns() == 1


def test_learning_credits_an_imported_row_instead_of_adding_a_duplicate(temp_db):
    segments = [{'start': 0.0, 'end': 60.0, 'text': TEXT}]
    imported = _row(temp_db, 'imported', podcast_id='example-podcast')
    TextPatternMatcher(db=temp_db).create_patterns_from_ad(
        segments=segments, start=0.0, end=60.0, sponsor='Acme Widgets',
        podcast_id='example-podcast', episode_id='a1b2c3d4e5f6')
    assert [r['id'] for r in _state(temp_db)] == [imported]


def test_learning_a_duplicate_of_a_community_row_creates_a_local_row(temp_db):
    segments = [{'start': 0.0, 'end': 60.0, 'text': TEXT}]
    community = _row(temp_db, 'community', n=5, podcast_id='example-podcast')
    before = _state(temp_db)[0]
    created = TextPatternMatcher(db=temp_db).create_patterns_from_ad(
        segments=segments, start=0.0, end=60.0, sponsor='Acme Widgets',
        podcast_id='example-podcast', episode_id='a1b2c3d4e5f6')
    rows = _state(temp_db)
    created_ids = [c['id'] for c in created]
    assert created_ids and community not in created_ids
    assert [r for r in rows if r['id'] == community][0] == before
    assert any(r['source'] == 'local' and r['id'] in created_ids for r in rows)


def test_find_pattern_by_text_ignores_community_rows(temp_db):
    _row(temp_db, 'community', n=6)
    assert temp_db.find_pattern_by_text(TEXT) is None
    local = _row(temp_db, 'local')
    assert temp_db.find_pattern_by_text(TEXT)['id'] == local


def test_overlapping_local_and_community_matches_become_one_marker(temp_db):
    local = _row(temp_db, 'local', intro_variants=[INTRO], duration=30.0)
    community = _row(temp_db, 'community', n=7, intro_variants=[INTRO], duration=30.0)
    sid = temp_db.create_known_sponsor('Acme Widgets')
    for pid in (local, community):
        temp_db.update_ad_pattern(pid, sponsor_id=sid)
    matches = TextPatternMatcher(db=temp_db).find_matches([{'start': 0.0, 'end': 30.0, 'text': TEXT}])
    assert len(matches) == 1
    assert {matches[0].pattern_id, *matches[0].absorbed_ids} == {local, community}


def test_cleanup_never_selects_a_community_row(temp_db):
    _row(temp_db, 'community', n=8, created_by='auto')
    assert temp_db.get_cleanup_candidate_rows(force=True) == []


def test_cleanup_apply_refuses_a_suggestion_on_a_non_local_row(temp_db):
    import pattern_cleanup
    pid = _row(temp_db, 'community', n=9)
    pattern = dict(temp_db.get_connection().execute('SELECT * FROM ad_patterns WHERE id = ?', (pid,)).fetchone())
    suggestion = {'before': {}}
    assert pattern_cleanup._is_stale(pattern, suggestion, (), need_active=True) is True
    assert pattern_cleanup._is_stale({**pattern, 'source': 'local'}, suggestion, (), need_active=True) is False
    assert pattern_cleanup._is_stale({**pattern, 'source': 'imported'}, suggestion, (), need_active=True) is False


def test_sponsor_merge_only_repoints_pattern_rows(temp_db):
    import sponsor_cleanup
    a, b = temp_db.create_known_sponsor('Acme Widgets'), temp_db.create_known_sponsor('Acme')
    local, community = _row(temp_db, 'local', sponsor_id=a), _row(temp_db, 'community', n=10, sponsor_id=a)
    before = {r['id']: r for r in _state(temp_db)}
    conn = temp_db.get_connection()
    subject = {'id': a, 'name': 'Acme Widgets', 'aliases': [], 'tags': []}
    target = {'id': b, 'name': 'Acme', 'aliases': [], 'tags': []}
    sponsor_cleanup._apply_merge(conn, {'subject': subject, 'target': target}, {})
    conn.commit()
    after = {r['id']: r for r in _state(temp_db)}
    for pid in (local, community):
        changed = {k for k in after[pid] if after[pid][k] != before[pid][k]}
        assert changed == {'sponsor_id'}
    assert json.dumps(sorted(after)) == json.dumps(sorted(before))
