"""Processing summary block appended to served descriptions of processed episodes."""
from config import (PROCESSING_MODE_DETECT_ONLY, PROCESSING_MODE_LABELS, PROCESSING_MODE_PASSTHROUGH,
                    PROCESSING_MODE_SKIP_DETECTION)
from utils.time import format_duration


def _cut_line(ads_removed, original_duration, new_duration) -> str:
    """`3 ads removed (4:12)`; empty without both durations. Callers pass a coerced count."""
    if original_duration is None or new_duration is None:
        return ''
    if ads_removed <= 0:
        return 'No ads removed'
    noun = 'ad' if ads_removed == 1 else 'ads'
    seconds = round(max(0, original_duration - new_duration))
    suffix = f' ({format_duration(seconds)})' if seconds else ''
    return f'{ads_removed} {noun} removed{suffix}'


def format_processing_summary(ads_removed, original_duration, new_duration, processed_mode=None) -> str:
    """`<p>` with a cut line and a mode line, empty when neither applies; runs that checked nothing get the mode line only.

    Detect-only cuts nothing, so it gets the mode line only as well."""
    mode_label = PROCESSING_MODE_LABELS.get(processed_mode)
    nothing_checked = processed_mode in (PROCESSING_MODE_PASSTHROUGH, PROCESSING_MODE_DETECT_ONLY) or (
        processed_mode == PROCESSING_MODE_SKIP_DETECTION and not ads_removed)
    lines = []
    if not nothing_checked:
        lines.append(_cut_line(ads_removed, original_duration, new_duration))
    if mode_label:
        lines.append(f'Mode: {mode_label}')
    lines = [line for line in lines if line]
    return f"<p>{'<br>'.join(lines)}</p>" if lines else ''

