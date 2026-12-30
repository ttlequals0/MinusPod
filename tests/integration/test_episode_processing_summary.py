"""The served feed carries a processing summary on processed episodes, from the episode columns, when enabled."""
import pytest

from api import get_database
from rss_parser import RSSParser

SLUG = 'processing-summary-slug'
UPSTREAM = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>Show</title><link>https://u.example.com</link>
<description>d</description>
<item><title>Ep 1</title><description><![CDATA[<p>Cut</p>]]></description>
<guid>g1</guid><enclosure url="https://u.example.com/1.mp3" type="audio/mpeg" length="1"/></item>
<item><title>Ep 2</title><description><![CDATA[<p>Clean</p>]]></description>
<guid>g2</guid><enclosure url="https://u.example.com/2.mp3" type="audio/mpeg" length="1"/></item>
<item><title>Ep 3</title><description><![CDATA[<p>Pending</p>]]></description>
<guid>g3</guid><enclosure url="https://u.example.com/3.mp3" type="audio/mpeg" length="1"/></item>
<item><title>Ep 4</title><description><![CDATA[<p>Held</p>]]></description>
<guid>g4</guid><enclosure url="https://u.example.com/4.mp3" type="audio/mpeg" length="1"/></item>
</channel></rss>"""


def _eid(n):
    return RSSParser.generate_episode_id(f'https://u.example.com/{n}.mp3', f'g{n}')


@pytest.fixture
def seeded(app_client):
    db = get_database()
    db.set_setting('processing_summary_in_notes', 'false', is_default=True)
    db.create_podcast(SLUG, 'https://u.example.com/feed.xml', 'Processing Summary')
    for n, desc, status in ((1, 'Cut', 'processed'), (2, 'Clean', 'processed'),
                            (3, 'Pending', 'processing'), (4, 'Held', 'processed')):
        db.upsert_episode(slug=SLUG, episode_id=_eid(n), original_url=f'https://u.example.com/{n}.mp3',
                          title=f'Ep {n}', description=f'<p>{desc}</p>', status=status,
                          processed_file=f'episodes/ep{n}.mp3' if status == 'processed' else None)
    # Ep 1 had ads cut, Ep 2 had none, Ep 3 is still processing, Ep 4 awaits approval.
    db.upsert_episode(slug=SLUG, episode_id=_eid(1), ads_removed=2, original_duration=1000.0, new_duration=881.0)
    db.upsert_episode(slug=SLUG, episode_id=_eid(2), ads_removed=0, original_duration=500.0, new_duration=500.0)
    db.upsert_episode(slug=SLUG, episode_id=_eid(3), ads_removed=1, original_duration=100.0, new_duration=70.0)
    db.upsert_episode(slug=SLUG, episode_id=_eid(4), ads_removed=1, original_duration=100.0, new_duration=70.0)
    db.get_connection().execute(
        "UPDATE episodes SET approval_pending_at = '2026-01-01T00:00:00Z' WHERE episode_id = ?", (_eid(4),))
    db.get_connection().commit()
    yield db
    db.set_setting('processing_summary_in_notes', 'false', is_default=True)
    db.delete_podcast(SLUG)


def _served(db):
    import main_app.feeds as mf
    podcast = db.get_podcast_by_slug(SLUG)
    parsed = RSSParser().parse_feed(UPSTREAM)
    mf._build_and_save_served_rss(SLUG, UPSTREAM, parsed, podcast)
    return mf.storage.get_rss(SLUG)


def test_no_summary_by_default(seeded):
    assert 'removed' not in _served(seeded)


def test_global_toggle_adds_summary_to_processed_episodes(seeded):
    seeded.set_setting('processing_summary_in_notes', 'true', is_default=False)
    xml = _served(seeded)
    assert '<p>Cut</p>\n\n<p>2 ads removed (1m 59s)</p>' in xml
    assert '<p>Clean</p>\n\n<p>No ads removed</p>' in xml
    assert '<p>Pending</p>]]>' in xml
    assert 'Held' not in xml


def test_missing_durations_get_no_line(seeded):
    seeded.get_connection().execute(
        "UPDATE episodes SET new_duration = NULL WHERE episode_id = ?", (_eid(1),))
    seeded.get_connection().commit()
    seeded.set_setting('processing_summary_in_notes', 'true', is_default=False)
    assert '<p>Cut</p>]]>' in _served(seeded)


def test_feed_override_off_wins_over_global_on(seeded):
    seeded.set_setting('processing_summary_in_notes', 'true', is_default=False)
    seeded.update_podcast(SLUG, processing_summary_in_notes='off')
    assert 'removed' not in _served(seeded)


def test_feed_override_on_wins_over_global_off(seeded):
    seeded.update_podcast(SLUG, processing_summary_in_notes='on')
    assert '2 ads removed (1m 59s)' in _served(seeded)


def test_mode_line_follows_the_recorded_mode(seeded):
    seeded.upsert_episode(slug=SLUG, episode_id=_eid(1), processed_mode='standard')
    seeded.upsert_episode(slug=SLUG, episode_id=_eid(2), processed_mode='passthrough')
    seeded.set_setting('processing_summary_in_notes', 'true', is_default=False)
    xml = _served(seeded)
    assert '<p>Cut</p>\n\n<p>2 ads removed (1m 59s)<br>Mode: Standard</p>' in xml
    assert '<p>Clean</p>\n\n<p>Mode: Pass-through</p>' in xml
    assert 'No ads removed' not in xml
