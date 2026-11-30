"""Readiness preview keeps its three lists; the bundle and per-pattern submit routes are gone."""
import pytest

from tests.integration.fingerprint_helpers import csrf

TEXT = (
    'This episode is brought to you by Zorbix. Go to zorbix.com and use code SHOW '
    'to start your free trial today. Zorbix makes everything easier.'
)


@pytest.fixture
def ready_pattern(app_client):
    from api import get_database
    db = get_database()
    sponsor_id = db.create_known_sponsor('Zorbix', tags=['universal'])
    pid = db.create_ad_pattern(scope='global', text_template=TEXT, sponsor_id=sponsor_id,
                             source_language='en')
    db.update_ad_pattern(pid, confirmation_count=1)
    yield pid
    db.delete_ad_pattern(pid)
    db.hard_delete_known_sponsor(sponsor_id)


def _preview(client, ids):
    return client.post('/api/v1/patterns/preview-export', json={'ids': ids}, headers=csrf(client))


@pytest.mark.parametrize('path', ['/api/v1/patterns/submit-bundle', '/api/v1/patterns/1/submit-to-community'])
def test_removed_submit_routes_are_404(app_client, path):
    resp = app_client.post(path, json={'ids': [1]}, headers=csrf(app_client))
    assert resp.status_code == 404


def test_preview_lists_a_missing_pattern_as_rejected(app_client):
    body = _preview(app_client, [987654]).get_json()
    assert body['ready'] == [] and body['warnings'] == []
    assert body['rejected_count'] == 1 and body['warning_count'] == 0


def test_preview_carries_the_new_sponsor_warning_for_a_ready_pattern(app_client, ready_pattern):
    body = _preview(app_client, [ready_pattern]).get_json()
    assert body['ready'] == [ready_pattern] and body['ready_count'] == 1 and body['rejected'] == []
    assert body['warnings'] == [{'id': ready_pattern, 'sponsor': 'Zorbix', 'warnings': [
        {'code': 'new_sponsor', 'message': 'new sponsor, check the spelling'}]}]


def test_preview_warning_keeps_pattern_ready(app_client, ready_pattern, monkeypatch):
    import community_export
    warning = {'code': 'example_warning', 'message': 'Example message.'}
    monkeypatch.setattr(community_export, '_readiness_warnings', lambda pattern, payload: [warning])
    body = _preview(app_client, [ready_pattern]).get_json()
    assert body['ready'] == [ready_pattern] and body['warning_count'] == 1
    assert body['warnings'] == [{'id': ready_pattern, 'sponsor': 'Zorbix', 'warnings': [warning]}]


def test_preview_leaves_out_a_disabled_pattern_and_counts_it(app_client, ready_pattern):
    from api import get_database
    get_database().update_ad_pattern(ready_pattern, is_active=0)
    body = _preview(app_client, [ready_pattern]).get_json()
    assert body['ready'] == [] and body['rejected'] == []
    assert body['omitted_count'] == 1
    assert body['omitted_reasons'] == {'disabled': 1, 'unused': 0}
    assert body['ready_count'] == 0 and body['rejected_count'] == 0


def test_preview_leaves_out_an_unused_pattern(app_client, ready_pattern):
    from api import get_database
    conn = get_database().get_connection()
    conn.execute("UPDATE ad_patterns SET created_at = '2020-01-01T00:00:00Z' WHERE id = ?", (ready_pattern,))
    conn.commit()
    body = _preview(app_client, [ready_pattern]).get_json()
    assert body['ready'] == [] and body['omitted_reasons'] == {'disabled': 0, 'unused': 1}


def test_preview_reports_no_omissions_for_a_ready_pattern(app_client, ready_pattern):
    body = _preview(app_client, [ready_pattern]).get_json()
    assert body['omitted_count'] == 0 and body['omitted_reasons'] == {'disabled': 0, 'unused': 0}


def test_preview_has_no_warnings_for_a_ready_seed_sponsor_pattern(app_client):
    from api import get_database
    db = get_database()
    sponsor_id = db.get_known_sponsor_by_name('Squarespace')['id']
    text = ('Squarespace builds your site. Go to squarespace.com slash show to start your free trial. '
            'Squarespace gives you every tool you need.')
    pid = db.create_ad_pattern(scope='global', text_template=text, sponsor_id=sponsor_id, source_language='en')
    try:
        body = _preview(app_client, [pid]).get_json()
        assert body['ready'] == [pid] and body['rejected'] == []
        assert body['warnings'] == [] and body['warning_count'] == 0
    finally:
        db.delete_ad_pattern(pid)


def test_preview_counts_a_repeated_id_once(app_client, ready_pattern):
    body = _preview(app_client, [ready_pattern, ready_pattern]).get_json()
    assert body['ready'] == [ready_pattern] and body['ready_count'] == 1 and body['warning_count'] == 1
