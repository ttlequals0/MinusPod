"""Where a query is first spoken in a stored transcript."""
from utils.transcript_position import first_match_seconds, query_terms

TRANSCRIPT = '\n'.join([
    '[00:00:00.000 --> 00:00:04.000] Welcome to the show',
    '[00:01:40.000 --> 00:01:44.000] Today the lighthouse keeper speaks',
    '[00:03:20.000 --> 00:03:24.000] The lighthouse keeper left the lamp on',
])


def test_the_first_segment_with_the_whole_phrase_wins():
    assert first_match_seconds(TRANSCRIPT, 'lighthouse keeper') == 100.0


def test_all_terms_in_a_segment_beat_a_segment_with_one_term():
    text = '[00:00:10.000 --> 00:00:12.000] keeper\n[00:00:20.000 --> 00:00:22.000] the lamp and the keeper'
    assert first_match_seconds(text, 'lamp keeper') == 20.0


def test_a_term_found_in_another_form_still_matches():
    assert first_match_seconds(TRANSCRIPT, 'lighthouses') == 100.0


def test_no_match_or_no_timing_is_none():
    assert first_match_seconds(TRANSCRIPT, 'submarine') is None
    assert first_match_seconds('no timing here, a lighthouse', 'lighthouse') is None
    assert first_match_seconds(TRANSCRIPT, '   ') is None


def test_a_stopword_query_still_has_terms():
    assert query_terms('the') == ['the'] and query_terms('the lighthouse') == ['lighthouse']
