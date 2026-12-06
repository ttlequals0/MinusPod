"""A non-partial audio match of the user's own non-ad pattern (such as an intro) skips the ad reviewer."""
from unittest.mock import MagicMock

import pytest

from ad_reviewer import AdReviewer, _skips_reviewer
from config import AUDIO_CUE_SOURCE_TEMPLATE
from database import Database
from tests.unit.reviewer_test_utils import REVIEW_PROMPTS, _mock_episode_meta, _resp


@pytest.fixture
def db(tmp_path):
    Database._instance = None  # type: ignore[attr-defined]
    instance = Database(data_dir=str(tmp_path))
    for key, value in REVIEW_PROMPTS.items():
        instance.set_setting(key, value)
    yield instance
    Database._instance = None  # type: ignore[attr-defined]


def _pattern(db, *, created_by='user', category='intro', active=True):
    pattern_id = db.create_ad_pattern('podcast', text_template=None, podcast_id='example-podcast',
                                      created_by=created_by, category=category)
    if not active:
        db.update_ad_pattern(pattern_id, is_active=0)
    return pattern_id


def _marker(pattern_id, **over):
    marker = {'start': 0.0, 'end': 44.0, 'confidence': 0.98, 'reason': 'Pattern match',
              'detection_stage': 'fingerprint', 'pattern_id': pattern_id, 'category': 'intro',
              'pattern_defined': False,
              'fingerprint_match_start': 0.0, 'fingerprint_match_end': 44.0,
              'fingerprint_similarity': 0.97, 'fingerprint_coverage': 1.0, 'fingerprint_partial': False}
    marker.update(over)
    return marker


def test_full_match_of_the_users_own_intro_skips_the_reviewer(db):
    assert _skips_reviewer(_marker(_pattern(db)), db)


def test_without_a_database_nothing_is_looked_up():
    assert not _skips_reviewer(_marker(1), None)


@pytest.mark.parametrize('created_by', ['auto', 'community'])
def test_a_pattern_the_user_did_not_create_is_reviewed(db, created_by):
    assert not _skips_reviewer(_marker(_pattern(db, created_by=created_by)), db)


def test_an_inactive_pattern_is_reviewed(db):
    assert not _skips_reviewer(_marker(_pattern(db, active=False)), db)


def test_a_missing_pattern_is_reviewed(db):
    assert not _skips_reviewer(_marker(9999), db)


@pytest.mark.parametrize('category', ['sponsor', 'cross_promo', 'self_promo', 'interaction', None])
def test_an_ad_category_marker_is_reviewed(db, category):
    # An unset category resolves to sponsor
    assert not _skips_reviewer(_marker(_pattern(db), category=category), db)


@pytest.mark.parametrize('category', ['outro', 'recap'])
def test_other_non_ad_categories_skip_too(db, category):
    assert _skips_reviewer(_marker(_pattern(db, category=category), category=category), db)


def test_a_pattern_recategorized_as_an_ad_is_reviewed(db):
    assert not _skips_reviewer(_marker(_pattern(db, category='sponsor')), db)


def test_a_partial_match_is_reviewed(db):
    assert not _skips_reviewer(_marker(_pattern(db), fingerprint_partial=True, fingerprint_coverage=0.4), db)


def test_a_marker_that_does_not_say_whether_it_is_partial_is_reviewed(db):
    marker = _marker(_pattern(db))
    del marker['fingerprint_partial']
    assert not _skips_reviewer(marker, db)


def _snap(original, shift, *, source=AUDIO_CUE_SOURCE_TEMPLATE, template_id=3):
    return {'original': original, 'shift_seconds': shift, 'cue_start': original + shift - 1.0,
            'cue_end': original + shift, 'cue_confidence': 0.9, 'template_id': template_id,
            'source': source}


def _snapped_intro(pattern_id, start, snap):
    # A template cue before the intro moved the start 1.153 s outward before review
    return _marker(pattern_id, start=start, end=123.533,
                   fingerprint_match_start=79.733, fingerprint_match_end=123.533,
                   cue_snap={'start': snap})


def test_a_start_a_template_cue_snapped_outward_is_judged_before_the_snap(db):
    assert _skips_reviewer(_snapped_intro(_pattern(db), 78.58, _snap(79.733, -1.153)), db)


def test_a_cue_snapped_start_moved_again_afterwards_is_reviewed(db):
    assert not _skips_reviewer(_snapped_intro(_pattern(db), 78.0, _snap(79.733, -1.153)), db)


def test_a_start_snapped_by_a_cue_that_is_not_a_template_is_reviewed(db):
    snap = _snap(79.733, -1.153, source='spectral', template_id=None)
    assert not _skips_reviewer(_snapped_intro(_pattern(db), 78.58, snap), db)


def test_a_cue_snapped_end_is_judged_before_the_snap(db):
    pattern_id = _pattern(db)
    marker = _marker(pattern_id, end=45.0, cue_snap={'end': _snap(44.0, 1.0)})
    assert _skips_reviewer(marker, db)
    marker['end'] = 46.0
    assert not _skips_reviewer(marker, db)


def test_a_marker_that_merged_another_ad_is_reviewed(db):
    assert not _skips_reviewer(_marker(_pattern(db), merged_distinct_ads=True), db)


@pytest.mark.parametrize('bounds', [(-5.0, 44.0), (0.0, 60.0)])
def test_a_marker_reaching_past_the_match_is_reviewed(db, bounds):
    # An overlapping detection folded in widens the marker without marking a distinct merge
    start, end = bounds
    assert not _skips_reviewer(_marker(_pattern(db), start=start, end=end), db)


def test_a_marker_inside_the_match_skips(db):
    assert _skips_reviewer(_marker(_pattern(db), start=0.5, end=43.0), db)


@pytest.mark.parametrize('stage', ['text_pattern', 'claude'])
def test_other_stages_are_reviewed(db, stage):
    assert not _skips_reviewer(_marker(_pattern(db), detection_stage=stage), db)


def test_review_keeps_the_intro_without_calling_the_llm_and_reviews_the_ad(db):
    llm = MagicMock()
    llm.messages_create.return_value = _resp('{"ads": []}')
    reviewer = AdReviewer(db=db, llm_client=llm, sponsor_service=None)
    intro = _marker(_pattern(db))
    ad = {'start': 120.0, 'end': 180.0, 'confidence': 0.9, 'reason': 'Sponsor read',
          'detection_stage': 'claude', 'category': 'sponsor'}
    segments = [{'start': 0.0, 'end': 44.0, 'text': 'opening music and voices'},
                {'start': 44.0, 'end': 120.0, 'text': 'show content'},
                {'start': 120.0, 'end': 180.0, 'text': 'a sponsor read'},
                {'start': 180.0, 'end': 240.0, 'text': 'more show content'}]
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(reviewer, '_client_for', lambda route: llm)
        result = reviewer.review(accepted_ads=[intro, ad], resurrection_eligible=[],
                                 segments=segments, episode_meta=_mock_episode_meta(),
                                 pass_num=1, pass_model='test-model')
    assert intro in result.accepted_after_review
    assert [v.original_start for v in result.verdicts] == [120.0]
    assert 'reviewer_verdict' not in intro


def test_a_failed_review_keeps_the_intro_and_holds_the_unsupported_ad(db):
    reviewer = AdReviewer(db=db, llm_client=MagicMock(), sponsor_service=None)
    intro = _marker(_pattern(db))
    ad = {'start': 120.0, 'end': 180.0, 'confidence': 0.9, 'reason': 'Sponsor read',
          'detection_stage': 'claude', 'category': 'sponsor'}

    def boom(*_args, **_kwargs):
        raise RuntimeError('provider down')
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(reviewer, '_review_inner', boom)
        result = reviewer.review(accepted_ads=[intro, ad], resurrection_eligible=[],
                                 segments=[], episode_meta=_mock_episode_meta(),
                                 pass_num=1, pass_model='test-model')
    assert result.accepted_after_review == [intro]
    assert [h['start'] for h in result.held_by_inconclusive] == [120.0]


def test_a_merge_that_promotes_the_stage_to_fingerprint_carries_the_partial_flag():
    from ad_detector import AdDetector
    segments = [{'start': s, 'end': s + 5.0, 'text': 'words ' * 12} for s in range(0, 200, 5)]
    llm = {'start': 8.0, 'end': 30.0, 'confidence': 0.9, 'detection_stage': 'claude',
           'reason': 'Opening', 'category': 'intro'}
    merged = AdDetector.__new__(AdDetector)._merge_detection_results(
        [llm, _marker(7, start=10.0, end=44.0, fingerprint_match_start=10.0, fingerprint_match_end=44.0)],
        segments, action_map=None)
    assert len(merged) == 1
    assert merged[0]['detection_stage'] == 'fingerprint'
    assert merged[0]['fingerprint_partial'] is False


def test_a_failing_pattern_lookup_sends_the_marker_to_the_reviewer_and_warns(caplog):
    broken = MagicMock()
    broken.get_ad_pattern_by_id.side_effect = RuntimeError('database is locked')
    with caplog.at_level('WARNING'):
        assert not _skips_reviewer(_marker(7), broken)
    warning, = [r for r in caplog.records if r.levelname == 'WARNING']
    assert '0.0-44.0s' in warning.getMessage() and 'database is locked' in warning.getMessage()
