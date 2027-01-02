"""The listener's local day: session parts, month and day masks, today, and streaks."""
from collections.abc import Iterable
from datetime import date, datetime, timedelta, timezone, tzinfo

MS_DAY = 86_400_000
MS_HOUR = 3_600_000
_EPOCH = date(1970, 1, 1)


def local_parts(started_at_ms: int, offset_minutes: int, wall_ms: int) -> list[tuple[int, str, int, int]]:
    """(part, local day, hour, wall ms on that part) for a session; two parts when it crosses local midnight."""
    local_ms = started_at_ms + offset_minutes * 60_000
    day_index, into_day = divmod(local_ms, MS_DAY)
    first_day = _EPOCH + timedelta(days=day_index)
    until = MS_DAY - into_day
    if wall_ms <= until:
        return [(0, first_day.isoformat(), into_day // MS_HOUR, wall_ms)]
    second_day = first_day + timedelta(days=1)
    return [(0, first_day.isoformat(), into_day // MS_HOUR, until), (1, second_day.isoformat(), 0, wall_ms - until)]


def month_of(day: str) -> str:
    return day[:7]


def day_bit(day: str) -> int:
    return 1 << (int(day[8:10]) - 1)


def mask_days(month: str, mask: int) -> list[str]:
    return [f'{month}-{d:02d}' for d in range(1, 32) if mask & (1 << (d - 1))]


def resolve_today(offset_minutes: int | None, latest_session_offset: int | None, zone: tzinfo,
                  now: datetime) -> date:
    """Today for the listener: the requested offset, else the latest session's, else the instance zone."""
    offset = offset_minutes if offset_minutes is not None else latest_session_offset
    if offset is None:
        return now.astimezone(zone).date()
    return (now.astimezone(timezone.utc) + timedelta(minutes=offset)).date()


def streaks(days: Iterable[str], today: date) -> tuple[int, int]:
    """(current, longest) runs of consecutive days; current ends today, or yesterday when today is empty."""
    distinct = sorted({date.fromisoformat(d) for d in days})
    longest = run = 0
    previous = None
    for d in distinct:
        run = run + 1 if previous is not None and d - previous == timedelta(days=1) else 1
        longest = max(longest, run)
        previous = d
    have = set(distinct)
    end = today if today in have else today - timedelta(days=1)
    current = 0
    while end in have:
        current += 1
        end -= timedelta(days=1)
    return current, longest
