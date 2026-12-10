"""The served podcast:guid never reaches the AdSieve pattern server; only the source guid does."""
import hashlib
import json
from urllib.parse import urlsplit

import pytest

import community_client
import community_consent
import community_outbox as outbox
import community_sync_engine as engine
from community_submit_queue import queue_items
from tests.unit.community_submit_support import close_db, make_db, own_row
from tests.unit.test_community_client import FakeResponse
from utils.feed_guid import compute_feed_guid
from utils.source_guid import resolve_source_guid

BASE = 'https://pattern.example.com'
SOURCE = '3b6f0c1e-8a52-4d27-9c41-6e0b7a1d2f53'
SERVED = compute_feed_guid('https://minuspod.example.net/example-podcast')
CID = '11111111-1111-4111-8111-111111111111'
FUTURE = '2099-01-01T00:00:00Z'
PAST = '2000-01-01T00:00:00Z'


def digest(value):
    return hashlib.sha256(value.encode('utf-8')).hexdigest()


SOURCE_PREFIX = digest(SOURCE)[:4]
SERVED_FORMS = (SERVED, digest(SERVED), digest(SERVED)[:4])


class Wire:
    """Answers the pattern server's routes and records every request the client sends."""

    def __init__(self, monkeypatch):
        self.calls = []
        monkeypatch.setattr(community_client, 'safe_get', lambda url, trust, **kw: self._send('GET', url, kw))
        monkeypatch.setattr(community_client, 'safe_post', lambda url, trust, **kw: self._send('POST', url, kw))

    def _send(self, method, url, kw):
        raw = kw.get('data')
        text = raw.decode('utf-8') if raw else None
        assert 'json' not in kw
        self.calls.append({'method': method, 'url': url, 'headers': dict(kw.get('headers') or {}),
                           'params': kw.get('params'), 'raw': text,
                           'json': json.loads(text) if raw else None})
        path = urlsplit(url).path
        if method == 'POST' and path == '/v1/patterns':
            return FakeResponse(201, {'result': 'created', 'community_id': CID})
        if method == 'GET' and path.startswith('/v1/shows/'):
            return FakeResponse(200, {'shows': []})
        if method == 'GET' and path == '/v1/changes':
            return FakeResponse(200, {'changes': [], 'next': 0, 'has_more': False, 'ad_scopes_version': 0})
        return FakeResponse(503, {'detail': 'down'})

    def shows_urls(self):
        return [c['url'] for c in self.calls if '/v1/shows/' in c['url']]

    def posts(self):
        return [c for c in self.calls if c['method'] == 'POST']

    def text(self):
        return json.dumps(self.calls, sort_keys=True)


@pytest.fixture
def db(tmp_path, monkeypatch):
    instance = make_db(tmp_path, monkeypatch, tag='served-guid')
    instance.set_setting(community_consent.SERVER_URL_KEY, BASE, is_default=False)
    yield instance
    close_db()


@pytest.fixture
def wire(monkeypatch):
    return Wire(monkeypatch)


def add_feed(db, slug, source_guid, status):
    db.create_podcast(slug, f'https://example.com/{slug}.xml', 'The Daily Tech Show')
    db.get_connection().execute(
        'UPDATE podcasts SET source_guid = ?, source_guid_status = ? WHERE slug = ?', (source_guid, status, slug))
    db.get_connection().commit()


def source_feed(db, slug):
    """A feed that declares SOURCE upstream while MinusPod serves it at SERVED."""
    guid, status = resolve_source_guid(f'https://example.com/{slug}.xml', declared=SOURCE, served_guid=SERVED)
    assert (guid, status) == (SOURCE, 'declared')
    add_feed(db, slug, guid, status)


def self_feed(db, slug):
    """A feed whose only declared guid is the served one, so it has no source guid."""
    served_url = f'https://minuspod.example.net/{slug}'
    guid, status = resolve_source_guid(served_url, declared=SERVED, served_guid=SERVED)
    assert (guid, status) == (None, 'self')
    add_feed(db, slug, guid, status)


def assert_no_served_guid(wire):
    assert SOURCE_PREFIX != digest(SERVED)[:4]
    text = wire.text()
    for form in SERVED_FORMS:
        assert form not in text


def test_show_lookup_sends_only_the_source_guid_prefix(db, wire):
    source_feed(db, 'example-podcast')
    summary = engine.sync_shows(db, client=community_client)
    assert summary['looked_up'] == 1 and summary['failed'] == 0
    assert wire.shows_urls() == [f'{BASE}/v1/shows/{SOURCE_PREFIX}']
    assert_no_served_guid(wire)


def test_show_tier_submission_sends_the_source_guid(db, wire):
    source_feed(db, 'example-podcast')
    pid = own_row(db, podcast_id='example-podcast', scope='podcast')
    outcomes = queue_items(db, [{'id': pid, 'tier': 'show', 'overrides': None}], hold_until=FUTURE)
    assert outcomes[0]['outcome'] == 'queued'
    db.finish_outbox(outcomes[0]['outboxId'], 'pending', next_attempt_at=PAST)
    outbox.drain(db, client=community_client)
    assert db.list_outbox(ids=[outcomes[0]['outboxId']])[0]['status'] == 'done'
    posts = wire.posts()
    assert [c['url'] for c in posts] == [f'{BASE}/v1/patterns']
    assert posts[0]['json']['tier'] == 'show' and posts[0]['json']['show_guid'] == SOURCE
    assert set(wire.shows_urls()) <= {f'{BASE}/v1/shows/{SOURCE_PREFIX}'}
    assert_no_served_guid(wire)


def test_self_feed_is_never_looked_up(db, wire):
    self_feed(db, 'example-podcast')
    assert engine.sync_shows(db, client=community_client) == {'looked_up': 0, 'failed': 0}
    assert wire.calls == []
    assert_no_served_guid(wire)


def test_self_feed_gets_no_show_tier_submission(db, wire):
    self_feed(db, 'example-podcast')
    pid = own_row(db, podcast_id='example-podcast', scope='podcast')
    outcomes = queue_items(db, [{'id': pid, 'tier': 'show', 'overrides': None}])
    assert outcomes[0]['outcome'] == 'refused'
    assert db.list_outbox() == []
    outbox.drain(db, client=community_client)
    assert wire.posts() == []
    assert not any('show_guid' in (c['json'] or {}) for c in wire.calls)
    assert_no_served_guid(wire)
