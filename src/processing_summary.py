"""Processing summary block appended to served descriptions of processed episodes."""
from config import PROCESSING_MODE_LABELS, PROCESSING_MODE_PASSTHROUGH, PROCESSING_MODE_SKIP_DETECTION


def _format_cut_duration(seconds: int) -> str:
    """Compact unit-letter duration without colons (`45s`, `4m 12s`, `1h 1m 2s`).

    Avoids `M:SS` / `H:MM:SS` so podcast apps do not parse the saved duration
    as a show-notes chapter timestamp.
    """
    hours, remainder = divmod(seconds, 3600)
    minutes, secs = divmod(remainder, 60)
    parts = []
    if hours:
        parts.append(f'{hours}h')
    if minutes:
        parts.append(f'{minutes}m')
    if secs or not parts:
        parts.append(f'{secs}s')
    return ' '.join(parts)


def _cut_line(ads_removed, original_duration, new_duration) -> str:
    """`3 ads removed (4m 12s)`; empty without both durations. Callers pass a coerced count."""
    if original_duration is None or new_duration is None:
        return ''
    if ads_removed <= 0:
        return 'No ads removed'
    noun = 'ad' if ads_removed == 1 else 'ads'
    seconds = round(max(0, original_duration - new_duration))
    suffix = f' ({_format_cut_duration(seconds)})' if seconds else ''
    return f'{ads_removed} {noun} removed{suffix}'


def format_processing_summary(ads_removed, original_duration, new_duration, processed_mode=None) -> str:
    """`<p>` with a cut line and a mode line, empty when neither applies; runs that checked nothing get the mode line only."""
    mode_label = PROCESSING_MODE_LABELS.get(processed_mode)
    nothing_checked = processed_mode == PROCESSING_MODE_PASSTHROUGH or (
        processed_mode == PROCESSING_MODE_SKIP_DETECTION and not ads_removed)
    lines = []
    if not nothing_checked:
        lines.append(_cut_line(ads_removed, original_duration, new_duration))
    if mode_label:
        lines.append(f'Mode: {mode_label}')
    lines = [line for line in lines if line]
    return f"<p>{'<br>'.join(lines)}</p>" if lines else ''

