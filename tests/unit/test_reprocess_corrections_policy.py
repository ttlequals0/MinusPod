"""Tests for the global reprocess_corrections_policy setting and delete behavior."""
from contextlib import ExitStack
import json
from unittest.mock import MagicMock, patch

import pytest

from tests.app_bootstrap import bootstrap

bootstrap('reprocess_corrections_policy_test_',
          passphrase='reprocess-corrections-policy-test-pass')

import config_transfer  # noqa: E402
from config_transfer import ConfigTransferError  # noqa: E402
from database.settings import AD_RESET_SETTING_KEYS, SETTINGS_REGISTRY  # noqa: E402
from main_app import app, processing  # noqa: E402
from main_app.pipeline import common, cuts, detect, finalize as finalize_stage, publish, recut, review, signals, transcribe, verify  # noqa: E402
from reprocess_modes import reprocess_corrections_decision  # noqa: E402
from utils.constants import (  # noqa: E402
    REPROCESS_SOURCE_DEGRADED, REPROCESS_SOURCE_JIT, REPROCESS_SOURCE_POLICY,
    REPROCESS_SOURCE_RERENDER, REPROCESS_SOURCE_SB_RECHECK,
)

BASE = '/api/v1/settings'
SEGMENTS = [{'start': 0.0, 'end': 30.0, 'text': 'hello world'}]


@pytest.fixture
def client(preserve_setting):
    preserve_setting('reprocess_corrections_policy')
    app.config['TESTING'] = True
    with app.test_client() as c:
        yield c


def _put(client, value):
    return client.put(
        f'{BASE}/ad-detection',
        data=json.dumps({'reprocessCorrectionsPolicy': value}),
        content_type='application/json',
    )


def test_registry_entry():
    spec = SETTINGS_REGISTRY['reprocess_corrections_policy']
    assert spec.default == 'keep'
    assert spec.seeded
    assert spec.payload_key == 'reprocessCorrectionsPolicy'
    assert 'reprocess_corrections_policy' in AD_RESET_SETTING_KEYS


def test_default_and_options(client):
    body = client.get(BASE).get_json()['reprocessCorrectionsPolicy']
    assert body['value'] == 'keep'
    assert body['options'] == ['keep', 'delete', 'auto']


@pytest.mark.parametrize('value', ['keep', 'delete', 'auto'])
def test_save_round_trips(client, value):
    assert _put(client, value).status_code == 200
    body = client.get(BASE).get_json()['reprocessCorrectionsPolicy']
    assert body['value'] == value
    assert body['isDefault'] is False


@pytest.mark.parametrize('value', ['bad', '', None, 123, ['delete'], 'purge', 'retain'])
def test_invalid_value_is_400(client, value):
    _put(client, 'delete')
    assert _put(client, value).status_code == 400
    assert client.get(BASE).get_json()['reprocessCorrectionsPolicy']['value'] == 'delete'


def test_bulk_reset_restores_keep(client):
    _put(client, 'delete')
    assert client.post(f'{BASE}/ad-detection/reset').status_code == 200
    body = client.get(BASE).get_json()['reprocessCorrectionsPolicy']
    assert body['value'] == 'keep'
    assert body['isDefault'] is True


def test_export_and_import_validation(temp_db):
    temp_db.set_setting('reprocess_corrections_policy', 'delete', is_default=False)
    document = config_transfer.export_config(temp_db, '0.0.0')
    assert document['settings']['reprocess_corrections_policy'] == 'delete'
    document['settings']['reprocess_corrections_policy'] = 'invalid'
    with pytest.raises(ConfigTransferError, match='reprocess_corrections_policy'):
        config_transfer._validate_document(document)
    document['settings']['reprocess_corrections_policy'] = 'keep'
    config_transfer._validate_document(document)


def test_delete_episode_corrections_scopes_types_and_episode(temp_db):
    temp_db.create_podcast('feed-a', 'https://example.com/a.xml', 'Feed A')
    pid = temp_db.get_podcast_row('feed-a')['id']
    pattern_id = temp_db.create_ad_pattern(
        scope='podcast', text_template='buy stuff', sponsor_id=None,
        podcast_id='feed-a', created_from_episode_id='ep1', duration=20.0,
    )
    for ctype in ('confirm', 'boundary_adjustment', 'false_positive', 'create', 'promotion', 'auto_promotion'):
        temp_db.create_pattern_correction(
            correction_type=ctype, pattern_id=pattern_id, episode_id='ep1',
            original_bounds={'start': 10.0, 'end': 30.0},
            corrected_bounds={'start': 12.0, 'end': 28.0} if ctype in ('boundary_adjustment', 'create') else None,
            podcast_id=pid,
        )
    temp_db.create_pattern_correction(
        correction_type='confirm', pattern_id=pattern_id, episode_id='ep2',
        original_bounds={'start': 5.0, 'end': 15.0}, podcast_id=pid,
    )

    deleted = temp_db.delete_episode_corrections(pid, 'ep1')
    assert deleted == 4

    ep1_types = [r['correction_type'] for r in temp_db.get_episode_corrections(pid, 'ep1')]
    assert set(ep1_types) == {'promotion', 'auto_promotion'}
    assert len(temp_db.get_episode_corrections(pid, 'ep2')) == 1
    assert temp_db.get_ad_pattern_by_id(pattern_id) is not None


@pytest.mark.parametrize('policy,has_original,mode,expected_delete,expected_reason', [
    ('auto', True, 'llm', True, 'reprocess_corrections_policy=auto, original audio available'),
    ('auto', False, 'llm', False, 'reprocess_corrections_policy=auto, original audio unavailable'),
    ('delete', False, 'reprocess', True, 'reprocess_corrections_policy=delete'),
    ('keep', True, 'full', False, 'reprocess_corrections_policy=keep'),
    ('delete', True, None, False, ''),
    ('delete', True, 'recut', False, ''),
    ('delete', True, 'streaming', False, ''),
])
def test_reprocess_corrections_decision(policy, has_original, mode, expected_delete, expected_reason):
    db = MagicMock()
    db.get_setting.return_value = policy
    storage = MagicMock()
    storage.get_original_path.return_value.exists.return_value = has_original
    assert reprocess_corrections_decision(db, storage, 'feed-a', 'ep1', mode, None) == (
        expected_delete, expected_reason,
    )


@pytest.mark.parametrize('policy', ['delete', 'auto'])
@pytest.mark.parametrize('source', [
    REPROCESS_SOURCE_DEGRADED, REPROCESS_SOURCE_POLICY, REPROCESS_SOURCE_JIT,
    REPROCESS_SOURCE_SB_RECHECK, REPROCESS_SOURCE_RERENDER,
])
def test_automatic_rerun_source_keeps_corrections(policy, source):
    db = MagicMock()
    db.get_setting.return_value = policy
    storage = MagicMock()
    storage.get_original_path.return_value.exists.return_value = True
    assert reprocess_corrections_decision(db, storage, 'feed-a', 'ep1', 'llm', source) == (False, '')


def _run_process_episode(reprocess_mode, policy, has_original, *, deleted_count=2, user_corrections=None,
                         source=None):
    podcast_row = {'id': 42, 'slug': 'wiring-feed', 'title': 'Wiring Feed',
                   'detection_mode': 'normal', 'passthrough_enabled': 0}
    with ExitStack() as stack:
        p = lambda *a, **k: stack.enter_context(patch.object(*a, **k))  # noqa: E731
        db = p(processing, 'db')
        p(processing, 'status_service')
        storage = p(processing, 'storage')
        audio_processor = p(processing, 'audio_processor')
        p(processing.ad_detector, 'get_model', return_value='test-model')
        p(processing.ad_detector, 'get_verification_model', return_value='test-model')
        p(processing, 'start_episode_token_tracking')
        p(processing, 'get_available_memory_gb', return_value=None)
        p(finalize_stage, 'get_available_memory_gb', return_value=None)
        p(common, 'get_min_cut_confidence', return_value=0.8)
        p(transcribe, '_download_and_transcribe', return_value=('/tmp/wiring.mp3', SEGMENTS))
        p(signals, '_run_differential_fetch', return_value=None)
        p(signals, '_run_audio_analysis', return_value=None)
        p(processing, 'load_positional_prior', return_value=None)
        p(detect, '_detect_ads_first_pass', return_value=([], 0, None))
        p(detect, '_refine_and_validate', return_value=([], []))
        p(review, '_run_ad_reviewer', return_value=([], []))
        p(cuts, '_snap_terminal_starts', return_value=[])
        p(cuts, '_complete_cut_tails', return_value=[])
        local_ap_cls = p(processing, 'AudioProcessor')
        p(recut, 'AudioProcessor', new=local_ap_cls)
        p(verify, '_run_verification_pass', return_value=(0, [], [], [], '/tmp/cut.mp3', 0, True, 0))
        p(publish, '_generate_assets')
        p(finalize_stage, '_finalize_episode')
        p(finalize_stage, '_maybe_fire_low_ad_yield_action')
        p(verify, '_file_corroborated_hold_approvals', return_value=0)
        recut_mock = p(recut, '_recut_episode', return_value=True)
        p(processing.shutil, 'move')
        p(processing.os, 'unlink')
        p(processing.os.path, 'exists', return_value=False)

        db.get_episode.return_value = {'reprocess_mode': reprocess_mode,
                                       'reprocess_requested_at': '2026-01-01T00:00:00Z',
                                       'reprocess_source': source}
        db.get_podcast_by_slug.return_value = podcast_row
        db.get_podcast_row.return_value = podcast_row
        db.get_setting.side_effect = (
            lambda key, default=None: policy if key == 'reprocess_corrections_policy' else 'false'
        )
        db.get_all_settings.return_value = {}
        db.get_transcribed_details_created_at.return_value = None
        db.delete_episode_corrections.return_value = deleted_count
        db.get_false_positive_corrections.return_value = []
        db.get_confirmed_corrections.return_value = []
        if user_corrections is not None:
            p(detect, '_load_user_corrections', return_value=user_corrections)
        audio_processor.get_audio_duration.return_value = 100.0
        local_ap = local_ap_cls.return_value
        local_ap.process_episode.return_value = ('/tmp/cut.mp3', [])
        local_ap.get_audio_duration.return_value = 100.0
        storage.get_episode_path.return_value = '/tmp/final.mp3'
        storage.get_original_path.return_value.exists.return_value = has_original

        processing.process_episode('wiring-feed', 'ep1', 'https://example.com/ep1.mp3')
    return db, recut_mock


@pytest.mark.parametrize('mode', ['llm', 'reprocess', 'full'])
def test_process_episode_deletes_before_loading_corrections(mode):
    order = []
    podcast_row = {'id': 42, 'slug': 'wiring-feed', 'title': 'Wiring Feed',
                   'detection_mode': 'normal', 'passthrough_enabled': 0}
    with ExitStack() as stack:
        p = lambda *a, **k: stack.enter_context(patch.object(*a, **k))  # noqa: E731
        db = p(processing, 'db')
        p(processing, 'status_service')
        storage = p(processing, 'storage')
        audio_processor = p(processing, 'audio_processor')
        p(processing.ad_detector, 'get_model', return_value='test-model')
        p(processing.ad_detector, 'get_verification_model', return_value='test-model')
        p(processing, 'start_episode_token_tracking')
        p(processing, 'get_available_memory_gb', return_value=None)
        p(finalize_stage, 'get_available_memory_gb', return_value=None)
        p(common, 'get_min_cut_confidence', return_value=0.8)
        p(transcribe, '_download_and_transcribe', return_value=('/tmp/wiring.mp3', SEGMENTS))
        p(signals, '_run_differential_fetch', return_value=None)
        p(signals, '_run_audio_analysis', return_value=None)
        p(processing, 'load_positional_prior', return_value=None)
        p(detect, '_detect_ads_first_pass', return_value=([], 0, None))
        p(detect, '_refine_and_validate', return_value=([], []))
        p(review, '_run_ad_reviewer', return_value=([], []))
        p(cuts, '_snap_terminal_starts', return_value=[])
        p(cuts, '_complete_cut_tails', return_value=[])
        local_ap_cls = p(processing, 'AudioProcessor')
        p(recut, 'AudioProcessor', new=local_ap_cls)
        p(verify, '_run_verification_pass', return_value=(0, [], [], [], '/tmp/cut.mp3', 0, True, 0))
        p(publish, '_generate_assets')
        p(finalize_stage, '_finalize_episode')
        p(finalize_stage, '_maybe_fire_low_ad_yield_action')
        p(verify, '_file_corroborated_hold_approvals', return_value=0)
        p(recut, '_recut_episode', return_value=True)
        p(processing.shutil, 'move')
        p(processing.os, 'unlink')
        p(processing.os.path, 'exists', return_value=False)

        db.get_episode.return_value = {'reprocess_mode': mode,
                                       'reprocess_requested_at': '2026-01-01T00:00:00Z'}
        db.get_podcast_by_slug.return_value = podcast_row
        db.get_podcast_row.return_value = podcast_row
        db.get_setting.side_effect = (
            lambda key, default=None: 'auto' if key == 'reprocess_corrections_policy' else 'false'
        )
        db.get_all_settings.return_value = {}
        db.get_transcribed_details_created_at.return_value = None
        db.delete_episode_corrections.side_effect = lambda pid, eid: (order.append(('delete', pid, eid)), 2)[1]
        p(detect, '_load_user_corrections',
          side_effect=lambda *a, **k: (order.append(('load',)), ([], []))[1])
        audio_processor.get_audio_duration.return_value = 100.0
        local_ap = local_ap_cls.return_value
        local_ap.process_episode.return_value = ('/tmp/cut.mp3', [])
        local_ap.get_audio_duration.return_value = 100.0
        storage.get_episode_path.return_value = '/tmp/final.mp3'
        storage.get_original_path.return_value.exists.return_value = True

        processing.process_episode('wiring-feed', 'ep1', 'https://example.com/ep1.mp3')

    assert order == [('delete', 42, 'ep1'), ('load',)]


def test_process_episode_keeps_when_policy_keep_or_original_missing():
    db, _ = _run_process_episode('llm', 'keep', True)
    db.delete_episode_corrections.assert_not_called()

    db, _ = _run_process_episode('llm', 'auto', False)
    db.delete_episode_corrections.assert_not_called()


@pytest.mark.parametrize('policy', ['delete', 'auto'])
@pytest.mark.parametrize('source', [REPROCESS_SOURCE_DEGRADED, REPROCESS_SOURCE_POLICY])
def test_process_episode_keeps_corrections_on_automatic_rerun(policy, source):
    db, _ = _run_process_episode('llm', policy, True, source=source)
    db.delete_episode_corrections.assert_not_called()


@pytest.mark.parametrize('policy', ['delete', 'auto'])
def test_process_episode_deletes_on_user_requested_rerun(policy):
    db, _ = _run_process_episode('llm', policy, True, source=None)
    db.delete_episode_corrections.assert_called_once_with(42, 'ep1')


def test_process_episode_never_deletes_on_recut():
    db, recut_mock = _run_process_episode('recut', 'delete', True)
    recut_mock.assert_called_once()
    db.delete_episode_corrections.assert_not_called()


def test_process_episode_logs_why_corrections_deleted_or_kept(caplog):
    fp = {'start': 10.0, 'end': 20.0}
    confirm = {'start': 30.0, 'end': 45.0, 'correction_type': 'confirm'}
    auto_confirm = {'start': 50.0, 'end': 60.0, 'correction_type': 'confirm', 'auto_filed': True}

    with caplog.at_level('INFO', logger='podcast.audio'):
        caplog.clear()
        _run_process_episode('llm', 'auto', True, deleted_count=2)
        assert (
            '[wiring-feed:ep1] Deleted 2 prior episode correction(s) before llm detection '
            '(reprocess_corrections_policy=auto, original audio available; '
            'configure under Settings > General > Global defaults)'
        ) in caplog.messages

        caplog.clear()
        _run_process_episode('llm', 'auto', False, user_corrections=([fp], [confirm, auto_confirm]))
        assert (
            '[wiring-feed:ep1] Keeping 2 prior episode correction(s) for llm detection '
            '(reprocess_corrections_policy=auto, original audio unavailable; '
            'configure under Settings > General > Global defaults)'
        ) in caplog.messages

        caplog.clear()
        _run_process_episode('llm', 'keep', True, user_corrections=([fp], []))
        assert (
            '[wiring-feed:ep1] Keeping 1 prior episode correction(s) for llm detection '
            '(reprocess_corrections_policy=keep; '
            'configure under Settings > General > Global defaults)'
        ) in caplog.messages

        caplog.clear()
        _run_process_episode('llm', 'auto', True, deleted_count=0)
        _run_process_episode('llm', 'keep', True, user_corrections=([], [auto_confirm]))
        assert not any('prior episode correction(s)' in m for m in caplog.messages)
