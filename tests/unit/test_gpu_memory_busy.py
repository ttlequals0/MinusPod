"""A model load that fails for lack of free GPU memory is raised as GpuMemoryBusyError."""
import logging
from collections import deque
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from tests.app_bootstrap import bootstrap

_test_data_dir = bootstrap('gpu_memory_busy_')
import parakeet_transcriber  # noqa: E402
from transcriber import helper  # noqa: E402
from utils.errors import GpuMemoryBusyError, ModelLoadError  # noqa: E402

ONNX_OOM = ('[ONNXRuntimeError] : 1 : FAIL : Exception during initialization: BFCArena::AllocateRawInternal '
            'Failed to allocate memory for requested buffer of size 4194304')


def _raise(message, device, kind='load'):
    with patch.object(helper, 'get_available_gpu_memory_gb', return_value=1.25):
        with pytest.raises(ModelLoadError) as caught:
            helper._raise_for_error({'kind': kind, 'message': message}, 'load', device)
    return caught.value


@pytest.mark.parametrize('message', [
    ONNX_OOM, 'CUDA out of memory. Tried to allocate 2 GiB', 'CUDA_ERROR_OUT_OF_MEMORY', 'cuda: out of memory'])
def test_oom_load_on_cuda_is_gpu_memory_busy(message):
    err = _raise(message, 'cuda')
    assert isinstance(err, GpuMemoryBusyError)
    assert str(err) == ('GPU memory is in use by another process (1.2 GB free); '
                        'the transcription model could not load')
    assert str(err.__cause__) == message
    assert err.model_file_error is False


def test_free_figure_is_omitted_when_unknown():
    with patch.object(helper, 'get_available_gpu_memory_gb', return_value=None):
        assert helper._gpu_busy_message() == (
            'GPU memory is in use by another process; the transcription model could not load')


def test_non_oom_and_cpu_failures_stay_plain_model_load_errors():
    assert type(_raise('model file is corrupt', 'cuda')) is ModelLoadError
    assert type(_raise(ONNX_OOM, 'cpu')) is ModelLoadError
    assert type(_raise(ONNX_OOM, None)) is ModelLoadError


def test_device_auto_fallback_still_catches_it():
    client = MagicMock()
    calls = []

    def load(_client, device, _force):
        calls.append(device)
        if device == 'cuda':
            raise GpuMemoryBusyError('busy')
        return 'cpu-info'

    with patch.object(parakeet_transcriber.helper_model, 'helper_client', return_value=client), \
         patch.object(parakeet_transcriber, 'resolve_whisper_device', return_value='cuda'), \
         patch.object(parakeet_transcriber, 'whisper_device_is_auto', return_value=True), \
         patch.object(parakeet_transcriber, 'note_auto_cuda_failure'), \
         patch.object(parakeet_transcriber.ParakeetModelSingleton, '_load', side_effect=load):
        assert parakeet_transcriber.ParakeetModelSingleton.get_instance() == 'cpu-info'
    assert calls == ['cuda', 'cpu']


def test_blank_helper_stderr_lines_are_not_logged_or_kept(caplog):
    state = SimpleNamespace(stderr_tail=deque(maxlen=5))
    with caplog.at_level(logging.INFO, logger=helper.logger.name):
        helper.HelperClient._on_stderr_line(state, '   ')
        helper.HelperClient._on_stderr_line(state, 'real line')
    assert list(state.stderr_tail) == ['real line']
    assert [r.getMessage() for r in caplog.records] == ['transcription helper stderr: real line']
