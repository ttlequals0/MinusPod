"""GET episode serves each marker's audioReview as stored: used, failed, or absent."""
import os
import sys
import tempfile

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..', 'src'))
os.environ.setdefault('MINUSPOD_DATA_DIR', tempfile.mkdtemp(prefix='audio-review-flag-test-'))

from api import get_database
from tests.integration.openapi_conformance import assert_response_conforms

SLUG = 'audio-review-flag-feed'
EPISODE = 'abc123def457'


@pytest.fixture
def seeded(app_client):
    db = get_database()
    db.create_podcast(SLUG, 'https://example.com/ar.xml', title='Audio Review Feed')
    markers = [
        {'start': 10.0, 'end': 40.0, 'category': 'sponsor', 'was_cut': True,
         'audioReview': {'state': 'used', 'reason': '1 clip, 90 s'}},
        {'start': 100.0, 'end': 130.0, 'category': 'sponsor', 'was_cut': True,
         'audioReview': {'state': 'failed', 'reason': 'rejected_at_runtime'}},
        {'start': 200.0, 'end': 230.0, 'category': 'sponsor', 'was_cut': True},
    ]
    db.upsert_episode(SLUG, EPISODE, original_url='https://example.com/ar.mp3',
                      title='Episode', status='processed', original_duration=3600.0)
    db.save_episode_details(SLUG, EPISODE, ad_markers=markers)
    yield
    db.delete_podcast(SLUG)


def test_audio_review_is_served_on_the_marker(app_client, seeded):
    with app_client.session_transaction() as sess:
        sess['authenticated'] = True
    resp = app_client.get(f'/api/v1/feeds/{SLUG}/episodes/{EPISODE}')
    assert resp.status_code == 200
    body = resp.get_json()
    markers = {m['start']: m for m in body['adMarkers']}
    assert markers[10.0]['audioReview'] == {'state': 'used', 'reason': '1 clip, 90 s'}
    assert markers[100.0]['audioReview'] == {'state': 'failed', 'reason': 'rejected_at_runtime'}
    assert 'audioReview' not in markers[200.0]
    assert_response_conforms('get', '/feeds/{slug}/episodes/{episode_id}', resp)
