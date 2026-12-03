"""Pattern server hold: stamped on a 429, invisible to the LLM queue holds."""
from datetime import timedelta

import community_hold
import rate_limit_hold
from utils.time import ISO_FORMAT, utc_now


def _later(hours):
    return (utc_now() + timedelta(hours=hours)).strftime(ISO_FORMAT)


def test_record_hold_stamps_until_and_since(temp_db):
    until = _later(2)
    assert community_hold.record_hold(temp_db, until) == (until, True)
    active_until, since = community_hold.active_hold(temp_db)
    assert active_until == until and since


def test_later_reset_wins_and_an_earlier_one_never_shortens(temp_db):
    first, later, earlier = _later(2), _later(5), _later(1)
    community_hold.record_hold(temp_db, first)
    since = community_hold.active_hold(temp_db)[1]
    assert community_hold.record_hold(temp_db, later) == (later, False)
    assert community_hold.record_hold(temp_db, earlier) == (later, False)
    assert community_hold.active_hold(temp_db) == (later, since)


def test_expired_hold_reads_as_none_and_clear_expired_removes_it(temp_db):
    temp_db.set_setting(community_hold.HOLD_UNTIL_KEY, _later(-2))
    temp_db.set_setting(community_hold.HOLD_SINCE_KEY, _later(-5))
    assert community_hold.active_hold(temp_db) == (None, None)
    assert community_hold.clear_expired(temp_db) is True
    assert temp_db.get_setting(community_hold.HOLD_UNTIL_KEY) is None
    assert temp_db.get_setting(community_hold.HOLD_SINCE_KEY) is None
    assert community_hold.clear_expired(temp_db) is False


def test_active_hold_is_not_cleared(temp_db):
    community_hold.record_hold(temp_db, _later(3))
    assert community_hold.clear_expired(temp_db) is False
    assert community_hold.active_hold(temp_db)[0] is not None


def test_an_unparseable_reset_changes_nothing(temp_db):
    assert community_hold.record_hold(temp_db, 'soon')[1] is False
    assert community_hold.active_hold(temp_db) == (None, None)


def test_hold_key_is_invisible_to_queue_holds(temp_db):
    community_hold.record_hold(temp_db, _later(6))
    assert community_hold.active_hold(temp_db)[0] is not None
    assert rate_limit_hold.get_any_active_hold(temp_db) == (None, None)
    assert rate_limit_hold.any_hold_active(temp_db) is False
    assert rate_limit_hold.active_held_pairs(temp_db) == set()
    assert not community_hold.HOLD_UNTIL_KEY.startswith(rate_limit_hold.HOLD_UNTIL_KEY)
    assert not community_hold.HOLD_SINCE_KEY.startswith(rate_limit_hold.HOLD_SINCE_KEY)
