"""A replace import keeps the fingerprints, corrections and ids of patterns the file brings back."""
import json

import pytest

from api import get_database
from sponsor_normalize import get_or_create_known_sponsor
from tests.integration.fingerprint_helpers import csrf

TEXTS = [f'Brought to you by Acme Widgets number {n}, visit acmewidgets.com/{n} for a free trial offer.'
         for n in range(1, 5)]


@pytest.fixture
def db(app_client):
    db = get_database()
    for p in db.get_ad_patterns(active_only=False):
        db.delete_ad_pattern(p['id'])
    conn = db.get_connection()
    conn.execute('DELETE FROM pattern_corrections')
    conn.commit()
    return db


def _seed(db, texts=TEXTS):
    sid = get_or_create_known_sponsor(db, 'Acme Widgets')
    ids = {}
    for i, text in enumerate(texts):
        pid = db.create_ad_pattern(scope='global', text_template=text, sponsor_id=sid,
                                   intro_variants=[f'intro {i}'], outro_variants=[f'outro {i}'],
                                   category='sponsor')
        db.create_audio_fingerprint(pid, b'fp-%d' % i, 5.0 + i)
        db.create_pattern_correction('confirm', pattern_id=pid, episode_id='a1b2c3d4e5f6',
                                     text_snippet=f'snippet {i}')
        ids[text] = pid
    return ids


def _export(app_client):
    return app_client.get('/api/v1/patterns/export?include_disabled=true').get_json()['patterns']


def _replace(app_client, rows, expect=200):
    resp = app_client.post('/api/v1/patterns/import', json={'patterns': rows, 'mode': 'replace'},
                           headers=csrf(app_client))
    assert resp.status_code == expect, resp.get_data(as_text=True)
    return resp.get_json()


def _fp_ids(db):
    return {r['pattern_id']: bytes(r['fingerprint']) for r in db.get_connection().execute(
        'SELECT pattern_id, fingerprint FROM audio_fingerprints').fetchall()}


def _correction_ids(db):
    return sorted(r['pattern_id'] for r in db.get_connection().execute(
        'SELECT pattern_id FROM pattern_corrections').fetchall())


def _ids(db):
    return {p['text_template']: p['id'] for p in db.get_ad_patterns(active_only=False)}


def test_replace_of_own_export_keeps_ids_fingerprints_and_corrections(app_client, db):
    ids = _seed(db)
    fps, corrections = _fp_ids(db), _correction_ids(db)
    body = _replace(app_client, _export(app_client))
    assert _fp_ids(db) == fps
    assert _correction_ids(db) == corrections
    assert _ids(db) == ids
    assert body['kept'] == 4 and body['imported'] == 0
    assert body['imported'] + body['updated'] + body['skipped'] == 4


def test_pattern_missing_from_the_file_is_deleted_with_its_fingerprint_and_keeps_its_corrections(app_client, db):
    ids = _seed(db)
    rows = [r for r in _export(app_client) if r['text_template'] != TEXTS[0]]
    body = _replace(app_client, rows)
    gone = ids[TEXTS[0]]
    assert TEXTS[0] not in _ids(db)
    assert gone not in _fp_ids(db)
    # The single-pattern delete route leaves corrections in place as history; so does replace.
    assert gone in _correction_ids(db)
    assert {_ids(db)[t] for t in TEXTS[1:]} == {ids[t] for t in TEXTS[1:]}
    assert body['kept'] == 3 and body['deleted'] == 1


def test_delete_route_and_replace_treat_corrections_the_same(app_client, db):
    ids = _seed(db)
    resp = app_client.delete(f'/api/v1/patterns/{ids[TEXTS[0]]}', headers=csrf(app_client))
    assert resp.status_code == 200
    assert ids[TEXTS[0]] in _correction_ids(db)


def test_new_row_in_the_file_is_imported_and_kept_ones_stay(app_client, db):
    ids = _seed(db, TEXTS[:2])
    rows = _export(app_client) + [{'scope': 'global', 'text_template': TEXTS[3], 'sponsor': 'Acme Widgets'}]
    body = _replace(app_client, rows)
    assert body['kept'] == 2 and body['imported'] == 1 and body['deleted'] == 0
    assert body['imported'] + body['updated'] + body['skipped'] == 3
    assert {_ids(db)[t] for t in TEXTS[:2]} == {ids[t] for t in TEXTS[:2]}


def test_empty_file_values_do_not_blank_a_kept_pattern(app_client, db):
    ids = _seed(db, TEXTS[:1])
    rows = [{'scope': 'global', 'text_template': TEXTS[0], 'sponsor': 'Acme Widgets',
             'intro_variants': [], 'outro_variants': []}]
    body = _replace(app_client, rows)
    p = next(p for p in db.get_ad_patterns(active_only=False) if p['id'] == ids[TEXTS[0]])
    assert json.loads(p['intro_variants']) == ['intro 0']
    assert json.loads(p['outro_variants']) == ['outro 0']
    assert p['category'] == 'sponsor'
    assert body['kept'] == 1 and body['skipped'] == 1 and body['updated'] == 0


def test_file_values_update_a_kept_pattern_like_merge(app_client, db):
    ids = _seed(db, TEXTS[:1])
    rows = [{'scope': 'global', 'text_template': TEXTS[0], 'sponsor': 'Acme Widgets',
             'intro_variants': ['new intro'], 'category': 'sponsor'}]
    body = _replace(app_client, rows)
    p = next(p for p in db.get_ad_patterns(active_only=False) if p['id'] == ids[TEXTS[0]])
    assert json.loads(p['intro_variants']) == ['new intro']
    assert body['updated'] == 1 and body['kept'] == 1


def test_a_refused_row_changes_nothing(app_client, db):
    ids = _seed(db)
    rows = _export(app_client) + [{'scope': 'global', 'text_template': '<b>bad</b>', 'sponsor': 'Acme Widgets'}]
    _replace(app_client, rows, expect=400)
    assert _ids(db) == ids
    assert len(_fp_ids(db)) == 4 and len(_correction_ids(db)) == 4


def test_a_failure_midway_rolls_everything_back(app_client, db, monkeypatch):
    ids = _seed(db)
    rows = [r for r in _export(app_client) if r['text_template'] != TEXTS[0]]
    rows.append({'scope': 'global', 'text_template': 'brand new pattern text for the failure case',
                 'sponsor': 'Acme Widgets'})

    def boom(*a, **k):
        raise RuntimeError('simulated failure')

    monkeypatch.setattr(type(db), '_create_ad_pattern_conn', boom)
    _replace(app_client, rows, expect=500)
    assert _ids(db) == ids
    assert len(_fp_ids(db)) == 4 and len(_correction_ids(db)) == 4


def test_two_file_rows_with_one_key_keep_the_pattern_once(app_client, db):
    ids = _seed(db, TEXTS[:1])
    row = {'scope': 'global', 'text_template': TEXTS[0], 'sponsor': 'Acme Widgets'}
    body = _replace(app_client, [row, dict(row)])
    assert body['kept'] == 1 and body['skipped'] == 2 and body['imported'] == 0
    assert _ids(db) == ids


def _fp_count(db):
    return db.get_connection().execute('SELECT COUNT(*) FROM audio_fingerprints').fetchone()[0]


def test_two_stored_patterns_with_one_key_keep_the_lowest_id(app_client, db):
    sid = get_or_create_known_sponsor(db, 'Acme Widgets')
    first = db.create_ad_pattern(scope='global', text_template=TEXTS[0], sponsor_id=sid)
    second = db.create_ad_pattern(scope='global', text_template=TEXTS[0], sponsor_id=sid)
    db.create_audio_fingerprint(first, b'one', 5.0)
    db.create_audio_fingerprint(second, b'two', 5.0)
    body = _replace(app_client, [{'scope': 'global', 'text_template': TEXTS[0], 'sponsor': 'Acme Widgets'}])
    assert _ids(db) == {TEXTS[0]: first}
    assert set(_fp_ids(db)) == {first}
    assert body['kept'] == 1 and body['deleted'] == 1
    assert body['kept'] + body['deleted'] == 2


def test_sponsor_capitalization_change_makes_a_new_pattern(app_client, db):
    ids = _seed(db, TEXTS[:1])
    rows = [{'scope': 'global', 'text_template': TEXTS[0], 'sponsor': 'ACME WIDGETS'}]
    body = _replace(app_client, rows)
    assert _ids(db)[TEXTS[0]] != ids[TEXTS[0]]
    assert _fp_count(db) == 0
    assert body['imported'] == 1 and body['kept'] == 0 and body['deleted'] == 1


@pytest.mark.parametrize('stored,file_rows', [
    (4, [0, 1, 2, 3]),
    (4, [0, 1, 'new', 'new2', 0]),
    (3, ['new']),
])
def test_counts_add_up_on_three_shapes(app_client, db, stored, file_rows):
    _seed(db, TEXTS[:stored])
    rows = [{'scope': 'global', 'sponsor': 'Acme Widgets',
             'text_template': TEXTS[r] if isinstance(r, int) else f'Fresh {r} text, brought to you by Acme Widgets today.'}
            for r in file_rows]
    body = _replace(app_client, rows)
    assert body['imported'] + body['updated'] + body['skipped'] == len(rows)
    assert body['kept'] + body['deleted'] == stored
