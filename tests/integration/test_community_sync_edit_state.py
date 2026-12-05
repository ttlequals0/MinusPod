"""An AdSieve row reads unedited after a sync, edited after its text changes and unedited when only its category does."""
import uuid

import pytest

import community_sync_engine as engine
from community_client import Result
from tests.integration.fingerprint_helpers import csrf
from utils.pattern_edit import edit_state

CID = str(uuid.UUID(int=77))
PATTERN = {
    'community_id': CID,
    'text_template': 'This episode is brought to you by Acme. Go to example dot com slash show and use code SHOW.',
    'intro_variants': [], 'outro_variants': [], 'avg_duration': 30.0, 'category': 'sponsor', 'sponsor': 'Acme',
    'sponsor_aliases': [], 'source_language': 'en', 'tier': 'all', 'network_id': None,
    'ad_platform_id': None, 'variant_of': None, 'created_at': '2026-10-02T14:20:11Z',
    'last_confirmed_at': '2026-11-20T08:00:00Z', 'upvotes': 1,
}


class Client:
    def get_ad_scopes(self, base_url):
        return Result('unavailable', 503, None, None, 'down')

    def get_changes(self, base_url, since):
        change = {'seq': 1, 'op': 'upsert', 'community_id': CID, 'pattern': PATTERN}
        return Result('ok', 200, {'changes': [change], 'next': 1, 'has_more': False,
                                  'ad_scopes_version': 1})


@pytest.fixture
def synced(app_client, fp_feed):
    db = fp_feed
    db.delete_all_community_patterns()
    db.set_setting('community_consent', 'receive', is_default=False)
    engine.sync_now(db, client=Client())
    yield db, db.find_pattern_by_community_id(CID)['id']
    db.delete_all_community_patterns()
    db.clear_setting('community_consent')
    db.clear_setting('community_sync_cursor')


def _state(db):
    return edit_state(db.find_pattern_by_community_id(CID))


def test_unprotected_row_reads_unedited_after_sync_and_edited_after_put(app_client, synced):
    db, pattern_id = synced
    assert _state(db) == 'unedited'
    changed = app_client.put(f'/api/v1/patterns/{pattern_id}', json={'category': 'cross_promo'}, headers=csrf(app_client))
    assert changed.status_code == 200 and _state(db) == 'unedited'
    edited = app_client.put(f'/api/v1/patterns/{pattern_id}', json={
        'text_template': 'This episode is brought to you by Acme. A rewritten read with code OTHER at checkout.'},
        headers=csrf(app_client))
    assert edited.status_code == 200 and _state(db) == 'edited'
    assert db.find_pattern_by_community_id(CID)['protected_from_sync'] == 1


class ServingClient(Client):
    def __init__(self, pattern):
        self.pattern = pattern

    def get_changes(self, base_url, since):
        change = {'seq': 1, 'op': 'upsert', 'community_id': CID, 'pattern': self.pattern}
        return Result('ok', 200, {'changes': [change], 'next': 1, 'has_more': False, 'ad_scopes_version': 1})


def test_content_hash_ignores_sponsor_tags_and_keys_the_importer_never_reads():
    legacy = {**PATTERN, 'sponsor_tags': ['business']}
    assert engine.content_hash_of(legacy) == engine.content_hash_of(PATTERN)
    assert engine.content_hash_of({**PATTERN, 'upvotes': 9}) == engine.content_hash_of(PATTERN)
    assert engine.content_hash_of({**PATTERN, 'text_template': PATTERN['text_template'] + ' More.'}) != \
        engine.content_hash_of(PATTERN)


def test_a_pattern_served_without_sponsor_tags_keeps_its_local_state(app_client, fp_feed):
    db = fp_feed
    db.delete_all_community_patterns()
    db.set_setting('community_consent', 'receive', is_default=False)
    try:
        engine.sync_now(db, client=ServingClient({**PATTERN, 'sponsor_tags': ['business']}))
        pattern_id = db.find_pattern_by_community_id(CID)['id']
        db.update_ad_pattern(pattern_id, is_active=0, disabled_reason='manual')
        before = db.find_pattern_by_community_id(CID)

        summary = engine.sync_now(db, client=ServingClient(PATTERN))
        assert (summary['updated'], summary['skipped']) == (0, 1)
        unprotected = db.find_pattern_by_community_id(CID)
        assert unprotected == before
        assert unprotected['is_active'] == 0 and unprotected['disabled_reason'] == 'manual'

        edited = app_client.put(f'/api/v1/patterns/{pattern_id}', json={
            'text_template': 'This episode is brought to you by Acme. A rewritten read with code OTHER at checkout.'},
            headers=csrf(app_client))
        assert edited.status_code == 200
        before = db.find_pattern_by_community_id(CID)
        engine.sync_now(db, client=ServingClient({**PATTERN, 'last_confirmed_at': '2026-12-01T08:00:00Z'}))
        after = db.find_pattern_by_community_id(CID)
        assert edit_state(after) == 'edited' and after['protected_from_sync'] == 1
        assert after['text_template'] == before['text_template'] and after['is_active'] == 0
    finally:
        db.delete_all_community_patterns()
        db.clear_setting('community_consent')
        db.clear_setting('community_sync_cursor')
