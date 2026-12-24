"""Cycle-free provider request budgets shared by dispatch and probe paths."""

import json
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from config import get_env_backed_int, get_env_backed_str
from utils.time import ISO_FORMAT, utc_now


def request_token_estimate(payload):
    """No output addend: System One/TypeSafe bills input only, unlike _reserved_tokens' providers."""
    return max(1, len(json.dumps(payload, separators=(',', ':'))) // 2)


def daily_window(tz_name, now):
    """(start of today, start of tomorrow) as UTC datetimes, from local midnight in `tz_name`."""
    zone = ZoneInfo(tz_name)
    today = now.astimezone(zone).date()
    start = datetime.combine(today, time.min, tzinfo=zone)
    end = datetime.combine(today + timedelta(days=1), time.min, tzinfo=zone)
    return start.astimezone(timezone.utc), end.astimezone(timezone.utc)


def manual_rate_limit_caps(credential_slot='primary'):
    if credential_slot == 'secondary':
        keys = ('secondary_provider_requests_per_min',
                'secondary_provider_requests_per_day',
                'secondary_provider_tokens_per_min')
        tz_key = 'secondary_provider_requests_per_day_reset_timezone'
    elif credential_slot == 'primary':
        keys = ('provider_requests_per_min', 'provider_requests_per_day',
                'provider_tokens_per_min')
        tz_key = 'provider_requests_per_day_reset_timezone'
    else:
        keys = tz_key = None
    now = utc_now()
    if keys is None:
        rpm = rpd = tpm = 0
        tz_name = 'UTC'
    else:
        rpm, rpd, tpm = (get_env_backed_int(key, floor=0) for key in keys)
        tz_name = get_env_backed_str(tz_key)
    day_start, day_end = daily_window(tz_name, now)
    return {
        'rpm': rpm, 'rpd': rpd, 'tpm': tpm,
        'minute_since': (now - timedelta(seconds=60)).strftime(ISO_FORMAT),
        'day_since': day_start.strftime(ISO_FORMAT),
        'day_reset_at': day_end,
    }
