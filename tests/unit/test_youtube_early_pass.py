"""Early pattern pass: state machine, run mode, the run sequences, and keeping the early version."""
import os
import tempfile
from contextlib import ExitStack
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import pytest

from tests.app_bootstrap import bootstrap

bootstrap('youtube_early_pass_test_')
from ad_detector import AdDetector  # noqa: E402
from config import PROCESSING_MODE_LABELS  # noqa: E402
from main_app.pipeline import failure, sponsorblock as sb_stage  # noqa: E402
from processing_summary import format_processing_summary  # noqa: E402
from youtube import sponsorblock, watch  # noqa: E402
from youtube.settings import YouTubeSettings  # noqa: E402

NOW = datetime(2026, 10, 29, 12, 0, tzinfo=timezone.utc)
PODCAST = {'id': 7, 'slug': 'example-podcast', 'feed_type': 'youtube', 'youtube_source_kind': 'playlist',
           'passthrough_enabled': None, 'skip_ad_detection': None, 'detection_mode': None,
           'yt_llm_on_top_override': None, 'language_override': None}
RAW_MARK = [{'UUID': 'u1', 'segment': [10, 40], 'category': 'sponsor', 'actionType': 'skip', 'votes': 1, 'locked': 0}]
SEGMENTS = [{'start': 0.0, 'end': 60.0, 'text': 'hello', 'words': []}]
URL = 'https://www.youtube.com/watch?v=vid000000001'


def _settings(**over):
    base = dict(enabled=True, process_delay_minutes=60, probe_attempts=3, probe_interval_minutes=30,
                watch_interval_hours=6, watch_max_days=7, llm_fallback=True, captions_as_transcript=True,
                hide_private=True, transcribe_fallback=False, ytdlp_auto_update=True, ytdlp_extra_args='')
    base.update(over)
    return YouTubeSettings(**base)


def _row(state, attempts=0, status='discovered', note=None, published=NOW - timedelta(days=1), **over):
    row = {'id': 1, 'slug': 'example-podcast', 'episode_id': 'ep1', 'status': status, 'sb_state': state,
           'sb_attempts': attempts, 'sb_note': note, 'published_at': published.isoformat(),
           'created_at': published.isoformat(), 'youtube_video_id': 'vid000000001',
           'original_url': URL, 'title': 'T', 'description': '', 'original_duration': None,
           'sb_next_check_at': (NOW - timedelta(minutes=1)).isoformat(), 'podcast_id': 7,
           'reprocess_mode': None, 'reprocess_requested_at': None, 'passthrough_enabled': None}
    row.update(over)
    return row


def _early(state, attempts=0, **over):
    return _row(state, attempts, status='processed', note='early_patterns', **over)


def _summary(out):
    return {k: out.get(k) for k in ('sb_state', 'sb_attempts', 'sb_next_check_at', 'queue', 'early', 'keep_schedule')}


def _in(minutes=0, hours=0):
    return (NOW + timedelta(minutes=minutes, hours=hours)).isoformat()


# ---- transition: pure state machine ----

def test_first_miss_queues_the_early_pass_and_keeps_the_probe_schedule():
    out = watch.transition(_row('waiting'), _settings(), False, NOW)
    assert _summary(out) == {'sb_state': 'probing', 'sb_attempts': 1, 'sb_next_check_at': _in(30),
                             'queue': True, 'early': True, 'keep_schedule': True}


def test_later_miss_on_an_unpublished_row_queues_the_early_pass_again():
    out = watch.transition(_row('probing', 1), _settings(), False, NOW)
    assert out['queue'] is True and out['early'] is True and out['sb_attempts'] == 2


def test_miss_after_the_early_run_only_counts_the_probe():
    out = watch.transition(_early('probing', 1), _settings(), False, NOW)
    assert _summary(out) == {'sb_state': 'probing', 'sb_attempts': 2, 'sb_next_check_at': _in(30),
                             'queue': False, 'early': None, 'keep_schedule': True}


def test_marks_at_the_first_check_run_normally_without_the_early_pass():
    out = watch.transition(_row('waiting'), _settings(), True, NOW)
    assert out['queue'] is True and out['sb_state'] == 'probing' and not out.get('early')
    assert out['sb_next_check_at'] is None and not out.get('keep_schedule')


def test_marks_after_the_early_run_queue_a_follow_up_that_keeps_the_schedule():
    out = watch.transition(_early('probing', 2), _settings(), True, NOW)
    assert out['queue'] is True and out['sb_state'] == 'probing' and out['keep_schedule'] is True
    assert not out.get('early')


def test_probes_exhausted_with_llm_fallback_queues_the_llm_run_over_the_early_version():
    out = watch.transition(_early('probing', 2), _settings(), False, NOW)
    assert out['queue'] is True and out['sb_state'] == 'llm' and out['keep_schedule'] is True
    assert not out.get('early')


def test_probes_exhausted_without_llm_fallback_keeps_the_early_version_and_watches():
    out = watch.transition(_early('probing', 2), _settings(llm_fallback=False), False, NOW)
    assert out['queue'] is False and out['sb_state'] == 'watching' and out['sb_next_check_at'] == _in(hours=6)


def test_probes_exhausted_before_any_early_run_goes_straight_to_the_llm():
    out = watch.transition(_row('probing', 2), _settings(), False, NOW)
    assert out['sb_state'] == 'llm' and out['queue'] is True and not out.get('early')


def test_probes_exhausted_without_fallback_and_no_early_run_yet_queues_it_and_watches():
    out = watch.transition(_row('probing', 2), _settings(llm_fallback=False), False, NOW)
    assert out['sb_state'] == 'watching' and out['queue'] is True and out['early'] is True
    assert out['sb_next_check_at'] == _in(hours=6)


def test_zero_probe_attempts_with_llm_fallback_is_unchanged():
    out = watch.transition(_row('waiting'), _settings(probe_attempts=0), False, NOW)
    assert out['sb_state'] == 'llm' and out['queue'] is True and not out.get('early')


def test_zero_probe_attempts_without_fallback_queues_the_early_pass_into_the_watch():
    out = watch.transition(_row('waiting'), _settings(probe_attempts=0, llm_fallback=False), False, NOW)
    assert out['sb_state'] == 'watching' and out['queue'] is True and out['early'] is True


def test_watching_row_without_an_early_version_queues_the_early_pass():
    out = watch.transition(_row('watching', 3), _settings(llm_fallback=False), False, NOW)
    assert out['queue'] is True and out['early'] is True and out['sb_next_check_at'] == _in(hours=6)


def test_watching_row_with_the_early_version_keeps_watching():
    out = watch.transition(_early('watching', 3), _settings(llm_fallback=False), False, NOW)
    assert out['queue'] is False and out['sb_next_check_at'] == _in(hours=6)
    out = watch.transition(_early('watching', 3), _settings(llm_fallback=False), True, NOW)
    assert out['queue'] is True and out['keep_schedule'] is True


@pytest.mark.parametrize('llm_fallback,ceiling_llm,queued', [
    (True, True, True), (True, False, True), (False, True, True), (False, False, False)])
def test_ceiling_on_an_early_version_queues_only_when_an_llm_run_would_follow(llm_fallback, ceiling_llm, queued):
    s = _settings(llm_fallback=llm_fallback, ceiling_llm_fallback=ceiling_llm)
    old = _early('watching', 3, published=NOW - timedelta(days=8))
    out = watch.transition(old, s, False, NOW)
    assert out['sb_state'] == 'exhausted' and out['queue'] is queued
    assert out['sb_next_check_at'] is None


def test_ceiling_without_an_early_version_is_unchanged():
    s = _settings(llm_fallback=False, ceiling_llm_fallback=False, early_pattern_pass=False)
    out = watch.transition(_row('watching', 3, published=NOW - timedelta(days=8)), s, False, NOW)
    assert out['sb_state'] == 'exhausted' and out['queue'] is True


def test_failed_lookup_never_queues_the_early_pass():
    out = watch.transition(_row('waiting'), _settings(), None, NOW)
    assert out['queue'] is False and out['sb_last_error'] == 'SponsorBlock request failed'


def test_due_terminal_row_with_an_early_version_is_a_failed_follow_up_and_retries():
    for state in ('llm', 'exhausted'):
        out = watch.transition(_early(state, 3), _settings(), False, NOW)
        assert out['queue'] is True and out['keep_schedule'] is True and out['sb_state'] == state
    out = watch.transition(_early('llm', 3, sb_next_check_at=None), _settings(), False, NOW)
    assert out['queue'] is False


def test_passthrough_is_unchanged_and_never_early():
    out = watch.transition(_row('waiting'), _settings(), None, NOW, passthrough=True)
    assert out['sb_state'] == 'exhausted' and out['queue'] is True and not out.get('early')


def _cases():
    for state, attempts, status in (('waiting', 0, 'discovered'), ('probing', 1, 'discovered'),
                                    ('probing', 2, 'discovered'), ('watching', 3, 'discovered'),
                                    ('llm', 3, 'discovered'), ('exhausted', 3, 'discovered'),
                                    ('done', 3, 'processed')):
        for old in (False, True):
            for marks in (False, True, None):
                for llm_fallback in (True, False):
                    for ceiling_llm in (True, False):
                        for probes in (0, 3):
                            published = NOW - timedelta(days=8 if old else 1)
                            yield (_row(state, attempts, status=status, published=published),
                                   _settings(llm_fallback=llm_fallback, ceiling_llm_fallback=ceiling_llm,
                                             probe_attempts=probes), marks)


def test_setting_off_results_equal_the_pre_early_state_machine():
    """With the setting off no result carries an early or keep_schedule flag, and queueing matches the old table."""
    for row, s, marks in _cases():
        off = watch.transition(row, replace(s, early_pattern_pass=False), marks, NOW)
        assert not off.get('early') and not off.get('keep_schedule')
        on = watch.transition(dict(row, status='processed'), s, marks, NOW)
        # A row with no early version (status processed, no flag) is never an early row: same as off.
        assert {k: v for k, v in on.items() if k != 'keep_schedule'} == {k: v for k, v in off.items()}


def test_early_pass_allowed_only_for_standard_feeds_nobody_asked_for():
    s = _settings()
    assert watch.early_pass_allowed(s, PODCAST, _row('waiting')) is True
    assert watch.early_pass_allowed(replace(s, early_pattern_pass=False), PODCAST, _row('waiting')) is False
    assert watch.early_pass_allowed(s, dict(PODCAST, youtube_source_kind='oneoff'), _row('waiting')) is False
    assert watch.early_pass_allowed(s, PODCAST, _row('waiting', reprocess_requested_at='2026-10-29T10:00:00Z')) is False
    assert watch.early_pass_allowed(s, PODCAST, _row('waiting', passthrough_enabled=1)) is False
    for column, value in (('passthrough_enabled', 1), ('skip_ad_detection', 1), ('detection_mode', 'cue_only'),
                          ('detection_mode', 'keep_content')):
        assert watch.early_pass_allowed(s, dict(PODCAST, **{column: value}), _row('waiting')) is False


def test_early_pass_allowed_treats_a_missing_state_as_waiting():
    assert watch.early_pass_allowed(_settings(), PODCAST, _row(None)) is True

# ---- acquire: the run mode ----

class _Stop(Exception):
    pass


def _acquire(episode_data, *, marks=RAW_MARK, settings=None, podcast=PODCAST, reprocess_mode=None,
             captions=True, unreachable=False):
    """sb_stage.acquire with its I/O stubbed; returns the YouTubeRun or the SponsorBlockDeferred it raised."""
    fd, audio = tempfile.mkstemp(suffix='.mp3')
    os.close(fd)
    with ExitStack() as stack:
        p = lambda *a, **k: stack.enter_context(patch.object(*a, **k))
        p(sb_stage, 'db')
        p(sb_stage, 'storage').get_transcript.return_value = None
        p(sb_stage.yt_settings, 'resolve_feed', return_value=settings or _settings())
        p(sb_stage.sponsorblock, 'is_unreachable', return_value=unreachable)
        p(sb_stage.sponsorblock, 'fetch_segments', return_value=marks)
        p(sb_stage, 'acquire_audio', return_value=(audio, SEGMENTS if captions else []))
        p(sb_stage.audio_processor, 'get_audio_duration', return_value=3600.0)
        p(sb_stage, '_name_marks')
        p(sb_stage, 'get_pattern_language', return_value='en')
        p(sb_stage.ytdlp, 'feed_lang', return_value=None)
        try:
            return sb_stage.acquire('example-podcast', 'ep1', URL, podcast, dict(episode_data), reprocess_mode)
        except sb_stage.SponsorBlockDeferred as exc:
            return exc
        finally:
            if os.path.exists(audio):
                os.unlink(audio)


def _unpublished(state='probing', **over):
    return _row(state, status='pending', **over)


@pytest.mark.parametrize('state', ['waiting', 'probing', 'watching'])
def test_acquire_early_run_is_pattern_only_when_there_are_no_marks(state):
    run = _acquire(_unpublished(state), marks=[])
    assert run.mode == 'patterns' and run.markers == []
    assert run.note == 'early_patterns' and run.seen_uuids == []


def test_acquire_early_run_without_captions_and_without_transcription_still_runs_patterns():
    run = _acquire(_unpublished(), marks=[], captions=False)
    assert run.mode == 'patterns' and run.note == 'no_captions,early_patterns'


def test_acquire_setting_off_keeps_todays_modes():
    off = _settings(early_pattern_pass=False)
    assert _acquire(_unpublished(), marks=[], settings=off).mode == 'llm'
    assert isinstance(_acquire(_unpublished(), marks=[], settings=off.__class__(**{
        **off.__dict__, 'llm_fallback': False})), sb_stage.SponsorBlockDeferred)


def test_acquire_marks_present_run_in_sponsorblock_mode_not_early():
    run = _acquire(_unpublished(), marks=RAW_MARK)
    assert run.mode == 'sponsorblock' and [m['sb_uuid'] for m in run.markers] == ['u1']
    assert 'early_patterns' not in (run.note or '')


def test_acquire_state_llm_runs_the_llm_not_the_early_pass():
    assert _acquire(_unpublished('llm'), marks=[]).mode == 'llm'


def test_acquire_manual_or_requested_runs_are_not_early():
    assert _acquire(_unpublished(), marks=[], reprocess_mode='reprocess').mode == 'llm'
    assert _acquire(_unpublished(reprocess_requested_at='2026-10-29T10:00:00Z'), marks=[]).mode == 'llm'
    assert _acquire(_unpublished(), marks=[], podcast=dict(PODCAST, detection_mode='cue_only')).mode == 'llm'
    assert _acquire(_unpublished(), marks=[], podcast=dict(PODCAST, youtube_source_kind='oneoff')).mode == 'llm'


def test_acquire_failed_lookup_during_the_run_defers_instead_of_running_the_early_pass():
    out = _acquire(_unpublished(), marks=None)
    assert isinstance(out, sb_stage.SponsorBlockDeferred) and 'request failed' in str(out)


def test_acquire_unreachable_sponsorblock_defers_the_early_pass():
    out = _acquire(_unpublished(), marks=[], unreachable=True)
    assert isinstance(out, sb_stage.SponsorBlockDeferred) and 'unreachable' in str(out)


def test_acquire_follow_up_with_marks_cuts_them_without_the_llm():
    run = _acquire(_early('probing', 2), marks=RAW_MARK)
    assert run.mode == 'sponsorblock' and run.note is None and [m['sb_uuid'] for m in run.markers] == ['u1']


def test_acquire_follow_up_after_the_probes_ran_out_runs_the_llm():
    assert _acquire(_early('llm', 3), marks=[]).mode == 'llm'


def test_acquire_follow_up_when_the_marks_vanished_defers_and_keeps_the_early_version():
    out = _acquire(_early('probing', 2), marks=[])
    assert isinstance(out, sb_stage.SponsorBlockDeferred) and out.keep_state is False
    assert out.next_check_at is not None


def test_acquire_follow_up_at_the_ceiling_runs_the_llm_when_it_is_allowed():
    assert _acquire(_early('exhausted', 3), marks=[], settings=_settings(llm_fallback=True)).mode == 'llm'
    off = _settings(llm_fallback=False, ceiling_llm_fallback=True)
    assert _acquire(_early('exhausted', 3), marks=[], settings=off).mode == 'llm'


def test_acquire_follow_up_at_the_ceiling_keeps_the_early_version_instead_of_passthrough():
    off = _settings(llm_fallback=False, ceiling_llm_fallback=False)
    out = _acquire(_early('exhausted', 3), marks=[], settings=off)
    assert isinstance(out, sb_stage.SponsorBlockDeferred) and out.keep_state is True and out.next_check_at is None
    out = _acquire(_row('exhausted', 3, status='pending'), marks=[], settings=off)
    assert out.mode == 'passthrough' and out.note == 'no_marks'


def test_acquire_follow_up_without_captions_never_replaces_the_early_version_with_passthrough():
    out = _acquire(_early('exhausted', 3), marks=[], captions=False)
    assert isinstance(out, sb_stage.SponsorBlockDeferred) and out.keep_state is True


# ---- the run sequences ----

class FakeDb:
    """The slice of the database the watcher, acquire, after_success and the failure handler touch."""

    def __init__(self, row):
        self.row = row

    def update_episode_sponsorblock_by_pk(self, pk, **fields):
        self.row.update(fields)

    def update_episode_sponsorblock(self, slug, episode_id, **fields):
        self.row.update(fields)

    def upsert_episode(self, slug, episode_id, **fields):
        self.row.update(fields)

    def get_episode(self, slug, episode_id):
        return dict(self.row)

    def get_podcast_by_slug(self, slug):
        return PODCAST

    def auto_process_block(self, slug, podcast=None):
        return None

    def record_client_event(self, event_type, **fields):
        return None


class Sequence:
    """Drives tick rows and queued runs against one in-memory episode row."""

    def __init__(self, row, settings):
        self.db = FakeDb(row)
        self.settings = settings
        self.queued = []
        self.runs = []
        self.now = NOW

    @property
    def row(self):
        return self.db.row

    def tick(self, marks):
        due = dict(self.row, sb_next_check_at=(self.now - timedelta(seconds=1)).isoformat())
        raw = RAW_MARK if marks else []
        with patch.object(watch.sponsorblock, 'fetch_segments', return_value=raw), \
                patch.object(watch, 'queue_for_processing',
                             side_effect=lambda db, row, podcast: self.queued.append(row['episode_id']) or True), \
                patch.object(watch.yt_settings, 'resolve_feed', return_value=self.settings):
            self.row['sb_next_check_at'] = due['sb_next_check_at']
            watch._process_row(self.db, due, PODCAST, self.now, self.settings, False)
        self.now += timedelta(minutes=30)

    def run(self, marks):
        """The queued run: acquire, then publish (after_success) or step aside (failure handler)."""
        snapshot = dict(self.row)
        self.row['status'] = 'processing'
        with patch.object(sb_stage, 'db', self.db), patch.object(failure, 'db', self.db), \
                patch.object(failure.common, '_require_publication_owner'), \
                patch.object(failure.common, '_publish_status'), patch.object(failure, 'finalize'), \
                patch.object(failure.streaming_jit, 'retire_stream'):
            run = _acquire_with(self.db, snapshot, RAW_MARK if marks else [], self.settings)
            if isinstance(run, sb_stage.SponsorBlockDeferred):
                failure._handle_processing_failure('example-podcast', 'ep1', 'T', 'P', snapshot, run, 0.0)
                self.runs.append(run)
                return run
            self.row['status'] = 'processed'
            sb_stage.after_success('example-podcast', 'ep1', run, snapshot)
        self.runs.append(run)
        return run


def _acquire_with(db, snapshot, raw, settings):
    with patch.object(sb_stage, 'db', db):
        return _acquire(snapshot, marks=raw, settings=settings)


def _fresh_row():
    return _row('waiting', 0, published=NOW - timedelta(minutes=70))


def test_sequence_early_run_then_marks_recut_without_the_llm():
    seq = Sequence(_fresh_row(), _settings())
    seq.tick(marks=False)
    assert seq.queued == ['ep1'] and seq.row['sb_state'] == 'probing' and seq.row['sb_attempts'] == 1
    check = seq.row['sb_next_check_at']
    assert check is not None
    run = seq.run(marks=False)
    assert run.mode == 'patterns'
    assert seq.row['status'] == 'processed' and seq.row['sb_state'] == 'probing'
    assert seq.row['sb_attempts'] == 1 and seq.row['sb_next_check_at'] == check
    assert seq.row['sb_note'] == 'early_patterns' and seq.row['sb_last_error'] is None
    seq.tick(marks=True)
    assert seq.queued == ['ep1', 'ep1'] and seq.row['sb_state'] == 'probing'
    assert seq.row['sb_next_check_at'] is not None
    run = seq.run(marks=True)
    assert run.mode == 'sponsorblock'
    assert seq.row['sb_state'] == 'done' and seq.row['status'] == 'processed'
    assert 'early_patterns' not in (seq.row['sb_note'] or '')
    assert seq.row['sb_segment_uuids'] == '["u1"]'


def test_sequence_probes_run_out_and_the_llm_run_replaces_the_early_version():
    seq = Sequence(_fresh_row(), _settings(probe_attempts=2))
    seq.tick(marks=False)
    assert seq.run(marks=False).mode == 'patterns'
    seq.tick(marks=False)
    assert seq.row['sb_state'] == 'llm' and seq.queued == ['ep1', 'ep1']
    assert seq.row['sb_next_check_at'] is not None
    assert seq.run(marks=False).mode == 'llm'
    assert seq.row['sb_state'] == 'llm' and seq.row['sb_next_check_at'] is None
    assert seq.row['status'] == 'processed' and 'early_patterns' not in (seq.row['sb_note'] or '')


def test_sequence_without_llm_fallback_keeps_the_early_version_through_the_ceiling():
    s = _settings(probe_attempts=1, llm_fallback=False, ceiling_llm_fallback=False)
    seq = Sequence(_fresh_row(), s)
    seq.tick(marks=False)
    assert seq.row['sb_state'] == 'watching' and seq.queued == ['ep1']
    assert seq.run(marks=False).mode == 'patterns'
    seq.row['published_at'] = (NOW - timedelta(days=8)).isoformat()
    seq.tick(marks=False)
    assert seq.row['sb_state'] == 'exhausted' and seq.queued == ['ep1']
    assert seq.row['status'] == 'processed' and seq.row['sb_next_check_at'] is None
    assert 'early_patterns' in seq.row['sb_note']


def test_sequence_ceiling_with_llm_allowed_replaces_the_early_version():
    s = _settings(probe_attempts=1, llm_fallback=False, ceiling_llm_fallback=True)
    seq = Sequence(_fresh_row(), s)
    seq.tick(marks=False)
    seq.run(marks=False)
    seq.row['published_at'] = (NOW - timedelta(days=8)).isoformat()
    seq.tick(marks=False)
    assert seq.queued == ['ep1', 'ep1'] and seq.row['sb_state'] == 'exhausted'
    assert seq.run(marks=False).mode == 'llm'
    assert seq.row['status'] == 'processed' and seq.row['sb_state'] == 'exhausted'


def test_sequence_setting_off_waits_without_processing():
    seq = Sequence(_fresh_row(), _settings(early_pattern_pass=False))
    seq.tick(marks=False)
    assert seq.queued == [] and seq.row['sb_state'] == 'probing' and seq.row['status'] == 'discovered'


def test_early_run_in_flight_is_not_probed():
    row = _fresh_row()
    row['status'] = 'processing'
    seq = Sequence(row, _settings())
    seq.tick(marks=False)
    assert seq.queued == [] and seq.row['sb_attempts'] == 0


# ---- a deferral or failure never un-publishes ----

def _fail(episode_data, error):
    row = dict(episode_data, status='processing')
    db = FakeDb(row)
    with patch.object(failure, 'db', db), patch.object(sb_stage, 'db', db), \
            patch.object(failure.common, '_require_publication_owner'), \
            patch.object(failure.common, '_publish_status'), patch.object(failure, 'finalize') as fin, \
            patch.object(failure.streaming_jit, 'retire_stream'):
        failure._handle_processing_failure('example-podcast', 'ep1', 'T', 'P', episode_data, error, 0.0)
    return row, fin


@pytest.mark.parametrize('error', [
    RuntimeError('boom'), ValueError('bad'), TimeoutError('slow')])
def test_failed_follow_up_leaves_the_published_version_and_retries_from_the_schedule(error):
    row, fin = _fail(_early('probing', 2, retry_count=0), error)
    assert row['status'] == 'processed' and row['error_message'] is None
    assert row['retry_count'] == 1 and row['sb_next_check_at'] is not None
    assert row['sb_last_error'] == 'Run failed, early version kept'
    fin._record_history_row.assert_called_once()


def test_failed_follow_up_gives_up_after_the_retry_budget_but_stays_published():
    row, _ = _fail(_early('llm', 3, retry_count=3), RuntimeError('boom'))
    assert row['status'] == 'processed' and row['sb_next_check_at'] is None


def test_deferred_follow_up_leaves_the_published_version():
    err = sb_stage.SponsorBlockDeferred('No SponsorBlock marks yet', '2026-10-29T18:00:00+00:00')
    row, fin = _fail(_early('probing', 2), err)
    assert row['status'] == 'processed' and row['sb_state'] == 'probing'
    assert row['sb_next_check_at'] == '2026-10-29T18:00:00+00:00'
    fin._record_history_row.assert_not_called()


def test_keep_deferral_leaves_state_and_published_version_untouched():
    err = sb_stage.SponsorBlockDeferred('kept', None, keep_state=True)
    row, _ = _fail(_early('exhausted', 3), err)
    assert row['status'] == 'processed' and row['sb_state'] == 'exhausted' and row['sb_last_error'] is None
    assert row['sb_next_check_at'] is None and row['sb_note'] == 'early_patterns'


def test_failed_early_run_on_an_unpublished_episode_follows_the_normal_ladder():
    row, _ = _fail(_row('probing', 1, status='pending'), RuntimeError('boom'))
    assert row['status'] == 'permanently_failed'


def test_manual_reprocess_of_an_early_published_episode_is_not_a_follow_up():
    stamped = _early('probing', 2, reprocess_requested_at='2026-10-29T10:00:00Z')
    assert sponsorblock.early_follow_up(stamped) is False
    assert sponsorblock.early_follow_up(_early('probing', 2)) is True
    assert sponsorblock.early_follow_up(_early('done', 2)) is False
    assert sponsorblock.early_follow_up(_row('probing', 2, status='processed')) is False


# ---- the database accepts the follow-up ----

def test_queueing_an_already_processed_episode_accepts_it_and_leaves_its_row_alone(temp_db):
    temp_db.create_podcast('example-podcast', 'youtube://playlist/PL1', 'YT', feed_type='youtube')
    temp_db.upsert_episode('example-podcast', 'ep1', title='T', original_url=URL, status='processed',
                           processed_file='episodes/ep1.mp3')
    temp_db.update_episode_sponsorblock('example-podcast', 'ep1', sb_state='probing', sb_attempts=1,
                                        sb_next_check_at='2026-10-29T12:00:00+00:00', sb_note='early_patterns')
    pk = temp_db.get_episode('example-podcast', 'ep1')['id']
    queue_id = temp_db.upsert_episode_for_processing('example-podcast', 'ep1', URL, 'T', expected_episode_pk=pk)
    assert queue_id is not None
    episode = temp_db.get_episode('example-podcast', 'ep1')
    assert episode['status'] == 'processed' and episode['reprocess_mode'] is None
    assert episode['processed_file'] == 'episodes/ep1.mp3'
    due = temp_db.get_due_sponsorblock_episodes('2026-10-29T13:00:00+00:00')
    assert [(r['status'], r['sb_note'], r['reprocess_requested_at']) for r in due] == [
        ('processed', 'early_patterns', None)]
    assert sponsorblock.early_published(due[0]) is True


# ---- labels, settings, learning ----

def test_early_run_has_its_own_label_and_summary_line():
    assert PROCESSING_MODE_LABELS['patterns'] == 'Known ads only'
    assert 'Mode: Known ads only' in format_processing_summary(0, 3600.0, 3600.0, 'patterns')


def test_early_run_learns_nothing_new():
    detector = AdDetector.__new__(AdDetector)
    detector.db = None
    ad = {'start': 50.0, 'end': 58.0, 'was_cut': True, 'confidence': 0.99, 'sponsor': 'Acme'}
    for stage in ('text_pattern', 'fingerprint'):
        assert detector._ad_passes_learning_filters(dict(ad, detection_stage=stage), 0.8) is False
    assert detector._ad_passes_learning_filters(dict(ad, detection_stage='claude'), 0.8) is True


def test_setting_defaults_on_and_loads_from_the_database():
    from youtube import settings as yt_settings
    assert yt_settings.DEFAULTS['youtube_early_pattern_pass'] is True
    db = MagicMock()
    db.get_setting_bool.side_effect = lambda key, default=False: False if key == 'youtube_early_pattern_pass' else default
    db.get_setting_int.side_effect = lambda key, default=0: default
    db.get_setting.return_value = ''
    assert yt_settings.load_global(db).early_pattern_pass is False
    assert yt_settings.resolve_feed(db, dict(PODCAST)).early_pattern_pass is False
