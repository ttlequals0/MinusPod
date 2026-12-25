"""The diagnostic export carries system, setup, runs and requests sections without identities or secrets."""
import datetime
import json
import logging
import os
import sys
import tempfile

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..', 'src'))
os.environ.setdefault('MINUSPOD_DATA_DIR', tempfile.mkdtemp(prefix='diag-sections-test-'))

SLUG = 'example-podcast'
EPISODE = 'a1b2c3d4e5f6'
SECRET_URL = 'https://llm.example.com/v1'
SECRET_KEY = 'sk-test-secret-value'
URL = '/api/v1/system/diagnostic-export'
SETTING_KEYS = ('app_password', 'openai_base_url', 'llm_provider', 'claude_model', 'verification_model',
                'chapters_model', 'secondary_provider_enabled', 'failover_llm_enabled',
                'failover_whisper_enabled', 'youtube_enabled', 'auto_process_enabled')


@pytest.fixture
def db(app_client):
    import llm_client
    from api import get_database
    d = get_database()
    saved = {key: d.get_setting(key) for key in SETTING_KEYS}
    d.set_setting('app_password', '')
    d.create_podcast(SLUG, 'https://example.com/feed.xml', title='Secret Show Title')
    d.upsert_episode(SLUG, EPISODE, title='Secret Episode Title', status='processed',
                     original_url='https://example.com/a.mp3', original_duration=3600.0)
    llm_client.invalidate_provider_cache()
    yield d
    d.delete_podcast(SLUG)
    for key, value in saved.items():
        d.set_setting(key, value or '')
    llm_client.invalidate_provider_cache()


def _record_run(db, status='completed', **kwargs):
    podcast = db.get_podcast_row(SLUG)
    return db.record_processing_history(
        podcast['id'], SLUG, 'Secret Show Title', EPISODE, 'Secret Episode Title', status,
        processing_duration_seconds=42.5, ads_detected=3, **kwargs)


def test_export_has_system_setup_runs_and_requests(app_client, db):
    body = app_client.get(URL).get_json()

    assert {'system', 'setup', 'runs', 'requests'} <= set(body)
    system = body['system']
    assert system['os'] in ('linux', 'darwin', 'windows')
    assert system['runtime'] in ('mac-app', 'container', 'other')
    assert {'platform', 'version', 'whisperBackend', 'whisperDevice', 'whisperModel', 'gpuName'} <= set(system)
    assert isinstance(body['requests'], list)


def test_runtime_reports_the_mac_app_before_a_container(app_client, db, monkeypatch):
    monkeypatch.setenv('MINUSPOD_APP_LAUNCHER_SECRET', 'launcher-secret-value')
    assert app_client.get(URL).get_json()['system']['runtime'] == 'mac-app'
    monkeypatch.delenv('MINUSPOD_APP_LAUNCHER_SECRET')
    monkeypatch.setattr('api.system.running_in_container', lambda: True)
    assert app_client.get(URL).get_json()['system']['runtime'] == 'container'


def test_setup_has_booleans_and_known_names_only(app_client, db, monkeypatch):
    monkeypatch.setenv('ANTHROPIC_API_KEY', SECRET_KEY)
    db.set_setting('llm_provider', 'openai-compatible')
    db.set_setting('openai_base_url', SECRET_URL)
    db.set_setting('claude_model', 'secret-model-name')
    db.set_setting('youtube_enabled', 'true')
    db.set_setting('failover_llm_enabled', 'true')
    import llm_client
    llm_client.invalidate_provider_cache()

    raw = app_client.get(URL).get_data(as_text=True)
    setup = json.loads(raw)['setup']

    assert setup['llmProvider'] == 'openai-compatible'
    assert setup['customBaseUrl'] is True
    assert setup['detectionModelConfigured'] is True
    assert setup['youtubeEnabled'] is True and setup['failoverLlmEnabled'] is True
    assert setup['secondaryProviderEnabled'] is False
    assert all(isinstance(v, bool) for k, v in setup.items() if k != 'llmProvider')
    for secret in (SECRET_URL, SECRET_KEY, 'secret-model-name', 'llm.example.com'):
        assert secret not in raw


def test_setup_reports_no_provider_when_the_llm_is_off(app_client, db):
    db.set_setting('llm_provider', 'none')
    import llm_client
    llm_client.invalidate_provider_cache()

    setup = app_client.get(URL).get_json()['setup']

    assert setup['llmProvider'] is None
    assert setup['customBaseUrl'] is False
    assert setup['llmCredentialConfigured'] is False
    assert setup['detectionModelConfigured'] is False


def test_runs_have_no_feed_or_episode_identity(app_client, db):
    first = _record_run(db)
    _record_run(db, status='failed', error_message='Secret failure text https://x.example/a')
    conn = db.get_connection()
    conn.execute("UPDATE processing_history SET processed_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now', '-1 minutes') WHERE id = ?", (first,))
    conn.execute("UPDATE processing_history SET processed_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now') WHERE id != ?", (first,))
    conn.commit()

    raw = app_client.get(URL).get_data(as_text=True)
    runs = json.loads(raw)['runs']

    assert len(runs) == 2
    assert runs[0]['reprocessNumber'] == 2 and runs[0]['status'] == 'failed'
    assert set(runs[1]) == {'finishedAt', 'status', 'processingSeconds', 'audioSeconds',
                            'adsDetected', 'reprocessNumber', 'feedKind'}
    assert runs[1]['processingSeconds'] == 42.5 and runs[1]['audioSeconds'] == 3600.0
    assert runs[1]['adsDetected'] == 3 and runs[1]['feedKind'] == 'rss'
    for identity in (SLUG, EPISODE, 'Secret', 'x.example'):
        assert identity not in json.dumps(runs)


def test_result_status_reads_responses_and_tuples(app_client, db):
    from api import _result_status
    from flask import Response
    assert _result_status(Response(status=404)) == 404
    assert _result_status(('body', 503)) == 503
    assert _result_status(('body',)) == 200
    assert _result_status('body') == 200


def test_runs_stay_inside_the_range(app_client, db):
    _record_run(db)
    old = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=30)).strftime('%Y-%m-%dT%H:%M:%SZ')
    conn = db.get_connection()
    conn.execute('UPDATE processing_history SET processed_at = ? WHERE id = (SELECT MAX(id) FROM processing_history)', (old,))
    conn.commit()
    _record_run(db)

    assert len(app_client.get(URL).get_json()['runs']) == 1


def test_requests_come_from_logged_api_calls(app_client, db):
    import diagnostic_log
    handler = diagnostic_log.install(db.data_dir)
    logging.getLogger('podcast.api').setLevel(logging.INFO)
    try:
        app_client.get('/api/v1/system/status')
        body = app_client.get(URL).get_json()
    finally:
        logging.getLogger().removeHandler(handler)
        diagnostic_log._handler = None

    rows = [r for r in body['requests'] if r['route'] == '/api/v1/system/status']
    assert rows and rows[0]['method'] == 'GET' and rows[0]['count'] >= 1
    assert set(rows[0]) == {'route', 'method', 'count', 'clientErrors', 'serverErrors', 'maxMs', 'slow'}


def _logged_requests(tmp_path, views):
    """Call decorated views through a Flask client; return the export of what the handler stored."""
    from flask import Flask, abort
    import diagnostic_log
    from api import log_request

    app = Flask('log_request_test')

    def not_found():
        abort(404)

    def broken():
        raise RuntimeError('boom')

    for name, func in (('not_found', not_found), ('broken', broken)):
        app.add_url_rule(f'/api/v1/{name}', name, log_request(func))
    handler = diagnostic_log.DiagnosticHandler(tmp_path)
    logger = logging.getLogger('podcast.api')
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    try:
        with app.test_client() as client:
            for name in views:
                client.get(f'/api/v1/{name}')
        start = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=1)
        with app.app_context():
            return diagnostic_log.export(tmp_path, start, start + datetime.timedelta(hours=2))
    finally:
        logger.removeHandler(handler)


def test_an_aborted_request_is_a_client_error_and_a_crash_a_server_error(app_client, tmp_path):
    result = _logged_requests(tmp_path, ['not_found', 'broken'])

    rows = {row['route']: row for row in result['requests']}
    assert rows['/api/v1/not_found']['clientErrors'] == 1 and rows['/api/v1/not_found']['serverErrors'] == 0
    assert rows['/api/v1/broken']['serverErrors'] == 1
    assert {event['status'] for event in result['events'] if 'status' in event} == {404, 500}
