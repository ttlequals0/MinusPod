"""A recut run records the same marker counts a full run does."""
import time
from contextlib import ExitStack
from unittest.mock import patch

from tests.app_bootstrap import bootstrap

bootstrap('recut_run_stats_test_')

from main_app import processing
from main_app.pipeline import common, finalize, publish, recut
from tests.unit.recut_test_utils import stub_recut

SLUG = 'example-podcast'
EPISODE = 'a1b2c3d4e5f6'


def _cut(start, end):
    return {'start': start, 'end': end, 'confidence': 0.95, 'category': 'sponsor',
            'action_applied': 'remove', 'was_cut': False}


def _markers():
    cuts = [_cut(100.0, 130.0), _cut(130.0, 160.0), _cut(300.0, 330.0)]
    held = {'start': 400.0, 'end': 430.0, 'confidence': 0.6, 'held_for_review': True,
            'hold_reason': 'uncorroborated_tail', 'was_cut': False}
    kept = {'start': 500.0, 'end': 520.0, 'confidence': 0.9, 'action_applied': 'keep',
            'was_cut': False}
    return cuts, [*cuts, held, kept]


def _run_recut(run_stats=None):
    cuts, all_ads = _markers()
    with ExitStack() as stack:
        _db, _storage, local_ap = stub_recut(
            stack, cuts, all_ads, episode_row={'podcast_id': 1, 'processed_version': 0},
            duration=600.0)
        for target, name in ((publish, '_generate_assets'), (processing.shutil, 'move')):
            stack.enter_context(patch.object(target, name))
        fin = stack.enter_context(patch.object(finalize, '_finalize_episode'))
        local_ap.get_audio_duration.return_value = 600.0
        local_ap.process_episode.side_effect = lambda path, segs, **kw: (
            '/tmp/recut-cut.mp3', [{'start': s['start'], 'end': s['end']} for s in segs])
        ok = recut._recut_episode(SLUG, EPISODE, 'Ep', 'Show', '', time.time(),
                                  cancel_event=None, run_stats=run_stats)
    assert ok is True
    return fin.call_args.kwargs['run_stats'], all_ads


def test_standalone_recut_records_marker_counts_like_a_full_run():
    stats, all_ads = _run_recut()
    assert stats['markers'] == common.marker_stats(all_ads)
    assert stats['markers'] == {'cut': 3, 'held': 1, 'not_cut': 1}
    assert stats['mode'] == 'recut'


def test_in_run_recut_keeps_its_mode_and_gets_the_final_counts():
    stats, _ = _run_recut(run_stats={'mode': 'auto', 'markers': {'cut': 0, 'held': 0, 'not_cut': 0}})
    assert stats['markers'] == {'cut': 3, 'held': 1, 'not_cut': 1}
    assert stats['mode'] == 'auto'
