"""GET /stats/adsieve answers from local rows and reports the consent state."""
from tests.integration.fingerprint_helpers import SLUG, csrf


def _get(client):
    return client.get('/api/v1/stats/adsieve', headers=csrf(client))


def test_route_reports_consent_and_counts(app_client, fp_feed):
    db = fp_feed
    conn = db.get_connection()
    conn.execute('DELETE FROM pattern_cut_log')
    conn.commit()
    db.set_setting('community_consent', 'receive', is_default=False)
    pid = db.create_ad_pattern(scope='global', text_template='community read one ' * 6, source='community',
                               community_id='11111111-1111-4111-8111-111111111111')
    db.upsert_episode(SLUG, 'stats-ep')
    db.save_episode_details(SLUG, 'stats-ep', ad_markers=[
        {'start': 10, 'end': 40, 'detection_stage': 'fingerprint', 'pattern_id': pid, 'was_cut': True, 'sponsor': 'Acme'}])
    body = _get(app_client).get_json()
    assert (body['consent'], body['enabled'], body['contributing']) == ('receive', True, False)
    assert (body['adsCut'], body['secondsSaved'], body['patternsHeld']) == (1, 30.0, 1)
    assert body['since'] is not None
    db.set_setting('community_consent', 'neither', is_default=False)
    assert _get(app_client).get_json()['enabled'] is False
