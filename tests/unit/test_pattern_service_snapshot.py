"""PatternService.pattern_snapshot: one load of each promotion-check list per block."""
import os
import sys
from unittest.mock import patch

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..', 'src'))

from database import Database
from pattern_service import PatternService


@pytest.fixture
def db(tmp_path):
    Database._instance = None
    if hasattr(Database, '_initialized'):
        Database._initialized = False
    instance = Database(data_dir=str(tmp_path))
    yield instance
    Database._instance = None


def _seed(db, brand='Acme'):
    sponsor_id = db.create_known_sponsor(name=brand, aliases=[], category=None)
    db.create_podcast('example-podcast', 'https://example.com/feed.xml', title='Example')
    text = f'this episode is brought to you by {brand} use code save at {brand} dot com today'
    return db.create_ad_pattern(
        scope='podcast', text_template=text, sponsor_id=sponsor_id, podcast_id='example-podcast',
        intro_variants=[], outro_variants=[])


def test_snapshot_loads_each_list_once(db):
    pid = _seed(db)
    service = PatternService(db)
    with patch.object(db, 'get_ad_patterns', wraps=db.get_ad_patterns) as spy:
        with service.pattern_snapshot():
            for _ in range(3):
                service.check_sponsor_global_promotion('Acme')
                service.check_for_promotion(pid)
        assert spy.call_count == 1


def test_no_snapshot_loads_every_time(db):
    _seed(db)
    service = PatternService(db)
    with patch.object(db, 'get_ad_patterns', wraps=db.get_ad_patterns) as spy:
        for _ in range(3):
            service.check_sponsor_global_promotion('Acme')
        assert spy.call_count == 3


def _loads(db, service):
    with patch.object(db, 'get_ad_patterns', wraps=db.get_ad_patterns) as spy:
        service._promotion_patterns(scope='podcast')
    return spy.call_count


def test_create_reloads_and_sees_new_pattern(db):
    _seed(db)
    service = PatternService(db)
    with service.pattern_snapshot():
        assert len(service._promotable_sponsor_patterns('Acme')) == 1
        sponsor_id = db.get_known_sponsor_by_name('Acme')['id']
        db.create_ad_pattern(
            scope='podcast', text_template='Acme is great, try Acme now at acme dot com please',
            sponsor_id=sponsor_id, podcast_id='example-podcast', intro_variants=[], outro_variants=[])
        assert len(service._promotable_sponsor_patterns('Acme')) == 2


def test_delete_reloads(db):
    pid = _seed(db)
    service = PatternService(db)
    with service.pattern_snapshot():
        assert len(service._promotable_sponsor_patterns('Acme')) == 1
        db.delete_ad_pattern(pid)
        assert _loads(db, service) == 1
        assert service._promotable_sponsor_patterns('Acme') == []


def test_text_change_is_seen(db):
    pid = _seed(db)
    service = PatternService(db)
    with service.pattern_snapshot():
        assert len(service._promotable_sponsor_patterns('Acme')) == 1
        db.update_ad_pattern(pid, text_template='nothing about the brand in this text at all')
        assert service._promotable_sponsor_patterns('Acme') == []


def test_sponsor_change_is_seen(db):
    pid = _seed(db)
    service = PatternService(db)
    other = db.create_known_sponsor(name='Globex', aliases=[], category=None)
    with service.pattern_snapshot():
        assert len(service._promotable_sponsor_patterns('Acme')) == 1
        db.update_ad_pattern(pid, sponsor_id=other)
        assert service._promotable_sponsor_patterns('Acme') == []


def test_counter_only_update_does_not_reload(db):
    pid = _seed(db)
    service = PatternService(db)
    with service.pattern_snapshot():
        service._promotion_patterns(scope='podcast')
        db.update_ad_pattern(pid, confirmation_count=5, last_matched_at='2026-01-01T00:00:00Z')
        db.increment_pattern_match(pid)
        assert _loads(db, service) == 0


def test_snapshot_clears_on_exit(db):
    _seed(db)
    service = PatternService(db)
    with service.pattern_snapshot():
        service._promotable_sponsor_patterns('Acme')
    assert service._snapshot is None
