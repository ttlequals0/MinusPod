"""processed_mode: the mode a run used is written at finalize and left alone by a standalone recut."""
import json
import os
import sys
import tempfile
from contextlib import ExitStack
from unittest.mock import MagicMock, patch

os.environ.setdefault('MINUSPOD_DATA_DIR', tempfile.mkdtemp(prefix='processed_mode_test_'))
os.environ.setdefault('SECRET_KEY', 'test-secret')
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..', 'src'))

import pytest  # noqa: E402

import main_app.processing as processing  # noqa: E402
from config import DETECTION_MODE_CUE_ONLY, DETECTION_MODE_KEEP_CONTENT  # noqa: E402
from main_app.pipeline import admission, finalize, recut  # noqa: E402
from tests.unit.pipeline_run_support import _row, _run_pipeline  # noqa: E402
from tests.unit.test_passthrough_and_website import _run_passthrough  # noqa: E402


@pytest.mark.parametrize('row,expected', [
    (_row(), 'standard'),
    (_row(mode=DETECTION_MODE_KEEP_CONTENT), 'keep_content'),
    (_row(skip=1), 'skip_detection'),
    (_row(mode=DETECTION_MODE_CUE_ONLY), 'cue_only'),
])
def test_finalize_gets_the_resolved_mode(row, expected):
    m = _run_pipeline(row)
    assert m['result'] is True
    assert m['finalize'].call_args.kwargs['run_stats']['processed_mode'] == expected


def test_in_run_recut_carries_the_run_mode():
    m = _run_pipeline(_row(mode=DETECTION_MODE_KEEP_CONTENT), approval_recut=True)
    assert m['recut'].call_args.kwargs['run_stats']['processed_mode'] == 'keep_content'


def test_passthrough_finalizes_as_passthrough():
    _, _, finalize_mock, *_ = _run_passthrough(podcast={})
    assert finalize_mock.call_args.kwargs['run_stats']['processed_mode'] == 'passthrough'


def test_standalone_recut_does_not_pass_a_mode():
    with patch.object(processing, 'db') as db, \
         patch.object(recut, '_recut_episode', return_value=True) as recut_mock, \
         patch.object(admission, '_resolve_or_load_route_snapshot', return_value={}), \
         patch.object(admission, '_assert_route_snapshot_current'), \
         patch.object(processing, 'start_episode_token_tracking'):
        db.get_episode.return_value = {'reprocess_mode': 'recut'}
        assert processing.process_episode('mode-feed', 'ep1', 'https://example.com/ep1.mp3') is True
    assert 'processed_mode' not in (recut_mock.call_args.kwargs.get('run_stats') or {})


def _persist(processed_mode):
    with ExitStack() as stack:
        db = stack.enter_context(patch.object(processing, 'db'))
        storage = stack.enter_context(patch.object(processing, 'storage'))
        storage.get_original_path.return_value = MagicMock(exists=MagicMock(return_value=False))
        finalize._persist_episode_state(
            'mode-feed', 'ep1', pass1_cut_count=1, verification_count=0, first_pass_count=1,
            original_duration=100.0, new_duration=90.0, processed_version=1, processed_mode=processed_mode)
    return db.upsert_episode.call_args.kwargs


def test_persist_writes_the_mode_when_given():
    assert _persist('passthrough')['processed_mode'] == 'passthrough'


def test_persist_leaves_the_column_alone_without_a_mode():
    assert 'processed_mode' not in _persist(None)


def test_finalize_reads_the_mode_from_run_stats():
    with patch.object(finalize, '_persist_episode_state') as persist, \
         patch.object(finalize, '_approval_stamp', return_value={}), \
         patch.object(finalize.common, '_refresh_rss_for_slug'), \
         patch.object(finalize, '_log_completion_summary', return_value={}), \
         patch.object(finalize, '_record_history_and_event'):
        finalize._finalize_episode('mode-feed', 'ep1', 'T', 'P', 1, 0, 1, 100.0, 90.0, 0.0,
                                   run_stats={'processed_mode': 'cue_only'})
        finalize._finalize_episode('mode-feed', 'ep1', 'T', 'P', 1, 0, 1, 100.0, 90.0, 0.0)
    assert [c.kwargs['processed_mode'] for c in persist.call_args_list] == ['cue_only', None]


def test_history_stats_do_not_carry_the_mode():
    db = MagicMock()
    db.get_podcast_row.return_value = {'id': 1}
    db.get_run_usage_totals.return_value = {'input_tokens': 0, 'output_tokens': 0, 'cost_usd': 0}
    stats = {'mode': 'auto', 'processed_mode': 'standard'}
    with patch.object(finalize.run_context, 'current', return_value=None):
        finalize._record_history_row(db, 'mode-feed', 'ep1', 'T', 'P', 'completed', 1.0, 0,
                                     {'input_tokens': 0, 'output_tokens': 0, 'cost': 0}, run_stats=stats)
    assert 'processed_mode' not in json.dumps(db.record_processing_history.call_args)
    assert stats['processed_mode'] == 'standard'
