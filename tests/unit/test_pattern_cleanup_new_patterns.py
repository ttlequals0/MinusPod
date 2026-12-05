"""Fix new patterns automatically: queue marker, tick preconditions, and the background pass."""
from tests.app_bootstrap import bootstrap
bootstrap('pattern_cleanup_new_patterns_test_')

import json
import os
import sys
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..', 'src'))

import pattern_cleanup  # noqa: E402
import sponsor_cleanup  # noqa: E402
from cleanup_shared import AUTO_CLEANUP_ATTEMPTS  # noqa: E402
from llm_client import ProviderRateLimitedError  # noqa: E402
from llm_route import LiveRoute, Route  # noqa: E402
from pattern_cleanup import (  # noqa: E402
    NEW_PATTERNS_TRIGGER, apply_suggestion, new_pattern_cleanup_tick, review_hash, undo_suggestion,
    validate_review,
)
from text_pattern_matcher import TextPatternMatcher  # noqa: E402
from utils.time import ISO_FORMAT, utc_now  # noqa: E402

SETTING = 'pattern_cleanup_auto_apply_new'
SCHEDULE = 'pattern_cleanup_enabled'
LEAD = ("thanks for listening everyone we have a great show today so stick "
        "around for the interview right after this short break. ")
AD = ("This episode is brought to you by Acme. Acme makes the best widgets "
      "around, visit acme dot com slash show for twenty percent off your "
      "first order today.")
TAIL = " okay and we are back with our guest who just flew in from the coast"
AD2 = ("This episode is also sponsored by Widgetco. Widgetco has amazing deals "
       "this week, check out widgetco dot com right now for big savings.")
LIVE = LiveRoute(route=None, provider='anthropic', credential_slot='primary',
                 model='test-model', timeout=30.0, max_retries=0)
ORIGINAL_ROUTE = Route(phase='pattern_cleanup', provider_key='anthropic',
                       model_id='test-model', base_url=None, slot='primary',
                       credential_slot='primary', account_id=None)
LEARN_TEXT = ("acme business news brings you the stories that matter every single "
              "morning theres a reason millions of people start their day with acme "
              "because it makes you smarter in fifteen minutes")
SEGMENTS = [{'start': 100.0, 'end': 130.0, 'text': LEARN_TEXT}]


@pytest.fixture(autouse=True)
def no_sponsor_review(monkeypatch):
    monkeypatch.setattr(sponsor_cleanup, 'select_sponsors', lambda *args, **kwargs: [])


@pytest.fixture
def live_route():
    with patch.object(pattern_cleanup, 'resolve_route', return_value=ORIGINAL_ROUTE), \
            patch.object(pattern_cleanup, '_live_route', return_value=LIVE), \
            patch.object(pattern_cleanup, '_busy_slots', return_value=0):
        yield


@pytest.fixture
def on(temp_db):
    temp_db.set_setting(SCHEDULE, 'true')
    temp_db.set_setting(SETTING, 'true')
    return temp_db


def _queued(db, text=LEAD + AD + TAIL, sponsor='Acme', attempts=AUTO_CLEANUP_ATTEMPTS, **fields):
    row = db.get_known_sponsor_by_name(sponsor)
    sponsor_id = row['id'] if row else db.create_known_sponsor(name=sponsor)
    pid = db.create_ad_pattern(scope='podcast', text_template=text, sponsor_id=sponsor_id,
                               podcast_id='example-podcast', created_by='auto',
                               created_from_episode_id='ep1', cleanup_auto_attempts=attempts,
                               intro_variants=['old intro'], outro_variants=['old outro'])
    if fields:
        db.update_ad_pattern(pid, **fields)
    return db.get_ad_pattern_by_id(pid)


def _reply(**body):
    base = {'action': 'keep', 'text': None, 'sponsor': None, 'pieces': [],
            'contaminated': False, 'contamination_reason': None, 'confidence': 0.9,
            'reasons': ['looks clean']}
    base.update(body)
    return SimpleNamespace(content=json.dumps(base))


def _llm(*replies):
    queue = list(replies)
    calls = []

    def fake(**kwargs):
        calls.append(kwargs)
        item = queue.pop(0) if len(queue) > 1 else queue[0]
        return (None, item) if isinstance(item, Exception) else (item, None)
    return fake, calls


def _run(db, ids, fake):
    with patch.object(pattern_cleanup, 'call_llm', fake):
        return pattern_cleanup.run_cleanup(db, trigger=NEW_PATTERNS_TRIGGER, pattern_ids=ids)


def _row(db, pid):
    return db.get_ad_pattern_by_id(pid)


# Queue marker set by episode processing

def _learn_matcher(db_setting: bool, existing=None, schedule: bool = True):
    db = MagicMock()
    db.get_setting_bool.side_effect = lambda key, default=False: (
        db_setting if key == SETTING else schedule)
    db.get_ad_patterns.return_value = [existing] if existing else []
    db.get_known_sponsor_by_name.return_value = None
    db.get_known_sponsors.return_value = [{'name': 'Acme', 'aliases': '[]'}]
    db.get_sponsor_segment_categories.return_value = {}
    db.create_ad_pattern.return_value = 77
    return TextPatternMatcher(db=db)


def test_new_insert_is_queued_when_the_setting_is_on():
    matcher = _learn_matcher(True)
    pieces = matcher.create_patterns_from_ad(
        SEGMENTS, 100.0, 130.0, sponsor='Acme', podcast_id='example-podcast', queue_cleanup=True)
    assert [p['id'] for p in pieces] == [77]
    assert matcher.db.create_ad_pattern.call_args.kwargs['cleanup_auto_attempts'] == AUTO_CLEANUP_ATTEMPTS


def test_setting_is_read_once_per_call():
    matcher = _learn_matcher(True)
    matcher.create_patterns_from_ad(
        SEGMENTS, 100.0, 130.0, sponsor='Acme', podcast_id='example-podcast', queue_cleanup=True)
    for key in (SETTING, SCHEDULE):
        assert len([c for c in matcher.db.get_setting_bool.call_args_list if c.args[0] == key]) == 1


def test_not_queued_with_the_schedule_switch_off():
    matcher = _learn_matcher(True, schedule=False)
    matcher.create_patterns_from_ad(
        SEGMENTS, 100.0, 130.0, sponsor='Acme', podcast_id='example-podcast', queue_cleanup=True)
    assert matcher.db.create_ad_pattern.call_args.kwargs['cleanup_auto_attempts'] is None


def test_not_queued_with_the_setting_off():
    matcher = _learn_matcher(False)
    matcher.create_patterns_from_ad(
        SEGMENTS, 100.0, 130.0, sponsor='Acme', podcast_id='example-podcast', queue_cleanup=True)
    assert matcher.db.create_ad_pattern.call_args.kwargs['cleanup_auto_attempts'] is None


def test_not_queued_without_the_caller_flag():
    matcher = _learn_matcher(True)
    matcher.create_patterns_from_ad(
        SEGMENTS, 100.0, 130.0, sponsor='Acme', podcast_id='example-podcast')
    assert matcher.db.create_ad_pattern.call_args.kwargs['cleanup_auto_attempts'] is None


def test_a_reused_near_duplicate_writes_nothing():
    existing = {'id': 622, 'created_by': 'user', 'source': 'local', 'category': None,
                'text_template': LEARN_TEXT, 'is_active': 1}
    matcher = _learn_matcher(True, existing)
    pieces = matcher.create_patterns_from_ad(
        SEGMENTS, 100.0, 130.0, sponsor='Acme', podcast_id='example-podcast', queue_cleanup=True)
    assert [p['id'] for p in pieces] == [622]
    matcher.db.create_ad_pattern.assert_not_called()


def test_a_declined_candidate_is_not_queued():
    matcher = _learn_matcher(True)
    assert matcher.create_patterns_from_ad(
        SEGMENTS, 100.0, 130.0, sponsor='Globex', podcast_id='example-podcast',
        queue_cleanup=True) == []
    matcher.db.create_ad_pattern.assert_not_called()


def test_the_learning_pipeline_asks_for_the_queue():
    from ad_detector import AdDetector
    detector = AdDetector.__new__(AdDetector)
    detector.text_pattern_matcher = MagicMock()
    detector.text_pattern_matcher.create_patterns_from_ad.return_value = []
    detector.db = MagicMock()
    detector._create_pattern_and_fingerprint(
        {'start': 100.0, 'end': 130.0}, SEGMENTS, 'Acme', 'example-podcast', 'ep1', None)
    assert detector.text_pattern_matcher.create_patterns_from_ad.call_args.kwargs['queue_cleanup'] is True


def test_verification_misses_ask_for_the_queue():
    from pattern_service import PatternService
    db = MagicMock()
    db.get_setting_float.side_effect = lambda key, default: default
    service = PatternService(db=db)
    matcher = MagicMock()
    matcher.create_patterns_from_ad.return_value = []
    service.get_patterns_for_podcast = MagicMock(return_value=[])
    service.record_pattern_match = MagicMock()
    ad = {'sponsor': 'Acme', 'start': 100.0, 'end': 130.0, 'confidence': 0.95, 'reason': 'Acme ad'}
    with patch.object(service, 'text_pattern_matcher', return_value=matcher):
        service.record_verification_misses('example-podcast', 'ep1', [ad], segments=SEGMENTS)
    for call in matcher.create_patterns_from_ad.call_args_list:
        assert call.kwargs['queue_cleanup'] is True


def test_the_correction_path_does_not_ask_for_the_queue():
    import inspect
    from api import patterns as api_patterns
    source = inspect.getsource(api_patterns)
    assert 'queue_cleanup' not in source


# Schema

def test_fresh_database_has_the_column(temp_db):
    cols = {r['name'] for r in temp_db.get_connection().execute("PRAGMA table_info(ad_patterns)")}
    assert 'cleanup_auto_attempts' in cols


def test_reopening_a_database_without_the_column_adds_it_and_keeps_rows(temp_dir):
    from database import Database
    data_dir = os.path.join(str(temp_dir), 'old-data')
    os.makedirs(data_dir)
    db = object.__new__(Database)
    db._initialized = False
    Database.__init__(db, data_dir=data_dir)
    pid = _queued(db, attempts=None)['id']
    conn = db.get_connection()
    conn.execute("ALTER TABLE ad_patterns DROP COLUMN cleanup_auto_attempts")
    conn.commit()
    conn.close()

    reopened = object.__new__(Database)
    reopened._initialized = False
    Database.__init__(reopened, data_dir=data_dir)
    row = reopened.get_connection().execute(
        "SELECT text_template, cleanup_auto_attempts FROM ad_patterns WHERE id = ?", (pid,)).fetchone()
    assert row['text_template'] == LEAD + AD + TAIL and row['cleanup_auto_attempts'] is None


# Tick preconditions

@pytest.fixture
def tick_ready(on):
    _queued(on)
    with patch.object(pattern_cleanup, '_busy_slots', return_value=0), \
            patch.object(pattern_cleanup, 'llm_disabled', return_value=False), \
            patch.object(pattern_cleanup, 'ensure_cleanup_supported', return_value=ORIGINAL_ROUTE), \
            patch.object(pattern_cleanup, 'start_cleanup_run', return_value=9) as start:
        yield on, start


def test_tick_starts_a_pass_for_the_queue(tick_ready):
    db, start = tick_ready
    assert new_pattern_cleanup_tick(db) == 9
    start.assert_called_once()
    assert start.call_args.kwargs['trigger'] == NEW_PATTERNS_TRIGGER
    assert start.call_args.kwargs['pattern_ids']


def test_tick_off_when_the_schedule_switch_is_off(tick_ready):
    db, start = tick_ready
    db.set_setting(SCHEDULE, 'false')
    assert new_pattern_cleanup_tick(db) is None
    start.assert_not_called()
    assert db.get_setting_bool(SETTING, default=False) is True


def test_tick_off_when_the_setting_is_off(tick_ready):
    db, start = tick_ready
    db.set_setting(SETTING, 'false')
    assert new_pattern_cleanup_tick(db) is None
    start.assert_not_called()


def test_tick_off_when_the_llm_is_disabled(tick_ready):
    db, start = tick_ready
    with patch.object(pattern_cleanup, 'llm_disabled', return_value=True):
        assert new_pattern_cleanup_tick(db) is None
    start.assert_not_called()


def test_tick_quiet_on_an_unsupported_route(tick_ready):
    db, start = tick_ready
    with patch.object(pattern_cleanup, 'ensure_cleanup_supported',
                      side_effect=pattern_cleanup.UnsupportedCleanupRouteError('no')):
        assert new_pattern_cleanup_tick(db) is None
    start.assert_not_called()


def test_tick_waits_while_an_episode_processes(tick_ready):
    db, start = tick_ready
    with patch.object(pattern_cleanup, '_busy_slots', return_value=1):
        assert new_pattern_cleanup_tick(db) is None
    start.assert_not_called()


def test_tick_idle_with_an_empty_queue(on):
    with patch.object(pattern_cleanup, '_busy_slots', return_value=0), \
            patch.object(pattern_cleanup, 'ensure_cleanup_supported', return_value=ORIGINAL_ROUTE), \
            patch.object(pattern_cleanup, 'start_cleanup_run') as start:
        assert new_pattern_cleanup_tick(on) is None
    start.assert_not_called()


def test_tick_returns_none_when_the_lock_is_busy(tick_ready):
    db, start = tick_ready
    start.return_value = None
    assert new_pattern_cleanup_tick(db) is None


def test_tick_caps_the_batch_and_keeps_oldest_first(tick_ready):
    db, start = tick_ready
    db.set_setting('pattern_cleanup_batch_size', '1')
    older = _queued(db, text=AD2, sponsor='Widgetco')
    ids = sorted(r['id'] for r in db.get_queued_cleanup_patterns())
    new_pattern_cleanup_tick(db)
    assert start.call_args.kwargs['pattern_ids'] == ids[:1]
    assert older['id'] != ids[0]


def _past_pass(db, minutes_ago, *, error_count=0, status='completed'):
    started = (utc_now() - timedelta(minutes=minutes_ago)).strftime(ISO_FORMAT)
    run_id = db.create_cleanup_run(forced=False, trigger=NEW_PATTERNS_TRIGGER, started_at=started)
    db.finish_cleanup_run(run_id, status=status, reviewed=0, suggested=0, skipped=0,
                          error_count=error_count)


@pytest.mark.parametrize('kwargs', [{'error_count': 1}, {'status': 'failed'}])
def test_tick_backs_off_ten_minutes_after_a_call_error(tick_ready, kwargs):
    db, start = tick_ready
    _past_pass(db, 3, **kwargs)
    assert new_pattern_cleanup_tick(db) is None
    start.assert_not_called()


def test_tick_resumes_after_the_backoff(tick_ready):
    db, start = tick_ready
    _past_pass(db, 11, error_count=1)
    assert new_pattern_cleanup_tick(db) == 9


def test_a_clean_recent_pass_does_not_back_off(tick_ready):
    db, start = tick_ready
    _past_pass(db, 1)
    assert new_pattern_cleanup_tick(db) == 9


def test_inactive_and_community_queued_patterns_are_dequeued(tick_ready):
    db, start = tick_ready
    off = _queued(db, text=AD2, sponsor='Widgetco')
    db.update_ad_pattern(off['id'], is_active=0)
    community = _queued(db, text='community ' + AD)
    db.update_ad_pattern(community['id'], source='community')
    new_pattern_cleanup_tick(db)
    assert _row(db, off['id'])['cleanup_auto_attempts'] is None
    assert _row(db, community['id'])['cleanup_auto_attempts'] is None
    assert off['id'] not in start.call_args.kwargs['pattern_ids']


# The pass

def test_a_small_trim_is_applied_in_a_new_patterns_run_and_demoted_in_a_normal_one(
        on, live_route):
    kept = AD + ' ' + AD2
    text = 'okay so ' + kept
    row = {'id': 1, 'text_template': text, 'sponsor': 'Acme', 'source': 'local'}
    raw = {'action': 'trim', 'text': kept, 'confidence': 0.9}
    assert validate_review(row, raw)['action'] == 'keep'
    assert validate_review(row, raw, trim_min_words=1, trim_min_fraction=1.0)['action'] == 'trim'

    p = _queued(on, text=text)
    fake, _ = _llm(_reply(action='trim', text=kept))
    summary = _run(on, [p['id']], fake)
    assert summary['status'] == 'completed'
    assert _row(on, p['id'])['text_template'] == kept

    other = _queued(on, text=text, attempts=None)
    with patch.object(pattern_cleanup, 'call_llm', fake):
        pattern_cleanup.run_cleanup(on, trigger='manual', pattern_ids=[other['id']])
    assert _row(on, other['id'])['text_template'] == text
    assert on.get_cleanup_suggestions(status='pending') == []


def test_a_noop_trim_is_not_a_trim_even_for_new_patterns():
    row = {'id': 1, 'text_template': AD, 'sponsor': 'Acme', 'source': 'local'}
    verdict = validate_review(row, {'action': 'trim', 'text': AD, 'confidence': 0.9},
                              trim_min_words=1, trim_min_fraction=1.0)
    assert verdict['action'] == 'keep'


def test_a_trim_is_applied_and_marked_auto(on, live_route):
    p = _queued(on)
    fake, _ = _llm(_reply(action='trim', text=AD))
    _run(on, [p['id']], fake)
    after = _row(on, p['id'])
    assert after['text_template'] == AD and after['cleanup_auto_attempts'] is None
    approved = on.get_cleanup_suggestions(status='approved')
    assert len(approved) == 1 and approved[0]['applied']['auto'] is True
    assert approved[0]['kind'] == 'trim'


def test_undo_restores_an_auto_trim(on, live_route):
    p = _queued(on)
    fake, _ = _llm(_reply(action='trim', text=AD))
    _run(on, [p['id']], fake)
    sid = on.get_cleanup_suggestions(status='approved')[0]['id']
    undo_suggestion(on, sid)
    assert _row(on, p['id'])['text_template'] == p['text_template']


def test_a_split_is_applied_children_inherit_and_undo_restores(on, live_route):
    p = _queued(on, text=AD + ' ' + AD2, sponsor='Acme')
    pieces = [{'text': AD, 'sponsor': 'Acme'}, {'text': AD2, 'sponsor': 'Widgetco'}]
    fake, _ = _llm(_reply(action='split', pieces=pieces))
    _run(on, [p['id']], fake)
    approved = on.get_cleanup_suggestions(status='approved')[0]
    assert approved['kind'] == 'split' and approved['applied']['auto'] is True
    children = [_row(on, i) for i in approved['applied']['new_pattern_ids']]
    assert len(children) == 2
    for child in children:
        assert child['podcast_id'] == 'example-podcast' and child['created_by'] == 'auto'
        assert child['is_active'] == 1 and child['cleanup_auto_attempts'] is None
    assert _row(on, p['id'])['is_active'] == 0
    undo_suggestion(on, approved['id'])
    assert _row(on, p['id'])['is_active'] == 1


def test_a_trim_that_changes_the_sponsor_stays_pending(on, live_route):
    p = _queued(on, text=LEAD + AD + ' ' + AD2 + TAIL)
    fake, _ = _llm(_reply(action='trim', text=AD2, sponsor='Widgetco'))
    _run(on, [p['id']], fake)
    assert _row(on, p['id'])['text_template'] == p['text_template']
    pending = on.get_cleanup_suggestions(status='pending')
    assert [s['kind'] for s in pending] == ['trim']
    assert on.get_cleanup_suggestions(status='approved') == []
    assert _row(on, p['id'])['cleanup_auto_attempts'] is None


def test_a_category_change_stays_pending(on, live_route):
    p = _queued(on)
    fake, _ = _llm(_reply(action='trim', text=AD, category='cross_promo'))
    _run(on, [p['id']], fake)
    assert [s['kind'] for s in on.get_cleanup_suggestions(status='pending')] == ['trim']


def test_a_contaminated_verdict_stays_pending_as_a_flag(on, live_route):
    p = _queued(on)
    fake, _ = _llm(_reply(action='trim', text=AD, contaminated=True,
                          contamination_reason='two ads in one'))
    _run(on, [p['id']], fake)
    assert _row(on, p['id'])['text_template'] == p['text_template']
    assert [s['kind'] for s in on.get_cleanup_suggestions(status='pending')] == ['flag']


def test_a_sibling_suggestion_keeps_the_verdict_for_a_person(on, live_route):
    p = _queued(on)
    before = pattern_cleanup._before_snapshot(_row(on, p['id']))
    on.upsert_cleanup_suggestion(None, p['id'], 'category', 0.9, ['r'], {'category': 'cross_promo'},
                                 before)
    fake, _ = _llm(_reply(action='trim', text=AD))
    _run(on, [p['id']], fake)
    assert _row(on, p['id'])['text_template'] == p['text_template']
    assert on.get_cleanup_suggestions(status='approved') == []


def test_a_keep_stamps_reviewed_and_dequeues(on, live_route):
    p = _queued(on)
    fake, _ = _llm(_reply())
    _run(on, [p['id']], fake)
    after = _row(on, p['id'])
    assert after['cleanup_auto_attempts'] is None
    assert after['cleanup_reviewed_hash'] == review_hash(p['text_template'], 'Acme')


def test_a_call_error_keeps_the_pattern_queued_and_stops_the_pass(on, live_route):
    first, second = _queued(on), _queued(on, text=AD2, sponsor='Widgetco')
    fake, calls = _llm(RuntimeError('boom'))
    summary = _run(on, [first['id'], second['id']], fake)
    assert len(calls) == 1
    assert summary['errors'] == 1
    for p in (first, second):
        row = _row(on, p['id'])
        assert row['cleanup_auto_attempts'] == AUTO_CLEANUP_ATTEMPTS
        assert row['cleanup_reviewed_hash'] is None


def test_a_rate_limit_keeps_the_pattern_queued(on, live_route):
    p = _queued(on)
    fake, _ = _llm(ProviderRateLimitedError('slow down', 30))
    summary = _run(on, [p['id']], fake)
    assert summary['status'] == 'failed'
    row = _row(on, p['id'])
    assert row['cleanup_auto_attempts'] == AUTO_CLEANUP_ATTEMPTS and row['cleanup_reviewed_hash'] is None


def test_an_invalid_answer_spends_an_attempt_and_dequeues_at_zero(on, live_route):
    p = _queued(on, attempts=2)
    fake, _ = _llm(_reply(confidence=0.1))
    _run(on, [p['id']], fake)
    row = _row(on, p['id'])
    assert row['cleanup_auto_attempts'] == 1 and row['cleanup_reviewed_hash'] is None
    _run(on, [p['id']], fake)
    row = _row(on, p['id'])
    assert row['cleanup_auto_attempts'] is None and row['cleanup_reviewed_hash'] is None


def test_the_pass_stops_when_an_episode_starts(on, live_route):
    first, second = _queued(on), _queued(on, text=AD2, sponsor='Widgetco')
    busy = iter([0, 1])
    fake, calls = _llm(_reply())
    with patch.object(pattern_cleanup, '_busy_slots', side_effect=lambda: next(busy)):
        summary = _run(on, [first['id'], second['id']], fake)
    assert summary['status'] == 'completed' and summary['reviewed'] == 1 and len(calls) == 1
    assert _row(on, first['id'])['cleanup_auto_attempts'] is None
    assert _row(on, second['id'])['cleanup_auto_attempts'] == AUTO_CLEANUP_ATTEMPTS


def test_the_pass_stops_when_the_setting_is_turned_off(on, live_route):
    p = _queued(on)
    on.set_setting(SETTING, 'false')
    fake, calls = _llm(_reply())
    _run(on, [p['id']], fake)
    assert calls == [] and _row(on, p['id'])['cleanup_auto_attempts'] == AUTO_CLEANUP_ATTEMPTS


def test_a_failed_apply_does_not_abort_the_pass(on, live_route):
    first, second = _queued(on), _queued(on, text=AD2, sponsor='Widgetco')
    fake, calls = _llm(_reply(action='trim', text=AD), _reply())
    real = pattern_cleanup.apply_suggestion

    def flaky(db, suggestion_id, **kwargs):
        if db.get_cleanup_suggestion(suggestion_id)['pattern_id'] == first['id']:
            raise pattern_cleanup.SuggestionStaleError()
        return real(db, suggestion_id, **kwargs)
    with patch.object(pattern_cleanup, 'apply_suggestion', side_effect=flaky):
        summary = _run(on, [first['id'], second['id']], fake)
    assert summary['status'] == 'completed' and summary['reviewed'] == 2
    assert _row(on, first['id'])['text_template'] == first['text_template']


def test_a_person_approval_carries_no_auto_key(on):
    p = _queued(on, attempts=None)
    before = pattern_cleanup._before_snapshot(_row(on, p['id']))
    sid = on.upsert_cleanup_suggestion(None, p['id'], 'trim', 0.9, ['r'], {'text': AD}, before)
    result = apply_suggestion(on, sid)
    assert 'auto' not in result['applied']


def test_one_info_line_per_applied_suggestion_and_one_summary(on, live_route, caplog):
    import logging
    p = _queued(on)
    fake, _ = _llm(_reply(action='trim', text=AD))
    with caplog.at_level(logging.INFO, logger='podcast.pattern_cleanup'):
        _run(on, [p['id']], fake)
    lines = [r.getMessage() for r in caplog.records]
    assert sum('auto-applied trim' in line for line in lines) == 1
    assert sum('new-patterns pass' in line for line in lines) == 1


# Switching off, processing errors, System One

def _assert_cleared_by_the_next_tick(db, pattern_id):
    """Between the switch and the tick nothing starts and nothing new is queued; the tick empties the queue."""
    matcher = _learn_matcher(False, schedule=False)
    matcher.db.get_setting_bool.side_effect = lambda key, default=False: db.get_setting_bool(key, default)
    matcher.create_patterns_from_ad(
        SEGMENTS, 100.0, 130.0, sponsor='Acme', podcast_id='example-podcast', queue_cleanup=True)
    assert matcher.db.create_ad_pattern.call_args.kwargs['cleanup_auto_attempts'] is None
    with patch.object(pattern_cleanup, '_busy_slots', return_value=0), \
            patch.object(pattern_cleanup, 'llm_disabled', return_value=False), \
            patch.object(pattern_cleanup, 'start_cleanup_run') as start:
        assert new_pattern_cleanup_tick(db) is None
    start.assert_not_called()
    assert _row(db, pattern_id)['cleanup_auto_attempts'] is None
    assert db.get_queued_cleanup_patterns() == []


def test_switching_off_through_a_config_import_clears_the_queue(temp_db, monkeypatch):
    import config_transfer
    monkeypatch.setattr(config_transfer, '_after_feed_commit', lambda *_args: [])
    temp_db.set_setting(SCHEDULE, 'true')
    temp_db.set_setting(SETTING, 'true')
    queued = _queued(temp_db)
    document = config_transfer.export_config(temp_db, '2.98.2')
    document['settings'][SETTING] = False
    preview = config_transfer.build_preview(temp_db, document, 'global')
    config_transfer.apply_config(temp_db, document, 'global', None, preview['previewToken'])
    assert temp_db.get_setting_bool(SETTING, default=True) is False
    _assert_cleared_by_the_next_tick(temp_db, queued['id'])


def test_switching_the_schedule_off_through_a_config_import_clears_the_queue(temp_db, monkeypatch):
    import config_transfer
    monkeypatch.setattr(config_transfer, '_after_feed_commit', lambda *_args: [])
    temp_db.set_setting(SCHEDULE, 'true')
    temp_db.set_setting(SETTING, 'true')
    queued = _queued(temp_db)
    document = config_transfer.export_config(temp_db, '2.98.2')
    document['settings'][SCHEDULE] = False
    preview = config_transfer.build_preview(temp_db, document, 'global')
    config_transfer.apply_config(temp_db, document, 'global', None, preview['previewToken'])
    _assert_cleared_by_the_next_tick(temp_db, queued['id'])
    assert temp_db.get_setting_bool(SETTING, default=False) is True


def test_a_processing_error_after_the_answer_spends_an_attempt(on, live_route, caplog):
    import logging
    p = _queued(on)
    fake, _ = _llm(_reply())
    with patch.object(pattern_cleanup, '_suggestions_for', side_effect=RuntimeError('bug')), \
            caplog.at_level(logging.WARNING, logger='podcast.pattern_cleanup'):
        summary = _run(on, [p['id']], fake)
    assert summary['errors'] == 1
    assert _row(on, p['id'])['cleanup_auto_attempts'] == AUTO_CLEANUP_ATTEMPTS - 1
    assert any(f"pattern {p['id']} processing failed" in r.getMessage() for r in caplog.records)


def test_a_call_error_still_spends_nothing(on, live_route):
    p = _queued(on)
    fake, _ = _llm(RuntimeError('boom'))
    _run(on, [p['id']], fake)
    assert _row(on, p['id'])['cleanup_auto_attempts'] == AUTO_CLEANUP_ATTEMPTS


def test_saving_the_switch_on_with_an_unsupported_route_is_refused(temp_db):
    from api.settings import systemone_phases
    temp_db.set_setting('llm_provider', 'openai-compatible')
    temp_db.set_setting('claude_model', 'jev-preview')
    issue = systemone_phases._validate_systemone_phase_enables(
        temp_db, {'patternCleanupAutoApplyNew': True})
    assert issue and issue[0].startswith('pattern_cleanup is unsupported')
    assert systemone_phases._validate_systemone_phase_enables(
        temp_db, {'patternCleanupAutoApplyNew': False}) is None


# The pass never delays an episode

def test_the_episode_path_never_touches_the_cleanup_locks():
    import re
    src = os.path.join(os.path.dirname(__file__), '..', '..', 'src')
    paths = [os.path.join(src, 'processing_queue.py'), os.path.join(src, 'text_pattern_matcher.py'),
             os.path.join(src, 'pattern_service.py')]
    for folder in ('main_app', 'ad_detector'):
        for root, _dirs, files in os.walk(os.path.join(src, folder)):
            paths += [os.path.join(root, f) for f in files if f.endswith('.py')]
    background = os.path.join(src, 'main_app', 'background.py')
    pattern = re.compile(r"LOCK_FILENAME|GATE_FILENAME|_lock_gate|_try_run_lock|is_cleanup_running"
                         r"|\.pattern_cleanup\.lock|start_cleanup_run|run_cleanup\(db")
    for path in paths:
        if path == background:
            continue
        with open(path) as handle:
            assert not pattern.search(handle.read()), path


def test_a_held_run_lock_blocks_neither_admission_nor_the_marker_write(temp_db):
    import fcntl
    import time
    from processing_queue import ProcessingQueue
    fd = open(os.path.join(str(temp_db.data_dir), pattern_cleanup.LOCK_FILENAME), 'w')
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    gate = open(os.path.join(str(temp_db.data_dir), pattern_cleanup.GATE_FILENAME), 'w')
    fcntl.flock(gate, fcntl.LOCK_EX | fcntl.LOCK_NB)
    try:
        started = time.monotonic()
        assert ProcessingQueue().slot_count() == 0
        matcher = _learn_matcher(True)
        matcher.create_patterns_from_ad(
            SEGMENTS, 100.0, 130.0, sponsor='Acme', podcast_id='example-podcast', queue_cleanup=True)
        assert time.monotonic() - started < 2.0
    finally:
        gate.close()
        fd.close()


def test_no_write_transaction_is_open_across_the_call_or_the_audio_step(on, live_route):
    p = _queued(on)
    seen = {}

    def call(**kwargs):
        seen['call'] = on.get_connection().in_transaction
        return _reply(action='trim', text=AD), None

    def rebuild(db, source, pattern_id, text, **kwargs):
        seen['audio'] = db.get_connection().in_transaction
        return []
    with patch.object(pattern_cleanup, 'call_llm', call), \
            patch.object(pattern_cleanup, 'rebuild_audio_source',
                         return_value=({'slug': 'example-podcast', 'episode_id': 'ep1',
                                        'start': 0.0, 'end': 30.0}, True)), \
            patch.object(pattern_cleanup, 'rebuild_pattern_audio', rebuild):
        pattern_cleanup.run_cleanup(on, trigger=NEW_PATTERNS_TRIGGER, pattern_ids=[p['id']])
    assert seen == {'call': False, 'audio': False}


def test_an_apply_deferred_by_an_episode_is_applied_on_the_next_pass_without_a_call(on, live_route):
    p = _queued(on)
    fake, calls = _llm(_reply(action='trim', text=AD))
    busy = iter([0, 1])
    with patch.object(pattern_cleanup, '_busy_slots', side_effect=lambda: next(busy)):
        _run(on, [p['id']], fake)
    assert len(calls) == 1
    assert _row(on, p['id'])['text_template'] == p['text_template']
    assert _row(on, p['id'])['cleanup_auto_attempts'] == AUTO_CLEANUP_ATTEMPTS
    assert [s['kind'] for s in on.get_cleanup_suggestions(status='pending')] == ['trim']

    _run(on, [p['id']], fake)
    assert len(calls) == 1
    after = _row(on, p['id'])
    assert after['text_template'] == AD and after['cleanup_auto_attempts'] is None
    assert on.get_cleanup_suggestions(status='approved')[0]['applied']['auto'] is True


def test_a_weekly_runs_pending_trim_is_not_applied_by_the_new_patterns_pass(on, live_route):
    p = _queued(on)
    before = pattern_cleanup._before_snapshot(_row(on, p['id']))
    run_id = on.create_cleanup_run(forced=False, trigger='schedule')
    on.upsert_cleanup_suggestion(run_id, p['id'], 'trim', 0.9, ['r'], {'text': AD}, before)
    on.stamp_pattern_cleanup_reviewed(p['id'], review_hash(p['text_template'], 'Acme'))
    fake, calls = _llm(_reply())
    _run(on, [p['id']], fake)
    assert calls == []
    assert _row(on, p['id'])['text_template'] == p['text_template']
    assert _row(on, p['id'])['cleanup_auto_attempts'] is None
    assert [s['kind'] for s in on.get_cleanup_suggestions(status='pending')] == ['trim']


def test_the_tick_returns_while_a_pass_waits_on_the_model(tick_ready_real):
    import threading
    import time
    db = tick_ready_real
    release, entered = threading.Event(), threading.Event()

    def blocking(**kwargs):
        entered.set()
        release.wait(10)
        return _reply(), None
    with patch.object(pattern_cleanup, 'call_llm', blocking):
        started = time.monotonic()
        run_id = new_pattern_cleanup_tick(db)
        elapsed = time.monotonic() - started
        assert isinstance(run_id, int) and elapsed < 2.0
        assert entered.wait(5)
        started = time.monotonic()
        assert new_pattern_cleanup_tick(db) is None
        assert time.monotonic() - started < 2.0
        release.set()
        deadline = time.monotonic() + 10
        while pattern_cleanup.is_cleanup_running(db) and time.monotonic() < deadline:
            time.sleep(0.05)
    assert not pattern_cleanup.is_cleanup_running(db)


@pytest.fixture
def tick_ready_real(on):
    _queued(on)
    with patch.object(pattern_cleanup, 'resolve_route', return_value=ORIGINAL_ROUTE), \
            patch.object(pattern_cleanup, '_live_route', return_value=LIVE), \
            patch.object(pattern_cleanup, '_busy_slots', return_value=0), \
            patch.object(pattern_cleanup, 'llm_disabled', return_value=False), \
            patch.object(pattern_cleanup, 'ensure_cleanup_supported', return_value=ORIGINAL_ROUTE):
        yield on


def test_the_pass_call_is_isolated(on, live_route):
    p = _queued(on)
    fake, calls = _llm(_reply())
    _run(on, [p['id']], fake)
    assert calls[0]['isolated'] is True


def test_the_tick_writes_nothing_when_the_queue_is_already_empty(temp_db):
    with patch.object(temp_db, 'clear_cleanup_auto_queue') as clear:
        assert new_pattern_cleanup_tick(temp_db) is None
    clear.assert_not_called()


def test_the_pass_call_timeout_is_capped_and_a_normal_run_keeps_the_route_timeout(on, live_route):
    slow = LiveRoute(route=None, provider='anthropic', credential_slot='primary',
                     model='test-model', timeout=600.0, max_retries=0)
    other = _queued(on, text=AD2, sponsor='Widgetco', attempts=None)
    p = _queued(on)
    fake, calls = _llm(_reply())
    with patch.object(pattern_cleanup, '_live_route', return_value=slow):
        _run(on, [p['id']], fake)
        with patch.object(pattern_cleanup, 'call_llm', fake):
            pattern_cleanup.run_cleanup(on, trigger='manual', pattern_ids=[other['id']])
    assert calls[0]['llm_timeout'] == pattern_cleanup.NEW_PATTERNS_CALL_TIMEOUT == 60.0
    assert calls[1]['llm_timeout'] == 600.0
    fast = LiveRoute(route=None, provider='anthropic', credential_slot='primary',
                     model='test-model', timeout=30.0, max_retries=0)
    assert min(fast.timeout, pattern_cleanup.NEW_PATTERNS_CALL_TIMEOUT) == 30.0
