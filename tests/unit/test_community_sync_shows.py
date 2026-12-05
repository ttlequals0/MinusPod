"""Show-tier AdSieve patterns: lookups by hash prefix, own-show filtering and per-show reconcile."""
import hashlib
import json
import pathlib
import uuid

import pytest

import community_client
import community_sync_engine as engine
from community_client import Result
from database import Database
from tests.unit.test_community_client import FakeResponse, Transport

GUID = '00000000-0000-4000-8000-0000000000aa'
OTHER_GUID = '00000000-0000-4000-8000-0000000000bb'
FIXTURE = pathlib.Path(__file__).parent.parent / 'fixtures' / 'adsieve' / 'get_shows' / '200_bucket.response.json'


def digest(guid):
    return hashlib.sha256(guid.encode('utf-8')).hexdigest()


@pytest.fixture
def db(tmp_path):
    Database._instance = None  # type: ignore[attr-defined]
    instance = Database(data_dir=str(tmp_path))
    instance.set_setting('community_consent', 'receive', is_default=False)
    yield instance
    Database._instance = None  # type: ignore[attr-defined]


def feed(db, slug, guid):
    db.create_podcast(slug, f'https://example.com/{slug}.xml', slug)
    db.get_connection().execute('UPDATE podcasts SET source_guid = ? WHERE slug = ?', (guid, slug))
    db.get_connection().commit()


def show_pattern(n, **over):
    base = {
        'community_id': str(uuid.UUID(int=n)),
        'text_template': f'Welcome back to The Daily Tech Show number {n}. Today we cover the week in technology.',
        'intro_variants': [], 'outro_variants': [], 'avg_duration': 20.0, 'category': 'intro', 'sponsor': None,
        'sponsor_aliases': [], 'sponsor_tags': [], 'source_language': 'en', 'tier': 'show', 'network_id': None,
        'ad_platform_id': None, 'variant_of': None, 'created_at': '2026-10-02T14:20:11Z',
        'last_confirmed_at': '2026-11-20T08:00:00Z', 'upvotes': 1,
    }
    base.update(over)
    return base


class ShowsClient:
    """Answers get_shows from {prefix: Result or {guid: [patterns]}}."""

    def __init__(self, buckets):
        self.buckets = buckets
        self.calls = []

    def get_shows(self, base_url, prefix):
        self.calls.append(prefix)
        answer = self.buckets.get(prefix)
        if isinstance(answer, Result):
            return answer
        shows = [{'show_hash': digest(g), 'patterns': ps} for g, ps in (answer or {}).items()]
        return Result('ok', 200, {'prefix': prefix, 'shows': shows})


def rows(db):
    return {r['community_id']: r for r in db.get_patterns_by_source('community', active_only=False)}


def test_bucket_keeps_own_show_only(db):
    feed(db, 'example-podcast', GUID)
    prefix = digest(GUID)[:4]
    # A neighbour sharing the bucket prefix must not be imported.
    neighbour = {'show_hash': prefix + 'f' * 60, 'patterns': [show_pattern(2)]}
    client = ShowsClient({prefix: {GUID: [show_pattern(1)]}})
    original = client.get_shows

    def with_neighbour(base, p):
        result = original(base, p)
        result.body['shows'].append(neighbour)
        return result

    client.get_shows = with_neighbour
    summary = engine.sync_shows(db, client=client)
    assert summary['looked_up'] == 1 and summary['inserted'] == 1
    found = rows(db)
    assert set(found) == {str(uuid.UUID(int=1))}
    assert found[str(uuid.UUID(int=1))]['scope'] == 'podcast' and found[str(uuid.UUID(int=1))]['podcast_id'] == 'example-podcast'
    assert json.loads(db.get_setting('community_show_hashes')) == [digest(GUID)]


def test_show_reconcile_deletes_absent_unprotected_only(db):
    feed(db, 'example-podcast', GUID)
    prefix = digest(GUID)[:4]
    engine.sync_shows(db, client=ShowsClient({prefix: {GUID: [show_pattern(1), show_pattern(2), show_pattern(3)]}}))
    db.set_pattern_protected(rows(db)[str(uuid.UUID(int=3))]['id'], True)
    summary = engine.sync_shows(db, client=ShowsClient({prefix: {GUID: [show_pattern(1)]}}))
    found = rows(db)
    assert set(found) == {str(uuid.UUID(int=1)), str(uuid.UUID(int=3))} and summary['deleted'] == 1
    assert found[str(uuid.UUID(int=3))]['community_removal_reason'] == 'other'


def test_a_show_missing_from_the_bucket_clears_its_unprotected_rows(db):
    feed(db, 'example-podcast', GUID)
    prefix = digest(GUID)[:4]
    engine.sync_shows(db, client=ShowsClient({prefix: {GUID: [show_pattern(1)]}}))
    engine.sync_shows(db, client=ShowsClient({prefix: {}}))
    assert rows(db) == {}


def test_failed_bucket_changes_nothing(db):
    feed(db, 'example-podcast', GUID)
    prefix = digest(GUID)[:4]
    engine.sync_shows(db, client=ShowsClient({prefix: {GUID: [show_pattern(1)]}}))
    before = rows(db)
    stored = db.get_setting('community_show_hashes')
    summary = engine.sync_shows(db, client=ShowsClient({prefix: Result('unavailable', 503, None, None, 'down')}))
    assert summary['failed'] == 1 and rows(db) == before and db.get_setting('community_show_hashes') == stored


def test_raising_client_never_raises(db):
    feed(db, 'example-podcast', GUID)

    class Boom:
        def get_shows(self, base_url, prefix):
            raise RuntimeError('boom')

    assert engine.sync_shows(db, client=Boom())['failed'] == 1


def test_partial_show_failure_is_retried(db):
    feed(db, 'example-podcast', GUID)
    feed(db, 'example-podcast-two', OTHER_GUID)
    client = ShowsClient({
        digest(GUID)[:4]: {GUID: [show_pattern(1)]},
        digest(OTHER_GUID)[:4]: Result('unavailable', 503, None, None, 'down'),
    })
    summary = engine.sync_shows(db, client=client)
    assert summary['looked_up'] == 1 and summary['failed'] == 1
    assert db.get_setting('community_sync_retry_at') is not None


def test_rate_limit_stops_show_requests_until_the_server_retry_time(db):
    feed(db, 'example-podcast', GUID)
    feed(db, 'example-podcast-two', OTHER_GUID)
    retry_at = '2999-01-01T00:00:00Z'
    client = ShowsClient({digest(g)[:4]: Result('rate_limited', 429, None, retry_at)
                          for g in (GUID, OTHER_GUID)})
    assert engine.sync_shows(db, client=client)['failed'] == 1
    assert len(client.calls) == 1
    assert db.get_setting('community_sync_retry_at') == retry_at


def test_feed_without_source_guid_sends_nothing(db):
    db.create_podcast('example-podcast', 'https://example.com/a.xml', 'example-podcast')
    client = ShowsClient({})
    assert engine.sync_shows(db, client=client)['looked_up'] == 0 and client.calls == []


def test_no_consent_sends_nothing(db):
    feed(db, 'example-podcast', GUID)
    db.clear_setting('community_consent')
    client = ShowsClient({})
    assert engine.sync_shows(db, client=client) == {'skipped': 'no_consent'} and client.calls == []


def test_only_the_named_guids_are_looked_up(db):
    feed(db, 'example-podcast', GUID)
    feed(db, 'example-podcast-two', OTHER_GUID)
    client = ShowsClient({})
    engine.sync_shows(db, client=client, guids=[OTHER_GUID])
    assert client.calls == [digest(OTHER_GUID)[:4]]


def test_request_path_carries_prefix_only(db, monkeypatch):
    feed(db, 'example-podcast', GUID)
    transport = Transport(monkeypatch, FakeResponse(200, {'prefix': digest(GUID)[:4], 'shows': []}))
    engine.sync_shows(db, client=community_client)
    url = transport.calls[0]['url']
    assert url.endswith(f'/v1/shows/{digest(GUID)[:4]}')
    assert GUID not in url and digest(GUID) not in url and 'example-podcast' not in url
    assert transport.calls[0].get('headers', {}).get('X-Instance-ID') is None


def test_own_show_row_with_the_same_community_id_is_never_touched(db):
    feed(db, 'example-podcast', GUID)
    own_id = db.create_ad_pattern(scope='podcast', podcast_id='example-podcast', source='local',
                                  text_template='my own show opener text for the daily tech show today',
                                  community_id=str(uuid.UUID(int=1)))
    before = db.get_ad_pattern_by_id(own_id)
    summary = engine.sync_shows(db, client=ShowsClient({digest(GUID)[:4]: {GUID: [show_pattern(1)]}}))
    assert db.get_ad_pattern_by_id(own_id) == before and summary['own'] == 1


def test_get_shows_fixture_applies(db):
    feed(db, 'example-podcast', GUID)
    body = json.loads(FIXTURE.read_text())['body']
    client = ShowsClient({body['prefix']: Result('ok', 200, body)})
    summary = engine.sync_shows(db, client=client)
    assert summary['inserted'] == 1
    row = next(iter(rows(db).values()))
    assert row['scope'] == 'podcast' and row['podcast_id'] == 'example-podcast' and row['sponsor_id'] is None


def test_sync_now_runs_the_show_lookup(db):
    feed(db, 'example-podcast', GUID)
    prefix = digest(GUID)[:4]

    class Both(ShowsClient):
        def get_ad_scopes(self, base_url):
            return Result('unavailable', 503, None, None, 'down')

        def get_changes(self, base_url, since):
            return Result('ok', 200, {'changes': [], 'next': 3, 'has_more': False, 'vocabulary_version': 1,
                                      'ad_scopes_version': 1})

    client = Both({prefix: {GUID: [show_pattern(1)]}})
    summary = engine.sync_now(db, client=client)
    assert summary['shows']['looked_up'] == 1 and summary['inserted'] == 1 and client.calls == [prefix]
