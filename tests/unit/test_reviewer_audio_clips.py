"""Clip planning, extraction from a real file, caps, temp-file cleanup and the concurrency bounds."""
import logging
import subprocess
import tempfile
import threading
import time
from unittest.mock import patch

import pytest

from tests.app_bootstrap import bootstrap
bootstrap('reviewer_audio_clips_test_')

import reviewer_audio
from reviewer_audio import ReviewerAudioRun, plan_clips
from config import PROVIDER_ANTHROPIC, PROVIDER_OPENROUTER
from llm_route import Route

ROUTE = Route(phase='review', provider_key=PROVIDER_OPENROUTER, model_id='audio-model',
              base_url=None, slot='primary', credential_slot='primary', account_id=None)


@pytest.fixture(scope='module')
def original(tmp_path_factory):
    path = tmp_path_factory.mktemp('orig') / 'episode.mp3'
    subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'sine=frequency=440:duration=400',
                    '-ac', '1', '-b:a', '64k', str(path)], check=True)
    return str(path)


def _run(original_path, *, enabled=True, padding=30, state='heard'):
    run = ReviewerAudioRun(None, slug='example-podcast', episode_id='a1b2c3d4e5f6',
                           original_path=original_path, enabled=enabled)
    run._padding = padding
    patcher = patch('reviewer_audio.ensure_probe', return_value={'state': state})
    patcher.start()
    return run, patcher


@pytest.fixture
def run_factory():
    patchers = []

    def make(*args, **kwargs):
        run, patcher = _run(*args, **kwargs)
        patchers.append(patcher)
        return run

    yield make
    for patcher in patchers:
        patcher.stop()


# ---- planning ----

@pytest.mark.parametrize('start,end,padding,duration,expected', [
    (100, 160, 30, None, [(70, 190)]),
    (10, 60, 30, None, [(0, 90)]),
    (350, 390, 30, 400, [(320, 400)]),
    (100, 160, 5, None, [(95, 165)]),
    (100, 130, 60, None, [(40, 190)]),
])
def test_one_clip_is_padded_and_clamped_to_the_file(start, end, padding, duration, expected):
    assert plan_clips(start, end, padding, duration) == expected


def test_a_long_candidate_sends_its_first_and_last_30_seconds_with_padding():
    assert plan_clips(100, 400, 30) == [(70, 160), (340, 430)]
    assert plan_clips(100, 400, 60) == [(40, 190), (310, 460)]


def test_edge_clips_never_pass_the_cap_and_clamp_to_the_file():
    for start, end, pad in ((100, 400, 60), (0, 400, 60), (100, 400, 5)):
        for lo, hi in plan_clips(start, end, pad):
            assert hi - lo <= reviewer_audio.CLIP_MAX_SECONDS
    assert plan_clips(0, 300, 30, duration=300)[0][0] == 0
    assert plan_clips(0, 300, 30, duration=300)[-1][1] == 300


def test_a_window_just_over_the_cap_with_overlapping_edges_shrinks_to_one_clip():
    clips = plan_clips(100, 140, 60)
    assert len(clips) == 1 and clips[0][1] - clips[0][0] == pytest.approx(reviewer_audio.CLIP_MAX_SECONDS)
    assert clips[0][0] > 40 and clips[0][1] < 200


def test_a_window_past_the_end_of_the_file_is_empty():
    assert plan_clips(500, 520, 30, duration=100) == []


def test_the_prompt_note_names_the_ranges_and_the_priority():
    clips = [reviewer_audio.AudioClip(b'', 'mp3', 70.0, 190.0), reviewer_audio.AudioClip(b'', 'mp3', 340.0, 430.0)]
    note = reviewer_audio.audio_prompt_note(clips)
    assert '70.0-190.0, 340.0-430.0' in note
    assert 'episode seconds' in note and 'outranks the transcript' in note and 'wording' in note
    assert note.isascii()
    assert 'a clip' in reviewer_audio.audio_prompt_note(clips[:1])


# ---- begin(): expected reasons ----

def test_off_sends_nothing(run_factory, original):
    attempt = run_factory(original, enabled=False).begin(ROUTE, PROVIDER_OPENROUTER, 'audio-model', 100, 160)
    assert (attempt.reason, attempt.state, attempt.clips) == ('disabled', None, [])
    assert attempt.marker_value() is None


@pytest.mark.parametrize('path', [None, '/nonexistent/original.mp3'])
def test_no_retained_original_is_an_expected_reason(run_factory, path):
    attempt = run_factory(path).begin(ROUTE, PROVIDER_OPENROUTER, 'audio-model', 100, 160)
    assert (attempt.reason, attempt.state) == ('no_original', None)
    assert attempt.marker_value() is None


@pytest.mark.parametrize('state', ['deaf', 'rejected', 'error', 'untested'])
def test_a_probe_state_other_than_heard_keeps_audio_off(run_factory, original, state):
    attempt = run_factory(original, state=state).begin(ROUTE, PROVIDER_OPENROUTER, 'audio-model', 100, 160)
    assert (attempt.reason, attempt.clips) == ('unsupported', [])
    assert attempt.marker_value() is None


def test_a_provider_without_an_encoder_is_unsupported_without_a_probe(run_factory, original):
    run = run_factory(original)
    with patch('reviewer_audio.ensure_probe') as probe:
        attempt = run.begin(ROUTE, PROVIDER_ANTHROPIC, 'claude', 100, 160)
    assert attempt.reason == 'unsupported'
    probe.assert_not_called()


def test_one_probe_lookup_per_route_and_run(run_factory, original):
    run = run_factory(original)
    with patch('reviewer_audio.ensure_probe', return_value={'state': 'heard'}) as probe:
        for start in (50, 150, 250):
            run.begin(ROUTE, PROVIDER_OPENROUTER, 'audio-model', start, start + 20).close()
    assert probe.call_count == 1


def test_parallel_threads_share_one_probe_and_do_not_block_on_it_under_the_main_lock(run_factory, original):
    run = run_factory(original)
    started, release = threading.Event(), threading.Event()
    calls = []

    def slow_probe(*args, **kwargs):
        calls.append(1)
        started.set()
        release.wait(5)
        return {'state': 'heard'}

    results = []
    with patch('reviewer_audio.ensure_probe', side_effect=slow_probe):
        threads = [threading.Thread(target=lambda: results.append(
            run._heard(ROUTE, PROVIDER_OPENROUTER, 'audio-model'))) for _ in range(3)]
        for t in threads:
            t.start()
        assert started.wait(5)
        assert run._lock.acquire(timeout=1)  # probing holds no main lock
        run._lock.release()
        release.set()
        for t in threads:
            t.join(5)
    assert results == [True, True, True] and len(calls) == 1


def test_the_file_duration_is_read_once_and_seen_by_every_thread(run_factory, original):
    run = run_factory(original)
    gate = threading.Event()
    seen = []

    def slow_duration(path):
        gate.wait(5)
        return 400.0

    with patch('reviewer_audio.get_audio_duration', side_effect=slow_duration) as probe:
        threads = [threading.Thread(target=lambda: seen.append(run._file_duration())) for _ in range(3)]
        for t in threads:
            t.start()
        time.sleep(0.2)
        gate.set()
        for t in threads:
            t.join(5)
    assert seen == [400.0, 400.0, 400.0] and probe.call_count == 1


# ---- begin(): real extraction ----

def test_a_clip_is_cut_with_padding_from_the_original(run_factory, original):
    attempt = run_factory(original).begin(ROUTE, PROVIDER_OPENROUTER, 'audio-model', 100, 160)
    try:
        assert [(c.start, c.end, c.format) for c in attempt.clips] == [(70, 190, 'mp3')]
        # 120 s of 32 kbps mono mp3 is about 480 KB
        assert 350_000 < attempt.total_bytes < 650_000
        assert attempt.reserved_bytes == int(120 * reviewer_audio.MP3_BYTES_PER_SECOND)
    finally:
        attempt.close()
    assert attempt.reserved_bytes == 0


def test_a_candidate_past_the_cap_sends_two_clips(run_factory, original):
    attempt = run_factory(original).begin(ROUTE, PROVIDER_OPENROUTER, 'audio-model', 100, 300)
    try:
        assert [(c.start, c.end) for c in attempt.clips] == [(70, 160), (240, 330)]
        assert attempt.seconds == 180
    finally:
        attempt.close()


def test_temp_files_are_removed_after_a_cut_and_after_a_failed_cut(run_factory, original, tmp_path, monkeypatch):
    monkeypatch.setattr(tempfile, 'tempdir', str(tmp_path))
    run = run_factory(original)
    run.begin(ROUTE, PROVIDER_OPENROUTER, 'audio-model', 100, 160).close()
    assert list(tmp_path.iterdir()) == []
    broken = tmp_path / 'broken.mp3'
    broken.write_bytes(b'not audio')
    bad = ReviewerAudioRun(None, slug='s', episode_id='e', original_path=str(broken), enabled=True)
    bad._padding = 30
    attempt = bad.begin(ROUTE, PROVIDER_OPENROUTER, 'audio-model', 100, 160)
    assert (attempt.state, attempt.reason) == ('failed', 'extract_failed')
    assert [p.name for p in tmp_path.iterdir()] == ['broken.mp3']


def test_an_ffmpeg_failure_is_an_extract_failure_not_an_exception(run_factory, original):
    run = run_factory(original)
    with patch('reviewer_audio.slice_to_mp3', side_effect=subprocess.CalledProcessError(1, 'ffmpeg')):
        attempt = run.begin(ROUTE, PROVIDER_OPENROUTER, 'audio-model', 100, 160)
    assert (attempt.state, attempt.reason, attempt.clips) == ('failed', 'extract_failed', [])
    assert attempt.reserved_bytes == 0
    assert attempt.marker_value() == {'state': 'failed', 'reason': 'extract_failed'}


def test_ffmpeg_missing_is_an_extract_failure(run_factory, original):
    run = run_factory(original)
    with patch('reviewer_audio.slice_to_mp3', side_effect=FileNotFoundError('ffmpeg')):
        attempt = run.begin(ROUTE, PROVIDER_OPENROUTER, 'audio-model', 100, 160)
    assert (attempt.state, attempt.reason) == ('failed', 'extract_failed')


def test_a_failed_cut_releases_the_byte_reservation(run_factory, original):
    run = run_factory(original)
    before = reviewer_audio._byte_budget._used
    with patch('reviewer_audio.slice_to_mp3', side_effect=RuntimeError('boom')):
        run.begin(ROUTE, PROVIDER_OPENROUTER, 'audio-model', 100, 160)
    assert reviewer_audio._byte_budget._used == before


# ---- episode cap ----

def test_the_episode_cap_sends_later_candidates_text_only_and_logs_once(run_factory, original, caplog):
    run = run_factory(original, padding=5)
    attempts = []
    with patch.object(reviewer_audio, 'EPISODE_AUDIO_CAP_SECONDS', 250.0), \
            patch('reviewer_audio.slice_to_mp3', return_value=b'x'), \
            caplog.at_level(logging.INFO, logger='reviewer_audio'):
        for start in (10, 100, 200, 300):
            attempts.append(run.begin(ROUTE, PROVIDER_OPENROUTER, 'audio-model', start, start + 60))
    assert [a.reason for a in attempts] == [None, None, None, 'episode_cap']
    assert attempts[-1].marker_value() is None
    assert sum('episode cap' in r.message for r in caplog.records) == 1
    assert run.seconds_sent <= 250.0
    for attempt in attempts:
        attempt.close()


# ---- concurrency bounds ----

def test_ffmpeg_runs_are_bounded(run_factory, original):
    run = run_factory(original)
    active, peak, lock = 0, 0, threading.Lock()

    def slow_slice(*args, **kwargs):
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
        time.sleep(0.05)
        with lock:
            active -= 1
        return b'x'

    with patch('reviewer_audio.slice_to_mp3', side_effect=slow_slice):
        threads = [threading.Thread(target=lambda i=i: run.begin(
            ROUTE, PROVIDER_OPENROUTER, 'audio-model', 10 + i, 20 + i).close()) for i in range(12)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=30)
    assert 1 < peak <= reviewer_audio.MAX_FFMPEG_RUNS


def test_bytes_in_flight_are_bounded_but_a_lone_request_always_runs():
    budget = reviewer_audio._ByteBudget(100)
    budget.acquire(500)  # lone request over the limit still proceeds
    got = threading.Event()

    def second():
        budget.acquire(60)
        got.set()

    thread = threading.Thread(target=second)
    thread.start()
    assert not got.wait(0.2)
    budget.release(500)
    assert got.wait(5)
    thread.join(timeout=5)
    budget.release(60)
    assert budget._used == 0
