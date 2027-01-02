"""The client with the real in-process dispatcher and Flask app behind a fake relay."""
import functools
from unittest.mock import patch

import pytest

from tests.app_bootstrap import bootstrap

_test_data_dir = bootstrap('culvert_client_dispatch_test_', passphrase='culvert-client-dispatch-pass')

import config  # noqa: E402
import culvert_dispatch as cd  # noqa: E402
import secrets_crypto  # noqa: E402
from culvert_identity import IDENTITY_KEYS  # noqa: E402
from culvert_slug import slug_hash  # noqa: E402
from culvert_status import State  # noqa: E402
from main_app import app, db, storage  # noqa: E402
from tests.helper_fake_culvert import FakeRelay, _no_proxy, running_client, wait_state  # noqa: E402,F401
from tests.unit.test_culvert_client import frames_until_end, req  # noqa: E402
from base_url import get_base_url  # noqa: E402
from rss_parser import RSS_RENDER_VERSION, render_marker, strip_render_marker  # noqa: E402
from utils.episode_paths import episode_relative_path  # noqa: E402

def _marked(rss):
    prologue = f'\n<!-- minuspod-rss-render-version:{RSS_RENDER_VERSION} -->\n{render_marker(get_base_url(), None)}\n'
    return rss.replace('<rss', prologue + '<rss', 1)


SLUG_KEY = 'ab' * 32
KEY = 'c' * 64
SLUG = 'example-podcast'
EP = 'a1b2c3d4e5f6'
RSS = '<?xml version="1.0"?><rss version="2.0"><channel><title>Example</title>' + (
    '<item><title>Episode</title></item>' * 40) + '</channel></rss>'
AUDIO = bytes(range(256)) * 4096  # 1 MiB


@pytest.fixture(autouse=True)
def world():
    db.set_setting('feed_auth_enabled', 'true', is_default=False)
    db.set_setting('feed_auth_key', KEY, is_default=False)
    db.set_setting('allow_public_processing', 'true', is_default=False)
    secrets_crypto.reset_cache()
    # Relayed documents are rewritten from the stored address, so it carries the slug key the calls use.
    db.set_secret(IDENTITY_KEYS[0], 'ee' * 32)
    db.set_secret(IDENTITY_KEYS[1], 'dd' * 32)
    db.set_secret(IDENTITY_KEYS[2], SLUG_KEY)
    db.set_setting('culvert_enabled', 'true', is_default=False)
    db.create_podcast(SLUG, f'local://{SLUG}', feed_type='local')
    db.upsert_episode(SLUG, EP, original_url=f'local://{EP}', status='discovered', title='Ep1')
    db.upsert_episode(SLUG, EP, status='processed', processed_version=1, processed_file=episode_relative_path(EP, 1))
    path = storage.get_episode_path(SLUG, EP, version=1)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(AUDIO)
    with patch('main_app.routes.get_feed_map', return_value={SLUG: {'in': f'local://{SLUG}', 'out': f'/{SLUG}'}}), \
         patch('main_app.feeds.refresh_rss_feed', side_effect=lambda slug, url, force=False, lock_timeout=None: storage.save_rss(slug, _marked(RSS))), \
         patch.object(config, 'URL_PREFIX', ''):
        yield
    db.delete_podcast(SLUG)
    db.set_setting('culvert_enabled', 'false', is_default=False)
    for key in IDENTITY_KEYS:
        db.clear_setting(key)
    secrets_crypto.reset_cache()
    db.set_setting('feed_auth_enabled', 'false', is_default=False)


def relayed(path, query, headers=None, stream_id=1, chunk_bytes=65536):
    dispatcher = functools.partial(cd.dispatch, app, db, SLUG_KEY)
    with FakeRelay() as relay, running_client(relay.url, dispatcher) as client:
        conn = relay.wait_conn(0)
        conn.send_ready(chunkBytes=chunk_bytes)
        wait_state(client, State.CONNECTED)
        conn.send({**req(stream_id, path), 'query': query, 'headers': headers or {}})
        seen = frames_until_end(conn, [stream_id])[stream_id]
    return seen['res'], b''.join(seen['chunks']), seen['chunks']


def test_hashed_feed_path_matches_a_direct_request():
    res, body, _ = relayed(f'/{slug_hash(SLUG_KEY, SLUG)}', f'key={KEY}')
    direct = app.test_client().get(f'/{SLUG}?key={KEY}')
    assert res['status'] == direct.status_code == 200
    # Only the local-address marker differs: a relayed copy does not name the local address.
    assert body == strip_render_marker(direct.get_data(as_text=True)).encode() and body.startswith(b'<?xml')


def test_ranged_audio_matches_a_direct_request_and_is_chunked():
    path = f'/episodes/{slug_hash(SLUG_KEY, SLUG)}/{EP}.mp3'
    res, body, chunks = relayed(path, f'key={KEY}', {'range': 'bytes=1000-300999'})
    direct = app.test_client().get(f'/episodes/{SLUG}/{EP}.mp3?key={KEY}', headers={'Range': 'bytes=1000-300999'})
    assert res['status'] == direct.status_code == 206
    assert res['headers']['content-range'] == direct.headers['Content-Range']
    assert body == direct.data == AUDIO[1000:301000]
    assert max(map(len, chunks)) <= 65536 and len(chunks) > 1


def test_whole_audio_file_is_byte_identical():
    res, body, _ = relayed(f'/episodes/{slug_hash(SLUG_KEY, SLUG)}/{EP}.mp3', f'key={KEY}')
    assert res['status'] == 200 and body == AUDIO


def test_a_request_without_the_feed_key_is_refused_like_a_listener():
    res, body, _ = relayed(f'/episodes/{slug_hash(SLUG_KEY, SLUG)}/{EP}.mp3', '')
    assert res['status'] in (401, 403, 404) and body != AUDIO
