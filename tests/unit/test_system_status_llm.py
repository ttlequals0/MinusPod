"""The `llm` block of GET /system/status: recorded state only, no LLM call."""
import pytest

from tests.app_bootstrap import bootstrap

_test_data_dir = bootstrap('system_status_llm_test_')

import llm_client  # noqa: E402
from api import get_database  # noqa: E402
from utils.circuit_breaker import CircuitBreaker  # noqa: E402

KEYS = ('llm_provider', 'claude_model', 'enable_ad_review')


@pytest.fixture
def db():
    database = get_database()
    saved = {key: database.get_setting(key) for key in KEYS}
    with database.get_connection() as conn:
        conn.execute('DELETE FROM llm_call_usage')
    yield database
    for key, value in saved.items():
        database.set_setting(key, value if value is not None else '')
    llm_client.clear_settings_cache()


def _llm(client):
    response = client.get('/api/v1/system/status')
    assert response.status_code == 200
    return response.get_json()['llm']


def _call(db, state, error_class=None, provider='anthropic', model='claude-test', phase='detection'):
    attempt = db.begin_llm_attempt(
        run_id='r1', podcast_id=None, episode_id=None, phase_key=phase, invoking_pass=1,
        provider_key=provider, configured_model=model)
    db.finalize_llm_attempt(attempt, state=state, error_class=error_class)


def _configure(db, provider='anthropic', model='claude-test'):
    db.set_setting('llm_provider', provider)
    db.set_setting('claude_model', model)
    llm_client.clear_settings_cache()


def test_no_calls_yet_reports_provider_and_model(app_client, db):
    _configure(db)
    block = _llm(app_client)
    assert block['configured'] is True
    assert (block['provider'], block['model']) == ('anthropic', 'claude-test')
    assert block['lastCall'] is None
    assert block['breaker'] == {'state': 'closed', 'retryAfterSeconds': None}


def test_provider_none_is_not_configured(app_client, db):
    _configure(db, provider='none')
    block = _llm(app_client)
    assert block['configured'] is False
    assert block['provider'] is None and block['breaker'] is None and block['lastCall'] is None
    assert block['reviewer']['canRun'] is False and block['reviewer']['recommended'] is False


def test_last_call_success_and_failure_with_error_class_only(app_client, db):
    _configure(db)
    _call(db, 'success')
    assert _llm(app_client)['lastCall']['outcome'] == 'success'
    _call(db, 'failure', error_class='RateLimitError')
    last = _llm(app_client)['lastCall']
    assert last['outcome'] == 'failure' and last['errorClass'] == 'RateLimitError'
    assert last['provider'] == 'anthropic' and last['model'] == 'claude-test'
    assert set(last) == {'at', 'outcome', 'provider', 'model', 'errorClass'}


def test_error_text_is_not_stored_as_a_class(app_client, db):
    _configure(db)
    _call(db, 'failure', error_class='boom: https://example.com/?key=secret')
    assert _llm(app_client)['lastCall']['errorClass'] is None


def test_probes_and_cancelled_calls_are_not_the_last_call(app_client, db):
    _configure(db)
    _call(db, 'success')
    _call(db, 'failure', phase='probe')
    _call(db, 'cancelled')
    assert _llm(app_client)['lastCall']['outcome'] == 'success'


def test_open_breaker_reports_retry_time(app_client, db):
    _configure(db)
    breaker = llm_client._get_circuit_breaker_for_provider('anthropic')
    for _ in range(breaker.failure_threshold):
        breaker.record_failure(RuntimeError('down'))
    try:
        block = _llm(app_client)['breaker']
        assert block['state'] == CircuitBreaker.OPEN
        assert 0 < block['retryAfterSeconds'] <= breaker.recovery_timeout
    finally:
        breaker.reset()


def test_reviewer_states(app_client, db):
    _configure(db)
    db.set_setting('enable_ad_review', 'false')
    assert _llm(app_client)['reviewer'] == {'enabled': False, 'canRun': True, 'recommended': True}
    db.set_setting('enable_ad_review', 'true')
    assert _llm(app_client)['reviewer'] == {'enabled': True, 'canRun': True, 'recommended': False}


def test_reviewer_cannot_run_on_a_system_one_provider(app_client, db):
    _configure(db, provider='typesafe')
    db.set_setting('enable_ad_review', 'false')
    assert _llm(app_client)['reviewer'] == {'enabled': False, 'canRun': False, 'recommended': False}
