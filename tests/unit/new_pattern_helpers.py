"""Helpers shared by the new-pattern cleanup tests; their fixtures are in conftest.py."""
import time
from unittest.mock import patch

import pattern_cleanup
from pattern_cleanup import NEW_PATTERNS_TRIGGER
from tests.unit.test_pattern_cleanup_service import _pattern


def queued(db, *, queued=True, hard_times='[]', **kwargs):
    """A learned pattern, marked as waiting for its automatic review unless queued is False."""
    kwargs.setdefault('podcast_id', 'example-podcast')
    pattern = _pattern(db, **kwargs)
    if queued:
        conn = db.get_connection()
        conn.execute("UPDATE ad_patterns SET cleanup_queued = ?, cleanup_hard_times = ? WHERE id = ?",
                     (int(time.time()), hard_times, pattern['id']))
        conn.commit()
    return db.get_ad_pattern_by_id(pattern['id'])


def run_pass(db, ids, fake, trigger=NEW_PATTERNS_TRIGGER):
    with patch.object(pattern_cleanup, 'call_llm', fake):
        return pattern_cleanup.run_cleanup(db, trigger=trigger, pattern_ids=ids)


def age(db, pattern_id, seconds):
    """Back-date a queued pattern's marker by `seconds`."""
    db.get_connection().execute("UPDATE ad_patterns SET cleanup_queued = ? WHERE id = ?",
                                (int(time.time()) - seconds, pattern_id))
    db.get_connection().commit()
