"""The cut-share guard: weakly evidenced cuts are held when together they remove too much of an episode."""
import pytest

from tests.app_bootstrap import bootstrap

_test_data_dir = bootstrap('cut_share_guard_test_')

from config import (  # noqa: E402
    DESCRIPTION_CHAPTER_STAGE, HOLD_REASON_HIGH_CUT_SHARE, REPEAT_STAGE, is_pending_review,
)
from main_app.pipeline import cuts, keep_rules  # noqa: E402
from tests.unit.recut_hold_test_utils import _build, _held, _stored_episode  # noqa: E402
from utils.markers import close_holds, finalize_holds, recut_hold_stands  # noqa: E402

DURATION = 1000.0


@pytest.fixture(autouse=True)
def _isolate_db(monkeypatch):
    import database
    monkeypatch.setattr(database.Database, '_instance', None)
    monkeypatch.setenv('DATA_DIR', _test_data_dir)
    yield


def _ad(start, end, **extra):
    return {'start': start, 'end': end, 'confidence': 0.9, 'detection_stage': 'claude',
            'was_cut': True, 'validation': {'decision': 'ACCEPT', 'flags': []}, **extra}


def _guard(ads, limit=50.0, duration=DURATION, masters=None):
    return cuts._hold_high_cut_share(ads, masters if masters is not None else list(ads), duration, limit)


def test_under_the_limit_does_nothing():
    ads = [_ad(0, 100), _ad(200, 300)]
    assert _guard(ads) == ads
    assert not any(a.get('held_for_review') for a in ads)


def test_over_the_limit_holds_only_uncorroborated_cuts():
    weak = [_ad(0, 300), _ad(400, 700)]
    strong = _ad(800, 900, detection_stage='text_pattern')
    kept = _guard([*weak, strong])
    assert kept == [strong]
    for ad in weak:
        assert ad['held_for_review'] is True
        assert ad['hold_reason'] == HOLD_REASON_HIGH_CUT_SHARE
        assert ad['hold_id']
        assert ad['was_cut'] is False
        assert 'INFO: Held for review (high_cut_share)' in ad['validation']['flags']
        assert ad['validation']['decision'] == 'REVIEW'
        assert is_pending_review(ad)
    assert not strong.get('held_for_review')


EVIDENCE = {
    'user_confirmed': lambda: _ad(0, 400, validation={'decision': 'ACCEPT', 'user_confirmed': True, 'flags': []}),
    'description_chapter': lambda: _ad(0, 400, detection_stage=DESCRIPTION_CHAPTER_STAGE),
    'text_pattern': lambda: _ad(0, 400, detection_stage='text_pattern'),
    'fingerprint': lambda: _ad(0, 400, detection_stage='fingerprint'),
    'differential_stage': lambda: _ad(0, 400, detection_stage='dai_differential'),
    'dai_core': lambda: _ad(0, 400, dai_core_spans=[{'start': 10.0, 'end': 390.0}]),
    'sponsorblock': lambda: _ad(0, 400, detection_stage='sponsorblock', source='sponsorblock'),
    'audio_corroboration': lambda: _ad(0, 400, validation={'decision': 'ACCEPT', 'audio_corroboration': 'splice_evidence'}),
    'corroborated_by': lambda: _ad(0, 400, corroborated_by='transition_pair'),
    'episode_repeat': lambda: _ad(0, 400, detection_stage=REPEAT_STAGE),
    'sponsor_confirmed': lambda: _ad(0, 400, validation={'decision': 'ACCEPT', 'sponsor_confirmed': True}),
    'show_segment': lambda: _ad(0, 400, category='intro'),
}


@pytest.mark.parametrize('name', sorted(EVIDENCE))
def test_each_evidence_type_is_left_alone(name):
    corroborated = EVIDENCE[name]()
    weak = _ad(500, 900)
    kept = _guard([corroborated, weak], limit=30.0)
    assert corroborated in kept and not corroborated.get('held_for_review')
    assert weak.get('hold_reason') == HOLD_REASON_HIGH_CUT_SHARE
    assert weak not in kept


def test_audio_corroboration_none_is_not_evidence():
    ad = _ad(0, 600, validation={'decision': 'ACCEPT', 'audio_corroboration': 'none', 'flags': []})
    assert _guard([ad]) == []


def test_zero_disables_the_guard():
    ads = [_ad(0, 900)]
    assert _guard(ads, limit=0) == ads
    assert not ads[0].get('held_for_review')


def test_overlapping_cuts_are_not_double_counted():
    ads = [_ad(0, 300), _ad(100, 400)]
    assert _guard(ads, limit=45.0) == ads
    assert _guard([_ad(0, 300), _ad(100, 400)], limit=35.0) == []


def test_share_uses_the_original_duration_and_clips_to_it():
    ads = [_ad(0, 400)]
    assert _guard(ads, limit=30.0, duration=2000.0) == ads
    assert _guard([_ad(0, 400)], limit=30.0, duration=1000.0) == []
    tail = [_ad(900, 5000)]
    assert _guard(tail, limit=30.0, duration=1000.0) == tail


def test_a_zero_duration_does_nothing():
    ads = [_ad(0, 400)]
    assert _guard(ads, duration=0) == ads


def test_the_master_marker_is_held_too():
    cut = _ad(0, 700)
    master = dict(cut)
    master['validation'] = {'decision': 'ACCEPT', 'flags': []}
    assert _guard([cut], masters=[master]) == []
    assert master['held_for_review'] is True and master['was_cut'] is False
    assert master['hold_reason'] == HOLD_REASON_HIGH_CUT_SHARE


def test_held_cuts_leave_the_rendered_cut_list(monkeypatch):
    weak = _ad(0, 700)
    pattern = _ad(800, 900, detection_stage='text_pattern')
    masters = [weak, pattern]
    kept = _guard([weak, pattern], masters=masters)
    rendered = keep_rules._stamp_and_carve_cuts('example-podcast', 'a1b2c3d4e5f6', kept, masters, {}, [])
    assert [(a['start'], a['end']) for a in rendered] == [(800, 900)]
    assert is_pending_review(masters[0])


def test_holding_off_closes_the_guard_hold_and_keeps_the_audio():
    weak = _ad(0, 700)
    _guard([weak])
    assert finalize_holds([weak], ([], []), hold_for_review=False) == 1
    assert weak['closed_hold_reason'] == HOLD_REASON_HIGH_CUT_SHARE
    assert weak['was_cut'] is False and not weak['held_for_review']


# Operator-requested cuts: a description chapter trim is never counted or held.
def _chapter(start, end):
    return _ad(start, end, detection_stage=DESCRIPTION_CHAPTER_STAGE,
               validation={'decision': 'ACCEPT', 'user_confirmed': True, 'flags': []})


def test_a_big_chapter_trim_plus_a_small_llm_cut_holds_nothing():
    chapter, small = _chapter(300, 1000), _ad(10, 50)
    assert _guard([small, chapter]) == [small, chapter]
    assert not small.get('held_for_review') and not chapter.get('held_for_review')


def test_a_big_chapter_trim_plus_large_llm_cuts_holds_only_the_llm_cuts():
    chapter = _chapter(500, 1000)
    llm = [_ad(0, 100), _ad(150, 300), _ad(320, 400)]
    kept = _guard([*llm, chapter], limit=20.0)
    assert kept == [chapter]
    assert all(a['hold_reason'] == HOLD_REASON_HIGH_CUT_SHARE for a in llm)
    assert not chapter.get('held_for_review') and chapter['was_cut'] is True


def test_a_show_segment_cut_by_category_is_not_counted():
    segments = [_ad(0, 300, category='intro'), _ad(700, 1000, category='outro')]
    weak = _ad(400, 500)
    assert _guard([*segments, weak], limit=20.0) == [*segments, weak]


def test_ad_categories_are_not_exempt():
    ads = [_ad(0, 700, category='cross_promo')]
    assert _guard(ads) == []


# Recut: a guard hold survives until the user decides.
def _guard_hold():
    return _held(reason=HOLD_REASON_HIGH_CUT_SHARE, hold_id='a1b2c3d4e5f6', sponsor='Acme')


def test_a_guard_hold_survives_a_plain_recut(monkeypatch):
    _stored_episode(monkeypatch, [_guard_hold()], hold_for_review=True)
    ads_to_remove, all_ads, *_ = _build()
    assert ads_to_remove == []
    assert all_ads[0]['held_for_review'] is True
    assert all_ads[0]['hold_reason'] == HOLD_REASON_HIGH_CUT_SHARE


def test_a_closed_guard_hold_is_not_cut_by_a_plain_recut(monkeypatch):
    marker = _guard_hold()
    assert close_holds([marker]) == 1
    assert recut_hold_stands(marker, [])
    _stored_episode(monkeypatch, [marker])
    ads_to_remove, all_ads, *_ = _build()
    assert ads_to_remove == []
    assert all_ads[0]['hold_reason'] == HOLD_REASON_HIGH_CUT_SHARE


def test_an_approval_cuts_a_guard_hold(monkeypatch):
    confirm = {'start': 100.0, 'end': 160.0, 'correction_type': 'confirm'}
    _stored_episode(monkeypatch, [_guard_hold()], confirmed=[confirm], hold_for_review=True)
    ads_to_remove, all_ads, *_ = _build([confirm])
    assert [(a['start'], a['end']) for a in ads_to_remove] == [(100.0, 160.0)]
    assert not all_ads[0].get('held_for_review')
