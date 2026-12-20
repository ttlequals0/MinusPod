import html
import json
import re
from bisect import bisect_right

from config import title_matches_skip_patterns
from utils.prompt import strip_html
from utils.time import merge_cut_spans, parse_timestamp, shift_for_merged_cuts

TO_END = 'to_end'
TO_NEXT = 'to_next'
TRIM_MODES = (TO_END, TO_NEXT)
END_SNAP_SECONDS = 1.0

# Applied to one line; the title is stripped by the caller so no trailing-space backtracking is needed.
_LINE = re.compile(r'^\s*[(\[]?(\d{1,2}:\d{2}(?::\d{2})?)[)\]]?\s*(?:[-:\u2013\u2014]+\s*)?(\S.*)$')

_LONG_BLANK_RUN = re.compile(r'[^\S\n]{9,}')
_BLANK_LINES = re.compile(r'(?:[^\S\n]{0,8}\n){3,}')

# What follows a "10:00 AM" clock time, which is not an episode offset.
CLOCK_TIME_SUFFIX = r'\s*[AaPp]\.?[Mm]\b'

# Chapter-line position only (as _LINE); clock times are left alone.
_TOKEN = re.compile(
    r'((?:^|[\n>])[^\S\n]{0,32}[(\[]?)(\d{1,2}):(\d{2})(?::(\d{2}))?(?![\d:])(?!' + CLOCK_TIME_SUFFIX + ')')


_BLANK_RUNS = re.compile(_LONG_BLANK_RUN.pattern + '|' + _BLANK_LINES.pattern)


def _collapse_with_offsets(text):
    """Return (collapsed, spans); each span is (collapsed_start, original_start, length) of unchanged text."""
    out, spans, pos, size = [], [], 0, 0
    for match in _BLANK_RUNS.finditer(text):
        if match.start() > pos:
            spans.append((size, pos, match.start() - pos))
            out.append(text[pos:match.start()])
            size += match.start() - pos
        repl = '\n\n' if '\n' in match.group(0) else ' '
        out.append(repl)
        size += len(repl)
        pos = match.end()
    spans.append((size, pos, len(text) - pos))
    out.append(text[pos:])
    return ''.join(out), spans


def collapse_description_whitespace(text):
    """Shrink long whitespace runs and blank-line runs so the timestamp regexes stay linear on hostile text."""
    if not text:
        return text
    return _collapse_with_offsets(text)[0]


def has_chapter_timestamp(description) -> bool:
    """True when the description has a token remap_description_timestamps may rewrite."""
    return bool(description) and _TOKEN.search(collapse_description_whitespace(description)) is not None


def parse_description_timestamps(description_html):
    """Return sorted (seconds, title) pairs from timestamp lines at line start."""
    anchors = {}
    for line in collapse_description_whitespace(html.unescape(strip_html(description_html))).splitlines():
        match = _LINE.match(line)
        if not match:
            continue
        title = match.group(2).strip()
        if title:
            anchors.setdefault(parse_timestamp(match.group(1)), title)
    return sorted(anchors.items())


def _snap_end(end, episode_duration):
    """Snap an end within END_SNAP_SECONDS of the episode end onto it."""
    return episode_duration if episode_duration - end <= END_SNAP_SECONDS else end


def _trim_spans(anchors, pattern, mode, episode_duration, skip=frozenset()):
    """(start, end, title) per anchor not in skip matching pattern; to_end keeps the first, to_next merges touching spans."""
    if not pattern or not anchors or not episode_duration or episode_duration <= 0:
        return []
    patterns_json = json.dumps([pattern])
    spans = []
    for index, (start, title) in enumerate(anchors):
        if (start in skip or start >= episode_duration
                or not title_matches_skip_patterns(title, patterns_json)):
            continue
        end = episode_duration
        if mode == TO_NEXT and index + 1 < len(anchors):
            end = min(anchors[index + 1][0], episode_duration)
        if end <= start:
            continue
        if mode != TO_NEXT:
            return [(start, _snap_end(end, episode_duration), title)]
        # Mirrors merge_cut_spans but keeps titles; unsnapped ends so only truly adjacent chapters merge.
        if spans and start <= spans[-1][1]:
            spans[-1] = (spans[-1][0], max(spans[-1][1], end), spans[-1][2])
        else:
            spans.append((start, end, title))
    if spans:
        last = spans[-1]
        spans[-1] = (last[0], _snap_end(last[1], episode_duration), last[2])
    return spans


def description_trim_spans(description, pattern, mode, episode_duration):
    """Return (start, end, title) for each description chapter the rule cuts."""
    return _trim_spans(parse_description_timestamps(description), pattern, mode, episode_duration)


def chapter_trim_spans(chapters, pattern, mode, episode_duration, skip_starts=()):
    """description_trim_spans for {startTime, title} dicts; skip_starts never match but still end the previous."""
    anchors = sorted(
        (float(ch['startTime']), ch['title']) for ch in chapters or []
        if ch.get('title') and ch.get('startTime') is not None)
    return _trim_spans(anchors, pattern, mode, episode_duration,
                       skip={float(s) for s in skip_starts})


def _format_like(seconds, first, second, third):
    """Format seconds in the shape of the original token groups."""
    total = int(seconds)
    hours, rest = divmod(total, 3600)
    minutes, secs = divmod(rest, 60)
    if third is not None:
        return f"{hours:0{len(first)}d}:{minutes:02d}:{secs:02d}"
    total_minutes = total // 60
    return f"{total_minutes:0{len(first)}d}:{secs:02d}"


def remap_description_timestamps(description, cuts, *, replacement_duration):
    """Shift every timestamp token in a description onto the post-cut timeline."""
    if not description or not cuts:
        return description
    collapsed, spans = _collapse_with_offsets(description)
    merged = merge_cut_spans(cuts, default_replacement=replacement_duration)

    starts = [span[0] for span in spans]

    def _original_index(index):
        collapsed_start, original_start, length = spans[max(bisect_right(starts, index) - 1, 0)]
        if collapsed_start <= index < collapsed_start + length:
            return original_start + index - collapsed_start
        raise ValueError('timestamp digits fall inside collapsed whitespace')

    pieces, last = [], 0
    for match in _TOKEN.finditer(collapsed):
        prefix, first, second, third = match.groups()
        if int(second) >= 60 or (third is not None and int(third) >= 60):
            continue
        if third is None:
            original = int(first) * 60 + int(second)
        else:
            original = int(first) * 3600 + int(second) * 60 + int(third)
        shifted = shift_for_merged_cuts(original, merged)
        start = _original_index(match.start(2))
        end = _original_index(match.end() - 1) + 1
        pieces.append(description[last:start])
        pieces.append(_format_like(shifted, first, second, third))
        last = end
    pieces.append(description[last:])
    return ''.join(pieces)
