"""YouTube caption tracks (json3) as transcript segments."""
import glob
import json
import logging
import os
import re

from utils.language import LANGUAGE_CODE_RE

logger = logging.getLogger(__name__)

MIN_EVENT_S = 0.5
# yt-dlp's language_preference for the original audio track; the default dub scores 5.
ORIGINAL_LANGUAGE_PREFERENCE = 10
_UNKNOWN_LANGUAGES = frozenset({'auto', 'und', 'mul', 'zxx', 'mis'})
_CUE_WORDS = (r'music|applause|laughter|laughs|laughing|inaudible|crosstalk|cheering|singing|sighs|'
              r'foreign language|silence|noise')
_NOISE = re.compile(
    rf'\[[^\]]*(?:{_CUE_WORDS})[^\]]*\]|\([^)]*(?:{_CUE_WORDS})[^)]*\)|>{{2,}}', re.IGNORECASE)


def _clean(text: str) -> str:
    """Drop speaker-change markers and bracketed or parenthesized sound cues (not spoken asides)."""
    return ' '.join(_NOISE.sub(' ', text or '').split())


def base_language(value) -> str | None:
    """Two or three letter language code of a tag like 'en-US'; None for auto, empty or an unknown-language marker."""
    code = str(value or '').strip().lower().replace('_', '-').split('-')[0]
    return code if LANGUAGE_CODE_RE.match(code) and code not in _UNKNOWN_LANGUAGES else None


def video_language(info: dict) -> str | None:
    """The video's original language from a yt-dlp info dict: its `language`, else the original audio format's."""
    code = base_language(info.get('language')) if '+' not in str(info.get('language') or '') else None
    if code:
        return code
    for fmt in info.get('formats') or []:
        if (fmt.get('language_preference') or 0) >= ORIGINAL_LANGUAGE_PREFERENCE:
            code = base_language(fmt.get('language'))
            if code:
                return code
    return None


def pick_file(directory: str, video_id: str, language: str | None) -> str | None:
    """The caption file in `language`, original track first; with no language, the only track there is."""
    lang = base_language(language)
    if lang:
        for name in (f'{video_id}.{lang}-orig.json3', f'{video_id}.{lang}.json3'):
            path = os.path.join(directory, name)
            if os.path.exists(path):
                return path
        present = sorted(os.path.basename(f)[len(video_id) + 1:-len('.json3')]
                         for f in glob.glob(os.path.join(directory, f'{video_id}.*.json3')))
        logger.info(f"No {lang} caption track for {video_id} (tracks present: {', '.join(present) or 'none'})")
        return None
    found = sorted(glob.glob(os.path.join(directory, f'{video_id}.*.json3')))
    if len(found) == 1:
        logger.info(f"No caption language known for {video_id}; using its only track {os.path.basename(found[0])}")
        return found[0]
    if found:
        logger.warning(f"Cannot tell which of {len(found)} caption tracks is the original language of {video_id}; "
                       f"not using any, so the episode is transcribed instead")
    return None


def json3_to_segments(data: dict) -> list[dict]:
    """Convert json3 events to Whisper-shaped segments; events under MIN_EVENT_S join the previous one."""
    segments: list[dict] = []
    for event in data.get('events') or []:
        segs = [(seg, _clean(seg.get('utf8'))) for seg in event.get('segs') or []]
        start_ms = int(event.get('tStartMs') or 0)
        dur_ms = int(event.get('dDurationMs') or 0)
        words = []
        for i, (seg, text) in enumerate(segs):
            if not text:
                continue
            w_start = start_ms + int(seg.get('tOffsetMs') or 0)
            nxt = next((s for s, t in segs[i + 1:] if t), None)
            w_end = start_ms + int(nxt.get('tOffsetMs') or 0) if nxt and nxt.get('tOffsetMs') is not None else start_ms + dur_ms
            words.append({'word': text, 'start': w_start / 1000.0, 'end': max(w_end, w_start) / 1000.0})
        if not words:
            continue
        if segments and dur_ms / 1000.0 < MIN_EVENT_S:
            prev = segments[-1]
            prev['words'].extend(words)
            prev['end'] = max(prev['end'], words[-1]['end'])
            prev['text'] = ' '.join(w['word'] for w in prev['words'])
            continue
        segments.append({'start': start_ms / 1000.0, 'end': max((start_ms + dur_ms) / 1000.0, words[-1]['end']),
                         'text': ' '.join(w['word'] for w in words), 'words': words})
    return segments


def load_segments(path: str | None) -> list[dict]:
    if not path or not os.path.exists(path):
        return []
    try:
        with open(path, encoding='utf-8') as fh:
            return json3_to_segments(json.load(fh))
    except (OSError, ValueError, TypeError, AttributeError) as exc:
        logger.warning(f"Could not read the caption file, continuing without captions: {exc}")
        return []
