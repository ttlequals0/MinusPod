"""Splitting a community pattern keeps the pieces community and protected from sync."""
import pytest

from tests.community_apply import apply_catalog
from pattern_cleanup import _apply_split, _before_snapshot, _pattern_on, _undo_split
from text_pattern_matcher import TextPatternMatcher
from utils.community_tags import PATTERN_SOURCE_COMMUNITY, PATTERN_SOURCE_LOCAL

TWO_SPONSOR_TEXT = (
    "This episode is brought to you by Acme. Acme provides the best "
    "widgets around, visit acme dot com for twenty percent off today. "
    "This episode is sponsored by Widgetco. Widgetco has amazing "
    "deals this week, check out widgetco dot com right now for savings."
)
PIECES = [
    {'text': "This episode is brought to you by Acme. Acme provides the best "
             "widgets around, visit acme dot com for twenty percent off today.", 'sponsor': 'Acme'},
    {'text': "This episode is sponsored by Widgetco. Widgetco has amazing "
             "deals this week, check out widgetco dot com right now for savings.", 'sponsor': 'Widgetco'},
]


def _community(db, protected=0, community_id='example-1'):
    return db.create_ad_pattern(
        scope='podcast', text_template=TWO_SPONSOR_TEXT, podcast_id='show-a',
        source=PATTERN_SOURCE_COMMUNITY, community_id=community_id, protected_from_sync=protected,
        content_hash='example-hash', version=4, created_by='auto')


def _local(db, protected=0):
    return db.create_ad_pattern(
        scope='podcast', text_template=TWO_SPONSOR_TEXT, podcast_id='show-a',
        protected_from_sync=protected, created_by='auto')


def _manifest_entry(cid):
    return {'community_id': cid, 'version': 1, 'data': {
        'community_id': cid, 'version': 1, 'scope': 'global', 'sponsor': 'Acme',
        'text_template': 'unrelated community text for Acme dot com slash show promo save ten percent today extra body',
        'intro_variants': [], 'outro_variants': []}}


def _assert_community_pieces(db, ids):
    assert len(ids) == 2
    for pid in ids:
        row = db.get_ad_pattern_by_id(pid)
        assert row['source'] == PATTERN_SOURCE_COMMUNITY
        assert row['protected_from_sync'] == 1
        assert row['community_id'] is None
        assert row['is_active'] == 1


def test_manual_split_of_community_pattern_keeps_pieces_community_and_protected(temp_db):
    parent_id = _community(temp_db)
    ids = TextPatternMatcher(db=temp_db).split_pattern(parent_id)
    _assert_community_pieces(temp_db, ids)
    parent = temp_db.get_ad_pattern_by_id(parent_id)
    assert parent['is_active'] == 0 and parent['protected_from_sync'] == 1
    assert parent['community_id'] == 'example-1'
    assert temp_db.list_community_snapshots() == []


def test_manual_split_of_local_pattern_is_unchanged(temp_db):
    for protected in (0, 1):
        parent_id = _local(temp_db, protected)
        ids = TextPatternMatcher(db=temp_db).split_pattern(parent_id)
        assert len(ids) == 2
        for pid in ids:
            row = temp_db.get_ad_pattern_by_id(pid)
            assert row['source'] == PATTERN_SOURCE_LOCAL
            assert row['protected_from_sync'] == protected
        assert temp_db.get_ad_pattern_by_id(parent_id)['protected_from_sync'] == protected


def test_sync_leaves_split_community_rows_alone(temp_db):
    keep_id = _community(temp_db, community_id='c-keep')
    parent_id = _community(temp_db, community_id='c-parent')
    ids = TextPatternMatcher(db=temp_db).split_pattern(parent_id)
    before = {i: dict(temp_db.get_ad_pattern_by_id(i)) for i in ids + [parent_id]}

    summary = apply_catalog(temp_db, {
        'manifest_version': 1, 'patterns': [_manifest_entry('c-keep'), _manifest_entry('c-parent')]})
    assert summary['errors'] == 0 and summary['deleted'] == 0
    for pid, row in before.items():
        assert dict(temp_db.get_ad_pattern_by_id(pid)) == row

    summary = apply_catalog(temp_db, {'manifest_version': 2, 'patterns': [_manifest_entry('c-keep')]})
    assert summary['errors'] == 0 and summary['deleted'] == 0
    for pid, row in before.items():
        assert dict(temp_db.get_ad_pattern_by_id(pid)) == row
    assert temp_db.get_ad_pattern_by_id(keep_id) is not None


def test_cleanup_split_of_community_pattern_keeps_pieces_community_and_protected(temp_db):
    parent_id = _community(temp_db)
    parent = _pattern_on(temp_db.get_connection(), parent_id)
    with temp_db.transaction(immediate=True) as conn:
        applied = _apply_split(temp_db, conn, parent, PIECES)
    _assert_community_pieces(temp_db, applied['new_pattern_ids'])
    original = temp_db.get_ad_pattern_by_id(parent_id)
    assert original['is_active'] == 0 and original['protected_from_sync'] == 1


@pytest.mark.parametrize('protected', [0, 1])
def test_cleanup_undo_restores_a_community_original_exactly(temp_db, protected):
    parent_id = _community(temp_db, protected)
    parent = _pattern_on(temp_db.get_connection(), parent_id)
    before = _before_snapshot(parent)
    assert before['protected_from_sync'] == protected
    with temp_db.transaction(immediate=True) as conn:
        applied = _apply_split(temp_db, conn, parent, PIECES)
        applied['after'] = {'is_active': 0, 'disabled_at': None, 'disabled_reason': None}
        current = _pattern_on(conn, parent_id)
        applied['after'] = {k: current[k] for k in applied['after']}
    current = _pattern_on(temp_db.get_connection(), parent_id)
    with temp_db.transaction(immediate=True) as conn:
        _undo_split(temp_db, conn, current, before, applied)
    restored = temp_db.get_ad_pattern_by_id(parent_id)
    assert restored['is_active'] == 1
    assert restored['protected_from_sync'] == protected
    assert restored['source'] == PATTERN_SOURCE_COMMUNITY
    for pid in applied['new_pattern_ids']:
        assert temp_db.get_ad_pattern_by_id(pid)['is_active'] == 0


def test_cleanup_split_of_local_pattern_is_unchanged(temp_db):
    parent = _pattern_on(temp_db.get_connection(), _local(temp_db, 1))
    with temp_db.transaction(immediate=True) as conn:
        applied = _apply_split(temp_db, conn, parent, PIECES)
    for pid in applied['new_pattern_ids']:
        row = temp_db.get_ad_pattern_by_id(pid)
        assert row['source'] == PATTERN_SOURCE_LOCAL and row['protected_from_sync'] == 1
