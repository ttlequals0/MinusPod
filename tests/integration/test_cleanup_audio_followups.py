"""Cleanup trims and splits find a source for the pattern's audio, move its duration and report the outcome."""
import logging

import pytest

from tests.integration.fingerprint_helpers import (  # noqa: E402
    EPISODE, FIRST_READ, OTHER, SECOND_TEMPLATE, SLUG, TEMPLATE, TWO_SPONSORS, csrf, seed_other_episode,
    seed_timed_transcript, seed_two_sponsor_transcript, stamp,
)
from tests.integration.cleanup_helpers import (  # noqa: E402
    OLD, source_span as _span, split as _split, suggest as _suggest, trim as _trim,
)
import pattern_cleanup  # noqa: E402  must follow the helpers, which bootstrap the data dir
from pattern_audio import FUZZY_LOCATE_MIN_CHARS, locate_template_span, own_pattern_spans  # noqa: E402
from tests.fingerprint_match_helpers import record_fingerprint_match  # noqa: E402


def _legacy_pattern(db, avg_duration=None, created_from=EPISODE, text=TWO_SPONSORS):
    pid = db.create_ad_pattern(scope='podcast', podcast_id=SLUG, text_template=text,
                               created_from_episode_id=created_from)
    db.create_audio_fingerprint(pid, OLD, 60.0)
    if avg_duration is not None:
        db.update_ad_pattern(pid, avg_duration=avg_duration)
    return pid


# A: the creating episode is the fallback source

def test_trim_of_a_legacy_fingerprint_rebuilds_from_the_creating_episode(
        fp_feed, fp_original, stub_fingerprinting):
    seed_two_sponsor_transcript(fp_feed)
    pid = _legacy_pattern(fp_feed)
    _, result = _trim(fp_feed, pid)
    assert _span(fp_feed, pid) == (SLUG, EPISODE, 40.0, 70.0)
    assert [o[1].stored for o in result['fingerprint_outcomes']] == [True]
    assert 'audio_unresolved' not in result['applied']


def test_legacy_trim_stays_unresolved_when_the_text_cannot_be_derived(
        fp_feed, fp_original, stub_fingerprinting):
    seed_timed_transcript(fp_feed, [(10.0, 70.0, 'Nothing like the pattern text appears in this episode at all.')])
    pid = _legacy_pattern(fp_feed)
    _, result = _trim(fp_feed, pid)
    assert {o[1].skipped_reason for o in result['fingerprint_outcomes']} == {'audio_turned_off'}
    assert fp_feed.get_audio_fingerprint(pid)['fingerprint'] == OLD


def test_legacy_trim_stays_unresolved_when_the_creating_episode_is_not_retained(
        fp_feed, stub_fingerprinting):
    seed_two_sponsor_transcript(fp_feed)
    pid = _legacy_pattern(fp_feed)
    _, result = _trim(fp_feed, pid)
    assert {o[1].skipped_reason for o in result['fingerprint_outcomes']} == {'audio_turned_off'}


def test_creating_episode_marker_gives_the_span_when_the_template_is_not_in_the_transcript(
        fp_feed, fp_original, stub_fingerprinting):
    filler = ' '.join(['Meanwhile the hosts talk about gardening and the weather in great detail.'] * 6)
    seed_timed_transcript(fp_feed, [(10.0, 40.0, FIRST_READ), (40.0, 70.0, filler),
                                    (70.0, 100.0, SECOND_TEMPLATE)])
    pid = _legacy_pattern(fp_feed)
    fp_feed.save_episode_details(SLUG, EPISODE, ad_markers=[
        {'start': 10.0, 'end': 100.0, 'pattern_id': pid, 'was_cut': True,
         'validation': {'decision': 'ACCEPT'}}])
    _trim(fp_feed, pid)
    assert _span(fp_feed, pid) == (SLUG, EPISODE, 70.0, 100.0)


# B: source order and tolerant child location

def test_trim_prefers_the_creating_episode_where_the_text_can_be_located(
        fp_feed, fp_original, stub_fingerprinting):
    seed_two_sponsor_transcript(fp_feed)
    seed_other_episode(fp_feed, [(10.0, 60.0, 'A different read that shares nothing with the template.')])
    pid = _legacy_pattern(fp_feed)
    fp_feed.create_audio_fingerprint(pid, OLD, 50.0, source_podcast_slug=SLUG, source_episode_id=OTHER,
                                     source_start=10.0, source_end=60.0)
    _trim(fp_feed, pid)
    assert _span(fp_feed, pid) == (SLUG, EPISODE, 40.0, 70.0)


def test_trim_keeps_the_recorded_source_when_the_creating_episode_lacks_the_text(
        fp_feed, fp_original, stub_fingerprinting):
    seed_timed_transcript(fp_feed, [(10.0, 70.0, 'Nothing like the pattern text appears in this episode at all.')])
    seed_other_episode(fp_feed, [(10.0, 40.0, FIRST_READ), (40.0, 70.0, SECOND_TEMPLATE)])
    pid = _legacy_pattern(fp_feed)
    fp_feed.create_audio_fingerprint(pid, OLD, 60.0, source_podcast_slug=SLUG, source_episode_id=OTHER,
                                     source_start=10.0, source_end=70.0)
    _trim(fp_feed, pid)
    assert _span(fp_feed, pid) == (SLUG, OTHER, 40.0, 70.0)


def test_split_of_a_match_in_another_episode_finds_children_despite_wording_changes(
        fp_feed, stub_fingerprinting):
    seed_two_sponsor_transcript(fp_feed)
    first = FIRST_READ.replace('the easy way', 'the simple way').replace('today', 'right now')
    second = SECOND_TEMPLATE.replace('better way', 'best way').replace('bonus offer today', 'bonus offer')
    seed_other_episode(fp_feed, [(100.0, 125.0, first), (125.0, 150.0, second)])
    pid = _legacy_pattern(fp_feed)
    record_fingerprint_match(fp_feed, pid, OTHER, SLUG, 100.0, 150.0, 0.9, 0.9, True, False)
    _, _, kids = _split(fp_feed, pid)
    spans = [_span(fp_feed, k) for k in kids]
    assert all(s is not None and s[:2] == (SLUG, OTHER) for s in spans)
    assert spans[0][2] == pytest.approx(100.0, abs=3) and spans[1][3] == pytest.approx(150.0, abs=3)
    assert spans[0][3] <= spans[1][2]


class _FakeDb:
    def __init__(self, transcript, templates):
        self._transcript, self._templates = transcript, templates

    def get_transcript_for_timestamps(self, slug, episode_id):
        return self._transcript

    def get_ad_patterns_by_ids(self, pattern_ids):
        return {pid: {'text_template': self._templates[pid]} for pid in pattern_ids}


def _located(lines, templates, start, end):
    transcript = '\n'.join(f'[{stamp(a)} --> {stamp(b)}] {text}' for a, b, text in lines)
    return own_pattern_spans(_FakeDb(transcript, templates), SLUG, EPISODE, list(templates), start, end,
                             None, locate=True)


def test_a_child_whose_text_is_not_in_the_span_still_gets_none():
    own = _located([(10.0, 40.0, FIRST_READ.replace('easy', 'quick')), (40.0, 70.0, 'Completely unrelated chatter here.')],
                   {1: FIRST_READ, 2: SECOND_TEMPLATE}, 10.0, 70.0)
    assert own[1] == pytest.approx((10.0, 40.0), abs=1.0) and own[2] is None


def test_fuzzy_children_stay_in_order_and_inside_the_span():
    lines = [(10.0, 40.0, FIRST_READ.replace('easy', 'quick')),
             (40.0, 70.0, SECOND_TEMPLATE.replace('better', 'finer'))]
    own = _located(lines, {1: FIRST_READ, 2: SECOND_TEMPLATE}, 20.0, 60.0)
    spans = [own[1], own[2]]
    assert all(s is None or (20.0 <= s[0] < s[1] <= 60.0) for s in spans)
    assert own[1] is not None and own[2] is not None and own[1][1] <= own[2][0]


def test_a_repeat_before_the_previous_child_is_not_taken_by_a_fuzzy_match():
    lines = [(10.0, 40.0, SECOND_TEMPLATE.replace('better', 'finer')), (40.0, 70.0, FIRST_READ)]
    own = _located(lines, {1: FIRST_READ, 2: SECOND_TEMPLATE}, 10.0, 70.0)
    assert own[1] == (40.0, 70.0) and own[2] is None


SHORT_GENERIC = 'brought to you by acme today'
NEAR_MISS = 'this one is brought to you by acme toda'


def test_a_short_template_is_not_fuzzy_located_in_the_whole_transcript(fp_feed):
    assert len(SHORT_GENERIC) < FUZZY_LOCATE_MIN_CHARS
    seed_timed_transcript(fp_feed, [(10.0, 40.0, NEAR_MISS)])
    assert locate_template_span(fp_feed, SLUG, EPISODE, SHORT_GENERIC) is None


def test_a_long_template_is_not_fuzzy_located_in_the_whole_transcript(fp_feed):
    seed_timed_transcript(fp_feed, [(10.0, 40.0, FIRST_READ.replace('easy', 'quick'))])
    assert locate_template_span(fp_feed, SLUG, EPISODE, FIRST_READ) is None


def test_an_unlocated_template_falls_through_to_the_marker_span(fp_feed, fp_original, stub_fingerprinting):
    seed_timed_transcript(fp_feed, [(10.0, 40.0, FIRST_READ.replace('easy', 'quick')), (40.0, 70.0, 'Chatter.')])
    pid = _legacy_pattern(fp_feed, text=FIRST_READ)
    fp_feed.save_episode_details(SLUG, EPISODE, ad_markers=[
        {'start': 10.0, 'end': 40.0, 'pattern_id': pid, 'was_cut': True, 'validation': {'decision': 'ACCEPT'}}])
    _trim(fp_feed, pid, text=TEMPLATE)
    slug, episode, start, end = _span(fp_feed, pid)
    assert (slug, episode) == (SLUG, EPISODE) and 10.0 <= start < end <= 40.0


def test_a_short_child_is_not_fuzzy_located_inside_a_span():
    own = _located([(10.0, 40.0, NEAR_MISS)], {1: SHORT_GENERIC}, 10.0, 40.0)
    assert own[1] is None


def test_a_short_child_is_still_found_exactly_inside_a_span():
    own = _located([(10.0, 40.0, SHORT_GENERIC), (40.0, 70.0, 'Other words.')], {1: SHORT_GENERIC}, 10.0, 70.0)
    assert own[1] == pytest.approx((10.0, 40.0), abs=1.0)


# C: a trim moves the stored duration

def _avg(db, pid):
    return db.get_ad_pattern_by_id(pid)['avg_duration']


def test_trim_rebuilt_audio_sets_the_duration_to_the_new_span(fp_feed, fp_original, stub_fingerprinting):
    seed_two_sponsor_transcript(fp_feed)
    pid = _legacy_pattern(fp_feed, avg_duration=92.0)
    _trim(fp_feed, pid)
    assert _avg(fp_feed, pid) == pytest.approx(30.0)


def test_trim_without_rebuilt_audio_scales_the_duration_by_text_length(fp_feed, stub_fingerprinting):
    pid = _legacy_pattern(fp_feed, avg_duration=92.0)
    _trim(fp_feed, pid)
    assert _avg(fp_feed, pid) == pytest.approx(92.0 * len(SECOND_TEMPLATE) / len(TWO_SPONSORS))


def test_trim_never_raises_the_duration_and_leaves_an_unset_one_unset(fp_feed, fp_original, stub_fingerprinting):
    seed_two_sponsor_transcript(fp_feed)
    short = _legacy_pattern(fp_feed, avg_duration=12.0)
    _trim(fp_feed, short)
    unset = _legacy_pattern(fp_feed)
    _trim(fp_feed, unset)
    assert _avg(fp_feed, short) == pytest.approx(12.0) and _avg(fp_feed, unset) is None


def test_undo_trim_restores_the_exact_previous_duration(fp_feed, fp_original, stub_fingerprinting):
    seed_two_sponsor_transcript(fp_feed)
    pid = _legacy_pattern(fp_feed, avg_duration=92.5)
    sid, _ = _trim(fp_feed, pid)
    assert _avg(fp_feed, pid) != 92.5
    pattern_cleanup.undo_suggestion(fp_feed, sid)
    assert _avg(fp_feed, pid) == 92.5


def test_undo_trim_is_not_refused_after_the_duration_moved_again(fp_feed, fp_original, stub_fingerprinting):
    seed_two_sponsor_transcript(fp_feed)
    pid = _legacy_pattern(fp_feed, avg_duration=92.5)
    sid, _ = _trim(fp_feed, pid)
    fp_feed.update_ad_pattern(pid, avg_duration=31.0)
    assert pattern_cleanup.undo_suggestion(fp_feed, sid)['status'] == 'undone'
    assert _avg(fp_feed, pid) == 31.0


def test_undo_trim_keeps_a_duration_set_after_an_unset_one(fp_feed, fp_original, stub_fingerprinting):
    seed_two_sponsor_transcript(fp_feed)
    pid = _legacy_pattern(fp_feed)
    sid, _ = _trim(fp_feed, pid)
    fp_feed.update_ad_pattern(pid, avg_duration=31.0)
    assert pattern_cleanup.undo_suggestion(fp_feed, sid)['status'] == 'undone'
    assert _avg(fp_feed, pid) == 31.0


def test_undo_leaves_the_duration_alone_when_the_trim_did_not_change_it(fp_feed, fp_original, stub_fingerprinting):
    seed_two_sponsor_transcript(fp_feed)
    pid = _legacy_pattern(fp_feed, avg_duration=12.0)
    sid, _ = _trim(fp_feed, pid)
    fp_feed.update_ad_pattern(pid, avg_duration=20.0)
    assert pattern_cleanup.undo_suggestion(fp_feed, sid)['status'] == 'undone'
    assert _avg(fp_feed, pid) == 20.0


def test_a_split_leaves_the_parent_duration_alone(fp_feed, fp_original, stub_fingerprinting):
    seed_two_sponsor_transcript(fp_feed)
    pid = _legacy_pattern(fp_feed, avg_duration=92.0)
    _split(fp_feed, pid)
    assert _avg(fp_feed, pid) == 92.0


# D: outcomes are logged and stored

def test_approve_logs_one_line_and_stores_the_outcomes(fp_feed, fp_original, stub_fingerprinting, caplog):
    seed_two_sponsor_transcript(fp_feed)
    pid = _legacy_pattern(fp_feed)
    with caplog.at_level(logging.INFO, logger='podcast.pattern_cleanup'):
        sid, result = _trim(fp_feed, pid)
    lines = [r.getMessage() for r in caplog.records if f'suggestion {sid}' in r.getMessage()]
    assert len(lines) == 1 and 'trim' in lines[0] and f'pattern {pid}' in lines[0] and 'stored' in lines[0]
    assert fp_feed.get_cleanup_suggestion(sid)['applied']['audio_outcomes'] == [
        {'pattern_id': pid, 'stored': True, 'reason': None}]


def test_unresolved_and_failed_outcomes_are_stored_with_their_reason(fp_feed, fp_original, stub_fingerprinting, caplog):
    seed_timed_transcript(fp_feed, [(10.0, 70.0, 'Nothing like the pattern text appears in this episode at all.')])
    pid = _legacy_pattern(fp_feed)
    with caplog.at_level(logging.INFO, logger='podcast.pattern_cleanup'):
        sid, _ = _trim(fp_feed, pid)
    assert fp_feed.get_cleanup_suggestion(sid)['applied']['audio_outcomes'] == [
        {'pattern_id': pid, 'stored': False, 'reason': 'audio_turned_off'}]
    assert any('audio_turned_off' in r.getMessage() for r in caplog.records)


def test_split_outcomes_name_every_child(fp_feed, fp_original, stub_fingerprinting):
    seed_two_sponsor_transcript(fp_feed)
    pid = _legacy_pattern(fp_feed)
    sid, _, kids = _split(fp_feed, pid)
    stored = fp_feed.get_cleanup_suggestion(sid)['applied']['audio_outcomes']
    assert [o['pattern_id'] for o in stored] == kids and all(o['stored'] for o in stored)


def test_listed_suggestions_return_the_stored_outcomes(app_client, fp_feed, fp_original, stub_fingerprinting):
    seed_two_sponsor_transcript(fp_feed)
    pid = _legacy_pattern(fp_feed)
    sid = _suggest(fp_feed, pid, 'trim', {'text': SECOND_TEMPLATE})
    app_client.post(f'/api/v1/patterns/cleanup/suggestions/{sid}/approve', headers=csrf(app_client))
    body = app_client.get('/api/v1/patterns/cleanup/suggestions?status=approved').get_json()
    item = next(s for s in body['suggestions'] if s['id'] == sid)
    assert item['applied']['audioOutcomes'] == [{'patternId': pid, 'stored': True, 'reason': None}]


def test_undo_logs_and_stores_its_outcome(fp_feed, fp_original, stub_fingerprinting, caplog):
    seed_two_sponsor_transcript(fp_feed)
    pid = _legacy_pattern(fp_feed)
    sid, _ = _trim(fp_feed, pid)
    with caplog.at_level(logging.INFO, logger='podcast.pattern_cleanup'):
        pattern_cleanup.undo_suggestion(fp_feed, sid)
    assert any(f'suggestion {sid}' in r.getMessage() and 'undo' in r.getMessage() for r in caplog.records)
    assert 'undo_audio_outcomes' in fp_feed.get_cleanup_suggestion(sid)['applied']


# F: a trim whose audio has no retained source turns the old fingerprint off

def _unretained_trim(db):
    seed_two_sponsor_transcript(db)
    pid = _legacy_pattern(db)
    sid, result = _trim(db, pid)
    assert db.get_audio_fingerprint(pid)['enabled'] == 0
    return pid, sid, result


def test_unresolved_trim_turns_the_fingerprint_off_and_keeps_it(fp_feed, stub_fingerprinting):
    pid = _legacy_pattern(fp_feed)
    seed_two_sponsor_transcript(fp_feed)
    record_fingerprint_match(fp_feed, pid, EPISODE, SLUG, 10.0, 40.0, 0.9, 0.9, True, False)
    sid, result = _trim(fp_feed, pid)
    row = fp_feed.get_audio_fingerprint(pid)
    assert row['enabled'] == 0 and row['fingerprint'] == OLD
    assert fp_feed.get_connection().execute(
        "SELECT COUNT(*) FROM audio_fingerprint_matches WHERE pattern_id = ?", (pid,)).fetchone()[0] == 1
    applied = fp_feed.get_cleanup_suggestion(sid)['applied']
    assert applied['audio_disabled'] is True
    assert applied['audio_outcomes'] == [{'pattern_id': pid, 'stored': False, 'reason': 'audio_turned_off'}]
    assert {o[1].skipped_reason for o in result['fingerprint_outcomes']} == {'audio_turned_off'}


def test_undo_turns_the_fingerprint_back_on(fp_feed, stub_fingerprinting):
    pid, sid, _ = _unretained_trim(fp_feed)
    pattern_cleanup.undo_suggestion(fp_feed, sid)
    assert fp_feed.get_audio_fingerprint(pid)['enabled'] == 1


def test_undo_clears_the_audio_disabled_record_when_it_turned_the_fingerprint_back_on(
        app_client, fp_feed, stub_fingerprinting):
    pid, sid, _ = _unretained_trim(fp_feed)
    pattern_cleanup.undo_suggestion(fp_feed, sid)
    applied = fp_feed.get_cleanup_suggestion(sid)['applied']
    assert applied['audio_disabled'] is False and applied['audio_disabled_digest'] is None
    body = app_client.get('/api/v1/patterns/cleanup/suggestions?status=undone').get_json()
    assert next(item for item in body['suggestions'] if item['id'] == sid)['applied']['audioDisabled'] is False


def test_undo_keeps_the_audio_disabled_record_when_the_fingerprint_changed(
        app_client, fp_feed, stub_fingerprinting):
    pid, sid, _ = _unretained_trim(fp_feed)
    fp_feed.create_audio_fingerprint(pid, b'AQAAnew', 30.0)
    pattern_cleanup.undo_suggestion(fp_feed, sid)
    assert fp_feed.get_audio_fingerprint(pid)['enabled'] == 0
    assert fp_feed.get_cleanup_suggestion(sid)['applied']['audio_disabled'] is True
    body = app_client.get('/api/v1/patterns/cleanup/suggestions?status=undone').get_json()
    assert next(item for item in body['suggestions'] if item['id'] == sid)['applied']['audioDisabled'] is True


def test_undo_leaves_audio_that_was_turned_back_on_alone(fp_feed, stub_fingerprinting):
    pid, sid, _ = _unretained_trim(fp_feed)
    fp_feed.set_fingerprint_enabled(pid, True)
    fp_feed.set_fingerprint_enabled(pid, False)
    fp_feed.create_audio_fingerprint(pid, b'AQAAnew', 30.0)
    result = pattern_cleanup.undo_suggestion(fp_feed, sid)
    assert result['status'] == 'undone'
    row = fp_feed.get_audio_fingerprint(pid)
    assert row['enabled'] == 0 and row['fingerprint'] == b'AQAAnew'


def test_undo_leaves_audio_that_is_already_on_alone(fp_feed, stub_fingerprinting):
    pid, sid, _ = _unretained_trim(fp_feed)
    fp_feed.set_fingerprint_enabled(pid, True)
    pattern_cleanup.undo_suggestion(fp_feed, sid)
    row = fp_feed.get_audio_fingerprint(pid)
    assert row['enabled'] == 1 and row['fingerprint'] == OLD


def test_undo_succeeds_when_the_fingerprint_was_deleted(fp_feed, stub_fingerprinting):
    pid, sid, _ = _unretained_trim(fp_feed)
    fp_feed.delete_audio_fingerprint(pid)
    assert pattern_cleanup.undo_suggestion(fp_feed, sid)['status'] == 'undone'


def test_trim_that_finds_a_source_leaves_the_fingerprint_on(fp_feed, fp_original, stub_fingerprinting):
    seed_two_sponsor_transcript(fp_feed)
    pid = _legacy_pattern(fp_feed)
    sid, _ = _trim(fp_feed, pid)
    assert fp_feed.get_audio_fingerprint(pid)['enabled'] == 1
    assert not fp_feed.get_cleanup_suggestion(sid)['applied'].get('audio_disabled')


def test_split_without_a_source_does_not_report_audio_turned_off(fp_feed, stub_fingerprinting):
    seed_two_sponsor_transcript(fp_feed)
    pid = _legacy_pattern(fp_feed)
    sid, result, _ = _split(fp_feed, pid)
    assert 'audio_disabled' not in fp_feed.get_cleanup_suggestion(sid)['applied']
    assert fp_feed.get_audio_fingerprint(pid)['enabled'] == 1


def test_listed_suggestions_return_audio_disabled(app_client, fp_feed, stub_fingerprinting):
    seed_two_sponsor_transcript(fp_feed)
    pid = _legacy_pattern(fp_feed)
    sid = _suggest(fp_feed, pid, 'trim', {'text': SECOND_TEMPLATE})
    approved = app_client.post(f'/api/v1/patterns/cleanup/suggestions/{sid}/approve', headers=csrf(app_client))
    assert approved.get_json()['fingerprintSkippedReason'] == 'audio_turned_off'
    body = app_client.get('/api/v1/patterns/cleanup/suggestions?status=approved').get_json()
    item = next(s for s in body['suggestions'] if s['id'] == sid)
    assert item['applied']['audioDisabled'] is True
    assert item['applied']['audioOutcomes'] == [{'patternId': pid, 'stored': False, 'reason': 'audio_turned_off'}]


# G: undo information is recorded before the change, so a crash in between stays undoable

class _Crash(BaseException):
    """Not an Exception, so the apply code's handlers cannot clean up as they would after a failure."""


def _fail_merge(db, monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError('store failed')
    monkeypatch.setattr(db, 'merge_cleanup_suggestion_applied', boom)


def _crash_on(db, monkeypatch, name):
    def crash(*args, **kwargs):
        raise _Crash()
    monkeypatch.setattr(db, name, crash)


def test_failed_audio_record_still_leaves_the_fingerprint_off_and_reports_it(
        fp_feed, stub_fingerprinting, monkeypatch):
    seed_two_sponsor_transcript(fp_feed)
    pid = _legacy_pattern(fp_feed)
    _fail_merge(fp_feed, monkeypatch)
    _, result = _trim(fp_feed, pid)
    assert result['status'] == 'approved'
    assert fp_feed.get_audio_fingerprint(pid)['enabled'] == 0
    assert {o[1].skipped_reason for o in result['fingerprint_outcomes']} == {'audio_turned_off'}
    assert result['applied']['audio_disabled'] is True


def test_failed_duration_record_leaves_the_duration_alone(
        fp_feed, fp_original, stub_fingerprinting, monkeypatch):
    seed_two_sponsor_transcript(fp_feed)
    pid = _legacy_pattern(fp_feed, avg_duration=92.0)
    _fail_merge(fp_feed, monkeypatch)
    _, result = _trim(fp_feed, pid)
    assert result['status'] == 'approved' and _avg(fp_feed, pid) == 92.0


def test_crash_in_the_switch_off_rolls_the_whole_trim_back(fp_feed, stub_fingerprinting, monkeypatch):
    seed_two_sponsor_transcript(fp_feed)
    pid = _legacy_pattern(fp_feed)
    sid = _suggest(fp_feed, pid, 'trim', {'text': SECOND_TEMPLATE})
    before = fp_feed.get_ad_pattern_by_id(pid)['text_template']
    with monkeypatch.context() as m:
        _crash_on(fp_feed, m, 'set_fingerprint_enabled')
        with pytest.raises(_Crash):
            pattern_cleanup.apply_suggestion(fp_feed, sid)
    assert fp_feed.get_cleanup_suggestion(sid)['status'] == 'pending'
    assert fp_feed.get_ad_pattern_by_id(pid)['text_template'] == before
    assert fp_feed.get_audio_fingerprint(pid)['enabled'] == 1


def test_crash_after_the_commit_leaves_the_fingerprint_off_and_undoable(fp_feed, stub_fingerprinting, monkeypatch):
    seed_two_sponsor_transcript(fp_feed)
    pid = _legacy_pattern(fp_feed)
    sid = _suggest(fp_feed, pid, 'trim', {'text': SECOND_TEMPLATE})
    with monkeypatch.context() as m:
        _crash_on(fp_feed, m, 'merge_cleanup_suggestion_applied')
        with pytest.raises(_Crash):
            pattern_cleanup.apply_suggestion(fp_feed, sid)
    assert fp_feed.get_cleanup_suggestion(sid)['applied']['audio_disabled'] is True
    assert fp_feed.get_audio_fingerprint(pid)['enabled'] == 0
    assert pattern_cleanup.undo_suggestion(fp_feed, sid)['status'] == 'undone'
    row = fp_feed.get_audio_fingerprint(pid)
    assert row['enabled'] == 1 and row['fingerprint'] == OLD


def test_crash_after_the_duration_record_before_the_change_is_undoable(
        fp_feed, fp_original, stub_fingerprinting, monkeypatch):
    seed_two_sponsor_transcript(fp_feed)
    pid = _legacy_pattern(fp_feed, avg_duration=92.0)
    sid = _suggest(fp_feed, pid, 'trim', {'text': SECOND_TEMPLATE})
    real = fp_feed.update_ad_pattern

    def crash_on_duration(pattern_id, **fields):
        if 'avg_duration' in fields:
            raise _Crash()
        return real(pattern_id, **fields)

    with monkeypatch.context() as m:
        m.setattr(fp_feed, 'update_ad_pattern', crash_on_duration)
        with pytest.raises(_Crash):
            pattern_cleanup.apply_suggestion(fp_feed, sid)
    assert fp_feed.get_cleanup_suggestion(sid)['applied']['fitted_avg_duration'] == pytest.approx(30.0)
    assert _avg(fp_feed, pid) == 92.0
    assert pattern_cleanup.undo_suggestion(fp_feed, sid)['status'] == 'undone'
    assert _avg(fp_feed, pid) == 92.0


def test_failed_switch_off_corrects_the_audio_record(fp_feed, stub_fingerprinting, monkeypatch):
    seed_two_sponsor_transcript(fp_feed)
    pid = _legacy_pattern(fp_feed)
    monkeypatch.setattr(fp_feed, 'set_fingerprint_enabled', lambda *a, **k: False)
    sid, result = _trim(fp_feed, pid)
    assert not result['applied'].get('audio_disabled')
    assert not fp_feed.get_cleanup_suggestion(sid)['applied'].get('audio_disabled')


def test_failed_duration_change_corrects_the_duration_record(
        fp_feed, fp_original, stub_fingerprinting, monkeypatch):
    seed_two_sponsor_transcript(fp_feed)
    pid = _legacy_pattern(fp_feed, avg_duration=92.0)
    real = fp_feed.update_ad_pattern

    def fail_on_duration(pattern_id, **fields):
        if 'avg_duration' in fields:
            raise RuntimeError('write failed')
        return real(pattern_id, **fields)

    monkeypatch.setattr(fp_feed, 'update_ad_pattern', fail_on_duration)
    sid, _ = _trim(fp_feed, pid)
    assert _avg(fp_feed, pid) == 92.0
    assert fp_feed.get_cleanup_suggestion(sid)['applied'].get('fitted_avg_duration') is None


# E: rebuild and the audio detail agree on the creating-episode source

UNLOCATABLE = 'Quantum zebras juggle seventeen purple umbrellas beneath the marble clock tower every Thursday.'


def _unmatched_transcript(db):
    seed_timed_transcript(db, [(10.0, 70.0, 'The hosts discuss gardening and the weather in great detail.'),
                               (70.0, 100.0, SECOND_TEMPLATE)])


def test_marker_fallback_honours_a_merged_member_of_another_marker(fp_feed, fp_original, stub_fingerprinting):
    _unmatched_transcript(fp_feed)
    pid = _legacy_pattern(fp_feed, text=UNLOCATABLE)
    fp_feed.save_episode_details(SLUG, EPISODE, ad_markers=[
        {'start': 10.0, 'end': 100.0, 'pattern_id': pid + 1000, 'was_cut': True,
         'validation': {'decision': 'ACCEPT'},
         'merged_member_spans': [{'pattern_id': pid, 'start': 70.0, 'end': 100.0, 'stage': 'text_pattern'}]}])
    _, result = _trim(fp_feed, pid, UNLOCATABLE[:60])
    assert (result['applied']['audio_source']['start'], result['applied']['audio_source']['end']) == (70.0, 100.0)


def test_marker_fallback_skips_a_marker_that_was_never_cut(fp_feed, fp_original, stub_fingerprinting):
    _unmatched_transcript(fp_feed)
    pid = _legacy_pattern(fp_feed, text=UNLOCATABLE)
    fp_feed.save_episode_details(SLUG, EPISODE, ad_markers=[
        {'start': 70.0, 'end': 100.0, 'pattern_id': pid, 'was_cut': False, 'validation': {'decision': 'ACCEPT'}}])
    _, result = _trim(fp_feed, pid, UNLOCATABLE[:60])
    assert result['applied']['audio_source'] is None and result['applied']['audio_unresolved'] is True


def test_legacy_audio_detail_reports_the_creating_episode_without_claiming_it_built_the_audio(
        app_client, fp_feed, fp_original):
    seed_two_sponsor_transcript(fp_feed)
    pid = _legacy_pattern(fp_feed)
    body = app_client.get(f'/api/v1/patterns/{pid}/audio').get_json()
    span = {'podcastSlug': SLUG, 'episodeId': EPISODE, 'start': 10.0, 'end': 70.0}
    assert body['available'] is True and body['source'] == span and body['editSource'] == span
    assert body['builtFrom'] is None


def test_legacy_audio_detail_is_unavailable_without_a_creating_episode_original(app_client, fp_feed):
    seed_two_sponsor_transcript(fp_feed)
    pid = _legacy_pattern(fp_feed)
    body = app_client.get(f'/api/v1/patterns/{pid}/audio').get_json()
    assert body['available'] is False and body['editSource'] is None and body['builtFrom'] is None


def test_legacy_audio_detail_ignores_a_pattern_without_a_creating_episode(app_client, fp_feed, fp_original):
    seed_two_sponsor_transcript(fp_feed)
    pid = _legacy_pattern(fp_feed, created_from=None)
    body = app_client.get(f'/api/v1/patterns/{pid}/audio').get_json()
    assert body['available'] is False and body['editSource'] is None


def test_legacy_audio_preview_resolves_the_creating_episode(fp_feed, fp_original):
    from api import get_storage
    from api.patterns_audio import resolve_audio_source
    seed_two_sponsor_transcript(fp_feed)
    pid = _legacy_pattern(fp_feed)
    source, err = resolve_audio_source(fp_feed, get_storage(), pid)
    assert err is None and (source['start'], source['end']) == (10.0, 70.0)


def test_manual_split_prefers_the_creating_episode_like_the_cleanup_split(
        app_client, fp_feed, fp_original, stub_fingerprinting):
    seed_two_sponsor_transcript(fp_feed)
    seed_other_episode(fp_feed, [(100.0, 130.0, FIRST_READ), (130.0, 160.0, SECOND_TEMPLATE)])
    pid = _legacy_pattern(fp_feed)
    fp_feed.create_audio_fingerprint(pid, OLD, 60.0, source_podcast_slug=SLUG, source_episode_id=OTHER,
                                     source_start=100.0, source_end=160.0)
    body = app_client.post(f'/api/v1/patterns/{pid}/split', headers=csrf(app_client)).get_json()
    assert [_span(fp_feed, k)[:2] for k in body['new_pattern_ids']] == [(SLUG, EPISODE)] * 2
