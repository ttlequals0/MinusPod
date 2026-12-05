"""AdSieve cursor sync: full and delta paths, own-row safety, markers, filters and failure handling."""
import json
import pathlib
import types
import uuid

import pytest

import community_consent
import community_reachability as reach
import community_sync_engine as engine
from community_client import Result
from database import Database
from pattern_service import PatternService
from utils.community_tags import (
    CONSENT_NEITHER, CONSENT_RECEIVE, DISABLED_DOWNVOTED, DISABLED_LANGUAGE_FILTERED, DISABLED_TAKEDOWN,
)
from utils.pattern_edit import edit_hash, edit_state
from utils.time import parse_iso_utc

FIXTURES = pathlib.Path(__file__).parent.parent / 'fixtures' / 'adsieve' / 'get_changes'


@pytest.fixture
def db(tmp_path):
    Database._instance = None  # type: ignore[attr-defined]
    instance = Database(data_dir=str(tmp_path))
    instance.set_setting('community_consent', CONSENT_RECEIVE, is_default=False)
    yield instance
    Database._instance = None  # type: ignore[attr-defined]


class FakeClient:
    """Answers get_changes from a function of `since`; records every call."""

    def __init__(self, answer):
        self.answer = answer
        self.calls = []

    def get_changes(self, base_url, since):
        self.calls.append(since)
        return self.answer(since)

    def get_ad_scopes(self, base_url):
        return Result('unavailable', 503, None, None, 'down')

    def get_shows(self, base_url, prefix):
        self.calls.append(f'shows:{prefix}')
        return Result('ok', 200, {'prefix': prefix, 'shows': []})


def cid(n):
    return str(uuid.UUID(int=n))


def pattern(n, sponsor='Acme', text=None, **over):
    base = {
        'community_id': cid(n),
        'text_template': text or f'This episode is brought to you by {sponsor}. Go to example dot com slash show{n} '
                                 f'and use code SHOW{n} at checkout to save twenty percent on your first order.',
        'intro_variants': [], 'outro_variants': [], 'avg_duration': 30.0, 'category': 'sponsor', 'sponsor': sponsor,
        'sponsor_aliases': [], 'sponsor_tags': ['business'], 'source_language': 'en', 'tier': 'all',
        'network_id': None, 'ad_platform_id': None, 'variant_of': None,
        'created_at': '2026-10-02T14:20:11Z', 'last_confirmed_at': '2026-11-20T08:00:00Z', 'upvotes': 1,
    }
    base.update(over)
    return base


def upsert(p, seq=1):
    return {'seq': seq, 'op': 'upsert', 'community_id': p['community_id'], 'pattern': p}


def remove(n, reason='strikes', seq=1):
    return {'seq': seq, 'op': 'remove', 'community_id': cid(n), 'reason': reason}


def page(changes, next_=1, has_more=False, scopes=1):
    return Result('ok', 200, {'changes': changes, 'next': next_, 'has_more': has_more, 'vocabulary_version': 1,
                              'ad_scopes_version': scopes})


def rows(db):
    return {r['community_id']: r for r in db.get_patterns_by_source('community', active_only=False)}


def sync(db, answer, **kwargs):
    client = FakeClient(answer)
    return engine.sync_now(db, client=client, **kwargs), client


def seed(db, *numbers):
    """A full sync that inserts the numbered patterns and moves the cursor to 100."""
    sync(db, lambda since: page([upsert(pattern(n)) for n in numbers], next_=100))


def snapshots(db):
    return db.list_community_snapshots()


def test_full_sync_inserts_pages_and_stores_head_cursor_after_last_page(db):
    pages = {0: page([upsert(pattern(1)), upsert(pattern(2))], next_=5, has_more=True),
             5: page([upsert(pattern(3))], next_=9)}
    summary, client = sync(db, pages.__getitem__)
    assert client.calls == [0, 5]
    assert summary['inserted'] == 3 and summary['mode'] == 'full' and summary['pages'] == 2
    assert set(rows(db)) == {cid(1), cid(2), cid(3)}
    assert db.get_setting('community_sync_cursor') == '9'
    assert db.get_setting('community_sync_full_pending') is None
    assert db.get_setting('community_sync_last_success_at') and db.get_setting('community_server_reachable') == '1'
    assert db.get_setting('community_sync_last_changed') == '3'


def test_delta_upsert_update_and_remove(db):
    seed(db, 1, 2)
    changed = pattern(1, text='This episode is brought to you by Acme. Visit example dot com slash newoffer and use '
                              'code NEWOFFER at checkout today.')

    def answer(since):
        return page([upsert(changed, 101), remove(2, 'withdrawn', 102), upsert(pattern(4), 103)], next_=103)

    summary, client = sync(db, answer)
    assert client.calls == [100] and summary['mode'] == 'delta'
    assert summary['inserted'] == 1 and summary['updated'] == 1 and summary['deleted'] == 1
    assert summary['removed_reasons'] == {'withdrawn': 1}
    found = rows(db)
    assert set(found) == {cid(1), cid(4)} and 'NEWOFFER' in found[cid(1)]['text_template']
    assert db.get_setting('community_sync_cursor') == '103'


def test_unknown_removal_is_a_noop(db):
    seed(db, 1)
    summary, _ = sync(db, lambda since: page([remove(99)], next_=101))
    assert summary['deleted'] == 0 and set(rows(db)) == {cid(1)}


def test_cursor_expired_runs_full_resync_and_reconciles_deletes(db):
    seed(db, 1, 2)

    def answer(since):
        if since == 100:
            return Result('cursor_expired', 410, {'code': 'cursor_expired', 'oldest_seq': 300}, None, 'cursor_expired')
        return page([upsert(pattern(1))], next_=400)

    summary, client = sync(db, answer)
    assert client.calls == [100, 0] and summary['mode'] == 'full'
    assert set(rows(db)) == {cid(1)} and summary['deleted'] == 1
    assert db.get_setting('community_sync_cursor') == '400'


def test_full_reconcile_refuses_to_delete_more_than_half(db):
    seed(db, 1, 2, 3, 4)
    summary, _ = sync(db, lambda since: page([upsert(pattern(1))], next_=200), full=True)
    assert summary['deleted'] == 0 and len(rows(db)) == 4


def test_empty_full_sync_deletes_nothing(db):
    seed(db, 1, 2)
    summary, _ = sync(db, lambda since: page([], next_=200), full=True)
    assert summary['deleted'] == 0 and len(rows(db)) == 2


def test_protected_row_survives_remove_and_gets_removal_reason(db):
    seed(db, 1)
    row_id = rows(db)[cid(1)]['id']
    db.set_pattern_protected(row_id, True)
    sync(db, lambda since: page([remove(1, 'strikes')], next_=101))
    kept = rows(db)[cid(1)]
    assert kept['community_removal_reason'] == 'strikes' and kept['is_active'] == 1


def test_takedown_disables_protected_row(db):
    seed(db, 1)
    db.set_pattern_protected(rows(db)[cid(1)]['id'], True)
    sync(db, lambda since: page([remove(1, 'takedown')], next_=101))
    kept = rows(db)[cid(1)]
    assert kept['is_active'] == 0 and kept['disabled_reason'] == DISABLED_TAKEDOWN
    assert kept['community_removal_reason'] == 'takedown'


def test_removal_is_covered_by_a_snapshot_that_restores_the_row(db):
    seed(db, 1, 2)
    sync(db, lambda since: page([remove(2, 'duplicate')], next_=101))
    assert cid(2) not in rows(db)
    newest = snapshots(db)[0]
    db.restore_community_snapshot(newest['id'])
    assert cid(2) in rows(db)


@pytest.mark.parametrize('source', ['local', 'imported'])
def test_own_row_with_same_community_id_is_never_touched(db, source):
    own_id = db.create_ad_pattern(scope='global', text_template='my own pattern text for acme dot com offers today',
                                  source=source, community_id=cid(7))
    before = db.get_ad_pattern_by_id(own_id)
    summary, _ = sync(db, lambda since: page([upsert(pattern(7)), remove(7)], next_=5))
    assert db.get_ad_pattern_by_id(own_id) == before
    assert summary['own'] == 2 and summary['inserted'] == 0 and summary['deleted'] == 0


def test_returning_variant_of_edited_row_is_skipped(db):
    seed(db, 1)
    db.update_ad_pattern(rows(db)[cid(1)]['id'], community_variant_id=cid(50))
    summary, _ = sync(db, lambda since: page([upsert(pattern(50, sponsor='Acme'))], next_=101))
    assert set(rows(db)) == {cid(1)} and summary['own'] == 1 and summary['inserted'] == 0


def test_marker_written_for_protected_row_without_changing_its_content(db):
    seed(db, 1)
    row = rows(db)[cid(1)]
    db.set_pattern_protected(row['id'], True)
    incoming = pattern(1, text='This episode is brought to you by Acme. A different server text with code OTHER.')
    sync(db, lambda since: page([upsert(incoming)], next_=101))
    kept = rows(db)[cid(1)]
    assert kept['text_template'] == row['text_template']
    assert kept['community_synced_hash'] == edit_hash(incoming)
    assert kept['community_synced_sponsor'] == 'Acme' and kept['community_synced_language'] == 'en'
    assert kept['community_synced_text'] == incoming['text_template']
    assert edit_state(kept) == 'edited'


def test_unchanged_marker_causes_no_write_and_no_snapshot(db):
    seed(db, 1)
    count = len(snapshots(db))
    sync(db, lambda since: page([upsert(pattern(1))], next_=101))
    assert len(snapshots(db)) == count


def test_unprotected_row_reads_unedited_after_sync(db):
    seed(db, 1)
    row = rows(db)[cid(1)]
    assert row['community_synced_hash'] == edit_hash(pattern(1)) and edit_state(row) == 'unedited'


def test_downvoted_row_stays_disabled_across_upsert_and_full_sync(db):
    seed(db, 1)
    row_id = rows(db)[cid(1)]['id']
    db.update_ad_pattern(row_id, community_vote='down', is_active=0, disabled_reason=DISABLED_DOWNVOTED)
    changed = pattern(1, text='This episode is brought to you by Acme. New server text with code AGAIN at checkout.')
    sync(db, lambda since: page([upsert(changed)], next_=101))
    assert rows(db)[cid(1)]['is_active'] == 0
    sync(db, lambda since: page([upsert(changed)], next_=102), full=True)
    kept = rows(db)[cid(1)]
    assert kept['is_active'] == 0 and kept['disabled_reason'] == DISABLED_DOWNVOTED


def test_downvote_wins_over_a_language_reenable(db):
    seed(db, 1)
    row_id = rows(db)[cid(1)]['id']
    db.update_ad_pattern(row_id, community_vote='down', is_active=0, disabled_reason=DISABLED_LANGUAGE_FILTERED)
    sync(db, lambda since: page([upsert(pattern(1))], next_=101))
    assert rows(db)[cid(1)]['is_active'] == 0


def test_category_filter_and_widening_requests_full_sync(db):
    db.set_setting('community_sync_categories', json.dumps(['intro']), is_default=False)
    summary, _ = sync(db, lambda since: page([upsert(pattern(1))], next_=10))
    assert summary['filtered'] == 1 and rows(db) == {}
    assert db.get_setting('community_sync_full_pending') is None
    community_consent.save_categories(db, ['intro', 'sponsor'])
    assert db.get_setting('community_sync_full_pending') == '1'
    summary, client = sync(db, lambda since: page([upsert(pattern(1))], next_=10))
    assert summary['mode'] == 'full' and summary['inserted'] == 1 and db.get_setting('community_sync_full_pending') is None


def test_narrower_categories_recheck_unchanged_patterns(db):
    seed(db, 1)
    community_consent.save_categories(db, ['intro'])
    summary, client = sync(db, lambda since: page([upsert(pattern(1))] if since == 0 else [], next_=100))
    assert client.calls == [0] and summary['filtered'] == 1
    assert rows(db)[cid(1)]['is_active'] == 0


def test_narrower_languages_recheck_unchanged_patterns(db):
    seed(db, 1)
    _feed(db, 'example-podcast', 'es')
    _, client = sync(db, lambda since: page([upsert(pattern(1))] if since == 0 else [], next_=100))
    assert client.calls == [0]
    assert rows(db)[cid(1)]['disabled_reason'] == DISABLED_LANGUAGE_FILTERED


@pytest.mark.parametrize('change', ['consent', 'server'])
def test_settings_change_during_request_stops_sync_without_applying_response(db, change):
    def answer(since):
        if change == 'consent':
            community_consent.apply_consent(db, CONSENT_NEITHER)
        else:
            community_consent.save_server_url(db, 'https://other.example.com')
        return page([upsert(pattern(1))], next_=100, has_more=True)

    summary, client = sync(db, answer)
    assert summary == {'skipped': 'settings_changed'}
    assert client.calls == [0] and rows(db) == {}
    assert db.get_setting('community_sync_full_pending') == '1'
    assert db.get_setting('community_sync_last_success_at') is None


def _feed(db, slug, language):
    db.create_podcast(slug, f'https://example.com/{slug}.xml', slug)
    db.get_connection().execute('UPDATE podcasts SET language_override = ? WHERE slug = ?', (language, slug))
    db.get_connection().commit()


def test_language_filter_skips_and_reenables(db):
    seed(db, 1)
    spanish = pattern(1, source_language='es')
    _feed(db, 'example-podcast', 'en')
    summary, _ = sync(db, lambda since: page([upsert(spanish), upsert(pattern(2, source_language='es'))], next_=101))
    assert rows(db)[cid(1)]['disabled_reason'] == DISABLED_LANGUAGE_FILTERED and rows(db)[cid(1)]['is_active'] == 0
    assert cid(2) not in rows(db) and summary['skipped_reasons'] == {engine.REASON_FILTERED_LANGUAGE: 1}
    assert summary['disabled'] == 1
    _feed(db, 'example-podcast-es', 'es')
    assert engine.accepted_languages(db) == {'en', 'es'}
    sync(db, lambda since: page([upsert(spanish)], next_=102))
    assert db.get_setting('community_sync_full_pending') is None  # the widening already ran as a full sync
    assert rows(db)[cid(1)]['is_active'] == 1 and rows(db)[cid(1)]['disabled_reason'] is None


def test_language_widening_requests_full_sync(db):
    _feed(db, 'example-podcast', 'en')
    sync(db, lambda since: page([], next_=1), full=True)
    assert json.loads(db.get_setting('community_sync_languages')) == ['en']
    _feed(db, 'example-podcast-es', 'es')
    engine._note_languages(db, engine.accepted_languages(db))
    assert db.get_setting('community_sync_full_pending') == '1'


def test_accept_all_when_a_feed_has_no_fixed_language(db):
    _feed(db, 'example-podcast', 'en')
    _feed(db, 'example-podcast-auto', 'auto')
    assert engine.accepted_languages(db) is None


def test_snapshot_taken_once_before_first_write(db):
    pages = {0: page([], next_=3, has_more=True), 3: page([upsert(pattern(1))], next_=6, has_more=True),
             6: page([upsert(pattern(2))], next_=9)}
    db.set_setting('community_sync_cursor', '1', is_default=False)
    sync(db, pages.__getitem__, full=True)
    assert len(snapshots(db)) == 1 and snapshots(db)[0]['cursor'] == '1'


def test_snapshot_keeps_the_old_cursor_when_an_early_delta_page_wrote_nothing(db):
    seed(db, 1)
    pages = {100: page([remove(99)], next_=110, has_more=True), 110: page([upsert(pattern(5))], next_=120)}
    sync(db, pages.__getitem__)
    assert snapshots(db)[0]['cursor'] == '100'


def test_interrupted_full_sync_keeps_old_cursor(db):
    db.set_setting('community_sync_cursor', '7', is_default=False)

    def answer(since):
        if since == 0:
            return page([upsert(pattern(1))], next_=5, has_more=True)
        return Result('unavailable', 503, None, None, 'unavailable')

    summary, _ = sync(db, answer, full=True)
    assert summary['error'] == 'unavailable'
    assert db.get_setting('community_sync_cursor') == '7' and db.get_setting('community_sync_full_pending') == '1'
    assert db.get_setting('community_server_reachable') == '0' and db.get_setting('community_sync_retry_at')
    assert db.get_setting('community_sync_last_success_at') is None


@pytest.mark.parametrize('result', [
    Result('error', None, None, None, 'request failed: ConnectionError'),
    Result('unavailable', 503, None, None, 'unavailable'),
])
def test_unreachable_server_records_state_and_never_raises(db, result):
    db.set_setting('community_sync_cursor', '9', is_default=False)
    summary, _ = sync(db, lambda since: result)
    assert 'error' in summary and db.get_setting('community_sync_cursor') == '9'
    assert db.get_setting('community_server_reachable') == '0' and db.get_setting('community_sync_last_error')
    assert db.get_setting('community_sync_retry_at')


@pytest.mark.parametrize('result', [
    Result('error', 403, None, None, 'HTTP 403'),
    Result('refused', 400, None, None, 'invalid_request'),
    Result('cursor_expired', 410, None, None, 'cursor_expired'),
    Result('rate_limited', 429, None, '2099-01-01T00:00:00Z', 'rate_limited'),
    Result('not_found', 404, None, None, 'not_found'),
    Result('rejected', 422, None, None, 'invalid'),
    Result('error', 200, None, None, 'malformed response'),
])
def test_a_failed_sync_the_server_rejected_leaves_reachability_alone(db, result):
    db.set_setting('community_server_reachable', '0', is_default=False)
    db.set_setting('community_server_checked_at', '2026-12-03T10:00:00Z', is_default=False)
    db.set_setting('community_server_reachable_detail', reach.DATABASE_DOWN, is_default=False)
    summary, _ = sync(db, lambda since: result, full=True)
    assert 'error' in summary and db.get_setting('community_sync_last_error')
    assert db.get_setting('community_server_reachable') == '0'
    assert db.get_setting('community_server_checked_at') == '2026-12-03T10:00:00Z'
    assert db.get_setting('community_server_reachable_detail') == reach.DATABASE_DOWN


def test_a_sync_the_server_completed_records_it_reachable(db):
    db.set_setting('community_server_reachable', '0', is_default=False)
    db.set_setting('community_server_reachable_detail', reach.DATABASE_DOWN, is_default=False)
    summary, _ = sync(db, lambda since: page([], next_=5), full=True)
    assert 'error' not in summary
    assert db.get_setting('community_server_reachable') == '1'
    assert db.get_setting('community_server_reachable_detail') is None


def test_a_local_crash_says_nothing_about_the_server(db):
    def boom(since):
        raise RuntimeError('socket exploded')

    db.set_setting('community_server_reachable', '1', is_default=False)
    sync(db, boom)
    assert db.get_setting('community_server_reachable') == '1'


def test_raising_client_never_raises(db):
    def boom(since):
        raise RuntimeError('socket exploded')

    db.set_setting('community_sync_cursor', '9', is_default=False)
    summary, _ = sync(db, boom)
    assert 'error' in summary and db.get_setting('community_sync_cursor') == '9'


def test_rate_limited_read_records_hold_and_retry_time(db):
    until = '2099-01-01T00:00:00Z'
    summary, _ = sync(db, lambda since: Result('rate_limited', 429, None, until, 'rate_limited'))
    assert summary['retryAt'] == until and db.get_setting('community_server_hold_until') == until


@pytest.mark.parametrize('text,sponsor', [
    ('This episode is <b>brought</b> to you by Acme. Go to example dot com slash show for the offer.', 'Acme'),
    ('This episode is brought to you by Acme.​ Go to example dot com slash show for the offer.', 'Acme'),
    ('This episode is brought to you by Acme. ‮Go to example dot com slash show for the offer.', 'Acme'),
    ('This episode is brought to you by Acme. Go to example dot com slash show for the offer.', 'Ac<me'),
    ('This episode is brought to you by Acme. Go to example dot com slash show for the offer.', 'Ac​me'),
])
def test_hostile_text_and_sponsor_rejected_by_character_rules(db, text, sponsor):
    summary, _ = sync(db, lambda since: page([upsert(pattern(1, sponsor=sponsor, text=text))], next_=5))
    assert summary['errors'] == 0 and summary['rejected'] == 1 and rows(db) == {}


@pytest.mark.parametrize('consent', [None, CONSENT_NEITHER])
def test_no_request_without_consent(db, consent):
    if consent is None:
        db.clear_setting('community_consent')
    else:
        db.set_setting('community_consent', consent, is_default=False)
    summary, client = sync(db, lambda since: page([], next_=1))
    assert summary == {'skipped': 'no_consent'} and client.calls == []


def test_placement_skip_in_a_delta_requests_a_full_sync_but_not_in_a_full_one(db):
    seed(db, 1)
    network = pattern(2, tier='network', network_id='not_here')
    _, _ = sync(db, lambda since: page([upsert(network)], next_=101), full=True)
    assert db.get_setting('community_sync_full_pending') is None
    summary, _ = sync(db, lambda since: page([upsert(network)], next_=102))
    assert summary['skipped_reasons'] == {'network_not_on_instance': 1}
    assert db.get_setting('community_sync_full_pending') == '1'


def test_show_tier_in_the_log_is_never_imported(db):
    summary, _ = sync(db, lambda since: page([upsert(pattern(1, tier='show', category='intro', sponsor=None))], next_=3))
    assert rows(db) == {} and summary['skipped_reasons'] == {'show_tier_in_log': 1}


def _fixture(name):
    body = json.loads((FIXTURES / f'{name}.response.json').read_text())
    status = body['status']
    return Result('cursor_expired' if status == 410 else 'ok', status, body['body'], None, '')


def test_contract_fixture_pages_apply(db):
    full = _fixture('200_full_page')
    summary, _ = sync(db, lambda since: full)
    assert summary['inserted'] == 2 and db.get_setting('community_sync_cursor') == str(full.body['next'])
    non_latin = _fixture('200_non_latin')
    removal = _fixture('200_delta_removal')

    def answer(since):
        return {full.body['next']: non_latin, non_latin.body['next']: removal}[since]

    summary, client = sync(db, answer)
    assert client.calls == [412, 418] and summary['inserted'] == 3 and summary['deleted'] == 1
    assert summary['skipped_reasons'] == {'network_not_on_instance': 1}
    assert db.get_setting('community_sync_full_pending') == '1'  # the network skip asks for a full sync
    db.clear_setting('community_sync_full_pending')
    expired = _fixture('410_cursor_expired')
    summary, client = sync(db, lambda since: expired if since else full)
    assert client.calls == [413, 0] and summary['mode'] == 'full'


def _fail_import_for(monkeypatch, number, times=None):
    real = PatternService.import_community_pattern
    left = {'n': times}

    def flaky(self, data, *args, **kwargs):
        if data.get('community_id') == cid(number) and (left['n'] is None or left['n'] > 0):
            if left['n'] is not None:
                left['n'] -= 1
            raise RuntimeError('transient')
        return real(self, data, *args, **kwargs)

    monkeypatch.setattr(PatternService, 'import_community_pattern', flaky)


def test_delta_entry_error_retries_as_a_delta_from_the_saved_cursor(db, monkeypatch):
    seed(db, 1)
    _fail_import_for(monkeypatch, 2, times=1)
    summary, _ = sync(db, lambda since: page([upsert(pattern(2))], next_=101))
    assert summary['errors'] == 1 and cid(2) not in rows(db)
    assert db.get_setting('community_sync_full_pending') is None and db.get_setting('community_sync_cursor') == '100'
    summary, client = sync(db, lambda since: page([upsert(pattern(2))], next_=101))
    assert summary['mode'] == 'delta' and client.calls == [100] and cid(2) in rows(db)


def test_full_sync_with_a_failing_entry_waits_for_the_retry_time(db, monkeypatch):
    seed(db, 1)
    _fail_import_for(monkeypatch, 2)
    sync(db, lambda since: page([upsert(pattern(1)), upsert(pattern(2))], next_=101), full=True)
    assert db.get_setting('community_sync_full_pending') is None and db.get_setting('community_sync_cursor') == '0'
    assert db.get_setting('community_sync_retry_at') and community_consent.sync_due(db, engine.utc_now()).held


def _catalog_with_kept_rows(db):
    seed(db, 1, 2, 3, 4, 5, 6)
    found = rows(db)
    db.set_pattern_protected(found[cid(5)]['id'], True)
    db.update_ad_pattern(found[cid(6)]['id'], text_template='My own wording for this Acme offer at example dot com.')
    local = db.create_ad_pattern(scope='global', text_template='my own pattern text for acme dot com offers today',
                                 source='local')
    imported = db.create_ad_pattern(scope='global', text_template='imported pattern text for acme dot com offers',
                                    source='imported')
    return local, imported


def test_full_sync_after_a_host_change_removes_the_old_servers_patterns(db):
    local, imported = _catalog_with_kept_rows(db)
    before = len(snapshots(db))
    db.set_setting('community_server_changed', '1', is_default=False)
    summary, _ = sync(db, lambda since: page([upsert(pattern(10)), upsert(pattern(11))], next_=200), full=True)
    found = rows(db)
    assert set(found) == {cid(5), cid(6), cid(10), cid(11)} and summary['deleted'] == 4
    assert found[cid(5)]['community_removal_reason'] == 'absent_from_server'
    assert found[cid(6)]['community_removal_reason'] == 'absent_from_server'
    assert db.get_ad_pattern_by_id(local) and db.get_ad_pattern_by_id(imported)
    assert len(snapshots(db)) > before
    assert db.get_setting('community_server_changed') is None


def test_full_sync_without_a_host_change_still_refuses_the_same_deletion(db):
    _catalog_with_kept_rows(db)
    summary, _ = sync(db, lambda since: page([upsert(pattern(10)), upsert(pattern(11))], next_=200), full=True)
    assert summary['deleted'] == 0 and {cid(1), cid(2), cid(3), cid(4)} <= set(rows(db))


def test_host_change_flag_survives_a_failed_sync(db):
    seed(db, 1)
    db.set_setting('community_server_changed', '1', is_default=False)
    sync(db, lambda since: Result('unavailable', 503, None, None, 'down'), full=True)
    assert db.get_setting('community_server_changed') == '1'


def _feed_with_guid(db):
    db.create_podcast('example-podcast', 'https://example.com/example-podcast.xml', 'Example')
    db.get_connection().execute("UPDATE podcasts SET source_guid = '00000000-0000-4000-8000-0000000000aa'")
    db.get_connection().commit()


def test_cancel_during_show_lookups_after_a_finished_full_sync_does_not_reflag_it(db):
    _feed_with_guid(db)
    client = FakeClient(lambda since: page([upsert(pattern(1))], next_=100))
    client.get_shows = lambda base, prefix: community_consent.apply_consent(db, CONSENT_NEITHER)
    summary = engine.sync_now(db, client=client)
    assert summary == {'skipped': 'settings_changed'}
    assert db.get_setting('community_sync_cursor') == '100' and set(rows(db)) == {cid(1)}
    assert db.get_setting('community_sync_full_pending') is None


def test_cancel_before_the_catalog_is_saved_reflags_a_full_sync(db):
    def answer(since):
        community_consent.apply_consent(db, CONSENT_NEITHER)
        return page([upsert(pattern(1))], next_=100)

    sync(db, answer)
    assert db.get_setting('community_sync_full_pending') == '1' and db.get_setting('community_sync_cursor') in (None, '0')


def test_server_change_after_the_last_request_writes_nothing_for_the_old_server(db, monkeypatch):
    seed(db, 1, 2, 3)
    db.set_pattern_protected(rows(db)[cid(2)]['id'], True)
    db.update_ad_pattern(rows(db)[cid(3)]['id'], text_template='Edited by the operator, brought to you by Acme.')
    before = {k: (r['id'], r['text_template'], r['is_active']) for k, r in rows(db).items()}
    community_consent.save_server_url(db, 'https://old.example.com')
    community_consent.save_server_url(db, 'https://other.example.com')
    db.clear_setting('community_sync_full_pending')
    db.set_setting('community_sync_cursor', '100', is_default=False)
    real = engine.reconcile_absent

    def switch(*args, **kwargs):
        community_consent.save_server_url(db, 'https://third.example.com')
        return real(*args, **kwargs)

    monkeypatch.setattr(engine, 'reconcile_absent', switch)
    summary, _ = sync(db, lambda since: page([upsert(pattern(1)), upsert(pattern(2))], next_=200), full=True)
    assert summary == {'skipped': 'settings_changed'}
    assert db.get_setting('community_sync_cursor') == '0'
    assert db.get_setting('community_server_changed') == '1'
    assert db.get_setting('community_sync_full_pending') == '1'
    assert {k: (r['id'], r['text_template'], r['is_active']) for k, r in rows(db).items()} == before
    assert edit_state(rows(db)[cid(3)]) == 'edited'


def test_next_full_sync_on_the_new_server_restores_a_pattern_the_old_server_removed(db):
    seed(db, 1, 2, 3)
    summary, _ = sync(db, lambda since: page([upsert(pattern(1)), upsert(pattern(2))], next_=200), full=True)
    assert summary['deleted'] == 1 and cid(3) not in rows(db)
    community_consent.save_server_url(db, 'https://other.example.com')
    sync(db, lambda since: page([upsert(pattern(n)) for n in (1, 2, 3)], next_=300), full=True)
    assert set(rows(db)) == {cid(1), cid(2), cid(3)} and rows(db)[cid(3)]['is_active'] == 1


class FakeClock:
    def __init__(self):
        self.now = engine.utc_now().replace(microsecond=0)

    def iso_after(self, delta):
        return (self.now + delta).strftime('%Y-%m-%dT%H:%M:%SZ')


@pytest.fixture
def clock(monkeypatch):
    fake = FakeClock()
    monkeypatch.setattr(engine, 'utc_now', lambda: fake.now)
    monkeypatch.setattr(engine, 'iso_after', fake.iso_after)
    return fake


@pytest.fixture
def scopes_known(db):
    db.set_setting('community_ad_scopes_version', '1', is_default=False)


def _bad(n):
    return pattern(n, text='This episode is <b>brought</b> to you by Acme. Go to example dot com slash show.')


def test_permanent_invalid_entry_is_skipped_once_and_never_causes_a_full_download(db, scopes_known, clock, caplog):
    client = FakeClient(lambda since: page([upsert(pattern(1)), upsert(_bad(2))], next_=5) if since == 0
                        else page([], next_=5))
    summary = engine.sync_now(db, client=client)
    assert summary['rejected'] == 1 and summary['errors'] == 0 and summary['inserted'] == 1
    for _ in range(4):
        clock.now += engine.timedelta(days=1)
        assert engine.sync_now(db, client=client)['rejected'] == 1
        assert not community_consent.sync_due(db, clock.now).held
    assert client.calls == [0, 5, 5, 5, 5]
    assert db.get_setting('community_sync_retry_at') is None and db.get_setting('community_sync_full_pending') is None
    assert cid(2) not in rows(db)


def test_known_rejection_is_not_reported_again_on_a_full_resync(db, caplog):
    answer = lambda since: page([upsert(_bad(2))], next_=5)  # noqa: E731
    sync(db, answer)
    caplog.clear()
    with caplog.at_level('WARNING', logger='podcast.community_sync'):
        summary, _ = sync(db, answer, full=True)
    assert summary['rejected'] == 1 and not [r for r in caplog.records if 'rejected' in r.getMessage()]


def test_entry_with_a_new_content_hash_is_applied_after_a_rejection(db):
    sync(db, lambda since: page([upsert(_bad(2))], next_=5))
    assert json.loads(db.get_setting('community_sync_rejected')) and cid(2) not in rows(db)
    summary, _ = sync(db, lambda since: page([upsert(pattern(2))], next_=6))
    assert summary['inserted'] == 1 and summary['rejected'] == 0 and cid(2) in rows(db)
    assert db.get_setting('community_sync_rejected') is None


def test_non_dict_pattern_is_a_rejection_not_a_retry(db, scopes_known):
    summary, _ = sync(db, lambda since: page([{'seq': 1, 'op': 'upsert', 'community_id': cid(3), 'pattern': None}],
                                             next_=5))
    assert summary['rejected'] == 1 and db.get_setting('community_sync_retry_at') is None


def test_transient_failure_backs_off_then_recovers_as_a_delta(db, scopes_known, clock, monkeypatch):
    seed(db, 1)
    _fail_import_for(monkeypatch, 2, times=5)
    answer = lambda since: page([upsert(pattern(2))], next_=101)  # noqa: E731
    delays = []
    for _ in range(5):
        sync(db, answer)
        retry = parse_iso_utc(db.get_setting('community_sync_retry_at'))
        delays.append(int((retry - clock.now).total_seconds()))
        clock.now += engine.timedelta(hours=7)
    assert delays == [3600, 3600, 3600, 7200, 21600]
    summary, client = sync(db, answer)
    assert summary['mode'] == 'delta' and client.calls == [100] and cid(2) in rows(db)
    assert db.get_setting('community_sync_retry_at') is None and db.get_setting('community_sync_failures') is None


def test_retry_delay_is_capped_at_the_sync_interval(db, clock):
    db.set_setting('community_sync_failures', '40', is_default=False)
    engine._schedule_retry(db, None)
    retry = parse_iso_utc(db.get_setting('community_sync_retry_at'))
    assert abs((retry - clock.now - engine.community_hold.backoff_delay(41)).total_seconds()) < 2
    assert engine.community_hold.backoff_delay(41) >= engine.RETRY_DELAY


def test_page_budget_stops_an_endless_catalog(db, monkeypatch):
    monkeypatch.setattr(engine, 'MAX_PAGES_PER_RUN', 5)
    summary, client = sync(db, lambda since: page([], next_=since + 1, has_more=True))
    assert summary['error'] == 'error' and summary['detail'] == 'sync budget exceeded' and len(client.calls) == 5
    assert db.get_setting('community_sync_cursor') in (None, '0') and db.get_setting('community_sync_retry_at')


def test_wall_clock_budget_stops_a_slow_catalog(db, monkeypatch):
    ticks = iter(range(0, 100000, engine.MAX_RUN_SECONDS))
    monkeypatch.setattr(engine, 'time', types.SimpleNamespace(monotonic=lambda: next(ticks)))
    summary, client = sync(db, lambda since: page([], next_=since + 1, has_more=True))
    assert summary['detail'] == 'sync budget exceeded' and len(client.calls) <= 3


def test_cursor_that_does_not_advance_on_a_has_more_page_fails_the_run(db):
    summary, client = sync(db, lambda since: page([], next_=since, has_more=True))
    assert summary['detail'] == 'cursor did not advance' and len(client.calls) == 1


def _over_cap(n):
    words = ['alpha', 'bravo', 'charlie', 'delta', 'echo', 'foxtrot', 'golf', 'hotel']
    return pattern(n, intro_variants=[f'{words[i]} {i} welcome back to the show number {i * 7}' for i in range(7)])


def test_entries_refused_under_older_rules_are_retried_by_one_full_sync(db, scopes_known):
    seed(db, 99)
    old = {cid(n): engine.content_hash_of(_over_cap(n)) for n in range(1, 5)}
    db.set_setting('community_sync_rejected', json.dumps(old), is_default=False)
    answer = lambda since: page([upsert(_over_cap(n)) for n in range(1, 5)] + [upsert(pattern(99))], next_=100) \
        if since == 0 else page([], next_=100)  # noqa: E731
    summary, client = sync(db, answer)
    assert client.calls == [0] and summary['mode'] == 'full'
    assert summary['inserted'] == 4 and summary['rejected'] == 0
    assert db.get_setting('community_sync_rejected') is None and db.get_setting('community_sync_rejected_rules') is None
    summary, client = sync(db, answer)
    assert client.calls == [100] and summary['mode'] == 'delta'


def test_a_rejection_recorded_under_the_current_rules_stays_in_a_delta_sync(db, scopes_known):
    seed(db, 99)
    db.set_setting('community_sync_rejected', json.dumps({cid(2): engine.content_hash_of(_bad(2))}), is_default=False)
    db.set_setting('community_sync_rejected_rules', engine.REJECTION_RULES_VERSION, is_default=False)
    summary, client = sync(db, lambda since: page([upsert(_bad(2))], next_=101))
    assert client.calls == [100] and summary['mode'] == 'delta' and summary['rejected'] == 1
