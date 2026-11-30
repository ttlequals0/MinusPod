"""Manual pattern import refuses hostile characters per row and keeps sponsor names unrestricted."""
import json

import pytest

from api import get_database
from tests.integration.fingerprint_helpers import csrf

READ = 'This episode is brought to you by Acme Widgets, the easy way to order widgets online today.'
LONG_NAME = 'Acme #' + 'x' * 84


def _row(text=READ, sponsor='Acme Widgets', **extra):
    return {'scope': 'global', 'text_template': text, 'sponsor': sponsor, **extra}


def _import(app_client, rows, mode='supplement'):
    return app_client.post('/api/v1/patterns/import', json={'patterns': rows, 'mode': mode},
                           headers=csrf(app_client))


def _stored_texts():
    return {p['text_template'] for p in get_database().get_ad_patterns(active_only=False)}


@pytest.fixture(autouse=True)
def _clean_patterns(app_client):
    db = get_database()
    for p in db.get_ad_patterns(active_only=False):
        db.delete_ad_pattern(p['id'])
    yield


@pytest.mark.parametrize('field,value', [
    ('text_template', READ + ' <b>bold</b>'),
    ('text_template', READ + '\u200b'),
    ('text_template', READ + '\x00'),
    ('text_template', READ + '\u202e'),
    ('sponsor', 'Acme\u200bWidgets'),
    ('sponsor', 'Acme <Widgets>'),
    ('sponsor', 'Acme\x07'),
    ('intro_variants', ['Brought to you by\u2066 Acme']),
    ('outro_variants', ['visit <script>']),
    ('network_id', 'net\u200bwork'),
    ('podcast_id', 'pod\x00cast'),
    ('dai_platform', 'megaphone\u202e'),
])
def test_hostile_character_refuses_only_that_row(app_client, field, value):
    good = _row(text='Brought to you by Beta Corp, visit betacorp.com today for a free trial offer.',
                sponsor='Beta Corp')
    bad = _row(**{field: value}) if field != 'text_template' else _row(text=value)
    if field == 'text_template':
        bad['sponsor'] = 'Acme Widgets'
    resp = _import(app_client, [bad, good])
    assert resp.status_code == 200, resp.get_data(as_text=True)
    body = resp.get_json()
    assert body['imported'] == 1
    assert body['rejectedCount'] == 1
    assert body['rejected'][0]['index'] == 0
    assert body['rejected'][0]['reasons']
    assert good['text_template'] in _stored_texts()
    assert len(_stored_texts()) == 1


def test_clean_rows_report_no_rejections(app_client):
    body = _import(app_client, [_row()]).get_json()
    assert body['rejected'] == [] and body['rejectedCount'] == 0


def test_rejection_reason_names_the_character(app_client):
    body = _import(app_client, [_row(text=READ + '\u200b')]).get_json()
    assert 'U+200B' in body['rejected'][0]['reasons'][0]


def test_long_sponsor_name_with_punctuation_is_imported(app_client):
    assert len(LONG_NAME) == 90
    body = _import(app_client, [_row(sponsor=LONG_NAME)]).get_json()
    assert body['imported'] == 1 and body['rejected'] == []
    assert get_database().get_known_sponsor_by_name(LONG_NAME)


def test_replace_with_a_refused_row_changes_nothing(app_client):
    db = get_database()
    db.create_ad_pattern(scope='global', text_template='old pattern text to keep around')
    resp = _import(app_client, [_row(text=READ + '\u200b'), _row(text=READ + ' Go now.')], mode='replace')
    assert resp.status_code == 400
    body = resp.get_json()
    assert body['rejected'][0]['index'] == 0 and 'U+200B' in body['rejected'][0]['reasons'][0]
    assert 'Nothing was changed' in body['error'] and 'mode=merge' in body['error']
    assert _stored_texts() == {'old pattern text to keep around'}


def test_replace_with_clean_rows_still_replaces(app_client):
    get_database().create_ad_pattern(scope='global', text_template='old pattern text to be replaced')
    body = _import(app_client, [_row(text=READ + ' Go now.')], mode='replace').get_json()
    assert body['imported'] == 1 and body['rejectedCount'] == 0
    assert _stored_texts() == {READ + ' Go now.'}


def test_merge_with_a_refused_row_imports_the_clean_rows(app_client):
    body = _import(app_client, [_row(text=READ + '\u200b'), _row(text=READ + ' Go now.')],
                   mode='merge').get_json()
    assert body['imported'] == 1 and body['rejectedCount'] == 1
    assert _stored_texts() == {READ + ' Go now.'}


def test_double_encoded_variants_from_an_older_export_are_repaired(app_client):
    once = json.dumps(['Brought to you by Acme'])
    twice = json.dumps(once)
    body = _import(app_client, [_row(intro_variants=twice, outro_variants=once)], mode='merge').get_json()
    assert body['imported'] == 1 and body['rejected'] == [] and body['warnings'] == []
    stored = next(p for p in get_database().get_ad_patterns(active_only=False) if p['text_template'] == READ)
    assert json.loads(stored['intro_variants']) == ['Brought to you by Acme']
    assert json.loads(stored['outro_variants']) == ['Brought to you by Acme']


@pytest.mark.parametrize('value', ['not json at all', '{"a": 1}', '[1, 2]', 42])
def test_unreadable_variants_import_the_row_with_a_warning(app_client, value):
    body = _import(app_client, [_row(intro_variants=value)], mode='merge').get_json()
    assert body['imported'] == 1 and body['rejected'] == []
    assert body['warnings'] == [{'index': 0, 'reasons': ['intro_variants could not be read and was not imported']}]
    stored = next(p for p in get_database().get_ad_patterns(active_only=False) if p['text_template'] == READ)
    assert json.loads(stored['intro_variants']) == []


def test_empty_payload_returns_the_normal_keys(app_client):
    body = _import(app_client, []).get_json()
    assert (body['imported'], body['updated'], body['skipped'], body['rejectedCount']) == (0, 0, 0, 0)
    assert body['rejected'] == [] and body['warnings'] == []


def test_rejection_is_logged_once_with_repr(app_client, caplog):
    with caplog.at_level('WARNING'):
        _import(app_client, [_row(text='evil\nFAKE LOG LINE\u200b')])
    lines = [r.getMessage() for r in caplog.records if 'refused' in r.getMessage()]
    assert len(lines) == 1 and 'U+200B' in lines[0]
    assert all(not ln.startswith('FAKE LOG LINE') for ln in caplog.text.splitlines())


def test_own_export_round_trips_with_no_row_refused(app_client):
    db = get_database()
    sid = db.create_known_sponsor(name='Round Trip Acme')
    db.create_ad_pattern(scope='global', text_template=READ, sponsor_id=sid,
                         intro_variants=['Brought to you by Acme'], outro_variants=['acme.com slash show'],
                         category='sponsor')
    db.create_ad_pattern(scope='podcast', podcast_id='example-podcast', text_template=READ + ' Podcast.',
                         network_id='examplenet')
    exported = app_client.get('/api/v1/patterns/export?include_disabled=true&include_corrections=true')
    assert exported.status_code == 200
    payload = exported.get_json()
    assert len(payload['patterns']) == 2
    for p in db.get_ad_patterns(active_only=False):
        db.delete_ad_pattern(p['id'])
    body = _import(app_client, payload['patterns']).get_json()
    assert body['rejected'] == [] and body['imported'] == 2
    stored = {p['text_template']: p for p in db.get_ad_patterns(active_only=False)}
    first, second = stored[READ], stored[READ + ' Podcast.']
    assert json.loads(first['intro_variants']) == ['Brought to you by Acme']
    assert json.loads(first['outro_variants']) == ['acme.com slash show']
    assert (first['sponsor'], first['category']) == ('Round Trip Acme', 'sponsor')
    assert (second['podcast_id'], second['network_id']) == ('example-podcast', 'examplenet')

def test_json_encoded_variant_with_an_escaped_invisible_character_is_refused(app_client):
    body = _import(app_client, [_row(intro_variants='["Brought\\u200b by Acme"]')]).get_json()
    assert body['rejectedCount'] == 1 and 'U+200B' in body['rejected'][0]['reasons'][0]


def test_import_does_not_make_a_synced_sponsor_local(app_client):
    db = get_database()
    sid = db.create_known_sponsor(name='Synced Acme', origin='sync')
    body = _import(app_client, [_row(sponsor='Synced Acme')]).get_json()
    assert body['imported'] == 1
    assert db.get_known_sponsor_by_name('Synced Acme')['origin'] == 'sync'
    assert db.get_known_sponsor_by_name('Synced Acme')['id'] == sid
