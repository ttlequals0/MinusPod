"""audioRemoved: a processed episode whose audio was purged reads Discovered plus a chip."""
import os
import sys
import tempfile

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..', 'src'))
os.environ.setdefault('MINUSPOD_DATA_DIR', tempfile.mkdtemp(prefix='audio-removed-test-'))

SLUG = 'audio-removed-feed'


class _Storage:
    def cleanup_episode_files(self, slug, episode_id):
        return 0


def _authed(client):
    with client.session_transaction() as sess:
        sess['authenticated'] = True


@pytest.fixture
def feed(app_client):
    from api import get_database
    db = get_database()
    db.create_podcast(SLUG, 'https://example.com/feed.xml', 'The Daily Tech Show')
    podcast = db.get_podcast_by_slug(SLUG)

    def seed(ep_id, status, processed_before):
        db.upsert_episode(SLUG, ep_id, original_url=f'https://example.com/{ep_id}.mp3',
                          title=ep_id, status=status, processed_file=f'{ep_id}.mp3')
        if processed_before:
            db.record_processing_history(
                podcast_id=podcast['id'], podcast_slug=SLUG, podcast_title='The Daily Tech Show',
                episode_id=ep_id, episode_title=ep_id, status='completed', ads_detected=1)

    yield {'db': db, 'seed': seed}
    db.delete_podcast(SLUG)


def _views(client, ep_id):
    detail = client.get(f'/api/v1/feeds/{SLUG}/episodes/{ep_id}').get_json()
    listed = client.get(f'/api/v1/feeds/{SLUG}/episodes').get_json()['episodes']
    row = next(e for e in listed if e['episodeId'] == ep_id)
    feeds = client.get('/api/v1/feeds?includeLatestEpisodes=true&episodesPerFeed=10').get_json()
    match = next(f for f in feeds['feeds'] if f['slug'] == SLUG)
    card = next(e for e in match['latestEpisodes'] if e['id'] == ep_id)
    return detail['audioRemoved'], row['audioRemoved'], card['audioRemoved']


def test_purged_processed_episode_reports_audio_removed(app_client, feed):
    feed['seed']('a50000000001', 'processed', processed_before=True)
    feed['db'].delete_episodes(SLUG, ['a50000000001'], _Storage())
    _authed(app_client)
    assert _views(app_client, 'a50000000001') == (True, True, True)


def test_never_processed_discovered_episode_is_not_flagged(app_client, feed):
    feed['seed']('a50000000002', 'discovered', processed_before=False)
    _authed(app_client)
    assert _views(app_client, 'a50000000002') == (False, False, False)


def test_completed_episode_is_not_flagged(app_client, feed):
    feed['seed']('a50000000003', 'processed', processed_before=True)
    _authed(app_client)
    assert _views(app_client, 'a50000000003') == (False, False, False)


@pytest.mark.parametrize('status', ['failed', 'processing', 'pending'])
def test_previously_processed_episode_in_another_state_is_not_flagged(app_client, feed, status):
    feed['seed']('a50000000004', 'processed', processed_before=True)
    feed['db'].delete_episodes(SLUG, ['a50000000004'], _Storage())
    feed['db'].upsert_episode(SLUG, 'a50000000004', status=status)
    _authed(app_client)
    assert _views(app_client, 'a50000000004') == (False, False, False)


def test_reuploaded_episode_with_an_original_is_not_flagged(app_client, feed):
    feed['seed']('a50000000005', 'processed', processed_before=True)
    feed['db'].delete_episodes(SLUG, ['a50000000005'], _Storage())
    feed['db'].upsert_episode(SLUG, 'a50000000005', status='discovered',
                              original_file='episodes/a50000000005-original.mp3')
    _authed(app_client)
    assert _views(app_client, 'a50000000005') == (False, False, False)
