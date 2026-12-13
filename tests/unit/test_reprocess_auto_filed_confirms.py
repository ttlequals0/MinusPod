"""A reprocess takes no approved span, force-accept or reviewer skip from a pass-2 auto-filed confirm."""
from tests.app_bootstrap import bootstrap

bootstrap('reprocess_auto_filed_test_')

from ad_validator import AdValidator, Decision
from main_app.pipeline import cuts, detect
from tests.unit.pipeline_test_utils import _run_pipeline

CONFIRM = {'start': 100.0, 'end': 200.0, 'correction_type': 'confirm',
           'confirmed_span': {'start': 100.0, 'end': 200.0}}
AUTO = dict(CONFIRM, auto_filed=True, hold_reason='reviewer_boundary_conflict')


def _detected():
    return {'start': 100.0, 'end': 240.0, 'confidence': 0.95, 'reason': 'Acme sponsor read',
            'detection_stage': 'claude'}


def _validate(corrections):
    return AdValidator(episode_duration=1000.0, confirmed_corrections=corrections).validate([_detected()]).ads


def test_without_auto_filed_keeps_user_confirms_and_fp_list():
    fps, kept = detect._without_auto_filed(([{'start': 1.0, 'end': 2.0}], [AUTO, CONFIRM]))
    assert fps == [{'start': 1.0, 'end': 2.0}]
    assert kept == [CONFIRM]


def test_user_confirm_clamps_and_force_accepts():
    ad = _validate(detect._without_auto_filed(([], [CONFIRM]))[1])[0]
    assert (ad['start'], ad['end']) == (100.0, 200.0)
    assert ad['validation']['user_confirmed'] is True
    assert 'INFO: Clamped to user-approved span' in ad['validation']['flags']


def test_auto_filed_confirm_does_not_clamp_or_force_accept_on_reprocess():
    ads = _validate(detect._without_auto_filed(([], [AUTO]))[1])
    assert all(not a['validation'].get('user_confirmed') for a in ads)
    assert all('INFO: Clamped to user-approved span' not in a['validation']['flags'] for a in ads)
    assert [(a['start'], a['end']) for a in ads] == [(100.0, 240.0)]
    assert ads[0]['validation']['decision'] != Decision.REJECT.value


def test_finalize_ignores_auto_filed_span_for_a_user_confirmed_marker(monkeypatch):
    class _Db:
        def get_podcast_row(self, slug):
            return {'id': 1}

        def get_confirmed_corrections(self, podcast_id, episode_id):
            return [AUTO]

    monkeypatch.setattr(cuts, 'db', _Db(), raising=False)
    marker = {'start': 100.0, 'end': 240.0, 'validation': {'user_confirmed': True}}
    out = cuts._finalize_user_confirmed_bounds('example-podcast', 'a1b2c3d4e5f6', [marker], [marker])
    assert (out[0]['start'], out[0]['end']) == (100.0, 240.0)


def test_pass1_validator_receives_only_user_confirms():
    run = _run_pipeline([_detected() | {'category': 'sponsor'}], {'sponsor': 'remove'},
                        confirmed_corrections=[AUTO, CONFIRM], duration=1000.0)
    assert run['result'] is True
    _fps, confirmed = run['refine'].call_args.kwargs['corrections']
    assert confirmed == [CONFIRM]


def test_finalize_filters_an_explicitly_passed_auto_filed_confirm():
    marker = {'start': 100.0, 'end': 240.0, 'validation': {'user_confirmed': True}}
    out = cuts._finalize_user_confirmed_bounds(
        'example-podcast', 'a1b2c3d4e5f6', [marker], [marker], confirmed_corrections=[AUTO])
    assert (out[0]['start'], out[0]['end']) == (100.0, 240.0)
