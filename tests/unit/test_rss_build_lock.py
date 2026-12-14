"""Per-feed served-RSS build lock: an older render must not overwrite a newer one."""
import fcntl
import os
import threading
from unittest.mock import MagicMock

from tests.app_bootstrap import bootstrap

bootstrap('rss_build_lock_test_')

import local_feed_builder  # noqa: E402
import main_app.feeds as mf  # noqa: E402
import recents_feed  # noqa: E402
from database.podcasts import RECENTS_SLUG  # noqa: E402
import storage as storage_mod  # noqa: E402
from storage import Storage  # noqa: E402

# Only bounds the wait when the lock holds the second render back; never a sync point.
GRACE_SECONDS = 0.5


class Interleave:
    """First read blocks until the second render saved (or the grace period ends)."""

    def __init__(self):
        self.state = 'old'
        self.saved = []
        self.first_read = threading.Event()
        self.second_saved = threading.Event()
        self._reads = 0
        self._guard = threading.Lock()

    def read(self):
        with self._guard:
            self._reads += 1
            first = self._reads == 1
        value = self.state
        if first:
            self.first_read.set()
            self.second_saved.wait(GRACE_SECONDS)
        return value

    def save(self, slug, content):
        self.saved.append(content)
        if content == 'new':
            self.second_saved.set()

    def run(self, rebuild):
        first = threading.Thread(target=rebuild)
        first.start()
        assert self.first_read.wait(5)
        self.state = 'new'
        second = threading.Thread(target=rebuild)
        second.start()
        first.join(5)
        second.join(5)
        assert not first.is_alive() and not second.is_alive()
        assert self.saved[-1] == 'new', self.saved


def _fake_db():
    fake = MagicMock()
    fake.get_max_episodes_for_podcast.return_value = 10
    return fake


def test_recents_rebuild_keeps_newer_render(monkeypatch):
    gate = Interleave()
    db = _fake_db()
    db.get_recent_processed_episodes.side_effect = lambda *a, **kw: gate.read()
    monkeypatch.setattr(recents_feed, 'db', db)
    monkeypatch.setattr(Storage, 'save_rss', lambda self, slug, content: gate.save(slug, content))
    monkeypatch.setattr(recents_feed, 'build_recents_feed_xml', lambda podcast, episodes, **kw: episodes)
    monkeypatch.setattr(recents_feed, 'invalidate_episode_lookup_cache', lambda slug: None)
    podcast = {'feed_type': 'recents', 'slug': RECENTS_SLUG, 'created_at': '2026-01-01T00:00:00Z'}
    gate.run(lambda: recents_feed.rebuild_recents_feed(podcast))


def test_local_rebuild_keeps_newer_render(monkeypatch):
    gate = Interleave()
    monkeypatch.setattr(local_feed_builder, 'db', _fake_db())
    monkeypatch.setattr(Storage, 'save_rss', lambda self, slug, content: gate.save(slug, content))
    monkeypatch.setattr(local_feed_builder, '_fetch_local_feed_episodes', lambda *a, **kw: gate.read())
    monkeypatch.setattr(local_feed_builder, 'build_local_feed_xml', lambda podcast, episodes, **kw: episodes)
    monkeypatch.setattr(local_feed_builder, 'invalidate_episode_lookup_cache', lambda slug: None)
    podcast = {'id': 1, 'slug': 'local-a', 'feed_type': 'local'}
    gate.run(lambda: local_feed_builder.rebuild_local_feed('local-a', podcast))


def _subscribed_feed_gate(monkeypatch):
    """Gate whose upstream fetch returns the current content; the render saves what it was handed."""
    gate = Interleave()
    parser = MagicMock()
    parser.fetch_feed.side_effect = lambda *a, **kw: gate.read()
    parser.fetch_feed_conditional.side_effect = lambda *a, **kw: (gate.read(), 'etag', None)
    parser.parse_feed.side_effect = lambda content, **kw: MagicMock(feed={}, entries=[], bozo=False, content=content)
    monkeypatch.setattr(mf, 'rss_parser', parser)
    monkeypatch.setattr(mf, 'db', MagicMock())
    monkeypatch.setattr(mf, 'invalidate_episode_lookup_cache', lambda slug: None)
    monkeypatch.setattr(Storage, 'save_rss', lambda self, slug, content: gate.save(slug, content))
    monkeypatch.setattr(mf, '_render_and_save_served_rss',
                        lambda slug, feed_content, parsed_feed, podcast: mf.storage.save_rss(slug, feed_content))
    return gate


def test_served_rss_rebuild_reads_upstream_under_the_lock(monkeypatch):
    gate = _subscribed_feed_gate(monkeypatch)
    podcast = {'id': 1, 'slug': 'feed-r', 'source_url': 'https://example.com/rss'}
    gate.run(lambda: mf.rebuild_served_rss('feed-r', podcast))


def test_feed_refresh_reads_upstream_under_the_lock(monkeypatch):
    gate = _subscribed_feed_gate(monkeypatch)
    monkeypatch.setattr(mf, 'status_service', MagicMock())
    monkeypatch.setattr(mf, 'pattern_service', MagicMock())
    monkeypatch.setattr(mf, '_discover_and_queue', lambda *a, **kw: (0, 0))
    mf.db.get_podcast_row.return_value = {'id': 1, 'slug': 'feed-f', 'title': 'Example Show', 'etag': None}
    gate.run(lambda: mf.refresh_rss_feed('feed-f', 'https://example.com/rss', force=True, record_failure=False))


def _other_holder_blocked(slug):
    """True when a separate file descriptor cannot take the feed's lock file (a second process)."""
    path = Storage().get_podcast_dir(slug) / '.rss-build.lock'
    fd = os.open(path, os.O_CREAT | os.O_RDWR)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    finally:
        os.close(fd)
    return False


def test_lock_excludes_another_process():
    store = Storage()
    with store.rss_build_lock('feed-xproc'):
        assert _other_holder_blocked('feed-xproc')
    assert not _other_holder_blocked('feed-xproc')


def test_lock_is_per_slug():
    store = Storage()
    with store.rss_build_lock('feed-a'):
        assert not _other_holder_blocked('feed-b')
        with store.rss_build_lock('feed-b'):
            pass


def test_lock_file_is_not_feed_content():
    store = Storage()
    with store.rss_build_lock('feed-c'):
        pass
    _, count = storage_mod._tree_stats(store.get_podcast_dir('feed-c'))
    assert count == 0
