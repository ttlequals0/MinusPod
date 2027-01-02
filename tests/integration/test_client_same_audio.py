"""A feed a device adds joins an existing feed when their recent episodes share audio links."""
# ruff: noqa: F811
from unittest.mock import patch

import pytest

from tests.client_helpers import new_feeds_used_today
from tests.integration.test_client_library import (  # noqa: F401  (fixtures)
    BASE, PW, client, db, device, feed_xml, put_show, second, seed_feed, web,
)

from client_api.playback import show_key
from utils.source_guid import derived_guid

A_URL = 'https://example.com/a.xml'
B_URL = 'https://mirror.example.org/b.xml'


def audio(n, prefix='https://cdn.example.com/a'):
    return f'{prefix}-{n}.mp3'


def seed_episodes(db, slug, urls):
    for n, url in enumerate(urls):
        db.upsert_episode(slug, f'{slug}-{n}', title=f'Episode {n}', original_url=url)


def feed_a(db, count=10, slug='show-a', **kwargs):
    seed_feed(db, slug, url=A_URL if slug == 'show-a' else f'https://example.com/{slug}.xml', **kwargs)
    seed_episodes(db, slug, [audio(n) for n in range(count)])


def serve(web, url, urls, title='Show'):
    web.feeds[url] = feed_xml(title, items=[(f'Ep {n}', f'guid-{url}-{n}', u) for n, u in enumerate(urls)])


def mixed(shared, total=10):
    """A feed's links: the first `shared` are feed A's, the rest are its own."""
    return [audio(n) if n < shared else audio(n, 'https://other.example.net/b') for n in range(total)]


def podcast_rows(db):
    return [tuple(r) for r in db.get_connection().execute('SELECT * FROM podcasts ORDER BY id')]


def allowance(db):
    return db.get_connection().execute('SELECT match_allowance_remaining FROM profiles').fetchone()[0]


def following(db, slug):
    pid = db.get_podcast_row(slug)['id']
    return db.get_profile_follow(db.first_profile_id(), pid) is not None


def test_three_shared_links_of_ten_join_the_existing_feed(client, db, device, web):
    feed_a(db)
    serve(web, B_URL, mixed(3))
    before = podcast_rows(db)
    response = put_show(client, derived_guid(B_URL), device(), feedUrl=B_URL)
    assert response.status_code == 200
    body = response.get_json()
    assert body['slug'] == 'show-a' and body['showKey'] == show_key(db.get_podcast_row('show-a'))
    assert podcast_rows(db) == before
    assert B_URL not in str(podcast_rows(db)) and 'mirror.example.org' not in str(podcast_rows(db))
    assert following(db, 'show-a')
    assert new_feeds_used_today(db, db.first_profile_id()) == 0 and allowance(db) == 500


def test_two_shared_links_of_ten_make_a_separate_feed(client, db, device, web):
    feed_a(db)
    serve(web, B_URL, mixed(2))
    body = put_show(client, derived_guid(B_URL), device(), feedUrl=B_URL).get_json()
    assert body['slug'] != 'show-a' and body['showKey'] == derived_guid(B_URL)
    assert len(podcast_rows(db)) == 2
    assert new_feeds_used_today(db, db.first_profile_id()) == 1


def test_only_the_ten_latest_episodes_count(client, db, device, web):
    feed_a(db)
    urls = mixed(0, 10) + [audio(n) for n in range(3)]
    serve(web, B_URL, urls)
    body = put_show(client, derived_guid(B_URL), device(), feedUrl=B_URL).get_json()
    assert body['slug'] != 'show-a' and len(podcast_rows(db)) == 2


@pytest.mark.parametrize('shared,total,joins', [(2, 2, True), (1, 2, False), (0, 0, False), (1, 1, True)])
def test_a_short_feed_joins_only_when_every_episode_matches(client, db, device, web, shared, total, joins):
    feed_a(db)
    serve(web, B_URL, mixed(shared, total))
    body = put_show(client, derived_guid(B_URL), device(), feedUrl=B_URL).get_json()
    assert (body['slug'] == 'show-a') is joins
    assert len(podcast_rows(db)) == (1 if joins else 2)


def test_an_administrators_feed_is_preferred_over_an_older_device_added_one(client, db, device, web):
    feed_a(db, slug='older-device')
    db.get_connection().execute("UPDATE podcasts SET device_added = 1, created_at = '2020-01-01 00:00:00' WHERE slug = 'older-device'")
    feed_a(db, slug='admin-added')
    db.get_connection().commit()
    serve(web, B_URL, mixed(4))
    assert put_show(client, derived_guid(B_URL), device(), feedUrl=B_URL).get_json()['slug'] == 'admin-added'


def test_links_that_differ_only_in_the_query_string_do_not_match(client, db, device, web):
    feed_a(db, slug='private-a')
    seed_episodes(db, 'private-a', [f'{audio(n)}?token=one' for n in range(10)])
    serve(web, B_URL, [f'{audio(n)}?token=two' for n in range(10)])
    body = put_show(client, derived_guid(B_URL), device(), feedUrl=B_URL).get_json()
    assert body['slug'] != 'private-a' and len(podcast_rows(db)) == 2


def test_the_scheme_and_host_match_in_any_case_and_a_fragment_is_ignored(client, db, device, web):
    feed_a(db)
    serve(web, B_URL, [f'HTTPS://CDN.Example.com/a-{n}.mp3#part' for n in range(3)])
    assert put_show(client, derived_guid(B_URL), device(), feedUrl=B_URL).get_json()['slug'] == 'show-a'


def test_a_match_joins_several_addresses_of_one_show_and_adds_the_rest(client, db, device, web):
    feed_a(db)
    other = 'https://mirror.example.net/c.xml'
    third = 'https://elsewhere.example.org/d.xml'
    serve(web, B_URL, mixed(3))
    serve(web, other, mixed(5))
    serve(web, third, mixed(0), title='Unrelated')
    results = client.post(f'{BASE}/library/match', headers=device(),
                          json={'shows': [{'feedUrl': B_URL}, {'feedUrl': other}, {'feedUrl': third}]}).get_json()['results']
    assert [r['result'] for r in results] == ['followed_existing', 'followed_existing', 'added_direct']
    assert results[0]['show']['slug'] == results[1]['show']['slug'] == 'show-a'
    assert len(podcast_rows(db)) == 2 and allowance(db) == 499 and new_feeds_used_today(db, db.first_profile_id()) == 0


def test_a_declared_guid_with_different_audio_neither_takes_nor_joins_the_show(client, db, device, web):
    guid = '41414141-4141-4141-8141-414141414141'
    feed_a(db, guid=guid)
    before = podcast_rows(db)
    web.feeds[B_URL] = feed_xml('Show', guid=guid, items=[(f'Ep {n}', f'g{n}', u) for n, u in enumerate(mixed(0))])
    body = put_show(client, guid, device(), feedUrl=B_URL).get_json()
    assert body['slug'] != 'show-a' and body['showKey'] == derived_guid(B_URL)
    assert podcast_rows(db)[0] == before[0] and len(podcast_rows(db)) == 2


def test_an_administrator_adding_the_feed_is_not_joined(client, db, web):
    feed_a(db)
    assert client.post('/api/v1/auth/login', json={'password': PW}).status_code == 200
    token = client.get_cookie('minuspod_csrf').value
    with patch('api.feeds.validate_feed_source_url'), patch('main_app.feeds.refresh_rss_feed'):
        response = client.post('/api/v1/feeds', json={'sourceUrl': B_URL, 'slug': 'admin-b'}, headers={'X-CSRF-Token': token})
    assert response.status_code == 201
    assert db.get_podcast_row('admin-b')['source_url'] == B_URL and len(podcast_rows(db)) == 2


def test_a_link_repeated_in_several_items_counts_once(client, db, device, web):
    feed_a(db)
    serve(web, B_URL, [audio(0)] * 9 + [audio(5, 'https://other.example.net/b')])
    body = put_show(client, derived_guid(B_URL), device(), feedUrl=B_URL).get_json()
    assert body['slug'] != 'show-a' and len(podcast_rows(db)) == 2


def test_a_feed_of_one_distinct_link_repeated_joins_by_the_short_feed_rule(client, db, device, web):
    feed_a(db)
    serve(web, B_URL, [audio(0)] * 10)
    assert put_show(client, derived_guid(B_URL), device(), feedUrl=B_URL).get_json()['slug'] == 'show-a'


def test_a_later_follower_joins_an_earlier_device_added_feed_unless_an_administrators_feed_has_the_audio(
        client, db, device, second, web):
    feed_a(db, slug='by-device')
    db.get_connection().execute("UPDATE podcasts SET device_added = 1 WHERE slug = 'by-device'")
    db.get_connection().commit()
    serve(web, B_URL, mixed(4))
    assert put_show(client, derived_guid(B_URL), second, feedUrl=B_URL).get_json()['slug'] == 'by-device'
    feed_a(db, slug='by-admin')
    other = 'https://mirror.example.net/c.xml'
    serve(web, other, mixed(4))
    assert put_show(client, derived_guid(other), device(), feedUrl=other).get_json()['slug'] == 'by-admin'


def test_empty_links_never_match(client, db, device, web):
    feed_a(db)
    seed_episodes(db, 'show-a', ['', '', ''])
    web.feeds[B_URL] = feed_xml('Show', items=[]).replace('</channel>', ''.join(
        f'<item><title>E{n}</title><guid>g{n}</guid><enclosure url="" type="audio/mpeg" length="1"/></item>' for n in range(3)) + '</channel>')
    body = put_show(client, derived_guid(B_URL), device(), feedUrl=B_URL).get_json()
    assert body['slug'] != 'show-a'
