"""Local transcription backends the install lacks: flagged in GET /settings, refused by PUT."""
import os
import sys
import tempfile

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..', 'src'))
os.environ.setdefault('MINUSPOD_DATA_DIR', tempfile.mkdtemp(prefix='whisper-backend-availability-'))

import transcriber  # noqa: E402


def _csrf(app_client):
    with app_client.session_transaction() as sess:
        sess['authenticated'] = True
    app_client.get('/api/v1/auth/status')
    cookie = app_client.get_cookie('minuspod_csrf')
    return {'X-CSRF-Token': cookie.value} if cookie else {}


def _put(app_client, hdr, backend):
    return app_client.put('/api/v1/settings/ad-detection', json={'whisperBackend': backend}, headers=hdr)


def _available(monkeypatch, **flags):
    monkeypatch.setattr(transcriber.local, 'local_transcription_available', lambda backend: flags[backend])


@pytest.mark.parametrize('local, parakeet, mlx', [
    (True, True, True), (False, True, False), (True, False, True), (False, False, False), (True, True, False)])
def test_settings_report_which_local_backends_are_installed(app_client, monkeypatch, local, parakeet, mlx):
    _available(monkeypatch, local=local, parakeet=parakeet, **{'mlx-whisper': mlx})
    body = app_client.get('/api/v1/settings').get_json()
    assert (body['whisperLocalAvailable'], body['whisperParakeetAvailable'],
            body['whisperMlxAvailable']) == (local, parakeet, mlx)


@pytest.mark.parametrize('backend, flags', [
    ('local', {'local': False, 'parakeet': True, 'mlx-whisper': True}),
    ('parakeet', {'local': True, 'parakeet': False, 'mlx-whisper': True}),
    ('mlx-whisper', {'local': True, 'parakeet': True, 'mlx-whisper': False}),
])
def test_selecting_a_missing_local_backend_is_a_400_that_says_what_to_install(app_client, monkeypatch, backend, flags):
    _available(monkeypatch, **flags)
    hdr = _csrf(app_client)
    app_client.put('/api/v1/settings/ad-detection', json={'whisperBackend': 'openai-api'}, headers=hdr)
    resp = _put(app_client, hdr, backend)
    assert resp.status_code == 400
    assert 'needs' in resp.get_json()['error']
    assert app_client.get('/api/v1/settings').get_json()['whisperBackend']['value'] == 'openai-api'


def test_remote_backend_is_always_selectable(app_client, monkeypatch):
    _available(monkeypatch, **{'local': False, 'parakeet': False, 'mlx-whisper': False})
    assert _put(app_client, _csrf(app_client), 'openai-api').status_code == 200


def test_resending_the_stored_backend_does_not_block_saving_other_settings(app_client, monkeypatch):
    hdr = _csrf(app_client)
    _available(monkeypatch, **{'local': True, 'parakeet': True, 'mlx-whisper': True})
    assert _put(app_client, hdr, 'local').status_code == 200
    _available(monkeypatch, **{'local': False, 'parakeet': True, 'mlx-whisper': True})
    assert _put(app_client, hdr, 'local').status_code == 200
    assert _put(app_client, hdr, 'parakeet').status_code == 200
    assert _put(app_client, hdr, 'mlx-whisper').status_code == 200


def _put_failover(app_client, hdr, backend):
    return app_client.put('/api/v1/settings/ad-detection', json={'failoverWhisperBackend': backend}, headers=hdr)


@pytest.mark.parametrize('backend, flags', [
    ('local', {'local': False, 'parakeet': True, 'mlx-whisper': True}),
    ('parakeet', {'local': True, 'parakeet': False, 'mlx-whisper': True}),
    ('mlx-whisper', {'local': True, 'parakeet': True, 'mlx-whisper': False}),
])
def test_selecting_a_missing_failover_backend_is_a_400(app_client, monkeypatch, backend, flags):
    _available(monkeypatch, **flags)
    hdr = _csrf(app_client)
    assert _put_failover(app_client, hdr, 'openai-api').status_code == 200
    resp = _put_failover(app_client, hdr, backend)
    assert resp.status_code == 400
    assert 'needs' in resp.get_json()['error']
    assert app_client.get('/api/v1/settings').get_json()['failoverWhisperBackend']['value'] == 'openai-api'


def test_failover_remote_backend_is_always_selectable(app_client, monkeypatch):
    _available(monkeypatch, **{'local': False, 'parakeet': False, 'mlx-whisper': False})
    assert _put_failover(app_client, _csrf(app_client), 'openai-api').status_code == 200


def test_resending_the_stored_failover_backend_is_allowed(app_client, monkeypatch):
    hdr = _csrf(app_client)
    _available(monkeypatch, **{'local': True, 'parakeet': True, 'mlx-whisper': True})
    assert _put_failover(app_client, hdr, 'local').status_code == 200
    _available(monkeypatch, **{'local': False, 'parakeet': True, 'mlx-whisper': True})
    assert _put_failover(app_client, hdr, 'local').status_code == 200
    assert _put_failover(app_client, hdr, 'parakeet').status_code == 200
    assert _put_failover(app_client, hdr, 'mlx-whisper').status_code == 200
