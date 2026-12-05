"""GET /community-patterns/snapshots and POST .../restore."""
import pytest

from api import get_database
from tests.community_apply import apply_catalog
from tests.integration.fingerprint_helpers import csrf


@pytest.fixture(autouse=True)
def _no_community_rows_left_behind(app_client):
    yield
    get_database().delete_all_community_patterns()


def _manifest(*cids, version=1):
    return {'manifest_version': version, 'patterns': [{'community_id': c, 'version': version, 'data': {
        'community_id': c, 'version': version, 'scope': 'global', 'sponsor': 'Acme',
        'text_template': f'{c} for Acme dot com slash show promo SHOW save ten percent today extra body',
        'intro_variants': [], 'outro_variants': []}} for c in cids]}


def test_list_then_restore(app_client, fp_feed):
    db = fp_feed
    db.delete_all_community_patterns()
    apply_catalog(db, _manifest('c-1', 'c-2', 'c-3', 'c-4'))
    apply_catalog(db, _manifest('c-1', 'c-2', version=2))
    listing = app_client.get('/api/v1/community-patterns/snapshots').get_json()['snapshots']
    assert set(listing[0]) == {'id', 'takenAt', 'patternCount', 'cursor', 'serverOrigin'}
    assert listing[0]['patternCount'] == 4
    r = app_client.post(f"/api/v1/community-patterns/snapshots/{listing[0]['id']}/restore", headers=csrf(app_client))
    assert r.status_code == 200
    assert r.get_json()['reinserted'] == 2
    assert len(db.get_patterns_by_source('community', active_only=False)) == 4


def test_restore_of_missing_snapshot_is_404(app_client):
    r = app_client.post('/api/v1/community-patterns/snapshots/999999/restore', headers=csrf(app_client))
    assert r.status_code == 404




def test_matching_switch_roundtrip_and_validation(app_client):
    url = '/api/v1/settings/community-sync'
    assert app_client.get(url).get_json()['communityPatternsMatchingEnabled'] is True
    r = app_client.put(url, json={'communityPatternsMatchingEnabled': False}, headers=csrf(app_client))
    assert r.status_code == 200 and r.get_json()['communityPatternsMatchingEnabled'] is False
    assert app_client.get(url).get_json()['communityPatternsMatchingEnabled'] is False
    bad = app_client.put(url, json={'communityPatternsMatchingEnabled': 'no'}, headers=csrf(app_client))
    assert bad.status_code == 400
    app_client.put(url, json={'communityPatternsMatchingEnabled': True}, headers=csrf(app_client))


def test_snapshots_keep_defaults_to_three_and_saves(app_client):
    url = '/api/v1/settings/community-sync'
    assert app_client.get(url).get_json()['communitySnapshotsKeep'] == 3
    r = app_client.put(url, json={'communitySnapshotsKeep': 2}, headers=csrf(app_client))
    assert r.status_code == 200 and r.get_json()['communitySnapshotsKeep'] == 2
    assert app_client.get(url).get_json()['communitySnapshotsKeep'] == 2
    app_client.put(url, json={'communitySnapshotsKeep': 3}, headers=csrf(app_client))


def test_snapshots_keep_rejects_out_of_range_and_non_integers(app_client):
    url = '/api/v1/settings/community-sync'
    for bad in (0, 4, 'x', 1.5, True):
        r = app_client.put(url, json={'communitySnapshotsKeep': bad}, headers=csrf(app_client))
        assert r.status_code == 400, bad
    assert app_client.get(url).get_json()['communitySnapshotsKeep'] == 3


def test_lowering_keep_from_three_to_one_leaves_the_newest_copy(app_client, fp_feed):
    db = fp_feed
    db.delete_all_community_patterns()
    for n in range(4):
        apply_catalog(db, _manifest('c-1', 'c-2', version=n + 1))
    before = app_client.get('/api/v1/community-patterns/snapshots').get_json()['snapshots']
    assert len(before) == 3
    r = app_client.put('/api/v1/settings/community-sync', json={'communitySnapshotsKeep': 1}, headers=csrf(app_client))
    assert r.status_code == 200
    after = app_client.get('/api/v1/community-patterns/snapshots').get_json()['snapshots']
    assert [x['id'] for x in after] == [before[0]['id']]
    app_client.put('/api/v1/settings/community-sync', json={'communitySnapshotsKeep': 3}, headers=csrf(app_client))


def test_combined_body_with_one_invalid_field_changes_nothing(app_client):
    url = '/api/v1/settings/community-sync'
    before = app_client.get(url).get_json()
    for bad in ({'cron': 'not a cron'}, {'categories': ['nope']}, {'communityPatternsMatchingEnabled': 'no'}):
        body = {'communitySnapshotsKeep': 1, 'communityPatternsMatchingEnabled': False, 'categories': ['sponsor'],
                'cron': '0 3 * * *', **bad}
        assert app_client.put(url, json=body, headers=csrf(app_client)).status_code == 400
        assert app_client.get(url).get_json() == before


def test_restore_from_another_server_is_409(app_client, fp_feed):
    import community_consent
    db = fp_feed
    db.delete_all_community_patterns()
    apply_catalog(db, _manifest('c-1', 'c-2'))
    apply_catalog(db, _manifest('c-1', version=2))
    snap_id = app_client.get('/api/v1/community-patterns/snapshots').get_json()['snapshots'][0]['id']
    try:
        community_consent.save_server_url(db, 'https://other-server.example.com')
        r = app_client.post(f'/api/v1/community-patterns/snapshots/{snap_id}/restore', headers=csrf(app_client))
        assert r.status_code == 409 and r.get_json()['code'] == 'snapshot_server_mismatch'
    finally:
        community_consent.save_server_url(db, None)
