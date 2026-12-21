"""Review fixes for the feed passthrough: default-namespaced RSS, byte cap, stale blocks, URL and name hygiene (#1257)."""
import json
import re
import xml.etree.ElementTree as ET

import pytest

from tests.app_bootstrap import bootstrap

bootstrap('feed_passthrough_review_test_')

import feed_passthrough as fp  # noqa: E402
import tests.unit.test_rss_parser_item_numbering as base  # noqa: E402
from rss_parser import RSSParser  # noqa: E402

EX = 'https://example.com/ns'
ITUNES = 'http://www.itunes.com/dtds/podcast-1.0.dtd'


def _parser():
    return RSSParser(base_url='https://mp.example.com')


def _strict(out):
    return ET.fromstring(out.split('?>', 1)[1].encode())


def _stable(out):
    return re.sub(r'<lastBuildDate>.*?</lastBuildDate>', '', out)


def _normal_feed():
    return base._feed(base._item(1, base.BROAD + base.STRIPPED + base.OWNED, enclosure=base.ENC),
                      base._item(2, '<itunes:season>3</itunes:season>'), channel_extra=base.CHANNEL_EXTRA)


# 1. default-namespaced RSS
@pytest.mark.parametrize('core', ['http://backend.userland.com/rss2', 'https://example.com/core'])
def test_default_namespaced_feed_is_not_passed_through_as_foreign_tags(core):
    xml = _normal_feed().replace('<rss version="2.0" ', f'<rss version="2.0" xmlns="{core}" ', 1)
    out = _parser().modify_feed(xml, 'show')
    _strict(out)
    assert base.ENC not in out and 'cdn.example.com' not in out
    assert not re.search(r'<x[0-9a-f]{6,}:', out)
    assert out.count('<item>') <= 2
    assert 'xmlns="' not in out.split('<channel>')[0]
    assert out.count('<language>') == 1 and out.count('<generator>') == 1 and out.count('<lastBuildDate>') == 1


def test_userland_default_namespace_feed_matches_the_plain_feed():
    plain = _parser().modify_feed(_normal_feed(), 'show')
    ns = _normal_feed().replace('<rss version="2.0" ', '<rss version="2.0" xmlns="http://backend.userland.com/rss2" ', 1)
    out = _parser().modify_feed(ns, 'show')
    assert _stable(out) == _stable(plain)
    item = out.split('<title>Ep 1</title>')[1].split('</item>')[0]
    for tag in ('<guid', '<enclosure ', '<pubDate>', '<link>', '<description>'):
        assert item.count(tag) == 1, tag
    assert out.count('<item>') == 2


def test_channel_never_passes_item_or_entry_elements_in_any_namespace():
    xml = base._feed(base._item(1), channel_extra=(
        '<ex:item><ex:title>X</ex:title><enclosure url="https://leak.example.com/a.mp3"/></ex:item>'
        '<ex:entry>E</ex:entry><ITEM>I</ITEM>'))
    out = _parser().modify_feed(xml, 'show')
    head = out.split('<item>')[0]
    assert 'leak.example.com' not in out and 'ex:item' not in out and 'ex:entry' not in out and '<ITEM>' not in head


def test_channel_level_elements_pointing_at_any_upstream_enclosure_are_stripped():
    other = 'https://cdn.example.com/Show/2.mp3'
    xml = base._feed(base._item(1, enclosure=base.ENC), base._item(2, enclosure=other),
                     channel_extra=f'<ex:mirror url="{other}"/><ex:ok url="https://cdn.example.com/else.mp3"/>')
    out = _parser().modify_feed(xml, 'show')
    assert 'ex:mirror' not in out and '<ex:ok ' in out


# 2. byte cap parity
@pytest.mark.parametrize('char', ['ж', '\U0001F600'])
def test_block_accepted_at_store_time_is_accepted_at_render(char):
    size = fp.ITEM_EXTRAS_MAX_BYTES - 200
    n = size // len(char.encode('utf-8'))
    elem = ET.Element('{%s}t' % EX)
    elem.text = char * n
    extras = fp.render_item_extras([elem], fp.NamespaceRegistry())
    assert extras.xml and not extras.oversized
    stored = extras.to_json()
    assert fp.stored_item_extras(stored, fp.NamespaceRegistry()) != ''
    assert fp.stored_item_extras(stored, fp.NamespaceRegistry()).count(char) == n


def test_quote_heavy_block_at_the_cap_survives_the_round_trip():
    elem = ET.Element('{%s}t' % EX, {f'a{i}': '"' for i in range(3000)})
    extras = fp.render_item_extras([elem], fp.NamespaceRegistry())
    assert extras.xml
    assert fp.stored_item_extras(extras.to_json(), fp.NamespaceRegistry()) != ''


# 3. stale block cleared
def _refresh(db, xml):
    parser = _parser()
    eps = parser.extract_episodes(xml)
    db.bulk_upsert_discovered_episodes('show', eps)
    return eps


def _stored(db, episode_id):
    return db.get_connection().execute(
        'SELECT item_extras FROM episodes WHERE episode_id = ?', (episode_id,)).fetchone()['item_extras']


def test_refresh_without_extras_clears_the_stored_block(temp_db):
    temp_db.create_podcast('show', 'https://example.com/feed.xml', 'Show')
    ep = _refresh(temp_db, base._feed(base._item(1, '<ex:a>t</ex:a>')))[0]
    assert _stored(temp_db, ep['id'])
    _refresh(temp_db, base._feed(base._item(1)))
    assert _stored(temp_db, ep['id']) is None


def test_refresh_with_oversized_extras_clears_the_stored_block(temp_db):
    temp_db.create_podcast('show', 'https://example.com/feed.xml', 'Show')
    ep = _refresh(temp_db, base._feed(base._item(1, '<ex:a>t</ex:a>')))[0]
    big = '<ex:big>' + 'x' * (fp.ITEM_EXTRAS_MAX_BYTES + 1) + '</ex:big>'
    _refresh(temp_db, base._feed(base._item(1, big)))
    assert _stored(temp_db, ep['id']) is None


def test_item_missing_from_a_refresh_keeps_its_block(temp_db):
    temp_db.create_podcast('show', 'https://example.com/feed.xml', 'Show')
    ep = _refresh(temp_db, base._feed(base._item(1, '<ex:a>t</ex:a>')))[0]
    _refresh(temp_db, base._feed(base._item(2)))
    assert _stored(temp_db, ep['id'])


def test_extract_marks_seen_items_without_extras_with_an_empty_value():
    eps = {e['title']: e for e in _parser().extract_episodes(base._feed(base._item(1), base._item(2, '<ex:a>t</ex:a>')))}
    assert eps['Ep 1']['item_extras'] == '' and eps['Ep 2']['item_extras']


# 4. URL normalisation
@pytest.mark.parametrize('variant', [
    'https://cdn.example.com/Show/1.mp3', 'http://cdn.example.com/Show/1.mp3',
    'https://cdn.example.com:443/Show/1.mp3', 'http://cdn.example.com:80/Show/1.mp3',
    'https://cdn.example.com./Show/1.mp3', 'https://user:pw@cdn.example.com/Show/1.mp3',
    '//cdn.example.com/Show/1.mp3', 'https://CDN.example.com/Show/1.mp3#frag',
    'https://cdn.example.com/Sh%6Fw/1.mp3'])
def test_enclosure_url_variants_normalise_alike(variant):
    assert fp.normalize_url(variant) == fp.normalize_url('https://cdn.example.com/Show/1.mp3')


@pytest.mark.parametrize('different', [
    'https://cdn.example.com/Show/1.mp3?x=1', 'https://cdn.example.com:8443/Show/1.mp3',
    'https://cdn.example.com/show/1.mp3', 'https://other.example.com/Show/1.mp3', 'Show/1.mp3'])
def test_different_resources_stay_different(different):
    assert fp.normalize_url(different) != fp.normalize_url('https://cdn.example.com/Show/1.mp3')


def test_percent_encoding_case_and_unreserved_folding():
    assert fp.normalize_url('http://h.example/a%7Eb%2f?q=%7e') == fp.normalize_url('http://h.example/a~b%2F?q=~')


def test_query_stays_significant_and_text_is_not_substring_matched():
    xml = base._feed(base._item(1, f'<ex:a>see {base.ENC} for more</ex:a>'
                                   '<ex:b url="https://cdn.example.com:443/1.mp3?x=1"/>'
                                   '<ex:c url="//cdn.example.com./1.mp3"/>', enclosure=base.ENC))
    item = _parser().modify_feed(xml, 'show').split('<title>Ep 1</title>')[1].split('</item>')[0]
    assert 'ex:a' in item and 'ex:b' in item and 'ex:c' not in item


# 5. channel pc2 case handling
def test_mixed_case_podcast_tags_are_normalised_at_channel_level():
    xml = base._feed(base._item(1), channel_extra=(
        '<podcast:Locked owner="a@example.com">no</podcast:Locked><podcast:GUID>LEAKGUID</podcast:GUID>'
        '<podcast:Txt purpose=" VERIFY ">LEAKTXT</podcast:Txt><podcast:LiveItem>LEAKLIVE</podcast:LiveItem>'))
    out = _parser().modify_feed(xml, 'show')
    assert len(re.findall(r'<podcast:locked', out, re.I)) == 1 and '>yes</podcast:locked>' not in out
    assert '>no<' in out
    for leak in ('LEAKGUID', 'LEAKTXT', 'LEAKLIVE'):
        assert leak not in out


# 6. malformed output from hostile input
def test_duplicate_attributes_after_folding_keep_the_first():
    elem = ET.Element('t', {'{%s}a' % ITUNES: '1', '{%s/}a' % ITUNES: '2', '{%s}a' % ITUNES.upper(): '3'})
    out = fp.serialize_element(elem, fp.NamespaceRegistry(), 'item')
    assert out.count('itunes:a=') == 1 and 'itunes:a="1"' in out
    ET.fromstring(f'<r xmlns:itunes="{ITUNES}">{out}</r>')


@pytest.mark.parametrize('name,ok', [
    ('a', True), ('a·b', True), ('été', True), ('a-b.c_d1', True), ('中文', True),
    ('a²', False), ('1a', False), ('-a', False), ('a b', False), ('a:b', False), ('', False),
    ('a×b', False), ('a\n', False), ('·a', False)])
def test_ncname_follows_the_xml_production(name, ok):
    assert fp.is_ncname(name) is ok


def test_hinted_prefix_with_non_name_characters_falls_back_to_a_hash():
    registry = fp.NamespaceRegistry('xmlns:a²="https://example.com/s"')
    prefix = registry.prefix('https://example.com/s')
    assert prefix != 'a²' and fp.is_ncname(prefix)


HOSTILE = [
    '<ex:a xmlns:ex="https://example.com/ns" itunes:k="1" xmlns:itunes="%s/" Z="1">t</ex:a>' % ITUNES,
    '<ex:é xmlns:ex="https://example.com/ns" a="&lt;&amp;&quot;">&lt;x&gt;</ex:é>',
    '<ex:a xmlns:ex="https://example.com/ns" xmlns:p="HTTP://WWW.ITUNES.COM/DTDS/PODCAST-1.0.DTD" p:x="1" x="2"/>',
]


@pytest.mark.parametrize('item', HOSTILE)
def test_hostile_items_produce_strictly_parseable_feeds(item):
    out = _parser().modify_feed(base._feed(base._item(1, item)), 'show')
    _strict(out)


# 7. sanitised HTML-bearing text
HTML = '<b>ok</b><script>alert(1)</script><img src="x" onerror="alert(2)">'


@pytest.mark.parametrize('tag', ['itunes:subtitle', 'itunes:summary', 'media:description', 'content:encoded',
                                 'atom:summary', 'atom:content'])
def test_html_bearing_channel_text_is_sanitised(tag):
    xml = base._feed(base._item(1), channel_extra=f'<{tag}><![CDATA[{HTML}]]></{tag}>',
                     ns=base.NS + ' xmlns:content="http://purl.org/rss/1.0/modules/content/"')
    out = _parser().modify_feed(xml, 'show')
    head = out.split('<item>')[0]
    assert f'<{tag}>' in head and 'alert' not in head and 'onerror' not in head
    assert '&lt;b&gt;ok&lt;/b&gt;' in head


def test_item_level_subtitle_with_inline_markup_is_sanitised():
    xml = base._feed(base._item(1, '<itunes:subtitle>hi <b>there</b><script>alert(1)</script></itunes:subtitle>'))
    item = _parser().modify_feed(xml, 'show').split('<title>Ep 1</title>')[1].split('</item>')[0]
    assert 'alert' not in item and '<itunes:subtitle>hi &lt;b&gt;there&lt;/b&gt;</itunes:subtitle>' in item


def test_plain_text_in_html_bearing_elements_is_unchanged():
    xml = base._feed(base._item(1, '<itunes:subtitle>a &lt; b &amp; c</itunes:subtitle>'))
    item = _parser().modify_feed(xml, 'show').split('<title>Ep 1</title>')[1].split('</item>')[0]
    assert '<itunes:subtitle>a &lt; b &amp; c</itunes:subtitle>' in item


def test_other_elements_text_is_left_untouched():
    xml = base._feed(base._item(1, '<ex:custom>&lt;script&gt;keep&lt;/script&gt;</ex:custom>'))
    item = _parser().modify_feed(xml, 'show').split('<title>Ep 1</title>')[1].split('</item>')[0]
    assert '<ex:custom>&lt;script&gt;keep&lt;/script&gt;</ex:custom>' in item


def test_stored_block_text_is_sanitised_again_on_emit():
    stored = json.dumps({'x': '<itunes:subtitle>&lt;script&gt;alert(1)&lt;/script&gt;x</itunes:subtitle>', 'ns': {}})
    assert 'alert' not in fp.stored_item_extras(stored, fp.NamespaceRegistry())
