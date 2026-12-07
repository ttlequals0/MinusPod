"""The cached AdSieve sponsor list and network stats: sync fetch, validation, views and the migration."""
import copy
import json
from datetime import timedelta

import pytest

import community_contract
import community_network as network
import community_sync_engine as engine
from community_client import Result
from database import Database
from tests.unit.adsieve_fixtures import NEXT_DIR, load_next_body
from utils.community_tags import PINNED_CONTRACT_VERSION
from utils.time import utc_now

SPONSORS = load_next_body('get_sponsors', '200_list.response.json')
STATS = load_next_body('get_stats', '200_totals.response.json')


def _version(text):
    return tuple(int(p) for p in text.split('.'))


@pytest.fixture
def db(tmp_path):
    Database._instance = None  # type: ignore[attr-defined]
    instance = Database(data_dir=str(tmp_path))
    instance.set_setting('community_consent', 'receive', is_default=False)
    community_contract.store_contract(instance, '0.17.0')
    yield instance
    Database._instance = None  # type: ignore[attr-defined]


class Client:
    def __init__(self, sponsors=None, stats=None):
        self.sponsors = sponsors if sponsors is not None else Result('ok', 200, SPONSORS)
        self.stats = stats if stats is not None else Result('ok', 200, STATS)
        self.calls = []

    def get_sponsors(self, base_url):
        self.calls.append('sponsors')
        return self.sponsors

    def get_stats(self, base_url):
        self.calls.append('stats')
        return self.stats


def age(db, hours=2):
    """Make every stored fetch older than the refresh window."""
    cache = db.get_json_setting(network.CACHE_KEY, {})
    old = (utc_now() - timedelta(hours=hours)).strftime('%Y-%m-%dT%H:%M:%SZ')
    for entry in cache.values():
        entry['at'] = old
    db.set_setting(network.CACHE_KEY, json.dumps(cache), is_default=False)


def names(db):
    return [r['name'] for r in db.get_community_sponsors()]


def test_the_vendored_next_fixtures_are_listed_and_match_the_required_contract():
    source = json.loads((NEXT_DIR / 'source.json').read_text())
    on_disk = {str(p.relative_to(NEXT_DIR)) for p in NEXT_DIR.rglob('*') if p.is_file() and p.name != 'source.json'}
    assert set(source['fixtures']) == on_disk
    assert source['contract_version'] == network.REQUIRED_CONTRACT == STATS['contract_version']


def test_the_next_fixtures_are_moved_into_the_vendored_folder_once_the_pin_reaches_them():
    source = json.loads((NEXT_DIR / 'source.json').read_text())
    assert _version(PINNED_CONTRACT_VERSION) < _version(source['contract_version']), (
        f'The pin reached {source["contract_version"]}: move the files listed in {NEXT_DIR.name}/source.json into '
        'tests/fixtures/adsieve with the rest of that contract copy, delete this folder and update adsieve_fixtures.py.')


def test_sync_stores_the_list_and_the_stats(db):
    client = Client()
    network.refresh(db, client)
    assert client.calls == ['sponsors', 'stats']
    assert names(db) == ['Acme', 'BetterHelp', 'Example Co']
    assert db.get_community_sponsors()[1] == {
        'name': 'BetterHelp', 'aliases': ['Better Help'], 'patterns': 1, 'seed': True, 'keys': ['betterhelp']}
    view = network.stats_view(db)
    assert view['status'] == 'ok' and view['fetchedAt']
    assert view['stats']['patterns'] == 5 and view['stats']['latestChange']['seq'] == 7


def test_a_later_sync_replaces_the_rows(db):
    network.refresh(db, Client())
    newer = {'sponsors': [{'name': 'Zed Co', 'aliases': [], 'patterns': 3, 'seed': False}]}
    age(db)
    network.refresh(db, Client(sponsors=Result('ok', 200, newer)))
    assert names(db) == ['Zed Co']


def test_an_empty_list_clears_the_rows_and_counts_as_fetched(db):
    network.refresh(db, Client())
    age(db)
    network.refresh(db, Client(sponsors=Result('ok', 200, {'sponsors': []})))
    assert names(db) == [] and network.cached_sponsors(db)[0] == 'ok' and network.cached_sponsors(db)[1]


OVER_CAP = {'sponsors': [{'name': f'S{i}', 'aliases': [], 'patterns': 1, 'seed': False} for i in range(2001)]}
NOT_A_DICT = {'sponsors': ['Acme']}
ALL_BAD = {'sponsors': [{'name': '', 'aliases': [], 'patterns': 1, 'seed': False}]}


@pytest.mark.parametrize('result', [
    Result('error', None, None, None, 'request failed: Timeout'),
    Result('unavailable', 503, None, None, 'down'),
    Result('error', 200, None, None, 'malformed response'),
    Result('ok', 200, {'sponsors': 'x'}),
    Result('ok', 200, OVER_CAP),
    Result('ok', 200, NOT_A_DICT),
    Result('ok', 200, ALL_BAD),
    Result('not_found', 404, None, None, 'HTTP 404'),
])
def test_a_failed_malformed_or_oversized_answer_keeps_the_old_rows(db, result):
    network.refresh(db, Client())
    age(db)
    before = (db.get_community_sponsors(), db.get_json_setting(network.CACHE_KEY)['sponsors'])
    network.refresh(db, Client(sponsors=result))
    assert (db.get_community_sponsors(), db.get_json_setting(network.CACHE_KEY)['sponsors']) == before


def test_a_bad_stats_answer_keeps_the_old_stats(db):
    network.refresh(db, Client())
    age(db)
    before = network.stats_view(db)
    broken = copy.deepcopy(STATS)
    broken['patterns'] = 'many'
    network.refresh(db, Client(stats=Result('ok', 200, broken)))
    assert network.stats_view(db) == before
    network.refresh(db, Client(stats=Result('not_found', 404, None, None, 'HTTP 404')))
    assert network.stats_view(db) == before


def test_one_bad_entry_is_dropped_and_the_rest_stored(db):
    mixed = {'sponsors': [
        {'name': 'Good', 'aliases': ['G', 'G', 'x' * 61, 7, 'bad\x00', ' pad', 'Bad;Alias<'], 'patterns': 2, 'seed': False},
        {'name': 'y' * 61, 'aliases': [], 'patterns': 1, 'seed': False},
        {'name': 'Zero', 'aliases': [], 'patterns': 0, 'seed': False},
        {'name': 'Tabbed\tName', 'aliases': [], 'patterns': 1, 'seed': False},
        {'name': ' Padded', 'aliases': [], 'patterns': 1, 'seed': False},
    ]}
    network.refresh(db, Client(sponsors=Result('ok', 200, mixed)))
    assert db.get_community_sponsors() == [
        {'name': 'Good', 'aliases': ['G'], 'patterns': 2, 'seed': False, 'keys': ['good', 'g']}]


def test_aliases_are_capped_at_twenty(db):
    many = {'sponsors': [{'name': 'Wide', 'aliases': [f'a{i}' for i in range(30)], 'patterns': 1, 'seed': False}]}
    network.refresh(db, Client(sponsors=Result('ok', 200, many)))
    assert len(db.get_community_sponsors()[0]['aliases']) == 20


@pytest.mark.parametrize('consent', ['neither', None])
def test_no_request_without_receiving_consent(db, consent):
    if consent is None:
        db.clear_setting('community_consent')
    else:
        db.set_setting('community_consent', consent, is_default=False)
    client = Client()
    network.refresh(db, client)
    assert client.calls == [] and names(db) == []


@pytest.mark.parametrize('stored', ['0.16.0', '1.0.0', None])
def test_no_request_to_a_server_without_the_routes(db, stored):
    db.clear_setting(community_contract.CONTRACT_KEY)
    if stored:
        community_contract.store_contract(db, stored)
    client = Client()
    network.refresh(db, client)
    assert client.calls == []


def test_a_sync_run_fetches_after_the_catalog_and_skips_after_a_failed_one(db):
    class Full(Client):
        def get_changes(self, base_url, since):
            return Result('ok', 200, {'changes': [], 'next': 1, 'has_more': False, 'ad_scopes_version': 1})

        def get_ad_scopes(self, base_url):
            return Result('unavailable', 503, None, None, 'down')

        def get_health(self, base_url):
            return Result('ok', 200, {'contract_version': '0.17.0', 'version': '1'})

    client = Full()
    engine.sync_now(db, client=client)
    assert client.calls == ['sponsors', 'stats']

    class Down(Full):
        def get_changes(self, base_url, since):
            return Result('unavailable', 503, None, None, 'down')

    age(db)
    failing = Down()
    engine.sync_now(db, client=failing)
    assert failing.calls == []


class SyncClient(Client):
    def get_changes(self, base_url, since):
        return Result('ok', 200, {'changes': [], 'next': 1, 'has_more': False, 'ad_scopes_version': 0})

    def get_health(self, base_url):
        return Result('ok', 200, {'contract_version': '0.17.0', 'version': '1'})


def test_a_refresh_that_raises_leaves_the_sync_successful(db, monkeypatch):
    def boom(db_, client):
        raise RuntimeError('database is locked')

    monkeypatch.setattr(network, 'refresh', boom)
    result = engine.sync_now(db, client=SyncClient())
    assert 'error' not in result and result['mode'] == 'full'
    assert db.get_setting('community_sync_full_pending') is None
    assert db.get_setting('community_sync_last_error') is None
    assert db.get_setting('community_sync_retry_at') is None
    assert db.get_setting('community_sync_last_success_at')


def test_the_refresh_runs_after_the_sync_guard_is_released(db, monkeypatch):
    seen = []
    monkeypatch.setattr(network, 'refresh', lambda db_, client: seen.append(getattr(db_._local, 'community_guard', None)))
    engine.sync_now(db, client=SyncClient())
    assert seen == [None]


def test_a_cancelled_sync_does_not_refresh(db, monkeypatch):
    seen = []
    monkeypatch.setattr(network, 'refresh', lambda db_, client: seen.append(1))

    class Cancelling(SyncClient):
        def get_changes(self, base_url, since):
            db.set_setting('community_consent', 'neither', is_default=False)
            return super().get_changes(base_url, since)

    result = engine.sync_now(db, client=Cancelling())
    assert result == {'skipped': 'settings_changed'} and seen == []


def test_a_failure_in_the_network_fetch_never_fails_the_sync(db):
    class Broken:
        def get_sponsors(self, base_url):
            raise RuntimeError('boom')

        def get_stats(self, base_url):
            raise RuntimeError('boom')

    network.refresh(db, Broken())


def local_sponsor(db, name, aliases=()):
    return db.create_known_sponsor(name, list(aliases))


def test_local_sponsor_id_matches_by_name_or_alias_and_takes_the_lowest_id(db):
    network.refresh(db, Client())
    first = local_sponsor(db, 'acme')
    second = local_sponsor(db, 'Some Brand', ['Better Help'])
    third = local_sponsor(db, 'Another', ['Acme Corp'])
    by_name = {s['name']: s for s in network.sponsors_view(db)['sponsors']}
    assert by_name['Acme']['localSponsorId'] == min(first, third) == first
    seeded = db.get_known_sponsor_by_name('BetterHelp')['id']
    assert by_name['BetterHelp']['localSponsorId'] == min(seeded, second) == seeded
    assert by_name['Example Co']['localSponsorId'] is None


def test_the_view_has_the_documented_shape(db):
    network.refresh(db, Client())
    view = network.sponsors_view(db)
    assert set(view) == {'status', 'fetchedAt', 'sponsors'} and view['status'] == 'ok'
    assert view['sponsors'][0] == {'name': 'Acme', 'aliases': ['Acme Corp'], 'patterns': 2, 'seed': False,
                                   'localSponsorId': None}
    stats = network.stats_view(db)
    assert stats['status'] == 'ok' and stats['stats']['byTier']['all'] == 4
    assert stats['stats']['latestChange'] == {'seq': 7, 'at': '2026-11-30T00:00:00Z'}
    assert stats['stats']['contractVersion'] == '0.17.0' and len(stats['stats']['addedPerDay']) == 7


def test_a_stored_copy_without_active_users_serves_null_but_any_other_missing_key_raises(db):
    network.refresh(db, Client())
    cache = db.get_json_setting(network.CACHE_KEY)
    cache['stats']['body'].pop('active_users', None)
    db.set_setting(network.CACHE_KEY, json.dumps(cache), is_default=False)
    assert network.stats_view(db)['stats']['activeUsers'] is None
    del cache['stats']['body']['patterns']
    db.set_setting(network.CACHE_KEY, json.dumps(cache), is_default=False)
    with pytest.raises(KeyError):
        network.stats_view(db)


def test_availability_states(db):
    assert network.sponsors_view(db)['status'] == 'not_fetched'
    assert network.stats_view(db) == {'status': 'not_fetched', 'fetchedAt': None, 'stats': None}
    network.refresh(db, Client())
    db.set_setting('community_consent', 'neither', is_default=False)
    assert network.sponsors_view(db) == {'status': 'sync_off', 'fetchedAt': None, 'sponsors': []}
    assert network.stats_view(db)['status'] == 'sync_off'
    db.set_setting('community_consent', 'receive', is_default=False)
    community_contract.store_contract(db, '0.16.0')
    assert network.sponsors_view(db) == {'status': 'server_too_old', 'fetchedAt': None, 'sponsors': []}
    assert network.stats_view(db)['status'] == 'server_too_old'
    db.clear_setting(community_contract.CONTRACT_KEY)
    assert network.sponsors_view(db)['status'] == 'not_fetched'


def test_a_list_from_another_server_is_not_served(db):
    network.refresh(db, Client())
    db.set_setting('community_server_url', 'https://other.example.com', is_default=False)
    community_contract.store_contract(db, '0.17.0')
    assert network.sponsors_view(db)['status'] == 'not_fetched' and network.stats_view(db)['stats'] is None
    assert network.spellings_by_key(db) == {}


def test_spellings_by_key_maps_names_and_aliases_to_the_display_name(db):
    network.refresh(db, Client())
    assert network.spellings_by_key(db) == {
        'acme': 'Acme', 'acme corp': 'Acme', 'betterhelp': 'BetterHelp', 'example co': 'Example Co'}


def test_the_cache_never_touches_known_sponsors_or_patterns(db):
    local_sponsor(db, 'Local Only')
    before = (db.get_known_sponsors(active_only=False), db.get_connection().execute(
        'SELECT COUNT(*) FROM ad_patterns').fetchone()[0])
    network.refresh(db, Client())
    age(db)
    network.refresh(db, Client(sponsors=Result('ok', 200, {'sponsors': []})))
    after = (db.get_known_sponsors(active_only=False), db.get_connection().execute(
        'SELECT COUNT(*) FROM ad_patterns').fetchone()[0])
    assert before == after


def test_a_server_change_during_the_fetch_stores_nothing(db):
    class Switching(Client):
        def get_sponsors(self, base_url):
            db.set_setting('community_server_url', 'https://other.example.com', is_default=False)
            return super().get_sponsors(base_url)

    network.refresh(db, Switching())
    assert names(db) == [] and network.cached_sponsors(db)[1] is None


def test_fixture_bodies_pass_the_validators():
    assert len(network.validate_sponsors(SPONSORS)) == 3
    assert network.validate_stats(STATS)['by_category']['self_promo'] == 1


@pytest.mark.parametrize('name', ['Bad;Name<', ' Padded', 'Trailing ', '', 'y' * 61, 'a b c d e f g h i j k l m n o p'])
def test_a_name_the_sync_rules_refuse_drops_the_entry(name):
    assert network.sponsor_row({'name': name, 'aliases': [], 'patterns': 1, 'seed': False}) is None


def test_an_alias_the_sync_rules_refuse_is_dropped_from_the_entry():
    row = network.sponsor_row({'name': 'Acme', 'aliases': ['Acme Corp', 'Bad<Alias', ' Padded'], 'patterns': 1,
                               'seed': False})
    assert row['aliases'] == ['Acme Corp'] and row['keys'] == ['acme', 'acme corp']


@pytest.mark.parametrize('field, value', [('patterns', 0), ('patterns', True), ('seed', 1), ('aliases', 'x')])
def test_a_sponsor_entry_with_a_bad_field_is_dropped(field, value):
    entry = {'name': 'Acme', 'aliases': [], 'patterns': 1, 'seed': False, field: value}
    assert network.sponsor_row(entry) is None


@pytest.mark.parametrize('field, value', [
    ('patterns', -1), ('shows', 'x'), ('by_tier', {'all': 'x'}), ('by_category', []), ('added_per_day', 'x'),
    ('latest_change', {'seq': 'x', 'at': None}), ('latest_change', {'seq': 1, 'at': 5}), ('version', ''),
    ('contract_version', None), ('contributors', None),
])
def test_each_stats_rule_rejects_on_its_own(field, value):
    broken = {**STATS, field: value}
    assert network.validate_stats(broken) is None


_ABSENT = object()


@pytest.mark.parametrize('value, expected', [
    (42, 42), (0, 0), (_ABSENT, None), (-1, None), ('x', None), (1.5, None), (True, None), (None, None),
])
def test_active_users_is_kept_when_valid_and_otherwise_null_without_rejecting_the_answer(value, expected):
    body = STATS if value is _ABSENT else {**STATS, 'active_users': value}
    checked = network.validate_stats(body)
    assert checked is not None and checked['active_users'] == expected
    assert checked['contributors'] == STATS['contributors']


def test_a_section_fetched_within_the_window_is_not_fetched_again(db):
    network.refresh(db, Client())
    again = Client()
    network.refresh(db, again)
    assert again.calls == []
    age(db, hours=0.5)
    network.refresh(db, again)
    assert again.calls == []


def test_a_section_older_than_the_window_is_fetched_again(db):
    network.refresh(db, Client())
    age(db)
    again = Client()
    network.refresh(db, again)
    assert again.calls == ['sponsors', 'stats']


def test_a_server_change_or_a_missing_cache_bypasses_the_window(db):
    network.refresh(db, Client())
    db.set_setting('community_server_url', 'https://other.example.com', is_default=False)
    community_contract.store_contract(db, '0.17.0')
    other = Client()
    network.refresh(db, other)
    assert other.calls == ['sponsors', 'stats']
    db.clear_setting(network.CACHE_KEY)
    missing = Client()
    network.refresh(db, missing)
    assert missing.calls == ['sponsors', 'stats']


def test_a_failed_fetch_is_not_stamped_so_the_next_sync_retries(db):
    network.refresh(db, Client(sponsors=Result('unavailable', 503, None, None, 'down')))
    retry = Client()
    network.refresh(db, retry)
    assert retry.calls == ['sponsors'] and names(db)


def day(date, patterns=1):
    return {'date': date, 'patterns': patterns}


def test_the_series_is_sorted_oldest_first_and_cut_to_the_newest_seven():
    days = [day(f'2026-11-{d:02d}', d) for d in (20, 3, 15, 9, 1, 28, 12, 25, 6)]
    series = network._series(days)
    assert len(series) == 7 and series == sorted(series, key=lambda d: d['date'])
    assert series[-1]['date'] == '2026-11-28' and series[0]['date'] == '2026-11-06'


def test_a_duplicate_date_keeps_the_last_entry():
    assert network._series([day('2026-11-02', 1), day('2026-11-01', 5), day('2026-11-02', 9)]) == [
        day('2026-11-01', 5), day('2026-11-02', 9)]


@pytest.mark.parametrize('bad', [day('2026-13-01'), day('2026-11-31'), day('20261101'), day(''), day('2026-11-01', -1),
                                 day('2026-11-01', True), 'x', {'patterns': 1}])
def test_an_invalid_day_is_dropped(bad):
    assert network._series([bad, day('2026-11-02')]) == [day('2026-11-02')]
