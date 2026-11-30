"""Readiness preview keeps its three lists and the bundle download route is gone."""
from tests.integration.fingerprint_helpers import csrf


def test_bundle_download_route_is_gone(app_client):
    resp = app_client.post('/api/v1/patterns/submit-bundle', json={'ids': [1]}, headers=csrf(app_client))
    assert resp.status_code in (404, 405)


def test_preview_returns_ready_warnings_and_rejected(app_client):
    resp = app_client.post('/api/v1/patterns/preview-export', json={'ids': [987654]}, headers=csrf(app_client))
    assert resp.status_code == 200
    body = resp.get_json()
    assert body['warnings'] == [] and body['warning_count'] == 0
    assert body['rejected_count'] == 1 and body['ready'] == []
