"""itunes:episodeType survives parse, storage and serve (#1158)."""
import pytest

from tests.app_bootstrap import bootstrap
from tests.unit.db_test_utils import assert_column_migrated

bootstrap('rss_episode_type_test_')

from rss_parser import RSSParser, normalize_episode_type  # noqa: E402

NS = 'xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd"'


def _item(n, type_tag=''):
    return (f'<item><title>Ep {n}</title>{type_tag}<guid>g{n}</guid>'
            f'<enclosure url="https://example.com/{n}.mp3" type="audio/mpeg" length="1"/></item>')


def _feed(*items):
    return (f'<?xml version="1.0" encoding="UTF-8"?><rss version="2.0" {NS}><channel>'
            '<title>The Daily Tech Show</title><link>https://example.com</link>'
            f'<description>d</description>{"".join(items)}</channel></rss>')


def _tag(value):
    return f'<itunes:episodeType>{value}</itunes:episodeType>'


@pytest.mark.parametrize('raw,expected', [
    ('bonus', 'bonus'), (' Trailer ', 'trailer'), ('FULL', 'full'),
    ('teaser', None), ('', None), (None, None)])
def test_normalize(raw, expected):
    assert normalize_episode_type(raw) == expected


def test_upstream_items_keep_valid_types_and_drop_the_rest():
    xml = _feed(_item(1, _tag('bonus')), _item(2, _tag(' Trailer ')), _item(3, _tag('full')),
                _item(4, _tag('teaser')), _item(5))
    parser = RSSParser(base_url='https://mp.example.com')
    out = parser.modify_feed(xml, 'show')
    assert out.count('<itunes:episodeType>') == 3
    for n, value in ((1, 'bonus'), (2, 'trailer'), (3, 'full')):
        item = out.split(f'<title>Ep {n}</title>')[1].split('</item>')[0]
        assert f'<itunes:episodeType>{value}</itunes:episodeType>' in item
    for n in (4, 5):
        assert 'episodeType' not in out.split(f'<title>Ep {n}</title>')[1].split('</item>')[0]
    types = {e['title']: e['episode_type'] for e in parser.extract_episodes(xml)}
    assert types == {'Ep 1': 'bonus', 'Ep 2': 'trailer', 'Ep 3': 'full', 'Ep 4': None, 'Ep 5': None}


def test_db_appended_item_keeps_stored_type(temp_db):
    temp_db.create_podcast('show', 'https://example.com/feed.xml', 'Show')
    parser = RSSParser(base_url='https://mp.example.com')
    ep = parser.extract_episodes(_feed(_item(1, _tag('bonus'))))[0]
    temp_db.bulk_upsert_discovered_episodes('show', [ep])
    temp_db.upsert_episode('show', ep['id'], status='processed', processed_file='p.mp3')
    extra = temp_db.get_processed_episodes_for_feed(temp_db.get_podcast_by_slug('show')['id'])
    assert extra[0]['episode_type'] == 'bonus'

    out = parser.modify_feed(_feed(_item(9)), 'show', extra_episodes=extra)
    assert out.count('<itunes:episodeType>bonus</itunes:episodeType>') == 1


def test_stored_type_survives_a_refresh_that_omits_the_tag(temp_db):
    temp_db.create_podcast('show', 'https://example.com/feed.xml', 'Show')
    parser = RSSParser()
    ep = parser.extract_episodes(_feed(_item(1, _tag('trailer'))))[0]
    temp_db.bulk_upsert_discovered_episodes('show', [ep])
    temp_db.bulk_upsert_discovered_episodes('show', [{**ep, 'episode_type': None}])
    row = temp_db.get_connection().execute(
        "SELECT episode_type FROM episodes WHERE episode_id = ?", (ep['id'],)).fetchone()
    assert row['episode_type'] == 'trailer'


def test_migration_adds_episode_type_column(temp_db):
    assert_column_migrated(temp_db, 'episodes', 'episode_type')


def _stored_type(db, episode_id):
    return db.get_connection().execute(
        "SELECT episode_type FROM episodes WHERE episode_id = ?", (episode_id,)).fetchone()['episode_type']


def _relisted(db, first_type, new_type):
    db.create_podcast('show', 'https://example.com/feed.xml', 'Show')
    ep = RSSParser().extract_episodes(_feed(_item(1)))[0]
    ep['published'] = '2026-01-02T03:04:05+00:00'
    db.bulk_upsert_discovered_episodes('show', [{**ep, 'episode_type': first_type}])
    db.upsert_episode('show', ep['id'], status='processed', processed_file='p.mp3')
    db.bulk_upsert_discovered_episodes('show', [{**ep, 'id': 'new-guid', 'episode_type': new_type}])
    return ep


def test_guid_change_backfills_type_on_processed_episode(temp_db):
    ep = _relisted(temp_db, None, 'bonus')
    assert _stored_type(temp_db, ep['id']) == 'bonus'
    extra = temp_db.get_processed_episodes_for_feed(temp_db.get_podcast_by_slug('show')['id'])
    out = RSSParser(base_url='https://mp.example.com').modify_feed(_feed(_item(9)), 'show', extra_episodes=extra)
    assert out.count('<itunes:episodeType>bonus</itunes:episodeType>') == 1


def test_guid_change_keeps_a_stored_type(temp_db):
    ep = _relisted(temp_db, 'trailer', 'bonus')
    assert _stored_type(temp_db, ep['id']) == 'trailer'
