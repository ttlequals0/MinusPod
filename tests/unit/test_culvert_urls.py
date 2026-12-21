"""Culvert address helpers: base and feed URLs, activity, and rewriting only real links."""
import pytest

from tests.app_bootstrap import bootstrap

_test_data_dir = bootstrap('culvert_urls_test_', passphrase='culvert-urls-pass')

import culvert_urls as cu  # noqa: E402
from culvert_identity import ensure_identity  # noqa: E402
from culvert_slug import slug_hash  # noqa: E402
from main_app import app  # noqa: E402

LOCAL = 'https://pods.example.com'
SERVER = 'https://culvert.example.com'
TOKEN = 'ab' * 32
SLUG_KEY = 'cd' * 32
KEY = 'e' * 64
EP = 'a1b2c3d4e5f6'
ADDRESS = cu.RemoteAddress(SERVER, TOKEN, SLUG_KEY)


def h(slug):
    return slug_hash(SLUG_KEY, slug)


def rewrite(url):
    return cu.to_remote(url, LOCAL, ADDRESS, app.url_map.bind(cu._HOST))


def test_remote_base_replaces_the_local_base():
    assert cu.remote_base(SERVER + '/', TOKEN) == f'{SERVER}/r/{TOKEN}'
    assert ADDRESS.base == f'{SERVER}/r/{TOKEN}'


def test_remote_feed_url_hashes_the_slug_and_keeps_recents_fixed():
    assert cu.remote_feed_url(ADDRESS, 'example-podcast', KEY) == f'{ADDRESS.base}/{h("example-podcast")}?key={KEY}'
    assert cu.remote_feed_url(ADDRESS, 'recents') == f'{ADDRESS.base}/recents'


@pytest.mark.parametrize('local, remote', [
    (f'{LOCAL}/example-podcast?key={KEY}', f'/{h("example-podcast")}?key={KEY}'),
    (f'{LOCAL}/episodes/example-podcast/{EP}.mp3?key={KEY}', f'/episodes/{h("example-podcast")}/{EP}.mp3?key={KEY}'),
    (f'{LOCAL}/episodes/example-podcast/{EP}-v2.mp3', f'/episodes/{h("example-podcast")}/{EP}-v2.mp3'),
    (f'{LOCAL}/episodes/a/{EP}.vtt?key={KEY}', f'/episodes/{h("a")}/{EP}.vtt?key={KEY}'),
    (f'{LOCAL}/episodes/a-b/{EP}/chapters.json?key={KEY}', f'/episodes/{h("a-b")}/{EP}/chapters.json?key={KEY}'),
    (f'{LOCAL}/episodes/a/{EP}/artwork?key={KEY}', f'/episodes/{h("a")}/{EP}/artwork?key={KEY}'),
    (f'{LOCAL}/a/cover-minuspod-1a2b3c4d-{KEY}.jpg', f'/{h("a")}/cover-minuspod-1a2b3c4d-{KEY}.jpg'),
    (f'{LOCAL}/a/cover-minuspod-1a2b3c4d.jpg?key={KEY}', f'/{h("a")}/cover-minuspod-1a2b3c4d.jpg?key={KEY}'),
    (f'{LOCAL}/recents/cover-minuspod.jpg', '/recents/cover-minuspod.jpg'),
    (f'{LOCAL}/recents', '/recents'),
    (f'/episodes/a/{EP}/chapter-images/{"0" * 64}.jpg', f'/episodes/{h("a")}/{EP}/chapter-images/{"0" * 64}.jpg'),
])
def test_feed_links_map_to_the_remote_form(local, remote):
    assert rewrite(local) == ADDRESS.base + remote


@pytest.mark.parametrize('url', [
    f'{LOCAL}/ui/feeds/example-podcast/episodes/{EP}',
    f'{LOCAL}/health',
    f'{LOCAL}/api/v1/feeds',
    'https://cdn.example.org/example-podcast/cover.jpg',
    f'{LOCAL}.evil.example/example-podcast',
    '//cdn.example.org/example-podcast',
    'mailto:host@example.com',
    '',
])
def test_other_links_are_left_alone(url):
    assert rewrite(url) == url


def test_a_slug_that_is_a_prefix_of_another_hashes_only_its_own():
    first = rewrite(f'{LOCAL}/episodes/example/{EP}.mp3')
    second = rewrite(f'{LOCAL}/episodes/example-podcast/{EP}.mp3')
    assert h('example') in first and h('example-podcast') not in first
    assert h('example-podcast') in second and h('example') not in second.replace(h('example-podcast'), '')


def feed(*parts):
    return '<?xml version="1.0"?><rss><channel>' + ''.join(parts) + '</channel></rss>'


def test_rewrite_feed_links_changes_links_and_not_text():
    enclosure = f'<enclosure url="{LOCAL}/episodes/a/{EP}.mp3?key={KEY}" type="audio/mpeg" />'
    rss = feed(
        f'<link>{LOCAL}/a</link>',
        f'<description><![CDATA[See {LOCAL}/a and <enclosure url="{LOCAL}/episodes/a/{EP}.mp3"> a]]></description>',
        f'<title>a talks about {LOCAL}/a</title>',
        '<!-- <enclosure url="' + f'{LOCAL}/episodes/a/{EP}.mp3' + '" /> -->',
        f'<item>{enclosure}<itunes:image href="{LOCAL}/episodes/a/{EP}/artwork?key={KEY}" /></item>',
        f'<image><url>{LOCAL}/a/cover-minuspod-{KEY}.jpg</url><link>{LOCAL}/a</link></image>',
        f'<podcast:transcript url="{LOCAL}/episodes/a/{EP}.vtt?key={KEY}" type="text/vtt" />',
        f'<podcast:chapters url="{LOCAL}/episodes/a/{EP}/chapters.json?key={KEY}" type="application/json+chapters" />',
        '<itunes:image href="https://cdn.example.org/a.jpg" />',
    )
    out = cu.rewrite_feed_links(rss, LOCAL, ADDRESS, app.url_map)
    assert f'<enclosure url="{ADDRESS.base}/episodes/{h("a")}/{EP}.mp3?key={KEY}"' in out
    assert f'href="{ADDRESS.base}/episodes/{h("a")}/{EP}/artwork?key={KEY}"' in out
    assert f'<url>{ADDRESS.base}/{h("a")}/cover-minuspod-{KEY}.jpg</url>' in out
    assert f'<link>{ADDRESS.base}/{h("a")}</link>' in out
    assert f'url="{ADDRESS.base}/episodes/{h("a")}/{EP}.vtt?key={KEY}"' in out
    assert f'url="{ADDRESS.base}/episodes/{h("a")}/{EP}/chapters.json?key={KEY}"' in out
    assert 'href="https://cdn.example.org/a.jpg"' in out
    # The mentions in text, CDATA and a comment are exactly as they were.
    assert f'<title>a talks about {LOCAL}/a</title>' in out
    assert f'<![CDATA[See {LOCAL}/a and <enclosure url="{LOCAL}/episodes/a/{EP}.mp3"> a]]>' in out
    assert f'<!-- <enclosure url="{LOCAL}/episodes/a/{EP}.mp3" /> -->' in out
    assert out.count(LOCAL) == 4


def test_a_feed_with_no_links_is_returned_unchanged():
    rss = feed('<title>Show</title>')
    assert cu.rewrite_feed_links(rss, LOCAL, ADDRESS, app.url_map) == rss


@pytest.fixture
def identity_db(encrypted_db):
    return encrypted_db


def test_culvert_is_inactive_until_enabled_with_a_usable_identity(identity_db):
    db_ = identity_db
    assert not cu.culvert_active(db_)
    ensure_identity(db_)
    assert not cu.culvert_active(db_)  # created but not switched on
    db_.set_setting('culvert_enabled', 'true', is_default=False)
    assert cu.culvert_active(db_)
    address = cu.remote_address(db_)
    assert address.server_url == 'https://culvert.minuspod.app'
    assert address.base == f'https://culvert.minuspod.app/r/{address.route_token}'
    assert cu.remote_feed_url_for(db_, 'a', KEY) == f'{address.base}/{slug_hash(address.slug_key, "a")}?key={KEY}'


def test_a_partial_identity_is_inactive(identity_db):
    identity_db.set_setting('culvert_enabled', 'true', is_default=False)
    identity_db.set_setting('culvert_route_token', 'x', is_default=False)
    assert not cu.culvert_active(identity_db)
    assert cu.remote_feed_url_for(identity_db, 'a') is None


def test_http_is_used_only_for_a_loopback_server(identity_db):
    ensure_identity(identity_db)
    identity_db.set_setting('culvert_enabled', 'true', is_default=False)
    identity_db.set_setting('culvert_server_url', 'http://culvert.example.com', is_default=False)
    assert not cu.culvert_active(identity_db)
    identity_db.set_setting('culvert_server_url', 'http://localhost:8788', is_default=False)
    assert cu.remote_address(identity_db).base.startswith('http://localhost:8788/r/')


def test_server_and_identity_stay_together_during_a_reset(identity_db, monkeypatch):
    from culvert_identity import reset_identity

    db_ = identity_db
    old = ensure_identity(db_).identity
    db_.set_setting('culvert_enabled', 'true', is_default=False)
    db_.set_setting('culvert_server_url', SERVER, is_default=False)
    read_rows = db_.settings_with_prefix
    read_setting = db_.get_setting
    changed = []

    def reset_after_read():
        if changed:
            return
        changed.append(True)
        with db_.settings_transaction():
            reset_identity(db_)
            db_.set_setting('culvert_server_url', 'https://new-relay.example.com', is_default=False)

    def snapshot(prefix):
        rows = read_rows(prefix)
        reset_after_read()
        return rows

    def individual(key):
        value = read_setting(key)
        if key == 'culvert_server_url':
            reset_after_read()
        return value

    monkeypatch.setattr(db_, 'settings_with_prefix', snapshot)
    monkeypatch.setattr(db_, 'get_setting', individual)
    address = cu.build_remote_address(db_)
    assert changed
    assert address == cu.RemoteAddress(SERVER, old.route_token, old.slug_key)
