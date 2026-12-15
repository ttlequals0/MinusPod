"""An explicit detection reprocess overrides pass-through for that episode (#1215); automatic runs do not."""
import os
import sys
import tempfile
from unittest.mock import patch

os.environ.setdefault('MINUSPOD_DATA_DIR', tempfile.mkdtemp(prefix='pt_override_test_'))
os.environ.setdefault('SECRET_KEY', 'test-secret')
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..', 'src'))

import pytest  # noqa: E402

from config import (  # noqa: E402
    LANE_LIGHT, LANE_MAIN, PROCESSING_MODE_CUE_ONLY, PROCESSING_MODE_KEEP_CONTENT,
    PROCESSING_MODE_PASSTHROUGH, PROCESSING_MODE_SKIP_DETECTION, PROCESSING_MODE_STANDARD,
    resolve_processing_mode, resolve_run_lane,
)
from main_app.pipeline import recut, transcribe  # noqa: E402
from reprocess_modes import user_request_columns  # noqa: E402
from tests.unit.pipeline_run_support import _row, _run_pipeline  # noqa: E402

PT_FEED = {'passthrough_enabled': 1}
MODES = ('reprocess', 'full', 'llm', 'recut', None)
SOURCES = (None, 'jit', 'degraded', 'policy', 'sb_recheck')


def _episode(flag=None, mode=None, source=None):
    return {'passthrough_enabled': flag,
            'reprocess_mode': mode, 'reprocess_source': source,
            'reprocess_requested_at': '2026-01-01T00:00:00Z' if mode else None}


FEEDS = {
    'passthrough': ({'passthrough_enabled': 1}, PROCESSING_MODE_STANDARD),
    'passthrough+skip': ({'passthrough_enabled': 1, 'skip_ad_detection': 1}, PROCESSING_MODE_SKIP_DETECTION),
    'passthrough+keep': ({'passthrough_enabled': 1, 'detection_mode': 'keep_content'},
                         PROCESSING_MODE_KEEP_CONTENT),
    'passthrough+cue': ({'passthrough_enabled': 1, 'detection_mode': 'cue_only'}, PROCESSING_MODE_CUE_ONLY),
    'standard': ({'passthrough_enabled': 0}, PROCESSING_MODE_STANDARD),
    'skip': ({'skip_ad_detection': 1}, PROCESSING_MODE_SKIP_DETECTION),
}


@pytest.mark.parametrize('source', SOURCES)
@pytest.mark.parametrize('mode', MODES)
@pytest.mark.parametrize('flag', (1, 0, None))
@pytest.mark.parametrize('feed_name', FEEDS)
def test_resolver_matrix(feed_name, flag, mode, source):
    feed, feed_mode = FEEDS[feed_name]
    pt_feed = bool(feed.get('passthrough_enabled'))
    if flag == 1:
        expected = PROCESSING_MODE_PASSTHROUGH
    elif flag == 0 and pt_feed:
        expected = feed_mode
    elif pt_feed:
        expected = PROCESSING_MODE_PASSTHROUGH
    else:
        expected = feed_mode
    assert resolve_processing_mode(feed, _episode(flag=flag, mode=mode, source=source)) == expected


def test_a_missing_episode_row_inherits_the_feed():
    assert resolve_processing_mode(PT_FEED, None) == PROCESSING_MODE_PASSTHROUGH
    assert resolve_processing_mode({}, None) == PROCESSING_MODE_STANDARD


def test_pending_reprocess_without_the_marker_stays_passthrough():
    # Only the explicit routes write 0, so a queued mode alone never overrides.
    for mode in ('reprocess', 'full', 'llm'):
        assert resolve_processing_mode(PT_FEED, _episode(mode=mode)) == PROCESSING_MODE_PASSTHROUGH


def test_resolver_does_not_mutate_the_feed_row():
    feed = dict(PT_FEED)
    resolve_processing_mode(feed, _episode(flag=0))
    assert feed == PT_FEED


@pytest.mark.parametrize('episode,expected', [
    (_episode(flag=0, mode='reprocess'), LANE_MAIN),
    (_episode(flag=0, mode='llm'), LANE_MAIN),
    (_episode(flag=0, mode='llm', source='degraded'), LANE_MAIN),
    (_episode(flag=0, mode='recut'), LANE_LIGHT),
    (_episode(flag=1), LANE_LIGHT),
    (_episode(), LANE_LIGHT),
])
def test_lane_follows_the_resolver(episode, expected):
    assert resolve_run_lane(PT_FEED, episode) == expected


def test_explicit_reprocess_writes_zero_through_the_one_helper():
    assert user_request_columns('reprocess') == {'passthrough_enabled': 0}
    assert user_request_columns('full') == {'passthrough_enabled': 0}
    assert user_request_columns('llm') == {'passthrough_enabled': 0}
    assert user_request_columns('recut') == {}


# --- pipeline ---

def test_user_reprocess_runs_the_standard_pipeline_on_a_passthrough_feed():
    episode = _episode(flag=0, mode='reprocess')
    with patch.object(recut, '_passthrough_episode') as passthrough, \
         patch.object(transcribe, '_forced_transcription_already_done', return_value=False):
        m = _run_pipeline(_row(pt=1), episode_row=episode)
    passthrough.assert_not_called()
    assert m['result'] is True
    m['dat'].assert_called_once()
    assert m['dat'].call_args.kwargs.get('force_transcription') is True
    m['detect'].assert_called()
    assert m['finalize'].call_args.kwargs['run_stats']['processed_mode'] == 'standard'


@pytest.mark.parametrize('source', SOURCES)
def test_automatic_run_on_a_passthrough_feed_still_passes_through(source):
    episode = _episode(mode=None, source=source)
    with patch.object(recut, '_passthrough_episode', return_value=True) as passthrough:
        m = _run_pipeline(_row(pt=1), episode_row=episode)
    passthrough.assert_called_once()
    m['dat'].assert_not_called()


@pytest.mark.parametrize('source', ('degraded', 'policy'))
def test_follow_on_automatic_reruns_keep_the_zero(source):
    episode = _episode(flag=0, mode='llm', source=source)
    with patch.object(recut, '_passthrough_episode') as passthrough:
        m = _run_pipeline(_row(pt=1), episode_row=episode)
    passthrough.assert_not_called()
    m['detect'].assert_called()
    assert m['finalize'].call_args.kwargs['run_stats']['processed_mode'] == 'standard'


def test_in_run_recut_after_approvals_keeps_the_resolved_mode():
    with patch.object(transcribe, '_forced_transcription_already_done', return_value=False):
        m = _run_pipeline(_row(pt=1), episode_row=_episode(flag=0, mode='reprocess'),
                          approval_recut=True)
    assert m['recut'].call_args.kwargs['run_stats']['processed_mode'] == 'standard'
