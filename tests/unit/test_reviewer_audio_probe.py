"""The reviewer audio probe: states, caching, TTL, key change, no network without an encoder."""
import base64
import io
import json
import random
import wave
from datetime import timedelta
from unittest.mock import MagicMock, patch

import httpx
import openai
import pytest

from tests.app_bootstrap import bootstrap
bootstrap('reviewer_audio_probe_test_')

import reviewer_audio
from config import PROVIDER_ANTHROPIC, PROVIDER_OPENAI_COMPATIBLE, PROVIDER_OPENROUTER
from database import Database
from llm_route import Route
from utils.time import utc_now


def _route(provider=PROVIDER_OPENROUTER, model='audio-model', base_url='https://example.com/v1'):
    return Route(phase='review', provider_key=provider, model_id=model, base_url=base_url,
                 slot='primary', credential_slot='primary', account_id=None)


def clip_kind(wav_b64):
    """'tone' when the base64 wav has loud samples, else 'silent', like a model that hears."""
    with wave.open(io.BytesIO(base64.b64decode(wav_b64))) as w:
        frames = w.readframes(w.getnframes())
    peak = max(abs(int.from_bytes(frames[i:i + 2], 'little', signed=True)) for i in range(0, len(frames), 2))
    return 'tone' if peak > 2000 else 'silent'


def _audio_data(kwargs):
    content = kwargs['messages'][0]['content']
    return next(p for p in content if p['type'] == 'input_audio')['input_audio']['data']


class HearingClient:
    def __init__(self, answer=None, finish_reason=None):
        self.calls = []
        self.answer = answer
        self.finish_reason = finish_reason

    def messages_create(self, **kwargs):
        self.calls.append(kwargs)
        kind = clip_kind(_audio_data(kwargs))
        content = self.answer if self.answer is not None else kind.upper()
        return MagicMock(content=content, finish_reason=self.finish_reason)


@pytest.fixture
def db(preserve_setting):
    preserve_setting(reviewer_audio.PROBE_SETTING)
    database = Database()
    database.clear_setting(reviewer_audio.PROBE_SETTING)
    return database


def test_generated_clips_are_silent_or_one_tone():
    for kind in ('silent', 'tone'):
        wav = reviewer_audio._probe_wav(kind.upper())
        assert clip_kind(base64.b64encode(wav)) == kind
        with wave.open(io.BytesIO(wav)) as w:
            assert (w.getframerate(), w.getnchannels()) == (16000, 1)
            assert 1.5 <= w.getnframes() / 16000 <= 1.8


@pytest.mark.parametrize('seed', range(200))
def test_the_trial_set_always_holds_both_kinds(seed):
    kinds = reviewer_audio._probe_kinds(random.Random(seed))
    assert len(kinds) == 3 and set(kinds) == {'SILENT', 'TONE'}


def test_the_trial_set_varies_between_runs():
    assert len({tuple(reviewer_audio._probe_kinds(random.Random(s))) for s in range(50)}) > 1


def test_a_model_that_hears_is_heard_and_stored(db):
    client = HearingClient()
    view = reviewer_audio.run_probe(db, _route(), client=client)
    assert view['state'] == 'heard' and view['provider'] == PROVIDER_OPENROUTER
    assert view['model'] == 'audio-model' and view['checkedAt']
    assert len(client.calls) == 3
    kinds = {clip_kind(_audio_data(c)) for c in client.calls}
    assert kinds == {'silent', 'tone'}
    assert all(c['messages'][0]['content'][0]['text'] == reviewer_audio.PROBE_PROMPT for c in client.calls)
    assert all(c['max_tokens'] == 2048 for c in client.calls)
    assert reviewer_audio.cached_probe(db, PROVIDER_OPENROUTER, 'https://example.com/v1', 'audio-model')['state'] == 'heard'


class WrongOn(HearingClient):
    """Answers wrongly on the given 1-based call numbers."""

    def __init__(self, wrong_calls, **kw):
        super().__init__(**kw)
        self.wrong_calls = set(wrong_calls)

    def messages_create(self, **kwargs):
        response = super().messages_create(**kwargs)
        if len(self.calls) in self.wrong_calls:
            response.content = 'TONE' if response.content == 'SILENT' else 'SILENT'
        return response


def _cached(db):
    return reviewer_audio.cached_probe(db, PROVIDER_OPENROUTER, 'https://example.com/v1', 'audio-model')


def test_a_wrong_answer_in_round_one_then_a_clean_round_is_heard_and_stored(db):
    client = WrongOn({2})
    view = reviewer_audio.run_probe(db, _route(), client=client)
    assert view['state'] == 'heard'
    assert len(client.calls) == 2 + reviewer_audio.PROBE_TRIALS
    assert _cached(db)['state'] == 'heard'


def test_a_wrong_answer_in_both_rounds_is_deaf_and_stored(db):
    view = reviewer_audio.run_probe(db, _route(), client=WrongOn({2, 4}))
    assert view['state'] == 'deaf'
    assert _cached(db)['state'] == 'deaf'


def test_a_clean_first_round_sends_exactly_the_trial_count(db):
    client = HearingClient()
    reviewer_audio.run_probe(db, _route(), client=client)
    assert len(client.calls) == reviewer_audio.PROBE_TRIALS


def test_the_first_round_mismatch_is_logged_once(db, caplog):
    with caplog.at_level('INFO', logger='reviewer_audio'):
        reviewer_audio.run_probe(db, _route(), client=WrongOn({1, 5}))
    assert sum('mismatch in round 1, retrying' in r.getMessage() for r in caplog.records) == 1


def test_an_unparseable_answer_in_round_two_is_an_error_and_not_stored(db):
    class GarbageInRoundTwo(WrongOn):
        def messages_create(self, **kwargs):
            response = super().messages_create(**kwargs)
            if len(self.calls) == 4:
                response.content = 'no idea'
            return response

    view = reviewer_audio.run_probe(db, _route(), client=GarbageInRoundTwo({1}))
    assert view['state'] == 'error'
    assert _cached(db) is None


def _entry(state, age_seconds):
    return {'state': state, 'checkedAt': (utc_now() - timedelta(seconds=age_seconds)).isoformat()}


def test_a_deaf_result_expires_after_a_day_but_a_heard_one_does_not():
    age = reviewer_audio.PROBE_DEAF_TTL_SECONDS + 60
    assert not reviewer_audio._fresh(_entry('deaf', age))
    assert reviewer_audio._fresh(_entry('heard', age))
    assert reviewer_audio._fresh(_entry('rejected', age))


def test_a_deaf_result_under_a_day_old_is_fresh():
    assert reviewer_audio._fresh(_entry('deaf', reviewer_audio.PROBE_DEAF_TTL_SECONDS - 60))


@pytest.mark.parametrize('word', ['SILENT', 'TONE'])
def test_a_model_that_always_gives_one_answer_is_deaf(db, word):
    for seed in range(20):
        with patch('reviewer_audio.random', random.Random(seed)):
            view = reviewer_audio.run_probe(db, _route(), client=HearingClient(answer=word))
        assert view['state'] == 'deaf'


@pytest.mark.parametrize('answer,right', [
    ('tone', 'TONE'), ('  Silent. ', 'SILENT'), ('**TONE**', 'TONE'),
    ('The clip contains a tone.', 'TONE'), ('"silent"', 'SILENT'),
    ('Silence.', 'SILENT'), ('silence', 'SILENT'), ('Tones', 'TONE'), ('TONE\n', 'TONE'),
    ('It is silent', 'SILENT'),
])
def test_the_answer_is_parsed_leniently(answer, right):
    assert reviewer_audio._parse_probe_answer(answer) == right


@pytest.mark.parametrize('answer', [
    'no idea', 'SILENT or TONE', 'tone and silent', '', '   ', 'toned',
    'No tone', 'not silent', 'silent tone', 'I cannot hear audio', "It isn't silent", 'never a tone',
])
def test_an_unparseable_answer_is_no_answer(answer):
    assert reviewer_audio._parse_probe_answer(answer) is None


def test_an_unparseable_answer_is_an_error_and_not_stored(db):
    view = reviewer_audio.run_probe(db, _route(), client=HearingClient(answer='no idea'))
    assert view['state'] == 'error'
    assert view['message'] == "The model's answer was not SILENT or TONE"
    assert reviewer_audio.cached_probe(db, PROVIDER_OPENROUTER, 'https://example.com/v1', 'audio-model') is None


def test_a_truncated_unparseable_answer_says_the_tokens_ran_out(db):
    view = reviewer_audio.run_probe(db, _route(), client=HearingClient(answer='Let me think', finish_reason='length'))
    assert view['state'] == 'error'
    assert view['message'] == 'The model ran out of output tokens before answering'
    assert reviewer_audio.cached_probe(db, PROVIDER_OPENROUTER, 'https://example.com/v1', 'audio-model') is None


def test_an_empty_answer_is_an_error_and_not_stored(db):
    view = reviewer_audio.run_probe(db, _route(), client=HearingClient(answer='  '))
    assert view['state'] == 'error' and 'empty' in view['message']
    assert reviewer_audio.cached_probe(db, PROVIDER_OPENROUTER, 'https://example.com/v1', 'audio-model') is None


def test_an_empty_answer_cut_off_by_length_says_the_tokens_ran_out(db):
    view = reviewer_audio.run_probe(db, _route(), client=HearingClient(answer='', finish_reason='length'))
    assert view['state'] == 'error'
    assert view['message'] == 'The model ran out of output tokens before answering'
    assert reviewer_audio.cached_probe(db, PROVIDER_OPENROUTER, 'https://example.com/v1', 'audio-model') is None


def _status_error(status, message):
    response = httpx.Response(status, request=httpx.Request('POST', 'http://example.com'))
    cls = {400: openai.BadRequestError, 429: openai.RateLimitError, 500: openai.InternalServerError,
           401: openai.AuthenticationError}[status]
    return cls(message, response=response, body=None)


def _failing(error):
    client = MagicMock()
    client.messages_create.side_effect = error
    return client


def test_a_400_naming_the_audio_part_is_rejected_and_stored(db):
    view = reviewer_audio.run_probe(
        db, _route(), client=_failing(_status_error(400, 'input_audio content part is not supported')))
    assert view['state'] == 'rejected' and 'input_audio' in view['message']
    assert reviewer_audio.cached_probe(db, PROVIDER_OPENROUTER, 'https://example.com/v1', 'audio-model')['state'] == 'rejected'


@pytest.mark.parametrize('error', [
    _status_error(500, 'upstream failed'), _status_error(429, 'slow down'),
    _status_error(401, 'bad key'), _status_error(400, 'model not found'),
    TimeoutError('timed out'), ConnectionError('refused'),
])
def test_timeouts_5xx_429_auth_and_network_are_errors_and_not_stored(db, error):
    view = reviewer_audio.run_probe(db, _route(), client=_failing(error))
    assert view['state'] == 'error'
    assert reviewer_audio.cached_probe(db, PROVIDER_OPENROUTER, 'https://example.com/v1', 'audio-model') is None


def test_the_provider_message_is_redacted(db):
    secret = 'abcdef1234567890abcdef'
    view = reviewer_audio.run_probe(db, _route(), client=_failing(
        _status_error(400, f'audio rejected, header Bearer {secret}')))
    assert secret not in view['message']
    assert view['state'] == 'rejected'


@pytest.mark.parametrize('provider', [PROVIDER_ANTHROPIC, 'ollama', 'typesafe', 'systemone-compatible'])
def test_a_provider_without_an_encoder_is_rejected_without_a_request(db, provider):
    client = MagicMock()
    with patch('reviewer_audio.llm_route.client_for_route') as build:
        view = reviewer_audio.run_probe(db, _route(provider=provider), client=client)
    assert view['state'] == 'rejected'
    client.messages_create.assert_not_called()
    build.assert_not_called()


def test_ensure_probe_reuses_a_fresh_result_and_probes_when_missing(db):
    client = HearingClient()
    reviewer_audio.ensure_probe(db, _route(), client=client)
    first = len(client.calls)
    assert first == 3
    assert reviewer_audio.ensure_probe(db, _route(), client=client)['state'] == 'heard'
    assert len(client.calls) == first


def test_a_changed_model_or_base_url_misses_the_cache(db):
    client = HearingClient()
    reviewer_audio.ensure_probe(db, _route(), client=client)
    reviewer_audio.ensure_probe(db, _route(model='other-model'), client=client)
    reviewer_audio.ensure_probe(db, _route(base_url='https://other.example.com/v1'), client=client)
    assert len(client.calls) == 9


def test_a_result_older_than_seven_days_probes_again(db):
    client = HearingClient()
    reviewer_audio.ensure_probe(db, _route(), client=client)
    entries = reviewer_audio._read_entries(db)
    stale = (utc_now() - timedelta(seconds=reviewer_audio.PROBE_TTL_SECONDS + 60)).isoformat()
    for entry in entries.values():
        entry['checkedAt'] = stale
    db.set_setting(reviewer_audio.PROBE_SETTING, json.dumps(entries), is_default=False)
    reviewer_audio.ensure_probe(db, _route(), client=client)
    assert len(client.calls) == 6


def test_probe_payload_is_untested_until_a_probe_ran(db):
    with patch('reviewer_audio.current_review_route', return_value=_route()):
        assert reviewer_audio.probe_payload(db) == {
            'state': 'untested', 'checkedAt': None, 'provider': PROVIDER_OPENROUTER,
            'model': 'audio-model', 'message': None}
        reviewer_audio.run_probe(db, _route(), client=HearingClient())
        payload = reviewer_audio.probe_payload(db)
    assert payload['state'] == 'heard' and payload['checkedAt']


def test_probe_payload_survives_an_unresolvable_route(db):
    with patch('reviewer_audio.current_review_route', side_effect=RuntimeError('no route')):
        assert reviewer_audio.probe_payload(db)['state'] == 'untested'


def test_mark_rejected_overwrites_a_heard_result(db):
    reviewer_audio.run_probe(db, _route(), client=HearingClient())
    reviewer_audio.mark_rejected(db, _route(), 'refused at runtime')
    entry = reviewer_audio.cached_probe(db, PROVIDER_OPENROUTER, 'https://example.com/v1', 'audio-model')
    assert entry['state'] == 'rejected' and entry['message'] == 'refused at runtime'


def test_the_store_keeps_only_the_newest_entries(db):
    for i in range(reviewer_audio.PROBE_MAX_ENTRIES + 4):
        reviewer_audio.mark_rejected(db, _route(model=f'm{i}'), 'x')
    assert len(reviewer_audio._read_entries(db)) == reviewer_audio.PROBE_MAX_ENTRIES


def test_an_openai_compatible_route_is_probed_like_openrouter(db):
    client = HearingClient()
    view = reviewer_audio.run_probe(db, _route(provider=PROVIDER_OPENAI_COMPATIBLE), client=client)
    assert view['state'] == 'heard' and len(client.calls) == 3
