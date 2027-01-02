"""The totals of one listening session and their split across local midnight."""
import calendar
import re
from datetime import date

from listening_time import MS_DAY, local_parts

_SPLIT_FIELDS = ('listened_ms', 'saved_by_speed_ms', 'saved_by_trimming_ms', 'skipped_ms', 'saved_by_ad_cuts_ms')


def _ms(seconds) -> int:
    return round(float(seconds or 0) * 1000)


def round_seconds(ms: int) -> int:
    return (ms + 500) // 1000


def session_amounts(session: dict) -> dict:
    """The seven totals in milliseconds, plus the ad time in seconds."""
    wall = _ms(session['wallSeconds'])
    trim = _ms(session.get('trimSavedSeconds'))
    played = max(0, _ms(session['toPositionSeconds']) - _ms(session['fromPositionSeconds']))
    original_from = session.get('originalFromPositionSeconds')
    original_to = session.get('originalToPositionSeconds')
    ad = 0
    if session.get('audio', 'clean') == 'clean' and original_from is not None and original_to is not None:
        ad = max(0, (_ms(original_to) - _ms(original_from)) - played)
    return {
        'listened_ms': wall,
        'saved_by_speed_ms': max(0, played - wall - trim),
        'saved_by_trimming_ms': trim,
        'skipped_ms': _ms(session.get('skippedSeconds')),
        'saved_by_ad_cuts_ms': ad,
        'sessions': 1,
        'episodes_finished': 1 if session.get('endReason') == 'finished' else 0,
        'ad_seconds_saved': ad / 1000,
    }


def session_parts(session: dict) -> list[dict]:
    """One part per local day the session touches; amounts are split so the parts add up exactly."""
    amounts = session_amounts(session)
    wall = amounts['listened_ms']
    spans = local_parts(session['startedAt'], session['utcOffsetMinutes'], wall)
    parts = []
    for part, day, hour, share in spans:
        row = {'part': part, 'day': day, 'hour': hour, 'sessions': 0, 'episodes_finished': 0}
        for field in _SPLIT_FIELDS:
            total = amounts[field]
            if len(spans) == 1:
                row[field] = total
            else:
                first = (total * spans[0][3] + wall // 2) // wall
                row[field] = first if part == 0 else total - first
        parts.append(row)
    parts[0]['sessions'] = 1
    parts[-1]['episodes_finished'] = amounts['episodes_finished']
    return parts


_MONTH_RE = re.compile(r'[0-9]{4}-[0-9]{2}')
_TIME_COLUMNS = ('listened_ms', 'saved_by_speed_ms', 'saved_by_trimming_ms', 'skipped_ms', 'saved_by_ad_cuts_ms')
_COUNT_COLUMNS = ('sessions', 'episodes_finished')
# One row is one show and month. Up to 100 devices (the device limit) listen at once, and audio plays at most 16 times
# faster than the clock (the session speed limit), so no time figure passes month length x 100 x 16.
ROLLUP_TIME_FACTOR = 100 * 16
MAX_ROLLUP_COUNT = 10_000_000  # sessions in one show and month; twice the largest stored-session limit
MAX_ROLLUP_ROWS = 1_000_000  # rollup rows of one profile; SQLite sums one column at a time, so the largest sum is this times the time bound, below 2**63


def rollup_time_bound(days: int) -> int:
    """The most milliseconds one time figure of a rollup row can hold in a month of this many days."""
    return days * MS_DAY * ROLLUP_TIME_FACTOR


def check_rollup_row(month: str, days_mask: int, figures: dict) -> None:
    """Raise ValueError unless the month, day mask and figures of a rollup row are ones statistics can read and sum."""
    if not isinstance(month, str) or not _MONTH_RE.fullmatch(month):
        raise ValueError('month must be YYYY-MM')
    year, number = int(month[:4]), int(month[5:])
    if not date.min.year <= year <= date.max.year or not 1 <= number <= 12:
        raise ValueError('month is outside the supported range')
    days = calendar.monthrange(year, number)[1]
    if type(days_mask) is not int or not 0 <= days_mask < 1 << days:
        raise ValueError('days mask has a day the month does not have')
    for name in _TIME_COLUMNS:
        if type(figures[name]) is not int or not 0 <= figures[name] <= rollup_time_bound(days):
            raise ValueError(f'{name} is more than a month can hold')
    for name in _COUNT_COLUMNS:
        if type(figures[name]) is not int or not 0 <= figures[name] <= MAX_ROLLUP_COUNT:
            raise ValueError(f'{name} is more than a month can hold')
