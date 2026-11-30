"""Bulk reprocess and re-cut are fresh starts: a leftover offline-deferral stamp is cleared."""
from unittest.mock import patch

from tests.app_bootstrap import bootstrap

bootstrap('fresh_start_deferral_test_')

from api.episodes.runs import _queue_recut  # noqa: E402
from tests.integration.fingerprint_helpers import csrf  # noqa: E402

SLUG = 'example-podcast'
EPISODE_ID = 'a1b2c3d4e5f6'


def _seed(db, **fields):
    db.create_podcast(SLUG, 'https://example.com/feed.xml', 'Example')
    db.upsert_episode(SLUG, EPISODE_ID, title='One', status='processed',
                      original_url='https://example.com/ep.mp3', **fields)
    db.upsert_episode(SLUG, EPISODE_ID, retry_count=2, error_message='old failure',
                      deferred_at='2026-01-01T00:00:00Z', deferred_service='whisper',
                      rate_limited_since='2026-01-01T00:00:00Z')


def _assert_fresh(episode):
    assert episode['retry_count'] == 0
    assert episode['error_message'] is None
    assert episode['deferred_at'] is None
    assert episode['deferred_service'] is None
    assert episode['rate_limited_since'] is None


def test_bulk_reprocess_clears_the_deferral_stamp(app_client, temp_db):
    _seed(temp_db)
    resp = app_client.post(f'/api/v1/feeds/{SLUG}/reprocess-all', headers=csrf(app_client),
                           json={'mode': 'reprocess'})
    assert resp.status_code == 200, resp.get_data(as_text=True)
    _assert_fresh(temp_db.get_episode(SLUG, EPISODE_ID))


def test_recut_clears_the_deferral_stamp(temp_db):
    _seed(temp_db)
    episode = temp_db.get_episode(SLUG, EPISODE_ID)
    podcast = temp_db.get_podcast_row(SLUG)
    with patch('main_app.processing.start_background_processing', return_value=(True, None)):
        _queue_recut(temp_db, SLUG, EPISODE_ID, episode, podcast, bulk=False)
    _assert_fresh(temp_db.get_episode(SLUG, EPISODE_ID))
