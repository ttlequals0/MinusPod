import io

import pytest

from transcribe_helper import protocol
from transcribe_helper.protocol import (
    BackendError,
    ProtocolError,
    decode_frame,
    encode_frame,
    read_frame,
    validate_request,
    validate_response,
)
from utils.errors import HelperCrashedError, HelperRestartedError, ModelLoadError


def test_round_trip_keeps_floats_and_unicode():
    frame = {'id': 1, 'ev': 'segment', 'start': 0.1 + 0.2, 'end': 1e-9, 'text': 'caf\u00e9 \u65e5\u672c'}
    out = decode_frame(encode_frame(frame))
    assert out == frame
    assert out['start'] == 0.30000000000000004


def test_hostile_text_is_one_line_and_equal():
    frame = {'id': 2, 'ev': 'segment', 'text': 'a\rb\u2028c\nd\ud800e',
             'words': [{'word': '\n', 'start': 0.0, 'end': 1.0}]}
    raw = encode_frame(frame)
    assert raw.count(b'\n') == 1 and raw.endswith(b'\n')
    assert decode_frame(raw) == frame


def test_read_frame_eof_and_oversize(monkeypatch):
    assert read_frame(io.BytesIO(b'')) is None
    monkeypatch.setattr(protocol, 'FRAME_CAP_BYTES', 64)
    with pytest.raises(ProtocolError):
        read_frame(io.BytesIO(b'x' * 200 + b'\n'))


@pytest.mark.parametrize('line', [b'not json\n', b'[1]\n', b'{"id":1}'])
def test_bad_lines_raise_protocol_error(line):
    with pytest.raises(ProtocolError):
        decode_frame(line)


def test_validate_request_and_response():
    for bad in ({'op': 'ping'}, {'id': 1, 'op': 'nope'}):
        with pytest.raises(ProtocolError):
            validate_request(bad)
    for bad in ({'id': 1}, {'id': 1, 'ev': 'nope'}, {'ev': 'done'}):
        with pytest.raises(ProtocolError):
            validate_response(bad)
    assert validate_request({'id': 1, 'op': 'ping'})['op'] == 'ping'
    assert validate_response({'id': 1, 'ev': 'pong'})['ev'] == 'pong'
    assert validate_response({'ev': 'pong'})['ev'] == 'pong'


def test_backend_error_carries_fields():
    err = BackendError('oom', 'CUDA out of memory', exc_type='RuntimeError', model_file_error=True)
    assert (err.kind, err.message, err.exc_type, err.model_file_error) == (
        'oom', 'CUDA out of memory', 'RuntimeError', True)
    assert BackendError('other', 'x').exc_type is None
    assert BackendError('other', 'x').auto_cuda_failed is False
    assert BackendError('other', 'x', auto_cuda_failed=True).auto_cuda_failed is True
    frame = {'id': 1, 'ev': 'error', 'kind': 'other', 'message': 'x', 'auto_cuda_failed': True}
    assert validate_response(frame)['auto_cuda_failed'] is True


def test_helper_errors_are_runtime_errors():
    exc = HelperRestartedError('x')
    assert isinstance(exc, HelperCrashedError) and isinstance(exc, RuntimeError)
    assert not isinstance(exc, ModelLoadError)
    crash = HelperCrashedError('x', -9, ['t'])
    assert str(crash) == 'x' and crash.returncode == -9 and crash.stderr_tail == ['t']
    assert HelperCrashedError('y').stderr_tail == []
