"""Audio content parts: encoding per provider, text-only fallbacks, token reservation, rejection check."""
import base64
from unittest.mock import MagicMock, patch

import pytest

from tests.app_bootstrap import bootstrap
bootstrap('llm_audio_test_')

import httpx
import openai

import failover
import llm_route
from config import PROVIDER_ANTHROPIC, PROVIDER_OLLAMA, PROVIDER_OPENAI_COMPATIBLE, PROVIDER_OPENROUTER
from llm_audio import (
    AudioClip, audio_part_seconds, content_chars_and_audio_tokens, has_audio, is_audio_rejection,
    provider_encodes_audio, strip_audio, user_content,
)
from utils import llm_call

CLIP = AudioClip(b'\x01\x02' * 4000, 'mp3', 100.0, 102.0)


@pytest.mark.parametrize('provider', [PROVIDER_OPENAI_COMPATIBLE, PROVIDER_OPENROUTER])
def test_encoders_build_a_text_part_and_an_input_audio_part(provider):
    content = user_content('review this', [CLIP], provider)
    assert content == [
        {'type': 'text', 'text': 'review this'},
        {'type': 'input_audio', 'input_audio': {
            'data': base64.b64encode(CLIP.data).decode(), 'format': 'mp3'}},
    ]


@pytest.mark.parametrize('provider', [
    PROVIDER_ANTHROPIC, PROVIDER_OLLAMA, 'typesafe', 'systemone-compatible', 'none', None])
def test_providers_without_an_encoder_get_the_bare_prompt(provider):
    assert not provider_encodes_audio(provider)
    assert user_content('review this', [CLIP], provider) == 'review this'


def test_no_clips_gives_the_bare_prompt_on_an_encoding_provider():
    assert user_content('review this', None, PROVIDER_OPENROUTER) == 'review this'
    assert user_content('review this', [], PROVIDER_OPENROUTER) == 'review this'


def test_two_clips_make_two_parts():
    parts = user_content('p', [CLIP, CLIP], PROVIDER_OPENROUTER)
    assert [p['type'] for p in parts] == ['text', 'input_audio', 'input_audio']


def test_strip_audio_restores_a_plain_string_message():
    message = {'role': 'user', 'content': user_content('review this', [CLIP], PROVIDER_OPENROUTER)}
    assert has_audio([message])
    assert strip_audio([message]) == [{'role': 'user', 'content': 'review this'}]
    plain = {'role': 'user', 'content': 'x'}
    assert strip_audio([plain]) == [plain] and not has_audio([plain])


def test_reservation_skips_the_audio_bytes_and_adds_a_duration_estimate():
    content = user_content('x' * 400, [CLIP], PROVIDER_OPENROUTER)
    chars, tokens = content_chars_and_audio_tokens(content)
    assert chars == 400
    seconds = audio_part_seconds(content[1])
    assert seconds == pytest.approx(len(CLIP.data) / 4000)
    assert tokens == 64  # ceil(2 s * 32)
    reserved = llm_call._reserved_tokens({'system': '', 'messages': [{'role': 'user', 'content': content}],
                                          'max_tokens': 100})
    assert reserved == 400 // llm_call.CHARS_PER_TOKEN + 64 + 100


def test_reservation_for_text_is_unchanged():
    reserved = llm_call._reserved_tokens({'system': 'ab', 'max_tokens': 7,
                                          'messages': [{'role': 'user', 'content': 'x' * 40}]})
    assert reserved == 42 // llm_call.CHARS_PER_TOKEN + 7


def _status_error(status, message):
    response = httpx.Response(status, request=httpx.Request('POST', 'http://example.com'))
    cls = {400: openai.BadRequestError, 404: openai.NotFoundError, 429: openai.RateLimitError}.get(
        status, openai.APIStatusError)
    return cls(message, response=response, body=None)


@pytest.mark.parametrize('status,message,expected', [
    (400, 'input_audio is not supported by this model', True),
    (400, 'Invalid content part type', True),
    (422, 'unsupported modality: audio', True),
    (400, 'model does not exist', False),
    (401, 'invalid audio key', False),
    (404, 'audio route not found', False),
    (429, 'audio quota', False),
    (500, 'audio decoder crashed', False),
    (413, 'audio payload too large', False),
    (400, 'audio request size exceeds the limit', False),
])
def test_is_audio_rejection(status, message, expected):
    assert is_audio_rejection(_status_error(status, message)) is expected


def test_is_audio_rejection_ignores_errors_without_a_status():
    assert not is_audio_rejection(TimeoutError('audio timed out'))


def _call(client, **overrides):
    kwargs = dict(llm_client=client, model='m', system_prompt='s', prompt='the prompt',
                  llm_timeout=1.0, max_retries=0, max_tokens=10, slug='example-podcast',
                  episode_id='a1b2c3d4e5f6', call_label='t', phase_key='review',
                  provider=PROVIDER_OPENROUTER, credential_slot='primary')
    kwargs.update(overrides)
    return llm_call.call_llm(**kwargs)


def _sent_messages(**overrides):
    with patch.object(llm_call, '_ledger_call_once', side_effect=lambda c, kw, m, **k: kw) as ledger:
        response, error = _call(MagicMock(), **overrides)
    assert error is None
    return ledger.call_args.args[1]['messages']


def test_disabled_request_payload_is_unchanged():
    """No audio argument: the message is the bare prompt string, as before the feature."""
    assert _sent_messages() == [{'role': 'user', 'content': 'the prompt'}]
    assert _sent_messages(audio=None) == [{'role': 'user', 'content': 'the prompt'}]
    assert _sent_messages(audio=[]) == [{'role': 'user', 'content': 'the prompt'}]


def test_call_llm_attaches_clips_on_an_encoding_provider():
    messages = _sent_messages(audio=[CLIP])
    assert [p['type'] for p in messages[0]['content']] == ['text', 'input_audio']


def test_call_llm_sends_text_only_on_a_provider_without_an_encoder():
    messages = _sent_messages(audio=[CLIP], provider=PROVIDER_ANTHROPIC)
    assert messages == [{'role': 'user', 'content': 'the prompt'}]


def _failover_route(provider):
    return llm_route.Route(
        phase='review', provider_key=provider, model_id='fo-model',
        base_url='http://127.0.0.1:11434/v1', slot='failover', credential_slot='failover',
        account_id=llm_route.account_identity(provider, 'http://127.0.0.1:11434/v1'))


def _outage():
    return openai.APIConnectionError(request=httpx.Request('POST', 'http://example.com'))


@pytest.mark.parametrize('failover_provider', [PROVIDER_ANTHROPIC, PROVIDER_OPENROUTER])
def test_failover_never_carries_audio(failover_provider):
    seen = []

    def ladder(client, model, kwargs, retries, slot, provider):
        seen.append(kwargs['messages'])
        return {'content': 'ok'}, None

    messages = [{'role': 'user', 'content': user_content('p', [CLIP], PROVIDER_OPENROUTER)}]
    with patch.object(failover, 'trigger', return_value=True), \
            patch.object(llm_call, '_failover_route', return_value=_failover_route(failover_provider)), \
            patch.object(llm_call, 'client_for_route', return_value=MagicMock()), \
            patch.object(llm_call, 'get_llm_timeout', return_value=1.0), \
            patch.object(llm_call, 'get_llm_max_retries', return_value=0):
        response, error = llm_call._dispatch_on_failover(
            ladder, {'messages': messages}, _outage(), target='llm:primary', phase='review',
            provider_key=PROVIDER_OPENROUTER, credential_slot='primary', model='m',
            slug='example-podcast', episode_id='a1b2c3d4e5f6', call_label='t')
    assert error is None and seen == [[{'role': 'user', 'content': 'p'}]]


def _audio_call(ledger, retries=2, **overrides):
    with patch.object(failover, 'is_configured', return_value=True), \
            patch.object(failover, 'trigger', return_value=True) as trigger, \
            patch.object(llm_call, '_failover_route', return_value=_failover_route(PROVIDER_OPENROUTER)), \
            patch.object(llm_call, 'client_for_route', return_value=MagicMock()), \
            patch.object(llm_call, '_sleep_before_retry', return_value=True) as sleep, \
            patch.object(llm_call, 'get_llm_timeout', return_value=1.0), \
            patch.object(llm_call, 'get_llm_max_retries', return_value=0), \
            patch.object(llm_call, '_ledger_call_once', side_effect=ledger) as once:
        result = _call(MagicMock(), max_retries=retries, **overrides)
    return result, once, trigger, sleep


def test_audio_attempt_is_one_dispatch_with_no_retry_or_failover():
    def ledger(client, kwargs, model, **_):
        raise _outage()

    (response, error), once, trigger, sleep = _audio_call(ledger, audio=[CLIP])
    assert response is None and error is not None
    assert once.call_count == 1
    trigger.assert_not_called()
    sleep.assert_not_called()


def test_text_only_call_keeps_retries_and_failover():
    def ledger(client, kwargs, model, **_):
        if model != 'fo-model':
            raise _outage()
        return {'content': 'ok'}

    (response, error), once, trigger, _ = _audio_call(ledger)
    assert error is None and response == {'content': 'ok'}
    assert once.call_count > 3
    trigger.assert_called_once()
