"""A plain GET of a pass-through episode streams the upstream download as it arrives."""
import logging
import queue
import threading
import time
from unittest.mock import MagicMock, patch

import pytest

from tests.app_bootstrap import bootstrap

_test_data_dir = bootstrap('passthrough_live_test_', passphrase='passthrough-live-pass')

import culvert_dispatch as cd  # noqa: E402
import passthrough_stream as ps  # noqa: E402
import secrets_crypto  # noqa: E402
from culvert_identity import IDENTITY_KEYS  # noqa: E402
from main_app import app, db, storage  # noqa: E402
import main_app.processing as processing  # noqa: E402
from main_app.pipeline import common, finalize, recut  # noqa: E402

SLUG = 'live-feed'
EPISODE_ID = 'a1b2c3d4e5f6'
URL = f'/episodes/{SLUG}/{EPISODE_ID}.mp3'
EP = {'url': 'https://cdn.example.com/ep1.mp3', 'title': 'Ep 1',
      'description': '', 'artwork_url': None, 'published': None}
FEED_MAP = {SLUG: {'in': 'https://example.com/feed.xml', 'out': SLUG}}
BODY = b'ID3' + bytes(range(256)) * 40
HEAD, TAIL = BODY[:1000], BODY[1000:]
DEADLINE = 10
SHORT = 0.3


class FakeUpstream:
    """Upstream whose bytes are released by the test, never by a clock."""

    def __init__(self, content_type='audio/mpeg', length=len(BODY)):
        self.chunks = queue.Queue()
        self.requests = 0
        self.headers = {'Content-Type': content_type}
        if length is not None:
            self.headers['Content-Length'] = str(length)

    def push(self, data):
        self.chunks.put(data)

    def end(self):
        self.chunks.put(None)

    def fail(self):
        self.chunks.put(ConnectionError('upstream dropped'))

    def get(self, *args, **kwargs):
        self.requests += 1
        self.requested.set()
        upstream = self

        class Response:
            headers = upstream.headers
            history = []
            url = EP['url']
            status_code = 200

            def raise_for_status(self):
                pass

            def close(self):
                pass

            def iter_content(self, chunk_size=8192):
                while True:
                    item = upstream.chunks.get(timeout=DEADLINE)
                    if item is None:
                        return
                    if isinstance(item, Exception):
                        raise item
                    yield item

        return Response()


class Harness:
    def __init__(self, upstream):
        upstream.requested = self.reached = threading.Event()
        self.jobs = []
        self.results = []

    def start(self, slug, episode_id, url, title, podcast_name, description, artwork_url, published_at=None):
        if any(job.is_alive() for job in self.jobs):
            return False, 'already_processing'
        episode = db.get_episode(slug, episode_id) or {}

        def run():
            try:
                self.results.append(recut._passthrough_episode(
                    slug, episode_id, url, title, podcast_name, description, artwork_url, published_at,
                    time.time(), episode, podcast=db.get_podcast_by_slug(slug), hold_for_approval=True))
            finally:
                self.reached.set()

        self.reached.clear()
        job = threading.Thread(target=run, daemon=True)
        self.jobs.append(job)
        job.start()
        # The route's wait must time the upstream, not this thread's setup.
        self.reached.wait(DEADLINE)
        return True, 'started'

    def join(self):
        for job in self.jobs:
            job.join(DEADLINE)
            assert not job.is_alive(), 'job did not finish'


@pytest.fixture
def world(tmp_path):
    db.create_podcast(SLUG, 'https://example.com/feed.xml', title='Live')
    db.get_connection().execute("UPDATE podcasts SET passthrough_enabled = 1 WHERE slug = ?", (SLUG,))
    db.get_connection().commit()
    upstream = FakeUpstream()
    harness = Harness(upstream)
    converted = tmp_path / 'converted.mp3'
    converted.write_bytes(b'ID3transcoded')
    codec = {'value': 'mp3'}
    convert = MagicMock(return_value=str(converted))
    gate = threading.Event()  # clear it to hold the job just before it finalizes
    gate.set()

    def duration(*args, **kwargs):
        assert gate.wait(DEADLINE), 'job gate never released'
        return 120.0

    ps_wait = patch.object(ps, 'FIRST_BYTES_WAIT_SECONDS', SHORT)
    with patch('main_app.routes.get_feed_map', return_value=FEED_MAP), \
         patch('main_app.routes._lookup_episode', return_value=(EP, 'Show')), \
         patch('main_app.processing.start_background_processing', side_effect=harness.start) as start, \
         patch.object(processing.transcriber, 'check_audio_availability', return_value=(True, None)), \
         patch('transcriber.safe_get', side_effect=upstream.get), \
         patch.object(recut, 'get_audio_codec', side_effect=lambda path: codec['value']), \
         patch.object(recut.AudioProcessor, 'convert_to_mp3', convert), \
         patch.object(processing.audio_processor, 'get_audio_duration', side_effect=duration), \
         patch.object(recut.passthrough_assets, 'import_upstream_assets', return_value={}), \
         patch.object(common, '_refresh_rss_for_slug'), \
         patch.object(finalize, '_refresh_rss_for_slug', create=True), \
         patch('main_app.routes._head_upstream', return_value=app.response_class('', 200)), \
         ps_wait:
        yield MagicMock(upstream=upstream, harness=harness, start=start, codec=codec, convert=convert, gate=gate)
        gate.set()
        upstream.end()
        harness.join()
    assert ps._entries == {}
    db.delete_podcast(SLUG)
    storage.get_episode_path(SLUG, EPISODE_ID, version=0).unlink(missing_ok=True)


def stored_bytes():
    return storage.get_episode_path(SLUG, EPISODE_ID, version=0).read_bytes()


def get(client, **kwargs):
    return client.get(URL, buffered=False, **kwargs)


def test_first_get_streams_while_the_download_is_in_progress(world):
    world.upstream.push(HEAD)
    with app.test_client() as client, patch.object(db, 'record_download') as record:
        resp = get(client)
        assert resp.status_code == 200
        assert resp.headers['Content-Type'] == 'audio/mpeg'
        assert resp.headers['Content-Length'] == str(len(BODY))
        assert resp.headers['Accept-Ranges'] == 'none'
        assert resp.headers['Cache-Control'] == 'no-store'
        chunks = iter(resp.response)
        assert next(chunks) == HEAD
        assert db.get_episode(SLUG, EPISODE_ID)['status'] == 'processing'
        world.upstream.push(TAIL)
        world.upstream.end()
        received = HEAD + b''.join(chunks)
        resp.close()
    world.harness.join()
    assert received == BODY
    assert world.harness.results == [True]
    assert stored_bytes() == BODY
    assert world.upstream.requests == 1
    record.assert_called_once()
    episode = db.get_episode(SLUG, EPISODE_ID)
    assert episode['status'] == 'processed' and episode['first_fetched_at']


def test_a_concurrent_get_gets_the_usual_503_and_starts_no_second_download(world):
    world.upstream.push(HEAD)
    with app.test_client() as client:
        first = get(client)
        second = get(client)
        assert second.status_code == 503
        assert second.get_data() == b'Episode is being processed'
        assert second.headers['Retry-After'] == '30'
        world.upstream.push(TAIL)
        world.upstream.end()
        assert b''.join(first.response) == BODY
        first.close()
    world.harness.join()
    assert world.upstream.requests == 1


def test_range_get_gets_the_usual_503_and_one_download(world):
    world.upstream.push(BODY)
    world.upstream.end()
    with app.test_client() as client:
        resp = client.get(URL, headers={'Range': 'bytes=0-'})
        assert resp.status_code == 503
        assert resp.get_data() == b'Episode processing started, please retry'
        assert resp.headers['Retry-After'] == '30'
        world.harness.join()
    assert world.upstream.requests == 1
    assert world.start.call_count == 1
    assert stored_bytes() == BODY


def test_head_never_starts_or_follows_a_download(world):
    with app.test_client() as client:
        resp = client.head(URL)
    assert resp.status_code == 200
    world.start.assert_not_called()


def test_wait_fall_through_returns_the_existing_503(world):
    with app.test_client() as client:
        resp = client.get(URL)
        assert resp.status_code == 503
        assert resp.get_data() == b'Episode processing started, please retry'
        assert resp.headers['Retry-After'] == '30'
        assert ps._entries, 'the job still owns its entry'
        world.upstream.push(BODY)
        world.upstream.end()
    world.harness.join()
    assert stored_bytes() == BODY


def test_non_mp3_upstream_gets_503_and_is_stored_transcoded(world):
    world.upstream.headers['Content-Type'] = 'audio/mp4'
    world.codec['value'] = 'aac'
    world.upstream.push(b'\x00\x00\x00\x20ftypM4A ' + bytes(300))
    world.upstream.end()
    world.gate.clear()
    with app.test_client() as client:
        resp = client.get(URL)
    assert resp.status_code == 503
    assert resp.get_data() == b'Episode processing started, please retry'
    world.gate.set()
    world.harness.join()
    world.convert.assert_called_once()
    assert stored_bytes() == b'ID3transcoded'


def test_non_mp3_upstream_whose_job_finished_first_is_served_the_stored_transcode(world):
    world.upstream.headers['Content-Type'] = 'audio/mp4'
    world.codec['value'] = 'aac'
    world.upstream.push(b'\x00\x00\x00\x20ftypM4A ' + bytes(300))
    world.upstream.end()

    def start_and_finish(*args, **kwargs):
        started = world.harness.start(*args, **kwargs)
        world.harness.join()
        return started

    with patch('main_app.processing.start_background_processing', side_effect=start_and_finish), \
         app.test_client() as client:
        resp = client.get(URL)
    assert resp.status_code == 200 and resp.get_data() == b'ID3transcoded'
    world.convert.assert_called_once()


def test_mp3_content_type_with_aac_bytes_is_ineligible_and_transcoded(world):
    world.codec['value'] = 'aac'
    world.upstream.push(b'\xff\xf1\x50\x80' + bytes(300))
    world.upstream.end()
    world.gate.clear()
    with app.test_client() as client:
        resp = client.get(URL)
    assert resp.status_code == 503
    world.gate.set()
    world.harness.join()
    world.convert.assert_called_once()
    assert stored_bytes() == b'ID3transcoded'


def test_missing_content_length_gets_503_and_the_file_is_still_stored(world):
    world.upstream.headers.pop('Content-Length')
    world.upstream.push(BODY)
    world.upstream.end()
    world.gate.clear()
    with app.test_client() as client:
        resp = client.get(URL)
    assert resp.status_code == 503
    world.gate.set()
    world.harness.join()
    assert stored_bytes() == BODY


def test_manual_approval_feed_is_never_streamed_and_stays_gated(world):
    db.get_connection().execute("UPDATE podcasts SET require_manual_approval = 1 WHERE slug = ?", (SLUG,))
    db.get_connection().commit()
    world.upstream.push(BODY)
    world.upstream.end()
    with app.test_client() as client:
        resp = client.get(URL)
    assert resp.status_code == 503
    world.harness.join()
    assert db.get_episode(SLUG, EPISODE_ID)['approval_pending_at']


def test_upstream_failure_mid_stream_ends_the_body_short_and_publishes_nothing(world):
    world.upstream.push(HEAD)
    with app.test_client() as client:
        resp = get(client)
        chunks = iter(resp.response)
        assert next(chunks) == HEAD
        world.upstream.fail()
        with pytest.raises(ps.StreamAborted):
            next(chunks)
        resp.close()
    world.harness.join()
    assert world.harness.results == [False]
    assert db.get_episode(SLUG, EPISODE_ID)['status'] != 'processed'
    assert not storage.get_episode_path(SLUG, EPISODE_ID, version=0).exists()


def test_stalled_upstream_ends_the_stream_but_the_job_finishes(world, monkeypatch):
    monkeypatch.setattr(ps, 'STALL_SECONDS', SHORT)
    world.upstream.push(HEAD)
    with app.test_client() as client:
        resp = get(client)
        chunks = iter(resp.response)
        assert next(chunks) == HEAD
        with pytest.raises(ps.StreamAborted, match='stalled'):
            next(chunks)
        resp.close()
        world.upstream.push(TAIL)
        world.upstream.end()
    world.harness.join()
    assert stored_bytes() == BODY


def test_client_disconnect_still_stores_the_whole_file_and_leaks_no_handle(world):
    readers = []
    real_claim = ps.StreamEntry.claim

    def spy(self, fetched):
        reader = real_claim(self, fetched)
        readers.append((self, reader))
        return reader

    world.upstream.push(HEAD)
    with patch.object(ps.StreamEntry, 'claim', spy), app.test_client() as client:
        resp = get(client)
        assert next(iter(resp.response)) == HEAD
        resp.close()
        world.upstream.push(TAIL)
        world.upstream.end()
    world.harness.join()
    (entry, reader), = readers
    assert reader.closed and entry._fd is None
    assert stored_bytes() == BODY
    assert world.harness.results == [True]


def test_a_feed_that_is_not_pass_through_is_untouched(world):
    db.get_connection().execute("UPDATE podcasts SET passthrough_enabled = 0 WHERE slug = ?", (SLUG,))
    db.get_connection().commit()
    with patch.object(ps, 'expect') as expect, \
         patch('main_app.processing.start_background_processing', return_value=(True, 'started')) as start, \
         app.test_client() as client:
        resp = client.get(URL)
    assert resp.status_code == 503
    assert resp.get_data() == b'Episode processing started, please retry'
    expect.assert_not_called()
    start.assert_called_once()


@pytest.mark.parametrize('result', [(False, 'queue_busy:x:y'), (False, 'already_processing')])
def test_a_refused_start_leaves_no_entry_behind(world, result):
    with patch('main_app.processing.start_background_processing', return_value=result), \
         patch('main_app.routes.status_service', get_queue_position=MagicMock(return_value=1)), \
         app.test_client() as client:
        client.get(URL)
    assert ps._entries == {}


def test_an_exception_while_starting_leaves_no_entry_behind(world):
    with patch('main_app.processing.start_background_processing', side_effect=RuntimeError('boom')), \
         app.test_client() as client:
        try:
            client.get(URL)
        except RuntimeError:  # propagates when another module enabled exception propagation
            pass
    assert ps._entries == {}


def test_a_job_that_never_adopts_the_entry_is_abandoned_on_timeout(world):
    with patch('main_app.processing.start_background_processing', return_value=(True, 'started')), \
         app.test_client() as client:
        resp = client.get(URL)
    assert resp.status_code == 503 and ps._entries == {}


def test_head_check_passing_but_codec_not_mp3_streams_then_stores_transcoded_and_warns(world, caplog):
    world.codec['value'] = 'aac'
    world.upstream.push(HEAD)
    with caplog.at_level(logging.WARNING, logger='podcast.audio'), app.test_client() as client:
        resp = get(client)
        world.upstream.push(TAIL)
        world.upstream.end()
        assert b''.join(resp.response) == BODY
        resp.close()
        world.harness.join()
    assert stored_bytes() == b'ID3transcoded'
    assert 'streamed live but the stored copy is transcoded' in caplog.text


def test_job_failing_after_the_whole_body_was_streamed_records_the_download_once(world):
    readers = []
    real_claim = ps.StreamEntry.claim

    def spy(self, fetched):
        reader = real_claim(self, fetched)
        readers.append((self, reader))
        return reader

    world.upstream.push(BODY)
    world.upstream.end()
    with patch.object(ps.StreamEntry, 'claim', spy), \
         patch.object(processing.audio_processor, 'get_audio_duration', return_value=None), \
         patch.object(db, 'record_download') as record, app.test_client() as client:
        resp = get(client)
        assert b''.join(resp.response) == BODY
        resp.close()
        world.harness.join()
    record.assert_called_once()
    episode = db.get_episode(SLUG, EPISODE_ID)
    assert episode['status'] == 'failed' and episode['first_fetched_at'] is None
    (entry, reader), = readers
    assert reader.closed and entry._fd is None and ps._entries == {}


def test_a_job_that_finished_before_the_claim_is_served_from_the_stored_file(world):
    world.upstream.push(BODY)
    world.upstream.end()

    def start_and_finish(*args, **kwargs):
        started = world.harness.start(*args, **kwargs)
        world.harness.join()
        return started

    with patch('main_app.processing.start_background_processing', side_effect=start_and_finish), \
         patch.object(db, 'record_download') as record, app.test_client() as client:
        resp = client.get(URL)
    assert resp.status_code == 200 and resp.get_data() == BODY
    record.assert_called_once()
    assert db.get_episode(SLUG, EPISODE_ID)['first_fetched_at']


# --- through the in-process Culvert dispatcher ---

SLUG_KEY = 'ab' * 32
KEY = 'c' * 64


def test_dispatcher_sends_the_head_before_the_body_and_follows_the_download(world):
    secrets_crypto.reset_cache()
    db.set_secret(IDENTITY_KEYS[0], 'ee' * 32)
    db.set_secret(IDENTITY_KEYS[1], 'dd' * 32)
    db.set_secret(IDENTITY_KEYS[2], SLUG_KEY)
    for key, value in (('culvert_enabled', 'true'), ('feed_auth_enabled', 'true'),
                       ('feed_auth_key', KEY), ('allow_public_processing', 'true')):
        db.set_setting(key, value, is_default=False)
    from culvert_slug import slug_hash
    world.upstream.push(HEAD)
    try:
        resp = cd.dispatch(app, db, SLUG_KEY, 'GET', f'/episodes/{slug_hash(SLUG_KEY, SLUG)}/{EPISODE_ID}.mp3',
                           f'key={KEY}', {}, '203.0.113.7')
        assert resp.status == 200
        assert {k.lower(): v for k, v in resp.headers.items()}['content-length'] == str(len(BODY))
        pieces = iter(resp)
        assert next(pieces) == HEAD
        assert world.harness.jobs[0].is_alive(), 'the head and first bytes arrived mid-download'
        world.upstream.push(TAIL)
        world.upstream.end()
        assert HEAD + b''.join(pieces) == BODY
        assert not resp.failed
        resp.close()
        world.harness.join()
        assert stored_bytes() == BODY
    finally:
        for key in ('culvert_enabled', 'feed_auth_enabled', 'feed_auth_key', 'allow_public_processing'):
            db.set_setting(key, 'false', is_default=False)


def test_dispatcher_marks_a_short_stream_as_failed(world):
    secrets_crypto.reset_cache()
    db.set_secret(IDENTITY_KEYS[0], 'ee' * 32)
    db.set_secret(IDENTITY_KEYS[1], 'dd' * 32)
    db.set_secret(IDENTITY_KEYS[2], SLUG_KEY)
    for key, value in (('culvert_enabled', 'true'), ('feed_auth_enabled', 'true'),
                       ('feed_auth_key', KEY), ('allow_public_processing', 'true')):
        db.set_setting(key, value, is_default=False)
    from culvert_slug import slug_hash
    world.upstream.push(HEAD)
    try:
        resp = cd.dispatch(app, db, SLUG_KEY, 'GET', f'/episodes/{slug_hash(SLUG_KEY, SLUG)}/{EPISODE_ID}.mp3',
                           f'key={KEY}', {}, '203.0.113.7')
        pieces = iter(resp)
        assert next(pieces) == HEAD
        world.upstream.fail()
        assert list(pieces) == []
        assert resp.failed
    finally:
        for key in ('culvert_enabled', 'feed_auth_enabled', 'feed_auth_key', 'allow_public_processing'):
            db.set_setting(key, 'false', is_default=False)


def test_dispatcher_close_wakes_a_follower_blocked_on_a_stalled_download(world):
    secrets_crypto.reset_cache()
    db.set_secret(IDENTITY_KEYS[0], 'ee' * 32)
    db.set_secret(IDENTITY_KEYS[1], 'dd' * 32)
    db.set_secret(IDENTITY_KEYS[2], SLUG_KEY)
    for key, value in (('culvert_enabled', 'true'), ('feed_auth_enabled', 'true'),
                       ('feed_auth_key', KEY), ('allow_public_processing', 'true')):
        db.set_setting(key, value, is_default=False)
    from culvert_slug import slug_hash
    world.upstream.push(HEAD)
    try:
        resp = cd.dispatch(app, db, SLUG_KEY, 'GET', f'/episodes/{slug_hash(SLUG_KEY, SLUG)}/{EPISODE_ID}.mp3',
                           f'key={KEY}', {}, '203.0.113.7')
        pieces = iter(resp)
        assert next(pieces) == HEAD
        outcome = []
        sender = threading.Thread(target=lambda: outcome.append(list(pieces)))
        sender.start()
        resp.close()  # what the relay's cancel handler does from its reader thread
        sender.join(DEADLINE)
        assert not sender.is_alive() and outcome == [[]]
        world.upstream.push(TAIL)
        world.upstream.end()
        world.harness.join()
    finally:
        for key in ('culvert_enabled', 'feed_auth_enabled', 'feed_auth_key', 'allow_public_processing'):
            db.set_setting(key, 'false', is_default=False)
