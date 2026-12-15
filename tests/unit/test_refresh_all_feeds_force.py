"""force propagation in refresh_all_feeds.

The /feeds/refresh handler's {"force": true} must reach refresh_rss_feed to bypass the per-feed 30-second
coalesce window, or "Force Refresh All" is a silent no-op for recently refreshed feeds.
"""
import unittest
from unittest.mock import MagicMock, patch

from tests.app_bootstrap import bootstrap

_test_data_dir = bootstrap('refresh_all_force_test_')
from database.episodes import FeedRenderDetails
from main_app.feeds import refresh_all_feeds
import main_app.feeds as _feeds_module


class TestRefreshAllFeedsForce(unittest.TestCase):

    def setUp(self):
        _feeds_module._refresh_coalesce.invalidate()

    @staticmethod
    def _subscribed(slug):
        return {'slug': slug, 'feed_type': 'subscribed',
                'source_url': f'https://example.com/{slug}.rss'}

    @patch('main_app.feeds.db')
    @patch('main_app.feeds.refresh_rss_feed')
    @patch('main_app.feeds.get_feed_map')
    def test_default_call_passes_force_false(self, get_feed_map, refresh_rss_feed, db):
        get_feed_map.return_value = {'pod-a': {'in': 'x'}, 'pod-b': {'in': 'x'}}
        db.get_podcast_feed_urls.return_value = [
            self._subscribed(s) for s in get_feed_map.return_value]
        refresh_rss_feed.return_value = True

        refresh_all_feeds()

        self.assertEqual(refresh_rss_feed.call_count, 2)
        for call in refresh_rss_feed.call_args_list:
            args, kwargs = call
            # Executor invokes positionally: (slug, feed_url, force)
            self.assertEqual(args[2], False)

    @patch('main_app.feeds.db')
    @patch('main_app.feeds.refresh_rss_feed')
    @patch('main_app.feeds.get_feed_map')
    def test_force_true_propagates_to_every_feed(self, get_feed_map, refresh_rss_feed, db):
        get_feed_map.return_value = {'pod-a': {'in': 'x'}, 'pod-b': {'in': 'x'},
                                     'pod-c': {'in': 'x'}}
        db.get_podcast_feed_urls.return_value = [
            self._subscribed(s) for s in get_feed_map.return_value]
        refresh_rss_feed.return_value = True

        refresh_all_feeds(force=True)

        self.assertEqual(refresh_rss_feed.call_count, 3)
        for call in refresh_rss_feed.call_args_list:
            args, kwargs = call
            self.assertEqual(args[2], True)

    @patch('main_app.feeds.db')
    @patch('main_app.feeds.refresh_rss_feed')
    @patch('main_app.feeds.get_feed_map')
    def test_sweep_reads_feed_rows_in_one_query(self, get_feed_map, refresh_rss_feed, db):
        get_feed_map.return_value = {s: {'in': 'x'} for s in ('pod-a', 'pod-b', 'pod-c')}
        db.get_podcast_feed_urls.return_value = [
            self._subscribed(s) for s in get_feed_map.return_value]
        refresh_rss_feed.return_value = True

        refresh_all_feeds()

        db.get_podcast_feed_urls.assert_called_once_with()
        db.get_podcast_row.assert_not_called()
        self.assertEqual(refresh_rss_feed.call_count, 3)


class TestRefreshRSSFeedCoalesceBypass(unittest.TestCase):
    """Regression: force=True must bypass the 30s _refresh_coalesce gate."""

    def setUp(self):
        _feeds_module._refresh_coalesce.invalidate()

    @patch('main_app.feeds.pattern_service')
    @patch('main_app.feeds.status_service')
    @patch('main_app.feeds.storage')
    @patch('main_app.feeds.rss_parser')
    @patch('main_app.feeds.db')
    def test_force_true_runs_even_when_recently_refreshed(
        self, db, rss_parser, status_service, storage, pattern_service
    ):
        from main_app.feeds import refresh_rss_feed

        _feeds_module._refresh_coalesce.set('pod-a', True)

        db.get_podcast_by_slug.return_value = {
            'id': 1, 'feed_url': 'https://example.com/a.rss',
            'etag': '"abc"', 'last_modified': None, 'artwork_cached': True,
        }
        db.get_episodes.return_value = ([], 0)
        rss_parser.fetch_feed_conditional.return_value = (None, '"abc"', None)

        refresh_rss_feed('pod-a', 'https://example.com/a.rss', force=True)

        # Coalesce gate is bypassed -> fetch actually ran.
        # (The function may retry once on 304+no-episodes; that's not what we're testing.)
        self.assertGreaterEqual(rss_parser.fetch_feed_conditional.call_count, 1)
        first_call_kwargs = rss_parser.fetch_feed_conditional.call_args_list[0].kwargs
        self.assertIsNone(first_call_kwargs.get('etag'))
        self.assertIsNone(first_call_kwargs.get('last_modified'))

    @patch('main_app.feeds.pattern_service')
    @patch('main_app.feeds.status_service')
    @patch('main_app.feeds.storage')
    @patch('main_app.feeds.rss_parser')
    @patch('main_app.feeds.db')
    def test_force_false_short_circuits_when_recently_refreshed(
        self, db, rss_parser, status_service, storage, pattern_service
    ):
        from main_app.feeds import refresh_rss_feed

        _feeds_module._refresh_coalesce.set('pod-a', True)

        refresh_rss_feed('pod-a', 'https://example.com/a.rss', force=False)

        rss_parser.fetch_feed_conditional.assert_not_called()

    @patch('main_app.feeds.pattern_service')
    @patch('main_app.feeds.status_service')
    @patch('main_app.feeds.storage')
    @patch('main_app.feeds.rss_parser')
    @patch('main_app.feeds.db')
    def test_force_true_clears_etag_when_upstream_drops_header(
        self, db, rss_parser, status_service, storage, pattern_service
    ):
        """Regression: a force-refresh against an upstream that returns 200 OK
        without ETag/Last-Modified headers must overwrite the stored ETag with
        None, otherwise the next conditional GET sends a stale validator."""
        from main_app.feeds import refresh_rss_feed

        db.get_podcast_by_slug.return_value = {
            'id': 1, 'feed_url': 'https://example.com/a.rss',
            'etag': '"stale-etag"', 'last_modified': None, 'artwork_cached': True,
        }
        db.get_episodes.return_value = ([], 0)
        rss_parser.fetch_feed_conditional.return_value = (
            b'<rss><channel><title>x</title></channel></rss>', None, None,
        )
        mock_parsed = MagicMock()
        mock_parsed.feed = {'title': 'x', 'description': ''}
        mock_parsed.entries = []
        rss_parser.parse_feed.return_value = mock_parsed
        rss_parser.extract_podcast_artwork_url.return_value = None
        rss_parser.extract_podping_declaration.return_value = {
            'uses_podping': None, 'hive_accounts': []}
        db.bulk_upsert_discovered_episodes.return_value = (0, {}, {})
        db.is_auto_process_enabled_for_podcast.return_value = False
        db.is_only_expose_processed_for_podcast.return_value = False
        db.get_episode_statuses_for_podcast.return_value = ({}, {})
        db.get_feed_render_details.return_value = FeedRenderDetails({}, {}, {}, {})

        refresh_rss_feed('pod-a', 'https://example.com/a.rss', force=True)

        # Later calls may record refresh-failure state; assert on the
        # metadata update that carries the validators.
        etag_calls = [c.kwargs for c in db.update_podcast.call_args_list
                      if 'etag' in c.kwargs]
        self.assertTrue(etag_calls)
        self.assertIsNone(etag_calls[-1]['etag'])
        self.assertIsNone(etag_calls[-1]['last_modified_header'])

    @patch('main_app.feeds.pattern_service')
    @patch('main_app.feeds.status_service')
    @patch('main_app.feeds.storage')
    @patch('main_app.feeds.rss_parser')
    @patch('main_app.feeds.db')
    def test_failed_body_does_not_advance_validator_and_can_retry(
        self, db, rss_parser, status_service, storage, pattern_service
    ):
        from main_app.feeds import refresh_rss_feed

        podcast = {
            'id': 1, 'title': 'Podcast', 'etag': '"old"',
            'last_modified_header': None, 'artwork_cached': True,
            'podping_checked_at': '2026-01-01T00:00:00Z',
            'channel_metadata_at': '2026-01-01T00:00:00Z',
        }
        db.get_podcast_row.return_value = podcast
        db.get_episodes.return_value = ([], 1)
        db.get_processed_episodes_for_feed.return_value = []
        db.bulk_upsert_discovered_episodes.side_effect = [
            RuntimeError('database unavailable'), (0, {}, {}),
        ]
        db.is_only_expose_processed_for_podcast.return_value = False
        db.get_episode_statuses_for_podcast.return_value = ({}, {})
        db.get_feed_render_details.return_value = FeedRenderDetails({}, {}, {}, {})
        rss_parser.fetch_feed_conditional.side_effect = [
            (b'<rss/>', '"new"', None), (b'<rss/>', '"new"', None),
        ]
        parsed = MagicMock(feed={}, entries=[], bozo=False)
        rss_parser.parse_feed.return_value = parsed
        rss_parser.extract_episodes.return_value = []
        db.is_auto_process_enabled_for_podcast.return_value = False

        first = refresh_rss_feed('pod-a', 'https://example.com/a.rss')
        second = refresh_rss_feed('pod-a', 'https://example.com/a.rss')

        self.assertFalse(first.success)
        self.assertTrue(second.success)
        self.assertEqual(rss_parser.fetch_feed_conditional.call_count, 2)
        for call in rss_parser.fetch_feed_conditional.call_args_list:
            self.assertEqual(call.kwargs['etag'], '"old"')
        failed_validator_writes = [
            call for call in db.update_podcast.call_args_list
            if call.kwargs.get('etag') == '"new"'
        ]
        self.assertEqual(len(failed_validator_writes), 1)


if __name__ == '__main__':
    unittest.main()


class TestFeedDescriptionLength(unittest.TestCase):
    def setUp(self):
        _feeds_module._refresh_coalesce.invalidate()

    @patch('main_app.feeds.pattern_service')
    @patch('main_app.feeds.status_service')
    @patch('main_app.feeds.storage')
    @patch('main_app.feeds.rss_parser')
    @patch('main_app.feeds.db')
    def test_long_description_is_not_clipped(
        self, db, rss_parser, status_service, storage, pattern_service
    ):
        """#596: a description under the 10k bound is stored in full (the old
        500-char cap showed up as visible truncation on the feed page)."""
        from main_app.feeds import refresh_rss_feed

        long_desc = 'word ' * 400  # 2000 chars, over the old cap
        db.get_podcast_by_slug.return_value = {
            'id': 1, 'feed_url': 'https://example.com/a.rss',
            'etag': None, 'last_modified': None, 'artwork_cached': True,
        }
        db.get_episodes.return_value = ([], 0)
        rss_parser.fetch_feed_conditional.return_value = (
            '<rss/>', None, None)
        parsed = MagicMock()
        parsed.feed = {'description': long_desc, 'title': 'T', 'link': ''}
        parsed.entries = []
        rss_parser.parse_feed.return_value = parsed
        rss_parser.find_channel_element.return_value = None
        rss_parser.resolve_channel_fields.return_value = {
            'title': 'T', 'description': long_desc, 'link': '', 'language': 'en',
            'author': '', 'categories': []}
        rss_parser.extract_podcast_artwork_url.return_value = None
        rss_parser.extract_podping_declaration.return_value = {}

        refresh_rss_feed('pod-a', 'https://example.com/a.rss', force=True)

        self.assertTrue(db.update_podcast.called)
        kwargs = next(c.kwargs for c in db.update_podcast.call_args_list
                      if 'description' in c.kwargs)
        self.assertEqual(kwargs.get('description'), long_desc)
