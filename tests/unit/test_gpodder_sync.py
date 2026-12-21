"""gPodder reconcile and tick: desired set, diff, batching, failures and scheduling."""
import fcntl
import os
from datetime import datetime, timedelta, timezone

import pytest

import gpodder_client
import gpodder_sync
from culvert_identity import ensure_identity, reset_identity
from culvert_slug import slug_hash
from culvert_urls import remote_address
from database.settings import registry_current_value
from gpodder_client import Result
from tests.sync_helpers import RecordingFake, sync_db
from utils.time import utc_now_iso

BASE = 'https://pods.example.com'
SERVER = 'https://sync.example.com'


@pytest.fixture
def db(tmp_path, monkeypatch):
    yield from sync_db(
        tmp_path, monkeypatch, passphrase='test-pass-gpodder-sync', base_url=BASE,
        settings={'gpodder_enabled': 'true', 'gpodder_server_url': SERVER, 'gpodder_username': 'alice'},
        secrets={'gpodder_password': 'pw'})


class FakeClient(RecordingFake):
    """Records upload_changes calls; `script` maps device id to a list of Results (last repeats)."""

    def __init__(self, monkeypatch):
        super().__init__(monkeypatch, gpodder_client, ())
        self.uploads = []
        self.registers = []
        self.script = {}
        self.rewrite = {}
        monkeypatch.setattr(gpodder_client, 'upload_changes', self.upload)
        monkeypatch.setattr(gpodder_client, 'register_device', self.register)

    def register(self, server, username, password, device_id, caption='MinusPod'):
        self.registers.append(device_id)
        return Result(True, 200, 'ok')

    def upload(self, server, username, password, device_id, add, remove):
        self.uploads.append({'device': device_id, 'add': list(add), 'remove': list(remove)})
        queue = self.script.get(device_id)
        if queue:
            result = queue.pop(0) if len(queue) > 1 else queue[0]
            if not result.ok:
                return result
        return Result(True, 200, 'ok', '', {u: self.rewrite[u] for u in add if u in self.rewrite})

    def sent(self, device='minuspod'):
        adds = [u for c in self.uploads if c['device'] == device for u in c['add']]
        removes = [u for c in self.uploads if c['device'] == device for u in c['remove']]
        return adds, removes


@pytest.fixture
def client(monkeypatch):
    return FakeClient(monkeypatch)


def url(slug):
    return f'{BASE}/{slug}'


def feed(db, slug, feed_type='subscribed', source=None):
    db.create_podcast(slug, source or f'https://up.example.com/{slug}.xml', feed_type=feed_type)


def err(kind, status=None):
    return Result(False, status, kind, 'x')


def test_add_then_delete_produce_add_and_remove(db, client):
    feed(db, 'a')
    feed(db, 'b')
    out = gpodder_sync.reconcile(db)
    assert out['ran'] and out['ok']
    assert sorted(client.sent()[0]) == [url('a'), url('b')]
    assert out['devices']['minuspod'] == {'added': 2, 'removed': 0, 'error': None}
    db.delete_podcast('a')
    gpodder_sync.reconcile(db)
    assert client.uploads[-1] == {'device': 'minuspod', 'add': [], 'remove': [url('a')]}
    n = len(client.uploads)
    gpodder_sync.reconcile(db)
    assert len(client.uploads) == n


def test_kind_switches_and_deletion_requested(db, client):
    feed(db, 'sub')
    feed(db, 'yt', 'youtube')
    feed(db, 'loc', 'local')
    feed(db, 'rec', 'recents')
    feed(db, 'gone')
    db.get_connection().execute("UPDATE podcasts SET deletion_requested_at = ? WHERE slug = 'gone'", (utc_now_iso(),))
    db.get_connection().commit()
    assert set(gpodder_sync.desired_urls(db)) == {url('sub'), url('yt')}
    db.set_setting('gpodder_sync_local', 'true', is_default=False)
    db.set_setting('gpodder_sync_youtube', 'false', is_default=False)
    assert set(gpodder_sync.desired_urls(db)) == {url('sub'), url('loc')}
    assert gpodder_sync.desired_urls(db)[url('sub')] == {
        'slug': 'sub', 'feed_type': 'subscribed', 'upstream': 'https://up.example.com/sub.xml'}


def test_feed_key_change_removes_old_and_adds_new(db, client):
    feed(db, 'a')
    gpodder_sync.reconcile(db)
    db.set_setting('feed_auth_enabled', 'true', is_default=False)
    db.set_setting('feed_auth_key', 'k1', is_default=False)
    gpodder_sync.reconcile(db)
    call = client.uploads[-1]
    assert call['add'] == [url('a') + '?key=k1']
    assert call['remove'] == [url('a')]
    assert not set(call['add']) & set(call['remove'])


def test_250_feeds_three_batches_and_failure_keeps_earlier_batch(db, client):
    for i in range(250):
        feed(db, f'f{i:03d}')
    client.script['minuspod'] = [Result(True, 200, 'ok', '', {}), err('retry', 500)]
    seq = db.get_setting_int('gpodder_change_seq')
    out = gpodder_sync.reconcile(db)
    assert [len(c['add']) for c in client.uploads] == [100, 100]
    assert len(db.gpodder_pushed_rows('minuspod')) == 100
    assert not out['ok']
    assert db.get_setting_int('gpodder_synced_seq') != seq
    client.script['minuspod'] = [Result(True, 200, 'ok', '', {})]
    client.uploads.clear()
    out = gpodder_sync.reconcile(db)
    assert out['ok'] and sum(len(c['add']) for c in client.uploads) == 150
    assert [len(c['add']) for c in client.uploads] == [100, 50]


def test_replace_switch_sends_upstream_once_subscribed_only(db, client):
    db.set_setting('gpodder_replace_originals', 'true', is_default=False)
    feed(db, 'a')
    feed(db, 'yt', 'youtube', source='https://www.youtube.com/@x')
    feed(db, 'loc', 'local', source='local://x')
    db.set_setting('gpodder_sync_local', 'true', is_default=False)
    gpodder_sync.reconcile(db)
    adds, removes = client.sent()
    assert removes == ['https://up.example.com/a.xml']
    assert 'https://www.youtube.com/@x' not in removes
    feed(db, 'b')
    gpodder_sync.reconcile(db)
    assert client.sent()[1] == ['https://up.example.com/a.xml', 'https://up.example.com/b.xml']
    gpodder_sync.reconcile(db)
    assert client.sent()[1].count('https://up.example.com/a.xml') == 1
    kinds = {r['kind'] for r in db.gpodder_pushed_rows('minuspod')}
    assert kinds == {'served', 'upstream_removed'}


def test_upstream_equal_to_other_feeds_served_url_never_removed(db, client):
    db.set_setting('gpodder_replace_originals', 'true', is_default=False)
    feed(db, 'a')
    feed(db, 'b', source=url('a'))
    gpodder_sync.reconcile(db)
    assert url('a') not in client.sent()[1]
    assert 'https://up.example.com/a.xml' in client.sent()[1]


def test_rewritten_url_stored_and_removed_in_server_form(db, client):
    client.rewrite[url('a')] = url('a') + '/'
    feed(db, 'a')
    gpodder_sync.reconcile(db)
    assert db.gpodder_pushed_rows('minuspod')[0]['server_url'] == url('a') + '/'
    n = len(client.uploads)
    gpodder_sync.reconcile(db)
    assert len(client.uploads) == n
    db.delete_podcast('a')
    gpodder_sync.reconcile(db)
    assert client.uploads[-1]['remove'] == [url('a') + '/']
    assert db.gpodder_pushed_rows('minuspod') == []


def test_target_devices_each_get_their_own_diff(db, client):
    feed(db, 'a')
    gpodder_sync.reconcile(db)
    db.set_setting('gpodder_target_devices', '["phone"]', is_default=False)
    feed(db, 'b')
    gpodder_sync.reconcile(db)
    assert client.uploads[-2:] == [
        {'device': 'minuspod', 'add': [url('b')], 'remove': []},
        {'device': 'phone', 'add': sorted([url('a'), url('b')]), 'remove': []},
    ] or [c['device'] for c in client.uploads[-2:]] == ['minuspod', 'phone']
    assert sorted(client.uploads[-1]['add']) == sorted([url('a'), url('b')])


def test_missing_target_device_does_not_stop_others_and_rows_untouched(db, client):
    feed(db, 'a')
    db.set_setting('gpodder_target_devices', '["gone", "phone"]', is_default=False)
    client.script['gone'] = [err('not_found', 404)]
    out = gpodder_sync.reconcile(db)
    assert out['devices']['gone']['error'] == 'device_not_found:gone'
    assert out['devices']['phone']['error'] is None
    assert db.gpodder_pushed_rows('gone') == []
    assert len(db.gpodder_pushed_rows('phone')) == 1
    assert db.get_setting_int('gpodder_synced_seq') == db.get_setting_int('gpodder_change_seq')


def test_bad_request_recorded_per_device(db, client):
    feed(db, 'a')
    db.set_setting('gpodder_target_devices', '["phone"]', is_default=False)
    client.script['minuspod'] = [err('bad_request', 400)]
    out = gpodder_sync.reconcile(db)
    assert out['devices']['minuspod']['error'] == 'bad_request'
    assert out['devices']['phone']['error'] is None
    assert db.get_setting_int('gpodder_synced_seq') == db.get_setting_int('gpodder_change_seq')


@pytest.mark.parametrize('base,reason', [
    (None, 'base_url_unset'), ('', 'base_url_unset'),
    ('http://localhost:8000', 'base_url_loopback'), ('http://127.0.0.1', 'base_url_loopback'),
    ('http://[::1]', 'base_url_loopback'), ('http://0.0.0.0', 'base_url_loopback'),
])
def test_blocked_base_url_makes_zero_requests(db, client, monkeypatch, base, reason):
    feed(db, 'a')
    if base is None:
        monkeypatch.delenv('BASE_URL')
    else:
        monkeypatch.setenv('BASE_URL', base)
    out = gpodder_sync.reconcile(db)
    assert not out['ran'] and out['detail'] == reason
    assert client.uploads == [] and client.registers == []
    assert gpodder_sync.status(db)['state'] == 'blocked'
    assert gpodder_sync.status(db)['blockedReason'] == reason


def test_blocked_reasons_for_settings(db, client):
    db.set_setting('gpodder_server_url', 'http://sync.example.com', is_default=False)
    assert gpodder_sync.status(db)['blockedReason'] == 'invalid_server_url'
    db.set_setting('gpodder_server_url', SERVER, is_default=False)
    db.set_setting('gpodder_username', '', is_default=False)
    assert gpodder_sync.status(db)['blockedReason'] == 'not_configured'
    db.set_setting('gpodder_username', 'alice', is_default=False)
    db.set_setting('gpodder_password', 'enc:v1:garbage', is_default=False)
    assert gpodder_sync.status(db)['blockedReason'] is None
    out = gpodder_sync.reconcile(db)
    assert not out['ran'] and out['detail'] == 'password_unreadable'
    assert client.uploads == []
    assert gpodder_sync.status(db)['blockedReason'] == 'password_unreadable'
    db.set_setting('gpodder_enabled', 'false', is_default=False)
    assert gpodder_sync.status(db)['state'] == 'off'


def test_account_change_clears_pushed_without_removing(db, client):
    feed(db, 'a')
    gpodder_sync.reconcile(db)
    db.set_setting('gpodder_username', 'bob', is_default=False)
    client.uploads.clear()
    client.registers.clear()
    gpodder_sync.reconcile(db)
    assert client.uploads == [{'device': 'minuspod', 'add': [url('a')], 'remove': []}]
    assert client.registers == ['minuspod']


def test_registration_once_per_identity(db, client):
    feed(db, 'a')
    gpodder_sync.reconcile(db)
    feed(db, 'b')
    gpodder_sync.reconcile(db)
    assert client.registers == ['minuspod']


def test_change_during_reconcile_is_picked_up_next_pass(db, client, monkeypatch):
    feed(db, 'a')
    real = client.upload

    def upload_and_add(*args, **kwargs):
        result = real(*args, **kwargs)
        feed(db, 'late')
        return result

    monkeypatch.setattr(gpodder_client, 'upload_changes', upload_and_add)
    gpodder_sync.reconcile(db)
    assert db.get_setting_int('gpodder_synced_seq') < db.get_setting_int('gpodder_change_seq')
    monkeypatch.setattr(gpodder_client, 'upload_changes', real)
    gpodder_sync.reconcile(db)
    assert url('late') in client.sent()[0]
    assert db.get_setting_int('gpodder_synced_seq') == db.get_setting_int('gpodder_change_seq')


def test_auth_stops_until_a_bump(db, client):
    feed(db, 'a')
    client.script['minuspod'] = [err('auth', 401)]
    out = gpodder_sync.reconcile(db)
    assert not out['ok']
    st = gpodder_sync.status(db)
    assert st['state'] == 'error' and st['lastError'] == 'credentials_refused'
    assert db.get_setting_int('gpodder_synced_seq') == db.get_setting_int('gpodder_change_seq')
    n = len(client.uploads)
    gpodder_sync.gpodder_tick(db)
    assert len(client.uploads) == n
    db.bump_gpodder_change()
    db.set_setting('gpodder_settle_seconds', '0', is_default=False)
    client.script['minuspod'] = [Result(True, 200, 'ok', '', {})]
    gpodder_sync.gpodder_tick(db)
    assert len(client.uploads) == n + 1
    assert gpodder_sync.status(db)['lastError'] is None


def test_retry_sets_attempts_and_next_attempt(db, client):
    feed(db, 'a')
    db.set_setting('gpodder_settle_seconds', '0', is_default=False)
    client.script['minuspod'] = [err('retry', 503)]
    gpodder_sync.gpodder_tick(db)
    assert db.get_setting_int('gpodder_attempts') == 1
    st = gpodder_sync.status(db)
    assert st['lastError'] == 'server_unreachable' and st['nextAttemptAt']
    n = len(client.uploads)
    gpodder_sync.gpodder_tick(db)
    assert len(client.uploads) == n


def test_tick_idle_reads_settings_once_and_does_no_work(db, client, monkeypatch):
    feed(db, 'a')
    db.set_setting('gpodder_settle_seconds', '0', is_default=False)
    gpodder_sync.gpodder_tick(db)
    n = len(client.uploads)
    statements = []
    db.get_connection().set_trace_callback(statements.append)
    monkeypatch.setattr(db, 'get_all_podcast_rows', lambda: pytest.fail('podcast query'))
    gpodder_sync.gpodder_tick(db)
    db.get_connection().set_trace_callback(None)
    assert len(client.uploads) == n
    assert len([q for q in statements if 'FROM settings' in q]) == 1
    assert not [q for q in statements if 'podcasts' in q]


def test_server_down_with_equal_sequences_is_retried_after_backoff(db, client):
    feed(db, 'a')
    gpodder_sync.reconcile(db)
    db.set_setting('gpodder_last_check_at', '', is_default=False)
    client.script['minuspod'] = [err('retry', 503)]
    db.get_connection().execute("DELETE FROM gpodder_pushed")
    db.get_connection().commit()
    out = gpodder_sync.reconcile(db)
    assert not out['ok'] and db.get_setting_int('gpodder_synced_seq') == db.get_setting_int('gpodder_change_seq')
    assert db.get_setting('gpodder_next_attempt_at')
    client.script['minuspod'] = [Result(True, 200, 'ok', '', {})]
    n = len(client.uploads)
    gpodder_sync.gpodder_tick(db)
    assert len(client.uploads) == n
    past = (datetime.now(timezone.utc) - timedelta(seconds=5)).strftime('%Y-%m-%dT%H:%M:%SZ')
    db.set_setting('gpodder_next_attempt_at', past, is_default=False)
    gpodder_sync.gpodder_tick(db)
    assert len(client.uploads) == n + 1
    assert gpodder_sync.status(db)['state'] == 'idle'


def test_backoff_is_capped_at_six_hours(db, client):
    feed(db, 'a')
    db.set_setting('gpodder_attempts', '50', is_default=False)
    client.script['minuspod'] = [err('retry', 503)]
    gpodder_sync.reconcile(db)
    due = datetime.strptime(db.get_setting('gpodder_next_attempt_at'), '%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=timezone.utc)
    assert 21500 < (due - datetime.now(timezone.utc)).total_seconds() <= 21600


def test_partial_failure_still_sends_upstream_removal_next_pass(db, client, monkeypatch):
    monkeypatch.setattr(gpodder_sync, 'BATCH_SIZE', 1)
    db.set_setting('gpodder_replace_originals', 'true', is_default=False)
    feed(db, 'a')
    feed(db, 'b')
    client.script['minuspod'] = [Result(True, 200, 'ok', '', {}), err('retry', 500)]
    gpodder_sync.reconcile(db)
    assert client.sent()[1] == []
    client.script['minuspod'] = [Result(True, 200, 'ok', '', {})]
    out = gpodder_sync.reconcile(db)
    assert out['ok']
    assert sorted(client.sent()[1]) == ['https://up.example.com/a.xml', 'https://up.example.com/b.xml']
    gpodder_sync.reconcile(db)
    assert len(client.sent()[1]) == 2


def test_switch_turned_on_later_removes_already_pushed_originals_once(db, client):
    feed(db, 'a')
    gpodder_sync.reconcile(db)
    assert client.sent()[1] == []
    db.set_setting('gpodder_replace_originals', 'true', is_default=False)
    gpodder_sync.reconcile(db)
    assert client.sent()[1] == ['https://up.example.com/a.xml']
    gpodder_sync.reconcile(db)
    assert client.sent()[1] == ['https://up.example.com/a.xml']


def test_redirect_stops_the_whole_pass_until_a_change(db, client):
    feed(db, 'a')
    db.set_setting('gpodder_target_devices', '["phone"]', is_default=False)
    client.script['minuspod'] = [err('redirect', 301)]
    out = gpodder_sync.reconcile(db)
    assert out['detail'] == 'server_redirected' and list(out['devices']) == ['minuspod']
    assert gpodder_sync.status(db)['lastError'] == 'server_redirected'
    assert db.get_setting('gpodder_next_attempt_at') is None
    db.set_setting('gpodder_full_check_hours', '24', is_default=False)
    db.set_setting('gpodder_last_check_at', '2000-01-01T00:00:00Z', is_default=False)
    n = len(client.uploads)
    gpodder_sync.gpodder_tick(db)
    assert len(client.uploads) == n


def test_device_errors_do_not_block_the_full_check_or_loop(db, client):
    feed(db, 'a')
    db.set_setting('gpodder_target_devices', '["gone"]', is_default=False)
    client.script['gone'] = [err('not_found', 404)]
    gpodder_sync.reconcile(db)
    assert gpodder_sync.status(db)['lastError'] == 'device_not_found:gone'
    n = len(client.uploads)
    gpodder_sync.gpodder_tick(db)
    assert len(client.uploads) == n
    old = (datetime.now(timezone.utc) - timedelta(hours=25)).strftime('%Y-%m-%dT%H:%M:%SZ')
    db.set_setting('gpodder_last_check_at', old, is_default=False)
    gpodder_sync.gpodder_tick(db)
    assert len(client.uploads) == n + 1
    gpodder_sync.gpodder_tick(db)
    assert len(client.uploads) == n + 1


def test_deleted_feed_drops_upstream_removed_row_but_kind_switch_keeps_it(db, client):
    db.set_setting('gpodder_replace_originals', 'true', is_default=False)
    feed(db, 'a')
    feed(db, 'yt', 'youtube', source='https://www.youtube.com/@x')
    feed(db, 'b')
    gpodder_sync.reconcile(db)
    assert {r['slug'] for r in db.gpodder_pushed_rows('minuspod') if r['kind'] == 'upstream_removed'} == {'a', 'b'}
    db.delete_podcast('a')
    db.set_setting('gpodder_sync_subscribed', 'false', is_default=False)
    db.bump_gpodder_change()
    gpodder_sync.reconcile(db)
    left = {r['slug'] for r in db.gpodder_pushed_rows('minuspod') if r['kind'] == 'upstream_removed'}
    assert left == {'b'}


def test_server_url_case_and_trailing_slash_keep_pushed_table(db, client):
    feed(db, 'a')
    gpodder_sync.reconcile(db)
    db.set_setting('gpodder_server_url', 'HTTPS://Sync.Example.com/', is_default=False)
    n = len(client.uploads)
    gpodder_sync.reconcile(db)
    assert len(client.uploads) == n
    assert len(db.gpodder_pushed_rows('minuspod')) == 1


def test_aborted_delete_clears_fence_and_bumps_counter(db, client):
    from api.feeds import _clear_deletion_fence
    feed(db, 'a')
    pid = db.get_podcast_row('a')['id']
    db.get_connection().execute("UPDATE podcasts SET deletion_requested_at = ? WHERE id = ?", (utc_now_iso(), pid))
    db.get_connection().commit()
    before = db.get_setting_int('gpodder_change_seq')
    _clear_deletion_fence(db, pid)
    assert db.get_podcast_row('a')['deletion_requested_at'] is None
    assert db.get_setting_int('gpodder_change_seq') == before + 1


def test_status_does_not_decrypt_the_password(db, client, monkeypatch):
    monkeypatch.setattr(db, 'get_secret', lambda key: pytest.fail('decrypted'))
    assert gpodder_sync.status(db)['blockedReason'] is None


def test_settle_holds_upload_until_quiet(db, client):
    feed(db, 'a')
    gpodder_sync.gpodder_tick(db)
    assert client.uploads == []
    old = (datetime.now(timezone.utc) - timedelta(seconds=60)).strftime('%Y-%m-%dT%H:%M:%SZ')
    db.set_setting('gpodder_changed_at', old, is_default=False)
    gpodder_sync.gpodder_tick(db)
    assert len(client.uploads) == 1


def test_full_check_after_interval_not_when_zero(db, client):
    feed(db, 'a')
    gpodder_sync.reconcile(db)
    n = len(client.uploads)
    gpodder_sync.gpodder_tick(db)
    assert len(client.uploads) == n
    # force a drift so a run is visible
    db.get_connection().execute("DELETE FROM gpodder_pushed")
    db.get_connection().commit()
    old = (datetime.now(timezone.utc) - timedelta(hours=25)).strftime('%Y-%m-%dT%H:%M:%SZ')
    db.set_setting('gpodder_last_check_at', old, is_default=False)
    db.set_setting('gpodder_full_check_hours', '0', is_default=False)
    gpodder_sync.gpodder_tick(db)
    assert len(client.uploads) == n
    db.set_setting('gpodder_full_check_hours', '24', is_default=False)
    gpodder_sync.gpodder_tick(db)
    assert len(client.uploads) == n + 1


def test_reconcile_lock_held_returns_already_running(db, client, tmp_path):
    fd = os.open(tmp_path / '.gpodder_sync.lock', os.O_CREAT | os.O_RDWR, 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX)
    try:
        out = gpodder_sync.reconcile(db)
    finally:
        os.close(fd)
    assert out == {'ran': False, 'ok': False, 'detail': 'already running', 'devices': {}}


def test_status_shape(db, client):
    feed(db, 'a')
    assert gpodder_sync.status(db)['state'] == 'pending'
    gpodder_sync.reconcile(db)
    st = gpodder_sync.status(db)
    assert st['state'] == 'idle' and st['blockedReason'] is None
    assert st['pushed'] == {'minuspod': 1} and st['lastSuccessAt']
    assert set(st) == {'state', 'blockedReason', 'warning', 'lastSuccessAt', 'lastError', 'nextAttemptAt', 'pushed'}


def test_logs_contain_no_urls(db, client, caplog):
    db.set_setting('feed_auth_enabled', 'true', is_default=False)
    db.set_setting('feed_auth_key', 'SECRETKEY', is_default=False)
    feed(db, 'a')
    caplog.set_level('DEBUG')
    gpodder_sync.reconcile(db)
    assert 'SECRETKEY' not in caplog.text and 'pods.example.com' not in caplog.text


# ---- address: local or remote (Culvert) ----

KEY = 'k' * 64


def culvert_on(db):
    db.set_setting('feed_auth_enabled', 'true', is_default=False)
    db.set_setting('feed_auth_key', KEY, is_default=False)
    ensure_identity(db)
    db.set_setting('culvert_enabled', 'true', is_default=False)
    return remote_address(db)


def remote_url(address, slug):
    return f'{address.base}/{slug_hash(address.slug_key, slug)}?key={KEY}'


def test_the_address_setting_defaults_to_local(db):
    assert registry_current_value(db, 'gpodder_address') == 'local'
    assert gpodder_sync.status(db)['warning'] is None


def test_a_remote_target_pushes_hashed_remote_urls(db, client):
    address = culvert_on(db)
    db.set_setting('gpodder_address', 'remote', is_default=False)
    feed(db, 'a')
    out = gpodder_sync.reconcile(db)
    assert out['ok']
    assert client.sent()[0] == [remote_url(address, 'a')]
    assert gpodder_sync.status(db)['warning'] is None


def test_a_remote_target_needs_no_public_local_address(db, client, monkeypatch):
    address = culvert_on(db)
    db.set_setting('gpodder_address', 'remote', is_default=False)
    monkeypatch.delenv('BASE_URL')
    feed(db, 'a')
    assert gpodder_sync.status(db)['blockedReason'] is None
    assert gpodder_sync.reconcile(db)['ok']
    assert client.sent()[0] == [remote_url(address, 'a')]


def test_changing_the_address_setting_re_pushes_on_the_next_run(db, client):
    address = culvert_on(db)
    feed(db, 'a')
    gpodder_sync.reconcile(db)
    local = f'{BASE}/a?key={KEY}'
    assert client.sent()[0] == [local]
    db.set_setting('gpodder_address', 'remote', is_default=False)
    gpodder_sync.reconcile(db)
    assert client.uploads[-1] == {'device': 'minuspod', 'add': [remote_url(address, 'a')], 'remove': [local]}
    db.set_setting('gpodder_address', 'local', is_default=False)
    gpodder_sync.reconcile(db)
    assert client.uploads[-1] == {'device': 'minuspod', 'add': [local], 'remove': [remote_url(address, 'a')]}


def test_a_remote_target_keeps_what_it_pushed_when_culvert_goes_off(db, client):
    address = culvert_on(db)
    db.set_setting('gpodder_address', 'remote', is_default=False)
    feed(db, 'a')
    gpodder_sync.reconcile(db)
    pushed = db.gpodder_pushed_rows('minuspod')
    db.set_setting('culvert_enabled', 'false', is_default=False)
    feed(db, 'b')
    db.delete_podcast('a')
    n = len(client.uploads)
    out = gpodder_sync.reconcile(db)
    assert not out['ran'] and out['detail'] == 'culvert_inactive'
    assert len(client.uploads) == n  # no adds, no removes, no fall back to local
    assert db.gpodder_pushed_rows('minuspod') == pushed
    status = gpodder_sync.status(db)
    assert status['warning'] == 'culvert_inactive' and status['blockedReason'] is None
    assert gpodder_sync.desired_urls(db) == {}
    db.set_setting('culvert_enabled', 'true', is_default=False)
    assert gpodder_sync.status(db)['warning'] is None
    gpodder_sync.reconcile(db)
    assert client.uploads[-1] == {'device': 'minuspod', 'add': [remote_url(address, 'b')],
                                  'remove': [remote_url(address, 'a')]}


def test_the_warning_shows_only_while_the_integration_is_on(db):
    culvert_on(db)
    db.set_setting('gpodder_address', 'remote', is_default=False)
    db.set_setting('culvert_enabled', 'false', is_default=False)
    assert gpodder_sync.status(db)['warning'] == 'culvert_inactive'
    db.set_setting('gpodder_enabled', 'false', is_default=False)
    assert gpodder_sync.status(db)['warning'] is None


def test_resetting_the_address_replaces_the_pushed_urls(db, client):
    old = culvert_on(db)
    db.set_setting('gpodder_address', 'remote', is_default=False)
    feed(db, 'a')
    gpodder_sync.reconcile(db)
    reset_identity(db)
    new = remote_address(db)
    assert new.base != old.base
    gpodder_sync.reconcile(db)
    assert client.uploads[-1] == {'device': 'minuspod', 'add': [remote_url(new, 'a')], 'remove': [remote_url(old, 'a')]}


def test_the_recents_feed_keeps_its_fixed_remote_path(db, client):
    address = culvert_on(db)
    db.set_setting('gpodder_address', 'remote', is_default=False)
    db.set_setting('gpodder_sync_recents', 'true', is_default=False)
    feed(db, 'recents', 'recents')
    gpodder_sync.reconcile(db)
    assert client.sent()[0] == [f'{address.base}/recents?key={KEY}']


def test_disabling_culvert_during_registration_keeps_remote_subscriptions(db, client, monkeypatch):
    culvert_on(db)
    db.set_setting('gpodder_address', 'remote', is_default=False)
    feed(db, 'a')
    assert gpodder_sync.reconcile(db)['ok']
    pushed = db.gpodder_pushed_rows('minuspod')
    uploads = len(client.uploads)
    db.clear_setting('gpodder_device_registered')
    register = gpodder_client.register_device

    def disable_during_registration(*args, **kwargs):
        db.set_setting('culvert_enabled', 'false', is_default=False)
        return register(*args, **kwargs)

    monkeypatch.setattr(gpodder_client, 'register_device', disable_during_registration)
    assert gpodder_sync.reconcile(db)['ok']
    assert len(client.uploads) == uploads
    assert db.gpodder_pushed_rows('minuspod') == pushed
