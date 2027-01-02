"""A publisher's URLs inside a cached feed never decide the server's base address, key state or any re-keying."""
import re
from datetime import timedelta
from unittest.mock import patch

import pytest

from tests.app_bootstrap import bootstrap
from tests.client_helpers import issue_device
from utils.time import utc_now, utc_now_iso

bootstrap('cached_feed_trust_', secret_key='cached-feed-trust-secret', passphrase='cached-feed-trust-passphrase')

import culvert_urls  # noqa: E402
import database  # noqa: E402
import main_app.feeds as feeds_mod  # noqa: E402
import main_app.routes as routes_mod  # noqa: E402
from api import limiter  # noqa: E402
from config import PROCESSING_MODE_COLUMN_UPDATES  # noqa: E402
from main_app import app, db as app_db  # noqa: E402
import media_address  # noqa: E402
from rss_parser import RSS_RENDER_VERSION, extract_cached_base_url  # noqa: E402

BASE = 'https://your-server.example.com:8000'
GLOBAL_KEY = 'e' * 64
FAKE_KEY = 'a' * 64
SLUG = 'example-podcast'
EP = 'a1b2c3d4e5f6'
NESTED_OWN = f'https://tracker.example.net/redirect?u={BASE}/episodes/{SLUG}/{EP}.mp3?key={FAKE_KEY}'
PATH_SHAPED = f'https://cdn.example.com/episodes/{SLUG}/{EP}.mp3?key={FAKE_KEY}'
URL = re.compile(r'https?://[^\s"\'<>\]]+')
RFC822 = '%a, %d %b %Y %H:%M:%S +0000'

pytestmark = pytest.mark.usefixtures('no_feed_fetch')


def _rss(enclosure, item_link='https://example.com/ep', description='plain', extra_item=''):
    when = (utc_now() - timedelta(hours=1)).strftime(RFC822)
    return (
        '<?xml version="1.0"?><rss version="2.0" xmlns:podcast="https://podcastindex.org/namespace/1.0" '
        'xmlns:content="http://purl.org/rss/1.0/modules/content/" xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd">'
        '<channel><title>Show</title><link>https://example.com/show</link>'
        '<description>d</description>'
        f'<item><title>Ep</title><guid>g1</guid><link>{item_link}</link><pubDate>{when}</pubDate>'
        f'<description><![CDATA[{description}]]></description>'
        f'<content:encoded><![CDATA[{description}]]></content:encoded>'
        f'{extra_item}'
        f'<enclosure url="{enclosure.replace("&", "&amp;")}" length="5" type="audio/mpeg"/></item></channel></rss>')


@pytest.fixture
def db(preserve_setting):
    database.Database._instance = app_db
    for key in ('base_url', 'feed_auth_enabled', 'feed_auth_key', 'app_password'):
        preserve_setting(key)
    app_db.set_setting('base_url', BASE, is_default=False)
    app_db.set_setting('feed_auth_enabled', 'true', is_default=False)
    app_db.set_setting('feed_auth_key', GLOBAL_KEY, is_default=False)
    app_db.set_setting('app_password', '')
    conn = app_db.get_connection()
    conn.execute('DELETE FROM device_tokens')
    conn.execute('DELETE FROM auth_failures')
    conn.commit()
    if app_db.get_podcast_row(SLUG):
        app_db.delete_podcast(SLUG)
    app_db.create_podcast(SLUG, f'https://example.com/{SLUG}.xml', 'Show')
    app_db.upsert_episode(SLUG, EP, title='Ep', original_url='https://cdn.example.com/x.mp3', status='discovered')
    feeds_mod.invalidate_feed_cache()
    app.config['TESTING'] = True
    limiter.enabled = False
    yield app_db
    limiter.enabled = True
    limiter.reset()
    app_db.delete_podcast(SLUG)
    (routes_mod.storage.get_podcast_dir(SLUG) / 'modified-rss.xml').unlink(missing_ok=True)
    feeds_mod.invalidate_feed_cache()


def _render(db, body, *, mode='standard'):
    db.update_podcast(SLUG, **PROCESSING_MODE_COLUMN_UPDATES[mode], last_checked_at=utc_now_iso())
    podcast = db.get_podcast_by_slug(SLUG)
    feeds_mod._render_and_save_served_rss(SLUG, body, feeds_mod.rss_parser.parse_feed(body, source=SLUG), podcast)
    db.update_podcast(SLUG, last_checked_at=utc_now_iso())
    feeds_mod.invalidate_feed_cache()
    return routes_mod.storage.get_rss(SLUG)


def _keys(db):
    return {
        'global': GLOBAL_KEY,
        'subscriber': db.create_feed_subscriber_key(SLUG, 'Phone')['token'],
        'device': issue_device(db, db.first_profile_id(), 'phone')['feed_key'],
    }


def _keyed_foreign_urls(body, key):
    """URLs outside this server that carry a feed key."""
    return [u for u in URL.findall(body.replace('&amp;', '&'))
            if (key in u or GLOBAL_KEY in u) and not u.startswith(BASE + '/')]


def _serve_all(client, db):
    served = {}
    for kind, key in _keys(db).items():
        response = client.get(f'/{SLUG}?key={key}')
        assert response.status_code == 200, (kind, response.status_code)
        served[kind] = (key, response.get_data(as_text=True))
    return served


NESTED = [('nested-own-base', NESTED_OWN)]
LOCATIONS = {
    'item-link': lambda n: dict(item_link=n),
    'description': lambda n: dict(description=f'<a href="{n}">listen</a> {n}'),
    'podcast-chapters': lambda n: dict(extra_item=f'<podcast:chapters url="{n}" type="application/json"/>'),
    'podcast-transcript': lambda n: dict(extra_item=f'<podcast:transcript url="{n}" type="text/vtt"/>'),
}


@pytest.mark.parametrize('location', list(LOCATIONS))
def test_a_nested_own_base_url_gets_no_key(db, location):
    body = _rss('https://cdn.example.com/audio/ep.mp3', **LOCATIONS[location](NESTED_OWN))
    with app.test_client() as client:
        _render(db, body)
        for kind, (key, served) in _serve_all(client, db).items():
            assert not _keyed_foreign_urls(served, key), (kind, _keyed_foreign_urls(served, key))
            assert NESTED_OWN.replace(FAKE_KEY, key) not in served.replace('&amp;', '&'), kind


@pytest.mark.parametrize('mode', ['standard', 'passthrough', 'direct'])
def test_a_path_shaped_publisher_enclosure_cannot_steer_the_base(db, mode):
    with app.test_client() as client:
        cached = _render(db, _rss(PATH_SHAPED), mode=mode)
        for kind, (key, body) in _serve_all(client, db).items():
            assert not _keyed_foreign_urls(body, key), kind
        assert extract_cached_base_url(cached) in (BASE, None)


def test_a_hostile_link_cannot_move_the_served_address(db):
    body = _rss('https://cdn.example.com/audio/ep.mp3', item_link=NESTED_OWN)
    with app.test_client() as client, patch('main_app.routes.served_base_url', return_value='https://other.example.org'):
        _render(db, body)
        served = client.get(f'/{SLUG}?key={GLOBAL_KEY}').get_data(as_text=True)
    assert 'tracker.example.net/redirect?u=' + BASE in served.replace('&amp;', '&')
    assert 'https://other.example.org/episodes/' in served


def test_the_culvert_rewrite_leaves_nested_urls_alone(db):
    rss = (f'<rss><channel><link>{NESTED_OWN}</link><item>'
           f'<enclosure url="{BASE}/episodes/{SLUG}/{EP}.mp3?key={GLOBAL_KEY}" type="audio/mpeg" />'
           f'<description><![CDATA[<a href="{NESTED_OWN}">x</a>]]></description></item></channel></rss>')
    address = culvert_urls.RemoteAddress('https://relay.example.org', 't' * 16, 'abcdef')
    with app.app_context():
        out = culvert_urls.rewrite_feed_links(rss, BASE, address)
    assert f'<link>{NESTED_OWN}</link>' in out
    assert f'<a href="{NESTED_OWN}">' in out
    assert f'url="{BASE}/episodes' not in out


def test_the_marker_states_the_render_base_and_key_state(db):
    cached = _render(db, _rss('https://cdn.example.com/a.mp3'))
    assert f'minuspod-rss-render-version:{RSS_RENDER_VERSION}' in cached
    assert extract_cached_base_url(cached) == BASE
    assert GLOBAL_KEY not in re.search(r'<!-- minuspod-rss-render:[^>]*-->', cached).group(0)


def test_a_relayed_copy_does_not_carry_the_local_address_marker(db):
    from rss_parser import strip_render_marker
    cached = _render(db, _rss('https://cdn.example.com/a.mp3'))
    assert BASE in cached and BASE not in strip_render_marker(cached).split('<channel>')[0]


# --- a mismatch that cannot heal never fetches once per request ---------------------------

def _stale_base_cache(db):
    cached = _render(db, _rss('https://cdn.example.com/a.mp3'))
    routes_mod.storage.save_rss(SLUG, cached.replace(f'base={BASE.replace("-", "%2D")}', 'base=https://old.example.org')
                                .replace(BASE + '/episodes', 'https://old.example.org/episodes'))
    feeds_mod.invalidate_feed_cache()


def test_a_mismatch_that_cannot_heal_fetches_at_most_once_in_the_hold_window(db):
    _stale_base_cache(db)
    with app.test_client() as client, patch('main_app.feeds.refresh_rss_feed') as refresh:
        for _ in range(10):
            assert client.get(f'/{SLUG}?key={GLOBAL_KEY}').status_code == 200
            db.update_podcast(SLUG, last_refresh_attempt_at=utc_now_iso())
    assert refresh.call_count <= 1


def test_a_feed_in_step_with_its_marker_never_fetches(db):
    _render(db, _rss('https://cdn.example.com/a.mp3'))
    with app.test_client() as client, patch('main_app.feeds.refresh_rss_feed') as refresh:
        for _ in range(10):
            assert client.get(f'/{SLUG}?key={GLOBAL_KEY}').status_code == 200
    refresh.assert_not_called()


def test_a_failing_refresh_under_a_hold_is_not_retried(db):
    _stale_base_cache(db)
    db.update_podcast(SLUG, retry_after_until=(utc_now() + timedelta(hours=1)).strftime('%Y-%m-%dT%H:%M:%SZ'))
    with app.test_client() as client, patch('main_app.feeds.refresh_rss_feed') as refresh:
        for _ in range(5):
            client.get(f'/{SLUG}?key={GLOBAL_KEY}')
    refresh.assert_not_called()


# --- the marker is read only from the server-written prologue ---------------------------------

FORGED = '<!-- minuspod-rss-render: base=https://evil.example.net key=none -->'
FORGED_KEYED = f'<!-- minuspod-rss-render: base={BASE} key=0000000000000000 -->'


def test_unparsed_upstream_content_is_never_stored_as_the_served_feed(db):
    junk = f'<?xml version="1.0"?>\n<!-- minuspod-rss-render-version:{RSS_RENDER_VERSION} -->\n{FORGED}\nnot a feed'
    good = _render(db, _rss('https://cdn.example.com/a.mp3'))
    with patch('main_app.feeds.rss_parser.fetch_feed', return_value=junk):
        assert feeds_mod.rebuild_served_rss(SLUG, db.get_podcast_by_slug(SLUG)) is False
    assert routes_mod.storage.get_rss(SLUG) == good


def test_a_marker_outside_the_prologue_is_not_read(db):
    from rss_parser import render_marker
    planted = f'<?xml version="1.0"?><rss><channel>{render_marker(BASE, None)}</channel></rss>'
    assert extract_cached_base_url(planted) is None
    assert extract_cached_base_url(f'<!-- x -->\n{render_marker(BASE, None)}') is None


# --- only the links the renderer writes are re-keyed ------------------------------------------

def _served_as_subscriber(db, cached):
    routes_mod.storage.save_rss(SLUG, cached)
    feeds_mod.invalidate_feed_cache()
    sub = db.create_feed_subscriber_key(SLUG, 'Phone')['token']
    with app.test_client() as client:
        return sub, client.get(f'/{SLUG}?key={sub}').get_data(as_text=True)


def _with_publisher_text(db, text_in_item):
    cached = _render(db, _rss('https://cdn.example.com/a.mp3'))
    return _served_as_subscriber(db, cached.replace('<item>', f'<item>{text_in_item}', 1))


OWN_URL = f'{BASE}/episodes/{SLUG}/{EP}.mp3?key={FAKE_KEY}'


@pytest.mark.parametrize('name,text', [
    ('cdata-start', f'<description><![CDATA[{OWN_URL}]]></description>'),
    ('apostrophe', f'<foo:x xmlns:foo="urn:x" a=\'https://t.example.net/?u=\'{OWN_URL}\'\'/>'),
    ('publisher-link', f'<link>{OWN_URL}</link>'),
    ('plain-text', f'<foo:x xmlns:foo="urn:x">{OWN_URL}</foo:x>'),
], ids=lambda v: v if isinstance(v, str) and len(v) < 20 else None)
def test_publisher_text_equal_to_a_server_url_is_not_re_keyed(db, name, text):
    sub, served = _with_publisher_text(db, text)
    assert OWN_URL.replace('&', '&amp;') in served or OWN_URL in served
    assert f'{SLUG}/{EP}.mp3?key={FAKE_KEY}' in served


def test_every_link_the_renderer_writes_is_keyed_for_a_subscriber(db):
    cached = _render(db, _rss('https://cdn.example.com/a.mp3'))
    sub, served = _served_as_subscriber(db, cached)
    assert GLOBAL_KEY not in served
    assert re.search(rf'<enclosure url="{re.escape(BASE)}/episodes/{SLUG}/\w+\.mp3\?key={re.escape(sub)}"', served)


# --- key state is never served stale ----------------------------------------------------------

def _hold(db):
    db.update_podcast(SLUG, retry_after_until=(utc_now() + timedelta(hours=1)).strftime('%Y-%m-%dT%H:%M:%SZ'))


def test_every_link_form_the_renderer_emits_is_re_keyed(db):
    from rss_parser import render_marker
    k = GLOBAL_KEY
    cached = (f'<?xml version="1.0" encoding="UTF-8"?>\n<!-- minuspod-rss-render-version:{RSS_RENDER_VERSION} -->\n'
              f'{render_marker(BASE, k)}\n<rss xmlns:itunes="i" xmlns:podcast="p"><channel>'
              f'<image>\n  <url>{BASE}/{SLUG}/cover-minuspod-abcd1234-{k}.jpg</url>\n</image>'
              f'<itunes:image href="{BASE}/{SLUG}/cover-minuspod-abcd1234-{k}.jpg" />'
              f'<item><enclosure url="{BASE}/episodes/{SLUG}/{EP}.mp3?key={k}" type="audio/mpeg" />'
              f'<podcast:transcript url="{BASE}/episodes/{SLUG}/{EP}.vtt?key={k}" type="text/vtt" />'
              f'<podcast:chapters url="{BASE}/episodes/{SLUG}/{EP}/chapters.json?key={k}" type="x" />'
              f'<itunes:image href="{BASE}/episodes/{SLUG}/{EP}/artwork?key={k}" /></item></channel></rss>')
    sub, served = _served_as_subscriber(db, cached)
    assert k not in served
    assert served.count(sub) == 6


# --- a forged marker is never read, and nothing is deleted from publisher text ----------------

def test_a_forged_marker_in_the_channel_an_item_or_cdata_is_never_read(db):
    from rss_parser import render_marker
    body = _rss('https://cdn.example.com/a.mp3', description=f'text {FORGED} more',
                extra_item=FORGED).replace('<channel>', f'<channel>{FORGED}', 1)
    cached = _render(db, body)
    assert cached.startswith('<?xml version="1.0" encoding="UTF-8"?>\n<!-- minuspod-rss-render-version:')
    assert cached.index(render_marker(BASE, GLOBAL_KEY)) < cached.find('evil.example.net')
    assert extract_cached_base_url(cached) == BASE
    assert f'text {FORGED} more' in cached  # publisher text reaches the feed byte for byte


def test_a_forged_prologue_after_the_upstream_declaration_is_never_first(db):
    from rss_parser import render_marker
    body = _rss('https://cdn.example.com/a.mp3').replace(
        '<?xml version="1.0"?>',
        f'<?xml version="1.0"?><!-- minuspod-rss-render-version:{RSS_RENDER_VERSION} -->{FORGED}', 1)
    cached = _render(db, body)
    assert cached.index(render_marker(BASE, GLOBAL_KEY)) < cached.find('evil.example.net') or 'evil.example.net' not in cached
    assert extract_cached_base_url(cached) == BASE


def test_a_forged_first_prologue_in_the_cache_is_refused_when_its_base_is_foreign(db):
    cached = _render(db, _rss('https://cdn.example.com/a.mp3'))
    forged = cached.replace(f'base={BASE.replace("-", "%2D")} key=', 'base=https://evil.example.net key=', 1)
    routes_mod.storage.save_rss(SLUG, forged.replace(GLOBAL_KEY, 'b' * 64, 1))
    db.set_setting('feed_auth_enabled', 'false', is_default=False)
    with app.test_client() as client, patch('main_app.feeds.refresh_rss_feed'):
        response = client.get(f'/{SLUG}')
    assert response.status_code == 503


# --- the key state of a cached feed changes locally, with no upstream fetch ---------------------

def _served(client, path):
    with patch('main_app.feeds.refresh_rss_feed') as refresh:
        response = client.get(path)
    refresh.assert_not_called()
    return response


def _server_links(body):
    return [u for u in URL.findall(body.replace('&amp;', '&')) if u.startswith(BASE + '/')]


def _cached_with_publisher_text(db):
    own = f'{BASE}/episodes/{SLUG}/{EP}.mp3'
    cached = _render(db, _rss('https://cdn.example.com/a.mp3', description=f'<a href="{own}?key={FAKE_KEY}">x</a>',
                              item_link=f'https://tracker.example.net/r?u={own}'))
    assert f'key={FAKE_KEY}' in cached
    return cached


def test_auth_turned_off_under_a_hold_serves_without_any_key(db):
    _cached_with_publisher_text(db)
    db.set_setting('feed_auth_enabled', 'false', is_default=False)
    _hold(db)
    with app.test_client() as client:
        body = _served(client, f'/{SLUG}').get_data(as_text=True)
        sub = _served(client, f'/{SLUG}?key={db.create_feed_subscriber_key(SLUG, "Phone")["token"]}').get_data(as_text=True)
    for text in (body, sub):
        assert GLOBAL_KEY not in text
        assert all('key=' not in u for u in re.findall(r'<enclosure url="([^"]+)"', text))
        assert f'key={FAKE_KEY}' in text  # publisher text is untouched


def test_auth_turned_on_under_a_hold_keys_every_server_link_and_no_publisher_text(db):
    db.set_setting('feed_auth_enabled', 'false', is_default=False)
    _cached_with_publisher_text(db)
    db.set_setting('feed_auth_enabled', 'true', is_default=False)
    _hold(db)
    with app.test_client() as client:
        text = _served(client, f'/{SLUG}?key={GLOBAL_KEY}').get_data(as_text=True)
    enclosures = re.findall(r'<enclosure url="([^"]+)"', text)
    assert enclosures and all(u.endswith(f'?key={GLOBAL_KEY}') for u in enclosures)
    assert f'<a href="{BASE}/episodes/{SLUG}/{EP}.mp3?key={FAKE_KEY}">' in text
    assert f'https://tracker.example.net/r?u={BASE}/episodes/{SLUG}/{EP}.mp3</link>' in text


def test_a_regenerated_key_under_a_hold_serves_only_the_new_key(db):
    _cached_with_publisher_text(db)
    new_key = 'd' * 64
    db.set_setting('feed_auth_key', new_key, is_default=False)
    _hold(db)
    with app.test_client() as client:
        text = _served(client, f'/{SLUG}?key={new_key}').get_data(as_text=True)
        sub = db.create_feed_subscriber_key(SLUG, 'Phone')['token']
        subscribed = _served(client, f'/{SLUG}?key={sub}').get_data(as_text=True)
    assert GLOBAL_KEY not in text and new_key in text
    assert GLOBAL_KEY not in subscribed and new_key not in subscribed and sub in subscribed


def test_the_re_keyed_feed_becomes_the_cache_and_its_marker_follows(db):
    from rss_parser import extract_cached_feed_key_id, feed_key_id
    _cached_with_publisher_text(db)
    db.set_setting('feed_auth_enabled', 'false', is_default=False)
    _hold(db)
    with app.test_client() as client:
        _served(client, f'/{SLUG}')
    stored = routes_mod.storage.get_rss(SLUG)
    assert extract_cached_feed_key_id(stored) == feed_key_id(None) and GLOBAL_KEY not in stored


# --- feeds cached before the marker existed ------------------------------------------------------

def _legacy(body_links, prologue=True):
    head = ('<?xml version="1.0" encoding="UTF-8"?>\n<!-- minuspod-rss-render-version:8 -->\n' if prologue else '')
    return f'{head}<rss><channel><title>T</title>{body_links}</channel></rss>'


def _legacy_enclosure(slug, key=None):
    return f'<item><enclosure url="{BASE}/episodes/{slug}/{EP}.mp3{f"?key={key}" if key else ""}" type="audio/mpeg" /></item>'


def _reset_stamp_gate(db):
    db.get_connection().execute("DELETE FROM schema_migrations WHERE name = 'served_feed_render_marker_once'")
    db.get_connection().commit()


def test_a_publisher_enclosure_never_decides_a_legacy_feeds_marker(db):
    from feed_key_state import stamp_legacy_feed
    hostile = f'<item><enclosure url="https://cdn.example.com/episodes/{SLUG}/a.mp3?key={FAKE_KEY}" /></item>'
    assert stamp_legacy_feed(SLUG, _legacy(hostile), BASE) is None
    mixed = _legacy_enclosure(SLUG, GLOBAL_KEY) + _legacy_enclosure(SLUG)
    assert stamp_legacy_feed(SLUG, _legacy(mixed), BASE) is None


def test_the_cover_token_is_re_keyed_the_way_the_renderer_writes_it():
    from feed_key_state import rekey_cached_feed
    from rss_parser import render_marker
    cover = f'{BASE}/{SLUG}/cover-minuspod-abcd1234'
    cached = (f'<?xml version="1.0" encoding="UTF-8"?>\n<!-- minuspod-rss-render-version:{RSS_RENDER_VERSION} -->\n'
              f'{render_marker(BASE, GLOBAL_KEY)}\n<rss><channel><image>\n  <url>{cover}-{GLOBAL_KEY}.jpg</url>\n</image>'
              f'<itunes:image href="{cover}-{GLOBAL_KEY}.jpg" /></channel></rss>')
    assert f'{cover}.jpg</url>' in rekey_cached_feed(cached, None, SLUG)
    assert f'{cover}-{"d" * 64}.jpg</url>' in rekey_cached_feed(cached, 'd' * 64, SLUG)


# --- only the exact shapes the renderer writes, in this feed, are server links ------------------

PUBLISHER_ART = f'{BASE}/episodes/{SLUG}/x.jpg?v=1&amp;size=big'
OTHER_FEED_EP = f'{BASE}/episodes/other-show/{EP}.mp3?key={FAKE_KEY}'


def _marked(body, key=GLOBAL_KEY, version=RSS_RENDER_VERSION):
    from rss_parser import render_marker
    return (f'<?xml version="1.0" encoding="UTF-8"?>\n<!-- minuspod-rss-render-version:{version} -->\n'
            f'{render_marker(BASE, key)}\n<rss xmlns:itunes="i"><channel><title>T</title>{body}</channel></rss>')


def _with_channel_art(body, href):
    return body.replace('<description>d</description>', f'<description>d</description><itunes:image href="{href}"/>', 1)


def test_publisher_artwork_on_the_servers_own_domain_is_kept_unless_it_is_a_server_link(db):
    media = f'{BASE}/media/cover.jpg'
    kept = _render(db, _with_channel_art(_rss('https://cdn.example.com/a.mp3', extra_item=f'<itunes:image href="{media}"/>'), media))
    assert f'<url>{media}</url>' in kept and kept.count(f'<itunes:image href="{media}" />') == 2


def test_a_publisher_value_exactly_like_a_server_link_is_dropped(db):
    cover = f'{BASE}/{SLUG}/cover-minuspod-abcd1234.jpg'
    artwork = f'{BASE}/episodes/{SLUG}/{EP}/artwork'
    dropped = _render(db, _with_channel_art(_rss('https://cdn.example.com/a.mp3', extra_item=f'<itunes:image href="{artwork}"/>'), cover))
    assert cover not in dropped and artwork not in dropped
    assert _render(db, _rss('https://cdn.example.com/a.mp3', extra_item='<itunes:image href="https://cdn.example.com/art.jpg"/>')).count(
        'href="https://cdn.example.com/art.jpg"') == 1


def test_a_publisher_url_under_the_server_base_is_never_keyed_or_changed(db):
    from feed_key_state import rekey_cached_feed
    cached = _marked(f'<item><enclosure url="{BASE}/episodes/{SLUG}/{EP}.mp3" type="audio/mpeg"/>'
                     f'<itunes:image href="{PUBLISHER_ART}"/>'
                     f'<enclosure url="{OTHER_FEED_EP.split("?")[0]}" type="audio/mpeg"/></item>', key=None)
    fixed = rekey_cached_feed(cached, 'd' * 64, SLUG)
    assert f'<itunes:image href="{PUBLISHER_ART}"/>' in fixed
    assert f'<enclosure url="{OTHER_FEED_EP.split("?")[0]}"' in fixed
    assert f'{BASE}/episodes/{SLUG}/{EP}.mp3?key={"d" * 64}"' in fixed


def test_a_key_change_keeps_every_other_part_of_a_link():
    from feed_key_state import _with_key
    assert _with_key(f'{BASE}/episodes/{SLUG}/{EP}.mp3?v=1&amp;key={GLOBAL_KEY}', 'd' * 64) == \
        f'{BASE}/episodes/{SLUG}/{EP}.mp3?v=1&amp;key={"d" * 64}'
    assert _with_key(f'{BASE}/episodes/{SLUG}/{EP}.mp3?v=1&amp;key={GLOBAL_KEY}', None) == f'{BASE}/episodes/{SLUG}/{EP}.mp3?v=1'


def test_publisher_artwork_under_the_base_is_not_re_keyed_when_authentication_turns_on(db):
    db.set_setting('feed_auth_enabled', 'false', is_default=False)
    cached = _marked(f'<item><enclosure url="{BASE}/episodes/{SLUG}/{EP}.mp3" type="audio/mpeg"/>'
                     f'<itunes:image href="{PUBLISHER_ART}"/></item>', key=None)
    routes_mod.storage.save_rss(SLUG, cached)
    db.set_setting('feed_auth_enabled', 'true', is_default=False)
    with app.test_client() as client:
        text = _served(client, f'/{SLUG}?key={GLOBAL_KEY}').get_data(as_text=True)
    assert f'href="{PUBLISHER_ART}"' in text and f'{EP}.mp3?key={GLOBAL_KEY}' in text


# --- feeds cached before the marker existed ------------------------------------------------------

def _legacy(body_links):
    return (f'<?xml version="1.0" encoding="UTF-8"?>\n<!-- minuspod-rss-render-version:8 -->\n'
            f'<rss xmlns:itunes="i"><channel><title>T</title>{body_links}</channel></rss>')


def _legacy_enclosure(slug, key=None):
    return f'<item><enclosure url="{BASE}/episodes/{slug}/{EP}.mp3{f"?key={key}" if key else ""}" type="audio/mpeg" /></item>'


def _reset_stamp_gate(db):
    db.get_connection().execute("DELETE FROM schema_migrations WHERE name = 'served_feed_render_marker_once'")
    db.get_connection().commit()


def test_a_legacy_feed_is_marked_when_served_without_a_refresh_even_under_a_hold(db):
    from rss_parser import extract_cached_feed_key_id, feed_key_id
    routes_mod.storage.save_rss(SLUG, _legacy(_legacy_enclosure(SLUG)))  # no key in the links, authentication on
    _hold(db)
    with app.test_client() as client:
        text = _served(client, f'/{SLUG}?key={GLOBAL_KEY}').get_data(as_text=True)
        sub = db.create_feed_subscriber_key(SLUG, 'Phone')['token']
        subscribed = _served(client, f'/{SLUG}?key={sub}')
    assert f'{EP}.mp3?key={GLOBAL_KEY}' in text
    assert subscribed.status_code == 200 and f'{EP}.mp3?key={sub}' in subscribed.get_data(as_text=True)
    assert extract_cached_feed_key_id(routes_mod.storage.get_rss(SLUG)) == feed_key_id(GLOBAL_KEY)


def test_an_unparseable_cache_is_refused(db):
    with app.test_client() as client, patch('main_app.feeds.refresh_rss_feed'):
        routes_mod.storage.save_rss(SLUG, 'not a feed at all')
        _hold(db)
        assert client.get(f'/{SLUG}?key={GLOBAL_KEY}').status_code == 503


def test_a_publisher_artwork_url_does_not_change_how_a_legacy_feed_is_read(db):
    from feed_key_state import stamp_legacy_feed
    from rss_parser import extract_cached_feed_key_id, feed_key_id
    art = f'<itunes:image href="{BASE}/{SLUG}/cover-minuspod-{FAKE_KEY}.jpg"/><itunes:image href="{PUBLISHER_ART}"/>'
    keyed = stamp_legacy_feed(SLUG, _legacy(_legacy_enclosure(SLUG, GLOBAL_KEY) + art.replace(FAKE_KEY, GLOBAL_KEY)), BASE)
    assert extract_cached_feed_key_id(keyed) == feed_key_id(GLOBAL_KEY)
    plain = stamp_legacy_feed(SLUG, _legacy(_legacy_enclosure(SLUG) + f'<itunes:image href="{PUBLISHER_ART}"/>'), BASE)
    assert extract_cached_feed_key_id(plain) == 'none'


def test_a_key_free_legacy_feed_with_unkeyed_publisher_artwork_serves_while_authentication_is_off(db):
    db.set_setting('feed_auth_enabled', 'false', is_default=False)
    routes_mod.storage.save_rss(SLUG, _legacy(_legacy_enclosure(SLUG) + f'<itunes:image href="{PUBLISHER_ART}"/>'))
    _hold(db)
    with app.test_client() as client:
        assert _served(client, f'/{SLUG}').status_code == 200


def test_the_startup_step_stamps_legacy_caches_and_a_second_run_changes_nothing(db):
    from feed_key_state import stamp_cached_feeds
    from rss_parser import extract_cached_feed_key_id, feed_key_id
    other, broken, mixed = 'legacy-unkeyed', 'legacy-broken', 'legacy-mixed'
    for slug in (other, broken, mixed):
        db.create_podcast(slug, f'https://example.com/{slug}.xml', slug)
    storage = routes_mod.storage
    storage.save_rss(SLUG, _legacy(_legacy_enclosure(SLUG, GLOBAL_KEY)
                                   + '<item><description><![CDATA[' + NESTED_OWN + ']]></description></item>'))
    storage.save_rss(other, _legacy(_legacy_enclosure(other)))
    storage.save_rss(broken, 'not a feed at all')
    storage.save_rss(mixed, _legacy(_legacy_enclosure(mixed, GLOBAL_KEY) + _legacy_enclosure(mixed)))
    try:
        _reset_stamp_gate(db)
        assert stamp_cached_feeds(db, storage) == (2, True)
        assert extract_cached_base_url(storage.get_rss(SLUG)) == BASE
        assert extract_cached_feed_key_id(storage.get_rss(SLUG)) == feed_key_id(GLOBAL_KEY)
        assert extract_cached_feed_key_id(storage.get_rss(other)) == 'none'
        assert extract_cached_base_url(storage.get_rss(mixed)) is None
        assert storage.get_rss(broken) == 'not a feed at all'
        snapshot = {s: storage.get_rss(s) for s in (SLUG, other, broken, mixed)}
        assert stamp_cached_feeds(db, storage) == (0, True)
        _reset_stamp_gate(db)
        assert stamp_cached_feeds(db, storage) == (0, True)
        assert {s: storage.get_rss(s) for s in snapshot} == snapshot
    finally:
        for slug in (other, broken, mixed):
            db.delete_podcast(slug)


def test_a_feed_that_could_not_be_stamped_is_retried_on_the_next_run(db):
    from contextlib import contextmanager
    from feed_key_state import stamp_cached_feeds
    from storage import RssBuildLockTimeout
    storage = routes_mod.storage
    storage.save_rss(SLUG, _legacy(_legacy_enclosure(SLUG)))
    real = storage.rss_build_lock

    @contextmanager
    def busy(slug, timeout=None):
        raise RssBuildLockTimeout(slug)
        yield

    _reset_stamp_gate(db)
    with patch.object(storage, 'rss_build_lock', busy):
        assert stamp_cached_feeds(db, storage) == (0, False)
    assert extract_cached_base_url(storage.get_rss(SLUG)) is None
    assert stamp_cached_feeds(db, storage)[1] is True and real is not None
    assert extract_cached_base_url(storage.get_rss(SLUG)) == BASE
    assert stamp_cached_feeds(db, storage) == (0, True)


def test_the_startup_step_stops_on_a_stop_request_or_an_exhausted_budget(db):
    from feed_key_state import stamp_cached_feeds
    routes_mod.storage.save_rss(SLUG, _legacy(_legacy_enclosure(SLUG)))
    _reset_stamp_gate(db)
    assert stamp_cached_feeds(db, routes_mod.storage, should_stop=lambda: True) == (0, False)
    assert stamp_cached_feeds(db, routes_mod.storage, budget_seconds=-1) == (0, False)
    assert extract_cached_base_url(routes_mod.storage.get_rss(SLUG)) is None


# --- fail closed: a link the shapes did not recognize never leaves a feed marked with a wrong key state ----------

UNKNOWN_KEYED = f'<itunes:image href="{BASE}/odd/path/art.jpg?key={FAKE_KEY}"/>'


def test_a_keyed_server_base_link_no_shape_recognizes_is_never_marked_or_re_keyed(db):
    from feed_key_state import rekey_cached_feed, stamp_legacy_feed
    marked = _marked(f'<item><enclosure url="{BASE}/episodes/{SLUG}/{EP}.mp3?key={GLOBAL_KEY}"/>{UNKNOWN_KEYED}</item>')
    assert rekey_cached_feed(marked, 'd' * 64, SLUG) is None
    assert stamp_legacy_feed(SLUG, _legacy(_legacy_enclosure(SLUG, GLOBAL_KEY) + UNKNOWN_KEYED), BASE) is None
    assert stamp_legacy_feed(SLUG, _legacy(_legacy_enclosure(SLUG) + UNKNOWN_KEYED), BASE) is None


def test_such_a_cache_is_refused_and_re_rendered_when_the_key_changes(db):
    cached = _marked(f'<item><enclosure url="{BASE}/episodes/{SLUG}/{EP}.mp3?key={GLOBAL_KEY}"/>{UNKNOWN_KEYED}</item>')
    routes_mod.storage.save_rss(SLUG, cached)
    db.set_setting('feed_auth_key', 'd' * 64, is_default=False)
    with app.test_client() as client, patch('main_app.feeds.refresh_rss_feed') as refresh:
        response = client.get(f'/{SLUG}?key={"d" * 64}')
    assert response.status_code == 503 and GLOBAL_KEY not in response.get_data(as_text=True)
    refresh.assert_called_once()


def test_the_recents_feed_re_keys_episodes_of_feeds_with_dotted_and_non_ascii_slugs():
    from feed_key_state import rekey_cached_feed
    body = (f'<image>\n  <url>{BASE}/recents/cover-minuspod-abcd1234-{GLOBAL_KEY}.jpg</url>\n</image>'
            f'<item><enclosure url="{BASE}/episodes/my.show/{EP}.mp3?key={GLOBAL_KEY}" type="audio/mpeg"/></item>'
            f'<item><enclosure url="{BASE}/episodes/\u00e9mission/{EP}-v2.mp3?key={GLOBAL_KEY}" type="audio/mpeg"/>'
            f'<podcast:transcript url="{BASE}/episodes/My_Show.2/{EP}.vtt?key={GLOBAL_KEY}"/></item>')
    cached = _marked(body)
    for key in (None, 'd' * 64):
        fixed = rekey_cached_feed(cached, key, 'recents')
        assert fixed is not None and GLOBAL_KEY not in fixed
        assert (f'key={key}' in fixed) == (key is not None)


def test_a_single_feed_with_a_dotted_slug_is_re_keyed():
    from feed_key_state import rekey_cached_feed
    cached = _marked(f'<item><enclosure url="{BASE}/episodes/my.show/{EP}.mp3?key={GLOBAL_KEY}"/></item>')
    assert GLOBAL_KEY not in rekey_cached_feed(cached, None, 'my.show')


# --- the early repair attempt for an unmarked cache is made once, durably -------------------------

def _failing_fetch():
    calls = []

    def failure(self, *args, meta=None, **kwargs):
        calls.append(1)
        if meta is not None:
            meta.clear()
            meta.update(kind='connection', detail='Feed fetch blocked in tests')
        return None, None, None

    return calls, failure


def _mixed_cache(db):
    routes_mod.storage.save_rss(SLUG, _legacy(_legacy_enclosure(SLUG, GLOBAL_KEY) + _legacy_enclosure(SLUG)))
    db.update_podcast(SLUG, last_refresh_attempt_at=None, next_refresh_at=None, retry_after_until=None)


def test_an_unmarked_feed_whose_upstream_keeps_failing_is_fetched_once(db):
    from rss_parser import RSSParser
    _mixed_cache(db)
    calls, failure = _failing_fetch()
    with app.test_client() as client, patch.object(RSSParser, 'fetch_feed_conditional', failure):
        codes = [client.get(f'/{SLUG}?key={GLOBAL_KEY}').status_code for _ in range(10)]
    assert codes == [503] * 10
    assert len(calls) == 1


def test_an_unmarked_feed_under_a_host_retry_after_is_never_fetched(db):
    from rss_parser import RSSParser
    _mixed_cache(db)
    _hold(db)
    calls, failure = _failing_fetch()
    with app.test_client() as client, patch.object(RSSParser, 'fetch_feed_conditional', failure):
        [client.get(f'/{SLUG}?key={GLOBAL_KEY}') for _ in range(5)]
    assert calls == []


def test_the_early_attempt_is_shared_across_workers_and_cleared_by_a_render(db):
    import threading
    _mixed_cache(db)
    results = []
    worker = threading.Thread(target=lambda: results.append(app_db.claim_unmarked_repair(SLUG)))  # its own connection
    assert db.claim_unmarked_repair(SLUG) is True
    worker.start()
    worker.join()
    assert results == [False]
    _render(db, _rss('https://cdn.example.com/a.mp3'))
    assert db.claim_unmarked_repair(SLUG) is True


def test_a_marker_naming_a_foreign_base_never_puts_a_key_on_a_link_outside_the_server(db):
    cached = _render(db, _rss('https://cdn.example.com/a.mp3'))
    routes_mod.storage.save_rss(SLUG, cached.replace(f'base={BASE.replace("-", "%2D")} key=', 'base=https://evil.example.net key=', 1))
    sub = db.create_feed_subscriber_key(SLUG, 'Phone')['token']
    with app.test_client() as client, patch('main_app.feeds.refresh_rss_feed'):
        text = client.get(f'/{SLUG}?key={sub}').get_data(as_text=True)
    assert all(u.startswith(BASE + '/') for u in URL.findall(text.replace('&amp;', '&')) if sub in u)


# --- a base address change is re-pointed locally, with no upstream fetch ---------------------------

OLD = 'https://old-server.example.org:8000'


def _rendered_at(db, base, body=None):
    db.set_setting('base_url', base, is_default=False)
    try:
        return _render(db, body or _rss('https://cdn.example.com/a.mp3'))
    finally:
        db.set_setting('base_url', BASE, is_default=False)
        feeds_mod.invalidate_feed_cache()


def _links_under(text, base):
    return [u for u in URL.findall(text.replace('&amp;', '&')) if u.startswith(base + '/')]


@pytest.mark.parametrize('auth', ['off', 'global', 'subscriber'])
def test_a_base_change_serves_the_cache_on_the_new_base_with_no_fetch(db, auth):
    _rendered_at(db, OLD)
    if auth == 'off':
        db.set_setting('feed_auth_enabled', 'false', is_default=False)
    _hold(db)
    path = f'/{SLUG}'
    key = GLOBAL_KEY if auth == 'global' else db.create_feed_subscriber_key(SLUG, 'P')['token'] if auth == 'subscriber' else None
    with app.test_client() as client:
        response = _served(client, path + (f'?key={key}' if key else ''))
    text = response.get_data(as_text=True)
    assert response.status_code == 200
    assert OLD not in text.replace(BASE, '')
    enclosures = re.findall(r'<enclosure url="([^"]+)"', text)
    assert enclosures and all(u.startswith(BASE + '/') for u in enclosures)
    assert all(u.endswith(f'?key={key}') for u in enclosures) if key else all('key=' not in u for u in enclosures)
    from rss_parser import extract_cached_base_url
    assert extract_cached_base_url(routes_mod.storage.get_rss(SLUG)) == BASE


def test_a_base_change_together_with_a_regenerated_key_serves_only_the_new_key(db):
    _rendered_at(db, OLD)
    db.set_setting('feed_auth_key', 'd' * 64, is_default=False)
    _hold(db)
    with app.test_client() as client:
        text = _served(client, f'/{SLUG}?key={"d" * 64}').get_data(as_text=True)
    assert GLOBAL_KEY not in text and OLD not in text
    assert f'{BASE}/episodes/{SLUG}/' in text and f'?key={"d" * 64}' in text


def test_publisher_urls_under_the_old_base_stay_untouched_when_the_base_changes(db):
    old_ep = f'{OLD}/episodes/{SLUG}/{EP}.mp3'
    cached = _marked(
        f'<link>{OLD}/{SLUG}</link><image>\n  <url>{OLD}/{SLUG}/cover-minuspod-{GLOBAL_KEY}.jpg</url>\n  <link>{OLD}/{SLUG}</link>\n</image>'
        f'<item><link>{old_ep}?key={FAKE_KEY}</link><enclosure url="{old_ep}?key={GLOBAL_KEY}" type="audio/mpeg"/>'
        f'<description><![CDATA[<a href="{old_ep}?key={FAKE_KEY}">x</a> {OLD}/{SLUG}]]></description>'
        f'<itunes:image href="{OLD}/episodes/{SLUG}/x.jpg?v=1"/></item>')
    routes_mod.storage.save_rss(SLUG, cached.replace(render_marker_base(), render_marker_base(OLD)))
    _hold(db)
    with app.test_client() as client:
        text = _served(client, f'/{SLUG}?key={GLOBAL_KEY}').get_data(as_text=True)
    assert f'<link>{BASE}/{SLUG}</link>' in text and f'{BASE}/{SLUG}/cover-minuspod-{GLOBAL_KEY}.jpg' in text
    assert f'<enclosure url="{BASE}/episodes/{SLUG}/{EP}.mp3?key={GLOBAL_KEY}"' in text
    assert f'<link>{old_ep}?key={FAKE_KEY}</link>' in text
    assert f'<a href="{old_ep}?key={FAKE_KEY}">x</a> {OLD}/{SLUG}' in text
    assert f'<itunes:image href="{OLD}/episodes/{SLUG}/x.jpg?v=1"/>' in text


def render_marker_base(base=BASE):
    from rss_parser import render_marker
    return render_marker(base, GLOBAL_KEY)


# --- a request on a second address re-points every server-written slot ------------------------------

def test_a_second_address_re_points_each_slot_the_server_writes_and_nothing_else(db):
    second = 'https://alias.example.net:9000'
    own = f'{BASE}/episodes/{SLUG}/{EP}'
    cached = _marked(
        f'<link>{BASE}/{SLUG}</link><image>\n  <url>{BASE}/{SLUG}/cover-minuspod-abcd1234-{GLOBAL_KEY}.jpg</url>\n  <link>{BASE}/{SLUG}</link>\n</image>'
        f'<itunes:image href="{BASE}/{SLUG}/cover-minuspod-abcd1234-{GLOBAL_KEY}.jpg"/>'
        f'<item><enclosure url="{own}.mp3?key={GLOBAL_KEY}" type="audio/mpeg"/>'
        f'<podcast:transcript url="{own}.vtt?key={GLOBAL_KEY}"/><podcast:chapters url="{own}/chapters.json?key={GLOBAL_KEY}"/>'
        f'<itunes:image href="{own}/artwork?key={GLOBAL_KEY}"/>'
        f'<description><![CDATA[<a href="{BASE}/ui/feeds/{SLUG}/episodes/{EP}">Review</a>]]></description>'
        f'<itunes:image href="{BASE}/episodes/{SLUG}/x.jpg"/></item>').replace('<rss ', '<rss xmlns:podcast="p" ', 1)
    routes_mod.storage.save_rss(SLUG, cached)
    sub = db.create_feed_subscriber_key(SLUG, 'P')['token']
    with app.test_client() as client, patch('main_app.routes.served_base_url', return_value=second):
        text = _served(client, f'/{SLUG}?key={sub}').get_data(as_text=True)
    for moved in (f'<link>{second}/{SLUG}</link>', f'<url>{second}/{SLUG}/cover-minuspod-abcd1234.jpg?key={sub}</url>',
                  f'<enclosure url="{second}/episodes/{SLUG}/{EP}.mp3?key={sub}"', f'{EP}.vtt?key={sub}', f'{EP}/chapters.json?key={sub}',
                  f'href="{second}/episodes/{SLUG}/{EP}/artwork?key={sub}"'):
        assert moved in text, moved
    assert f'{BASE}/ui/feeds/{SLUG}/episodes/{EP}' in text  # text the server appends inside CDATA stays on the canonical base
    assert f'<itunes:image href="{BASE}/episodes/{SLUG}/x.jpg"/>' in text


# --- the repair claim, the dormant-feed stamp --------------------------------------------------------

def test_two_workers_racing_for_the_repair_claim_get_one_winner(db):
    import threading
    _mixed_cache(db)
    results = []

    def claim():
        results.append(app_db.claim_unmarked_repair(SLUG, honor_host_hold=False))

    threads = [threading.Thread(target=claim) for _ in range(2)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sorted(results) == [False, True]


def test_an_open_repair_window_still_spends_the_claim(db):
    _mixed_cache(db)
    assert [routes_mod._repair_allowed(SLUG, None, unmarked=True) for _ in range(2)] == [True, False]


def test_a_refused_feed_still_records_the_request_for_dormancy(db):
    _mixed_cache(db)
    _hold(db)
    db.update_podcast(SLUG, last_feed_request_at=None)
    routes_mod._feed_request_stamped_at.pop(SLUG, None)
    with app.test_client() as client, patch('main_app.feeds.refresh_rss_feed'):
        assert client.get(f'/{SLUG}?key={GLOBAL_KEY}').status_code == 503
    assert db.get_podcast_row(SLUG)['last_feed_request_at'] is not None


# --- a key the request did not present never leaves the server ------------------------------------------

def _no_key_in_any_200(client, path, *keys):
    response = client.get(path)
    if response.status_code == 200:
        text = response.get_data(as_text=True)
        assert not any(k in text for k in keys)
    return response


def test_an_unmarked_cache_holding_the_stored_key_under_an_older_base_is_served_without_any_key(db):
    routes_mod.storage.save_rss(SLUG, _legacy_at(OLD, GLOBAL_KEY))
    db.set_setting('feed_auth_enabled', 'false', is_default=False)  # the stored key is kept
    _hold(db)
    with app.test_client() as client:
        response = _served(client, f'/{SLUG}')
    assert response.status_code == 200
    assert GLOBAL_KEY not in response.get_data(as_text=True) and OLD not in response.get_data(as_text=True)


def test_an_unmarked_cache_holding_a_key_that_is_not_the_stored_key_is_not_served_as_is(db):
    routes_mod.storage.save_rss(SLUG, _legacy_at(OLD, FAKE_KEY))
    db.set_setting('feed_auth_enabled', 'false', is_default=False)
    _hold(db)
    with app.test_client() as client, patch('main_app.feeds.refresh_rss_feed'):
        response = client.get(f'/{SLUG}')
    assert response.status_code == 503 and FAKE_KEY not in response.get_data(as_text=True)


def test_a_publisher_artwork_url_with_64_hex_on_a_non_server_path_still_serves(db):
    db.set_setting('feed_auth_enabled', 'false', is_default=False)
    routes_mod.storage.save_rss(SLUG, _legacy(
        f'<itunes:image href="https://cdn.example.com/img/{FAKE_KEY}.jpg"/>'
        f'<itunes:image href="https://cdn.example.com/x.jpg?key={FAKE_KEY}"/>'))
    _hold(db)
    with app.test_client() as client:
        assert _served(client, f'/{SLUG}').status_code == 200


def test_a_subscriber_request_never_receives_another_subscribers_key(db):
    other = db.create_feed_subscriber_key(SLUG, 'Other')['token']
    mine = db.create_feed_subscriber_key(SLUG, 'Mine')['token']
    routes_mod.storage.save_rss(SLUG, _marked(
        f'<item><enclosure url="{BASE}/episodes/{SLUG}/{EP}.mp3?key={GLOBAL_KEY}"/>'
        f'<podcast:transcript url="{BASE}/episodes/{SLUG}/{EP}.vtt?key={other}"/></item>'))
    with app.test_client() as client, patch('main_app.feeds.refresh_rss_feed'):
        response = _no_key_in_any_200(client, f'/{SLUG}?key={mine}', other, GLOBAL_KEY)
    assert response.status_code == 503


@pytest.mark.parametrize('present', [True, False], ids=['stored-key-in-publisher-text', 'no-stored-key'])
def test_the_stored_key_in_publisher_text_is_never_served_to_a_request_that_did_not_present_it(db, present):
    db.set_setting('feed_auth_enabled', 'false', is_default=False)
    text = GLOBAL_KEY if present else FAKE_KEY
    routes_mod.storage.save_rss(SLUG, _marked(f'<item><enclosure url="{BASE}/episodes/{SLUG}/{EP}.mp3"/>'
                                              f'<description><![CDATA[{text}]]></description></item>', key=None))
    with app.test_client() as client, patch('main_app.feeds.refresh_rss_feed'):
        response = client.get(f'/{SLUG}')
    assert response.status_code == (503 if present else 200)
    assert GLOBAL_KEY not in response.get_data(as_text=True)


SUBSCRIBER_SHAPED = f'https://img.example.net/{"0123456789abcdef"}.{FAKE_KEY}.jpg'


@pytest.mark.parametrize('who', ['none', 'global', 'subscriber'])
def test_a_publisher_url_shaped_like_a_subscriber_key_cannot_make_the_feed_unservable(db, who):
    db.set_setting('feed_auth_enabled', 'false' if who == 'none' else 'true', is_default=False)
    routes_mod.storage.save_rss(SLUG, _marked(
        f'<item><enclosure url="{BASE}/episodes/{SLUG}/{EP}.mp3{f"?key={GLOBAL_KEY}" if who != "none" else ""}"/>'
        f'<itunes:image href="{SUBSCRIBER_SHAPED}"/></item>', key=GLOBAL_KEY if who != 'none' else None))
    key = {'none': '', 'global': GLOBAL_KEY, 'subscriber': db.create_feed_subscriber_key(SLUG, 'P')['token']}[who]
    with app.test_client() as client, patch('main_app.feeds.refresh_rss_feed'):
        response = client.get(f'/{SLUG}' + (f'?key={key}' if key else ''))
    assert response.status_code == 200
    assert f'href="{SUBSCRIBER_SHAPED}"' in response.get_data(as_text=True)


def test_a_clean_unmarked_cache_serves_a_subscriber_form_key_unchanged_while_authentication_is_off(db):
    # Subscriber-form keys are accepted on a feed request whatever the global setting; a clean cache has no key to replace.
    db.set_setting('feed_auth_enabled', 'false', is_default=False)
    # No server prologue, so it cannot be marked; it holds no key, so it is served as it is.
    routes_mod.storage.save_rss(SLUG, f'<rss xmlns:itunes="i"><channel><itunes:image href="{PUBLISHER_ART}"/></channel></rss>')
    sub = db.create_feed_subscriber_key(SLUG, 'P')['token']
    with app.test_client() as client, patch('main_app.feeds.refresh_rss_feed'):
        response = client.get(f'/{SLUG}?key={sub}')
    assert response.status_code == 200 and sub not in response.get_data(as_text=True)


def test_content_that_parses_to_nothing_reaches_the_renderer_and_is_never_saved(db):
    good = _render(db, _rss('https://cdn.example.com/a.mp3'))
    podcast = db.get_podcast_by_slug(SLUG)
    with pytest.raises(ValueError):
        feeds_mod._render_and_save_served_rss(SLUG, '<!DOCTYPE rss [<!ENTITY a "b">]><rss><channel/></rss>', None, podcast)
    assert routes_mod.storage.get_rss(SLUG) == good


def test_a_very_long_link_is_scanned_in_bounded_time(db):
    import time
    from feed_key_state import holds_key_shaped_link, subscriber_keys_in_links
    long_url = 'https://cdn.example.com/' + '/'.join(['segment'] * 20000) + f'/{FAKE_KEY}.jpg?key={FAKE_KEY}'
    rss = _marked(f'<itunes:image href="{long_url}"/><itunes:image href="https://img.example.net/{"a/" * 40000}x.jpg"/>')
    started = time.monotonic()
    assert holds_key_shaped_link(rss, SLUG) is False
    assert subscriber_keys_in_links(rss, SLUG, {BASE}) == set()
    assert time.monotonic() - started < 2.0
    assert len(long_url) > 100_000


# --- a pre-upgrade cache rendered under a base address the operator has since changed ----------------------

def _legacy_at(base, key=None, extra=''):
    return _legacy(_legacy_enclosure(SLUG, key).replace(BASE, base) + extra)


def test_a_legacy_cache_under_an_old_base_is_re_pointed_while_authentication_is_off(db):
    db.set_setting('feed_auth_enabled', 'false', is_default=False)
    routes_mod.storage.save_rss(SLUG, _legacy_at(OLD))
    _hold(db)
    with app.test_client() as client:
        text = _served(client, f'/{SLUG}').get_data(as_text=True)
    assert f'<enclosure url="{BASE}/episodes/{SLUG}/{EP}.mp3"' in text and OLD not in text


def test_a_legacy_cache_under_an_old_base_keeps_serving_with_authentication_on(db):
    routes_mod.storage.save_rss(SLUG, _legacy_at(OLD, GLOBAL_KEY))
    _hold(db)
    with app.test_client() as client:
        text = _served(client, f'/{SLUG}?key={GLOBAL_KEY}').get_data(as_text=True)
        sub = db.create_feed_subscriber_key(SLUG, 'P')['token']
        subscribed = _served(client, f'/{SLUG}?key={sub}').get_data(as_text=True)
    assert f'<enclosure url="{BASE}/episodes/{SLUG}/{EP}.mp3?key={GLOBAL_KEY}"' in text and OLD not in text
    assert f'{EP}.mp3?key={sub}"' in subscribed and GLOBAL_KEY not in subscribed


def test_a_legacy_cache_whose_links_hold_a_key_that_is_not_the_stored_key_is_refused(db):
    routes_mod.storage.save_rss(SLUG, _legacy_at(OLD, FAKE_KEY))
    _hold(db)
    with app.test_client() as client, patch('main_app.feeds.refresh_rss_feed'):
        assert client.get(f'/{SLUG}?key={GLOBAL_KEY}').status_code == 503


def test_a_server_shaped_publisher_url_on_a_third_host_next_to_real_links_is_refused(db):
    # Only a legacy cache can be affected, and only until its next refresh re-renders it with a marker.
    routes_mod.storage.save_rss(SLUG, _legacy_at(OLD, GLOBAL_KEY, extra=f'<itunes:image href="https://third.example.net/{SLUG}/cover-minuspod.jpg"/>'))
    _hold(db)
    with app.test_client() as client, patch('main_app.feeds.refresh_rss_feed'):
        assert client.get(f'/{SLUG}?key={GLOBAL_KEY}').status_code == 503


# --- the relay base is part of the final guard --------------------------------------------------------------

def test_the_guard_scans_a_relayed_body_and_refuses_a_foreign_subscriber_key(db):
    from culvert_slug import slug_hash
    from culvert_urls import RemoteAddress
    address = RemoteAddress('https://relay.example.org', 't' * 16, 'ab' * 32)
    hashed = slug_hash(address.slug_key, SLUG)
    mine, other = db.create_feed_subscriber_key(SLUG, 'Mine')['token'], db.create_feed_subscriber_key(SLUG, 'Other')['token']

    def body(key):
        return f'<rss><channel><item><enclosure url="{address.base}/episodes/{hashed}/{EP}.mp3?key={key}"/></item></channel></rss>'

    with app.test_request_context(f'/{SLUG}?key={mine}'), patch.object(routes_mod, 'is_culvert_request', return_value=True), \
            patch.object(routes_mod, 'remote_address', return_value=address):
        assert routes_mod._serves_a_foreign_key(body(other), SLUG, BASE) is True
        assert routes_mod._serves_a_foreign_key(body(mine), SLUG, BASE) is False


def test_rebuilding_a_local_feed_clears_the_early_repair_claim(db):
    import local_feed_builder
    db.update_podcast(SLUG, feed_type='local')
    assert db.claim_unmarked_repair(SLUG) is True
    assert local_feed_builder.rebuild_local_feed(SLUG, db.get_podcast_by_slug(SLUG)) is True
    assert db.claim_unmarked_repair(SLUG) is True


def test_a_cache_marked_with_an_older_fingerprint_is_corrected_locally_with_no_fetch(db):
    import hashlib
    from rss_parser import extract_cached_feed_key_id, feed_key_id
    cached = _marked(f'<item><enclosure url="{BASE}/episodes/{SLUG}/{EP}.mp3?key={GLOBAL_KEY}"/></item>')
    old = hashlib.sha256(GLOBAL_KEY.encode()).hexdigest()[:16]
    assert old != feed_key_id(GLOBAL_KEY)
    routes_mod.storage.save_rss(SLUG, cached.replace(f'key={feed_key_id(GLOBAL_KEY)} -->', f'key={old} -->', 1))
    _hold(db)
    with app.test_client() as client:
        text = _served(client, f'/{SLUG}?key={GLOBAL_KEY}').get_data(as_text=True)
    assert f'{EP}.mp3?key={GLOBAL_KEY}"' in text
    assert extract_cached_feed_key_id(routes_mod.storage.get_rss(SLUG)) == feed_key_id(GLOBAL_KEY)

# --- the 3.0 features on the same mechanism: device keys, the media address, direct feeds -------------

MEDIA = 'https://media.example.org'
MEDIA_2 = 'https://media-2.example.org'


@pytest.fixture
def media(db, preserve_setting):
    for key in ('media_base_url', 'media_send_feed_keys', 'media_keys_origin'):
        preserve_setting(key)

    def configure(address=MEDIA, send_keys=False):
        db.set_setting('media_base_url', address or '', is_default=False)
        media_address.record_keys_consent(db, send_keys, address or None)
        feeds_mod.invalidate_feed_cache()

    configure(None)
    return configure


def _file_urls(text):
    """Every enclosure, transcript, chapters and cover link of a served feed."""
    return [u for u in URL.findall(text.replace('&amp;', '&')) if '/episodes/' in u or '/cover-minuspod' in u]


def _keyed_on(text, host):
    return [u for u in URL.findall(text.replace('&amp;', '&')) if u.startswith(host + '/') and media_address.has_feed_key(u)]


def _key_kinds(db):
    return list(_keys(db).items())


def test_a_device_key_request_never_yields_another_devices_or_a_subscribers_key(db):
    cached = _render(db, _rss('https://cdn.example.com/a.mp3'))
    other = issue_device(db, db.first_profile_id(), 'tablet')['feed_key']
    sub = db.create_feed_subscriber_key(SLUG, 'Phone')['token']
    mine = issue_device(db, db.first_profile_id(), 'watch')['feed_key']
    with app.test_client() as client:
        text = client.get(f'/{SLUG}?key={mine}').get_data(as_text=True)
    enclosures = re.findall(r'<enclosure url="([^"]+)"', text)
    assert enclosures and all(u.endswith(f'?key={mine}') for u in enclosures)
    assert other not in text and sub not in text and GLOBAL_KEY not in text
    assert mine not in routes_mod.storage.get_rss(SLUG) and extract_cached_base_url(cached) == BASE


@pytest.mark.parametrize('foreign_kind', ['device', 'subscriber'])
def test_a_cache_holding_another_keys_link_is_never_served_to_a_device_request(db, foreign_kind):
    foreign = (issue_device(db, db.first_profile_id(), 'tablet')['feed_key'] if foreign_kind == 'device'
               else db.create_feed_subscriber_key(SLUG, 'Phone')['token'])
    mine = issue_device(db, db.first_profile_id(), 'watch')['feed_key']
    routes_mod.storage.save_rss(SLUG, _marked(
        f'<item><enclosure url="{BASE}/episodes/{SLUG}/{EP}.mp3?key={GLOBAL_KEY}"/>'
        f'<podcast:transcript url="{BASE}/episodes/{SLUG}/{EP}.vtt?key={foreign}"/></item>'))
    feeds_mod.invalidate_feed_cache()
    with app.test_client() as client, patch('main_app.feeds.refresh_rss_feed'):
        response = client.get(f'/{SLUG}?key={mine}')
    assert response.status_code == 503 and foreign not in response.get_data(as_text=True)


def test_the_guard_treats_a_device_key_it_was_not_given_as_foreign(db):
    other = issue_device(db, db.first_profile_id(), 'tablet')['feed_key']
    mine = issue_device(db, db.first_profile_id(), 'watch')['feed_key']
    body = f'<rss><channel><item><enclosure url="{BASE}/episodes/{SLUG}/{EP}.mp3?key={{}}"/></item></channel></rss>'
    with app.test_request_context(f'/{SLUG}?key={mine}'):
        assert routes_mod._serves_a_foreign_key(body.format(other), SLUG, BASE) is True
        assert routes_mod._serves_a_foreign_key(body.format(mine), SLUG, BASE) is False


DIRECT_ENCLOSURE = f'{BASE}/episodes/{SLUG}/{EP}.mp3'


@pytest.mark.parametrize('moment', ['rendered-with-auth', 'auth-turned-on-under-a-hold', 'key-changed-under-a-hold'])
@pytest.mark.parametrize('kind', ['global', 'subscriber', 'device'])
def test_a_direct_feeds_publisher_enclosure_shaped_like_ours_is_never_keyed_or_moved(db, media, kind, moment):
    media(MEDIA, send_keys=True)
    if moment == 'auth-turned-on-under-a-hold':
        db.set_setting('feed_auth_enabled', 'false', is_default=False)
    cached = _render(db, _rss(DIRECT_ENCLOSURE), mode='direct')
    assert f'<enclosure url="{DIRECT_ENCLOSURE}"' in cached
    key = dict(_keys(db))[kind]
    if moment == 'auth-turned-on-under-a-hold':
        db.set_setting('feed_auth_enabled', 'true', is_default=False)
    if moment == 'key-changed-under-a-hold':
        db.set_setting('feed_auth_key', 'd' * 64, is_default=False)
        key = 'd' * 64 if kind == 'global' else key
    if moment != 'rendered-with-auth':
        _hold(db)
    with app.test_client() as client:
        text = _served(client, f'/{SLUG}?key={key}').get_data(as_text=True)
    assert f'<enclosure url="{DIRECT_ENCLOSURE}"' in text  # the publisher's URL, unchanged: no key, not on the media address
    assert MEDIA + '/episodes/' not in ''.join(re.findall(r'<enclosure url="([^"]+)"', text))
    assert GLOBAL_KEY not in text or kind == 'global'


def test_the_same_enclosure_in_a_standard_feed_is_keyed_and_moved(db, media):
    media(MEDIA, send_keys=True)
    _render(db, _rss(DIRECT_ENCLOSURE), mode='standard')
    with app.test_client() as client:
        text = client.get(f'/{SLUG}?key={GLOBAL_KEY}').get_data(as_text=True)
    urls = re.findall(r'<enclosure url="([^"]+)"', text)
    assert len(urls) == 1 and re.fullmatch(rf'{MEDIA}/episodes/{SLUG}/[0-9a-f]+\.mp3\?key={GLOBAL_KEY}', urls[0]), urls


def _under_hold_with_media(db, media, scenario, send_keys):
    """A cache in a state that needs a local key or base correction, served under a refresh hold."""
    media(MEDIA, send_keys=send_keys)
    if scenario == 'auth-turned-on':
        db.set_setting('feed_auth_enabled', 'false', is_default=False)
        _render(db, _rss('https://cdn.example.com/a.mp3'))
        db.set_setting('feed_auth_enabled', 'true', is_default=False)
    elif scenario == 'key-changed':
        _render(db, _rss('https://cdn.example.com/a.mp3'))
        db.set_setting('feed_auth_key', 'd' * 64, is_default=False)
    else:
        _rendered_at(db, OLD)
    _hold(db)
    return 'd' * 64 if scenario == 'key-changed' else GLOBAL_KEY


@pytest.mark.parametrize('scenario', ['auth-turned-on', 'key-changed', 'base-changed'])
@pytest.mark.parametrize('kind', ['global', 'subscriber', 'device'])
def test_the_media_address_with_the_switch_off_never_receives_a_key_through_a_local_correction(db, media, scenario, kind):
    global_key = _under_hold_with_media(db, media, scenario, send_keys=False)
    key = dict(_keys(db))[kind] if kind != 'global' else global_key
    with app.test_client() as client:
        response = _served(client, f'/{SLUG}?key={key}')
    text = response.get_data(as_text=True)
    assert response.status_code == 200
    assert not _keyed_on(text, MEDIA) and not _links_under(text, OLD)
    files = _file_urls(text)
    assert files and all(u.startswith(BASE + '/') and f'{key}' in u for u in files if '/cover-minuspod' in u or '.mp3' in u)


@pytest.mark.parametrize('scenario', ['auth-turned-on', 'key-changed', 'base-changed'])
def test_the_same_corrections_put_keyed_links_on_the_media_address_only_when_the_switch_is_on(db, media, scenario):
    key = _under_hold_with_media(db, media, scenario, send_keys=True)
    with app.test_client() as client:
        text = _served(client, f'/{SLUG}?key={key}').get_data(as_text=True)
    files = _file_urls(text)
    assert files and all(u.startswith(MEDIA + '/') and key in u for u in files)
    assert GLOBAL_KEY not in text or key == GLOBAL_KEY


def test_a_changed_media_address_moves_the_links_locally_with_no_fetch(db, media):
    media(MEDIA, send_keys=False)
    _render(db, _rss('https://cdn.example.com/a.mp3'))
    db.set_setting('feed_auth_enabled', 'false', is_default=False)
    cached = routes_mod.storage.get_rss(SLUG)
    _hold(db)
    with app.test_client() as client:
        first = _served(client, f'/{SLUG}').get_data(as_text=True)
        media(MEDIA_2, send_keys=False)
        second = _served(client, f'/{SLUG}').get_data(as_text=True)
    assert all(u.startswith(MEDIA + '/') for u in _file_urls(first)) and _file_urls(first)
    assert all(u.startswith(MEDIA_2 + '/') for u in _file_urls(second)) and MEDIA + '/' not in second
    assert extract_cached_base_url(routes_mod.storage.get_rss(SLUG)) == BASE and cached  # the cache stays on the server base


def test_publisher_artwork_on_the_media_domain_is_kept_and_never_refuses_the_feed(db, media):
    media(MEDIA, send_keys=False)
    art = f'{MEDIA}/art/cover.jpg?key={FAKE_KEY}'
    _render(db, _with_channel_art(_rss('https://cdn.example.com/a.mp3', extra_item=f'<itunes:image href="{art}"/>'), art))
    sub = db.create_feed_subscriber_key(SLUG, 'Phone')['token']
    with app.test_client() as client:
        for key in (GLOBAL_KEY, sub, dict(_keys(db))['device']):
            response = client.get(f'/{SLUG}?key={key}')
            text = response.get_data(as_text=True)
            assert response.status_code == 200
            assert text.count(f'href="{art}"') >= 1 and f'<url>{art}</url>' in text
            assert [u for u in _keyed_on(text, MEDIA) if 'art/cover.jpg' not in u] == []


def test_a_cache_in_the_earlier_3_0_format_is_read_and_served_without_a_fetch(db):
    """The earlier 3.0 build wrote the same prologue marker; only the render version differs, so the feed is read as marked."""
    old = _marked(
        f'<item><enclosure url="{BASE}/episodes/{SLUG}/{EP}.mp3?key={GLOBAL_KEY}" type="audio/mpeg"/></item>',
        version=RSS_RENDER_VERSION - 1)
    assert extract_cached_base_url(old) == BASE
    routes_mod.storage.save_rss(SLUG, old)
    feeds_mod.invalidate_feed_cache()
    sub = db.create_feed_subscriber_key(SLUG, 'Phone')['token']
    with app.test_client() as client, patch('main_app.feeds.refresh_rss_feed') as refresh:
        text = client.get(f'/{SLUG}?key={sub}').get_data(as_text=True)
    assert f'{BASE}/episodes/{SLUG}/{EP}.mp3?key={sub}' in text and GLOBAL_KEY not in text
    assert refresh.call_count <= 1  # the version mismatch asks for one re-render, nothing else does


def test_a_3_0_development_cache_with_its_marker_inside_the_channel_is_treated_as_unmarked_and_stamped(db):
    from rss_parser import render_marker
    body = (f'<?xml version="1.0" encoding="UTF-8"?>\n<!-- minuspod-rss-render-version:{RSS_RENDER_VERSION} -->\n'
            f'<rss xmlns:itunes="i"><channel><title>T</title>{render_marker(BASE, GLOBAL_KEY)}'
            f'<item><enclosure url="{BASE}/episodes/{SLUG}/{EP}.mp3?key={GLOBAL_KEY}"/></item></channel></rss>')
    assert extract_cached_base_url(body) is None
    routes_mod.storage.save_rss(SLUG, body)
    feeds_mod.invalidate_feed_cache()
    with app.test_client() as client, patch('main_app.feeds.refresh_rss_feed') as refresh:
        response = client.get(f'/{SLUG}?key={GLOBAL_KEY}')
    assert response.status_code == 200 and extract_cached_base_url(routes_mod.storage.get_rss(SLUG)) == BASE
    refresh.assert_not_called()


# --- the document's render mode is its own: the feed's current mode never decides how it is served ------------

PUBLISHER_SERVER_SHAPED = f'{BASE}/episodes/{SLUG}/{EP}.mp3'
ENCLOSURES = re.compile(r'<enclosure url="([^"]+)"')


def _set_mode(db, mode):
    db.update_podcast(SLUG, **PROCESSING_MODE_COLUMN_UPDATES[mode])
    feeds_mod.invalidate_feed_cache()


def _serve_under_hold(db, keys):
    _hold(db)
    served = {}
    with app.test_client() as client, patch('main_app.feeds.refresh_rss_feed') as refresh:
        for kind, key in keys.items():
            response = client.get(f'/{SLUG}?key={key}')
            assert response.status_code == 200, (kind, response.status_code)
            served[kind] = response.get_data(as_text=True)
    refresh.assert_not_called()
    return served


def test_the_marker_records_the_render_mode_in_one_exact_form(db):
    from rss_parser import extract_cached_direct, render_marker
    standard = _render(db, _rss('https://cdn.example.com/a.mp3'))
    direct = _render(db, _rss('https://cdn.example.com/a.mp3'), mode='direct')
    assert ' mode=' not in re.search(r'<!-- minuspod-rss-render:[^>]*-->', standard).group(0)
    assert re.search(r'<!-- minuspod-rss-render: base=\S+ key=\w+ mode=direct -->', direct)
    assert (extract_cached_direct(standard), extract_cached_direct(direct)) == (False, True)
    assert extract_cached_base_url(direct) == BASE
    marker = render_marker(BASE, None, True)
    prologue = f'<?xml version="1.0"?>\n<!-- minuspod-rss-render-version:{RSS_RENDER_VERSION} -->\n'
    for bad in (marker.replace('mode=direct', 'mode=Direct'), marker.replace('mode=direct', 'mode=standard'),
                marker.replace('mode=direct', 'mode=direct mode=direct'), marker.replace(' mode=direct', 'mode=direct'),
                marker.replace(' key=none mode=direct', ' mode=direct key=none'), marker.replace('mode=direct', 'mode=')):
        assert extract_cached_base_url(prologue + bad + '\n<rss/>') is None, bad
        assert extract_cached_direct(prologue + bad + '\n<rss/>') is False, bad


def test_standard_to_direct_under_a_hold_serves_the_keyed_enclosures_for_every_key_kind(db):
    from rss_parser import extract_cached_feed_key_id, feed_key_id
    _render(db, _rss('https://cdn.example.com/a.mp3'))
    _set_mode(db, 'direct')
    keys = _keys(db)
    for kind, body in _serve_under_hold(db, keys).items():
        enclosures = ENCLOSURES.findall(body)
        assert enclosures and all(u.startswith(f'{BASE}/episodes/{SLUG}/') and u.endswith(f'?key={keys[kind]}')
                                  for u in enclosures), kind
    stored = routes_mod.storage.get_rss(SLUG)
    assert extract_cached_feed_key_id(stored) == feed_key_id(GLOBAL_KEY)
    assert all(u.endswith(f'?key={GLOBAL_KEY}') for u in ENCLOSURES.findall(stored))


def test_a_key_rotation_re_keys_the_enclosures_of_a_document_the_feed_has_left(db):
    _render(db, _rss('https://cdn.example.com/a.mp3'))
    _set_mode(db, 'direct')
    new_key = 'd' * 64
    db.set_setting('feed_auth_key', new_key, is_default=False)
    body = _serve_under_hold(db, {'global': new_key})['global']
    assert GLOBAL_KEY not in body
    assert all(u.endswith(f'?key={new_key}') for u in ENCLOSURES.findall(body))
    assert all(u.endswith(f'?key={new_key}') for u in ENCLOSURES.findall(routes_mod.storage.get_rss(SLUG)))


def test_direct_to_standard_under_a_hold_leaves_publisher_enclosures_untouched_and_unkeyed(db):
    _render(db, _rss(PUBLISHER_SERVER_SHAPED), mode='direct')
    _set_mode(db, 'standard')
    for kind, body in _serve_under_hold(db, _keys(db)).items():
        assert ENCLOSURES.findall(body) == [PUBLISHER_SERVER_SHAPED], kind


def test_a_document_rendered_in_another_mode_asks_for_a_re_render_once_a_refresh_is_possible(db):
    _render(db, _rss('https://cdn.example.com/a.mp3'))
    _set_mode(db, 'direct')
    db.update_podcast(SLUG, last_refresh_attempt_at=(utc_now() - timedelta(hours=1)).strftime('%Y-%m-%dT%H:%M:%SZ'))
    with app.test_client() as client, patch('main_app.feeds.refresh_rss_feed') as refresh:
        assert client.get(f'/{SLUG}?key={GLOBAL_KEY}').status_code == 200
    assert refresh.call_count == 1 and refresh.call_args.kwargs['force'] is True


@pytest.mark.parametrize('before,after', [('standard', 'direct'), ('direct', 'standard')])
def test_after_a_successful_refresh_the_document_is_in_the_new_mode(db, before, after):
    from rss_parser import extract_cached_direct
    body = _rss(PUBLISHER_SERVER_SHAPED)
    _render(db, body, mode=before)
    _set_mode(db, after)
    with patch.object(feeds_mod.rss_parser, 'fetch_feed_conditional', return_value=(body, None, None)), \
            patch.object(feeds_mod.storage, 'download_artwork'):
        assert feeds_mod.refresh_rss_feed(SLUG, f'https://example.com/{SLUG}.xml', force=True).success
    assert extract_cached_direct(routes_mod.storage.get_rss(SLUG)) is (after == 'direct')
    for kind, key in _keys(db).items():
        with app.test_client() as client, patch('main_app.feeds.refresh_rss_feed') as refresh:
            text = client.get(f'/{SLUG}?key={key}').get_data(as_text=True)
        refresh.assert_not_called()
        enclosures = ENCLOSURES.findall(text)
        if after == 'direct':
            assert enclosures == [PUBLISHER_SERVER_SHAPED], kind
        else:
            assert enclosures and all(u.endswith(f'?key={key}') for u in enclosures), kind


def test_a_direct_render_from_before_the_mode_field_is_never_keyed_and_is_sent_to_a_re_render(db):
    """Its marker has no mode and its version is old: _at_current_key_state refuses it (untrusted, served 503) while the feed is direct."""
    cached = _render(db, _rss(PUBLISHER_SERVER_SHAPED), mode='direct')
    old = cached.replace(' mode=direct', '').replace(
        f'minuspod-rss-render-version:{RSS_RENDER_VERSION}', f'minuspod-rss-render-version:{RSS_RENDER_VERSION - 1}')
    assert old != cached
    routes_mod.storage.save_rss(SLUG, old)
    feeds_mod.invalidate_feed_cache()
    sub = db.create_feed_subscriber_key(SLUG, 'Phone')['token']
    with app.test_client() as client, patch('main_app.feeds.refresh_rss_feed') as refresh:
        responses = [client.get(f'/{SLUG}?key={key}') for key in (GLOBAL_KEY, sub)]
    assert [r.status_code for r in responses] == [503, 503]
    assert refresh.call_count >= 1
    assert routes_mod.storage.get_rss(SLUG) == old


def test_the_background_stamper_marks_an_unmarked_cache_as_standard_and_leaves_a_direct_marker_alone(db):
    import feed_key_state
    direct = _render(db, _rss('https://cdn.example.com/a.mp3'), mode='direct')
    assert feed_key_state.stamp_legacy_feed(SLUG, direct, BASE) is None
    legacy = _legacy(_legacy_enclosure(SLUG))
    stamped = feed_key_state.stamp_legacy_feed(SLUG, legacy, BASE, direct=False)
    assert extract_cached_base_url(stamped) == BASE and ' mode=' not in stamped.split('<rss>')[0]
    conn = db.get_connection()
    conn.execute("DELETE FROM schema_migrations WHERE name = ?", (feed_key_state.STAMP_GATE,))
    conn.commit()
    _set_mode(db, 'direct')
    routes_mod.storage.save_rss(SLUG, legacy)
    feed_key_state.stamp_cached_feeds(db, routes_mod.storage)
    assert ' mode=' not in routes_mod.storage.get_rss(SLUG).split('<rss>')[0]
    assert extract_cached_base_url(routes_mod.storage.get_rss(SLUG)) == BASE


def test_the_relay_rewrite_leaves_a_direct_documents_publisher_enclosure_alone(db):
    rss = (f'<rss><channel><item><enclosure url="{PUBLISHER_SERVER_SHAPED}" type="audio/mpeg" />'
           f'<itunes:image href="{BASE}/episodes/{SLUG}/{EP}/artwork" /></item></channel></rss>')
    address = culvert_urls.RemoteAddress('https://relay.example.org', 't' * 16, 'abcdef')
    with app.app_context():
        direct = culvert_urls.rewrite_feed_links(rss, BASE, address, direct=True)
        standard = culvert_urls.rewrite_feed_links(rss, BASE, address)
    assert f'<enclosure url="{PUBLISHER_SERVER_SHAPED}" type="audio/mpeg" />' in direct
    assert f'href="{BASE}/episodes/' not in direct  # the artwork is a server link and is relayed
    assert PUBLISHER_SERVER_SHAPED not in standard and 'https://relay.example.org' in standard


def test_a_relayed_direct_feed_keeps_the_publisher_enclosure_and_a_relayed_standard_feed_does_not(db):
    address = culvert_urls.RemoteAddress('https://relay.example.org', 't' * 16, 'abcdef')
    for mode in ('direct', 'standard'):
        _render(db, _rss(PUBLISHER_SERVER_SHAPED), mode=mode)
        with app.test_client() as client, patch.object(routes_mod, 'is_culvert_request', return_value=True), \
                patch.object(routes_mod, 'remote_address', return_value=address):
            body = client.get(f'/{SLUG}?key={GLOBAL_KEY}').get_data(as_text=True)
        assert (f'<enclosure url="{PUBLISHER_SERVER_SHAPED}"' in body) is (mode == 'direct'), mode


def test_the_guard_scans_links_moved_to_the_media_address(db, media):
    media(MEDIA, send_keys=True)
    other = db.create_feed_subscriber_key(SLUG, 'Other')['token']
    mine = db.create_feed_subscriber_key(SLUG, 'Mine')['token']
    body = f'<rss><channel><item><enclosure url="{MEDIA}/episodes/{SLUG}/{EP}.mp3?key={{}}"/></item></channel></rss>'
    with app.test_request_context(f'/{SLUG}?key={mine}'):
        assert routes_mod._serves_a_foreign_key(body.format(other), SLUG, BASE) is True
        assert routes_mod._serves_a_foreign_key(body.format(mine), SLUG, BASE) is False


@pytest.mark.parametrize('kind', ['global', 'subscriber', 'device'])
def test_a_server_address_nested_under_the_media_address_serves_keyed_feeds_with_the_switch_off(db, media, kind):
    nested = MEDIA + '/pod'
    db.set_setting('base_url', nested, is_default=False)
    media(MEDIA, send_keys=False)
    _render(db, _rss('https://cdn.example.com/a.mp3'))
    key = dict(_keys(db))[kind]
    with app.test_client() as client:
        response = _served(client, f'/{SLUG}?key={key}')
    assert response.status_code == 200
    enclosures = re.findall(r'<enclosure url="([^"]+)"', response.get_data(as_text=True))
    assert enclosures and all(u.startswith(nested + '/episodes/') and u.endswith(f'?key={key}') for u in enclosures)


def test_a_different_origin_media_address_with_the_switch_off_still_leaves_keyed_links_on_the_server(db, media):
    media(MEDIA, send_keys=False)
    _render(db, _rss('https://cdn.example.com/a.mp3'))
    with app.test_client() as client:
        text = _served(client, f'/{SLUG}?key={GLOBAL_KEY}').get_data(as_text=True)
    assert not _keyed_on(text, MEDIA) and all(u.startswith(BASE + '/') for u in re.findall(r'<enclosure url="([^"]+)"', text))
