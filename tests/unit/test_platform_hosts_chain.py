"""Enclosure platform detection looks through tracking prefixes; the feed URL and the query never do."""
import pytest

from utils.platform_hosts import platform_for_urls

PLATFORMS = [('idn', ['xn--80ak6aa92e.xn--p1ai']), ('megaphone', ['megaphone.fm']), ('acast', ['acast.com']), ('omny', ['omny.fm']),
             ('prefixed', ['pathy.example/audio/'])]
FEED = 'https://feeds.example.com/show.xml'


@pytest.mark.parametrize('enclosure, expected', [
    ('https://traffic.megaphone.fm/ABC123.mp3', 'megaphone'),
    ('https://dts.podtrac.com/redirect.mp3/traffic.megaphone.fm/ABC123.mp3', 'megaphone'),
    ('https://chtbl.com/track/A1B2C/www.acast.com/s/x/e/ep1.mp3', 'acast'),
    ('https://pdst.fm/e/chtbl.com/track/A1B2C/dts.podtrac.com/redirect.mp3/omny.fm/d/e.mp3', 'omny'),
    ('https://mgln.ai/e/123/pdst.fm/e/swap.fm/track/X1/traffic.megaphone.fm/q.mp3', 'megaphone'),
    ('https://prfx.byspotify.com/e/https%3A%2F%2Facast.com%2Fs%2Fep.mp3', 'acast'),
    ('https://pscrb.fm/rss/p/https://omny.fm/shows/x/e.mp3', 'omny'),
    ('https://arttrk.com/p/QQ11/acast.com:443/s/e.mp3', 'acast'),
    ('https://claritaspod.com/measure/traffic.megaphone.fm:8080/a.mp3', 'megaphone'),
    ('https://tracker.example/x/episode.final.mp3', None),
    ('https://tracker.example/v1.2/audio/ep.mp3', None),
    ('https://tracker.example/measure/show.name.m4a', None),
    ('https://tracker.example/a.mp3?url=https://acast.com/ep.mp3', None),
    ('https://tracker.example/a.mp3#acast.com', None),
    ('https://tracker.example/measure/not-a-host/acast.com.mp3', None),
    ('https://tracker.example/pathy.example/audio/e.mp3', 'prefixed'),
    ('https://omny.fm/track/acast.com/e.mp3', 'omny'),
    ('https://traffic.megaphone.fm/show/acast.com/ep.mp3', 'megaphone'),
    ('https://acast.com/s/omny.fm/megaphone.fm/ep.mp3', 'acast'),
    ('https://cdn.omny.fm:8443/d/traffic.megaphone.fm/ep.mp3', 'omny'),
    ('https://dts.podtrac.com/redirect.mp3/xn--80ak6aa92e.xn--p1ai/acast.com/ep.mp3', 'acast'),
    ('https://tracker.example/measure/xn--p1ai.example.xn--p1ai/ep.mp3', None),
    ('https://traffic.megaphone.fm/ABC123.mp3?x=omny.fm', 'megaphone'),
    ('not a url', None),
    ('', None),
])
def test_enclosure_chain(enclosure, expected):
    assert platform_for_urls([FEED], PLATFORMS, [enclosure]) == expected


def test_the_feed_url_never_looks_through_a_path():
    assert platform_for_urls(['https://example.com/megaphone.fm/f.xml'], PLATFORMS) is None
    assert platform_for_urls(['https://feeds.megaphone.fm/f.xml'], PLATFORMS) == 'megaphone'


def test_an_earlier_enclosure_wins_over_a_later_one():
    got = platform_for_urls([FEED], PLATFORMS, ['https://t.example/x/acast.com/a.mp3', 'https://omny.fm/b.mp3'])
    assert got == 'acast'
