import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace

import pytest

from tests.app_bootstrap import bootstrap

bootstrap('config_transfer_test_')

import config_transfer  # noqa: E402
import listening_sync  # noqa: E402
import secrets_crypto  # noqa: E402
import ui_preferences  # noqa: E402
from main_app import feeds as main_feeds  # noqa: E402
from utils.feed_guid import compute_feed_guid  # noqa: E402
from config_transfer import ConfigTransferError  # noqa: E402
from tests.client_helpers import issue_device, profile_by_username  # noqa: E402
from tests.conftest import _new_isolated_database  # noqa: E402
from fx_rates import FxRate, FxRateError  # noqa: E402
from rate_limit_hold import active_held_pairs, record_hold_until  # noqa: E402
from utils.secret_writes import set_or_clear_secret  # noqa: E402


def _document(settings=None, feeds=None):
    return {
        'format': config_transfer.FORMAT,
        'formatVersion': config_transfer.FORMAT_VERSION,
        'appVersion': '2.98.2',
        'exportedAt': '2026-10-08T00:00:00+00:00',
        'containsSecrets': True,
        'settings': settings or {},
        'feeds': feeds or [],
    }


def _feed(slug='example-feed', source='https://example.com/feed.xml', **settings):
    return {
        'slug': slug,
        'feedType': 'subscribed',
        'settings': {'source_url': source, **settings},
    }


def test_export_includes_only_config_fields_and_round_trips_recents(temp_db):
    db = temp_db
    db.create_podcast('example-feed', 'https://example.com/feed.xml', 'Example')
    db.create_podcast('recents', 'recents://', 'Recent episodes', feed_type='recents')
    db.update_podcast('recents', description='Latest episodes')
    conn = db.get_connection()
    conn.execute("UPDATE podcasts SET last_refresh_error = 'runtime-only' WHERE slug = 'example-feed'")
    conn.commit()

    exported = config_transfer.export_config(db, '2.98.2')
    recents = next(feed for feed in exported['feeds'] if feed['slug'] == 'recents')
    assert recents['feedType'] == 'recents'
    assert recents['settings'] == {
        'title': 'Recent episodes',
        'description': 'Latest episodes',
        'source_url': 'recents://',
    }
    subscribed = next(feed for feed in exported['feeds'] if feed['slug'] == 'example-feed')
    assert 'last_refresh_error' not in subscribed['settings']
    assert 'user_tags' not in subscribed['settings']


def test_export_carries_youtube_settings_but_not_ytdlp_status(temp_db):
    temp_db.set_setting('youtube_ytdlp_version', '2026.10.26', is_default=False)
    exported = config_transfer.export_config(temp_db, '2.98.2')
    assert 'youtube_process_delay_minutes' in exported['settings']
    assert 'youtube_ytdlp_version' not in exported['settings']


def test_export_omits_the_proxy_url(temp_db):
    temp_db.set_setting('youtube_proxy_url', 'socks5h://u:secret@host:1080', is_default=False)
    exported = config_transfer.export_config(temp_db, '2.98.2')
    assert 'youtube_proxy_url' not in exported['settings']
    assert 'secret' not in json.dumps(exported)


def test_export_budget_includes_worst_apply_envelope_and_utf8_bytes(temp_db, monkeypatch):
    db = temp_db
    db.create_podcast('example-feed', 'https://example.com/feed.xml', 'Example')
    document = config_transfer.export_config(db, '2.98.2')
    selected = [feed['slug'] for feed in document['feeds']]
    envelope = {
        'document': document,
        'scope': 'everything',
        'selectedFeeds': selected,
        'previewToken': '0' * 64,
    }
    encoded_size = len(config_transfer._canonical_json(envelope).encode('utf-8'))
    compact_file_size = len(json.dumps(
        document, ensure_ascii=False, separators=(',', ':')).encode('utf-8'))
    assert compact_file_size < encoded_size

    monkeypatch.setattr(config_transfer, 'MAX_CONFIG_REQUEST_BYTES', encoded_size)
    config_transfer.export_config(db, '2.98.2')
    monkeypatch.setattr(config_transfer, 'MAX_CONFIG_REQUEST_BYTES', encoded_size - 1)
    with pytest.raises(ConfigTransferError, match='10 MiB request limit'):
        config_transfer.export_config(db, '2.98.2')


def test_large_valid_configuration_round_trips_within_request_limit(temp_db, monkeypatch):
    pricing = {f'model-{index}': {'inputCostPerMtok': 1, 'outputCostPerMtok': 2}
               for index in range(4500)}
    temp_db.set_setting('model_pricing_overrides', json.dumps(pricing))
    temp_db.create_podcast('example-local', 'local://example-local', 'Example', feed_type='local')
    description = 'Description. ' * 8000
    temp_db.update_podcast('example-local', description=description)
    document = config_transfer.export_config(temp_db, '2.98.2')
    preview = config_transfer.build_preview(temp_db, document, 'everything')
    monkeypatch.setattr(config_transfer, '_after_feed_commit', lambda *_args: [])

    config_transfer.apply_config(temp_db, document, 'everything', None, preview['previewToken'])

    assert temp_db.get_model_pricing_overrides() == pricing
    assert temp_db.get_podcast_by_slug('example-local')['description'] == description


@pytest.mark.parametrize('value', [8000.5, '8000.5', 'malformed', 'nan'])
def test_portable_integer_rejects_fractional_or_malformed_stored_values(value):
    with pytest.raises(ConfigTransferError, match='invalid stored integer'):
        config_transfer._portable_integer('audio_cue_freq_max_hz', value)


def test_local_empty_description_round_trips(temp_db, monkeypatch):
    temp_db.create_podcast('example-local', 'local://example-local', 'Example', feed_type='local')
    temp_db.update_podcast('example-local', description='')
    document = config_transfer.export_config(temp_db, '2.98.2')
    preview = config_transfer.build_preview(temp_db, document, 'feeds')
    monkeypatch.setattr(config_transfer, '_after_feed_commit', lambda *_args: [])

    config_transfer.apply_config(temp_db, document, 'feeds', None, preview['previewToken'])

    assert temp_db.get_podcast_by_slug('example-local')['description'] == ''


def test_partial_cue_only_import_uses_existing_mode_at_apply(temp_db, monkeypatch):
    temp_db.create_podcast('example-local', 'local://example-local', 'Example', feed_type='local')
    temp_db.update_podcast('example-local', detection_mode='cue_only')
    document = _document(feeds=[{
        'slug': 'example-local', 'feedType': 'local',
        'settings': {'source_url': 'local://example-local', 'title': 'Example', 'skip_transcription': True},
    }])
    preview = config_transfer.build_preview(temp_db, document, 'feeds')
    monkeypatch.setattr(config_transfer, '_after_feed_commit', lambda *_args: [])

    config_transfer.apply_config(temp_db, document, 'feeds', None, preview['previewToken'])

    assert temp_db.get_podcast_by_slug('example-local')['skip_transcription'] == 1


def _cue_only_warnings(db, monkeypatch):
    monkeypatch.setattr(config_transfer, '_validated_feed_updates', lambda *a, **k: None)
    document = _document(feeds=[{
        'slug': 'example-local', 'feedType': 'local',
        'settings': {'source_url': 'local://example-local', 'title': 'Example',
                     'detection_mode': 'cue_only'},
    }])
    return config_transfer.build_preview(db, document, 'feeds')['warnings']


def test_cue_only_warning_honors_cut_enabled_intro_template(temp_db, monkeypatch):
    temp_db.create_podcast('example-local', 'local://example-local', 'Example', feed_type='local')
    pid = temp_db.get_podcast_by_slug('example-local')['id']
    tid = temp_db.create_cue_template(
        podcast_id=pid, cue_type='show_intro', source_episode_id='ep1',
        source_offset_s=1.0, duration_s=1.0, sample_rate=22050, n_coeffs=13,
        mfcc_blob=b'\x00' * 52)
    assert any('cue-only' in w for w in _cue_only_warnings(temp_db, monkeypatch))
    temp_db.update_cue_template(tid, cut_matches=True)
    assert not any('cue-only' in w for w in _cue_only_warnings(temp_db, monkeypatch))
    temp_db.update_cue_template(tid, cut_matches=None)
    temp_db.set_setting('audio_cue_cut_matches', 'true')
    assert not any('cue-only' in w for w in _cue_only_warnings(temp_db, monkeypatch))


def test_feed_ceiling_uses_selected_prospective_globals(temp_db, monkeypatch):
    temp_db.set_setting('max_ad_duration_confirmed_seconds', '300')
    document = _document({'max_ad_duration_confirmed_seconds': 600}, [{
        'slug': 'example-local', 'feedType': 'local',
        'settings': {'source_url': 'local://example-local', 'title': 'Example',
                     'max_ad_duration_reject_override': 500},
    }])
    with pytest.raises(ConfigTransferError, match='exceeds the global limit'):
        config_transfer.build_preview(temp_db, document, 'feeds')
    preview = config_transfer.build_preview(temp_db, document, 'everything')
    monkeypatch.setattr(config_transfer, '_after_feed_commit', lambda *_args: [])

    config_transfer.apply_config(temp_db, document, 'everything', None, preview['previewToken'])

    assert temp_db.get_setting('max_ad_duration_confirmed_seconds') == '600.0'
    assert temp_db.get_podcast_by_slug('example-local')['max_ad_duration_reject_override'] == 500


def test_null_cannot_bypass_global_cross_field_validation(temp_db):
    temp_db.set_setting('window_size_seconds', '3600')
    temp_db.set_setting('window_overlap_seconds', '1500')
    with pytest.raises(ConfigTransferError, match='window_size_seconds cannot be null'):
        config_transfer.build_preview(temp_db, _document({'window_size_seconds': None}), 'global')
    assert temp_db.get_setting('window_size_seconds') == '3600'


def test_unknown_null_setting_is_skipped(temp_db):
    preview = config_transfer.build_preview(temp_db, _document({'future_setting': None}), 'global')
    assert preview['skippedUnknownSettings'] == ['future_setting']
    assert preview['changedSettings'] == []


def test_empty_email_event_selection_round_trips(temp_db, monkeypatch):
    temp_db.set_setting('email_events', '[]')
    document = config_transfer.export_config(temp_db, '2.98.2')
    preview = config_transfer.build_preview(temp_db, document, 'global')
    monkeypatch.setattr(config_transfer, '_after_feed_commit', lambda *_args: [])

    config_transfer.apply_config(temp_db, document, 'global', None, preview['previewToken'])

    assert temp_db.get_setting('email_events') == '[]'


@pytest.mark.parametrize('key,value', [
    ('email_smtp_username', 7), ('email_smtp_username', 'name\r\nheader'),
    ('email_smtp_from', 7), ('email_smtp_from', 'not-an-address'),
    ('email_smtp_from', 'sender@example.com\r\nheader'), ('email_events', [{}]),
])
def test_malformed_email_fields_fail_preview(temp_db, key, value):
    with pytest.raises(ConfigTransferError, match=key):
        config_transfer.build_preview(temp_db, _document({key: value}), 'global')


def test_export_fails_closed_on_unreadable_secret(temp_db, monkeypatch):
    temp_db.set_setting('openai_api_key', 'enc:v1:broken')

    def fail_decrypt(_db, _value):
        raise ValueError('invalid envelope')

    monkeypatch.setattr(config_transfer, 'decrypt', fail_decrypt)
    with pytest.raises(ValueError):
        config_transfer.export_config(temp_db, '2.98.2')


def test_currency_restore_refreshes_destination_rate_before_transaction(temp_db, monkeypatch):
    temp_db.set_setting('provider_budget_display_currency', 'USD')
    temp_db.set_setting('provider_budget_fx_rate', '1')
    document = _document({'provider_budget_display_currency': 'EUR'})
    preview = config_transfer.build_preview(temp_db, document, 'global')

    def get_rate(currency):
        assert currency == 'EUR'
        assert not temp_db.get_connection().in_transaction
        return FxRate('EUR', Decimal('0.87'), 'Frankfurter', '2026-10-08')

    monkeypatch.setattr(config_transfer, 'get_usd_rate', get_rate)
    config_transfer.apply_config(temp_db, document, 'global', None, preview['previewToken'])

    assert temp_db.get_setting('provider_budget_display_currency') == 'EUR'
    assert temp_db.get_setting('provider_budget_fx_rate') == '0.87'
    assert temp_db.get_setting('provider_budget_fx_source_date') == '2026-10-08'
    assert temp_db.get_setting('provider_budget_fx_fetched_at')


def test_currency_lookup_failure_preserves_all_settings(temp_db, monkeypatch):
    temp_db.set_setting('provider_budget_display_currency', 'USD')
    temp_db.set_setting('provider_budget_fx_rate', '1')
    original_retention = temp_db.get_setting('retention_days')
    document = _document({'provider_budget_display_currency': 'EUR', 'retention_days': 60})
    preview = config_transfer.build_preview(temp_db, document, 'global')

    def fail_rate(_currency):
        raise FxRateError('Could not load currency data')

    monkeypatch.setattr(config_transfer, 'get_usd_rate', fail_rate)
    with pytest.raises(ConfigTransferError, match='Could not load currency data') as raised:
        config_transfer.apply_config(temp_db, document, 'global', None, preview['previewToken'])

    assert raised.value.status == 503
    assert temp_db.get_setting('provider_budget_display_currency') == 'USD'
    assert temp_db.get_setting('provider_budget_fx_rate') == '1'
    assert temp_db.get_setting('retention_days') == original_retention


def test_pricing_restore_normalizes_ids_and_replaces_destination_entries(temp_db):
    temp_db.set_setting('model_pricing_overrides', json.dumps({
        'old-model': {'inputCostPerMtok': 1, 'outputCostPerMtok': 2}}))
    document = _document({'model_pricing_overrides': {
        ' new-model ': {'inputCostPerMtok': 3, 'outputCostPerMtok': 4},
        'removed-model': None,
    }})
    preview = config_transfer.build_preview(temp_db, document, 'global')
    config_transfer.apply_config(temp_db, document, 'global', None, preview['previewToken'])

    assert json.loads(temp_db.get_setting('model_pricing_overrides')) == {
        'new-model': {'inputCostPerMtok': 3.0, 'outputCostPerMtok': 4.0}}


def test_budget_reserve_validates_prospective_settings(temp_db):
    temp_db.set_setting('provider_budget_enabled', 'true')
    temp_db.set_setting('provider_budget_unknown_cost', 'reserve')
    temp_db.set_setting('provider_budget_unknown_reserve_microusd', '10')
    with pytest.raises(ConfigTransferError, match='must be positive for reserve'):
        config_transfer.build_preview(temp_db, _document({
            'provider_budget_unknown_reserve_microusd': '0'}), 'global')


@pytest.mark.parametrize('value', [None, ''])
def test_cleanup_model_restore_preserves_inherit_and_missing(temp_db, value):
    temp_db.set_setting('pattern_cleanup_model', 'old-model')
    document = _document({'pattern_cleanup_model': value})
    preview = config_transfer.build_preview(temp_db, document, 'global')
    config_transfer.apply_config(temp_db, document, 'global', None, preview['previewToken'])

    assert temp_db.get_setting('pattern_cleanup_model') == value
    assert config_transfer.export_config(temp_db, '2.98.2')['settings']['pattern_cleanup_model'] == value


def test_preview_reports_missing_cleanup_model_changing_to_inheritance(temp_db):
    temp_db.set_setting('pattern_cleanup_model', '')
    document = _document({'pattern_cleanup_model': None})
    preview = config_transfer.build_preview(temp_db, document, 'global')
    assert preview['changedSettings'] == [
        {'key': 'pattern_cleanup_model', 'kind': 'setting', 'secret': False, 'clearsCredential': False, 'blockedByEnvCredential': False}]
    temp_db.clear_setting('pattern_cleanup_model')
    preview = config_transfer.build_preview(temp_db, document, 'global')
    assert preview['changedSettings'] == []


def test_nullable_models_remain_inherited_during_provider_restore(temp_db, monkeypatch):
    temp_db.set_setting('llm_provider', 'anthropic')
    temp_db.set_setting('verification_model', 'old-model')
    temp_db.set_setting('chapters_model', 'old-model')
    monkeypatch.setattr('api.settings.provider_phases._refresh_after_provider_change', lambda: None)
    monkeypatch.setattr('api.settings.provider_phases._reprobe_primary', lambda: None)
    document = _document({'llm_provider': 'ollama', 'claude_model': 'new-model',
                          'verification_model': None, 'chapters_model': None})
    preview = config_transfer.build_preview(temp_db, document, 'global')
    config_transfer.apply_config(temp_db, document, 'global', None, preview['previewToken'])

    assert temp_db.get_setting('verification_model') is None
    assert temp_db.get_setting('chapters_model') is None


@pytest.mark.parametrize('secret_key,provider', [
    ('anthropic_api_key', 'anthropic'), ('openai_api_key', 'openai-compatible'),
    ('ollama_api_key', 'ollama'),
])
@pytest.mark.parametrize('new_value', ['replacement-key', None])
def test_restored_primary_credential_clears_only_its_hold(
        temp_db, monkeypatch, master_passphrase, secret_key, provider, new_value):
    set_or_clear_secret(temp_db, secret_key, 'previous-key')
    retry_at = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
    record_hold_until(temp_db, provider, retry_at)
    record_hold_until(temp_db, provider, retry_at, credential_slot='secondary')
    document = _document({secret_key: new_value})
    preview = config_transfer.build_preview(temp_db, document, 'global')

    config_transfer.apply_config(temp_db, document, 'global', None, preview['previewToken'])

    assert (provider, 'primary') not in active_held_pairs(temp_db)
    assert (provider, 'secondary') in active_held_pairs(temp_db)


def test_preview_masks_secret_values_and_skips_unknown_settings(temp_db):
    document = _document({'retention_days': 45, 'future_setting': 'ignored'})
    preview = config_transfer.build_preview(temp_db, document, 'global')

    assert preview['changedSettings'] == [{'kind': 'setting', 'key': 'retention_days', 'secret': False, 'clearsCredential': False, 'blockedByEnvCredential': False}]
    assert preview['skippedUnknownSettings'] == ['future_setting']
    assert preview['preservesTargetOnlyFeeds'] is True


def test_scoped_feed_import_preserves_target_only_and_does_not_change_globals(temp_db, monkeypatch):
    db = temp_db
    original_retention = db.get_setting('retention_days')
    db.create_podcast('selected-feed', 'https://example.com/selected.xml', 'Before')
    db.create_podcast('target-only', 'https://example.com/target.xml', 'Keep')
    document = _document({'retention_days': 45}, [
        _feed('selected-feed', 'https://example.com/selected.xml', description='Imported'),
    ])
    preview = config_transfer.build_preview(db, document, 'feeds', ['selected-feed'])
    monkeypatch.setattr(config_transfer, '_after_feed_commit', lambda *_args: [])

    result = config_transfer.apply_config(
        db, document, 'feeds', ['selected-feed'], preview['previewToken'])

    assert result['updatedFeeds'] == ['selected-feed']
    assert db.get_setting('retention_days') == original_retention
    assert db.get_podcast_by_slug('selected-feed')['description'] == 'Imported'
    assert db.get_podcast_by_slug('target-only')['title'] == 'Keep'


def test_everything_import_creates_local_and_updates_existing_recents(temp_db, monkeypatch):
    db = temp_db
    db.create_podcast('recents', 'recents://', 'Old recents', feed_type='recents')
    local = {
        'slug': 'local-archive',
        'feedType': 'local',
        'settings': {'source_url': 'local://local-archive', 'title': 'Archive',
                     'description': 'Stored locally', 'author': 'Author'},
    }
    recent = {
        'slug': 'recents',
        'feedType': 'recents',
        'settings': {'source_url': 'recents://', 'title': 'Imported recents',
                     'description': 'Recent items'},
    }
    document = _document({'retention_days': 50}, [local, recent])
    preview = config_transfer.build_preview(db, document, 'everything')
    monkeypatch.setattr(config_transfer, '_after_feed_commit', lambda *_args: [])

    config_transfer.apply_config(db, document, 'everything', None, preview['previewToken'])

    assert db.get_podcast_by_slug('local-archive')['author'] == 'Author'
    assert db.get_podcast_by_slug('local-archive')['source_url'] == 'local://local-archive'
    assert db.get_podcast_by_slug('recents')['title'] == 'Imported recents'
    assert db.get_setting('retention_days') == '50'


def test_late_feed_failure_rolls_back_settings_and_staged_feed(temp_db, monkeypatch):
    db = temp_db
    original_retention = db.get_setting('retention_days')
    document = _document({'retention_days': 45}, [_feed()])
    preview = config_transfer.build_preview(db, document, 'everything')
    original_create = db.create_podcast

    def create_then_fail(*args, **kwargs):
        original_create(*args, **kwargs)
        raise RuntimeError('injected failure')

    monkeypatch.setattr(db, 'create_podcast', create_then_fail)
    with pytest.raises(RuntimeError, match='injected failure'):
        config_transfer.apply_config(db, document, 'everything', None, preview['previewToken'])

    assert db.get_setting('retention_days') == original_retention
    assert db.get_podcast_by_slug('example-feed') is None


def test_stale_destination_rejects_apply(temp_db):
    db = temp_db
    document = _document({'retention_days': 45})
    preview = config_transfer.build_preview(db, document, 'global')
    db.set_setting('retention_days', '46')

    with pytest.raises(ConfigTransferError, match='Destination changed'):
        config_transfer.apply_config(
            db, document, 'global', None, preview['previewToken'])


def test_preview_token_is_single_use(temp_db):
    db = temp_db
    document = _document({'retention_days': 45})
    preview = config_transfer.build_preview(db, document, 'global')

    config_transfer.apply_config(db, document, 'global', None, preview['previewToken'])
    with pytest.raises(ConfigTransferError, match='Destination changed'):
        config_transfer.apply_config(db, document, 'global', None, preview['previewToken'])


def test_forbidden_runtime_key_is_rejected_without_write(temp_db):
    document = _document({'provider_config_revision': '9'})

    with pytest.raises(ConfigTransferError, match='non-transferable'):
        config_transfer.build_preview(temp_db, document, 'global')
    assert temp_db.get_setting('provider_config_revision') is None


def test_preview_does_not_resolve_or_fetch_feed_urls(temp_db, monkeypatch):
    document = _document(feeds=[_feed()])

    def fail(*_args, **_kwargs):
        raise AssertionError('preview must not perform network activity')

    monkeypatch.setattr('utils.safe_http._validate_for_tier', fail)
    monkeypatch.setattr('rss_parser.RSSParser.fetch_feed', fail)
    preview = config_transfer.build_preview(temp_db, document, 'everything')

    assert preview['selectedFeedSlugs'] == ['example-feed']


def test_apply_uses_feed_ssrf_policy_and_private_host_opt_in(temp_db, monkeypatch):
    from utils.safe_http import URLTrust

    observed = []
    monkeypatch.setattr('utils.safe_http._validate_for_tier',
                        lambda _url, trust, *_rest: observed.append(trust))
    document = _document(feeds=[_feed()])
    preview = config_transfer.build_preview(temp_db, document, 'everything')

    config_transfer._validate_import_feed_urls(config_transfer._resolve_scope(
        config_transfer._validate_document(document), 'everything', None)[1])
    assert observed[-1] is URLTrust.FEED_CONTENT

    monkeypatch.setenv('MINUSPOD_ALLOW_PRIVATE_FEED_HOSTS', 'true')
    config_transfer._validate_import_feed_urls(config_transfer._resolve_scope(
        config_transfer._validate_document(document), 'everything', None)[1])
    assert observed[-1] is URLTrust.OPERATOR_CONFIGURED
    assert preview['selectedFeedSlugs'] == ['example-feed']


def test_apply_rejects_feed_url_ssrf_before_writes(temp_db, monkeypatch):
    from utils.safe_http import URLTrust
    from utils.url import SSRFError

    def reject(_url, trust, *_rest):
        assert trust is URLTrust.FEED_CONTENT
        raise SSRFError('Blocked private IP')

    monkeypatch.delenv('MINUSPOD_ALLOW_PRIVATE_FEED_HOSTS', raising=False)
    monkeypatch.setattr('utils.safe_http._validate_for_tier', reject)
    document = _document({'retention_days': 45}, [_feed()])
    original_retention = temp_db.get_setting('retention_days')
    preview = config_transfer.build_preview(temp_db, document, 'everything')

    with pytest.raises(ConfigTransferError, match='security validation'):
        config_transfer.apply_config(
            temp_db, document, 'everything', None, preview['previewToken'])

    assert temp_db.get_setting('retention_days') == original_retention
    assert temp_db.get_podcast_by_slug('example-feed') is None


def test_runtime_config_download_route_sets_attachment_and_cache_headers(temp_db, monkeypatch):
    from flask import Flask
    from api import api, init_limiter
    from api.auth_state import refresh_auth

    document = _document({'retention_days': 45})
    monkeypatch.setattr('api.config_transfer.get_database', lambda: temp_db)
    monkeypatch.setattr('api.get_database', lambda: temp_db)
    monkeypatch.setattr('api.config_transfer.export_config', lambda *_args: document)
    app = Flask(__name__)
    app.secret_key = 'test-session-key'
    app.before_request(lambda: refresh_auth(temp_db) and None)
    app.register_blueprint(api)
    init_limiter(app)

    client = app.test_client()
    response = client.get('/api/v1/system/config-backup')

    assert response.status_code == 200
    assert response.mimetype == 'application/json'
    assert response.headers['Cache-Control'] == 'no-store, private'
    assert 'attachment' in response.headers['Content-Disposition']
    assert json.loads(response.get_data()) == document

    from api.auth_state import (
        SESSION_GENERATION_KEY, SESSION_LAST_USED_KEY, _now, current_generation)
    temp_db.set_setting('app_password', 'configured-password')
    with client.session_transaction() as session:
        session['authenticated'] = True
        session[SESSION_GENERATION_KEY] = current_generation(temp_db)
        session[SESSION_LAST_USED_KEY] = _now()
    rejected = client.post('/api/v1/system/config-import/preview', json={})
    assert rejected.status_code == 403


def test_local_p20_json_object_survives_export_import_round_trip(temp_db, monkeypatch):
    db = temp_db
    db.create_podcast('local-archive', 'local://local-archive', 'Archive', feed_type='local')
    p20 = {
        'medium': 'podcast',
        'locked': 'yes',
        'guid': 'a1b2c3d4-e5f6-4789-8abc-def012345678',
    }
    db.update_podcast('local-archive', p20_channel_json=json.dumps(p20))
    db.update_podcast(
        'local-archive', title_skip_patterns='["special-*", "season-*"]',
        segment_category_actions='{"sponsor":"remove"}')
    exported = config_transfer.export_config(db, '2.98.2')
    local = next(feed for feed in exported['feeds'] if feed['slug'] == 'local-archive')
    local['settings']['p20_channel_json'] = p20
    db.update_podcast('local-archive', p20_channel_json='{}')
    monkeypatch.setattr('api.feeds._p20_tag_attrs', lambda: {})
    preview = config_transfer.build_preview(db, exported, 'everything')
    monkeypatch.setattr(config_transfer, '_after_feed_commit', lambda *_args: [])

    config_transfer.apply_config(
        db, exported, 'everything', None, preview['previewToken'])

    assert json.loads(db.get_podcast_by_slug('local-archive')['p20_channel_json']) == p20
    restored = db.get_podcast_by_slug('local-archive')
    assert json.loads(restored['title_skip_patterns']) == ['special-*', 'season-*']
    assert json.loads(restored['segment_category_actions']) == {'sponsor': 'remove'}


def test_description_skip_patterns_survives_export_import_round_trip(temp_db, monkeypatch):
    db = temp_db
    db.create_podcast('description-skip-feed', 'https://example.com/feed.xml', 'Show')
    db.update_podcast('description-skip-feed',
                      description_skip_patterns='["*This is a preview*"]')
    exported = config_transfer.export_config(db, '2.98.2')
    preview = config_transfer.build_preview(db, exported, 'everything')
    monkeypatch.setattr(config_transfer, '_after_feed_commit', lambda *_args: [])

    config_transfer.apply_config(
        db, exported, 'everything', None, preview['previewToken'])

    restored = db.get_podcast_by_slug('description-skip-feed')
    assert json.loads(restored['description_skip_patterns']) == ['*This is a preview*']


def test_title_include_patterns_survives_export_import_round_trip(temp_db, monkeypatch):
    db = temp_db
    db.create_podcast('include-feed', 'https://example.com/feed.xml', 'Show')
    db.update_podcast('include-feed', title_include_patterns='["Show A*", "Bonus *"]')
    exported = config_transfer.export_config(db, '2.98.2')
    feed = next(f for f in exported['feeds'] if f['slug'] == 'include-feed')
    assert feed['settings']['title_include_patterns'] == ['Show A*', 'Bonus *']
    db.update_podcast('include-feed', title_include_patterns=None)
    preview = config_transfer.build_preview(db, exported, 'everything')
    monkeypatch.setattr(config_transfer, '_after_feed_commit', lambda *_args: [])

    config_transfer.apply_config(
        db, exported, 'everything', None, preview['previewToken'])

    restored = db.get_podcast_by_slug('include-feed')
    assert json.loads(restored['title_include_patterns']) == ['Show A*', 'Bonus *']


@pytest.mark.parametrize('secret_key', [
    'openrouter_api_key', 'secondary_provider_api_key', 'whisper_api_key',
    'failover_llm_api_key', 'failover_whisper_api_key', 'podcast_index_api_key',
])
def test_explicit_null_clears_managed_secret_but_missing_preserves_it(
        temp_db, monkeypatch, master_passphrase, secret_key):
    from utils.secret_writes import set_or_clear_secret

    db = temp_db
    set_or_clear_secret(db, secret_key, 'configured-key')
    configured = db.get_setting(secret_key)

    missing = _document()
    missing_preview = config_transfer.build_preview(db, missing, 'global')
    config_transfer.apply_config(
        db, missing, 'global', None, missing_preview['previewToken'])
    assert db.get_setting(secret_key) == configured

    explicit_null = _document({secret_key: None})
    null_preview = config_transfer.build_preview(db, explicit_null, 'global')
    config_transfer.apply_config(
        db, explicit_null, 'global', None, null_preview['previewToken'])
    assert db.get_setting(secret_key) is None


def test_exported_typed_configuration_round_trips_through_preview_and_apply(
        temp_db, monkeypatch):
    db = temp_db
    db.set_setting('segment_category_actions', '{"sponsor":"mark"}')
    db.set_setting('community_sync_categories', '["sponsor"]')
    db.set_setting('jit_blocked_user_agents', '["ExampleBot"]')
    db.set_setting('podping_nodes', '["https://rpc.example.com/"]')
    db.set_setting('chapter_boundary_max_tokens', '2400')
    db.set_setting('audio_cue_freq_max_hz', '8000.0')
    db.set_setting('review_provider', 'secondary')
    db.set_setting('reviewer_reasoning_budget', '8192')
    db.set_setting('reviewer_reasoning_level', 'high')
    db.set_setting('reviewer_audio_enabled', 'true')
    db.set_setting('reviewer_audio_padding_seconds', '45')
    db.set_setting('min_trim_threshold', '20.0')
    db.set_setting('system_prompt_override', '{"keep":"this prompt as text"}')
    exported = config_transfer.export_config(db, '2.98.2')
    assert exported['settings']['min_trim_threshold'] == 20.0
    assert exported['settings']['system_prompt_override'] == '{"keep":"this prompt as text"}'
    assert exported['settings']['audio_cue_freq_max_hz'] == 8000
    assert exported['settings']['reviewer_audio_enabled'] is True
    assert exported['settings']['reviewer_audio_padding_seconds'] == 45
    assert 'reviewer_audio_probe' not in exported['settings']
    preview = config_transfer.build_preview(db, exported, 'global')
    monkeypatch.setattr(config_transfer, '_after_feed_commit', lambda *_args: [])

    config_transfer.apply_config(
        db, exported, 'global', None, preview['previewToken'])

    after = config_transfer.export_config(db, '2.98.2')
    assert after['settings'] == exported['settings']


@pytest.mark.parametrize('key,value', [
    ('reviewer_audio_padding_seconds', 4), ('reviewer_audio_padding_seconds', 61),
    ('reviewer_audio_padding_seconds', 'wide'), ('reviewer_audio_enabled', 'yes'),
])
def test_import_rejects_invalid_reviewer_audio_settings(key, value):
    with pytest.raises(ConfigTransferError, match=key):
        config_transfer._validate_setting_value(key, value)


@pytest.mark.parametrize('key,value', [
    ('reviewer_audio_padding_seconds', 5), ('reviewer_audio_padding_seconds', 60),
    ('reviewer_audio_enabled', True), ('reviewer_audio_enabled', False),
])
def test_import_accepts_valid_reviewer_audio_settings(key, value):
    config_transfer._validate_setting_value(key, value)


def test_unavailable_crypto_rejects_secret_import_before_any_write(temp_db, monkeypatch):
    import secrets_crypto

    db = temp_db
    monkeypatch.delenv('MINUSPOD_MASTER_PASSPHRASE', raising=False)
    monkeypatch.setattr(secrets_crypto, '_dek_cache', None)
    original_retention = db.get_setting('retention_days')
    local = {
        'slug': 'local-archive',
        'feedType': 'local',
        'settings': {'source_url': 'local://local-archive', 'title': 'Archive'},
    }
    document = _document(
        {'retention_days': 45, 'openrouter_api_key': 'sk-or-configured'}, [local])
    preview = config_transfer.build_preview(db, document, 'everything')

    with pytest.raises(ConfigTransferError, match='encryption is unavailable'):
        config_transfer.apply_config(
            db, document, 'everything', None, preview['previewToken'])

    assert db.get_setting('retention_days') == original_retention
    assert db.get_podcast_by_slug('local-archive') is None


def test_preview_validates_nullable_feed_overrides_and_effective_processing_mode(temp_db):
    valid = _document(feeds=[_feed(
        cue_create_from_pairs_override=True,
        cue_cut_matches_override=False,
        differential_fetch_enabled=False,
        keep_original_audio_override=True,
    )])
    config_transfer.build_preview(temp_db, valid, 'everything')

    invalid_cut = _document(feeds=[_feed(cue_cut_matches_override='unexpected')])
    with pytest.raises(ConfigTransferError, match='cue_cut_matches_override'):
        config_transfer.build_preview(temp_db, invalid_cut, 'everything')

    invalid_bool = _document(feeds=[_feed(keep_original_audio_override='unexpected')])
    with pytest.raises(ConfigTransferError, match='keep_original_audio_override'):
        config_transfer.build_preview(temp_db, invalid_bool, 'everything')

    invalid_mode = _document(feeds=[_feed(skip_transcription=True)])
    with pytest.raises(ConfigTransferError, match='requires cue_only'):
        config_transfer.build_preview(temp_db, invalid_mode, 'everything')

    invalid_range = _document(feeds=[_feed(ad_detection_exclude_start_override=0.5)])
    with pytest.raises(ConfigTransferError, match='0 or between 1 and 600'):
        config_transfer.build_preview(temp_db, invalid_range, 'everything')


@pytest.mark.parametrize('url', ['javascript:alert(1)', 'data:text/html,x', 'ftp://example.com/', 'example.com'])
def test_preview_rejects_a_non_http_website_url(temp_db, url):
    with pytest.raises(ConfigTransferError, match='website_url'):
        config_transfer.build_preview(temp_db, _document(feeds=[_feed(website_url=url)]), 'everything')


@pytest.mark.parametrize('url', ['https://example.com/show', 'http://example.com/', None])
def test_preview_accepts_http_or_null_website_url(temp_db, url):
    config_transfer.build_preview(temp_db, _document(feeds=[_feed(website_url=url)]), 'everything')


@pytest.mark.parametrize('settings,ok', [
    ({'description_trim_pattern': '*Donations*'}, True),
    ({'description_trim_pattern': '*Donations*', 'detection_mode': 'keep_content'}, True),
    ({}, False),
    ({'description_trim_pattern': '*Donations*', 'skip_ad_detection': True}, False),
    ({'description_trim_pattern': '*Donations*', 'passthrough_enabled': True}, False),
])
def test_preview_skip_transcription_needs_chapter_trim_outside_cue_only(temp_db, settings, ok):
    document = _document(feeds=[_feed(skip_transcription=True, **settings)])
    if ok:
        config_transfer.build_preview(temp_db, document, 'everything')
    else:
        with pytest.raises(ConfigTransferError, match='Chapter trim pattern'):
            config_transfer.build_preview(temp_db, document, 'everything')


def test_preview_rejects_nonfinite_feed_numbers(temp_db):
    document = _document(feeds=[_feed(cue_snap_confidence_override=float('nan'))])

    with pytest.raises(ConfigTransferError, match='must be finite'):
        config_transfer.build_preview(temp_db, document, 'everything')


def test_post_commit_reports_failed_refresh_outcome(temp_db, monkeypatch):
    temp_db.create_podcast('example-feed', 'https://example.com/feed.xml', 'Example')
    monkeypatch.setattr(main_feeds, 'invalidate_feed_cache', lambda: None)
    monkeypatch.setattr(
        main_feeds, 'refresh_rss_feed',
        lambda *_args, **_kwargs: main_feeds.RefreshOutcome(False, 'fetch_failed'))

    warnings = config_transfer._after_feed_commit(
        temp_db, ['example-feed'], [], {'example-feed'}, {})

    assert warnings == ['One or more served feeds could not be refreshed after commit.']


def test_phase_less_cleanup_and_timezone_settings_restore_with_schedule_anchor(
        temp_db, monkeypatch):
    db = temp_db
    values = {
        'pattern_cleanup_enabled': True,
        'pattern_cleanup_auto_apply_new': True,
        'pattern_cleanup_cron': ' 0 3 * * * ',
        'pattern_cleanup_batch_size': 50,
        'pattern_cleanup_unused_days': 120,
        'pattern_cleanup_provider': 'b',
        'pattern_cleanup_model': ' imported-model ',
        'notification_timezone': 'Europe/London',
    }
    assert not set(values) & config_transfer._setting_payload(values).keys()
    assert not set(values) & config_transfer._phase_applied_setting_keys(values)
    document = _document(values)

    old_anchor = '2000-01-01T00:00:00+00:00'
    db.set_setting('pattern_cleanup_enabled', 'false')
    db.set_setting('pattern_cleanup_schedule_anchor', old_anchor)
    db.set_setting('notification_timezone', 'UTC')
    preview = config_transfer.build_preview(db, document, 'global')
    monkeypatch.setattr(config_transfer, '_after_feed_commit', lambda *_args: [])

    config_transfer.apply_config(db, document, 'global', None, preview['previewToken'])

    assert db.get_setting('pattern_cleanup_enabled') == 'true'
    assert db.get_setting('pattern_cleanup_auto_apply_new') == 'true'
    assert db.get_setting('pattern_cleanup_cron') == '0 3 * * *'
    assert db.get_setting('pattern_cleanup_batch_size') == '50'
    assert db.get_setting('pattern_cleanup_unused_days') == '120'
    assert db.get_setting('pattern_cleanup_provider') == 'secondary'
    assert db.get_setting('pattern_cleanup_model') == 'imported-model'
    assert db.get_setting('notification_timezone') == 'Europe/London'
    anchor = db.get_setting('pattern_cleanup_schedule_anchor')
    assert anchor != old_anchor

    next_preview = config_transfer.build_preview(db, document, 'global')
    config_transfer.apply_config(db, document, 'global', None, next_preview['previewToken'])
    assert db.get_setting('pattern_cleanup_schedule_anchor') == anchor


def test_export_import_restores_effective_nonregistry_defaults(temp_db, monkeypatch):
    db = temp_db
    exported = config_transfer.export_config(db, '2.98.2')
    source = exported['settings']
    assert source['email_enabled'] is False
    assert source['email_events']
    assert source['email_smtp_port'] == 587
    assert source['email_smtp_security'] == 'starttls'
    assert source['webhooks'] == []
    assert source['retention_days'] == 30
    assert source['original_retention_days'] == 30
    assert source['community_sync_enabled'] is False
    assert source['db_backup_enabled'] is False
    assert source['db_backup_keep_count'] == 1
    assert source['update_check_enabled'] is True
    assert source['update_channel'] == 'stable'
    assert source['update_patterns_from_reviewer_adjustments'] is True
    assert source['min_trim_threshold'] == 20.0
    assert source['pattern_cleanup_provider'] == ''
    assert source['pattern_cleanup_model'] is None
    assert 'feed_auth_key' not in source

    conflicting = {
        'email_enabled': 'true',
        'email_events': '[]',
        'email_smtp_host': 'mail.example.com',
        'email_smtp_port': '2525',
        'email_smtp_security': 'ssl',
        'email_smtp_username': 'operator',
        'email_smtp_from': 'operator@example.com',
        'email_recipients': 'alerts@example.com',
        'webhooks': '[{"id":"hook","url":"https://example.com/hook","events":["Episode Failed"]}]',
        'retention_days': '90',
        'original_retention_days': '60',
        'community_sync_enabled': 'true',
        'community_sync_cron': '0 1 * * *',
        'db_backup_enabled': 'true',
        'db_backup_cron': '0 1 * * *',
        'db_backup_dest': '/var/backups/minuspod',
        'db_backup_keep_count': '4',
        'update_check_enabled': 'false',
        'update_channel': 'edge',
        'update_patterns_from_reviewer_adjustments': 'false',
        'min_trim_threshold': '60.0',
        'model_pricing_overrides': '{"custom/model":{"inputCostPerMtok":1,"outputCostPerMtok":2}}',
        'pattern_cleanup_provider': 'secondary',
        'pattern_cleanup_model': 'target-only-model',
    }
    for key, value in conflicting.items():
        db.set_setting(key, value)
    timezone_value = source['notification_timezone']
    db.set_setting('notification_timezone', 'UTC' if timezone_value != 'UTC' else 'America/New_York')
    preview = config_transfer.build_preview(db, exported, 'global')
    monkeypatch.setattr(config_transfer, '_after_feed_commit', lambda *_args: [])

    config_transfer.apply_config(db, exported, 'global', None, preview['previewToken'])

    assert db.get_setting('email_enabled') == 'false'
    assert db.get_setting('email_smtp_host') == ''
    assert json.loads(db.get_setting('email_events')) == source['email_events']
    assert db.get_setting('webhooks') == '[]'
    assert db.get_setting('retention_days') == '30'
    assert db.get_setting('original_retention_days') == '30'
    assert db.get_setting('community_sync_enabled') == 'false'
    assert 'community_sync_cron' not in source
    assert db.get_setting('community_sync_cron') == '0 1 * * *'
    assert db.get_setting('db_backup_enabled') == 'false'
    assert db.get_setting('db_backup_cron') == source['db_backup_cron']
    assert db.get_setting('db_backup_dest') == ''
    assert db.get_setting('db_backup_keep_count') == '1'
    assert db.get_setting('update_check_enabled') == 'true'
    assert db.get_setting('update_channel') == 'stable'
    assert db.get_setting('update_patterns_from_reviewer_adjustments') == 'true'
    assert float(db.get_setting('min_trim_threshold')) == 20.0
    assert db.get_model_pricing_overrides() == {}
    assert db.get_setting('pattern_cleanup_provider') is None
    assert db.get_setting('pattern_cleanup_model') is None
    assert db.get_setting('notification_timezone') == timezone_value


@pytest.mark.parametrize(('key', 'value', 'message'), [
    ('pattern_cleanup_enabled', None, 'cannot be null'),
    ('pattern_cleanup_auto_apply_new', None, 'cannot be null'),
    ('pattern_cleanup_auto_apply_new', 'yes', 'must be boolean'),
    ('pattern_cleanup_cron', 'bad cron', 'cron is invalid'),
    ('pattern_cleanup_batch_size', 0, 'batch_size is out of range'),
    ('pattern_cleanup_unused_days', 1, 'unused_days is out of range'),
    ('pattern_cleanup_provider', 'invalid', 'provider is invalid'),
    ('pattern_cleanup_model', 'x' * 201, '200 characters or fewer'),
    ('notification_timezone', None, 'cannot be null'),
])
def test_phase_less_settings_are_validated_before_preview(temp_db, key, value, message):
    document = _document({key: value})
    with pytest.raises(ConfigTransferError, match=message):
        config_transfer.build_preview(temp_db, document, 'global')


@pytest.mark.parametrize('feed_type', ['subscribed', 'local'])
def test_audio_output_import_preserves_missing_and_resets_null(temp_db, monkeypatch, feed_type):
    monkeypatch.setattr(config_transfer, '_after_feed_commit', lambda *_args: [])
    source = 'local://example-feed' if feed_type == 'local' else 'https://example.com/feed.xml'
    temp_db.create_podcast('example-feed', source, feed_type=feed_type)
    temp_db.set_setting('audio_replacement_sound_enabled', 'false')
    temp_db.set_setting('audio_mp3_stream_copy_enabled', 'true')
    temp_db.update_podcast('example-feed', audio_replacement_sound_override=False,
                           audio_mp3_stream_copy_override=True)
    original = config_transfer.export_config(temp_db, '2.99.0')
    assert original['settings']['audio_replacement_sound_enabled'] is False
    assert original['settings']['audio_mp3_stream_copy_enabled'] is True
    feed = next(f for f in original['feeds'] if f['slug'] == 'example-feed')
    assert feed['settings']['audio_replacement_sound_override'] is False
    assert feed['settings']['audio_mp3_stream_copy_override'] is True
    document = _document(feeds=[{
        'slug': 'example-feed', 'feedType': feed_type,
        'settings': {'source_url': source, 'title': 'Updated title'},
    }])
    preview = config_transfer.build_preview(temp_db, document, 'everything')
    config_transfer.apply_config(temp_db, document, 'everything', None, preview['previewToken'])
    assert temp_db.get_setting_bool('audio_replacement_sound_enabled') is False
    assert temp_db.get_setting_bool('audio_mp3_stream_copy_enabled') is True
    assert temp_db.resolve_audio_output('example-feed') == {
        'replacement_sound_enabled': False, 'mp3_stream_copy_enabled': True,
    }
    document['settings'] = {'audio_replacement_sound_enabled': None, 'audio_mp3_stream_copy_enabled': None}
    document['feeds'][0]['settings'].update(audio_replacement_sound_override=None,
                                          audio_mp3_stream_copy_override=None)
    preview = config_transfer.build_preview(temp_db, document, 'everything')
    config_transfer.apply_config(temp_db, document, 'everything', None, preview['previewToken'])
    assert temp_db.resolve_audio_output('example-feed') == {
        'replacement_sound_enabled': True, 'mp3_stream_copy_enabled': False,
    }


def test_duration_filters_export_import_and_range_validation(temp_db, monkeypatch):
    temp_db.create_podcast('example-feed', 'https://example.com/feed.xml', 'Example')
    temp_db.update_podcast('example-feed', min_duration_seconds=60, max_duration_seconds=180)
    document = config_transfer.export_config(temp_db, '2.98.2')
    settings = document['feeds'][0]['settings']
    assert settings['min_duration_seconds'] == 60
    assert settings['max_duration_seconds'] == 180
    temp_db.update_podcast('example-feed', min_duration_seconds=None, max_duration_seconds=None)
    preview = config_transfer.build_preview(temp_db, document, 'everything')
    monkeypatch.setattr(config_transfer, '_after_feed_commit', lambda *_args: [])
    config_transfer.apply_config(temp_db, document, 'everything', None, preview['previewToken'])
    assert temp_db.get_podcast_by_slug('example-feed')['min_duration_seconds'] == 60
    settings['min_duration_seconds'] = 200
    with pytest.raises(ConfigTransferError, match='must not exceed'):
        config_transfer.build_preview(temp_db, document, 'everything')


@pytest.mark.parametrize('override', ['Feed/2.0', None])
def test_feed_download_ua_round_trip(temp_db, override, monkeypatch):
    temp_db.create_podcast('example-feed', 'https://example.com/feed.xml', 'Example')
    temp_db.update_podcast('example-feed', download_user_agent_override=override)
    monkeypatch.setattr(config_transfer, '_after_feed_commit', lambda *_args: [])
    document = config_transfer.export_config(temp_db, '2.99.3')
    assert document['feeds'][0]['settings']['download_user_agent_override'] == override
    temp_db.update_podcast('example-feed', download_user_agent_override='Changed/1.0')
    preview = config_transfer.build_preview(temp_db, document, 'feeds')
    config_transfer.apply_config(temp_db, document, 'feeds', None, preview['previewToken'])
    assert temp_db.get_podcast_by_slug('example-feed')['download_user_agent_override'] == override


@pytest.mark.parametrize('override', ['Feed/2.0', None])
def test_feed_feed_ua_round_trip(temp_db, override, monkeypatch):
    temp_db.create_podcast('example-feed', 'https://example.com/feed.xml', 'Example')
    temp_db.update_podcast('example-feed', feed_user_agent_override=override)
    monkeypatch.setattr(config_transfer, '_after_feed_commit', lambda *_args: [])
    document = config_transfer.export_config(temp_db, '2.99.3')
    assert document['feeds'][0]['settings']['feed_user_agent_override'] == override
    temp_db.update_podcast('example-feed', feed_user_agent_override='Changed/1.0')
    preview = config_transfer.build_preview(temp_db, document, 'feeds')
    config_transfer.apply_config(temp_db, document, 'feeds', None, preview['previewToken'])
    assert temp_db.get_podcast_by_slug('example-feed')['feed_user_agent_override'] == override


def test_description_trim_restores_from_backup(temp_db, monkeypatch):
    db = temp_db
    db.create_podcast('trim-feed', 'https://example.com/feed.xml', 'Show')
    db.update_podcast('trim-feed', description_trim_pattern='*Throwback*',
                      description_trim_mode='to_next')
    exported = config_transfer.export_config(db, '2.98.2')
    db.update_podcast('trim-feed', description_trim_pattern=None, description_trim_mode='to_end')
    preview = config_transfer.build_preview(db, exported, 'everything')
    monkeypatch.setattr(config_transfer, '_after_feed_commit', lambda *_args: [])

    config_transfer.apply_config(
        db, exported, 'everything', None, preview['previewToken'])

    restored = db.get_podcast_by_slug('trim-feed')
    assert (restored['description_trim_pattern'], restored['description_trim_mode']) == (
        '*Throwback*', 'to_next')


def test_chapter_notes_restores_from_backup(temp_db, monkeypatch):
    db = temp_db
    db.create_podcast('notes-feed', 'https://example.com/feed.xml', 'Show')
    db.update_podcast('notes-feed', chapter_notes='Give donations their own chapter.')
    exported = config_transfer.export_config(db, '2.98.2')
    db.update_podcast('notes-feed', chapter_notes=None)
    preview = config_transfer.build_preview(db, exported, 'everything')
    monkeypatch.setattr(config_transfer, '_after_feed_commit', lambda *_args: [])

    config_transfer.apply_config(
        db, exported, 'everything', None, preview['previewToken'])

    assert db.get_podcast_by_slug('notes-feed')['chapter_notes'] == 'Give donations their own chapter.'


def test_description_override_restores_from_backup(temp_db, monkeypatch):
    db = temp_db
    db.create_podcast('desc-feed', 'https://example.com/feed.xml', 'Show')
    db.update_podcast('desc-feed', description_override='Hand written\nSecond line')
    exported = config_transfer.export_config(db, '2.98.2')
    db.update_podcast('desc-feed', description_override=None)
    preview = config_transfer.build_preview(db, exported, 'everything')
    monkeypatch.setattr(config_transfer, '_after_feed_commit', lambda *_args: [])

    config_transfer.apply_config(
        db, exported, 'everything', None, preview['previewToken'])

    assert db.get_podcast_by_slug('desc-feed')['description_override'] == 'Hand written\nSecond line'


GUID = compute_feed_guid('http://localhost:8000/yt-xfer')


def test_youtube_feed_round_trips(temp_db):
    db = temp_db
    db.create_podcast('yt-xfer', 'youtube://channel/UCabcdefghijklmnopqrstuv', 'YT', feed_type='youtube')
    db.update_podcast('yt-xfer', youtube_source_kind='channel', youtube_source_id='UCabcdefghijklmnopqrstuv',
                      yt_probe_attempts_override=2, yt_captions_override=1, yt_transcribe_override=0,
                      yt_ceiling_llm_fallback_override=0,
                      p20_channel_json=json.dumps({'medium': 'podcast', 'locked': 'yes', 'guid': GUID}))
    db.create_podcast('plain-xfer', 'https://example.com/plain.xml', 'Plain')
    exported = config_transfer.export_config(db, '2.98.2')
    feed = next(f for f in exported['feeds'] if f['slug'] == 'yt-xfer')
    assert feed['feedType'] == 'youtube'
    assert feed['settings']['youtube_source_id'] == 'UCabcdefghijklmnopqrstuv'
    assert feed['settings']['yt_probe_attempts_override'] == 2
    assert feed['settings']['yt_captions_override'] is True
    assert feed['settings']['yt_transcribe_override'] is False
    assert feed['settings']['yt_ceiling_llm_fallback_override'] is False
    guid = feed['settings']['p20_channel_json']['guid']
    assert guid == GUID
    plain = next(f for f in exported['feeds'] if f['slug'] == 'plain-xfer')
    assert not any(k.startswith(('youtube_', 'yt_')) for k in plain['settings'])
    assert 'p20_channel_json' not in plain['settings']
    db.delete_podcast('yt-xfer')
    document = {**exported, 'feeds': [feed]}
    preview = config_transfer.build_preview(db, document, 'feeds', ['yt-xfer'])
    config_transfer.apply_config(db, document, 'feeds', ['yt-xfer'], preview['previewToken'])
    row = db.get_podcast_by_slug('yt-xfer')
    assert row['feed_type'] == 'youtube' and row['yt_probe_attempts_override'] == 2
    assert json.loads(row['p20_channel_json'])['guid'] == guid


def test_youtube_feed_import_rejects_bad_identity_and_foreign_columns(temp_db):
    bad = {'slug': 'yt-bad', 'feedType': 'youtube',
           'settings': {'source_url': 'https://example.com/x', 'title': 'x',
                        'youtube_source_kind': 'channel', 'youtube_source_id': 'UCabc'}}
    with pytest.raises(ConfigTransferError):
        config_transfer.build_preview(temp_db, _document(feeds=[bad]), 'feeds', ['yt-bad'])
    foreign = _feed(slug='yt-foreign', yt_probe_attempts_override=2)
    with pytest.raises(ConfigTransferError, match='YouTube-only'):
        config_transfer.build_preview(temp_db, _document(feeds=[foreign]), 'feeds', ['yt-foreign'])


def _yt_feed(**settings):
    base = {'source_url': 'youtube://channel/UCabcdefghijklmnopqrstuv', 'title': 'YT',
            'youtube_source_kind': 'channel', 'youtube_source_id': 'UCabcdefghijklmnopqrstuv'}
    return {'slug': 'yt-new', 'feedType': 'youtube', 'settings': {**base, **settings}}


def test_youtube_import_without_channel_block_mints_one(temp_db):
    document = _document(feeds=[_yt_feed()])
    preview = config_transfer.build_preview(temp_db, document, 'feeds', ['yt-new'])
    config_transfer.apply_config(temp_db, document, 'feeds', ['yt-new'], preview['previewToken'])
    channel = json.loads(temp_db.get_podcast_by_slug('yt-new')['p20_channel_json'])
    assert channel['medium'] == 'podcast' and channel['locked'] == 'yes' and channel['guid']


@pytest.mark.parametrize('override', [
    {'youtube_source_kind': 'playlist'},
    {'youtube_source_kind': ['channel']},
    {'youtube_source_id': 'UCother'},
    {'source_url': 'youtube://channel/UCabcdefghijklmnopqrstuv\n'},
    {'youtube_source_id': 'UCabcdefghijklmnopqrstuv\n', 'source_url': 'youtube://channel/UCabcdefghijklmnopqrstuv\n'},
])
def test_youtube_import_rejects_mismatched_source(temp_db, override):
    with pytest.raises(ConfigTransferError, match='YouTube|youtube_source_kind'):
        config_transfer.build_preview(temp_db, _document(feeds=[_yt_feed(**override)]), 'feeds', ['yt-new'])


def test_youtube_import_accepts_a_video_source(temp_db):
    feed = _yt_feed(source_url='youtube://video/abc123def45', youtube_source_kind='video',
                    youtube_source_id='abc123def45')
    document = _document(feeds=[feed])
    preview = config_transfer.build_preview(temp_db, document, 'feeds', ['yt-new'])
    config_transfer.apply_config(temp_db, document, 'feeds', ['yt-new'], preview['previewToken'])
    assert temp_db.get_podcast_by_slug('yt-new')['youtube_source_kind'] == 'video'


LONG_OVERRIDE = 'N' * 120


def _legacy_long_override_feed(db):
    db.create_podcast('local-archive', 'local://local-archive', 'Archive', feed_type='local')
    conn = db.get_connection()
    conn.execute("UPDATE podcasts SET network_id_override = ? WHERE slug = 'local-archive'", (LONG_OVERRIDE,))
    conn.commit()


def _local_entry(exported):
    return next(feed for feed in exported['feeds'] if feed['slug'] == 'local-archive')


def test_a_stored_over_long_network_override_exports_and_imports(temp_db, monkeypatch):
    _legacy_long_override_feed(temp_db)
    exported = config_transfer.export_config(temp_db, '2.98.2')
    assert _local_entry(exported)['settings']['network_id_override'] == LONG_OVERRIDE
    monkeypatch.setattr(config_transfer, '_after_feed_commit', lambda *_args: [])
    preview = config_transfer.build_preview(temp_db, exported, 'everything')
    config_transfer.apply_config(temp_db, exported, 'everything', None, preview['previewToken'])
    assert temp_db.get_podcast_by_slug('local-archive')['network_id_override'] == LONG_OVERRIDE


def test_a_new_over_long_network_override_is_rejected_on_import(temp_db):
    temp_db.create_podcast('local-archive', 'local://local-archive', 'Archive', feed_type='local')
    exported = config_transfer.export_config(temp_db, '2.98.2')
    _local_entry(exported)['settings']['network_id_override'] = LONG_OVERRIDE
    with pytest.raises(ConfigTransferError):
        config_transfer.build_preview(temp_db, exported, 'everything')


def test_changing_a_stored_over_long_override_to_another_is_rejected_on_import(temp_db):
    _legacy_long_override_feed(temp_db)
    exported = config_transfer.export_config(temp_db, '2.98.2')
    _local_entry(exported)['settings']['network_id_override'] = 'M' * 120
    with pytest.raises(ConfigTransferError):
        config_transfer.build_preview(temp_db, exported, 'everything')


def test_dormant_and_unfetched_settings_round_trip(temp_db):
    values = {'dormant_feed_days': 14, 'unfetched_retention_days': 90,
              'fetched_retention_grace_days': 5}
    document = _document(values)
    preview = config_transfer.build_preview(temp_db, document, 'global')
    config_transfer.apply_config(temp_db, document, 'global', None, preview['previewToken'])
    exported = config_transfer.export_config(temp_db, '2.98.2')
    assert {k: exported['settings'][k] for k in values} == values


@pytest.mark.parametrize('key,value', [
    ('dormant_feed_days', 3651), ('dormant_feed_days', -1), ('dormant_feed_days', True),
    ('fetched_retention_grace_days', 366), ('unfetched_retention_days', '5'),
])
def test_dormant_and_unfetched_settings_reject_bad_values(temp_db, key, value):
    with pytest.raises(ConfigTransferError):
        config_transfer.build_preview(temp_db, _document({key: value}), 'global')


@pytest.mark.parametrize('level', ['auto', 'low', 'none'])
def test_reasoning_fallback_level_round_trips_and_rejects_bad_values(temp_db, level):
    document = _document({'reasoning_fallback_level': level})
    preview = config_transfer.build_preview(temp_db, document, 'global')
    config_transfer.apply_config(temp_db, document, 'global', None, preview['previewToken'])
    exported = config_transfer.export_config(temp_db, '2.98.2')
    assert exported['settings']['reasoning_fallback_level'] == level
    with pytest.raises(ConfigTransferError):
        config_transfer.build_preview(
            temp_db, _document({'reasoning_fallback_level': 'high'}), 'global')


def test_import_writes_gpodder_enabled_false_and_warns(temp_db, monkeypatch):
    temp_db.set_setting('gpodder_enabled', 'true', is_default=False)
    temp_db.set_setting('gpodder_username', 'alice', is_default=False)
    document = config_transfer.export_config(temp_db, '2.98.2')
    assert document['settings']['gpodder_enabled'] in (True, 'true')
    temp_db.set_setting('gpodder_enabled', 'false', is_default=False)
    temp_db.set_setting('gpodder_username', '', is_default=False)
    preview = config_transfer.build_preview(temp_db, document, 'global')
    monkeypatch.setattr(config_transfer, '_after_feed_commit', lambda *_args: [])

    result = config_transfer.apply_config(temp_db, document, 'global', None, preview['previewToken'])

    assert temp_db.get_setting('gpodder_enabled') == 'false'
    assert temp_db.get_setting('gpodder_username') == 'alice'
    assert any('gPodder sync was imported turned off' in w for w in result['warnings'])


@pytest.fixture
def master_passphrase(monkeypatch):
    monkeypatch.setenv('MINUSPOD_MASTER_PASSPHRASE', 'test-passphrase')
    monkeypatch.setattr(secrets_crypto, '_dek_cache', None)


@pytest.fixture
def gpodder_account(temp_db, monkeypatch, master_passphrase):
    monkeypatch.setattr(config_transfer, '_after_feed_commit', lambda *_args: [])
    temp_db.set_setting('gpodder_server_url', 'https://sync.example.com', is_default=False)
    temp_db.set_setting('gpodder_username', 'alice', is_default=False)
    temp_db.set_setting('gpodder_enabled', 'true', is_default=False)
    set_or_clear_secret(temp_db, 'gpodder_password', 'old-pw')
    return temp_db


def _import(db, settings):
    document = _document(settings)
    preview = config_transfer.build_preview(db, document, 'global')
    return config_transfer.apply_config(db, document, 'global', None, preview['previewToken'])


@pytest.mark.parametrize('field, new_value, stored', [
    ('gpodder_server_url', 'https://other.example.org/', 'https://other.example.org'),
    ('gpodder_username', 'bob', 'bob'),
])
def test_gpodder_import_other_account_without_password_clears_password(gpodder_account, field, new_value, stored):
    gpodder_account.set_setting('gpodder_next_attempt_at', '2999-01-01T00:00:00+00:00', is_default=False)
    result = _import(gpodder_account, {field: new_value})
    assert gpodder_account.get_setting(field) == stored
    assert gpodder_account.get_secret('gpodder_password') is None
    assert gpodder_account.get_setting('gpodder_enabled') == 'false'
    assert gpodder_account.get_setting('gpodder_next_attempt_at') is None
    assert int(gpodder_account.get_setting('gpodder_change_seq')) >= 1
    assert config_transfer.GPODDER_PASSWORD_REMOVED in result['warnings']


def test_gpodder_import_other_host_with_password_imports_both(gpodder_account):
    result = _import(gpodder_account, {
        'gpodder_server_url': 'https://other.example.org', 'gpodder_password': 'new-pw',
        'gpodder_enabled': 'true'})
    assert gpodder_account.get_setting('gpodder_server_url') == 'https://other.example.org'
    assert gpodder_account.get_secret('gpodder_password') == 'new-pw'
    assert gpodder_account.get_setting('gpodder_enabled') == 'false'
    assert config_transfer.GPODDER_PASSWORD_REMOVED not in result['warnings']


def test_gpodder_import_same_url_other_spelling_keeps_password(gpodder_account):
    result = _import(gpodder_account, {'gpodder_server_url': 'HTTPS://Sync.Example.com/'})
    assert gpodder_account.get_setting('gpodder_server_url') == 'https://sync.example.com'
    assert gpodder_account.get_secret('gpodder_password') == 'old-pw'
    assert config_transfer.GPODDER_PASSWORD_REMOVED not in result['warnings']


def test_gpodder_import_unrelated_setting_leaves_account_and_enabled_state(gpodder_account):
    _import(gpodder_account, {'gpodder_sync_local': 'true'})
    assert gpodder_account.get_secret('gpodder_password') == 'old-pw'
    assert gpodder_account.get_setting('gpodder_enabled') == 'true'


@pytest.mark.parametrize('settings', [
    {'gpodder_server_url': 'ftp://sync.example.com'},
    {'gpodder_server_url': 'http://public.example.com'},
    {'gpodder_server_url': 'https://u:p@sync.example.com'},
    {'gpodder_server_url': 5},
    {'gpodder_username': 'a:b'},
    {'gpodder_username': 'x' * 257},
    {'gpodder_device_id': 'bad id'},
    {'gpodder_target_devices': json.dumps([f'd{i}' for i in range(21)])},
    {'gpodder_settle_seconds': '601'},
    {'gpodder_full_check_hours': '-1'},
])
def test_gpodder_import_invalid_value_rejects_document(gpodder_account, settings):
    with pytest.raises(ConfigTransferError):
        config_transfer.build_preview(gpodder_account, _document(settings), 'global')
    assert gpodder_account.get_secret('gpodder_password') == 'old-pw'
    assert gpodder_account.get_setting('gpodder_enabled') == 'true'


def test_gpodder_import_target_devices_drop_duplicates_and_own_device(gpodder_account):
    _import(gpodder_account, {
        'gpodder_device_id': 'laptop', 'gpodder_target_devices': json.dumps(['phone', 'laptop', 'phone'])})
    assert json.loads(gpodder_account.get_setting('gpodder_target_devices')) == ['phone']


@pytest.mark.parametrize('key', [
    'gpodder_change_seq', 'gpodder_changed_at', 'gpodder_synced_seq', 'gpodder_identity',
    'gpodder_last_success_at', 'gpodder_last_error', 'gpodder_attempts',
    'gpodder_next_attempt_at', 'gpodder_device_registered', 'gpodder_last_check_at'])
def test_gpodder_import_refuses_run_state_keys(gpodder_account, key):
    document = _document({key: '5'})
    with pytest.raises(ConfigTransferError):
        config_transfer.build_preview(gpodder_account, document, 'global')
    with pytest.raises(ConfigTransferError):
        config_transfer.apply_config(gpodder_account, document, 'global', None, 'x')
    assert gpodder_account.get_setting(key) != '5'


def test_processing_summary_setting_and_feed_override_survive_round_trip(temp_db, monkeypatch, no_served_rebuild):
    db = temp_db
    db.set_setting('processing_summary_in_notes', 'true', is_default=False)
    db.create_podcast('summary-feed', 'https://example.com/feed.xml', 'Show')
    db.update_podcast('summary-feed', processing_summary_in_notes='on')
    exported = config_transfer.export_config(db, '2.98.2')
    feed = next(f for f in exported['feeds'] if f['slug'] == 'summary-feed')
    assert feed['settings']['processing_summary_in_notes'] == 'on'
    db.set_setting('processing_summary_in_notes', 'false', is_default=False)
    db.update_podcast('summary-feed', processing_summary_in_notes='off')
    preview = config_transfer.build_preview(db, exported, 'everything')
    monkeypatch.setattr(config_transfer, '_after_feed_commit', lambda *_args: [])

    config_transfer.apply_config(
        db, exported, 'everything', None, preview['previewToken'])

    # The changed global toggle rebuilds every served feed.
    no_served_rebuild.rebuild_all_served_feeds.assert_called_once_with()
    assert db.get_podcast_by_slug('summary-feed')['processing_summary_in_notes'] == 'on'
    assert db.get_setting_bool('processing_summary_in_notes', False) is True


def test_publisher_assets_setting_and_feed_override_survive_round_trip(temp_db, monkeypatch, no_served_rebuild):
    db = temp_db
    db.set_setting('use_publisher_assets', 'true', is_default=False)
    db.create_podcast('assets-feed', 'https://example.com/feed.xml', 'Show')
    db.update_podcast('assets-feed', use_publisher_assets='on')
    exported = config_transfer.export_config(db, '2.98.2')
    feed = next(f for f in exported['feeds'] if f['slug'] == 'assets-feed')
    assert feed['settings']['use_publisher_assets'] == 'on'
    db.set_setting('use_publisher_assets', 'false', is_default=False)
    db.update_podcast('assets-feed', use_publisher_assets='off')
    preview = config_transfer.build_preview(db, exported, 'everything')
    monkeypatch.setattr(config_transfer, '_after_feed_commit', lambda *_args: [])

    config_transfer.apply_config(
        db, exported, 'everything', None, preview['previewToken'])

    no_served_rebuild.rebuild_all_served_feeds.assert_not_called()
    assert db.get_podcast_by_slug('assets-feed')['use_publisher_assets'] == 'on'
    assert db.get_setting_bool('use_publisher_assets', False) is True


def test_preview_rejects_unknown_publisher_assets_override(temp_db):
    document = _document(feeds=[_feed(use_publisher_assets='maybe')])
    with pytest.raises(ConfigTransferError):
        config_transfer.build_preview(temp_db, document, 'everything')


def test_preview_rejects_unknown_processing_summary_override(temp_db):
    document = _document(feeds=[_feed(processing_summary_in_notes='maybe')])
    with pytest.raises(ConfigTransferError):
        config_transfer.build_preview(temp_db, document, 'everything')


@pytest.mark.parametrize('flag,expect_refresh', [(True, True), (False, False)])
def test_import_flipping_passthrough_refreshes_the_served_feed(temp_db, monkeypatch, flag, expect_refresh):
    db = temp_db
    db.create_podcast('selected-feed', 'https://example.com/selected.xml', 'Before')
    document = _document(None, [
        _feed('selected-feed', 'https://example.com/selected.xml', passthrough_enabled=flag)])
    preview = config_transfer.build_preview(db, document, 'feeds', ['selected-feed'])
    refreshed, recents = [], []
    monkeypatch.setattr(main_feeds, 'invalidate_feed_cache', lambda: None)
    monkeypatch.setattr(main_feeds, 'refresh_rss_feed',
                        lambda slug, *_a, **_k: refreshed.append(slug) or main_feeds.RefreshOutcome(True, 'ok'))
    monkeypatch.setattr(main_feeds.recents_feed, 'rebuild_recents_feed', lambda *_a: recents.append(1))

    config_transfer.apply_config(db, document, 'feeds', ['selected-feed'], preview['previewToken'])

    assert refreshed == (['selected-feed'] if expect_refresh else [])
    assert recents == ([1] if expect_refresh else [])


@pytest.fixture
def abs_account(temp_db, monkeypatch, master_passphrase):
    monkeypatch.setattr(config_transfer, '_after_feed_commit', lambda *_args: [])
    temp_db.set_setting('abs_server_url', 'https://abs.example.com', is_default=False)
    temp_db.set_setting('abs_library_id', 'lib_old', is_default=False)
    temp_db.set_setting('abs_enabled', 'true', is_default=False)
    set_or_clear_secret(temp_db, 'abs_api_key', 'old-token')
    return temp_db


def test_audiobookshelf_import_forces_sync_off_with_a_warning_and_keeps_ids(abs_account):
    result = _import(abs_account, {'abs_enabled': 'true', 'abs_library_id': 'lib_new', 'abs_folder_id': 'fol_new',
                                   'abs_api_key': 'new-token'})
    assert abs_account.get_setting('abs_enabled') == 'false'
    assert abs_account.get_setting('abs_library_id') == 'lib_new' and abs_account.get_setting('abs_folder_id') == 'fol_new'
    assert abs_account.get_secret('abs_api_key') == 'new-token'
    assert any('Audiobookshelf sync was imported turned off' in w for w in result['warnings'])


def test_audiobookshelf_import_other_server_without_key_clears_the_key(abs_account):
    abs_account.set_setting('abs_last_error', 'token_refused', is_default=False)
    result = _import(abs_account, {'abs_server_url': 'https://other.example.org/'})
    assert abs_account.get_setting('abs_server_url') == 'https://other.example.org'
    assert abs_account.get_secret('abs_api_key') is None
    assert abs_account.get_setting('abs_enabled') == 'false' and abs_account.get_setting('abs_last_error') is None
    assert config_transfer.ABS_KEY_REMOVED in result['warnings']


def test_audiobookshelf_import_same_server_other_spelling_keeps_the_key(abs_account):
    result = _import(abs_account, {'abs_server_url': 'HTTPS://Abs.Example.com/'})
    assert abs_account.get_secret('abs_api_key') == 'old-token'
    assert config_transfer.ABS_KEY_REMOVED not in result['warnings']


def test_audiobookshelf_import_never_takes_run_state(abs_account):
    document = _document({'abs_enabled_at': '2020-01-01T00:00:00Z', 'abs_last_error': 'x'})
    with pytest.raises(config_transfer.ConfigTransferError):
        config_transfer.build_preview(abs_account, document, 'global')


def test_audiobookshelf_import_rejects_a_plain_http_public_server(abs_account):
    with pytest.raises(config_transfer.ConfigTransferError):
        _import(abs_account, {'abs_server_url': 'http://8.8.8.8'})


def test_audiobookshelf_feed_opt_out_round_trips_through_export_and_import(temp_db, monkeypatch):
    monkeypatch.setattr(config_transfer, '_after_feed_commit', lambda *_args: [])
    temp_db.create_podcast('example-podcast', 'https://example.com/a.xml', 'Example')
    temp_db.update_podcast('example-podcast', abs_sync_excluded=1)
    document = config_transfer.export_config(temp_db, '2.98.2')
    feed = next(f for f in document['feeds'] if f['slug'] == 'example-podcast')
    assert feed['settings']['abs_sync_excluded'] is True
    temp_db.update_podcast('example-podcast', abs_sync_excluded=0)
    preview = config_transfer.build_preview(temp_db, document, 'everything')
    config_transfer.apply_config(temp_db, document, 'everything', None, preview['previewToken'])
    assert temp_db.get_podcast_by_slug('example-podcast')['abs_sync_excluded'] == 1


@pytest.mark.parametrize('key', ['abs_library_id', 'abs_folder_id'])
def test_audiobookshelf_import_rejects_an_invalid_id(abs_account, key):
    with pytest.raises(config_transfer.ConfigTransferError):
        _import(abs_account, {key: 'has space'})
    with pytest.raises(config_transfer.ConfigTransferError):
        _import(abs_account, {key: 'x' * 201})


def test_run_state_settings_are_declared_once_in_the_registry():
    expected = {f'gpodder_{k}' for k in ('change_seq', 'changed_at', 'synced_seq', 'identity', 'last_success_at',
                                         'last_error', 'attempts', 'next_attempt_at', 'device_registered',
                                         'last_check_at')}
    expected |= {f'abs_{k}' for k in ('enabled_at', 'identity', 'last_error', 'last_success_at', 'next_attempt_at',
                                      'attempts')}
    expected |= {f'community_{k}' for k in (
        'sync_cursor', 'sync_full_pending', 'sync_last_success_at', 'sync_last_changed', 'sync_retry_at',
        'ad_scopes_version', 'sync_languages', 'server_reachable', 'server_checked_at', 'server_contract',
        'server_contract_checked_at', 'server_hold_until', 'server_hold_since', 'server_changed')}
    expected |= {'listening_seq', 'system_jobs_state', 'client_server_id', 'client_events_purged_id'}
    expected |= {'culvert_status', 'culvert_rotate_request', 'culvert_reconnect_request'}
    assert config_transfer.RUN_STATE_SETTINGS == expected
    assert expected <= config_transfer.EXCLUDED_SETTINGS and not expected & config_transfer.PORTABLE_SETTINGS


ENDPOINT_PAIRS = [
    ('openai_base_url', 'https://old.example.com/v1', 'https://new.example.com/v1', 'openai_api_key'),
    ('openai_base_url', 'https://old.example.com/v1', 'https://new.example.com/v1', 'ollama_api_key'),
    ('secondary_provider_base_url', 'https://old.example.com/v1', 'https://new.example.com/v1', 'secondary_provider_api_key'),
    ('failover_llm_base_url', 'https://old.example.com/v1', 'https://new.example.com/v1', 'failover_llm_api_key'),
    ('whisper_api_base_url', 'https://old.example.com/v1', 'https://new.example.com/v1', 'whisper_api_key'),
    ('failover_whisper_api_base_url', 'https://old.example.com/v1', 'https://new.example.com/v1', 'failover_whisper_api_key'),
    ('systemone_base_url', 'https://old.example.com/v1', 'https://new.example.com/v1', 'systemone_api_key'),
    ('email_smtp_host', 'smtp.old.example.com', 'smtp.new.example.com', 'email_smtp_password'),
    ('email_smtp_port', '587', 2525, 'email_smtp_password'),
]


@pytest.fixture
def endpoint_db(temp_db, monkeypatch, master_passphrase):
    for name in ('OPENAI_API_KEY', 'OLLAMA_API_KEY', 'SYSTEMONE_API_KEY', 'WHISPER_API_KEY', 'OPENAI_BASE_URL',
                 'WHISPER_API_BASE_URL', 'SYSTEMONE_BASE_URL', 'EMAIL_SMTP_PASSWORD'):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(config_transfer, '_after_feed_commit', lambda *_args: [])
    return temp_db


def _store(db, url_key, old_url, secret_key):
    db.set_setting(url_key, old_url, is_default=False)
    set_or_clear_secret(db, secret_key, 'stored-secret')


@pytest.mark.parametrize('url_key, old_url, new_url, secret_key', ENDPOINT_PAIRS)
def test_import_that_moves_an_endpoint_clears_the_stored_secret(endpoint_db, url_key, old_url, new_url, secret_key):
    _store(endpoint_db, url_key, old_url, secret_key)
    preview = config_transfer.build_preview(endpoint_db, _document({url_key: new_url}), 'global')
    flagged = {c['key']: c['clearsCredential'] for c in preview['changedSettings']}
    assert flagged[url_key] is True
    result = _import(endpoint_db, {url_key: new_url})
    assert endpoint_db.get_secret(secret_key) is None
    assert any('saved key was removed' in w for w in result['warnings'])


@pytest.mark.parametrize('url_key, old_url, new_url, secret_key', ENDPOINT_PAIRS)
def test_import_that_supplies_the_secret_keeps_it(endpoint_db, url_key, old_url, new_url, secret_key):
    _store(endpoint_db, url_key, old_url, secret_key)
    result = _import(endpoint_db, {url_key: new_url, secret_key: 'imported-secret'})
    assert endpoint_db.get_secret(secret_key) == 'imported-secret'
    assert not any('saved key was removed' in w for w in result['warnings'])


def test_import_with_a_path_or_case_only_change_keeps_the_secret(endpoint_db):
    _store(endpoint_db, 'openai_base_url', 'https://old.example.com/v1', 'openai_api_key')
    preview = config_transfer.build_preview(endpoint_db, _document({'openai_base_url': 'https://OLD.example.com/v2'}), 'global')
    assert all(not c['clearsCredential'] for c in preview['changedSettings'])
    result = _import(endpoint_db, {'openai_base_url': 'https://OLD.example.com/v2'})
    assert endpoint_db.get_secret('openai_api_key') == 'stored-secret'
    assert not any('saved key was removed' in w for w in result['warnings'])


def test_import_with_a_blank_secret_does_not_count_as_supplied(endpoint_db):
    _store(endpoint_db, 'whisper_api_base_url', 'https://old.example.com/v1', 'whisper_api_key')
    _import(endpoint_db, {'whisper_api_base_url': 'https://new.example.com/v1', 'whisper_api_key': '  '})
    assert endpoint_db.get_secret('whisper_api_key') is None


def test_import_that_moves_the_pattern_server_clears_the_instance_id_and_consent(endpoint_db):
    import community_consent
    community_consent.apply_consent(endpoint_db, 'contribute')
    assert endpoint_db.get_secret('community_instance_id')
    preview = config_transfer.build_preview(
        endpoint_db, _document({'community_server_url': 'https://patterns.example.com'}), 'global')
    assert [c['clearsCredential'] for c in preview['changedSettings']] == [True]
    result = _import(endpoint_db, {'community_server_url': 'https://patterns.example.com'})
    assert endpoint_db.get_secret('community_instance_id') is None
    assert community_consent.get_consent(endpoint_db) == 'receive'
    assert any('saved key was removed' in w for w in result['warnings'])


ENV_PAIRS = [
    ('openai_base_url', 'OPENAI_BASE_URL', 'openai_api_key', 'OPENAI_API_KEY'),
    ('whisper_api_base_url', 'WHISPER_API_BASE_URL', 'whisper_api_key', 'WHISPER_API_KEY'),
    ('systemone_base_url', 'SYSTEMONE_BASE_URL', 'systemone_api_key', 'SYSTEMONE_API_KEY'),
]
OLD, NEW = 'https://old.example.com/v1', 'https://new.example.com/v1'


def _changes(db, settings):
    preview = config_transfer.build_preview(db, _document(settings), 'global')
    return {c['key']: c for c in preview['changedSettings']}


@pytest.mark.parametrize('url_key, url_env, secret_key, secret_env', ENV_PAIRS)
def test_env_key_blocks_an_endpoint_move(endpoint_db, monkeypatch, url_key, url_env, secret_key, secret_env):
    endpoint_db.set_setting(url_key, OLD, is_default=False)
    monkeypatch.setenv(secret_env, 'env-secret')
    change = _changes(endpoint_db, {url_key: NEW})[url_key]
    assert change['blockedByEnvCredential'] is True and change['clearsCredential'] is False
    result = _import(endpoint_db, {url_key: NEW})
    assert endpoint_db.get_setting(url_key) == OLD
    assert any('set by the environment' in w for w in result['warnings'])


@pytest.mark.parametrize('url_key, url_env, secret_key, secret_env', ENV_PAIRS)
def test_env_key_with_a_db_key_still_blocks(endpoint_db, monkeypatch, url_key, url_env, secret_key, secret_env):
    _store(endpoint_db, url_key, OLD, secret_key)
    monkeypatch.setenv(secret_env, 'env-secret')
    _import(endpoint_db, {url_key: NEW})
    assert endpoint_db.get_setting(url_key) == OLD
    assert endpoint_db.get_secret(secret_key) == 'stored-secret'


@pytest.mark.parametrize('url_key, url_env, secret_key, secret_env', ENV_PAIRS)
def test_env_endpoint_equal_to_the_imported_host_changes_nothing_else(endpoint_db, monkeypatch, url_key, url_env, secret_key, secret_env):
    monkeypatch.setenv(url_env, OLD)
    monkeypatch.setenv(secret_env, 'env-secret')
    set_or_clear_secret(endpoint_db, secret_key, 'stored-secret')
    result = _import(endpoint_db, {url_key: OLD + '/'})
    assert endpoint_db.get_secret(secret_key) == 'stored-secret'
    assert not any('environment' in w or 'saved key was removed' in w for w in result['warnings'])


@pytest.mark.parametrize('url_key, url_env, secret_key, secret_env', ENV_PAIRS)
def test_env_endpoint_moved_by_import_with_db_key_clears_the_db_key(endpoint_db, monkeypatch, url_key, url_env, secret_key, secret_env):
    monkeypatch.setenv(url_env, OLD)
    set_or_clear_secret(endpoint_db, secret_key, 'stored-secret')
    result = _import(endpoint_db, {url_key: NEW})
    assert endpoint_db.get_secret(secret_key) is None
    assert any('saved key was removed' in w for w in result['warnings'])


@pytest.mark.parametrize('url_key, url_env, secret_key, secret_env', ENV_PAIRS)
def test_document_key_beats_an_env_key(endpoint_db, monkeypatch, url_key, url_env, secret_key, secret_env):
    endpoint_db.set_setting(url_key, OLD, is_default=False)
    monkeypatch.setenv(secret_env, 'env-secret')
    result = _import(endpoint_db, {url_key: NEW, secret_key: 'imported-secret'})
    assert endpoint_db.get_setting(url_key) == NEW
    assert endpoint_db.get_secret(secret_key) == 'imported-secret'
    assert not any('environment' in w for w in result['warnings'])


def test_smtp_has_no_env_source_so_a_db_key_is_cleared_and_a_supplied_key_kept(endpoint_db, monkeypatch):
    monkeypatch.setenv('EMAIL_SMTP_PASSWORD', 'env-secret')
    _store(endpoint_db, 'email_smtp_host', 'smtp.old.example.com', 'email_smtp_password')
    assert _changes(endpoint_db, {'email_smtp_host': 'smtp.new.example.com'})['email_smtp_host']['blockedByEnvCredential'] is False
    result = _import(endpoint_db, {'email_smtp_host': 'smtp.new.example.com'})
    assert endpoint_db.get_secret('email_smtp_password') is None
    assert any('saved key was removed' in w for w in result['warnings'])
    _import(endpoint_db, {'email_smtp_host': 'smtp.other.example.com', 'email_smtp_password': 'imported-secret'})
    assert endpoint_db.get_setting('email_smtp_host') == 'smtp.other.example.com'
    assert endpoint_db.get_secret('email_smtp_password') == 'imported-secret'


@pytest.mark.parametrize('value', ['', '   ', None])
def test_blank_website_url_clears_the_field(temp_db, value):
    updates = config_transfer._validated_feed_updates(temp_db, None, {'website_url': value}, 'subscribed')
    assert updates['website_url'] is None


def test_import_drops_unknown_and_invalid_ui_preferences():
    document = _document({'ui_preferences': {
        'theme': 'dark', 'futurePref': 1, 'dashboardView': 'bogus', 'playbackRate': None}})

    checked = config_transfer._validate_document(document)

    assert checked['settings']['ui_preferences'] == {'theme': 'dark'}
    assert {'ui_preferences.futurePref', 'ui_preferences.dashboardView',
            'ui_preferences.playbackRate'} <= set(checked['unknown'])
    assert document['settings']['ui_preferences']['futurePref'] == 1


def test_import_rejects_non_object_ui_preferences():
    with pytest.raises(ConfigTransferError, match='ui_preferences'):
        config_transfer._validate_document(_document({'ui_preferences': ['theme']}))


def test_stream_holds_per_worker_is_exported_and_imported_with_its_range(temp_db):
    temp_db.set_setting('stream_holds_per_worker', '7')
    assert config_transfer.export_config(temp_db, '2.99.0')['settings']['stream_holds_per_worker'] == 7
    document = _document({'stream_holds_per_worker': 9})
    preview = config_transfer.build_preview(temp_db, document, 'global')
    config_transfer.apply_config(temp_db, document, 'global', None, preview['previewToken'])
    assert temp_db.get_setting('stream_holds_per_worker') == '9'
    with pytest.raises(ConfigTransferError):
        config_transfer.build_preview(temp_db, _document({'stream_holds_per_worker': 65}), 'global')
def _listening_db(temp_db):
    temp_db.create_podcast('example-podcast', 'local://example-podcast', 'Example', feed_type='local')
    temp_db.upsert_episode('example-podcast', 'a1b2c3d4e5f6', title='One')
    ref = {'slug': 'example-podcast', 'episodeId': 'a1b2c3d4e5f6'}
    request = {'deviceId': 'phone', 'clientTime': 1_800_000_000_000, 'progress': [
        {**ref, 'positionSeconds': 33.0, 'played': True, 'changedAt': 1_800_000_000_000}],
        'upNext': {'changedAt': 1_800_000_000_000, 'items': [ref]}}
    listening_sync.sync(temp_db, listening_sync.validate_request(request), 1_800_000_000_000, profile_id=1)
    return ref


def _legacy_export(temp_db):
    """An export as 2.x wrote it: one listening section with no profile keys."""
    document = config_transfer.export_config(temp_db, '2.107.0')
    document['listening'] = document['listening']['profiles']['owner']
    return document


def test_listening_progress_and_up_next_round_trip(temp_db, monkeypatch):
    monkeypatch.setattr(config_transfer, 'now_ms', lambda: 1_800_000_000_100)
    ref = _listening_db(temp_db)
    document = config_transfer.export_config(temp_db, '3.0.0')
    section = document['listening']['profiles']['owner']
    assert set(document['listening']) == {'profiles'}
    assert section['progress'][0]['positionSeconds'] == 33.0
    assert section['upNext']['items'] == [ref]
    conn = temp_db.get_connection()
    for statement in ('DELETE FROM listening_progress', 'DELETE FROM listening_up_next',
                      "DELETE FROM settings WHERE key LIKE 'listening_%'"):
        conn.execute(statement)
    conn.commit()
    preview = config_transfer.build_preview(temp_db, document, 'everything')
    assert preview['skippedUnknownSettings'] == []
    monkeypatch.setattr(config_transfer, '_after_feed_commit', lambda *_args: [])

    config_transfer.apply_config(temp_db, document, 'everything', None, preview['previewToken'])

    stored = temp_db.get_listening_progress('example-podcast', 'a1b2c3d4e5f6', profile_id=1)
    assert stored['positionSeconds'] == 33.0 and stored['played'] is True
    assert temp_db.get_listening_up_next(profile_id=1)['items'][0]['episodeId'] == 'a1b2c3d4e5f6'


def test_listening_original_position_fields_round_trip_and_an_older_export_imports(temp_db, monkeypatch):
    monkeypatch.setattr(config_transfer, 'now_ms', lambda: 1_800_000_000_100)
    ref = _listening_db(temp_db)
    request = {'deviceId': 'phone', 'clientTime': 1_800_000_000_000, 'progress': [
        {**ref, 'positionSeconds': 9.0, 'played': False, 'changedAt': 1_800_000_000_050, 'audio': 'publisher',
         'originalPositionSeconds': 12.5, 'chapterOriginalStartSeconds': 4.0}]}
    listening_sync.sync(temp_db, listening_sync.validate_request(request), 1_800_000_000_000, profile_id=1)
    document = config_transfer.export_config(temp_db, '3.0.0')
    exported = document['listening']['profiles']['owner']['progress'][0]
    assert (exported['originalPositionSeconds'], exported['audio'], exported['chapterOriginalStartSeconds']) == (12.5, 'publisher', 4.0)
    conn = temp_db.get_connection()
    conn.execute('DELETE FROM listening_progress')
    conn.commit()
    monkeypatch.setattr(config_transfer, '_after_feed_commit', lambda *_args: [])
    preview = config_transfer.build_preview(temp_db, document, 'everything')
    config_transfer.apply_config(temp_db, document, 'everything', None, preview['previewToken'])
    row = conn.execute('SELECT original_position_seconds, audio, chapter_original_start FROM listening_progress').fetchone()
    assert tuple(row) == (12.5, 'publisher', 4.0)
    older = config_transfer.export_config(temp_db, '2.107.0')
    for entry in older['listening']['profiles']['owner']['progress']:
        for key in ('originalPositionSeconds', 'audio', 'chapterOriginalStartSeconds'):
            entry.pop(key, None)
    conn.execute('DELETE FROM listening_progress')
    conn.commit()
    preview = config_transfer.build_preview(temp_db, older, 'everything')
    config_transfer.apply_config(temp_db, older, 'everything', None, preview['previewToken'])
    row = conn.execute('SELECT position_seconds, original_position_seconds, audio FROM listening_progress').fetchone()
    assert tuple(row) == (9.0, None, None)


def test_listening_import_clamps_future_stamps_so_clear_still_works(temp_db, monkeypatch):
    _listening_db(temp_db)
    document = _legacy_export(temp_db)
    top = 9_223_372_036_854_775_807
    document['listening']['progress'][0]['changedAt'] = top
    document['listening']['upNext']['changedAt'] = top
    document['listening']['items'] = [{'kind': 'star', 'id': 'a', 'value': {'n': 1}, 'changedAt': top, 'deviceId': 'phone'}]
    now = 1_800_000_000_500
    monkeypatch.setattr(config_transfer, 'now_ms', lambda: now)
    monkeypatch.setattr(config_transfer, '_after_feed_commit', lambda *_args: [])
    preview = config_transfer.build_preview(temp_db, document, 'everything')

    config_transfer.apply_config(temp_db, document, 'everything', None, preview['previewToken'])

    conn = temp_db.get_connection()
    assert conn.execute('SELECT MAX(changed_at) FROM listening_progress').fetchone()[0] <= now
    assert temp_db.listening_up_next_state(conn, profile_id=1)['changedAt'] <= now
    assert conn.execute('SELECT MAX(changed_at) FROM listening_items').fetchone()[0] <= now
    assert temp_db.listening_clear(now, profile_id=1) == 1


def test_listening_statistics_items_and_library_id_round_trip(temp_db, monkeypatch):
    monkeypatch.setattr(config_transfer, 'now_ms', lambda: 1_800_000_000_100)
    _listening_db(temp_db)
    request = {'deviceId': 'phone', 'clientTime': 1_800_000_000_000,
               'statistics': {'days': [{'deviceId': 'phone', 'day': '2026-12-25', 'slug': 'example-podcast',
                                        'listened': 90, 'savedByAdCuts': 4}]},
               'items': {'items': [{'kind': 'star', 'id': 'a', 'value': {'n': 1}, 'changedAt': 1_800_000_000_000},
                                   {'kind': 'star', 'id': 'b', 'value': None, 'changedAt': 1_800_000_000_001}]}}
    library_id = listening_sync.sync(temp_db, listening_sync.validate_request(request), 1_800_000_000_002, profile_id=1)['libraryId']
    document = config_transfer.export_config(temp_db, '3.0.0')
    section = document['listening']['profiles']['owner']
    assert section['libraryId'] == library_id
    assert section['statistics'][0]['listened'] == 90
    assert {i['id']: i['value'] for i in section['items']} == {'a': {'n': 1}, 'b': None}
    conn = temp_db.get_connection()
    for statement in ('DELETE FROM listening_statistics', 'DELETE FROM listening_items',
                      "UPDATE profiles SET listening_library_id = NULL"):
        conn.execute(statement)
    conn.commit()
    preview = config_transfer.build_preview(temp_db, document, 'everything')
    assert preview['skippedUnknownSettings'] == []
    monkeypatch.setattr(config_transfer, '_after_feed_commit', lambda *_args: [])

    config_transfer.apply_config(temp_db, document, 'everything', None, preview['previewToken'])

    assert config_transfer.export_config(temp_db, '3.0.0')['listening'] == document['listening']
    assert temp_db.listening_library_id(temp_db.get_connection(), profile_id=1) == library_id


def test_listening_import_skips_malformed_statistics_and_items(temp_db):
    _listening_db(temp_db)
    document = _legacy_export(temp_db)
    document['listening'].update(
        statistics=[{'deviceId': 'p', 'day': 'x', 'slug': 's'}], items=[{'kind': 'BAD', 'id': 'i', 'value': 1,
                                                                        'changedAt': 1, 'deviceId': 'p'}],
        libraryId='')
    preview = config_transfer.build_preview(temp_db, document, 'everything')
    assert preview['skippedUnknownSettings'] == [
        'listening.statistics[0]', 'listening.items[0]', 'listening.libraryId']


def test_listening_import_skips_an_item_value_that_cannot_be_encoded_and_applies_the_rest(temp_db, monkeypatch):
    _listening_db(temp_db)
    document = _legacy_export(temp_db)
    document['listening']['items'] = [
        {'kind': 'star', 'id': 'deep', 'value': 'unencodable', 'changedAt': 1, 'deviceId': 'p'},
        {'kind': 'star', 'id': 'ok', 'value': {'n': 1}, 'changedAt': 1, 'deviceId': 'p'}]
    real = listening_sync.json.dumps

    def dumps(value, **kwargs):
        if value == 'unencodable':
            raise RecursionError
        return real(value, **kwargs)

    monkeypatch.setattr(listening_sync, 'json', SimpleNamespace(dumps=dumps))
    preview = config_transfer.build_preview(temp_db, document, 'everything')
    assert preview['skippedUnknownSettings'] == ['listening.items[0]']
    monkeypatch.setattr(config_transfer, '_after_feed_commit', lambda *_args: [])
    config_transfer.apply_config(temp_db, document, 'everything', None, preview['previewToken'])
    stored = temp_db.get_connection().execute('SELECT id FROM listening_items').fetchall()
    assert [r['id'] for r in stored] == ['ok']


def _lower_limit(monkeypatch, name, value):
    """Lower one per-profile listening limit without putting an out-of-range value in the exported settings."""
    real = listening_sync.client_limit
    monkeypatch.setattr(listening_sync, 'client_limit', lambda db, key: value if key == name else real(db, key))


def _import_items(temp_db, monkeypatch, entries):
    _listening_db(temp_db)
    document = _legacy_export(temp_db)
    document['listening']['items'] = [
        {'kind': 'star', 'id': ident, 'value': value, 'changedAt': 1, 'deviceId': 'p'} for ident, value in entries]
    preview = config_transfer.build_preview(temp_db, document, 'everything')
    monkeypatch.setattr(config_transfer, '_after_feed_commit', lambda *_args: [])
    config_transfer.apply_config(temp_db, document, 'everything', None, preview['previewToken'])
    stored = temp_db.get_connection().execute('SELECT id FROM listening_items ORDER BY id').fetchall()
    return preview['skippedUnknownSettings'], [r['id'] for r in stored]


def test_listening_import_skips_non_finite_and_too_deep_item_values(temp_db, monkeypatch):
    depth_65 = []
    for _ in range(65):
        depth_65 = [depth_65]
    nan, inf = float('nan'), float('inf')
    skipped, stored = _import_items(temp_db, monkeypatch, [
        ('nan', nan), ('inf', [inf]), ('deep', depth_65), ('ok', {'n': 1})])
    assert skipped == ['listening.items[0]', 'listening.items[1]', 'listening.items[2]']
    assert stored == ['ok']


def test_listening_import_skips_items_and_days_that_do_not_fit_the_quotas(temp_db, monkeypatch):
    monkeypatch.setattr(listening_sync, 'MAX_ITEM_ROWS', 2)
    skipped, stored = _import_items(temp_db, monkeypatch, [('a', 1), ('b', 2), ('c', 3)])
    assert skipped == ['listening.items[2]'] and stored == ['a', 'b']


def test_listening_import_skips_statistics_days_past_the_row_quota(temp_db, monkeypatch):
    _listening_db(temp_db)
    _lower_limit(monkeypatch, 'statisticsRowsPerProfile', 1)
    document = _legacy_export(temp_db)
    document['listening']['statistics'] = [
        {'deviceId': 'p', 'day': f'2026-12-2{n}', 'slug': 's', 'listened': 1} for n in range(5, 7)]
    preview = config_transfer.build_preview(temp_db, document, 'everything')
    assert preview['skippedUnknownSettings'] == ['listening.statistics[1]']


def test_listening_export_is_read_only_and_omits_a_library_id_that_does_not_exist_yet(temp_db):
    conn = temp_db.get_connection()
    assert 'libraryId' not in temp_db.listening_export(profile_id=1)
    assert conn.execute("SELECT listening_library_id FROM profiles WHERE id = 1").fetchone()[0] is None
    _listening_db(temp_db)
    exported = temp_db.listening_export(profile_id=1)
    assert exported['libraryId'] == temp_db.listening_library_id(conn, profile_id=1)


def test_listening_import_without_a_library_id_keeps_the_targets_own(temp_db, monkeypatch):
    _listening_db(temp_db)
    own = temp_db.listening_library_id(temp_db.get_connection(), profile_id=1)
    document = _legacy_export(temp_db)
    del document['listening']['libraryId']
    preview = config_transfer.build_preview(temp_db, document, 'everything')
    monkeypatch.setattr(config_transfer, '_after_feed_commit', lambda *_args: [])
    config_transfer.apply_config(temp_db, document, 'everything', None, preview['previewToken'])
    assert temp_db.listening_library_id(temp_db.get_connection(), profile_id=1) == own


def test_listening_import_skips_unknown_and_malformed_entries(temp_db):
    _listening_db(temp_db)
    document = _legacy_export(temp_db)
    good = document['listening']['progress'][0]
    document['listening']['progress'] = [
        good, {**good, 'slug': 'missing-podcast'}, {**good, 'positionSeconds': -1}, {**good, 'deviceId': ''}]
    preview = config_transfer.build_preview(temp_db, document, 'everything')
    assert preview['skippedUnknownSettings'] == [
        'listening.progress[2]', 'listening.progress[3]', 'listening.progress[1]']


def test_listening_section_must_be_an_object():
    document = _document()
    document['listening'] = []
    with pytest.raises(ConfigTransferError, match='listening'):
        config_transfer._validate_document(document)


def test_listening_import_skips_new_keys_past_the_total_row_quota(temp_db, monkeypatch):
    _lower_limit(monkeypatch, 'itemsPerProfile', 2)
    skipped, stored = _import_items(temp_db, monkeypatch, [('a', 1), ('b', None), ('c', 3), ('d', None)])
    assert skipped == ['listening.items[2]', 'listening.items[3]'] and stored == ['a', 'b']


def _export_with_listening_data(temp_db):
    _listening_db(temp_db)
    conn = temp_db.get_connection()
    request = {'deviceId': 'phone', 'clientTime': 1_800_000_000_000,
               'statistics': {'days': [{'deviceId': 'phone', 'day': '2026-12-25', 'slug': 'example-podcast',
                                        'listened': 9}]},
               'items': {'items': [{'kind': 'star', 'id': 'a', 'value': 'x' * 2000, 'changedAt': 1_800_000_000_000}]}}
    listening_sync.sync(temp_db, listening_sync.validate_request(request), 1_800_000_000_001, profile_id=1)
    return conn


def test_export_under_the_limit_has_every_block_and_no_omitted(temp_db):
    _export_with_listening_data(temp_db)
    section = config_transfer.export_config(temp_db, '2.107.0')['listening']['profiles']['owner']
    assert 'omitted' not in section and section['items'] and section['statistics'] and section['progress']
    assert section['libraryId']


def test_an_oversize_export_leaves_out_items_then_statistics_and_keeps_the_rest(temp_db, monkeypatch):
    _export_with_listening_data(temp_db)
    full = config_transfer.export_config(temp_db, '2.107.0')
    selected = [f['slug'] for f in full['feeds']]

    def size_without(*omitted):
        section = {k: v for k, v in full['listening']['profiles']['owner'].items() if k not in omitted}
        return config_transfer._envelope_size(
            {**full, 'listening': {'profiles': {'owner': {**section, 'omitted': list(omitted)}}}}, 'everything', selected)

    monkeypatch.setattr(config_transfer, 'MAX_CONFIG_REQUEST_BYTES', size_without('items') + 150)
    items_out = config_transfer.export_config(temp_db, '2.107.0')
    section = items_out['listening']['profiles']['owner']
    assert section['omitted'] == ['items'] and 'items' not in section
    assert section['statistics'] and section['progress'] and 'libraryId' not in section
    assert items_out['feeds'] == full['feeds'] and items_out['settings'] == full['settings']
    monkeypatch.setattr(config_transfer, 'MAX_CONFIG_REQUEST_BYTES', size_without('items', 'statistics'))
    both = config_transfer.export_config(temp_db, '2.107.0')['listening']['profiles']['owner']
    assert both['omitted'] == ['items', 'statistics'] and 'statistics' not in both and 'items' not in both
    assert both['progress'] and 'libraryId' not in both


def test_an_export_that_cannot_fit_even_without_the_optional_blocks_is_413(temp_db, monkeypatch):
    _export_with_listening_data(temp_db)
    monkeypatch.setattr(config_transfer, 'MAX_CONFIG_REQUEST_BYTES', 100)
    with pytest.raises(ConfigTransferError) as raised:
        config_transfer.export_config(temp_db, '2.107.0')
    assert raised.value.status == 413


def test_import_of_an_export_with_omitted_blocks_warns_once_and_keeps_the_targets_data(temp_db, monkeypatch):
    conn = _export_with_listening_data(temp_db)
    document = _legacy_export(temp_db)
    document['listening'].pop('items'), document['listening'].pop('statistics')
    document['listening']['omitted'] = ['items', 'statistics', 'bogus']
    preview = config_transfer.build_preview(temp_db, document, 'everything')
    assert preview['skippedUnknownSettings'] == ['listening.omitted[2]']
    assert preview['warnings'] == [
        'The export left out the shared items and statistics because they were too large. The destination keeps its own.']
    monkeypatch.setattr(config_transfer, '_after_feed_commit', lambda *_args: [])
    result = config_transfer.apply_config(temp_db, document, 'everything', None, preview['previewToken'])
    assert result['warnings'] == preview['warnings']
    assert conn.execute('SELECT COUNT(*) FROM listening_items').fetchone()[0] == 1
    assert conn.execute('SELECT COUNT(*) FROM listening_statistics').fetchone()[0] == 1


def test_listening_import_gives_a_losing_entry_no_credit(temp_db, monkeypatch):
    monkeypatch.setattr(listening_sync, 'MAX_ITEM_ROWS', 1)
    _listening_db(temp_db)
    temp_db.get_connection().execute(
        "INSERT INTO listening_items (profile_id, kind, id, value, changed_at, device_id, seq) "
        "VALUES (1, 'star', 'a', '1', 10, 'p', 1)")
    temp_db.get_connection().commit()
    document = _legacy_export(temp_db)
    document['listening']['items'] = [
        {'kind': 'star', 'id': 'a', 'value': None, 'changedAt': 5, 'deviceId': 'p'},
        {'kind': 'star', 'id': 'b', 'value': 2, 'changedAt': 5, 'deviceId': 'p'}]
    preview = config_transfer.build_preview(temp_db, document, 'everything')
    assert preview['skippedUnknownSettings'] == ['listening.items[1]']
    monkeypatch.setattr(config_transfer, '_after_feed_commit', lambda *_args: [])
    config_transfer.apply_config(temp_db, document, 'everything', None, preview['previewToken'])
    stored = temp_db.get_connection().execute('SELECT id, value FROM listening_items').fetchall()
    assert [(r['id'], r['value']) for r in stored] == [('a', '1')]


def test_importing_an_export_with_omitted_blocks_keeps_the_destinations_library_id(temp_db, monkeypatch):
    conn = _export_with_listening_data(temp_db)
    source_id = temp_db.listening_library_id(conn, profile_id=1)
    document = _legacy_export(temp_db)
    document['listening'].pop('items'), document['listening'].pop('statistics')
    document['listening'].update(omitted=['items', 'statistics'])
    document['listening'].pop('libraryId', None)
    conn.execute("UPDATE profiles SET listening_library_id = 'destination-id' WHERE id = 1")
    conn.commit()
    preview = config_transfer.build_preview(temp_db, document, 'everything')
    monkeypatch.setattr(config_transfer, '_after_feed_commit', lambda *_args: [])
    config_transfer.apply_config(temp_db, document, 'everything', None, preview['previewToken'])
    assert temp_db.listening_library_id(conn, profile_id=1) == 'destination-id' != source_id


def test_job_run_requested_prefix_is_rejected():
    doc = _document()
    doc['settings']['job_run_requested:failed_queue_retry'] = '2026-12-25T00:00:00Z'
    with pytest.raises(ConfigTransferError, match='non-transferable'):
        config_transfer._validate_document(doc)


def test_legacy_unset_up_next_is_accepted_without_skip(temp_db):
    _listening_db(temp_db)
    document = _legacy_export(temp_db)
    document['listening']['upNext'] = {'changedAt': 0, 'deviceId': '', 'items': []}
    preview = config_transfer.build_preview(temp_db, document, 'everything')
    assert 'listening.upNext' not in preview['skippedUnknownSettings']


def test_unresolved_up_next_preserves_destination_list(temp_db, monkeypatch):
    _listening_db(temp_db)
    document = _legacy_export(temp_db)
    document['listening']['upNext'] = {
        'changedAt': 1_900_000_000_000,
        'deviceId': 'other',
        'items': [{'slug': 'missing-feed', 'episodeId': 'aaaaaaaaaaaa'}],
    }
    preview = config_transfer.build_preview(temp_db, document, 'everything')
    assert 'listening.upNext.items[0]' in preview['skippedUnknownSettings']
    monkeypatch.setattr(config_transfer, '_after_feed_commit', lambda *_args: [])
    config_transfer.apply_config(temp_db, document, 'everything', None, preview['previewToken'])
    assert len(temp_db.get_listening_up_next(profile_id=1)['items']) == 1


def test_omitted_listening_ignores_supplied_library_id(temp_db, monkeypatch):
    conn = _export_with_listening_data(temp_db)
    document = _legacy_export(temp_db)
    document['listening'].pop('items', None)
    document['listening']['omitted'] = ['items']
    document['listening']['libraryId'] = 'foreign-library-id'
    conn.execute("UPDATE profiles SET listening_library_id = 'destination-id' WHERE id = 1")
    conn.commit()
    preview = config_transfer.build_preview(temp_db, document, 'everything')
    monkeypatch.setattr(config_transfer, '_after_feed_commit', lambda *_args: [])
    config_transfer.apply_config(temp_db, document, 'everything', None, preview['previewToken'])
    assert temp_db.listening_library_id(conn, profile_id=1) == 'destination-id'


def test_listening_skipped_indexes_match_input_positions(temp_db):
    _listening_db(temp_db)
    document = _legacy_export(temp_db)
    good = document['listening']['progress'][0]
    document['listening']['progress'] = [
        {**good, 'positionSeconds': -1},
        {**good, 'slug': 'missing-feed'},
    ]
    preview = config_transfer.build_preview(temp_db, document, 'everything')
    assert preview['skippedUnknownSettings'] == ['listening.progress[0]', 'listening.progress[1]']


def _two_profile_source(temp_db):
    """A database where 'owner' and 'second-listener' each hold distinct listening data."""
    _listening_db(temp_db)
    second = temp_db.create_profile('second-listener', 'Second')['id']
    ref = {'slug': 'example-podcast', 'episodeId': 'a1b2c3d4e5f6'}
    request = {'deviceId': 'tablet', 'clientTime': 1_800_000_000_000, 'progress': [
        {**ref, 'positionSeconds': 77.0, 'played': False, 'changedAt': 1_800_000_000_000}],
        'upNext': {'changedAt': 1_800_000_000_000, 'items': [ref]},
        'statistics': {'days': [{'deviceId': 'tablet', 'day': '2026-12-25', 'slug': 'example-podcast', 'listened': 5}]},
        'items': {'items': [{'kind': 'star', 'id': 'second-item', 'value': {'n': 2}, 'changedAt': 1_800_000_000_000}]}}
    listening_sync.sync(temp_db, listening_sync.validate_request(request), 1_800_000_000_000, profile_id=second)
    return second


@pytest.fixture
def fresh_db(tmp_path):
    db = _new_isolated_database(str(tmp_path / 'fresh'))
    db.create_podcast('example-podcast', 'local://example-podcast', 'Example', feed_type='local')
    db.upsert_episode('example-podcast', 'a1b2c3d4e5f6', title='One')
    return db


def _import_document(db, document, monkeypatch):
    monkeypatch.setattr(config_transfer, 'now_ms', lambda: 1_800_000_001_000)
    monkeypatch.setattr(config_transfer, '_after_feed_commit', lambda *_args: [])
    preview = config_transfer.build_preview(db, document, 'everything')
    config_transfer.apply_config(db, document, 'everything', None, preview['previewToken'])
    return preview


def test_export_and_import_carry_every_profile_under_its_username(temp_db, fresh_db, monkeypatch):
    second = _two_profile_source(temp_db)
    issue_device(temp_db, second, 'tablet', name='Tablet', app_id='app.example.player')
    document = config_transfer.export_config(temp_db, '3.0.0')
    assert set(document['listening']['profiles']) == {'owner', 'second-listener'}
    assert document['listening']['profiles']['owner']['progress'][0]['positionSeconds'] == 33.0
    assert document['listening']['profiles']['second-listener']['progress'][0]['positionSeconds'] == 77.0

    preview = _import_document(fresh_db, document, monkeypatch)

    assert preview['skippedUnknownSettings'] == []
    owner, created = fresh_db.first_profile_id(), profile_by_username(fresh_db, 'second-listener')['id']
    assert created != owner
    assert fresh_db.get_listening_progress('example-podcast', 'a1b2c3d4e5f6', profile_id=owner)['positionSeconds'] == 33.0
    assert fresh_db.get_listening_progress('example-podcast', 'a1b2c3d4e5f6', profile_id=created)['positionSeconds'] == 77.0
    assert len(fresh_db.get_listening_up_next(profile_id=created)['items']) == 1
    conn = fresh_db.get_connection()
    assert conn.execute('SELECT listened FROM listening_statistics WHERE profile_id = ?', (created,)).fetchall()[0][0] == 5
    assert conn.execute('SELECT COUNT(*) FROM listening_statistics WHERE profile_id = ?', (owner,)).fetchone()[0] == 0
    assert [r['id'] for r in conn.execute('SELECT id FROM listening_items WHERE profile_id = ?', (created,))] == ['second-item']
    assert conn.execute('SELECT COUNT(*) FROM listening_items WHERE profile_id = ?', (owner,)).fetchone()[0] == 0
    assert fresh_db.listening_library_id(conn, created) != fresh_db.listening_library_id(conn, owner)


def test_an_export_holds_no_device_token_material(temp_db):
    second = _two_profile_source(temp_db)
    issued = issue_device(temp_db, second, 'tablet', name='Tablet', app_id='app.example.player')
    code = temp_db.create_pairing_code(second)
    text = json.dumps(config_transfer.export_config(temp_db, '3.0.0'))
    for secret in (issued['token'], issued['feed_key'], issued['feed_key'].split('.')[0], code['pin'], 'token_hash',
                   'feed_key', 'pin_hash', 'qr_token'):
        assert secret not in text


def test_import_into_an_existing_profile_keeps_the_other_profiles_untouched(temp_db, monkeypatch):
    second = _two_profile_source(temp_db)
    document = config_transfer.export_config(temp_db, '3.0.0')
    document['listening']['profiles']['second-listener']['progress'][0]['positionSeconds'] = 5.0
    document['listening']['profiles']['second-listener']['progress'][0]['changedAt'] = 1_800_000_000_900
    _import_document(temp_db, document, monkeypatch)
    assert temp_db.get_listening_progress(
        'example-podcast', 'a1b2c3d4e5f6', profile_id=second)['positionSeconds'] == 5.0
    assert temp_db.get_listening_progress(
        'example-podcast', 'a1b2c3d4e5f6', profile_id=temp_db.first_profile_id())['positionSeconds'] == 33.0


def test_a_2x_file_imports_into_the_first_profile_only(temp_db, monkeypatch):
    second = _two_profile_source(temp_db)
    document = _legacy_export(temp_db)
    assert 'profiles' not in document['listening']
    document['listening']['progress'][0]['positionSeconds'] = 8.0
    document['listening']['progress'][0]['changedAt'] = 1_800_000_000_900
    preview = _import_document(temp_db, document, monkeypatch)
    assert preview['skippedUnknownSettings'] == []
    assert temp_db.get_listening_progress(
        'example-podcast', 'a1b2c3d4e5f6', profile_id=temp_db.first_profile_id())['positionSeconds'] == 8.0
    assert temp_db.get_listening_progress(
        'example-podcast', 'a1b2c3d4e5f6', profile_id=second)['positionSeconds'] == 77.0
    assert [p['username'] for p in temp_db.list_profiles()] == ['owner', 'second-listener']


def test_a_profile_past_the_profile_limit_is_skipped_and_reported(temp_db, fresh_db, monkeypatch):
    _two_profile_source(temp_db)
    document = config_transfer.export_config(temp_db, '3.0.0')
    document['settings'].pop('client_max_profiles', None)
    fresh_db.set_setting('client_max_profiles', '1')
    preview = _import_document(fresh_db, document, monkeypatch)
    assert preview['skippedUnknownSettings'] == ['listening.profiles.second-listener']
    assert profile_by_username(fresh_db, 'second-listener') is None
    assert fresh_db.get_listening_progress(
        'example-podcast', 'a1b2c3d4e5f6', profile_id=fresh_db.first_profile_id())['positionSeconds'] == 33.0


def test_a_section_with_profiles_and_a_single_profile_block_is_rejected():
    document = _document()
    document['listening'] = {'profiles': {}, 'progress': []}
    with pytest.raises(ConfigTransferError, match='both profiles'):
        config_transfer._validate_document(document)
    document['listening'] = {'profiles': []}
    with pytest.raises(ConfigTransferError, match='listening.profiles'):
        config_transfer._validate_document(document)


def test_a_bad_username_or_section_is_skipped_and_the_rest_imports(temp_db, monkeypatch):
    _listening_db(temp_db)
    good = config_transfer.export_config(temp_db, '3.0.0')['listening']['profiles']['owner']
    document = config_transfer.export_config(temp_db, '3.0.0')
    document['listening'] = {'profiles': {'owner': good, 'Bad Name': good, 'abc': good, 'second-listener': 'x'}}
    preview = config_transfer.build_preview(temp_db, document, 'everything')
    assert preview['skippedUnknownSettings'] == [
        'listening.profiles.Bad Name', 'listening.profiles.abc', 'listening.profiles.second-listener']


def test_skipped_labels_of_a_profile_section_name_the_profile(temp_db):
    _two_profile_source(temp_db)
    document = config_transfer.export_config(temp_db, '3.0.0')
    section = document['listening']['profiles']['second-listener']
    section['progress'] = [{**section['progress'][0], 'slug': 'missing-podcast'}]
    preview = config_transfer.build_preview(temp_db, document, 'everything')
    assert preview['skippedUnknownSettings'] == ['listening.profiles.second-listener.progress[0]']


def test_an_oversize_export_leaves_out_blocks_of_every_profile(temp_db, monkeypatch):
    _two_profile_source(temp_db)
    full = config_transfer.export_config(temp_db, '3.0.0')
    selected = [f['slug'] for f in full['feeds']]
    trimmed = {'profiles': {name: {k: v for k, v in section.items() if k != 'items'} | {'omitted': ['items']}
                            for name, section in full['listening']['profiles'].items()}}
    monkeypatch.setattr(config_transfer, 'MAX_CONFIG_REQUEST_BYTES',
                        config_transfer._envelope_size({**full, 'listening': trimmed}, 'everything', selected) + 50)
    out = config_transfer.export_config(temp_db, '3.0.0')['listening']['profiles']
    assert set(out) == {'owner', 'second-listener'}
    assert all(s['omitted'] == ['items'] and 'items' not in s and 'libraryId' not in s for s in out.values())


def test_ui_preferences_import_merges_over_destination_prefs(temp_db, monkeypatch):
    ui_preferences.update(temp_db, {'theme': 'dark', 'playbackRate': 1.5})
    document = _document()
    document['settings']['ui_preferences'] = {'theme': 'light', 'futureKey': 'x'}
    preview = config_transfer.build_preview(temp_db, document, 'global')
    assert preview['skippedUnknownSettings'] == ['ui_preferences.futureKey']
    monkeypatch.setattr(config_transfer, '_after_feed_commit', lambda *_args: [])
    config_transfer.apply_config(temp_db, document, 'global', None, preview['previewToken'])
    assert ui_preferences.stored(temp_db) == {'theme': 'light', 'playbackRate': 1.5}


def test_surrogate_in_settings_is_rejected_with_400(temp_db):
    document = _document()
    document['settings']['openai_base_url'] = 'https://example.com/\ud800'
    with pytest.raises(ConfigTransferError) as exc:
        config_transfer.build_preview(temp_db, document, 'global')
    assert exc.value.status == 400
