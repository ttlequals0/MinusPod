"""Guard 5 over the API: manual merge, merge suggestions and file import never cross local and community."""
import pytest

from api import get_database
from sponsor_normalize import get_or_create_known_sponsor
from tests.integration.fingerprint_helpers import csrf

TEXT = ('this episode is brought to you by acme widgets the easiest way to order widgets online '
        'visit acme widgets dot com slash show for ten percent off your first order today')


@pytest.fixture
def seeded(app_client):
    db = get_database()
    for p in db.get_ad_patterns(active_only=False):
        db.delete_ad_pattern(p['id'])
    return db


def _pair(db, sid):
    local = db.create_ad_pattern(scope='global', text_template=TEXT, sponsor_id=sid)
    community = db.create_ad_pattern(scope='global', text_template=TEXT + ' x', sponsor_id=sid,
                                     source='community', community_id='c-merge-1')
    return local, community


def _rows(db):
    return [dict(r) for r in db.get_connection().execute('SELECT * FROM ad_patterns ORDER BY id')]


def test_manual_merge_across_sources_is_409_and_changes_nothing(app_client, seeded):
    sid = get_or_create_known_sponsor(seeded, 'Acme Widgets')
    local, community = _pair(seeded, sid)
    before = _rows(seeded)
    for keep, fold in ((local, community), (community, local)):
        r = app_client.post('/api/v1/patterns/merge', json={'keep_id': keep, 'merge_ids': [fold]},
                            headers=csrf(app_client))
        assert r.status_code == 409
        assert r.get_json()['error'] == 'Local and community patterns are never merged with each other.'
    assert _rows(seeded) == before


def test_manual_merge_within_one_source_still_works(app_client, seeded):
    sid = get_or_create_known_sponsor(seeded, 'Acme Widgets')
    a = seeded.create_ad_pattern(scope='global', text_template=TEXT, sponsor_id=sid)
    b = seeded.create_ad_pattern(scope='global', text_template=TEXT + ' x', sponsor_id=sid)
    r = app_client.post('/api/v1/patterns/merge', json={'keep_id': a, 'merge_ids': [b]}, headers=csrf(app_client))
    assert r.status_code == 200
    assert [row['id'] for row in _rows(seeded)] == [a]


def test_suggestions_never_mix_sources_and_name_each_members_source(app_client, seeded):
    sid = get_or_create_known_sponsor(seeded, 'Acme Widgets')
    _pair(seeded, sid)
    assert app_client.get('/api/v1/patterns/merge-suggestions').get_json()['suggestions'] == []
    seeded.create_ad_pattern(scope='global', text_template=TEXT + ' y', sponsor_id=sid)
    suggestions = app_client.get('/api/v1/patterns/merge-suggestions').get_json()['suggestions']
    assert len(suggestions) == 1
    assert {m['source'] for m in suggestions[0]['members']} == {'local'}


def test_import_matching_a_community_row_skips_without_touching_it(app_client, seeded):
    sid = get_or_create_known_sponsor(seeded, 'Acme Widgets')
    community = seeded.create_ad_pattern(scope='global', text_template=TEXT, sponsor_id=sid,
                                         source='community', community_id='c-import-1')
    before = _rows(seeded)
    r = app_client.post('/api/v1/patterns/import', json={'mode': 'merge', 'patterns': [
        {'scope': 'global', 'text_template': TEXT, 'sponsor': 'Acme Widgets', 'intro_variants': ['new intro']}]},
        headers=csrf(app_client))
    assert r.status_code == 200
    assert (r.get_json()['updated'], r.get_json()['imported']) == (0, 0)
    assert _rows(seeded) == before and community


def test_import_prefers_the_local_row_when_both_match(app_client, seeded):
    sid = get_or_create_known_sponsor(seeded, 'Acme Widgets')
    seeded.create_ad_pattern(scope='global', text_template=TEXT, sponsor_id=sid, source='community',
                             community_id='c-import-2')
    local = seeded.create_ad_pattern(scope='global', text_template=TEXT, sponsor_id=sid)
    r = app_client.post('/api/v1/patterns/import', json={'mode': 'merge', 'patterns': [
        {'scope': 'global', 'text_template': TEXT, 'sponsor': 'Acme Widgets', 'intro_variants': ['new intro']}]},
        headers=csrf(app_client))
    assert r.get_json()['updated'] == 1
    row = next(x for x in _rows(seeded) if x['id'] == local)
    assert 'new intro' in row['intro_variants']
