"""Sponsor-name cleanup suggestions over HTTP: list, approve, reject and undo."""
import os
import sys
import tempfile

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..', 'src'))
os.environ.setdefault('MINUSPOD_DATA_DIR', tempfile.mkdtemp(prefix='sponsor-cleanup-api-test-'))

import api  # noqa: E402
import sponsor_cleanup  # noqa: E402
from api.pattern_cleanup import KNOWN_KINDS  # noqa: E402

BASE = '/api/v1/patterns/cleanup/sponsor-suggestions'
TEXT = 'This episode is brought to you by {name}. Visit {name} dot com slash show for twenty percent off today.'


@pytest.fixture
def db(app_client):
    database = api.get_database()
    yield database
    for row in database.get_known_sponsors(active_only=False):
        if row['name'].startswith('Apitest'):
            database.get_connection().execute('DELETE FROM ad_patterns WHERE sponsor_id = ?', (row['id'],))
            database.get_connection().commit()
            database.hard_delete_known_sponsor(row['id'])


def _sponsor(db, name):
    sid = db.create_known_sponsor(name=name)
    db.create_ad_pattern(scope='global', text_template=TEXT.format(name=name), sponsor_id=sid,
                         created_by='auto', source='local')
    return sid


def _propose(db, sid, **raw):
    row = sponsor_cleanup.get_sponsor(db, sid)
    verdict = sponsor_cleanup.validate_review(db, row, {'confidence': 0.9, 'reasons': ['r'], **raw})
    return sponsor_cleanup.store_proposal(db, None, row, verdict)


def test_list_shape_filters_and_paging(app_client, db):
    a, b = _sponsor(db, 'Apitest Akme'), _sponsor(db, 'Apitest Globex')
    first = _propose(db, a, action='rename', name='Apitest Acme')
    second = _propose(db, b, action='not_sponsor')
    body = app_client.get(f'{BASE}?status=pending').get_json()
    assert [s['id'] for s in body['suggestions']] == [second, first]
    item = body['suggestions'][1]
    assert item['kind'] == 'sponsor_rename' and item['sponsorId'] == a
    assert item['payload'] == {'name': 'Apitest Acme'}
    assert item['sponsor'] == {'id': a, 'name': 'Apitest Akme', 'isActive': True, 'patternCount': 1}
    assert item['before']['sponsor']['name'] == 'Apitest Akme' and item['before']['sponsor']['isActive'] is True
    only = app_client.get(f'{BASE}?kind=sponsor_not_sponsor').get_json()['suggestions']
    assert [s['id'] for s in only] == [second]
    paged = app_client.get(f'{BASE}?before_id={second}').get_json()['suggestions']
    assert [s['id'] for s in paged] == [first]


@pytest.mark.parametrize('query', ['status=bogus', 'kind=trim', 'kind=sponsor_unknown'])
def test_list_rejects_unknown_filters(app_client, query):
    assert app_client.get(f'{BASE}?{query}').status_code == 400


def test_pattern_suggestion_list_never_carries_sponsor_kinds(app_client, db):
    _propose(db, _sponsor(db, 'Apitest Akme'), action='not_sponsor')
    # The app database is shared across test files, so other pattern suggestions may exist.
    kinds = {s['kind'] for s in app_client.get('/api/v1/patterns/cleanup/suggestions?limit=200').get_json()['suggestions']}
    assert kinds <= set(KNOWN_KINDS)
    assert app_client.get('/api/v1/patterns/cleanup/suggestions?kind=sponsor_rename').status_code == 400


def test_status_reports_sponsor_pending_apart_from_patterns(app_client, db):
    before = app_client.get('/api/v1/patterns/cleanup').get_json()
    _propose(db, _sponsor(db, 'Apitest Akme'), action='not_sponsor')
    body = app_client.get('/api/v1/patterns/cleanup').get_json()
    assert body['pending'] == before['pending']
    assert body['sponsorPending']['total'] == before['sponsorPending']['total'] + 1
    assert body['sponsorPending']['byKind']['sponsor_not_sponsor'] >= 1


def test_approve_then_undo_then_states(app_client, db):
    sid = _sponsor(db, 'Apitest Akme')
    suggestion = _propose(db, sid, action='rename', name='Apitest Acme')
    approved = app_client.post(f'{BASE}/{suggestion}/approve')
    assert approved.status_code == 200 and approved.get_json()['status'] == 'approved'
    assert db.get_known_sponsor_by_id(sid)['name'] == 'Apitest Acme'
    assert app_client.post(f'{BASE}/{suggestion}/approve').status_code == 409
    undone = app_client.post(f'{BASE}/{suggestion}/undo')
    assert undone.status_code == 200 and undone.get_json()['status'] == 'undone'
    assert db.get_known_sponsor_by_id(sid)['name'] == 'Apitest Akme'
    assert app_client.post(f'{BASE}/{suggestion}/undo').get_json()['error'] == 'invalid_transition'


def test_reject_and_missing(app_client, db):
    suggestion = _propose(db, _sponsor(db, 'Apitest Akme'), action='not_sponsor')
    assert app_client.post(f'{BASE}/{suggestion}/reject').get_json()['status'] == 'rejected'
    assert app_client.post(f'{BASE}/999999/approve').status_code == 404
    assert app_client.post(f'{BASE}/999999/undo').status_code == 404


def test_stale_approval_is_409_and_leaves_the_pending_list(app_client, db):
    sid = _sponsor(db, 'Apitest Akme')
    suggestion = _propose(db, sid, action='rename', name='Apitest Acme')
    db.create_known_sponsor('Apitest Acme')
    response = app_client.post(f'{BASE}/{suggestion}/approve')
    assert response.status_code == 409 and response.get_json()['error'] == 'stale_suggestion'
    assert suggestion not in [s['id'] for s in app_client.get(f'{BASE}?status=pending').get_json()['suggestions']]


def test_undo_of_a_rename_whose_old_name_was_taken_is_a_409_with_the_reason(app_client, db):
    sid = _sponsor(db, 'Apitest Akme')
    suggestion = _propose(db, sid, action='rename', name='Apitest Acme')
    assert app_client.post(f'{BASE}/{suggestion}/approve').status_code == 200
    db.create_known_sponsor(name='Apitest Akme')
    resp = app_client.post(f'{BASE}/{suggestion}/undo')
    assert resp.status_code == 409
    body = resp.get_json()
    assert body['error'] == 'invalid_transition' and 'Apitest Akme' in body['details']
