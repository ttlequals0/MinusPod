"""One-line cut summary appended to served descriptions of processed episodes."""
from utils.time import format_duration


def format_cut_summary(ads_removed, original_duration, new_duration) -> str:
    """`<p>3 ads removed (4:12)</p>`; empty when the episode has no processed result."""
    if ads_removed is None or original_duration is None or new_duration is None:
        return ''
    if ads_removed <= 0:
        return '<p>No ads removed</p>'
    noun = 'ad' if ads_removed == 1 else 'ads'
    seconds = round(max(0, original_duration - new_duration))
    suffix = f' ({format_duration(seconds)})' if seconds else ''
    return f'<p>{ads_removed} {noun} removed{suffix}</p>'


def append_cut_summary(description: str | None, summary: str) -> str:
    parts = [description or '', summary]
    return '\n\n'.join(p for p in parts if p)
