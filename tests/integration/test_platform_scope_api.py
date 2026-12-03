"""Platform scope through the pattern API: update, list filter, import, export, stats."""
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..', 'src'))
os.environ.setdefault('MINUSPOD_DATA_DIR', tempfile.mkdtemp(prefix='platform-scope-api-test-'))

URL = '/api/v1/patterns'


def _csrf(app_client):
    with app_client.session_transaction() as sess:
        sess['authenticated'] = True
    app_client.get('/api/v1/auth/status')
    cookie = app_client.get_cookie('minuspod_csrf')
    return {'X-CSRF-Token': cookie.value} if cookie else {}


def _pattern(db, **kw):
    return db.create_ad_pattern(scope=kw.pop('scope', 'global'), text_template='Acme platform scope read',
                                **kw)


def _put(app_client, pid, body):
    return app_client.put(f'{URL}/{pid}', json=body, headers=_csrf(app_client))


def test_update_to_platform_with_known_platform(app_client):
    from api import get_database
    db = get_database()
    pid = _pattern(db)
    r = _put(app_client, pid, {'scope': 'platform', 'daiPlatform': 'megaphone'})
    assert r.status_code == 200, r.get_data(as_text=True)
    row = db.get_ad_pattern_by_id(pid)
    assert (row['scope'], row['dai_platform']) == ('platform', 'megaphone')


def test_update_to_platform_uses_stored_platform_when_none_sent(app_client):
    from api import get_database
    db = get_database()
    pid = _pattern(db, dai_platform='acast')
    assert _put(app_client, pid, {'scope': 'platform'}).status_code == 200
    assert db.get_ad_pattern_by_id(pid)['scope'] == 'platform'


def test_update_to_platform_refused_without_a_known_platform(app_client):
    from api import get_database
    db = get_database()
    for stored, body in ((None, {}), ('', {}), ('nope', {}), (None, {'daiPlatform': 'nope'}),
                         (None, {'daiPlatform': ''}), (None, {'daiPlatform': 5})):
        pid = _pattern(db, dai_platform=stored)
        r = _put(app_client, pid, {'scope': 'platform', **body})
        assert r.status_code == 400, (stored, body, r.get_data(as_text=True))
        assert db.get_ad_pattern_by_id(pid)['scope'] == 'global'


def test_retired_platform_is_still_accepted(app_client):
    from api import get_database
    db = get_database()
    db.get_connection().execute("UPDATE ad_scope_platforms SET retired = 1 WHERE id = 'omny'")
    db.get_connection().commit()
    pid = _pattern(db)
    assert _put(app_client, pid, {'scope': 'platform', 'daiPlatform': 'omny'}).status_code == 200


def test_dai_platform_needs_platform_scope_and_invalid_scope_is_400(app_client):
    from api import get_database
    db = get_database()
    pid = _pattern(db)
    assert _put(app_client, pid, {'daiPlatform': 'megaphone'}).status_code == 400
    assert _put(app_client, pid, {'scope': 'bogus'}).status_code == 400
    assert db.get_ad_pattern_by_id(pid)['scope'] == 'global'


def test_leaving_platform_scope_keeps_dai_platform(app_client):
    from api import get_database
    db = get_database()
    pid = _pattern(db)
    _put(app_client, pid, {'scope': 'platform', 'daiPlatform': 'spotify'})
    assert _put(app_client, pid, {'scope': 'global'}).status_code == 200
    row = db.get_ad_pattern_by_id(pid)
    assert (row['scope'], row['dai_platform']) == ('global', 'spotify')


def test_list_filter_and_stats(app_client):
    from api import get_database
    db = get_database()
    pid = _pattern(db, scope='platform', dai_platform='triton')
    ids = [p['id'] for p in app_client.get(f'{URL}?scope=platform').get_json()['patterns']]
    assert pid in ids
    assert all(p['scope'] == 'platform' for p in app_client.get(f'{URL}?scope=platform').get_json()['patterns'])
    assert app_client.get(f'{URL}/stats').get_json()['by_scope']['platform'] >= 1


def test_import_platform_rows(app_client):
    from api import get_database
    hdr = _csrf(app_client)
    row = {'scope': 'platform', 'text_template': 'Imported platform read one', 'dai_platform': 'art19'}
    r = app_client.post(f'{URL}/import', json={'patterns': [row], 'mode': 'merge'}, headers=hdr)
    assert r.status_code == 200, r.get_data(as_text=True)
    stored = [p for p in get_database().get_ad_patterns(scope='platform', active_only=False)
              if p['text_template'] == row['text_template']]
    assert [p['dai_platform'] for p in stored] == ['art19']
    for bad in ({'scope': 'platform', 'text_template': 'x'},
                {'scope': 'platform', 'text_template': 'x', 'dai_platform': 'nope'}):
        r = app_client.post(f'{URL}/import', json={'patterns': [bad]}, headers=hdr)
        assert r.status_code == 400, r.get_data(as_text=True)


def test_import_same_text_on_two_platforms_is_two_patterns(app_client):
    from api import get_database
    hdr = _csrf(app_client)
    rows = [{'scope': 'platform', 'text_template': 'Twin platform read', 'dai_platform': p}
            for p in ('omny', 'podbean')]
    r = app_client.post(f'{URL}/import', json={'patterns': rows, 'mode': 'merge'}, headers=hdr)
    assert r.get_json()['imported'] == 2
    assert {p['dai_platform'] for p in get_database().get_ad_patterns(scope='platform', active_only=False)
            if p['text_template'] == 'Twin platform read'} == {'omny', 'podbean'}


def test_export_carries_the_platform(app_client):
    from api import get_database
    pid = _pattern(get_database(), scope='platform', dai_platform='simplecast')
    body = app_client.get(f'{URL}/export?ids={pid}').get_json()
    assert json.dumps(body['patterns'][0]['dai_platform']) == '"simplecast"'
    assert body['patterns'][0]['scope'] == 'platform'


_AD_COPY = ("this episode is brought to you by acme mattress the best mattress for deep sleep "
            "visit acme dot com slash podcast for twenty percent off your first order")
_SEGMENTS = [{'start': 0.0, 'end': 60.0, 'text': 'the hosts talk about the news of the week and answer '
              'listener questions about many different unrelated topics ' + _AD_COPY}]


def test_changing_the_platform_refreshes_a_live_matcher(app_client):
    from api import get_database
    from text_pattern_matcher import TextPatternMatcher
    db = get_database()
    hdr = _csrf(app_client)
    for start, body in (('platform', {'daiPlatform': 'acast'}),
                        ('global', {'scope': 'platform', 'daiPlatform': 'acast'})):
        pid = db.create_ad_pattern(scope=start, text_template=_AD_COPY + ' ' + start,
                                   dai_platform='megaphone', duration=30.0)
        matcher = TextPatternMatcher(db=db)
        before = {m.pattern_id for m in matcher.find_matches(_SEGMENTS, dai_platform='megaphone')}
        assert pid in before
        r = app_client.put(f'{URL}/{pid}', json=body, headers=hdr)
        assert r.status_code == 200, r.get_data(as_text=True)
        assert pid not in {m.pattern_id for m in matcher.find_matches(_SEGMENTS, dai_platform='megaphone')}
        assert pid in {m.pattern_id for m in matcher.find_matches(_SEGMENTS, dai_platform='acast')}
        db.delete_ad_pattern(pid)


def _without_gate(db, monkeypatch):
    from database import ad_scope
    monkeypatch.setattr(ad_scope, '_platform_scope_ready', set())
    conn = db.get_connection()
    conn.execute("DELETE FROM schema_migrations WHERE name = 'ad_patterns_platform_scope_v1'")
    conn.commit()


def test_platform_scope_is_409_while_the_upgrade_has_not_completed(app_client, monkeypatch):
    from api import get_database
    db = get_database()
    hdr = _csrf(app_client)
    pid = _pattern(db)
    _without_gate(db, monkeypatch)
    r = _put(app_client, pid, {'scope': 'platform', 'daiPlatform': 'megaphone'})
    assert r.status_code == 409
    assert r.get_json()['code'] == 'patterns_upgrade_incomplete'
    assert 'startup log' in r.get_json()['error']
    row = {'scope': 'platform', 'text_template': 'blocked row', 'dai_platform': 'art19'}
    r = app_client.post(f'{URL}/import', json={'patterns': [row]}, headers=hdr)
    assert r.status_code == 409
    assert _put(app_client, pid, {'scope': 'podcast'}).status_code == 200
    db.get_connection().execute("INSERT INTO schema_migrations (name) VALUES ('ad_patterns_platform_scope_v1')")
    db.get_connection().commit()
    assert _put(app_client, pid, {'scope': 'platform', 'daiPlatform': 'megaphone'}).status_code == 200
