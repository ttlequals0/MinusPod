"""GET /system/queue state paging and POST /episodes/processing/queue-priority."""
import json
import os
import sys
import tempfile

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..', 'src'))
os.environ.setdefault('MINUSPOD_DATA_DIR',
                      tempfile.mkdtemp(prefix='queue-listing-bulk-test-'))

SLUG = 'queue-listing-feed'
OTHER = 'queue-listing-other'
BULK = '/api/v1/episodes/processing/queue-priority'


@pytest.fixture
def seeded(app_client):
    from api import get_database
    db = get_database()
    for slug in (SLUG, OTHER):
        db.create_podcast(slug, f'https://example.com/{slug}.xml', slug)
    conn = db.get_connection()
    conn.execute("DELETE FROM auto_process_queue")
    conn.commit()
    yield {'db': db, 'ids': {s: db.get_podcast_by_slug(s)['id'] for s in (SLUG, OTHER)}}
    conn.execute("DELETE FROM auto_process_queue")
    conn.commit()
    for slug in (SLUG, OTHER):
        db.delete_podcast(slug)


def _row(db, podcast_id, episode_id, status='pending', priority=0, minutes_ago=0,
         attempts=0, error=None, updated_minutes_ago=0):
    conn = db.get_connection()
    conn.execute(
        """INSERT INTO auto_process_queue
           (podcast_id, episode_id, original_url, title, status, priority, attempts,
            error_message, created_at, updated_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, datetime('now', ?), strftime('%Y-%m-%dT%H:%M:%SZ', 'now', ?))""",
        (podcast_id, episode_id, f'https://example.com/{episode_id}.mp3', f'Episode {episode_id}',
         status, priority, attempts, error, f'-{minutes_ago} minutes', f'-{updated_minutes_ago} minutes'))
    conn.commit()


def _authed(client):
    with client.session_transaction() as sess:
        sess['authenticated'] = True
    client.get('/api/v1/auth/status')


def _queue(client, query=''):
    return client.get(f'/api/v1/system/queue{query}')


def _priorities(db, slug):
    rows = db.get_connection().execute(
        """SELECT q.episode_id, q.priority FROM auto_process_queue q
           JOIN podcasts p ON p.id = q.podcast_id WHERE p.slug = ?""", (slug,)).fetchall()
    return {r['episode_id']: r['priority'] for r in rows}


class TestQueueListing:
    def test_default_payload_is_unchanged(self, app_client, seeded):
        db, pid = seeded['db'], seeded['ids'][SLUG]
        _row(db, pid, 'a1b2c3d4e5f1', priority=5, minutes_ago=3)
        _row(db, pid, 'a1b2c3d4e5f2', status='processing', priority=9, minutes_ago=2)
        _row(db, pid, 'a1b2c3d4e5f3', status='failed', attempts=3, error='boom')
        _row(db, pid, 'a1b2c3d4e5f4', status='completed')
        _authed(app_client)

        body = _queue(app_client).get_json()

        assert set(body) == {'pending', 'processing', 'completed', 'failed', 'deferred', 'total', 'items'}
        assert (body['pending'], body['processing'], body['completed'], body['failed'],
                body['total']) == (1, 1, 1, 1, 4)
        assert [i['episodeId'] for i in body['items']] == ['a1b2c3d4e5f2', 'a1b2c3d4e5f1']
        assert set(body['items'][0]) == {'id', 'episodeId', 'podcastSlug', 'status', 'priority', 'createdAt', 'lane'}

    def test_default_payload_caps_items_at_100(self, app_client, seeded):
        db, pid = seeded['db'], seeded['ids'][SLUG]
        conn = db.get_connection()
        conn.executemany(
            """INSERT INTO auto_process_queue (podcast_id, episode_id, original_url, status)
               VALUES (?, ?, 'https://example.com/a.mp3', 'pending')""",
            [(pid, f'{i:012x}') for i in range(105)])
        conn.commit()
        _authed(app_client)

        body = _queue(app_client).get_json()

        assert body['pending'] == 105 and len(body['items']) == 100
        assert 'itemsTotal' not in body

    def test_state_pending_lists_in_dequeue_order_with_extra_fields(self, app_client, seeded):
        db, pid = seeded['db'], seeded['ids'][SLUG]
        _row(db, pid, 'a1b2c3d4e5f1', priority=0, minutes_ago=30, attempts=1, error='retry me')
        _row(db, pid, 'a1b2c3d4e5f2', priority=20, minutes_ago=1)
        _row(db, pid, 'a1b2c3d4e5f3', priority=0, minutes_ago=5)
        _row(db, pid, 'a1b2c3d4e5f4', status='failed')
        _authed(app_client)

        body = _queue(app_client, '?state=pending').get_json()

        assert [i['episodeId'] for i in body['items']] == ['a1b2c3d4e5f2', 'a1b2c3d4e5f1', 'a1b2c3d4e5f3']
        assert body['itemsTotal'] == 3
        assert body['pending'] == 3 and body['failed'] == 1
        first = body['items'][1]
        assert (first['attempts'], first['errorMessage']) == (1, 'retry me')
        assert isinstance(first['updatedAt'], str)
        assert {'id', 'episodeId', 'podcastSlug', 'status', 'priority', 'createdAt', 'lane'} <= set(first)

    def test_rows_carry_their_lane(self, app_client, seeded):
        db, pid = seeded['db'], seeded['ids'][SLUG]
        for ep in ('a1b2c3d4e5f1', 'a1b2c3d4e5f2', 'a1b2c3d4e5f3'):
            _row(db, pid, ep)
            db.upsert_episode(SLUG, ep, title=ep, status='pending')
        db.get_connection().execute("UPDATE auto_process_queue SET lane = 'stream' WHERE episode_id = 'a1b2c3d4e5f1'")
        db.get_connection().commit()
        db.upsert_episode(SLUG, 'a1b2c3d4e5f2', reprocess_mode='recut')
        _authed(app_client)

        for query in ('', '?state=pending'):
            lanes = {i['episodeId']: i['lane'] for i in _queue(app_client, query).get_json()['items']}
            assert lanes == {'a1b2c3d4e5f1': 'stream', 'a1b2c3d4e5f2': 'light', 'a1b2c3d4e5f3': 'main'}

    def test_state_processing_lists_only_processing(self, app_client, seeded):
        db, pid = seeded['db'], seeded['ids'][SLUG]
        _row(db, pid, 'a1b2c3d4e5f1', status='processing')
        _row(db, pid, 'a1b2c3d4e5f2')
        _authed(app_client)

        body = _queue(app_client, '?state=processing').get_json()

        assert [i['episodeId'] for i in body['items']] == ['a1b2c3d4e5f1']
        assert body['itemsTotal'] == 1

    @pytest.mark.parametrize('state', ['failed', 'completed'])
    def test_terminal_states_list_most_recently_updated_first(self, app_client, seeded, state):
        db, pid = seeded['db'], seeded['ids'][SLUG]
        _row(db, pid, 'a1b2c3d4e5f1', status=state, updated_minutes_ago=30, error='old')
        _row(db, pid, 'a1b2c3d4e5f2', status=state, updated_minutes_ago=1, error='new')
        _row(db, pid, 'a1b2c3d4e5f3', status=state, updated_minutes_ago=10)
        _row(db, pid, 'a1b2c3d4e5f4', status='pending')
        _authed(app_client)

        body = _queue(app_client, f'?state={state}').get_json()

        assert [i['episodeId'] for i in body['items']] == ['a1b2c3d4e5f2', 'a1b2c3d4e5f3', 'a1b2c3d4e5f1']
        assert body['itemsTotal'] == 3
        assert body['items'][0]['errorMessage'] == 'new'
        assert body['items'][0]['status'] == state

    def test_paging_slices_the_state_and_keeps_the_total(self, app_client, seeded):
        db, pid = seeded['db'], seeded['ids'][SLUG]
        for i in range(5):
            _row(db, pid, f'a1b2c3d4e5f{i}', status='failed', updated_minutes_ago=i)
        _authed(app_client)

        page = _queue(app_client, '?state=failed&offset=1&limit=2').get_json()
        past = _queue(app_client, '?state=failed&offset=9').get_json()

        assert [i['episodeId'] for i in page['items']] == ['a1b2c3d4e5f1', 'a1b2c3d4e5f2']
        assert page['itemsTotal'] == 5
        assert past['items'] == [] and past['itemsTotal'] == 5

    def test_limit_above_100_is_honoured_with_a_state(self, app_client, seeded):
        db, pid = seeded['db'], seeded['ids'][SLUG]
        conn = db.get_connection()
        conn.executemany(
            """INSERT INTO auto_process_queue (podcast_id, episode_id, original_url, status)
               VALUES (?, ?, 'https://example.com/a.mp3', 'completed')""",
            [(pid, f'{i:012x}') for i in range(130)])
        conn.commit()
        _authed(app_client)

        body = _queue(app_client, '?state=completed&limit=1000').get_json()

        assert len(body['items']) == 130 and body['itemsTotal'] == 130

    @pytest.mark.parametrize('query,name', [
        ('?state=bogus', 'state'),
        ('?state=failed&offset=abc', 'offset'),
        ('?state=failed&offset=-1', 'offset'),
        ('?state=failed&limit=0', 'limit'),
        ('?state=failed&limit=1001', 'limit'),
        ('?state=failed&limit=x', 'limit'),
    ])
    def test_bad_parameters_are_400_naming_the_parameter(self, app_client, seeded, query, name):
        _authed(app_client)

        resp = _queue(app_client, query)

        assert resp.status_code == 400
        assert name in resp.get_json()['error']


class TestBulkQueuePriority:
    def _post(self, client, body):
        return client.post(BULK, data=json.dumps(body), content_type='application/json')

    def _items(self, *pairs):
        return [{'slug': s, 'episodeId': e} for s, e in pairs]

    def test_sets_an_absolute_priority_for_every_item(self, app_client, seeded):
        db = seeded['db']
        _row(db, seeded['ids'][SLUG], 'a1b2c3d4e5f1')
        _row(db, seeded['ids'][OTHER], 'a1b2c3d4e5f2', priority=3)
        _authed(app_client)

        resp = self._post(app_client, {
            'items': self._items((SLUG, 'a1b2c3d4e5f1'), (OTHER, 'a1b2c3d4e5f2')), 'priority': 40})

        assert resp.status_code == 200
        body = resp.get_json()
        assert body['updated'] == [
            {'slug': SLUG, 'episodeId': 'a1b2c3d4e5f1', 'priority': 40},
            {'slug': OTHER, 'episodeId': 'a1b2c3d4e5f2', 'priority': 40}]
        assert body['notQueued'] == []
        assert _priorities(db, SLUG) == {'a1b2c3d4e5f1': 40}
        assert _priorities(db, OTHER) == {'a1b2c3d4e5f2': 40}

    def test_delta_nudges_each_stored_value(self, app_client, seeded):
        db, pid = seeded['db'], seeded['ids'][SLUG]
        _row(db, pid, 'a1b2c3d4e5f1', priority=5)
        _row(db, pid, 'a1b2c3d4e5f2', priority=-2)
        _authed(app_client)

        body = self._post(app_client, {
            'items': self._items((SLUG, 'a1b2c3d4e5f1'), (SLUG, 'a1b2c3d4e5f2')), 'delta': 10}).get_json()

        assert {u['episodeId']: u['priority'] for u in body['updated']} == {
            'a1b2c3d4e5f1': 15, 'a1b2c3d4e5f2': 8}

    def test_values_clamp_to_the_single_route_bounds(self, app_client, seeded):
        from database.queue import QUEUE_PRIORITY_MAX, QUEUE_PRIORITY_MIN
        db, pid = seeded['db'], seeded['ids'][SLUG]
        _row(db, pid, 'a1b2c3d4e5f1', priority=QUEUE_PRIORITY_MAX - 1)
        _row(db, pid, 'a1b2c3d4e5f2', priority=QUEUE_PRIORITY_MIN + 1)
        _authed(app_client)

        up = self._post(app_client, {'items': self._items((SLUG, 'a1b2c3d4e5f1')), 'delta': 50}).get_json()
        down = self._post(app_client, {'items': self._items((SLUG, 'a1b2c3d4e5f2')), 'delta': -50}).get_json()

        assert up['updated'][0]['priority'] == QUEUE_PRIORITY_MAX
        assert down['updated'][0]['priority'] == QUEUE_PRIORITY_MIN

    def test_out_of_range_value_is_400(self, app_client, seeded):
        _authed(app_client)
        items = self._items((SLUG, 'a1b2c3d4e5f1'))

        assert self._post(app_client, {'items': items, 'priority': 1001}).status_code == 400
        assert self._post(app_client, {'items': items, 'delta': -1001}).status_code == 400

    def test_duplicates_apply_once(self, app_client, seeded):
        db = seeded['db']
        _row(db, seeded['ids'][SLUG], 'a1b2c3d4e5f1', priority=1)
        _authed(app_client)

        body = self._post(app_client, {
            'items': self._items((SLUG, 'a1b2c3d4e5f1'), (SLUG, 'a1b2c3d4e5f1')), 'delta': 5}).get_json()

        assert body['updated'] == [{'slug': SLUG, 'episodeId': 'a1b2c3d4e5f1', 'priority': 6}]
        assert _priorities(db, SLUG) == {'a1b2c3d4e5f1': 6}

    def test_mix_of_queued_and_not_queued(self, app_client, seeded):
        db, pid = seeded['db'], seeded['ids'][SLUG]
        _row(db, pid, 'a1b2c3d4e5f1')
        _row(db, pid, 'a1b2c3d4e5f2', status='completed')
        _authed(app_client)

        body = self._post(app_client, {
            'items': self._items((SLUG, 'a1b2c3d4e5f1'), (SLUG, 'a1b2c3d4e5f2'),
                                 (SLUG, 'a1b2c3d4e5f9'), ('no-such-feed', 'a1b2c3d4e5f1')),
            'priority': 7}).get_json()

        assert body['updated'] == [{'slug': SLUG, 'episodeId': 'a1b2c3d4e5f1', 'priority': 7}]
        assert body['notQueued'] == self._items(
            (SLUG, 'a1b2c3d4e5f2'), (SLUG, 'a1b2c3d4e5f9'), ('no-such-feed', 'a1b2c3d4e5f1'))
        assert _priorities(db, SLUG)['a1b2c3d4e5f2'] == 0

    @pytest.mark.parametrize('body', [
        [],
        {'priority': 1},
        {'items': [], 'priority': 1},
        {'items': 'x', 'priority': 1},
        {'items': [{'slug': SLUG}], 'priority': 1},
        {'items': [{'slug': SLUG, 'episodeId': 5}], 'priority': 1},
        {'items': ['x'], 'priority': 1},
        {'items': [{'slug': SLUG, 'episodeId': 'a1b2c3d4e5f1'}]},
        {'items': [{'slug': SLUG, 'episodeId': 'a1b2c3d4e5f1'}], 'priority': 1, 'delta': 1},
        {'items': [{'slug': SLUG, 'episodeId': 'a1b2c3d4e5f1'}], 'priority': True},
        {'items': [{'slug': SLUG, 'episodeId': 'a1b2c3d4e5f1'}], 'priority': 'high'},
        {'items': [{'slug': '', 'episodeId': 'a1b2c3d4e5f1'}], 'priority': 1},
        {'items': [{'slug': SLUG, 'episodeId': ''}], 'priority': 1},
        {'items': [{'slug': 'bad\ud800slug', 'episodeId': 'a1b2c3d4e5f1'}], 'priority': 1},
        {'items': [{'slug': SLUG, 'episodeId': 'bad\udfffid'}], 'priority': 1},
    ])
    def test_bad_bodies_are_400(self, app_client, seeded, body):
        _authed(app_client)
        assert self._post(app_client, body).status_code == 400

    def test_more_than_500_items_is_400(self, app_client, seeded):
        _authed(app_client)
        items = [{'slug': SLUG, 'episodeId': f'{i:012x}'} for i in range(501)]
        assert self._post(app_client, {'items': items, 'priority': 1}).status_code == 400

    def test_500_items_is_accepted(self, app_client, seeded):
        _authed(app_client)
        items = [{'slug': SLUG, 'episodeId': f'{i:012x}'} for i in range(500)]
        resp = self._post(app_client, {'items': items, 'priority': 1})
        assert resp.status_code == 200
        assert len(resp.get_json()['notQueued']) == 500

    def test_non_json_body_is_400(self, app_client, seeded):
        _authed(app_client)
        resp = app_client.post(BULK, data='nope', content_type='text/plain')
        assert resp.status_code == 400
