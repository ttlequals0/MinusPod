"""Word-gap snap: reviewer locks, the move cap and cuts facing each other."""
from tests.app_bootstrap import bootstrap

bootstrap('word_snap_safety_test_')

from ad_detector import silence_boundary_snap as snap
from main_app.pipeline import cuts

TUNABLES = {'noise_db': -50.0, 'min_duration_seconds': 0.3, 'max_distance_seconds': 2.0}


def _segments(*items):
    words = [{'word': w, 'start': s, 'end': e} for w, s, e in items]
    return [{'start': words[0]['start'], 'end': words[-1]['end'],
             'text': ' '.join(w['word'] for w in words), 'words': words}]


def _flat(pauses):
    def read(a, b):
        return [-60.0 if any(p <= a + i * 0.01 < q for p, q in pauses) else -30.0
                for i in range(round((b - a) / 0.01))]
    return read


def test_reviewer_locked_start_is_not_widened_or_relocked():
    words = _segments(('one.', 99.0, 99.4), ('two', 100.6, 101.2), ('three', 101.3, 101.8))
    ad = {'start': 100.9, 'end': 160.0, 'reviewer_locked_start': 100.9}
    snap.snap_ad_boundaries_to_silence(
        [ad], [], 2.0, 0.3, word_segments=words, energy_reader=_flat([(99.45, 100.55)]),
        neighbours=[], duration=4000.0)
    assert ad['start'] == 100.9 and ad['reviewer_locked_start'] == 100.9


def test_word_gap_fallback_respects_the_silence_snap_distance():
    words = _segments(('one.', 98.0, 99.4), ('two', 99.5, 100.5), ('three', 100.6, 101.0))
    ad = {'start': 100.0, 'end': 160.0}
    snap.snap_ad_boundaries_to_silence(
        [ad], [], 0.3, 0.3, word_segments=words, energy_reader=_flat([]),
        neighbours=[], duration=4000.0)
    assert ad['start'] == 100.0


def test_cuts_snapped_toward_each_other_keep_the_merge_gap(monkeypatch):
    segments = _segments(('alpha', 99.8, 100.4), ('beta', 101.8, 102.3), ('gamma', 102.4, 102.9))
    first, second = {'start': 50.0, 'end': 100.0}, {'start': 102.0, 'end': 160.0}
    out = cuts._snap_cut_edges_to_words(
        'slug', 'ep', [first, second], None, segments, None, 4000.0,
        silence_spans=[{'start': 100.9, 'end': 101.5, 'duration': 0.6}],
        silence_tunables=TUNABLES, precise_cut_edges=True)
    assert out[1]['start'] - out[0]['end'] >= 1.0


def test_settled_open_edge_marker_stays_at_the_accepted_cut(monkeypatch):
    monkeypatch.setattr(cuts.storage, 'save_combined_ads', lambda *a: None)
    segments = _segments(('one.', 98.0, 99.4), ('two', 99.5, 100.5), ('three', 100.6, 101.0))
    accepted = {'start': 40.0, 'end': 100.0}
    settled = {'start': 100.0, 'end': 160.0, 'detection_stage': 'text_pattern'}
    out = cuts._snap_cut_edges_to_words(
        'slug', 'ep', [accepted, settled], [accepted, settled], segments, None, 4000.0,
        silence_spans=[{'start': 99.45, 'end': 99.95, 'duration': 0.5}],
        silence_tunables=TUNABLES, precise_cut_edges=True)
    assert out[1]['start'] >= out[0]['end']
