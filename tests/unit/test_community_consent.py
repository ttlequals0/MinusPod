"""Schedule maths and ID helpers of community_consent."""
from datetime import datetime, timezone

import pytest

from community_consent import next_sync_at, public_submitter_id
from config import SETTING_CONSTRAINTS


def _utc(*args):
    return datetime(*args, tzinfo=timezone.utc)


def test_daily_slot_is_minute_of_day_and_moves_past_the_last_success():
    slot = 3 * 1440 + 90  # day part is ignored: 01:30
    assert next_sync_at('daily', slot, None, _utc(2026, 12, 3, 0, 10)) == _utc(2026, 12, 3, 1, 30)
    assert next_sync_at('daily', slot, None, _utc(2026, 12, 3, 2, 0)) == _utc(2026, 12, 4, 1, 30)
    assert next_sync_at('daily', slot, '2026-12-03T01:30:05Z', _utc(2026, 12, 3, 2, 0)) == _utc(2026, 12, 4, 1, 30)
    assert next_sync_at('daily', slot, '2026-12-01T01:30:05Z', _utc(2026, 12, 3, 2, 0)) == _utc(2026, 12, 2, 1, 30)


def test_weekly_slot_is_minute_of_the_week_from_monday():
    slot = 2 * 1440 + 60  # Wednesday 01:00
    assert next_sync_at('weekly', slot, None, _utc(2026, 12, 3, 0, 0)) == _utc(2026, 12, 9, 1, 0)
    assert next_sync_at('weekly', slot, None, _utc(2026, 12, 2, 0, 0)) == _utc(2026, 12, 2, 1, 0)
    assert next_sync_at('weekly', 0, None, _utc(2026, 12, 3, 0, 0)) == _utc(2026, 12, 7, 0, 0)


@pytest.mark.parametrize('value, expected', [('AB' * 32, 'ab' * 32), ('  ' + 'a' * 64 + '\n', 'a' * 64),
                                             ('a' * 63, None), ('g' * 64, None), (None, None), (5, None), ('', None)])
def test_instance_id_constraint_normalizes(value, expected):
    assert SETTING_CONSTRAINTS['community_instance_id'].payload_issue('instanceId', value)[0] == expected


def test_public_submitter_id_is_the_sha256_of_the_id():
    import hashlib
    assert public_submitter_id('a' * 64) == hashlib.sha256(b'a' * 64).hexdigest()
