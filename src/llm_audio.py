"""Audio content parts for LLM requests: clip type, per-provider encoding, rejection check."""
import base64
import math
from dataclasses import dataclass

from config import PROVIDER_OPENAI_COMPATIBLE, PROVIDER_OPENROUTER

# Providers with an audio encoder; every other provider stays text only.
AUDIO_ENCODER_PROVIDERS = frozenset({PROVIDER_OPENAI_COMPATIBLE, PROVIDER_OPENROUTER})

# Duration estimate for token reservation; to be checked against the first model measured.
AUDIO_TOKENS_PER_SECOND = 32
# Clips are mono 32 kbps mp3, so seconds follow from the byte count.
MP3_BYTES_PER_SECOND = 4000
AUDIO_PART_TYPE = 'input_audio'

_STATUS_NOT_ABOUT_CONTENT = frozenset({401, 403, 404, 408, 413, 429})
_SIZE_WORDS = ('too large', 'too big', 'too long', 'payload', 'request size', 'exceed', 'maximum')
_AUDIO_REJECTION_WORDS = ('audio', 'modalit', 'content part', 'content type', 'multimodal')


@dataclass(frozen=True)
class AudioClip:
    """One encoded clip and the episode-time range it covers."""
    data: bytes
    format: str
    start: float
    end: float


def provider_encodes_audio(provider: str | None) -> bool:
    return provider in AUDIO_ENCODER_PROVIDERS


def audio_part(clip: AudioClip) -> dict:
    return {'type': AUDIO_PART_TYPE, AUDIO_PART_TYPE: {
        'data': base64.b64encode(clip.data).decode('ascii'), 'format': clip.format}}


def user_content(prompt: str, clips, provider: str | None):
    """The user message content: the bare prompt, or a part list when the provider can take the clips."""
    if not clips or not provider_encodes_audio(provider):
        return prompt
    return [{'type': 'text', 'text': prompt}, *(audio_part(clip) for clip in clips)]


def strip_audio(messages: list[dict]) -> list[dict]:
    """The messages with audio parts removed; a message left with one text part becomes a plain string."""
    out = []
    for message in messages:
        content = message.get('content')
        if not isinstance(content, list):
            out.append(message)
            continue
        text = [part for part in content if not _is_audio_part(part)]
        if len(text) == len(content):
            out.append(message)
            continue
        only = text[0].get('text', '') if len(text) == 1 and text[0].get('type') == 'text' else text
        out.append({**message, 'content': only})
    return out


def has_audio(messages: list[dict]) -> bool:
    return any(isinstance(m.get('content'), list) and any(_is_audio_part(p) for p in m['content'])
               for m in messages)


def _is_audio_part(part) -> bool:
    return isinstance(part, dict) and part.get('type') == AUDIO_PART_TYPE


def audio_part_seconds(part: dict) -> float:
    """Seconds an encoded part covers, from its base64 length (4 base64 chars carry 3 bytes)."""
    data = (part.get(AUDIO_PART_TYPE) or {}).get('data') or ''
    return (len(data) * 3 // 4 - (len(data) - len(data.rstrip('=')))) / MP3_BYTES_PER_SECOND


def content_chars_and_audio_tokens(content) -> tuple[int, int]:
    """(text characters, estimated audio tokens) of one message content, audio parts excluded from the characters."""
    if isinstance(content, str):
        return len(content), 0
    if not isinstance(content, list):
        return len(str(content)), 0
    chars, tokens = 0, 0
    for part in content:
        if _is_audio_part(part):
            tokens += math.ceil(audio_part_seconds(part) * AUDIO_TOKENS_PER_SECOND)
        elif isinstance(part, dict) and part.get('type') == 'text':
            chars += len(part.get('text') or '')
        else:
            chars += len(str(part))
    return chars, tokens


def is_audio_rejection(error: Exception) -> bool:
    """True for a 4xx that names the audio or content part; a size error is per call, not a refusal."""
    status = getattr(error, 'status_code', None)
    if not isinstance(status, int) or not 400 <= status < 500 or status in _STATUS_NOT_ABOUT_CONTENT:
        return False
    text = str(error).lower()
    if any(word in text for word in _SIZE_WORDS):
        return False
    return any(word in text for word in _AUDIO_REJECTION_WORDS)
