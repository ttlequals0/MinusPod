"""MLX Whisper parent side: availability, model mapping, singleton, helper client call and facade dispatch."""
import types
from unittest.mock import patch

import pytest

from tests.app_bootstrap import bootstrap
bootstrap('mlx_whisper_facade_')

import config
import mlx_whisper_transcriber as mlxt
import transcriber as transcriber_mod
from transcriber import helper, local
from transcriber.helper import HelperClient
from utils import helper_model
from utils.errors import HelperRestartedError, LocalTranscriptionUnavailableError, ModelLoadError

Singleton = mlxt.MlxWhisperModelSingleton


def loaded_info(fresh=True):
    return types.SimpleNamespace(backend='mlx-whisper', device='gpu', fresh=fresh, generation=1, providers=None)


class FakeClient:
    def __init__(self):
        self.loads = []
        self.decodes = []
        self.terminated = 0
        self.held = None
        self.restarts = 0
        self.result = ([{'start': 0.0, 'end': 1.0, 'text': 'hi', 'words': []}], 'en')

    def ensure_loaded(self, backend, requested, request_extra=None, prepare=None, force=False):
        self.loads.append({'backend': backend, 'requested': requested, 'extra': request_extra, 'force': force})
        fresh = force or self.held != (backend, requested)
        self.held = (backend, dict(requested))
        return loaded_info(fresh=fresh)

    def decode_mlx(self, path, language):
        if self.restarts:
            self.restarts -= 1
            raise HelperRestartedError('replaced')
        self.decodes.append((path, language))
        return self.result

    def is_loaded(self, backend):
        return self.held is not None and self.held[0] == backend

    def terminate(self, reason='unload'):
        self.terminated += 1
        self.held = None
        return True


@pytest.fixture
def fake(monkeypatch):
    client = FakeClient()
    monkeypatch.setattr(helper_model, 'helper_client', lambda: client)
    monkeypatch.setattr(helper, 'get_client', lambda: client)
    with Singleton._flag_lock:
        Singleton._needs_reload = False
    return client


@pytest.fixture(autouse=True)
def fresh_package_probe():
    config.packages_installed.cache_clear()
    yield
    config.packages_installed.cache_clear()


@pytest.mark.parametrize('installed', [True, False])
def test_availability_follows_the_packages(installed):
    spec = object() if installed else None
    with patch('importlib.util.find_spec', return_value=spec) as find:
        assert mlxt.mlx_available() is installed
        assert local.local_transcription_available(config.WHISPER_BACKEND_MLX) is installed
    assert find.call_args.args[0] == 'mlx_whisper'


def test_a_broken_package_spec_reads_as_unavailable():
    with patch('importlib.util.find_spec', side_effect=ValueError('no spec')):
        assert mlxt.mlx_available() is False


def test_unavailable_message_names_the_package_and_apple_silicon():
    message = local._local_unavailable_message(config.WHISPER_BACKEND_MLX)
    assert 'mlx-whisper' in message and 'Apple silicon' in message


def test_require_raises_when_missing():
    with patch.object(mlxt, 'mlx_available', return_value=False), pytest.raises(LocalTranscriptionUnavailableError):
        local._require_local_transcription('mlx-whisper')


@pytest.mark.parametrize('model, repo', [
    ('tiny', 'mlx-community/whisper-tiny-mlx'), ('base', 'mlx-community/whisper-base-mlx'),
    ('small', 'mlx-community/whisper-small-mlx'), ('medium', 'mlx-community/whisper-medium-mlx'),
    ('large-v3', 'mlx-community/whisper-large-v3-mlx'),
    ('large-v3-turbo', 'mlx-community/whisper-large-v3-turbo'), ('turbo', 'mlx-community/whisper-large-v3-turbo'),
])
def test_model_maps_to_its_mlx_community_repo(model, repo):
    assert mlxt.model_repo(model) == repo


@pytest.mark.parametrize('model', ['distil-large-v3', '', None, 'openai/whisper-small'])
def test_unknown_model_names_the_supported_ones(model):
    with pytest.raises(ModelLoadError) as exc:
        mlxt.model_repo(model)
    for supported in config.MLX_WHISPER_MODEL_REPOS:
        assert supported in str(exc.value)


def test_get_instance_sends_the_model_and_repo(fake):
    Singleton.get_instance('small')
    assert fake.loads == [{'backend': 'mlx-whisper', 'requested': {'model': 'small'},
                           'extra': {'repo': 'mlx-community/whisper-small-mlx'}, 'force': False}]


def test_unknown_model_never_reaches_the_helper(fake):
    with pytest.raises(ModelLoadError):
        Singleton.get_instance('nope')
    assert fake.loads == []


def test_mark_for_reload_forces_one_reload(fake):
    Singleton.get_instance('small')
    Singleton.mark_for_reload()
    Singleton.get_instance('small')
    Singleton.get_instance('small')
    assert [load['force'] for load in fake.loads] == [False, True, False]


def test_unload_and_is_loaded_follow_the_client(fake):
    assert Singleton.is_loaded() is False
    Singleton.get_instance('small')
    assert Singleton.is_loaded() is True
    assert Singleton.unload_model() is True and fake.terminated == 1
    assert Singleton.is_loaded() is False
    assert Singleton.unload_model() is False


def test_idle_unload_covers_the_mlx_singleton(fake, monkeypatch):
    Singleton.get_instance('small')
    monkeypatch.setattr(local.WhisperModelSingleton, 'is_loaded', classmethod(lambda cls: False))
    monkeypatch.setattr(local.ParakeetModelSingleton, 'is_loaded', classmethod(lambda cls: False))
    assert local._unload_local_models() is True and fake.terminated == 1


def test_decode_loads_then_returns_segments_and_language(fake):
    segments, language = mlxt.decode('/tmp/a.wav', 'en', 'small')
    assert fake.decodes == [('/tmp/a.wav', 'en')] and language == 'en' and segments[0]['text'] == 'hi'
    assert fake.loads[0]['requested'] == {'model': 'small'}


def test_decode_reloads_after_a_helper_restart(fake):
    fake.restarts = 1
    mlxt.decode('/tmp/a.wav', None, 'small')
    assert len(fake.loads) == 2 and fake.decodes == [('/tmp/a.wav', None)]


def test_helper_client_decode_mlx_requires_the_mlx_backend():
    client = HelperClient(command=['true'])
    with pytest.raises(HelperRestartedError, match='mlx-whisper'):
        client.decode_mlx('/tmp/a.wav', 'en')


def test_helper_client_decode_mlx_returns_segments_and_language(monkeypatch):
    client = HelperClient(command=['true'])
    frame = {'ev': 'result', 'segments': [{'start': 0.0}], 'language': 'de'}
    seen = {}

    def fake_result(backend, mode, path, language, options, on_progress=None):
        seen.update(backend=backend, mode=mode, path=path, language=language, options=options)
        return frame

    monkeypatch.setattr(client, '_decode_result', fake_result)
    assert client.decode_mlx('/tmp/a.wav', None) == ([{'start': 0.0}], 'de')
    assert seen == {'backend': 'mlx-whisper', 'mode': 'mlx_whisper', 'path': '/tmp/a.wav', 'language': None,
                    'options': {}}


# Facade dispatch

def _transcriber(monkeypatch, decode_result, language='en'):
    monkeypatch.setattr(local, '_require_local_transcription', lambda backend: None)
    monkeypatch.setattr(local, '_gpu_admission_acquire', lambda device: False)
    monkeypatch.setattr(local.WhisperModelSingleton, 'get_configured_model', classmethod(lambda cls: 'small'))
    calls = []

    def fake_decode(path, lang, model):
        calls.append((path, lang, model))
        return decode_result

    monkeypatch.setattr(mlxt, 'decode', fake_decode)
    t = transcriber_mod.Transcriber()
    monkeypatch.setattr(t, 'get_audio_duration', lambda path: 10.0)
    monkeypatch.setattr(t, 'preprocess_audio', lambda path: None)
    stats = []
    monkeypatch.setattr(t, '_record_local_stats', lambda *a, **k: stats.append((a, k)))
    return t, calls, stats


def _settings(language='en'):
    return {'backend': 'mlx-whisper', 'language': language, 'is_failover': False}


def test_transcribe_dispatches_to_mlx_and_filters_hallucinations(monkeypatch):
    raw = [{'start': 0.0, 'end': 1.0, 'text': 'Hello there', 'words': []},
           {'start': 1.0, 'end': 2.0, 'text': 'Hello there', 'words': []}]
    t, calls, stats = _transcriber(monkeypatch, (raw, 'en'))
    result = t.transcribe('/tmp/a.mp3', whisper_settings=_settings())
    assert calls == [('/tmp/a.mp3', 'en', 'small')]
    assert [s['text'] for s in result] == ['Hello there']
    assert stats[0][1]['backend'] == 'mlx-whisper'


def test_auto_language_decodes_without_a_pinned_language(monkeypatch):
    t, calls, _ = _transcriber(monkeypatch, ([], 'de'))
    assert t.transcribe('/tmp/a.mp3', whisper_settings=_settings('auto')) == []
    assert calls[0][1] is None


def test_foreign_segments_are_flagged_like_the_whisper_path(monkeypatch):
    raw = [{'start': 0.0, 'end': 1.0, 'text': 'Bonjour a tous', 'words': []}]
    t, _, _ = _transcriber(monkeypatch, (raw, 'fr'))
    result = t.transcribe('/tmp/a.mp3', whisper_settings=_settings('auto'))
    assert result == raw


def test_pinned_english_flags_non_english_text(monkeypatch):
    raw = [{'start': 0.0, 'end': 1.0, 'text': 'Привет всем', 'words': []}]
    t, _, _ = _transcriber(monkeypatch, (raw, 'en'))
    result = t.transcribe('/tmp/a.mp3', whisper_settings=_settings('en'))
    assert result[0]['is_foreign_language'] is True and result[0]['detected_language'] == 'non-english'


def test_sequential_decode_returns_segments_and_language(monkeypatch):
    t, calls, _ = _transcriber(monkeypatch, ([{'start': 0.0, 'end': 1.0, 'text': 'hi', 'words': []}], 'fr'))
    monkeypatch.setattr(transcriber_mod.settings, 'active_whisper_settings', lambda: _settings('en'))
    segments, detected = t._decode_sequential('/tmp/a.wav')
    assert segments[0]['text'] == 'hi' and detected == ('fr', None)
    assert calls == [('/tmp/a.wav', 'en', 'small')]


def test_probe_decode_uses_the_mlx_backend(monkeypatch):
    seen = []
    monkeypatch.setattr(mlxt, 'mlx_available', lambda: True)
    monkeypatch.setattr(mlxt, 'decode', lambda path, lang, model: seen.append((lang, model)) or ([], None))
    monkeypatch.setattr(local.run_context, 'in_background_thread', lambda: True)
    monkeypatch.setattr(local, '_latest_local_outcome', lambda device, backend: None)
    result = local.probe_local_transcription({
        'backend': 'mlx-whisper', 'local_model': 'medium', 'device': 'cpu', 'recover_runtime': True})
    assert result['reachable'] is True and seen == [('en', 'medium')]
    assert result['local_outcome']['backend'] == 'mlx-whisper'


def test_marking_mlx_for_reload_does_not_mark_parakeet(monkeypatch):
    import parakeet_transcriber as pt
    monkeypatch.setattr(pt, 'reset_auto_cuda_failure', lambda: None)
    mlx_cls, pk_cls = mlxt.MlxWhisperModelSingleton, pt.ParakeetModelSingleton
    assert mlx_cls._flag_lock is not pk_cls._flag_lock and mlx_cls._lock is not pk_cls._lock
    monkeypatch.setattr(mlx_cls, '_needs_reload', False)
    monkeypatch.setattr(pk_cls, '_needs_reload', False)
    monkeypatch.setattr(mlx_cls, '_reload_marks', 0)
    monkeypatch.setattr(pk_cls, '_reload_marks', 0)
    mlx_cls.mark_for_reload()
    assert (mlx_cls._needs_reload, mlx_cls._reload_marks) == (True, 1)
    assert (pk_cls._needs_reload, pk_cls._reload_marks) == (False, 0)


def test_prefetch_downloads_the_mapped_repo_into_the_hub_cache(tmp_path, monkeypatch):
    import huggingface_hub
    from huggingface_hub import constants
    monkeypatch.setattr(constants, 'HF_HUB_CACHE', str(tmp_path))
    monkeypatch.setattr(mlxt, '_expected_bytes', lambda repo: 100)
    calls = []

    def fake_snapshot(**kwargs):
        calls.append(kwargs)
        if kwargs.get('local_files_only'):
            raise huggingface_hub.errors.LocalEntryNotFoundError('absent')
        repo_dir = tmp_path / 'models--mlx-community--whisper-small-mlx'
        repo_dir.mkdir()
        (repo_dir / 'weights.bin').write_bytes(b'x' * 40)
        return str(repo_dir)

    monkeypatch.setattr(huggingface_hub, 'snapshot_download', fake_snapshot)
    monkeypatch.delenv('HF_HUB_OFFLINE', raising=False)
    progress = []
    assert mlxt.prefetch_model('small', lambda done, total: progress.append((done, total)), poll_seconds=0.01)
    assert calls == [{'repo_id': 'mlx-community/whisper-small-mlx', 'local_files_only': True},
                     {'repo_id': 'mlx-community/whisper-small-mlx'}]
    assert progress[0] == (0, None)


def test_prefetch_rejects_an_unknown_model():
    with pytest.raises(ModelLoadError, match='supported'):
        mlxt.prefetch_model('nope')


def test_expected_bytes_sums_listing_and_tolerates_hub_errors(monkeypatch):
    import huggingface_hub

    class Api:
        def model_info(self, repo, files_metadata):
            return types.SimpleNamespace(siblings=[types.SimpleNamespace(size=30), types.SimpleNamespace(size=12)])

    monkeypatch.setattr(huggingface_hub, 'HfApi', Api)
    assert mlxt._expected_bytes('r') == 42
    monkeypatch.setattr(huggingface_hub, 'HfApi', lambda: (_ for _ in ()).throw(OSError('offline')))
    assert mlxt._expected_bytes('r') is None
