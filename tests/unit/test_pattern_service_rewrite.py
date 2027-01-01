"""Tests for PatternService.rewrite_pattern_from_bounds + import_community_pattern."""
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..', 'src'))

from database import Database  # noqa: E402
from pattern_service import PatternService  # noqa: E402
from pattern_variants import derive_intro_outro  # noqa: E402


@pytest.fixture
def db(tmp_path):
    # Singleton Database; clear it so each test gets a fresh sqlite file.
    Database._instance = None  # type: ignore[attr-defined]
    if hasattr(Database, '_initialized'):
        Database._initialized = False  # type: ignore[attr-defined]
    instance = Database(data_dir=str(tmp_path))
    yield instance
    Database._instance = None  # type: ignore[attr-defined]


# VTT-style transcript, one sentence per segment with gaps, so the trim windows (head 0..20, tail 90..120)
# line up with the head/tail segments. extract_text_in_range defaults to include_partial=True.
TRANSCRIPT = (
    '[00:00:00.000 --> 00:00:05.000] Welcome to the show.\n'
    '[00:00:30.000 --> 00:00:35.000] This episode is brought to you by Squarespace.\n'
    '[00:00:40.000 --> 00:00:50.000] Visit Squarespace dot com slash show for a free trial.\n'
    '[00:00:55.000 --> 00:01:05.000] Use code SHOW for ten percent off your first website.\n'
    '[00:01:55.000 --> 00:02:00.000] Now back to our regular programming.\n'
)


def _seed_pattern(
    db,
    source='local',
    text_template=None,
    intro_variants=None,
    outro_variants=None,
):
    # The schema migration already seeded Squarespace from validator_known_sponsors.csv.
    sponsor = db.get_known_sponsor_by_name('Squarespace')
    assert sponsor is not None, 'Squarespace should be in the migrated seed list'
    sid = sponsor['id']
    pid = db.create_ad_pattern(
        scope='global',
        text_template=text_template or 'old text template that is long enough to satisfy any length checks for tests today',
        intro_variants=intro_variants if intro_variants is not None else ['old intro'],
        outro_variants=outro_variants if outro_variants is not None else ['old outro'],
        sponsor_id=sid,
        source=source,
        community_id='abc-123' if source == 'community' else None,
    )
    return pid, sid


def test_rewrite_trims_head_and_tail_from_existing_template(db):
    """The trim splices the head/tail transcript slice out of the existing template;
    it does not re-extract a new template from the new bounds."""
    template = (
        'Welcome to the show. This episode is brought to you by Squarespace. '
        'Visit Squarespace dot com slash show for a free trial. Use code SHOW '
        'for ten percent off your first website. Now back to our regular programming.'
    )
    intro = ['Welcome to the show.']
    outro = ['Now back to our regular programming.']
    pid, _ = _seed_pattern(
        db, text_template=template, intro_variants=intro, outro_variants=outro,
    )
    svc = PatternService(db)

    # Reviewer narrowed [0, 120] -> [25, 90]. Head trim (0..25) picks up the
    # "Welcome to the show." segment; tail trim (90..120) picks up "Now back
    # to our regular programming." Middle ad copy stays intact.
    changed = svc.rewrite_pattern_from_bounds(
        pid, TRANSCRIPT,
        original_start=0.0, original_end=120.0,
        new_start=25.0, new_end=90.0,
    )
    assert changed is True
    p = db.get_ad_pattern_by_id(pid)
    assert 'Welcome to the show.' not in p['text_template']
    assert 'Now back to our regular programming.' not in p['text_template']
    # Middle survives, unchanged from the original template content.
    assert 'Squarespace' in p['text_template']
    assert 'Use code SHOW' in p['text_template']


AD_LINES = [
    'This episode is brought to you by Squarespace.',
    'Visit Squarespace dot com slash show for a free trial.',
    'Use code SHOW for ten percent off your first website.',
    'Now back to our regular programming.',
]
# The same ad with no pauses, and with talk right before and after it.
CONTINUOUS_TRANSCRIPT = (
    '[00:00:00.000 --> 00:00:30.000] So that is how the story ended.\n'
    f'[00:00:30.000 --> 00:00:40.000] {AD_LINES[0]}\n'
    f'[00:00:40.000 --> 00:00:50.000] {AD_LINES[1]}\n'
    f'[00:00:50.000 --> 00:01:05.000] {AD_LINES[2]}\n'
    f'[00:01:05.000 --> 00:02:00.000] {AD_LINES[3]}\n'
    '[00:02:00.000 --> 00:02:30.000] Our guest today needs no introduction.\n'
)


@pytest.mark.parametrize('transcript, new_start, new_end, kept', [
    (TRANSCRIPT, 30.0, 66.0, slice(0, 3)),
    (TRANSCRIPT, 30.0, 64.0, slice(0, 3)),  # 1 s before the third line ends
    (TRANSCRIPT, 52.0, 120.0, slice(2, 4)),
    (CONTINUOUS_TRANSCRIPT, 30.0, 65.0, slice(0, 3)),
    (CONTINUOUS_TRANSCRIPT, 50.0, 120.0, slice(2, 4)),
], ids=['end-in-pause', 'end-inside-line', 'start-in-pause', 'end-no-pauses', 'start-no-pauses'])
def test_rewrite_removes_only_the_trimmed_lines(db, transcript, new_start, new_end, kept):
    """A line at the edge that did not move, next to the trim point, or outside the ad is not part of the trim."""
    pid, _ = _seed_pattern(
        db, text_template=' '.join(AD_LINES),
        intro_variants=[AD_LINES[0]], outro_variants=[AD_LINES[3]],
    )
    assert PatternService(db).rewrite_pattern_from_bounds(
        pid, transcript, original_start=30.0, original_end=120.0, new_start=new_start, new_end=new_end,
    ) is True

    p = db.get_ad_pattern_by_id(pid)
    text = ' '.join(AD_LINES[kept])
    intro, outro = derive_intro_outro(text)
    assert p['text_template'] == text
    # The variant on the side that moved comes from the text that stays; the other is untouched.
    assert json.loads(p['intro_variants']) == (intro if new_start > 30.0 else [AD_LINES[0]])
    assert json.loads(p['outro_variants']) == (outro if new_end < 120.0 else [AD_LINES[3]])


def test_rewrite_replaces_variants_shorter_or_longer_than_the_trim(db):
    """Variants cut from the trimmed text go, whatever their length; a variant from another read stays."""
    pid, _ = _seed_pattern(
        db, text_template=' '.join(AD_LINES),
        intro_variants=['This episode is brought', f'{AD_LINES[0]} Visit', 'Support comes from Squarespace'],
        outro_variants=['regular programming.', f'website. {AD_LINES[3]}', 'That is Squarespace dot com'],
    )
    assert PatternService(db).rewrite_pattern_from_bounds(
        pid, TRANSCRIPT, original_start=30.0, original_end=120.0, new_start=40.0, new_end=65.0,
    ) is True

    p = db.get_ad_pattern_by_id(pid)
    intro, outro = derive_intro_outro(' '.join(AD_LINES[1:3]))
    assert intro and outro
    assert json.loads(p['intro_variants']) == ['Support comes from Squarespace', *intro]
    assert json.loads(p['outro_variants']) == ['That is Squarespace dot com', *outro]


def test_rewrite_returns_false_when_trim_doesnt_match_template(db):
    """If the head/tail slice from the transcript isn't actually at the
    start/end of the existing template, the rewrite is a no-op."""
    pid, _ = _seed_pattern(
        db,
        text_template='completely unrelated template that does not begin with welcome or end with regular programming',
    )
    svc = PatternService(db)
    changed = svc.rewrite_pattern_from_bounds(
        pid, TRANSCRIPT,
        original_start=0.0, original_end=120.0,
        new_start=25.0, new_end=90.0,
    )
    assert changed is False
    p = db.get_ad_pattern_by_id(pid)
    assert p['text_template'].startswith('completely unrelated')


def test_rewrite_pattern_skips_community(db):
    pid, _ = _seed_pattern(db, source='community')
    svc = PatternService(db)
    changed = svc.rewrite_pattern_from_bounds(
        pid, TRANSCRIPT,
        original_start=0.0, original_end=120.0,
        new_start=25.0, new_end=90.0,
    )
    assert changed is False
    p = db.get_ad_pattern_by_id(pid)
    assert p['text_template'].startswith('old text template')


def test_rewrite_pattern_trims_imported_like_local(db):
    template = (
        'Welcome to the show. This episode is brought to you by Squarespace. '
        'Visit Squarespace dot com slash show for a free trial. Use code SHOW '
        'for ten percent off your first website. Now back to our regular programming.'
    )
    pid, _ = _seed_pattern(
        db, source='imported', text_template=template,
        intro_variants=['Welcome to the show.'], outro_variants=['Now back to our regular programming.'],
    )
    changed = PatternService(db).rewrite_pattern_from_bounds(
        pid, TRANSCRIPT,
        original_start=0.0, original_end=120.0,
        new_start=25.0, new_end=90.0,
    )
    assert changed is True
    assert 'Welcome to the show.' not in db.get_ad_pattern_by_id(pid)['text_template']


def test_import_community_pattern_insert_then_update(db):
    svc = PatternService(db)
    cid = 'c1-22-33-44-55'
    pid1 = svc.import_community_pattern({
        'community_id': cid,
        'version': 1,
        'scope': 'global',
        'sponsor': 'Squarespace',
        'text_template': 'community pattern text template version one of squarespace dot com slash show',
        'intro_variants': ['Visit Squarespace'],
    })
    row = db.get_ad_pattern_by_id(pid1)
    assert row['source'] == 'community'
    assert row['community_id'] == cid
    assert row['version'] == 1

    # Same community_id, higher version -> update.
    pid2 = svc.import_community_pattern({
        'community_id': cid,
        'version': 2,
        'scope': 'global',
        'sponsor': 'Squarespace',
        'text_template': 'updated community text template version two for squarespace promo SHOW',
    })
    assert pid2 == pid1
    row = db.get_ad_pattern_by_id(pid1)
    assert row['version'] == 2
    assert 'updated community text' in row['text_template']


def test_import_community_pattern_forces_scope_global(db):
    """A bundle that arrives with scope='podcast' (pre-2.4.7 export) must
    still land as scope='global' with podcast_id / network_id cleared."""
    svc = PatternService(db)
    pid = svc.import_community_pattern({
        'community_id': 'legacy-podcast-scope',
        'version': 1,
        'scope': 'podcast',
        'sponsor': 'Squarespace',
        'text_template': 'community pattern text template body for squarespace promo SHOW save ten',
        'podcast_id': 'should-be-dropped',
        'network_id': 'should-also-be-dropped',
    })
    row = db.get_ad_pattern_by_id(pid)
    assert row['scope'] == 'global'
    assert row['podcast_id'] is None
    assert row['network_id'] is None


def test_import_community_pattern_respects_protected(db):
    svc = PatternService(db)
    cid = 'protected-c-001'
    pid = svc.import_community_pattern({
        'community_id': cid,
        'version': 1,
        'scope': 'global',
        'sponsor': 'Squarespace',
        'text_template': 'community version one for squarespace dot com slash show promo SHOW save ten',
    })
    db.set_pattern_protected(pid, True)
    # Higher version, but protected -> no update.
    pid2 = svc.import_community_pattern({
        'community_id': cid,
        'version': 5,
        'scope': 'global',
        'sponsor': 'Squarespace',
        'text_template': 'updated version five text body for squarespace promo SHOW save fifty percent today',
    })
    assert pid2 == pid
    row = db.get_ad_pattern_by_id(pid)
    assert row['version'] == 1
    assert 'version one' in row['text_template']


def test_update_podcast_metadata_retags_owned_network_templates_on_network_change(db, monkeypatch):
    # Auto-detected network_id changing must move this feed's own
    # network-scope cue templates along with it, same as a manual override.
    slug = 'retag-feed'
    db.create_podcast(slug, 'http://x/retag.xml', 'Retag Feed')
    podcast_id = db.get_podcast_by_slug(slug)['id']
    tid = db.create_cue_template(
        podcast_id=podcast_id, cue_type='ad_break_boundary',
        source_episode_id='ep-1', source_offset_s=1.0, duration_s=0.5,
        sample_rate=16000, n_coeffs=13, mfcc_blob=b'',
        scope='network', network_id='old-network',
    )
    svc = PatternService(db)
    monkeypatch.setattr(svc, 'detect_dai_platform', lambda *a, **k: None)
    monkeypatch.setattr(svc, 'detect_network', lambda *a, **k: 'new-network')

    svc.update_podcast_metadata(podcast_id=slug, feed_url='http://x/retag.xml')

    assert db.get_cue_template(tid)['network_id'] == 'new-network'


def test_update_podcast_metadata_rolls_back_if_retag_fails(db, monkeypatch):
    # The podcast update and the template retag share one transaction, so a
    # failed retag must not leave the podcast's network_id changed.
    slug = 'retag-rollback-feed'
    db.create_podcast(slug, 'http://x/rollback.xml', 'Retag Rollback Feed')
    db.update_podcast(slug, network_id='old-network')
    svc = PatternService(db)
    monkeypatch.setattr(svc, 'detect_dai_platform', lambda *a, **k: None)
    monkeypatch.setattr(svc, 'detect_network', lambda *a, **k: 'new-network')

    def _boom(*a, **k):
        raise RuntimeError('boom')
    monkeypatch.setattr(db, 'retag_network_cue_templates', _boom)

    svc.update_podcast_metadata(podcast_id=slug, feed_url='http://x/rollback.xml')

    assert db.get_podcast_by_slug(slug)['network_id'] == 'old-network'


def _metadata_spies(db, svc, monkeypatch, platform, network):
    monkeypatch.setattr(svc, 'detect_platform_from_urls', lambda *a, **k: platform)
    monkeypatch.setattr(svc, 'detect_dai_platform', lambda *a, **k: platform)
    monkeypatch.setattr(svc, 'detect_network', lambda *a, **k: network)
    calls = {'update': 0, 'retag': 0}
    real_update, real_retag = db.update_podcast, db.retag_network_cue_templates

    def update(*a, **k):
        calls['update'] += 1
        return real_update(*a, **k)

    def retag(*a, **k):
        calls['retag'] += 1
        return real_retag(*a, **k)
    monkeypatch.setattr(db, 'update_podcast', update)
    monkeypatch.setattr(db, 'retag_network_cue_templates', retag)
    return calls


@pytest.mark.parametrize('stored_platform, stored_network', [
    ('megaphone', 'example-network'),
    ('megaphone', None),
    (None, 'example-network'),
    ('', 'example-network'),
])
def test_update_podcast_metadata_skips_the_write_when_nothing_changed(
        db, monkeypatch, caplog, stored_platform, stored_network):
    slug = 'unchanged-feed'
    db.create_podcast(slug, 'http://x/unchanged.xml', 'Unchanged Feed')
    db.update_podcast(slug, dai_platform=stored_platform, network_id=stored_network)
    svc = PatternService(db)
    calls = _metadata_spies(db, svc, monkeypatch, stored_platform or None, stored_network or None)
    calls['update'] = calls['retag'] = 0
    with caplog.at_level('INFO'):
        svc.update_podcast_metadata(podcast_id=slug, feed_url='http://x/unchanged.xml')
    assert calls == {'update': 0, 'retag': 0}
    assert not [r for r in caplog.records if 'Updated podcast' in r.getMessage()]


@pytest.mark.parametrize('new_platform, new_network', [
    ('megaphone', 'other-network'),
    ('acast', 'example-network'),
])
def test_update_podcast_metadata_writes_once_when_platform_or_network_changed(
        db, monkeypatch, caplog, new_platform, new_network):
    slug = 'changed-feed'
    db.create_podcast(slug, 'http://x/changed.xml', 'Changed Feed')
    db.update_podcast(slug, dai_platform='megaphone', network_id='example-network')
    svc = PatternService(db)
    calls = _metadata_spies(db, svc, monkeypatch, new_platform, new_network)
    with caplog.at_level('INFO'):
        svc.update_podcast_metadata(podcast_id=slug, feed_url='http://x/changed.xml')
    assert calls == {'update': 1, 'retag': 1}
    row = db.get_podcast_by_slug(slug)
    assert (row['dai_platform'], row['network_id']) == (new_platform, new_network)
    logged = [r.getMessage() for r in caplog.records if 'Updated podcast' in r.getMessage()]
    assert len(logged) == 1 and 'megaphone' in logged[0] and new_network in logged[0]


def test_update_podcast_metadata_resyncs_drifted_templates_without_rewriting_the_podcast(db, monkeypatch):
    slug = 'drift-feed'
    db.create_podcast(slug, 'http://x/drift.xml', 'Drift Feed')
    db.update_podcast(slug, dai_platform='megaphone', network_id='example-network')
    podcast_id = db.get_podcast_by_slug(slug)['id']
    tid = db.create_cue_template(
        podcast_id=podcast_id, cue_type='ad_break_boundary', source_episode_id='ep-1',
        source_offset_s=1.0, duration_s=0.5, sample_rate=16000, n_coeffs=13, mfcc_blob=b'',
        scope='network', network_id='other-network')
    svc = PatternService(db)
    calls = _metadata_spies(db, svc, monkeypatch, 'megaphone', 'example-network')
    calls['update'] = calls['retag'] = 0
    svc.update_podcast_metadata(podcast_id=slug, feed_url='http://x/drift.xml')
    assert calls == {'update': 0, 'retag': 1}
    assert db.get_cue_template(tid)['network_id'] == 'example-network'
    svc.update_podcast_metadata(podcast_id=slug, feed_url='http://x/drift.xml')
    assert calls == {'update': 0, 'retag': 1}
