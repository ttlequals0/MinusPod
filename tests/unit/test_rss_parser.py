"""Tests for RSSParser._get_episode_description fallback logic, plus
the structured xml_forbidden_construct event on XXE rejection."""

import logging


import defusedxml
import pytest
defusedxml.defuse_stdlib()

from rss_parser import RSSParser


class TestGetEpisodeContent:
    """_get_episode_content returns content:encoded only when it adds to the description."""

    def test_returns_content_value(self):
        entry = {"description": "Summary", "content": [{"value": "<p>Full notes</p>"}]}
        assert RSSParser._get_episode_content(entry) == "<p>Full notes</p>"

    def test_prefers_html_entry_over_plain_description(self):
        entry = {"description": "ISum", "content": [
            {"type": "text/plain", "value": "Desc"}, {"type": "text/html", "value": "<p>Full</p>"}]}
        assert RSSParser._get_episode_content(entry) == "<p>Full</p>"

    def test_empty_when_absent_or_blank(self):
        assert RSSParser._get_episode_content({"description": "Summary"}) == ""
        assert RSSParser._get_episode_content({"content": []}) == ""
        assert RSSParser._get_episode_content({"content": [{"value": "  "}]}) == ""

    def test_empty_when_it_is_the_description(self):
        entry = {"description": "", "subtitle": "", "content": [{"value": "<p>Notes</p>"}]}
        assert RSSParser._get_episode_description(entry) == "<p>Notes</p>"
        assert RSSParser._get_episode_content(entry) == ""


class TestGetEpisodeDescription:
    """Verify the description -> subtitle -> content fallback chain."""

    def test_returns_description_when_present(self):
        entry = {"description": "Episode about cats"}
        assert RSSParser._get_episode_description(entry) == "Episode about cats"

    def test_returns_empty_when_all_fields_missing(self):
        entry = {}
        assert RSSParser._get_episode_description(entry) == ""

    def test_returns_empty_when_all_fields_empty(self):
        entry = {"description": "", "subtitle": "", "content": []}
        assert RSSParser._get_episode_description(entry) == ""

    def test_skips_whitespace_only_description(self):
        entry = {"description": "   ", "subtitle": "Real subtitle"}
        assert RSSParser._get_episode_description(entry) == "Real subtitle"

    def test_falls_back_to_subtitle(self):
        """Simulates Relay FM feeds: empty description, content in subtitle."""
        entry = {"description": "", "subtitle": "iTunes subtitle text"}
        assert RSSParser._get_episode_description(entry) == "iTunes subtitle text"

    def test_falls_back_to_content_encoded(self):
        """content:encoded is exposed as a list of dicts by feedparser."""
        entry = {
            "description": "",
            "subtitle": "",
            "content": [{"value": "<p>Rich HTML content</p>"}],
        }
        assert RSSParser._get_episode_description(entry) == "<p>Rich HTML content</p>"

    def test_handles_none_description(self):
        entry = {"description": None, "subtitle": "Fallback"}
        assert RSSParser._get_episode_description(entry) == "Fallback"

    def test_handles_none_subtitle(self):
        entry = {"description": None, "subtitle": None, "content": [{"value": "From content"}]}
        assert RSSParser._get_episode_description(entry) == "From content"

    def test_handles_content_with_none_value(self):
        entry = {"description": "", "content": [{"value": None}]}
        assert RSSParser._get_episode_description(entry) == ""

    def test_handles_content_not_a_list(self):
        entry = {"description": "", "content": "not a list"}
        assert RSSParser._get_episode_description(entry) == ""

    def test_handles_empty_content_list(self):
        entry = {"description": "", "content": []}
        assert RSSParser._get_episode_description(entry) == ""

    def test_description_takes_priority_over_subtitle(self):
        entry = {"description": "Primary", "subtitle": "Secondary"}
        assert RSSParser._get_episode_description(entry) == "Primary"

    def test_subtitle_takes_priority_over_content(self):
        entry = {
            "description": "",
            "subtitle": "iTunes subtitle",
            "content": [{"value": "Content encoded"}],
        }
        assert RSSParser._get_episode_description(entry) == "iTunes subtitle"


class TestXxeStructuredEvent:
    """parse_feed must emit an xml_forbidden_construct log event when
    defusedxml rejects DOCTYPE/ENTITY/EXTERNAL references, rather than
    folding it into the generic `RSS parse warning` stream."""

    def _dtd_payload(self):
        return b"""<?xml version="1.0"?>
<!DOCTYPE rss [<!ENTITY xxe SYSTEM "file:///etc/passwd">]>
<rss version="2.0"><channel><title>&xxe;</title></channel></rss>"""

    def test_forbidden_construct_returns_none(self, caplog):
        parser = RSSParser()
        with caplog.at_level(logging.WARNING):
            result = parser.parse_feed(self._dtd_payload())
        assert result is None

    def test_forbidden_construct_event_logged(self, caplog):
        parser = RSSParser()
        with caplog.at_level(logging.WARNING):
            parser.parse_feed(self._dtd_payload())
        # Either the structured `extra` key is present on a record, or
        # the rendered message mentions the forbidden-construct event.
        matches = [
            r for r in caplog.records
            if getattr(r, 'event', None) == 'xml_forbidden_construct'
            or 'xml_forbidden_construct' in r.getMessage()
            or 'forbidden construct' in r.getMessage().lower()
        ]
        assert matches, "expected xml_forbidden_construct event in logs"


class TestMalformedFeedIsAttributable:
    """A malformed body and a gzip retry are logged separately and neither
    named the feed, so a recurring pair could not be tied to one origin."""

    def test_parse_warning_names_its_source_and_size(self, caplog):
        parser = RSSParser()
        with caplog.at_level(logging.INFO):
            parser.parse_feed('<rss><channel><title>x</title>',
                              source='example-podcast')

        warnings = [r.getMessage() for r in caplog.records
                    if 'RSS parse warning' in r.getMessage()]
        assert warnings, 'expected a bozo warning'
        assert 'source=example-podcast' in warnings[0]
        assert 'bytes=' in warnings[0]

    def test_an_unattributed_parse_still_logs(self, caplog):
        parser = RSSParser()
        with caplog.at_level(logging.INFO):
            parser.parse_feed('<rss><channel><title>x</title>')

        warnings = [r.getMessage() for r in caplog.records
                    if 'RSS parse warning' in r.getMessage()]
        assert warnings and 'source=unknown' in warnings[0]

    def test_truncation_parse_warning_is_info_and_other_bozo_stays_warning(self, caplog):
        parser = RSSParser()
        with caplog.at_level(logging.INFO):
            parser.parse_feed('<rss><channel><title>x</title>', source='example-podcast')
            parser.parse_feed('<rss><channel><title>x &nbsp; y</title></channel></rss>',
                              source='example-podcast')

        levels = [r.levelno for r in caplog.records if 'RSS parse warning' in r.getMessage()]
        assert levels == [logging.INFO, logging.WARNING]


@pytest.mark.parametrize('body', ['http://127.0.0.1:9/x.rss', 'file:///etc/hostname', 'TMPFILE'])
def test_parse_feed_never_fetches_or_opens_string_body(body, tmp_path):
    from unittest import mock

    secret = tmp_path / 'feed.xml'
    secret.write_text('<rss version="2.0"><channel><title>Leaked</title></channel></rss>')
    if body == 'TMPFILE':
        body = str(secret)

    with mock.patch('urllib.request.OpenerDirector.open') as opener, \
            mock.patch('urllib.request.urlopen') as urlopen:
        feed = RSSParser().parse_feed(body)

    opener.assert_not_called()
    urlopen.assert_not_called()
    assert feed is None or (not feed.feed.get('title') and not feed.entries)


def test_parse_feed_still_parses_normal_document():
    xml = ('<?xml version="1.0" encoding="UTF-8"?><rss version="2.0"><channel>'
           '<title>Example Feed</title><item><title>Ep</title></item></channel></rss>')

    feed = RSSParser().parse_feed(xml)

    assert feed.feed.title == 'Example Feed'
    assert len(feed.entries) == 1


def test_a_huge_description_is_capped_at_ingest():
    import time
    from rss_parser import RSSParser
    from utils.text import MAX_DESCRIPTION_BYTES
    body = '00:00 Intro ' + 'eé' * 100_000 + ' ' * 300_000 + '\n' * 300_000 + 'tail'
    feed = (
        '<?xml version="1.0"?><rss version="2.0"><channel><title>T</title><item><title>E</title>'
        '<guid>g1</guid><enclosure url="https://example.com/a.mp3" type="audio/mpeg"/>'
        f'<description>{body}</description></item></channel></rss>')
    start = time.perf_counter()
    description = RSSParser().extract_episodes(feed)[0]['description']
    assert time.perf_counter() - start < 5.0
    assert len(description.encode('utf-8')) <= MAX_DESCRIPTION_BYTES
    assert description.startswith('00:00 Intro')
    description.encode('utf-8')


def test_a_stored_description_keeps_its_blank_lines_and_indentation():
    from rss_parser import RSSParser
    body = 'Intro\n\n\n\nNotes:\n    - one\n    - two'
    feed = (
        '<?xml version="1.0"?><rss version="2.0"><channel><title>T</title><item><title>E</title>'
        '<guid>g1</guid><enclosure url="https://example.com/a.mp3" type="audio/mpeg"/>'
        f'<description>{body}</description></item></channel></rss>')
    assert RSSParser().extract_episodes(feed)[0]['description'] == body
