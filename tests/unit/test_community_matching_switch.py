"""Guard 4: community_patterns_matching_enabled keeps synced patterns out of matching without deleting them."""
import pytest

from text_pattern_matcher import TextPatternMatcher

INTRO = 'this episode is brought to you by acme today'
TRANSCRIPT = INTRO + ' visit acme dot com for the current offer and use code podcast to save on your order'
SEGMENTS = [{'start': 0.0, 'end': 30.0, 'text': TRANSCRIPT}]


def _pattern(db, **kw):
    return db.create_ad_pattern(scope='global', text_template=TRANSCRIPT, intro_variants=[INTRO],
                                duration=30.0, **kw)


def _matched(matcher):
    return {m.pattern_id for m in matcher.find_matches(SEGMENTS)}


def test_community_match_stops_and_returns_with_the_switch(temp_db):
    community = _pattern(temp_db, source='community', created_by='community')
    matcher = TextPatternMatcher(db=temp_db)
    assert _matched(matcher) == {community}
    temp_db.set_community_matching_enabled(False)
    assert _matched(matcher) == set()
    temp_db.set_community_matching_enabled(True)
    assert _matched(matcher) == {community}


def test_local_pattern_still_matches_with_the_switch_off(temp_db):
    local = _pattern(temp_db)
    community = _pattern(temp_db, source='community', created_by='community')
    temp_db.set_community_matching_enabled(False)
    assert _matched(TextPatternMatcher(db=temp_db)) == {local}
    assert community not in _matched(TextPatternMatcher(db=temp_db))


def test_protected_community_row_is_the_operators_copy_and_keeps_matching(temp_db):
    adopted = _pattern(temp_db, source='community', created_by='community', protected_from_sync=1)
    temp_db.set_community_matching_enabled(False)
    assert _matched(TextPatternMatcher(db=temp_db)) == {adopted}


def test_rows_are_not_deleted_or_deactivated(temp_db):
    community = _pattern(temp_db, source='community', created_by='community')
    temp_db.set_community_matching_enabled(False)
    row = temp_db.get_ad_patterns(active_only=False, source='community')[0]
    assert row['id'] == community and row['is_active'] == 1


def test_a_running_matcher_and_a_second_worker_both_refresh(temp_db):
    community = _pattern(temp_db, source='community', created_by='community')
    first, second = TextPatternMatcher(db=temp_db), TextPatternMatcher(db=temp_db)
    assert _matched(first) == {community} == _matched(second)
    temp_db.set_community_matching_enabled(False)
    assert _matched(first) == set() and _matched(second) == set()


def test_audio_fingerprint_loader_skips_community_rows_when_off(temp_db):
    community = _pattern(temp_db, source='community', created_by='community')
    adopted = _pattern(temp_db, source='community', created_by='community', protected_from_sync=1)
    local = _pattern(temp_db)
    for pid in (community, adopted, local):
        temp_db.create_audio_fingerprint(pid, b'AQAA', 12.0)
    assert {r['pattern_id'] for r in temp_db.get_active_fingerprints_with_scope()} == {community, adopted, local}
    temp_db.set_community_matching_enabled(False)
    assert {r['pattern_id'] for r in temp_db.get_active_fingerprints_with_scope()} == {adopted, local}


def test_default_is_on(temp_db):
    assert temp_db.community_matching_enabled() is True


@pytest.mark.parametrize('flag', [True, False])
def test_listing_still_includes_community_rows(temp_db, flag):
    _pattern(temp_db, source='community', created_by='community')
    temp_db.set_community_matching_enabled(flag)
    assert len(temp_db.get_ad_patterns(active_only=False, source='community')) == 1


