"""Operator actions through the API make a sync-created sponsor local."""
import os
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..', 'src'))
os.environ.setdefault('MINUSPOD_DATA_DIR', tempfile.mkdtemp(prefix='synced-sponsor-api-test-'))

TEXT = 'Go to Acme dot com slash show for ten percent off your first order today.'


def _csrf(app_client):
    with app_client.session_transaction() as sess:
        sess['authenticated'] = True
    app_client.get('/api/v1/auth/status')
    cookie = app_client.get_cookie('minuspod_csrf')
    return {'X-CSRF-Token': cookie.value} if cookie else {}


def _synced(db, name):
    return db.create_known_sponsor(name=name, origin='sync')


def test_sponsor_put_makes_it_local_and_the_list_exposes_origin(app_client):
    from api import get_database
    db = get_database()
    hdr = _csrf(app_client)
    sid = _synced(db, 'Acme Sync Put')
    rows = app_client.get('/api/v1/sponsors', headers=hdr).get_json()['sponsors']
    assert next(r for r in rows if r['id'] == sid)['origin'] == 'sync'
    r = app_client.put(f'/api/v1/sponsors/{sid}', json={'category': 'retail'}, headers=hdr)
    assert r.status_code == 200
    assert db.get_known_sponsor_by_id(sid)['origin'] is None


def test_pattern_put_repointing_a_community_pattern_makes_the_sponsor_local(app_client):
    from api import get_database
    db = get_database()
    hdr = _csrf(app_client)
    sid = _synced(db, 'Acme Sync Repoint')
    pid = db.create_ad_pattern(scope='global', text_template=TEXT, source='community',
                               community_id='22222222-2222-2222-2222-222222222222')
    r = app_client.put(f'/api/v1/patterns/{pid}', json={'sponsor': 'Acme Sync Repoint'}, headers=hdr)
    assert r.status_code == 200, r.get_data(as_text=True)
    assert db.get_ad_pattern_by_id(pid)['sponsor_id'] == sid
    assert db.get_known_sponsor_by_id(sid)['origin'] is None


def test_text_only_pattern_edit_makes_the_current_sponsor_local(app_client):
    from api import get_database
    db = get_database()
    hdr = _csrf(app_client)
    sid = _synced(db, 'Acme Sync TextEdit')
    pid = db.create_ad_pattern(scope='global', text_template=TEXT, sponsor_id=sid)
    r = app_client.put(f'/api/v1/patterns/{pid}', json={'category': 'sponsor'}, headers=hdr)
    assert r.status_code == 200, r.get_data(as_text=True)
    assert db.get_known_sponsor_by_id(sid)['origin'] is None
