"""Explicit reprocess routes override pass-through for the picked episodes (#1215)."""
import os
import sys
import tempfile
from unittest.mock import patch

import pytest

pytest.importorskip("ctranslate2", reason="Integration tests require Docker environment")

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..', 'src'))
os.environ.setdefault('MINUSPOD_DATA_DIR', tempfile.mkdtemp(prefix='pt-override-api-'))

from config import PROCESSING_MODE_PASSTHROUGH, PROCESSING_MODE_STANDARD, resolve_processing_mode  # noqa: E402

SLUG = 'pt-override-feed'
EPISODES = ['aa11bb22cc01', 'aa11bb22cc02']


@pytest.fixture(autouse=True)
def _stubs(monkeypatch, no_served_rebuild):
    monkeypatch.delenv('ADMIN_PASSWORD', raising=False)
    with patch('main_app.processing.start_background_processing', return_value=(False, 'busy')):
        yield


@pytest.fixture
def feed(app_client):
    from api import get_database, get_status_service
    db = get_database()
    db.create_podcast(SLUG, 'https://example.com/feed.xml', 'PT Override')
    db.update_podcast(SLUG, passthrough_enabled=1)
    for episode_id in EPISODES:
        db.upsert_episode(SLUG, episode_id, original_url='https://example.com/e.mp3',
                          title=episode_id, status='processed')
    yield db
    db.delete_podcast(SLUG)
    get_status_service().remove_feed_from_queue(SLUG)


def _mode(db, episode_id):
    return resolve_processing_mode(db.get_podcast_row(SLUG), db.get_episode(SLUG, episode_id))


def _flag(db, episode_id):
    db.get_connection().execute(
        "UPDATE episodes SET passthrough_enabled = 1 WHERE episode_id = ?", (episode_id,))
    db.get_connection().commit()


def test_automatic_state_stays_passthrough(feed):
    assert _mode(feed, EPISODES[0]) == PROCESSING_MODE_PASSTHROUGH


@pytest.mark.parametrize('mode', ('reprocess', 'full'))
def test_single_reprocess_forces_processing(app_client, feed, mode):
    _flag(feed, EPISODES[0])
    r = app_client.post(f'/api/v1/episodes/{SLUG}/{EPISODES[0]}/reprocess', json={'mode': mode})
    assert r.status_code == 202
    episode = feed.get_episode(SLUG, EPISODES[0])
    assert episode['passthrough_enabled'] == 0
    assert episode['reprocess_source'] is None
    assert _mode(feed, EPISODES[0]) == PROCESSING_MODE_STANDARD
    assert _mode(feed, EPISODES[1]) == PROCESSING_MODE_PASSTHROUGH


def test_legacy_single_reprocess_overrides(app_client, feed):
    r = app_client.post(f'/api/v1/feeds/{SLUG}/episodes/{EPISODES[0]}/reprocess')
    assert r.status_code == 202
    assert _mode(feed, EPISODES[0]) == PROCESSING_MODE_STANDARD


def test_llm_overrides_when_a_whisper_transcript_is_saved(app_client, feed):
    feed.save_processing_assets(SLUG, EPISODES[0], {'transcript_text': 'hello world'})
    r = app_client.post(f'/api/v1/episodes/{SLUG}/{EPISODES[0]}/reprocess', json={'mode': 'llm'})
    assert r.status_code == 202
    assert _mode(feed, EPISODES[0]) == PROCESSING_MODE_STANDARD


def test_llm_refuses_a_publisher_transcript_and_points_to_full(app_client, feed):
    feed.save_processing_assets(SLUG, EPISODES[0], {
        'transcript_text': 'hello', 'transcript_source': 'upstream'})
    r = app_client.post(f'/api/v1/episodes/{SLUG}/{EPISODES[0]}/reprocess', json={'mode': 'llm'})
    assert r.status_code == 400
    assert 'full' in r.get_json()['error']
    assert _mode(feed, EPISODES[0]) == PROCESSING_MODE_PASSTHROUGH


def test_llm_refuses_when_nothing_is_saved(app_client, feed):
    r = app_client.post(f'/api/v1/episodes/{SLUG}/{EPISODES[0]}/reprocess', json={'mode': 'llm'})
    assert r.status_code == 400
    assert 'full' in r.get_json()['error']


@pytest.mark.parametrize('action', ('reprocess', 'reprocess_full'))
def test_multi_select_overrides_only_the_picked_episodes(app_client, feed, action):
    _flag(feed, EPISODES[0])
    r = app_client.post(f'/api/v1/feeds/{SLUG}/episodes/bulk',
                        json={'episodeIds': [EPISODES[0]], 'action': action})
    assert r.status_code == 200 and r.get_json()['queued'] == 1
    assert feed.get_episode(SLUG, EPISODES[0])['passthrough_enabled'] == 0
    assert _mode(feed, EPISODES[0]) == PROCESSING_MODE_STANDARD
    assert _mode(feed, EPISODES[1]) == PROCESSING_MODE_PASSTHROUGH


def test_multi_select_llm_skips_publisher_transcripts(app_client, feed):
    feed.save_processing_assets(SLUG, EPISODES[0], {
        'transcript_text': 'hello', 'transcript_source': 'upstream'})
    r = app_client.post(f'/api/v1/feeds/{SLUG}/episodes/bulk',
                        json={'episodeIds': [EPISODES[0]], 'action': 'reprocess_llm'})
    assert r.get_json()['skipped'] == 1
    assert _mode(feed, EPISODES[0]) == PROCESSING_MODE_PASSTHROUGH


@pytest.mark.parametrize('mode', ('reprocess', 'full'))
def test_reprocess_all_overrides_every_episode(app_client, feed, mode):
    _flag(feed, EPISODES[1])
    r = app_client.post(f'/api/v1/feeds/{SLUG}/reprocess-all', json={'mode': mode})
    assert r.status_code == 200 and r.get_json()['queued'] == 2
    for episode_id in EPISODES:
        assert feed.get_episode(SLUG, episode_id)['passthrough_enabled'] == 0
        assert _mode(feed, episode_id) == PROCESSING_MODE_STANDARD


def test_flagging_the_episode_again_passes_through_again(app_client, feed):
    app_client.post(f'/api/v1/episodes/{SLUG}/{EPISODES[0]}/reprocess', json={'mode': 'reprocess'})
    assert _mode(feed, EPISODES[0]) == PROCESSING_MODE_STANDARD
    r = app_client.post(f'/api/v1/feeds/{SLUG}/episodes/passthrough',
                        json={'episodeIds': [EPISODES[0]], 'enabled': True})
    assert r.status_code == 200
    assert _mode(feed, EPISODES[0]) == PROCESSING_MODE_PASSTHROUGH


def _flag_value(db, episode_id):
    return db.get_episode(SLUG, episode_id)['passthrough_enabled']


def test_unflagging_writes_null_not_zero(app_client, feed):
    _flag(feed, EPISODES[0])
    r = app_client.post(f'/api/v1/feeds/{SLUG}/episodes/passthrough',
                        json={'episodeIds': [EPISODES[0]], 'enabled': False})
    assert r.status_code == 200
    assert _flag_value(feed, EPISODES[0]) is None
    assert _mode(feed, EPISODES[0]) == PROCESSING_MODE_PASSTHROUGH


def test_reflagging_after_a_reprocess_writes_one(app_client, feed):
    app_client.post(f'/api/v1/episodes/{SLUG}/{EPISODES[0]}/reprocess', json={'mode': 'reprocess'})
    assert _flag_value(feed, EPISODES[0]) == 0
    app_client.post(f'/api/v1/feeds/{SLUG}/episodes/passthrough',
                    json={'episodeIds': [EPISODES[0]], 'enabled': True})
    assert _flag_value(feed, EPISODES[0]) == 1


def test_the_zero_survives_follow_on_runs_and_finalize(app_client, feed):
    from database.episodes import EPISODE_FRESH_START
    app_client.post(f'/api/v1/episodes/{SLUG}/{EPISODES[0]}/reprocess', json={'mode': 'reprocess'})
    feed.upsert_episode(SLUG, EPISODES[0], reprocess_mode='llm', reprocess_source='degraded')
    assert _mode(feed, EPISODES[0]) == PROCESSING_MODE_STANDARD
    feed.upsert_episode(SLUG, EPISODES[0], status='processed', reprocess_mode=None,
                        reprocess_requested_at=None, **EPISODE_FRESH_START)
    assert _flag_value(feed, EPISODES[0]) == 0
    assert _mode(feed, EPISODES[0]) == PROCESSING_MODE_STANDARD


def test_api_reports_only_a_forced_passthrough(app_client, feed):
    _flag(feed, EPISODES[0])
    app_client.post(f'/api/v1/episodes/{SLUG}/{EPISODES[1]}/reprocess', json={'mode': 'reprocess'})
    flags = {e['episodeId']: e['passthroughEnabled']
             for e in app_client.get(f'/api/v1/feeds/{SLUG}/episodes?limit=10').get_json()['episodes']}
    assert flags == {EPISODES[0]: True, EPISODES[1]: False}
