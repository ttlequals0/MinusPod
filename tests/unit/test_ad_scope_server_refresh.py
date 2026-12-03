"""Network and ad platform lists refreshed from the pattern server."""
import json
import pathlib

import pytest

import community_sync_engine as engine
from community_client import Result
from database import Database
from tests.unit.test_community_sync_engine import FakeClient, page, pattern, upsert

FIXTURE = pathlib.Path(__file__).parent.parent / 'fixtures' / 'adsieve' / 'get_ad_scopes' / '200_lists.response.json'


@pytest.fixture
def db(tmp_path):
    Database._instance = None  # type: ignore[attr-defined]
    instance = Database(data_dir=str(tmp_path))
    instance.set_setting('community_consent', 'receive', is_default=False)
    yield instance
    Database._instance = None  # type: ignore[attr-defined]


def scope(scope_id, name='Example Network', signatures=('example.example',), added_in=3, retired=False):
    return {'id': scope_id, 'name': name, 'signatures': list(signatures), 'added_in': added_in, 'retired': retired}


def payload(networks=(), platforms=(), version=4):
    return {'ad_scopes_version': version, 'published_at': '2026-11-29T00:00:00Z',
            'ad_platforms': list(platforms), 'networks': list(networks)}


def table(db, kind):
    rows = db.get_connection().execute(f'SELECT * FROM ad_scope_{kind}')  # noqa: S608
    return {r['id']: dict(r) for r in rows}


def test_new_scope_inserted_and_existing_updated_never_deleted(db):
    before = table(db, 'networks')
    builtin = next(iter(before))
    counts = db.apply_server_ad_scopes(payload(networks=[scope('example_network'), scope(builtin, 'Renamed', ['renamed.example'])]))
    after = table(db, 'networks')
    assert counts == {'inserted': 1, 'updated': 1, 'skipped': 0}
    assert set(before) | {'example_network'} == set(after)
    assert after[builtin]['name'] == 'Renamed' and after[builtin]['source'] == 'server'
    assert json.loads(after[builtin]['signatures']) == ['renamed.example']
    assert after['example_network']['source'] == 'server' and after['example_network']['added_in_version'] == '3'
    untouched = next(i for i in before if i != builtin)
    assert after[untouched] == before[untouched]
    assert after['example_network']['position'] > max(r['position'] for r in before.values())


def test_platform_list_is_applied_too(db):
    counts = db.apply_server_ad_scopes(payload(platforms=[scope('megaphone_example', 'Megaphone Example')]))
    assert counts['inserted'] == 1 and 'megaphone_example' in table(db, 'platforms')


def test_ad_scope_cache_sees_the_new_rows(db):
    assert 'example_network' not in dict(db.get_ad_scope_names('networks'))
    db.apply_server_ad_scopes(payload(networks=[scope('example_network')]))
    assert dict(db.get_ad_scope_names('networks'))['example_network'] == 'Example Network'


@pytest.mark.parametrize('entry', [
    scope('Bad-Id'), scope('x' * 41), scope(''), scope('ok_id', name=''), scope('ok_id', name='n' * 81),
    scope('ok_id', name='Ac​me'), scope('ok_id', signatures=['s'] * 21), scope('ok_id', signatures=['   ']),
    scope('ok_id', signatures=['']), scope('ok_id', signatures=['s' * 101]), scope('ok_id', signatures=['a<b‮']),
    scope('ok_id', signatures='not a list'), scope('ok_id', retired='yes'), 'not a dict', None,
])
def test_invalid_entry_skipped(db, entry):
    before = table(db, 'networks')
    counts = db.apply_server_ad_scopes(payload(networks=[entry]))
    assert counts == {'inserted': 0, 'updated': 0, 'skipped': 1} and table(db, 'networks') == before


def test_one_bad_entry_does_not_block_the_good_ones(db):
    counts = db.apply_server_ad_scopes(payload(networks=[scope('Bad'), scope('good_one')]))
    assert counts == {'inserted': 1, 'updated': 0, 'skipped': 1}


def test_retired_scope_still_places_incoming_pattern(db):
    db.apply_server_ad_scopes(payload(networks=[scope('old_network', retired=True)]))
    assert 'old_network' not in dict(db.get_ad_scope_names('networks'))
    incoming = pattern(1, tier='network', network_id='old_network')
    engine.sync_now(db, client=FakeClient(lambda since: page([upsert(incoming)], next_=4)))
    row = db.get_patterns_by_source('community', active_only=False)[0]
    assert row['scope'] == 'network' and row['network_id'] == 'old_network'


def test_fixture_lists_apply(db):
    body = json.loads(FIXTURE.read_text())['body']
    counts = db.apply_server_ad_scopes(body)
    assert counts == {'inserted': 3, 'updated': 0, 'skipped': 0}
    assert table(db, 'networks')['old_network']['retired'] == 1


class ScopeClient(FakeClient):
    def __init__(self, answer, scopes):
        super().__init__(answer)
        self.scopes = scopes

    def get_ad_scopes(self, base_url):
        self.calls.append('scopes')
        return self.scopes


def test_sync_refreshes_scopes_before_applying_the_page_that_needs_them(db):
    incoming = pattern(1, tier='network', network_id='example_network')
    client = ScopeClient(lambda since: page([upsert(incoming)], next_=4, scopes=4),
                         Result('ok', 200, payload(networks=[scope('example_network')])))
    summary = engine.sync_now(db, client=client)
    assert client.calls == [0, 'scopes']
    assert summary['inserted'] == 1 and summary['skipped'] == 0
    assert db.get_setting('community_ad_scopes_version') == '4'
    assert db.get_setting('community_sync_full_pending') is None  # a full run already places everything


def test_unchanged_version_makes_no_scope_request(db):
    db.set_setting('community_ad_scopes_version', '4', is_default=False)
    client = ScopeClient(lambda since: page([], next_=4, scopes=4), Result('ok', 200, payload()))
    engine.sync_now(db, client=client)
    assert 'scopes' not in client.calls


def test_version_move_in_a_delta_requests_a_full_sync(db):
    engine.sync_now(db, client=ScopeClient(lambda since: page([], next_=4, scopes=4),
                                           Result('ok', 200, payload(version=4))))
    client = ScopeClient(lambda since: page([], next_=9, scopes=5), Result('ok', 200, payload(version=5)))
    engine.sync_now(db, client=client)
    assert client.calls == [4, 'scopes'] and db.get_setting('community_sync_full_pending') == '1'
    assert db.get_setting('community_ad_scopes_version') == '5'


def test_scope_failure_does_not_fail_the_sync_and_is_asked_once(db):
    client = ScopeClient(lambda since: page([], next_=4, has_more=since == 0, scopes=4)
                         if since == 0 else page([], next_=8, scopes=4),
                         Result('unavailable', 503, None, None, 'down'))
    summary = engine.sync_now(db, client=client)
    assert 'error' not in summary and client.calls.count('scopes') == 1
    assert db.get_setting('community_ad_scopes_version') is None
    assert db.get_setting('community_sync_retry_at')


def test_cached_scopes_do_not_advance_past_the_version_received(db):
    client = ScopeClient(lambda since: page([], next_=4, scopes=5), Result('ok', 200, payload(version=4)))
    engine.sync_now(db, client=client)
    assert db.get_setting('community_ad_scopes_version') == '4'
    assert db.get_setting('community_sync_retry_at')
    client.scopes = Result('ok', 200, payload(version=5))
    engine.sync_now(db, client=client)
    assert client.calls.count('scopes') == 2
    assert db.get_setting('community_ad_scopes_version') == '5'
    assert db.get_setting('community_sync_retry_at') is None


def test_hostile_scope_never_reaches_the_tables(db):
    client = ScopeClient(lambda since: page([], next_=4, scopes=4),
                         Result('ok', 200, payload(networks=[scope('good_one'), scope('evil', name='<script>')])))
    engine.sync_now(db, client=client)
    assert 'good_one' in table(db, 'networks') and 'evil' not in table(db, 'networks')


def test_lagging_scopes_endpoint_is_asked_once_per_run_and_never_forces_a_full_download(db):
    engine.sync_now(db, client=ScopeClient(lambda since: page([], next_=4, scopes=4), Result('ok', 200, payload())))
    pages = {4: page([], next_=6, has_more=True, scopes=5), 6: page([], next_=8, scopes=5)}
    client = ScopeClient(lambda since: pages.get(since, page([], next_=since, scopes=5)), Result('ok', 200, payload(version=4)))
    engine.sync_now(db, client=client)
    assert client.calls == [4, 'scopes', 6]
    for _ in range(2):  # the scheduled retries
        client.calls.clear()
        engine.sync_now(db, client=client)
        assert client.calls.count('scopes') == 1 and 0 not in client.calls
    assert db.get_setting('community_sync_full_pending') is None
    assert db.get_setting('community_ad_scopes_version') == '4' and db.get_setting('community_sync_retry_at')
    client.scopes = Result('ok', 200, payload(version=5))
    engine.sync_now(db, client=client)
    assert db.get_setting('community_ad_scopes_version') == '5' and db.get_setting('community_sync_retry_at') is None
