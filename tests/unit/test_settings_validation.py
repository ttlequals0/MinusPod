"""Unit tests for settings API validation (OpenRouter key format)."""
import os
import json
import sqlite3
from datetime import datetime, timedelta, timezone
from unittest.mock import patch, MagicMock

import pytest

from tests.app_bootstrap import bootstrap

_test_data_dir = bootstrap('settings_test_', passphrase='settings-validation-test-passphrase')

import database
import transcriber
import webhook_service
from api.settings import ad_detection, provider_phases
from main_app import app
from rate_limit_hold import (
    clear_hold, get_hold_until, is_queue_paused, record_hold_until,
)


@pytest.fixture
def client():
    """Flask test client."""
    app.config['TESTING'] = True
    with app.test_client() as c:
        yield c


@pytest.fixture(autouse=True)
def _disable_settings_background_jobs(monkeypatch):
    monkeypatch.setattr(
        'api.settings.ad_detection.trigger_reviewer_calibration', lambda *args: None)
    monkeypatch.setattr('api.settings.provider_phases.force_refresh_pricing', lambda: None)


class TestOpenRouterKeyValidation:
    """Tests for OpenRouter API key format validation in settings endpoint."""

    def test_rejects_key_without_sk_or_prefix(self, client):
        response = client.put(
            '/api/v1/settings/ad-detection',
            data=json.dumps({'openrouterApiKey': 'sk-ant-wrong-prefix'}),
            content_type='application/json',
        )
        assert response.status_code == 400
        data = json.loads(response.data)
        assert 'sk-or-' in data['error']

    def test_accepts_valid_sk_or_key(self, client):
        response = client.put(
            '/api/v1/settings/ad-detection',
            data=json.dumps({'openrouterApiKey': 'sk-or-v1-valid-key'}),
            content_type='application/json',
        )
        assert response.status_code == 200

    def test_accepts_empty_key_for_reset(self, client):
        response = client.put(
            '/api/v1/settings/ad-detection',
            data=json.dumps({'openrouterApiKey': ''}),
            content_type='application/json',
        )
        assert response.status_code == 200

    def test_strips_whitespace_before_validation(self, client):
        response = client.put(
            '/api/v1/settings/ad-detection',
            data=json.dumps({'openrouterApiKey': '  sk-or-v1-padded  '}),
            content_type='application/json',
        )
        assert response.status_code == 200


class TestModelPricingOverrideValidation:
    @pytest.fixture(autouse=True)
    def _clear_overrides(self):
        db = database.Database()
        db.clear_setting('model_pricing_overrides')
        yield
        db.clear_setting('model_pricing_overrides')

    def _put(self, client, value):
        return client.put(
            '/api/v1/settings/ad-detection',
            json={'modelPricingOverrides': value},
        )

    def test_absent_setting_returns_empty_map(self, client):
        settings = client.get('/api/v1/settings').get_json()

        assert settings['modelPricingOverrides'] == {
            'value': {},
            'isDefault': True,
        }

    def test_zero_and_positive_rates_round_trip(self, client):
        response = self._put(client, {
            'free-local': {'inputCostPerMtok': 0, 'outputCostPerMtok': 0},
            'paid-local': {'inputCostPerMtok': 1.25, 'outputCostPerMtok': 4.5},
        })

        assert response.status_code == 200
        settings = client.get('/api/v1/settings').get_json()
        assert settings['modelPricingOverrides']['value'] == {
            'free-local': {'inputCostPerMtok': 0.0, 'outputCostPerMtok': 0.0},
            'paid-local': {'inputCostPerMtok': 1.25, 'outputCostPerMtok': 4.5},
        }

    def test_patch_preserves_other_models_and_omitted_field(self, client):
        assert self._put(client, {
            'model-a': {'inputCostPerMtok': 1, 'outputCostPerMtok': 2},
        }).status_code == 200
        assert self._put(client, {
            'model-b': {'inputCostPerMtok': 3, 'outputCostPerMtok': 4},
        }).status_code == 200
        assert client.put(
            '/api/v1/settings/ad-detection', json={'autoProcessEnabled': False},
        ).status_code == 200

        overrides = database.Database().get_model_pricing_overrides()
        assert set(overrides) == {'model-a', 'model-b'}

    def test_null_removes_only_named_model(self, client):
        assert self._put(client, {
            'model-a': {'inputCostPerMtok': 1, 'outputCostPerMtok': 2},
            'model-b': {'inputCostPerMtok': 3, 'outputCostPerMtok': 4},
        }).status_code == 200

        assert self._put(client, {'model-a': None}).status_code == 200

        assert database.Database().get_model_pricing_overrides() == {
            'model-b': {'inputCostPerMtok': 3.0, 'outputCostPerMtok': 4.0},
        }

    @pytest.mark.parametrize('value', [
        [],
        {'model': {'inputCostPerMtok': -1, 'outputCostPerMtok': 2}},
        {'model': {'inputCostPerMtok': 1}},
        {'model': {
            'inputCostPerMtok': 1,
            'outputCostPerMtok': 2,
            'currency': 'USD',
        }},
        {'model': {'inputCostPerMtok': True, 'outputCostPerMtok': 2}},
        {'model': {'inputCostPerMtok': float('nan'), 'outputCostPerMtok': 2}},
        {'model': {'inputCostPerMtok': 1, 'outputCostPerMtok': float('inf')}},
        {'model': {'inputCostPerMtok': 'free', 'outputCostPerMtok': 2}},
        {'': {'inputCostPerMtok': 1, 'outputCostPerMtok': 2}},
        {'   ': {'inputCostPerMtok': 1, 'outputCostPerMtok': 2}},
    ])
    def test_invalid_override_rejected(self, client, value):
        response = self._put(client, value)

        assert response.status_code == 400

    def test_duplicate_ids_after_trimming_are_rejected(self, client):
        response = self._put(client, {
            'model': {'inputCostPerMtok': 1, 'outputCostPerMtok': 2},
            ' model ': {'inputCostPerMtok': 3, 'outputCostPerMtok': 4},
        })

        assert response.status_code == 400
        assert database.Database().get_model_pricing_overrides() == {}


class TestResetSettingSecretKeys:
    """reset_setting on a SECRET_SETTING_KEYS entry must DELETE the row,
    not write empty string. Empty-string rows surface as "configured"
    elsewhere and trip the plaintext-secret read warning."""

    def test_reset_deletes_secret_row(self):
        db = database.Database()
        db.set_secret('openrouter_api_key', 'sk-or-test-value')
        assert db.get_setting('openrouter_api_key') is not None

        assert db.reset_setting('openrouter_api_key') is True
        # Row is deleted, not blank.
        assert db.get_setting('openrouter_api_key') is None

    def test_reset_non_secret_writes_default(self):
        db = database.Database()
        db.set_setting('whisper_model', 'large-v3', is_default=False)
        assert db.reset_setting('whisper_model') is True
        assert db.get_setting('whisper_model') is not None


class TestReviewerPromptReset:
    """Issue #301: reset_setting covers all four Ad Reviewer prompts, and a blank save reverts to default."""

    def test_reset_setting_restores_reviewer_prompt_defaults(self):
        db = database.Database()
        db.set_setting('review_prompt', 'custom review', is_default=False)
        db.set_setting('resurrect_prompt', 'custom resurrect', is_default=False)

        assert db.reset_setting('review_prompt') is True
        assert db.reset_setting('resurrect_prompt') is True
        assert db.get_setting('review_prompt') == database.DEFAULT_REVIEW_PROMPT
        assert db.get_setting('resurrect_prompt') == database.DEFAULT_RESURRECT_PROMPT

    def test_prompts_reset_endpoint_restores_reviewer_prompts(self, client):
        db = database.Database()
        db.set_setting('review_prompt', 'custom review', is_default=False)
        db.set_setting('resurrect_prompt', 'custom resurrect', is_default=False)

        response = client.post('/api/v1/settings/prompts/reset')
        assert response.status_code == 200, response.data

        data = json.loads(client.get('/api/v1/settings').data)
        assert data['reviewPrompt']['value'] == database.DEFAULT_REVIEW_PROMPT
        assert data['reviewPrompt']['isDefault'] is True
        assert data['resurrectPrompt']['value'] == database.DEFAULT_RESURRECT_PROMPT
        assert data['resurrectPrompt']['isDefault'] is True

    def test_blank_reviewer_prompt_save_reverts_to_default(self, client):
        db = database.Database()
        db.set_setting('review_prompt', 'custom review', is_default=False)

        response = client.put(
            '/api/v1/settings/ad-detection',
            data=json.dumps({'reviewPrompt': '', 'resurrectPrompt': '   '}),
            content_type='application/json',
        )
        assert response.status_code == 200, response.data

        data = json.loads(client.get('/api/v1/settings').data)
        assert data['reviewPrompt']['value'] == database.DEFAULT_REVIEW_PROMPT
        assert data['reviewPrompt']['isDefault'] is True
        assert data['resurrectPrompt']['value'] == database.DEFAULT_RESURRECT_PROMPT
        assert data['resurrectPrompt']['isDefault'] is True

    def test_non_string_prompt_payload_does_not_500(self, client):
        # A wrong-typed value must not crash the blank-check .strip() (regression).
        response = client.put(
            '/api/v1/settings/ad-detection',
            data=json.dumps({'reviewPrompt': 5}),
            content_type='application/json',
        )
        assert response.status_code != 500, response.data


class TestChapterPromptSettings:
    """The chapter topic-detection prompt follows the editable-prompt contract: GET exposes the default,
    a blank save reverts to it, and the prompts reset restores both prompt and override."""

    def _get_settings(self, client):
        resp = client.get('/api/v1/settings')
        assert resp.status_code == 200
        return json.loads(resp.data)

    def test_get_exposes_chapter_prompt_default(self, client):
        data = self._get_settings(client)
        assert data['chapterPrompt']['value'] == database.DEFAULT_CHAPTER_PROMPT
        assert data['chapterPromptOverride']['value'] == ''

    def test_put_round_trips_prompt_and_override(self, client):
        response = client.put(
            '/api/v1/settings/ad-detection',
            data=json.dumps({
                'chapterPrompt': 'custom chapter prompt {transcript}',
                'chapterPromptOverride': 'focus on interviews',
            }),
            content_type='application/json',
        )
        assert response.status_code == 200, response.data

        data = self._get_settings(client)
        assert data['chapterPrompt']['value'] == 'custom chapter prompt {transcript}'
        assert data['chapterPrompt']['isDefault'] is False
        assert data['chapterPromptOverride']['value'] == 'focus on interviews'

    def test_blank_prompt_save_reverts_to_default(self, client):
        db = database.Database()
        db.set_setting('chapter_prompt', 'custom chapter', is_default=False)

        response = client.put(
            '/api/v1/settings/ad-detection',
            data=json.dumps({'chapterPrompt': '   '}),
            content_type='application/json',
        )
        assert response.status_code == 200, response.data

        data = self._get_settings(client)
        assert data['chapterPrompt']['value'] == database.DEFAULT_CHAPTER_PROMPT
        assert data['chapterPrompt']['isDefault'] is True

    def test_prompts_reset_restores_prompt_and_clears_override(self, client):
        db = database.Database()
        db.set_setting('chapter_prompt', 'custom chapter', is_default=False)
        db.set_setting('chapter_prompt_override', 'extra rules', is_default=False)

        response = client.post('/api/v1/settings/prompts/reset')
        assert response.status_code == 200, response.data

        data = self._get_settings(client)
        assert data['chapterPrompt']['value'] == database.DEFAULT_CHAPTER_PROMPT
        assert data['chapterPrompt']['isDefault'] is True
        assert data['chapterPromptOverride']['value'] == ''


class TestPatternCleanupPromptSettings:
    """The pattern cleanup prompt is editable like the other prompts but has no override."""

    def test_get_put_and_single_reset(self, client):
        data = json.loads(client.get('/api/v1/settings').data)
        assert data['patternCleanupPrompt']['value'] == database.DEFAULT_PATTERN_CLEANUP_PROMPT
        assert data['patternCleanupEnabled']['value'] is False
        assert data['patternCleanupAutoApplyNew']['value'] is False
        assert data['patternCleanupBatchSize']['value'] == 25

        response = client.put('/api/v1/settings/ad-detection',
                              data=json.dumps({'patternCleanupPrompt': 'custom cleanup'}),
                              content_type='application/json')
        assert response.status_code == 200, response.data
        data = json.loads(client.get('/api/v1/settings').data)
        assert data['patternCleanupPrompt']['value'] == 'custom cleanup'

        response = client.post('/api/v1/settings/prompts/pattern_cleanup/reset')
        assert response.status_code == 200, response.data
        assert json.loads(response.data)['value'] == database.DEFAULT_PATTERN_CLEANUP_PROMPT
        assert database.Database().get_setting('pattern_cleanup_prompt_override') is None


class TestSinglePromptReset:
    """#626: per-prompt reset lets one prompt be restored without clobbering
    the others (the bulk /settings/prompts/reset resets all five)."""

    NAME_TO_KEY = {
        'system': 'systemPrompt',
        'verification': 'verificationPrompt',
        'review': 'reviewPrompt',
        'resurrect': 'resurrectPrompt',
        'chapter': 'chapterPrompt',
    }

    @pytest.mark.parametrize('name,response_key', list(NAME_TO_KEY.items()))
    def test_resets_only_the_named_prompt(self, client, name, response_key):
        db = database.Database()
        db.set_setting(f'{name}_prompt', f'custom {name}', is_default=False)
        db.set_setting(f'{name}_prompt_override', 'extra rules', is_default=False)
        # Untouched sibling: must survive the reset below.
        other = 'review' if name != 'review' else 'chapter'
        db.set_setting(f'{other}_prompt', f'custom {other}', is_default=False)

        response = client.post(f'/api/v1/settings/prompts/{name}/reset')
        assert response.status_code == 200, response.data
        body = json.loads(response.data)
        assert body['isDefault'] is True

        data = json.loads(client.get('/api/v1/settings').data)
        assert data[response_key]['isDefault'] is True
        assert body['value'] == data[response_key]['value']
        other_key = self.NAME_TO_KEY[other]
        assert data[other_key]['value'] == f'custom {other}'
        assert data[other_key]['isDefault'] is False

    def test_unknown_name_returns_404(self, client):
        response = client.post('/api/v1/settings/prompts/bogus/reset')
        assert response.status_code == 404

    def test_clears_the_override(self, client):
        db = database.Database()
        db.set_setting('review_prompt_override', 'extra rules', is_default=False)

        response = client.post('/api/v1/settings/prompts/review/reset')
        assert response.status_code == 200, response.data

        data = json.loads(client.get('/api/v1/settings').data)
        assert data['reviewPromptOverride']['value'] == ''
        assert data['reviewPromptOverride']['isDefault'] is True


class TestWebhookUrlValidation:
    """Issue #158: webhooks accept private-IP / non-default-port URLs (the OPERATOR_CONFIGURED trust posture
    of LLM and Whisper base URLs) while still blocking cloud metadata IPs and bad schemes.
    """

    def test_create_webhook_allows_private_ip_url(self, client):
        response = client.post(
            '/api/v1/settings/webhooks',
            data=json.dumps({
                'url': 'http://192.168.1.10:8123/api/webhook/abc',
                'events': ['Episode Processed'],
            }),
            content_type='application/json',
        )
        assert response.status_code == 201, response.data

    def test_create_webhook_blocks_metadata_ip(self, client):
        response = client.post(
            '/api/v1/settings/webhooks',
            data=json.dumps({
                'url': 'http://169.254.169.254/latest/meta-data/',
                'events': ['Episode Processed'],
            }),
            content_type='application/json',
        )
        assert response.status_code == 400
        data = json.loads(response.data)
        assert 'metadata' in data['error'].lower()

    def test_create_webhook_blocks_bad_scheme(self, client):
        response = client.post(
            '/api/v1/settings/webhooks',
            data=json.dumps({
                'url': 'ftp://hook.example.com/path',
                'events': ['Episode Processed'],
            }),
            content_type='application/json',
        )
        assert response.status_code == 400


class TestWebhookTemplatePreviewContentType:
    TEMPLATE = '{"t": "{{ episode.title }}"}'

    @staticmethod
    def _preview(client, **extra):
        with patch.dict(webhook_service._DUMMY_CONTEXT['episode'], {'title': 'a "b"'}):
            response = client.post(
                '/api/v1/settings/webhooks/validate-template',
                json={'template': TestWebhookTemplatePreviewContentType.TEMPLATE, **extra},
            )
        assert response.status_code == 200, response.data
        return response.get_json()

    def test_text_content_type_previews_the_raw_value(self, client):
        data = self._preview(client, contentType='text/plain')
        assert data['valid'] is True
        assert data['preview'] == '{"t": "a "b""}'

    def test_default_content_type_previews_the_escaped_value(self, client):
        data = self._preview(client)
        assert json.loads(data['preview']) == {'t': 'a "b"'}


class TestWebhookTestEndpointMessage:
    """The Test summary lists events that used a fallback payload."""

    @staticmethod
    def _post_test(client, results):
        webhook = {'id': 'wh1', 'url': 'https://hook.example.com', 'events': []}
        with patch('api.settings.notifications.load_webhooks', return_value=[webhook]), \
             patch('api.settings.notifications.fire_test_event', return_value=results):
            response = client.post('/api/v1/settings/webhooks/wh1/test')
        assert response.status_code == 200
        return json.loads(response.data)

    def test_message_names_events_that_fell_back(self, client):
        data = self._post_test(client, [
            {'event': 'Episode Processed', 'delivered': True, 'templateFallback': False},
            {'event': 'Auth Failure', 'delivered': True, 'templateFallback': True},
            {'event': 'Limit Exceeded', 'delivered': True, 'templateFallback': True},
        ])
        assert data['success'] is True
        assert data['message'] == (
            '3 of 3 test payloads delivered; template could not render for 2 events '
            '(default payload used): Auth Failure, Limit Exceeded'
        )
        assert data['results'][1]['templateFallback'] is True

    def test_message_singular_for_one_event(self, client):
        data = self._post_test(client, [
            {'event': 'Auth Failure', 'delivered': True, 'templateFallback': True},
        ])
        assert data['message'] == (
            '1 of 1 test payload delivered; template could not render for 1 event '
            '(default payload used): Auth Failure'
        )

    def test_fallback_message_is_independent_of_delivery_failure(self, client):
        data = self._post_test(client, [
            {'event': 'Auth Failure', 'delivered': False, 'templateFallback': True},
        ])
        assert data['success'] is False
        assert data['message'] == (
            '0 of 1 test payload delivered; template could not render for 1 event '
            '(default payload used): Auth Failure'
        )

    def test_message_unchanged_without_fallback(self, client):
        data = self._post_test(client, [
            {'event': 'Auth Failure', 'delivered': False, 'templateFallback': False},
        ])
        assert data['success'] is False
        assert data['message'] == '0 of 1 test payload delivered'


class TestPartialUpdatePreservesOtherFields:
    """A PUT to /settings/ad-detection with one field must not touch the
    others. Locks in the `if 'fieldName' in data:` guard pattern that the
    frontend's diff-only payload depends on."""

    def test_single_field_save_leaves_others_untouched(self, client):
        db = database.Database()
        db.set_setting('whisper_backend', 'api', is_default=False)
        db.set_setting('whisper_api_base_url', 'https://my-whisper.example.com', is_default=False)
        db.set_setting('whisper_api_model', 'large-v3', is_default=False)
        db.set_setting('llm_provider', 'openrouter', is_default=False)
        db.set_setting('claude_model', 'anthropic/claude-sonnet-4.6', is_default=False)

        response = client.put(
            '/api/v1/settings/ad-detection',
            data=json.dumps({'chaptersEnabled': False}),
            content_type='application/json',
        )
        assert response.status_code == 200, response.data

        assert db.get_setting('whisper_backend') == 'api'
        assert db.get_setting('whisper_api_base_url') == 'https://my-whisper.example.com'
        assert db.get_setting('whisper_api_model') == 'large-v3'
        assert db.get_setting('llm_provider') == 'openrouter'
        assert db.get_setting('claude_model') == 'anthropic/claude-sonnet-4.6'
        assert db.get_setting('chapters_enabled') == 'false'

    def test_revert_to_defaults_is_accepted(self, client):
        db = database.Database()
        db.set_setting('whisper_backend', 'api', is_default=False)
        db.set_setting('whisper_api_base_url', 'https://my-whisper.example.com', is_default=False)
        db.set_setting('whisper_api_model', 'large-v3', is_default=False)

        response = client.put(
            '/api/v1/settings/ad-detection',
            data=json.dumps({
                'whisperBackend': 'local',
                'whisperApiBaseUrl': '',
                'whisperApiModel': 'whisper-1',
            }),
            content_type='application/json',
        )
        assert response.status_code == 200, response.data
        assert db.get_setting('whisper_backend') == 'local'
        assert db.get_setting('whisper_api_base_url') == ''
        assert db.get_setting('whisper_api_model') == 'whisper-1'


class TestParakeetBackendSetting:
    def test_whisper_backend_accepts_parakeet(self, client):
        db = database.Database()
        response = client.put(
            '/api/v1/settings/ad-detection',
            data=json.dumps({'whisperBackend': 'parakeet'}),
            content_type='application/json',
        )
        assert response.status_code == 200, response.data
        assert db.get_setting('whisper_backend') == 'parakeet'
        db.set_setting('whisper_backend', 'local', is_default=False)

    def test_whisper_backend_accepts_mlx_whisper(self, client):
        db = database.Database()
        with patch.object(transcriber.local, 'local_transcription_available', return_value=True):
            response = client.put(
                '/api/v1/settings/ad-detection',
                data=json.dumps({'whisperBackend': 'mlx-whisper'}),
                content_type='application/json',
            )
        assert response.status_code == 200, response.data
        assert db.get_setting('whisper_backend') == 'mlx-whisper'
        db.set_setting('whisper_backend', 'local', is_default=False)

    def test_whisper_backend_rejects_unknown(self, client):
        response = client.put(
            '/api/v1/settings/ad-detection',
            data=json.dumps({'whisperBackend': 'nemo'}),
            content_type='application/json',
        )
        assert response.status_code == 400


class TestProviderChangeModelIdentity:
    """Provider identity changes clear stale models without a catalog request."""

    def test_empty_catalog_does_not_preserve_old_provider_models(self, client):
        db = database.Database()
        db.set_setting('llm_provider', 'anthropic', is_default=False)
        db.set_setting('claude_model', 'claude-sonnet-4-5-20250929', is_default=False)
        db.set_setting('verification_model', 'claude-sonnet-4-5-20250929', is_default=False)
        db.set_setting('chapters_model', 'claude-haiku-4-5-20251001', is_default=False)

        # Force list_models() to return [] regardless of the provider being
        # switched to; mirrors what the OpenAI SDK does on 401 (logs + empty).
        fake_client = MagicMock()
        fake_client.list_models.return_value = []
        fake_client.probe_json_format_support.return_value = None
        with patch('api.settings.provider_phases.get_llm_client', return_value=fake_client):
            response = client.put(
                '/api/v1/settings/ad-detection',
                data=json.dumps({'llmProvider': 'openai-compatible'}),
                content_type='application/json',
            )
        assert response.status_code == 200, response.data
        assert db.get_setting('llm_provider') == 'openai-compatible'
        assert db.get_setting('claude_model') == ''
        assert db.get_setting('verification_model') == ''
        assert db.get_setting('chapters_model') == ''
        settings_response = client.get('/api/v1/settings')
        settings_payload = json.loads(settings_response.data)
        assert settings_payload['claudeModel']['value'] == ''
        assert settings_payload['claudeModel']['isDefault'] is False

    def test_identity_clearing_does_not_depend_on_catalog_request_success(self, client):
        db = database.Database()
        db.set_setting('llm_provider', 'anthropic', is_default=False)
        db.set_setting('claude_model', 'claude-sonnet-4-5-20250929', is_default=False)

        fake_client = MagicMock()
        fake_client.list_models.side_effect = RuntimeError('network down')
        fake_client.probe_json_format_support.return_value = None
        with patch('api.settings.provider_phases.get_llm_client', return_value=fake_client):
            response = client.put(
                '/api/v1/settings/ad-detection',
                data=json.dumps({'llmProvider': 'openai-compatible'}),
                content_type='application/json',
            )
        assert response.status_code == 200, response.data
        assert db.get_setting('claude_model') == ''

    def test_same_provider_save_does_not_clear_models_by_catalog_membership(self, client):
        db = database.Database()
        db.set_setting('llm_provider', 'anthropic', is_default=False)
        db.set_setting('claude_model', 'openai/gpt-stale', is_default=False)
        db.set_setting('chapters_model', 'claude-haiku-4-5-20251001', is_default=False)

        fake_model_a = MagicMock(id='claude-haiku-4-5-20251001')
        fake_model_b = MagicMock(id='claude-sonnet-4-5-20250929')
        fake_client = MagicMock()
        fake_client.list_models.return_value = [fake_model_a, fake_model_b]
        fake_client.probe_json_format_support.return_value = None
        with patch('api.settings.provider_phases.get_llm_client', return_value=fake_client):
            response = client.put(
                '/api/v1/settings/ad-detection',
                data=json.dumps({'llmProvider': 'anthropic'}),
                content_type='application/json',
            )
        assert response.status_code == 200, response.data
        assert db.get_setting('claude_model') == 'openai/gpt-stale'
        assert db.get_setting('chapters_model') == 'claude-haiku-4-5-20251001'

    def test_explicit_off_catalog_model_survives_identity_change(self, client):
        db = database.Database()
        db.set_setting('llm_provider', 'anthropic', is_default=False)
        db.set_setting('chapters_model', 'openai/gpt-stale', is_default=False)

        fake_model = MagicMock(id='claude-haiku-4-5-20251001')
        fake_client = MagicMock()
        fake_client.list_models.return_value = [fake_model]
        fake_client.probe_json_format_support.return_value = None
        with patch('api.settings.provider_phases.get_llm_client', return_value=fake_client):
            response = client.put(
                '/api/v1/settings/ad-detection',
                data=json.dumps({
                    'llmProvider': 'openai-compatible',
                    'claudeModel': 'my-proxy-model',
                }),
                content_type='application/json',
            )
        assert response.status_code == 200, response.data
        # Typed in this request: survives despite being off-catalog.
        assert db.get_setting('claude_model') == 'my-proxy-model'
        # Untouched selection: cleared with the old provider identity.
        assert db.get_setting('chapters_model') == ''

    def test_stale_review_model_is_cleared_with_the_pass_provider_identity(self, client):
        db = database.Database()
        db.set_setting('llm_provider', 'openai-compatible', is_default=False)
        db.set_setting('claude_model', 'z-ai/glm-5.3-flash', is_default=False)
        db.set_setting('review_model', 'claude-opus-5', is_default=False)

        fake_model = MagicMock(id='z-ai/glm-5.3-flash')
        fake_client = MagicMock()
        fake_client.list_models.return_value = [fake_model]
        fake_client.probe_json_format_support.return_value = None
        with patch('api.settings.provider_phases.get_llm_client', return_value=fake_client):
            response = client.put(
                '/api/v1/settings/ad-detection',
                data=json.dumps({'llmProvider': 'openrouter'}),
                content_type='application/json',
            )
        assert response.status_code == 200, response.data
        assert db.get_setting('review_model') == ''

        get_response = client.get('/api/v1/settings')
        assert get_response.status_code == 200, get_response.data
        assert json.loads(get_response.data)['reviewModel']['value'] == ''

    def test_review_model_written_by_the_same_request_survives_identity_change(self, client):
        db = database.Database()
        db.set_setting('llm_provider', 'anthropic', is_default=False)
        db.set_setting('review_model', 'claude-opus-5', is_default=False)

        fake_model = MagicMock(id='z-ai/glm-5.3-flash')
        fake_client = MagicMock()
        fake_client.list_models.return_value = [fake_model]
        fake_client.probe_json_format_support.return_value = None
        with patch('api.settings.provider_phases.get_llm_client', return_value=fake_client):
            response = client.put(
                '/api/v1/settings/ad-detection',
                data=json.dumps({
                    'llmProvider': 'openai-compatible',
                    'reviewModel': 'my-proxy-reviewer',
                }),
                content_type='application/json',
            )
        assert response.status_code == 200, response.data
        assert db.get_setting('review_model') == 'my-proxy-reviewer'

    def test_identity_change_clears_review_model_without_catalog(self, client):
        db = database.Database()
        db.set_setting('llm_provider', 'anthropic', is_default=False)
        db.set_setting('review_model', 'claude-opus-5', is_default=False)

        fake_client = MagicMock()
        fake_client.list_models.return_value = []
        fake_client.probe_json_format_support.return_value = None
        with patch('api.settings.provider_phases.get_llm_client', return_value=fake_client):
            response = client.put(
                '/api/v1/settings/ad-detection',
                data=json.dumps({'llmProvider': 'openai-compatible'}),
                content_type='application/json',
            )
        assert response.status_code == 200, response.data
        assert db.get_setting('review_model') == ''

    def test_stage_on_unchanged_secondary_account_survives_primary_change(self, client):
        db = database.Database()
        db.set_setting('llm_provider', 'anthropic', is_default=False)
        db.set_setting('claude_model', 'openai/gpt-stale', is_default=False)
        db.set_setting('secondary_provider_enabled', 'true', is_default=False)
        db.set_setting('secondary_provider', 'ollama', is_default=False)
        db.set_setting('verification_provider', 'secondary', is_default=False)
        db.set_setting('verification_model', 'llama3', is_default=False)

        fake_model = MagicMock(id='claude-haiku-4-5-20251001')
        fake_client = MagicMock()
        fake_client.list_models.return_value = [fake_model]
        fake_client.probe_json_format_support.return_value = None
        with patch('api.settings.provider_phases.get_llm_client', return_value=fake_client):
            response = client.put(
                '/api/v1/settings/ad-detection',
                data=json.dumps({'llmProvider': 'openai-compatible'}),
                content_type='application/json',
            )
        try:
            assert response.status_code == 200, response.data
            # Its provider slot did not change.
            assert db.get_setting('verification_model') == 'llama3'
            assert db.get_setting('claude_model') == ''
        finally:
            db.clear_setting('secondary_provider_enabled')
            db.clear_setting('secondary_provider')
            db.clear_setting('verification_provider')

    def test_stage_routing_change_clears_only_that_stage_model(self, client):
        db = database.Database()
        db.set_setting('llm_provider', 'anthropic', is_default=False)
        db.set_setting('secondary_provider_enabled', 'true', is_default=False)
        db.set_setting('secondary_provider', 'ollama', is_default=False)
        db.set_setting('claude_model', 'claude-sonnet-4-5-20250929', is_default=False)
        db.set_setting('verification_model', 'claude-haiku-4-5-20251001', is_default=False)
        db.set_setting('chapters_model', 'claude-haiku-4-5-20251001', is_default=False)

        response = client.put(
            '/api/v1/settings/ad-detection',
            data=json.dumps({'verificationProvider': 'secondary'}),
            content_type='application/json',
        )

        assert response.status_code == 200, response.data
        assert db.get_setting('claude_model') == 'claude-sonnet-4-5-20250929'
        assert db.get_setting('verification_model') == ''
        assert db.get_setting('chapters_model') == 'claude-haiku-4-5-20251001'

    def test_explicit_replacement_models_survive_route_change(self, client):
        db = database.Database()
        db.set_setting('llm_provider', 'anthropic', is_default=False)
        db.set_setting('secondary_provider_enabled', 'true', is_default=False)
        db.set_setting('secondary_provider', 'ollama', is_default=False)
        db.set_setting('verification_model', 'old-model', is_default=False)

        response = client.put(
            '/api/v1/settings/ad-detection',
            data=json.dumps({
                'verificationProvider': 'secondary',
                'verificationModel': 'private/verification-model',
            }),
            content_type='application/json',
        )

        assert response.status_code == 200, response.data
        assert db.get_setting('verification_model') == 'private/verification-model'

    def test_primary_key_only_update_keeps_model_selection(self, client, monkeypatch):
        db = database.Database()
        db.set_setting('llm_provider', 'openrouter', is_default=False)
        db.set_setting('claude_model', 'private/openrouter-model', is_default=False)
        monkeypatch.setattr('api.settings.provider_phases.set_or_clear_secret', lambda *_args: None)
        fake_client = MagicMock()
        fake_client.probe_json_format_support.return_value = None

        with patch('api.settings.provider_phases.get_llm_client', return_value=fake_client):
            response = client.put(
                '/api/v1/settings/ad-detection',
                data=json.dumps({'openrouterApiKey': 'sk-or-new-key'}),
                content_type='application/json',
            )

        assert response.status_code == 200, response.data
        assert db.get_setting('claude_model') == 'private/openrouter-model'

    def test_failover_endpoint_change_clears_only_unsupplied_models(self, client):
        db = database.Database()
        db.set_setting('failover_llm_provider', 'openai-compatible', is_default=False)
        db.set_setting('failover_llm_base_url', 'https://old.example/v1', is_default=False)
        db.set_setting('failover_llm_detection_model', 'old-detection', is_default=False)
        db.set_setting('failover_llm_review_model', '', is_default=False)
        db.set_setting('failover_llm_verification_model', 'old-verification', is_default=False)
        db.set_setting('failover_llm_chapters_model', 'old-chapters', is_default=False)

        response = client.put(
            '/api/v1/settings/ad-detection',
            data=json.dumps({
                'failoverLlmBaseUrl': 'https://new.example/v1',
                'failoverLlmDetectionModel': 'private/new-model',
            }),
            content_type='application/json',
        )

        assert response.status_code == 200, response.data
        assert db.get_setting('failover_llm_detection_model') == 'private/new-model'
        assert db.get_setting('failover_llm_review_model') == ''
        assert db.get_setting('failover_llm_verification_model') == ''
        assert db.get_setting('failover_llm_chapters_model') == ''

    def test_global_provider_change_clears_cleanup_model(self, client):
        db = database.Database()
        db.set_setting('llm_provider', 'anthropic', is_default=False)
        db.set_setting('pattern_cleanup_model', 'old-cleanup-model', is_default=False)

        response = client.put(
            '/api/v1/settings/ad-detection',
            data=json.dumps({'llmProvider': 'openrouter'}),
            content_type='application/json',
        )

        assert response.status_code == 200, response.data
        assert db.get_setting('pattern_cleanup_model') == ''

    def test_same_as_pass_sentinel_survives_identity_change(self, client):
        db = database.Database()
        db.set_setting('llm_provider', 'anthropic', is_default=False)
        db.set_setting('review_model', 'same_as_pass', is_default=False)

        fake_model = MagicMock(id='z-ai/glm-5.3-flash')
        fake_client = MagicMock()
        fake_client.list_models.return_value = [fake_model]
        fake_client.probe_json_format_support.return_value = None
        with patch('api.settings.provider_phases.get_llm_client', return_value=fake_client):
            response = client.put(
                '/api/v1/settings/ad-detection',
                data=json.dumps({'llmProvider': 'openai-compatible'}),
                content_type='application/json',
            )
        assert response.status_code == 200, response.data
        assert db.get_setting('review_model') == 'same_as_pass'


    def test_single_put_routing_detection_to_secondary_keeps_its_model(self, client):
        """Changing the detection route changes its model account identity."""
        db = database.Database()
        previous = (db.get_setting('llm_provider'), db.get_setting('claude_model'))
        db.set_setting('llm_provider', 'anthropic', is_default=False)
        db.set_setting('claude_model', 'llama3', is_default=False)

        fake_model = MagicMock(id='claude-haiku-4-5-20251001')
        fake_client = MagicMock()
        fake_client.list_models.return_value = [fake_model]
        fake_client.probe_json_format_support.return_value = None
        try:
            with patch('api.settings.provider_phases.get_llm_client', return_value=fake_client):
                response = client.put(
                    '/api/v1/settings/ad-detection',
                    data=json.dumps({
                        'llmProvider': 'openai-compatible',
                        'secondaryProviderEnabled': True,
                        'secondaryProvider': 'ollama',
                        'detectionProvider': 'secondary',
                    }),
                    content_type='application/json',
                )
            assert response.status_code == 200, response.data
            assert db.get_setting('claude_model') == ''
        finally:
            db.clear_setting('secondary_provider_enabled')
            db.clear_setting('secondary_provider')
            db.clear_setting('detection_provider')
            db.set_setting('llm_provider', previous[0] or 'anthropic', is_default=False)
            db.set_setting('claude_model', previous[1] or '', is_default=False)


class TestProviderSaveHoldInvalidation:
    """A provider save lifts the hold that belonged to the account it
    changed, and only that one."""

    def _future(self):
        return (datetime.now(timezone.utc) + timedelta(hours=6)).strftime('%Y-%m-%dT%H:%M:%SZ')

    def test_base_url_change_lifts_the_scoped_primary_hold(self, client):
        db = database.Database()
        previous = (db.get_setting('llm_provider'), db.get_setting('openai_base_url'))
        db.set_setting('llm_provider', 'openai-compatible', is_default=False)
        record_hold_until(db, 'openai-compatible', self._future())

        fake_client = MagicMock()
        fake_client.list_models.return_value = []
        fake_client.probe_json_format_support.return_value = None
        try:
            with patch('api.settings.provider_phases.get_llm_client', return_value=fake_client):
                response = client.put(
                    '/api/v1/settings/ad-detection',
                    data=json.dumps({'openaiBaseUrl': 'http://localhost:9001/v1'}),
                    content_type='application/json',
                )
            assert response.status_code == 200, response.data
            assert is_queue_paused(db, 'openai-compatible', 'primary') is False
        finally:
            db.set_setting('llm_provider', previous[0] or 'anthropic', is_default=False)
            db.set_setting('openai_base_url', previous[1] or '', is_default=False)

    def test_provider_switch_lifts_the_outgoing_providers_hold(self, client):
        db = database.Database()
        previous = db.get_setting('llm_provider')
        db.set_setting('llm_provider', 'anthropic', is_default=False)
        record_hold_until(db, 'anthropic', self._future())

        fake_client = MagicMock()
        fake_client.list_models.return_value = []
        fake_client.probe_json_format_support.return_value = None
        try:
            with patch('api.settings.provider_phases.get_llm_client', return_value=fake_client):
                response = client.put(
                    '/api/v1/settings/ad-detection',
                    data=json.dumps({'llmProvider': 'openai-compatible'}),
                    content_type='application/json',
                )
            assert response.status_code == 200, response.data
            assert is_queue_paused(db, 'anthropic', 'primary') is False
        finally:
            db.set_setting('llm_provider', previous or 'anthropic', is_default=False)

    def test_provider_switch_with_both_accounts_held_resumes_once(self, client):
        """One save lifting two holds is one resume, not one webhook each."""
        db = database.Database()
        previous = db.get_setting('llm_provider')
        db.set_setting('llm_provider', 'anthropic', is_default=False)
        future = self._future()
        record_hold_until(db, 'anthropic', future)
        record_hold_until(db, 'openai-compatible', future)

        fake_client = MagicMock()
        fake_client.list_models.return_value = []
        fake_client.probe_json_format_support.return_value = None
        try:
            with patch('api.settings.provider_phases.get_llm_client', return_value=fake_client), \
                    patch('rate_limit_hold.fire_queue_resumed_event') as fire:
                response = client.put(
                    '/api/v1/settings/ad-detection',
                    data=json.dumps({'llmProvider': 'openai-compatible'}),
                    content_type='application/json',
                )
            assert response.status_code == 200, response.data
            fire.assert_called_once()
            assert is_queue_paused(db, 'anthropic', 'primary') is False
            assert is_queue_paused(db, 'openai-compatible', 'primary') is False
        finally:
            db.set_setting('llm_provider', previous or 'anthropic', is_default=False)

    def test_secondary_provider_switch_lifts_the_outgoing_secondary_hold(self, client):
        db = database.Database()
        db.set_setting('secondary_provider', 'ollama', is_default=False)
        record_hold_until(db, 'ollama', self._future(), credential_slot='secondary')
        try:
            response = client.put(
                '/api/v1/settings/ad-detection',
                data=json.dumps({'secondaryProvider': 'openrouter'}),
                content_type='application/json',
            )
            assert response.status_code == 200, response.data
            assert is_queue_paused(db, 'ollama', 'secondary') is False
        finally:
            db.clear_setting('secondary_provider')

    def test_secondary_save_without_a_secondary_type_keeps_the_primary_hold(self, client):
        db = database.Database()
        previous = db.get_setting('llm_provider')
        db.set_setting('llm_provider', 'anthropic', is_default=False)
        db.clear_setting('secondary_provider')
        future = self._future()
        db.set_setting('rate_limit_hold_until', future, is_default=False)
        try:
            with patch('rate_limit_hold.fire_queue_resumed_event') as fire:
                response = client.put(
                    '/api/v1/settings/ad-detection',
                    data=json.dumps({'secondaryProviderEnabled': True}),
                    content_type='application/json',
                )
            assert response.status_code == 200, response.data
            assert db.get_setting('rate_limit_hold_until') == future
            fire.assert_not_called()
        finally:
            db.clear_setting('rate_limit_hold_until')
            db.clear_setting('secondary_provider_enabled')
            db.set_setting('llm_provider', previous or 'anthropic', is_default=False)


class TestPerPhaseProviderSettings:
    """GET/PUT surface for detectionProvider/verificationProvider/
    chaptersProvider/reviewProvider (see llm_route.py for the resolution
    order these settings feed)."""

    @pytest.fixture(autouse=True)
    def _clear_provider_overrides(self):
        # This module shares one DB singleton with every other settings test
        # module in the same pytest run; an override left set here would
        # falsely exempt a stage from provider-change pruning elsewhere.
        db = database.Database()
        for key in ('detection_provider', 'verification_provider',
                    'chapters_provider', 'review_provider'):
            db.clear_setting(key)
        yield
        for key in ('detection_provider', 'verification_provider',
                    'chapters_provider', 'review_provider'):
            db.clear_setting(key)

    def test_get_returns_null_for_unset_overrides_and_same_as_pass_for_review(self, client):
        response = client.get('/api/v1/settings')
        assert response.status_code == 200, response.data
        body = json.loads(response.data)
        assert body['detectionProvider']['value'] is None
        assert body['verificationProvider']['value'] is None
        assert body['chaptersProvider']['value'] is None
        assert body['reviewProvider']['value'] == 'same_as_pass'

    def test_get_reflects_persisted_overrides(self, client):
        db = database.Database()
        db.set_setting('detection_provider', 'primary', is_default=False)
        db.set_setting('verification_provider', 'secondary', is_default=False)
        db.set_setting('chapters_provider', 'same_as_detection', is_default=False)
        db.set_setting('review_provider', 'primary', is_default=False)

        response = client.get('/api/v1/settings')
        assert response.status_code == 200, response.data
        body = json.loads(response.data)
        assert body['detectionProvider']['value'] == 'primary'
        assert body['verificationProvider']['value'] == 'secondary'
        assert body['chaptersProvider']['value'] == 'same_as_detection'
        assert body['reviewProvider']['value'] == 'primary'

    @pytest.mark.parametrize('payload_key', [
        'detectionProvider', 'verificationProvider', 'chaptersProvider', 'reviewProvider',
    ])
    def test_put_invalid_provider_rejected(self, client, payload_key):
        response = client.put(
            '/api/v1/settings/ad-detection',
            data=json.dumps({payload_key: 'not-a-real-provider'}),
            content_type='application/json',
        )
        assert response.status_code == 400, response.data

    @pytest.mark.parametrize('setting_key,payload_key', [
        ('detection_provider', 'detectionProvider'),
        ('verification_provider', 'verificationProvider'),
        ('chapters_provider', 'chaptersProvider'),
    ])
    def test_put_valid_provider_persists(self, client, setting_key, payload_key):
        db = database.Database()
        response = client.put(
            '/api/v1/settings/ad-detection',
            data=json.dumps({payload_key: 'secondary'}),
            content_type='application/json',
        )
        assert response.status_code == 200, response.data
        assert db.get_setting(setting_key) == 'secondary'

    @pytest.mark.parametrize('setting_key,payload_key', [
        ('verification_provider', 'verificationProvider'),
        ('chapters_provider', 'chaptersProvider'),
    ])
    def test_put_same_as_detection_persists(self, client, setting_key, payload_key):
        db = database.Database()
        response = client.put(
            '/api/v1/settings/ad-detection',
            data=json.dumps({payload_key: 'same_as_detection'}),
            content_type='application/json',
        )
        assert response.status_code == 200, response.data
        assert db.get_setting(setting_key) == 'same_as_detection'

    def test_put_detection_provider_rejects_same_as_detection(self, client):
        # same_as_detection is only meaningful for verification/chapters,
        # which inherit detection's own slot.
        response = client.put(
            '/api/v1/settings/ad-detection',
            data=json.dumps({'detectionProvider': 'same_as_detection'}),
            content_type='application/json',
        )
        assert response.status_code == 400, response.data

    @pytest.mark.parametrize('setting_key,payload_key', [
        ('detection_provider', 'detectionProvider'),
        ('verification_provider', 'verificationProvider'),
        ('chapters_provider', 'chaptersProvider'),
    ])
    def test_put_empty_string_clears_provider_override(self, client, setting_key, payload_key):
        db = database.Database()
        db.set_setting(setting_key, 'secondary', is_default=False)
        response = client.put(
            '/api/v1/settings/ad-detection',
            data=json.dumps({payload_key: ''}),
            content_type='application/json',
        )
        assert response.status_code == 200, response.data
        assert db.get_setting(setting_key) is None

    def test_put_review_provider_valid_value_persists(self, client):
        db = database.Database()
        response = client.put(
            '/api/v1/settings/ad-detection',
            data=json.dumps({'reviewProvider': 'secondary'}),
            content_type='application/json',
        )
        assert response.status_code == 200, response.data
        assert db.get_setting('review_provider') == 'secondary'

    def test_put_review_provider_accepts_same_as_pass(self, client):
        db = database.Database()
        db.set_setting('review_provider', 'secondary', is_default=False)
        response = client.put(
            '/api/v1/settings/ad-detection',
            data=json.dumps({'reviewProvider': 'same_as_pass'}),
            content_type='application/json',
        )
        assert response.status_code == 200, response.data
        assert db.get_setting('review_provider') == 'same_as_pass'


class TestOpenaiBaseUrlValidation:
    def test_pure_settings_validator_checks_url_syntax_without_dns(self, monkeypatch):
        db = database.Database()
        monkeypatch.setattr(
            provider_phases, 'validate_base_url',
            lambda *_args: pytest.fail('pure settings validation must not resolve provider URLs'))

        assert ad_detection.validate_settings_payload(
            db, {'openaiBaseUrl': 'https://provider.example/v1'}) is None
        assert ad_detection.validate_settings_payload(
            db, {'openaiBaseUrl': 'file:///etc/passwd'}) == (
                "Invalid base URL: Blocked URL scheme: 'file'", 400)

    def test_provider_endpoint_security_validation_runs_before_write_transaction(
            self, client, monkeypatch):
        db = database.Database()

        def validate_outside_transaction(value):
            assert not db.in_settings_transaction()

        monkeypatch.setattr(provider_phases, 'validate_base_url', validate_outside_transaction)
        response = client.put(
            '/api/v1/settings/ad-detection',
            data=json.dumps({'secondaryProviderBaseUrl': 'https://provider.example/v1'}),
            content_type='application/json',
        )

        assert response.status_code == 200, response.data

    @pytest.mark.parametrize(('payload', 'expected'), [
        ({'providerRequestsPerMin': -1}, 'providerRequestsPerMin must be at least 0'),
        ({'detectionProvider': 'unknown'}, 'detectionProvider must be one of:'),
        ({'adAddressingMode': 'invalid'}, 'adAddressingMode must be'),
        ({'queueManualBoost': 101}, 'queueManualBoost must be between 0 and 100'),
        ({'adChapterTitleFormat': '{invalid}'}, 'adChapterTitleFormat must be text'),
        ({'audioCueFreqMinHz': 500, 'audioCueFreqMaxHz': 400},
         'audioCueFreqMinHz must be below audioCueFreqMaxHz'),
        ({'maxAdDurationSeconds': 901}, 'maxAdDurationSeconds cannot exceed'),
        ({'maxLlmWindowAdSeconds': 59}, 'maxLlmWindowAdSeconds must be between 60 and 900'),
        ({'maxLlmWindowAdSeconds': 901}, 'maxLlmWindowAdSeconds must be between 60 and 900'),
        ({'maxLlmWindowAdSeconds': 'abc'}, 'maxLlmWindowAdSeconds must be a number'),
    ])
    def test_shared_validator_rejects_invalid_values_without_writes(self, payload, expected):
        db = database.Database()
        before = db.get_all_settings()

        issue = ad_detection.validate_settings_payload(db, payload)

        assert issue is not None
        assert issue[0].startswith(expected)
        assert db.get_all_settings() == before

    def test_stage_reset_validation_uses_environment_default(self, preserve_setting, monkeypatch):
        db = database.Database()
        for key in ('window_size_seconds', 'window_overlap_seconds',
                    'chapter_target_seconds', 'chapter_window_seconds',
                    'chapter_min_duration_seconds'):
            preserve_setting(key)
        monkeypatch.setenv('WINDOW_SIZE_SECONDS', '600')
        monkeypatch.setenv('CHAPTER_TARGET_SECONDS', '600')
        db.set_setting('window_size_seconds', '3600')
        db.set_setting('window_overlap_seconds', '1500')
        db.set_setting('chapter_target_seconds', '900')
        db.set_setting('chapter_window_seconds', '2700')
        db.set_setting('chapter_min_duration_seconds', '700')

        window_issue = ad_detection.validate_settings_payload(
            db, {'windowSizeSeconds': None})
        chapter_issue = ad_detection.validate_settings_payload(
            db, {'chapterTargetSeconds': None})

        assert window_issue == (
            'windowOverlapSeconds must be less than windowSizeSeconds', 400)
        assert chapter_issue == (
            'chapterMinDurationSeconds must not exceed chapterTargetSeconds', 400)

    def test_resetting_related_stage_values_validates_their_defaults(
            self, preserve_setting, monkeypatch):
        db = database.Database()
        for key in ('window_size_seconds', 'window_overlap_seconds'):
            preserve_setting(key)
        monkeypatch.setenv('WINDOW_SIZE_SECONDS', '600')
        monkeypatch.setenv('WINDOW_OVERLAP_SECONDS', '300')
        db.set_setting('window_size_seconds', '3600')
        db.set_setting('window_overlap_seconds', '1500')

        assert ad_detection.validate_settings_payload(db, {
            'windowSizeSeconds': None,
            'windowOverlapSeconds': None,
        }) is None

    def test_put_rejects_userinfo_base_url(self, client):
        db = database.Database()
        before = db.get_setting('openai_base_url')
        response = client.put(
            '/api/v1/settings/ad-detection',
            data=json.dumps({'openaiBaseUrl': 'https://user:pass@example.com/v1'}),
            content_type='application/json',
        )
        assert response.status_code == 400, response.data
        assert 'credentials' in json.loads(response.data)['error']
        assert db.get_setting('openai_base_url') == before

    def test_put_rejects_userinfo_whisper_base_url(self, client):
        db = database.Database()
        before = db.get_setting('whisper_api_base_url')
        response = client.put(
            '/api/v1/settings/ad-detection',
            data=json.dumps({'whisperApiBaseUrl': 'https://user:pass@whisper.example.com/v1'}),
            content_type='application/json',
        )
        assert response.status_code == 400, response.data
        assert 'credentials' in json.loads(response.data)['error']
        assert db.get_setting('whisper_api_base_url') == before


class TestSecondaryProviderSettings:
    """GET/PUT surface for the optional secondary provider:
    secondaryProviderEnabled/secondaryProvider/secondaryProviderBaseUrl
    plus the secondaryProviderApiKey secret."""

    @pytest.fixture(autouse=True)
    def _clear_secondary_provider(self):
        db = database.Database()
        for key in ('secondary_provider_enabled', 'secondary_provider',
                    'secondary_provider_base_url'):
            db.clear_setting(key)
        db.clear_secret('secondary_provider_api_key')
        yield
        for key in ('secondary_provider_enabled', 'secondary_provider',
                    'secondary_provider_base_url'):
            db.clear_setting(key)
        db.clear_secret('secondary_provider_api_key')

    def test_get_defaults(self, client):
        response = client.get('/api/v1/settings')
        assert response.status_code == 200, response.data
        body = json.loads(response.data)
        assert body['secondaryProviderEnabled']['value'] is False
        assert body['secondaryProvider']['value'] is None
        assert body['secondaryProviderBaseUrl']['value'] == 'http://localhost:8000/v1'
        assert body['secondaryProviderApiKeyConfigured'] is False

    def test_put_enabled_and_type_persist(self, client):
        db = database.Database()
        response = client.put(
            '/api/v1/settings/ad-detection',
            data=json.dumps({
                'secondaryProviderEnabled': True,
                'secondaryProvider': 'openrouter',
                'secondaryProviderBaseUrl': 'https://openrouter.ai/api/v1',
            }),
            content_type='application/json',
        )
        assert response.status_code == 200, response.data
        assert db.get_setting('secondary_provider_enabled') == 'true'
        assert db.get_setting('secondary_provider') == 'openrouter'
        assert db.get_setting('secondary_provider_base_url') == 'https://openrouter.ai/api/v1'

    def test_put_invalid_secondary_provider_type_rejected(self, client):
        response = client.put(
            '/api/v1/settings/ad-detection',
            data=json.dumps({'secondaryProvider': 'not-a-real-provider'}),
            content_type='application/json',
        )
        assert response.status_code == 400, response.data

    def test_invalid_primary_provider_keeps_the_secondary_block_untouched(self, client):
        """The secondary phase writes first, so every field the primary phase
        would reject has to be validated before it runs."""
        db = database.Database()
        db.set_setting('secondary_provider', 'ollama', is_default=False)
        future = (datetime.now(timezone.utc)
                  + timedelta(hours=6)).strftime('%Y-%m-%dT%H:%M:%SZ')
        record_hold_until(db, 'ollama', future, credential_slot='secondary')
        try:
            response = client.put(
                '/api/v1/settings/ad-detection',
                data=json.dumps({'secondaryProvider': 'openai-compatible',
                                 'secondaryProviderEnabled': True,
                                 'llmProvider': 'bogus'}),
                content_type='application/json',
            )
            assert response.status_code == 400, response.data
            assert db.get_setting('secondary_provider') == 'ollama'
            assert get_hold_until(db, 'ollama:secondary') == future
        finally:
            clear_hold(db, 'ollama:secondary')

    def test_put_empty_secondary_provider_clears_override(self, client):
        db = database.Database()
        db.set_setting('secondary_provider', 'openrouter', is_default=False)
        response = client.put(
            '/api/v1/settings/ad-detection',
            data=json.dumps({'secondaryProvider': ''}),
            content_type='application/json',
        )
        assert response.status_code == 200, response.data
        assert db.get_setting('secondary_provider') is None

    def test_put_api_key_reports_configured(self, client, monkeypatch):
        monkeypatch.setenv('MINUSPOD_MASTER_PASSPHRASE', 'test-pass-secondary')
        import secrets_crypto
        secrets_crypto.reset_cache()
        try:
            response = client.put(
                '/api/v1/settings/ad-detection',
                data=json.dumps({'secondaryProviderApiKey': 'sk-test-secondary-key'}),
                content_type='application/json',
            )
            assert response.status_code == 200, response.data
            body = json.loads(client.get('/api/v1/settings').data)
            assert body['secondaryProviderApiKeyConfigured'] is True
        finally:
            secrets_crypto.reset_cache()

    def test_put_api_key_is_encrypted_and_never_echoed(self, client, monkeypatch):
        monkeypatch.setenv('MINUSPOD_MASTER_PASSPHRASE', 'test-pass-secondary')
        import secrets_crypto
        secrets_crypto.reset_cache()
        try:
            response = client.put(
                '/api/v1/settings/ad-detection',
                data=json.dumps({'secondaryProviderApiKey': 'sk-test-secondary-key'}),
                content_type='application/json',
            )
            assert response.status_code == 200, response.data
            db = database.Database()
            raw = db.get_setting('secondary_provider_api_key')
            assert raw.startswith('enc:v1:')
            assert 'sk-test-secondary-key' not in raw
            assert db.get_secret('secondary_provider_api_key') == 'sk-test-secondary-key'

            get_body = json.loads(client.get('/api/v1/settings').data)
            assert 'sk-test-secondary-key' not in json.dumps(get_body)
        finally:
            secrets_crypto.reset_cache()

    def test_put_rejects_ssrf_base_url(self, client):
        response = client.put(
            '/api/v1/settings/ad-detection',
            data=json.dumps({'secondaryProviderBaseUrl': 'http://169.254.169.254/latest'}),
            content_type='application/json',
        )
        assert response.status_code == 400, response.data

    def test_put_rejects_userinfo_base_url(self, client):
        db = database.Database()
        response = client.put(
            '/api/v1/settings/ad-detection',
            data=json.dumps({
                'secondaryProviderBaseUrl': 'http://user:pass@server:8000/v1'}),
            content_type='application/json',
        )
        assert response.status_code == 400, response.data
        assert 'credentials' in json.loads(response.data)['error']
        assert db.get_setting('secondary_provider_base_url') is None

    def test_put_empty_base_url_clears_to_default(self, client):
        db = database.Database()
        db.set_setting('secondary_provider_base_url', 'https://openrouter.ai/api/v1',
                       is_default=False)
        response = client.put(
            '/api/v1/settings/ad-detection',
            data=json.dumps({'secondaryProviderBaseUrl': ''}),
            content_type='application/json',
        )
        assert response.status_code == 200, response.data
        assert db.get_setting('secondary_provider_base_url') is None
        get_body = json.loads(client.get('/api/v1/settings').data)
        assert get_body['secondaryProviderBaseUrl']['value'] == 'http://localhost:8000/v1'
        assert get_body['secondaryProviderBaseUrl']['isDefault'] is True

    def test_put_enabled_toggle_round_trips(self, client):
        db = database.Database()
        on = client.put(
            '/api/v1/settings/ad-detection',
            data=json.dumps({'secondaryProviderEnabled': True}),
            content_type='application/json',
        )
        assert on.status_code == 200, on.data
        assert json.loads(client.get('/api/v1/settings').data)['secondaryProviderEnabled']['value'] is True

        off = client.put(
            '/api/v1/settings/ad-detection',
            data=json.dumps({'secondaryProviderEnabled': False}),
            content_type='application/json',
        )
        assert off.status_code == 200, off.data
        assert json.loads(client.get('/api/v1/settings').data)['secondaryProviderEnabled']['value'] is False
        assert db.get_setting('secondary_provider_enabled') == 'false'


class TestSecondaryProviderChangeLiftsRateLimitHold:
    """A secondary-slot credential/base/type/enabled change lifts an active
    rate-limit hold the same way a primary provider change does (#696):
    the pause belongs to the account and endpoint that returned the 429."""

    @pytest.fixture
    def held(self):
        db = database.Database()
        until = (datetime.now(timezone.utc) + timedelta(hours=2)).strftime('%Y-%m-%dT%H:%M:%SZ')
        db.set_setting('rate_limit_hold_until', until, is_default=False)
        db.set_setting('rate_limit_hold_since', '2026-01-01T00:00:00Z', is_default=False)
        yield db
        db.clear_setting('rate_limit_hold_until')
        db.clear_setting('rate_limit_hold_since')
        db.clear_setting('secondary_provider_enabled')
        db.clear_setting('secondary_provider')
        db.clear_setting('secondary_provider_base_url')
        db.clear_secret('secondary_provider_api_key')

    @patch('rate_limit_hold.fire_queue_resumed_event')
    def test_secondary_enabled_toggle_lifts_that_slots_hold(self, mock_fire, client, held):
        """The secondary slot's own hold goes; the unscoped marker stays,
        since it may belong to primary."""
        blanket = held.get_setting('rate_limit_hold_until')
        held.set_setting('secondary_provider', 'ollama', is_default=False)
        record_hold_until(held, 'ollama', blanket, credential_slot='secondary')
        try:
            resp = client.put(
                '/api/v1/settings/ad-detection',
                data=json.dumps({'secondaryProviderEnabled': True}),
                content_type='application/json',
            )
            assert resp.status_code == 200, resp.data
            assert get_hold_until(held, 'ollama:secondary') is None
            assert held.get_setting('rate_limit_hold_until') == blanket
            mock_fire.assert_called_once()
        finally:
            clear_hold(held, 'ollama:secondary')

    @patch('rate_limit_hold.fire_queue_resumed_event')
    def test_unrelated_change_leaves_hold(self, mock_fire, client, held):
        until = held.get_setting('rate_limit_hold_until')
        resp = client.put(
            '/api/v1/settings/ad-detection',
            data=json.dumps({'reviewMaxBoundaryShift': 45}),
            content_type='application/json',
        )
        assert resp.status_code == 200, resp.data
        assert held.get_setting('rate_limit_hold_until') == until
        mock_fire.assert_not_called()


class TestAudioBitrateValidation:
    """audioBitrate round-trip + validation (GET /settings once omitted it and PUT had no apply phase)."""

    def _get_settings(self, client):
        resp = client.get('/api/v1/settings')
        assert resp.status_code == 200
        return json.loads(resp.data)

    def test_get_exposes_audio_bitrate_with_default(self, client):
        data = self._get_settings(client)
        assert 'audioBitrate' in data
        assert data['audioBitrate']['value'] == '128k'
        assert data['audioBitrate']['isDefault'] is True
        assert data['defaults']['audioBitrate'] == '128k'

    def test_put_persists_valid_bitrate(self, client):
        resp = client.put(
            '/api/v1/settings/ad-detection',
            data=json.dumps({'audioBitrate': '256k'}),
            content_type='application/json',
        )
        assert resp.status_code == 200

        data = self._get_settings(client)
        assert data['audioBitrate']['value'] == '256k'
        assert data['audioBitrate']['isDefault'] is False

    def test_put_rejects_invalid_bitrate(self, client):
        resp = client.put(
            '/api/v1/settings/ad-detection',
            data=json.dumps({'audioBitrate': '999k'}),
            content_type='application/json',
        )
        assert resp.status_code == 400
        assert 'audioBitrate' in json.loads(resp.data)['error']

    def test_reset_restores_default_bitrate(self, client):
        client.put(
            '/api/v1/settings/ad-detection',
            data=json.dumps({'audioBitrate': '64k'}),
            content_type='application/json',
        )
        assert self._get_settings(client)['audioBitrate']['value'] == '64k'

        resp = client.post('/api/v1/settings/ad-detection/reset')
        assert resp.status_code == 200

        data = self._get_settings(client)
        assert data['audioBitrate']['value'] == '128k'
        assert data['audioBitrate']['isDefault'] is True


class TestAudioEncoderCompressionLevelValidation:
    """audioEncoderCompressionLevel round-trip + validation ('default' or '0'..'9')."""

    def _get_settings(self, client):
        resp = client.get('/api/v1/settings')
        assert resp.status_code == 200
        return json.loads(resp.data)

    def test_get_exposes_compression_level_with_default(self, client):
        data = self._get_settings(client)
        assert data['audioEncoderCompressionLevel']['value'] == 'default'
        assert data['audioEncoderCompressionLevel']['isDefault'] is True

    def test_put_accepts_default_and_digit_values(self, client):
        for value in ('default', '0', '7', '9'):
            resp = client.put(
                '/api/v1/settings/ad-detection',
                data=json.dumps({'audioEncoderCompressionLevel': value}),
                content_type='application/json',
            )
            assert resp.status_code == 200, resp.data
            assert self._get_settings(client)['audioEncoderCompressionLevel']['value'] == value

    def test_put_rejects_out_of_range_and_non_numeric_values(self, client):
        for value in ('10', 'fast'):
            resp = client.put(
                '/api/v1/settings/ad-detection',
                data=json.dumps({'audioEncoderCompressionLevel': value}),
                content_type='application/json',
            )
            assert resp.status_code == 400
            assert 'audioEncoderCompressionLevel' in json.loads(resp.data)['error']


class TestArtworkBadgePositionValidation:
    """artworkBadgePosition round-trip + validation (issue #600)."""

    @pytest.fixture(autouse=True)
    def _reset_artwork_badge_position(self):
        db = database.Database()
        db.set_setting('artwork_badge_position', 'bottom-right', is_default=True)
        yield
        db.set_setting('artwork_badge_position', 'bottom-right', is_default=True)

    def _get_settings(self, client):
        resp = client.get('/api/v1/settings')
        assert resp.status_code == 200
        return json.loads(resp.data)

    def test_get_exposes_default_bottom_right(self, client):
        data = self._get_settings(client)
        assert data['artworkBadgePosition']['value'] == 'bottom-right'
        assert data['artworkBadgePosition']['isDefault'] is True
        assert data['defaults']['artworkBadgePosition'] == 'bottom-right'

    def test_put_persists_valid_position(self, client):
        resp = client.put(
            '/api/v1/settings/ad-detection',
            data=json.dumps({'artworkBadgePosition': 'top-left'}),
            content_type='application/json',
        )
        assert resp.status_code == 200

        data = self._get_settings(client)
        assert data['artworkBadgePosition']['value'] == 'top-left'
        assert data['artworkBadgePosition']['isDefault'] is False

    def test_put_rejects_unknown_position(self, client):
        resp = client.put(
            '/api/v1/settings/ad-detection',
            data=json.dumps({'artworkBadgePosition': 'middle'}),
            content_type='application/json',
        )
        assert resp.status_code == 400
        assert 'artworkBadgePosition' in json.loads(resp.data)['error']


class TestSkipFlacCompressionValidation:
    """skipFlacCompression boolean round-trip + reset.

    The toggle lives in `_apply_whisper_fields` but the setting is global, so it is exercised regardless of backend.
    """

    def _get_settings(self, client):
        resp = client.get('/api/v1/settings')
        assert resp.status_code == 200
        return json.loads(resp.data)

    def test_get_exposes_skip_flac_with_default_false(self, client):
        data = self._get_settings(client)
        assert 'skipFlacCompression' in data
        assert data['skipFlacCompression']['value'] is False
        assert data['skipFlacCompression']['isDefault'] is True
        assert data['defaults']['skipFlacCompression'] is False

    def test_put_persists_true_as_bool(self, client):
        resp = client.put(
            '/api/v1/settings/ad-detection',
            data=json.dumps({'skipFlacCompression': True}),
            content_type='application/json',
        )
        assert resp.status_code == 200

        data = self._get_settings(client)
        assert data['skipFlacCompression']['value'] is True
        assert data['skipFlacCompression']['isDefault'] is False

    def test_put_accepts_truthy_strings(self, client):
        for raw in ('true', '1', 'yes', 'TRUE', 'Yes'):
            resp = client.put(
                '/api/v1/settings/ad-detection',
                data=json.dumps({'skipFlacCompression': raw}),
                content_type='application/json',
            )
            assert resp.status_code == 200, raw
            assert self._get_settings(client)['skipFlacCompression']['value'] is True

    def test_put_accepts_falsy_strings(self, client):
        # First flip it on so we can confirm the falsy path actually turns it off.
        client.put(
            '/api/v1/settings/ad-detection',
            data=json.dumps({'skipFlacCompression': True}),
            content_type='application/json',
        )
        for raw in ('false', '0', 'no', 'FALSE', 'No'):
            resp = client.put(
                '/api/v1/settings/ad-detection',
                data=json.dumps({'skipFlacCompression': True}),
                content_type='application/json',
            )
            assert resp.status_code == 200

            resp = client.put(
                '/api/v1/settings/ad-detection',
                data=json.dumps({'skipFlacCompression': raw}),
                content_type='application/json',
            )
            assert resp.status_code == 200, raw
            assert self._get_settings(client)['skipFlacCompression']['value'] is False

    def test_reset_restores_false(self, client):
        client.put(
            '/api/v1/settings/ad-detection',
            data=json.dumps({'skipFlacCompression': True}),
            content_type='application/json',
        )
        assert self._get_settings(client)['skipFlacCompression']['value'] is True

        resp = client.post('/api/v1/settings/ad-detection/reset')
        assert resp.status_code == 200

        data = self._get_settings(client)
        assert data['skipFlacCompression']['value'] is False
        assert data['skipFlacCompression']['isDefault'] is True


class TestAdDetectionParallelWindowsValidation:
    """adDetectionParallelWindows int round-trip, range validator, and reset."""

    def _get_settings(self, client):
        resp = client.get('/api/v1/settings')
        assert resp.status_code == 200
        return json.loads(resp.data)

    def test_get_exposes_default_of_4(self, client):
        data = self._get_settings(client)
        assert 'adDetectionParallelWindows' in data
        assert data['adDetectionParallelWindows']['value'] == 4
        assert data['adDetectionParallelWindows']['isDefault'] is True
        assert data['defaults']['adDetectionParallelWindows'] == 4

    def test_put_persists_valid_int(self, client):
        resp = client.put(
            '/api/v1/settings/ad-detection',
            data=json.dumps({'adDetectionParallelWindows': 8}),
            content_type='application/json',
        )
        assert resp.status_code == 200

        data = self._get_settings(client)
        assert data['adDetectionParallelWindows']['value'] == 8
        assert data['adDetectionParallelWindows']['isDefault'] is False

    def test_put_rejects_zero(self, client):
        resp = client.put(
            '/api/v1/settings/ad-detection',
            data=json.dumps({'adDetectionParallelWindows': 0}),
            content_type='application/json',
        )
        assert resp.status_code == 400
        assert 'adDetectionParallelWindows' in json.loads(resp.data)['error']

    def test_put_rejects_over_ceiling(self, client):
        resp = client.put(
            '/api/v1/settings/ad-detection',
            data=json.dumps({'adDetectionParallelWindows': 33}),
            content_type='application/json',
        )
        assert resp.status_code == 400

    def test_put_rejects_non_integer(self, client):
        resp = client.put(
            '/api/v1/settings/ad-detection',
            data=json.dumps({'adDetectionParallelWindows': 'four'}),
            content_type='application/json',
        )
        assert resp.status_code == 400

    def test_reset_restores_default(self, client):
        client.put(
            '/api/v1/settings/ad-detection',
            data=json.dumps({'adDetectionParallelWindows': 16}),
            content_type='application/json',
        )
        assert self._get_settings(client)['adDetectionParallelWindows']['value'] == 16

        resp = client.post('/api/v1/settings/ad-detection/reset')
        assert resp.status_code == 200

        data = self._get_settings(client)
        assert data['adDetectionParallelWindows']['value'] == 4
        assert data['adDetectionParallelWindows']['isDefault'] is True


class TestAudioCueCaptureIntroOutroValidation:
    """Issue #350 follow-up: the show-intro / show-outro cue capture ceilings
    are DB-settable (audio_cue_capture_max_intro/outro_seconds) instead of a
    hardcoded 60s. Round-trip, range validation (0.05-120), and reset."""

    def _get_settings(self, client):
        resp = client.get('/api/v1/settings')
        assert resp.status_code == 200
        return json.loads(resp.data)

    def test_get_exposes_intro_outro_with_default_60(self, client):
        data = self._get_settings(client)
        for key in ('audioCueCaptureMaxIntroSeconds', 'audioCueCaptureMaxOutroSeconds'):
            assert key in data
            assert data[key]['value'] == 60.0
            assert data[key]['isDefault'] is True
            assert data['defaults'][key] == 60.0

    def test_put_persists_valid_intro_outro(self, client):
        resp = client.put(
            '/api/v1/settings/ad-detection',
            data=json.dumps({
                'audioCueCaptureMaxIntroSeconds': 90,
                'audioCueCaptureMaxOutroSeconds': 25,
            }),
            content_type='application/json',
        )
        assert resp.status_code == 200, resp.data

        data = self._get_settings(client)
        assert data['audioCueCaptureMaxIntroSeconds']['value'] == 90
        assert data['audioCueCaptureMaxIntroSeconds']['isDefault'] is False
        assert data['audioCueCaptureMaxOutroSeconds']['value'] == 25

    def test_put_rejects_over_ceiling(self, client):
        resp = client.put(
            '/api/v1/settings/ad-detection',
            data=json.dumps({'audioCueCaptureMaxIntroSeconds': 121}),
            content_type='application/json',
        )
        assert resp.status_code == 400
        assert 'audioCueCaptureMaxIntroSeconds' in json.loads(resp.data)['error']

    def test_put_rejects_below_floor(self, client):
        resp = client.put(
            '/api/v1/settings/ad-detection',
            data=json.dumps({'audioCueCaptureMaxOutroSeconds': 0.0}),
            content_type='application/json',
        )
        assert resp.status_code == 400
        assert 'audioCueCaptureMaxOutroSeconds' in json.loads(resp.data)['error']

    def test_put_rejects_non_number(self, client):
        resp = client.put(
            '/api/v1/settings/ad-detection',
            data=json.dumps({'audioCueCaptureMaxIntroSeconds': 'long'}),
            content_type='application/json',
        )
        assert resp.status_code == 400

    def test_put_rejects_nan(self, client):
        # JSON parsing accepts NaN, and nan<lo / nan>hi are both False, so a
        # plain range check would let it through. The finite guard must reject it.
        resp = client.put(
            '/api/v1/settings/ad-detection',
            data=json.dumps({'audioCueCaptureMaxIntroSeconds': float('nan')}),
            content_type='application/json',
        )
        assert resp.status_code == 400
        assert 'audioCueCaptureMaxIntroSeconds' in json.loads(resp.data)['error']

    def test_reset_restores_default_60(self, client):
        client.put(
            '/api/v1/settings/ad-detection',
            data=json.dumps({
                'audioCueCaptureMaxIntroSeconds': 100,
                'audioCueCaptureMaxOutroSeconds': 15,
            }),
            content_type='application/json',
        )
        assert self._get_settings(client)['audioCueCaptureMaxIntroSeconds']['value'] == 100

        resp = client.post('/api/v1/settings/ad-detection/reset')
        assert resp.status_code == 200

        data = self._get_settings(client)
        assert data['audioCueCaptureMaxIntroSeconds']['value'] == 60.0
        assert data['audioCueCaptureMaxIntroSeconds']['isDefault'] is True
        assert data['audioCueCaptureMaxOutroSeconds']['value'] == 60.0
        assert data['audioCueCaptureMaxOutroSeconds']['isDefault'] is True


class TestSizeCapSettings:
    """Size caps (issue #491): env-backed with UI/API controls."""

    def _get_settings(self, client):
        resp = client.get('/api/v1/settings')
        assert resp.status_code == 200
        return json.loads(resp.data)

    def test_get_exposes_size_caps_with_defaults(self, client):
        data = self._get_settings(client)
        assert data['maxArtworkBytes']['value'] == 25 * 1024 * 1024
        assert data['maxRssBytes']['value'] == 200 * 1024 * 1024
        assert data['maxAudioDownloadMb']['value'] == 500
        assert data['defaults']['maxArtworkBytes'] == 25 * 1024 * 1024
        assert data['defaults']['maxRssBytes'] == 200 * 1024 * 1024
        assert data['defaults']['maxAudioDownloadMb'] == 500

    def test_put_persists_size_caps(self, client):
        resp = client.put(
            '/api/v1/settings/ad-detection',
            data=json.dumps({
                'maxArtworkBytes': 10 * 1024 * 1024,
                'maxRssBytes': 100 * 1024 * 1024,
                'maxAudioDownloadMb': 750,
            }),
            content_type='application/json',
        )
        assert resp.status_code == 200
        data = self._get_settings(client)
        assert data['maxArtworkBytes']['value'] == 10 * 1024 * 1024
        assert data['maxArtworkBytes']['isDefault'] is False
        assert data['maxRssBytes']['value'] == 100 * 1024 * 1024
        assert data['maxAudioDownloadMb']['value'] == 750

    def test_put_rejects_out_of_range_artwork_cap(self, client):
        resp = client.put(
            '/api/v1/settings/ad-detection',
            data=json.dumps({'maxArtworkBytes': 10}),
            content_type='application/json',
        )
        assert resp.status_code == 400
        assert 'maxArtworkBytes' in json.loads(resp.data)['error']

    def test_put_rejects_non_integer_download_cap(self, client):
        resp = client.put(
            '/api/v1/settings/ad-detection',
            data=json.dumps({'maxAudioDownloadMb': 'lots'}),
            content_type='application/json',
        )
        assert resp.status_code == 400

    def test_reset_restores_size_cap_defaults(self, client):
        client.put(
            '/api/v1/settings/ad-detection',
            data=json.dumps({'maxAudioDownloadMb': 900}),
            content_type='application/json',
        )
        resp = client.post('/api/v1/settings/ad-detection/reset')
        assert resp.status_code == 200
        data = self._get_settings(client)
        assert data['maxAudioDownloadMb']['value'] == 500
        assert data['maxAudioDownloadMb']['isDefault'] is True


class TestSizeCapPutAtomicity:
    def test_invalid_field_rejects_whole_payload(self, client):
        resp = client.put(
            '/api/v1/settings/ad-detection',
            data=json.dumps({'maxArtworkBytes': 200000, 'maxAudioDownloadMb': 0}),
            content_type='application/json',
        )
        assert resp.status_code == 400
        data = json.loads(client.get('/api/v1/settings').data)
        assert data['maxArtworkBytes']['value'] == 25 * 1024 * 1024, \
            "A 400 must not leave earlier caps in the payload persisted"

    def test_defaults_blob_is_clamped(self, client):
        os.environ['MINUSPOD_MAX_ARTWORK_BYTES'] = '1000'
        try:
            data = json.loads(client.get('/api/v1/settings').data)
            assert data['defaults']['maxArtworkBytes'] == 64 * 1024
        finally:
            del os.environ['MINUSPOD_MAX_ARTWORK_BYTES']


class TestAdLengthCeilingPair:
    """The needs-confirmation threshold must never exceed the hard ceiling;
    otherwise confirming a sponsor lowers the ad's allowed length."""

    def _put(self, client, payload):
        return client.put('/api/v1/settings/ad-detection',
                          data=json.dumps(payload),
                          content_type='application/json')

    def _current(self, client):
        db = database.Database()
        return (db.get_setting_float('max_ad_duration_seconds', 300.0),
                db.get_setting_float('max_ad_duration_confirmed_seconds', 900.0))

    def test_inverted_pair_is_rejected_and_nothing_is_written(self, client):
        before = self._current(client)
        resp = self._put(client, {'maxAdDurationSeconds': 1200,
                                  'maxAdDurationConfirmedSeconds': 600})
        assert resp.status_code == 400
        assert 'cannot exceed' in json.loads(resp.data)['error']
        assert self._current(client) == before

    def test_threshold_checked_against_the_stored_ceiling(self, client):
        assert self._put(
            client, {'maxAdDurationConfirmedSeconds': 600}).status_code == 200
        resp = self._put(client, {'maxAdDurationSeconds': 900})
        assert resp.status_code == 400
        assert self._current(client)[0] != 900

    def test_valid_pair_still_persists(self, client):
        assert self._put(client, {'maxAdDurationSeconds': 240,
                                  'maxAdDurationConfirmedSeconds': 800}
                         ).status_code == 200
        assert self._current(client) == (240.0, 800.0)


class TestMaxLlmWindowAdSetting:
    def _put(self, client, payload):
        return client.put('/api/v1/settings/ad-detection',
                          data=json.dumps(payload),
                          content_type='application/json')

    def test_value_persists_and_is_returned(self, client):
        assert self._put(client, {'maxLlmWindowAdSeconds': 600}).status_code == 200
        assert database.Database().get_setting_float('max_llm_window_ad_seconds', 420.0) == 600.0
        body = json.loads(client.get('/api/v1/settings').data)
        assert body['maxLlmWindowAdSeconds']['value'] == 600.0

    def test_out_of_range_is_rejected(self, client):
        assert self._put(client, {'maxLlmWindowAdSeconds': 30}).status_code == 400


class TestWhisperApiTimeoutSetting:
    """Issue #593: the per-request timeout for a remote Whisper backend."""

    def _put(self, client, payload):
        return client.put('/api/v1/settings/ad-detection',
                          data=json.dumps(payload),
                          content_type='application/json')

    def test_a_valid_timeout_persists(self, client):
        assert self._put(client, {'whisperApiTimeoutSeconds': 1800}).status_code == 200
        db = database.Database()
        assert db.get_setting('whisper_api_timeout_seconds') == '1800'

    def test_out_of_range_is_rejected(self, client):
        for bad in (29, 3601):
            resp = self._put(client, {'whisperApiTimeoutSeconds': bad})
            assert resp.status_code == 400
            assert 'between 30 and 3600' in json.loads(resp.data)['error']

    def test_a_non_number_is_rejected(self, client):
        resp = self._put(client, {'whisperApiTimeoutSeconds': 'soon'})
        assert resp.status_code == 400


class TestLocalModelIdleUnloadSetting:
    """Issue #1041: how long the local model stays on the GPU after its last decode."""

    def _put(self, client, payload):
        return client.put('/api/v1/settings/ad-detection',
                          data=json.dumps(payload),
                          content_type='application/json')

    def test_get_returns_default(self, client):
        body = json.loads(client.get('/api/v1/settings').data)
        assert body['localModelIdleUnloadSeconds']['value'] == 1800

    def test_bounds_are_accepted(self, client):
        for ok in (10, 3600):
            assert self._put(client, {'localModelIdleUnloadSeconds': ok}).status_code == 200
            assert database.Database().get_setting('local_model_idle_unload_seconds') == str(ok)

    def test_out_of_range_is_rejected(self, client):
        for bad in (9, 3601):
            resp = self._put(client, {'localModelIdleUnloadSeconds': bad})
            assert resp.status_code == 400
            assert 'between 10 and 3600' in json.loads(resp.data)['error']

    def test_a_non_integer_is_rejected(self, client):
        for bad in ('soon', None, 'x1'):
            resp = self._put(client, {'localModelIdleUnloadSeconds': bad})
            assert resp.status_code == 400
            assert 'must be an integer' in json.loads(resp.data)['error']

    def test_reset_restores_default(self, client):
        self._put(client, {'localModelIdleUnloadSeconds': 600})
        assert database.Database().reset_setting('local_model_idle_unload_seconds') is True
        body = json.loads(client.get('/api/v1/settings').data)
        assert body['localModelIdleUnloadSeconds']['value'] == 1800


class TestLowAdYieldAction:
    """Global low-ad-yield action: exposed on GET, validated on PUT."""

    def _put(self, client, payload):
        return client.put('/api/v1/settings/ad-detection',
                          data=json.dumps(payload),
                          content_type='application/json')

    def test_get_exposes_the_default(self, client):
        body = json.loads(client.get('/api/v1/settings').data)
        assert body['lowAdYieldAction']['value'] == 'nothing'
        assert body['defaults']['lowAdYieldAction'] == 'nothing'

    @pytest.mark.parametrize('action', ['nothing', 'redetect', 'reprocess', 'full'])
    def test_put_accepts_each_action(self, client, action):
        assert self._put(client, {'lowAdYieldAction': action}).status_code == 200
        assert database.Database().get_setting('low_ad_yield_action') == action

    def test_put_rejects_an_unknown_action(self, client):
        self._put(client, {'lowAdYieldAction': 'redetect'})
        resp = self._put(client, {'lowAdYieldAction': 'panic'})
        assert resp.status_code == 400
        assert 'lowAdYieldAction' in json.loads(resp.data)['error']
        assert database.Database().get_setting('low_ad_yield_action') == 'redetect'


class TestEpisodeLogSettings:
    """Global run-log retention and capture level (#660)."""

    def _put(self, client, payload):
        return client.put('/api/v1/settings/ad-detection',
                          data=json.dumps(payload),
                          content_type='application/json')

    def test_get_exposes_the_defaults(self, client):
        body = json.loads(client.get('/api/v1/settings').data)
        assert body['episodeLogRetentionDays']['value'] == 30
        assert body['episodeLogLevel']['value'] == 'debug'
        assert body['defaults']['episodeLogRetentionDays'] == 30
        assert body['defaults']['episodeLogLevel'] == 'debug'

    def test_put_accepts_a_retention_value(self, client):
        assert self._put(client, {'episodeLogRetentionDays': 0}).status_code == 200
        assert database.Database().get_setting('episode_log_retention_days') == '0'

    def test_put_rejects_out_of_range_retention(self, client):
        self._put(client, {'episodeLogRetentionDays': 14})
        for bad in (-1, 366, 'lots'):
            resp = self._put(client, {'episodeLogRetentionDays': bad})
            assert resp.status_code == 400
            assert 'episodeLogRetentionDays' in json.loads(resp.data)['error']
        assert database.Database().get_setting('episode_log_retention_days') == '14'

    @pytest.mark.parametrize('level', ['debug', 'info'])
    def test_put_accepts_each_level(self, client, level):
        assert self._put(client, {'episodeLogLevel': level}).status_code == 200
        assert database.Database().get_setting('episode_log_level') == level

    def test_put_rejects_an_unknown_level(self, client):
        self._put(client, {'episodeLogLevel': 'info'})
        resp = self._put(client, {'episodeLogLevel': 'trace'})
        assert resp.status_code == 400
        assert 'episodeLogLevel' in json.loads(resp.data)['error']
        assert database.Database().get_setting('episode_log_level') == 'info'


class TestQueueBoostSettings:
    """Queue boost sizes round-trip through GET/PUT with range validation."""

    def test_get_exposes_the_defaults(self, client):
        resp = client.get('/api/v1/settings')
        data = resp.get_json()
        assert data['queueManualBoost']['value'] == 20
        assert data['queueFreshBoost']['value'] == 5
        assert data['queueBulkBoost']['value'] == 0

    def test_put_round_trips(self, client):
        resp = client.put(
            '/api/v1/settings/ad-detection',
            data=json.dumps({'queueManualBoost': 30, 'queueBulkBoost': 10}),
            content_type='application/json',
        )
        assert resp.status_code == 200, resp.data
        data = client.get('/api/v1/settings').get_json()
        assert data['queueManualBoost']['value'] == 30
        assert data['queueBulkBoost']['value'] == 10

    def test_put_rejects_out_of_range(self, client):
        resp = client.put(
            '/api/v1/settings/ad-detection',
            data=json.dumps({'queueFreshBoost': 101}),
            content_type='application/json',
        )
        assert resp.status_code == 400

    def test_put_rejects_non_integer(self, client):
        resp = client.put(
            '/api/v1/settings/ad-detection',
            data=json.dumps({'queueManualBoost': 'lots'}),
            content_type='application/json',
        )
        assert resp.status_code == 400


class TestChaptersInNotes:
    def test_round_trips_and_rebuilds_served_feeds(self, client):
        assert client.get('/api/v1/settings').get_json()['chaptersInNotes']['value'] is False
        with patch('main_app.feeds.rebuild_all_served_feeds') as rebuild:
            resp = client.put('/api/v1/settings/ad-detection',
                              data=json.dumps({'chaptersInNotes': True}),
                              content_type='application/json')
        assert resp.status_code == 200, resp.data
        rebuild.assert_called_once()
        assert database.Database().get_setting('chapters_in_notes') == 'true'
        assert client.get('/api/v1/settings').get_json()['chaptersInNotes']['value'] is True
        database.Database().set_setting('chapters_in_notes', 'false', is_default=True)


class TestReviewLinksInNotes:
    def test_round_trips_and_rebuilds_served_feeds(self, client):
        assert client.get('/api/v1/settings').get_json()['reviewLinksInNotes']['value'] is False
        with patch('main_app.feeds.rebuild_all_served_feeds') as rebuild:
            resp = client.put('/api/v1/settings/ad-detection',
                              data=json.dumps({'reviewLinksInNotes': True}),
                              content_type='application/json')
        assert resp.status_code == 200, resp.data
        rebuild.assert_called_once()
        assert database.Database().get_setting('review_links_in_notes') == 'true'
        assert client.get('/api/v1/settings').get_json()['reviewLinksInNotes']['value'] is True
        database.Database().set_setting('review_links_in_notes', 'false', is_default=True)


class TestProcessingSummaryInNotes:
    def test_round_trips_and_rebuilds_served_feeds(self, client):
        assert client.get('/api/v1/settings').get_json()['processingSummaryInNotes']['value'] is False
        with patch('main_app.feeds.rebuild_all_served_feeds') as rebuild:
            resp = client.put('/api/v1/settings/ad-detection',
                              data=json.dumps({'processingSummaryInNotes': True}),
                              content_type='application/json')
        assert resp.status_code == 200, resp.data
        rebuild.assert_called_once()
        assert database.Database().get_setting('processing_summary_in_notes') == 'true'
        assert client.get('/api/v1/settings').get_json()['processingSummaryInNotes']['value'] is True
        database.Database().set_setting('processing_summary_in_notes', 'false', is_default=True)


    def test_two_toggles_in_one_put_rebuild_once(self, client):
        with patch('main_app.feeds.rebuild_all_served_feeds') as rebuild:
            resp = client.put('/api/v1/settings/ad-detection',
                              data=json.dumps({'processingSummaryInNotes': True, 'chaptersInNotes': True}),
                              content_type='application/json')
        assert resp.status_code == 200, resp.data
        rebuild.assert_called_once()
        for setting in ('processing_summary_in_notes', 'chapters_in_notes'):
            database.Database().set_setting(setting, 'false', is_default=True)


class TestUsePublisherAssets:
    def test_round_trips_without_rebuilding_served_feeds(self, client):
        assert client.get('/api/v1/settings').get_json()['usePublisherAssets']['value'] is False
        with patch('main_app.feeds.rebuild_all_served_feeds') as rebuild:
            resp = client.put('/api/v1/settings/ad-detection',
                              data=json.dumps({'usePublisherAssets': True}),
                              content_type='application/json')
        assert resp.status_code == 200, resp.data
        rebuild.assert_not_called()
        assert database.Database().get_setting('use_publisher_assets') == 'true'
        assert client.get('/api/v1/settings').get_json()['usePublisherAssets']['value'] is True
        database.Database().set_setting('use_publisher_assets', 'false', is_default=True)


class TestFeedFlagsRejectNonBooleans:
    @pytest.mark.parametrize('key', ['onlyExposeProcessedDefault', 'chaptersInNotes', 'reviewLinksInNotes',
                                     'processingSummaryInNotes', 'feedItunesBlock', 'usePublisherAssets',
                                     'allowPublicProcessing'])
    def test_string_value_is_rejected(self, client, key):
        resp = client.put('/api/v1/settings/ad-detection',
                          data=json.dumps({key: 'false'}),
                          content_type='application/json')
        assert resp.status_code == 400
        assert f'{key} must be a boolean' in resp.get_data(as_text=True)


class TestProviderChangeLiftsRateLimitHold:
    """A rate-limit hold (#696) belongs to the account and endpoint that
    returned the 429, so pointing the app at a different provider, endpoint,
    or key must lift it instead of leaving the queue paused."""

    @pytest.fixture
    def held(self):
        db = database.Database()
        until = (datetime.now(timezone.utc) + timedelta(hours=2)).strftime('%Y-%m-%dT%H:%M:%SZ')
        db.set_setting('rate_limit_hold_until', until, is_default=False)
        db.set_setting('rate_limit_hold_since', '2026-01-01T00:00:00Z', is_default=False)
        yield db
        db.clear_setting('rate_limit_hold_until')
        db.clear_setting('rate_limit_hold_since')

    def _put_settings(self, client, payload):
        fake_client = MagicMock()
        fake_client.list_models.return_value = []
        fake_client.probe_json_format_support.return_value = None
        with patch('api.settings.provider_phases.get_llm_client', return_value=fake_client):
            return client.put(
                '/api/v1/settings/ad-detection',
                data=json.dumps(payload),
                content_type='application/json',
            )

    @patch('rate_limit_hold.fire_queue_resumed_event')
    def test_provider_change_lifts_hold(self, mock_fire, client, held):
        resp = self._put_settings(client, {'llmProvider': 'openai-compatible'})
        assert resp.status_code == 200, resp.data
        assert held.get_setting('rate_limit_hold_until') is None
        assert held.get_setting('rate_limit_hold_since') is None
        mock_fire.assert_called_once_with(held_since='2026-01-01T00:00:00Z')

    @patch('rate_limit_hold.fire_queue_resumed_event')
    def test_base_url_change_lifts_hold(self, mock_fire, client, held):
        resp = self._put_settings(client, {'openaiBaseUrl': 'https://example.com/v1'})
        assert resp.status_code == 200, resp.data
        assert held.get_setting('rate_limit_hold_until') is None
        mock_fire.assert_called_once()

    @patch('rate_limit_hold.fire_queue_resumed_event')
    def test_pricing_mode_change_leaves_hold(self, mock_fire, client, held):
        until = held.get_setting('rate_limit_hold_until')
        resp = self._put_settings(client, {'pricingSourceMode': 'free'})
        assert resp.status_code == 200, resp.data
        assert held.get_setting('rate_limit_hold_until') == until
        mock_fire.assert_not_called()

    @patch('rate_limit_hold.fire_queue_resumed_event')
    def test_provider_change_without_a_hold_fires_nothing(self, mock_fire, client):
        db = database.Database()
        assert db.get_setting('rate_limit_hold_until') is None
        resp = self._put_settings(client, {'llmProvider': 'openai-compatible'})
        assert resp.status_code == 200, resp.data
        mock_fire.assert_not_called()

    @patch('rate_limit_hold.fire_queue_resumed_event')
    def test_provider_key_write_lifts_hold(self, mock_fire, client, held):
        resp = client.put(
            '/api/v1/settings/providers/anthropic',
            data=json.dumps({'apiKey': 'sk-ant-new-account'}),
            content_type='application/json',
        )
        assert resp.status_code == 200, resp.data
        assert held.get_setting('rate_limit_hold_until') is None
        mock_fire.assert_called_once_with(held_since='2026-01-01T00:00:00Z')

    @patch('rate_limit_hold.fire_queue_resumed_event')
    def test_provider_key_delete_lifts_hold(self, mock_fire, client, held):
        resp = client.delete('/api/v1/settings/providers/anthropic')
        assert resp.status_code == 200, resp.data
        assert held.get_setting('rate_limit_hold_until') is None
        mock_fire.assert_called_once()

    @patch('rate_limit_hold.fire_queue_resumed_event')
    def test_whisper_key_write_leaves_hold(self, mock_fire, client, held):
        """Whisper is a separate service; its key says nothing about the LLM
        account that hit the limit."""
        until = held.get_setting('rate_limit_hold_until')
        resp = client.put(
            '/api/v1/settings/providers/whisper',
            data=json.dumps({'apiKey': 'whisper-key'}),
            content_type='application/json',
        )
        assert resp.status_code == 200, resp.data
        assert held.get_setting('rate_limit_hold_until') == until
        mock_fire.assert_not_called()

    @patch('rate_limit_hold.fire_queue_resumed_event')
    def test_model_only_write_leaves_hold(self, mock_fire, client, held):
        until = held.get_setting('rate_limit_hold_until')
        resp = client.put(
            '/api/v1/settings/providers/whisper',
            data=json.dumps({'model': 'whisper-1'}),
            content_type='application/json',
        )
        assert resp.status_code == 200, resp.data
        assert held.get_setting('rate_limit_hold_until') == until
        mock_fire.assert_not_called()


class TestSettingsSaveAtomicity:
    """PUT /settings/ad-detection applies the whole payload or none of it."""

    @pytest.fixture(autouse=True)
    def _restore_touched_settings(self):
        """The Database singleton is shared process-wide, so put it back."""
        keys = ('review_max_boundary_shift', 'provider_requests_per_min',
                'max_feed_episodes', 'openrouter_api_key')
        db = database.Database()
        before = {key: db.get_setting(key) for key in keys}
        yield
        for key, value in before.items():
            if value is None:
                db.clear_setting(key)
            else:
                db.set_setting(key, value, is_default=False)

    def _put(self, client, payload):
        return client.put('/api/v1/settings/ad-detection',
                          data=json.dumps(payload),
                          content_type='application/json')

    def test_a_late_invalid_field_rolls_back_an_earlier_valid_one(self, client):
        db = database.Database()
        db.set_setting('review_max_boundary_shift', '60', is_default=False)

        resp = self._put(client, {'reviewMaxBoundaryShift': 42,
                                  'providerRequestsPerMin': -1})

        assert resp.status_code == 400
        assert db.get_setting('review_max_boundary_shift') == '60'

    def test_a_late_invalid_field_rolls_back_a_saved_key(self, client):
        db = database.Database()
        db.clear_setting('openrouter_api_key')

        resp = self._put(client, {'openrouterApiKey': 'sk-or-v1-rejected-save',
                                  'providerRequestsPerMin': -1})

        assert resp.status_code == 400
        assert db.get_secret('openrouter_api_key') is None

    def test_a_storage_failure_mid_apply_persists_nothing(self, client):
        db = database.Database()
        db.set_setting('review_max_boundary_shift', '60', is_default=False)
        db.set_setting('provider_requests_per_min', '5', is_default=False)
        original = database.Database.set_setting

        def failing_set_setting(self, key, value, is_default=False):
            if key == 'provider_requests_per_min':
                raise sqlite3.OperationalError('disk I/O error')
            return original(self, key, value, is_default)

        with patch.object(database.Database, 'set_setting', failing_set_setting):
            resp = self._put(client, {'reviewMaxBoundaryShift': 42,
                                      'providerRequestsPerMin': 7})

        assert resp.status_code == 500
        assert db.get_setting('review_max_boundary_shift') == '60'
        assert db.get_setting('provider_requests_per_min') == '5'

    def test_an_accepted_payload_commits_every_phase(self, client):
        db = database.Database()

        resp = self._put(client, {'reviewMaxBoundaryShift': 42,
                                  'providerRequestsPerMin': 7,
                                  'maxFeedEpisodes': 25})

        assert resp.status_code == 200
        assert db.get_setting('review_max_boundary_shift') == '42'
        assert db.get_setting('provider_requests_per_min') == '7'
        assert db.get_setting('max_feed_episodes') == '25'


class TestRetentionSaveAtomicity:
    """PUT /settings/retention applies both fields or neither."""

    @pytest.fixture(autouse=True)
    def _restore_retention_settings(self):
        """The Database singleton is shared process-wide, so put it back."""
        keys = ('retention_days', 'original_retention_days')
        db = database.Database()
        before = {key: db.get_setting(key) for key in keys}
        yield
        for key, value in before.items():
            if value is None:
                db.clear_setting(key)
            else:
                db.set_setting(key, value, is_default=False)

    def _put(self, client, payload):
        return client.put('/api/v1/settings/retention',
                          data=json.dumps(payload),
                          content_type='application/json')

    def test_a_late_invalid_field_rolls_back_an_earlier_valid_one(self, client):
        db = database.Database()
        db.set_setting('retention_days', '30', is_default=False)

        resp = self._put(client, {'retentionDays': 45, 'originalRetentionDays': 0})

        assert resp.status_code == 400
        assert db.get_setting('retention_days') == '30'

    def test_a_storage_failure_mid_apply_persists_nothing(self, client):
        db = database.Database()
        db.set_setting('retention_days', '30', is_default=False)
        db.set_setting('original_retention_days', '7', is_default=False)
        original = database.Database.set_setting

        def failing_set_setting(self, key, value, is_default=False):
            if key == 'original_retention_days':
                raise sqlite3.OperationalError('disk I/O error')
            return original(self, key, value, is_default)

        with patch.object(database.Database, 'set_setting', failing_set_setting):
            resp = self._put(client, {'retentionDays': 45,
                                      'originalRetentionDays': 10})

        assert resp.status_code == 500
        assert db.get_setting('retention_days') == '30'
        assert db.get_setting('original_retention_days') == '7'


class TestDetectionAndReviewerSettings:
    """volumeThresholdDb, transitionThresholdDb, adDetectionMaxFailedWindowRatio, reviewerCalibrationOnChange."""
    KEYS = ('volume_threshold_db', 'transition_threshold_db',
            'ad_detection_max_failed_window_ratio', 'reviewer_calibration_on_change')

    @pytest.fixture(autouse=True)
    def _restore(self, preserve_setting):
        for key in self.KEYS:
            preserve_setting(key)

    def _put(self, client, payload):
        return client.put('/api/v1/settings/ad-detection', data=json.dumps(payload),
                          content_type='application/json')

    def test_get_reports_all_four_with_defaults(self, client):
        body = client.get('/api/v1/settings').get_json()
        for key in ('volumeThresholdDb', 'transitionThresholdDb',
                    'adDetectionMaxFailedWindowRatio', 'reviewerCalibrationOnChange'):
            assert set(('value', 'isDefault')) <= set(body[key])
            assert key in body['defaults']
        assert body['defaults']['adDetectionMaxFailedWindowRatio'] == 0.25
        assert body['defaults']['reviewerCalibrationOnChange'] is True

    @pytest.mark.parametrize('field,value', [
        ('volumeThresholdDb', 0.5), ('volumeThresholdDb', 24), ('volumeThresholdDb', 6.5),
        ('transitionThresholdDb', 0.5), ('transitionThresholdDb', 24), ('transitionThresholdDb', 9),
        ('adDetectionMaxFailedWindowRatio', 0), ('adDetectionMaxFailedWindowRatio', 1),
        ('adDetectionMaxFailedWindowRatio', 0.4),
        ('reviewerCalibrationOnChange', True), ('reviewerCalibrationOnChange', False),
    ])
    def test_accepts_in_range_and_round_trips(self, client, field, value):
        assert self._put(client, {field: value}).status_code == 200
        got = client.get('/api/v1/settings').get_json()[field]
        assert got['value'] == value
        assert got['isDefault'] is False

    @pytest.mark.parametrize('field,value', [
        ('volumeThresholdDb', 0.4), ('volumeThresholdDb', 24.5), ('volumeThresholdDb', 'loud'),
        ('volumeThresholdDb', True), ('volumeThresholdDb', None),
        ('transitionThresholdDb', 0), ('transitionThresholdDb', 25), ('transitionThresholdDb', '9'),
        ('adDetectionMaxFailedWindowRatio', -0.1), ('adDetectionMaxFailedWindowRatio', 1.5),
        ('adDetectionMaxFailedWindowRatio', 'half'),
        ('reviewerCalibrationOnChange', 'yes'), ('reviewerCalibrationOnChange', 1),
        ('reviewerCalibrationOnChange', None),
    ])
    def test_rejects_out_of_range_and_wrong_type(self, client, field, value):
        resp = self._put(client, {field: value})
        assert resp.status_code == 400
        assert field in resp.get_json()['error']


class TestStreamingSettingsValidation:
    """Non-nullable stream bools, strict int constraints, and ETag invalidation."""
    KEYS = ('stream_jit_enabled', 'stream_followup_enabled', 'episode_stream_player_enabled',
            'stream_bitrate', 'stream_first_chunk_seconds', 'stream_chunk_seconds',
            'stream_slots', 'stream_holds_per_worker')

    @pytest.fixture(autouse=True)
    def _restore(self, preserve_setting):
        for key in self.KEYS:
            preserve_setting(key)

    def _put(self, client, payload):
        return client.put('/api/v1/settings/ad-detection', data=json.dumps(payload),
                          content_type='application/json')

    @pytest.mark.parametrize('field', [
        'streamJitEnabled', 'streamFollowupEnabled', 'episodeStreamPlayerEnabled',
    ])
    def test_rejects_null_for_non_nullable_stream_booleans(self, client, field):
        resp = self._put(client, {field: None})
        assert resp.status_code == 400
        assert field in resp.get_json()['error']

    @pytest.mark.parametrize('field', [
        'streamFirstChunkSeconds', 'streamChunkSeconds', 'streamSlots', 'streamHoldsPerWorker',
    ])
    @pytest.mark.parametrize('bad_value', [True, False, 1.5, 'abc'])
    def test_rejects_bool_and_float_for_stream_int_settings(self, client, field, bad_value):
        resp = self._put(client, {field: bad_value})
        assert resp.status_code == 400
        assert field in resp.get_json()['error']

    @pytest.mark.parametrize('payload', [
        {'streamJitEnabled': True},
        {'streamBitrate': '96k'},
        {'streamSlots': 2},
    ])
    def test_changing_stream_rss_settings_clears_podcast_etags(self, client, payload):
        from api import get_database
        db = get_database()
        db.set_setting('stream_jit_enabled', 'false')
        db.set_setting('stream_bitrate', 'auto')
        db.set_setting('stream_slots', '1')
        with patch.object(db, 'clear_all_podcast_etags') as clear_etags:
            resp = self._put(client, payload)
        assert resp.status_code == 200
        clear_etags.assert_called_once()
