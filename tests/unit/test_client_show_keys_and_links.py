"""Show key lookup and the file link builder: same answers as the full scan and the old f-strings."""
import pytest

from tests.app_bootstrap import bootstrap

bootstrap('client_show_keys_')

import database  # noqa: E402
from client_api.playback import resolve_show_key, show_key  # noqa: E402
from main_app import app  # noqa: E402
from utils.episode_paths import file_link  # noqa: E402

DECLARED = '11111111-2222-4333-8444-555555555555'
SLUGS = ('show-keys-declared', 'show-keys-derived', 'show-keys-blank')


@pytest.fixture
def db():
    d = database.Database()
    for slug in SLUGS:
        if d.get_podcast_row(slug):
            d.delete_podcast(slug)
    d.create_podcast(SLUGS[0], 'https://example.com/declared.xml', 'Declared')
    d.create_podcast(SLUGS[1], 'https://example.com/derived.xml', 'Derived')
    d.create_podcast(SLUGS[2], 'https://example.com/blank.xml', 'Blank')
    conn = d.get_connection()
    conn.execute("UPDATE podcasts SET source_guid = ? WHERE slug = ?", (DECLARED, SLUGS[0]))
    conn.execute("UPDATE podcasts SET source_guid = '' WHERE slug = ?", (SLUGS[2],))
    conn.commit()
    yield d
    for slug in SLUGS:
        d.delete_podcast(slug)


def test_a_declared_guid_is_found_in_any_case(db):
    assert resolve_show_key(db, DECLARED)['slug'] == SLUGS[0]
    assert resolve_show_key(db, f'  {DECLARED.upper()} ')['slug'] == SLUGS[0]


@pytest.mark.parametrize('slug', SLUGS[1:])
def test_a_derived_guid_is_found_for_a_feed_with_no_or_an_empty_guid(db, slug):
    row = db.get_podcast_row(slug)
    assert resolve_show_key(db, show_key(row))['slug'] == slug


def test_an_unknown_key_is_none(db):
    assert resolve_show_key(db, '99999999-2222-4333-8444-555555555555') is None


def test_the_derived_keys_are_read_once_per_request(db):
    keys = [show_key(db.get_podcast_row(slug)) for slug in SLUGS[1:]]
    seen = []
    conn = db.get_connection()
    with app.test_request_context():
        conn.set_trace_callback(seen.append)
        try:
            assert [resolve_show_key(db, k)['slug'] for k in keys] == list(SLUGS[1:])
        finally:
            conn.set_trace_callback(None)
    assert len([s for s in seen if "source_guid IS NULL" in s]) == 1


def test_file_links_are_the_documented_urls():
    base, slug, ident, key = 'https://pods.example.com', 'example-podcast', 'a1b2c3d4e5f6', 'k' * 64
    assert file_link(base, slug, ident, 'transcript') == f'{base}/episodes/{slug}/{ident}.vtt'
    assert file_link(base, slug, ident, 'transcript', key) == f'{base}/episodes/{slug}/{ident}.vtt?key={key}'
    assert file_link(base, slug, ident, 'chapters', key) == f'{base}/episodes/{slug}/{ident}/chapters.json?key={key}'
    assert file_link(base, slug, ident, 'original') == f'{base}/api/v1/client/feeds/{slug}/episodes/{ident}/original.mp3'
    assert file_link('', slug, ident, 'chapters') == f'/episodes/{slug}/{ident}/chapters.json'
