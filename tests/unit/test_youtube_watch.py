from dataclasses import replace
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

from tests.app_bootstrap import bootstrap

_test_data_dir = bootstrap('youtube_watch_test_')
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
    for state in ('llm', 'exhausted', 'done'):
        out = watch.transition(_row(state), SETTINGS, MARK, NOW)
        assert out['sb_next_check_at'] is None and out['queue'] is False and out['sb_state'] == state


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
                        lambda db, row, podcast: queued.append(row['episode_id']))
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
    monkeypatch.setattr(watch, 'queue_for_processing', lambda *a, **k: order.append(('queue', None)))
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


def _passthrough_tick(monkeypatch, feed_passthrough=False, episode_passthrough=0, reachable=True):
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
