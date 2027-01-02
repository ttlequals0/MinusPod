"""Seconds a user added to an ad win over a neighbouring Not ad or trim, in any save order (#1347)."""
import pytest

from tests.app_bootstrap import bootstrap

bootstrap('added_seconds_release_test_')

from ad_validator import AdValidator, user_trimmed_keep_ranges
from audio_processor import AudioProcessor
from main_app.pipeline import detect, review
from tests.unit.marker_test_utils import _ad
from tests.unit.pipeline_test_utils import _run_pipeline
from tests.unit.recut_test_utils import ALL_REMOVE, run_action_recut
from utils.markers import (false_positive_barriers, false_positive_dismisses,
                           release_false_positives)

DURATION = 600.0
SEGMENTS = [{'start': float(t), 'end': float(t + 5), 'text': 'Show talk'} for t in range(0, 300, 5)]


def _adjust(cid, start, end, new_end, **extra):
    return {'id': cid, 'start': start, 'end': end, 'correction_type': 'boundary_adjustment',
            'confirmed_span': {'start': start, 'end': new_end}, **extra}


def _fp(fid, start, end):
    return {'id': fid, 'start': start, 'end': end}


def _barriers(fps, confirmed):
    return sorted((b['start'], b['end'])
                  for b in false_positive_barriers(release_false_positives(fps, confirmed)))


def _final_cuts(segments, barriers):
    cuts, _ = AudioProcessor()._applied_cuts_with_locks(
        [dict(s) for s in segments], DURATION, hard_barriers=barriers)
    return [(round(c['start'], 1), round(c['end'], 1)) for c in cuts]


@pytest.mark.parametrize('adjust_id,fp_id', [(1, 2), (2, 1)])
def test_not_ad_loses_the_added_seconds_in_either_save_order(adjust_id, fp_id):
    confirmed = [_adjust(adjust_id, 0.3, 56.6, 60.6)]
    assert _barriers([_fp(fp_id, 56.6, 66.4)], confirmed) == [(60.6, 66.4)]


def test_not_ad_saved_later_wholly_inside_the_added_seconds_wins():
    confirmed = [_adjust(1, 0.3, 56.6, 60.6)]
    assert _barriers([_fp(2, 57.0, 60.0)], confirmed) == [(57.0, 60.0)]
    assert _barriers([_fp(0, 57.0, 60.0)], confirmed) == []


def test_not_ad_saved_later_but_reaching_past_the_added_seconds_gives_them_up():
    assert _barriers([_fp(2, 58.0, 66.4)], [_adjust(1, 0.3, 56.6, 60.6)]) == [(60.6, 66.4)]


def test_plain_confirm_and_auto_filed_adjustment_add_nothing():
    plain = {'id': 1, 'start': 0.3, 'end': 56.6, 'correction_type': 'confirm'}
    trimmed = {'id': 2, 'start': 0.3, 'end': 56.6, 'correction_type': 'confirm',
               'confirmed_span': {'start': 0.3, 'end': 50.0}}
    auto = _adjust(3, 0.3, 56.6, 60.6, auto_filed=True)
    assert _barriers([_fp(9, 56.6, 66.4)], [plain, trimmed, auto]) == [(56.6, 66.4)]


def test_not_ad_stays_dismissed_but_not_for_the_released_seconds_alone():
    fp, = release_false_positives([_fp(2, 56.6, 66.4)], [_adjust(1, 0.3, 56.6, 60.6)])
    assert fp['start'] == 56.6 and fp['end'] == 66.4
    assert false_positive_dismisses(fp, 56.6, 66.4, 0.5)
    assert not false_positive_dismisses(fp, 56.6, 60.6, 0.5)
    validator = AdValidator(episode_duration=DURATION, segments=SEGMENTS,
                            false_positive_corrections=[fp])
    assert validator._overlaps_false_positive(56.6, 66.4)
    assert not validator._overlaps_false_positive(56.6, 60.6)


@pytest.mark.parametrize('adjust_id,trim_id', [(1, 2), (2, 1)])
def test_trimmed_off_range_of_a_neighbour_loses_the_added_seconds(adjust_id, trim_id):
    adjust = _adjust(adjust_id, 0.3, 56.6, 60.6)
    trim = {'id': trim_id, 'start': 56.6, 'end': 66.4, 'correction_type': 'confirm',
            'confirmed_span': {'start': 60.6, 'end': 66.4}}
    newest_first = sorted([adjust, trim], key=lambda c: -c['id'])
    assert user_trimmed_keep_ranges(newest_first) == []


def test_trim_off_the_tail_of_its_own_ad_is_still_protected():
    trim = {'id': 1, 'start': 56.6, 'end': 66.4, 'correction_type': 'confirm',
            'confirmed_span': {'start': 56.6, 'end': 60.6}}
    assert user_trimmed_keep_ranges([trim]) == [{'start': 60.6, 'end': 66.4}]


def test_pass1_user_rejects_carry_the_reduced_spans():
    fps = release_false_positives([_fp(2, 156.0, 220.0)], [_adjust(1, 140.0, 156.0, 190.0)])
    assert [(r['start'], r['end']) for r in review._pass1_user_rejects(fps, [])] == [(190.0, 220.0)]


@pytest.mark.parametrize('ad, fp, adjust, expected_cut', [
    ((0.3, 56.6), (56.6, 66.4), (0.3, 56.6, 60.6), [(0.3, 60.6)]),
    ((140.0, 156.0), (156.0, 220.0), (140.0, 156.0, 190.0), [(140.0, 190.0)]),
])
def test_recut_cuts_the_added_seconds_next_to_a_not_ad(ad, fp, adjust, expected_cut):
    start, end, new_end = adjust
    marker = _ad(start, new_end, 'claude', was_cut=True, category='sponsor', validation={'decision': 'ACCEPT'})
    renders = []
    cuts, _saved = run_action_recut(
        [marker], [marker], ALL_REMOVE,
        confirmed_corrections=[_adjust(2, start, end, new_end)],
        fp_corrections=[_fp(1, *fp)], render_calls=renders)
    assert _final_cuts(cuts, renders[0].kwargs['hard_barriers']) == expected_cut


def test_recut_keeps_a_later_not_ad_inside_the_added_seconds():
    marker = _ad(0.3, 60.6, 'claude', was_cut=True, category='sponsor', validation={'decision': 'ACCEPT'})
    renders = []
    cuts, _saved = run_action_recut(
        [marker], [marker], ALL_REMOVE,
        confirmed_corrections=[_adjust(1, 0.3, 56.6, 60.6)],
        fp_corrections=[_fp(2, 57.0, 60.0)], render_calls=renders)
    barriers = renders[0].kwargs['hard_barriers']
    assert (57.0, 60.0) in [(b['start'], b['end']) for b in barriers]
    assert _final_cuts(cuts, barriers) == [(0.3, 57.0)]


def _full_run(ad, confirmed, fps):
    candidate = {'start': ad[0], 'end': ad[1], 'confidence': 0.98, 'detection_stage': 'claude',
                 'sponsor': 'Acme', 'reason': 'Acme sponsor read', 'category': 'sponsor'}
    run = _run_pipeline([candidate], {'sponsor': 'remove'}, segments=SEGMENTS, duration=DURATION,
                        confirmed_corrections=[dict(c) for c in confirmed],
                        false_positive_corrections=[dict(f) for f in fps])
    assert run['result'] is True
    call = run['local_ap'].process_episode.call_args
    return call.args[1], call.kwargs['hard_barriers']


@pytest.mark.parametrize('ad, fp, adjust, expected_cut', [
    ((0.3, 56.6), (56.6, 66.4), (0.3, 56.6, 60.6), [(0.3, 60.6)]),
    ((140.0, 156.0), (156.0, 220.0), (140.0, 156.0, 190.0), [(140.0, 190.0)]),
])
def test_full_run_cuts_the_added_seconds_next_to_a_not_ad(ad, fp, adjust, expected_cut):
    start, end, new_end = adjust
    cuts, barriers = _full_run((start, new_end), [_adjust(2, start, end, new_end)], [_fp(1, *fp)])
    assert _final_cuts(cuts, barriers) == expected_cut


def test_full_run_cuts_the_added_seconds_next_to_a_trimmed_piece():
    trim = {'id': 2, 'start': 56.6, 'end': 66.4, 'correction_type': 'confirm',
            'confirmed_span': {'start': 60.6, 'end': 66.4}}
    cuts, barriers = _full_run((0.3, 60.6), [trim, _adjust(1, 0.3, 56.6, 60.6)], [])
    assert _final_cuts(cuts, barriers) == [(0.3, 66.4)]


def test_load_user_corrections_releases_before_any_consumer(monkeypatch):
    from unittest.mock import MagicMock
    db = MagicMock()
    db.get_podcast_row.return_value = {'id': 1}
    db.get_false_positive_corrections.return_value = [_fp(2, 56.6, 66.4)]
    db.get_confirmed_corrections.return_value = [_adjust(1, 0.3, 56.6, 60.6)]
    monkeypatch.setattr(detect, '_usable_confirmed', lambda s, e, d, confirmed, fps, episode=None: confirmed)
    fps, _confirmed = detect._load_user_corrections('example-podcast', 'a1b2c3d4e5f6', db)
    assert fps[0]['released'] == [[56.6, 60.6]]


def test_reconciliation_match_ignores_released_only_spans():
    from main_app.verification_reconciliation import _matches_false_positive_correction
    fp = dict(_fp(2, 56.6, 66.4), released=[[56.6, 60.6]])
    assert _matches_false_positive_correction({'start': 56.6, 'end': 66.4}, [fp])
    assert not _matches_false_positive_correction({'start': 56.6, 'end': 60.6}, [fp])


def test_hold_inside_released_seconds_can_be_auto_approved(monkeypatch):
    from tests.unit.pass2_test_utils import _approval_db, _hold
    from main_app.pipeline import verify
    hold = dict(_hold(56.6, 60.6), pass2_corroborated=True, pass2_reviewed_release=True)
    fp = dict(_fp(2, 56.6, 66.4), released=[[56.6, 60.6]])
    db = _approval_db(monkeypatch)
    monkeypatch.setattr(verify, 'pass2_may_autoapprove', lambda m: True)
    verify._file_corroborated_hold_approvals('s', 'e', [hold], corrections=([fp], []))
    assert db.create_pattern_correction.called
    db.create_pattern_correction.reset_mock()
    verify._file_corroborated_hold_approvals(
        's', 'e', [hold], corrections=([_fp(2, 56.6, 66.4)], []))
    assert not db.create_pattern_correction.called
