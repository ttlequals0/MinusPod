"""Passthrough drops active-content namespaces and cannot be steered around the owned and strip rules (#1257)."""
import json
import xml.etree.ElementTree as ET

import pytest

from tests.app_bootstrap import bootstrap

bootstrap('feed_passthrough_security_test_')

import feed_passthrough as fp  # noqa: E402
from rss_parser import RSSParser  # noqa: E402

ENC = 'https://cdn.example.com/Show/1.mp3'
ITUNES = 'http://www.itunes.com/dtds/podcast-1.0.dtd'
DENIED = [
    'http://www.w3.org/1999/xhtml', 'HTTP://WWW.W3.ORG/1999/XHTML', 'https://www.w3.org/1999/xhtml',
    'http://www.w3.org/1999/xhtml/', ' http://www.w3.org/1999/xhtml ',
    'http://www.w3.org/2000/svg', 'https://www.w3.org/2000/SVG/', 'http://www.w3.org/1998/Math/MathML',
    'http://www.w3.org/1999/xlink', 'http://www.w3.org/1999/XSL/Transform', 'http://www.w3.org/2001/XInclude',
    'http://www.w3.org/2001/xml-events', 'http://www.mozilla.org/xbl',
    'http://www.mozilla.org/keymaster/gatekeeper/there.is.only.xul',
]


def _feed(item_xml='', channel_xml='', ns='', enclosure=ENC):
    return ('<?xml version="1.0" encoding="UTF-8"?>'
            f'<rss version="2.0" xmlns:itunes="{ITUNES}" xmlns:atom="http://www.w3.org/2005/Atom" '
            f'xmlns:podcast="https://podcastindex.org/namespace/1.0" xmlns:ex="https://example.com/ns" {ns}>'
            f'<channel><title>Example Podcast</title><link>https://example.com</link><description>d</description>'
            f'{channel_xml}<item><title>Ep 1</title><guid>g1</guid>{item_xml}'
            f'<enclosure url="{enclosure}" type="audio/mpeg" length="1"/></item></channel></rss>')


def _serve(xml):
    out = RSSParser(base_url='https://mp.example.com').modify_feed(xml, 'show')
    ET.fromstring(out.split('?>', 1)[1].encode())
    return out


def _item(out):
    return out.split('<title>Ep 1</title>')[1].split('</item>')[0]


@pytest.mark.parametrize('uri', DENIED)
def test_denied_element_is_dropped_with_subtree_at_item_and_channel(uri):
    hostile = f'<x:script xmlns:x="{uri}">alert(1)<ex:keep>SUBTREE</ex:keep></x:script>'
    out = _serve(_feed(item_xml=hostile + '<ex:ok>KEEP</ex:ok>', channel_xml=hostile + '<ex:cok>CKEEP</ex:cok>'))
    assert 'alert(1)' not in out and 'SUBTREE' not in out and 'x:script' not in out
    assert '<ex:ok>KEEP</ex:ok>' in _item(out) and '<ex:cok>CKEEP</ex:cok>' in out


def test_svg_onload_and_nested_xhtml_inside_allowed_element():
    item = ('<ex:wrap><svg:svg xmlns:svg="http://www.w3.org/2000/svg" onload="alert(1)"><svg:g/></svg:svg>'
            '<h:b xmlns:h="http://www.w3.org/1999/xhtml">NESTED</h:b><ex:fine>FINE</ex:fine></ex:wrap>')
    out = _serve(_feed(item_xml=item))
    assert 'svg' not in out.split('<channel>', 1)[1] and 'onload' not in out and 'NESTED' not in out
    assert '<ex:wrap><ex:fine>FINE</ex:fine></ex:wrap>' in _item(out)


def test_denied_attribute_is_dropped_from_a_kept_element():
    item = ('<ex:a xmlns:xl="http://www.w3.org/1999/xlink" xl:href="javascript:alert(1)" '
            'xmlns:ev="HTTP://www.w3.org/2001/xml-events/" ev:event="load" keep="1">t</ex:a>')
    out = _serve(_feed(item_xml=item))
    assert '<ex:a keep="1">t</ex:a>' in _item(out) and 'javascript' not in out and 'xlink' not in out.split('<channel>')[1]


def test_stored_block_from_before_the_fix_is_filtered_on_emit():
    stored = json.dumps({'x': '<ex:a>OK</ex:a><h:script>BAD</h:script><ex:b xl:href="javascript:1" k="v"/>',
                         'ns': {'ex': 'https://example.com/ns', 'h': 'http://www.w3.org/1999/xhtml',
                                'xl': 'http://www.w3.org/1999/xlink'}})
    out = fp.stored_item_extras(stored, fp.NamespaceRegistry())
    assert '<ex:a>OK</ex:a>' in out and '<ex:b k="v" />' in out and 'BAD' not in out and 'javascript' not in out


def test_db_only_item_filters_the_stored_block(temp_db):
    temp_db.create_podcast('show', 'https://example.com/feed.xml', 'Show')
    parser = RSSParser(base_url='https://mp.example.com')
    ep = parser.extract_episodes(_feed(item_xml='<ex:ok>KEEP</ex:ok>'))[0]
    ep['item_extras'] = json.dumps({'x': '<ex:ok>KEEP</ex:ok><h:script>BAD</h:script>',
                                    'ns': {'ex': 'https://example.com/ns', 'h': 'http://www.w3.org/1999/xhtml'}})
    temp_db.bulk_upsert_discovered_episodes('show', [ep])
    temp_db.upsert_episode('show', ep['id'], status='processed', processed_file='p.mp3')
    extra = temp_db.get_processed_episodes_for_feed(temp_db.get_podcast_by_slug('show')['id'])
    out = parser.modify_feed(_feed().replace('Ep 1', 'Ep 9').replace('g1', 'g9').replace('1.mp3', '9.mp3'),
                             'show', extra_episodes=extra)
    assert 'KEEP' in out and 'BAD' not in out and 'h:script' not in out
    ET.fromstring(out.split('?>', 1)[1].encode())


def test_processed_episodes_omit_item_extras_when_not_requested(temp_db):
    temp_db.create_podcast('show', 'https://example.com/feed.xml', 'Show')
    parser = RSSParser(base_url='https://mp.example.com')
    ep = parser.extract_episodes(_feed(item_xml='<ex:ok>KEEP</ex:ok>'))[0]
    ep['item_extras'] = json.dumps({'x': '<ex:ok>KEEP</ex:ok>', 'ns': {'ex': 'https://example.com/ns'}})
    temp_db.bulk_upsert_discovered_episodes('show', [ep])
    temp_db.upsert_episode('show', ep['id'], status='processed', processed_file='p.mp3')
    pid = temp_db.get_podcast_by_slug('show')['id']
    full = temp_db.get_processed_episodes_for_feed(pid)
    slim = temp_db.get_processed_episodes_for_feed(pid, include_extras=False)
    assert full[0]['item_extras'] and 'item_extras' not in slim[0]
    assert [e['episode_id'] for e in slim] == [e['episode_id'] for e in full]


@pytest.mark.parametrize('ns_uri', [
    ITUNES.upper(), ITUNES + '/', ITUNES.replace('http://', 'https://'), ' ' + ITUNES + ' '])
@pytest.mark.parametrize('local', ['new-feed-url', 'New-Feed-URL'])
def test_itunes_namespace_variants_cannot_dodge_channel_strip(ns_uri, local):
    out = _serve(_feed(ns=f'xmlns:i2="{ns_uri}"', channel_xml=f'<i2:{local}>https://old.example.com/f</i2:{local}>'))
    assert 'old.example.com' not in out


@pytest.mark.parametrize('ns_uri', [ITUNES.upper(), ITUNES + '/', ITUNES.replace('http://', 'https://')])
def test_itunes_variants_are_owned_at_item_level_and_not_duplicated(ns_uri):
    out = _serve(_feed(ns=f'xmlns:i2="{ns_uri}"', item_xml='<i2:Duration>5</i2:Duration><i2:image href="https://x.example/i.jpg"/>'
                       '<i2:subtitle>Sub</i2:subtitle>'))
    item = _item(out)
    assert 'Duration' not in item and item.count('<itunes:image') <= 1
    assert '<itunes:subtitle>Sub</itunes:subtitle>' in item


def test_atom_variant_namespace_and_rel_token_list():
    out = _serve(_feed(
        ns='xmlns:a2="HTTPS://www.w3.org/2005/Atom/"',
        channel_xml='<a2:link rel=" Alternate  SELF " href="https://up.example.com/f"/><a2:link rel="payment" href="https://example.com/pay"/>',
        item_xml='<atom:link rel="related ENCLOSURE" href="https://cdn.example.com/a.mp3"/><atom:link rel="related" href="https://example.com/r"/>'))
    assert 'up.example.com' not in out and 'cdn.example.com/a.mp3' not in out
    assert '<atom:link rel="payment" href="https://example.com/pay" />' in out
    assert '<atom:link rel="related" href="https://example.com/r" />' in _item(out)


@pytest.mark.parametrize('purpose', ['verify', ' Verify ', 'AI-CONTENT', 'ApplePodcastsVerify'])
def test_txt_purpose_is_trimmed_and_case_folded(purpose):
    out = _serve(_feed(item_xml=f'<podcast:txt purpose="{purpose}">LEAK</podcast:txt>',
                       channel_xml=f'<podcast:txt purpose="{purpose}">LEAK</podcast:txt>'))
    assert 'LEAK' not in out


@pytest.mark.parametrize('variant', [
    ENC, ' ' + ENC + ' ', ENC + '#t=10', 'HTTPS://CDN.EXAMPLE.COM/Show/1.mp3'])
@pytest.mark.parametrize('attr', ['url', 'href', 'src', 'uri'])
def test_enclosure_url_match_is_normalized(variant, attr):
    out = _serve(_feed(item_xml=f'<ex:mirror {attr}="{variant}"/><ex:ok {attr}="https://cdn.example.com/Show/other.mp3"/>'))
    assert 'ex:mirror' not in out and '<ex:ok ' in _item(out)


def test_enclosure_url_as_element_text_and_nested():
    out = _serve(_feed(item_xml=f'<ex:mirror2> {ENC} </ex:mirror2><ex:wrap><ex:deep><ex:x url="{ENC}"/></ex:deep>'
                                '<ex:keep>K</ex:keep></ex:wrap>'))
    item = _item(out)
    assert 'mirror2' not in item and 'ex:x' not in item and '<ex:keep>K</ex:keep>' in item


@pytest.mark.parametrize('tag', ['cloud', 'CLOUD', 'Cloud'])
def test_unnamespaced_cloud_is_stripped_case_insensitively(tag):
    assert 'rpc' not in _serve(_feed(channel_xml=f'<{tag} domain="up.example.com" path="/rpc"/>'))


def test_other_unnamespaced_tags_stay_case_sensitive():
    out = _serve(_feed(item_xml='<Description>Kept</Description>'))
    assert '<Description>Kept</Description>' in _item(out)


@pytest.mark.parametrize('local', ['EpisodeType', 'EXPLICIT', 'Summary'])
def test_item_owned_names_ignore_case_in_known_namespaces(local):
    assert f'itunes:{local}' not in _item(_serve(_feed(item_xml=f'<itunes:{local}>x</itunes:{local}>')))


@pytest.mark.parametrize('hint', ['xmlfoo', 'itunes', 'content', 'podcast', 'atom', 'media', 'dc'])
def test_upstream_prefix_hint_cannot_shadow_reserved_prefixes(hint):
    uri = 'https://example.com/hinted'
    registry = fp.NamespaceRegistry(f'<rss xmlns:{hint}="{uri}">')
    assert registry.prefix(uri) not in fp._RESERVED_PREFIXES
    assert registry.prefix(fp.ITUNES_NS) == 'itunes' and registry.prefix(fp.ATOM_NS) == 'atom'


def test_hint_regex_never_yields_xml_prefixes():
    registry = fp.NamespaceRegistry('xmlns:xml="https://example.com/a" xmlns:xmlns="https://example.com/b" xmlns:a:b="u"')
    for uri in ('https://example.com/a', 'https://example.com/b'):
        assert not registry.prefix(uri).startswith('xml')


def test_generated_prefixes_never_collide():
    registry = fp.NamespaceRegistry('xmlns:xabc123="https://example.com/a"')
    first = registry.prefix('https://example.com/a')
    second = registry.prefix('https://example.com/b')
    assert first != second and registry.used[first] == 'https://example.com/a'


def test_upstream_attributes_never_produce_xmlns_declarations():
    out = _serve(_feed(item_xml='<ex:a xmlns:q="https://example.com/q" q:k="v" plain="1">t</ex:a>'))
    item = _item(out)
    assert 'xmlns' not in item and 'q:k="v"' in item
    assert 'xmlns:q="https://example.com/q"' in out.split('<channel>')[0]


def test_invalid_names_are_dropped():
    elem = ET.Element('{https://example.com/ns}bad name', {'ok': '1', 'bad attr': '2', 'xmlns': 'x'})
    assert fp.serialize_element(elem, fp.NamespaceRegistry(), 'item') == ''
    elem = ET.Element('{https://example.com/ns}good', {'ok': '1', 'bad attr': '2', 'xmlns': 'x', 'a:b': '3'})
    out = fp.serialize_element(elem, fp.NamespaceRegistry(), 'item')
    assert out.endswith(' ok="1" />') and 'bad attr' not in out and 'xmlns' not in out and 'a:b' not in out


def test_deeply_nested_html_child_is_dropped_without_recursion_error():
    deep = '<b>' * 5000 + 'deep' + '</b>' * 5000
    elem = ET.fromstring(
        f'<itunes:summary xmlns:itunes="{fp.ITUNES_NS}">kept <i>fine</i>{deep} tail</itunes:summary>')
    out = fp.serialize_element(elem, fp.NamespaceRegistry(), 'item')
    assert 'kept' in out and 'fine' in out and 'tail' in out
    assert 'deep' not in out
