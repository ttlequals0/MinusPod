"""Audiobookshelf reconcile and tick: eligibility, create/adopt, push, drift, deletes, failures."""
import fcntl
import logging
import os
from datetime import datetime, timedelta, timezone

import pytest

import audiobookshelf_client as ac
import audiobookshelf_sync as sync
from culvert_identity import ensure_identity, reset_identity
from culvert_slug import slug_hash
from culvert_urls import remote_address
from database.settings import registry_current_value
from tests.sync_helpers import RecordingFake, sync_db
from utils.episode_paths import episode_relative_path
from utils.sync_http import Result

BASE = 'https://pods.example.com'
SERVER = 'https://abs.example.com'
TOKEN = 'example-token-value'
ENABLED_AT = '2026-01-01T00:00:00Z'
AFTER, BEFORE = '2026-06-01T00:00:00Z', '2025-12-01T00:00:00Z'
SLUG, OTHER = 'example-podcast', 'other-podcast'
EP1, EP2, EP3 = 'a1b2c3d4e5f6', 'b2c3d4e5f6a1', 'c3d4e5f6a1b2'


@pytest.fixture
def db(tmp_path, monkeypatch):
    yield from sync_db(
        tmp_path, monkeypatch, passphrase='test-pass-abs-sync', base_url=BASE,
        settings={'abs_enabled': 'true', 'abs_server_url': SERVER, 'abs_library_id': 'lib_p',
                  'abs_folder_id': 'fol_1', 'abs_enabled_at': ENABLED_AT},
        secrets={'abs_api_key': TOKEN})


class FakeAbs(RecordingFake):
    """In-memory Audiobookshelf; `fail` maps a function name to a callable(args) -> Result or None."""

    def __init__(self, monkeypatch):
        super().__init__(monkeypatch, ac, (
            'list_podcast_libraries', 'list_library_feed_urls', 'create_podcast', 'get_item_episode_urls',
            'get_queued_download_urls', 'download_episodes', 'update_feed_url', 'update_max_episodes', 'delete_item',
            'get_podcast_for_trim', 'delete_episode'))
        self.items = {}
        self.counter = 0
        self.libraries = [{'id': 'lib_p', 'name': 'Podcasts', 'folders': [{'id': 'fol_1', 'path': '/podcasts'}]}]

    def _list_podcast_libraries(self):
        return Result(True, 200, 'ok', '', self.libraries)

    def _list_library_feed_urls(self, library_id):
        return Result(True, 200, 'ok', '', [{'id': i, 'feedUrl': v['feed_url']} for i, v in self.items.items()])

    def _create_podcast(self, library_id, folder_id, path, metadata, keep=0):
        """Audiobookshelf 3.0.0 starts every podcast with no limit, whatever the request asks for."""
        self.counter += 1
        item_id = f'li_{self.counter}'
        self.items[item_id] = {'feed_url': metadata['feedUrl'], 'episodes': [], 'queued': [], 'path': path, 'keep': 0,
                               'metadata': metadata}
        return Result(True, 200, 'ok', '', item_id)

    def _item(self, item_id):
        return self.items.get(item_id)

    def _get_item_episode_urls(self, item_id):
        item = self._item(item_id)
        return Result(True, 200, 'ok', '', list(item['episodes'])) if item else Result(False, 404, 'not_found', 'x')

    def _get_queued_download_urls(self, item_id):
        item = self._item(item_id)
        return Result(True, 200, 'ok', '', list(item['queued'])) if item else Result(False, 404, 'not_found', 'x')

    def _download_episodes(self, item_id, episodes):
        item = self._item(item_id)
        if not item:
            return Result(False, 404, 'not_found', 'x')
        item['queued'].extend(e['enclosure']['url'] for e in episodes)
        return Result(True, 200, 'ok')

    def _update_feed_url(self, item_id, feed_url):
        item = self._item(item_id)
        if not item:
            return Result(False, 404, 'not_found', 'x')
        item['feed_url'] = feed_url
        return Result(True, 200, 'ok')

    def _update_max_episodes(self, item_id, keep):
        item = self._item(item_id)
        if not item:
            return Result(False, 404, 'not_found', 'x')
        item['keep'] = keep
        return Result(True, 200, 'ok')

    def _delete_item(self, item_id):
        return Result(True, 200, 'ok') if self.items.pop(item_id, None) else Result(False, 404, 'not_found', 'x')

    def _get_podcast_for_trim(self, item_id):
        item = self._item(item_id)
        if not item:
            return Result(False, 404, 'not_found', 'x')
        return Result(True, 200, 'ok', '', {'limit': item['limit'], 'downloading': bool(item['queued']),
                                            'episodes': [dict(e) for e in item['stored']]})

    def _delete_episode(self, item_id, episode_id):
        item = self._item(item_id)
        if not item or episode_id not in stored(self, item_id):
            return Result(False, 404, 'not_found', 'x')
        item['stored'] = [e for e in item['stored'] if e['id'] != episode_id]
        return Result(True, 200, 'ok')

    def pushed_urls(self):
        return [e['enclosure']['url'] for a in self.args('download_episodes') for e in a[1]]


@pytest.fixture
def abs_(monkeypatch):
    return FakeAbs(monkeypatch)


def feed(db, slug=SLUG, feed_type='subscribed', title=None):
    db.create_podcast(slug, f'https://up.example.com/{slug}.xml', title or 'Example Podcast', feed_type=feed_type)


def episode(db, eid, slug=SLUG, processed_at=AFTER, version=0, **extra):
    db.upsert_episode(slug, eid, original_url=f'https://up.example.com/{eid}.mp3', title=f'Episode {eid}',
                      status='processed', processed_file=episode_relative_path(eid, version),
                      processed_at=processed_at, published_at='2026-05-01T00:00:00Z', **extra)
    db.upsert_episode(slug, eid, processed_version=version, **extra)


def url(eid, slug=SLUG, version=0, key=None):
    suffix = f'-v{version}' if version else ''
    return f'{BASE}/episodes/{slug}/{eid}{suffix}.mp3' + (f'?key={key}' if key else '')


def test_off_reads_settings_only_and_makes_no_calls(db, abs_, monkeypatch):
    db.set_setting('abs_enabled', 'false', is_default=False)
    feed(db)
    episode(db, EP1)
    seen = []
    monkeypatch.setattr(db, 'abs_candidate_episodes', lambda *a: seen.append(a) or [])
    monkeypatch.setattr(db, 'abs_podcast_rows', lambda: seen.append('rows') or [])
    sync.audiobookshelf_tick(db)
    assert seen == [] and abs_.calls == []
    assert sync.status(db)['state'] == 'off'


def test_enabled_with_nothing_eligible_makes_zero_http_calls(db, abs_):
    feed(db)
    outcome = sync.reconcile(db)
    assert outcome['ran'] and outcome['ok'] and abs_.calls == []
    assert db.get_setting('abs_last_success_at')


def test_first_episode_creates_the_podcast_and_pushes_it(db, abs_):
    feed(db)
    episode(db, EP1)
    outcome = sync.reconcile(db)
    assert outcome['created'] == 1 and outcome['pushed'] == 1
    item_id, item = next(iter(abs_.items.items()))
    assert item['path'] == '/podcasts/Example Podcast' and item['feed_url'] == f'{BASE}/{SLUG}'
    assert abs_.pushed_urls() == [url(EP1)]
    sent = abs_.args('download_episodes')[0][1][0]
    assert sent['enclosure']['type'] == 'audio/mpeg' and sent['publishedAt'] > 0
    assert [r['library_item_id'] for r in db.abs_podcast_rows()] == [item_id]
    assert db.abs_counts() == {'podcasts': 1, 'episodes': 1}
    sync.reconcile(db)
    assert len(abs_.pushed_urls()) == 1


def test_create_request_has_auto_download_and_the_keep_setting(db, abs_, monkeypatch):
    db.set_setting('abs_max_episodes_to_keep', '12', is_default=False)
    feed(db)
    episode(db, EP1)
    captured = []
    real = ac.create_podcast
    monkeypatch.setattr(ac, 'create_podcast', lambda *a: captured.append(a) or real(*a))
    sync.reconcile(db)
    assert captured[0][6] == 12 and captured[0][3] == 'fol_1' and captured[0][4].startswith('/podcasts/')


def test_existing_item_with_the_same_feed_url_is_adopted(db, abs_):
    feed(db)
    episode(db, EP1)
    abs_.items['li_old'] = {'feed_url': f'{BASE}/{SLUG}/?key=stale', 'episodes': [], 'queued': []}
    outcome = sync.reconcile(db)
    assert outcome['created'] == 0 and 'create_podcast' not in abs_.names()
    assert db.abs_podcast_rows()[0]['library_item_id'] == 'li_old'
    assert abs_.pushed_urls() == [url(EP1)]


def test_directory_name_falls_back_to_slug_and_strips_unsafe_characters():
    assert sync.directory_name('A/B: "C"?', SLUG) == 'A B C'
    assert sync.directory_name('  ..  ', SLUG) == SLUG
    assert sync.directory_name(None, SLUG) == SLUG
    assert len(sync.directory_name('x' * 300, SLUG)) <= sync.DIR_NAME_MAX


def test_directory_clash_retries_with_the_slug(db, abs_):
    feed(db)
    episode(db, EP1)
    first = {'done': False}

    def clash(args):
        if not first['done']:
            first['done'] = True
            return Result(False, 400, 'bad_request', 'x')
    abs_.fail['create_podcast'] = clash
    sync.reconcile(db)
    assert abs_.items['li_1']['path'] == f'/podcasts/Example Podcast ({SLUG})'


def test_episodes_finished_before_the_enable_time_are_never_pushed(db, abs_):
    feed(db)
    episode(db, EP1, processed_at=BEFORE)
    sync.reconcile(db)
    assert abs_.calls == [] and db.abs_counts() == {'podcasts': 0, 'episodes': 0}


def test_held_and_audio_removed_episodes_wait_then_push_once_servable(db, abs_):
    feed(db)
    episode(db, EP1, approval_pending_at='2026-06-02T00:00:00Z')
    episode(db, EP2)
    db.get_connection().execute("UPDATE episodes SET processed_file = NULL WHERE episode_id = ?", (EP2,))
    db.get_connection().commit()
    sync.reconcile(db)
    assert abs_.calls == []
    db.get_connection().execute("UPDATE episodes SET approval_pending_at = NULL WHERE episode_id = ?", (EP1,))
    db.get_connection().commit()
    sync.reconcile(db)
    assert abs_.pushed_urls() == [url(EP1)]


def test_episode_whose_stored_path_does_not_prove_publication_is_skipped(db, abs_):
    feed(db)
    episode(db, EP1)
    db.get_connection().execute("UPDATE episodes SET processed_file = 'episodes/other.mp3'")
    db.get_connection().commit()
    sync.reconcile(db)
    assert abs_.calls == []


def test_episode_already_in_audiobookshelf_or_its_queue_is_recorded_not_posted(db, abs_):
    feed(db)
    for eid in (EP1, EP2, EP3):
        episode(db, eid)
    abs_.items['li_old'] = {'feed_url': f'{BASE}/{SLUG}', 'queued': [f'https://x.example.com/episodes/{SLUG}/{EP2}.mp3?key=k'],
                            'episodes': [f'https://other.example.com/episodes/{SLUG}/{EP1}.mp3']}
    sync.reconcile(db)
    assert abs_.pushed_urls() == [url(EP3)]
    assert db.abs_counts()['episodes'] == 3


def test_versioned_enclosure_matches_the_episode(db, abs_):
    feed(db)
    episode(db, EP1, version=2)
    abs_.items['li_old'] = {'feed_url': f'{BASE}/{SLUG}', 'queued': [], 'episodes': [url(EP1, version=2, key='k')]}
    sync.reconcile(db)
    assert abs_.pushed_urls() == [] and db.abs_counts()['episodes'] == 1


def test_versioned_episode_is_pushed_with_its_published_version_and_the_feed_key(db, abs_):
    db.set_setting('feed_auth_enabled', 'true', is_default=False)
    db.set_setting('feed_auth_key', 'KEYSECRET', is_default=False)
    feed(db)
    episode(db, EP1, version=2)
    sync.reconcile(db)
    assert abs_.pushed_urls() == [url(EP1, version=2, key='KEYSECRET')]
    assert next(iter(abs_.items.values()))['feed_url'] == f'{BASE}/{SLUG}?key=KEYSECRET'


def test_episode_deleted_in_audiobookshelf_is_not_pushed_again(db, abs_):
    feed(db)
    episode(db, EP1)
    sync.reconcile(db)
    abs_.items['li_1']['episodes'] = []
    abs_.items['li_1']['queued'] = []
    episode(db, EP2)
    sync.reconcile(db)
    assert abs_.pushed_urls() == [url(EP1), url(EP2)]


def test_opted_out_feed_and_disabled_kind_are_skipped(db, abs_):
    feed(db)
    feed(db, OTHER, feed_type='local')
    episode(db, EP1)
    episode(db, EP2, slug=OTHER)
    db.update_podcast(SLUG, abs_sync_excluded=1)
    sync.reconcile(db)
    assert abs_.calls == []
    db.update_podcast(SLUG, abs_sync_excluded=0)
    sync.reconcile(db)
    assert abs_.pushed_urls() == [url(EP1)]
    db.set_setting('abs_sync_local', 'true', is_default=False)
    sync.reconcile(db)
    assert url(EP2, slug=OTHER) in abs_.pushed_urls()


def test_feed_url_change_is_rewritten_once_and_then_costs_nothing(db, abs_):
    feed(db)
    episode(db, EP1)
    sync.reconcile(db)
    db.set_setting('feed_auth_enabled', 'true', is_default=False)
    db.set_setting('feed_auth_key', 'KEYSECRET', is_default=False)
    abs_.calls.clear()
    outcome = sync.reconcile(db)
    assert abs_.names() == ['update_feed_url'] and outcome['updated'] == 1
    assert abs_.items['li_1']['feed_url'] == f'{BASE}/{SLUG}?key=KEYSECRET'
    abs_.calls.clear()
    sync.reconcile(db)
    assert abs_.calls == []


def test_base_url_change_rewrites_the_feed_url(db, abs_, monkeypatch):
    feed(db)
    episode(db, EP1)
    sync.reconcile(db)
    monkeypatch.setenv('BASE_URL', 'https://moved.example.com')
    sync.reconcile(db)
    assert abs_.items['li_1']['feed_url'] == f'https://moved.example.com/{SLUG}'


def test_deleted_feed_is_left_alone_by_default(db, abs_):
    feed(db)
    episode(db, EP1)
    sync.reconcile(db)
    db.delete_podcast(SLUG)
    abs_.calls.clear()
    sync.reconcile(db)
    assert abs_.calls == [] and 'li_1' in abs_.items
    assert db.abs_counts() == {'podcasts': 0, 'episodes': 0}


def test_deleted_feed_removes_the_item_when_asked(db, abs_):
    db.set_setting('abs_remove_on_delete', 'true', is_default=False)
    feed(db)
    episode(db, EP1)
    sync.reconcile(db)
    db.delete_podcast(SLUG)
    outcome = sync.reconcile(db)
    assert outcome['removed'] == 1 and 'li_1' not in abs_.items
    assert db.abs_counts() == {'podcasts': 0, 'episodes': 0}


def _delete_after_sync(db, abs_, *, excluded, remove):
    db.set_setting('abs_remove_on_delete', 'true' if remove else 'false', is_default=False)
    feed(db)
    episode(db, EP1)
    sync.reconcile(db)
    if excluded:
        db.update_podcast(SLUG, abs_sync_excluded=1)
    db.delete_podcast(SLUG)
    abs_.calls.clear()
    return sync.reconcile(db)


def test_deleted_excluded_feed_keeps_its_item_even_when_removal_is_on(db, abs_):
    outcome = _delete_after_sync(db, abs_, excluded=True, remove=True)
    assert outcome['removed'] == 0 and abs_.calls == [] and 'li_1' in abs_.items
    assert db.abs_podcast_rows() == [] and db.abs_counts() == {'podcasts': 0, 'episodes': 0}


def test_deleted_excluded_feed_row_is_gone_before_any_pass_runs(db, abs_):
    feed(db)
    episode(db, EP1)
    sync.reconcile(db)
    db.update_podcast(SLUG, abs_sync_excluded=1)
    db.delete_podcast(SLUG)
    assert db.abs_counts() == {'podcasts': 0, 'episodes': 0}


def test_deleted_feed_that_is_not_excluded_still_removes_the_item(db, abs_):
    outcome = _delete_after_sync(db, abs_, excluded=False, remove=True)
    assert outcome['removed'] == 1 and [c[0] for c in abs_.calls] == ['delete_item'] and 'li_1' not in abs_.items


def test_deleted_excluded_feed_with_removal_off_does_nothing(db, abs_):
    outcome = _delete_after_sync(db, abs_, excluded=True, remove=False)
    assert outcome['removed'] == 0 and abs_.calls == [] and 'li_1' in abs_.items


def test_deleted_feed_whose_item_is_already_gone_counts_as_done(db, abs_):
    db.set_setting('abs_remove_on_delete', 'true', is_default=False)
    feed(db)
    episode(db, EP1)
    sync.reconcile(db)
    abs_.items.clear()
    db.delete_podcast(SLUG)
    assert sync.reconcile(db)['ok'] and db.abs_podcast_rows() == []


def test_opted_out_feed_keeps_its_rows(db, abs_):
    feed(db)
    episode(db, EP1)
    sync.reconcile(db)
    db.update_podcast(SLUG, abs_sync_excluded=1)
    sync.reconcile(db)
    assert db.abs_counts()['podcasts'] == 1


def test_library_item_deleted_in_audiobookshelf_is_recreated_in_the_same_pass(db, abs_):
    feed(db)
    episode(db, EP1)
    sync.reconcile(db)
    abs_.items.clear()
    episode(db, EP2)
    out = sync.reconcile(db)
    assert (out['ok'], out['created'], out['pushed']) == (True, 1, 1)
    assert db.abs_podcast_rows()[0]['library_item_id'] == 'li_2'
    assert abs_.pushed_urls() == [url(EP1), url(EP2)]
    assert db.abs_counts()['episodes'] == 2
    assert sync.reconcile(db)['pushed'] == 0
    assert abs_.pushed_urls() == [url(EP1), url(EP2)]


def test_recreate_after_an_earlier_batch_counts_each_episode_once(db, abs_, monkeypatch):
    monkeypatch.setattr(sync, 'PUSH_BATCH', 1)
    feed(db)
    episode(db, EP1)
    sync.reconcile(db)
    episode(db, EP2)
    episode(db, EP3)
    real = abs_._download_episodes

    def vanish_on_second_batch(item_id, episodes):
        if len(abs_.args('download_episodes')) == 2 and item_id == 'li_1':
            abs_.items.pop('li_1')
        return real(item_id, episodes)

    abs_._download_episodes = vanish_on_second_batch
    out = sync.reconcile(db)
    assert (out['ok'], out['created'], out['pushed']) == (True, 1, 2)
    assert db.abs_counts()['episodes'] == 3
    assert sorted(abs_.items['li_2']['queued']) == sorted([url(EP2), url(EP3)])


def test_recreated_item_that_is_also_gone_does_not_loop(db, abs_, monkeypatch):
    feed(db)
    episode(db, EP1)
    sync.reconcile(db)
    abs_.items.clear()
    episode(db, EP2)
    monkeypatch.setattr(ac, 'get_item_episode_urls', lambda *a, **k: Result(False, 404, 'not_found', 'x'))
    out = sync.reconcile(db)
    assert out['ok'] is False
    assert out['created'] == 1 and out['pushed'] == 0
    assert len(abs_.args('create_podcast')) == 2
    assert db.abs_podcast_rows() == []
    assert db.abs_counts()['episodes'] == 1


def test_one_feed_failing_does_not_block_another(db, abs_):
    feed(db)
    feed(db, OTHER, title='Other Podcast')
    episode(db, EP1)
    episode(db, EP2, slug=OTHER)
    abs_.fail['get_item_episode_urls'] = lambda a: Result(False, 500, 'retry', 'HTTP 500') if a[0] == 'li_1' else None
    outcome = sync.reconcile(db)
    assert not outcome['ok'] and outcome['detail'].startswith('server_unreachable:')
    assert abs_.pushed_urls() == [url(EP2, slug=OTHER)] or abs_.pushed_urls() == [url(EP1)]
    assert db.get_setting('abs_last_error') and db.get_setting('abs_next_attempt_at')
    assert db.get_setting_int('abs_attempts') == 1


def test_auth_error_stops_retries_until_settings_change(db, abs_):
    feed(db)
    episode(db, EP1)
    abs_.fail['list_library_feed_urls'] = lambda a: Result(False, 403, 'auth', 'admin')
    sync.audiobookshelf_tick(db)
    assert db.get_setting('abs_last_error') == 'token_refused'
    assert db.get_setting('abs_next_attempt_at') is None
    abs_.calls.clear()
    sync.audiobookshelf_tick(db)
    assert abs_.calls == []
    for key in ('abs_last_error', 'abs_attempts'):
        db.clear_setting(key)
    abs_.fail.clear()
    sync.audiobookshelf_tick(db)
    assert abs_.pushed_urls() == [url(EP1)]


def test_network_failure_backs_off_and_the_tick_waits(db, abs_):
    feed(db)
    episode(db, EP1)
    abs_.fail['list_library_feed_urls'] = lambda a: Result(False, None, 'retry', 'request failed')
    sync.audiobookshelf_tick(db)
    first = db.get_setting('abs_next_attempt_at')
    assert db.get_setting_int('abs_attempts') == 1 and first
    abs_.calls.clear()
    sync.audiobookshelf_tick(db)
    assert abs_.calls == []
    db.set_setting('abs_next_attempt_at', (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat(), is_default=False)
    sync.audiobookshelf_tick(db)
    assert db.get_setting_int('abs_attempts') == 2 and abs_.calls
    abs_.fail.clear()
    outcome = sync.reconcile(db)
    assert outcome['ok'] and db.get_setting_int('abs_attempts') == 0
    assert db.get_setting('abs_next_attempt_at') is None and db.get_setting('abs_last_error') is None


def test_lock_contention_returns_already_running(db, abs_, tmp_path):
    fd = os.open(tmp_path / sync.LOCK_NAME, os.O_CREAT | os.O_RDWR, 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX)
    try:
        assert sync.reconcile(db)['detail'] == 'already running'
    finally:
        os.close(fd)


def test_unreadable_token_makes_no_calls_and_blocks(db, abs_, monkeypatch):
    feed(db)
    episode(db, EP1)
    monkeypatch.setattr(db, 'get_secret', lambda key: None)
    outcome = sync.reconcile(db)
    assert outcome['detail'] == 'token_unreadable' and abs_.calls == []
    assert sync.status(db)['state'] == 'blocked' and sync.status(db)['blockedReason'] == 'token_unreadable'


def test_missing_base_url_or_configuration_blocks(db, abs_, monkeypatch):
    feed(db)
    episode(db, EP1)
    monkeypatch.delenv('BASE_URL')
    db.set_setting('base_url', '', is_default=False)
    assert sync.status(db)['blockedReason'] == 'base_url_unset'
    assert sync.reconcile(db)['detail'] == 'base_url_unset'
    monkeypatch.setenv('BASE_URL', BASE)
    db.set_setting('abs_library_id', '', is_default=False)
    assert sync.status(db)['blockedReason'] == 'not_configured'


def test_enable_time_missing_is_stamped_and_pushes_nothing(db, abs_):
    db.clear_setting('abs_enabled_at')
    feed(db)
    episode(db, EP1)
    sync.reconcile(db)
    assert db.get_setting('abs_enabled_at') and abs_.calls == []


def test_changing_server_or_library_forgets_what_was_handed_over(db, abs_):
    feed(db)
    episode(db, EP1)
    sync.reconcile(db)
    db.set_setting('abs_library_id', 'lib_q', is_default=False)
    abs_.libraries = [{'id': 'lib_q', 'name': 'Q', 'folders': [{'id': 'fol_1', 'path': '/q'}]}]
    sync.reconcile(db)
    assert [r['library_id'] for r in db.abs_podcast_rows()] == ['lib_q']
    assert abs_.names().count('list_library_feed_urls') == 2  # listed again for the new library
    assert db.abs_counts() == {'podcasts': 1, 'episodes': 1}


def test_missing_folder_stops_the_pass(db, abs_):
    abs_.libraries = []
    feed(db)
    episode(db, EP1)
    assert sync.reconcile(db)['detail'] == 'library_missing'
    assert db.get_setting('abs_last_error') == 'library_missing'


def test_no_token_or_feed_key_reaches_the_error_or_the_logs(db, abs_, caplog):
    caplog.set_level(logging.DEBUG)
    db.set_setting('feed_auth_enabled', 'true', is_default=False)
    db.set_setting('feed_auth_key', 'KEYSECRET', is_default=False)
    feed(db)
    episode(db, EP1)
    abs_.fail['download_episodes'] = lambda a: Result(False, 500, 'retry', f'HTTP 500 {TOKEN} KEYSECRET')
    sync.reconcile(db)
    stored = db.get_setting('abs_last_error') or ''
    assert stored and TOKEN not in stored and 'KEYSECRET' not in stored
    assert TOKEN not in caplog.text and 'KEYSECRET' not in caplog.text


@pytest.mark.parametrize('raw,expected', [
    ('https://x.example.com/episodes/example-podcast/a1b2c3d4e5f6.mp3?key=k', ('example-podcast', 'a1b2c3d4e5f6')),
    ('https://x.example.com/episodes/example-podcast/a1b2c3d4e5f6-v12.mp3', ('example-podcast', 'a1b2c3d4e5f6')),
    ('https://x.example.com/other/a1b2c3d4e5f6.mp3', None),
])
def test_episode_key(raw, expected):
    assert sync.episode_key(raw) == expected


class _Storage:
    def __init__(self, has):
        self.has = has

    def has_artwork(self, slug):
        return self.has

    def artwork_version(self, slug, row=None):
        return 'v7'


def test_create_sends_the_cover_url_only_when_the_feed_has_artwork(db, abs_, monkeypatch):
    monkeypatch.setattr(sync, 'storage', _Storage(True))
    feed(db)
    episode(db, EP1)
    sync.reconcile(db)
    assert abs_.items['li_1']['metadata']['imageUrl'] == f'{BASE}/{SLUG}/cover-minuspod-v7.jpg'


def test_create_sends_the_cover_url_with_the_feed_key(db, abs_, monkeypatch):
    monkeypatch.setattr(sync, 'storage', _Storage(True))
    db.set_setting('feed_auth_enabled', 'true', is_default=False)
    db.set_setting('feed_auth_key', 'KEYSECRET', is_default=False)
    feed(db)
    episode(db, EP1)
    sync.reconcile(db)
    assert abs_.items['li_1']['metadata']['imageUrl'] == f'{BASE}/{SLUG}/cover-minuspod-v7-KEYSECRET.jpg'


def test_create_omits_the_cover_url_without_artwork(db, abs_, monkeypatch):
    monkeypatch.setattr(sync, 'storage', _Storage(False))
    feed(db)
    episode(db, EP1)
    sync.reconcile(db)
    assert 'imageUrl' not in abs_.items['li_1']['metadata']


def test_recents_has_no_switch_and_is_never_synced(db, abs_):
    assert set(sync.KIND_SWITCHES) == {'subscribed', 'youtube', 'local'}
    feed(db, 'recents-feed', feed_type='recents')
    episode(db, EP1, slug='recents-feed')
    sync.reconcile(db)
    assert abs_.calls == []


def test_library_list_is_fetched_once_per_pass_for_every_new_feed(db, abs_):
    feed(db)
    feed(db, OTHER, title='Other Podcast')
    episode(db, EP1)
    episode(db, EP2, slug=OTHER)
    sync.reconcile(db)
    assert abs_.names().count('list_library_feed_urls') == 1
    assert abs_.names().count('create_podcast') == 2


class _Counting:
    """Counts what the idle tick touches: queries, secret reads, lock opens and the pass object."""

    def __init__(self, db, monkeypatch):
        self.queries = 0
        self.secrets = 0
        self.locks = 0
        self.passes = 0
        real_get_secret = db.get_secret
        monkeypatch.setattr(db, 'get_secret', lambda key: (setattr(self, 'secrets', self.secrets + 1), real_get_secret(key))[1])
        monkeypatch.setattr(sync, 'run_exclusive', lambda *a, **k: setattr(self, 'locks', self.locks + 1))
        real_pass = sync._Pass
        monkeypatch.setattr(sync, '_Pass', lambda *a: setattr(self, 'passes', self.passes + 1) or real_pass(*a))
        for name in ('abs_settings', 'abs_podcast_rows', 'abs_candidate_episodes'):
            real = getattr(db, name)
            monkeypatch.setattr(db, name, self._count(real))

    def _count(self, real):
        def call(*args):
            self.queries += 1
            return real(*args)
        return call


def test_off_tick_costs_one_settings_read_and_nothing_else(db, abs_, monkeypatch):
    db.set_setting('abs_enabled', 'false', is_default=False)
    seen = _Counting(db, monkeypatch)
    sync.audiobookshelf_tick(db)
    assert (seen.queries, seen.secrets, seen.locks, seen.passes) == (1, 0, 0, 0)


def test_idle_tick_reads_settings_once_and_skips_the_key_lock_and_pass(db, abs_, monkeypatch):
    feed(db)
    sync.reconcile(db)
    seen = _Counting(db, monkeypatch)
    sync.audiobookshelf_tick(db)
    # One settings read, one podcast-row query and one candidate query.
    assert seen.queries == 3 and (seen.secrets, seen.locks, seen.passes) == (0, 0, 0)
    assert abs_.calls == []


def test_idle_tick_writes_nothing_once_the_first_pass_is_recorded(db, abs_, monkeypatch):
    feed(db)
    sync.reconcile(db)
    stamp = db.get_setting('abs_last_success_at')
    writes = []
    real_set = db.set_setting
    monkeypatch.setattr(db, 'set_setting', lambda *a, **k: writes.append(a) or real_set(*a, **k))
    sync.audiobookshelf_tick(db)
    assert writes == [] and db.get_setting('abs_last_success_at') == stamp


def test_tick_with_work_takes_the_lock(db, abs_, monkeypatch):
    feed(db)
    episode(db, EP1)
    seen = _Counting(db, monkeypatch)
    sync.audiobookshelf_tick(db)
    assert seen.locks == 1


# ---- episode limit on existing podcasts ----

def limit(db, keep, update=True):
    db.set_setting('abs_max_episodes_to_keep', str(keep), is_default=False)
    db.set_setting('abs_update_max_episodes', 'true' if update else 'false', is_default=False)


def synced(db, abs_, slug=SLUG, eid=EP1, **kwargs):
    """A feed with one episode handed over; returns its item id and forgets the calls made so far."""
    feed(db, slug, **kwargs)
    episode(db, eid, slug=slug)
    assert sync.reconcile(db)['ok']
    abs_.calls.clear()
    return next(r['library_item_id'] for r in db.abs_podcast_rows() if r['slug'] == slug)


def applied(db, slug=SLUG):
    return next(r['max_episodes_to_keep'] for r in db.abs_podcast_rows() if r['slug'] == slug)


def test_a_changed_limit_is_not_sent_while_the_switch_is_off(db, abs_):
    synced(db, abs_)
    limit(db, 5, update=False)
    outcome = sync.reconcile(db)
    assert abs_.calls == [] and outcome['updated'] == 0 and applied(db) is None


def test_turning_the_switch_on_sends_the_limit_once_to_a_created_podcast(db, abs_):
    limit(db, 5, update=False)
    item_id = synced(db, abs_)
    assert abs_.items[item_id]['keep'] == 0
    limit(db, 5)
    outcome = sync.reconcile(db)
    assert abs_.calls == [('update_max_episodes', (item_id, 5))] and outcome['updated'] == 1
    assert abs_.items[item_id]['keep'] == 5 and applied(db) == 5
    abs_.calls.clear()
    assert sync.reconcile(db)['updated'] == 0 and abs_.calls == []


def test_a_podcast_created_while_the_switch_is_on_gets_the_limit_on_the_next_pass(db, abs_):
    limit(db, 5)
    item_id = synced(db, abs_)
    sync.reconcile(db)
    assert abs_.calls == [('update_max_episodes', (item_id, 5))]
    abs_.calls.clear()
    sync.reconcile(db)
    assert abs_.calls == []


def test_an_adopted_podcast_gets_the_limit(db, abs_):
    abs_.items['li_old'] = {'feed_url': f'{BASE}/{SLUG}', 'episodes': [], 'queued': [], 'keep': 40}
    limit(db, 5)
    assert synced(db, abs_) == 'li_old' and abs_.items['li_old']['keep'] == 40
    sync.reconcile(db)
    assert abs_.calls == [('update_max_episodes', ('li_old', 5))] and abs_.items['li_old']['keep'] == 5


def test_a_changed_limit_is_sent_and_zero_removes_it(db, abs_):
    item_id = synced(db, abs_)
    for keep in (5, 8, 0):
        limit(db, keep)
        abs_.calls.clear()
        assert sync.reconcile(db)['updated'] == 1
        assert abs_.calls == [('update_max_episodes', (item_id, keep))] and applied(db) == keep
    abs_.calls.clear()
    sync.reconcile(db)
    assert abs_.calls == []


def test_a_limit_set_in_audiobookshelf_stays_until_the_number_changes(db, abs_):
    item_id = synced(db, abs_)
    limit(db, 5)
    sync.reconcile(db)
    abs_.items[item_id]['keep'] = 99
    abs_.calls.clear()
    sync.reconcile(db)
    assert abs_.calls == [] and abs_.items[item_id]['keep'] == 99
    limit(db, 6)
    sync.reconcile(db)
    assert abs_.items[item_id]['keep'] == 6


def test_a_number_changed_while_the_switch_was_off_is_sent_when_it_is_on_again(db, abs_):
    item_id = synced(db, abs_)
    limit(db, 5)
    sync.reconcile(db)
    abs_.calls.clear()
    limit(db, 5, update=False)
    sync.reconcile(db)
    limit(db, 5)
    sync.reconcile(db)
    assert abs_.calls == []
    limit(db, 8, update=False)
    sync.reconcile(db)
    assert abs_.calls == []
    limit(db, 8)
    sync.reconcile(db)
    assert abs_.calls == [('update_max_episodes', (item_id, 8))]


def test_feeds_that_are_not_synced_keep_their_limit_until_they_are(db, abs_):
    excluded = synced(db, abs_)
    db.set_setting('abs_sync_local', 'true', is_default=False)
    unticked = synced(db, abs_, slug=OTHER, eid=EP2, feed_type='local')
    db.update_podcast(SLUG, abs_sync_excluded=1)
    db.set_setting('abs_sync_local', 'false', is_default=False)
    limit(db, 5)
    outcome = sync.reconcile(db)
    assert outcome['ok'] and abs_.calls == []
    db.update_podcast(SLUG, abs_sync_excluded=0)
    db.set_setting('abs_sync_local', 'true', is_default=False)
    sync.reconcile(db)
    assert sorted(abs_.args('update_max_episodes')) == sorted([(excluded, 5), (unticked, 5)])


def test_a_feed_waiting_for_deletion_is_not_sent_the_limit(db, abs_):
    synced(db, abs_)
    conn = db.get_connection()
    conn.execute("UPDATE podcasts SET deletion_requested_at = '2026-06-02T00:00:00Z' WHERE slug = ?", (SLUG,))
    conn.commit()
    limit(db, 5)
    sync.reconcile(db)
    assert abs_.calls == []


def test_a_limit_update_for_a_vanished_item_forgets_it_and_the_next_episode_recreates_it(db, abs_):
    synced(db, abs_)
    abs_.items.clear()
    limit(db, 5)
    outcome = sync.reconcile(db)
    assert outcome['ok'] and outcome['updated'] == 0 and db.abs_podcast_rows() == []
    assert db.abs_counts()['episodes'] == 1
    abs_.calls.clear()
    sync.reconcile(db)
    assert abs_.calls == []
    episode(db, EP2)
    assert sync.reconcile(db)['created'] == 1
    sync.reconcile(db)
    assert abs_.items['li_2']['keep'] == 5


def test_a_failed_limit_update_is_retried_and_does_not_block_other_feeds(db, abs_):
    first = synced(db, abs_)
    second = synced(db, abs_, slug=OTHER, eid=EP2, title='Other Podcast')
    limit(db, 5)
    abs_.fail['update_max_episodes'] = lambda a: Result(False, 500, 'retry', 'HTTP 500') if a[0] == first else None
    sync.audiobookshelf_tick(db)
    assert db.get_setting('abs_last_error') == f'server_unreachable:{SLUG}' and db.get_setting('abs_next_attempt_at')
    assert (applied(db), applied(db, OTHER)) == (None, 5) and abs_.items[second]['keep'] == 5
    abs_.calls.clear()
    sync.audiobookshelf_tick(db)
    assert abs_.calls == []
    abs_.fail.clear()
    db.set_setting('abs_next_attempt_at', (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat(), is_default=False)
    sync.audiobookshelf_tick(db)
    assert abs_.calls == [('update_max_episodes', (first, 5))] and applied(db) == 5
    assert db.get_setting('abs_last_error') is None


def test_an_auth_error_on_a_limit_update_stops_the_pass(db, abs_):
    synced(db, abs_)
    synced(db, abs_, slug=OTHER, eid=EP2, title='Other Podcast')
    limit(db, 5)
    abs_.fail['update_max_episodes'] = lambda a: Result(False, 403, 'auth', 'admin')
    assert sync.reconcile(db)['detail'] == 'token_refused'
    assert abs_.names() == ['update_max_episodes'] and db.get_setting('abs_next_attempt_at') is None


def test_a_feed_url_and_a_limit_that_are_both_due_count_as_one_updated_podcast(db, abs_, monkeypatch):
    item_id = synced(db, abs_)
    monkeypatch.setenv('BASE_URL', 'https://moved.example.com')
    limit(db, 5)
    outcome = sync.reconcile(db)
    assert abs_.names() == ['update_feed_url', 'update_max_episodes'] and outcome['updated'] == 1
    assert abs_.items[item_id]['feed_url'] == f'https://moved.example.com/{SLUG}' and abs_.items[item_id]['keep'] == 5
    abs_.calls.clear()
    sync.reconcile(db)
    assert abs_.calls == []


def test_a_limit_that_fails_after_the_feed_url_was_fixed_is_the_only_thing_retried(db, abs_, monkeypatch):
    item_id = synced(db, abs_)
    monkeypatch.setenv('BASE_URL', 'https://moved.example.com')
    limit(db, 5)
    abs_.fail['update_max_episodes'] = lambda a: Result(False, 500, 'retry', 'HTTP 500')
    outcome = sync.reconcile(db)
    assert not outcome['ok'] and outcome['updated'] == 1
    abs_.fail.clear()
    abs_.calls.clear()
    sync.reconcile(db)
    assert abs_.calls == [('update_max_episodes', (item_id, 5))]


def test_a_vanished_item_gets_no_limit_request_after_its_feed_url_request(db, abs_, monkeypatch):
    synced(db, abs_)
    abs_.items.clear()
    monkeypatch.setenv('BASE_URL', 'https://moved.example.com')
    limit(db, 5)
    assert sync.reconcile(db)['ok']
    assert abs_.names() == ['update_feed_url'] and db.abs_podcast_rows() == []


# ---- address: local or remote (Culvert) ----

KEY = 'k' * 64


def culvert_on(db):
    db.set_setting('feed_auth_enabled', 'true', is_default=False)
    db.set_setting('feed_auth_key', KEY, is_default=False)
    ensure_identity(db)
    db.set_setting('culvert_enabled', 'true', is_default=False)
    return remote_address(db)


def remote_feed(address, slug=SLUG):
    return f'{address.base}/{slug_hash(address.slug_key, slug)}?key={KEY}'


def remote_episode(address, eid, slug=SLUG):
    return f'{address.base}/episodes/{slug_hash(address.slug_key, slug)}/{eid}.mp3?key={KEY}'


def test_the_address_setting_defaults_to_local(db):
    assert registry_current_value(db, 'abs_address') == 'local'
    assert sync.status(db)['warning'] is None


def test_a_remote_target_creates_and_pushes_with_hashed_remote_urls(db, abs_):
    address = culvert_on(db)
    db.set_setting('abs_address', 'remote', is_default=False)
    feed(db)
    episode(db, EP1)
    assert sync.reconcile(db)['ok']
    item = next(iter(abs_.items.values()))
    assert item['feed_url'] == remote_feed(address)
    assert abs_.pushed_urls() == [remote_episode(address, EP1)]
    assert SLUG not in item['feed_url'] and SLUG not in abs_.pushed_urls()[0]
    assert BASE not in item['feed_url']


def test_a_remote_target_needs_no_public_local_address(db, abs_, monkeypatch):
    culvert_on(db)
    db.set_setting('abs_address', 'remote', is_default=False)
    monkeypatch.delenv('BASE_URL')
    feed(db)
    episode(db, EP1)
    assert sync.status(db)['blockedReason'] is None
    assert sync.reconcile(db)['ok'] and abs_.pushed_urls()


def test_changing_the_address_setting_fixes_the_feed_url_of_existing_items(db, abs_):
    address = culvert_on(db)
    feed(db)
    episode(db, EP1)
    sync.reconcile(db)
    item_id = next(iter(abs_.items))
    assert abs_.items[item_id]['feed_url'] == f'{BASE}/{SLUG}?key={KEY}'
    db.set_setting('abs_address', 'remote', is_default=False)
    out = sync.reconcile(db)
    assert out['updated'] == 1 and abs_.items[item_id]['feed_url'] == remote_feed(address)
    assert len(abs_.items) == 1


def test_a_remote_target_keeps_what_it_pushed_when_culvert_goes_off(db, abs_):
    address = culvert_on(db)
    db.set_setting('abs_address', 'remote', is_default=False)
    feed(db)
    episode(db, EP1)
    sync.reconcile(db)
    db.set_setting('culvert_enabled', 'false', is_default=False)
    episode(db, EP2)
    db.delete_podcast(SLUG)
    calls, rows = len(abs_.calls), db.abs_podcast_rows()
    out = sync.reconcile(db)
    assert not out['ran'] and out['detail'] == 'culvert_inactive'
    assert len(abs_.calls) == calls  # nothing created, fixed, pushed or removed
    assert db.abs_podcast_rows() == rows
    status = sync.status(db)
    assert status['warning'] == 'culvert_inactive' and status['blockedReason'] is None
    assert next(iter(abs_.items.values()))['feed_url'] == remote_feed(address)


@pytest.mark.parametrize('target', ['local', 'remote'])
def test_does_not_repush_an_episode_already_present_under_its_remote_name(db, abs_, target):
    address = culvert_on(db)
    feed(db)
    episode(db, EP1)
    sync.reconcile(db)
    db.set_setting('abs_address', 'remote', is_default=False)
    sync.reconcile(db)
    db.get_connection().execute("DELETE FROM abs_pushed")  # a lost local record must not duplicate
    db.get_connection().commit()
    item = next(iter(abs_.items.values()))
    item['episodes'] = [remote_episode(address, EP1)]
    item['queued'] = []
    db.set_setting('abs_address', target, is_default=False)
    before = len(abs_.pushed_urls())
    sync.reconcile(db)
    assert len(abs_.pushed_urls()) == before


def test_resetting_the_address_fixes_every_feed_url(db, abs_):
    old = culvert_on(db)
    db.set_setting('abs_address', 'remote', is_default=False)
    feed(db)
    episode(db, EP1)
    sync.reconcile(db)
    reset_identity(db)
    new = remote_address(db)
    out = sync.reconcile(db)
    assert out['updated'] == 1
    assert next(iter(abs_.items.values()))['feed_url'] == remote_feed(new) != remote_feed(old)
    episode(db, EP2)
    sync.reconcile(db)
    assert abs_.pushed_urls()[-1] == remote_episode(new, EP2)


# ---- applying each podcast's episode limit ----

DAY = 86_400_000
T0 = 1_700_000_000_000


@pytest.fixture
def limited(db, abs_):
    """Sync with the limit option on and one podcast at its limit of 3; the podcast's episodes are abs1 to abs3."""
    db.set_setting('abs_enforce_episode_limit', 'true', is_default=False)
    db.set_setting('abs_identity', f'{SERVER}\nlib_p', is_default=False)  # else the first pass forgets stock()'s history
    feed(db)
    stock(abs_, 'li_1', SLUG, limit=3, days=[1, 2, 3], sent_by=db)
    return abs_


def stock(abs_, item_id, slug, limit, days, sent_by=None):
    """Old episodes abs<day>; with sent_by (the db) they carry MinusPod URLs and count as handed over, else a foreign URL."""
    if sent_by:
        sent_by.abs_record_pushed(slug, [f'old{day}' for day in days])
    abs_.items[item_id] = {'feed_url': f'{BASE}/{slug}', 'episodes': [], 'queued': [], 'limit': limit, 'stored': [
        {'id': f'abs{day}', 'title': f'Old {day}', 'published_at': T0 + day * DAY,
         'url': url(f'old{day}', slug) if sent_by else f'https://cdn.example.com/{day}.mp3'} for day in days]}


def arrive(abs_, item_id='li_1', day=9):
    """Finish every queued download; the episodes get the publish day, or none for None."""
    item = abs_.items[item_id]
    for u in item['queued']:
        item['episodes'].append(u)
        item['stored'].append({'id': f'new-{sync.episode_key(u)[1]}', 'title': 'New', 'url': u,
                               'published_at': None if day is None else T0 + day * DAY})
    item['queued'] = []


def stored(abs_, item_id='li_1'):
    return [e['id'] for e in abs_.items[item_id]['stored']]


def deliver(db, abs_, *eids, day=9, slug=SLUG, item_id='li_1'):
    """One pass that sends the episodes, then their arrival in Audiobookshelf."""
    for eid in eids:
        episode(db, eid, slug=slug)
    assert sync.reconcile(db)['pushed'] == len(eids)
    arrive(abs_, item_id, day)


def test_limit_option_off_deletes_nothing_and_reads_nothing(db, limited):
    db.set_setting('abs_enforce_episode_limit', 'false', is_default=False)
    deliver(db, limited, EP1)
    limited.calls.clear()
    assert sync.reconcile(db)['trimmed'] == 0
    assert limited.calls == [] and len(stored(limited)) == 4


def test_oldest_episode_goes_once_the_new_one_has_arrived(db, limited, caplog):
    caplog.set_level(logging.INFO, logger='audiobookshelf_sync')
    deliver(db, limited, EP1)
    assert 'delete_episode' not in limited.names()
    out = sync.reconcile(db)
    assert out['ok'] and out['trimmed'] == 1
    assert limited.args('delete_episode') == [('li_1', 'abs1')]
    assert stored(limited) == ['abs2', 'abs3', f'new-{EP1}']
    assert any('abs1' in r.getMessage() and SLUG in r.getMessage() and r.levelno == logging.INFO for r in caplog.records)


def test_episodes_not_sent_by_minuspod_are_never_deleted(db, limited):
    stock(limited, 'li_1', SLUG, limit=3, days=[1, 2, 3])  # foreign URLs
    deliver(db, limited, EP1)
    out = sync.reconcile(db)
    assert out['ok'] and out['trimmed'] == 0
    assert 'delete_episode' not in limited.names() and len(stored(limited)) == 4
    assert db.abs_pending_trims(['subscribed']) == []


def test_a_minuspod_shaped_url_that_was_never_recorded_as_sent_is_kept(db, limited):
    stock(limited, 'li_1', SLUG, limit=3, days=[1, 2, 3], sent_by=db)
    limited.items['li_1']['limit'] = 2
    limited.items['li_1']['stored'][0]['url'] = url('f6a1b2c3d4e5')  # not in abs_pushed
    deliver(db, limited, EP1)
    sync.reconcile(db)
    assert limited.args('delete_episode') == [('li_1', 'abs2')] and 'abs1' in stored(limited)


def test_a_url_of_another_feed_does_not_make_an_episode_ours(db, limited):
    db.abs_record_pushed(OTHER, ['f6a1b2c3d4e5'])
    limited.items['li_1']['limit'] = 2
    limited.items['li_1']['stored'][0]['url'] = url('f6a1b2c3d4e5', slug=OTHER)
    db.abs_record_pushed(SLUG, ['f6a1b2c3d4e5'])
    deliver(db, limited, EP1)
    sync.reconcile(db)
    assert 'abs1' in stored(limited) and 'abs2' not in stored(limited)


def test_an_episode_minuspod_did_not_send_is_not_counted_and_not_deleted(db, limited):
    limited.items['li_1']['limit'] = 1
    limited.items['li_1']['stored'][0]['url'] = 'https://cdn.example.com/1.mp3'
    deliver(db, limited, EP1)
    assert sync.reconcile(db)['trimmed'] == 2
    assert limited.args('delete_episode') == [('li_1', 'abs2'), ('li_1', 'abs3')]
    assert stored(limited) == ['abs1', f'new-{EP1}'] and db.abs_pending_trims(['subscribed']) == []


def foreign(abs_, *days, item_id='li_1'):
    """Episodes Audiobookshelf got from elsewhere, one per day."""
    abs_.items[item_id]['stored'].extend(
        {'id': f'ext{day}', 'title': f'Ext {day}', 'published_at': T0 + day * DAY, 'url': f'https://cdn.example.com/e{day}.mp3'}
        for day in days)


def test_foreign_episodes_above_the_limit_do_not_cost_minuspod_its_episodes(db, limited):
    limited.items['li_1']['limit'] = 4
    limited.items['li_1']['stored'] = limited.items['li_1']['stored'][:2]  # abs1, abs2 sent by MinusPod
    foreign(limited, 3, 4, 5, 6, 7)
    deliver(db, limited, EP1, day=8)
    assert sync.reconcile(db)['trimmed'] == 0
    deliver(db, limited, EP2, day=9)
    assert sync.reconcile(db)['trimmed'] == 0
    assert 'delete_episode' not in limited.names() and len(stored(limited)) == 9
    assert db.abs_pending_trims(['subscribed']) == []


def test_only_the_excess_of_minuspod_episodes_goes_oldest_first_and_foreign_ones_stay(db, limited):
    limited.items['li_1']['limit'] = 2
    foreign(limited, 0, 2, 8)
    deliver(db, limited, EP1, day=9)  # sent: abs1, abs2, abs3, new-EP1 -> excess 2
    assert sync.reconcile(db)['trimmed'] == 2
    assert limited.args('delete_episode') == [('li_1', 'abs1'), ('li_1', 'abs2')]
    assert sorted(stored(limited)) == sorted(['abs3', f'new-{EP1}', 'ext0', 'ext2', 'ext8'])


def test_the_newest_episode_counts_when_minuspod_sent_it_but_is_never_deleted(db, limited):
    limited.items['li_1']['limit'] = 1
    deliver(db, limited, EP1, day=0)  # sent: 4, so excess 3; the delivered one and the newest (abs3) are kept
    assert sync.reconcile(db)['trimmed'] == 2
    assert limited.args('delete_episode') == [('li_1', 'abs1'), ('li_1', 'abs2')]
    assert stored(limited) == ['abs3', f'new-{EP1}']
    limited.calls.clear()
    sync.reconcile(db)
    assert limited.calls == []


def test_a_trim_with_nothing_eligible_is_cleared_and_not_retried(db, limited):
    for ep in limited.items['li_1']['stored']:
        ep['url'] = f'https://cdn.example.com/{ep["id"]}.mp3'
    deliver(db, limited, EP1)
    sync.reconcile(db)
    assert db.abs_pending_trims(['subscribed']) == []
    limited.calls.clear()
    sync.audiobookshelf_tick(db)
    assert limited.calls == []


def test_a_trim_is_done_once_and_the_deleted_episode_is_not_sent_again(db, limited):
    deliver(db, limited, EP1, day=4)
    sync.reconcile(db)
    deliver(db, limited, EP2, day=5)
    sync.reconcile(db)
    deliver(db, limited, EP3, day=6)
    sync.reconcile(db)
    limited.items['li_1']['limit'] = 1
    episode(db, 'd4e5f6a1b2c3')
    sync.reconcile(db)
    arrive(limited, day=7)
    sync.reconcile(db)
    assert stored(limited) == ['new-d4e5f6a1b2c3']
    limited.items['li_1']['episodes'] = [limited.pushed_urls()[-1]]
    limited.calls.clear()
    sync.audiobookshelf_tick(db)
    assert limited.calls == [] and db.abs_counts()['episodes'] == 7


@pytest.mark.parametrize('limit', [0, 4, 10])
def test_no_limit_or_a_podcast_within_it_loses_nothing(db, limited, limit):
    db.set_setting('abs_max_episodes_to_keep', '1', is_default=False)  # only the podcast's own limit counts
    limited.items['li_1']['limit'] = limit
    deliver(db, limited, EP1)
    assert sync.reconcile(db)['trimmed'] == 0
    assert 'delete_episode' not in limited.names() and db.abs_pending_trims(['subscribed']) == []


def test_undated_episodes_are_neither_counted_nor_deleted(db, limited):
    limited.items['li_1']['stored'].insert(0, {'id': 'undated', 'title': 'x', 'published_at': None, 'url': ''})
    deliver(db, limited, EP1, day=None)
    assert sync.reconcile(db)['trimmed'] == 0
    deliver(db, limited, EP2)
    assert sync.reconcile(db)['trimmed'] == 1
    assert stored(limited) == ['undated', 'abs2', 'abs3', f'new-{EP1}', f'new-{EP2}']


def test_a_just_delivered_old_episode_stays_until_the_next_delivery(db, limited):
    deliver(db, limited, EP1, day=0)
    sync.reconcile(db)
    assert stored(limited) == ['abs2', 'abs3', f'new-{EP1}']
    deliver(db, limited, EP2, day=9)
    sync.reconcile(db)
    assert stored(limited) == ['abs2', 'abs3', f'new-{EP2}']


def test_a_batch_larger_than_the_limit_keeps_the_batch_and_the_newest_episode(db, limited):
    limited.items['li_1']['limit'] = 2
    deliver(db, limited, EP1, EP2, EP3, day=0)
    sync.reconcile(db)
    assert stored(limited) == ['abs3', f'new-{EP1}', f'new-{EP2}', f'new-{EP3}']
    limited.calls.clear()
    sync.reconcile(db)
    assert limited.calls == []


def test_nothing_is_deleted_while_downloads_are_pending_and_the_trim_survives_a_restart(db, limited):
    limited.items['li_1']['limit'] = 2
    episode(db, EP1)
    sync.reconcile(db)
    limited.items['li_1']['stored'].append({'id': 'abs8', 'title': 'x', 'published_at': T0 + 8 * DAY, 'url': ''})
    for _ in range(2):
        out = sync.reconcile(db)
        assert out['ok'] and out['trimmed'] == 0
    assert 'delete_episode' not in limited.names()
    db.get_connection().close()
    db._local.connection = None
    arrive(limited)
    assert sync.reconcile(db)['trimmed'] == 2
    assert stored(limited) == ['abs3', 'abs8', f'new-{EP1}']


def test_a_download_that_ends_during_the_read_is_seen_by_a_second_read(db, limited):
    episode(db, EP1)
    sync.reconcile(db)
    first = limited._get_podcast_for_trim('li_1')
    first.data['downloading'] = False
    arrive(limited)
    limited.fail['get_podcast_for_trim'] = lambda a: first if len(limited.args('get_podcast_for_trim')) == 1 else None
    assert sync.reconcile(db)['trimmed'] == 1
    assert len(limited.args('get_podcast_for_trim')) == 2


def test_downloads_that_all_failed_trim_nothing(db, limited):
    limited.items['li_1']['limit'] = 1
    episode(db, EP1)
    sync.reconcile(db)
    limited.items['li_1']['queued'] = []
    assert sync.reconcile(db)['trimmed'] == 0
    assert len(stored(limited)) == 3 and db.abs_pending_trims(['subscribed']) == []


def test_a_feed_that_was_just_sent_more_is_not_trimmed_in_that_pass(db, limited):
    deliver(db, limited, EP1)
    episode(db, EP2)
    limited.calls.clear()
    sync.reconcile(db)
    assert limited.names() == ['get_item_episode_urls', 'get_queued_download_urls', 'download_episodes']


def test_excluded_feed_and_unticked_kind_are_never_trimmed(db, limited):
    deliver(db, limited, EP1)
    limited.calls.clear()
    db.update_podcast(SLUG, abs_sync_excluded=1)
    sync.reconcile(db)
    db.update_podcast(SLUG, abs_sync_excluded=0)
    db.set_setting('abs_sync_subscribed', 'false', is_default=False)
    sync.reconcile(db)
    assert limited.calls == [] and len(stored(limited)) == 4


def test_a_podcast_sync_does_not_manage_is_never_read_or_trimmed(db, limited):
    stock(limited, 'li_foreign', 'foreign', limit=1, days=[1, 2, 3])
    deliver(db, limited, EP1)
    sync.reconcile(db)
    assert {a[0] for a in limited.args('get_podcast_for_trim') + limited.args('delete_episode')} == {'li_1'}
    assert len(stored(limited, 'li_foreign')) == 3


def test_item_gone_drops_the_trim_without_an_error(db, limited):
    deliver(db, limited, EP1)
    limited.items.clear()
    out = sync.reconcile(db)
    assert out['ok'] and db.abs_pending_trims(['subscribed']) == []
    assert db.abs_counts() == {'podcasts': 1, 'episodes': 4}


def test_an_episode_that_is_already_gone_counts_as_done(db, limited):
    deliver(db, limited, EP1)
    limited.fail['delete_episode'] = lambda a: Result(False, 404, 'not_found', 'x')
    out = sync.reconcile(db)
    assert out['ok'] and out['trimmed'] == 0 and db.abs_pending_trims(['subscribed']) == []


@pytest.mark.parametrize('call,result,code', [
    ('delete_episode', Result(False, 500, 'retry', 'HTTP 500'), 'trim_failed'),
    ('delete_episode', Result(False, None, 'retry', 'request failed'), 'trim_failed'),
    ('delete_episode', Result(False, 403, 'auth', 'x'), 'trim_refused'),
    ('get_podcast_for_trim', Result(False, 200, 'malformed', 'x'), 'trim_failed'),
    ('get_podcast_for_trim', Result(False, None, 'retry', 'request failed'), 'trim_failed'),
])
def test_a_failed_trim_delays_only_its_own_podcast(db, limited, call, result, code):
    feed(db, OTHER, title='Other Podcast')
    stock(limited, 'li_2', OTHER, limit=3, days=[1, 2, 3], sent_by=db)
    episode(db, EP1)
    episode(db, EP2, slug=OTHER)
    sync.reconcile(db)
    arrive(limited)
    arrive(limited, 'li_2')
    limited.fail[call] = lambda a: result if a[0] == 'li_1' else None
    out = sync.reconcile(db)
    assert not out['ok'] and out['detail'] == f'{code}:{SLUG}' and out['trimmed'] == 1
    assert len(stored(limited)) == 4 and len(stored(limited, 'li_2')) == 3
    assert len(limited.args('delete_episode')) == (2 if call == 'delete_episode' else 1)
    assert sync.status(db)['state'] == 'error' and sync.status(db)['lastError'] == f'{code}:{SLUG}'
    assert db.get_setting('abs_next_attempt_at') is None and db.get_setting('abs_last_error') is None
    limited.calls.clear()
    sync.audiobookshelf_tick(db)
    assert limited.calls == []  # waits for its retry
    episode(db, EP3, slug=OTHER)
    sync.audiobookshelf_tick(db)
    assert limited.pushed_urls() == [url(EP3, slug=OTHER)]  # sending goes on meanwhile
    limited.fail.clear()
    sync.reconcile(db)  # a manual run ignores the retry delay
    assert len(stored(limited)) == 3 and sync.status(db)['lastError'] is None


def test_a_large_trim_is_split_and_the_podcast_is_read_again_between_batches(db, limited, monkeypatch):
    monkeypatch.setattr(sync, 'TRIM_BATCH', 2)
    stock(limited, 'li_1', SLUG, limit=2, days=[1, 2, 3, 4, 5], sent_by=db)
    deliver(db, limited, EP1)
    assert sync.reconcile(db)['trimmed'] == 2
    limited.items['li_1']['limit'] = 3
    assert sync.reconcile(db)['trimmed'] == 1
    assert stored(limited) == ['abs4', 'abs5', f'new-{EP1}'] and db.abs_pending_trims(['subscribed']) == []


@pytest.mark.parametrize('arrived', [True, False])
def test_existing_or_queued_episode_never_authorizes_a_deletion(db, limited, arrived):
    episode(db, EP1)
    limited.items['li_1']['queued'] = [url(EP1)]
    if arrived:
        arrive(limited, day=0)
    sync.reconcile(db)
    if not arrived:
        arrive(limited, day=0)
    assert sync.reconcile(db)['trimmed'] == 0
    deliver(db, limited, EP2)
    assert sync.reconcile(db)['trimmed'] == 1
    assert limited.args('delete_episode') == [('li_1', 'abs1')]
    assert f'new-{EP1}' in stored(limited)


def test_wrong_feed_cannot_confirm_delivery(db, limited):
    deliver(db, limited, EP1)
    limited.items['li_1']['stored'][-1]['url'] = url(EP1, slug=OTHER)
    assert sync.reconcile(db)['trimmed'] == 0
    assert 'delete_episode' not in limited.names()


def test_a_delivered_episode_is_recognised_under_its_remote_address(db, limited):
    culvert_on(db)
    db.set_setting('abs_address', 'remote', is_default=False)
    limited.items['li_1']['feed_url'] = remote_feed(remote_address(db))
    deliver(db, limited, EP1, day=0)
    reset_identity(db)
    sync.reconcile(db)
    assert stored(limited) == ['abs2', 'abs3', f'new-{EP1}']


def test_idle_tick_with_the_option_on_makes_no_requests(db, limited):
    deliver(db, limited, EP1)
    sync.reconcile(db)
    limited.calls.clear()
    sync.audiobookshelf_tick(db)
    assert limited.calls == []
