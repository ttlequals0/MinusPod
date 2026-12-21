"""Upstream item and channel elements MinusPod does not own pass through; owned and unsafe ones do not (#1257)."""
import logging

import feedparser
import pytest

from tests.app_bootstrap import bootstrap
from tests.unit.db_test_utils import assert_column_migrated

bootstrap('rss_item_numbering_test_')

import feed_passthrough as fp  # noqa: E402
from rss_parser import RSSParser, normalize_season_number  # noqa: E402

EX = 'https://example.com/ns'
NS = ('xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd" '
      'xmlns:podcast="https://podcastindex.org/namespace/1.0" '
      'xmlns:atom="http://www.w3.org/2005/Atom" xmlns:media="http://search.yahoo.com/mrss/" '
      'xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:psc="http://podlove.org/simple-chapters" '
      f'xmlns:ex="{EX}"')
ENC = 'https://cdn.example.com/1.mp3'

BROAD = (
    '<itunes:season>2</itunes:season><itunes:title>A &amp; B</itunes:title>'
    '<itunes:subtitle>Sub</itunes:subtitle><itunes:author>Ann</itunes:author>'
    '<itunes:block>no</itunes:block><itunes:keywords>k1,k2</itunes:keywords>'
    '<podcast:season name="Fall &lt;2&gt; &quot;q&quot;">2</podcast:season>'
    '<podcast:episode display="Ep 1.5">1.5</podcast:episode>'
    '<podcast:person role="host" href="https://example.com/p">Ann</podcast:person>'
    '<podcast:location geo="geo:1,2">Place</podcast:location>'
    '<podcast:value type="lightning" method="keysend"><podcast:valueRecipient name="H" address="a" split="1"/></podcast:value>'
    '<podcast:socialInteract protocol="activitypub" uri="https://example.com/s"/>'
    '<podcast:txt purpose="note">hello</podcast:txt>'
    '<dc:creator>Dee</dc:creator><category>News</category>'
    '<media:thumbnail url="https://example.com/t.jpg"/>'
    '<atom:link rel="related" href="https://example.com/related"/>'
    '<ex:custom a="1 &amp; 2">outer<ex:inner>deep</ex:inner></ex:custom>'
    '<ex:cdata><![CDATA[<b>raw & text</b>]]></ex:cdata>')

STRIPPED = (
    '<podcast:alternateEnclosure type="audio/mpeg"><podcast:source uri="https://cdn.example.com/alt.mp3"/>'
    '</podcast:alternateEnclosure><podcast:soundbite startTime="1" duration="2">SB-LEAK</podcast:soundbite>'
    '<psc:chapters version="1.2"><psc:chapter start="0" title="PSC-LEAK"/></psc:chapters>'
    '<media:content url="https://cdn.example.com/m.mp3"/><media:group><media:content url="x"/></media:group>'
    '<podcast:liveItem status="live">LIVE-LEAK</podcast:liveItem>'
    f'<ex:mirror url="{ENC}"/><atom:link rel="enclosure" href="https://cdn.example.com/other.mp3"/>'
    '<podcast:txt purpose="verify">VERIFY-LEAK</podcast:txt>')

OWNED = (
    '<description>d</description><itunes:duration>61</itunes:duration><itunes:episode>7</itunes:episode>'
    '<itunes:episodeType>bonus</itunes:episodeType><link>https://example.com/l</link>'
    '<pubDate>Wed, 30 Sep 2026 01:55:39 +0000</pubDate>')


def _item(n, extra='', guid='<guid>g{n}</guid>', enclosure=None):
    enclosure = enclosure or f'https://example.com/{n}.mp3'
    return (f'<item><title>Ep {n}</title>{extra}{guid.format(n=n)}'
            f'<enclosure url="{enclosure}" type="audio/mpeg" length="1"/></item>')


def _feed(*items, channel_extra='', ns=NS):
    return (f'<?xml version="1.0" encoding="UTF-8"?><rss version="2.0" {ns}><channel>'
            '<title>Example Podcast</title><link>https://example.com</link>'
            f'<description>d</description>{channel_extra}{"".join(items)}</channel></rss>')


def _parser():
    return RSSParser(base_url='https://mp.example.com')


def _body(out, n):
    return out.split(f'<title>Ep {n}</title>')[1].split('</item>')[0]


def _serve_from_db(db, xml, served=None):
    """Store the first episode of `xml` as processed, then serve a feed that no longer lists it."""
    db.create_podcast('show', 'https://example.com/feed.xml', 'Show')
    parser = _parser()
    ep = parser.extract_episodes(xml)[0]
    db.bulk_upsert_discovered_episodes('show', [ep])
    db.upsert_episode('show', ep['id'], status='processed', processed_file='p.mp3')
    extra = db.get_processed_episodes_for_feed(db.get_podcast_by_slug('show')['id'])
    return parser.modify_feed(served or _feed(_item(9)), 'show', extra_episodes=extra)


def _assert_passthrough(item):
    for fragment in (
            '<itunes:season>2</itunes:season>', '<itunes:title>A &amp; B</itunes:title>',
            '<itunes:subtitle>Sub</itunes:subtitle>', '<itunes:author>Ann</itunes:author>',
            '<itunes:block>no</itunes:block>', '<itunes:keywords>k1,k2</itunes:keywords>',
            '<podcast:season name="Fall &lt;2&gt; &quot;q&quot;">2</podcast:season>',
            '<podcast:episode display="Ep 1.5">1.5</podcast:episode>',
            '<podcast:person role="host" href="https://example.com/p">Ann</podcast:person>',
            '<podcast:location geo="geo:1,2">Place</podcast:location>',
            '<podcast:valueRecipient name="H" address="a" split="1" />',
            '<podcast:socialInteract protocol="activitypub" uri="https://example.com/s" />',
            '<podcast:txt purpose="note">hello</podcast:txt>',
            '<dc:creator>Dee</dc:creator>', '<category>News</category>',
            '<media:thumbnail url="https://example.com/t.jpg" />',
            '<atom:link rel="related" href="https://example.com/related" />',
            '<ex:custom a="1 &amp; 2">outer<ex:inner>deep</ex:inner></ex:custom>',
            '<ex:cdata>&lt;b&gt;raw &amp; text&lt;/b&gt;</ex:cdata>'):
        assert fragment in item, fragment


def _assert_stripped(out):
    for leak in ('SB-LEAK', 'PSC-LEAK', 'LIVE-LEAK', 'VERIFY-LEAK', 'alternateEnclosure', 'media:content',
                 'media:group', 'psc:', 'cdn.example.com/alt.mp3', 'ex:mirror', 'rel="enclosure"',
                 'podcast:liveItem'):
        assert leak not in out, leak


@pytest.mark.parametrize('raw,expected', [
    ('2', 2), (' 12 ', 12), ('0', None), ('-1', None), ('2.5', None), ('two', None), ('', None), (None, None)])
def test_normalize_season(raw, expected):
    assert normalize_season_number(raw) == expected


def test_upstream_item_passes_everything_unowned():
    out = _parser().modify_feed(_feed(_item(1, BROAD + STRIPPED + OWNED, enclosure=ENC)), 'show')
    item = _body(out, 1)
    _assert_passthrough(item)
    _assert_stripped(out)
    parsed = feedparser.parse(out).entries[0]
    assert parsed.itunes_season == '2' and parsed.itunes_title == 'A & B'
    assert parsed.podcast_season == {'name': 'Fall <2> "q"'}
    assert ' xmlns:ex="https://example.com/ns"' in out.split('<channel>')[0]


def test_owned_tags_are_not_duplicated():
    out = _parser().modify_feed(_feed(_item(1, BROAD + OWNED, enclosure=ENC)), 'show')
    item = _body(out, 1)
    for tag, count in (('<enclosure ', 1), ('<guid', 1), ('<itunes:duration>', 1), ('<itunes:episode>', 1),
                       ('<itunes:episodeType>', 1), ('<link>', 1), ('<pubDate>', 1), ('<description>', 1)):
        assert item.count(tag) == count, tag


def test_item_without_extras_adds_nothing():
    out = _parser().modify_feed(_feed(_item(1)), 'show')
    assert 'itunes:season' not in _body(out, 1)
    feedparser.parse(out)


def test_prefix_collision_is_reprefixed_and_declared():
    ns = NS.replace('xmlns:ex=', 'xmlns:unused=') + ' xmlns:media="https://example.com/not-media"'
    ns = ns.replace('xmlns:media="http://search.yahoo.com/mrss/" ', '')
    xml = _feed(_item(1, '<media:thing>x</media:thing>'), ns=ns)
    out = _parser().modify_feed(xml, 'show')
    assert '<media:thing' not in out
    assert '>x</x' in _body(out, 1)
    assert 'xmlns:media="https://example.com/not-media"' not in out
    feedparser.parse(out)
    import xml.etree.ElementTree as ET
    ET.fromstring(out.split('?>', 1)[1].encode())


def test_element_level_namespace_declaration_is_carried_to_root():
    xml = _feed(_item(1, '<w:thing xmlns:w="https://example.com/w" k="v">t</w:thing>'))
    out = _parser().modify_feed(xml, 'show')
    assert '<w:thing k="v">t</w:thing>' in _body(out, 1)
    assert 'xmlns:w="https://example.com/w"' in out.split('<channel>')[0]


def test_oversized_item_block_is_dropped_whole(caplog):
    big = '<ex:big>' + 'x' * (fp.ITEM_EXTRAS_MAX_BYTES + 1) + '</ex:big>'
    xml = _feed(_item(1, '<itunes:season>2</itunes:season>' + big), _item(2, '<itunes:season>3</itunes:season>'))
    with caplog.at_level(logging.INFO, logger='rss_parser'):
        eps = {e['title']: e for e in _parser().extract_episodes(xml, source='show')}
    assert eps['Ep 1']['item_extras'] is None and eps['Ep 2']['item_extras']
    assert len([r for r in caplog.records if 'passthrough limit' in r.getMessage()]) == 1
    out = _parser().modify_feed(xml, 'show')
    assert 'ex:big' not in out and '<itunes:season>3</itunes:season>' in _body(out, 2)
    assert 'Ep 1' in out


def test_guid_permalink_attribute_is_preserved():
    xml = _feed(_item(1, guid='<guid isPermaLink="false">abc-{n}</guid>'),
                _item(2, guid='<guid isPermaLink="true">https://example.com/{n}</guid>'),
                _item(3))
    out = _parser().modify_feed(xml, 'show')
    assert '<guid isPermaLink="false">abc-1</guid>' in _body(out, 1)
    assert '<guid isPermaLink="true">https://example.com/2</guid>' in _body(out, 2)
    assert '<guid>g3</guid>' in _body(out, 3)


def test_own_guid_mode_unchanged():
    xml = _feed(_item(1, guid='<guid isPermaLink="true">https://example.com/{n}</guid>'))
    out = _parser().modify_feed(xml, 'show', own_episode_guids=True)
    assert out.count('isPermaLink="false"') == 1
    assert 'isPermaLink="true"' not in out


def test_extract_episodes_carries_season_and_extras():
    xml = _feed(_item(1, '<itunes:season>4</itunes:season>'), _item(2, '<itunes:season>x</itunes:season>'))
    eps = {e['title']: e for e in _parser().extract_episodes(xml)}
    assert eps['Ep 1']['season_number'] == 4 and eps['Ep 2']['season_number'] is None
    assert eps['Ep 1']['item_extras']


def test_db_appended_item_emits_stored_block(temp_db):
    out = _serve_from_db(temp_db, _feed(_item(1, BROAD + STRIPPED + OWNED, enclosure=ENC)))
    item = _body(out, 1)
    _assert_passthrough(item)
    _assert_stripped(out)
    assert item.count('<itunes:episode>') == 1
    assert 'xmlns:ex="https://example.com/ns"' in out.split('<channel>')[0]
    import xml.etree.ElementTree as ET
    ET.fromstring(out.split('?>', 1)[1].encode())


def test_db_appended_item_without_extras_emits_none(temp_db):
    item = _body(_serve_from_db(temp_db, _feed(_item(1))), 1)
    assert 'itunes:season' not in item and 'ex:' not in item


def test_db_appended_item_emits_stored_explicit_and_image(temp_db):
    xml = _feed(_item(1, '<itunes:explicit>yes</itunes:explicit>'
                         '<itunes:image href="https://example.com/a.jpg?x=1&amp;y=2"/>'))
    item = _body(_serve_from_db(temp_db, xml), 1)
    assert '<itunes:image href="https://example.com/a.jpg?x=1&amp;y=2" />' in item
    assert item.count('<itunes:explicit>') == 1


def test_stored_block_survives_a_refresh_that_omits_it(temp_db):
    temp_db.create_podcast('show', 'https://example.com/feed.xml', 'Show')
    ep = _parser().extract_episodes(_feed(_item(1, '<itunes:season>2</itunes:season>')))[0]
    temp_db.bulk_upsert_discovered_episodes('show', [ep])
    temp_db.bulk_upsert_discovered_episodes('show', [{**ep, 'season_number': None, 'item_extras': None}])
    row = temp_db.get_connection().execute(
        "SELECT season_number, item_extras FROM episodes WHERE episode_id = ?", (ep['id'],)).fetchone()
    assert row['season_number'] == 2 and 'itunes:season' in row['item_extras']


def test_refresh_backfills_existing_row(temp_db):
    temp_db.create_podcast('show', 'https://example.com/feed.xml', 'Show')
    ep = _parser().extract_episodes(_feed(_item(1, '<itunes:season>2</itunes:season>')))[0]
    temp_db.bulk_upsert_discovered_episodes('show', [{**ep, 'season_number': None, 'item_extras': None}])
    temp_db.bulk_upsert_discovered_episodes('show', [ep])
    row = temp_db.get_connection().execute(
        "SELECT season_number, item_extras FROM episodes WHERE episode_id = ?", (ep['id'],)).fetchone()
    assert row['season_number'] == 2 and row['item_extras']


def test_guid_change_backfills_on_processed_episode(temp_db):
    temp_db.create_podcast('show', 'https://example.com/feed.xml', 'Show')
    ep = _parser().extract_episodes(_feed(_item(1, '<itunes:season>3</itunes:season>')))[0]
    ep['published'] = '2026-01-02T03:04:05+00:00'
    temp_db.bulk_upsert_discovered_episodes('show', [{**ep, 'season_number': None, 'item_extras': None}])
    temp_db.upsert_episode('show', ep['id'], status='processed', processed_file='p.mp3')
    temp_db.bulk_upsert_discovered_episodes('show', [{**ep, 'id': 'new-guid'}])
    row = temp_db.get_connection().execute(
        "SELECT season_number, item_extras FROM episodes WHERE episode_id = ?", (ep['id'],)).fetchone()
    assert row['season_number'] == 3 and row['item_extras']


def test_stored_block_with_clashing_prefix_is_reprefixed():
    registry = fp.NamespaceRegistry()
    registry.used['ex'] = 'https://example.com/other'
    stored = '{"x":"<ex:a>t</ex:a>","ns":{"ex":"https://example.com/ns"}}'
    out = fp.stored_item_extras(stored, registry)
    assert out.startswith('<x') and '>t</x' in out and 'ex:a' not in out
    assert fp.stored_item_extras('not json', registry) == ''
    assert fp.stored_item_extras(None, registry) == ''


CHANNEL_EXTRA = (
    '<itunes:subtitle>Chan sub</itunes:subtitle><itunes:new-feed-url>https://old.example.com/f</itunes:new-feed-url>'
    '<ex:chan k="v">c</ex:chan><podcast:bogusFutureTag a="1">kept</podcast:bogusFutureTag>'
    '<atom:link rel="self" href="https://up.example.com/feed" type="application/rss+xml"/>'
    '<atom:link rel="hub" href="https://hub.example.com/"/><atom:link rel="next" href="https://up.example.com/2"/>'
    '<atom:link rel="payment" href="https://example.com/pay"/><atom:link href="https://example.com/home"/>'
    '<cloud domain="up.example.com" port="80" path="/rpc" registerProcedure="r" protocol="xml-rpc"/>'
    '<media:thumbnail url="https://example.com/c.jpg"/><dc:rights>R</dc:rights><copyright>C</copyright>'
    '<podcast:liveItem status="live"/><podcast:soundbite startTime="1" duration="2"/>'
    '<podcast:txt purpose="verify">VERIFY-LEAK</podcast:txt>')


def test_channel_passes_unowned_and_strips_deliberate_drops():
    out = _parser().modify_feed(_feed(_item(1), channel_extra=CHANNEL_EXTRA), 'show')
    head = out.split('<item>')[0]
    for kept in ('<itunes:subtitle>Chan sub</itunes:subtitle>', '<ex:chan k="v">c</ex:chan>',
                 '<podcast:bogusFutureTag a="1">kept</podcast:bogusFutureTag>',
                 '<atom:link rel="payment" href="https://example.com/pay" />',
                 '<atom:link href="https://example.com/home" />', '<media:thumbnail url="https://example.com/c.jpg" />',
                 '<dc:rights>R</dc:rights>', '<copyright>C</copyright>'):
        assert kept in head, kept
    for gone in ('new-feed-url', 'rel="self"', 'rel="hub"', 'rel="next"', '<cloud', 'liveItem', 'soundbite',
                 'VERIFY-LEAK'):
        assert gone not in out, gone
    assert head.count('<title>') == 1 and head.count('<link>') == 1
    feedparser.parse(out)


@pytest.mark.parametrize('column', ['season_number', 'itunes_explicit', 'item_extras'])
def test_migration_adds_column(temp_db, column):
    assert_column_migrated(temp_db, 'episodes', column)


def test_fresh_db_has_columns(temp_db):
    cols = {r[1] for r in temp_db.get_connection().execute("PRAGMA table_info(episodes)")}
    assert {'season_number', 'itunes_explicit', 'item_extras'} <= cols
