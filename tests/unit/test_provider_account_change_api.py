"""Provider-account lifecycle API: the affected-runs preflight and what a
save does to runs frozen against the account it replaces (F01).
"""
import json
from pathlib import Path
from unittest.mock import patch

import pytest
from jsonschema import Draft202012Validator

from tests.app_bootstrap import bootstrap

bootstrap('provider_account_api_test_', passphrase='provider-account-test-pass')

from main_app import app  # noqa: E402
from api import get_database  # noqa: E402
from llm_client import invalidate_provider_cache  # noqa: E402
from config import ModelNotConfiguredError  # noqa: E402
from llm_route import account_identity, resolve_route  # noqa: E402
from tests.integration.openapi_conformance import _spec, assert_response_conforms  # noqa: E402

OLD_BASE = 'https://old.example/v1'
NEW_BASE = 'https://new.example/v1'


@pytest.fixture(autouse=True)
def _no_background_probes(monkeypatch):
    """A changed account re-probes in a thread that would dial the placeholder hosts and outlive the test."""
    monkeypatch.setattr('api.settings.provider_phases._reprobe_primary', lambda: None)
    monkeypatch.setattr('api.settings.provider_phases.probe_secondary_provider_formats', lambda: None)


@pytest.fixture
def client():
    app.config['TESTING'] = True
    with app.test_client() as c:
        yield c


@pytest.fixture
def openai_primary(monkeypatch):
    """Primary slot on openai-compatible at OLD_BASE, with one active run
    frozen against that account."""
    for var in ('OPENAI_BASE_URL', 'OPENAI_API_KEY', 'LLM_PROVIDER'):
        monkeypatch.delenv(var, raising=False)
    db = get_database()
    saved = {key: db.get_setting(key)
             for key in ('llm_provider', 'openai_base_url', 'openai_api_key')}
    db.set_setting('llm_provider', 'openai-compatible', is_default=False)
    db.set_setting('openai_base_url', OLD_BASE, is_default=False)
    invalidate_provider_cache()
    conn = db.get_connection()
    conn.execute("INSERT OR IGNORE INTO podcasts (slug, title, source_url) "
                 "VALUES ('account-change-feed', 'The Daily Tech Show', 'https://example.com/f')")
    podcast_id = conn.execute(
        "SELECT id FROM podcasts WHERE slug = 'account-change-feed'").fetchone()['id']
    snapshot = {'detection': {
        'provider_key': 'openai-compatible', 'configured_model': 'm',
        'base_url': OLD_BASE, 'credential_slot': 'primary',
        'account_id': account_identity('openai-compatible', OLD_BASE)}}
    conn.execute(
        "INSERT INTO processing_runs (run_id, podcast_id, episode_id, owner_pid, "
        "state, route_snapshot_json) VALUES ('run-1', ?, 'a1b2c3d4e5f6', 1, "
        "'running', ?)", (podcast_id, json.dumps(snapshot)))
    conn.commit()
    yield db
    conn.execute("DELETE FROM processing_runs WHERE run_id = 'run-1'")
    conn.commit()
    db.delete_podcast('account-change-feed')
    for key, value in saved.items():
        if value is None:
            db.clear_setting(key)
        else:
            db.set_setting(key, value, is_default=False)
    invalidate_provider_cache()


@pytest.fixture
def primary_stage_models(openai_primary):
    db = openai_primary
    keys = (
        'claude_model', 'verification_model', 'chapters_model', 'review_model',
        'pattern_cleanup_model', 'detection_provider', 'verification_provider',
        'chapters_provider', 'review_provider', 'pattern_cleanup_provider',
        'secondary_provider_enabled', 'secondary_provider', 'secondary_provider_base_url',
    )
    conn = db.get_connection()
    saved = {
        key: conn.execute(
            'SELECT value, is_default FROM settings WHERE key = ?', (key,)).fetchone()
        for key in keys
    }
    for key, value in {
        'claude_model': 'detection-model',
        'verification_model': 'verification-model',
        'chapters_model': 'chapters-model',
        'review_model': 'review-model',
        'pattern_cleanup_model': 'cleanup-model',
        'detection_provider': 'primary',
        'verification_provider': 'secondary',
        'chapters_provider': 'primary',
        'review_provider': 'primary',
        'pattern_cleanup_provider': 'primary',
        'secondary_provider_enabled': 'true',
        'secondary_provider': 'openai-compatible',
        'secondary_provider_base_url': 'https://secondary.example/v1',
    }.items():
        db.set_setting(key, value, is_default=False)
    yield db
    for key, row in saved.items():
        if row is None:
            db.clear_setting(key)
        else:
            db.set_setting(key, row['value'], is_default=bool(row['is_default']))


class TestAffectedRunsPreflight:
    def test_lists_runs_bound_to_the_slots_current_account(self, client, openai_primary):
        r = client.get('/api/v1/settings/providers/primary/affected-runs')
        assert r.status_code == 200
        body = r.get_json()
        assert body['slot'] == 'primary'
        assert body['accountId'] == account_identity('openai-compatible', OLD_BASE)
        assert body['affectedRuns']['count'] == 1
        run = body['affectedRuns']['runs'][0]
        assert run['runId'] == 'run-1'
        assert run['slug'] == 'account-change-feed'
        assert run['episodeId'] == 'a1b2c3d4e5f6'
        assert run['state'] == 'running'
        assert run['phases'] == ['detection']

    def test_other_slot_does_not_claim_the_run(self, client, openai_primary):
        r = client.get('/api/v1/settings/providers/secondary/affected-runs')
        assert r.status_code == 200
        assert r.get_json()['affectedRuns']['count'] == 0

    def test_unknown_slot_is_404(self, client, openai_primary):
        assert client.get(
            '/api/v1/settings/providers/tertiary/affected-runs').status_code == 404


def _persisted_snapshot(db, run_id='run-1'):
    row = db.get_connection().execute(
        "SELECT route_snapshot_json FROM processing_runs WHERE run_id = ?",
        (run_id,)).fetchone()
    return row['route_snapshot_json']


class TestSaveReportsAndResolvesAffectedRuns:
    def test_endpoint_and_key_change_requeues_by_default(self, client, openai_primary):
        r = client.put('/api/v1/settings/providers/openai',
                       json={'apiKey': 'sk-new-account-key', 'baseUrl': NEW_BASE})
        assert r.status_code == 200
        body = r.get_json()
        assert body['accountChanged'] is True
        assert body['affectedRuns']['action'] == 'requeue'
        assert body['affectedRuns']['count'] == 1
        assert body['affectedRuns']['runs'][0]['runId'] == 'run-1'
        # The frozen routes are gone, so a resumed run re-resolves them.
        assert _persisted_snapshot(openai_primary) is None

    def test_cancel_action_requests_cancellation(self, client, openai_primary):
        with patch('account_switch.request_cancellation') as cancel:
            r = client.put('/api/v1/settings/providers/openai',
                           json={'baseUrl': NEW_BASE, 'affectedRunsAction': 'cancel'})
        assert r.status_code == 200
        assert r.get_json()['affectedRuns']['action'] == 'cancel'
        cancel.assert_called_once_with('account-change-feed', 'a1b2c3d4e5f6', expected_run_id='run-1')
        assert _persisted_snapshot(openai_primary) is None

    def test_a_run_that_ended_before_the_cancel_is_not_counted(self, client, openai_primary):
        with patch('account_switch.request_cancellation', return_value=None):
            r = client.put('/api/v1/settings/providers/openai',
                           json={'baseUrl': NEW_BASE, 'affectedRunsAction': 'cancel'})
        affected = r.get_json()['affectedRuns']
        assert affected['cancelled'] == 0 and affected['requeued'] == 1
        assert affected['action'] == 'cancel'
        assert affected['runs'][0]['action'] == 'requeue'

    def test_cancel_does_not_reach_a_replacement_run(self, client, openai_primary, monkeypatch):
        from main_app.pipeline import admission
        from processing_queue import ProcessingQueue

        conn = openai_primary.get_connection()
        clear_snapshot = admission.clear_route_snapshot
        replacement = None

        def restart_after_snapshot_clear(run_id):
            nonlocal replacement
            clear_snapshot(run_id)
            conn.execute("UPDATE processing_runs SET state = 'finished' WHERE run_id = ?", (run_id,))
            conn.commit()
            replacement = ProcessingQueue().acquire('account-change-feed', 'a1b2c3d4e5f6')
            assert replacement

        monkeypatch.setattr(admission, 'clear_route_snapshot', restart_after_snapshot_clear)
        try:
            response = client.put('/api/v1/settings/ad-detection', json={
                'openaiBaseUrl': NEW_BASE, 'affectedRunsAction': 'cancel',
                'affectedRunsCancelIds': ['run-1'],
            })
            assert response.status_code == 200
            assert ProcessingQueue().poll(replacement) == 'running'
            assert response.get_json()['affectedRuns']['cancelled'] == 0
        finally:
            conn.execute('DELETE FROM processing_runs WHERE run_id = ?', (replacement,))
            conn.commit()

    def test_same_account_key_rotation_reports_no_change(self, client, openai_primary):
        r = client.put('/api/v1/settings/providers/openai',
                       json={'apiKey': 'sk-rotated-same-account'})
        assert r.status_code == 200
        body = r.get_json()
        assert 'accountChanged' not in body
        assert 'affectedRuns' not in body
        assert _persisted_snapshot(openai_primary) is not None

    def test_key_only_rotation_preserves_primary_and_secondary_models(
            self, client, primary_stage_models):
        db = primary_stage_models

        r = client.put('/api/v1/settings/providers/openai',
                       json={'apiKey': 'sk-rotated-same-account'})

        assert r.status_code == 200
        assert db.get_setting('claude_model') == 'detection-model'
        assert db.get_setting('verification_model') == 'verification-model'
        assert db.get_setting('chapters_model') == 'chapters-model'
        assert db.get_setting('review_model') == 'review-model'
        assert db.get_setting('pattern_cleanup_model') == 'cleanup-model'

    def test_endpoint_change_clears_models_bound_to_primary_only(
            self, client, primary_stage_models):
        db = primary_stage_models
        with patch('api.settings.ad_detection.trigger_reviewer_calibration'):
            r = client.put('/api/v1/settings/providers/openai', json={
                'apiKey': 'sk-new-account-key', 'baseUrl': NEW_BASE,
            })

        assert r.status_code == 200
        assert r.get_json()['accountChanged'] is True
        assert db.get_secret('openai_api_key') == 'sk-new-account-key'
        assert db.get_setting('claude_model') == ''
        assert db.get_setting('verification_model') == 'verification-model'
        assert db.get_setting('chapters_model') == ''
        assert db.get_setting('review_model') == ''
        assert db.get_setting('pattern_cleanup_model') == ''

    def test_endpoint_change_preserves_review_inheritance_sentinel(
            self, client, primary_stage_models):
        db = primary_stage_models
        db.set_setting('review_model', 'same_as_pass', is_default=False)
        with patch('api.settings.ad_detection.trigger_reviewer_calibration'):
            r = client.put('/api/v1/settings/providers/openai', json={'baseUrl': NEW_BASE})

        assert r.status_code == 200
        assert db.get_setting('claude_model') == ''
        assert db.get_setting('review_model') == 'same_as_pass'

    def test_endpoint_change_preserves_inherited_cleanup_model_row(
            self, client, primary_stage_models):
        db = primary_stage_models
        db.clear_setting('pattern_cleanup_model')
        with patch('api.settings.ad_detection.trigger_reviewer_calibration'):
            r = client.put('/api/v1/settings/providers/openai',
                           json={'baseUrl': NEW_BASE})

        assert r.status_code == 200
        assert db.get_setting('pattern_cleanup_model') is None

    def test_mixed_slot_route_does_not_reuse_secondary_model_after_primary_change(
            self, client, primary_stage_models):
        db = primary_stage_models
        db.set_setting('detection_provider', 'secondary', is_default=False)
        db.set_setting('claude_model', 'secondary-detection-model', is_default=False)
        db.set_setting('chapters_provider', 'primary', is_default=False)
        db.set_setting('chapters_model', 'primary-chapter-model', is_default=False)
        with patch('api.settings.ad_detection.trigger_reviewer_calibration'):
            r = client.put('/api/v1/settings/providers/openai',
                           json={'baseUrl': NEW_BASE})

        assert r.status_code == 200
        assert db.get_setting('claude_model') == 'secondary-detection-model'
        assert db.get_setting('chapters_model') == ''
        assert db.get_setting('pattern_cleanup_model') == ''
        with pytest.raises(ModelNotConfiguredError, match='chapters_model'):
            resolve_route('chapters')
        with pytest.raises(ModelNotConfiguredError, match='pattern_cleanup_model'):
            resolve_route('pattern_cleanup')

    def test_delete_endpoint_clears_models_bound_to_primary(self, client, primary_stage_models):
        db = primary_stage_models
        with patch('api.settings.ad_detection.trigger_reviewer_calibration'):
            r = client.delete('/api/v1/settings/providers/openai')

        assert r.status_code == 200
        assert r.get_json()['accountChanged'] is True
        assert db.get_setting('openai_base_url') == ''
        assert db.get_secret('openai_api_key') is None
        assert db.get_setting('claude_model') == ''
        assert db.get_setting('verification_model') == 'verification-model'
        assert db.get_setting('chapters_model') == ''
        assert db.get_setting('review_model') == ''
        assert db.get_setting('pattern_cleanup_model') == ''

    def test_unknown_action_is_rejected(self, client, openai_primary):
        r = client.put('/api/v1/settings/providers/openai',
                       json={'baseUrl': NEW_BASE, 'affectedRunsAction': 'drain'})
        assert r.status_code == 400
        assert _persisted_snapshot(openai_primary) is not None


SECONDARY_OLD = 'https://secondary-old.example/v1'
SECONDARY_NEW = 'https://secondary-new.example/v1'


@pytest.fixture
def secondary_run(openai_primary):
    """A second active run frozen against the secondary slot's account."""
    db = openai_primary
    saved = {key: db.get_setting(key) for key in (
        'secondary_provider_enabled', 'secondary_provider', 'secondary_provider_base_url')}
    db.set_setting('secondary_provider_enabled', 'true', is_default=False)
    db.set_setting('secondary_provider', 'openai-compatible', is_default=False)
    db.set_setting('secondary_provider_base_url', SECONDARY_OLD, is_default=False)
    invalidate_provider_cache()
    conn = db.get_connection()
    podcast_id = conn.execute(
        "SELECT id FROM podcasts WHERE slug = 'account-change-feed'").fetchone()['id']
    snapshot = {'verification': {
        'provider_key': 'openai-compatible', 'configured_model': 'm',
        'base_url': SECONDARY_OLD, 'credential_slot': 'secondary',
        'account_id': account_identity('openai-compatible', SECONDARY_OLD)}}
    conn.execute(
        "INSERT INTO processing_runs (run_id, podcast_id, episode_id, owner_pid, "
        "state, route_snapshot_json) VALUES ('run-2', ?, 'b2c3d4e5f6a1', 1, "
        "'running', ?)", (podcast_id, json.dumps(snapshot)))
    conn.commit()
    yield db
    conn.execute("DELETE FROM processing_runs WHERE run_id = 'run-2'")
    conn.commit()
    for key, value in saved.items():
        if value is None:
            db.clear_setting(key)
        else:
            db.set_setting(key, value, is_default=False)
    invalidate_provider_cache()


class TestAdDetectionSaveAppliesAffectedRunsAction:
    """The Settings page saves endpoint changes through PUT /settings/ad-detection."""

    def test_cancel_cancels_runs_on_the_old_primary_account(self, client, openai_primary):
        with patch('account_switch.request_cancellation') as cancel:
            r = client.put('/api/v1/settings/ad-detection',
                           json={'openaiBaseUrl': NEW_BASE, 'affectedRunsAction': 'cancel'})
        assert r.status_code == 200
        body = r.get_json()
        assert body['accountChanged'] is True
        assert body['affectedRuns']['action'] == 'cancel'
        assert body['affectedRuns']['count'] == 1
        cancel.assert_called_once_with('account-change-feed', 'a1b2c3d4e5f6', expected_run_id='run-1')
        assert _persisted_snapshot(openai_primary) is None

    def test_requeue_detaches_without_cancelling(self, client, openai_primary):
        with patch('account_switch.request_cancellation') as cancel:
            r = client.put('/api/v1/settings/ad-detection',
                           json={'openaiBaseUrl': NEW_BASE, 'affectedRunsAction': 'requeue'})
        assert r.status_code == 200
        assert r.get_json()['affectedRuns']['action'] == 'requeue'
        cancel.assert_not_called()
        assert _persisted_snapshot(openai_primary) is None

    def test_absent_field_requeues_like_the_provider_route(self, client, openai_primary):
        with patch('account_switch.request_cancellation') as cancel:
            r = client.put('/api/v1/settings/ad-detection', json={'openaiBaseUrl': NEW_BASE})
        assert r.status_code == 200
        assert r.get_json()['affectedRuns']['action'] == 'requeue'
        cancel.assert_not_called()
        assert _persisted_snapshot(openai_primary) is None

    def test_invalid_action_is_rejected_and_persists_nothing(self, client, openai_primary):
        r = client.put('/api/v1/settings/ad-detection',
                       json={'openaiBaseUrl': NEW_BASE, 'affectedRunsAction': 'drain'})
        assert r.status_code == 400
        assert 'affectedRunsAction' in r.get_json()['error']
        assert openai_primary.get_setting('openai_base_url') == OLD_BASE
        assert _persisted_snapshot(openai_primary) is not None

    def test_secondary_endpoint_change_cancels_secondary_runs_only(
            self, client, secondary_run):
        with patch('account_switch.request_cancellation') as cancel:
            r = client.put('/api/v1/settings/ad-detection', json={
                'secondaryProviderBaseUrl': SECONDARY_NEW, 'affectedRunsAction': 'cancel'})
        assert r.status_code == 200
        assert r.get_json()['affectedRuns']['count'] == 1
        cancel.assert_called_once_with('account-change-feed', 'b2c3d4e5f6a1', expected_run_id='run-2')
        assert _persisted_snapshot(secondary_run, 'run-2') is None
        assert _persisted_snapshot(secondary_run, 'run-1') is not None

    def test_primary_selection_change_moves_no_run(self, client, openai_primary):
        with patch('account_switch.request_cancellation') as cancel, \
                patch('api.settings.ad_detection.trigger_reviewer_calibration'):
            r = client.put('/api/v1/settings/ad-detection',
                           json={'llmProvider': 'anthropic', 'affectedRunsAction': 'cancel'})
        assert r.status_code == 200
        body = r.get_json()
        assert 'accountChanged' not in body
        assert 'affectedRuns' not in body
        cancel.assert_not_called()
        assert _persisted_snapshot(openai_primary) is not None

    def test_save_with_no_account_change_leaves_runs_alone(self, client, openai_primary):
        with patch('account_switch.request_cancellation') as cancel:
            r = client.put('/api/v1/settings/ad-detection',
                           json={'openaiBaseUrl': OLD_BASE, 'affectedRunsAction': 'cancel'})
        assert r.status_code == 200
        assert 'affectedRuns' not in r.get_json()
        cancel.assert_not_called()
        assert _persisted_snapshot(openai_primary) is not None


@pytest.fixture
def sibling_runs(openai_primary):
    """Two ollama runs frozen on the same endpoint setting the openai-compatible run uses."""
    db = openai_primary
    conn = db.get_connection()
    podcast_id = conn.execute(
        "SELECT id FROM podcasts WHERE slug = 'account-change-feed'").fetchone()['id']
    conn.execute("UPDATE podcasts SET title = 'The Daily Tech Show' WHERE id = ?", (podcast_id,))
    conn.execute(
        "INSERT INTO episodes (podcast_id, episode_id, original_url, title) "
        "VALUES (?, 'a1b2c3d4e5f6', 'https://example.com/e.mp3', 'Episode 12')", (podcast_id,))
    for run_id, episode in (('run-o1', 'c3d4e5f6a1b2'), ('run-o2', 'd4e5f6a1b2c3')):
        snapshot = {'detection': {
            'provider_key': 'ollama', 'configured_model': 'm', 'base_url': OLD_BASE,
            'credential_slot': 'primary', 'account_id': account_identity('ollama', OLD_BASE)}}
        conn.execute(
            "INSERT INTO processing_runs (run_id, podcast_id, episode_id, owner_pid, "
            "state, route_snapshot_json) VALUES (?, ?, ?, 1, 'running', ?)",
            (run_id, podcast_id, episode, json.dumps(snapshot)))
    conn.commit()
    yield db
    conn.execute("DELETE FROM processing_runs WHERE run_id IN ('run-o1', 'run-o2')")
    conn.execute("DELETE FROM episodes WHERE podcast_id = ?", (podcast_id,))
    conn.commit()


class TestPreflightMatchesTheSave:
    """The list the page shows and the set a save acts on come from one definition."""

    def test_preflight_lists_sibling_type_runs_with_titles_and_provider(
            self, client, sibling_runs):
        r = client.get('/api/v1/settings/providers/primary/affected-runs',
                       query_string={'openaiBaseUrl': NEW_BASE})
        assert r.status_code == 200
        runs = r.get_json()['affectedRuns']['runs']
        assert {run['runId'] for run in runs} == {'run-1', 'run-o1', 'run-o2'}
        by_id = {run['runId']: run for run in runs}
        assert by_id['run-1']['provider'] == 'openai-compatible'
        assert by_id['run-o1']['provider'] == 'ollama'
        assert by_id['run-1']['title'] == 'Episode 12'
        assert by_id['run-1']['podcastTitle'] == 'The Daily Tech Show'
        assert by_id['run-o1']['title'] == 'c3d4e5f6a1b2'

    def test_save_with_cancel_acts_on_exactly_the_listed_runs(self, client, sibling_runs):
        listed = {
            (run['slug'], run['episodeId']) for run in client.get(
                '/api/v1/settings/providers/primary/affected-runs',
                query_string={'openaiBaseUrl': NEW_BASE}).get_json()['affectedRuns']['runs']}
        with patch('account_switch.request_cancellation') as cancel:
            r = client.put('/api/v1/settings/ad-detection',
                           json={'openaiBaseUrl': NEW_BASE, 'affectedRunsAction': 'cancel'})
        assert r.status_code == 200
        assert len(listed) == 3
        assert {call.args for call in cancel.call_args_list} == listed
        assert r.get_json()['affectedRuns']['count'] == 3

    def test_provider_route_acts_on_the_same_set(self, client, sibling_runs):
        with patch('account_switch.request_cancellation') as cancel:
            r = client.put('/api/v1/settings/providers/openai',
                           json={'baseUrl': NEW_BASE, 'affectedRunsAction': 'cancel'})
        assert r.status_code == 200
        assert cancel.call_count == 3

    def test_unchanged_pending_endpoint_lists_nothing(self, client, sibling_runs):
        r = client.get('/api/v1/settings/providers/primary/affected-runs',
                       query_string={'openaiBaseUrl': OLD_BASE})
        assert r.get_json()['affectedRuns']['count'] == 0

    def test_secondary_pending_endpoint_lists_only_secondary_runs(self, client, secondary_run):
        r = client.get('/api/v1/settings/providers/secondary/affected-runs',
                       query_string={'secondaryProviderBaseUrl': SECONDARY_NEW})
        assert [run['runId'] for run in r.get_json()['affectedRuns']['runs']] == ['run-2']
        r = client.get('/api/v1/settings/providers/primary/affected-runs',
                       query_string={'secondaryProviderBaseUrl': SECONDARY_NEW})
        assert r.get_json()['affectedRuns']['count'] == 0


def _insert_run(db, run_id, episode_id, routes):
    conn = db.get_connection()
    podcast_id = conn.execute(
        "SELECT id FROM podcasts WHERE slug = 'account-change-feed'").fetchone()['id']
    conn.execute(
        "INSERT INTO processing_runs (run_id, podcast_id, episode_id, owner_pid, "
        "state, route_snapshot_json) VALUES (?, ?, ?, 1, 'running', ?)",
        (run_id, podcast_id, episode_id, json.dumps(routes)))
    conn.commit()


def _route(slot, provider, base):
    return {'provider_key': provider, 'configured_model': 'm', 'base_url': base,
            'credential_slot': slot, 'account_id': account_identity(provider, base)}


class TestCancelReachesOnlyTheListedRuns:
    def test_a_run_that_started_after_the_list_was_shown_is_requeued(self, client, sibling_runs):
        listed = [run['runId'] for run in client.get(
            '/api/v1/settings/providers/primary/affected-runs',
            query_string={'openaiBaseUrl': NEW_BASE}).get_json()['affectedRuns']['runs']]
        assert len(listed) == 3
        _insert_run(sibling_runs, 'run-late', 'e5f6a1b2c3d4',
                    {'detection': _route('primary', 'openai-compatible', OLD_BASE)})
        try:
            with patch('account_switch.request_cancellation') as cancel:
                r = client.put('/api/v1/settings/ad-detection', json={
                    'openaiBaseUrl': NEW_BASE, 'affectedRunsAction': 'cancel',
                    'affectedRunsCancelIds': listed})
            assert r.status_code == 200
            assert cancel.call_count == 3
            affected = r.get_json()['affectedRuns']
            assert (affected['count'], affected['cancelled'], affected['requeued']) == (4, 3, 1)
            actions = {run['runId']: run['action'] for run in affected['runs']}
            assert actions['run-late'] == 'requeue'
            assert _persisted_snapshot(sibling_runs, 'run-late') is None
        finally:
            sibling_runs.get_connection().execute("DELETE FROM processing_runs WHERE run_id = 'run-late'")
            sibling_runs.get_connection().commit()

    def test_ids_of_runs_that_finished_are_ignored(self, client, openai_primary):
        with patch('account_switch.request_cancellation') as cancel:
            r = client.put('/api/v1/settings/ad-detection', json={
                'openaiBaseUrl': NEW_BASE, 'affectedRunsAction': 'cancel',
                'affectedRunsCancelIds': ['run-1', 'run-gone']})
        assert r.status_code == 200
        assert cancel.call_count == 1
        assert r.get_json()['affectedRuns']['cancelled'] == 1

    def test_an_empty_list_cancels_nothing(self, client, openai_primary):
        with patch('account_switch.request_cancellation') as cancel:
            r = client.put('/api/v1/settings/ad-detection', json={
                'openaiBaseUrl': NEW_BASE, 'affectedRunsAction': 'cancel', 'affectedRunsCancelIds': []})
        assert r.status_code == 200
        cancel.assert_not_called()
        assert r.get_json()['affectedRuns']['action'] == 'cancel'

    def test_a_run_bound_to_both_slots_is_cancelled_when_listed_in_either(self, client, secondary_run):
        _insert_run(secondary_run, 'run-both', 'f6a1b2c3d4e5', {
            'detection': _route('primary', 'openai-compatible', OLD_BASE),
            'verification': _route('secondary', 'openai-compatible', SECONDARY_OLD)})
        try:
            with patch('account_switch.request_cancellation') as cancel:
                r = client.put('/api/v1/settings/ad-detection', json={
                    'openaiBaseUrl': NEW_BASE, 'secondaryProviderBaseUrl': SECONDARY_NEW,
                    'affectedRunsAction': 'cancel', 'affectedRunsCancelIds': ['run-both']})
            assert r.status_code == 200
            cancel.assert_called_once_with('account-change-feed', 'f6a1b2c3d4e5', expected_run_id='run-both')
            actions = {run['runId']: run['action'] for run in r.get_json()['affectedRuns']['runs']}
            assert actions == {'run-1': 'requeue', 'run-2': 'requeue', 'run-both': 'cancel'}
        finally:
            secondary_run.get_connection().execute("DELETE FROM processing_runs WHERE run_id = 'run-both'")
            secondary_run.get_connection().commit()

    def test_action_without_ids_cancels_every_stranded_run(self, client, sibling_runs):
        with patch('account_switch.request_cancellation') as cancel:
            r = client.put('/api/v1/settings/ad-detection',
                           json={'openaiBaseUrl': NEW_BASE, 'affectedRunsAction': 'cancel'})
        assert r.status_code == 200
        assert cancel.call_count == 3

    @pytest.mark.parametrize('ids', ['run-1', [1, 2], [['run-1']], {'run-1': True}])
    def test_invalid_ids_are_rejected_and_persist_nothing(self, client, openai_primary, ids):
        r = client.put('/api/v1/settings/ad-detection', json={
            'openaiBaseUrl': NEW_BASE, 'affectedRunsAction': 'cancel', 'affectedRunsCancelIds': ids})
        assert r.status_code == 400
        assert 'affectedRunsCancelIds' in r.get_json()['error']
        assert openai_primary.get_setting('openai_base_url') == OLD_BASE
        assert _persisted_snapshot(openai_primary) is not None


class TestNonObjectBodies:
    @pytest.mark.parametrize('method,path', [
        ('put', '/api/v1/settings/providers/openai'),
        ('delete', '/api/v1/settings/providers/openai'),
        ('put', '/api/v1/settings/ad-detection'),
    ])
    def test_a_json_array_body_is_a_400(self, client, openai_primary, method, path):
        r = getattr(client, method)(path, json=['affectedRunsAction'])
        assert r.status_code == 400
        assert _persisted_snapshot(openai_primary) is not None


class TestPreflightAcceptsTheSaveNames:
    def test_provider_b_aliases_match_the_canonical_names(self, client, secondary_run):
        canonical = client.get('/api/v1/settings/providers/secondary/affected-runs',
                               query_string={'secondaryProviderBaseUrl': SECONDARY_NEW})
        alias = client.get('/api/v1/settings/providers/b/affected-runs',
                           query_string={'providerBBaseUrl': SECONDARY_NEW})
        assert alias.get_json()['affectedRuns']['count'] == 1
        assert alias.get_json()['affectedRuns'] == canonical.get_json()['affectedRuns']

    def test_runs_left_on_an_unselected_types_endpoint_are_listed(self, client, openai_primary):
        openai_primary.set_setting('llm_provider', 'anthropic', is_default=False)
        invalidate_provider_cache()
        r = client.get('/api/v1/settings/providers/primary/affected-runs',
                       query_string={'openaiBaseUrl': NEW_BASE})
        assert [run['runId'] for run in r.get_json()['affectedRuns']['runs']] == ['run-1']
        with patch('account_switch.request_cancellation') as cancel:
            saved = client.put('/api/v1/settings/ad-detection', json={'openaiBaseUrl': NEW_BASE})
        assert saved.get_json()['affectedRuns']['requeued'] == 1
        cancel.assert_not_called()


class TestRejectedSaveCancelsNothing:
    def test_validation_failure_on_another_field_cancels_nothing(self, client, openai_primary):
        with patch('account_switch.request_cancellation') as cancel:
            r = client.put('/api/v1/settings/ad-detection', json={
                'openaiBaseUrl': NEW_BASE, 'affectedRunsAction': 'cancel',
                'fingerprintMatchStrictness': 5})
        assert r.status_code == 400
        cancel.assert_not_called()
        assert openai_primary.get_setting('openai_base_url') == OLD_BASE
        assert _persisted_snapshot(openai_primary) is not None


class TestOpenApiConformance:
    def test_ad_detection_save_that_moves_an_account(self, client, sibling_runs):
        r = client.put('/api/v1/settings/ad-detection',
                       json={'openaiBaseUrl': NEW_BASE, 'affectedRunsAction': 'cancel'})
        assert_response_conforms('put', '/settings/ad-detection', r)
        assert r.get_json()['accountChanged'] is True

    def test_ad_detection_invalid_action(self, client, openai_primary):
        r = client.put('/api/v1/settings/ad-detection',
                       json={'openaiBaseUrl': NEW_BASE, 'affectedRunsAction': 'drain'})
        assert_response_conforms('put', '/settings/ad-detection', r, status=400)

    @pytest.mark.parametrize('body', [
        {'openaiBaseUrl': NEW_BASE, 'affectedRunsCancelIds': 'run-1'},
        {'openaiBaseUrl': NEW_BASE, 'affectedRunsCancelIds': [1]},
    ])
    def test_ad_detection_invalid_cancel_ids(self, client, openai_primary, body):
        r = client.put('/api/v1/settings/ad-detection', json=body)
        assert_response_conforms('put', '/settings/ad-detection', r, status=400)

    def test_affected_runs_with_pending_values(self, client, sibling_runs):
        r = client.get('/api/v1/settings/providers/primary/affected-runs',
                       query_string={'openaiBaseUrl': NEW_BASE})
        assert_response_conforms('get', '/settings/providers/{slot}/affected-runs', r)
        assert r.get_json()['affectedRuns']['count'] == 3

    def test_provider_save_that_moves_an_account(self, client, sibling_runs):
        r = client.put('/api/v1/settings/providers/openai', json={'baseUrl': NEW_BASE})
        assert_response_conforms('put', '/settings/providers/{provider}', r)


def test_browser_fixture_matches_the_affected_runs_schema():
    fixture = json.loads(
        (Path(__file__).resolve().parents[2] / 'frontend/e2e/fixtures/affected-runs.json').read_text())
    schema = {'$ref': '#/components/schemas/AffectedRuns', 'components': _spec()['components']}
    assert not list(Draft202012Validator(schema).iter_errors(fixture))
