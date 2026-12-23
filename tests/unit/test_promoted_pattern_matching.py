"""An auto-promoted global pattern matches in other feeds; an edge its phrases did not place,
or one estimated from its duration, is held for review rather than cut."""
import json
import logging

import pytest

from ad_detector import AdDetector
from ad_validator import AdValidator
from config import HOLD_REASON_ESTIMATED_PATTERN
from pattern_service import PatternService
from text_pattern_matcher import TextPatternMatcher

INTRO = 'This episode is sponsored by Acmezon.'
OUTRO = 'Visit acmezon.com and use code SHOW for ten percent off at Acmezon.'
BODY = [
    'Acmezon makes the sturdiest boots you will ever own, stitched by hand in small workshops.',
    'Every pair is built to last through the winter, with soles that grip on ice and wet rock.',
    'The leather is treated so it never cracks, and the lining keeps your feet dry all day long.',
    'If a seam ever splits, Acmezon repairs it for free for as long as you own the boots.',
]
READ = ' '.join([INTRO, *BODY, OUTRO])
TOPICS = ['compost', 'tomatoes', 'slugs', 'greenhouses', 'rain barrels',
          'apple trees', 'beehives', 'raised beds', 'mulch', 'pruning']


def _talk(count, offset=0):
    return [f"Segment {offset + i}: let us talk about {TOPICS[(offset + i) % 10]} for a while, "
            f"my guest has number {offset + i} strong opinions on {TOPICS[(offset + i + 3) % 10]} "
            f"and the season." for i in range(count)]


def _episode(middle):
    """Ten-second segments; whatever is in middle starts at 600 s."""
    texts = _talk(60) + middle + _talk(60, 100)
    return [{'start': i * 10.0, 'end': i * 10.0 + 10.0, 'text': t} for i, t in enumerate(texts)]


# The read over six segments (600-660) and packed into two (600-620).
LONG_READ = _episode([INTRO, *BODY, OUTRO])
SHORT_READ = _episode([' '.join([INTRO, *BODY[:2]]), ' '.join([*BODY[2:], OUTRO])])
# Another show's read of the same script, with its own opening and closing line (600-660).
OWN_EDGES = _episode(['Quick break, folks, a word from a company I actually like.', *BODY,
                      'Okay, that is the break, back to the garden now.'])
INTRO_ONLY = _episode([INTRO + ' But first, a story about my neighbour and his greenhouse.'])
OUTRO_ONLY = _episode(['Anyway, as I said last week. ' + OUTRO])
# The stored intro and outro lines with 140 s of show talk between them (600-760).
PAIR_ACROSS_TALK = _episode([INTRO, *_talk(14, 300), OUTRO])


def _word_timed(segments):
    """The segments with evenly spaced word times."""
    timed = []
    for seg in segments:
        tokens = seg['text'].split(' ')
        step = (seg['end'] - seg['start']) / len(tokens)
        timed.append(dict(seg, words=[
            {'word': (' ' if i else '') + token, 'start': seg['start'] + i * step,
             'end': seg['start'] + (i + 1) * step} for i, token in enumerate(tokens)]))
    return timed


# A lone phrase that fills most of its segment: 8.6 s of the intro, 9.2 s of the outro.
LONE_INTRO_TIMED = _word_timed(_episode([INTRO + ' Anyway,']))
LONE_OUTRO_TIMED = _word_timed(_episode(['So. ' + OUTRO]))
# A second Acmezon read, sharing all body sentences but the third.
OTHER_OPEN = 'Today we are brought to you by our friends at Acmezon.'
OTHER_CLOSE = 'Head to acmezon.com slash garden and grab code DIRT at Acmezon.'
OTHER_READ = ' '.join([OTHER_OPEN, *BODY[:2], *BODY[3:], OTHER_CLOSE])
# The same script with its own opening and the second read's closing line (600-660).
OTHER_CLOSING = _episode(['Quick break, folks, a word from a company I actually like.', *BODY,
                          OTHER_CLOSE])


def _promote(db, duration):
    sponsor_id = db.create_known_sponsor(name='Acmezon')
    for index, show in enumerate(['show-a', 'show-b', 'show-c']):
        db.create_ad_pattern(
            scope='podcast', text_template=READ + ' ok' * index, podcast_id=show,
            sponsor_id=sponsor_id, intro_variants=[INTRO], outro_variants=[OUTRO],
            duration=duration)
    # Promotion copies the highest-count source; equal counts fall to created_at order, which flips on a clock tick.
    conn = db.get_connection()
    conn.execute("UPDATE ad_patterns SET confirmation_count = 5 WHERE podcast_id = 'show-a'")
    conn.commit()
    assert PatternService(db=db).auto_promote_sponsor_patterns('Acmezon') == 1
    [promoted] = db.get_ad_patterns(scope='global')
    return promoted


def _matches(db, segments):
    return TextPatternMatcher(db=db).find_matches(segments, podcast_id='show-d')


def _spans(matches):
    """(type, start, end, start unplaced, end unplaced, duration-estimated) per match."""
    return [(m.match_type, m.start, m.end, m.start_unplaced, m.end_unplaced, m.span_estimated)
            for m in matches]


def _validated(segments, matches):
    """(start, end, decision, hold_reason) per marker after the detector seam and validation."""
    detector = AdDetector.__new__(AdDetector)
    detector.pattern_service = None
    ads, regions = [], []
    for match in matches:
        detector._add_pattern_match(match, 'text_pattern', 'text', ads, regions, 'ep-1')
    validator = AdValidator(episode_duration=segments[-1]['end'], segments=segments,
                            splice_veto_enabled=False)
    return [(ad['start'], ad['end'], ad['validation']['decision'], ad.get('hold_reason'))
            for ad in validator.validate(ads).ads]


def _second_pattern(db, **kw):
    sponsor_id = db.get_known_sponsor_by_name('Acmezon')['id']
    return db.create_ad_pattern(text_template=OTHER_READ, sponsor_id=sponsor_id,
                                intro_variants=[OTHER_OPEN], outro_variants=[OTHER_CLOSE],
                                duration=55.0, **kw)


def _double_encoded_global_row(db):
    sponsor_id = db.create_known_sponsor(name='Acmezon')
    pattern_id = db.create_ad_pattern(scope='global', text_template=READ, sponsor_id=sponsor_id)
    conn = db.get_connection()
    conn.execute(
        "UPDATE ad_patterns SET intro_variants = ?, outro_variants = ? WHERE id = ?",
        (json.dumps(json.dumps([INTRO])), json.dumps(json.dumps([OUTRO])), pattern_id))
    conn.commit()
    return pattern_id


# The template is 87 words, so the template bound is 87 s: 60 is copied, a longer average is not.
@pytest.mark.parametrize('source_duration, stored', [
    (60.0, 60.0), (None, None), (0.0, None), (150.0, None), (300.0, None)])
def test_promotion_copies_the_source_duration_only_within_the_template_bound(
        temp_db, source_duration, stored):
    promoted = _promote(temp_db, duration=source_duration)
    row = temp_db.get_connection().execute(
        "SELECT intro_variants, outro_variants, avg_duration FROM ad_patterns WHERE id = ?",
        (promoted['id'],)).fetchone()
    assert json.loads(row['intro_variants']) == [INTRO]
    assert json.loads(row['outro_variants']) == [OUTRO]
    assert row['avg_duration'] == stored


@pytest.mark.parametrize('duration', [60.0, None])
@pytest.mark.parametrize('segments, end', [(LONG_READ, 660.0), (SHORT_READ, 620.0)])
def test_read_in_another_feed_is_cut_exactly_between_its_phrases(temp_db, duration, segments, end):
    _promote(temp_db, duration=duration)
    matches = _matches(temp_db, segments)
    assert _spans(matches) == [('both', 600.0, end, False, False, False)]
    assert _validated(segments, matches) == [(600.0, end, 'ACCEPT', None)]


@pytest.mark.parametrize('duration', [60.0, None])
def test_read_with_its_own_opening_and_closing_line_is_held_not_cut(temp_db, duration):
    # No stored phrase is in this read (600-660), so both edges are the content windows'.
    _promote(temp_db, duration=duration)
    matches = _matches(temp_db, OWN_EDGES)
    assert _spans(matches) == [('content', 590.0, 680.0, True, True, False)]
    assert _validated(OWN_EDGES, matches) == [
        (590.0, 680.0, 'REVIEW', HOLD_REASON_ESTIMATED_PATTERN)]


@pytest.mark.parametrize('duration', [60.0, None])
def test_phrases_paired_across_show_talk_are_held_not_cut(temp_db, duration):
    _promote(temp_db, duration=duration)
    matches = _matches(temp_db, PAIR_ACROSS_TALK)
    assert _spans(matches) == [('both', 600.0, 760.0, True, True, False)]
    assert _validated(PAIR_ACROSS_TALK, matches) == [
        (600.0, 760.0, 'REVIEW', HOLD_REASON_ESTIMATED_PATTERN)]


def test_lone_phrase_spans_the_source_duration_and_is_held(temp_db):
    _promote(temp_db, duration=60.0)
    for segments, edge, (start, end) in ((INTRO_ONLY, 'intro', (600.0, 660.0)),
                                         (OUTRO_ONLY, 'outro', (550.0, 610.0))):
        matches = _matches(temp_db, segments)
        assert _spans(matches) == [(edge, start, end, False, False, True)]
        assert _validated(segments, matches) == [
            (start, end, 'REVIEW', HOLD_REASON_ESTIMATED_PATTERN)]


def test_lone_phrase_without_a_duration_is_held_on_its_words_or_dropped(temp_db):
    # A pattern with no duration guesses no length: a lone phrase spans only its own words, and
    # only with word times. Pause-free, a learned feed pattern's phrase would be cut; a promoted
    # row's is held, since each branch alone cut nothing here (the 90 s guess was held, and the
    # double-encoded row matched nothing).
    _promote(temp_db, duration=None)
    for segments in (INTRO_ONLY, OUTRO_ONLY):
        assert _matches(temp_db, segments) == []
    for segments, edge, (start, end) in ((LONE_INTRO_TIMED, 'intro', (600.0, 600.0 + 60 / 7)),
                                         (LONE_OUTRO_TIMED, 'outro', (600.0 + 10 / 13, 610.0))):
        matches = _matches(temp_db, segments)
        assert _spans(matches) == [
            (edge, pytest.approx(start), pytest.approx(end), False, False, True)]
        [(_start, _end, decision, reason)] = _validated(segments, matches)
        assert (decision, reason) == ('REVIEW', HOLD_REASON_ESTIMATED_PATTERN)


@pytest.mark.parametrize('owner', [
    pytest.param(dict(scope='global', source='community'), id='community'),
    pytest.param(dict(scope='global', created_by='user'), id='user-global'),
    pytest.param(dict(scope='podcast', podcast_id='show-d'), id='feed-auto'),
])
def test_promoted_window_merged_into_another_patterns_match_is_held(temp_db, owner):
    # The second pattern's closing line places the end; the start is the promoted row's window.
    promoted = _promote(temp_db, duration=60.0)
    other_id = _second_pattern(temp_db, **owner)
    [match] = _matches(temp_db, OTHER_CLOSING)
    assert match.pattern_id == other_id
    assert promoted['id'] in match.absorbed_ids
    assert _spans([match]) == [('both', 590.0, 660.0, True, False, True)]
    assert _validated(OTHER_CLOSING, [match]) == [
        (590.0, 660.0, 'REVIEW', HOLD_REASON_ESTIMATED_PATTERN)]


@pytest.mark.parametrize('source_duration', [60.0, 150.0, 300.0, None])
@pytest.mark.parametrize('talk_s, decision', [(40, 'ACCEPT'), (70, 'REVIEW'), (110, 'REVIEW'),
                                              (140, 'REVIEW')])
def test_stretched_source_duration_does_not_widen_the_phrase_pairing_bound(
        temp_db, source_duration, talk_s, decision):
    # Stored intro line, show talk, stored outro line. Inside the 87 s template bound the pair
    # is cut whatever lies between (40 s of talk); a stretched source average must not move it.
    _promote(temp_db, duration=source_duration)
    segments = _episode([INTRO, *_talk(talk_s // 10, 300), OUTRO])
    matches = _matches(temp_db, segments)
    [(start, end, got, _)] = _validated(segments, matches)
    assert (start, end, got) == (600.0, 620.0 + talk_s, decision)


@pytest.mark.parametrize('owner', [
    pytest.param(dict(scope='global', source='community'), id='community'),
    pytest.param(dict(scope='global', created_by='user'), id='user-global'),
])
@pytest.mark.parametrize('segments, span', [
    # The second read's opening places the start; the promoted intro estimates the end (670 s),
    # inside the promoted row's content window, whose unplaced edge (690 s) ends the match.
    pytest.param(_episode([OTHER_OPEN, INTRO, *BODY, 'Okay, that is the break, back to the garden now.']),
                 ('both', 600.0, 690.0, False, True), id='estimated-end'),
    # The second read's closing places the end; the promoted outro estimates the start (580 s).
    pytest.param(_episode(['Quick break, folks.', BODY[0], BODY[1], OUTRO, OTHER_CLOSE]),
                 ('both', 580.0, 650.0, False, False), id='estimated-start'),
])
def test_promoted_estimate_merged_under_a_defined_owner_is_held(temp_db, owner, segments, span):
    # Needs the hold for duration-estimated edges of user and community patterns: without it the
    # defined owner's span is cut, guessed edge included. The promoted row stores a duration:
    # without one it estimates no edge (see the lone-phrase tests above).
    promoted = _promote(temp_db, duration=60.0)
    other_id = _second_pattern(temp_db, **owner)
    [match] = _matches(temp_db, segments)
    assert match.pattern_id == other_id
    assert promoted['id'] in match.absorbed_ids
    assert _spans([match]) == [(*span, True)]
    assert _validated(segments, [match]) == [
        (span[1], span[2], 'REVIEW', HOLD_REASON_ESTIMATED_PATTERN)]


def test_double_encoded_legacy_row_is_skipped_with_a_warning_and_blocks_promotion(temp_db, caplog):
    pattern_id = _double_encoded_global_row(temp_db)
    matcher = TextPatternMatcher(db=temp_db)
    with caplog.at_level(logging.WARNING, logger='podcast.textmatch'):
        for segments in (LONG_READ, INTRO_ONLY, OUTRO_ONLY):
            assert matcher.find_matches(segments, podcast_id='show-d') == []
    assert f'ids [{pattern_id}]' in caplog.text
    for index, show in enumerate(['show-a', 'show-b', 'show-c']):
        temp_db.create_ad_pattern(
            scope='podcast', text_template=READ + ' ok' * index, podcast_id=show,
            sponsor_id=temp_db.get_ad_pattern_by_id(pattern_id)['sponsor_id'],
            intro_variants=[INTRO], outro_variants=[OUTRO], duration=60.0)
    assert PatternService(db=temp_db).auto_promote_sponsor_patterns('Acmezon') == 0


def test_one_malformed_variants_value_does_not_stop_other_patterns_loading(temp_db):
    _promote(temp_db, duration=60.0)
    broken = temp_db.create_ad_pattern(scope='podcast', text_template='Some other read entirely.',
                                       podcast_id='show-d')
    conn = temp_db.get_connection()
    conn.execute("UPDATE ad_patterns SET outro_variants = 'not json' WHERE id = ?", (broken,))
    conn.commit()
    assert _spans(_matches(temp_db, LONG_READ)) == [('both', 600.0, 660.0, False, False, False)]


def test_non_string_phrases_are_dropped_on_load(temp_db):
    promoted = _promote(temp_db, duration=60.0)
    conn = temp_db.get_connection()
    conn.execute("UPDATE ad_patterns SET intro_variants = ? WHERE id = ?",
                 (json.dumps([1, None, INTRO]), promoted['id']))
    conn.commit()
    matches = _matches(temp_db, INTRO_ONLY)
    assert _spans(matches) == [('intro', 600.0, 660.0, False, False, True)]


@pytest.mark.parametrize('stored', [0.0, -30.0])
def test_non_positive_stored_duration_takes_the_no_duration_path(temp_db, stored):
    promoted = _promote(temp_db, duration=None)
    conn = temp_db.get_connection()
    cases = (INTRO_ONLY, OUTRO_ONLY, LONE_INTRO_TIMED, LONE_OUTRO_TIMED)
    expected = [_spans(_matches(temp_db, segments)) for segments in cases]
    conn.execute("UPDATE ad_patterns SET avg_duration = ? WHERE id = ?", (stored, promoted['id']))
    conn.commit()
    assert [_spans(_matches(temp_db, segments)) for segments in cases] == expected
    assert expected[0] == [] and expected[2] != []
