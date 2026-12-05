"""Auto-split guard (issue #563) through the real /corrections endpoint: confirm and adjust without
pattern_id over three back-to-back reads give three patterns, split the way pipeline learning
splits them, the correction linked to the confirmed sponsor's piece (else the first)."""
import json
import os
import re
import tempfile
from unittest.mock import patch

import pytest

os.environ.setdefault('MINUSPOD_DATA_DIR', tempfile.mkdtemp(prefix='auto_split_test_'))
os.environ.setdefault('SECRET_KEY', 'test-secret')

from main_app import app

SLUG = 'auto-split-test'
EPISODE_ID = 'abc123def002'

THREE_SPONSOR_TEXT = (
    "This episode is brought to you by Acme. Acme provides the best "
    "widgets around, visit acme dot com for twenty percent off today. "
    "This episode is sponsored by Widgetco. Widgetco has amazing "
    "deals this week, check out widgetco dot com right now for savings. "
    "Thanks to Spanso for supporting the show, go check out spanso dot "
    "com slash podcast for a free trial of their new gadget service."
)

TRANSCRIPT = f"[00:00:00.000 --> 00:01:30.000] {THREE_SPONSOR_TEXT}"
# One whole whisper segment per sentence over the 90 s span.
_SENTENCES = re.split(r'(?<=[.!?]) ', THREE_SPONSOR_TEXT)
SEGMENTS = [{'start': i * 90.0 / len(_SENTENCES), 'end': (i + 1) * 90.0 / len(_SENTENCES), 'text': text}
            for i, text in enumerate(_SENTENCES)]


@pytest.fixture
def client():
    app.config['TESTING'] = True
    with app.test_client() as c:
        yield c


def _seed(temp_db):
    temp_db.create_podcast(SLUG, 'https://example.com/feed.xml', 'Auto Split Test')
    temp_db.upsert_episode(
        slug=SLUG, episode_id=EPISODE_ID,
        original_url='https://example.com/ep.mp3',
        title='Test Episode', original_duration=3600.0,
    )
    temp_db.save_episode_details(SLUG, EPISODE_ID, transcript_text=TRANSCRIPT)
    temp_db.save_original_segments(SLUG, EPISODE_ID, SEGMENTS)


def _patterns_for_episode(temp_db):
    conn = temp_db.get_connection()
    rows = conn.execute(
        "SELECT ap.id, ks.name as sponsor FROM ad_patterns ap "
        "LEFT JOIN known_sponsors ks ON ap.sponsor_id = ks.id "
        "WHERE ap.created_from_episode_id = ? ORDER BY ap.id",
        (EPISODE_ID,),
    ).fetchall()
    return {r['sponsor']: r['id'] for r in rows}


def _confirm(client, temp_db, sponsor):
    with patch('api.patterns.get_database', return_value=temp_db):
        resp = client.post(
            f'/api/v1/episodes/{SLUG}/{EPISODE_ID}/corrections',
            data=json.dumps({
                'type': 'confirm',
                'original_ad': {
                    'start': 0.0, 'end': 90.0, 'sponsor': sponsor,
                },
            }),
            content_type='application/json',
        )
    assert resp.status_code == 200, resp.data
    return resp.get_json()


def _correction_pattern_id(temp_db):
    return temp_db.get_connection().execute(
        "SELECT pattern_id FROM pattern_corrections WHERE episode_id = ?",
        (EPISODE_ID,),
    ).fetchone()['pattern_id']


def test_confirm_with_no_pattern_id_splits_into_three(client, temp_db):
    _seed(temp_db)
    body = _confirm(client, temp_db, 'Widgetco')

    by_sponsor = _patterns_for_episode(temp_db)
    assert list(by_sponsor) == ['Acme', 'Widgetco', 'Spanso']
    assert body['pattern_id'] == by_sponsor['Widgetco']
    assert _correction_pattern_id(temp_db) == by_sponsor['Widgetco']


def test_confirm_whose_sponsor_names_no_piece_links_the_first(client, temp_db):
    _seed(temp_db)
    body = _confirm(client, temp_db, 'Globex')

    by_sponsor = _patterns_for_episode(temp_db)
    assert list(by_sponsor) == ['Acme', 'Widgetco', 'Spanso']
    assert body['pattern_id'] == by_sponsor['Acme']
    assert _correction_pattern_id(temp_db) == by_sponsor['Acme']


def test_adjust_with_no_pattern_id_splits_into_three(client, temp_db):
    _seed(temp_db)
    with patch('api.patterns.get_database', return_value=temp_db):
        resp = client.post(
            f'/api/v1/episodes/{SLUG}/{EPISODE_ID}/corrections',
            data=json.dumps({
                'type': 'adjust',
                'original_ad': {'start': 0.0, 'end': 95.0, 'sponsor': 'Acme'},
                'adjusted_start': 0.0, 'adjusted_end': 90.0,
            }),
            content_type='application/json',
        )
    assert resp.status_code == 200, resp.data
    body = resp.get_json()

    by_sponsor = _patterns_for_episode(temp_db)
    assert list(by_sponsor) == ['Acme', 'Widgetco', 'Spanso']
    assert body['pattern_id'] == by_sponsor['Acme']


READS = (
    "This episode is brought to you by Acme. Acme provides the best "
    "widgets around, visit acme dot com for twenty percent off today.",
    "This episode is sponsored by Widgetco. Widgetco has amazing "
    "deals this week, check out widgetco dot com right now for savings.",
    "Thanks to Spanso for supporting the show, go check out spanso dot "
    "com slash podcast for a free trial of their new gadget service.",
)
assert ' '.join(READS) == THREE_SPONSOR_TEXT
# Three reads of similar length but very different timing.
TIMED_TRANSCRIPT = '\n'.join([
    f"[00:00:00.000 --> 00:00:10.000] {READS[0]}",
    f"[00:00:10.000 --> 00:01:10.000] {READS[1]}",
    f"[00:01:10.000 --> 00:01:30.000] {READS[2]}",
])


def _post(client, temp_db, body):
    with patch('api.patterns.get_database', return_value=temp_db):
        resp = client.post(f'/api/v1/episodes/{SLUG}/{EPISODE_ID}/corrections',
                           data=json.dumps(body), content_type='application/json')
    assert resp.status_code == 200, resp.data


def _durations(temp_db):
    """{sponsor: (avg_duration, duration_samples)} of the patterns this episode created."""
    rows = temp_db.get_connection().execute(
        "SELECT ks.name AS sponsor, ap.avg_duration, ap.duration_samples FROM ad_patterns ap "
        "LEFT JOIN known_sponsors ks ON ap.sponsor_id = ks.id "
        "WHERE ap.created_from_episode_id = ?", (EPISODE_ID,)).fetchall()
    return {r['sponsor']: (r['avg_duration'], r['duration_samples']) for r in rows}


MEASURED = {'Acme': (10.0, 1), 'Widgetco': (60.0, 1), 'Spanso': (20.0, 1)}


def test_create_pieces_store_their_measured_spans(client, temp_db):
    _seed(temp_db)
    temp_db.save_episode_details(SLUG, EPISODE_ID, transcript_text=TIMED_TRANSCRIPT)
    _post(client, temp_db, {'type': 'create', 'start': 0.0, 'end': 90.0, 'sponsor': 'Acme',
                            'text_template': THREE_SPONSOR_TEXT})
    assert _durations(temp_db) == MEASURED


def test_an_unfound_piece_shares_only_what_the_measured_pieces_leave(client, temp_db):
    """The middle read is typed with a word the transcript does not hold, so only it falls back
    to a share, of the 10 s the two measured reads leave, and the pieces add up to the span."""
    _seed(temp_db)
    temp_db.save_episode_details(SLUG, EPISODE_ID, transcript_text='\n'.join([
        f"[00:00:00.000 --> 00:00:10.000] {READS[0]}",
        f"[00:00:10.000 --> 00:00:20.000] {READS[1]}",
        f"[00:00:20.000 --> 00:01:30.000] {READS[2]}",
    ]))
    typed = THREE_SPONSOR_TEXT.replace('amazing', 'great')
    _post(client, temp_db, {'type': 'create', 'start': 0.0, 'end': 90.0, 'sponsor': 'Acme',
                            'text_template': typed})
    assert _durations(temp_db) == {'Acme': (10.0, 1), 'Widgetco': (10.0, 1), 'Spanso': (70.0, 1)}


def test_an_unfound_piece_with_nothing_left_stores_no_length(client, temp_db):
    """The measured reads fill the span, so the unfound one gets no length (and learns one
    from the model) rather than 0 s."""
    _seed(temp_db)
    temp_db.save_episode_details(SLUG, EPISODE_ID, transcript_text='\n'.join([
        f"[00:00:00.000 --> 00:00:45.000] {READS[0]}",
        f"[00:00:45.000 --> 00:01:30.000] {READS[2]}",
    ]))
    _post(client, temp_db, {'type': 'create', 'start': 0.0, 'end': 90.0, 'sponsor': 'Acme',
                            'text_template': THREE_SPONSOR_TEXT})
    assert _durations(temp_db) == {'Acme': (45.0, 1), 'Widgetco': (None, 0), 'Spanso': (45.0, 1)}


def test_create_reads_the_transcript_once(client, temp_db):
    _seed(temp_db)
    temp_db.save_episode_details(SLUG, EPISODE_ID, transcript_text=TIMED_TRANSCRIPT)
    reads = []
    original = temp_db.get_transcript_for_timestamps
    with patch.object(temp_db, 'get_transcript_for_timestamps',
                      side_effect=lambda *a, **k: reads.append(a) or original(*a, **k)):
        _post(client, temp_db, {'type': 'create', 'start': 0.0, 'end': 90.0, 'sponsor': 'Acme',
                                'text_template': THREE_SPONSOR_TEXT})
    assert len(reads) == 1
    assert _durations(temp_db) == MEASURED


def test_create_pieces_absent_from_the_transcript_store_a_text_share(client, temp_db):
    """Typed text the transcript does not hold has no measured span, so each piece gets its
    text-length share of the marked span; the shares never add up to more than the span."""
    _seed(temp_db)
    temp_db.save_episode_details(
        SLUG, EPISODE_ID, transcript_text="[00:00:00.000 --> 00:01:30.000] unrelated show talk")
    _post(client, temp_db, {'type': 'create', 'start': 0.0, 'end': 60.0, 'sponsor': 'Acme',
                            'text_template': THREE_SPONSOR_TEXT})
    assert _durations(temp_db) == {
        sponsor: (pytest.approx(60.0 * len(read) / len(THREE_SPONSOR_TEXT)), 1)
        for sponsor, read in zip(('Acme', 'Widgetco', 'Spanso'), READS, strict=True)}
