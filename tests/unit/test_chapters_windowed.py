"""Windowed chapter boundary detection: one call over a multi-hour transcript capped the count and
clustered boundaries, so detection runs a window at a time."""

from types import SimpleNamespace

import pytest

from tests.app_bootstrap import bootstrap, ensure_model_configured

_test_data_dir = bootstrap('chapters_windowed_test_')

import database  # noqa: E402
from chapters_generator import ChaptersGenerator, _SplitBudget  # noqa: E402
from config import (  # noqa: E402
    STAGE_TUNABLE_PAYLOAD_KEYS, resolve_chapter_geometry,
)
from llm_client import invalidate_provider_cache  # noqa: E402


def _set(key, value):
    database.Database().set_setting(key, str(value))
    # get_stage_tunable reads through llm_client's 5s TTL cache, so a write
    # here is invisible until that is flushed.
    invalidate_provider_cache()


def _clear_geometry():
    for key in ('chapter_target_seconds', 'chapter_window_seconds',
                'chapter_max_boundaries', 'chapter_min_duration_seconds'):
        database.Database().set_setting(key, '')
    invalidate_provider_cache()


class ScriptedBoundaries:
    """One boundary per call inside the requested window; None for a failed LLM call, [] for an empty window."""

    def __init__(self, fail_on=(), empty_on=()):
        self.calls = []
        self.fail_on = set(fail_on)
        self.empty_on = set(empty_on)

    def __call__(self, transcript, start, end, budget,
                 episode_description=None, anchors=None, hints=None,
                 previous_title=None, listed=None):
        index = len(self.calls)
        self.calls.append({
            'start': start, 'end': end, 'num_splits': budget.maximum,
            'episode_description': episode_description, 'anchors': anchors,
            'hints': hints, 'previous_title': previous_title, 'listed': listed,
            'target_seconds': budget.target_seconds,
        })
        if index in self.fail_on:
            return None
        if index in self.empty_on:
            return []
        return [{'original_time': start + (end - start) / 2,
                 'title': f'Topic {index}'}]


def _segments(duration=10000, step=10):
    return [
        {'start': i, 'end': i + step,
         'text': f'segment {i} with plenty of words to clear the transcript '
                 'length gate a b c d e f g h i j k l m n o p'}
        for i in range(0, duration, step)
    ]


def _generator(detector):
    gen = ChaptersGenerator(api_key='test')
    gen._detect_topic_boundaries = detector
    return gen


def _windowed(gen, duration=10000, **kwargs):
    # Callers pass geometry in; resolve it here the way generate_chapters does.
    target, window, max_boundaries, min_duration = resolve_chapter_geometry()
    return gen._detect_boundaries_windowed(
        _segments(duration), duration, target, window, max_boundaries,
        min_duration=min_duration, **kwargs)


def test_a_long_episode_is_split_into_windows():
    _clear_geometry()
    detector = ScriptedBoundaries()
    _windowed(_generator(detector))
    # 10000s at the 2700s default window is four windows.
    assert len(detector.calls) == 4
    assert detector.calls[0]['start'] == 0
    assert detector.calls[1]['start'] == 2700


def test_windows_do_not_overlap_or_leave_gaps():
    _clear_geometry()
    detector = ScriptedBoundaries()
    _windowed(_generator(detector))
    for a, b in zip(detector.calls, detector.calls[1:], strict=False):  # pairwise adjacent walk
        assert a['end'] == b['start']
    assert detector.calls[-1]['end'] == 10000


def test_boundaries_requested_come_from_the_minimum_chapter_length():
    _clear_geometry()
    detector = ScriptedBoundaries()
    _windowed(_generator(detector))
    # A 2700s window at a 180s minimum allows int(2700 / 180) - 1 = 14.
    assert detector.calls[0]['num_splits'] == 14


def test_the_target_does_not_change_the_boundaries_requested():
    _clear_geometry()
    _set('chapter_target_seconds', 300)
    detector = ScriptedBoundaries()
    _windowed(_generator(detector))
    assert detector.calls[0]['num_splits'] == 14
    assert detector.calls[0]['target_seconds'] == 300
    _clear_geometry()


def test_a_longer_minimum_chapter_asks_for_fewer_boundaries():
    _clear_geometry()
    _set('chapter_min_duration_seconds', 300)
    detector = ScriptedBoundaries()
    _windowed(_generator(detector))
    assert detector.calls[0]['num_splits'] == 8
    _clear_geometry()


def test_previous_window_title_is_passed_forward():
    _clear_geometry()
    detector = ScriptedBoundaries()
    _windowed(_generator(detector))
    assert detector.calls[0]['previous_title'] is None
    assert detector.calls[1]['previous_title'] == 'Topic 0'


def test_description_anchors_reach_their_window():
    """Show-notes anchors past the first window must not be lost, and each
    window gets only its own range."""
    _clear_geometry()
    detector = ScriptedBoundaries()
    _windowed(_generator(detector), episode_description='55:00 Late Topic',
              description_anchors=[(3300.0, 'Late Topic')])
    anchors_by_call = [c['anchors'] for c in detector.calls]
    assert anchors_by_call[0] == []
    assert ('55:00', 'Late Topic') in anchors_by_call[1]


def test_anchorless_description_goes_to_window_zero_only():
    """Prose without timestamps repeats no tokens across later windows."""
    _clear_geometry()
    detector = ScriptedBoundaries()
    _windowed(_generator(detector), episode_description='A show about tech.')
    assert detector.calls[0]['episode_description'] == 'A show about tech.'
    assert all(c['episode_description'] is None for c in detector.calls[1:])


def test_hints_are_filtered_to_each_window():
    _clear_geometry()
    hints = [
        {'type': 'seam', 'time': 100.0, 'category': 'sponsor'},
        {'type': 'range', 'start': 3000.0, 'end': 3030.0, 'category': 'sponsor'},
    ]
    detector = ScriptedBoundaries()
    _windowed(_generator(detector), hints=hints)
    assert detector.calls[0]['hints'] == [hints[0]]
    assert detector.calls[1]['hints'] == [hints[1]]
    assert detector.calls[2]['hints'] == []


def test_one_failing_window_keeps_the_others():
    _clear_geometry()
    detector = ScriptedBoundaries(fail_on=(1,))
    gen = _generator(detector)
    found = _windowed(gen)
    assert len(found) == 3
    assert gen._topic_detection_failed is True


def test_one_empty_window_is_not_a_failure():
    """A stretch can genuinely be a single topic."""
    _clear_geometry()
    detector = ScriptedBoundaries(empty_on=(2,))
    gen = _generator(detector)
    found = _windowed(gen)
    assert len(found) == 3
    assert gen._topic_detection_failed is False


def test_every_window_empty_is_a_failure():
    _clear_geometry()
    detector = ScriptedBoundaries(empty_on=(0, 1, 2, 3))
    gen = _generator(detector)
    assert _windowed(gen) == []
    assert gen._topic_detection_failed is True


def test_every_window_failing_is_a_failure():
    _clear_geometry()
    detector = ScriptedBoundaries(fail_on=(0, 1, 2, 3))
    gen = _generator(detector)
    assert _windowed(gen) == []
    assert gen._topic_detection_failed is True


def test_the_boundary_cap_stops_further_windows():
    _clear_geometry()
    _set('chapter_max_boundaries', 2)
    detector = ScriptedBoundaries()
    found = _windowed(_generator(detector))
    assert len(found) == 2
    assert len(detector.calls) == 2
    _clear_geometry()


def test_a_short_tail_window_is_skipped():
    """A trailing stretch shorter than one target chapter has no boundary to
    find, so it does not earn an LLM call."""
    _clear_geometry()
    detector = ScriptedBoundaries()
    # 2700 + 100: the second window is 100s, well under the 600s target.
    _windowed(_generator(detector), duration=2800)
    assert len(detector.calls) == 1


def test_the_old_hardcoded_cap_is_gone():
    """A long episode must be able to exceed the previous ceiling of 6."""
    _clear_geometry()
    _set('chapter_window_seconds', 600)
    _set('chapter_target_seconds', 600)
    detector = ScriptedBoundaries()
    found = _windowed(_generator(detector))
    assert len(found) > 6
    _clear_geometry()


def test_geometry_keys_are_registered_for_the_api():
    payload = {p for p, _, _ in STAGE_TUNABLE_PAYLOAD_KEYS}
    for key in ('chapterTargetSeconds', 'chapterWindowSeconds',
                'chapterMaxBoundaries', 'chapterMinDurationSeconds'):
        assert key in payload


class TestGeometryClamping:
    """resolve_chapter_geometry clamps, so a stored or env-supplied combination
    that never saw the API's cross-field check still yields workable geometry.
    """

    def test_target_is_clamped_to_the_window(self):
        _clear_geometry()
        _set('chapter_target_seconds', 3600)
        _set('chapter_window_seconds', 900)
        target, window, _, _ = resolve_chapter_geometry()
        assert target == 900
        assert window == 900
        _clear_geometry()

    def test_min_duration_is_clamped_to_the_target(self):
        _clear_geometry()
        _set('chapter_target_seconds', 120)
        _set('chapter_min_duration_seconds', 900)
        target, _, _, min_duration = resolve_chapter_geometry()
        assert min_duration <= target
        _clear_geometry()

    def test_defaults_pass_through_unclamped(self):
        _clear_geometry()
        target, window, max_boundaries, min_duration = resolve_chapter_geometry()
        assert (target, window, max_boundaries, min_duration) == (600, 2700, 40, 180)


def test_range_hint_straddling_a_seam_reaches_both_windows():
    _clear_geometry()
    hints = [{'type': 'range', 'start': 2690.0, 'end': 2712.0,
              'category': 'sponsor'}]
    detector = ScriptedBoundaries()
    _windowed(_generator(detector), hints=hints)
    assert detector.calls[0]['hints'] == hints
    assert detector.calls[1]['hints'] == hints


class _PromptCapture:
    """Stub LLM client recording the prompt _detect_topic_boundaries sends."""

    def __init__(self):
        self.prompts = []

    def messages_create(self, **kwargs):
        self.prompts.append(kwargs['messages'][0]['content'])
        return SimpleNamespace(content='05:30 Captured Topic')


def _capture_prompt(**kwargs):
    # Called at test-run time, after collection-time bootstrap() churn from
    # later-collected modules has settled onto the session's real singleton.
    ensure_model_configured(database.Database())
    gen = ChaptersGenerator(api_key='test')
    stub = _PromptCapture()
    gen._llm_client = stub
    gen._chapter_notes = kwargs.pop('chapter_notes', None)
    maximum = kwargs.pop('num_splits', 4)
    budget = _SplitBudget(maximum=maximum, legacy_target=maximum,
                          target_seconds=kwargs.pop('target_seconds', 600.0), min_duration=180.0)
    gen._detect_topic_boundaries(
        kwargs.pop('transcript', '[00:10] hello world'),
        kwargs.pop('start', 0.0), kwargs.pop('end', 2700.0), budget, **kwargs)
    return stub.prompts[0]


class TestChapterPromptSetting:
    """The chapter topic-detection prompt is an editable setting rendered via
    render_prompt/apply_override, matching the other prompt settings."""

    def teardown_method(self):
        db = database.Database()
        db.reset_setting('chapter_prompt')
        db.set_setting('chapter_prompt_override', '', is_default=True)

    def test_custom_prompt_setting_reaches_the_llm(self):
        database.Database().set_setting(
            'chapter_prompt', 'Find {num_splits} topics in: {transcript}',
            is_default=False)
        assert _capture_prompt() == 'Find 4 topics in: [00:10] hello world'

    def test_override_is_appended(self):
        database.Database().set_setting(
            'chapter_prompt_override', 'Prefer interview boundaries.',
            is_default=False)
        assert _capture_prompt().endswith(
            'ADDITIONAL INSTRUCTIONS (these take precedence):\n'
            'Prefer interview boundaries.')

    def test_default_prompt_asks_for_a_cap_and_gives_the_target(self):
        prompt = _capture_prompt(num_splits=5, end=1110.0, target_seconds=600.0)
        assert 'identify the major topic changes, at most 5' in prompt
        assert 'identify 5' not in prompt and 'identify 1' not in prompt
        assert 'A typical chapter runs about 10 minutes' in prompt
        assert 'do not split a single topic to reach a number' in prompt
        assert 'do not stop at the first change' in prompt

    def test_a_long_window_asks_for_at_most_fourteen(self):
        _clear_geometry()
        detector = _PromptCapture()
        gen = ChaptersGenerator(api_key='test')
        gen._llm_client = detector
        ensure_model_configured(database.Database())
        target, window, max_boundaries, min_duration = resolve_chapter_geometry()
        gen._detect_boundaries_windowed(
            _segments(2700), 2700, target, window, max_boundaries,
            min_duration=min_duration)
        prompt = detector.prompts[0]
        assert 'at most 14' in prompt
        assert 'A typical chapter runs about 10 minutes' in prompt

    def test_a_stored_prompt_with_only_num_splits_still_renders(self):
        database.Database().set_setting(
            'chapter_prompt', 'Find {num_splits} topics in: {transcript}',
            is_default=False)
        assert _capture_prompt(num_splits=5) == 'Find 5 topics in: [00:10] hello world'

    @pytest.mark.parametrize('template,expected', [
        ('Find {num_splits} topics in: {transcript}', 'Find 4 topics in: '),
        ('{num_splits} max, {target_minutes} min: {transcript}', '14 max, 10 min: '),
    ])
    def test_a_window_gets_the_old_count_only_when_the_prompt_ignores_the_target(self, template, expected):
        _clear_geometry()
        database.Database().set_setting('chapter_prompt', template, is_default=False)
        detector = _PromptCapture()
        gen = ChaptersGenerator(api_key='test')
        gen._llm_client = detector
        ensure_model_configured(database.Database())
        target, window, max_boundaries, min_duration = resolve_chapter_geometry()
        gen._detect_boundaries_windowed(
            _segments(2700), 2700, target, window, max_boundaries, min_duration=min_duration)
        assert detector.prompts[0].startswith(expected)

    def test_a_stored_prompt_can_use_target_minutes(self):
        database.Database().set_setting(
            'chapter_prompt', '{num_splits} max, {target_minutes} min: {transcript}',
            is_default=False)
        assert _capture_prompt(target_seconds=450.0) == '4 max, 7.5 min: [00:10] hello world'


class _ListedBoundaries:
    """Stub LLM client that returns a fixed set of topic lines."""

    def __init__(self, lines):
        self.lines = lines

    def messages_create(self, **kwargs):
        return SimpleNamespace(content='\n'.join(self.lines))


def _short_episode_generator(lines):
    ensure_model_configured(database.Database())
    gen = ChaptersGenerator(api_key='test')
    gen._llm_client = _ListedBoundaries(lines)
    return gen


class TestShortEpisodeBoundaries:
    """Geometry of a measured case: 1110s after ad removal, target 600, minimum 180."""

    def setup_method(self):
        _clear_geometry()

    def _run(self, lines):
        gen = _short_episode_generator(lines)
        target, window, max_boundaries, min_duration = resolve_chapter_geometry()
        found = gen._detect_boundaries_windowed(
            _segments(1110), 1110, target, window, max_boundaries,
            min_duration=min_duration)
        return gen, found, min_duration

    def test_the_prompt_for_that_window_asks_for_at_most_five(self):
        detector = _PromptCapture()
        gen = ChaptersGenerator(api_key='test')
        gen._llm_client = detector
        ensure_model_configured(database.Database())
        target, window, max_boundaries, min_duration = resolve_chapter_geometry()
        gen._detect_boundaries_windowed(
            _segments(1110), 1110, target, window, max_boundaries,
            min_duration=min_duration)
        prompt = detector.prompts[0]
        assert 'at most 5' in prompt
        assert 'identify 1 ' not in prompt

    def test_four_spaced_boundaries_give_five_chapters(self):
        gen, found, min_duration = self._run(
            ['03:30 One', '07:00 Two', '11:00 Three', '15:00 Four'])
        chapters = [{'startTime': 0.0, 'title': 'Intro'}] + [
            {'startTime': c['original_time'], 'title': c['title']} for c in found]
        kept = gen._enforce_min_duration(chapters, 1110, min_duration)
        assert len(kept) == 5

    def test_more_lines_than_the_cap_keeps_at_most_the_cap_spread_across_the_window(self):
        lines = [f'{m:02d}:00 Topic {m}' for m in range(1, 18)]
        _, found, min_duration = self._run(lines)
        times = [c['original_time'] for c in found]
        assert len(found) == 5
        assert all(b - a >= min_duration for a, b in zip(times, times[1:], strict=False))
        assert times[0] < 300 and times[-1] > 900

    def test_a_saved_prompt_without_the_target_still_keeps_up_to_the_cap(self):
        db = database.Database()
        db.set_setting('chapter_prompt', 'Find {num_splits} topics in: {transcript}', is_default=False)
        try:
            _gen, found, _min = self._run(['03:30 One', '07:00 Two', '11:00 Three', '15:00 Four'])
        finally:
            db.reset_setting('chapter_prompt')
        assert len(found) == 4

    def test_generate_chapters_gives_five_chapters_for_four_spaced_boundaries(self):
        gen = _short_episode_generator(
            ['03:30 One', '07:00 Two', '11:00 Three', '15:00 Four'])
        result = gen.generate_chapters(_segments(1110), episode_id='ep1')
        starts = [c['startTime'] for c in result['chapters']]
        assert starts == [1, 210, 420, 660, 900]


class TestChapterPromptInjection:
    def test_description_text_cannot_inject_placeholders(self):
        """A feed-controlled value containing '{transcript}' stays literal."""
        from utils.prompt import render_prompt_once
        out = render_prompt_once(
            'A {description_block} B {transcript}',
            description_block='evil {transcript} evil',
            transcript='THE TRANSCRIPT',
        )
        assert out == 'A evil {transcript} evil B THE TRANSCRIPT'

    def test_override_position_comes_from_the_template_only(self):
        """'{override}' inside rendered values is inert; only the operator's
        template places the override."""
        from utils.prompt import render_prompt_once, apply_override
        template = apply_override('Base {transcript}', 'EXTRA')
        out = render_prompt_once(template, transcript='has {override} inside')
        assert out.count('EXTRA') == 1
        assert '{override}' in out


class TestChapterNotes:
    def test_notes_are_the_final_paragraph(self):
        prompt = _capture_prompt(chapter_notes='Make donations their own chapter titled Donations.')
        assert prompt.endswith('\n\nFeed notes:\nMake donations their own chapter titled Donations.')

    def test_prompt_is_unchanged_without_notes(self):
        assert _capture_prompt(chapter_notes=None) == _capture_prompt()
        assert 'Feed notes:' not in _capture_prompt(chapter_notes='')

    def test_notes_are_set_per_generate_call_and_not_cached_in_the_template(self):
        ensure_model_configured(database.Database())
        gen = ChaptersGenerator(api_key='test')
        template = gen._load_chapter_prompt()
        gen.generate_chapters([], chapter_notes='  Donations get a chapter.  ')
        assert gen._chapter_notes == 'Donations get a chapter.'
        assert gen._load_chapter_prompt() == template and 'Donations' not in template[0]
        gen.generate_chapters([], chapter_notes=None)
        assert gen._chapter_notes is None
