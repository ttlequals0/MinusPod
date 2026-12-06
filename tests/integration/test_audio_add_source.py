"""The audio detail names the span a missing fingerprint could be built from."""
import json

import pytest

from tests.integration.fingerprint_helpers import EPISODE, SLUG, TEMPLATE, csrf
from api.patterns_audio import TRANSCRIPT_SEARCH_EPISODES
from text_pattern_matcher import _extract_outro_phrase


def _detail(client, pid):
    return client.get(f'/api/v1/patterns/{pid}/audio', headers=csrf(client)).get_json()


def _pattern(db, **kw):
    args = dict(scope='podcast', podcast_id=SLUG, text_template=TEMPLATE, created_from_episode_id=EPISODE)
    args.update(kw)
    return db.create_ad_pattern(**args)


def _markers(db, markers):
    db.save_episode_details(SLUG, EPISODE, ad_markers=markers)


def _rebuild(client, pid, src):
    """POST a rebuild from an addSource span and assert it stored a fingerprint."""
    resp = client.post(f'/api/v1/patterns/{pid}/audio/rebuild', headers=csrf(client), json={
        k: src[k] for k in ('podcastSlug', 'episodeId', 'start', 'end')})
    assert resp.status_code == 200 and resp.get_json()['fingerprintStored'] is True


def test_names_the_marker_of_the_pattern_in_its_origin_episode(app_client, fp_feed, fp_original):
    pid = _pattern(fp_feed)
    _markers(fp_feed, [{'start': 50.0, 'end': 80.0, 'pattern_id': pid},
                       {'start': 10.0, 'end': 40.0, 'pattern_id': pid + 1}])
    assert _detail(app_client, pid)['addSource'] == {
        'podcastSlug': SLUG, 'episodeId': EPISODE, 'start': 50.0, 'end': 80.0, 'available': True}


def test_unavailable_when_the_original_is_not_retained(app_client, fp_feed):
    pid = _pattern(fp_feed)
    _markers(fp_feed, [{'start': 50.0, 'end': 80.0, 'pattern_id': pid}])
    assert _detail(app_client, pid)['addSource']['available'] is False


def test_earliest_marker_wins(app_client, fp_feed):
    pid = _pattern(fp_feed)
    _markers(fp_feed, [{'start': 90.0, 'end': 100.0, 'pattern_id': pid},
                       {'start': 20.0, 'end': 50.0, 'pattern_id': pid}])
    body = _detail(app_client, pid)['addSource']
    assert (body['start'], body['end'], body['available']) == (20.0, 50.0, False)


def test_adjusted_marker_uses_the_reviewer_original_span(app_client, fp_feed):
    pid = _pattern(fp_feed)
    _markers(fp_feed, [{'start': 12.0, 'end': 30.0, 'pattern_id': pid, 'reviewer_verdict': 'adjust',
                        'reviewer_original_start': 5.0, 'reviewer_original_end': 35.0}])
    body = _detail(app_client, pid)['addSource']
    assert (body['start'], body['end']) == (5.0, 35.0)


def test_null_when_the_pattern_has_audio(app_client, fp_feed, fp_audio_pattern):
    _markers(fp_feed, [{'start': 12.0, 'end': 30.0, 'pattern_id': fp_audio_pattern}])
    assert _detail(app_client, fp_audio_pattern)['addSource'] is None


def test_null_without_origin_episode_or_marker(app_client, fp_feed):
    no_origin = _pattern(fp_feed, created_from_episode_id=None)
    no_marker = _pattern(fp_feed)
    _markers(fp_feed, [{'start': 12.0, 'end': 30.0, 'pattern_id': no_origin}])
    assert _detail(app_client, no_origin)['addSource'] is None
    assert _detail(app_client, no_marker)['addSource'] is None


def test_global_pattern_origin_resolves_its_feed_through_the_episode(app_client, fp_feed, fp_original):
    pid = _pattern(fp_feed, scope='global', podcast_id=None)
    _markers(fp_feed, [{'start': 12.0, 'end': 30.0, 'pattern_id': pid}])
    assert _detail(app_client, pid)['addSource'] == {
        'podcastSlug': SLUG, 'episodeId': EPISODE, 'start': 12.0, 'end': 30.0, 'available': True}


OTHER = 'b2c3d4e5f6a1'


def _other_episode(db, processed_at, *, markers, pid, retained=True, correction='confirm', episode=OTHER):
    """A second episode of the feed holding the pattern's marker and a correction of it."""
    db.upsert_episode(slug=SLUG, episode_id=episode, original_url='https://example.com/o.mp3',
                      title='Episode Two', original_duration=300.0, status='processed')
    conn = db.get_connection()
    conn.execute("UPDATE episodes SET processed_at = ?, original_file = ? WHERE episode_id = ?",
                 (processed_at, 'o.mp3' if retained else None, episode))
    conn.commit()
    db.save_episode_details(SLUG, episode, ad_markers=markers)
    db.create_pattern_correction(correction, pattern_id=pid, episode_id=episode,
                                 podcast_id=db.get_podcast_by_slug(SLUG)['id'])


@pytest.fixture
def other_original(fp_feed):
    from api import get_storage
    path = get_storage().get_original_path(SLUG, OTHER)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b'ID3')
    yield path
    path.unlink(missing_ok=True)


def test_widens_to_another_retained_episode_with_a_marker(app_client, fp_feed, other_original):
    pid = _pattern(fp_feed)
    _other_episode(fp_feed, '2026-02-01T00:00:00Z', pid=pid,
                   markers=[{'start': 70.0, 'end': 95.0, 'pattern_id': pid}])
    assert _detail(app_client, pid)['addSource'] == {
        'podcastSlug': SLUG, 'episodeId': OTHER, 'start': 70.0, 'end': 95.0, 'available': True}


def test_widens_for_a_pattern_without_a_podcast(app_client, fp_feed, other_original):
    pid = _pattern(fp_feed, scope='global', podcast_id=None, created_from_episode_id=None)
    _other_episode(fp_feed, '2026-02-01T00:00:00Z', pid=pid,
                   markers=[{'start': 70.0, 'end': 95.0, 'pattern_id': pid}])
    assert _detail(app_client, pid)['addSource']['episodeId'] == OTHER


def test_retained_origin_is_preferred(app_client, fp_feed, fp_original, other_original):
    pid = _pattern(fp_feed)
    _markers(fp_feed, [{'start': 50.0, 'end': 80.0, 'pattern_id': pid}])
    _other_episode(fp_feed, '2026-02-01T00:00:00Z', pid=pid,
                   markers=[{'start': 70.0, 'end': 95.0, 'pattern_id': pid}])
    assert _detail(app_client, pid)['addSource']['episodeId'] == EPISODE


def test_retained_episode_beats_an_expired_origin(app_client, fp_feed, other_original):
    pid = _pattern(fp_feed)
    _markers(fp_feed, [{'start': 50.0, 'end': 80.0, 'pattern_id': pid}])
    _other_episode(fp_feed, '2026-02-01T00:00:00Z', pid=pid,
                   markers=[{'start': 70.0, 'end': 95.0, 'pattern_id': pid}])
    body = _detail(app_client, pid)['addSource']
    assert (body['episodeId'], body['available']) == (OTHER, True)


@pytest.mark.parametrize('kw, marker_offset', [
    ({}, 1),
    ({'correction': 'false_positive'}, 0),
    ({'retained': False}, 0),
])
def test_skips_other_markers_expired_originals_and_false_positives(
        app_client, fp_feed, other_original, kw, marker_offset):
    pid = _pattern(fp_feed, created_from_episode_id=None)
    _other_episode(fp_feed, '2026-02-01T00:00:00Z', pid=pid, **kw,
                   markers=[{'start': 1.0, 'end': 9.0, 'pattern_id': pid + marker_offset}])
    assert _detail(app_client, pid)['addSource'] is None


def test_checks_only_the_newest_episodes(app_client, fp_feed):
    pid = _pattern(fp_feed, created_from_episode_id=None)
    for n in range(7):
        _other_episode(fp_feed, f'2026-02-0{n + 1}T00:00:00Z', pid=pid, episode=f'c{n}d4e5f6a1b2',
                       markers=[{'start': 1.0, 'end': 9.0, 'pattern_id': pid}] if n == 0 else [])
    found = fp_feed.get_pattern_correction_episodes(pid, 5)
    assert [e for _, e in found] == [f'c{n}d4e5f6a1b2' for n in (6, 5, 4, 3, 2)]


def test_correction_route_uses_the_pattern_index(fp_feed):
    from database.patterns import CORRECTION_EPISODES_SQL
    plan = ' '.join(row[3] for row in fp_feed.get_connection().execute(
        'EXPLAIN QUERY PLAN ' + CORRECTION_EPISODES_SQL, (1, 5)))
    assert 'idx_corrections_pattern' in plan


def test_rejected_and_uncut_markers_are_not_offered(app_client, fp_feed, other_original):
    pid = _pattern(fp_feed, created_from_episode_id=None)
    _other_episode(fp_feed, '2026-02-01T00:00:00Z', pid=pid, markers=[
        {'start': 1.0, 'end': 9.0, 'pattern_id': pid, 'validation': {'decision': 'REJECT'}},
        {'start': 11.0, 'end': 19.0, 'pattern_id': pid, 'was_cut': False}])
    assert _detail(app_client, pid)['addSource'] is None


def test_rejected_marker_in_the_origin_episode_is_not_offered(app_client, fp_feed, fp_original):
    pid = _pattern(fp_feed)
    _markers(fp_feed, [{'start': 50.0, 'end': 80.0, 'pattern_id': pid, 'validation': {'decision': 'REJECT'}}])
    assert _detail(app_client, pid)['addSource'] is None


def test_held_marker_is_offered(app_client, fp_feed, fp_original):
    pid = _pattern(fp_feed)
    _markers(fp_feed, [{'start': 50.0, 'end': 80.0, 'pattern_id': pid, 'held_for_review': True, 'was_cut': False}])
    assert _detail(app_client, pid)['addSource']['start'] == 50.0


def test_episode_with_a_false_positive_for_the_pattern_is_excluded(app_client, fp_feed, other_original):
    pid = _pattern(fp_feed, created_from_episode_id=None)
    _other_episode(fp_feed, '2026-02-01T00:00:00Z', pid=pid,
                   markers=[{'start': 1.0, 'end': 9.0, 'pattern_id': pid}])
    fp_feed.create_pattern_correction('false_positive', pattern_id=pid, episode_id=OTHER,
                                      podcast_id=fp_feed.get_podcast_by_slug(SLUG)['id'])
    assert _detail(app_client, pid)['addSource'] is None


def test_legacy_correction_without_a_podcast_id_still_finds_its_episode(app_client, fp_feed, other_original):
    pid = _pattern(fp_feed, created_from_episode_id=None)
    _other_episode(fp_feed, '2026-02-01T00:00:00Z', pid=pid,
                   markers=[{'start': 1.0, 'end': 9.0, 'pattern_id': pid}])
    conn = fp_feed.get_connection()
    conn.execute("UPDATE pattern_corrections SET podcast_id = NULL WHERE pattern_id = ?", (pid,))
    conn.commit()
    assert _detail(app_client, pid)['addSource']['episodeId'] == OTHER


def _feed_episode(db, slug, episode, processed_at, markers, *, network=None, retained=True, on_disk=True):
    """An episode of another feed that holds markers; ids may repeat across feeds."""
    from api import get_storage
    if db.get_podcast_by_slug(slug) is None:
        db.create_podcast(slug, f'https://example.com/{slug}.xml', slug)
    if network:
        db.get_connection().execute("UPDATE podcasts SET network_id = ? WHERE slug = ?", (network, slug))
    db.upsert_episode(slug=slug, episode_id=episode, original_url='https://example.com/x.mp3',
                      title='Episode', original_duration=300.0, status='processed')
    conn = db.get_connection()
    conn.execute("UPDATE episodes SET processed_at = ?, original_file = ? WHERE episode_id = ? AND podcast_id = "
                 "(SELECT id FROM podcasts WHERE slug = ?)", (processed_at, 'x.mp3' if retained else None, episode, slug))
    conn.commit()
    db.save_episode_details(slug, episode, ad_markers=markers)
    path = get_storage().get_original_path(slug, episode)
    if retained and on_disk:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b'ID3')
    return path


@pytest.fixture(autouse=True)
def drop_unscoped_patterns(fp_feed):
    """Global and network patterns outlive the feed, so remove them for the next test file."""
    yield
    conn = fp_feed.get_connection()
    conn.execute("DELETE FROM ad_patterns WHERE scope IN ('global', 'network') AND text_template IN (?, ?)",
                 (TEMPLATE, AD_TEXT))
    conn.commit()


@pytest.fixture
def cleanup_paths(fp_feed):
    from api import get_storage
    paths = []
    yield paths
    for slug, episode in paths:
        get_storage().get_original_path(slug, episode).unlink(missing_ok=True)
    for slug in ('other-podcast', 'net-podcast'):
        if fp_feed.get_podcast_by_slug(slug):
            fp_feed.delete_podcast(slug)


def test_text_match_marker_without_corrections_is_offered(app_client, fp_feed, cleanup_paths):
    pid = _pattern(fp_feed, scope='global', podcast_id=None, created_from_episode_id=None)
    cleanup_paths.append((SLUG, OTHER))
    _feed_episode(fp_feed, SLUG, OTHER, '2026-02-01T00:00:00Z', [{'start': 70.0, 'end': 95.0, 'pattern_id': pid}])
    assert _detail(app_client, pid)['addSource'] == {
        'podcastSlug': SLUG, 'episodeId': OTHER, 'start': 70.0, 'end': 95.0, 'available': True}


def test_global_pattern_uses_a_marker_in_any_feed_newest_first(app_client, fp_feed, cleanup_paths):
    pid = _pattern(fp_feed, scope='global', podcast_id=None, created_from_episode_id=None)
    cleanup_paths.extend([(SLUG, OTHER), ('other-podcast', 'c3d4e5f6a1b2')])
    marker = [{'start': 70.0, 'end': 95.0, 'pattern_id': pid}]
    _feed_episode(fp_feed, SLUG, OTHER, '2026-02-01T00:00:00Z', marker)
    _feed_episode(fp_feed, 'other-podcast', 'c3d4e5f6a1b2', '2026-03-01T00:00:00Z', marker)
    body = _detail(app_client, pid)['addSource']
    assert (body['podcastSlug'], body['episodeId']) == ('other-podcast', 'c3d4e5f6a1b2')


def test_podcast_scope_ignores_markers_of_other_feeds(app_client, fp_feed, cleanup_paths):
    pid = _pattern(fp_feed, created_from_episode_id=None)
    cleanup_paths.append(('other-podcast', 'c3d4e5f6a1b2'))
    _feed_episode(fp_feed, 'other-podcast', 'c3d4e5f6a1b2', '2026-02-01T00:00:00Z',
                  [{'start': 70.0, 'end': 95.0, 'pattern_id': pid}])
    assert _detail(app_client, pid)['addSource'] is None


def test_network_scope_uses_only_feeds_of_its_network(app_client, fp_feed, cleanup_paths):
    pid = _pattern(fp_feed, scope='network', podcast_id=None, network_id='Acme Network', created_from_episode_id=None)
    cleanup_paths.extend([('other-podcast', 'c3d4e5f6a1b2'), ('net-podcast', 'd4e5f6a1b2c3')])
    marker = [{'start': 70.0, 'end': 95.0, 'pattern_id': pid}]
    _feed_episode(fp_feed, 'net-podcast', 'd4e5f6a1b2c3', '2026-02-01T00:00:00Z', marker, network='Acme Network')
    _feed_episode(fp_feed, 'other-podcast', 'c3d4e5f6a1b2', '2026-03-01T00:00:00Z', marker, network='Beta Network')
    assert _detail(app_client, pid)['addSource']['podcastSlug'] == 'net-podcast'


def test_marker_episode_with_a_rejected_marker_or_false_positive_is_skipped(app_client, fp_feed, cleanup_paths):
    pid = _pattern(fp_feed, scope='global', podcast_id=None, created_from_episode_id=None)
    cleanup_paths.extend([(SLUG, OTHER), ('other-podcast', 'c3d4e5f6a1b2')])
    _feed_episode(fp_feed, SLUG, OTHER, '2026-02-01T00:00:00Z',
                  [{'start': 70.0, 'end': 95.0, 'pattern_id': pid, 'validation': {'decision': 'REJECT'}}])
    _feed_episode(fp_feed, 'other-podcast', 'c3d4e5f6a1b2', '2026-03-01T00:00:00Z',
                  [{'start': 70.0, 'end': 95.0, 'pattern_id': pid}])
    fp_feed.create_pattern_correction('false_positive', pattern_id=pid, episode_id='c3d4e5f6a1b2',
                                      podcast_id=fp_feed.get_podcast_by_slug('other-podcast')['id'])
    assert _detail(app_client, pid)['addSource'] is None


def test_only_an_expired_marker_episode_is_offered_unavailable(app_client, fp_feed, cleanup_paths):
    pid = _pattern(fp_feed, scope='global', podcast_id=None, created_from_episode_id=None)
    _feed_episode(fp_feed, SLUG, OTHER, '2026-02-01T00:00:00Z',
                  [{'start': 70.0, 'end': 95.0, 'pattern_id': pid}], on_disk=False)
    body = _detail(app_client, pid)['addSource']
    assert (body['episodeId'], body['available']) == (OTHER, False)


def test_marker_search_opens_at_most_the_cap(app_client, fp_feed, cleanup_paths):
    from api.patterns_audio import ADD_SOURCE_EPISODES
    pid = _pattern(fp_feed, scope='global', podcast_id=None, created_from_episode_id=None)
    rejected = [{'start': 1.0, 'end': 9.0, 'pattern_id': pid, 'validation': {'decision': 'REJECT'}}]
    for n in range(ADD_SOURCE_EPISODES):
        cleanup_paths.append((SLUG, f'e{n}d4e5f6a1b2'))
        _feed_episode(fp_feed, SLUG, f'e{n}d4e5f6a1b2', f'2026-03-0{n + 2}T00:00:00Z', rejected)
    cleanup_paths.append((SLUG, OTHER))
    _feed_episode(fp_feed, SLUG, OTHER, '2026-02-01T00:00:00Z', [{'start': 70.0, 'end': 95.0, 'pattern_id': pid}])
    pattern = fp_feed.get_ad_pattern_by_id(pid)
    assert len(fp_feed.get_pattern_marker_episodes(pattern, ADD_SOURCE_EPISODES)) == ADD_SOURCE_EPISODES
    assert _detail(app_client, pid)['addSource'] is None


def test_marker_prefilter_does_not_match_a_longer_pattern_id(fp_feed, cleanup_paths):
    pid = _pattern(fp_feed, scope='global', podcast_id=None, created_from_episode_id=None)
    cleanup_paths.append((SLUG, OTHER))
    _feed_episode(fp_feed, SLUG, OTHER, '2026-02-01T00:00:00Z',
                  [{'start': 70.0, 'end': 95.0, 'pattern_id': pid * 10 + 5}])
    assert fp_feed.get_pattern_marker_episodes(fp_feed.get_ad_pattern_by_id(pid), 5) == []


def test_origin_episode_id_shared_by_two_feeds_picks_the_one_holding_the_marker(app_client, fp_feed, cleanup_paths):
    pid = _pattern(fp_feed, scope='global', podcast_id=None)
    cleanup_paths.append(('other-podcast', EPISODE))
    _feed_episode(fp_feed, SLUG, EPISODE, '2026-02-01T00:00:00Z', [], retained=False)
    _feed_episode(fp_feed, 'other-podcast', EPISODE, '2026-01-01T00:00:00Z',
                  [{'start': 70.0, 'end': 95.0, 'pattern_id': pid}])
    body = _detail(app_client, pid)['addSource']
    assert (body['podcastSlug'], body['episodeId'], body['available']) == ('other-podcast', EPISODE, True)


def test_rebuild_route_accepts_a_text_match_marker_span(app_client, fp_feed, cleanup_paths, monkeypatch):
    from audio_fingerprinter import AudioFingerprint, AudioFingerprinter
    monkeypatch.setattr(AudioFingerprinter, '_find_fpcalc', lambda self: '/usr/bin/fpcalc')
    monkeypatch.setattr(AudioFingerprinter, 'generate_fingerprint',
                        lambda self, path, start=0, duration=None: AudioFingerprint(fingerprint='AQAA1', duration=duration))
    pid = _pattern(fp_feed, scope='global', podcast_id=None, created_from_episode_id=None)
    cleanup_paths.append(('other-podcast', 'c3d4e5f6a1b2'))
    _feed_episode(fp_feed, 'other-podcast', 'c3d4e5f6a1b2', '2026-02-01T00:00:00Z',
                  [{'start': 70.0, 'end': 95.0, 'pattern_id': pid}])
    src = _detail(app_client, pid)['addSource']
    _rebuild(app_client, pid, src)


def _break(pid, members, **kw):
    """A merged break led by another pattern, with members naming this one."""
    return {'start': 100.0, 'end': 300.0, 'pattern_id': pid + 1000, 'was_cut': True,
            'merged_member_spans': members, **kw}


def _member(pid, start, end, stage='text_pattern'):
    return {'start': start, 'end': end, 'stage': stage, 'pattern_id': pid}


def test_member_of_a_merged_marker_gives_its_own_span(app_client, fp_feed, fp_original):
    pid = _pattern(fp_feed)
    _markers(fp_feed, [_break(pid, [_member(pid, 150.0, 200.0)])])
    assert _detail(app_client, pid)['addSource'] == {
        'podcastSlug': SLUG, 'episodeId': EPISODE, 'start': 150.0, 'end': 200.0, 'available': True}


@pytest.mark.parametrize('extra', [{'validation': {'decision': 'REJECT'}}, {'was_cut': False}])
def test_member_of_a_rejected_or_uncut_parent_is_not_offered(app_client, fp_feed, fp_original, extra):
    pid = _pattern(fp_feed)
    _markers(fp_feed, [_break(pid, [_member(pid, 150.0, 200.0)], **extra)])
    assert _detail(app_client, pid)['addSource'] is None


def test_member_is_clipped_to_the_displayed_span_of_an_adjusted_parent(app_client, fp_feed, fp_original):
    pid = _pattern(fp_feed)
    _markers(fp_feed, [_break(pid, [_member(pid, 80.0, 150.0)], reviewer_verdict='adjust',
                              reviewer_original_start=100.0, reviewer_original_end=250.0)])
    body = _detail(app_client, pid)['addSource']
    assert (body['start'], body['end']) == (100.0, 150.0)


def test_member_outside_the_displayed_span_is_skipped(app_client, fp_feed, fp_original):
    pid = _pattern(fp_feed)
    _markers(fp_feed, [_break(pid, [_member(pid, 310.0, 350.0)])])
    assert _detail(app_client, pid)['addSource'] is None


def test_earliest_of_a_top_level_marker_and_a_member_wins(app_client, fp_feed, fp_original):
    pid = _pattern(fp_feed)
    _markers(fp_feed, [{'start': 400.0, 'end': 430.0, 'pattern_id': pid},
                       _break(pid, [_member(pid, 150.0, 200.0, 'fingerprint')])])
    assert _detail(app_client, pid)['addSource']['start'] == 150.0


def test_member_without_a_pattern_id_is_ignored(app_client, fp_feed, fp_original):
    pid = _pattern(fp_feed)
    _markers(fp_feed, [_break(pid, [{'start': 150.0, 'end': 200.0, 'stage': 'claude'}])])
    assert _detail(app_client, pid)['addSource'] is None


def test_rebuild_from_a_member_span_records_that_source(app_client, fp_feed, fp_original, stub_fingerprinting):
    pid = _pattern(fp_feed)
    _markers(fp_feed, [_break(pid, [_member(pid, 150.0, 200.0)])])
    src = _detail(app_client, pid)['addSource']
    _rebuild(app_client, pid, src)
    row = fp_feed.get_audio_fingerprint(pid, with_blob=False)
    assert (row['source_episode_id'], row['source_start'], row['source_end']) == (EPISODE, 150.0, 200.0)


FILLER_WORDS = ('garden weather recipe train holiday coffee museum bicycle market winter river novel cinema '
                'orchard harbor ticket violin summer lantern meadow compass').split()
AD_SENTENCES = [
    TEMPLATE,
    'Acme handles every form, every deduction and every deadline so you never have to guess.',
    'Answer a few simple questions and Acme fills in the rest of your return for you right away.',
    'Thousands of people switched to Acme this year and saved hours of paperwork each week.',
    'Go to acme.com slash taxes today and use the promo code SAVE to get twenty percent off.',
]
AD_TEXT = ' '.join(AD_SENTENCES)
SHORT_AD_TEXT = ' '.join(AD_SENTENCES[:3])
SEGMENT_S = 3.0


def _text_pattern(db, **kw):
    """A pattern with the ad text and no origin episode."""
    return _pattern(db, **{'created_from_episode_id': None, 'text_template': AD_TEXT, **kw})


def _transcript(db, slug, episode, ad_at=60.0, ad_text=AD_TEXT, total=240.0, drop_head=0, drop_tail=0, with_ad=True,
                echo_closing=False):
    """Store 3 s segments of unrelated filler with the ad words from ad_at; returns the ad's (start, end).

    drop_head and drop_tail blank that many ad segments at its start and end; echo_closing repeats the
    template's closing phrase so it ends 10 s before the ad.
    """
    words = ad_text.split()
    chunks = [' '.join(words[i:i + 5]) for i in range(0, len(words), 5)]
    ad_end = ad_at + SEGMENT_S * len(chunks)
    segments, t, n = [], 0.0, 0
    while t < total:
        if with_ad and ad_at <= t < ad_end:
            text = chunks[round((t - ad_at) / SEGMENT_S)]
        else:
            text = ' '.join(FILLER_WORDS[(n + k * 7) % len(FILLER_WORDS)] for k in range(8))
        segments.append({'start': t, 'end': t + SEGMENT_S, 'text': text})
        t, n = t + SEGMENT_S, n + 1
    if echo_closing:
        closing = _extract_outro_phrase(ad_text).split()
        echo = [' '.join(closing[i:i + 5]) for i in range(0, len(closing), 5)]
        first = round(ad_at / SEGMENT_S) - 3 - len(echo)
        for k, text in enumerate(echo):
            segments[first + k]['text'] = text
        # The read's own closing is slightly garbled, so the exact echo scores higher than it
        garbled = segments[round(ad_at / SEGMENT_S) + len(chunks) - 3]
        garbled['text'] = 'garbled ' + garbled['text'].split(' ', 1)[1]
    ad_rows = [i for i, seg in enumerate(segments) if ad_at <= seg['start'] < ad_end]
    for i in ad_rows[:drop_head] + ad_rows[len(ad_rows) - drop_tail:]:
        segments[i]['text'] = 'unrelated filler words about something else entirely here'
    conn = db.get_connection()
    row = conn.execute("SELECT e.id FROM episodes e JOIN podcasts p ON p.id = e.podcast_id "
                       "WHERE p.slug = ? AND e.episode_id = ?", (slug, episode)).fetchone()
    conn.execute("INSERT OR IGNORE INTO episode_details (episode_id) VALUES (?)", (row['id'],))
    conn.execute("UPDATE episode_details SET original_segments_json = ? WHERE episode_id = ?",
                 (json.dumps(segments), row['id']))
    conn.commit()
    return ad_at, ad_end


@pytest.mark.parametrize('ad_text, ad_at', [
    (AD_TEXT, 0.0), (AD_TEXT, 60.0), (AD_TEXT, 180.0),
    (SHORT_AD_TEXT, 0.0), (SHORT_AD_TEXT, 60.0), (SHORT_AD_TEXT, 200.0),
])
def test_transcript_search_offers_the_span_of_the_pattern_text(app_client, fp_feed, fp_original, ad_text, ad_at):
    pid = _text_pattern(fp_feed, text_template=ad_text)
    start, end = _transcript(fp_feed, SLUG, EPISODE, ad_at=ad_at, ad_text=ad_text)
    body = _detail(app_client, pid)['addSource']
    assert (body['podcastSlug'], body['episodeId'], body['available']) == (SLUG, EPISODE, True)
    assert abs(body['start'] - start) <= 2.0 and abs(body['end'] - end) <= 2.0


def test_closing_phrase_before_the_ad_does_not_end_the_span_early(app_client, fp_feed, fp_original):
    pid = _text_pattern(fp_feed)
    start, end = _transcript(fp_feed, SLUG, EPISODE, ad_at=99.0, echo_closing=True)
    body = _detail(app_client, pid)['addSource']
    assert abs(body['start'] - start) <= 2.0 and abs(body['end'] - end) <= 2.0


def test_closing_phrase_only_before_the_opening_is_not_offered(app_client, fp_feed, fp_original):
    pid = _text_pattern(fp_feed)
    _transcript(fp_feed, SLUG, EPISODE, ad_at=99.0, echo_closing=True, drop_tail=9)
    assert _detail(app_client, pid)['addSource'] is None


def test_zero_average_duration_means_no_known_length(app_client, fp_feed, fp_original):
    pid = _text_pattern(fp_feed)
    fp_feed.get_connection().execute("UPDATE ad_patterns SET avg_duration = 0 WHERE id = ?", (pid,))
    fp_feed.get_connection().commit()
    _transcript(fp_feed, SLUG, EPISODE)
    assert _detail(app_client, pid)['addSource']['available'] is True


def test_template_without_an_alignable_opening_is_not_offered(app_client, fp_feed, fp_original):
    pid = _text_pattern(fp_feed)
    _transcript(fp_feed, SLUG, EPISODE, drop_head=5)
    assert _detail(app_client, pid)['addSource'] is None


def test_span_far_from_the_known_ad_length_is_not_offered(app_client, fp_feed, fp_original):
    pid = _text_pattern(fp_feed)
    fp_feed.get_connection().execute("UPDATE ad_patterns SET avg_duration = 10 WHERE id = ?", (pid,))
    fp_feed.get_connection().commit()
    _transcript(fp_feed, SLUG, EPISODE)
    assert _detail(app_client, pid)['addSource'] is None


def test_span_under_half_the_known_ad_length_is_not_offered(app_client, fp_feed, fp_original):
    # The 51 s read is too short a source for a pattern whose ads average 150 s.
    pid = _text_pattern(fp_feed)
    fp_feed.get_connection().execute("UPDATE ad_patterns SET avg_duration = 150 WHERE id = ?", (pid,))
    fp_feed.get_connection().commit()
    start, end = _transcript(fp_feed, SLUG, EPISODE)
    assert end - start == 51.0
    assert _detail(app_client, pid)['addSource'] is None


def test_marker_source_wins_over_the_transcript(app_client, fp_feed, fp_original):
    pid = _pattern(fp_feed, text_template=AD_TEXT)
    _transcript(fp_feed, SLUG, EPISODE)
    _markers(fp_feed, [{'start': 20.0, 'end': 40.0, 'pattern_id': pid}])
    body = _detail(app_client, pid)['addSource']
    assert (body['start'], body['end']) == (20.0, 40.0)


def test_transcript_beats_an_expired_marker_source(app_client, fp_feed, other_original):
    pid = _text_pattern(fp_feed)
    _markers(fp_feed, [{'start': 20.0, 'end': 40.0, 'pattern_id': pid}])
    _other_episode(fp_feed, '2026-02-01T00:00:00Z', pid=pid, markers=[])
    _transcript(fp_feed, SLUG, OTHER)
    body = _detail(app_client, pid)['addSource']
    assert (body['episodeId'], body['available']) == (OTHER, True)


def test_expired_marker_source_is_kept_when_the_transcript_has_nothing(app_client, fp_feed):
    pid = _pattern(fp_feed)
    _markers(fp_feed, [{'start': 20.0, 'end': 40.0, 'pattern_id': pid}])
    _transcript(fp_feed, SLUG, EPISODE, with_ad=False)
    assert _detail(app_client, pid)['addSource']['available'] is False


def test_transcript_of_another_podcast_is_not_searched(app_client, fp_feed, cleanup_paths):
    pid = _text_pattern(fp_feed)
    cleanup_paths.append(('other-podcast', 'c3d4e5f6a1b2'))
    _feed_episode(fp_feed, 'other-podcast', 'c3d4e5f6a1b2', '2026-02-01T00:00:00Z', [])
    _transcript(fp_feed, 'other-podcast', 'c3d4e5f6a1b2')
    assert _detail(app_client, pid)['addSource'] is None


def test_global_pattern_searches_the_transcript_of_any_feed(app_client, fp_feed, cleanup_paths):
    pid = _text_pattern(fp_feed, scope='global', podcast_id=None)
    cleanup_paths.append(('other-podcast', 'c3d4e5f6a1b2'))
    _feed_episode(fp_feed, 'other-podcast', 'c3d4e5f6a1b2', '2026-02-01T00:00:00Z', [])
    _transcript(fp_feed, 'other-podcast', 'c3d4e5f6a1b2')
    assert _detail(app_client, pid)['addSource']['podcastSlug'] == 'other-podcast'


def test_transcript_of_an_episode_without_a_retained_original_is_not_searched(app_client, fp_feed):
    pid = _text_pattern(fp_feed)
    _transcript(fp_feed, SLUG, EPISODE)
    assert _detail(app_client, pid)['addSource'] is None


def test_match_overlapping_a_rejected_marker_is_not_offered(app_client, fp_feed, fp_original):
    pid = _text_pattern(fp_feed)
    _transcript(fp_feed, SLUG, EPISODE)
    _markers(fp_feed, [{'start': 55.0, 'end': 75.0, 'pattern_id': pid + 1, 'validation': {'decision': 'REJECT'}}])
    assert _detail(app_client, pid)['addSource'] is None


def test_episode_with_a_false_positive_is_not_searched(app_client, fp_feed, fp_original):
    pid = _text_pattern(fp_feed)
    _transcript(fp_feed, SLUG, EPISODE)
    fp_feed.create_pattern_correction('false_positive', pattern_id=pid, episode_id=EPISODE,
                                      podcast_id=fp_feed.get_podcast_by_slug(SLUG)['id'])
    assert _detail(app_client, pid)['addSource'] is None


def test_estimated_span_is_not_offered(app_client, fp_feed, fp_original, monkeypatch):
    from text_pattern_matcher import TextMatch, TextPatternMatcher
    pid = _text_pattern(fp_feed)
    _transcript(fp_feed, SLUG, EPISODE)
    monkeypatch.setattr(TextPatternMatcher, 'find_matches', lambda self, *a, **k: [
        TextMatch(pattern_id=pid, start=60.0, end=70.0, confidence=0.9, span_estimated=True)])
    assert _detail(app_client, pid)['addSource'] is None


def test_unplaced_match_is_offered_at_the_template_aligned_span(app_client, fp_feed, fp_original, monkeypatch):
    from text_pattern_matcher import TextMatch, TextPatternMatcher
    pid = _text_pattern(fp_feed)
    start, end = _transcript(fp_feed, SLUG, EPISODE)
    # A window hull reaching 9 s into the show talk on each side of the read.
    monkeypatch.setattr(TextPatternMatcher, 'find_matches', lambda self, *a, **k: [
        TextMatch(pattern_id=pid, start=start - 9.0, end=end + 9.0, confidence=0.9,
                  match_type='content', start_unplaced=True, end_unplaced=True)])
    body = _detail(app_client, pid)['addSource']
    assert abs(body['start'] - start) <= 2.0 and abs(body['end'] - end) <= 2.0


def test_rebuild_route_accepts_a_transcript_found_span(app_client, fp_feed, fp_original, stub_fingerprinting):
    pid = _text_pattern(fp_feed)
    _transcript(fp_feed, SLUG, EPISODE)
    src = _detail(app_client, pid)['addSource']
    _rebuild(app_client, pid, src)


def _acme_pattern(db, name='Acme', aliases=None, **kw):
    """A text pattern of a sponsor, created on first use."""
    sponsor_id = (db.get_known_sponsor_by_name(name) or {}).get('id') or db.create_known_sponsor(name, aliases=aliases)
    return _text_pattern(db, sponsor_id=sponsor_id, **kw)


def _markers_of(db, episode, markers):
    db.save_episode_details(SLUG, episode, ad_markers=markers)


def _episode_id(n):
    return f'{n:02x}e4f5a6b1c2'


EPISODE_COUNT = TRANSCRIPT_SEARCH_EPISODES * 3


def _many_episodes(db, cleanup_paths, ad_episode, sponsor_episodes=None):
    """EPISODE_COUNT retained episodes, newest last-numbered; only ad_episode holds the ad.

    sponsor_episodes are the episodes whose markers name Acme (default: just the ad's).
    """
    sponsor_episodes = [ad_episode] if sponsor_episodes is None else sponsor_episodes
    for n in range(EPISODE_COUNT):
        episode = _episode_id(n)
        cleanup_paths.append((SLUG, episode))
        has_ad = n == ad_episode
        marker = [{'start': 60.0, 'end': 108.0, 'sponsor': 'Acme'}] if n in sponsor_episodes else []
        _feed_episode(db, SLUG, episode, f'2026-01-01T{n // 60:02d}:{n % 60:02d}:00Z', marker)
        _transcript(db, SLUG, episode, with_ad=has_ad)


@pytest.mark.parametrize('scope_kw', [{}, {'scope': 'global', 'podcast_id': None}])
def test_episode_naming_the_sponsor_is_searched_beyond_the_newest(
        app_client, fp_feed, cleanup_paths, scope_kw):
    pid = _acme_pattern(fp_feed, **scope_kw)
    _many_episodes(fp_feed, cleanup_paths, ad_episode=0)
    assert _detail(app_client, pid)['addSource']['episodeId'] == _episode_id(0)


def test_old_episode_without_a_sponsor_marker_is_not_reached(app_client, fp_feed, cleanup_paths):
    pid = _acme_pattern(fp_feed)
    _many_episodes(fp_feed, cleanup_paths, ad_episode=0, sponsor_episodes=[])
    assert _detail(app_client, pid)['addSource'] is None


def test_pattern_without_a_sponsor_searches_the_newest_first(app_client, fp_feed, cleanup_paths):
    pid = _text_pattern(fp_feed)
    ad_episode = EPISODE_COUNT - 3
    _many_episodes(fp_feed, cleanup_paths, ad_episode=ad_episode, sponsor_episodes=[])
    assert _detail(app_client, pid)['addSource']['episodeId'] == _episode_id(ad_episode)


def test_sponsor_episodes_use_the_marker_name_of_an_alias(app_client, fp_feed, cleanup_paths):
    pid = _acme_pattern(fp_feed, name='Acme Tax Co', aliases=['Acme'])
    _many_episodes(fp_feed, cleanup_paths, ad_episode=0)
    assert _detail(app_client, pid)['addSource']['episodeId'] == _episode_id(0)


def test_sponsor_with_more_aliases_than_the_cap_queries_the_sponsor_name_first(
        app_client, fp_feed, cleanup_paths, monkeypatch):
    from api.patterns_audio import SPONSOR_NAME_CAP
    pid = _acme_pattern(fp_feed, name='Many Alias Co', aliases=[f'Alias {n}' for n in range(SPONSOR_NAME_CAP + 4)])
    queried = []
    real = type(fp_feed).get_pattern_sponsor_episodes
    monkeypatch.setattr(type(fp_feed), 'get_pattern_sponsor_episodes',
                        lambda self, pattern, names, limit: queried.append(names) or real(self, pattern, names, limit))
    _detail(app_client, pid)
    assert len(queried[0]) == SPONSOR_NAME_CAP and queried[0][0] == 'Many Alias Co'


def test_sponsor_with_a_quote_and_non_ascii_is_found_through_the_marker_writer(fp_feed, fp_original):
    # the writer stores the lowercased name as a ref; lookups strip and lowercase the names asked for
    name = 'Acme "Tax" Caf\u00e9 50%_off'
    pid = _text_pattern(fp_feed)
    _transcript(fp_feed, SLUG, EPISODE)
    _markers(fp_feed, [{'start': 60.0, 'end': 108.0, 'sponsor': name}])
    pattern = fp_feed.get_ad_pattern_by_id(pid)
    assert fp_feed.get_pattern_sponsor_episodes(pattern, [name], 5) == [(SLUG, EPISODE)]
    assert fp_feed.get_pattern_sponsor_episodes(pattern, ['Acme'], 5) == []


def test_newest_episode_is_searched_when_many_older_ones_name_the_sponsor(app_client, fp_feed, cleanup_paths):
    pid = _acme_pattern(fp_feed)
    newest = EPISODE_COUNT - 1
    _many_episodes(fp_feed, cleanup_paths, ad_episode=newest, sponsor_episodes=range(TRANSCRIPT_SEARCH_EPISODES + 2))
    assert _detail(app_client, pid)['addSource']['episodeId'] == _episode_id(newest)


def test_fifth_sponsor_named_episode_is_searched(app_client, fp_feed, cleanup_paths):
    pid = _acme_pattern(fp_feed)
    named = TRANSCRIPT_SEARCH_EPISODES + 2
    _many_episodes(fp_feed, cleanup_paths, ad_episode=named - 5, sponsor_episodes=range(named))
    assert _detail(app_client, pid)['addSource']['episodeId'] == _episode_id(named - 5)


def test_no_sponsor_names_query_nothing(fp_feed):
    pattern = fp_feed.get_ad_pattern_by_id(_text_pattern(fp_feed))
    assert fp_feed.get_pattern_sponsor_episodes(pattern, [], 5) == []
    assert fp_feed.get_pattern_sponsor_episodes(pattern, ['  ', ''], 5) == []


def test_sponsor_name_with_surrounding_whitespace_matches_the_stripped_marker(
        app_client, fp_feed, cleanup_paths):
    pid = _acme_pattern(fp_feed, name='Spaced Co')
    fp_feed.get_connection().execute("UPDATE known_sponsors SET name = ' Spaced Co ' WHERE name = 'Spaced Co'")
    fp_feed.get_connection().commit()
    _many_episodes(fp_feed, cleanup_paths, ad_episode=0, sponsor_episodes=[])
    _markers_of(fp_feed, _episode_id(0), [{'start': 60.0, 'end': 108.0, 'sponsor': 'Spaced Co'}])
    assert _detail(app_client, pid)['addSource']['episodeId'] == _episode_id(0)
    fp_feed.get_connection().execute("UPDATE known_sponsors SET name = 'Spaced Co' WHERE name = ' Spaced Co '")
    fp_feed.get_connection().commit()


def test_pattern_id_is_found_through_the_marker_writer(fp_feed, fp_original):
    pid = _text_pattern(fp_feed)
    other = _text_pattern(fp_feed)
    pattern = fp_feed.get_ad_pattern_by_id(pid)
    _markers(fp_feed, [{'start': 60.0, 'end': 108.0, 'pattern_id': pid}])
    assert fp_feed.get_pattern_marker_episodes(pattern, 5) == [(SLUG, EPISODE)]
    _markers(fp_feed, [_break(pid, [_member(pid, 150.0, 200.0)])])
    assert fp_feed.get_pattern_marker_episodes(pattern, 5) == [(SLUG, EPISODE)]
    assert fp_feed.get_pattern_marker_episodes(fp_feed.get_ad_pattern_by_id(other), 5) == []


def test_marker_in_the_oldest_of_many_episodes_is_returned(fp_feed, cleanup_paths):
    pid = _text_pattern(fp_feed, scope='global', podcast_id=None)
    marker = [{'start': 60.0, 'end': 108.0, 'pattern_id': pid}]
    for n in range(40):
        cleanup_paths.append((SLUG, _episode_id(n)))
        _feed_episode(fp_feed, SLUG, _episode_id(n), f'2026-01-01T00:{n:02d}:00Z', marker if n == 0 else [])
    found = fp_feed.get_pattern_marker_episodes(fp_feed.get_ad_pattern_by_id(pid), 5)
    assert found == [(SLUG, _episode_id(0))]
