"""Sponsors created only by a community sync stay out of the LLM prompt sponsor list."""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..', 'src'))

from database import Database  # noqa: E402
from pattern_service import PatternService  # noqa: E402
from sponsor_service import SponsorService  # noqa: E402
from tests.unit.db_test_utils import assert_column_migrated  # noqa: E402

TEXT = 'Go to Acme dot com slash show for ten percent off your first order today.'


@pytest.fixture
def db(tmp_path):
    Database._instance = None  # type: ignore[attr-defined]
    instance = Database(data_dir=str(tmp_path))
    yield instance
    Database._instance = None  # type: ignore[attr-defined]


def _import(db, sponsor='Acme', cid='11111111-1111-1111-1111-111111111111'):
    PatternService(db).import_community_pattern({
        'community_id': cid, 'version': 1, 'scope': 'global', 'sponsor': sponsor,
        'text_template': TEXT, 'intro_variants': [], 'outro_variants': [],
    })


def _prompt_names(db):
    return {n.strip() for n in SponsorService(db).get_claude_sponsor_list().split(',')}


def _origin(db, name):
    return db.get_known_sponsor_by_name(name)['origin']


def test_synced_unknown_sponsor_is_left_out_of_prompt(db):
    _import(db)
    assert _origin(db, 'Acme') == 'sync'
    names = _prompt_names(db)
    assert 'Acme' not in names
    assert 'Squarespace' in names


def test_synced_seed_sponsor_stays_in_prompt(db):
    sid = db.get_known_sponsor_by_name('Squarespace')['id']
    db.get_connection().execute("UPDATE known_sponsors SET origin = 'sync' WHERE id = ?", (sid,))
    db.get_connection().commit()
    assert 'Squarespace' in _prompt_names(db)


def test_importing_an_existing_local_sponsor_keeps_it_local(db):
    _import(db, sponsor='Squarespace')
    assert _origin(db, 'Squarespace') is None
    assert 'Squarespace' in _prompt_names(db)


def test_operator_edit_makes_synced_sponsor_local(db):
    _import(db)
    service = SponsorService(db)
    service.update_sponsor(db.get_known_sponsor_by_name('Acme')['id'], category='retail')
    assert _origin(db, 'Acme') is None
    assert 'Acme' in _prompt_names(db)


def test_local_pattern_makes_synced_sponsor_local(db):
    _import(db)
    sid = db.get_known_sponsor_by_name('Acme')['id']
    db.create_ad_pattern(scope='global', text_template=TEXT, sponsor_id=sid)
    assert _origin(db, 'Acme') is None
    assert 'Acme' in _prompt_names(db)


def test_local_pattern_edit_pointing_at_synced_sponsor_makes_it_local(db):
    _import(db)
    sid = db.get_known_sponsor_by_name('Acme')['id']
    pid = db.create_ad_pattern(scope='global', text_template=TEXT, sponsor_id=None)
    db.update_ad_pattern(pid, sponsor_id=sid)
    assert _origin(db, 'Acme') is None


def test_sync_update_of_community_pattern_keeps_sponsor_synced(db):
    _import(db)
    PatternService(db).import_community_pattern({
        'community_id': '11111111-1111-1111-1111-111111111111', 'version': 2, 'scope': 'global',
        'sponsor': 'Acme', 'text_template': TEXT + ' Thanks.', 'intro_variants': [],
        'outro_variants': [],
    })
    assert _origin(db, 'Acme') == 'sync'


def test_correction_makes_synced_sponsor_local(db):
    _import(db)
    sid = db.get_known_sponsor_by_name('Acme')['id']
    db.create_pattern_correction('false_positive', sponsor_id=sid)
    assert _origin(db, 'Acme') is None


def test_origin_column_upgrades_and_existing_sponsors_stay_in_prompt(db):
    before = _prompt_names(db)
    assert before
    assert_column_migrated(db, 'known_sponsors', 'origin')
    assert _prompt_names(db) == before
    assert all(s['origin'] is None for s in db.get_known_sponsors(active_only=False))
