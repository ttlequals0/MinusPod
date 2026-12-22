"""Audio on reviewer calls: attach, every failure path back to text only, logging, marker field."""
import logging
from unittest.mock import MagicMock, patch

import httpx
import openai
import pytest

from tests.app_bootstrap import bootstrap
bootstrap('reviewer_audio_review_test_')

import reviewer_audio
from ad_reviewer import ReviewVerdict, stamp_reviewer_fields
from cancel import ProcessingCancelled
from config import PROVIDER_ANTHROPIC, PROVIDER_OPENROUTER
from llm_client import ProviderRateLimitedError
from llm_route import Route
from main_app.pipeline import review as review_stage
from tests.unit.reviewer_test_utils import REVIEW_PROMPTS, _build_reviewer, _mock_episode_meta, _resp
from utils import llm_call

def _mock_segments():
    return [
        {'start': 0.0, 'end': 60.0, 'text': 'show content'},
        {'start': 60.0, 'end': 120.0, 'text': 'before ad'},
        {'start': 120.0, 'end': 180.0, 'text': 'ad sponsor pitch'},
        {'start': 180.0, 'end': 240.0, 'text': 'after ad'},
        {'start': 240.0, 'end': 300.0, 'text': 'more show content'},
    ]


CONFIRMED = '[{"start": 120.0, "end": 180.0, "confidence": 0.95, "reason": "Confirmed sponsor read"}]'


def _route(provider=PROVIDER_OPENROUTER):
    return Route(phase='review', provider_key=provider, model_id='audio-model', base_url=None,
                 slot='primary', credential_slot='primary', account_id=None)


def _status_error(status, message):
    response = httpx.Response(status, request=httpx.Request('POST', 'http://example.com'))
    cls = {400: openai.BadRequestError, 500: openai.InternalServerError}[status]
    return cls(message, response=response, body=None)


@pytest.fixture
def original(tmp_path):
    path = tmp_path / 'episode.mp3'
    path.write_bytes(b'original')
    return str(path)


@pytest.fixture
def env(monkeypatch):
    """Audio switched on, probe heard, a fake cutter; returns the knobs a test turns."""
    knobs = {'enabled': True, 'probe': 'heard', 'cut': MagicMock(return_value=b'mp3-bytes' * 100),
             'marked': []}
    monkeypatch.setattr(reviewer_audio, 'reviewer_audio_enabled', lambda: knobs['enabled'])
    monkeypatch.setattr(reviewer_audio, 'reviewer_audio_padding_seconds', lambda: 30)
    monkeypatch.setattr(reviewer_audio, 'ensure_probe', lambda db, route, client=None: {'state': knobs['probe']})
    monkeypatch.setattr(reviewer_audio, 'slice_to_mp3', lambda *a, **k: knobs['cut'](*a, **k))
    monkeypatch.setattr(reviewer_audio, 'mark_rejected',
                        lambda db, route, message: knobs['marked'].append(message))
    monkeypatch.setattr(reviewer_audio, 'get_audio_duration', lambda path: 3000.0)
    return knobs


def _reviewer(provider=PROVIDER_OPENROUTER):
    reviewer = _build_reviewer({**REVIEW_PROMPTS, 'review_max_boundary_shift': '60'})
    reviewer._resolve_route = lambda *a, **k: _route(provider)
    return reviewer


def _review(reviewer, path, ads=None, caplog=None):
    ads = ads or [{'start': 120.0, 'end': 180.0, 'confidence': 0.9}]
    return reviewer.review(
        accepted_ads=ads, resurrection_eligible=[], segments=_mock_segments(),
        episode_meta=_mock_episode_meta(), pass_num=1, pass_model='claude-test',
        original_audio_path=path)


def _scripted(*outcomes):
    """A call_llm_for_window stand-in answering each call from the script; records the kwargs."""
    calls = []
    script = list(outcomes)

    def fake(**kwargs):
        calls.append(kwargs)
        outcome = script.pop(0) if len(script) > 1 else script[0]
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    fake.calls = calls
    return fake


def _audio_records(caplog):
    return [r for r in caplog.records if r.name == 'reviewer_audio' and 'Reviewer audio=' in r.message]


# ---- happy path ----

def test_clips_ride_on_the_call_with_the_prompt_note_and_the_marker_says_used(env, original, caplog):
    fake = _scripted((_resp(CONFIRMED), None))
    reviewer = _reviewer()
    with patch('ad_reviewer.call_llm_for_window', fake), caplog.at_level(logging.INFO):
        result = _review(reviewer, original)
    assert result.verdicts[0].verdict == 'confirmed'
    (call,) = fake.calls
    assert [(c.start, c.end, c.format) for c in call['audio']] == [(90.0, 210.0, 'mp3')]
    assert 'covering episode seconds 90.0-210.0' in call['prompt']
    assert 'outranks the transcript' in call['prompt']
    assert result.verdicts[0].audio_review == {'state': 'used', 'reason': '1 clip, 120 s'}
    (line,) = _audio_records(caplog)
    assert line.levelno == logging.INFO
    assert 'audio=attached clip=90.0-210.0s bytes=900' in line.message
    assert '[test-pod:ep1]' in line.message


def test_the_per_episode_summary_line_counts_clips_seconds_and_fallbacks(env, original, caplog):
    fake = _scripted((_resp(CONFIRMED), None))
    with patch('ad_reviewer.call_llm_for_window', fake), caplog.at_level(logging.INFO):
        _review(_reviewer(), original)
    (summary,) = [r for r in caplog.records if 'Reviewer audio summary' in r.message]
    assert 'clips=1 seconds=120 bytes=900 text_only_fallbacks=0' in summary.message


def test_the_marker_gets_audio_review_and_a_text_only_rerun_clears_it():
    ad = {'start': 120.0, 'end': 180.0}
    used = ReviewVerdict(pool='accepted', pass_num=1, verdict='confirmed', original_start=120.0,
                         original_end=180.0, audio_review={'state': 'used', 'reason': '1 clip, 120 s'})
    review_stage._apply_reviewer_verdict_to_ad(ad, used)
    assert ad['audioReview'] == {'state': 'used', 'reason': '1 clip, 120 s'}
    plain = ReviewVerdict(pool='accepted', pass_num=1, verdict='confirmed', original_start=120.0,
                          original_end=180.0)
    stamp_reviewer_fields(ad, plain)
    assert 'audioReview' not in ad


def test_a_pass_2_stamp_leaves_the_pass_1_audio_note_alone():
    ad = {'start': 120.0, 'end': 180.0, 'audioReview': {'state': 'failed', 'reason': 'provider_error'}}
    stamp_reviewer_fields(ad, ReviewVerdict(pool='accepted', pass_num=2, verdict='confirmed',
                                            original_start=120.0, original_end=180.0))
    assert ad['audioReview'] == {'state': 'failed', 'reason': 'provider_error'}


def test_a_failed_audio_review_reaches_the_marker_and_survives_a_hold():
    ad = {'start': 120.0, 'end': 180.0}
    verdict = ReviewVerdict(pool='accepted', pass_num=1, verdict='reject', original_start=120.0,
                            original_end=180.0, inconclusive_hold=True,
                            audio_review={'state': 'failed', 'reason': 'extract_failed'})
    review_stage._apply_reviewer_verdict_to_ad(ad, verdict)
    assert ad['audioReview'] == {'state': 'failed', 'reason': 'extract_failed'}


# ---- the hard rule: every audio failure falls back to the same review, text only ----

def _assert_fell_back(result, fake, caplog, reason, *, error_logged=True):
    assert result.verdicts[0].verdict == 'confirmed', 'the review still came back'
    assert result.verdicts[0].audio_review == {'state': 'failed', 'reason': reason}
    text_only = fake.calls[-1]
    assert 'audio' not in text_only
    assert 'Audio:' not in text_only['prompt']
    errors = [r for r in _audio_records(caplog) if r.levelno == logging.ERROR]
    assert len(errors) == 1 and f'reason={reason}' in errors[0].message
    assert 'segment=120.0-180.0s' in errors[0].message and '[test-pod:ep1]' in errors[0].message
    assert 'text-only review used' in errors[0].message
    (summary,) = [r for r in caplog.records if 'Reviewer audio summary' in r.message]
    assert 'text_only_fallbacks=1' in summary.message
    return errors[0]


def test_an_extraction_error_reviews_text_only_and_logs_an_error(env, original, caplog):
    env['cut'].side_effect = RuntimeError('ffmpeg exploded')
    fake = _scripted((_resp(CONFIRMED), None))
    with patch('ad_reviewer.call_llm_for_window', fake), caplog.at_level(logging.INFO):
        result = _review(_reviewer(), original)
    assert len(fake.calls) == 1  # never sent audio, so a single text-only call
    error = _assert_fell_back(result, fake, caplog, 'extract_failed')
    assert 'ffmpeg exploded' in error.message


def test_ffmpeg_missing_reviews_text_only(env, original, caplog):
    env['cut'].side_effect = FileNotFoundError('ffmpeg')
    fake = _scripted((_resp(CONFIRMED), None))
    with patch('ad_reviewer.call_llm_for_window', fake), caplog.at_level(logging.INFO):
        result = _review(_reviewer(), original)
    _assert_fell_back(result, fake, caplog, 'extract_failed')


def test_a_provider_that_refuses_the_audio_gets_the_same_review_text_only(env, original, caplog):
    refusal = _status_error(400, 'input_audio content part is not supported')
    fake = _scripted((None, refusal), (_resp(CONFIRMED), None))
    with patch('ad_reviewer.call_llm_for_window', fake), caplog.at_level(logging.INFO):
        result = _review(_reviewer(), original)
    assert len(fake.calls) == 2 and 'audio' in fake.calls[0]
    error = _assert_fell_back(result, fake, caplog, 'rejected_at_runtime')
    assert 'input_audio' in error.message
    assert len(env['marked']) == 1, 'the route is marked rejected'


def test_later_candidates_in_the_run_go_text_only_after_a_runtime_rejection(env, original, caplog):
    refusal = _status_error(400, 'audio input is not supported')
    fake = _scripted((None, refusal), (_resp(CONFIRMED), None))
    ads = [{'start': 120.0, 'end': 180.0, 'confidence': 0.9}, {'start': 400.0, 'end': 450.0, 'confidence': 0.9}]
    with patch('ad_reviewer.call_llm_for_window', fake), caplog.at_level(logging.INFO), \
            patch('ad_reviewer._resolve_reviewer_parallel_ads', return_value=1):
        result = _review(_reviewer(), original, ads=ads)
    assert [('audio' in c) for c in fake.calls] == [True, False, False]
    assert len(result.verdicts) == 2
    second = result.verdicts[1]
    assert second.audio_review is None
    assert any('reason=unsupported' in r.message and r.levelno == logging.INFO for r in _audio_records(caplog))


def test_a_server_error_on_the_audio_call_reviews_text_only(env, original, caplog):
    fake = _scripted((None, _status_error(500, 'upstream exploded')), (_resp(CONFIRMED), None))
    with patch('ad_reviewer.call_llm_for_window', fake), caplog.at_level(logging.INFO):
        result = _review(_reviewer(), original)
    _assert_fell_back(result, fake, caplog, 'provider_error')
    assert env['marked'] == [], 'a 5xx leaves the capability alone'


def test_a_timeout_on_the_audio_call_reviews_text_only(env, original, caplog):
    fake = _scripted((None, TimeoutError('timed out')), (_resp(CONFIRMED), None))
    with patch('ad_reviewer.call_llm_for_window', fake), caplog.at_level(logging.INFO):
        result = _review(_reviewer(), original)
    _assert_fell_back(result, fake, caplog, 'provider_error')
    assert env['marked'] == []


def test_an_exception_out_of_the_audio_call_is_caught(env, original, caplog):
    fake = _scripted(RuntimeError('socket closed'), (_resp(CONFIRMED), None))
    with patch('ad_reviewer.call_llm_for_window', fake), caplog.at_level(logging.INFO):
        result = _review(_reviewer(), original)
    _assert_fell_back(result, fake, caplog, 'provider_error')


def test_a_malformed_answer_to_the_audio_call_is_repeated_text_only(env, original, caplog):
    fake = _scripted((_resp('this is not json'), None), (_resp(CONFIRMED), None))
    with patch('ad_reviewer.call_llm_for_window', fake), caplog.at_level(logging.INFO):
        result = _review(_reviewer(), original)
    _assert_fell_back(result, fake, caplog, 'unparseable_response')


def test_the_provider_message_in_the_error_log_is_redacted(env, original, caplog):
    fake = _scripted((None, _status_error(400, 'audio refused, header Bearer abcdef1234567890abcdef')),
                     (_resp(CONFIRMED), None))
    with patch('ad_reviewer.call_llm_for_window', fake), caplog.at_level(logging.INFO):
        _review(_reviewer(), original)
    text = ' '.join(r.getMessage() for r in caplog.records)
    assert 'abcdef1234567890abcdef' not in text


def test_a_failing_text_only_repeat_is_the_ordinary_review_failure_not_a_crash(env, original, caplog):
    fake = _scripted((None, _status_error(400, 'audio refused')), (None, TimeoutError('still down')))
    with patch('ad_reviewer.call_llm_for_window', fake), caplog.at_level(logging.INFO):
        result = _review(_reviewer(), original)
    assert len(fake.calls) == 2
    assert result.verdicts[0].verdict == 'failure'  # exactly what a text-only run does on a dead provider


def test_a_held_rate_limit_still_defers_the_episode_as_before(env, original):
    held = ProviderRateLimitedError('held', retry_after_seconds=60.0)
    fake = _scripted((None, held))
    with patch('ad_reviewer.call_llm_for_window', fake):
        with pytest.raises(ProviderRateLimitedError):
            _review(_reviewer(), original)
    assert len(fake.calls) == 1


def test_a_cancellation_is_not_swallowed(env, original):
    fake = _scripted(ProcessingCancelled('stop'))
    with patch('ad_reviewer.call_llm_for_window', fake):
        with pytest.raises(ProcessingCancelled):
            _review(_reviewer(), original)


# ---- expected text-only reasons: no marker field; disabled and no_original log at DEBUG ----

@pytest.mark.parametrize('setup,reason,path_ok,level', [
    (lambda env: env.update(enabled=False), 'disabled', True, logging.DEBUG),
    (lambda env: env.update(probe='deaf'), 'unsupported', True, logging.INFO),
    (lambda env: None, 'no_original', False, logging.DEBUG),
])
def test_expected_reasons_log_quietly_and_store_nothing(env, original, caplog, setup, reason, path_ok, level):
    setup(env)
    fake = _scripted((_resp(CONFIRMED), None))
    with patch('ad_reviewer.call_llm_for_window', fake), caplog.at_level(logging.DEBUG):
        result = _review(_reviewer(), original if path_ok else None)
    assert result.verdicts[0].audio_review is None
    (line,) = _audio_records(caplog)
    assert line.levelno == level and f'audio=none reason={reason}' in line.message
    assert 'audio' not in fake.calls[0] and 'Audio:' not in fake.calls[0]['prompt']
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]


def test_a_provider_without_an_encoder_stays_text_only(env, original, caplog):
    fake = _scripted((_resp(CONFIRMED), None))
    with patch('ad_reviewer.call_llm_for_window', fake), caplog.at_level(logging.INFO):
        result = _review(_reviewer(PROVIDER_ANTHROPIC), original)
    assert result.verdicts[0].audio_review is None
    assert 'audio' not in fake.calls[0]
    assert 'reason=unsupported' in _audio_records(caplog)[0].message


def test_the_episode_cap_is_an_expected_reason(env, original, caplog):
    fake = _scripted((_resp(CONFIRMED), None))
    with patch('ad_reviewer.call_llm_for_window', fake), caplog.at_level(logging.INFO), \
            patch.object(reviewer_audio, 'EPISODE_AUDIO_CAP_SECONDS', 10.0):
        result = _review(_reviewer(), original)
    assert result.verdicts[0].audio_review is None
    assert 'reason=episode_cap' in ' '.join(r.message for r in _audio_records(caplog))
    assert 'audio' not in fake.calls[0]


# ---- disabled means unchanged ----

def test_disabled_sends_the_same_request_as_before_the_feature(env, original):
    """Switch off: no audio argument, bare prompt string in the one user message."""
    env['enabled'] = False
    sent = []

    def ledger(client, kwargs, model, **_):
        sent.append(kwargs)
        return _resp(CONFIRMED)

    reviewer = _reviewer()
    with patch.object(llm_call, '_ledger_call_once', side_effect=ledger):
        result = _review(reviewer, original)
    assert result.verdicts[0].verdict == 'confirmed'
    (kwargs,) = sent
    (message,) = kwargs['messages']
    assert message['role'] == 'user' and isinstance(message['content'], str)
    assert 'Audio:' not in message['content']
    expected = reviewer._build_user_prompt(
        ad={'start': 120.0, 'end': 180.0, 'confidence': 0.9}, segments=_mock_segments(),
        episode_meta=_mock_episode_meta(), pool='accepted', max_shift=60)
    assert message['content'] == expected


def test_enabled_sends_the_clip_as_an_audio_part_in_the_same_message(env, original):
    sent = []

    def ledger(client, kwargs, model, **_):
        sent.append(kwargs)
        return _resp(CONFIRMED)

    with patch.object(llm_call, '_ledger_call_once', side_effect=ledger):
        _review(_reviewer(), original)
    (message,) = sent[0]['messages']
    assert [p['type'] for p in message['content']] == ['text', 'input_audio']
    assert message['content'][1]['input_audio']['format'] == 'mp3'


def test_calls_made_directly_without_a_run_stay_text_only():
    reviewer = _build_reviewer({**REVIEW_PROMPTS, 'review_max_boundary_shift': '60'})
    fake = _scripted((_resp(CONFIRMED), None))
    with patch('ad_reviewer.call_llm_for_window', fake):
        verdict, _ad = reviewer._review_single(
            ad={'start': 120.0, 'end': 180.0, 'confidence': 0.9}, pool='accepted', pass_num=1,
            segments=_mock_segments(), episode_meta=_mock_episode_meta(), system_prompt='s',
            model='claude-test', max_shift=60)
    assert verdict.verdict == 'confirmed' and verdict.audio_review is None
    assert 'audio' not in fake.calls[0]
