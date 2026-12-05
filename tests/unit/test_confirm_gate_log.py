"""A confirmed ad that learns nothing logs one line that names its span and why."""
import logging
from unittest.mock import MagicMock

from tests.app_bootstrap import bootstrap

bootstrap('confirm_gate_log_test_')
from api import patterns  # noqa: E402
from text_pattern_matcher import TextPatternMatcher  # noqa: E402

AD_TEXT = 'This episode is brought to you by Acme. ' * 3


def _db(segments):
    db = MagicMock()
    db.get_original_segments.return_value = segments
    db.get_episode.return_value = {}
    return db


def _confirm(start, end, segments):
    """Learn from [start, end]; returns the pattern service's matcher mock."""
    service = MagicMock()
    matcher = service.text_pattern_matcher.return_value
    matcher.create_patterns_from_ad.return_value = []
    pieces = patterns._learn_new_patterns(
        _db(segments), service, 'example-podcast', 'a1b2c3d4e5f6', start, end,
        {'start': start, 'end': end, 'sponsor': 'Acme'}, label='confirmed')
    assert pieces == []
    return matcher


def _lines(caplog, needle):
    return [r.getMessage() for r in caplog.records if needle in r.getMessage()]


def test_each_ad_in_a_request_gets_a_distinct_line(caplog):
    caplog.set_level(logging.INFO)
    _confirm(10.0, 40.0, [{'start': 10.0, 'end': 40.0, 'text': AD_TEXT}])
    _confirm(300.0, 330.0, [{'start': 300.0, 'end': 330.0, 'text': AD_TEXT}])
    lines = _lines(caplog, 'No pattern created')
    assert len(lines) == 2
    assert len(set(lines)) == 2
    assert '10.0-40.0' in lines[0] and '300.0-330.0' in lines[1]


def test_an_episode_without_stored_segments_learns_nothing(caplog):
    caplog.set_level(logging.INFO)
    matcher = _confirm(10.0, 40.0, None)
    matcher.create_patterns_from_ad.assert_not_called()
    line, = _lines(caplog, 'no stored transcript segments')
    assert '10.0-40.0' in line


def test_a_wordless_edge_segment_names_the_missing_word_times(caplog):
    """Captions or a whisper API without word times: the matcher declines an edge segment it
    cannot clip, and the confirm's line points at that reason."""
    caplog.set_level(logging.INFO)
    service = MagicMock()
    service.text_pattern_matcher.return_value = TextPatternMatcher(db=MagicMock())
    pieces = patterns._learn_new_patterns(
        _db([{'start': 10.0, 'end': 40.0, 'text': AD_TEXT}]), service, 'example-podcast',
        'a1b2c3d4e5f6', 10.2, 39.8, {'start': 10.2, 'end': 39.8, 'sponsor': 'Acme'},
        label='confirmed')
    assert pieces == []
    reason, = _lines(caplog, 'has no word timestamps')
    assert '10.2-39.8' in reason and '10.0-40.0' in reason
    summary, = _lines(caplog, 'No pattern created')
    assert '10.2-39.8' in summary and 'reason above' in summary
