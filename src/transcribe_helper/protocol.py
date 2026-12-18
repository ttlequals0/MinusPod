"""Newline-delimited JSON wire protocol between the app and the transcription helper."""
import json

FRAME_CAP_BYTES = 64 * 1024 * 1024

OPS = ('load', 'decode', 'cancel', 'ping', 'exit')
EVENTS = ('loaded', 'info', 'segment', 'progress', 'result', 'done', 'error', 'pong')
ERROR_KINDS = ('oom', 'load', 'unavailable', 'cancelled', 'other')
MODE_MLX_WHISPER = 'mlx_whisper'
MODES = ('whisper_batched', 'whisper_sequential', 'parakeet', MODE_MLX_WHISPER)

LOAD_OOM_MESSAGE = 'Whisper model could not be loaded on the GPU at any precision'


class ProtocolError(Exception):
    """A frame is malformed, oversized or out of sequence."""


class Cancelled(Exception):
    """A backend raises this when its cancelled() flag is set."""


class BackendError(Exception):
    def __init__(self, kind: str, message: str, exc_type: str | None = None,
                 model_file_error: bool = False, auto_cuda_failed: bool = False):
        super().__init__(message)
        self.kind = kind
        self.message = message
        self.exc_type = exc_type
        self.model_file_error = model_file_error
        self.auto_cuda_failed = auto_cuda_failed


def encode_frame(frame: dict) -> bytes:
    # ensure_ascii escapes lone surrogates and U+2028 so a readline never splits a frame
    return json.dumps(frame, separators=(',', ':'), ensure_ascii=True).encode('ascii') + b'\n'


def decode_frame(line: bytes) -> dict:
    if not line.endswith(b'\n'):
        raise ProtocolError('frame is not newline terminated')
    try:
        frame = json.loads(line)
    except ValueError as exc:
        raise ProtocolError(f'frame is not valid JSON: {exc}') from exc
    if not isinstance(frame, dict):
        raise ProtocolError('frame is not a JSON object')
    return frame


def read_frame(stream) -> dict | None:
    line = stream.readline(FRAME_CAP_BYTES + 1)
    if not line:
        return None
    if len(line) > FRAME_CAP_BYTES:
        raise ProtocolError('frame exceeds the size cap')
    return decode_frame(line)


def validate_request(frame: dict) -> dict:
    if 'id' not in frame:
        raise ProtocolError('request has no id')
    if frame.get('op') not in OPS:
        raise ProtocolError(f"unknown op: {frame.get('op')!r}")
    return frame


def validate_response(frame: dict) -> dict:
    ev = frame.get('ev')
    if ev not in EVENTS:
        raise ProtocolError(f'unknown event: {ev!r}')
    if 'id' not in frame and ev != 'pong':
        raise ProtocolError('response has no id')
    return frame
