import json
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

import pytest

from tests.app_bootstrap import bootstrap

_test_data_dir = bootstrap('youtube_watch_test_')
from main_app.pipeline import sponsorblock as sb_stage  # noqa: E402
from youtube import watch  # noqa: E402
from youtube.settings import YouTubeSettings  # noqa: E402

NOW = datetime(2026, 10, 29, 12, 0, tzinfo=timezone.utc)
SETTINGS = YouTubeSettings(enabled=True, process_delay_minutes=60, probe_attempts=3, probe_interval_minutes=30,
                           watch_interval_hours=6, watch_max_days=7, llm_fallback=True,
                           captions_as_transcript=True, hide_private=True, transcribe_fallback=False, ytdlp_auto_update=True, ytdlp_extra_args='')
MARK = [{'UUID': 'u1', 'segment': [1, 2], 'category': 'sponsor', 'actionType': 'skip', 'votes': 1, 'locked': 0}]


def _row(state, attempts=0, published=NOW - timedelta(days=1), last_gap_minutes=30):
    return {'sb_state': state, 'sb_attempts': attempts, 'published_at': published.isoformat(),
            'created_at': published.isoformat(),
            'sb_next_check_at': (NOW - timedelta(minutes=last_gap_minutes)).isoformat()}


def test_marks_found_queues():
    out = watch.transition(_row('waiting'), SETTINGS, MARK, NOW)
    assert out['queue'] is True and out['sb_state'] == 'probing' and out['sb_next_check_at'] is None


def test_no_marks_probes_then_falls_back_to_llm():
    out = watch.transition(_row('waiting', attempts=0), SETTINGS, [], NOW)
    assert out['sb_state'] == 'probing' and out['sb_attempts'] == 1
    assert out['sb_next_check_at'] == (NOW + timedelta(minutes=30)).isoformat()
    out = watch.transition(_row('probing', attempts=2), SETTINGS, [], NOW)
    assert out['queue'] is True and out['sb_state'] == 'llm'


def test_no_marks_without_fallback_watches_until_ceiling():
    s = replace(SETTINGS, llm_fallback=False)
    out = watch.transition(_row('probing', attempts=2), s, [], NOW)
    assert out['queue'] is False and out['sb_state'] == 'watching'
    assert out['sb_next_check_at'] == (NOW + timedelta(hours=6)).isoformat()
    old = _row('watching', published=NOW - timedelta(days=8))
    out = watch.transition(old, s, [], NOW)
    assert out['queue'] is True and out['sb_state'] == 'exhausted'


def test_watching_young_episode_keeps_watching_and_marks_queue():
    out = watch.transition(_row('watching'), SETTINGS, [], NOW)
    assert out['sb_state'] == 'watching' and out['queue'] is False
    assert out['sb_next_check_at'] == (NOW + timedelta(hours=6)).isoformat()
    out = watch.transition(_row('watching'), SETTINGS, MARK, NOW)
    assert out['queue'] is True and out['sb_next_check_at'] is None


def test_zero_probe_attempts_skips_probing():
    s = replace(SETTINGS, probe_attempts=0)
    out = watch.transition(_row('waiting'), s, [], NOW)
    assert out['queue'] is True and out['sb_state'] == 'llm'


def test_ceiling_falls_back_to_created_at():
    row = _row('watching')
    row['published_at'] = None
    row['created_at'] = (NOW - timedelta(days=8)).isoformat()
    out = watch.transition(row, SETTINGS, [], NOW)
    assert out['sb_state'] == 'exhausted'


def test_passthrough_releases_every_open_state_without_marks():
    for state in ('waiting', 'probing', 'watching'):
        out = watch.transition(_row(state), SETTINGS, None, NOW, passthrough=True)
        assert out['sb_state'] == 'exhausted' and out['queue'] is True and out['sb_note'] == 'passthrough'
        assert out['sb_next_check_at'] is None and out['sb_last_error'] is None


def test_passthrough_leaves_terminal_states_alone():
    for state in ('llm', 'exhausted', 'done'):
        out = watch.transition(_row(state), SETTINGS, None, NOW, passthrough=True)
        assert out['sb_state'] == state and out['queue'] is False and 'sb_note' not in out


def test_terminal_states_never_scheduled():
    for state in ('llm', 'exhausted'):
        out = watch.transition(_row(state), SETTINGS, MARK, NOW)
        assert out['sb_next_check_at'] is None and out['queue'] is False and out['sb_state'] == state


def test_done_rows_only_get_their_next_recheck_time_from_the_state_machine():
    out = watch.transition(_row('done'), SETTINGS, True, NOW)
    assert out['sb_next_check_at'] == (NOW + timedelta(hours=6)).isoformat() and out['queue'] is False
    assert watch.transition(_row('done'), SETTINGS, True, NOW, passthrough=True)['sb_next_check_at'] is None
    assert watch.recheck_at({'published_at': None, 'created_at': None}, SETTINGS, NOW) is None


def test_error_retries_at_normal_interval_and_records():
    out = watch.transition(_row('probing', attempts=1), SETTINGS, None, NOW)
    assert out['sb_state'] == 'probing' and out['sb_attempts'] == 1
    assert out['sb_next_check_at'] == (NOW + timedelta(minutes=30)).isoformat()
    assert out['sb_last_error'] == 'SponsorBlock request failed'
    out = watch.transition(_row('watching'), SETTINGS, None, NOW)
    assert out['sb_next_check_at'] == (NOW + timedelta(hours=6)).isoformat()
    s = replace(SETTINGS, probe_interval_minutes=2000)
    out = watch.transition(_row('probing'), s, None, NOW)
    assert out['sb_next_check_at'] == (NOW + timedelta(hours=24)).isoformat()


def _tick_db(rows):
    db = MagicMock()
    db.get_setting_bool.return_value = True
    db.get_due_sponsorblock_episodes.return_value = rows
    db.auto_process_block.return_value = None
    db.get_podcast_by_slug.return_value = {'slug': 'example-podcast', 'title': 'Example', 'queue_priority': None}
    return db


def _tick_row(episode_id, state='waiting'):
    row = _row(state)
    row.update(id=7, slug='example-podcast', episode_id=episode_id, youtube_video_id='vid' + episode_id,
               original_url='https://example.com/v', title='T', description='', original_duration=100.0)
    return row


def _patch_tick(monkeypatch):
    # Rows are built relative to NOW, so the tick must read the same clock.
    monkeypatch.setattr(watch, 'utc_now', lambda: NOW)
    monkeypatch.setattr(watch.yt_settings, 'resolve_feed', lambda db, podcast, base=None: SETTINGS)
    queued = []
    monkeypatch.setattr(watch.sponsorblock, 'record_availability', lambda db: True)
    monkeypatch.setattr(watch.sponsorblock, 'availability', lambda db: (True, None))
    monkeypatch.setattr(watch, 'queue_for_processing',
                        lambda db, row, podcast: queued.append(row['episode_id']) or True)
    return queued


def test_tick_duration_mismatch_only_reschedules(monkeypatch):
    queued = _patch_tick(monkeypatch)
    monkeypatch.setattr(watch.sponsorblock, 'fetch_segments', lambda vid: MARK)
    monkeypatch.setattr(watch.sponsorblock, 'to_markers', lambda marks, dur: ([], 'duration_mismatch'))
    db = _tick_db([_tick_row('a1', state='watching')])
    watch.sponsorblock_tick(db)
    db.save_episode_details.assert_not_called()
    assert queued == []
    assert db.update_episode_sponsorblock_by_pk.call_args.kwargs['sb_next_check_at']


def test_tick_filtered_marks_count_as_no_marks_while_waiting(monkeypatch):
    queued = _patch_tick(monkeypatch)
    raw = [{'UUID': 'u2', 'segment': [5, 6], 'category': 'sponsor', 'actionType': 'skip', 'votes': -3, 'locked': 0}]
    monkeypatch.setattr(watch.sponsorblock, 'fetch_segments', lambda vid: raw)
    db = _tick_db([_tick_row('a1', state='waiting')])
    watch.sponsorblock_tick(db)
    assert queued == []
    assert db.update_episode_sponsorblock_by_pk.call_args.kwargs['sb_state'] == 'probing'


def test_tick_skips_in_flight_episodes(monkeypatch):
    queued = _patch_tick(monkeypatch)
    fetched = []
    monkeypatch.setattr(watch.sponsorblock, 'fetch_segments', lambda vid: fetched.append(vid) or MARK)
    rows = [dict(_tick_row('a1', state='waiting'), status=status) for status in ('pending', 'processing')]
    db = _tick_db(rows)
    watch.sponsorblock_tick(db)
    assert queued == [] and fetched == []
    for call in db.update_episode_sponsorblock_by_pk.call_args_list:
        assert set(call.kwargs) == {'sb_next_check_at'}
        assert timedelta(minutes=4) < datetime.fromisoformat(call.kwargs['sb_next_check_at']) - NOW < timedelta(minutes=6)


def test_tick_request_failure_stops_the_batch(monkeypatch):
    queued = _patch_tick(monkeypatch)
    fetched = []
    monkeypatch.setattr(watch.sponsorblock, 'fetch_segments', lambda vid: fetched.append(vid))
    db = _tick_db([_tick_row(f'a{i}', state='waiting') for i in range(3)])
    watch.sponsorblock_tick(db)
    assert fetched == ['vida0'] and queued == []
    calls = db.update_episode_sponsorblock_by_pk.call_args_list
    assert len(calls) == 3
    for call in calls[1:]:
        assert call.kwargs['sb_last_error'] == 'SponsorBlock request failed' and call.kwargs['sb_next_check_at']


def test_tick_persists_state_with_a_check_time_before_queueing(monkeypatch):
    _patch_tick(monkeypatch)
    order = []
    db = _tick_db([_tick_row('a1', state='waiting')])
    db.update_episode_sponsorblock_by_pk.side_effect = lambda pk, **f: order.append(('write', f))
    monkeypatch.setattr(watch, 'queue_for_processing', lambda *a, **k: order.append(('queue', None)) or True)
    monkeypatch.setattr(watch.sponsorblock, 'fetch_segments', lambda vid: MARK)
    watch.sponsorblock_tick(db)
    assert [kind for kind, _ in order] == ['write', 'queue', 'write']
    assert order[0][1]['sb_state'] == 'probing' and order[0][1]['sb_next_check_at']
    assert order[2][1] == {'sb_next_check_at': None}


def test_tick_row_failure_does_not_abort_batch(monkeypatch):
    queued = _patch_tick(monkeypatch)

    def fetch(vid):
        if vid == 'vida1':
            raise RuntimeError('boom')
        return MARK

    monkeypatch.setattr(watch.sponsorblock, 'fetch_segments', fetch)
    db = _tick_db([_tick_row('a1', state='waiting'), _tick_row('a2', state='waiting')])
    watch.sponsorblock_tick(db)
    assert queued == ['a2']


def test_tick_disabled_does_nothing():
    db = _tick_db([])
    db.get_setting_bool.return_value = False
    watch.sponsorblock_tick(db)
    db.get_due_sponsorblock_episodes.assert_not_called()


def test_tick_queue_failure_keeps_state_and_retries_soon(monkeypatch):
    _patch_tick(monkeypatch)

    def boom(db, row, podcast):
        raise RuntimeError('queue down')

    monkeypatch.setattr(watch, 'queue_for_processing', boom)
    monkeypatch.setattr(watch.sponsorblock, 'fetch_segments', lambda vid: MARK)
    db = _tick_db([_tick_row('a1', state='waiting')])
    watch.sponsorblock_tick(db)
    calls = db.update_episode_sponsorblock_by_pk.call_args_list
    assert calls[1].kwargs['sb_state'] == 'waiting'
    fields = calls[-1].kwargs
    assert 'sb_state' not in fields and fields['sb_last_error'] == 'RuntimeError'
    due = datetime.fromisoformat(fields['sb_next_check_at'])
    assert timedelta(minutes=4) < due - NOW < timedelta(minutes=6)


def test_tick_known_duration_mismatch_counts_as_no_marks(monkeypatch):
    queued = _patch_tick(monkeypatch)
    raw = [dict(MARK[0], videoDuration=500)]
    monkeypatch.setattr(watch.sponsorblock, 'fetch_segments', lambda vid: raw)
    db = _tick_db([dict(_tick_row('a1', state='probing'), sb_attempts=1)])
    watch.sponsorblock_tick(db)
    assert queued == []
    fields = db.update_episode_sponsorblock_by_pk.call_args.kwargs
    assert fields['sb_attempts'] == 2 and fields['sb_state'] == 'probing' and fields['sb_next_check_at']


def test_tick_passthrough_queue_failure_restores_state_and_note(monkeypatch):
    _patch_tick(monkeypatch)

    def boom(db, row, podcast):
        raise RuntimeError('queue down')

    monkeypatch.setattr(watch, 'queue_for_processing', boom)
    db = _tick_db([dict(_tick_row('a1', state='waiting'), passthrough_enabled=1, sb_note=None)])
    watch.sponsorblock_tick(db)
    restore = [c.kwargs for c in db.update_episode_sponsorblock_by_pk.call_args_list if 'sb_state' in c.kwargs][1]
    assert restore['sb_state'] == 'waiting' and restore['sb_note'] is None


def test_tick_returns_early_when_sponsorblock_is_unreachable(monkeypatch):
    queued = _patch_tick(monkeypatch)
    monkeypatch.setattr(watch.sponsorblock, 'availability', lambda db: (False, None))
    monkeypatch.setattr(watch.sponsorblock, 'record_availability', lambda db: False)
    fetched = []
    monkeypatch.setattr(watch.sponsorblock, 'fetch_segments', lambda vid: fetched.append(vid) or MARK)
    db = _tick_db([_tick_row('a1', state='waiting')])
    watch.sponsorblock_tick(db)
    assert fetched == [] and queued == []
    db.update_episode_sponsorblock_by_pk.assert_not_called()


def _probe_calls(monkeypatch, stored, verdict, rows):
    _patch_tick(monkeypatch)
    probes = []
    monkeypatch.setattr(watch.sponsorblock, 'availability', lambda db: (stored, None))
    monkeypatch.setattr(watch.sponsorblock, 'record_availability', lambda db: probes.append(1) or verdict)
    monkeypatch.setattr(watch.sponsorblock, 'fetch_segments', lambda vid: MARK)
    watch.sponsorblock_tick(_tick_db(rows))
    return probes


def test_tick_probes_only_when_the_stored_verdict_is_not_true(monkeypatch):
    row = [_tick_row('a1', state='waiting')]
    assert _probe_calls(monkeypatch, True, True, row) == []
    assert _probe_calls(monkeypatch, True, True, []) == []
    assert _probe_calls(monkeypatch, False, True, []) == [1]
    assert _probe_calls(monkeypatch, None, True, []) == [1]


def test_tick_false_verdict_probes_and_returns_early_while_down(monkeypatch):
    probes = _probe_calls(monkeypatch, False, False, [_tick_row('a1', state='waiting')])
    assert probes == [1]


def test_tick_fetch_failure_with_good_verdict_records_the_outage(monkeypatch):
    _patch_tick(monkeypatch)
    recorded = []
    monkeypatch.setattr(watch, 'record_probe_state', lambda db, service, ok: recorded.append((service, ok)))
    monkeypatch.setattr(watch.sponsorblock, 'fetch_segments', lambda vid: None)
    db = _tick_db([_tick_row(f'a{i}', state='waiting') for i in range(2)])
    watch.sponsorblock_tick(db)
    assert recorded == [('sponsorblock', False)]
    assert db.update_episode_sponsorblock_by_pk.call_count == 2


def test_tick_logs_transitions_from_the_stored_verdict(monkeypatch, caplog):
    def run(stored, verdict):
        caplog.clear()
        with caplog.at_level('INFO', logger=watch.logger.name):
            _probe_calls(monkeypatch, stored, verdict, [_tick_row('a1', state='waiting')])
        return [r.levelname for r in caplog.records if 'SponsorBlock is' in r.getMessage()]
    assert run(None, False) == ['WARNING']
    assert run(False, False) == []
    assert run(False, True) == ['INFO']
    assert run(None, True) == []


def test_tick_processes_when_sponsorblock_is_reachable(monkeypatch):
    queued = _patch_tick(monkeypatch)
    monkeypatch.setattr(watch.sponsorblock, 'fetch_segments', lambda vid: MARK)
    watch.sponsorblock_tick(_tick_db([_tick_row('a1', state='waiting')]))
    assert queued == ['a1']


def test_ceiling_transition_is_the_same_whatever_the_ceiling_llm_setting():
    old = _row('watching', published=NOW - timedelta(days=8))
    base = replace(SETTINGS, llm_fallback=False)
    assert watch.transition(old, base, [], NOW) == watch.transition(
        old, replace(base, ceiling_llm_fallback=False), [], NOW)


def _passthrough_tick(monkeypatch, feed_passthrough=False, episode_passthrough=None, reachable=True):
    queued = _patch_tick(monkeypatch)
    monkeypatch.setattr(watch.sponsorblock, 'availability', lambda db: (reachable, None))
    monkeypatch.setattr(watch.sponsorblock, 'record_availability', lambda db: reachable)
    fetched = []
    monkeypatch.setattr(watch.sponsorblock, 'fetch_segments', lambda vid: fetched.append(vid) or MARK)
    row = dict(_tick_row('a1', state='waiting'), passthrough_enabled=episode_passthrough)
    db = _tick_db([row])
    db.get_podcast_by_slug.return_value = {'slug': 'example-podcast', 'title': 'Example', 'queue_priority': None,
                                           'passthrough_enabled': 1 if feed_passthrough else 0}
    watch.sponsorblock_tick(db)
    return db, queued, fetched


def _assert_released(db, queued, fetched):
    assert fetched == [] and queued == ['a1']
    calls = db.update_episode_sponsorblock_by_pk.call_args_list
    assert calls[0].kwargs['sb_state'] == 'exhausted' and calls[0].kwargs['sb_next_check_at']
    assert calls[0].kwargs['sb_note'] == 'passthrough'
    assert calls[-1].kwargs == {'sb_next_check_at': None}


def test_tick_releases_feed_passthrough_without_sponsorblock(monkeypatch):
    _assert_released(*_passthrough_tick(monkeypatch, feed_passthrough=True))


def test_tick_releases_episode_passthrough_override_on_standard_feed(monkeypatch):
    _assert_released(*_passthrough_tick(monkeypatch, episode_passthrough=1))


def test_tick_releases_passthrough_while_sponsorblock_is_unreachable(monkeypatch):
    _assert_released(*_passthrough_tick(monkeypatch, feed_passthrough=True, reachable=False))


def test_tick_standard_row_still_probes_beside_a_passthrough_row(monkeypatch):
    queued = _patch_tick(monkeypatch)
    fetched = []
    monkeypatch.setattr(watch.sponsorblock, 'fetch_segments', lambda vid: fetched.append(vid) or [])
    pt = dict(_tick_row('a1'), id=7, passthrough_enabled=1)
    std = dict(_tick_row('a2'), id=8, passthrough_enabled=0)
    db = _tick_db([pt, std])
    watch.sponsorblock_tick(db)
    assert queued == ['a1'] and fetched == ['vida2']
    by_pk = {c.args[0]: c.kwargs for c in db.update_episode_sponsorblock_by_pk.call_args_list if c.args[0] == 8}
    assert by_pk[8]['sb_state'] == 'probing' and 'sb_note' not in by_pk[8]


def test_schedule_new_episode_is_due_now_for_a_passthrough_feed(monkeypatch):
    monkeypatch.setattr(watch, 'utc_now', lambda: NOW)
    db = MagicMock()
    published = NOW - timedelta(minutes=5)
    watch.schedule_new_episode(db, 'example-podcast', 'a1', SETTINGS, published, {'passthrough_enabled': 1})
    assert db.schedule_sponsorblock_wait.call_args.args[2] == NOW.isoformat()
    watch.schedule_new_episode(db, 'example-podcast', 'a1', SETTINGS, published, {'passthrough_enabled': 0})
    assert db.schedule_sponsorblock_wait.call_args.args[2] == (published + timedelta(minutes=60)).isoformat()


def test_tick_does_not_requeue_a_processed_row_on_a_passthrough_feed(monkeypatch):
    queued = _patch_tick(monkeypatch)
    db = _tick_db([dict(_tick_row('a1', state='done'), passthrough_enabled=1)])
    watch.sponsorblock_tick(db)
    assert queued == []
    fields = db.update_episode_sponsorblock_by_pk.call_args.kwargs
    assert fields['sb_state'] == 'done' and fields['sb_next_check_at'] is None and 'sb_note' not in fields


U2 = {'UUID': 'u2', 'segment': [5, 6], 'category': 'sponsor', 'actionType': 'skip', 'votes': 1, 'locked': 0}
NEW = MARK + [U2]
WATCH_GAP = timedelta(hours=6)


def _done_row(episode_id='a1', **over):
    row = dict(_tick_row(episode_id, state='done'), status='processed', sb_seen_uuids='["u1"]', podcast_id=3,
               reprocess_mode=None, pending_recut_at=None)
    row.update(over)
    return row


def _recheck(monkeypatch, row, segments, settings=SETTINGS, *, rejected=(), existing=(), ready=True, podcast=None):
    queued = _patch_tick(monkeypatch)
    monkeypatch.setattr(watch.yt_settings, 'resolve_feed', lambda db, podcast, base=None: settings)
    monkeypatch.setattr(sb_stage, 'recut_ready', lambda slug, episode_id: ready)
    fetched = []
    monkeypatch.setattr(watch.sponsorblock, 'fetch_segments', lambda vid: fetched.append(vid) or segments)
    db = _tick_db([row])
    if podcast:
        db.get_podcast_by_slug.return_value = podcast
    db.get_false_positive_corrections.return_value = list(rejected)
    db.get_episode_ad_markers_json.return_value = json.dumps(list(existing))
    watch.sponsorblock_tick(db)
    return db, queued, fetched


def _settled(db):
    return db.settle_sponsorblock_recheck.call_args


def test_recheck_new_segment_queues_one_recut_and_keeps_done(monkeypatch, caplog):
    caplog.set_level('INFO')
    db, queued, _ = _recheck(monkeypatch, _done_row(), NEW)
    assert queued == ['a1']
    fields = _settled(db).kwargs
    assert json.loads(fields['sb_seen_uuids']) == ['u1', 'u2']
    assert [m['sb_uuid'] for m in json.loads(fields['sb_recut_markers'])] == ['u2']
    assert datetime.fromisoformat(fields['sb_next_check_at']) == NOW + WATCH_GAP
    db.upsert_episode.assert_not_called()
    assert any('SponsorBlock re-check: 1 new of 2 segment(s), recut queued' in r.message for r in caplog.records)


def test_recheck_on_an_llm_on_top_feed_still_only_recuts(monkeypatch):
    podcast = {'slug': 'example-podcast', 'title': 'Example', 'queue_priority': None, 'yt_llm_on_top_override': 1}
    db, queued, _ = _recheck(monkeypatch, _done_row(), NEW, podcast=podcast)
    assert queued == ['a1'] and _settled(db).kwargs['sb_recut_markers']


def test_recheck_without_new_segment_only_reschedules(monkeypatch):
    db, queued, fetched = _recheck(monkeypatch, _done_row(), MARK)
    assert queued == [] and fetched == ['vida1']
    assert _settled(db).kwargs == {'sb_next_check_at': (NOW + WATCH_GAP).isoformat(), 'sb_last_error': None}


def test_recheck_ignores_segments_that_disappeared(monkeypatch):
    _, queued, _ = _recheck(monkeypatch, _done_row(sb_seen_uuids='["u1", "gone"]'), MARK)
    assert queued == []


def test_recheck_flip_flopping_segment_acts_once(monkeypatch):
    # u2 was acted on once; it leaves the lookup and comes back, but stays seen.
    _, queued, _ = _recheck(monkeypatch, _done_row(sb_seen_uuids='["u1", "u2"]'), NEW)
    assert queued == []


def test_recheck_counts_segments_the_filters_drop_as_seen(monkeypatch):
    downvoted = dict(U2, votes=-3)
    db, queued, _ = _recheck(monkeypatch, _done_row(), MARK + [downvoted])
    assert queued == [] and json.loads(_settled(db).kwargs['sb_seen_uuids']) == ['u1', 'u2']
    assert 'sb_recut_markers' not in _settled(db).kwargs


def test_recheck_does_not_cut_over_a_rejected_span(monkeypatch):
    db, queued, _ = _recheck(monkeypatch, _done_row(), NEW, rejected=[{'start': 4.0, 'end': 7.0}])
    assert queued == [] and 'u2' in _settled(db).kwargs['sb_seen_uuids']


def test_recheck_does_not_duplicate_a_span_an_existing_marker_covers(monkeypatch):
    llm = {'start': 4.5, 'end': 6.5, 'detection_stage': 'claude', 'was_cut': True}
    _, queued, _ = _recheck(monkeypatch, _done_row(), NEW, existing=[llm])
    assert queued == []


def test_recheck_without_a_retained_original_records_seen_and_does_not_loop(monkeypatch, caplog):
    caplog.set_level('INFO')
    db, queued, _ = _recheck(monkeypatch, _done_row(), NEW, ready=False)
    assert queued == [] and 'sb_recut_markers' not in _settled(db).kwargs
    assert json.loads(_settled(db).kwargs['sb_seen_uuids']) == ['u1', 'u2']
    assert sum('no retained original' in r.message for r in caplog.records) == 1


def test_recheck_disabled_does_nothing(monkeypatch):
    off = replace(SETTINGS, sb_recheck_enabled=False)
    db, queued, fetched = _recheck(monkeypatch, _done_row(), NEW, off)
    assert queued == [] and fetched == [] and _settled(db).kwargs == {'sb_next_check_at': None}


def test_recheck_stops_after_the_watch_ceiling(monkeypatch):
    old = NOW - timedelta(days=8)
    db, queued, fetched = _recheck(monkeypatch, _done_row(published_at=old.isoformat()), NEW)
    assert queued == [] and fetched == [] and _settled(db).kwargs == {'sb_next_check_at': None}


def test_recheck_never_arms_a_row_without_dates(monkeypatch):
    db, queued, fetched = _recheck(monkeypatch, _done_row(published_at=None, created_at=None), NEW)
    assert queued == [] and fetched == [] and _settled(db).kwargs == {'sb_next_check_at': None}


def test_recheck_failed_lookup_retries_next_interval_and_keeps_seen(monkeypatch):
    db, queued, _ = _recheck(monkeypatch, _done_row(), None)
    fields = _settled(db).kwargs
    assert queued == [] and 'sb_seen_uuids' not in fields
    assert fields['sb_last_error'] == 'SponsorBlock request failed'
    assert datetime.fromisoformat(fields['sb_next_check_at']) == NOW + WATCH_GAP


def test_recheck_skips_an_episode_with_a_run_or_a_recut_coming(monkeypatch):
    for over in ({'status': 'processing'}, {'status': 'pending'}, {'reprocess_mode': 'recut'},
                 {'pending_recut_at': '2026-10-29T10:00:00Z'}):
        db, queued, fetched = _recheck(monkeypatch, _done_row(**over), NEW)
        assert queued == [] and fetched == []
        assert set(db.update_episode_sponsorblock_by_pk.call_args.kwargs) == {'sb_next_check_at'}
        assert timedelta(minutes=4) < datetime.fromisoformat(
            db.update_episode_sponsorblock_by_pk.call_args.kwargs['sb_next_check_at']) - NOW < timedelta(minutes=6)


def test_recheck_looks_nothing_up_when_not_processed_or_auto_process_is_off(monkeypatch):
    _patch_tick(monkeypatch)
    for over, block in (({'status': 'discovered'}, None), ({}, 'disabled')):
        fetched = []
        monkeypatch.setattr(watch.sponsorblock, 'fetch_segments', lambda vid: fetched.append(vid) or NEW)
        db = _tick_db([_done_row(**over)])
        db.auto_process_block.return_value = block
        watch.sponsorblock_tick(db)
        assert fetched == [] and _settled(db).kwargs['sb_next_check_at'] == (NOW + WATCH_GAP).isoformat()


def test_recheck_with_no_stored_set_records_a_baseline_without_queueing(monkeypatch):
    db, queued, _ = _recheck(monkeypatch, _done_row(sb_seen_uuids=None), NEW)
    assert queued == [] and json.loads(_settled(db).kwargs['sb_seen_uuids']) == ['u1', 'u2']


def test_recheck_without_a_stored_duration_never_cuts(monkeypatch):
    db, queued, _ = _recheck(monkeypatch, _done_row(original_duration=None), NEW)
    assert queued == [] and 'u2' in _settled(db).kwargs['sb_seen_uuids']


def test_recheck_unreachable_sponsorblock_leaves_the_row_for_the_next_pass(monkeypatch):
    queued = _patch_tick(monkeypatch)
    monkeypatch.setattr(watch.sponsorblock, 'availability', lambda db: (False, None))
    monkeypatch.setattr(watch.sponsorblock, 'record_availability', lambda db: False)
    db = _tick_db([_done_row()])
    watch.sponsorblock_tick(db)
    assert queued == []
    db.settle_sponsorblock_recheck.assert_not_called()


def test_recheck_a_queue_failure_rearms_the_row_and_releases_the_markers(monkeypatch):
    _patch_tick(monkeypatch)
    monkeypatch.setattr(sb_stage, 'recut_ready', lambda slug, episode_id: True)
    monkeypatch.setattr(watch.sponsorblock, 'fetch_segments', lambda vid: NEW)
    monkeypatch.setattr(watch, 'queue_for_processing', lambda *a: (_ for _ in ()).throw(RuntimeError('boom')))
    db = _tick_db([_done_row()])
    db.get_false_positive_corrections.return_value = []
    db.get_episode_ad_markers_json.return_value = '[]'
    watch.sponsorblock_tick(db)
    assert _settled(db).kwargs['sb_next_check_at']
    db.upsert_episode.assert_not_called()
    db.release_recheck_markers.assert_called_once_with('example-podcast', 'a1', failed_queue_pk=_done_row()['id'])


def test_recheck_a_refused_queue_releases_the_markers(monkeypatch):
    _patch_tick(monkeypatch)
    monkeypatch.setattr(sb_stage, 'recut_ready', lambda slug, episode_id: True)
    monkeypatch.setattr(watch.sponsorblock, 'fetch_segments', lambda vid: NEW)
    monkeypatch.setattr(watch, 'queue_for_processing', lambda *a: False)
    db = _tick_db([_done_row()])
    db.get_false_positive_corrections.return_value = []
    db.get_episode_ad_markers_json.return_value = '[]'
    watch.sponsorblock_tick(db)
    db.release_recheck_markers.assert_called_once_with('example-podcast', 'a1', failed_queue_pk=_done_row()['id'])


def test_queue_for_processing_reports_a_refused_upsert(monkeypatch):
    from main_app import status_service
    monkeypatch.setattr(status_service, 'queue_episode', lambda *a: None)
    db = MagicMock()
    row = dict(_tick_row('a1'), published_at=None)
    db.upsert_episode_for_processing.return_value = None
    assert watch.queue_for_processing(db, row, {'slug': 'example-podcast'}) is False
    db.upsert_episode_for_processing.return_value = 5
    assert watch.queue_for_processing(db, row, {'slug': 'example-podcast'}) is True


@pytest.fixture
def real_db(tmp_path):
    from database import Database
    Database._instance = None
    db = Database(str(tmp_path))
    db.create_podcast('yt-show', 'youtube://playlist/PL1', feed_type='youtube')
    yield db
    Database._instance = None


def _cut_episode(db, episode_id, published, state='done', **over):
    db.upsert_episode('yt-show', episode_id, original_url='u', status=over.pop('status', 'processed'),
                      published_at=published.isoformat() if published else None)
    db.update_episode_sponsorblock('yt-show', episode_id, sb_state=state, **over)


def test_two_workers_settling_the_same_row_recut_once(real_db):
    _cut_episode(real_db, 'a1b2c3d4e5f6', NOW - timedelta(days=1), sb_next_check_at='2026-10-29T10:00:00+00:00')
    pk = real_db._get_episode_db_id('yt-show', 'a1b2c3d4e5f6')
    first = real_db.settle_sponsorblock_recheck(pk, '2026-10-29T10:00:00+00:00',
                                                sb_next_check_at='2026-10-29T18:00:00+00:00', sb_seen_uuids='["u1"]')
    second = real_db.settle_sponsorblock_recheck(pk, '2026-10-29T10:00:00+00:00',
                                                 sb_next_check_at='2026-10-29T18:00:00+00:00', sb_seen_uuids='["u1"]')
    assert (first, second) == (True, False)


def test_settle_guards_apply_only_to_the_recut_stamp(real_db):
    _cut_episode(real_db, 'a1b2c3d4e5f6', NOW - timedelta(days=1), sb_next_check_at='2026-10-29T10:00:00+00:00')
    pk = real_db._get_episode_db_id('yt-show', 'a1b2c3d4e5f6')
    conn = real_db.get_connection()
    conn.execute("UPDATE episodes SET reprocess_mode = 'full' WHERE id = ?", (pk,))
    conn.commit()
    assert real_db.settle_sponsorblock_recheck(pk, '2026-10-29T10:00:00+00:00',
                                               sb_next_check_at='2026-10-29T18:00:00+00:00')
    assert real_db.get_episode('yt-show', 'a1b2c3d4e5f6')['sb_next_check_at'] == '2026-10-29T18:00:00+00:00'
    assert not real_db.settle_sponsorblock_recheck(pk, '2026-10-29T18:00:00+00:00',
                                                   sb_next_check_at='2026-10-30T18:00:00+00:00',
                                                   sb_recut_markers='[{"sb_uuid": "u2"}]')
    stored = real_db.get_episode('yt-show', 'a1b2c3d4e5f6')
    assert stored['reprocess_mode'] == 'full' and stored['sb_recut_markers'] is None


def test_a_cut_row_sorts_after_waiting_rows_in_the_due_query(real_db):
    for episode_id, state in (('a1b2c3d4e5f6', 'done'), ('b1b2c3d4e5f6', 'waiting')):
        _cut_episode(real_db, episode_id, NOW, state=state, sb_next_check_at='2026-10-29T10:00:00+00:00')
    due = real_db.get_due_sponsorblock_episodes('2026-10-29T12:00:00+00:00', 50)
    assert [r['sb_state'] for r in due] == ['waiting', 'done']


def test_arming_covers_only_idle_cut_episodes_inside_the_window_with_a_date(real_db):
    rows = {
        'a1b2c3d4e5f6': dict(published=NOW - timedelta(days=1)),
        'b1b2c3d4e5f6': dict(published=NOW - timedelta(days=9)),
        'c1b2c3d4e5f6': dict(published=NOW - timedelta(days=1), state='llm'),
        'd1b2c3d4e5f6': dict(published=NOW - timedelta(days=1), status='processing'),
        'e1b2c3d4e5f6': dict(published=NOW - timedelta(days=1), sb_next_check_at='2026-10-29T18:00:00+00:00'),
    }
    for episode_id, over in rows.items():
        _cut_episode(real_db, episode_id, **over)
    _cut_episode(real_db, 'f1b2c3d4e5f6', None)
    real_db.get_connection().execute("UPDATE episodes SET created_at = NULL WHERE episode_id = 'f1b2c3d4e5f6'")
    real_db.get_connection().commit()
    assert real_db.arm_sponsorblock_rechecks(NOW, 6, 7) == 1
    nexts = {e: real_db.get_episode('yt-show', e)['sb_next_check_at'] for e in [*rows, 'f1b2c3d4e5f6']}
    assert NOW <= datetime.fromisoformat(nexts['a1b2c3d4e5f6']) < NOW + WATCH_GAP
    assert nexts['e1b2c3d4e5f6'] == '2026-10-29T18:00:00+00:00'
    assert not any(nexts[e] for e in ('b1b2c3d4e5f6', 'c1b2c3d4e5f6', 'd1b2c3d4e5f6', 'f1b2c3d4e5f6'))
    assert real_db.disarm_sponsorblock_rechecks() == 2


def test_upgrade_migration_seeds_seen_from_the_cut_set_and_arms_once(real_db):
    _cut_episode(real_db, 'a1b2c3d4e5f6', datetime.now(timezone.utc), sb_segment_uuids='["u1"]')
    conn = real_db.get_connection()
    conn.execute("DELETE FROM schema_migrations WHERE name = 'sponsorblock_arm_done_rechecks'")
    conn.commit()
    real_db._run_sponsorblock_arm_done_rechecks(conn)
    episode = real_db.get_episode('yt-show', 'a1b2c3d4e5f6')
    assert episode['sb_seen_uuids'] == '["u1"]' and episode['sb_next_check_at']
    real_db.update_episode_sponsorblock('yt-show', 'a1b2c3d4e5f6', sb_next_check_at=None)
    real_db._run_sponsorblock_arm_done_rechecks(conn)
    assert real_db.get_episode('yt-show', 'a1b2c3d4e5f6')['sb_next_check_at'] is None


def _seed_recheck(db, markers, seen):
    _cut_episode(db, 'a1b2c3d4e5f6', NOW - timedelta(days=1), sb_next_check_at='2026-10-29T10:00:00+00:00',
                 sb_seen_uuids=json.dumps(seen), sb_recut_markers=json.dumps(markers))


def test_release_unsees_only_the_pending_marker_uuids(real_db):
    _seed_recheck(real_db, [{'sb_uuid': 'u2'}], ['u1', 'u2', 'declined'])
    assert real_db.release_recheck_markers('yt-show', 'a1b2c3d4e5f6')
    row = real_db.get_episode('yt-show', 'a1b2c3d4e5f6')
    assert json.loads(row['sb_seen_uuids']) == ['u1', 'declined'] and row['sb_recut_markers'] is None


def test_failed_recut_then_next_check_cuts_the_segment_again(real_db, monkeypatch):
    _seed_recheck(real_db, [{'sb_uuid': 'u2'}], ['u1', 'u2', 'declined'])
    monkeypatch.setattr(sb_stage, 'db', real_db)
    monkeypatch.setattr(sb_stage.common, '_publish_status', lambda *a: None)
    sb_stage.settle_failed_recheck('yt-show', 'a1b2c3d4e5f6', {'status': 'processed'})
    queued = []
    monkeypatch.setattr(watch, 'queue_for_processing', lambda db, row, podcast: queued.append(row['episode_id']) or True)
    monkeypatch.setattr(sb_stage, 'recut_ready', lambda slug, episode_id: True)
    monkeypatch.setattr(watch.sponsorblock, 'fetch_segments', lambda vid: NEW)
    monkeypatch.setattr(watch, 'utc_now', lambda: NOW)
    row = real_db.get_due_sponsorblock_episodes('2026-10-29T12:00:00+00:00', 5)[0]
    row.update(youtube_video_id='vida1', original_duration=100.0)
    watch._recheck_row(real_db, row, {'slug': 'yt-show', 'title': 'Show', 'queue_priority': None}, SETTINGS, NOW)
    assert queued == ['a1b2c3d4e5f6']
    stored = real_db.get_episode('yt-show', 'a1b2c3d4e5f6')
    assert [m['sb_uuid'] for m in json.loads(stored['sb_recut_markers'])] == ['u2']
    assert 'declined' in json.loads(stored['sb_seen_uuids'])
    assert stored['reprocess_mode'] == 'recut' and stored['reprocess_source'] == 'sb_recheck'
    assert real_db.release_recheck_markers('yt-show', 'a1b2c3d4e5f6', failed_queue_pk=row['id'])
    released = real_db.get_episode('yt-show', 'a1b2c3d4e5f6')
    assert released['reprocess_mode'] is released['reprocess_source'] is released['reprocess_requested_at'] is None
