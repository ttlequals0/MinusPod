"""Fixtures shared by the unit tests of the new-pattern cleanup pass."""
from unittest.mock import patch

import pytest


@pytest.fixture
def on(temp_db):
    temp_db.set_setting('pattern_cleanup_enabled', 'true')
    temp_db.set_setting('pattern_cleanup_auto_apply_new', 'true')
    return temp_db


@pytest.fixture
def live_route():
    import pattern_cleanup
    from tests.unit.test_pattern_cleanup_service import LIVE, ORIGINAL_ROUTE
    with patch.object(pattern_cleanup, 'resolve_route', return_value=ORIGINAL_ROUTE), \
            patch.object(pattern_cleanup, '_live_route', return_value=LIVE), \
            patch.object(pattern_cleanup, '_busy_slots', return_value=0):
        yield
