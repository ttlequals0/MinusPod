"""Approving a Pattern Cleanup suggestion that names a sponsor makes a sync-created sponsor local."""
import pytest

from pattern_cleanup import apply_suggestion
from tests.unit.test_pattern_cleanup_service import AD, AD2, _pattern, _suggest


def _origin(db, name):
    return db.get_known_sponsor_by_name(name)['origin']


@pytest.fixture
def synced(temp_db):
    for name in ('Acme', 'Widgetco'):
        temp_db.create_known_sponsor(name=name, origin='sync')
    return temp_db


def test_trim_naming_a_sponsor_makes_it_local(synced):
    p = _pattern(synced, text='Acme sponsors the beginning. ' + AD2, sponsor='Acme Inc')
    apply_suggestion(synced, _suggest(synced, p, 'trim', {'text': AD2, 'sponsor': 'Widgetco'}))
    assert _origin(synced, 'Widgetco') is None
    assert _origin(synced, 'Acme') == 'sync'


def test_trim_without_a_sponsor_leaves_a_synced_sponsor_alone(synced):
    p = _pattern(synced, sponsor='Acme')
    apply_suggestion(synced, _suggest(synced, p, 'trim', {'text': AD}))
    assert _origin(synced, 'Acme') == 'sync'


def test_rename_makes_the_new_sponsor_local(synced):
    p = _pattern(synced, text=AD, sponsor='Acme Inc')
    apply_suggestion(synced, _suggest(synced, p, 'rename', {'sponsor': 'Acme'}))
    assert _origin(synced, 'Acme') is None
    assert _origin(synced, 'Widgetco') == 'sync'


def test_split_makes_each_piece_sponsor_local(synced):
    p = _pattern(synced, text=AD + ' ' + AD2, sponsor='Acme Inc')
    apply_suggestion(synced, _suggest(synced, p, 'split', {'pieces': [
        {'text': AD, 'sponsor': 'Acme'}, {'text': AD2, 'sponsor': 'Widgetco'}]}))
    assert _origin(synced, 'Acme') is None
    assert _origin(synced, 'Widgetco') is None
