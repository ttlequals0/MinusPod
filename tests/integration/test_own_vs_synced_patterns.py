"""Imported rows are the operator's own: merge suggestions and replace-mode import treat them like local ones."""
import pytest

from api import get_database
from tests.integration.fingerprint_helpers import csrf

TEXT = ('this episode is brought to you by acme widgets the easiest way to order widgets online '
        'visit acme widgets dot com slash show for ten percent off your first order today')


@pytest.fixture(autouse=True)
def _clean_patterns(app_client):
    db = get_database()
    for p in db.get_ad_patterns(active_only=False):
        db.delete_ad_pattern(p['id'])
    yield


def _add(db, source, text=TEXT, **kw):
    extra = {'community_id': f'c-{text[-6:]}'} if source == 'community' else {}
    return db.create_ad_pattern(scope='global', text_template=text, source=source, **extra, **kw)


def test_merge_suggestions_pair_local_with_imported_and_skip_community(app_client):
    db = get_database()
    existing = db.get_known_sponsor_by_name('Acme Widgets')
    sid = existing['id'] if existing else db.create_known_sponsor(name='Acme Widgets', aliases=[], category=None)
    local = _add(db, 'local', sponsor_id=sid)
    imported = _add(db, 'imported', text=TEXT + ' now', sponsor_id=sid)
    _add(db, 'community', text=TEXT + ' too', sponsor_id=sid)
    body = app_client.get('/api/v1/patterns/merge-suggestions').get_json()
    assert [sorted(s['pattern_ids']) for s in body['suggestions']] == [sorted([local, imported])]


def test_replace_import_updates_and_deletes_imported_rows_but_never_community(app_client):
    db = get_database()
    kept = _add(db, 'imported', intro_variants=[])
    dropped = _add(db, 'imported', text='an imported pattern the file does not list at all today')
    community = _add(db, 'community', text='a synced pattern that replace must leave alone entirely')
    resp = app_client.post(
        '/api/v1/patterns/import',
        json={'mode': 'replace', 'patterns': [{'scope': 'global', 'text_template': TEXT,
                                               'intro_variants': ['brought to you by acme widgets']}]},
        headers=csrf(app_client))
    assert resp.status_code == 200, resp.get_data(as_text=True)
    assert db.get_ad_pattern_by_id(dropped) is None
    assert db.get_ad_pattern_by_id(community) is not None
    row = db.get_ad_pattern_by_id(kept)
    assert row['source'] == 'imported' and 'brought to you by acme widgets' in row['intro_variants']
