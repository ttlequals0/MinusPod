"""OpenAI verbose_json returns word timestamps in a top-level array, not
nested per segment (#755). They must be folded into their segments."""
from tests.app_bootstrap import bootstrap

_test_data_dir = bootstrap('transcriber_top_words_')
from transcriber.chunking import _attach_top_level_words


def _segs():
    return [{'start': 0.0, 'end': 1.6, 'text': 'well its about time', 'words': []},
            {'start': 1.6, 'end': 3.0, 'text': 'you got here', 'words': []}]


TOP_WORDS = [
    {'word': 'Well', 'start': 0.0, 'end': 0.48},
    {'word': 'about', 'start': 0.92, 'end': 1.18},
    {'word': 'time', 'start': 1.18, 'end': 1.56},
    {'word': 'here', 'start': 2.16, 'end': 2.42},
]


def test_top_level_words_land_in_the_segment_covering_their_midpoint():
    segs = _segs()
    _attach_top_level_words(segs, TOP_WORDS)

    assert [w['word'] for w in segs[0]['words']] == ['Well', 'about', 'time']
    assert [w['word'] for w in segs[1]['words']] == ['here']


def test_words_are_sorted_within_a_segment_even_if_the_array_is_not():
    segs = _segs()
    _attach_top_level_words(segs, list(reversed(TOP_WORDS)))

    assert [w['start'] for w in segs[0]['words']] == [0.0, 0.92, 1.18]


def test_nested_words_are_left_alone():
    segs = [{'start': 0.0, 'end': 2.0, 'text': 'hi',
             'words': [{'word': 'hi', 'start': 0.0, 'end': 0.5}]}]
    _attach_top_level_words(segs, TOP_WORDS)

    assert [w['word'] for w in segs[0]['words']] == ['hi']


def test_a_word_in_no_segment_goes_to_the_one_nearest_its_span():
    segs = _segs()
    _attach_top_level_words(segs, [{'word': 'trailing', 'start': 9.0, 'end': 9.3}])

    assert segs[1]['words'][0]['word'] == 'trailing'


def test_no_top_level_words_is_a_no_op():
    segs = _segs()
    _attach_top_level_words(segs, [])

    assert segs[0]['words'] == [] and segs[1]['words'] == []


def test_a_word_missing_a_timestamp_is_skipped():
    segs = _segs()
    _attach_top_level_words(segs, [{'word': 'nostamp'}])

    assert segs[0]['words'] == [] and segs[1]['words'] == []


def _adjacent():
    return [{'start': 4.0, 'end': 10.416, 'text': 'c'},
            {'start': 10.416, 'end': 12.0, 'text': '–som fortsätter'}]


def test_zero_length_word_on_a_shared_boundary_goes_to_the_later_segment():
    segs = _adjacent()
    _attach_top_level_words(segs, [
        {'word': ' c', 'start': 9.5, 'end': 10.416},
        {'word': ' –som', 'start': 10.416, 'end': 10.416},
        {'word': ' fortsätter', 'start': 10.416, 'end': 10.936},
    ])

    assert [w['word'] for w in segs[0]['words']] == [' c']
    assert [w['word'] for w in segs[1]['words']] == [' –som', ' fortsätter']


def test_word_with_its_midpoint_exactly_on_the_boundary_stays_in_the_earlier_segment():
    segs = [{'start': 0.0, 'end': 10.5, 'text': 'x'},
            {'start': 10.5, 'end': 12.0, 'text': 'y'}]
    _attach_top_level_words(segs, [
        {'word': 'x', 'start': 10.25, 'end': 10.75},
        {'word': 'y', 'start': 10.75, 'end': 11.0},
    ])

    assert [w['word'] for w in segs[0]['words']] == ['x']
    assert [w['word'] for w in segs[1]['words']] == ['y']


def test_word_in_a_gap_between_segments_goes_to_the_nearest():
    segs = [{'start': 0.0, 'end': 1.0, 'text': 'a'},
            {'start': 2.0, 'end': 3.0, 'text': 'b'}]
    _attach_top_level_words(segs, [
        {'word': 'g1', 'start': 1.1, 'end': 1.2},
        {'word': 'g2', 'start': 1.8, 'end': 1.9},
    ])

    assert [w['word'] for w in segs[0]['words']] == ['g1']
    assert [w['word'] for w in segs[1]['words']] == ['g2']


def test_zero_length_word_at_the_end_of_the_last_segment_stays_there():
    segs = _adjacent()
    _attach_top_level_words(segs, [{'word': 'z', 'start': 12.0, 'end': 12.0}])

    assert [w['word'] for w in segs[1]['words']] == ['z']


def _words(segs):
    return [[w['word'].strip() for w in seg.get('words', [])] for seg in segs]


def test_trailing_zero_length_words_stay_with_the_segment_they_end():
    # Whisper stacks a segment's last words on its end timestamp.
    segs = [{'start': 512.164, 'end': 513.804,
             'text': 'Man kan f\u00e5 mer pengar.'},
            {'start': 513.804, 'end': 515.0, 'text': 'Jag har'}]
    _attach_top_level_words(segs, [
        {'word': ' Man', 'start': 512.164, 'end': 512.5},
        {'word': ' kan', 'start': 512.5, 'end': 512.8},
        {'word': ' f\u00e5', 'start': 512.8, 'end': 513.804},
        {'word': ' mer', 'start': 513.804, 'end': 513.804},
        {'word': ' pengar.', 'start': 513.804, 'end': 513.804},
        {'word': ' Jag', 'start': 513.804, 'end': 514.2},
        {'word': ' har', 'start': 514.2, 'end': 515.0},
    ])

    assert _words(segs) == [['Man', 'kan', 'f\u00e5', 'mer', 'pengar.'], ['Jag', 'har']]


def test_trailing_and_leading_zero_length_words_on_one_boundary():
    segs = [{'start': 355.0, 'end': 360.25, 'text': 'Vad \u00e4r dina tankar?'},
            {'start': 360.25, 'end': 362.0, 'text': 'Jag befinner'}]
    _attach_top_level_words(segs, [
        {'word': ' Vad', 'start': 355.0, 'end': 360.25},
        {'word': ' \u00e4r', 'start': 360.25, 'end': 360.25},
        {'word': ' dina', 'start': 360.25, 'end': 360.25},
        {'word': ' tankar?', 'start': 360.25, 'end': 360.25},
        {'word': ' Jag', 'start': 360.25, 'end': 360.25},
        {'word': ' befinner', 'start': 360.25, 'end': 362.0},
    ])

    assert _words(segs) == [['Vad', '\u00e4r', 'dina', 'tankar?'], ['Jag', 'befinner']]


def test_unsorted_zero_length_and_following_word_keep_their_order():
    segs = _adjacent()
    _attach_top_level_words(segs, [
        {'word': ' forts\u00e4tter', 'start': 10.416, 'end': 10.936},
        {'word': ' \u2013som', 'start': 10.416, 'end': 10.416},
        {'word': ' c', 'start': 9.5, 'end': 10.416},
    ])

    assert _words(segs)[1] == ['\u2013som', 'forts\u00e4tter']


def test_word_on_the_boundary_goes_to_the_segment_it_starts_in_once_the_earlier_one_is_complete():
    segs = [{'start': 0.0, 'end': 10.0, 'text': 'hej du'},
            {'start': 10.0, 'end': 12.0, 'text': 'och sen'}]
    _attach_top_level_words(segs, [
        {'word': ' hej', 'start': 8.0, 'end': 8.5},
        {'word': ' du', 'start': 8.5, 'end': 9.0},
        {'word': ' och', 'start': 9.5, 'end': 10.5},
        {'word': ' sen', 'start': 10.5, 'end': 11.0},
    ])

    assert [w['word'] for w in segs[0]['words']] == [' hej', ' du', ' och']
    assert [w['word'] for w in segs[1]['words']] == [' sen']


def test_non_string_word_on_a_boundary_does_not_raise():
    segs = _adjacent()
    _attach_top_level_words(segs, [
        {'word': None, 'start': 9.416, 'end': 10.416},
        {'word': ' z', 'start': 10.416, 'end': 10.416},
    ])

    assert sum(len(s.get('words', [])) for s in segs) == 2
