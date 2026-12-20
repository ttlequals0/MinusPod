"""Tests for chapters_generator topic-boundary prompt construction."""
import logging
import time
from dataclasses import dataclass
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import httpx
import openai
import pytest

from tests.app_bootstrap import bootstrap

bootstrap('chapters_generator_test_')

import chapters_generator
from chapters_generator import (
    ChaptersGenerator, _SplitBudget, _pattern_show_notes_entries,
    build_segment_hints,
)
from llm_client import ProviderRateLimitedError
from llm_client import ProviderAccountChangedError
from cancel import ProcessingCancelled, ProcessingOwnershipLost
from utils import llm_call
import failover
import llm_route


def _budget(maximum):
    return _SplitBudget(maximum=maximum, legacy_target=maximum, target_seconds=600.0, min_duration=180.0)


@pytest.fixture(autouse=True)
def _no_retry_sleep(monkeypatch):
    """Chapter LLM calls go through utils.llm_call, which sleeps between
    retries. Stubs returning empty content are treated as retryable failures
    there, so neutralize the sleeps to keep these tests fast."""
    monkeypatch.setattr('utils.llm_call.time.sleep', lambda _s: None)


@pytest.fixture(autouse=True)
def _model_configured(monkeypatch):
    """Stub the model resolver rather than seeding a model setting in the
    bootstrapped DB."""
    monkeypatch.setattr('chapters_generator.get_chapters_model', lambda: 'test-model')


@dataclass
class _StubResponse:
    content: str
    model: str = 'stub-model'
    usage: dict = None
    raw_response: object = None


class _RecordingClient:
    """Stub LLM client that records every prompt + kwargs it was asked to send."""

    def __init__(self, canned_text: str = ''):
        self.canned_text = canned_text
        self.prompts: list = []
        self.calls: list = []

    def messages_create(self, **kwargs):
        self.prompts.append(kwargs['messages'][0]['content'])
        self.calls.append(kwargs)
        return _StubResponse(content=self.canned_text)

    @property
    def last_prompt(self) -> str:
        return self.prompts[-1] if self.prompts else ''

    @property
    def topic_prompt(self) -> str:
        """Return the first prompt (topic-detection), raising if absent."""
        for p in self.prompts:
            if 'identify' in p and 'major topic changes' in p:
                return p
        return ''


def _make_generator_with_stub(canned_text: str = '') -> tuple:
    gen = ChaptersGenerator(api_key='test')
    stub = _RecordingClient(canned_text=canned_text)
    gen._llm_client = stub
    return gen, stub


def _long_episode_segments(duration: int = 7200) -> list:
    """Segments for an episode long enough (> MIN_DURATION_FOR_AI) and with
    enough transcript text (> 500 chars) to trigger topic-boundary
    detection."""
    return [
        {'start': i, 'end': i + 10,
         'text': f'segment {i} with enough words to exceed the five '
                 'hundred char transcript gate a b c d e f g'}
        for i in range(0, duration, 10)
    ]


class TestDetectTopicBoundariesPromptSize:
    """Full transcript must reach the LLM (no 8,000-char cap)."""

    def test_long_transcript_not_truncated(self):
        # 40,000 chars of transcript with a unique marker well past the 8k mark.
        filler_before = 'a ' * 6000  # 12,000 chars
        marker = '[TAIL_MARKER_XYZ]'
        filler_after = 'b ' * 10000  # 20,000 chars
        transcript = f'[00:00] start\n{filler_before}\n[60:00] {marker}\n{filler_after}'
        assert len(transcript) > 8000

        gen, stub = _make_generator_with_stub(canned_text='')
        gen._detect_topic_boundaries(
            transcript=transcript,
            start_time=0.0,
            end_time=7200.0,
            budget=_budget(6),
        )

        assert marker in stub.last_prompt, (
            'Marker past byte 8000 must appear in the prompt; '
            'otherwise transcript is being truncated.'
        )
        assert transcript in stub.last_prompt, (
            'Full transcript must appear verbatim in the prompt.'
        )

    def test_num_splits_reaches_prompt(self):
        gen, stub = _make_generator_with_stub(canned_text='')
        gen._detect_topic_boundaries(
            transcript='[00:00] hello world',
            start_time=0.0,
            end_time=120.0,
            budget=_budget(4),
        )
        assert 'identify the major topic changes, at most 4' in stub.last_prompt


class TestDetectTopicBoundariesParsing:
    """LLM output parsing: valid MM:SS lines become chapters, noise is dropped."""

    def test_parses_mmss_lines_within_range(self):
        canned = "05:30 Opening segment\n45:00 Guest interview\n90:15 Closing\n"
        gen, _ = _make_generator_with_stub(canned_text=canned)
        chapters = gen._detect_topic_boundaries(
            transcript='[00:00] x',
            start_time=0.0,
            end_time=7200.0,
            budget=_budget(3),
        )
        assert [c['title'] for c in chapters] == [
            'Opening segment', 'Guest interview', 'Closing',
        ]
        assert [int(c['original_time']) for c in chapters] == [330, 2700, 5415]

    def test_rejects_timestamps_outside_range(self):
        canned = "05:30 Inside\n99:99 garbage\n200:00 Outside\n"
        gen, _ = _make_generator_with_stub(canned_text=canned)
        chapters = gen._detect_topic_boundaries(
            transcript='[00:00] x',
            start_time=0.0,
            end_time=1800.0,
            budget=_budget(3),
        )
        assert [c['title'] for c in chapters] == ['Inside']

    def test_accepts_three_digit_minutes(self):
        """Windows past 100 minutes see unbounded-minute MM:SS markers, so
        the model echoes lines like "135:42"; the parser must accept them."""
        canned = "135:42 Late Show Topic\n"
        gen, _ = _make_generator_with_stub(canned_text=canned)
        chapters = gen._detect_topic_boundaries(
            transcript='[135:00] x',
            start_time=8100.0,
            end_time=10800.0,
            budget=_budget(1),
        )
        assert chapters == [{'original_time': 8142.0, 'title': 'Late Show Topic'}]


class TestDetectTopicBoundariesDescription:
    """Episode description is injected into the prompt with an ordering instruction."""

    def test_description_reaches_prompt_when_provided(self):
        gen, stub = _make_generator_with_stub(canned_text='')
        gen._detect_topic_boundaries(
            transcript='[00:00] x',
            start_time=0.0,
            end_time=1800.0,
            budget=_budget(3),
            episode_description='00:00 Intro\n05:30 Main\n15:00 Guest',
        )
        # No extracted anchors were passed -> the raw description is injected.
        assert '00:00 Intro' in stub.last_prompt
        assert '15:00 Guest' in stub.last_prompt
        assert 'Episode description:' in stub.last_prompt
        assert 'Candidate boundaries from show notes' not in stub.last_prompt

    def test_no_description_block_when_empty(self):
        gen, stub = _make_generator_with_stub(canned_text='')
        gen._detect_topic_boundaries(
            transcript='[00:00] x',
            start_time=0.0,
            end_time=1800.0,
            budget=_budget(3),
            episode_description=None,
        )
        assert 'Episode description' not in stub.last_prompt
        assert 'prefer those timestamps' not in stub.last_prompt

    def test_whitespace_only_description_is_ignored(self):
        gen, stub = _make_generator_with_stub(canned_text='')
        gen._detect_topic_boundaries(
            transcript='[00:00] x',
            start_time=0.0,
            end_time=1800.0,
            budget=_budget(3),
            episode_description='   \n\t  ',
        )
        assert 'Episode description' not in stub.last_prompt


class TestAdjustSegmentsForAds:
    """Raw segments + ads_removed must project onto the post-ad-removal timeline."""

    def test_no_ads_returns_segments_unchanged(self):
        gen = ChaptersGenerator(api_key='test')
        segs = [{'start': 0, 'end': 10, 'text': 'a'},
                {'start': 10, 'end': 20, 'text': 'b'}]
        assert gen._adjust_segments_for_ads(segs, []) == segs
        assert gen._adjust_segments_for_ads(segs, None) == segs

    def test_drops_segments_entirely_inside_ad(self):
        gen = ChaptersGenerator(api_key='test')
        segs = [
            {'start': 0, 'end': 10, 'text': 'before'},
            {'start': 15, 'end': 25, 'text': 'inside-ad'},
            {'start': 40, 'end': 50, 'text': 'after'},
        ]
        ads = [{'start': 10, 'end': 30}]
        out = gen._adjust_segments_for_ads(segs, ads)
        texts = [s['text'] for s in out]
        assert 'inside-ad' not in texts
        assert texts == ['before', 'after']

    def test_shifts_post_ad_segments_by_ad_duration(self):
        gen = ChaptersGenerator(api_key='test')
        segs = [
            {'start': 0, 'end': 10, 'text': 'before'},
            {'start': 40, 'end': 50, 'text': 'after'},
        ]
        ads = [{'start': 10, 'end': 30}]
        out = gen._adjust_segments_for_ads(segs, ads)
        assert out[0]['start'] == 0 and out[0]['end'] == 10
        assert out[1]['start'] == 20 and out[1]['end'] == 30


class TestGenerateChaptersUnifiedEntryPoint:
    """Both pipeline and regen call the same method and get the same shape."""

    def _segments(self, duration: int = 1200):
        """Build a synthetic segment list covering `duration` seconds with enough text."""
        return [
            {'start': i, 'end': i + 10,
             'text': f'segment {i} with enough words to exceed the five hundred char gate a b c d e f g'}
            for i in range(0, duration, 10)
        ]

    def test_empty_segments_returns_empty_chapters(self):
        gen, _ = _make_generator_with_stub(canned_text='')
        out = gen.generate_chapters([])
        assert out == {'version': '1.2.0', 'chapters': []}

    def test_regen_path_no_ads_removed(self):
        gen, stub = _make_generator_with_stub(canned_text='10:00 Middle section\n')
        segs = self._segments(duration=1800)
        out = gen.generate_chapters(
            segments=segs,
            episode_description=None,
            podcast_name='Show',
            episode_title='Ep',
        )
        assert out['version'] == '1.2.0'
        assert len(out['chapters']) >= 1
        assert 'Transcript:' in stub.topic_prompt

    def test_pipeline_path_applies_ad_adjustment(self):
        gen, stub = _make_generator_with_stub(canned_text='')
        # Build enough segments so the post-adjustment transcript exceeds the
        # 500-char gate and _detect_topic_boundaries actually runs.
        text_filler = 'words ' * 20  # 120 chars/segment
        segs = [
            {'start': i, 'end': i + 10, 'text': f'pre {text_filler}'}
            for i in range(0, 500, 10)
        ] + [
            {'start': 500, 'end': 560, 'text': 'ad body should be dropped'},
        ] + [
            {'start': i, 'end': i + 10, 'text': f'post {text_filler}'}
            for i in range(560, 1400, 10)
        ]
        ads = [{'start': 500, 'end': 560}]
        gen.generate_chapters(
            segments=segs,
            ads_removed=ads,
            podcast_name='Show',
            episode_title='Ep',
        )
        topic_prompt = stub.topic_prompt
        assert topic_prompt, 'Topic-detection prompt must have been sent'
        # Post-adjustment: the segment originally at 560 should now start at 500 (08:20).
        assert '[08:20] post' in topic_prompt
        assert 'ad body should be dropped' not in topic_prompt


class TestPatternShowNotesEntries:
    """Deterministic show-note timestamp extraction (start-of-line times only)."""

    def test_extracts_plain_mmss_lines(self):
        desc = "00:00 Intro\n05:30 Main topic\n15:00 Guest interview"
        assert _pattern_show_notes_entries(desc) == [
            (0, 'Intro'), (330, 'Main topic'), (900, 'Guest interview')]

    def test_extracts_bracketed_and_parenthesized_leading_times(self):
        result = dict(_pattern_show_notes_entries("[00:30] Welcome\n(12:45) Deep dive"))
        assert result == {30: 'Welcome', 765: 'Deep dive'}

    def test_strips_html_wrappers(self):
        desc = "<p>00:00 Intro</p><br/>05:30 Main<br>15:00 Guest"
        assert dict(_pattern_show_notes_entries(desc)) == {0: 'Intro', 330: 'Main', 900: 'Guest'}

    def test_empty_when_no_timestamps(self):
        assert _pattern_show_notes_entries("Just a regular description.") == []

    def test_empty_for_none_or_blank(self):
        assert _pattern_show_notes_entries(None) == []
        assert _pattern_show_notes_entries('') == []
        assert _pattern_show_notes_entries('   \n  ') == []

    def test_sorted_by_time(self):
        desc = "15:00 Late\n05:30 Mid\n00:00 Start"
        assert [t for t, _ in _pattern_show_notes_entries(desc)] == [0, 330, 900]

    def test_drops_too_short_or_numeric_titles(self):
        result = dict(_pattern_show_notes_entries("00:00 A\n05:30 12345\n10:00 Real Title"))
        assert result == {600: 'Real Title'}


class TestDescriptionAnchorPromptInjection:
    """Anchors extracted from the description go into the prompt as candidate boundaries."""

    def test_anchors_inject_candidate_block(self):
        gen, stub = _make_generator_with_stub(canned_text='')
        gen._detect_topic_boundaries(
            transcript='[00:00] x',
            start_time=0.0,
            end_time=1800.0,
            budget=_budget(3),
            episode_description="00:00 Intro\n05:30 Main\n15:00 Guest",
            anchors=[('00:00', 'Intro'), ('05:30', 'Main'), ('15:00', 'Guest')],
        )
        prompt = stub.last_prompt
        assert 'Candidate boundaries from show notes:' in prompt
        assert '00:00 Intro' in prompt
        assert '05:30 Main' in prompt
        assert '15:00 Guest' in prompt
        assert 'Episode description:' not in prompt

    def test_no_anchors_falls_back_to_plain_description(self):
        gen, stub = _make_generator_with_stub(canned_text='')
        gen._detect_topic_boundaries(
            transcript='[00:00] x',
            start_time=0.0,
            end_time=1800.0,
            budget=_budget(3),
            episode_description="A discussion about modern podcasting and AI.",
        )
        prompt = stub.last_prompt
        assert 'Candidate boundaries from show notes:' not in prompt
        assert 'Episode description:' in prompt
        assert 'A discussion about modern podcasting' in prompt


class TestChapterTunablesAreConfigDriven:
    """Chapters generator reads per-stage config, not legacy literals (pins against a hardcoded
    temperature=0.3 returning)."""

    def test_boundary_temperature_reads_from_config(self, monkeypatch):
        from llm_client import _clear_provider_cache
        _clear_provider_cache()
        monkeypatch.setenv('CHAPTER_BOUNDARY_TEMPERATURE', '0.05')

        gen, stub = _make_generator_with_stub(canned_text='')
        gen._detect_topic_boundaries(
            transcript='[00:00] x', start_time=0.0, end_time=1800.0, budget=_budget(3),
        )
        _clear_provider_cache()
        assert stub.calls[-1]['temperature'] == 0.05

    def test_title_temperature_reads_from_config(self, monkeypatch):
        from llm_client import _clear_provider_cache
        _clear_provider_cache()
        monkeypatch.setenv('CHAPTER_TITLE_TEMPERATURE', '0.9')

        gen, stub = _make_generator_with_stub(canned_text='Title One')
        gen._call_claude_for_titles(
            chapter_requests=[{'index': 0, 'excerpt': 'hello', 'position': 'start'}],
            podcast_name='p', episode_title='e',
        )
        _clear_provider_cache()
        assert stub.calls[-1]['temperature'] == 0.9

    def test_boundary_max_tokens_reads_from_config(self, monkeypatch):
        from llm_client import _clear_provider_cache
        _clear_provider_cache()
        monkeypatch.setenv('CHAPTER_BOUNDARY_MAX_TOKENS', '512')

        gen, stub = _make_generator_with_stub(canned_text='')
        gen._detect_topic_boundaries(
            transcript='[00:00] x', start_time=0.0, end_time=1800.0, budget=_budget(3),
        )
        _clear_provider_cache()
        assert stub.calls[-1]['max_tokens'] == 512


class _SequenceClient:
    """Stub LLM client that returns its responses in order."""

    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls: list = []

    def messages_create(self, **kwargs):
        self.calls.append(kwargs)
        response = self.responses[min(len(self.calls), len(self.responses)) - 1]
        if isinstance(response, Exception):
            raise response
        return response


def _cut_off(content, reasoning_tokens=1478):
    """An answer the provider stopped at a 1500-token budget."""
    return SimpleNamespace(
        content=content, model='stub-model', finish_reason='length',
        usage={'input_tokens': 100, 'output_tokens': 1500,
               'reasoning_tokens': reasoning_tokens})


class TestCutOffAnswerAfterReasoning:
    """A reasoning model that spends most of the budget thinking leaves a
    partial list of boundaries. That earns the retry with reasoning off,
    like an empty answer does, instead of passing as a complete answer."""

    FULL = "05:30 Opening segment\n45:00 Guest interview\n90:15 Closing\n"

    def _generator(self, *responses):
        gen = ChaptersGenerator(api_key='test')
        gen._llm_client = _SequenceClient(*responses)
        return gen, gen._llm_client

    def test_topic_detection_retries_without_reasoning(self):
        gen, client = self._generator(
            _cut_off("05:30 Opening segment\n45:0"), _StubResponse(self.FULL))
        chapters = gen._detect_topic_boundaries(
            transcript='[00:00] x', start_time=0.0, end_time=7200.0,
            budget=_budget(3),
        )
        assert [c['title'] for c in chapters] == [
            'Opening segment', 'Guest interview', 'Closing',
        ]
        assert len(client.calls) == 2
        assert client.calls[1]['reasoning_effort'] == 'none'

    def test_show_notes_call_retries_without_reasoning(self):
        gen, client = self._generator(
            _cut_off("05:30 Opening segment\n45:0"), _StubResponse(self.FULL))
        assert gen._show_notes_call('prompt', 'chapter show-notes alignment') == self.FULL
        assert client.calls[1]['reasoning_effort'] == 'none'

    def test_answer_cut_off_without_much_reasoning_is_kept(self):
        """Mostly answer, little reasoning: turning reasoning off would buy
        the same cut-off answer, so the partial one stands."""
        partial = _cut_off("05:30 Opening segment\n45:0", reasoning_tokens=200)
        gen, client = self._generator(partial, _StubResponse(self.FULL))
        chapters = gen._detect_topic_boundaries(
            transcript='[00:00] x', start_time=0.0, end_time=7200.0,
            budget=_budget(3),
        )
        assert [c['title'] for c in chapters] == ['Opening segment']
        assert len(client.calls) == 1

    def _detect(self, gen):
        return gen._detect_topic_boundaries(
            transcript='[00:00] x', start_time=0.0, end_time=7200.0,
            budget=_budget(3),
        )

    def test_retry_cut_off_again_returns_the_retry_answer(self):
        """The retry is never worse than the first answer: cut off a second
        time, its own partial list stands instead of failing the window."""
        gen, client = self._generator(
            _cut_off("05:30 Opening segment\n45:0"),
            _cut_off("05:30 Opening segment\n45:00 Guest interview\n90:"))
        assert [c['title'] for c in self._detect(gen)] == [
            'Opening segment', 'Guest interview',
        ]
        assert len(client.calls) == 2

    def test_retry_that_raises_keeps_the_first_answer(self):
        gen, client = self._generator(
            _cut_off("05:30 Opening segment\n45:0"), ValueError('bad request'))
        assert [c['title'] for c in self._detect(gen)] == ['Opening segment']
        assert len(client.calls) == 2

    def test_usage_without_reasoning_tokens_keeps_the_answer(self):
        """Anthropic and Ollama report no reasoning count, so the share of
        the budget reasoning took is unknown and the answer stands."""
        partial = SimpleNamespace(
            content="05:30 Opening segment\n45:0", model='stub-model',
            finish_reason='max_tokens', reasoning_present=True,
            usage={'input_tokens': 100, 'output_tokens': 1500})
        gen, client = self._generator(partial, _StubResponse(self.FULL))
        assert [c['title'] for c in self._detect(gen)] == ['Opening segment']
        assert len(client.calls) == 1

    @pytest.mark.parametrize('reasoning_tokens, calls', [(750, 1), (751, 2)])
    def test_retry_starts_above_half_the_output(self, reasoning_tokens, calls):
        gen, client = self._generator(
            _cut_off("05:30 Opening segment\n45:0", reasoning_tokens=reasoning_tokens),
            _StubResponse(self.FULL))
        self._detect(gen)
        assert len(client.calls) == calls


class TestAdjustSegmentsReplacementDuration:
    def test_shift_compensates_for_beep_insertion(self):
        gen = ChaptersGenerator(api_key='test')
        segs = [
            {'start': 0, 'end': 10, 'text': 'before'},
            {'start': 40, 'end': 50, 'text': 'after'},
        ]
        ads = [{'start': 10, 'end': 30}]
        out = gen._adjust_segments_for_ads(segs, ads, replacement_duration=2.0)
        assert out[1]['start'] == 22 and out[1]['end'] == 32


class _FailingClient:
    """Stub client whose messages_create always raises, counting attempts."""

    def __init__(self, error: Exception):
        self.error = error
        self.calls = 0

    def messages_create(self, **kwargs):
        self.calls += 1
        raise self.error


class TestBoundaryDedupKeepsLater:
    """Boundaries closer than MIN_DEDUP_WINDOW keep the later one, never the intro."""

    def _run(self, times):
        gen, _ = _make_generator_with_stub()
        boundaries = [{'original_time': t, 'title': f'Topic {t}'} for t in times]
        with patch.object(gen, '_detect_boundaries_windowed', return_value=boundaries), \
             patch('chapters_generator.call_llm', return_value=(_StubResponse(''), None)):
            result = gen.generate_chapters(
                segments=_long_episode_segments(3600), podcast_name='Show', episode_title='Episode')
        return {c['startTime']: c['title'] for c in result['chapters']}

    def test_later_topic_replaces_short_promo(self):
        out = self._run([350, 1905, 1964, 2603])
        assert out[1964] == 'Topic 1964'
        assert 1905 not in out

    def test_boundary_inside_intro_window_is_dropped(self):
        out = self._run([30])
        assert 30 not in out
        assert min(out) == 1

    def test_chain_keeps_only_last(self):
        out = self._run([1000, 1050, 1100])
        assert 1100 in out
        assert 1000 not in out and 1050 not in out


class TestSharedLLMCallPath:
    """Chapter LLM calls must go through utils.llm_call (retries + error
    classification) and degrade gracefully when every retry fails."""

    def _failing_generator(self):
        gen = ChaptersGenerator(api_key='test')
        client = _FailingClient(RuntimeError('transient 500'))
        gen._llm_client = client
        return gen, client

    @pytest.mark.parametrize('response', ['', 'Opening topic'])
    def test_incomplete_title_response_marks_generated_chapters_degraded(self, response):
        gen, _ = _make_generator_with_stub()
        with patch.object(gen, '_detect_boundaries_windowed', return_value=[
                {'original_time': 900, 'title': None}]), \
             patch('chapters_generator.call_llm', return_value=(_StubResponse(response), None)):
            result = gen.generate_chapters(
                segments=_long_episode_segments(1800), podcast_name='Show', episode_title='Episode')

        assert len(result['chapters']) == 2
        assert gen.chapters_degraded is True
        assert gen.chapters_degradation_reason == 'chapter title generation failed'

    def test_boundary_failure_retries_then_returns_none(self):
        gen, client = self._failing_generator()
        with patch('utils.llm_call.is_retryable_error', return_value=True), \
             patch('utils.llm_call.calculate_backoff', return_value=0.0), \
             patch('llm_route.llm_client.get_llm_max_retries', return_value=2):
            chapters = gen._detect_topic_boundaries(
                transcript='[00:00] x',
                start_time=0.0,
                end_time=1800.0,
                budget=_budget(3),
            )
        # None signals a failed call (vs [] for a legitimately empty window).
        assert chapters is None
        # 3 primary attempts (max_retries=2) + 2 secondary fallback retries.
        assert client.calls == 5

    def test_title_failure_retries_then_degrades_to_generic_titles(self):
        gen, client = self._failing_generator()
        chapters = [
            {'startTime': 0, 'title': None, 'source': 'auto', 'needs_title': True},
            {'startTime': 300, 'title': None, 'source': 'ai', 'needs_title': True},
        ]
        segments = [{'start': 0, 'end': 600, 'text': 'hello world'}]
        with patch('utils.llm_call.is_retryable_error', return_value=True), \
             patch('utils.llm_call.calculate_backoff', return_value=0.0), \
             patch('llm_route.llm_client.get_llm_max_retries', return_value=2):
            out = gen.generate_chapter_titles(chapters, segments, 'Show', 'Ep')
        assert client.calls == 5
        assert out[0]['title'] == 'Introduction'
        assert out[1]['title'] == 'Part 1'
        assert not any(ch['needs_title'] for ch in out)
        assert gen._title_generation_failed is True

    def test_non_retryable_failure_fails_once(self):
        gen, client = self._failing_generator()
        with patch('utils.llm_call.is_retryable_error', return_value=False), \
             patch('llm_route.llm_client.get_llm_max_retries', return_value=2):
            chapters = gen._detect_topic_boundaries(
                transcript='[00:00] x',
                start_time=0.0,
                end_time=1800.0,
                budget=_budget(3),
            )
        assert chapters is None
        assert client.calls == 1

    def test_full_pipeline_degradation_reported_on_generator(self, caplog):
        """Regression #530: both topic-detection and title-generation LLM calls failing on a long episode
        must show as chapters_degraded / reason on the generator and be logged."""
        gen = ChaptersGenerator(api_key='test')
        client = _FailingClient(RuntimeError('temperature rejected'))
        gen._llm_client = client

        segments = _long_episode_segments()

        with patch('utils.llm_call.is_retryable_error', return_value=False), \
             caplog.at_level(logging.WARNING, logger='chapters_generator'):
            out = gen.generate_chapters(
                segments=segments,
                podcast_name='Show',
                episode_title='Ep',
                episode_id='ep-degraded',
            )

        assert out['chapters'] == [{'startTime': 1, 'title': 'Introduction'}]
        assert gen.chapters_degraded is True
        assert 'topic detection failed' in gen.chapters_degradation_reason
        assert 'title generation failed' in gen.chapters_degradation_reason
        assert any(
            'chapters degraded to a single chapter' in rec.message
            for rec in caplog.records
        )


class _OverflowingTopicClient:
    """Stub client whose topic-detection prompts overflow Ollama's num_ctx
    while title prompts succeed (#893)."""

    def messages_create(self, **kwargs):
        from llm_client import OllamaContextOverflowError
        prompt = kwargs['messages'][0]['content']
        if 'major topic changes' in prompt:
            raise OllamaContextOverflowError(
                'cut', num_ctx=16384, prompt_tokens=8195, estimated_tokens=21000)
        return _StubResponse(content='Introduction')


class TestContextOverflowDegradation:
    def test_overflow_named_in_degradation_reason(self):
        gen = ChaptersGenerator(api_key='test')
        gen._llm_client = _OverflowingTopicClient()

        gen.generate_chapters(
            segments=_long_episode_segments(duration=5400),
            podcast_name='Show',
            episode_title='Ep',
            episode_id='ep-overflow',
        )

        assert gen.chapters_degraded is True
        assert 'topic detection failed' in gen.chapters_degradation_reason
        assert 'num_ctx=16384' in gen.chapters_degradation_reason


class _SplitTextClient:
    """Stub client returning unparseable prose for topic-detection prompts
    and a real title otherwise, to isolate the topic-detection gap from
    title-generation failure."""

    def messages_create(self, **kwargs):
        prompt = kwargs['messages'][0]['content']
        if 'major topic changes' in prompt:
            text = "Nothing here resembles a clean topic transition."
        else:
            text = "Introduction"
        return _StubResponse(content=text)


class TestEmptyTopicDetectionDegradation:
    """A response that succeeds at the API level but yields zero parsed boundaries degrades like a
    failed detection call on a long episode."""

    def test_empty_result_on_long_episode_flags_degraded(self, caplog):
        """A non-empty response with no MM:SS topic lines makes _detect_topic_boundaries return []
        without an exception; that must still degrade the run."""
        gen = ChaptersGenerator(api_key='test')
        gen._llm_client = _SplitTextClient()

        with caplog.at_level(logging.WARNING, logger='chapters_generator'):
            out = gen.generate_chapters(
                segments=_long_episode_segments(duration=5400),
                podcast_name='Show',
                episode_title='Ep',
                episode_id='ep-empty-topics',
            )

        assert out['chapters'] == [{'startTime': 1, 'title': 'Introduction'}]
        assert gen.chapters_degraded is True
        assert gen.chapters_degradation_reason
        assert any(
            'chapters degraded to a single chapter' in rec.message
            for rec in caplog.records
        )

    def test_failed_detection_call_still_flags_degraded(self, monkeypatch):
        """None (failed call) from _detect_topic_boundaries degrades the run."""
        gen = ChaptersGenerator(api_key='test')
        gen._llm_client = object()
        monkeypatch.setattr(
            gen, '_detect_topic_boundaries', lambda *a, **kw: None,
        )

        out = gen.generate_chapters(
            segments=_long_episode_segments(duration=5400),
            podcast_name='Show',
            episode_title='Ep',
            episode_id='ep-raising',
        )

        assert out['chapters'] == [{'startTime': 1, 'title': 'Introduction'}]
        assert gen.chapters_degraded is True
        assert 'topic detection failed' in gen.chapters_degradation_reason

    def test_short_episode_single_chapter_not_flagged(self):
        """A genuinely short episode never reaches AI topic detection
        (MIN_DURATION_FOR_AI gate); ending up with one chapter there is
        normal, not degradation."""
        gen, stub = _make_generator_with_stub(canned_text='Intro Title')
        segments = [{'start': 0, 'end': 300, 'text': 'short episode'}]

        out = gen.generate_chapters(
            segments=segments,
            podcast_name='Show',
            episode_title='Ep',
            episode_id='ep-short',
        )

        assert out['chapters'] == [{'startTime': 1, 'title': 'Intro Title'}]
        assert gen.chapters_degraded is False
        # AI topic detection is never invoked below MIN_DURATION_FOR_AI.
        assert stub.topic_prompt == ''

    def test_missing_client_degrades_long_episode_with_actionable_reason(self, monkeypatch):
        gen = ChaptersGenerator()
        monkeypatch.setattr(gen, '_initialize_client', lambda: None)
        monkeypatch.setattr(gen, '_client_for', lambda _route: None)

        out = gen.generate_chapters(
            segments=_long_episode_segments(duration=5400),
            podcast_name='Show', episode_title='Ep')

        assert out['chapters'] == [{'startTime': 1, 'title': 'Introduction'}]
        assert gen.chapters_degraded is True
        assert gen.chapters_degradation_reason == (
            f'chapter topic detection failed; chapter title generation failed; '
            f'{chapters_generator.CHAPTERS_AI_UNAVAILABLE}')

    def test_missing_client_short_single_chapter_remains_healthy(self, monkeypatch):
        gen = ChaptersGenerator()
        monkeypatch.setattr(gen, '_initialize_client', lambda: None)
        monkeypatch.setattr(gen, '_client_for', lambda _route: None)

        out = gen.generate_chapters(
            segments=[{'start': 0, 'end': 300, 'text': 'short episode'}],
            podcast_name='Show', episode_title='Ep')

        assert out['chapters'] == [{'startTime': 1, 'title': 'Introduction'}]
        assert gen.chapters_degraded is False


@pytest.mark.parametrize('error', [
    ProviderAccountChangedError('account changed'),
    ProcessingCancelled(),
    ProcessingOwnershipLost(),
])
def test_topic_boundary_control_errors_propagate(monkeypatch, error):
    gen = ChaptersGenerator(api_key='test')
    monkeypatch.setattr(chapters_generator, 'call_llm', MagicMock(side_effect=error))

    with pytest.raises(type(error)):
        gen._detect_topic_boundaries(
            transcript='[00:00] x', start_time=0, end_time=1800, budget=_budget(3))


@pytest.mark.parametrize('error', [
    ProviderAccountChangedError('account changed'),
    ProcessingCancelled(),
    ProcessingOwnershipLost(),
])
def test_title_generation_control_errors_propagate(monkeypatch, error):
    gen = ChaptersGenerator(api_key='test')
    monkeypatch.setattr(gen, '_call_claude_for_titles', MagicMock(side_effect=error))
    chapters = [{'startTime': 0, 'title': None, 'needs_title': True}]

    with pytest.raises(type(error)):
        gen.generate_chapter_titles(chapters, [], 'Show', 'Ep')


def test_chapter_calls_do_not_force_json_response_format():
    gen, stub = _make_generator_with_stub(canned_text='05:30 Topic A\n')
    gen._detect_topic_boundaries(
        transcript='[00:00] x', start_time=0.0, end_time=1800.0, budget=_budget(1))
    assert stub.calls[-1].get('response_format') is None


@pytest.mark.parametrize('phase_call', ['boundaries', 'titles'])
def test_chapter_calls_use_secondary_route_and_standby_model(monkeypatch, phase_call):
    primary_error = openai.APIConnectionError(
        request=httpx.Request('POST', 'https://example.com'))
    primary = _RecordingClient()
    primary.messages_create = MagicMock(side_effect=primary_error)
    standby = _RecordingClient('05:00 Topic' if phase_call == 'boundaries' else 'Chapter One')
    standby.messages_create = MagicMock(wraps=standby.messages_create)
    fallback_route = llm_route.Route(
        phase='chapters', provider_key='openai-compatible', model_id='standby-chapters',
        base_url='http://127.0.0.1:11434/v1', slot='failover',
        credential_slot='failover', account_id='standby-account')
    live = SimpleNamespace(
        route={'configured_model': 'configured-chapters', 'credential_slot': 'secondary'},
        model='configured-chapters', provider='anthropic', credential_slot='secondary',
        timeout=4.0, max_retries=0)
    ledger_calls = []

    def ledger(client, kwargs, model, **meta):
        ledger_calls.append((client, model, meta))
        kwargs['model'] = model
        return client.messages_create(**kwargs)

    monkeypatch.setattr(chapters_generator, 'live_route_params', lambda *_args: live)
    gen = ChaptersGenerator(api_key='test')
    monkeypatch.setattr(gen, '_client_for', lambda _route: primary)
    monkeypatch.setattr(llm_call, '_ledger_call_once', ledger)
    monkeypatch.setattr(llm_call, '_is_retryable', lambda _error: False)
    monkeypatch.setattr(failover, 'llm_target_for_slot', lambda _slot: 'llm:b')
    monkeypatch.setattr(failover, 'is_configured', lambda _target: True)
    monkeypatch.setattr(failover, 'trigger', lambda *_args, **_kwargs: True)
    monkeypatch.setattr(llm_call, '_failover_route', lambda *_args, **_kwargs: fallback_route)
    monkeypatch.setattr(llm_call, 'client_for_route', lambda _route: standby)
    monkeypatch.setattr(llm_call, 'get_llm_max_retries', lambda *_args: 0)
    monkeypatch.setattr(llm_call, 'get_llm_timeout', lambda *_args: 4.0)

    if phase_call == 'boundaries':
        result = gen._detect_topic_boundaries(
            transcript='[00:00] Topic starts', start_time=0, end_time=1800, budget=_budget(1))
        assert result == [{'original_time': 300, 'title': 'Topic'}]
    else:
        result = gen.generate_chapter_titles(
            [{'startTime': 0, 'title': None, 'needs_title': True}],
            [{'start': 0, 'end': 600, 'text': 'Topic'}], 'Show', 'Episode')
        assert result[0]['title'] == 'Chapter One'

    assert primary.messages_create.call_count == 1
    assert standby.messages_create.call_count == 1
    assert ledger_calls[0][1] == 'configured-chapters'
    assert ledger_calls[0][2]['credential_slot'] == 'secondary'
    assert ledger_calls[0][2]['provider_key'] == 'anthropic'
    assert ledger_calls[1][1] == 'standby-chapters'
    assert ledger_calls[1][2]['credential_slot'] == 'failover'
    assert ledger_calls[0][2]['phase_key'] == ledger_calls[1][2]['phase_key'] == 'chapters'


def test_chapter_transient_failure_without_standby_returns_fallback(monkeypatch):
    primary_error = openai.APIConnectionError(
        request=httpx.Request('POST', 'https://example.com'))
    primary = _RecordingClient()
    primary.messages_create = MagicMock(side_effect=primary_error)
    gen = ChaptersGenerator(api_key='test')
    monkeypatch.setattr(gen, '_client_for', lambda _route: primary)
    monkeypatch.setattr(chapters_generator, 'live_route_params', lambda *_args: SimpleNamespace(
        route={'configured_model': 'configured-chapters', 'credential_slot': 'secondary'},
        model='configured-chapters', provider='anthropic', credential_slot='secondary',
        timeout=4.0, max_retries=0))
    monkeypatch.setattr(llm_call, '_ledger_call_once',
                        lambda client, kwargs, model, **_meta: client.messages_create(**kwargs))
    monkeypatch.setattr(llm_call, '_is_retryable', lambda _error: False)
    monkeypatch.setattr(failover, 'llm_target_for_slot', lambda _slot: 'llm:b')
    monkeypatch.setattr(failover, 'is_configured', lambda _target: True)
    monkeypatch.setattr(failover, 'trigger', lambda *_args, **_kwargs: False)
    monkeypatch.setattr(llm_call, '_failover_route', lambda *_args, **_kwargs: None)

    assert gen._detect_topic_boundaries(
        transcript='[00:00] Topic starts', start_time=0, end_time=1800, budget=_budget(1)) is None
    assert primary.messages_create.call_count == 1


# Same mixed remove+beep applied cut list as
# tests/unit/test_beep_timeline_mapping.py's MIXED_CUTS, cross-checked there
# against utils.time.adjust_timestamp/merge_cut_spans directly.
_MIXED_CUTS = [
    {'start': 100.0, 'end': 130.0, 'replacement_duration': 2.0},   # remove
    {'start': 200.0, 'end': 210.0, 'replacement_duration': 10.0},  # beep
]


class TestBuildSegmentHints:
    """build_segment_hints maps markers onto the processed timeline via the
    existing utils.time.adjust_timestamp mapping helper."""

    def test_remove_marker_becomes_single_seam(self):
        markers = [{'start': 100.0, 'end': 130.0, 'action_applied': 'remove',
                    'category': 'sponsor'}]
        hints = build_segment_hints(markers, _MIXED_CUTS)
        assert hints == [{'type': 'seam', 'time': pytest.approx(100.0),
                          'category': 'sponsor'}]

    def test_beep_marker_becomes_range(self):
        markers = [{'start': 200.0, 'end': 210.0, 'action_applied': 'beep',
                    'category': 'cross_promo'}]
        hints = build_segment_hints(markers, _MIXED_CUTS)
        assert len(hints) == 1
        assert hints[0]['type'] == 'range'
        assert hints[0]['start'] == pytest.approx(172.0)
        assert hints[0]['end'] == pytest.approx(182.0)
        assert hints[0]['category'] == 'cross_promo'

    def test_keep_marker_becomes_range(self):
        # 400s sits after both cuts: 28s shift from the remove span (30 - 2
        # clip), zero extra from the beep span (10s span, 10s replacement).
        markers = [{'start': 400.0, 'end': 420.0, 'action_applied': 'keep',
                    'category': 'self_promo'}]
        hints = build_segment_hints(markers, _MIXED_CUTS)
        assert hints[0]['type'] == 'range'
        assert hints[0]['start'] == pytest.approx(372.0)
        assert hints[0]['end'] == pytest.approx(392.0)

    def test_mark_marker_becomes_range(self):
        """A mark marker is physically identical to a kept one in the
        processed audio, so it must hint a range exactly like keep."""
        markers = [{'start': 400.0, 'end': 420.0, 'action_applied': 'mark',
                    'category': 'self_promo'}]
        hints = build_segment_hints(markers, _MIXED_CUTS)
        assert hints[0]['type'] == 'range'
        assert hints[0]['start'] == pytest.approx(372.0)
        assert hints[0]['end'] == pytest.approx(392.0)

    def test_mixed_remove_and_beep_markers_both_present(self):
        markers = [
            {'start': 100.0, 'end': 130.0, 'action_applied': 'remove', 'category': 'sponsor'},
            {'start': 200.0, 'end': 210.0, 'action_applied': 'beep', 'category': 'intro'},
        ]
        hints = build_segment_hints(markers, _MIXED_CUTS)
        assert [h['type'] for h in hints] == ['seam', 'range']
        assert hints[0]['category'] == 'sponsor'
        assert hints[1]['category'] == 'intro'

    def test_pending_review_marker_has_no_action_applied_and_is_skipped(self):
        # Markers held for review are never stamped with action_applied
        # until resolved; they must not leak into hints as if resolved.
        markers = [{'start': 100.0, 'end': 130.0, 'category': 'sponsor',
                    'held_for_review': True}]
        assert build_segment_hints(markers, _MIXED_CUTS) == []

    def test_no_markers_returns_empty(self):
        assert build_segment_hints(None, _MIXED_CUTS) == []
        assert build_segment_hints([], _MIXED_CUTS) == []

    def test_no_cuts_maps_identity(self):
        # No applied cuts at all (e.g. an episode with only kept segments):
        # processed time equals original time.
        markers = [{'start': 50.0, 'end': 60.0, 'action_applied': 'keep',
                    'category': 'sponsor'}]
        hints = build_segment_hints(markers, None)
        assert hints[0]['start'] == 50.0
        assert hints[0]['end'] == 60.0

    def test_unknown_category_normalizes_to_sponsor(self):
        markers = [{'start': 100.0, 'end': 130.0, 'action_applied': 'remove',
                    'category': 'not_a_real_category'}]
        hints = build_segment_hints(markers, _MIXED_CUTS)
        assert hints[0]['category'] == 'sponsor'


class TestSegmentHintsPromptInjection:
    """The topic-detection prompt gets a hints block only when hints exist,
    and is otherwise byte-identical to before hints existed."""

    def test_hints_block_present_when_hints_given(self):
        gen, stub = _make_generator_with_stub(canned_text='')
        hints = [
            {'type': 'seam', 'time': 90.0, 'category': 'sponsor'},
            {'type': 'range', 'start': 300.0, 'end': 330.0, 'category': 'cross_promo'},
        ]
        gen._detect_topic_boundaries(
            transcript='[00:00] x', start_time=0.0, end_time=1800.0, budget=_budget(3),
            hints=hints,
        )
        prompt = stub.last_prompt
        assert 'Detected ad/segment positions:' in prompt
        assert '01:30 ad/segment break (sponsor)' in prompt
        assert '05:00-05:30 ad/segment (cross_promo)' in prompt
        assert 'CANDIDATE boundaries' in prompt
        assert 'not' in prompt.lower() and 'just because' in prompt

    def test_no_hints_block_when_hints_none(self):
        gen, stub = _make_generator_with_stub(canned_text='')
        gen._detect_topic_boundaries(
            transcript='[00:00] x', start_time=0.0, end_time=1800.0, budget=_budget(3),
            hints=None,
        )
        assert 'Detected ad/segment positions:' not in stub.last_prompt

    def test_prompt_byte_identical_with_empty_hints(self):
        gen, stub = _make_generator_with_stub(canned_text='')
        gen._detect_topic_boundaries(
            transcript='[00:00] x', start_time=0.0, end_time=1800.0, budget=_budget(3),
        )
        baseline = stub.last_prompt

        gen2, stub2 = _make_generator_with_stub(canned_text='')
        gen2._detect_topic_boundaries(
            transcript='[00:00] x', start_time=0.0, end_time=1800.0, budget=_budget(3),
            hints=[],
        )
        assert stub2.last_prompt == baseline


class TestGenerateChaptersHintsWiring:
    """generate_chapters composes hints from segment_markers/marker_cuts and
    threads them into the topic-detection call: checks the composed prompt,
    not model behavior."""

    def _segments(self, duration: int = 1800) -> list:
        return [
            {'start': i, 'end': i + 10,
             'text': f'segment {i} with enough words to exceed the five hundred char gate a b c d e f g'}
            for i in range(0, duration, 10)
        ]

    def test_segment_markers_reach_topic_prompt(self):
        gen, stub = _make_generator_with_stub(canned_text='')
        markers = [{'start': 300.0, 'end': 330.0, 'action_applied': 'remove',
                    'category': 'sponsor'}]
        gen.generate_chapters(
            segments=self._segments(),
            podcast_name='Show', episode_title='Ep',
            segment_markers=markers,
        )
        assert 'Detected ad/segment positions:' in stub.topic_prompt
        assert '05:00 ad/segment break (sponsor)' in stub.topic_prompt

    def test_no_segment_markers_no_hints_block(self):
        gen, stub = _make_generator_with_stub(canned_text='')
        gen.generate_chapters(
            segments=self._segments(),
            podcast_name='Show', episode_title='Ep',
        )
        assert stub.topic_prompt, 'Topic-detection prompt must have been sent'
        assert 'Detected ad/segment positions:' not in stub.topic_prompt

    def test_marker_cuts_used_instead_of_ads_removed_for_hint_mapping(self):
        """Regen-endpoint call shape: ads_removed is omitted (segments are
        already ad-adjusted), marker_cuts is supplied separately just to map
        hint positions."""
        gen, stub = _make_generator_with_stub(canned_text='')
        markers = [{'start': 100.0, 'end': 130.0, 'action_applied': 'remove',
                    'category': 'sponsor'}]
        cuts = [{'start': 100.0, 'end': 130.0, 'replacement_duration': 2.0}]
        gen.generate_chapters(
            segments=self._segments(),
            podcast_name='Show', episode_title='Ep',
            segment_markers=markers, marker_cuts=cuts,
        )
        # Nothing precedes this cut, so the seam maps to its own start (100s).
        assert '01:40 ad/segment break (sponsor)' in stub.topic_prompt


RATE_LIMITED = ProviderRateLimitedError('resets in 900s', retry_after_seconds=900.0)


class TestProviderRateLimitPropagates:
    """A 429 carrying a provider reset is queue-wide state (#696), so it must
    reach the caller that records the hold instead of degrading the run."""

    def _rate_limited(self, monkeypatch):
        """A generator whose every LLM call comes back rate limited."""
        monkeypatch.setattr(chapters_generator, 'call_llm',
                            lambda **kwargs: (None, RATE_LIMITED))
        gen = ChaptersGenerator(api_key='test')
        gen._llm_client = object()
        return gen

    def test_topic_detection_raises(self, monkeypatch):
        gen = self._rate_limited(monkeypatch)

        with pytest.raises(ProviderRateLimitedError) as raised:
            gen._detect_topic_boundaries(
                transcript='[00:00] x', start_time=0.0, end_time=1800.0,
                budget=_budget(3))
        assert raised.value is RATE_LIMITED

    def test_generate_chapters_propagates(self, monkeypatch):
        gen = self._rate_limited(monkeypatch)

        with pytest.raises(ProviderRateLimitedError):
            gen.generate_chapters(
                segments=_long_episode_segments(duration=5400),
                podcast_name='Show', episode_title='Ep',
                episode_id='ep-rate-limited')

    def test_title_generation_raises(self, monkeypatch):
        gen = self._rate_limited(monkeypatch)
        chapters = [{'startTime': 0, 'title': None, 'needs_title': True}]

        with pytest.raises(ProviderRateLimitedError):
            gen.generate_chapter_titles(
                chapters, _long_episode_segments(duration=1800), 'Show', 'Ep')


class TestFeedNotesInTitlePrompt:
    def _title_prompt(self, notes):
        gen, stub = _make_generator_with_stub(canned_text='Title One')
        gen._chapter_notes = notes
        gen._call_claude_for_titles(
            chapter_requests=[{'index': 0, 'excerpt': 'hello', 'position': 'start'}],
            podcast_name='p', episode_title='e')
        return stub.last_prompt

    def test_notes_are_the_final_paragraph(self):
        assert self._title_prompt('Donations get a chapter.').endswith(
            '\n\nFeed notes:\nDonations get a chapter.')

    def test_no_notes_leaves_prompt_unchanged(self):
        assert 'Feed notes:' not in self._title_prompt(None)


class TestChapterLanguage:
    def test_instruction_names_the_code_or_the_transcript_language(self):
        from chapters_generator import chapter_language_instruction
        assert "ISO 639 code 'de'" in chapter_language_instruction('DE')
        assert 'language the transcript is spoken in' in chapter_language_instruction('auto')
        assert chapter_language_instruction(None) == ''
        assert chapter_language_instruction('en') == ''
        assert chapter_language_instruction(' EN ') == ''
        assert chapter_language_instruction('') == ''

    def test_title_prompt_carries_the_language_before_the_feed_notes(self):
        from chapters_generator import chapter_language_instruction
        gen, stub = _make_generator_with_stub(canned_text='Titel Eins')
        gen._language_instruction = chapter_language_instruction('de')
        gen._chapter_notes = 'Donations get a chapter.'
        gen._call_claude_for_titles(
            chapter_requests=[{'index': 0, 'excerpt': 'hallo', 'position': 'start'}],
            podcast_name='p', episode_title='e')
        assert stub.last_prompt.endswith(
            f"\n\n{chapter_language_instruction('de')}\n\nFeed notes:\nDonations get a chapter.")

    def test_topic_prompt_carries_the_language(self):
        from chapters_generator import chapter_language_instruction
        gen, stub = _make_generator_with_stub(canned_text='')
        gen._language_instruction = chapter_language_instruction('auto')
        gen._detect_topic_boundaries(
            transcript='[00:00] x', start_time=0.0, end_time=1800.0, budget=_budget(3))
        assert stub.last_prompt.endswith(chapter_language_instruction('auto'))

    def test_generate_chapters_without_language_adds_nothing(self):
        gen, _ = _make_generator_with_stub(canned_text='')
        gen.generate_chapters(segments=[], podcast_name='p', episode_title='e')
        assert gen._language_instruction == ''
        gen.generate_chapters(segments=[], podcast_name='p', episode_title='e', language='fr')
        assert "'fr'" in gen._language_instruction


@pytest.mark.parametrize('title', [' ', '\u00a0', ' \n', 'a-', '1', '.', '9 '])
def test_show_notes_entries_are_linear_on_a_hostile_title(title):
    text = '00:00 x' + title * (60_000 // len(title)) + 'y'
    start = time.perf_counter()
    _pattern_show_notes_entries(text)
    assert time.perf_counter() - start < 1.0
