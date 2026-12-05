"""A reviewer naming a sponsor in a correction makes a sync-created row local; an upload or no name does not."""
import pytest

from api.patterns import _create_patterns_from_segments
from sponsor_normalize import get_or_create_known_sponsor
from tests.integration.fingerprint_helpers import (
    EPISODE, FIRST_READ, SECOND_TEMPLATE, SLUG, post_correction, seed_timed_transcript,
    seed_two_sponsor_transcript,
)
from tests.segment_helpers import timed_segment

SYNCED = 'Syncedco'
SYNCED_TEXT = 'Visit syncedco dot com today for a free trial, the easiest way to file your taxes online.'
SYNCED_READ = 'Syncedco keeps every receipt you have in one tidy place all year. ' + SYNCED_TEXT


@pytest.fixture
def synced(fp_feed):
    sid = fp_feed.create_known_sponsor(name=SYNCED, origin='sync')
    yield fp_feed
    conn = fp_feed.get_connection()
    for table in ('pattern_corrections', 'ad_patterns'):
        conn.execute(f'DELETE FROM {table} WHERE sponsor_id = ?', (sid,))  # noqa: S608
    conn.execute('DELETE FROM known_sponsors WHERE id = ?', (sid,))
    conn.commit()


def _seed_synced_read(db):
    """A Syncedco read at 10-40 s as transcript text and a word-timed whisper segment."""
    seed_timed_transcript(db, [(10.0, 40.0, SYNCED_READ)])
    db.save_original_segments(SLUG, EPISODE, [timed_segment((SYNCED_READ, 10.0, 40.0))])


def _learned_synced_patterns(db):
    sid = db.get_known_sponsor_by_name(SYNCED)['id']
    return db.get_connection().execute(
        'SELECT id FROM ad_patterns WHERE sponsor_id = ? AND created_from_episode_id = ?',
        (sid, EPISODE)).fetchall()


def _origin(db, name=SYNCED):
    return db.get_known_sponsor_by_name(name)['origin']


def _body(kind, pid, **extra):
    body = {'type': kind, 'original_ad': {'start': 10.0, 'end': 40.0, 'pattern_id': pid}, **extra}
    if kind == 'adjust':
        body.update(adjusted_start=20.0, adjusted_end=60.0)
    return body


@pytest.mark.parametrize('kind', ['confirm', 'adjust'])
def test_named_sponsor_on_an_existing_pattern_makes_it_local(app_client, synced, fp_pattern, kind):
    assert post_correction(app_client, _body(kind, fp_pattern, sponsor=SYNCED)).status_code == 200
    assert _origin(synced) is None


@pytest.mark.parametrize('kind', ['confirm', 'adjust'])
def test_an_unknown_sponsor_name_on_an_existing_pattern_creates_no_row(app_client, synced, fp_pattern, kind):
    assert post_correction(app_client, _body(kind, fp_pattern, sponsor='Zorblexx')).status_code == 200
    assert synced.get_known_sponsor_by_name('Zorblexx') is None


@pytest.mark.parametrize('kind', ['confirm', 'adjust'])
def test_no_named_sponsor_on_an_existing_pattern_stays_synced(app_client, synced, fp_pattern, kind):
    assert post_correction(app_client, _body(kind, fp_pattern)).status_code == 200
    assert _origin(synced) == 'sync'


@pytest.mark.parametrize('kind', ['confirm', 'adjust'])
def test_named_sponsor_on_text_makes_it_local(app_client, synced, kind):
    _seed_synced_read(synced)
    body = {'type': kind, 'original_ad': {'start': 10.0, 'end': 40.0}, 'sponsor': SYNCED}
    if kind == 'adjust':
        body.update(adjusted_start=10.0, adjusted_end=40.0)
    assert post_correction(app_client, body).status_code == 200
    assert _origin(synced) is None


@pytest.mark.parametrize('kind', ['confirm', 'adjust'])
def test_text_correction_without_a_name_keeps_a_synced_sponsor(app_client, synced, kind):
    _seed_synced_read(synced)
    # The detector's sponsor on the marker, not one the reviewer typed.
    body = {'type': kind, 'original_ad': {'start': 10.0, 'end': 40.0, 'sponsor': SYNCED}}
    if kind == 'adjust':
        body.update(adjusted_start=10.0, adjusted_end=40.0)
    assert post_correction(app_client, body).status_code == 200
    # Learning ran (a Syncedco pattern exists) and still left the row synced.
    assert _learned_synced_patterns(synced)
    assert _origin(synced) == 'sync'


def _segments_call(db, created_by='user', **kwargs):
    return _create_patterns_from_segments(
        db, [{'text': SYNCED_TEXT, 'sponsor': SYNCED}], scope='podcast', podcast_id_str=None,
        network_id=None, episode_id='a1b2c3d4e5f6', primary_sponsor=SYNCED, created_by=created_by,
        log_context='test', **kwargs)


def test_existing_segment_pattern_flips_a_reviewer_named_sponsor(synced):
    synced.create_ad_pattern(scope='podcast', text_template=SYNCED_TEXT)
    primary, ids = _segments_call(synced, sponsor_from_reviewer=True)
    assert ids == [primary] and _origin(synced) is None


def test_existing_segment_pattern_flips_a_vouched_primary_sponsor(synced):
    synced.create_ad_pattern(scope='podcast', text_template=SYNCED_TEXT)
    sid = synced.get_known_sponsor_by_name(SYNCED)['id']
    _segments_call(synced, primary_sponsor_id=sid)
    assert _origin(synced) is None


def test_existing_segment_pattern_keeps_an_unvouched_sponsor_synced(synced):
    synced.create_ad_pattern(scope='podcast', text_template=SYNCED_TEXT)
    _segments_call(synced)
    assert _origin(synced) == 'sync'


def test_existing_segment_pattern_keeps_the_sponsor_synced_for_a_non_user_caller(synced):
    synced.create_ad_pattern(scope='podcast', text_template=SYNCED_TEXT)
    _segments_call(synced, created_by=None, sponsor_from_reviewer=True)
    assert _origin(synced) == 'sync'


def test_add_ad_with_a_named_sponsor_makes_it_local(app_client, synced):
    body = {'type': 'create', 'start': 10.0, 'end': 40.0, 'sponsor': SYNCED, 'text_template': SYNCED_TEXT}
    assert post_correction(app_client, body).status_code == 200
    assert _origin(synced) is None


def test_add_ad_over_two_sponsors_flips_only_the_named_one(app_client, synced):
    seed_two_sponsor_transcript(synced)
    conn = synced.get_connection()
    other = get_or_create_known_sponsor(synced, 'Beta Corp')
    conn.execute("UPDATE known_sponsors SET origin = 'sync' WHERE id = ?", (other,))
    conn.commit()
    body = {'type': 'create', 'start': 10.0, 'end': 70.0, 'sponsor': SYNCED,
            'text_template': FIRST_READ.replace('Acme', SYNCED) + ' ' + SECOND_TEMPLATE}
    assert post_correction(app_client, body).status_code == 200
    assert _origin(synced) is None
    assert _origin(synced, 'Beta Corp') == 'sync'
    conn.execute('UPDATE known_sponsors SET origin = NULL WHERE id = ?', (other,))
    conn.commit()
