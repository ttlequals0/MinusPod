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
        (p['text_template'], p.get('sponsor'), p.get('scope'), p.get('network_id'), p.get('podcast_id'),
         json.dumps(p.get('intro_variants')),
         json.dumps(p.get('outro_variants')))
        for p in get_database().get_ad_patterns(active_only=False))


@pytest.fixture
def seeded(app_client):
    db = get_database()
    for p in db.get_ad_patterns(active_only=False):
        db.delete_ad_pattern(p['id'])
    return db


def _seed(db, rows, **scope):
    for text, sponsor, intro, outro in rows:
        sid = get_or_create_known_sponsor(db, sponsor)
        db.create_ad_pattern(**{'scope': 'global', **scope}, text_template=text, sponsor_id=sid,
                             intro_variants=intro, outro_variants=outro)


def _roundtrip(app_client):
    exported = app_client.get('/api/v1/patterns/export?include_disabled=true').get_json()
    resp = app_client.post('/api/v1/patterns/import',
                           json={'patterns': exported['patterns'], 'mode': 'replace'},
                           headers=csrf(app_client))
    assert resp.status_code == 200, resp.get_data(as_text=True)
    return exported, resp.get_json()


def test_replace_import_of_own_export_keeps_every_pattern(app_client, seeded):
    _seed(seeded, ROWS[:1])
    _seed(seeded, ROWS[1:2], scope='network', network_id='example-network')
    _seed(seeded, ROWS[2:], scope='podcast', podcast_id='example-podcast')
    before = _snapshot()
    exported, body = _roundtrip(app_client)
    assert _snapshot() == before
    assert body['imported'] + body['updated'] + body['skipped'] == len(exported['patterns']) == len(ROWS)
    assert body['kept'] == len(ROWS) and body['imported'] == 0


@pytest.mark.parametrize('mode', ['merge', 'supplement', 'replace'])
def test_retired_dai_scope_is_rejected_before_import(app_client, seeded, mode):
    _seed(seeded, ROWS[:1])
    before = _snapshot()
    response = app_client.post('/api/v1/patterns/import', json={
        'patterns': [{'scope': 'dai_platform', 'text_template': ROWS[0][0], 'sponsor': ROWS[0][1]}],
        'mode': mode,
    }, headers=csrf(app_client))
    assert response.status_code == 400
    assert _snapshot() == before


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
    assert body['imported'] + body['updated'] + body['skipped'] == len(exported['patterns'])


SHARED = [
    ('Brought to you by Acme Widgets, the easy way to order widgets online today.', 'Acme Widgets'),
    ('Acme Widgets makes ordering easy, go to acmewidgets.com and save ten percent.', 'Acme Widgets'),
    ('This episode is sponsored by Beta Corp, visit betacorp.com for a free trial offer.', 'Beta Corp'),
    ('Our friends at Gamma Foods make dinner easy, use code SHOW for ten percent off.', 'Gamma Foods'),
]


def _rows(rows=SHARED):
    return [{'scope': 'global', 'text_template': t, 'sponsor': sp} for t, sp in rows]


def _import(app_client, rows, mode):
    resp = app_client.post('/api/v1/patterns/import', json={'patterns': rows, 'mode': mode},
                           headers=csrf(app_client))
    assert resp.status_code == 200, resp.get_data(as_text=True)
    body = resp.get_json()
    assert body['imported'] + body['updated'] + body['skipped'] + body['rejectedCount'] == len(rows)
    return body


def _texts():
    return {p['text_template'] for p in get_database().get_ad_patterns(active_only=False)}


@pytest.mark.parametrize('mode', ['merge', 'supplement'])
def test_same_sponsor_rows_are_each_stored_into_an_empty_database(app_client, seeded, mode):
    body = _import(app_client, _rows(), mode)
    assert body['imported'] == 4 and body['updated'] == 0
    assert _texts() == {t for t, _ in SHARED}


def test_merge_twice_keeps_all_four_and_skips_them(app_client, seeded):
    _import(app_client, _rows(), 'merge')
    body = _import(app_client, _rows(), 'merge')
    assert body['skipped'] == 4 and body['updated'] == 0 and body['imported'] == 0
    assert _texts() == {t for t, _ in SHARED}
    assert len(_texts()) == len(get_database().get_ad_patterns(active_only=False))


def test_merge_into_a_database_that_holds_the_patterns_loses_none(app_client, seeded):
    _seed(seeded, [(t, sp, [], []) for t, sp in SHARED])
    body = _import(app_client, _rows(), 'merge')
    assert body['skipped'] == 4 and body['updated'] == 0 and body['imported'] == 0
    assert _texts() == {t for t, _ in SHARED}


def test_supplement_twice_does_not_duplicate(app_client, seeded):
    _import(app_client, _rows(), 'supplement')
    body = _import(app_client, _rows(), 'supplement')
    assert body['skipped'] == 4 and body['imported'] == 0
    assert len(get_database().get_ad_patterns(active_only=False)) == 4


@pytest.mark.parametrize('mode', ['merge', 'supplement', 'replace'])
def test_identical_rows_in_one_file_count_the_second_as_skipped(app_client, seeded, mode):
    rows = _rows(SHARED[:1] * 2)
    body = _import(app_client, rows, mode)
    assert body['imported'] == 1 and body['skipped'] == 1 and body['updated'] == 0
    assert len(get_database().get_ad_patterns(active_only=False)) == 1


def test_identical_text_with_different_whitespace_matches_the_existing_pattern(app_client, seeded):
    _seed(seeded, [(SHARED[0][0], SHARED[0][1], [], [])])
    rows = _rows(SHARED[:1])
    rows[0]['text_template'] = '  ' + SHARED[0][0].replace(' ', '  ') + '\n'
    body = _import(app_client, rows, 'supplement')
    assert body['skipped'] == 1 and len(_texts()) == 1


def _text(n):
    return f'Brought to you by Acme Widgets number {n}, visit acmewidgets.com/{n} for a free trial offer.'


def _row(n, **extra):
    return {'scope': 'global', 'text_template': _text(n), 'sponsor': 'Acme Widgets', **extra}


def _stored():
    return {p['text_template']: p for p in get_database().get_ad_patterns(active_only=False)}


@pytest.mark.parametrize('mode,counts', [('merge', (3, 0, 2)), ('supplement', (3, 0, 2))])
def test_new_rows_never_replace_an_unrelated_pattern_of_the_same_sponsor(app_client, seeded, mode, counts):
    _seed(seeded, [(_text(n), 'Acme Widgets', [], []) for n in (1, 2, 3)])
    ids = {t: p['id'] for t, p in _stored().items()}
    rows = [_row(n) for n in (4, 5, 1, 6, 2)]
    body = _import(app_client, rows, mode)
    assert (body['imported'], body['updated'], body['skipped']) == counts
    stored = _stored()
    assert set(stored) == {_text(n) for n in range(1, 7)}
    assert len(get_database().get_ad_patterns(active_only=False)) == 6
    assert all(stored[t]['id'] == i for t, i in ids.items())


@pytest.mark.parametrize('mode', ['merge', 'supplement'])
def test_scope_and_podcast_ids_do_not_cross_match(app_client, seeded, mode):
    _seed(seeded, [(_text(1), 'Acme Widgets', [], [])], scope='podcast', podcast_id='show-a')
    rows = [_row(1, scope='podcast', podcast_id='show-b'), _row(1), _row(1, scope='network', network_id='net')]
    body = _import(app_client, rows, mode)
    assert body['imported'] == 3 and body['updated'] == 0 and body['skipped'] == 0
    assert len(get_database().get_ad_patterns(active_only=False)) == 4


@pytest.mark.parametrize('mode,counts', [('merge', (1, 0, 1)), ('supplement', (1, 0, 1))])
def test_row_without_a_sponsor_matches_only_on_exact_text(app_client, seeded, mode, counts):
    db = seeded
    db.create_ad_pattern(scope='global', text_template=_text(1))
    rows = [{'scope': 'global', 'text_template': _text(1)}, {'scope': 'global', 'text_template': _text(2)}]
    body = _import(app_client, rows, mode)
    assert (body['imported'], body['updated'], body['skipped']) == counts
    assert set(_stored()) == {_text(1), _text(2)}


def _seed_with_variants(db):
    sid = get_or_create_known_sponsor(db, 'Acme Widgets')
    pid = db.create_ad_pattern(scope='global', text_template=_text(1), sponsor_id=sid,
                               intro_variants=['i'], outro_variants=['o'], category='sponsor')
    return pid


def _variants(pid):
    row = next(p for p in get_database().get_ad_patterns(active_only=False) if p['id'] == pid)
    return json.loads(row['intro_variants']), json.loads(row['outro_variants']), row.get('category')


def test_merge_with_empty_values_keeps_stored_variants_and_category(app_client, seeded):
    pid = _seed_with_variants(seeded)
    _import(app_client, [_row(1, intro_variants=[], outro_variants=[], category=None)], 'merge')
    assert _variants(pid) == (['i'], ['o'], 'sponsor')
    _import(app_client, [_row(1, intro_variants=[], outro_variants=[])], 'merge')
    assert _variants(pid) == (['i'], ['o'], 'sponsor')


def test_merge_with_non_empty_values_replaces_them(app_client, seeded):
    pid = _seed_with_variants(seeded)
    _import(app_client, [_row(1, intro_variants=['new intro'], outro_variants=['new outro'])], 'merge')
    assert _variants(pid)[:2] == (['new intro'], ['new outro'])


def test_merge_keeps_the_stored_text_bytes_on_a_whitespace_only_difference(app_client, seeded):
    pid = _seed_with_variants(seeded)
    stored = _text(1)
    row = _row(1, intro_variants=['x'])
    row['text_template'] = '  ' + stored.replace(' ', '  ') + '\n'
    _import(app_client, [row], 'merge')
    current = next(p for p in get_database().get_ad_patterns(active_only=False) if p['id'] == pid)
    assert current['text_template'] == stored


def _table():
    return [dict(r) for r in get_database().get_connection().execute('SELECT * FROM ad_patterns ORDER BY id')]


@pytest.mark.parametrize('blank', [[''], ['  '], ['', ' \t ']])
def test_merge_with_blank_variant_lists_keeps_stored_ones(app_client, seeded, blank):
    pid = _seed_with_variants(seeded)
    body = _import(app_client, [_row(1, intro_variants=blank, outro_variants=blank)], 'merge')
    assert _variants(pid) == (['i'], ['o'], 'sponsor')
    assert body['skipped'] == 1 and body['updated'] == 0


def test_merge_drops_blank_entries_from_a_non_empty_variant_list(app_client, seeded):
    pid = _seed_with_variants(seeded)
    body = _import(app_client, [_row(1, intro_variants=['a', ''], outro_variants=['  ', 'b'])], 'merge')
    assert _variants(pid)[:2] == (['a'], ['b'])
    assert body['updated'] == 1


@pytest.mark.parametrize('mode', ['merge', 'supplement', 'replace'])
def test_created_rows_never_store_blank_variants(app_client, seeded, mode):
    _import(app_client, [_row(1, intro_variants=['', '  '], outro_variants=['b', ' '])], mode)
    pid = next(iter(_stored().values()))['id']
    assert _variants(pid)[:2] == ([], ['b'])


def test_merge_with_a_different_valid_category_replaces_it(app_client, seeded):
    pid = _seed_with_variants(seeded)
    body = _import(app_client, [_row(1, category='cross_promo')], 'merge')
    assert _variants(pid) == (['i'], ['o'], 'cross_promo')
    assert body['updated'] == 1


def test_merge_with_values_equal_to_the_stored_ones_counts_as_skipped(app_client, seeded):
    pid = _seed_with_variants(seeded)
    before = _table()
    body = _import(app_client, [_row(1, intro_variants=['i'], outro_variants=['o'], category='sponsor')], 'merge')
    assert body['skipped'] == 1 and body['updated'] == 0
    assert _table() == before and _variants(pid) == (['i'], ['o'], 'sponsor')


def test_merge_of_a_full_export_onto_itself_changes_nothing(app_client, seeded):
    _seed_with_variants(seeded)
    _seed(seeded, ROWS[1:2], scope='network', network_id='example-network')
    _seed(seeded, ROWS[2:], scope='podcast', podcast_id='example-podcast')
    seeded.create_ad_pattern(scope='global', text_template=_text(2), intro_variants=['x'], category='self_promo')
    seeded.create_ad_pattern(scope='global', text_template=_text(3))
    before = _table()
    exported = app_client.get('/api/v1/patterns/export?include_disabled=true').get_json()['patterns']
    assert len(exported) == len(before) == 5
    body = _import(app_client, exported, 'merge')
    assert body['skipped'] == 5 and body['updated'] == 0 and body['imported'] == 0
    assert _table() == before


@pytest.mark.parametrize('spelling', ['acme widgets', 'ACME  WIDGETS', ' Acme Widgets '])
def test_merge_matches_a_sponsor_spelled_differently(app_client, seeded, spelling):
    pid = _seed_with_variants(seeded)
    body = _import(app_client, [_row(1, sponsor=spelling)], 'merge')
    assert (body['imported'], body['skipped']) == (0, 1)
    assert [p['id'] for p in seeded.get_ad_patterns(active_only=False)] == [pid]


def test_replace_keeps_the_pattern_when_the_sponsor_differs_only_in_case(app_client, seeded):
    pid = _seed_with_variants(seeded)
    seeded.create_audio_fingerprint(pid, b'fp', 5.0)
    body = _import(app_client, [_row(1, sponsor='acme widgets')], 'replace')
    assert (body['kept'], body['deleted'], body['imported']) == (1, 0, 0)
    assert [p['id'] for p in seeded.get_ad_patterns(active_only=False)] == [pid]
    assert seeded.get_connection().execute(
        'SELECT COUNT(*) FROM audio_fingerprints WHERE pattern_id = ?', (pid,)).fetchone()[0] == 1


def test_merge_never_edits_a_community_pattern(app_client, seeded):
    pid = _seed_with_variants(seeded)
    seeded.update_ad_pattern(pid, source='community')
    before = next(p for p in seeded.get_ad_patterns(active_only=False) if p['id'] == pid)
    body = _import(app_client, [_row(1, intro_variants=['a new intro'])], 'merge')
    row = next(p for p in seeded.get_ad_patterns(active_only=False) if p['id'] == pid)
    assert (body['updated'], body['skipped']) == (0, 1)
    assert row == before and row['protected_from_sync'] == 0
