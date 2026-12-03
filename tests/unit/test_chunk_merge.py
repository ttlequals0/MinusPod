"""Tests for merging chunk transcripts across their shared overlap."""
from transcriber.chunking import merge_overlapping_segments
from utils.text import transcript_gaps


def _seg(start, end, text):
    return {'start': start, 'end': end, 'text': text}


def _holes(segments):
    return transcript_gaps(sorted(segments, key=lambda s: s['start']), 0.5)


def _overlaps(segments):
    return [
        (a['text'], b['text'])
        for a, b in zip(segments, segments[1:], strict=False)
        if b['start'] < a['end'] - 0.05
    ]


# Chunk 1 covers 0-630 s, chunk 2 starts at 600 s: 600-630 is transcribed twice.
CHUNK_START = 600.0
OVERLAP = 30.0


def test_truncated_tail_is_replaced_not_duplicated():
    # Shape of a real seam: chunk 1's last segment is cut off at its 630 s end,
    # chunk 2 transcribes the whole sentence and runs past 630 s.
    existing = [
        _seg(590.0, 601.5, 'a'),
        _seg(601.5, 610.2, 'b'),
        _seg(610.2, 617.9, 'c'),
        _seg(617.9, 624.1, 'd'),
        _seg(624.14, 629.90, 'Docrates är ett privat cancersjukhus'),
    ]
    new = [
        _seg(600.3, 601.4, 'a-tail'),
        _seg(601.6, 610.1, 'b'),
        _seg(610.3, 618.0, 'c'),
        _seg(618.0, 624.0, 'd'),
        _seg(624.72, 630.34, 'Dokrates är ett privat cancersjukhus specialiserat'),
        _seg(630.6, 636.0, 'e'),
    ]

    merged = merge_overlapping_segments(existing, new, CHUNK_START, OVERLAP)

    assert _overlaps(merged) == []
    texts = [s['text'] for s in merged]
    assert sum('ancersjukhus' in t for t in texts) == 1
    assert texts[-2:] == ['Dokrates är ett privat cancersjukhus specialiserat', 'e']
    assert texts[:2] == ['a', 'b']


def test_new_segment_starting_before_truncated_tail():
    # Chunk 2's segment starts before chunk 1's truncated last segment and
    # repeats it with more words.
    existing = [
        _seg(605.0, 612.0, 'p'),
        _seg(612.0, 620.0, 'q'),
        _seg(620.5, 627.2, 'r'),
        _seg(627.38, 629.92, 'Man vet inte, men det kan bli lite som finanskrisen.'),
    ]
    new = [
        _seg(605.1, 612.1, 'p'),
        _seg(612.1, 620.2, 'q'),
        _seg(620.4, 624.3, 'r1'),
        _seg(624.46, 630.82, 'Det känns som att fallet blir, man vet ju inte, men det kan ju nästan bli lite som finanskrisen där'),
        _seg(631.0, 640.0, 's'),
    ]

    merged = merge_overlapping_segments(existing, new, CHUNK_START, OVERLAP)

    assert _overlaps(merged) == []
    assert sum('finanskrisen' in s['text'] for s in merged) == 1
    assert merged[-1]['text'] == 's'


def test_cut_is_the_shared_boundary_nearest_the_middle():
    # Every boundary is shared; the switch from chunk 1 to chunk 2 happens at
    # 615 s, the middle of the 600-630 s both chunks transcribed.
    existing = [_seg(600.0 + i * 3, 603.0 + i * 3, f'e{i}') for i in range(10)]
    new = [_seg(600.0 + i * 3, 603.0 + i * 3, f'n{i}') for i in range(14)]

    merged = merge_overlapping_segments(existing, new, CHUNK_START, OVERLAP)

    assert [s['text'] for s in merged] == [f'e{i}' for i in range(5)] + [f'n{i}' for i in range(5, 14)]


def test_misaligned_segmentation_keeps_one_copy_of_each_stretch():
    # The two chunks split the same speech at different points; the cut has to
    # be a boundary both of them have (616 s).
    existing = [
        _seg(600.0, 607.0, 'e1'),
        _seg(607.0, 616.0, 'e2'),
        _seg(616.0, 622.0, 'e3'),
        _seg(622.0, 629.9, 'e4'),
    ]
    new = [
        _seg(600.0, 604.0, 'n1'),
        _seg(604.0, 616.0, 'n2'),
        _seg(616.0, 625.0, 'n3'),
        _seg(625.0, 634.0, 'n4'),
    ]

    merged = merge_overlapping_segments(existing, new, CHUNK_START, OVERLAP)

    assert [s['text'] for s in merged] == ['e1', 'e2', 'n3', 'n4']


def test_previous_chunk_missing_keeps_all_new_segments():
    # A failed middle chunk leaves the existing transcript ending long before
    # this chunk; nothing in the new chunk is a duplicate.
    existing = [_seg(10.0, 20.0, 'early')]
    new = [_seg(600.5, 605.0, 'n1'), _seg(605.0, 612.0, 'n2')]

    merged = merge_overlapping_segments(existing, new, CHUNK_START, OVERLAP)

    assert [s['text'] for s in merged] == ['early', 'n1', 'n2']


def test_silent_overlap_keeps_everything():
    existing = [_seg(580.0, 598.0, 'before')]
    new = [_seg(631.0, 640.0, 'after')]

    merged = merge_overlapping_segments(existing, new, CHUNK_START, OVERLAP)

    assert [s['text'] for s in merged] == ['before', 'after']


def test_empty_inputs():
    seg = [_seg(1.0, 2.0, 'x')]
    assert merge_overlapping_segments([], seg, CHUNK_START, OVERLAP) == seg
    assert merge_overlapping_segments(seg, [], CHUNK_START, OVERLAP) == seg


def test_no_clean_cut_keeps_every_stretch():
    # The chunks share no segment boundary in the overlap, so every possible cut
    # runs through a segment of one of them. Splitting anywhere would lose part
    # of 609-619 s from both; keeping a duplicate sentence is the lesser harm.
    existing = [
        _seg(580.0, 600.0, 'before'),
        _seg(600.0, 609.0, 'e1'),
        _seg(609.0, 622.0, 'e2'),
        _seg(622.0, 629.9, 'e3'),
    ]
    new = [
        _seg(600.2, 606.5, 'n1'),
        _seg(606.5, 619.0, 'n2'),
        _seg(619.0, 633.0, 'n3'),
        _seg(633.0, 640.0, 'n4'),
    ]

    merged = merge_overlapping_segments(existing, new, CHUNK_START, OVERLAP)

    assert _holes(merged) == []
    assert [s['text'] for s in merged] == ['before', 'e1', 'e2', 'e3', 'n3', 'n4']


def test_one_long_segment_per_chunk_is_not_dropped_by_both():
    existing = [_seg(580.0, 601.0, 'before'), _seg(601.0, 629.9, 'long-1')]
    new = [_seg(600.2, 628.0, 'long-2'), _seg(628.0, 655.0, 'after')]

    merged = merge_overlapping_segments(existing, new, CHUNK_START, OVERLAP)

    assert _holes(merged) == []


def test_boundaries_apart_by_more_than_jitter_keep_the_stretch_between():
    # The new chunk puts each boundary 0.4 s later. Pairing them would keep
    # 'e2' from neither chunk before 610.4 s, and a word there would be lost.
    existing = [_seg(600.0, 610.0, 'e1'), _seg(610.0, 620.0, 'e2'), _seg(620.0, 629.9, 'e3')]
    new = [_seg(600.2, 610.4, 'n1'), _seg(610.4, 620.4, 'n2'), _seg(620.4, 635.0, 'n3')]

    merged = merge_overlapping_segments(existing, new, CHUNK_START, OVERLAP)

    assert [s['text'] for s in merged] == ['e1', 'e2', 'e3', 'n3']


def test_short_last_chunk_cuts_in_the_middle_of_what_both_transcribed():
    # The episode ends at 614 s, so chunk 2 is 600-614 s. Both chunks share the
    # boundaries at 604 s and 611 s; 604 s is nearer the middle of 600.2-613.9 s.
    existing = [_seg(590.0, 600.0, 'e0'), _seg(600.0, 604.0, 'e1'),
                _seg(604.0, 611.0, 'e2'), _seg(611.0, 613.9, 'e3')]
    new = [_seg(600.2, 604.0, 'n1'), _seg(604.0, 611.0, 'n2'), _seg(611.0, 613.9, 'n3')]

    merged = merge_overlapping_segments(existing, new, CHUNK_START, OVERLAP)

    assert [s['text'] for s in merged] == ['e0', 'e1', 'n2', 'n3']


def test_previous_chunk_ending_early_bounds_the_cut():
    # Chunk 1 has nothing after 606 s. The shared span is 600.2-606 s, so the
    # boundary at 601.5 s is nearer its middle than the one at 605 s.
    existing = [_seg(590.0, 600.0, 'e0'), _seg(600.0, 601.5, 'e1'),
                _seg(601.5, 605.0, 'e2'), _seg(605.0, 606.0, 'e3')]
    new = [_seg(600.2, 601.5, 'n1'), _seg(601.5, 605.0, 'n2'), _seg(605.0, 606.0, 'n3'),
           _seg(607.0, 612.0, 'n4'), _seg(612.0, 620.0, 'n5')]

    merged = merge_overlapping_segments(existing, new, CHUNK_START, OVERLAP)

    assert [s['text'] for s in merged] == ['e0', 'e1', 'n2', 'n3', 'n4', 'n5']


def test_new_chunk_starting_late_bounds_the_cut():
    # Chunk 2 hears nothing before 622 s. The shared span is 622-629.9 s: its
    # first second is too close to the edge, so the cut is the 626 s boundary.
    existing = [_seg(600.0, 611.0, 'e0'), _seg(611.0, 618.0, 'e1'), _seg(618.0, 622.0, 'e2'),
                _seg(622.0, 626.0, 'e3'), _seg(626.0, 629.9, 'e4')]
    new = [_seg(622.0, 626.0, 'n1'), _seg(626.0, 630.5, 'n2'), _seg(630.5, 640.0, 'n3')]

    merged = merge_overlapping_segments(existing, new, CHUNK_START, OVERLAP)

    assert [s['text'] for s in merged] == ['e0', 'e1', 'e2', 'e3', 'n2', 'n3']


def test_boundary_at_the_new_chunks_truncated_start_is_not_a_cut():
    # Chunk 2's first segment starts mid-word at 600 s; chunk 1 happens to start
    # a segment at the same time. Cutting there would drop chunk 1's complete
    # sentence for chunk 2's truncated one.
    existing = [_seg(580.0, 600.05, 'e0'), _seg(600.05, 612.0, 'complete'),
                _seg(612.0, 629.9, 'e2')]
    new = [_seg(600.0, 612.4, 'truncated'), _seg(612.4, 640.0, 'n2')]

    merged = merge_overlapping_segments(existing, new, CHUNK_START, OVERLAP)

    assert [s['text'] for s in merged] == ['e0', 'complete', 'e2', 'n2']


def test_cut_is_not_used_where_the_new_chunk_skipped_speech():
    # Chunk 2's decoder skipped 613-624 s. Cutting at 610 s would drop chunk 1's
    # only copy of that stretch; the 624 s boundary loses nothing.
    existing = [_seg(590.0, 600.0, 'e0'), _seg(600.0, 610.0, 'e1'), _seg(610.0, 618.0, 'e2'),
                _seg(618.0, 624.0, 'e3'), _seg(624.0, 629.9, 'e4')]
    new = [_seg(600.2, 610.0, 'n1'), _seg(610.0, 613.0, 'n2'),
           _seg(624.0, 630.5, 'n3'), _seg(630.5, 640.0, 'n4')]

    merged = merge_overlapping_segments(existing, new, CHUNK_START, OVERLAP)

    assert [s['text'] for s in merged] == ['e0', 'e1', 'e2', 'e3', 'n3', 'n4']
    assert _holes(merged) == []


def test_short_overlap_is_cut_between_segments():
    existing = [
        _seg(590.0, 600.0, 'a'),
        _seg(600.0, 602.5, 'b'),
        _seg(602.5, 604.9, 'c-trunc'),
    ]
    new = [
        _seg(600.1, 602.4, 'b'),
        _seg(602.6, 607.0, 'c'),
        _seg(607.0, 612.0, 'd'),
    ]

    merged = merge_overlapping_segments(existing, new, CHUNK_START, 5.0)

    assert [s['text'] for s in merged] == ['a', 'b', 'c', 'd']


def test_segments_are_kept_whole_with_their_words():
    def worded(start, end, text):
        seg = _seg(start, end, text)
        seg['words'] = [
            {'word': w, 'start': start + i, 'end': start + i + 0.8}
            for i, w in enumerate(text.split())
        ]
        return seg

    existing = [worded(605.0, 612.0, 'one two three'), worded(612.0, 629.9, 'four five six')]
    new = [worded(600.3, 612.0, 'two three'), worded(612.1, 620.0, 'four five six'),
           worded(620.0, 630.0, 'seven eight')]
    snapshot = [dict(s, words=[dict(w) for w in s['words']]) for s in existing + new]

    merged = merge_overlapping_segments(existing, new, CHUNK_START, OVERLAP)

    assert [s['text'] for s in merged] == ['one two three', 'four five six', 'seven eight']
    for seg in merged:
        assert seg in snapshot
    assert existing + new == snapshot


def test_cut_is_not_used_where_short_segments_cover_a_skipped_stretch():
    # Chunk 2's decoder skipped 615-621 s, which chunk 1 split into 1 s segments.
    # No single segment shows the hole; together they hold 6 s of speech.
    existing = ([_seg(600.0, 610.0, 'e0'), _seg(610.0, 615.0, 'e1')]
                + [_seg(615.0 + i, 616.0 + i, f'short{i}') for i in range(6)]
                + [_seg(621.0, 629.9, 'e2')])
    new = [_seg(600.2, 610.0, 'n1'), _seg(610.0, 615.0, 'n2'),
           _seg(621.0, 630.5, 'n3'), _seg(630.5, 640.0, 'n4')]

    merged = merge_overlapping_segments(existing, new, CHUNK_START, OVERLAP)

    assert [s['text'] for s in merged][:8] == ['e0', 'e1'] + [f'short{i}' for i in range(6)]
    assert _holes(merged) == []


def test_cut_is_not_used_where_the_new_chunk_stops_early():
    # Chunk 2 has nothing after 620 s; chunk 1 has speech up to 629.9 s.
    existing = [_seg(600.0, 610.0, 'e0'), _seg(610.0, 618.0, 'e1'),
                _seg(618.0, 624.0, 'e2'), _seg(624.0, 629.9, 'e3')]
    new = [_seg(600.2, 610.0, 'n1'), _seg(610.0, 618.0, 'n2'), _seg(618.0, 620.0, 'n3')]

    merged = merge_overlapping_segments(existing, new, CHUNK_START, OVERLAP)

    assert [s['text'] for s in merged] == ['e0', 'e1', 'e2', 'e3']


def test_new_boundary_up_to_half_a_second_early_is_the_same_boundary():
    existing = [_seg(590.0, 600.0, 'e0'), _seg(600.0, 612.0, 'e1'), _seg(612.0, 629.9, 'e2')]
    new = [_seg(600.2, 611.6, 'n1'), _seg(611.6, 640.0, 'n2')]

    merged = merge_overlapping_segments(existing, new, CHUNK_START, OVERLAP)

    assert [s['text'] for s in merged] == ['e0', 'e1', 'n2']


def test_new_boundary_more_than_half_a_second_early_is_not_a_cut():
    existing = [_seg(590.0, 600.0, 'e0'), _seg(600.0, 612.0, 'e1'), _seg(612.0, 629.9, 'e2')]
    new = [_seg(600.2, 611.3, 'n1'), _seg(611.3, 640.0, 'n2')]

    merged = merge_overlapping_segments(existing, new, CHUNK_START, OVERLAP)

    assert [s['text'] for s in merged] == ['e0', 'e1', 'e2', 'n2']


def _hole_seam(hole_end):
    # Both chunks share the boundaries at 612 s (nearer the middle) and 622 s;
    # chunk 2 has no segment from 616 s to hole_end, where chunk 1 has speech.
    existing = [_seg(590.0, 600.0, 'e0'), _seg(600.0, 612.0, 'e1'),
                _seg(612.0, 622.0, 'e2'), _seg(622.0, 629.9, 'e3')]
    new = [_seg(600.2, 612.0, 'n1'), _seg(612.0, 616.0, 'n2'),
           _seg(hole_end, 622.0, 'n3'), _seg(622.0, 640.0, 'n4')]
    return merge_overlapping_segments(existing, new, CHUNK_START, OVERLAP)


def test_hole_of_one_second_in_the_new_chunk_is_tolerated():
    assert [s['text'] for s in _hole_seam(617.0)] == ['e0', 'e1', 'n2', 'n3', 'n4']


def test_hole_longer_than_one_second_moves_the_cut():
    assert [s['text'] for s in _hole_seam(617.5)] == ['e0', 'e1', 'e2', 'n4']


def test_new_segment_dropped_by_the_cut_does_not_hide_a_hole():
    # Chunk 2 returns a 610-621 s segment with a 616-617 s one inside it. A cut
    # at 616 s drops the outer one, so 617-622 s would be in neither chunk; the
    # check must look only at the new segments the cut keeps.
    existing = [_seg(600.0, 610.0, 'e0'), _seg(610.0, 616.0, 'e1'),
                _seg(616.0, 622.0, 'e2'), _seg(622.0, 629.9, 'e3')]
    new = [_seg(600.2, 610.0, 'n1'), _seg(610.0, 621.0, 'n2'),
           _seg(616.0, 617.0, 'n3'), _seg(622.0, 640.0, 'n4')]

    merged = merge_overlapping_segments(existing, new, CHUNK_START, OVERLAP)

    assert [s['text'] for s in merged] == ['e0', 'n2', 'n3', 'n4']
