"""The source show's guid: declared, derived, behind a permanent redirect, private, never the served one."""
import uuid
from types import SimpleNamespace

import pytest

from rss_parser import RSSParser
from utils.feed_guid import compute_feed_guid
from utils.source_guid import (
    permanent_redirect_target, private_reason, resolve_source_guid, declared_guid)

URL = 'https://feeds.example.com/show/rss.xml'
DECLARED = '3f8b7c1e-0d2a-5b6c-9e4f-1a2b3c4d5e6f'
SERVED = compute_feed_guid('https://minuspod.example.net/show')


def test_derived_from_the_feed_url():
    assert resolve_source_guid(URL, served_guid=SERVED) == (compute_feed_guid(URL), 'derived')


def test_declared_guid_is_used_lowercased_and_trimmed():
    assert resolve_source_guid(URL, declared=f'  {DECLARED.upper()} ', served_guid=SERVED) == (DECLARED, 'declared')


@pytest.mark.parametrize('bad', ['', 'not-a-uuid', '00000000-0000-0000-0000-000000000000',
                                 '{3f8b7c1e-0d2a-5b6c-9e4f-1a2b3c4d5e6f}', '3f8b7c1e0d2a5b6c9e4f1a2b3c4d5e6f'])
def test_invalid_declared_falls_back_to_derived(bad):
    assert declared_guid(bad) is None
    assert resolve_source_guid(URL, declared=bad) == (compute_feed_guid(URL), 'derived')


def test_permanent_redirect_changes_the_canonical_url():
    new = 'https://new.example.com/feed'
    assert resolve_source_guid(URL, permanent_url=new) == (compute_feed_guid(new), 'derived')
    assert resolve_source_guid(URL, permanent_url=new)[0] != resolve_source_guid(URL)[0]


def hop(status, url):
    return SimpleNamespace(status_code=status, url=url)


@pytest.mark.parametrize('statuses, expected', [
    ([301, 308], 'https://c.example.com/f'),
    ([301, 302], 'https://b.example.com/f'),
    ([302, 301], 'https://a.example.com/f'),
    ([307], 'https://a.example.com/f'),
    ([303], 'https://a.example.com/f'),
    ([], 'https://a.example.com/f'),
])
def test_only_leading_301_and_308_hops_count(statuses, expected):
    urls = ['https://a.example.com/f', 'https://b.example.com/f', 'https://c.example.com/f']
    history = [hop(status, urls[i]) for i, status in enumerate(statuses)]
    assert permanent_redirect_target(urls[0], history, urls[len(statuses)]) == expected


def test_chain_targets_follow_history_urls():
    history = [hop(301, 'https://a.example.com/f'), hop(308, 'https://b.example.com/f')]
    assert permanent_redirect_target('https://a.example.com/f', history, 'https://c.example.com/f') \
        == 'https://c.example.com/f'
    history[1] = hop(302, 'https://b.example.com/f')
    assert permanent_redirect_target('https://a.example.com/f', history, 'https://c.example.com/f') \
        == 'https://b.example.com/f'


def test_moved_feed_notice_replaces_the_canonical_url():
    new = 'https://moved.example.com/feed'
    assert resolve_source_guid(URL, moved_url=new) == (compute_feed_guid(new), 'derived')
    assert resolve_source_guid(URL, permanent_url='https://p.example.com/f', moved_url=new)[0] == compute_feed_guid(new)


@pytest.mark.parametrize('url', [
    'https://user:pw@feeds.example.com/f.xml',
    'https://feeds.example.com/f.xml?key=abc',
    'https://feeds.example.com/f.xml?auth=1',
    'https://feeds.example.com/f.xml?t=Ab3dEfGh1jKlMnOpQrStUvWx',
    'https://www.patreon.com/rss/show',
    'https://feeds.supercast.com/episodes/x',
    'https://private.example.com/f.xml',
    'https://example.com/premium/f.xml',
    'https://example.com/feed/a1b2c3d4e5f6a7b8c9d0e1f2/rss',
    'https://omnycontent.com/d/playlist/aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee/x/podcast.rss',
    'https://10.0.0.5/f.xml',
    'https://localhost/f.xml',
    'https://intranet/f.xml',
    'https://example.com:8443/f.xml',
    'ftp://example.com/f.xml',
    '',
])
def test_private_urls_get_no_guid(url):
    assert private_reason(url)
    assert resolve_source_guid(url) == (None, 'private')


@pytest.mark.parametrize('url', [
    'https://feeds.example.com/show/rss.xml',
    'https://feeds.megaphone.fm/ADL9840290619',
    'https://example.com/the-daily-tech-news-show-2024/feed',
    'https://example.com/feed?format=rss',
    'https://example.com/?feed=podcast',
])
def test_ordinary_public_urls_are_not_private(url):
    assert private_reason(url) is None


def test_a_private_signal_anywhere_makes_it_private():
    assert resolve_source_guid(URL, permanent_url='https://x.example.com/f?token=1') == (None, 'private')
    assert resolve_source_guid(URL, moved_url='https://x.example.com/f?token=1') == (None, 'private')
    assert resolve_source_guid(URL, declared=DECLARED, blocked=True) == (None, 'private')
    assert resolve_source_guid('https://u:p@example.com/f', declared=DECLARED) == (None, 'private')


def test_stored_guid_never_equals_the_served_one():
    served_url = 'https://minuspod.example.net/show'
    guid, status = resolve_source_guid(served_url, served_guid=compute_feed_guid(served_url))
    assert (guid, status) == (None, 'self')
    guid, status = resolve_source_guid(URL, declared=SERVED, served_guid=SERVED)
    assert guid is None and status == 'self'
    guid, _ = resolve_source_guid(URL, served_guid=SERVED)
    assert guid != SERVED and uuid.UUID(guid)


NS = 'xmlns:podcast="https://podcastindex.org/namespace/1.0" xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd"'


def test_channel_identity_is_read_from_the_feed():
    xml = (f'<rss version="2.0" {NS}><channel><title>T</title><podcast:guid> {DECLARED} </podcast:guid>'
           '<itunes:new-feed-url>https://moved.example.com/f</itunes:new-feed-url>'
           '<itunes:block>Yes</itunes:block></channel></rss>')
    got = RSSParser.extract_source_identity(RSSParser.find_channel_element(xml))
    assert got == {'declared_guid': DECLARED, 'moved_url': 'https://moved.example.com/f', 'blocked': True}
    bare = RSSParser.extract_source_identity(RSSParser.find_channel_element(
        f'<rss version="2.0" {NS}><channel><title>T</title></channel></rss>'))
    assert bare == {'declared_guid': None, 'moved_url': None, 'blocked': False}
