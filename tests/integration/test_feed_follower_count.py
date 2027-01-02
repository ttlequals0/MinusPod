"""followerCount on the feed list and detail, and the followers=none filter."""
import pytest

from tests.app_bootstrap import bootstrap

bootstrap('feed_follower_count_')

import database  # noqa: E402
from api import limiter  # noqa: E402
from main_app import app, db as app_db  # noqa: E402
from tests.integration.openapi_conformance import assert_response_conforms  # noqa: E402

pytestmark = pytest.mark.usefixtures('no_feed_fetch')

SLUGS = ['followers-a', 'followers-b', 'followers-c', 'followers-d']


@pytest.fixture
def db():
    database.Database._instance = app_db
    d = app_db
    conn = d.get_connection()
    conn.execute("DELETE FROM profiles WHERE username != 'owner'")
    conn.commit()
    d.set_setting('app_password', '')
    for slug in SLUGS:
        if d.get_podcast_row(slug):
            d.delete_podcast(slug)
    ids = {slug: d.create_podcast(slug, f'https://example.com/{slug}.xml', slug, follow=False) for slug in SLUGS}
    first = d.first_profile_id()
    second = d.create_profile('second.user', 'Second')['id']
    d.follow_show(first, ids['followers-a'])
    d.follow_show(second, ids['followers-a'])
    d.follow_show(first, ids['followers-b'])
    limiter.enabled = False
    yield d
    limiter.enabled = True
    for slug in SLUGS:
        d.delete_podcast(slug)
    conn.execute("DELETE FROM profiles WHERE username != 'owner'")
    conn.commit()


@pytest.fixture
def client(db):
    app.config['TESTING'] = True
    with app.test_client() as c:
        with c.session_transaction() as sess:
            sess['authenticated'] = True
        c.get('/api/v1/auth/status')
        yield c


def _listed(client, query=''):
    response = client.get(f'/api/v1/feeds{query}')
    assert response.status_code == 200, response.get_json()
    return response.get_json()


def _ours(body):
    return {f['slug']: f['followerCount'] for f in body['feeds'] if f['slug'] in SLUGS}


def test_the_list_carries_each_feeds_follower_count(client):
    body = _listed(client)
    assert _ours(body) == {'followers-a': 2, 'followers-b': 1, 'followers-c': 0, 'followers-d': 0}
    assert_response_conforms('get', '/feeds', client.get('/api/v1/feeds'))


def test_the_detail_carries_the_follower_count(client):
    detail = client.get('/api/v1/feeds/followers-a')
    assert detail.get_json()['followerCount'] == 2
    assert client.get('/api/v1/feeds/followers-c').get_json()['followerCount'] == 0
    assert_response_conforms('get', '/feeds/{slug}', detail)


def test_followers_none_lists_only_feeds_nobody_follows(client):
    body = _listed(client, '?followers=none')
    assert set(_ours(body)) == {'followers-c', 'followers-d'}
    assert {f['followerCount'] for f in body['feeds']} == {0}
    assert body['total'] == len(body['feeds'])


def test_the_filter_applies_before_the_page_is_cut(client):
    first = _listed(client, '?followers=none&page=1&limit=1&sortBy=title&sortDir=asc')
    second = _listed(client, '?followers=none&page=2&limit=1&sortBy=title&sortDir=asc')
    assert first['total'] == second['total'] == len([f for f in _listed(client, '?followers=none')['feeds']])
    assert [f['followerCount'] for f in first['feeds'] + second['feeds']] == [0, 0]
    assert len({f['slug'] for f in first['feeds'] + second['feeds']}) == 2
    paged = _listed(client, '?followers=none&page=1&limit=50')
    assert {f['followerCount'] for f in paged['feeds']} == {0}


def test_a_feed_leaves_the_filter_once_someone_follows_it(client, db):
    db.follow_show(db.first_profile_id(), db.get_podcast_row('followers-c')['id'])
    assert set(_ours(_listed(client, '?followers=none'))) == {'followers-d'}
    db.unfollow_show(db.first_profile_id(), db.get_podcast_row('followers-c')['id'])
    assert set(_ours(_listed(client, '?followers=none'))) == {'followers-c', 'followers-d'}


@pytest.mark.parametrize('value', ['any', '', 'NONE', 'all'])
def test_any_other_filter_value_is_a_400(client, value):
    response = client.get(f'/api/v1/feeds?followers={value}')
    assert response.status_code == 400
    assert 'followers' in response.get_json()['error']


def _follow_statements(db, client, query):
    seen = []
    conn = db.get_connection()
    conn.set_trace_callback(seen.append)
    try:
        assert client.get(f'/api/v1/feeds{query}').status_code == 200
    finally:
        conn.set_trace_callback(None)
    return len([s for s in seen if 'profile_follows' in s])


@pytest.mark.parametrize('query', ['', '?page=1&limit=200', '?followers=none', '?sortBy=title'])
def test_the_follower_queries_do_not_grow_with_the_number_of_feeds(client, db, query):
    before = _follow_statements(db, client, query)
    extra = [f'followers-extra-{n}' for n in range(12)]
    try:
        for slug in extra:
            db.create_podcast(slug, f'https://example.com/{slug}.xml', slug, follow=False)
        assert _follow_statements(db, client, query) == before
    finally:
        for slug in extra:
            db.delete_podcast(slug)
    assert before == (2 if query == '?followers=none' else 1)
