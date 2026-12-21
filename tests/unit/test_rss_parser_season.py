"""itunes:season survives parse, storage and serve (#1257)."""
import pytest

from tests.app_bootstrap import bootstrap
from tests.unit.db_test_utils import assert_column_migrated

bootstrap('rss_season_test_')

from rss_parser import RSSParser, season_line  # noqa: E402

NS = 'xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd"'


def _item(n, season_tag=''):
    return (f'<item><title>Ep {n}</title>{season_tag}<guid>g{n}</guid>'
            f'<enclosure url="https://example.com/{n}.mp3" type="audio/mpeg" length="1"/></item>')


def _feed(*items):
    return (f'<?xml version="1.0" encoding="UTF-8"?><rss version="2.0" {NS}><channel>'
            '<title>The Daily Tech Show</title><link>https://example.com</link>'
            f'<description>d</description>{"".join(items)}</channel></rss>')


def _tag(value):
    return f'<itunes:season>{value}</itunes:season>'


@pytest.mark.parametrize('raw,expected', [
    (1, 1), (' 6 ', 6), ('9', 9), (12, 12),
    (0, None), (-1, None), ('S1', None), ('', None), (None, None)])
def test_season_line(raw, expected):
    line = season_line(raw)
    assert line == (f'  <itunes:season>{expected}</itunes:season>' if expected else None)


def test_upstream_items_keep_valid_seasons_and_drop_the_rest():
    xml = _feed(_item(1, _tag('1')), _item(2, _tag(' 2 ')), _item(3, _tag('12')),
                _item(4, _tag('0')), _item(5))
    parser = RSSParser(base_url='https://mp.example.com')
    out = parser.modify_feed(xml, 'show')
    assert out.count('<itunes:season>') == 3
    for n, value in ((1, 1), (2, 2), (3, 12)):
        item = out.split(f'<title>Ep {n}</title>')[1].split('</item>')[0]
        assert f'<itunes:season>{value}</itunes:season>' in item
    for n in (4, 5):
        assert 'itunes:season' not in out.split(f'<title>Ep {n}</title>')[1].split('</item>')[0]
    seasons = {e['title']: e['season_number'] for e in parser.extract_episodes(xml)}
    assert seasons == {'Ep 1': 1, 'Ep 2': 2, 'Ep 3': 12, 'Ep 4': 0, 'Ep 5': None}


def test_db_appended_item_keeps_stored_season(temp_db):
    temp_db.create_podcast('show', 'https://example.com/feed.xml', 'Show')
    parser = RSSParser(base_url='https://mp.example.com')
    ep = parser.extract_episodes(_feed(_item(1, _tag('6'))))[0]
    temp_db.bulk_upsert_discovered_episodes('show', [ep])
    temp_db.upsert_episode('show', ep['id'], status='processed', processed_file='p.mp3')
    extra = temp_db.get_processed_episodes_for_feed(temp_db.get_podcast_by_slug('show')['id'])
    assert extra[0]['season_number'] == 6

    out = parser.modify_feed(_feed(_item(9)), 'show', extra_episodes=extra)
    assert out.count('<itunes:season>6</itunes:season>') == 1


def test_stored_season_survives_a_refresh_that_omits_the_tag(temp_db):
    temp_db.create_podcast('show', 'https://example.com/feed.xml', 'Show')
    parser = RSSParser()
    ep = parser.extract_episodes(_feed(_item(1, _tag('3'))))[0]
    temp_db.bulk_upsert_discovered_episodes('show', [ep])
    temp_db.bulk_upsert_discovered_episodes('show', [{**ep, 'season_number': None}])
    row = temp_db.get_connection().execute(
        "SELECT season_number FROM episodes WHERE episode_id = ?", (ep['id'],)).fetchone()
    assert row['season_number'] == 3


def test_migration_adds_season_number_column(temp_db):
    assert_column_migrated(temp_db, 'episodes', 'season_number')


def _stored_season(db, episode_id):
    return db.get_connection().execute(
        "SELECT season_number FROM episodes WHERE episode_id = ?", (episode_id,)).fetchone()['season_number']


def _relisted(db, first_season, new_season):
    db.create_podcast('show', 'https://example.com/feed.xml', 'Show')
    ep = RSSParser().extract_episodes(_feed(_item(1)))[0]
    ep['published'] = '2026-01-02T03:04:05+00:00'
    db.bulk_upsert_discovered_episodes('show', [{**ep, 'season_number': first_season}])
    db.upsert_episode('show', ep['id'], status='processed', processed_file='p.mp3')
    db.bulk_upsert_discovered_episodes('show', [{**ep, 'id': 'new-guid', 'season_number': new_season}])
    return ep


def test_guid_change_backfills_season_on_processed_episode(temp_db):
    ep = _relisted(temp_db, None, 4)
    assert _stored_season(temp_db, ep['id']) == 4
    extra = temp_db.get_processed_episodes_for_feed(temp_db.get_podcast_by_slug('show')['id'])
    out = RSSParser(base_url='https://mp.example.com').modify_feed(_feed(_item(9)), 'show', extra_episodes=extra)
    assert out.count('<itunes:season>4</itunes:season>') == 1


def test_guid_change_keeps_a_stored_season(temp_db):
    ep = _relisted(temp_db, 2, 5)
    assert _stored_season(temp_db, ep['id']) == 2
