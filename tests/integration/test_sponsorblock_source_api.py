"""The sponsorblock source over the API: list filter, manual merge, export and import."""
import pytest

from api import get_database
from sponsor_normalize import get_or_create_known_sponsor
from tests.integration.fingerprint_helpers import csrf

SB = 'sponsorblock'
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


def _rows(db):
    return {r['id']: dict(r) for r in db.get_connection().execute('SELECT * FROM ad_patterns')}


def test_list_filters_by_the_new_source(app_client, seeded):
    sid = get_or_create_known_sponsor(seeded, 'Acme Widgets')
    sb = seeded.create_ad_pattern(scope='global', text_template=TEXT, sponsor_id=sid, source=SB)
    seeded.create_ad_pattern(scope='global', text_template=TEXT + ' x', sponsor_id=sid)
    body = app_client.get('/api/v1/patterns?source=sponsorblock').get_json()
    patterns = body['patterns'] if isinstance(body, dict) else body
    assert [p['id'] for p in patterns] == [sb] and patterns[0]['source'] == SB


def test_manual_merge_into_a_local_row_makes_it_sponsorblock(app_client, seeded):
    sid = get_or_create_known_sponsor(seeded, 'Acme Widgets')
    keep = seeded.create_ad_pattern(scope='global', text_template=TEXT, sponsor_id=sid)
    fold = seeded.create_ad_pattern(scope='global', text_template=TEXT + ' x', sponsor_id=sid, source=SB)
    r = app_client.post('/api/v1/patterns/merge', json={'keep_id': keep, 'merge_ids': [fold]},
                        headers=csrf(app_client))
    assert r.status_code == 200
    assert _rows(seeded)[keep]['source'] == SB and fold not in _rows(seeded)


def test_export_carries_the_source_and_import_preserves_only_sponsorblock(app_client, seeded):
    sid = get_or_create_known_sponsor(seeded, 'Acme Widgets')
    seeded.create_ad_pattern(scope='global', text_template=TEXT, sponsor_id=sid, source=SB)
    seeded.create_ad_pattern(scope='global', text_template=TEXT + ' local', sponsor_id=sid)
    exported = app_client.get('/api/v1/patterns/export').get_json()
    assert sorted(p['source'] for p in exported['patterns']) == ['local', SB]
    for pid in list(_rows(seeded)):
        seeded.delete_ad_pattern(pid)
    rows = [dict(p, source=p['source']) for p in exported['patterns']]
    rows.append({'scope': 'global', 'text_template': TEXT + ' odd', 'sponsor': 'Acme Widgets',
                 'source': 'community'})
    rows.append({'scope': 'global', 'text_template': TEXT + ' junk', 'sponsor': 'Acme Widgets',
                 'source': 'nonsense'})
    r = app_client.post('/api/v1/patterns/import', json={'mode': 'merge', 'patterns': rows},
                        headers=csrf(app_client))
    assert r.status_code == 200 and r.get_json()['imported'] == 4
    by_text = {row['text_template']: row['source'] for row in _rows(seeded).values()}
    assert by_text[TEXT] == SB
    assert by_text[TEXT + ' local'] == by_text[TEXT + ' odd'] == by_text[TEXT + ' junk'] == 'local'


def test_import_taints_a_matching_local_row(app_client, seeded):
    sid = get_or_create_known_sponsor(seeded, 'Acme Widgets')
    local = seeded.create_ad_pattern(scope='global', text_template=TEXT, sponsor_id=sid)
    r = app_client.post('/api/v1/patterns/import', json={'mode': 'merge', 'patterns': [
        {'scope': 'global', 'text_template': TEXT, 'sponsor': 'Acme Widgets', 'source': SB}]},
        headers=csrf(app_client))
    assert r.status_code == 200 and r.get_json()['updated'] == 1
    assert _rows(seeded)[local]['source'] == SB
    again = app_client.post('/api/v1/patterns/import', json={'mode': 'merge', 'patterns': [
        {'scope': 'global', 'text_template': TEXT, 'sponsor': 'Acme Widgets', 'source': 'local'}]},
        headers=csrf(app_client))
    assert again.status_code == 200 and _rows(seeded)[local]['source'] == SB


def test_preview_export_rejects_a_sponsorblock_pattern(app_client, seeded):
    pid = seeded.create_ad_pattern(scope='global', text_template=TEXT, source=SB)
    body = app_client.post('/api/v1/patterns/preview-export', json={'ids': [pid]},
                           headers=csrf(app_client)).get_json()
    assert body['ready_count'] == 0 and [r['code'] for r in body['rejected']] == ['sponsorblock_source']
