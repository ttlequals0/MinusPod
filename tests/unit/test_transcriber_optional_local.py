"""The local faster-whisper stack is optional for the API backend (#795)."""
import logging
import os
import subprocess
import sys
from unittest.mock import patch

import pytest

import config
import transcriber
from config import WHISPER_BACKEND_API, WHISPER_BACKEND_LOCAL
from utils.errors import LocalTranscriptionUnavailableError

REPO_ROOT = os.path.join(os.path.dirname(__file__), '..', '..')


def _settings(backend):
    return {'backend': backend, 'api_base_url': 'http://whisper.example.com',
            'api_key': 'k', 'api_model': 'whisper-1', 'language': 'en'}


@pytest.fixture
def missing_stack(monkeypatch):
    monkeypatch.setattr(config, 'packages_installed', lambda names: 'faster_whisper' not in names)


def test_module_imports_without_local_packages():
    script = (
        "import sys; sys.path.insert(0, 'src');"
        "sys.modules['faster_whisper'] = None; sys.modules['ctranslate2'] = None;"
        "import transcriber;"
        "assert transcriber.local.local_transcription_available('local') is False;"
        "assert not hasattr(transcriber.local, 'WhisperModel')"
    )
    result = subprocess.run([sys.executable, '-c', script], cwd=REPO_ROOT,
                            capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_importing_the_parent_loads_no_model_library():
    script = (
        "import sys; sys.path.insert(0, 'src');"
        "import transcriber, transcriber.local;"
        "bad = {'ctranslate2', 'faster_whisper', 'onnxruntime', 'onnx_asr'} & set(sys.modules);"
        "assert not bad, bad"
    )
    result = subprocess.run([sys.executable, '-c', script], cwd=REPO_ROOT,
                            capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_local_transcribe_raises_actionable_error(missing_stack):
    with patch('transcriber.settings._get_whisper_settings',
               return_value=_settings(WHISPER_BACKEND_LOCAL)):
        with pytest.raises(LocalTranscriptionUnavailableError) as exc:
            transcriber.Transcriber().transcribe('/nonexistent.mp3')
    assert 'WHISPER_BACKEND=openai-api' in str(exc.value)
    assert 'faster_whisper' in str(exc.value)


def test_local_transcribe_chunked_raises_actionable_error(missing_stack):
    t = transcriber.Transcriber()
    with patch('transcriber.settings._get_whisper_settings',
               return_value=_settings(WHISPER_BACKEND_LOCAL)), \
            patch.object(t, 'get_audio_duration', return_value=600.0):
        with pytest.raises(LocalTranscriptionUnavailableError, match='WHISPER_BACKEND=openai-api'):
            t.transcribe_chunked('/nonexistent.mp3')


def test_model_singleton_backstop(missing_stack):
    with pytest.raises(LocalTranscriptionUnavailableError):
        transcriber.local.WhisperModelSingleton.get_instance()


def test_error_text_avoids_classifier_trigger_words(missing_stack):
    with pytest.raises(LocalTranscriptionUnavailableError) as exc:
        transcriber.local._require_local_transcription(WHISPER_BACKEND_LOCAL)
    message = str(exc.value).lower()
    assert 'cuda' not in message
    assert 'oom' not in message


def test_api_backend_skips_the_guard(missing_stack):
    t = transcriber.Transcriber()
    sentinel = [{'start': 0.0, 'end': 1.0, 'text': 'hi'}]
    with patch('transcriber.settings._get_whisper_settings',
               return_value=_settings(WHISPER_BACKEND_API)), \
            patch.object(t, '_transcribe_via_api', return_value=sentinel), \
            patch.object(t, '_transcribe_chunked_parallel_api', return_value=sentinel), \
            patch.object(t, 'get_audio_duration', return_value=600.0):
        assert t.transcribe('/nonexistent.mp3') == sentinel
        assert t.transcribe_chunked('/nonexistent.mp3') == sentinel


def test_local_health_reports_missing_packages(missing_stack, monkeypatch):
    monkeypatch.setattr(transcriber.settings, '_get_whisper_settings', lambda: _settings(WHISPER_BACKEND_LOCAL))
    health = transcriber.local.get_local_transcriber_health()
    assert health['available'] is False
    assert 'faster-whisper' in health['reason']


def test_init_warns_when_local_backend_lacks_packages(missing_stack, caplog):
    with patch('transcriber.settings._get_whisper_settings',
               return_value=_settings(WHISPER_BACKEND_LOCAL)), \
            caplog.at_level(logging.WARNING, logger='transcriber'):
        transcriber.Transcriber()
    warnings = [r for r in caplog.records if 'WHISPER_BACKEND=openai-api' in r.message]
    assert len(warnings) == 1


def test_init_silent_on_api_backend(missing_stack, caplog):
    with patch('transcriber.settings._get_whisper_settings',
               return_value=_settings(WHISPER_BACKEND_API)), \
            caplog.at_level(logging.WARNING, logger='transcriber'):
        transcriber.Transcriber()
    assert not any('WHISPER_BACKEND=openai-api' in r.message for r in caplog.records)


def _overlapping_segments():
    return [
        {'text': 'first part here', 'start': 0.0, 'end': 2.15,
         'words': [{'word': ' first', 'start': 0.0, 'end': 0.5},
                   {'word': ' part', 'start': 0.6, 'end': 1.0},
                   {'word': ' here', 'start': 2.05, 'end': 2.15}]},
        {'text': 'second bit now', 'start': 2.0, 'end': 4.0,
         'words': [{'word': ' second', 'start': 2.0, 'end': 2.5},
                   {'word': ' bit', 'start': 2.6, 'end': 3.0},
                   {'word': ' now', 'start': 3.1, 'end': 4.0}]},
    ]


def test_transcribe_keeps_overlapping_segments_with_different_text():
    t = transcriber.Transcriber()
    with patch('transcriber.settings._get_whisper_settings',
               return_value=_settings(WHISPER_BACKEND_API)), \
            patch.object(t, '_transcribe_via_api', return_value=_overlapping_segments()), \
            patch.object(t, 'get_audio_duration', return_value=60.0):
        out = t.transcribe('/nonexistent.mp3')
    assert [s['text'] for s in out] == ['first part here', 'second bit now']
    assert sum(len(s['words']) for s in out) == 6


def test_transcribe_drops_malformed_segment_and_warns(caplog):
    t = transcriber.Transcriber()
    segs = _overlapping_segments()
    segs[1]['start'] = float('nan')
    with patch('transcriber.settings._get_whisper_settings',
               return_value=_settings(WHISPER_BACKEND_API)), \
            patch.object(t, '_transcribe_via_api', return_value=segs), \
            patch.object(t, 'get_audio_duration', return_value=60.0), \
            caplog.at_level(logging.WARNING, logger='utils.segments'):
        out = t.transcribe('/nonexistent.mp3')
    assert [s['text'] for s in out] == ['first part here']
    assert [r.getMessage() for r in caplog.records if r.name == 'utils.segments'][0].startswith('Dropped 1')
