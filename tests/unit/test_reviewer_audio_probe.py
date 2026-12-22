"""The reviewer audio probe: states, caching, TTL, key change, no network without an encoder."""
import base64
import io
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


def count_beeps(wav_b64):
    """Count runs of loud samples in a base64 wav, like a model that hears."""
    with wave.open(io.BytesIO(base64.b64decode(wav_b64))) as w:
        frames = w.readframes(w.getnframes())
    samples = [int.from_bytes(frames[i:i + 2], 'little', signed=True) for i in range(0, len(frames), 2)]
    runs, loud_for, quiet_for = 0, 0, 10_000
    for value in samples:
        if abs(value) > 2000:
            loud_for += 1
            quiet_for = 0
            if loud_for == 200:
                runs += 1
        else:
            quiet_for += 1
            if quiet_for > 400:
                loud_for = 0
    return runs


def _audio_data(kwargs):
    content = kwargs['messages'][0]['content']
    return next(p for p in content if p['type'] == 'input_audio')['input_audio']['data']


class HearingClient:
    def __init__(self, answer=None):
        self.calls = []
        self.answer = answer

    def messages_create(self, **kwargs):
        self.calls.append(kwargs)
        count = count_beeps(_audio_data(kwargs))
        return MagicMock(content=self.answer if self.answer is not None else f'{count}')


@pytest.fixture
def db(preserve_setting):
    preserve_setting(reviewer_audio.PROBE_SETTING)
    database = Database()
    database.clear_setting(reviewer_audio.PROBE_SETTING)
    return database


def test_generated_clips_hold_the_stated_number_of_beeps():
    assert count_beeps(base64.b64encode(reviewer_audio._beep_wav(2))) == 2
    assert count_beeps(base64.b64encode(reviewer_audio._beep_wav(3))) == 3
    with wave.open(io.BytesIO(reviewer_audio._beep_wav(3))) as w:
        assert (w.getframerate(), w.getnchannels(), w.getnframes()) == (16000, 1, 16000)


def test_a_model_that_hears_is_heard_and_stored(db):
    client = HearingClient()
    view = reviewer_audio.run_probe(db, _route(), client=client)
    assert view['state'] == 'heard' and view['provider'] == PROVIDER_OPENROUTER
    assert view['model'] == 'audio-model' and view['checkedAt']
    assert sorted(count_beeps(_audio_data(c)) for c in client.calls) == [2, 3]
    assert all(c['messages'][0]['content'][0]['text'] == reviewer_audio.PROBE_PROMPT for c in client.calls)
    assert reviewer_audio.cached_probe(db, PROVIDER_OPENROUTER, 'https://example.com/v1', 'audio-model')['state'] == 'heard'


def test_a_wrong_count_is_deaf_and_stored(db):
    view = reviewer_audio.run_probe(db, _route(), client=HearingClient(answer='2'))
    assert view['state'] == 'deaf'
    assert reviewer_audio.cached_probe(db, PROVIDER_OPENROUTER, 'https://example.com/v1', 'audio-model')['state'] == 'deaf'


def test_an_answer_with_no_digit_is_deaf(db):
    assert reviewer_audio.run_probe(db, _route(), client=HearingClient(answer='no idea'))['state'] == 'deaf'


def test_an_empty_answer_is_an_error_and_not_stored(db):
    view = reviewer_audio.run_probe(db, _route(), client=HearingClient(answer='  '))
    assert view['state'] == 'error'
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
    assert first == 2
    assert reviewer_audio.ensure_probe(db, _route(), client=client)['state'] == 'heard'
    assert len(client.calls) == first


def test_a_changed_model_or_base_url_misses_the_cache(db):
    client = HearingClient()
    reviewer_audio.ensure_probe(db, _route(), client=client)
    reviewer_audio.ensure_probe(db, _route(model='other-model'), client=client)
    reviewer_audio.ensure_probe(db, _route(base_url='https://other.example.com/v1'), client=client)
    assert len(client.calls) == 6


def test_a_result_older_than_seven_days_probes_again(db):
    client = HearingClient()
    reviewer_audio.ensure_probe(db, _route(), client=client)
    entries = reviewer_audio._read_entries(db)
    stale = (utc_now() - timedelta(seconds=reviewer_audio.PROBE_TTL_SECONDS + 60)).isoformat()
    for entry in entries.values():
        entry['checkedAt'] = stale
    import json
    db.set_setting(reviewer_audio.PROBE_SETTING, json.dumps(entries), is_default=False)
    reviewer_audio.ensure_probe(db, _route(), client=client)
    assert len(client.calls) == 4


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
    assert view['state'] == 'heard' and len(client.calls) == 2
