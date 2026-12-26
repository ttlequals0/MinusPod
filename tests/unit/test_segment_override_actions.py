"""Segment action override rows: Known ad patterns and Inserted ads.

Each row decides what happens to a marker whose category resolves to keep or mark when the marker is a
defined-pattern match (known_pattern) or overlaps a measured cross-fetch differential region
(inserted_ad). 'category' leaves the category's action. Both default to remove.
"""
import json

import pytest

from tests.app_bootstrap import bootstrap

bootstrap('segment_override_actions_test_', passphrase='segment-override-actions-test-pass')

from ad_chapters import AdChapterConfig, merge_ad_chapters, refresh_keep_like_markers  # noqa: E402
from ad_detector.boundaries import effective_resolved_action, split_conflicting_action_span  # noqa: E402
from api.episodes.runs import chapters_only_decisions  # noqa: E402
from config import (  # noqa: E402
    DEFAULT_SEGMENT_OVERRIDE_ACTIONS, SegmentActions, overridden_keep_action,
    refreshed_keep_like_action, resolve_segment_override_actions_map, segment_override_action,
)
from main_app.pipeline.keep_rules import (  # noqa: E402
    DifferentialEvidence, _apply_late_keep_safety_net, _partition_cut_actions,
    _partition_keep_ads, _resolve_keep_override, _stamp_and_carve_cuts,
)
from main_app.pipeline.verify import _partition_pass2_category_actions  # noqa: E402

ROW_VALUES = ('category', 'remove', 'beep', 'mark', 'keep')
DIFFERENTIAL = {'regions': [
    {'kind': 'differential', 'start_s': 100.0, 'end_s': 160.0, 'corr': 0.05}]}


def _evidence(differential=DIFFERENTIAL):
    return DifferentialEvidence(differential, corr_max=0.60)


def _actions(category_action='keep', **rows):
    return SegmentActions({'sponsor': category_action, 'cross_promo': 'remove'}, rows)


def _region():
    return {'corr': 0.1}


def _pattern_marker(start=10.0, end=40.0, category='sponsor', **extra):
    return {'start': start, 'end': end, 'category': category, 'confidence': 0.95,
            'pattern_defined': True, **extra}


def _inserted_marker(start=110.0, end=150.0, category='sponsor', **extra):
    return {'start': start, 'end': end, 'category': category, 'confidence': 0.95, **extra}


def _render_action(ad, actions):
    """The action a cut-list marker renders with."""
    return _partition_cut_actions([ad], actions)[0]['action_applied']


class TestResolution:
    def test_defaults_are_remove(self):
        assert DEFAULT_SEGMENT_OVERRIDE_ACTIONS == {'known_pattern': 'remove', 'inserted_ad': 'remove'}
        assert resolve_segment_override_actions_map(None) == DEFAULT_SEGMENT_OVERRIDE_ACTIONS

    def test_a_plain_map_uses_the_defaults(self):
        assert segment_override_action({'sponsor': 'keep'}, 'known_pattern') == 'remove'
        assert segment_override_action(None, 'inserted_ad') == 'remove'

    def test_malformed_and_unknown_entries_are_ignored(self):
        raw = json.dumps({'known_pattern': 'mark', 'inserted_ad': 'skip', 'sponsor': 'keep'})
        assert resolve_segment_override_actions_map(raw) == {'known_pattern': 'mark', 'inserted_ad': 'remove'}
        assert resolve_segment_override_actions_map('{not json') == DEFAULT_SEGMENT_OVERRIDE_ACTIONS
        assert resolve_segment_override_actions_map('[1]') == DEFAULT_SEGMENT_OVERRIDE_ACTIONS

    def test_a_partial_map_layers_over_its_baseline(self):
        baseline = {'known_pattern': 'beep', 'inserted_ad': 'category'}
        assert resolve_segment_override_actions_map(
            '{"inserted_ad": "keep"}', baseline=baseline) == {'known_pattern': 'beep', 'inserted_ad': 'keep'}

    @pytest.mark.parametrize('category_action', ['remove', 'beep'])
    @pytest.mark.parametrize('row', ROW_VALUES)
    def test_remove_and_beep_categories_are_unaffected(self, category_action, row):
        actions = _actions(category_action, known_pattern=row, inserted_ad=row)
        assert overridden_keep_action(_pattern_marker(), category_action, actions, _region) == (category_action, None, None)

    def test_known_pattern_row_decides_when_both_apply(self):
        actions = _actions('keep', known_pattern='mark', inserted_ad='remove')
        assert overridden_keep_action(_pattern_marker(), 'keep', actions, _region) == ('mark', 'known_pattern', None)

    def test_inserted_ads_row_applies_when_known_pattern_row_is_category(self):
        actions = _actions('keep', known_pattern='category', inserted_ad='beep')
        assert overridden_keep_action(_pattern_marker(), 'keep', actions, _region) == ('beep', 'inserted_ad', {'corr': 0.1})

    def test_differential_test_is_skipped_when_the_row_is_category(self):
        def fail():
            raise AssertionError('differential evaluated')
        actions = _actions('keep', inserted_ad='category')
        assert overridden_keep_action(_inserted_marker(), 'keep', actions, fail) == ('keep', None, None)


class TestDefaultsReproduceTheStandingRules:
    @pytest.mark.parametrize('category_action', ['keep', 'mark'])
    def test_a_pattern_match_in_a_kept_or_marked_category_is_cut(self, category_action):
        ad = _pattern_marker()
        actions = SegmentActions({'sponsor': category_action})
        keep, remove = _partition_keep_ads([ad], actions)
        assert keep == [] and remove == [ad]
        assert ad['keep_overridden_by_pattern'] is True
        assert _render_action(ad, actions) == 'remove'

    @pytest.mark.parametrize('category_action', ['keep', 'mark'])
    def test_an_inserted_ad_in_a_kept_or_marked_category_is_cut(self, category_action):
        ad = _inserted_marker()
        actions = SegmentActions({'sponsor': category_action})
        keep, remove = _partition_keep_ads([ad], actions, _evidence())
        assert keep == [] and remove == [ad]
        assert ad['keep_overridden_by_differential'] is True
        assert _render_action(ad, actions) == 'remove'

    def test_a_plain_marker_in_a_kept_category_is_kept(self):
        ad = _inserted_marker(start=300.0, end=340.0)
        keep, remove = _partition_keep_ads([ad], SegmentActions({'sponsor': 'keep'}), _evidence())
        assert keep == [ad] and remove == []
        assert ad['action_applied'] == 'keep'


@pytest.mark.parametrize('rule, make', [
    ('known_pattern', lambda: (_pattern_marker(), None)),
    ('inserted_ad', lambda: (_inserted_marker(), _evidence())),
])
@pytest.mark.parametrize('category_action', ['keep', 'mark'])
class TestEachRowValue:
    def _run(self, rule, make, category_action, row):
        ad, evidence = make()
        actions = _actions(category_action, **{rule: row})
        keep, remove = _partition_keep_ads([ad], actions, evidence)
        return ad, actions, keep, remove

    def test_category_leaves_the_category_action(self, rule, make, category_action):
        ad, _actions_map, keep, remove = self._run(rule, make, category_action, 'category')
        assert keep == [ad] and remove == []
        assert ad['action_applied'] == category_action
        assert 'keep_overridden_by_pattern' not in ad
        assert 'keep_overridden_by_differential' not in ad

    @pytest.mark.parametrize('row', ['remove', 'beep'])
    def test_remove_and_beep_cut_with_that_action(self, rule, make, category_action, row):
        ad, actions, keep, remove = self._run(rule, make, category_action, row)
        assert keep == [] and remove == [ad]
        assert _render_action(ad, actions) == row

    @pytest.mark.parametrize('row', ['mark', 'keep'])
    def test_mark_and_keep_leave_it_in_with_that_action(self, rule, make, category_action, row):
        ad, _actions_map, keep, remove = self._run(rule, make, category_action, row)
        assert keep == [ad] and remove == []
        assert ad['action_applied'] == row
        assert ad['was_cut'] is False
        stamp = 'keep_overridden_by_pattern' if rule == 'known_pattern' else 'keep_overridden_by_differential'
        assert ad[stamp] is True
        assert 'keep_override_action' not in ad

    @pytest.mark.parametrize('row', ROW_VALUES)
    def test_late_safety_net_applies_the_same_row(self, rule, make, category_action, row):
        ad, evidence = make()
        actions = _actions(category_action, **{rule: row})
        remaining = _apply_late_keep_safety_net([ad], [ad], actions, evidence)
        expected = category_action if row == 'category' else row
        if expected in ('remove', 'beep'):
            assert remaining == [ad]
            assert _render_action(ad, actions) == expected
        else:
            assert remaining == []
            assert ad['action_applied'] == expected

    @pytest.mark.parametrize('row', ROW_VALUES)
    def test_pass_two_applies_the_same_row(self, rule, make, category_action, row):
        original, evidence = make()
        processed = dict(original, start=original['start'] - 5.0, end=original['end'] - 5.0)
        if rule == 'known_pattern':
            processed.pop('pattern_defined')
        actions = _actions(category_action, **{rule: row})
        rem_p, rem_o, kept_p, kept_o = _partition_pass2_category_actions(
            [processed], [original], actions, evidence)
        expected = category_action if row == 'category' else row
        if expected in ('remove', 'beep'):
            assert rem_o == [original] and rem_p == [processed] and kept_o == []
            assert _partition_cut_actions([processed, original], actions)[0]['action_applied'] == expected
            assert original['action_applied'] == expected
        else:
            assert kept_o == [original] and kept_p == [processed] and rem_o == []
            assert original['action_applied'] == expected
            assert processed['action_applied'] == expected


class TestBeepAndMarkResults:
    def test_a_beep_row_renders_as_a_beep_cut(self):
        actions = _actions('keep', known_pattern='beep')
        ad = _pattern_marker()
        _keep, remove = _partition_keep_ads([ad], actions)
        cuts = _stamp_and_carve_cuts('slug', 'ep', remove, [ad], actions, [])
        assert [(c['start'], c['end'], c['action_applied']) for c in cuts] == [(10.0, 40.0, 'beep')]
        assert ad['action_applied'] == 'beep'

    @pytest.mark.parametrize('category_action', ['keep', 'mark'])
    def test_a_mark_row_produces_an_ad_chapter(self, category_action):
        actions = _actions(category_action, known_pattern='mark')
        ad = _pattern_marker(900.0, 960.0)
        keep, _remove = _partition_keep_ads([ad], actions)
        assert keep == [ad] and ad['action_applied'] == 'mark'
        config = AdChapterConfig(actions=actions, title_format='Ad: {label}', resume_title='Show',
                                 min_confidence=0.9)
        topics = [{'startTime': 1, 'title': 'Intro'}, {'startTime': 1800, 'title': 'Wrap up'}]
        markers = refresh_keep_like_markers([ad], actions)
        chapters = merge_ad_chapters(topics, markers, [], 3600.0, 0.0, config)
        ad_chapters = [c for c in chapters if c.get('kind') == 'ad']
        assert [c['startTime'] for c in ad_chapters] == [900]
        assert {'startTime': 960, 'title': 'Show', 'kind': 'resume'} in chapters

    def test_a_keep_row_produces_no_chapter_in_a_marked_category(self):
        actions = _actions('mark', inserted_ad='keep')
        ad = _inserted_marker(900.0, 960.0)
        keep, _ = _partition_keep_ads([ad], actions, DifferentialEvidence(
            {'regions': [{'kind': 'differential', 'start_s': 900.0, 'end_s': 960.0, 'corr': 0.1}]}, 0.6))
        assert keep == [ad] and ad['action_applied'] == 'keep'
        config = AdChapterConfig(actions=actions, min_confidence=0.9)
        chapters = merge_ad_chapters([], refresh_keep_like_markers([ad], actions), [], 3600.0, 0.0, config)
        assert chapters == []


class TestRefreshWithoutRecut:
    def test_a_row_mark_survives_a_category_keep(self):
        marker = _pattern_marker(action_applied='mark', was_cut=False)
        assert refreshed_keep_like_action(marker, _actions('keep', known_pattern='mark')) == 'mark'

    def test_switching_the_row_to_category_follows_the_category(self):
        marker = _pattern_marker(action_applied='mark', was_cut=False)
        assert refreshed_keep_like_action(marker, _actions('keep', known_pattern='category')) == 'keep'

    def test_an_inserted_ad_stamp_follows_its_row(self):
        marker = _inserted_marker(action_applied='keep', was_cut=False, keep_overridden_by_differential=True)
        assert refreshed_keep_like_action(marker, _actions('keep', inserted_ad='mark')) == 'mark'

    def test_a_cutting_row_never_cuts_on_refresh(self):
        marker = _pattern_marker(action_applied='mark', was_cut=False)
        assert refreshed_keep_like_action(marker, _actions('keep', known_pattern='remove')) == 'mark'


class TestStamps:
    def test_stale_stamps_are_cleared_when_no_row_applies(self):
        ad = _inserted_marker(start=300.0, end=340.0, keep_overridden_by_differential=True,
                              keep_override_corr=0.1, keep_override_action='beep')
        assert _resolve_keep_override(ad, 'keep', _actions('keep'), _evidence()) == 'keep'
        for key in ('keep_overridden_by_differential', 'keep_override_corr', 'keep_override_action'):
            assert key not in ad

    def test_a_stale_cut_stamp_is_ignored_once_the_category_cuts(self):
        ad = _inserted_marker(keep_override_action='beep')
        assert _render_action(ad, _actions('remove')) == 'remove'


class TestMergeOwnership:
    def test_effective_action_follows_the_known_pattern_row(self):
        marker = _pattern_marker()
        assert effective_resolved_action(marker, SegmentActions({'sponsor': 'keep'})) == 'remove'
        for row, expected in (('category', 'keep'), ('beep', 'beep'), ('mark', 'mark'), ('keep', 'keep')):
            assert effective_resolved_action(marker, _actions('keep', known_pattern=row)) == expected

    def test_a_pattern_kept_by_its_row_is_not_owned_by_a_remove_neighbour(self):
        keep_pattern = _pattern_marker(10.0, 60.0)
        remove_llm = {'start': 40.0, 'end': 90.0, 'category': 'cross_promo', 'confidence': 0.9}
        actions = _actions('keep', known_pattern='category')
        new_last, entries = split_conflicting_action_span(
            keep_pattern, remove_llm,
            effective_resolved_action(keep_pattern, actions),
            effective_resolved_action(remove_llm, actions),
            known_pattern_action='category')
        assert (new_last['start'], new_last['end']) == (10.0, 60.0)
        assert [(e['start'], e['end']) for e in entries] == [(60.0, 90.0)]


class TestChaptersOnlyDecisions:
    CUT = {'start': 300.0, 'end': 360.0, 'category': 'sponsor', 'was_cut': True,
           'action_applied': 'remove', 'confidence': 0.95, 'pattern_defined': True,
           'validation': {'decision': 'ACCEPT'}}

    def _decide(self, actions, applied):
        return chapters_only_decisions(
            [dict(self.CUT)], applied, 1800.0, actions=actions,
            keep_override=lambda m, action: _resolve_keep_override(dict(m), action, actions))

    def test_a_cut_reproduced_by_the_default_row_is_chapters_only(self):
        assert self._decide(_actions('mark'), [{'start': 300.0, 'end': 360.0}]) is True

    def test_switching_the_row_to_mark_needs_a_recut(self):
        assert self._decide(_actions('mark', known_pattern='mark'), [{'start': 300.0, 'end': 360.0}]) is False


class TestPerFeedPrecedence:
    def test_feed_rows_override_global_rows(self, temp_db):
        temp_db.set_setting('segment_override_actions',
                            json.dumps({'known_pattern': 'beep', 'inserted_ad': 'category'}), is_default=False)
        temp_db.create_podcast('override-feed', 'https://example.com/a.xml', 'Override Feed')
        temp_db.update_podcast('override-feed', segment_override_actions=json.dumps({'known_pattern': 'mark'}))
        temp_db.create_podcast('plain-feed', 'https://example.com/b.xml', 'Plain Feed')

        assert temp_db.resolve_segment_actions('override-feed').overrides == {
            'known_pattern': 'mark', 'inserted_ad': 'category'}
        assert temp_db.resolve_segment_actions('plain-feed').overrides == {
            'known_pattern': 'beep', 'inserted_ad': 'category'}

    def test_reused_global_actions_carry_the_global_rows(self, temp_db):
        temp_db.set_setting('segment_override_actions', json.dumps({'inserted_ad': 'keep'}), is_default=False)
        temp_db.create_podcast('reuse-feed', 'https://example.com/c.xml', 'Reuse Feed')
        global_actions = temp_db.resolve_global_segment_actions()
        resolved = temp_db.resolve_segment_actions('reuse-feed', global_actions=global_actions)
        assert resolved.overrides == {'known_pattern': 'remove', 'inserted_ad': 'keep'}


GATE = 'segment_override_actions_from_differential_v1'


def _migrate(temp_db, switch=None, stored_rows=None):
    conn = temp_db.get_connection()
    conn.execute("DELETE FROM schema_migrations WHERE name = ?", (GATE,))
    conn.execute("DELETE FROM settings WHERE key IN ('dai_differential_overrides_keep', 'segment_override_actions')")
    if switch is not None:
        conn.execute("INSERT INTO settings (key, value, is_default) VALUES ('dai_differential_overrides_keep', ?, 0)",
                     (switch,))
    if stored_rows is not None:
        conn.execute("INSERT INTO settings (key, value, is_default) VALUES ('segment_override_actions', ?, 0)",
                     (stored_rows,))
    conn.commit()
    temp_db._run_segment_override_actions_from_differential_migration(conn)
    return resolve_segment_override_actions_map(temp_db.get_setting('segment_override_actions'))


class TestMigration:
    def test_switch_off_sets_inserted_ads_to_category(self, temp_db):
        assert _migrate(temp_db, 'false') == {'known_pattern': 'remove', 'inserted_ad': 'category'}
        assert temp_db.get_all_settings()['segment_override_actions']['is_default'] is False

    def test_switch_on_keeps_the_remove_default(self, temp_db):
        assert _migrate(temp_db, 'true') == DEFAULT_SEGMENT_OVERRIDE_ACTIONS
        assert temp_db.get_setting('segment_override_actions') is None

    def test_no_stored_switch_writes_nothing(self, temp_db):
        assert _migrate(temp_db) == DEFAULT_SEGMENT_OVERRIDE_ACTIONS
        assert temp_db.get_setting('segment_override_actions') is None

    def test_switch_off_keeps_a_stored_known_pattern_row(self, temp_db):
        assert _migrate(temp_db, 'false', json.dumps({'known_pattern': 'mark', 'inserted_ad': 'remove'})) == {
            'known_pattern': 'mark', 'inserted_ad': 'category'}

    def test_runs_once(self, temp_db):
        _migrate(temp_db, 'false')
        temp_db.set_setting('segment_override_actions', json.dumps({'inserted_ad': 'beep'}), is_default=False)
        temp_db._run_segment_override_actions_from_differential_migration(temp_db.get_connection())
        assert resolve_segment_override_actions_map(
            temp_db.get_setting('segment_override_actions'))['inserted_ad'] == 'beep'
