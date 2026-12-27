"""Web UI preferences kept on the server: the single table of keys, allowed values and defaults."""
import json
from dataclasses import dataclass
from typing import Any

SETTING_KEY = 'ui_preferences'


@dataclass(frozen=True)
class Pref:
    kind: str  # enum | number_enum | bool | int_range | text
    default: Any
    allowed: tuple = ()
    low: int = 0
    high: int = 0


PREFERENCES: dict[str, Pref] = {
    'theme': Pref('enum', 'system', ('light', 'dark', 'system')),
    'themeId': Pref('text', 'ayu', low=1, high=40),
    'playbackRate': Pref('number_enum', 1, (0.8, 1, 1.25, 1.5, 1.75, 2)),
    'transcriptView': Pref('enum', 'paragraphs', ('paragraphs', 'lines')),
    'transcriptContext': Pref('number_enum', 0, (0, 1, 3)),
    'adInboxPlayWhileDragging': Pref('bool', False),
    'adEditorReviewMode': Pref('enum', 'processed', ('processed', 'original')),
    'dashboardViewMode': Pref('enum', 'grid', ('grid', 'list')),
    'dashboardView': Pref('enum', 'podcasts', ('podcasts', 'episodes')),
    'dashboardEpisodesPerPodcast': Pref('int_range', 3, low=1, high=10),
    'dashboardSortBy': Pref('enum', 'recent', ('recent', 'title')),
    'updateBannerDismissedVersion': Pref('text', '', high=40),
    'whatsNewSeenVersion': Pref('text', '', high=40),
    'patternServerHoldDismissed': Pref('text', '', high=64),
}


def defaults() -> dict:
    return {key: pref.default for key, pref in PREFERENCES.items()}


def _is_number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _has_surrogate(value: str) -> bool:
    return any('\ud800' <= char <= '\udfff' for char in value)


def validate_value(key: str, value):
    """Return the value to store for one key; ValueError (message names the key) when invalid."""
    pref = PREFERENCES.get(key)
    if pref is None:
        raise ValueError(f'Unknown preference: {key}')
    if pref.kind == 'enum':
        if isinstance(value, str) and value in pref.allowed:
            return value
        raise ValueError(f'{key} must be one of: {", ".join(pref.allowed)}')
    if pref.kind == 'number_enum':
        if _is_number(value):
            for allowed in pref.allowed:
                if value == allowed:
                    return allowed
        raise ValueError(f'{key} must be one of: {", ".join(str(a) for a in pref.allowed)}')
    if pref.kind == 'bool':
        if isinstance(value, bool):
            return value
        raise ValueError(f'{key} must be true or false')
    if pref.kind == 'int_range':
        if (_is_number(value) and pref.low <= value <= pref.high
                and (isinstance(value, int) or value.is_integer())):
            return int(value)
        raise ValueError(f'{key} must be a whole number from {pref.low} to {pref.high}')
    if isinstance(value, str) and pref.low <= len(value) <= pref.high and not _has_surrogate(value):
        return value
    raise ValueError(f'{key} must be a string of {pref.low} to {pref.high} valid characters')


def validate_changes(changes) -> dict:
    """Validate a partial update as a whole; None for a key means reset it. Raises ValueError."""
    if not isinstance(changes, dict):
        raise ValueError('Request body must be a JSON object')
    return {key: None if value is None and key in PREFERENCES else validate_value(key, value)
            for key, value in changes.items()}


def stored(db) -> dict:
    """Explicitly set keys only; entries that no longer validate are ignored."""
    out = {}
    for key, value in (db.get_json_setting(SETTING_KEY, {}) or {}).items():
        try:
            out[key] = validate_value(key, value)
        except ValueError:
            continue
    return out


def effective(db) -> dict:
    return {**defaults(), **stored(db)}


def update(db, changes: dict) -> dict:
    """Merge validated changes into storage atomically and return the effective preferences."""
    def merge(raw):
        try:
            current = json.loads(raw) if raw else {}
        except ValueError:
            current = {}
        current = {k: v for k, v in current.items() if k in PREFERENCES} if isinstance(current, dict) else {}
        for key, value in changes.items():
            if value is None:
                current.pop(key, None)
            else:
                current[key] = value
        return json.dumps(current, separators=(',', ':'), sort_keys=True)
    db.merge_setting(SETTING_KEY, merge)
    return effective(db)
