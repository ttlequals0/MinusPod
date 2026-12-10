"""Unit tests for config.resolve_feed_cue_settings.

Per-feed override beats global for each of the 7 knobs, NULL falls back to global then code default,
all 7 values come from one db getter call, and a DB exception falls back to defaults."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..', 'src'))

from config import (
    resolve_feed_cue_settings,
    AUDIO_CUE_SNAP_CONFIDENCE,
    AUDIO_CUE_BLOCK_REACH_SECONDS,
    AUDIO_CUE_PAIR_MIN_BREAK_SECONDS,
    AUDIO_CUE_PAIR_MAX_BREAK_SECONDS,
    AUDIO_CUE_PAIR_MAX_BREAK_FRACTION,
)
from ad_detector.cue_boundary_snap import DEFAULT_SNAP_LEAD_SECONDS, DEFAULT_SNAP_LAG_SECONDS

_CREATE_FROM_PAIRS_DEFAULT = False


class _DB:
    """Minimal DB stub for resolver tests."""

    def __init__(self, overrides=None, global_vals=None, getter_call_count=None):
        # overrides: dict of column_name -> value (None means NULL / not set)
        self._overrides = overrides or {}
        self._global = global_vals or {}
        self._call_count = getter_call_count  # mutable list for tracking

    def get_podcast_cue_settings_overrides(self, podcast_id):
        if self._call_count is not None:
            self._call_count.append(1)
        return {
            'cue_create_from_pairs_override': self._overrides.get('cue_create_from_pairs_override'),
            'cue_cut_matches_override': self._overrides.get('cue_cut_matches_override'),
            'cue_pair_min_break_override': self._overrides.get('cue_pair_min_break_override'),
            'cue_pair_max_break_override': self._overrides.get('cue_pair_max_break_override'),
            'cue_pair_max_break_fraction_override': self._overrides.get('cue_pair_max_break_fraction_override'),
            'cue_snap_confidence_override': self._overrides.get('cue_snap_confidence_override'),
            'cue_snap_lead_override': self._overrides.get('cue_snap_lead_override'),
            'cue_snap_lag_override': self._overrides.get('cue_snap_lag_override'),
            'cue_block_reach_override': self._overrides.get('cue_block_reach_override'),
        }

    def get_setting_bool(self, key, default=False):
        return self._global.get(key, default)

    def get_setting_float(self, key, default=0.0):
        return self._global.get(key, default)


class _ErrorDB:
    """All DB calls raise, simulating total DB failure."""

    def get_podcast_cue_settings_overrides(self, podcast_id):
        raise RuntimeError('db error')

    def get_setting_bool(self, key, default=False):
        raise RuntimeError('db error')

    def get_setting_float(self, key, default=0.0):
        raise RuntimeError('db error')


class _OverrideErrorDB(_DB):
    """Override read raises but global reads succeed normally."""

    def get_podcast_cue_settings_overrides(self, podcast_id):
        raise RuntimeError('override read failed')


# Override wins

def test_create_from_pairs_override_wins():
    db = _DB(overrides={'cue_create_from_pairs_override': 1},
             global_vals={'audio_cue_create_from_pairs': False})
    result = resolve_feed_cue_settings(db, 1)
    assert result['create_from_pairs'] is True


def test_create_from_pairs_override_force_off():
    db = _DB(overrides={'cue_create_from_pairs_override': 0},
             global_vals={'audio_cue_create_from_pairs': True})
    result = resolve_feed_cue_settings(db, 1)
    assert result['create_from_pairs'] is False


def test_pair_min_break_override_wins():
    db = _DB(overrides={'cue_pair_min_break_override': 15.0},
             global_vals={'audio_cue_pair_min_break_seconds': 30.0})
    assert resolve_feed_cue_settings(db, 1)['pair_min_break'] == 15.0


def test_pair_max_break_override_wins():
    db = _DB(overrides={'cue_pair_max_break_override': 120.0},
             global_vals={'audio_cue_pair_max_break_seconds': 480.0})
    assert resolve_feed_cue_settings(db, 1)['pair_max_break'] == 120.0


def test_pair_max_break_fraction_override_wins():
    db = _DB(overrides={'cue_pair_max_break_fraction_override': 0.3},
             global_vals={'audio_cue_pair_max_break_fraction': 0.5})
    assert resolve_feed_cue_settings(db, 1)['pair_max_break_fraction'] == 0.3


def test_snap_confidence_override_wins():
    db = _DB(overrides={'cue_snap_confidence_override': 0.70},
             global_vals={'audio_cue_snap_confidence': 0.80})
    assert resolve_feed_cue_settings(db, 1)['snap_confidence'] == 0.70


def test_snap_lead_override_wins():
    db = _DB(overrides={'cue_snap_lead_override': 5.0},
             global_vals={'audio_cue_snap_lead_seconds': 10.0})
    assert resolve_feed_cue_settings(db, 1)['snap_lead'] == 5.0


def test_snap_lag_override_wins():
    db = _DB(overrides={'cue_snap_lag_override': 2.0},
             global_vals={'audio_cue_snap_lag_seconds': 4.0})
    assert resolve_feed_cue_settings(db, 1)['snap_lag'] == 2.0


def test_block_reach_override_wins():
    db = _DB(overrides={'cue_block_reach_override': 180.0},
             global_vals={'audio_cue_block_reach_seconds': 60.0})
    assert resolve_feed_cue_settings(db, 1)['block_reach'] == 180.0


def test_block_reach_zero_override_turns_feed_off():
    db = _DB(overrides={'cue_block_reach_override': 0.0},
             global_vals={'audio_cue_block_reach_seconds': 60.0})
    assert resolve_feed_cue_settings(db, 1)['block_reach'] == 0.0


def test_null_block_reach_uses_global():
    db = _DB(global_vals={'audio_cue_block_reach_seconds': 90.0})
    assert resolve_feed_cue_settings(db, 1)['block_reach'] == 90.0


# NULL override falls back to global

def test_null_override_uses_global_create_from_pairs():
    db = _DB(overrides={'cue_create_from_pairs_override': None},
             global_vals={'audio_cue_create_from_pairs': True})
    assert resolve_feed_cue_settings(db, 1)['create_from_pairs'] is True


def test_null_override_uses_global_snap_confidence():
    db = _DB(overrides={'cue_snap_confidence_override': None},
             global_vals={'audio_cue_snap_confidence': 0.90})
    assert resolve_feed_cue_settings(db, 1)['snap_confidence'] == 0.90


def test_null_override_uses_global_pair_min_break():
    db = _DB(overrides={'cue_pair_min_break_override': None},
             global_vals={'audio_cue_pair_min_break_seconds': 45.0})
    assert resolve_feed_cue_settings(db, 1)['pair_min_break'] == 45.0


# NULL override + no global falls back to code default

def test_all_null_uses_code_defaults():
    db = _DB()  # no overrides, no globals
    result = resolve_feed_cue_settings(db, 1)
    assert result['create_from_pairs'] is _CREATE_FROM_PAIRS_DEFAULT
    assert result['pair_min_break'] == AUDIO_CUE_PAIR_MIN_BREAK_SECONDS
    assert result['pair_max_break'] == AUDIO_CUE_PAIR_MAX_BREAK_SECONDS
    assert result['pair_max_break_fraction'] == AUDIO_CUE_PAIR_MAX_BREAK_FRACTION
    assert result['snap_confidence'] == AUDIO_CUE_SNAP_CONFIDENCE
    assert result['snap_lead'] == DEFAULT_SNAP_LEAD_SECONDS
    assert result['snap_lag'] == DEFAULT_SNAP_LAG_SECONDS
    assert result['block_reach'] == AUDIO_CUE_BLOCK_REACH_SECONDS == 0.0


# Single getter call

def test_one_db_read_for_all_seven():
    """Resolver must fetch all 7 overrides in one db call."""
    call_count = []
    db = _DB(getter_call_count=call_count)
    resolve_feed_cue_settings(db, 1)
    assert len(call_count) == 1, (
        f"Expected 1 db getter call, got {len(call_count)}"
    )


# podcast_id=None skips override lookup

def test_no_podcast_id_skips_override():
    db = _DB(overrides={'cue_snap_confidence_override': 0.50},
             global_vals={'audio_cue_snap_confidence': 0.88})
    result = resolve_feed_cue_settings(db, None)
    assert result['snap_confidence'] == 0.88


# Override-read failure falls through to globals (not code defaults)

def test_override_error_still_uses_globals():
    """Override read raises -> resolver falls through to global DB settings."""
    db = _OverrideErrorDB(
        global_vals={
            'audio_cue_create_from_pairs': True,
            'audio_cue_snap_confidence': 0.77,
            'audio_cue_snap_lead_seconds': 3.5,
            'audio_cue_snap_lag_seconds': 1.5,
            'audio_cue_block_reach_seconds': 120.0,
            'audio_cue_pair_min_break_seconds': 12.0,
            'audio_cue_pair_max_break_seconds': 200.0,
            'audio_cue_pair_max_break_fraction': 0.4,
        }
    )
    result = resolve_feed_cue_settings(db, 1)
    assert result['create_from_pairs'] is True
    assert result['snap_confidence'] == 0.77
    assert result['snap_lead'] == 3.5
    assert result['snap_lag'] == 1.5
    assert result['block_reach'] == 120.0
    assert result['pair_min_break'] == 12.0


def test_override_error_logs_warning(caplog):
    """Override read failure must emit a logger.warning."""
    import logging
    db = _OverrideErrorDB(global_vals={})
    with caplog.at_level(logging.WARNING, logger='config'):
        resolve_feed_cue_settings(db, 1)
    assert any('override read failed' in r.message or 'override' in r.message.lower()
               for r in caplog.records), (
        f"Expected a warning about override read failure; got: {[r.message for r in caplog.records]}"
    )


def test_no_db_returns_defaults():
    result = resolve_feed_cue_settings(None, None)
    assert result['create_from_pairs'] is _CREATE_FROM_PAIRS_DEFAULT
    assert result['pair_min_break'] == AUDIO_CUE_PAIR_MIN_BREAK_SECONDS


def test_cut_matches_override_wins_over_global():
    db = _DB(overrides={'cue_cut_matches_override': 1},
             global_vals={'audio_cue_cut_matches': False})
    assert resolve_feed_cue_settings(db, 1)['cut_matches'] is True
    db = _DB(overrides={'cue_cut_matches_override': 0},
             global_vals={'audio_cue_cut_matches': True})
    assert resolve_feed_cue_settings(db, 1)['cut_matches'] is False


def test_cut_matches_inherits_global_and_defaults_off():
    assert resolve_feed_cue_settings(_DB(), 1)['cut_matches'] is False
    db = _DB(global_vals={'audio_cue_cut_matches': True})
    assert resolve_feed_cue_settings(db, 1)['cut_matches'] is True
    assert resolve_feed_cue_settings(None, 1)['cut_matches'] is False


def test_block_reach_override_column_round_trips_through_the_database(temp_db):
    pid = temp_db.create_podcast('feed', 'http://x/rss', 'Feed')
    assert temp_db.get_podcast_cue_settings_overrides(pid)['cue_block_reach_override'] is None
    temp_db.update_podcast('feed', cue_block_reach_override=150.0)
    assert resolve_feed_cue_settings(temp_db, pid)['block_reach'] == 150.0
    temp_db.update_podcast('feed', cue_block_reach_override=None)
    assert resolve_feed_cue_settings(temp_db, pid)['block_reach'] == 0.0
