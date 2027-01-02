"""Listening positions across audio versions: original-timeline points and conversion to the current cut."""
import json

from utils.time import merge_cut_spans, parse_applied_cuts, shift_for_merged_cuts, unadjust_timestamp

CHAPTER_TOLERANCE = 0.5  # seconds between a saved chapter start and the matching start on the cut


def _replacement_default(cuts: list[dict]) -> float:
    """The beep length for spans that do not carry their own; read only when a span needs it."""
    if all(cut.get('replacement_duration') is not None for cut in cuts):
        return 0.0
    from audio_processor import get_replacement_duration
    return get_replacement_duration()


def to_original(position: float, cuts: list[dict]) -> float:
    """A point on the cut audio as the same point on the original."""
    return position if not cuts else unadjust_timestamp(position, cuts, _replacement_default(cuts))


def to_cut(original: float, cuts: list[dict]) -> float:
    """A point on the original as the point on the cut audio; a point inside a cut maps to the first moment after it."""
    if not cuts:
        return original
    merged = merge_cut_spans(cuts, default_replacement=_replacement_default(cuts))
    for start, end, _n_spans, replacement in merged:
        if start <= original < end:
            return shift_for_merged_cuts(start, merged) + replacement  # past the replacement audio, if any
    return shift_for_merged_cuts(original, merged)


def chapter_starts(chapters_json) -> list[float]:
    """Sorted start times of the chapters stored for a cut."""
    try:
        parsed = json.loads(chapters_json) if isinstance(chapters_json, str) else chapters_json
        chapters = parsed.get('chapters') if isinstance(parsed, dict) else None
        return sorted(float(c['startTime']) for c in chapters or [])
    except (TypeError, ValueError, KeyError, AttributeError):
        return []


def keep_in_chapter(position: float, saved_start: float, starts: list[float]) -> float:
    """The position, or the start of the saved chapter when the position fell in another chapter."""
    if not starts:
        return position
    begin = max((s for s in starts if s <= saved_start + CHAPTER_TOLERANCE), default=None)
    if begin is None:
        return position
    end = next((s for s in starts if s > begin), None)
    return position if position >= begin and (end is None or position < end) else begin


def convert_progress(row: dict, current_version: int | None, context: tuple | None) -> dict:
    """Convert one stored progress row to the current cut.

    row: position_seconds, processed_version, original_position_seconds, audio, chapter_original_start.
    context: (applied_cuts_json, chapters_json) of the current cut, or None when nothing is stored.
    Returns positionSeconds, processedVersion, converted (the position is valid on the current cut) and approximate.
    """
    stored, version = row['position_seconds'], row['processed_version']
    publisher = row.get('audio') == 'publisher'
    original = row.get('original_position_seconds')
    as_stored = {'positionSeconds': stored, 'processedVersion': version, 'converted': False, 'approximate': publisher}
    if not publisher and (version is None or current_version is None or version == current_version):
        return {**as_stored, 'converted': True}
    cuts = parse_applied_cuts(context[0]) if context else None
    if original is None or cuts is None:
        return as_stored
    position = to_cut(original, cuts)
    saved = row.get('chapter_original_start')
    if saved is not None:
        position = keep_in_chapter(position, to_cut(saved, cuts), chapter_starts(context[1]))
    return {'positionSeconds': position, 'processedVersion': current_version, 'converted': True,
            'approximate': publisher}
