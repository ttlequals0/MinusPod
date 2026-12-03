"""Guard 5 over the API: manual merge and file import never cross local and community; suggestions use local only."""
import pytest

from api import get_database
from sponsor_normalize import get_or_create_known_sponsor
from tests.integration.fingerprint_helpers import csrf

TEXT = ('this episode is brought to you by acme widgets the easiest way to order widgets online '
        'visit acme widgets dot com slash show for ten percent off your first order today')


@pytest.fixture
def seeded(app_client):
    db = get_database()

    def wipe():
        for p in db.get_ad_patterns(active_only=False):
            db.delete_ad_pattern(p['id'])

    wipe()
    yield db
    wipe()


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
        assert r.get_json()['error'] == 'Your own patterns and AdSieve patterns are never merged with each other.'
    assert _rows(seeded) == before


def test_manual_merge_within_one_source_still_works(app_client, seeded):
    sid = get_or_create_known_sponsor(seeded, 'Acme Widgets')
    a = seeded.create_ad_pattern(scope='global', text_template=TEXT, sponsor_id=sid)
    b = seeded.create_ad_pattern(scope='global', text_template=TEXT + ' x', sponsor_id=sid)
    r = app_client.post('/api/v1/patterns/merge', json={'keep_id': a, 'merge_ids': [b]}, headers=csrf(app_client))
    assert r.status_code == 200
    assert [row['id'] for row in _rows(seeded)] == [a]


def test_suggestions_compare_local_patterns_only(app_client, seeded):
    sid = get_or_create_known_sponsor(seeded, 'Acme Widgets')
    _pair(seeded, sid)
    assert app_client.get('/api/v1/patterns/merge-suggestions').get_json()['suggestions'] == []
    twin = seeded.create_ad_pattern(scope='global', text_template=TEXT + ' y', sponsor_id=sid)
    local_ids = {r['id'] for r in _rows(seeded) if r['source'] == 'local'}
    assert twin in local_ids
    suggestions = app_client.get('/api/v1/patterns/merge-suggestions').get_json()['suggestions']
    assert len(suggestions) == 1
    assert set(suggestions[0]['pattern_ids']) == local_ids
    assert {m['source'] for m in suggestions[0]['members']} == {'local'}


def test_suggestions_skip_a_community_only_group(app_client, seeded):
    sid = get_or_create_known_sponsor(seeded, 'Acme Widgets')
    for n in (2, 3):
        seeded.create_ad_pattern(scope='global', text_template=TEXT + f' {n}', sponsor_id=sid,
                                 source='community', community_id=f'c-merge-{n}')
    assert app_client.get('/api/v1/patterns/merge-suggestions').get_json()['suggestions'] == []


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


def _replace(app_client, rows):
    r = app_client.post('/api/v1/patterns/import', json={'mode': 'replace', 'patterns': rows}, headers=csrf(app_client))
    assert r.status_code == 200, r.get_data(as_text=True)
    return r.get_json()


def test_replace_import_keeps_community_rows_and_replaces_local_ones(app_client, seeded):
    sid = get_or_create_known_sponsor(seeded, 'Acme Widgets')
    community = seeded.create_ad_pattern(scope='global', text_template=TEXT + ' unrelated', sponsor_id=sid,
                                         source='community', community_id='c-replace-1')
    stale = seeded.create_ad_pattern(scope='global', text_template=TEXT + ' stale', sponsor_id=sid)
    kept = seeded.create_ad_pattern(scope='global', text_template=TEXT, sponsor_id=sid)
    body = _replace(app_client, [{'scope': 'global', 'text_template': TEXT, 'sponsor': 'Acme Widgets'}])
    assert (body['deleted'], body['kept'], body['imported']) == (1, 1, 0)
    ids = {r['id'] for r in _rows(seeded)}
    assert ids == {community, kept} and stale not in ids


def test_replace_import_row_colliding_only_with_a_community_row_becomes_a_local_row(app_client, seeded):
    sid = get_or_create_known_sponsor(seeded, 'Acme Widgets')
    community = seeded.create_ad_pattern(scope='global', text_template=TEXT, sponsor_id=sid,
                                         source='community', community_id='c-replace-2')
    other = seeded.create_ad_pattern(scope='global', text_template=TEXT + ' other', sponsor_id=sid)
    body = _replace(app_client, [{'scope': 'global', 'text_template': TEXT, 'sponsor': 'Acme Widgets'}])
    assert (body['imported'], body['deleted'], body['kept']) == (1, 1, 0)
    rows = _rows(seeded)
    assert {r['id'] for r in rows if r['source'] == 'community'} == {community}
    locals_ = [r for r in rows if r['source'] == 'local']
    assert len(locals_) == 1 and locals_[0]['id'] != other and locals_[0]['text_template'] == TEXT
