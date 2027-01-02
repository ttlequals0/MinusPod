"""The totals of one listening session and their split across local midnight."""
from listening_time import local_parts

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
