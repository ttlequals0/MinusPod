"""Podcasting 2.0 fields for the client path: parsing, cleaning, storage at refresh, and the item link."""
import json
import time
from unittest.mock import patch

from tests.app_bootstrap import bootstrap

_test_data_dir = bootstrap('podcasting_fields_test_')

import main_app.feeds as mf  # noqa: E402
from rss_parser import RSSParser  # noqa: E402
from utils import podcasting_fields as pf  # noqa: E402

NS = 'xmlns:podcast="https://podcastindex.org/namespace/1.0" xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd"'


def stored(xml):
    return json.dumps({'x': xml, 'ns': {}})


def channel_of(body):
    return RSSParser.find_channel_element(f'<?xml version="1.0"?><rss version="2.0" {NS}><channel><title>T</title>{body}</channel></rss>')


def test_item_persons_keep_every_attribute_and_drop_what_is_not_http():
    xml = ('<podcast:person role="host" group="cast" img="https://img.example.com/a.png" href="https://example.com/a">Ada</podcast:person>'
           '<podcast:person href="javascript:alert(1)" img="data:image/png;base64,AAAA">Bo</podcast:person><podcast:person> </podcast:person>')
    assert pf.item_persons(stored(xml)) == [
        {'name': 'Ada', 'role': 'host', 'group': 'cast', 'img': 'https://img.example.com/a.png', 'href': 'https://example.com/a'},
        {'name': 'Bo', 'role': None, 'group': None, 'img': None, 'href': None}]


def test_item_persons_of_an_item_without_extras_or_persons_is_empty():
    assert pf.item_persons(None) == [] and pf.item_persons('') == [] and pf.item_persons('not json') == []
    assert pf.item_persons(stored('<podcast:funding url="https://x.example.com">x</podcast:funding>')) == []


def test_a_person_count_and_a_name_length_are_capped():
    xml = ''.join(f'<podcast:person>{"n" * 500}{i}</podcast:person>' for i in range(pf.MAX_PERSONS + 10))
    persons = pf.item_persons(stored(xml))
    assert len(persons) == pf.MAX_PERSONS and all(len(p['name']) <= 200 for p in persons)


def test_an_entity_expansion_payload_in_item_extras_is_refused_quickly():
    bomb = ('<!DOCTYPE r [<!ENTITY a "aaaaaaaaaa"><!ENTITY b "&a;&a;&a;&a;&a;&a;&a;&a;&a;&a;">'
            '<!ENTITY c "&b;&b;&b;&b;&b;&b;&b;&b;&b;&b;"><!ENTITY d "&c;&c;&c;&c;&c;&c;&c;&c;&c;&c;">]>')
    started = time.monotonic()
    assert pf.item_persons(stored(f'{bomb}<podcast:person>&d;</podcast:person>')) == []
    assert pf.item_persons(stored('<podcast:person>&d;</podcast:person>')) == []
    assert time.monotonic() - started < 1.0


def test_the_channel_fields_are_read_cleaned_and_stored_as_json():
    channel = channel_of(
        '<podcast:person role="host" href="https://example.com/a">Ada</podcast:person>'
        '<podcast:podroll><podcast:remoteItem feedGuid="11111111-1111-4111-8111-111111111111" feedUrl="https://other.example.com/f.xml"/>'
        '<podcast:remoteItem feedUrl="ftp://bad.example.com/x"/></podcast:podroll>'
        '<podcast:funding url="https://donate.example.com/x">Support</podcast:funding><podcast:funding url="mailto:a@b.example">no</podcast:funding>')
    assert json.loads(pf.channel_extras_json(channel)) == {
        'persons': [{'name': 'Ada', 'role': 'host', 'group': None, 'img': None, 'href': 'https://example.com/a'}],
        'podroll': [{'feedGuid': '11111111-1111-4111-8111-111111111111', 'feedUrl': 'https://other.example.com/f.xml'}],
        'funding': [{'url': 'https://donate.example.com/x', 'text': 'Support'}]}


def test_a_channel_without_the_fields_stores_nothing_and_a_missing_channel_too():
    assert pf.channel_extras_json(channel_of('<description>x</description>')) is None
    assert pf.channel_extras_json(None) is None


def test_the_stored_channel_fields_stay_inside_the_size_cap():
    persons = ''.join(f'<podcast:person href="https://example.com/{"p" * 1500}{i}" img="https://example.com/{"i" * 1500}{i}">{"n" * 150}{i}</podcast:person>'
                      for i in range(60))
    text = pf.channel_extras_json(channel_of(persons))
    assert len(text.encode()) <= pf.CHANNEL_EXTRAS_MAX_BYTES and json.loads(text)['persons']


def test_a_channel_with_a_doctype_and_entities_is_not_read():
    body = ('<?xml version="1.0"?><!DOCTYPE rss [<!ENTITY x SYSTEM "file:///etc/passwd">]><rss version="2.0" '
            f'{NS}><channel><title>T</title><podcast:person>&x;</podcast:person></channel></rss>')
    assert pf.channel_extras_json(RSSParser.find_channel_element(body)) is None


def feed_with(person, link):
    return (f'<?xml version="1.0"?><rss version="2.0" {NS}><channel><title>Refresh Show</title><link>https://example.com</link>'
            f'<description>d</description>{person}'
            '<podcast:funding url="https://donate.example.com/x">Help</podcast:funding>'
            f'<item><title>One</title><guid>g1</guid><link>{link}</link><pubDate>Mon, 05 Jan 2026 10:00:00 GMT</pubDate>'
            '<enclosure url="https://cdn.example.com/1.mp3" type="audio/mpeg" length="1"/></item></channel></rss>')


def refresh(slug, body):
    with patch.object(mf.rss_parser, 'fetch_feed_conditional', return_value=(body, None, None)), \
         patch.object(mf.storage, 'download_artwork', return_value=False):
        mf.refresh_rss_feed(slug, f'https://example.com/{slug}.xml', force=True)
    return mf.db.get_podcast_by_slug(slug)


def link_of(slug):
    return mf.db.get_connection().execute(
        'SELECT item_link FROM episodes e JOIN podcasts p ON p.id = e.podcast_id WHERE p.slug = ?', (slug,)).fetchone()[0]


def test_a_refresh_stores_the_channel_fields_and_the_item_link_and_a_later_refresh_replaces_them():
    slug = 'fields-refresh'
    mf.db.create_podcast(slug, f'https://example.com/{slug}.xml', slug)
    row = refresh(slug, feed_with('<podcast:person>Ada</podcast:person>', 'https://example.com/episodes/one'))
    assert json.loads(row['channel_extras'])['persons'][0]['name'] == 'Ada'
    assert json.loads(row['channel_extras'])['funding'] == [{'url': 'https://donate.example.com/x', 'text': 'Help'}]
    assert link_of(slug) == 'https://example.com/episodes/one'
    row = refresh(slug, feed_with('<podcast:person>Bo</podcast:person>', 'https://example.com/episodes/one-b'))
    assert json.loads(row['channel_extras'])['persons'][0]['name'] == 'Bo'
    assert link_of(slug) == 'https://example.com/episodes/one-b'


def test_an_item_link_that_is_not_http_or_is_too_long_is_not_stored():
    slug = 'link-refresh'
    mf.db.create_podcast(slug, f'https://example.com/{slug}.xml', slug)
    refresh(slug, feed_with('', 'javascript:alert(1)'))
    assert link_of(slug) is None
    refresh(slug, feed_with('', 'https://example.com/' + 'a' * 3000))
    assert link_of(slug) is None
    refresh(slug, feed_with('', 'https://example.com/ok'))
    assert link_of(slug) == 'https://example.com/ok'


def test_an_existing_episode_row_keeps_a_null_link_until_its_next_refresh():
    slug = 'link-null'
    mf.db.create_podcast(slug, f'https://example.com/{slug}.xml', slug)
    episode_id = RSSParser().generate_episode_id('https://cdn.example.com/1.mp3', 'g1')
    mf.db.upsert_episode(slug, episode_id, title='Old', original_url='https://cdn.example.com/1.mp3', status='discovered')
    assert link_of(slug) is None
    refresh(slug, feed_with('', 'https://example.com/episodes/one'))
    assert link_of(slug) == 'https://example.com/episodes/one'
