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
           '<itunes:block>Yes</itunes:block><generator>Acme Podcast Host 4.1</generator></channel></rss>')
    got = RSSParser.extract_source_identity(RSSParser.find_channel_element(xml))
    assert got == {'declared_guid': DECLARED, 'moved_url': 'https://moved.example.com/f', 'blocked': True,
                   'generator': 'Acme Podcast Host 4.1'}
    bare = RSSParser.extract_source_identity(RSSParser.find_channel_element(
        f'<rss version="2.0" {NS}><channel><title>T</title></channel></rss>'))
    assert bare == {'declared_guid': None, 'moved_url': None, 'blocked': False, 'generator': None}


from ad_scope_seed import SEED_PLATFORMS  # noqa: E402

PLATFORM_HOSTS = [sig for sigs in SEED_PLATFORMS.values() for sig in sigs]
UUID = 'aaaaaaaa-1111-4222-8333-444444444444'
HEX24 = '5f1a2b3c4d5e6f7a8b9c0d1e'

# (url, expected private?). Invented ids and show names; every host here is a real public feed host shape.
VERDICTS = [
    (f'https://feeds.acast.com/public/shows/{HEX24}', False),
    (f'https://feeds.acast.com/public/shows/{UUID}', False),
    ('https://feeds.acast.com/public/shows/example-show', False),
    (f'https://feeds.redcircle.com/{UUID}', False),
    (f'https://www.omnycontent.com/d/playlist/{UUID}/{UUID}/{UUID}/podcast.rss', False),
    ('https://feeds.megaphone.fm/EXMPL1234567890', False),
    ('https://feeds.simplecast.com/Ab3dEf9h', False),
    ('https://rss.art19.com/example-show', False),
    ('https://anchor.fm/s/1a2b3c4d/podcast/rss', False),
    ('https://feeds.libsyn.com/123456/rss', False),
    ('https://example.libsyn.com/rss', False),
    ('https://feeds.buzzsprout.com/123456.rss', False),
    ('https://feeds.transistor.fm/example-show', False),
    ('https://feeds.captivate.fm/example-show/', False),
    ('https://feeds.fireside.fm/example-show/rss', False),
    ('https://feeds.soundcloud.com/users/soundcloud:users:123456/sounds.rss', False),
    ('https://feeds.npr.org/510318/podcast.xml', False),
    ('https://feeds.feedburner.com/ExampleShow', False),
    ('https://audioboom.com/channels/1234567.rss', False),
    ('https://www.spreaker.com/show/1234567/episodes/feed', False),
    ('https://feed.podbean.com/exampleshow/feed.xml', False),
    ('https://example.com/feed.xml', False),
    ('https://example.com/?feed=podcast', False),
    # private on a public host
    (f'https://feeds.acast.com/public/shows/{HEX24}?token=abc', True),
    (f'https://feeds.redcircle.com/{UUID}?key=abc', True),
    (f'https://www.omnycontent.com/d/playlist/{UUID}/x/podcast.rss?auth=1', True),
    ('https://access.acast.com/rss/example-show', True),
    ('https://subscribers.transistor.fm/example-show', True),
    ('https://plus.example.com/feed.xml', True),
    ('https://feeds.acast.com/private/shows/example-show', True),
    # id in the path on an unknown host
    (f'https://feeds.unknown-host.example/{UUID}', True),
    (f'https://example.com/{HEX24}/rss', True),
    ('https://www.patreon.com/rss/example-show', True),
    ('https://10.0.0.5/feed.xml', True),
    ('https://example.com:8443/feed.xml', True),
]


@pytest.mark.parametrize('url, private', VERDICTS)
def test_known_url_shapes_have_the_expected_verdict(url, private):
    assert bool(private_reason(url, public_hosts=PLATFORM_HOSTS)) is private, url
    guid, status = resolve_source_guid(url, public_hosts=PLATFORM_HOSTS)
    assert (status == 'private') is private
    assert (guid is None) is private


def test_id_in_path_hosts_are_only_exempt_from_the_path_rule():
    url = f'https://feeds.acast.com/public/shows/{HEX24}'
    assert private_reason(url) == 'token-like path'
    assert private_reason(url, public_hosts=PLATFORM_HOSTS) is None
    assert private_reason(f'https://feeds.unknown-host.example/{UUID}', public_hosts=PLATFORM_HOSTS)
    assert private_reason('https://evil.example/x/acast.com/' + HEX24, public_hosts=PLATFORM_HOSTS)
    assert private_reason(url + '?itunes_block=1&x=' + 'a' * 30, public_hosts=PLATFORM_HOSTS)
    assert private_reason(url, blocked=True, public_hosts=PLATFORM_HOSTS) == 'itunes:block'


@pytest.mark.parametrize('generator', ['MinusPod', 'minuspod', ' MinusPod 2.104.0 ', 'Minus Pod', 'Generated by MINUSPOD'])
def test_a_feed_served_by_another_minuspod_instance_is_never_shared(generator):
    assert resolve_source_guid(URL, declared=DECLARED, generator=generator, served_guid=SERVED) == (None, 'self')
    assert resolve_source_guid(URL, generator=generator) == (None, 'self')


@pytest.mark.parametrize('generator', [None, '', 'Acme Podcast Host', 'Libsyn', 'Minusculepod'])
def test_other_generators_do_not_change_the_guid(generator):
    assert resolve_source_guid(URL, declared=DECLARED, generator=generator) == (DECLARED, 'declared')


def test_private_wins_over_the_minuspod_generator():
    assert resolve_source_guid('https://x.example.com/f?token=1', generator='MinusPod') == (None, 'private')


# (url, why it is private); every probe must be private with and without the platform host list
PRIVATE_PROBES = [
    ('https://feeds.example.com/f.xml?t=A1b2C3d4E5f6G7h8', 'short mixed token under an unlisted key'),
    ('https://feeds.example.com/f.xml?k=abc', 'one-letter key'),
    ('https://feeds.example.com/f.xml?p=ab12cd34', 'short hex value'),
    ('https://feeds.example.com/f.xml?x=Zq81Lm40', 'mixed value'),
    ('https://example.com/feed/a1b2c3d4e5f6a7b8', 'hex path id under 20 chars'),
    ('https://example.com/feeds/2fa48b7d1e/feed', 'mixed path id under 20 chars'),
    ('https://example.com/feeds/show-a1b2c3d4e5/feed', 'token chunk inside a slug'),
    ('https://example.com/feed.xml#a1b2', 'fragment'),
    ('https://a1b2c3d4e5f6.example.com/feed.xml', 'token-like subdomain'),
    ('https://feeds.u9f3k2m4x8.example.com/feed.xml', 'token-like inner subdomain'),
    ('https://nas.local/feed.xml', '.local'),
    ('https://nas.lan/feed.xml', '.lan'),
    ('https://nas.internal/feed.xml', '.internal'),
    ('https://nas.home.arpa/feed.xml', '.home.arpa'),
    ('https://box.tail1234.ts.net/feed.xml', '.ts.net'),
    ('http://abcdefghij234567.onion/feed.xml', '.onion'),
    ('https://intranet/feed.xml', 'single label'),
    ('http://192.168.1.20/feed.xml', 'private range'),
    ('http://127.0.0.1/feed.xml', 'loopback'),
    ('http://169.254.169.254/feed.xml', 'link local'),
    ('http://100.64.0.9/feed.xml', 'CGNAT'),
    ('http://[::1]/feed.xml', 'IPv6 loopback'),
    ('http://[fd00::5]/feed.xml', 'IPv6 unique local'),
    ('http://2130706433/feed.xml', 'decimal IP'),
    ('http://0x7f.0.0.1/feed.xml', 'hex IP'),
    ('https://example.com/%70rivate/feed.xml', 'percent-encoded path word'),
    ('https://example.com/%2570rivate/feed.xml', 'double percent-encoded path word'),
    ('https://example.com/feed/%61%31b2c3d4e5f6/feed', 'percent-encoded token'),
    ('https://example.com/feed;jsessionid=1/feed.xml', 'path parameter'),
    (f'https://feeds.acast.com/public/shows/{HEX24}/{HEX24}', 'opaque segment outside the host path shape'),
    (f'https://feeds.acast.com/x/{HEX24}', 'acast id outside /public/shows'),
    (f'https://feeds.redcircle.com/x/{UUID}', 'redcircle id outside its shape'),
    (f'https://feeds.megaphone.fm/{HEX24}', 'megaphone opaque path longer than its ids'),
    (f'https://www.omnycontent.com/d/playlist/{UUID}/{UUID}/{UUID}/podcast.rss/{HEX24}', 'extra opaque segment'),
    ('https://anchor.fm/s/1a2b3c4d/podcast/rss/a1b2c3d4e5f6', 'extra opaque segment on anchor'),
]


@pytest.mark.parametrize('url, why', PRIVATE_PROBES)
def test_private_probes_are_private(url, why):
    assert private_reason(url, public_hosts=PLATFORM_HOSTS), why
    assert private_reason(url), why
    assert resolve_source_guid(url, public_hosts=PLATFORM_HOSTS) == (None, 'private')


def test_an_empty_fragment_marker_alone_is_not_private():
    assert private_reason('https://example.com/feed.xml#') is None


@pytest.mark.parametrize('url', [
    f'https://feeds.acast.com/public/shows/{HEX24}',
    f'https://feeds.redcircle.com/{UUID}',
    f'https://www.omnycontent.com/d/playlist/{UUID}/{UUID}/{UUID}/podcast.rss',
    'https://anchor.fm/s/1a2b3c4d/podcast/rss',
    'https://feeds.megaphone.fm/ADL9840290619',
    'https://feeds.simplecast.com/Ab3dEf9h',
])
def test_each_exempt_host_keeps_its_own_public_shape(url):
    assert private_reason(url, public_hosts=PLATFORM_HOSTS) is None


def test_an_explicit_default_port_does_not_change_the_derived_guid():
    plain = resolve_source_guid('https://feeds.example.com/show/rss.xml')
    assert resolve_source_guid('https://feeds.example.com:443/show/rss.xml') == plain
    assert resolve_source_guid('http://feeds.example.com:80/show/rss.xml') == plain
    assert resolve_source_guid('https://FEEDS.Example.com/show/rss.xml') == plain
    assert resolve_source_guid('https://feeds.example.com/show/rss.xml', permanent_url='https://feeds.example.com:443/show/rss.xml') == plain
    assert resolve_source_guid('https://feeds.example.com:8443/show/rss.xml') == (None, 'private')
