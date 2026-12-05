"""Pattern Cleanup reviews a chosen set of patterns, own or edited AdSieve."""
from unittest.mock import MagicMock

import pytest

import pattern_cleanup
import sponsor_cleanup
from tests.unit.test_pattern_cleanup_service import AD, LIVE, ORIGINAL_ROUTE, _pattern, _reply
from utils.pattern_edit import edit_hash

PARENT = '0b6e5c1a-7d34-4f1e-9a52-3c8d1e6f7a40'


@pytest.fixture(autouse=True)
def no_sponsor_review(monkeypatch):
    monkeypatch.setattr(sponsor_cleanup, 'select_sponsors', lambda *args, **kwargs: [])


@pytest.fixture
def llm(monkeypatch):
    client = MagicMock()
    client.uses_per_request_dispatch = False
    client.messages_create.return_value = _reply()
    monkeypatch.setattr(pattern_cleanup, 'client_for_route', lambda _route: client)
    monkeypatch.setattr(pattern_cleanup, 'resolve_route', lambda _phase: ORIGINAL_ROUTE)
    monkeypatch.setattr(pattern_cleanup, '_live_route', lambda _route: LIVE)
    return client


def adsieve(db, edited):
    row = _pattern(db, text=AD, source='community', podcast_id=None, created_by='community',
                   community_id=PARENT, protected_from_sync=1)
    synced = edit_hash(row) if not edited else edit_hash({'text_template': AD + ' original'})
    db.update_ad_pattern(row['id'], community_synced_hash=synced)
    return db.get_ad_pattern_by_id(row['id'])


def test_selection_reviews_manual_and_imported_rows(temp_db, llm):
    manual = _pattern(temp_db, text=AD, created_by='manual', podcast_id=None)
    imported = _pattern(temp_db, text=AD + ' now', source='imported', created_by='manual', podcast_id=None)
    auto = _pattern(temp_db, text=AD + ' later', podcast_id=None)
    summary = pattern_cleanup.run_cleanup(temp_db, trigger='manual', pattern_ids=[manual['id'], imported['id']])
    assert summary['reviewed'] == 2 and llm.messages_create.call_count == 2
    assert not temp_db.get_ad_pattern_by_id(auto['id'])['cleanup_reviewed_hash']


def test_selection_ignores_the_reviewed_stamp(temp_db, llm):
    pattern = _pattern(temp_db, text=AD, created_by='manual', podcast_id=None)
    pattern_cleanup.run_cleanup(temp_db, trigger='manual', pattern_ids=[pattern['id']])
    pattern_cleanup.run_cleanup(temp_db, trigger='manual', pattern_ids=[pattern['id']])
    assert llm.messages_create.call_count == 2


def test_selection_reviews_edited_adsieve_rows(temp_db, llm):
    row = adsieve(temp_db, edited=True)
    summary = pattern_cleanup.run_cleanup(temp_db, trigger='manual', pattern_ids=[row['id']])
    assert summary['reviewed'] == 1


def test_selection_refuses_unedited_adsieve_rows(temp_db):
    assert not pattern_cleanup.is_reviewable(adsieve(temp_db, edited=False))
    assert pattern_cleanup.is_reviewable(adsieve(temp_db, edited=True))


def test_approve_on_edited_adsieve_row_keeps_it_protected(temp_db):
    row = adsieve(temp_db, edited=True)
    before = pattern_cleanup._before_snapshot(temp_db.get_ad_pattern_by_id(row['id']))
    sid = temp_db.upsert_cleanup_suggestion(None, row['id'], 'trim', 0.9, ['cleaner'],
                                            {'text': 'This episode is brought to you by Acme. Acme makes widgets.'}, before)
    pattern_cleanup.apply_suggestion(temp_db, sid)
    after = temp_db.get_ad_pattern_by_id(row['id'])
    assert after['source'] == 'community' and after['protected_from_sync'] == 1
    assert 'Acme makes widgets' in after['text_template']


def test_scheduled_selection_unchanged(temp_db, llm):
    auto = _pattern(temp_db, text=AD, podcast_id=None)
    manual = _pattern(temp_db, text=AD + ' extra', created_by='manual', podcast_id=None)
    summary = pattern_cleanup.run_cleanup(temp_db)
    assert summary['reviewed'] == 1
    assert temp_db.get_ad_pattern_by_id(auto['id'])['cleanup_reviewed_hash']
    assert not temp_db.get_ad_pattern_by_id(manual['id'])['cleanup_reviewed_hash']
