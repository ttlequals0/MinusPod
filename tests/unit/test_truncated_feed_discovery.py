"""A cut-off feed document discovers new episodes from its complete leading items and does nothing else."""
import logging
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from unittest.mock import DEFAULT, patch

import pytest

from tests.app_bootstrap import bootstrap

_test_data_dir = bootstrap('truncated_discovery_')

import main_app.feeds as feeds  # noqa: E402
from rss_parser import RSSParser  # noqa: E402

_parser = RSSParser(base_url='http://localhost:8000')
_NOW = datetime.now(timezone.utc)


def _item(n, desc=None):
    pub = format_datetime(_NOW - timedelta(hours=n))
    body = desc if desc is not None else f'<![CDATA[<p>Notes {n}</p>]]>'
    return (f'<item><title>Episode {n}</title><guid>guid-{n:04d}</guid>'
            f'<pubDate>{pub}</pubDate><description>{body}</description>'
            f'<enclosure url="https://example.com/{n}.mp3" type="audio/mpeg" length="1"/></item>\n')


_HEAD = ('<?xml version="1.0" encoding="UTF-8"?>\n<rss version="2.0"><channel>'
         '<title>The Daily Tech Show</title>\n')
_COMPLETE = _HEAD + _item(1) + _item(2) + _item(3) + '</channel></rss>'
_IDS = {n: _parser.generate_episode_id(f'https://example.com/{n}.mp3', f'guid-{n:04d}')
        for n in (1, 2, 3)}


def _ids(feed_document):
    parsed = _parser.parse_feed(feed_document)
    return {e['id'] for e in _parser.extract_episodes(feed_document, parsed_feed=parsed)}


def _partial(body):
    result = _parser.parse_truncated_feed(body)
    if result is None:
        return None
    feed, document = result
    return {e['id'] for e in _parser.extract_episodes(document, parsed_feed=feed)}


def test_cut_inside_third_description_keeps_two_with_matching_ids():
    body = _HEAD + _item(1) + _item(2) + _item(3).split('<![CDATA[')[0] + '<![CDATA[<p>Not'
    assert _parser.parse_feed(body) is None
    assert _partial(body) == {_IDS[1], _IDS[2]}
    assert _partial(body) <= _ids(_COMPLETE)


def test_cut_just_before_last_closing_tag_drops_the_complete_looking_entry():
    body = _HEAD + _item(1) + _item(2) + _item(3).rsplit('</item>', 1)[0]
    feed, _ = _parser.parse_truncated_feed(body)
    assert len(feed.entries) == 2
    assert _partial(body) == {_IDS[1], _IDS[2]}


def test_cut_between_items_keeps_all_closed_items():
    assert _partial(_HEAD + _item(1) + _item(2)) == {_IDS[1], _IDS[2]}


def test_cut_inside_first_item_yields_nothing():
    body = _HEAD + _item(1).split('<pubDate>')[0] + '<pubDate>Mon'
    assert _parser.parse_truncated_feed(body) is None


def test_parse_feed_still_rejects_truncated_document():
    assert _parser.parse_feed(_HEAD + _item(1) + '<item><title>Epi') is None


def test_complete_document_has_no_partial_result():
    assert _parser.parse_truncated_feed(_COMPLETE) is None


def test_doctype_document_has_no_partial_result():
    body = ('<?xml version="1.0"?>\n<!DOCTYPE rss [<!ENTITY x "y">]>\n'
            + _HEAD.split('\n', 1)[1] + _item(1) + '<item><title>Epi')
    assert _parser.parse_truncated_feed(body) is None


def test_closing_tag_inside_cdata_is_not_trusted():
    body = _HEAD + _item(1, desc='<![CDATA[text </item> more')
    assert _parser.parse_truncated_feed(body) is None


def test_atom_cut_keeps_closed_entries():
    entry = ('<entry><title>Episode {n}</title><id>guid-{n}</id>'
             '<updated>2026-01-0{n}T00:00:00Z</updated>'
             '<link rel="enclosure" href="https://example.com/{n}.mp3" type="audio/mpeg"/></entry>\n')
    head = '<?xml version="1.0"?>\n<feed xmlns="http://www.w3.org/2005/Atom"><title>The Daily Tech Show</title>\n'
    body = head + entry.format(n=1) + entry.format(n=2) + '<entry><title>Epi'
    feed, _ = _parser.parse_truncated_feed(body)
    assert len(feed.entries) == 2


def _first_episode(body):
    """(title, id) of the first episode through the same entry point the refresh path uses."""
    feed = _parser.parse_feed(body)
    ep = _parser.extract_episodes(body, parsed_feed=feed)[0]
    return ep['title'], ep['id']


def _partial_first(body):
    feed, document = _parser.parse_truncated_feed(body)
    ep = _parser.extract_episodes(document, parsed_feed=feed)[0]
    return ep['title'], ep['id']


_LATIN_HEAD = '<?xml version="1.0" encoding="ISO-8859-1"?>\n<rss version="2.0"><channel><title>Caf\u00e9</title>\n'
_LATIN_ITEMS = _item(1).replace('Episode 1', 'Caf\u00e9 \u00e0 Paris') + _item(2)


def test_latin1_declaration_str_matches_the_complete_document():
    complete = _LATIN_HEAD + _LATIN_ITEMS + '</channel></rss>'
    cut = _LATIN_HEAD + _LATIN_ITEMS + '<item><title>Epi'
    assert _partial_first(cut) == _first_episode(complete)


def test_latin1_declaration_bytes_matches_the_complete_document():
    complete = (_LATIN_HEAD + _LATIN_ITEMS + '</channel></rss>').encode('iso-8859-1')
    cut = (_LATIN_HEAD + _LATIN_ITEMS + '<item><title>Epi').encode('iso-8859-1')
    title, _ = _partial_first(cut)
    assert (title, _partial_first(cut)[1]) == _first_episode(complete)
    assert title == 'Caf\u00e9 \u00e0 Paris'


def test_truncated_rdf_feed_recovers_complete_items():
    item = ('<item rdf:about="https://example.com/{n}"><title>Episode {n}</title>'
            '<enclosure url="https://example.com/{n}.mp3" type="audio/mpeg" length="1"/></item>\n')
    head = ('<?xml version="1.0"?>\n<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#" '
            'xmlns="http://purl.org/rss/1.0/"><channel rdf:about="https://example.com/"><title>The Daily Tech Show</title>'
            '</channel>\n')
    feed, _ = _parser.parse_truncated_feed(head + item.format(n=1) + item.format(n=2) + '<item><title>Epi')
    assert len(feed.entries) == 2


def test_literal_closing_tag_in_earlier_cdata_does_not_discard_items():
    first = _item(1, desc='<![CDATA[<p>markup: </item> shown literally</p>]]>')
    body = _HEAD + first + _item(2) + '<item><title>Epi'
    feed, document = _parser.parse_truncated_feed(body)
    assert len(feed.entries) == 2
    assert {e['id'] for e in _parser.extract_episodes(document, parsed_feed=feed)} == {_IDS[1], _IDS[2]}


@pytest.fixture
def refresh(request):
    """Run refresh_rss_feed with the real parser and db; only fetching and side services are replaced."""
    patcher = patch.multiple('main_app.feeds', storage=DEFAULT, status_service=DEFAULT,
                             pattern_service=DEFAULT, _build_and_save_served_rss=DEFAULT,
                             _record_refresh_success=DEFAULT)
    mocks = patcher.start()
    request.addfinalizer(patcher.stop)
    feeds._refresh_coalesce.invalidate()
    counter = [0]

    def run(bodies, stored=()):
        counter[0] += 1
        slug = f'trunc-{request.node.name[-20:]}-{counter[0]}'.replace('_', '-')
        feeds.db.create_podcast(slug, 'https://example.com/rss', 'The Daily Tech Show')
        if stored:
            feeds.db.bulk_upsert_discovered_episodes(slug, list(stored))
        queued = []

        def queue(s, candidates, podcast=None):
            queued.extend(c['episode_id'] for c in candidates)
            return [c['episode_id'] for c in candidates]

        fetches = iter([(b, '"new-etag"', 'lm') for b in bodies])
        with patch.object(feeds.rss_parser, 'fetch_feed_conditional',
                          side_effect=lambda *a, **k: next(fetches)), \
                patch.object(feeds.db, 'is_auto_process_enabled_for_podcast', return_value=True), \
                patch.object(feeds.db, 'queue_episodes_for_processing', side_effect=queue), \
                patch.object(feeds.db, 'update_podcast', wraps=feeds.db.update_podcast) as upd:
            outcome = feeds.refresh_rss_feed(slug, 'https://example.com/rss')
        return slug, outcome, queued, upd, mocks
    return run


def _stored(n):
    ep = _parser.extract_episodes(_COMPLETE)[n - 1]
    ep['published'] = '2020-01-01T00:00:00Z'
    ep['title'] = f'Stored {n}'
    ep['id'] = f'stored{n:07d}'
    return ep


def test_refresh_on_truncated_body_discovers_and_queues_only(refresh):
    cut = _HEAD + _item(1) + _item(2) + '<item><title>Episode 3</title><desc'
    slug, outcome, queued, upd, mocks = refresh([cut, cut], stored=[_stored(1)])

    assert outcome.success is False
    assert outcome.status == 'parse_failed'
    assert (outcome.new_episodes, outcome.queued_episodes) == (2, 2)
    assert set(queued) == {_IDS[1], _IDS[2]}
    mocks['_build_and_save_served_rss'].assert_not_called()
    mocks['_record_refresh_success'].assert_not_called()
    keys = {k for c in upd.call_args_list for k in c.kwargs}
    assert 'parse_failure_count' in keys
    assert not keys & {'etag', 'last_modified_header', 'last_checked_at', 'title',
                       'description', 'channel_metadata_at'}
    rows, total = feeds.db.get_episodes(slug)
    assert total == 3
    assert 'stored0000001' in {e['episode_id'] for e in rows}


def test_refresh_prefers_the_refetch_body(refresh):
    first = _HEAD + _item(1) + '<item><title>Epi'
    refetch = _HEAD + _item(1) + _item(2) + '<item><title>Epi'
    _, outcome, queued, _, _ = refresh([first, refetch])
    assert outcome.new_episodes == 2
    assert set(queued) == {_IDS[1], _IDS[2]}


def test_refresh_falls_back_to_the_first_body(refresh):
    first = _HEAD + _item(1) + '<item><title>Epi'
    _, outcome, queued, _, _ = refresh([first, ''])
    assert outcome.status == 'parse_failed'
    assert set(queued) == {_IDS[1]}


def test_healed_refetch_never_parses_the_partial(refresh):
    first = _HEAD + _item(1) + '<item><title>Epi'
    with patch.object(feeds.rss_parser, 'parse_truncated_feed') as partial:
        _, outcome, _, _, _ = refresh([first, _COMPLETE])
    partial.assert_not_called()
    assert outcome.status == 'refreshed'


def test_failing_discovery_keeps_the_parse_failure_outcome(refresh):
    cut = _HEAD + _item(1) + '<item><title>Epi'
    with patch.object(feeds.db, 'bulk_upsert_discovered_episodes', side_effect=RuntimeError('db')):
        _, outcome, _, upd, mocks = refresh([cut, cut])
    assert (outcome.status, outcome.new_episodes) == ('parse_failed', 0)
    assert 'parse_failure_count' in {k for c in upd.call_args_list for k in c.kwargs}
    mocks['status_service'].complete_feed_refresh.assert_called_once()


def test_refresh_cut_inside_first_item_behaves_as_before(refresh):
    cut = _HEAD + '<item><title>Epi'
    slug, outcome, queued, upd, mocks = refresh([cut, cut])
    assert (outcome.status, outcome.new_episodes, outcome.queued_episodes) == ('parse_failed', 0, 0)
    assert queued == []
    mocks['_build_and_save_served_rss'].assert_not_called()


def test_refresh_oldest_first_truncated_feed_changes_nothing(refresh):
    old = _stored(1)
    old_item = _item(1).replace('Episode 1', 'Stored 1').replace('guid-0001', old['id'])
    old_item = old_item.replace(format_datetime(_NOW - timedelta(hours=1)),
                                'Wed, 01 Jan 2020 00:00:00 +0000')
    cut = _HEAD + old_item + '<item><title>New one</ti'
    slug, outcome, queued, _, _ = refresh([cut, cut], stored=[old])
    assert outcome.status == 'parse_failed'
    assert outcome.new_episodes == 0
    assert queued == []


def _refresh_logs(caplog, slug):
    return [r for r in caplog.records
            if r.name == 'podcast.refresh' and r.levelno >= logging.WARNING and slug in r.getMessage()]


def test_salvaged_truncation_logs_one_warning_and_no_error(refresh, caplog):
    cut = _HEAD + _item(1) + _item(2) + '<item><title>Episode 3</title><desc'
    with caplog.at_level('INFO'):
        slug, outcome, _, _, _ = refresh([cut, cut])
    noisy = [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert [r.levelname for r in noisy] == ['WARNING']
    assert noisy[0].name == 'podcast.refresh'
    expected = (f'Feed body was cut short ({len(cut)} bytes); used 2 complete item(s), '
                f'holding forced full fetches after a 304 for 30 min')
    assert noisy[0].getMessage() == f'[{slug}] {expected}'
    stored = feeds.db.get_podcast_row(slug)
    assert stored['last_refresh_error'] == expected
    assert 'error page' not in stored['last_refresh_error']
    assert outcome.error == expected
    assert outcome.status == 'parse_failed'
    assert stored['parse_failure_count'] == 1
    assert stored['refresh_failure_count'] == 1


def test_truncation_with_no_complete_items_logs_error(refresh, caplog):
    cut = _HEAD + '<item><title>Epi'
    with caplog.at_level('INFO'):
        slug, outcome, _, _, _ = refresh([cut, cut])
    assert any(r.levelname == 'ERROR' and 'could not be parsed as RSS' in r.getMessage()
               for r in _refresh_logs(caplog, slug))
    assert 'error page' in outcome.error
    assert 'cut short' not in outcome.error
    assert 'error page' in feeds.db.get_podcast_row(slug)['last_refresh_error']


def test_untruncated_unparseable_body_keeps_error_log(refresh, caplog):
    junk = 'Service temporarily unavailable'
    with caplog.at_level('INFO'):
        slug, outcome, _, _, _ = refresh([junk, junk])
    assert any(r.levelname == 'ERROR' and 'could not be parsed as RSS' in r.getMessage()
               for r in _refresh_logs(caplog, slug))
    assert 'error page' in outcome.error
    assert 'error page' in feeds.db.get_podcast_row(slug)['last_refresh_error']
