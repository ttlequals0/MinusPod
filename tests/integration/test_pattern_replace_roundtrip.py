"""Exporting every pattern and replace-importing the file back loses nothing."""
import json

import pytest

from api import get_database
from sponsor_normalize import get_or_create_known_sponsor
from tests.integration.fingerprint_helpers import csrf

ROWS = [
    ('Brought to you by Acme Widgets, the easy way to order widgets online today.', 'Acme Widgets',
     ['Brought to you by Acme'], ['Visit acmewidgets.com']),
    ('This episode is sponsored by Beta Corp, visit betacorp.com for a free trial offer.', 'Beta Corp',
     ['Sponsored by Beta Corp'], []),
    ('Our friends at Gamma Foods make dinner easy, use code SHOW for ten percent off.', 'Gamma Foods',
     [], ['Use code SHOW']),
]


def _snapshot():
    return sorted(
        (p['text_template'], p.get('sponsor'), json.dumps(p.get('intro_variants')),
         json.dumps(p.get('outro_variants')))
        for p in get_database().get_ad_patterns(active_only=False))


@pytest.fixture
def seeded(app_client):
    db = get_database()
    for p in db.get_ad_patterns(active_only=False):
        db.delete_ad_pattern(p['id'])
    return db


def _seed(db, rows):
    for text, sponsor, intro, outro in rows:
        sid = get_or_create_known_sponsor(db, sponsor)
        db.create_ad_pattern(scope='global', text_template=text, sponsor_id=sid,
                             intro_variants=intro, outro_variants=outro)


def _roundtrip(app_client):
    exported = app_client.get('/api/v1/patterns/export?include_disabled=true').get_json()
    resp = app_client.post('/api/v1/patterns/import',
                           json={'patterns': exported['patterns'], 'mode': 'replace'},
                           headers=csrf(app_client))
    assert resp.status_code == 200, resp.get_data(as_text=True)
    return exported, resp.get_json()


def test_replace_import_of_own_export_keeps_every_pattern(app_client, seeded):
    _seed(seeded, ROWS)
    before = _snapshot()
    exported, body = _roundtrip(app_client)
    assert _snapshot() == before
    assert body['imported'] + body['updated'] == len(exported['patterns']) == len(ROWS)
    assert body['imported'] == len(ROWS)


def test_replace_import_keeps_patterns_sharing_a_sponsor_and_scope(app_client, seeded):
    shared = [
        ('Brought to you by Acme Widgets, the easy way to order widgets online today.', 'Acme Widgets', [], []),
        ('Acme Widgets makes ordering easy, go to acmewidgets.com and save ten percent.', 'Acme Widgets',
         ['Acme intro'], ['Acme outro']),
    ]
    _seed(seeded, shared)
    before = _snapshot()
    assert len(before) == 2
    exported, body = _roundtrip(app_client)
    assert _snapshot() == before
    assert body['imported'] + body['updated'] == len(exported['patterns'])
