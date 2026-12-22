"""parakeetCpuWorkers in GET /settings and PUT /settings/ad-detection."""
import os
import sys
import tempfile

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..', 'src'))
os.environ.setdefault('MINUSPOD_DATA_DIR', tempfile.mkdtemp(prefix='parakeet-workers-settings-'))

from api.settings import core as settings_core  # noqa: E402


def _csrf(app_client):
    with app_client.session_transaction() as sess:
        sess['authenticated'] = True
    app_client.get('/api/v1/auth/status')
    cookie = app_client.get_cookie('minuspod_csrf')
    return {'X-CSRF-Token': cookie.value} if cookie else {}


def _put(app_client, hdr, value):
    return app_client.put('/api/v1/settings/ad-detection', json={'parakeetCpuWorkers': value}, headers=hdr)


def test_default_and_roundtrip(app_client):
    hdr = _csrf(app_client)
    assert app_client.get('/api/v1/settings').get_json()['parakeetCpuWorkers']['value'] == 1
    assert _put(app_client, hdr, 4).status_code == 200
    body = app_client.get('/api/v1/settings').get_json()
    assert body['parakeetCpuWorkers']['value'] == 4
    assert body['parakeetCpuWorkers']['isDefault'] is False


@pytest.mark.parametrize('value', [0, 17, 'many', None])
def test_rejects_out_of_range_and_non_integer(app_client, value):
    hdr = _csrf(app_client)
    resp = _put(app_client, hdr, value)
    assert resp.status_code == 400
    assert resp.get_json()['error'].startswith('parakeetCpuWorkers must be')


@pytest.mark.parametrize('backend,device,expected', [
    ('parakeet', 'cpu', True), ('parakeet', 'cuda', False), ('local', 'cpu', False)])
def test_applies_only_for_parakeet_on_cpu(app_client, monkeypatch, backend, device, expected):
    hdr = _csrf(app_client)
    assert app_client.put('/api/v1/settings/ad-detection', json={'whisperBackend': backend}, headers=hdr).status_code == 200
    monkeypatch.setattr(settings_core, 'resolve_whisper_device', lambda: device)
    body = app_client.get('/api/v1/settings').get_json()
    assert body['whisperBackend']['value'] == backend
    assert body['parakeetCpuWorkersApplies'] is expected


def _put_tail(app_client, hdr, **fields):
    return app_client.put('/api/v1/settings/ad-detection', json=fields, headers=hdr)


def test_tail_window_defaults_roundtrip_and_cross_field(app_client):
    hdr = _csrf(app_client)
    body = app_client.get('/api/v1/settings').get_json()
    assert body['tailRetranscribeMinSeconds']['value'] == 10.0
    assert body['tailRetranscribeMaxSeconds']['value'] == 600.0
    assert _put_tail(app_client, hdr, tailRetranscribeMinSeconds=20, tailRetranscribeMaxSeconds=300).status_code == 200
    body = app_client.get('/api/v1/settings').get_json()
    assert body['tailRetranscribeMinSeconds']['value'] == 20.0
    assert body['tailRetranscribeMaxSeconds']['value'] == 300.0
    resp = _put_tail(app_client, hdr, tailRetranscribeMinSeconds=400)
    assert resp.status_code == 400 and 'must not exceed' in resp.get_json()['error']
    assert _put_tail(app_client, hdr, tailRetranscribeMaxSeconds=-1).status_code == 400
    assert _put_tail(app_client, hdr, tailRetranscribeMinSeconds='soon').status_code == 400
    assert app_client.get('/api/v1/settings').get_json()['tailRetranscribeMinSeconds']['value'] == 20.0


@pytest.mark.parametrize('value', [0, 9, 'many'])
def test_gpu_concurrency_rejects_bad_values(app_client, value):
    hdr = _csrf(app_client)
    resp = _put_tail(app_client, hdr, gpuTranscribeMaxConcurrent=value)
    assert resp.status_code == 400 and 'gpuTranscribeMaxConcurrent' in resp.get_json()['error']


def test_gpu_concurrency_roundtrip_and_applies(app_client, monkeypatch):
    hdr = _csrf(app_client)
    assert _put_tail(app_client, hdr, gpuTranscribeMaxConcurrent=2).status_code == 200
    monkeypatch.setattr(settings_core, 'resolve_whisper_device', lambda: 'cuda')
    body = app_client.get('/api/v1/settings').get_json()
    assert body['gpuTranscribeMaxConcurrent']['value'] == 2
    assert body['gpuTranscribeMaxConcurrentApplies'] is True
    monkeypatch.setattr(settings_core, 'resolve_whisper_device', lambda: 'cpu')
    assert app_client.get('/api/v1/settings').get_json()['gpuTranscribeMaxConcurrentApplies'] is False


@pytest.mark.parametrize('env,expected', [('3', '3'), ('99', '1'), ('x', '1'), (None, '1')])
def test_gpu_concurrency_env_seeds_the_default(monkeypatch, env, expected):
    import config
    if env is None:
        monkeypatch.delenv('GPU_TRANSCRIBE_MAX_CONCURRENT', raising=False)
    else:
        monkeypatch.setenv('GPU_TRANSCRIBE_MAX_CONCURRENT', env)
    assert config.resolve_env_backed_default('gpu_transcribe_max_concurrent') == expected


def test_whisper_device_validation_and_cuda_guard(app_client, monkeypatch):
    from api.settings import ad_detection
    hdr = _csrf(app_client)
    assert _put_tail(app_client, hdr, whisperDevice='gpu').status_code == 400
    monkeypatch.setattr(ad_detection, 'cuda_available', lambda: False)
    resp = _put_tail(app_client, hdr, whisperDevice='cuda')
    assert resp.status_code == 400 and 'CUDA' in resp.get_json()['error']
    assert _put_tail(app_client, hdr, whisperDevice='auto').status_code == 200
    assert app_client.get('/api/v1/settings').get_json()['whisperDevice']['value'] == 'auto'
    monkeypatch.setattr(ad_detection, 'cuda_available', lambda: True)
    assert _put_tail(app_client, hdr, whisperDevice='cuda').status_code == 200
    assert _put_tail(app_client, hdr, whisperDevice='cpu').status_code == 200


def test_whisper_device_change_marks_models_for_reload(app_client, monkeypatch):
    from api.settings import provider_phases
    hdr = _csrf(app_client)
    marked = []
    monkeypatch.setattr(provider_phases, '_mark_whisper_for_reload', lambda: marked.append(1))
    assert _put_tail(app_client, hdr, whisperDevice='cpu').status_code == 200
    assert marked == [1]


@pytest.mark.parametrize('value', [-1, 65, 'many', 2.5, None])
def test_whisper_cpu_threads_rejects_bad_values(app_client, value):
    hdr = _csrf(app_client)
    resp = _put_tail(app_client, hdr, whisperCpuThreads=value)
    assert resp.status_code == 400 and resp.get_json()['error'].startswith('whisperCpuThreads must be')


def test_whisper_cpu_threads_roundtrip_applies_and_reloads(app_client, monkeypatch):
    from api.settings import provider_phases
    hdr = _csrf(app_client)
    body = app_client.get('/api/v1/settings').get_json()
    assert body['whisperCpuThreads']['value'] == 0 and body['whisperCpuThreads']['isDefault'] is True
    marked = []
    monkeypatch.setattr(provider_phases, '_mark_whisper_for_reload', lambda: marked.append(1))
    assert _put_tail(app_client, hdr, whisperCpuThreads=6).status_code == 200
    assert marked == [1]
    monkeypatch.setattr(settings_core, 'resolve_whisper_device', lambda: 'cpu')
    body = app_client.get('/api/v1/settings').get_json()
    assert body['whisperCpuThreads']['value'] == 6
    assert body['whisperCpuThreadsApplies'] is True
    monkeypatch.setattr(settings_core, 'resolve_whisper_device', lambda: 'cuda')
    assert app_client.get('/api/v1/settings').get_json()['whisperCpuThreadsApplies'] is False
    assert _put_tail(app_client, hdr, whisperCpuThreads=0).status_code == 200


def test_parakeet_quantization_default_roundtrip_and_reload(app_client, monkeypatch):
    from api.settings import provider_phases
    hdr = _csrf(app_client)
    body = app_client.get('/api/v1/settings').get_json()
    assert body['parakeetQuantization']['value'] == 'auto'
    assert body['parakeetQuantization']['isDefault'] is True
    marked = []
    monkeypatch.setattr(provider_phases, '_mark_whisper_for_reload', lambda: marked.append(1))
    assert _put_tail(app_client, hdr, parakeetQuantization='fp32').status_code == 200
    assert marked == [1]
    body = app_client.get('/api/v1/settings').get_json()
    assert body['parakeetQuantization']['value'] == 'fp32'
    assert body['parakeetQuantization']['isDefault'] is False
    assert _put_tail(app_client, hdr, parakeetQuantization='auto').status_code == 200


@pytest.mark.parametrize('value', ['fp16', 'q4', 'invalid', ''])
def test_parakeet_quantization_rejects_invalid_values(app_client, value):
    hdr = _csrf(app_client)
    resp = _put_tail(app_client, hdr, parakeetQuantization=value)
    assert resp.status_code == 400
    assert resp.get_json()['error'].startswith('parakeetQuantization must be')


@pytest.mark.parametrize('backend,expected', [('parakeet', True), ('local', False), ('openai-api', False)])
def test_parakeet_quantization_applies_only_for_parakeet(app_client, backend, expected):
    hdr = _csrf(app_client)
    assert _put_tail(app_client, hdr, whisperBackend=backend).status_code == 200
    body = app_client.get('/api/v1/settings').get_json()
    assert body['parakeetQuantizationApplies'] is expected


@pytest.mark.parametrize('env,expected', [('fp32', 'fp32'), ('int8', 'int8'), ('auto', 'auto'), ('bad', 'auto')])
def test_parakeet_quantization_env_fallback(monkeypatch, env, expected):
    from transcriber import settings as transcriber_settings
    import database
    monkeypatch.setenv('PARAKEET_QUANTIZATION', env)
    monkeypatch.setattr(database.Database, 'get_setting', lambda self, key: None)
    assert transcriber_settings.parakeet_quantization() == expected
