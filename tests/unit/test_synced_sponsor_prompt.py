"""Sponsors created only by a community sync stay out of the LLM prompts until the operator acts on them."""
import os
import sys
from unittest.mock import MagicMock

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..', 'src'))

from ad_detector import AdDetector  # noqa: E402
from ad_reviewer import AdReviewer  # noqa: E402
from database import Database  # noqa: E402
from pattern_cleanup import _user_prompt  # noqa: E402
from pattern_service import PatternService  # noqa: E402
from sponsor_service import SponsorService  # noqa: E402
from text_pattern_matcher import TextPatternMatcher  # noqa: E402
from tests.unit.db_test_utils import assert_column_migrated  # noqa: E402

TEXT = 'Go to Acme dot com slash show for ten percent off your first order today.'
LEARN_TEXT = ('Acme makes sleep simple. Try Acme tonight at acme dot com slash show and get '
              'twenty percent off your first order, only from Acme.')
TWO_SPONSOR_TEXT = (
    "This episode is brought to you by Acme. Acme provides the best "
    "widgets around, visit acme dot com for twenty percent off today. "
    "This episode is sponsored by Widgetco. Widgetco has amazing "
    "deals this week, check out widgetco dot com right now for savings."
)
CID = '11111111-1111-1111-1111-111111111111'


@pytest.fixture
def db(tmp_path):
    Database._instance = None  # type: ignore[attr-defined]
    instance = Database(data_dir=str(tmp_path))
    yield instance
    Database._instance = None  # type: ignore[attr-defined]


def _import(db, sponsor='Acme', cid=CID, version=1, text=TEXT):
    PatternService(db).import_community_pattern({
        'community_id': cid, 'version': version, 'scope': 'global', 'sponsor': sponsor,
        'text_template': text, 'intro_variants': [], 'outro_variants': [],
    })


def _prompt_names(db):
    return {n.strip() for n in SponsorService(db).get_claude_sponsor_list().split(',')}


def _origin(db, name):
    return db.get_known_sponsor_by_name(name)['origin']


def _sid(db, name):
    return db.get_known_sponsor_by_name(name)['id']


def _synced_sponsor(db, name='Acme'):
    return db.create_known_sponsor(name=name, origin='sync')


def test_synced_unknown_sponsor_is_left_out_of_prompt(db):
    _import(db)
    assert _origin(db, 'Acme') == 'sync'
    names = _prompt_names(db)
    assert 'Acme' not in names
    assert 'Squarespace' in names


def test_synced_seed_sponsor_stays_in_prompt(db):
    sid = _sid(db, 'Squarespace')
    db.get_connection().execute("UPDATE known_sponsors SET origin = 'sync' WHERE id = ?", (sid,))
    db.get_connection().commit()
    assert 'Squarespace' in _prompt_names(db)


def test_importing_an_existing_local_sponsor_keeps_it_local(db):
    _import(db, sponsor='Squarespace')
    assert _origin(db, 'Squarespace') is None
    assert 'Squarespace' in _prompt_names(db)


def test_kelvin_sign_and_case_variants_of_a_seed_name_do_not_reach_the_prompt(db):
    for name in ('Kayak', 'KAYAK', 'kayak'):
        db.create_known_sponsor(name=name, origin='sync')
    rendered = SponsorService(db).get_claude_sponsor_list()
    assert 'K' not in rendered
    assert 'KAYAK' not in rendered
    assert 'kayak' not in rendered
    assert 'Kayak' in _prompt_names(db)


def test_operator_sponsor_edit_makes_it_local_and_refreshes_the_cached_list(db):
    _import(db)
    service = SponsorService(db)
    assert 'Acme' not in service.get_claude_sponsor_list()
    db.update_known_sponsor(_sid(db, 'Acme'), category='retail')
    assert _origin(db, 'Acme') is None
    assert 'Acme' in service.get_claude_sponsor_list()


def test_operator_created_pattern_makes_synced_sponsor_local(db):
    _import(db)
    db.create_ad_pattern(scope='global', text_template=TEXT, sponsor_id=_sid(db, 'Acme'),
                         created_by='user', operator=True)
    assert _origin(db, 'Acme') is None
    assert 'Acme' in _prompt_names(db)


def test_automatic_pattern_creation_keeps_synced_sponsor_synced(db):
    _import(db)
    db.create_ad_pattern(scope='podcast', text_template=TEXT, sponsor_id=_sid(db, 'Acme'))
    assert _origin(db, 'Acme') == 'sync'
    assert 'Acme' not in _prompt_names(db)


def test_operator_pattern_edit_makes_synced_sponsor_local(db):
    _import(db)
    pid = db.create_ad_pattern(scope='global', text_template=TEXT, sponsor_id=None)
    db.update_ad_pattern(pid, sponsor_id=_sid(db, 'Acme'), operator=True)
    assert _origin(db, 'Acme') is None


def test_automatic_pattern_update_keeps_synced_sponsor_synced(db):
    _import(db)
    pid = db.create_ad_pattern(scope='global', text_template=TEXT, sponsor_id=None)
    db.update_ad_pattern(pid, sponsor_id=_sid(db, 'Acme'))
    assert _origin(db, 'Acme') == 'sync'


def test_sync_update_of_community_pattern_keeps_sponsor_synced(db):
    _import(db)
    _import(db, version=2, text=TEXT + ' Thanks.')
    assert _origin(db, 'Acme') == 'sync'


def test_operator_correction_makes_synced_sponsor_local(db):
    _import(db)
    db.create_pattern_correction('create', sponsor_id=_sid(db, 'Acme'), operator=True)
    assert _origin(db, 'Acme') is None


def test_automatic_correction_keeps_synced_sponsor_synced(db):
    _import(db)
    db.create_pattern_correction('create', sponsor_id=_sid(db, 'Acme'))
    assert _origin(db, 'Acme') == 'sync'


def test_learning_from_a_detected_ad_keeps_synced_sponsor_synced(db):
    _import(db)
    segments = [{'start': 100.0, 'end': 130.0, 'text': LEARN_TEXT}]
    pid = TextPatternMatcher(db=db).create_pattern_from_ad(
        segments, 100.0, 130.0, sponsor='Acme', podcast_id='example-podcast')
    assert pid is not None
    assert db.get_ad_pattern_by_id(pid)['sponsor'] == 'Acme'
    assert _origin(db, 'Acme') == 'sync'
    assert 'Acme' not in _prompt_names(db)


def test_automatic_split_keeps_synced_sponsors_synced(db):
    _synced_sponsor(db, 'Acme')
    _synced_sponsor(db, 'Widgetco')
    pid = db.create_ad_pattern(scope='podcast', text_template=TWO_SPONSOR_TEXT,
                               podcast_id='show-a', created_from_episode_id='abc123',
                               source_language='en')
    new_ids = TextPatternMatcher(db=db).split_pattern(pid)
    assert new_ids
    assert {db.get_ad_pattern_by_id(i)['sponsor'] for i in new_ids} == {'Acme', 'Widgetco'}
    assert _origin(db, 'Acme') == 'sync'
    assert _origin(db, 'Widgetco') == 'sync'


def test_automatic_promotion_keeps_synced_sponsor_synced(db):
    sid = _synced_sponsor(db, 'Before')
    read = ("Before you go, Before makes sleep simple. Try Before tonight with the "
            "promo code SHOW and get twenty percent off your first order.")
    for i in range(3):
        db.create_podcast(f'show-{i}', f'https://example.com/{i}.xml', f'show-{i}')
        db.create_ad_pattern(scope='podcast', text_template=read + f' Take {i}.', sponsor_id=sid,
                             podcast_id=f'show-{i}', created_from_episode_id='a1b2c3d4e5f6')
    assert PatternService(db).auto_promote_sponsor_patterns('Before') == 1
    assert db.get_ad_patterns(scope='global')
    assert _origin(db, 'Before') == 'sync'
    assert 'Before' not in _prompt_names(db)


def test_automatic_merge_keeps_synced_sponsor_synced(db):
    sid = _synced_sponsor(db, 'Acme')
    ids = [db.create_ad_pattern(scope='podcast', text_template=TEXT + f' Take {i}.',
                                sponsor_id=sid) for i in range(2)]
    merged = PatternService(db).merge_similar_patterns(ids)
    assert merged
    assert _origin(db, 'Acme') == 'sync'


def test_pattern_hint_leaves_out_a_synced_sponsor():
    d = AdDetector.__new__(AdDetector)
    d.db = MagicMock()
    d.db.get_sponsor_segment_categories.return_value = {'acme': 'sponsor'}
    d.db.get_ad_patterns.return_value = [
        {'id': 1, 'created_by': 'auto', 'source': 'local', 'sponsor': 'Acme',
         'sponsor_origin': 'sync', 'category': 'sponsor', 'intro_text': 'buy acme now please'},
        {'id': 2, 'created_by': 'auto', 'source': 'local', 'sponsor': 'Squarespace',
         'sponsor_origin': 'sync', 'category': 'sponsor', 'intro_text': 'x'},
        {'id': 3, 'created_by': 'auto', 'source': 'local', 'sponsor': 'Globex',
         'sponsor_origin': None, 'category': 'sponsor', 'intro_text': 'x'},
    ]
    hint = d._build_known_pattern_hint('example-podcast')
    assert 'Acme' not in hint
    assert 'buy acme' not in hint
    assert 'Squarespace' in hint
    assert 'Globex' in hint


def test_cleanup_prompt_leaves_out_a_synced_sponsor():
    pattern = {'sponsor': 'Acme', 'sponsor_origin': 'sync', 'category': 'sponsor',
               'text_template': 'Try the thing.'}
    prompt = _user_prompt(pattern, None)
    assert 'Acme' not in prompt
    assert 'Sponsor on record: unknown' in prompt
    assert 'Sponsor on record: Acme' in _user_prompt(dict(pattern, sponsor_origin=None), None)
    assert 'Sponsor on record: Squarespace' in _user_prompt(
        dict(pattern, sponsor='Squarespace'), None)


def test_rendered_detection_and_reviewer_prompts_leave_out_a_synced_sponsor(db):
    _import(db)
    service = SponsorService(db)
    settings = {'seed_sponsors_detection': 'true', 'seed_sponsors_reviewer': 'true',
                'seed_sponsors_resurrect': 'true'}
    detector = AdDetector.__new__(AdDetector)
    detector.db = MagicMock()
    detector.db.get_setting.side_effect = lambda key: settings.get(key)
    detector.sponsor_service = service
    rendered = detector._render_with_sponsors('{sponsor_database}', 'seed_sponsors_detection')
    assert 'Squarespace' in rendered
    assert 'Acme' not in rendered
    reviewer = AdReviewer.__new__(AdReviewer)
    reviewer.db = detector.db
    reviewer.sponsor_service = service
    blocks = reviewer._sponsor_blocks()
    assert all('Squarespace' in b and 'Acme' not in b for b in blocks)


def test_origin_column_upgrades_and_existing_sponsors_stay_in_prompt(db):
    before = _prompt_names(db)
    assert before
    assert_column_migrated(db, 'known_sponsors', 'origin')
    assert _prompt_names(db) == before
    assert all(s['origin'] is None for s in db.get_known_sponsors(active_only=False))


def _resolve(db, text, sponsor_override=None, label='confirmed'):
    from api.patterns import _resolve_or_create_pattern_from_text
    db.create_podcast('show-a', 'https://example.com/a.xml', 'show-a')
    return _resolve_or_create_pattern_from_text(
        db, MagicMock(), 'show-a', 'a1b2c3d4e5f6', text, {'start': 0, 'end': 30, 'sponsor': 'Acme'},
        label=label, sponsor_override=sponsor_override)


@pytest.mark.parametrize('text', [LEARN_TEXT, TWO_SPONSOR_TEXT])
@pytest.mark.parametrize('label', ['confirmed', 'adjusted'])
def test_operator_named_sponsor_on_confirm_or_adjust_makes_it_local(db, text, label):
    _synced_sponsor(db, 'Acme')
    pid, _ = _resolve(db, text, sponsor_override='Acme', label=label)
    assert pid is not None
    assert _origin(db, 'Acme') is None
    assert 'Acme' in _prompt_names(db)


@pytest.mark.parametrize('text', [LEARN_TEXT, TWO_SPONSOR_TEXT])
def test_confirm_or_adjust_without_a_named_sponsor_keeps_it_synced(db, text):
    _synced_sponsor(db, 'Acme')
    _synced_sponsor(db, 'Widgetco')
    _resolve(db, text)
    assert _origin(db, 'Acme') == 'sync'
    assert _origin(db, 'Widgetco') == 'sync'


def test_operator_segments_flip_only_the_sponsor_the_operator_named(db):
    from api.patterns import _create_patterns_from_segments
    from text_pattern_matcher import split_template_text
    _synced_sponsor(db, 'Acme')
    _synced_sponsor(db, 'Widgetco')
    _create_patterns_from_segments(
        db, split_template_text(TWO_SPONSOR_TEXT), scope='podcast', podcast_id_str=None,
        network_id=None, episode_id='a1b2c3d4e5f6', primary_sponsor='Acme',
        primary_sponsor_id=_sid(db, 'Acme'), created_by='user', log_context='test')
    assert _origin(db, 'Acme') is None
    assert _origin(db, 'Widgetco') == 'sync'


def test_split_piece_with_a_detected_sponsor_keeps_it_synced(db):
    from api.patterns import _create_patterns_from_segments
    _synced_sponsor(db, 'Acme')
    _, ids = _create_patterns_from_segments(
        db, [{'text': LEARN_TEXT, 'sponsor': 'Acme'}], scope='podcast', podcast_id_str=None,
        network_id=None, episode_id='a1b2c3d4e5f6', primary_sponsor='Acme', created_by='user',
        sponsor_from_reviewer=False, log_context='test')
    assert ids
    assert _origin(db, 'Acme') == 'sync'
