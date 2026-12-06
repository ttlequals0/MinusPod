"""Word timestamps from whisper backends align despite zero-length words and edge overshoot."""

import re

import pytest

from split_planning import build_split_pieces
from text_pattern_matcher import (
    TextPatternMatcher,
    _align_segment_words,
    _segments_for_pattern_learning,
    bounded_segment_texts,
    trim_piece_to_read,
)


def _segment(words, start=10.0, end=12.0, text=None):
    return {
        'start': start, 'end': end,
        'text': text if text is not None else ' '.join(w[0] for w in words),
        'words': [{'word': w, 'start': s, 'end': e} for w, s, e in words],
    }


def test_zero_length_word_aligns():
    segment = _segment([('hello', 10.0, 10.5), ('big', 10.5, 10.5), ('world', 10.5, 11.0)])
    assert _align_segment_words(segment) is not None


def test_end_before_start_is_rejected():
    segment = _segment([('hello', 10.0, 10.5), ('world', 10.9, 10.8)])
    assert _align_segment_words(segment) is None


def test_first_word_starting_before_segment_aligns_and_is_clamped():
    segment = _segment([('hello', 9.7, 10.4), ('world', 10.4, 11.0)])
    aligned = _align_segment_words(segment)
    assert aligned is not None
    assert aligned[0][2] == 10.0


def test_first_word_starting_too_far_before_segment_is_rejected():
    segment = _segment([('hello', 9.4, 10.4), ('world', 10.4, 11.0)])
    assert _align_segment_words(segment) is None


def test_last_word_ending_after_segment_aligns_and_is_clamped():
    segment = _segment([('hello', 10.0, 11.0), ('world', 11.0, 12.3)])
    aligned = _align_segment_words(segment)
    assert aligned is not None
    assert aligned[-1][3] == 12.0


def test_last_word_ending_too_far_after_segment_is_rejected():
    segment = _segment([('hello', 10.0, 11.0), ('world', 11.0, 12.6)])
    assert _align_segment_words(segment) is None


def test_interior_word_outside_segment_is_rejected():
    segment = _segment([('hello', 10.0, 10.5), ('big', 12.3, 12.4), ('world', 12.4, 12.5)])
    assert _align_segment_words(segment) is None
    segment = _segment([('hello', 10.0, 10.5), ('big', 9.7, 9.9), ('world', 10.9, 11.0)])
    assert _align_segment_words(segment) is None


def test_words_going_backwards_are_rejected():
    segment = _segment([('hello', 10.0, 10.8), ('world', 10.5, 11.0)])
    assert _align_segment_words(segment) is None


def test_single_word_overshooting_both_edges_aligns():
    segment = _segment([('hello', 9.8, 12.2)])
    aligned = _align_segment_words(segment)
    assert aligned == [(0, 5, 10.0, 12.0)]


def test_learning_span_with_zero_length_word_yields_units():
    segments = [_segment([('Visit', 10.0, 10.5), ('Acme', 10.5, 10.5), ('today', 10.5, 11.0)],
                         end=11.0)]
    units = _segments_for_pattern_learning(segments, 10.4, 11.0)
    assert units is not None
    assert [u['text'] for u in units] == ['Acme', 'today']


def test_learning_span_keeps_first_word_that_started_in_the_gap():
    segments = [_segment([('Visit', 9.8, 10.5), ('Acme', 10.5, 11.0)], end=11.0)]
    units = _segments_for_pattern_learning(segments, 10.0, 11.0)
    assert [u['text'] for u in units] == ['Visit', 'Acme']
    assert units[0]['start'] == 10.0


def test_bounded_segment_texts_clips_with_zero_length_words():
    segments = [_segment([('one', 10.0, 10.5), ('two', 10.5, 10.5), ('three', 10.5, 11.0)],
                         end=11.0)]
    assert bounded_segment_texts(segments, 10.4, 20.0) == ['two three']


def test_declined_learning_logs_the_span(temp_db, caplog):
    matcher = TextPatternMatcher(db=temp_db)
    bad = _segment([('hello', 10.0, 10.8), ('world', 10.5, 11.0)], end=11.0)
    with caplog.at_level('INFO'):
        result = matcher.create_patterns_from_ad([bad], 10.0, 11.0, sponsor='Acme')
    assert result == []
    assert 'do not align to its text' in caplog.text
    assert '10.0-11.0s' in caplog.text


def test_wordless_edge_segment_is_learned_whole_with_one_info_line(temp_db, caplog):
    segments = [{'start': 0.0, 'end': 20.0, 'text': 'Visit Acme today for a deal'},
                {'start': 20.0, 'end': 40.0, 'text': 'and use code podcast at checkout'}]
    with caplog.at_level('INFO'):
        units = _segments_for_pattern_learning(segments, 0.0, 35.0, log_decline=True,
                                               untimed_edges='whole')
        assert _segments_for_pattern_learning(segments, 0.0, 35.0, log_decline=True) is None
    assert units == segments
    assert caplog.text.count('from segment-level text') == 1
    assert 'segment(s) 20.0-40.0s' in caplog.text
    assert 'has no word timestamps' in caplog.text


def test_create_pattern_from_ad_logs_the_declined_span(temp_db, caplog):
    matcher = TextPatternMatcher(db=temp_db)
    bad = _segment([('Visit', 0.0, 20.0), ('Acme', 19.0, 40.0)], start=0.0, end=40.0)
    with caplog.at_level('INFO'):
        assert matcher.create_pattern_from_ad([bad], 5.0, 35.0, sponsor='Acme') is None
    assert 'Not learning from 5.0-35.0s' in caplog.text
    assert 'do not align to its text' in caplog.text


def test_zero_length_word_on_the_span_start_is_kept():
    segments = [_segment([('Visit', 10.0, 10.0), ('Acme', 10.0, 10.5), ('today', 10.5, 12.0)])]
    units = _segments_for_pattern_learning(segments, 10.0, 11.0)
    assert [u['text'] for u in units] == ['Visit', 'Acme']
    assert bounded_segment_texts(segments, 10.0, 11.0) == ['Visit Acme']


def test_first_word_clamped_onto_the_segment_start_is_kept():
    segments = [_segment([('Visit', 9.6, 9.9), ('Acme', 10.0, 10.5), ('today', 10.5, 12.0)])]
    units = _segments_for_pattern_learning(segments, 10.0, 11.0)
    assert [u['text'] for u in units] == ['Visit', 'Acme']


def test_zero_length_word_on_the_span_end_is_kept():
    for last in (('today', 12.0, 12.0), ('today', 12.1, 12.4)):
        segments = [_segment([('Visit', 10.0, 10.5), ('Acme', 10.5, 11.0), last])]
        units = _segments_for_pattern_learning(segments, 10.2, 12.0)
        assert [u['text'] for u in units] == ['Acme', 'today']


def _plain(start, end, text):
    return {'start': start, 'end': end, 'text': text,
            'words': [{'word': w, 'start': start + i * (end - start) / len(text.split()),
                       'end': start + (i + 1) * (end - start) / len(text.split())}
                      for i, w in enumerate(text.split())]}


INTRO = 'this episode is brought to you by acme mattress company'
MIDDLE = 'acme makes the best mattress for a good night of deep sleep'
OUTRO = 'visit acme dot com slash podcast for twenty percent off'


def _run(start, end, text, at):
    return {'start': start, 'end': end, 'text': text,
            'words': [{'word': w, 'start': at, 'end': at} for w in text.split()]}


def _read_in_talk(temp_db, intro_segment, outro_segment):
    """A 15 s read at 40-55 s in 175 s of show talk, matched by a pattern with intro and outro."""
    temp_db.create_ad_pattern(scope='global', text_template=f'{INTRO} {MIDDLE} {OUTRO}',
                              intro_variants=[INTRO], outro_variants=[OUTRO], duration=15.0,
                              sponsor_id=temp_db.create_known_sponsor('Acme'))
    talk = 'the hosts talk about the news of the week and answer listener questions'
    segments = [_plain(t, t + 5.0, talk) for t in range(0, 40, 5)]
    segments += [intro_segment, _plain(45.0, 50.0, MIDDLE), outro_segment]
    segments += [_plain(t, t + 5.0, talk) for t in range(55, 175, 5)]
    matches = TextPatternMatcher(db=temp_db).find_matches(segments)
    return [(m.start, m.end) for m in matches]


@pytest.mark.parametrize('run_at', [50.0, 52.0, 55.0])
def test_outro_on_a_run_of_same_timestamp_words_keeps_the_segment_end(temp_db, run_at):
    assert _read_in_talk(temp_db, _plain(40.0, 45.0, INTRO),
                         _run(50.0, 55.0, OUTRO, run_at)) == [(40.0, 55.0)]


@pytest.mark.parametrize('run_at, expected', [(40.0, 40.0), (43.0, 43.0), (45.0, 40.0)])
def test_intro_on_a_run_of_same_timestamp_words_keeps_the_segment_start(temp_db, run_at,
                                                                         expected):
    assert _read_in_talk(temp_db, _run(40.0, 45.0, INTRO, run_at),
                         _plain(50.0, 55.0, OUTRO)) == [(expected, 55.0)]


def _units(*rows):
    return [{'start': a, 'end': b, 'text': t} for a, b, t in rows]


def test_trimmed_piece_keeps_a_zero_length_word_on_its_start():
    units = _units((10.0, 10.0, 'Visit'), (10.0, 10.5, 'Acme'), (10.5, 12.0, 'today.'),
                   (12.0, 14.0, 'Acme is great.'))
    acme = re.compile(r'\bAcme\b')
    piece = trim_piece_to_read(units, [(10.0, 14.0)], 10.0, 14.0, acme, [], re.compile('x^'),
                               trim_lead=False)
    assert piece == (10.0, 14.0, 'Visit Acme today. Acme is great.')


def test_split_piece_gives_a_zero_length_word_on_a_divider_to_one_side():
    spans = _units((10.0, 10.0, 'Visit'), (10.0, 12.0, 'Acme'), (12.0, 12.0, 'now.'),
                   (12.0, 14.0, 'Try Bolt today.'))
    offset = 0
    for span in spans:
        span['offset'] = offset
        offset += len(span['text']) + 1
    pieces = build_split_pieces(spans, 10.0, 14.0, [12.0])
    assert [p['text'] for p in pieces] == ['Visit Acme', 'now. Try Bolt today.']


def test_trimmed_piece_followed_by_another_leaves_a_zero_length_word_on_its_end():
    units = _units((10.0, 12.0, 'Visit Acme today.'), (14.0, 14.0, 'Try'))
    acme = re.compile(r'\bAcme\b')
    args = (units, [(10.0, 14.0)], 10.0, 14.0, acme, [], re.compile('x^'))
    assert trim_piece_to_read(*args, trim_lead=False)[2] == 'Visit Acme today. Try'
    assert trim_piece_to_read(*args, trim_lead=False, closed_end=False)[2] == 'Visit Acme today.'
