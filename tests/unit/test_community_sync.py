"""Tests for community_sync.apply_catalog semantics."""
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..', 'src'))

from database import Database  # noqa: E402
from tests.community_apply import apply_catalog  # noqa: E402


@pytest.fixture
def db(tmp_path):
    Database._instance = None  # type: ignore[attr-defined]
    instance = Database(data_dir=str(tmp_path))
    yield instance
    Database._instance = None  # type: ignore[attr-defined]


def _pattern_entry(cid, version=1, sponsor='Squarespace', text='community version ',
                    category=None, last_confirmed_at=None):
    data = {
        'community_id': cid,
        'version': version,
        'scope': 'global',
        'sponsor': sponsor,
        'text_template': f'{text} for {sponsor} dot com slash show promo SHOW save ten percent today extra body',
        'intro_variants': [],
        'outro_variants': [],
    }
    if category is not None:
        data['category'] = category
    if last_confirmed_at is not None:
        data['last_confirmed_at'] = last_confirmed_at
    return {
        'community_id': cid,
        'version': version,
        'data': data,
    }


def test_apply_catalog_insert_update_delete(db):
    # Initial sync: insert two patterns.
    summary = apply_catalog(db, {
        'manifest_version': 1,
        'patterns': [
            _pattern_entry('c-1'),
            _pattern_entry('c-2', sponsor='NordVPN', text='community nord text'),
        ],
    })
    assert summary['inserted'] == 2
    assert summary['updated'] == 0
    assert summary['deleted'] == 0

    rows = db.get_patterns_by_source('community', active_only=False)
    assert len(rows) == 2

    # Second sync: bump version of c-1, drop c-2, add c-3.
    summary = apply_catalog(db, {
        'manifest_version': 2,
        'patterns': [
            _pattern_entry('c-1', version=2, text='community version two'),
            _pattern_entry('c-3', sponsor='ExpressVPN', text='community express'),
        ],
    })
    assert summary['inserted'] == 1
    assert summary['updated'] == 1
    assert summary['deleted'] == 1

    rows = db.get_patterns_by_source('community', active_only=False)
    cids = {r['community_id'] for r in rows}
    assert cids == {'c-1', 'c-3'}
    c1 = next(r for r in rows if r['community_id'] == 'c-1')
    assert c1['version'] == 2
    assert 'version two' in c1['text_template']


def test_apply_catalog_carries_last_confirmed_at_into_community_column(db):
    apply_catalog(db, {
        'manifest_version': 1,
        'patterns': [_pattern_entry('c-conf', last_confirmed_at='2026-01-01T00:00:00Z')],
    })
    rows = db.get_patterns_by_source('community', active_only=False)
    row = next(r for r in rows if r['community_id'] == 'c-conf')
    assert row['community_last_confirmed_at'] == '2026-01-01T00:00:00Z'

    # Update: a newer version bumping the confirmation date overwrites it.
    apply_catalog(db, {
        'manifest_version': 2,
        'patterns': [_pattern_entry(
            'c-conf', version=2, last_confirmed_at='2026-06-01T00:00:00Z',
        )],
    })
    rows = db.get_patterns_by_source('community', active_only=False)
    row = next(r for r in rows if r['community_id'] == 'c-conf')
    assert row['community_last_confirmed_at'] == '2026-06-01T00:00:00Z'


def test_apply_catalog_respects_protected_flag(db):
    apply_catalog(db, {'manifest_version': 1, 'patterns': [_pattern_entry('p-1')]})
    rows = db.get_patterns_by_source('community', active_only=False)
    assert len(rows) == 1
    pid = rows[0]['id']
    db.set_pattern_protected(pid, True)

    # Re-sync: try to bump version and drop. Protected pattern should survive both.
    summary = apply_catalog(db, {
        'manifest_version': 2,
        'patterns': [_pattern_entry('p-1', version=5, text='attempted overwrite text')],
    })
    assert summary['updated'] == 0
    assert summary['skipped'] >= 1
    rows = db.get_patterns_by_source('community', active_only=False)
    assert rows[0]['version'] == 1

    summary = apply_catalog(db, {'manifest_version': 3, 'patterns': []})
    assert summary['deleted'] == 0
    assert summary['skipped'] >= 1
    rows = db.get_patterns_by_source('community', active_only=False)
    assert len(rows) == 1  # still present


# ========== community_sync_categories filtering ==========

class TestCommunitySyncCategoryFilter:

    def test_default_settings_accept_all_categories_no_filtering(self, db):
        """Upgrade no-op: an unset community_sync_categories setting imports
        exactly as before the setting existed."""
        summary = apply_catalog(db, {
            'manifest_version': 1,
            'patterns': [
                _pattern_entry('c-1', category='cross_promo'),
                _pattern_entry('c-2', sponsor='NordVPN', text='nord text', category='self_promo'),
            ],
        })
        assert summary['inserted'] == 2
        assert summary['filtered'] == 0
        rows = db.get_patterns_by_source('community', active_only=False)
        assert len(rows) == 2
        assert all(r['is_active'] for r in rows)

    def test_new_entry_of_excluded_category_is_filtered_not_inserted(self, db):
        db.set_setting('community_sync_categories', json.dumps(['sponsor']))
        summary = apply_catalog(db, {
            'manifest_version': 1,
            'patterns': [_pattern_entry('c-1', category='cross_promo')],
        })
        assert summary['inserted'] == 0
        assert summary['filtered'] == 1
        assert db.get_patterns_by_source('community', active_only=False) == []

    def test_accepted_category_entry_still_inserts(self, db):
        db.set_setting('community_sync_categories', json.dumps(['sponsor']))
        summary = apply_catalog(db, {
            'manifest_version': 1,
            'patterns': [_pattern_entry('c-1', category='sponsor')],
        })
        assert summary['inserted'] == 1
        assert summary['filtered'] == 0

    def test_existing_row_deactivated_when_category_later_excluded(self, db):
        # First sync: accept everything, insert a cross_promo pattern active.
        apply_catalog(db, {
            'manifest_version': 1,
            'patterns': [_pattern_entry('c-1', category='cross_promo')],
        })
        rows = db.get_patterns_by_source('community', active_only=False)
        assert len(rows) == 1 and rows[0]['is_active']

        # Now exclude cross_promo and re-sync with the same (unchanged) entry.
        db.set_setting('community_sync_categories', json.dumps(['sponsor']))
        summary = apply_catalog(db, {
            'manifest_version': 1,
            'patterns': [_pattern_entry('c-1', category='cross_promo')],
        })
        assert summary['filtered'] == 1
        assert summary['inserted'] == 0
        assert summary['updated'] == 0
        rows = db.get_patterns_by_source('community', active_only=False)
        assert len(rows) == 1
        assert rows[0]['is_active'] == 0
        assert rows[0]['disabled_reason'] == 'category_filtered'

    def test_reenabling_category_reactivates_on_next_sync(self, db):
        apply_catalog(db, {
            'manifest_version': 1,
            'patterns': [_pattern_entry('c-1', category='cross_promo')],
        })
        db.set_setting('community_sync_categories', json.dumps(['sponsor']))
        apply_catalog(db, {
            'manifest_version': 1,
            'patterns': [_pattern_entry('c-1', category='cross_promo')],
        })
        rows = db.get_patterns_by_source('community', active_only=False)
        assert rows[0]['is_active'] == 0

        # Re-enable cross_promo: the next sync must reactivate the row.
        db.set_setting(
            'community_sync_categories', json.dumps(['sponsor', 'cross_promo']))
        summary = apply_catalog(db, {
            'manifest_version': 1,
            'patterns': [_pattern_entry('c-1', category='cross_promo')],
        })
        assert summary['filtered'] == 0
        rows = db.get_patterns_by_source('community', active_only=False)
        assert rows[0]['is_active'] == 1
        assert rows[0]['disabled_reason'] is None

    def test_manually_disabled_row_not_resurrected_by_category_reenable(self, db):
        """A row disabled for an unrelated reason (not the category filter)
        must not be reactivated just because its category is accepted."""
        apply_catalog(db, {
            'manifest_version': 1,
            'patterns': [_pattern_entry('c-1', category='sponsor')],
        })
        rows = db.get_patterns_by_source('community', active_only=False)
        pid = rows[0]['id']
        db.update_ad_pattern(pid, is_active=0, disabled_reason='manual')

        summary = apply_catalog(db, {
            'manifest_version': 1,
            'patterns': [_pattern_entry('c-1', category='sponsor')],
        })
        assert summary['filtered'] == 0
        row = db.get_ad_pattern_by_id(pid)
        assert row['is_active'] == 0
        assert row['disabled_reason'] == 'manual'

    def test_local_patterns_untouched_by_category_filter(self, db):
        """Only community-sourced rows (a community_id) may be touched by
        the filter, regardless of their own category."""
        local_id = db.create_ad_pattern(
            scope='global', text_template='a local pattern of excluded category',
            category='cross_promo',
        )
        db.set_setting('community_sync_categories', json.dumps(['sponsor']))
        apply_catalog(db, {'manifest_version': 1, 'patterns': []})

        local_pattern = db.get_ad_pattern_by_id(local_id)
        assert local_pattern['is_active'] == 1
        assert local_pattern['disabled_reason'] is None


GOLDEN_FIRST = {'inserted': 3, 'updated': 0, 'deleted': 0, 'skipped': 0, 'skipped_reasons': {},
                'deactivated': 0, 'errors': 2, 'rejected': 0, 'filtered': 1}
GOLDEN_SECOND = {'inserted': 0, 'updated': 1, 'deleted': 1, 'skipped': 1, 'skipped_reasons': {},
                 'deactivated': 0, 'errors': 0, 'rejected': 0, 'filtered': 1}


def _golden_manifests():
    first = {'manifest_version': 1, 'patterns': [
        _pattern_entry('c-1'),
        _pattern_entry('c-2', sponsor='NordVPN', text='community nord text'),
        _pattern_entry('c-3', sponsor='ExpressVPN', text='community express', category='intro'),
        {'community_id': 'c-4', 'content_hash': 'a' * 64, 'path': 'p/c-4.json'},
        {'community_id': 'c-5', 'content_hash': 'b' * 64},
        'not-a-dict',
    ]}
    second = {'manifest_version': 2, 'patterns': [
        _pattern_entry('c-1', version=2, text='community version two'),
        _pattern_entry('c-3', sponsor='ExpressVPN', text='community express', category='intro'),
        {'community_id': 'c-4', 'content_hash': 'a' * 64, 'path': 'p/c-4.json'},
    ]}
    return first, second


def test_apply_catalog_output_is_unchanged_by_the_refactor(db):
    db.set_setting('community_sync_categories', json.dumps(['sponsor']), is_default=False)
    first, second = _golden_manifests()

    def fetch(path):
        return _pattern_entry('x', sponsor='Acme', text='community fetched')['data']

    assert apply_catalog(db, first, fetch) == GOLDEN_FIRST
    assert apply_catalog(db, second, fetch) == GOLDEN_SECOND
