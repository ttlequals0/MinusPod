"""The sharing tier travels in the export payload and maps back to a local scope on import."""
import glob
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..', 'src'))

from community_export import check_readiness  # noqa: E402
from community_sync import apply_manifest  # noqa: E402
from database import Database  # noqa: E402
from pattern_service import PatternService  # noqa: E402
from community_import_scope import PatternSkipped  # noqa: E402

GUID = 'aaaaaaaa-1111-4222-8333-444444444444'
OTHER_GUID = 'bbbbbbbb-1111-4222-8333-444444444444'
TEXT = ('This episode is brought to you by Zorbix. Go to zorbix.com and use code SHOW '
        'to start your free trial today. Zorbix makes everything easier.')
COMMUNITY_DIR = os.path.join(os.path.dirname(__file__), '..', '..', 'patterns', 'community')


def _fresh_db(path):
    Database._instance = None  # type: ignore[attr-defined]
    return Database(data_dir=str(path))


@pytest.fixture
def db(tmp_path):
    instance = _fresh_db(tmp_path)
    yield instance
    Database._instance = None  # type: ignore[attr-defined]


def _feed(db, slug, **cols):
    db.create_podcast(slug, f'https://feeds.example.com/{slug}.xml', slug)
    if cols:
        db.update_podcast(slug, **cols)


def _local_pattern(db, scope='podcast', podcast_id=None, category=None, **kw):
    sponsor_id = db.create_known_sponsor('Zorbix', tags=['universal'])
    pid = db.create_ad_pattern(scope=scope, text_template=TEXT, sponsor_id=sponsor_id, podcast_id=podcast_id,
                               source_language='en', category=category, **kw)
    db.update_ad_pattern(pid, confirmation_count=1)
    return pid


def _export(db, pid):
    ready, rejected, *_ = check_readiness([pid], db, unused_days=90)
    assert not rejected, rejected
    return ready[0]


def _community(payload, cid='c0000000-0000-4000-8000-000000000001'):
    return {**payload, 'community_id': cid, 'version': 1}


def _import(db, data):
    return PatternService(db).import_community_pattern(data)


def _data(tier=None, tier_id=None, **extra):
    data = {'community_id': 'c0000000-0000-4000-8000-000000000002', 'version': 1, 'sponsor': 'Zorbix',
            'text_template': TEXT, 'intro_variants': [], 'outro_variants': []}
    if tier is not None:
        data['tier'] = tier
    if tier_id is not None:
        data['tier_id'] = tier_id
    data.update(extra)
    return data


# --- export ---

def test_export_carries_the_show_guid_and_nothing_local(db):
    _feed(db, 'daily-tech', source_guid=GUID, source_guid_status='declared', network_id='npr', dai_platform='acast')
    payload = _export(db, _local_pattern(db, 'podcast', 'daily-tech'))
    assert (payload['tier'], payload['show_guid']) == ('show', GUID)
    assert 'tier_id' not in payload
    assert 'scope' not in payload
    blob = json.dumps(payload)
    for local in ('daily-tech', 'feeds.example.com', 'podcast_id', 'network_id'):
        assert local not in blob


@pytest.mark.parametrize('scope, kwargs, tier, tier_id', [
    ('network', {'network_id': 'npr'}, 'network', 'npr'),
    ('platform', {'dai_platform': 'acast'}, 'ad_platform', 'acast'),
])
def test_export_carries_the_network_or_platform_id(db, scope, kwargs, tier, tier_id):
    _feed(db, 'daily-tech', network_id='npr', dai_platform='acast')
    payload = _export(db, _local_pattern(db, scope, 'daily-tech', **kwargs))
    field = 'network_id' if tier == 'network' else 'ad_platform_id'
    assert (payload['tier'], payload[field]) == (tier, tier_id)
    assert 'tier_id' not in payload


def test_export_of_a_global_pattern_is_the_all_tier_without_an_id(db):
    payload = _export(db, _local_pattern(db, 'global'))
    assert payload['tier'] == 'all' and 'tier_id' not in payload


def test_show_tier_needs_a_shareable_source_guid(db):
    _feed(db, 'private-show', source_guid=None, source_guid_status='private')
    pid = _local_pattern(db, 'podcast', 'private-show', category='intro')
    ready, rejected, *_ = check_readiness([pid], db, unused_days=90)
    assert ready == [] and 'private' in rejected[0]['reasons'][0]


# --- import mapping ---

def _scope_of(db, pid):
    row = db.get_ad_pattern_by_id(pid)
    return row['scope'], row['podcast_id'], row['network_id'], row['dai_platform']


def test_no_tier_imports_as_global_exactly_as_before(db):
    pid = _import(db, _data(scope='podcast', podcast_id='x', network_id='npr'))
    assert _scope_of(db, pid) == ('global', None, None, None)


def test_all_tier_imports_as_global_and_ignores_a_stray_id(db):
    pid = _import(db, _data('all', 'npr'))
    assert _scope_of(db, pid) == ('global', None, None, None)


def test_network_tier_maps_to_network_scope_for_an_active_row(db):
    assert _scope_of(db, _import(db, _data('network', 'npr'))) == ('network', None, 'npr', None)


def test_platform_tier_maps_to_platform_scope_for_an_active_row(db):
    assert _scope_of(db, _import(db, _data('ad_platform', 'acast'))) == ('platform', None, None, 'acast')


def test_show_tier_maps_to_podcast_scope_for_the_feed_with_that_guid(db):
    _feed(db, 'daily-tech', source_guid=GUID, source_guid_status='declared')
    _feed(db, 'other', source_guid=OTHER_GUID, source_guid_status='derived')
    assert _scope_of(db, _import(db, _data('show', GUID))) == ('podcast', 'daily-tech', None, None)


def test_two_feeds_with_one_guid_use_the_oldest(db):
    _feed(db, 'first', source_guid=GUID, source_guid_status='derived')
    _feed(db, 'second', source_guid=GUID, source_guid_status='derived')
    assert _scope_of(db, _import(db, _data('show', GUID)))[1] == 'first'


@pytest.mark.parametrize('tier, tier_id, reason', [
    ('network', 'no_such_network', 'network_not_on_instance'),
    ('ad_platform', 'no_such_platform', 'platform_not_on_instance'),
    ('show', GUID, 'show_not_on_instance'),
    ('galaxy', 'npr', 'unknown_tier'),
    ('', None, 'unknown_tier'),
    (5, None, 'unknown_tier'),
    (['all'], None, 'unknown_tier'),
    ('network', None, 'invalid_tier_id'),
    ('network', 'NPR', 'invalid_tier_id'),
    ('network', "npr'; DROP TABLE ad_patterns;--", 'invalid_tier_id'),
    ('network', ['npr'], 'invalid_tier_id'),
    ('ad_platform', 'x' * 200, 'invalid_tier_id'),
    ('show', GUID.upper(), 'invalid_tier_id'),
    ('show', GUID.replace('-', ''), 'invalid_tier_id'),
    ('show', '{' + GUID + '}', 'invalid_tier_id'),
    ('show', f' {GUID}', 'invalid_tier_id'),
    ('show', '00000000-0000-0000-0000-000000000000', 'invalid_tier_id'),
    ('show', 'daily-tech', 'invalid_tier_id'),
])
def test_unmappable_tier_is_skipped_with_a_reason_never_widened(db, tier, tier_id, reason):
    data = _data(tier, tier_id)
    data['tier'] = tier
    with pytest.raises(PatternSkipped) as exc:
        _import(db, data)
    assert exc.value.reason == reason
    assert db.find_pattern_by_community_id(data['community_id']) is None
    assert not db.get_known_sponsors(active_only=False) or all(
        s['name'] != 'Zorbix' for s in db.get_known_sponsors(active_only=False))


def test_retired_network_keeps_existing_patterns_but_is_not_shareable(db):
    db.get_connection().execute("UPDATE ad_scope_networks SET retired = 1 WHERE id = 'npr'")
    db.get_connection().commit()
    assert _scope_of(db, _import(db, _data('network', 'npr'))) == ('network', None, 'npr', None)
    assert 'npr' not in dict(db.get_ad_scope_names('networks'))


def test_retired_platform_keeps_existing_patterns_but_is_not_shareable(db):
    db.get_connection().execute("UPDATE ad_scope_platforms SET retired = 1 WHERE id = 'acast'")
    db.get_connection().commit()
    assert _scope_of(db, _import(db, _data('ad_platform', 'acast'))) == ('platform', None, None, 'acast')
    assert 'acast' not in dict(db.get_ad_scope_names('platforms'))


@pytest.mark.parametrize('duration', [True, '30', 0, -1, 301, float('inf'), float('nan')])
def test_import_rejects_invalid_duration_before_creating_rows(db, duration):
    data = _data(avg_duration=duration)
    with pytest.raises(ValueError, match='avg_duration'):
        _import(db, data)
    assert db.find_pattern_by_community_id(data['community_id']) is None


def test_sync_update_keeps_duration_learned_locally(db):
    pid = _import(db, _data(avg_duration=38.5))
    db.update_ad_pattern(pid, avg_duration=40.0)
    _import(db, _data(version=2, avg_duration=25.0))
    assert db.get_ad_pattern_by_id(pid)['avg_duration'] == 40.0


@pytest.mark.parametrize('tier, field, value, scope', [
    ('network', 'network_id', 'npr', ('network', None, 'npr', None)),
    ('ad_platform', 'ad_platform_id', 'acast', ('platform', None, None, 'acast')),
    ('show', 'show_guid', GUID, ('podcast', 'daily-tech', None, None)),
])
def test_import_accepts_adsieve_scope_fields(db, tier, field, value, scope):
    _feed(db, 'daily-tech', source_guid=GUID)
    assert _scope_of(db, _import(db, _data(tier, **{field: value}))) == scope
    with pytest.raises(PatternSkipped, match='invalid_tier_id'):
        _import(db, _data(tier, 'conflicting-id', **{field: value}, version=2))


@pytest.mark.parametrize('category', ['intro', 'outro', 'recap', 'interaction'])
def test_sponsorless_show_pattern_roundtrip(db, category):
    _feed(db, 'daily-tech', source_guid=GUID, source_guid_status='declared')
    pid = db.create_ad_pattern(scope='podcast', podcast_id='daily-tech', text_template=TEXT,
                               category=category, source_language='en')
    payload = _export(db, pid)
    imported = _import(db, _community(payload))
    row = db.get_ad_pattern_by_id(imported)
    assert row['sponsor_id'] is None and row['category'] == category
    assert _scope_of(db, imported) == ('podcast', 'daily-tech', None, None)
    with pytest.raises(ValueError, match='sponsor'):
        _import(db, {**_community(payload), 'tier': 'all', 'version': 2})


def test_readiness_uses_originating_feed_language_after_global_promotion(db):
    _feed(db, 'daily-tech', source_guid=GUID, language_override='es')
    db.upsert_episode('daily-tech', 'origin-episode', title='Origin episode')
    pid = _local_pattern(db, 'global', created_from_episode_id='origin-episode')
    db.update_ad_pattern(pid, source_language=None)
    assert _export(db, pid)['source_language'] == 'es'
    assert db.get_ad_pattern_by_id(pid)['source_language'] is None


def test_ambiguous_episode_guid_does_not_select_an_arbitrary_show(db):
    for slug, guid in [('daily-tech', GUID), ('other-show', OTHER_GUID)]:
        _feed(db, slug, source_guid=guid)
        db.upsert_episode(slug, 'shared-episode-guid', title='Shared episode')
    pid = _local_pattern(db, 'global', category='intro', created_from_episode_id='shared-episode-guid')
    ready, rejected, *_ = check_readiness([pid], db, unused_days=90)
    assert not ready
    assert 'no show is known' in rejected[0]['reasons'][0]


def test_platform_scope_not_yet_available_skips_the_platform_tier(db, monkeypatch):
    monkeypatch.setattr(type(db), 'platform_scope_ready', lambda self: False)
    with pytest.raises(PatternSkipped) as exc:
        _import(db, _data('ad_platform', 'acast'))
    assert exc.value.reason == 'platform_scope_unavailable'


def test_update_of_an_existing_row_applies_the_new_tier(db):
    _feed(db, 'daily-tech', source_guid=GUID, source_guid_status='declared')
    pid = _import(db, _data('network', 'npr', content_hash='1' * 64))
    assert _scope_of(db, pid)[0] == 'network'
    _import(db, _data('show', GUID, content_hash='2' * 64, text_template=TEXT + ' Extra words here.'))
    assert _scope_of(db, pid) == ('podcast', 'daily-tech', None, None)


def test_update_without_a_tier_leaves_the_stored_scope_alone(db):
    pid = _import(db, _data('network', 'npr', content_hash='1' * 64))
    _import(db, _data(content_hash='2' * 64, text_template=TEXT + ' Extra words here.'))
    assert _scope_of(db, pid)[0] == 'network'


def test_update_that_no_longer_maps_keeps_the_row_untouched(db):
    pid = _import(db, _data('network', 'npr', content_hash='1' * 64))
    with pytest.raises(PatternSkipped):
        _import(db, _data('network', 'no_such_network', content_hash='2' * 64, text_template=TEXT + ' More.'))
    assert db.get_ad_pattern_by_id(pid)['text_template'] == TEXT


def test_a_tier_narrowed_to_an_unplaceable_show_deactivates_the_wider_row(db):
    pid = _import(db, _data(content_hash='1' * 64))
    assert _scope_of(db, pid)[0] == 'global'
    with pytest.raises(PatternSkipped) as exc:
        _import(db, _data('show', GUID, content_hash='2' * 64))
    assert exc.value.reason == 'show_not_on_instance'
    row = db.get_ad_pattern_by_id(pid)
    assert row['is_active'] == 0 and row['disabled_reason'] == 'tier_unplaceable'
    assert row['scope'] == 'global' and row['content_hash'] == '1' * 64


def test_a_deactivated_row_returns_at_show_scope_once_the_feed_exists(db):
    pid = _import(db, _data(content_hash='1' * 64))
    with pytest.raises(PatternSkipped):
        _import(db, _data('show', GUID, content_hash='2' * 64))
    _feed(db, 'daily-tech', source_guid=GUID, source_guid_status='declared')
    assert _import(db, _data('show', GUID, content_hash='2' * 64)) == pid
    row = db.get_ad_pattern_by_id(pid)
    assert row['is_active'] == 1 and row['disabled_reason'] is None and row['disabled_at'] is None
    assert _scope_of(db, pid) == ('podcast', 'daily-tech', None, None)


def test_narrowing_to_a_known_network_rescopes_without_disabling(db):
    pid = _import(db, _data(content_hash='1' * 64))
    _import(db, _data('network', 'npr', content_hash='2' * 64))
    assert db.get_ad_pattern_by_id(pid)['is_active'] == 1
    assert _scope_of(db, pid)[0] == 'network'


def test_a_protected_row_keeps_its_scope_when_the_tier_narrows(db):
    pid = _import(db, _data(content_hash='1' * 64))
    db.update_ad_pattern(pid, protected_from_sync=1)
    assert _import(db, _data('show', GUID, content_hash='2' * 64)) == pid
    row = db.get_ad_pattern_by_id(pid)
    assert row['is_active'] == 1 and row['scope'] == 'global'


def test_an_operator_disabled_row_keeps_its_reason_when_the_tier_is_unplaceable(db):
    pid = _import(db, _data(content_hash='1' * 64))
    db.update_ad_pattern(pid, is_active=0, disabled_reason='operator')
    with pytest.raises(PatternSkipped):
        _import(db, _data('show', GUID, content_hash='2' * 64))
    assert db.get_ad_pattern_by_id(pid)['disabled_reason'] == 'operator'
    _feed(db, 'daily-tech', source_guid=GUID, source_guid_status='declared')
    _import(db, _data('show', GUID, content_hash='2' * 64))
    assert db.get_ad_pattern_by_id(pid)['is_active'] == 0


def test_sync_deactivates_then_reactivates_a_narrowed_row_and_counts_it(db):
    wide = {'manifest_version': 1, 'patterns': [_manifest_entry('c-1')]}
    narrow = {'manifest_version': 1, 'patterns': [
        {'community_id': 'c-1', 'version': 2, 'data': {**_data('show', GUID), 'community_id': 'c-1', 'version': 2}}]}
    apply_manifest(db, wide)
    summary = apply_manifest(db, narrow)
    assert summary['skipped'] == 1 and summary['deactivated'] == 1
    assert summary['skipped_reasons'] == {'show_not_on_instance': 1}
    assert db.find_pattern_by_community_id('c-1')['disabled_reason'] == 'tier_unplaceable'
    _feed(db, 'daily-tech', source_guid=GUID, source_guid_status='declared')
    summary = apply_manifest(db, narrow)
    assert summary['updated'] == 1 and summary['deactivated'] == 0
    row = db.find_pattern_by_community_id('c-1')
    assert row['is_active'] == 1 and row['podcast_id'] == 'daily-tech'


def _thin_sync(db, payload, content_hash):
    manifest = {'manifest_version': 2, 'patterns': [
        {'community_id': 'c-1', 'content_hash': content_hash, 'path': 'c-1.json', 'version': 1}]}
    return apply_manifest(db, manifest, lambda path: dict(payload))


def test_thin_sync_reactivates_a_narrowed_row_once_the_show_exists_with_the_same_manifest(db):
    base = {'sponsor': 'Zorbix', 'text_template': TEXT}
    _thin_sync(db, base, '1' * 64)
    narrow = {**base, 'tier': 'show', 'tier_id': GUID}
    assert _thin_sync(db, narrow, '2' * 64)['deactivated'] == 1
    assert db.find_pattern_by_community_id('c-1')['disabled_reason'] == 'tier_unplaceable'
    _feed(db, 'daily-tech', source_guid=GUID, source_guid_status='declared')
    _thin_sync(db, narrow, '2' * 64)
    row = db.find_pattern_by_community_id('c-1')
    assert row['is_active'] == 1 and row['podcast_id'] == 'daily-tech'


def test_a_unplaceable_row_whose_hash_matches_the_manifest_is_still_re_evaluated(db):
    narrow = {'sponsor': 'Zorbix', 'text_template': TEXT, 'tier': 'show', 'tier_id': GUID}
    _thin_sync(db, {'sponsor': 'Zorbix', 'text_template': TEXT}, '1' * 64)
    row = db.find_pattern_by_community_id('c-1')
    db.update_ad_pattern(row['id'], is_active=0, disabled_reason='tier_unplaceable', content_hash='2' * 64)
    _feed(db, 'daily-tech', source_guid=GUID, source_guid_status='declared')
    summary = _thin_sync(db, narrow, '2' * 64)
    row = db.find_pattern_by_community_id('c-1')
    assert summary['updated'] == 1
    assert row['is_active'] == 1 and row['disabled_reason'] is None and row['podcast_id'] == 'daily-tech'


def test_a_unplaceable_row_stays_off_while_the_show_is_missing(db):
    narrow = {'sponsor': 'Zorbix', 'text_template': TEXT, 'tier': 'show', 'tier_id': GUID}
    _thin_sync(db, {'sponsor': 'Zorbix', 'text_template': TEXT}, '1' * 64)
    row = db.find_pattern_by_community_id('c-1')
    db.update_ad_pattern(row['id'], is_active=0, disabled_reason='tier_unplaceable', content_hash='2' * 64)
    summary = _thin_sync(db, narrow, '2' * 64)
    assert summary['skipped'] == 1 and summary['deactivated'] == 0
    assert db.find_pattern_by_community_id('c-1')['is_active'] == 0


# --- round trip ---

@pytest.mark.parametrize('local_scope, kwargs, expected', [
    ('podcast', {}, ('podcast', 'daily-tech', None, None)),
    ('network', {'network_id': 'npr'}, ('network', None, 'npr', None)),
    ('platform', {'dai_platform': 'acast'}, ('platform', None, None, 'acast')),
    ('global', {}, ('global', None, None, None)),
])
def test_round_trip_through_export_and_import_keeps_the_tier(tmp_path, local_scope, kwargs, expected):
    sender = _fresh_db(tmp_path / 'sender')
    _feed(sender, 'my-private-slug', source_guid=GUID, source_guid_status='declared', network_id='npr',
          dai_platform='acast')
    payload = _community(_export(sender, _local_pattern(sender, local_scope, 'my-private-slug', **kwargs)))

    receiver = _fresh_db(tmp_path / 'receiver')
    _feed(receiver, 'daily-tech', source_guid=GUID, source_guid_status='derived')
    pid = _import(receiver, payload)
    assert _scope_of(receiver, pid) == expected
    Database._instance = None  # type: ignore[attr-defined]


def test_round_trip_to_an_instance_without_the_show_is_skipped(tmp_path):
    sender = _fresh_db(tmp_path / 'sender')
    _feed(sender, 'my-private-slug', source_guid=GUID, source_guid_status='declared')
    payload = _community(_export(sender, _local_pattern(sender, 'podcast', 'my-private-slug')))
    receiver = _fresh_db(tmp_path / 'receiver')
    with pytest.raises(PatternSkipped):
        _import(receiver, payload)
    Database._instance = None  # type: ignore[attr-defined]


# --- sync ---

def _manifest_entry(cid, **data):
    return {'community_id': cid, 'version': 1, 'data': {**_data(**data), 'community_id': cid}}


def test_sync_counts_skips_with_reasons_and_keeps_going(db):
    manifest = {'manifest_version': 1, 'patterns': [
        _manifest_entry('c-ok'),
        _manifest_entry('c-net', tier='network', tier_id='npr'),
        _manifest_entry('c-show', tier='show', tier_id=GUID),
        _manifest_entry('c-show2', tier='show', tier_id=OTHER_GUID),
        _manifest_entry('c-odd', tier='galaxy'),
        _manifest_entry('c-bad-net', tier='network', tier_id='nope'),
    ]}
    summary = apply_manifest(db, manifest)
    assert summary['inserted'] == 2 and summary['errors'] == 0 and summary['deleted'] == 0
    assert summary['skipped'] == 4
    assert summary['skipped_reasons'] == {'show_not_on_instance': 2, 'unknown_tier': 1, 'network_not_on_instance': 1}


def test_a_skipped_pattern_arrives_on_a_later_sync_once_the_show_exists(db):
    manifest = {'manifest_version': 1, 'patterns': [_manifest_entry('c-show', tier='show', tier_id=GUID)]}
    assert apply_manifest(db, manifest)['skipped'] == 1
    assert db.find_pattern_by_community_id('c-show') is None
    _feed(db, 'daily-tech', source_guid=GUID, source_guid_status='declared')
    summary = apply_manifest(db, manifest)
    assert summary['inserted'] == 1 and summary['skipped'] == 0
    assert db.find_pattern_by_community_id('c-show')['podcast_id'] == 'daily-tech'


def test_a_skipped_pattern_arrives_once_the_network_row_appears(db):
    manifest = {'manifest_version': 1, 'patterns': [_manifest_entry('c-net', tier='network', tier_id='new_net')]}
    assert apply_manifest(db, manifest)['skipped'] == 1
    conn = db.get_connection()
    conn.execute("INSERT INTO ad_scope_networks (id, name, signatures, position, source) "
                 "VALUES ('new_net', 'New Net', '[]', 99, 'server')")
    conn.commit()
    assert apply_manifest(db, manifest)['inserted'] == 1


def test_thin_index_skip_does_not_store_the_hash(db):
    fetched = []

    def fake_fetch(path):
        fetched.append(path)
        return {'sponsor': 'Zorbix', 'text_template': TEXT, 'tier': 'show', 'tier_id': GUID}

    manifest = {'manifest_version': 2, 'patterns': [
        {'community_id': 'c-show', 'content_hash': '3' * 64, 'path': 'c-show.json', 'version': 1}]}
    assert apply_manifest(db, manifest, fake_fetch)['skipped'] == 1
    _feed(db, 'daily-tech', source_guid=GUID, source_guid_status='declared')
    assert apply_manifest(db, manifest, fake_fetch)['inserted'] == 1
    assert fetched == ['c-show.json', 'c-show.json']
    assert apply_manifest(db, manifest, fake_fetch)['skipped'] == 1 and len(fetched) == 2


def test_skipped_pattern_is_not_deleted_by_reconcile(db):
    manifest = {'manifest_version': 1, 'patterns': [
        _manifest_entry('c-ok'), _manifest_entry('c-show', tier='show', tier_id=GUID)]}
    apply_manifest(db, manifest)
    assert apply_manifest(db, manifest)['deleted'] == 0


# --- bundled index parity ---

def test_bundled_patterns_import_as_global_rows_with_no_scope_ids(db):
    files = sorted(glob.glob(os.path.join(COMMUNITY_DIR, '*-*.json')))
    assert len(files) >= 197
    service = PatternService(db)
    for path in files:
        with open(path) as fh:
            data = json.load(fh)
        assert 'tier' not in data
        pid = service.import_community_pattern(data)
        row = db.get_ad_pattern_by_id(pid)
        assert (row['scope'], row['podcast_id'], row['network_id'], row['dai_platform']) == ('global', None, None, None)
        assert row['source'] == 'community' and row['community_id'] == data['community_id']
        assert row['text_template'] == data['text_template']
