"""A stage-model change lifts an active rate-limit hold (issue #747): the new
model may have entirely different limits, so the old cooldown is meaningless."""
import os
import sys
import tempfile

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..', 'src'))
os.environ.setdefault('MINUSPOD_DATA_DIR', tempfile.mkdtemp(prefix='model-change-hold-test-'))


@pytest.fixture
def _db(app_client):
    from api import get_database
    db = get_database()
    yield db
    db.set_setting('rate_limit_hold_enabled', 'false')
    db.set_setting('rate_limit_hold_until', '')
    for key in ('detection_provider', 'chapters_provider', 'secondary_provider',
                'secondary_provider_enabled',
                'rate_limit_hold_until:openai-compatible:secondary'):
        db.clear_setting(key)


def _csrf(app_client, db):
    from api.auth_state import current_generation
    with app_client.session_transaction() as sess:
        sess['authenticated'] = True
        # Match the DB generation so an auth test earlier in the suite that
        # set a password or revoked sessions cannot 401 this request.
        sess['auth_generation'] = current_generation(db)
    app_client.get('/api/v1/auth/status')
    cookie = app_client.get_cookie('minuspod_csrf')
    return {'X-CSRF-Token': cookie.value} if cookie else {}


def _hold(db):
    from rate_limit_hold import record_hold_until, any_hold_active
    from utils.time import utc_now
    from datetime import timedelta
    db.set_setting('rate_limit_hold_enabled', 'true')
    future = (utc_now() + timedelta(hours=6)).strftime('%Y-%m-%dT%H:%M:%SZ')
    record_hold_until(db, None, future)
    assert any_hold_active(db)


def test_changing_detection_model_clears_hold(app_client, _db):
    from rate_limit_hold import any_hold_active
    hdr = _csrf(app_client, _db)
    _db.set_setting('claude_model', 'old-model', is_default=False)
    _hold(_db)
    r = app_client.put('/api/v1/settings/ad-detection',
                       json={'claudeModel': 'new-model'}, headers=hdr)
    assert r.status_code == 200
    assert not any_hold_active(_db)


def test_settings_change_without_model_leaves_hold(app_client, _db):
    from rate_limit_hold import any_hold_active
    hdr = _csrf(app_client, _db)
    _db.set_setting('claude_model', 'same-model', is_default=False)
    _hold(_db)
    r = app_client.put('/api/v1/settings/ad-detection',
                       json={'claudeModel': 'same-model'}, headers=hdr)
    assert r.status_code == 200
    assert any_hold_active(_db)


def test_changing_a_primary_stage_model_leaves_a_secondary_hold(app_client, _db):
    """A hold belongs to one (provider, slot); a model change on a stage routed
    elsewhere must not lift it."""
    from datetime import timedelta
    from rate_limit_hold import get_active_hold, record_hold_until
    from utils.time import utc_now

    hdr = _csrf(app_client, _db)
    _db.set_setting('secondary_provider_enabled', 'true', is_default=False)
    _db.set_setting('secondary_provider', 'openai-compatible', is_default=False)
    _db.set_setting('detection_provider', 'secondary', is_default=False)
    _db.set_setting('chapters_provider', 'primary', is_default=False)
    _db.set_setting('chapters_model', 'old-model', is_default=False)
    _db.set_setting('rate_limit_hold_enabled', 'true')
    future = (utc_now() + timedelta(hours=6)).strftime('%Y-%m-%dT%H:%M:%SZ')
    record_hold_until(_db, 'openai-compatible', future, credential_slot='secondary')

    r = app_client.put('/api/v1/settings/ad-detection',
                       json={'chaptersModel': 'new-model'}, headers=hdr)

    assert r.status_code == 200
    assert get_active_hold(
        _db, 'openai-compatible', credential_slot='secondary')[0] == future


def _hold_for(db, provider_key):
    from datetime import timedelta
    from rate_limit_hold import record_hold_until
    from utils.time import utc_now
    db.set_setting('rate_limit_hold_enabled', 'true')
    future = (utc_now() + timedelta(hours=6)).strftime('%Y-%m-%dT%H:%M:%SZ')
    record_hold_until(db, provider_key, future)


def test_a_changed_openai_endpoint_lifts_the_hold_of_every_type_that_reads_it(app_client, _db):
    from rate_limit_hold import get_active_hold
    hdr = _csrf(app_client, _db)
    _db.set_setting('llm_provider', 'openai-compatible', is_default=False)
    _db.set_setting('openai_base_url', 'http://localhost:11434/v1', is_default=False)
    _hold_for(_db, 'openai-compatible')
    _hold_for(_db, 'ollama')
    r = app_client.put('/api/v1/settings/ad-detection',
                       json={'openaiBaseUrl': 'http://localhost:8080/v1'}, headers=hdr)
    assert r.status_code == 200, r.get_data(as_text=True)
    assert get_active_hold(_db, 'openai-compatible') == (None, None)
    assert get_active_hold(_db, 'ollama') == (None, None)
    for key in ('openai-compatible', 'ollama'):
        _db.clear_setting(f'rate_limit_hold_until:{key}')
    _db.set_setting('llm_provider', 'anthropic', is_default=False)
    _db.set_setting('openai_base_url', '', is_default=False)


def test_a_provider_endpoint_save_lifts_the_sibling_type_hold_too(app_client, _db, monkeypatch):
    from rate_limit_hold import get_active_hold
    monkeypatch.setattr('api.providers.crypto_available', lambda: True)
    hdr = _csrf(app_client, _db)
    _db.set_setting('openai_base_url', 'http://localhost:11434/v1', is_default=False)
    _hold_for(_db, 'ollama')
    r = app_client.put('/api/v1/settings/providers/openai',
                       json={'baseUrl': 'http://localhost:8080/v1'}, headers=hdr)
    assert r.status_code == 200, r.get_data(as_text=True)
    assert get_active_hold(_db, 'ollama') == (None, None)
    _db.set_setting('openai_base_url', '', is_default=False)
