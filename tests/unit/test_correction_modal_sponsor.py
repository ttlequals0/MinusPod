"""The review modal's sponsor reaches pattern learning on confirm and adjust (#804)."""
import json
from unittest.mock import MagicMock, patch

import pytest

from tests.app_bootstrap import bootstrap

_test_data_dir = bootstrap('modal_sponsor_test_')
from main_app import app
from pattern_service import PatternService

SLUG = 'modal-sponsor-podcast'
EPISODE_ID = 'abc123def804'

# Ad text whose sponsor is mentioned twice so it passes the brand-placement gate.
CLEAN_AD_MODAL_SPONSOR = (
    "[00:00:00.000 --> 00:00:30.000] Designer Shoe Warehouse has the best "
    "selection of shoes available online. Head to dsw dot com slash podcast "
    "for twenty percent off your first order from Designer Shoe Warehouse today."
)

# Ad text with no recognisable sponsor and no actionable domain.
AD_TEXT_NO_SPONSOR = (
    "[00:00:00.000 --> 00:00:30.000] Head to our sponsor website and use "
    "the code podcast at checkout for twenty percent off your entire order "
    "of shoes and accessories available now at that link in the show notes today."
)


@pytest.fixture
def client():
    app.config['TESTING'] = True
    with app.test_client() as c:
        yield c


def _segments(text, start=0.0, end=30.0):
    """One whole whisper segment over the span (a segment inside the span needs no word times)."""
    return [{'start': start, 'end': end, 'text': text}]


def _mock_db(transcript):
    db = MagicMock()
    db.get_transcript_for_timestamps.return_value = transcript
    db.get_original_segments.return_value = _segments(transcript.split('] ', 1)[1])
    db.get_podcast_by_slug.return_value = {'id': 99, 'slug': SLUG}
    db.get_podcast_row.return_value = {'id': 99, 'slug': SLUG}
    db.get_known_sponsor_by_name.return_value = None
    db.get_ad_patterns.return_value = []
    db.get_setting_float.side_effect = lambda key, default=None: default
    db.get_setting_bool.side_effect = lambda key, default=None: default
    db.create_ad_pattern.return_value = 5678
    return db


def _vouched(learn):
    """Whether learning ran with the sponsor vouched for by the reviewer."""
    return learn.called and learn.call_args.kwargs['sponsor_from_reviewer']


def _confirm_with_modal_sponsor(client, db, start, end, modal_sponsor):
    """Simulate the reviewer typing a sponsor in the modal and confirming."""
    payload = {
        'type': 'confirm',
        'original_ad': {'start': start, 'end': end},
        'sponsor': modal_sponsor,
    }
    with patch('api.patterns.get_database', return_value=db):
        return client.post(
            f'/api/v1/episodes/{SLUG}/{EPISODE_ID}/corrections',
            data=json.dumps(payload), content_type='application/json',
        )


def _adjust_with_modal_sponsor(client, db, orig_start, orig_end,
                               adj_start, adj_end, modal_sponsor):
    """Simulate the reviewer adjusting bounds and typing a sponsor."""
    payload = {
        'type': 'adjust',
        'original_ad': {'start': orig_start, 'end': orig_end},
        'adjusted_start': adj_start,
        'adjusted_end': adj_end,
        'sponsor': modal_sponsor,
    }
    with patch('api.patterns.get_database', return_value=db):
        return client.post(
            f'/api/v1/episodes/{SLUG}/{EPISODE_ID}/corrections',
            data=json.dumps(payload), content_type='application/json',
        )


def test_confirm_with_modal_sponsor_reaches_learning(client):
    """Modal sponsor is forwarded to pattern learning on confirm."""
    db = _mock_db(CLEAN_AD_MODAL_SPONSOR)
    with patch('pattern_service.TextPatternMatcher') as matcher:
        learn = matcher.return_value.create_patterns_from_ad
        learn.return_value = [{'id': 5678, 'start': 0.0, 'end': 30.0}]
        resp = _confirm_with_modal_sponsor(
            client, db, 0.0, 30.0, 'Designer Shoe Warehouse')
    assert resp.status_code == 200
    learn.assert_called_once()
    _, kwargs = learn.call_args
    assert kwargs['sponsor'] == 'Designer Shoe Warehouse'
    assert kwargs['sponsor_from_reviewer'] is True


def test_confirm_without_modal_sponsor_passes_none_override(client):
    """When no modal sponsor is given, sponsor_override is None (fallback runs)."""
    db = _mock_db(CLEAN_AD_MODAL_SPONSOR)
    with patch('pattern_service.TextPatternMatcher') as matcher:
        learn = matcher.return_value.create_patterns_from_ad
        learn.return_value = []
        payload = {
            'type': 'confirm',
            'original_ad': {'start': 0.0, 'end': 30.0},
        }
        with patch('api.patterns.get_database', return_value=db):
            resp = client.post(
                f'/api/v1/episodes/{SLUG}/{EPISODE_ID}/corrections',
                data=json.dumps(payload), content_type='application/json',
            )
    assert resp.status_code == 200
    assert not _vouched(learn)


def test_adjust_with_modal_sponsor_reaches_learning(client):
    """Modal sponsor is forwarded to pattern learning on adjust."""
    db = _mock_db(CLEAN_AD_MODAL_SPONSOR)
    with patch('pattern_service.TextPatternMatcher') as matcher:
        learn = matcher.return_value.create_patterns_from_ad
        learn.return_value = [{'id': 5678, 'start': 0.0, 'end': 30.0}]
        resp = _adjust_with_modal_sponsor(
            client, db, 0.0, 35.0, 0.0, 30.0, 'Designer Shoe Warehouse')
    assert resp.status_code == 200
    learn.assert_called_once()
    _, kwargs = learn.call_args
    assert kwargs['sponsor'] == 'Designer Shoe Warehouse'
    assert kwargs['sponsor_from_reviewer'] is True


def test_adjust_empty_modal_sponsor_passes_none_override(client):
    """An empty sponsor string from the modal is normalised to None."""
    db = _mock_db(AD_TEXT_NO_SPONSOR)
    with patch('pattern_service.TextPatternMatcher') as matcher:
        learn = matcher.return_value.create_patterns_from_ad
        learn.return_value = []
        resp = _adjust_with_modal_sponsor(
            client, db, 0.0, 35.0, 0.0, 30.0, '')
    assert resp.status_code == 200
    assert not _vouched(learn)


def test_confirm_modal_sponsor_used_as_override_in_learning(temp_db):
    """sponsor_override wins over the reason and text extraction."""
    from api.patterns import _learn_new_patterns

    slug = 'modal-resolve-test'
    episode_id = 'deadbeef0001'
    temp_db.create_podcast(slug, 'https://example.com/feed.xml', 'Modal Resolve Test')
    temp_db.upsert_episode(
        slug=slug, episode_id=episode_id,
        original_url='https://example.com/ep.mp3',
        title='Test Episode', original_duration=3600.0,
    )
    # Ad text mentions the brand twice so it passes the brand-placement gate.
    ad_text = (
        "Designer Shoe Warehouse has the best selection of shoes available "
        "online. Head to dsw dot com slash podcast for twenty percent off your "
        "first order from Designer Shoe Warehouse today and every day this week."
    )

    temp_db.save_original_segments(slug, episode_id, _segments(ad_text))

    # Extraction from the reason alone would name a different sponsor.
    piece, = _learn_new_patterns(
        temp_db, PatternService(temp_db), slug, episode_id, 0.0, 30.0,
        {'start': 0.0, 'end': 30.0, 'reason': 'Sponsored by Globex.'},
        label='confirmed',
        sponsor_override='Designer Shoe Warehouse',
    )

    pattern = temp_db.get_ad_pattern_by_id(piece['id'])
    assert pattern['sponsor'] == 'Designer Shoe Warehouse'


def test_sponsor_override_beats_original_ad_sponsor(temp_db):
    """sponsor_override wins over the stale sponsor name on the original_ad row."""
    from api.patterns import _learn_new_patterns

    slug = 'modal-override-test'
    episode_id = 'deadbeef0002'
    temp_db.create_podcast(slug, 'https://example.com/feed.xml', 'Modal Override Test')
    temp_db.upsert_episode(
        slug=slug, episode_id=episode_id,
        original_url='https://example.com/ep.mp3',
        title='Test Episode', original_duration=3600.0,
    )
    ad_text = (
        "Designer Shoe Warehouse has the best shoes you can find online. "
        "Head to dsw dot com slash podcast for twenty percent off your "
        "first order from Designer Shoe Warehouse today and every single day."
    )

    temp_db.save_original_segments(slug, episode_id, _segments(ad_text))

    piece, = _learn_new_patterns(
        temp_db, PatternService(temp_db), slug, episode_id, 0.0, 30.0,
        # original_ad has a wrong/stale sponsor: the override must win.
        {'start': 0.0, 'end': 30.0, 'sponsor': 'OldSponsorName'},
        label='confirmed',
        sponsor_override='Designer Shoe Warehouse',
    )

    pattern = temp_db.get_ad_pattern_by_id(piece['id'])
    assert pattern['sponsor'] == 'Designer Shoe Warehouse'


def test_without_the_override_no_pattern_is_created(temp_db):
    """Text extraction finds no sponsor here, so only the modal sponsor creates a pattern."""
    from api.patterns import _learn_new_patterns

    slug = 'modal-regression-test'
    temp_db.create_podcast(slug, 'https://example.com/feed.xml', 'Modal Regression Test')
    ad_text = (
        "Designer Shoe Warehouse has the best selection of shoes available online. "
        "Stop by any store for twenty percent off your first order from Designer "
        "Shoe Warehouse today and every day this week."
    )
    for i, (override, created) in enumerate([(None, False), ('Designer Shoe Warehouse', True)]):
        episode_id = f'deadbeef00{i + 3}'
        temp_db.upsert_episode(
            slug=slug, episode_id=episode_id, original_url='https://example.com/ep.mp3',
            title='Test Episode', original_duration=3600.0)
        temp_db.save_original_segments(slug, episode_id, _segments(ad_text))
        pieces = _learn_new_patterns(
            temp_db, PatternService(temp_db), slug, episode_id, 0.0, 30.0,
            {'start': 0.0, 'end': 30.0}, label='confirmed', sponsor_override=override)
        assert bool(pieces) is created


_NON_STRING_PAYLOADS = {
    'confirm': {'type': 'confirm', 'original_ad': {'start': 0.0, 'end': 30.0}},
    'adjust': {'type': 'adjust', 'original_ad': {'start': 0.0, 'end': 35.0},
               'adjusted_start': 0.0, 'adjusted_end': 30.0},
    'create': {'type': 'create', 'start': 0.0, 'end': 30.0, 'text_template': 'x' * 60},
}


@pytest.mark.parametrize('kind', sorted(_NON_STRING_PAYLOADS))
@pytest.mark.parametrize('sponsor', [42, ['Acme'], {'name': 'Acme'}])
def test_non_string_sponsor_is_rejected_on_every_path(client, kind, sponsor):
    db = _mock_db(CLEAN_AD_MODAL_SPONSOR)
    payload = dict(_NON_STRING_PAYLOADS[kind], sponsor=sponsor)
    with patch('api.patterns.get_database', return_value=db), \
         patch('pattern_service.TextPatternMatcher') as matcher:
        resp = client.post(
            f'/api/v1/episodes/{SLUG}/{EPISODE_ID}/corrections',
            data=json.dumps(payload), content_type='application/json')
    assert resp.status_code == 400
    matcher.return_value.create_patterns_from_ad.assert_not_called()
    db.create_ad_pattern.assert_not_called()


def test_whitespace_only_modal_sponsor_is_none(client):
    db = _mock_db(CLEAN_AD_MODAL_SPONSOR)
    with patch('pattern_service.TextPatternMatcher') as matcher:
        learn = matcher.return_value.create_patterns_from_ad
        learn.return_value = []
        resp = _confirm_with_modal_sponsor(client, db, 0.0, 30.0, '   ')
    assert resp.status_code == 200
    assert not _vouched(learn)
