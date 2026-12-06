"""Fix new patterns automatically: queue marker, tick, the background pass and its isolation from episodes."""
from tests.app_bootstrap import bootstrap
bootstrap('pattern_cleanup_new_patterns_test_')

import os
import sys
import threading
import time
from contextlib import nullcontext
from datetime import timedelta
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..', 'src'))

import failover  # noqa: E402
import pattern_cleanup  # noqa: E402
from llm_client import ProviderRateLimitedError  # noqa: E402
from llm_route import LiveRoute  # noqa: E402
from pattern_cleanup import (  # noqa: E402
    NEW_PATTERNS_TRIGGER, apply_suggestion, new_pattern_cleanup_tick, undo_suggestion, validate_review,
)
from tests.unit.test_pattern_cleanup_service import (  # noqa: E402,F401
    AD, AD2, LEAD, LIVE, ORIGINAL_ROUTE, TAIL, _fake_llm, _pattern, _reply, no_sponsor_review,
)
from tests.unit.new_pattern_helpers import (  # noqa: E402,F401
    age as _age, queued as _queued, run_pass as _run,
)
from text_pattern_matcher import TextPatternMatcher  # noqa: E402
from utils import llm_call  # noqa: E402
from utils.time import ISO_FORMAT, utc_now  # noqa: E402

SETTING = 'pattern_cleanup_auto_apply_new'
SCHEDULE = 'pattern_cleanup_enabled'
LEARN_TEXT = ("acme business news brings you the stories that matter every single "
              "morning theres a reason millions of people start their day with acme "
              "because it makes you smarter in fifteen minutes")
SEGMENTS = [{'start': 100.0, 'end': 130.0, 'text': LEARN_TEXT}]


@pytest.fixture(autouse=True)
def review_can_run():
    with patch.object(pattern_cleanup, 'llm_disabled', return_value=False), \
            patch.object(pattern_cleanup, 'ensure_cleanup_supported', return_value=ORIGINAL_ROUTE):
        yield


def _row(db, pid):
    return db.get_ad_pattern_by_id(pid)


def _queue_ids(db):
    return [row['id'] for row in db.get_queued_cleanup_patterns()]


# Queue marker set by episode processing

def _learn_matcher(*, auto=True, schedule=True, existing=None):
    db = MagicMock()
    db.get_setting_bool.side_effect = lambda key, default=False: auto if key == SETTING else schedule
    db.get_ad_patterns.return_value = [existing] if existing else []
    db.get_known_sponsor_by_name.return_value = None
    db.get_known_sponsors.return_value = [{'name': 'Acme', 'aliases': '[]'}]
    db.get_sponsor_segment_categories.return_value = {}
    db.create_ad_pattern.return_value = 77
    return TextPatternMatcher(db=db)


def _learn(matcher, sponsor='Acme', **kwargs):
    return matcher.create_patterns_from_ad(
        SEGMENTS, 100.0, 130.0, sponsor=sponsor, podcast_id='example-podcast', **kwargs)


def test_a_new_insert_is_queued_when_the_caller_asks():
    matcher = _learn_matcher()
    assert [p['id'] for p in _learn(matcher, queue_cleanup=True)] == [77]
    assert matcher.db.create_ad_pattern.call_args.kwargs['cleanup_queued'] is not None


def test_no_marker_without_the_caller_flag():
    matcher = _learn_matcher()
    _learn(matcher, queue_cleanup=False)
    assert matcher.db.create_ad_pattern.call_args.kwargs['cleanup_queued'] is None


@pytest.mark.parametrize('options', [{'auto': False}, {'schedule': False}])
def test_the_review_cannot_run_unless_both_switches_are_on(options):
    db = _learn_matcher(**options).db
    assert pattern_cleanup.auto_review_can_run(db) is False
    assert pattern_cleanup.auto_review_can_run(_learn_matcher().db) is True


def test_a_reused_near_duplicate_and_a_declined_candidate_write_nothing():
    existing = {'id': 622, 'created_by': 'user', 'source': 'local', 'category': None,
                'text_template': LEARN_TEXT, 'is_active': 1}
    matcher = _learn_matcher(existing=existing)
    assert [p['id'] for p in _learn(matcher, queue_cleanup=True)] == [622]
    matcher.db.create_ad_pattern.assert_not_called()
    declined = _learn_matcher()
    assert _learn(declined, sponsor='Globex', queue_cleanup=True) == []
    declined.db.create_ad_pattern.assert_not_called()


def test_the_learning_pipeline_passes_the_queue_flag_on():
    from ad_detector import AdDetector
    detector = AdDetector.__new__(AdDetector)
    detector.text_pattern_matcher = MagicMock()
    detector.text_pattern_matcher.create_patterns_from_ad.return_value = []
    detector.db = MagicMock()
    for flag in (True, False):
        detector._create_pattern_and_fingerprint(
            {'start': 100.0, 'end': 130.0}, SEGMENTS, 'Acme', 'example-podcast', 'ep1', None, flag)
        assert detector.text_pattern_matcher.create_patterns_from_ad.call_args.kwargs['queue_cleanup'] is flag


# Schema

def _columns_and_indexes(db):
    conn = db.get_connection()
    return ({r['name'] for r in conn.execute("PRAGMA table_info(ad_patterns)")},
            {r['name'] for r in conn.execute("PRAGMA index_list(ad_patterns)")})


def _queue_plan(db):
    from database.pattern_cleanup import QUEUED_PATTERNS_SQL
    return ' '.join(row[3] for row in db.get_connection().execute("EXPLAIN QUERY PLAN " + QUEUED_PATTERNS_SQL))


def test_a_fresh_database_has_the_column_and_the_queue_uses_its_index(temp_db):
    columns, indexes = _columns_and_indexes(temp_db)
    assert 'cleanup_queued' in columns and 'idx_patterns_cleanup_queued' in indexes
    assert 'idx_patterns_cleanup_queued' in _queue_plan(temp_db)


def test_reopening_a_database_without_the_column_adds_it_keeps_rows_and_adds_the_index(temp_dir):
    from database import Database
    data_dir = os.path.join(str(temp_dir), 'old-data')
    os.makedirs(data_dir)
    db = object.__new__(Database)
    db._initialized = False
    Database.__init__(db, data_dir=data_dir)
    pid = _queued(db, queued=False)['id']
    conn = db.get_connection()
    conn.execute("DROP INDEX idx_patterns_cleanup_queued")
    conn.execute("ALTER TABLE ad_patterns DROP COLUMN cleanup_queued")
    conn.commit()
    conn.close()

    reopened = object.__new__(Database)
    reopened._initialized = False
    Database.__init__(reopened, data_dir=data_dir)
    row = reopened.get_connection().execute(
        "SELECT text_template, cleanup_queued FROM ad_patterns WHERE id = ?", (pid,)).fetchone()
    assert row['text_template'] == LEAD + AD + TAIL and row['cleanup_queued'] is None
    assert 'idx_patterns_cleanup_queued' in _columns_and_indexes(reopened)[1]
    assert 'idx_patterns_cleanup_queued' in _queue_plan(reopened)


# Tick

@pytest.fixture
def tick_ready(on):
    _queued(on)
    with patch.object(pattern_cleanup, '_busy_slots', return_value=0), \
            patch.object(pattern_cleanup, 'llm_disabled', return_value=False), \
            patch.object(pattern_cleanup, 'ensure_cleanup_supported', return_value=ORIGINAL_ROUTE), \
            patch.object(pattern_cleanup, 'start_cleanup_run', return_value=9) as start:
        yield on, start


def test_the_tick_starts_a_pass_for_the_queue(tick_ready):
    db, start = tick_ready
    assert new_pattern_cleanup_tick(db) == 9
    assert start.call_args.kwargs['trigger'] == NEW_PATTERNS_TRIGGER
    assert start.call_args.kwargs['pattern_ids'] == _queue_ids(db)


@pytest.mark.parametrize('blocker', ['schedule off', 'setting off', 'llm disabled', 'unsupported route',
                                     'episode processing', 'lock busy', 'run in progress', 'empty queue'])
def test_the_tick_does_nothing_while_a_precondition_fails(tick_ready, blocker):
    db, start = tick_ready
    if blocker == 'schedule off':
        db.set_setting(SCHEDULE, 'false')
    elif blocker == 'setting off':
        db.set_setting(SETTING, 'false')
    elif blocker == 'empty queue':
        db.dequeue_cleanup_auto()
    patches = {
        'llm disabled': patch.object(pattern_cleanup, 'llm_disabled', return_value=True),
        'unsupported route': patch.object(pattern_cleanup, 'ensure_cleanup_supported',
                                          side_effect=pattern_cleanup.UnsupportedCleanupRouteError('no')),
        'episode processing': patch.object(pattern_cleanup, '_busy_slots', return_value=1),
        'run in progress': patch.object(pattern_cleanup, 'is_cleanup_running', return_value=True),
    }
    if blocker == 'lock busy':
        start.return_value = None
    with patches.get(blocker, nullcontext()):
        assert new_pattern_cleanup_tick(db) is None
    assert start.called is (blocker == 'lock busy')
    released = blocker in ('schedule off', 'setting off', 'llm disabled', 'unsupported route')
    assert (db.count_queued_cleanup_patterns() == 0) is (released or blocker == 'empty queue')


def test_the_tick_caps_the_batch_and_keeps_oldest_first(tick_ready):
    db, start = tick_ready
    db.set_setting('pattern_cleanup_batch_size', '1')
    _queued(db, text=AD2, sponsor='Widgetco')
    new_pattern_cleanup_tick(db)
    assert start.call_args.kwargs['pattern_ids'] == _queue_ids(db)[:1]


def _past_pass(db, minutes_ago, *, error_count=0, status='completed'):
    started = (utc_now() - timedelta(minutes=minutes_ago)).strftime(ISO_FORMAT)
    run_id = db.create_cleanup_run(forced=False, trigger=NEW_PATTERNS_TRIGGER, started_at=started)
    db.finish_cleanup_run(run_id, status=status, reviewed=0, suggested=0, skipped=0, error_count=error_count)


@pytest.mark.parametrize('minutes,kwargs,starts', [
    (3, {'error_count': 1}, False), (3, {'status': 'failed'}, False),
    (11, {'error_count': 1}, True), (1, {}, True)])
def test_the_tick_backs_off_ten_minutes_after_a_failed_pass(tick_ready, minutes, kwargs, starts):
    db, start = tick_ready
    _past_pass(db, minutes, **kwargs)
    assert (new_pattern_cleanup_tick(db) == 9) is starts


def test_inactive_community_and_parked_queued_patterns_are_dequeued(tick_ready):
    db, start = tick_ready
    off = _queued(db, text=AD2, sponsor='Widgetco')
    db.update_ad_pattern(off['id'], is_active=0)
    community = _queued(db, text='community ' + AD)
    db.update_ad_pattern(community['id'], source='community')
    parked = _queued(db, text='parked ' + AD)
    db.stamp_pattern_cleanup_reviewed(parked['id'], pattern_cleanup.INVALID_MARKER)
    new_pattern_cleanup_tick(db)
    for pattern in (off, community, parked):
        assert _row(db, pattern['id'])['cleanup_queued'] is None
    assert not {off['id'], community['id'], parked['id']} & set(start.call_args.kwargs['pattern_ids'])


def test_the_tick_returns_while_a_pass_waits_on_the_model(on):
    _queued(on)
    release, entered = threading.Event(), threading.Event()

    def blocking(**kwargs):
        entered.set()
        release.wait(10)
        return _reply(), None
    with patch.object(pattern_cleanup, 'resolve_route', return_value=ORIGINAL_ROUTE), \
            patch.object(pattern_cleanup, '_live_route', return_value=LIVE), \
            patch.object(pattern_cleanup, '_busy_slots', return_value=0), \
            patch.object(pattern_cleanup, 'llm_disabled', return_value=False), \
            patch.object(pattern_cleanup, 'ensure_cleanup_supported', return_value=ORIGINAL_ROUTE), \
            patch.object(pattern_cleanup, 'call_llm', blocking):
        started = time.monotonic()
        assert isinstance(new_pattern_cleanup_tick(on), int) and time.monotonic() - started < 2.0
        assert entered.wait(5)
        started = time.monotonic()
        assert new_pattern_cleanup_tick(on) is None and time.monotonic() - started < 2.0
        release.set()
        deadline = time.monotonic() + 10
        while pattern_cleanup.is_cleanup_running(on) and time.monotonic() < deadline:
            time.sleep(0.05)
    assert not pattern_cleanup.is_cleanup_running(on)


# Applying and leaving for approval

def test_a_small_trim_counts_in_a_new_patterns_run_and_not_in_a_normal_one(on, live_route):
    kept = AD + ' ' + AD2
    text = 'okay so ' + kept
    row = {'id': 1, 'text_template': text, 'sponsor': 'Acme', 'source': 'local'}
    raw = {'action': 'trim', 'text': kept, 'confidence': 0.9}
    assert validate_review(row, raw)['action'] == 'keep'
    assert validate_review(row, raw, trim_min_words=1)['action'] == 'trim'
    noop = {'action': 'trim', 'text': text, 'confidence': 0.9}
    assert validate_review(row, noop, trim_min_words=1)['action'] == 'keep'

    p = _queued(on, text=text)
    fake, _ = _fake_llm(_reply(action='trim', text=kept))
    assert _run(on, [p['id']], fake)['status'] == 'completed'
    assert _row(on, p['id'])['text_template'] == kept
    other = _queued(on, text=text, queued=False)
    _run(on, [other['id']], fake, trigger='manual')
    assert _row(on, other['id'])['text_template'] == text
    assert on.get_cleanup_suggestions(status='pending') == []


def test_a_trim_is_applied_marked_auto_and_undone(on, live_route):
    p = _queued(on)
    fake, _ = _fake_llm(_reply(action='trim', text=AD))
    _run(on, [p['id']], fake)
    after = _row(on, p['id'])
    assert after['text_template'] == AD and after['cleanup_queued'] is None
    approved = on.get_cleanup_suggestions(status='approved')
    assert len(approved) == 1 and approved[0]['applied']['auto'] is True and approved[0]['kind'] == 'trim'
    undo_suggestion(on, approved[0]['id'])
    assert _row(on, p['id'])['text_template'] == p['text_template']


def test_a_split_is_applied_children_inherit_and_undo_restores(on, live_route):
    p = _queued(on, text=AD + ' ' + AD2)
    pieces = [{'text': AD, 'sponsor': 'Acme'}, {'text': AD2, 'sponsor': 'Widgetco'}]
    fake, _ = _fake_llm(_reply(action='split', pieces=pieces))
    _run(on, [p['id']], fake)
    approved = on.get_cleanup_suggestions(status='approved')[0]
    assert approved['kind'] == 'split' and approved['applied']['auto'] is True
    children = [_row(on, i) for i in approved['applied']['new_pattern_ids']]
    assert len(children) == 2
    for child in children:
        assert child['podcast_id'] == 'example-podcast' and child['created_by'] == 'auto'
        assert child['is_active'] == 1 and child['cleanup_queued'] is None
    assert _row(on, p['id'])['is_active'] == 0
    undo_suggestion(on, approved['id'])
    assert _row(on, p['id'])['is_active'] == 1


@pytest.mark.parametrize('reply,kinds', [
    ({'action': 'trim', 'text': AD2, 'sponsor': 'Widgetco'}, ['trim']),
    ({'action': 'trim', 'text': AD, 'category': 'cross_promo'}, ['trim']),
    ({'action': 'trim', 'text': AD, 'contaminated': True, 'contamination_reason': 'two ads'}, ['flag']),
])
def test_a_verdict_that_needs_a_person_stays_pending(on, live_route, reply, kinds):
    p = _queued(on, text=LEAD + AD + ' ' + AD2 + TAIL)
    fake, _ = _fake_llm(_reply(**reply))
    _run(on, [p['id']], fake)
    assert _row(on, p['id'])['text_template'] == p['text_template']
    assert [s['kind'] for s in on.get_cleanup_suggestions(status='pending')] == kinds
    assert on.get_cleanup_suggestions(status='approved') == []
    assert _row(on, p['id'])['cleanup_queued'] is None


def test_a_sibling_suggestion_keeps_the_verdict_for_a_person(on, live_route):
    p = _queued(on)
    before = pattern_cleanup._before_snapshot(_row(on, p['id']))
    on.upsert_cleanup_suggestion(None, p['id'], 'category', 0.9, ['r'], {'category': 'cross_promo'}, before)
    fake, _ = _fake_llm(_reply(action='trim', text=AD))
    _run(on, [p['id']], fake)
    assert _row(on, p['id'])['text_template'] == p['text_template']
    assert on.get_cleanup_suggestions(status='approved') == []


def test_a_keep_stamps_reviewed_and_dequeues(on, live_route):
    p = _queued(on)
    fake, _ = _fake_llm(_reply())
    _run(on, [p['id']], fake)
    after = _row(on, p['id'])
    assert after['cleanup_queued'] is None
    assert after['cleanup_reviewed_hash'] == pattern_cleanup.review_hash(p['text_template'], 'Acme')


def test_a_failed_apply_does_not_abort_the_pass(on, live_route):
    first, second = _queued(on), _queued(on, text=AD2, sponsor='Widgetco')
    fake, _ = _fake_llm(_reply(action='trim', text=AD), _reply())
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
    p = _queued(on, queued=False)
    before = pattern_cleanup._before_snapshot(_row(on, p['id']))
    sid = on.upsert_cleanup_suggestion(None, p['id'], 'trim', 0.9, ['r'], {'text': AD}, before)
    assert 'auto' not in apply_suggestion(on, sid)['applied']


def test_one_info_line_per_applied_suggestion_and_one_summary(on, live_route, caplog):
    import logging
    p = _queued(on)
    fake, _ = _fake_llm(_reply(action='trim', text=AD))
    with caplog.at_level(logging.INFO, logger='podcast.pattern_cleanup'):
        _run(on, [p['id']], fake)
    lines = [r.getMessage() for r in caplog.records]
    assert sum('auto-applied trim' in line for line in lines) == 1
    assert sum('new-patterns pass' in line for line in lines) == 1


# Failures and retries

def test_a_call_error_keeps_the_patterns_queued_untouched_and_stops_the_pass(on, live_route):
    first, second = _queued(on), _queued(on, text=AD2, sponsor='Widgetco')
    fake, calls = _fake_llm(RuntimeError('boom'))
    summary = _run(on, [first['id'], second['id']], fake)
    assert len(calls) == 1 and summary['errors'] == 1
    for p in (first, second):
        row = _row(on, p['id'])
        assert row['cleanup_queued'] is not None and row['cleanup_reviewed_hash'] is None


def test_a_rate_limit_keeps_the_pattern_queued_untouched(on, live_route):
    p = _queued(on)
    fake, _ = _fake_llm(ProviderRateLimitedError('slow down', 30))
    assert _run(on, [p['id']], fake)['status'] == 'failed'
    row = _row(on, p['id'])
    assert row['cleanup_queued'] is not None and row['cleanup_reviewed_hash'] is None


@pytest.mark.parametrize('how', ['unusable answer', 'processing error'])
def test_a_failed_review_counts_like_any_run_until_the_pattern_is_parked(on, live_route, how):
    p = _queued(on)
    fake, _ = _fake_llm(_reply(confidence=0.1) if how == 'unusable answer' else _reply())
    error = (patch.object(pattern_cleanup, '_suggestions_for', side_effect=RuntimeError('bug'))
             if how == 'processing error' else nullcontext())
    stamps = []
    with error:
        for _ in range(3):
            _run(on, [p['id']], fake)
            stamps.append((_row(on, p['id'])['cleanup_reviewed_hash'], _row(on, p['id'])['cleanup_queued']))
        assert [(h, q is not None) for h, q in stamps[:2]] == [('invalid:1', True), ('invalid:2', True)]
        assert stamps[2][0] == pattern_cleanup.INVALID_MARKER
    with patch.object(pattern_cleanup, '_busy_slots', return_value=0), \
            patch.object(pattern_cleanup, '_new_patterns_backed_off', return_value=False), \
            patch.object(pattern_cleanup, 'llm_disabled', return_value=False), \
            patch.object(pattern_cleanup, 'ensure_cleanup_supported', return_value=ORIGINAL_ROUTE), \
            patch.object(pattern_cleanup, 'start_cleanup_run') as start:
        new_pattern_cleanup_tick(on)
    start.assert_not_called()
    assert _row(on, p['id'])['cleanup_queued'] is None


def test_the_pass_stops_when_an_episode_starts(on, live_route):
    first, second = _queued(on), _queued(on, text=AD2, sponsor='Widgetco')
    busy = iter([0, 1])
    fake, calls = _fake_llm(_reply())
    with patch.object(pattern_cleanup, '_busy_slots', side_effect=lambda: next(busy)):
        summary = _run(on, [first['id'], second['id']], fake)
    assert summary['status'] == 'completed' and summary['reviewed'] == 1 and len(calls) == 1
    assert _row(on, first['id'])['cleanup_queued'] is None
    assert _row(on, second['id'])['cleanup_queued'] is not None


def test_the_pass_stops_when_a_switch_is_turned_off(on, live_route):
    p = _queued(on)
    on.set_setting(SETTING, 'false')
    fake, calls = _fake_llm(_reply())
    _run(on, [p['id']], fake)
    assert calls == [] and _row(on, p['id'])['cleanup_queued'] is not None


def test_an_apply_deferred_by_an_episode_is_applied_on_the_next_pass_without_a_call(on, live_route):
    p = _queued(on)
    fake, calls = _fake_llm(_reply(action='trim', text=AD))
    busy = iter([0, 1])
    with patch.object(pattern_cleanup, '_busy_slots', side_effect=lambda: next(busy)):
        _run(on, [p['id']], fake)
    assert len(calls) == 1 and _row(on, p['id'])['text_template'] == p['text_template']
    assert _row(on, p['id'])['cleanup_queued'] is not None
    assert [s['kind'] for s in on.get_cleanup_suggestions(status='pending')] == ['trim']
    _run(on, [p['id']], fake)
    assert len(calls) == 1
    after = _row(on, p['id'])
    assert after['text_template'] == AD and after['cleanup_queued'] is None
    assert on.get_cleanup_suggestions(status='approved')[0]['applied']['auto'] is True


def test_a_weekly_runs_pending_trim_is_not_applied_by_the_new_patterns_pass(on, live_route):
    p = _queued(on)
    before = pattern_cleanup._before_snapshot(_row(on, p['id']))
    run_id = on.create_cleanup_run(forced=False, trigger='schedule')
    on.upsert_cleanup_suggestion(run_id, p['id'], 'trim', 0.9, ['r'], {'text': AD}, before)
    on.stamp_pattern_cleanup_reviewed(p['id'], pattern_cleanup.review_hash(p['text_template'], 'Acme'))
    fake, calls = _fake_llm(_reply())
    _run(on, [p['id']], fake)
    assert calls == [] and _row(on, p['id'])['text_template'] == p['text_template']
    assert _row(on, p['id'])['cleanup_queued'] is None
    assert [s['kind'] for s in on.get_cleanup_suggestions(status='pending')] == ['trim']


# Switching off empties the queue on the next tick

def _assert_cleared_by_the_next_tick(db, pattern_id):
    """Until the tick nothing starts and nothing new is queued; the tick then empties the queue."""
    assert pattern_cleanup.auto_review_can_run(db) is False
    with patch.object(pattern_cleanup, '_busy_slots', return_value=0), \
            patch.object(pattern_cleanup, 'llm_disabled', return_value=False), \
            patch.object(pattern_cleanup, 'start_cleanup_run') as start:
        assert new_pattern_cleanup_tick(db) is None
    start.assert_not_called()
    assert _row(db, pattern_id)['cleanup_queued'] is None and _queue_ids(db) == []


@pytest.mark.parametrize('key', [SETTING, SCHEDULE])
def test_switching_off_through_a_config_import_clears_the_queue_on_the_next_tick(temp_db, monkeypatch, key):
    import config_transfer
    monkeypatch.setattr(config_transfer, '_after_feed_commit', lambda *_args: [])
    temp_db.set_setting(SCHEDULE, 'true')
    temp_db.set_setting(SETTING, 'true')
    queued = _queued(temp_db)
    document = config_transfer.export_config(temp_db, '2.98.2')
    document['settings'][key] = False
    preview = config_transfer.build_preview(temp_db, document, 'global')
    config_transfer.apply_config(temp_db, document, 'global', None, preview['previewToken'])
    _assert_cleared_by_the_next_tick(temp_db, queued['id'])
    assert temp_db.get_setting_bool(SETTING, default=False) is (key == SCHEDULE)


def test_the_tick_writes_nothing_when_the_queue_is_already_empty(temp_db):
    with patch.object(temp_db, 'dequeue_cleanup_auto') as dequeue:
        assert new_pattern_cleanup_tick(temp_db) is None
    dequeue.assert_not_called()


# Isolation from episodes

def test_the_episode_path_never_touches_the_cleanup_locks():
    import re
    src = os.path.join(os.path.dirname(__file__), '..', '..', 'src')
    paths = [os.path.join(src, name) for name in ('processing_queue.py', 'text_pattern_matcher.py',
                                                  'pattern_service.py')]
    for folder in ('main_app', 'ad_detector'):
        for root, _dirs, files in os.walk(os.path.join(src, folder)):
            paths += [os.path.join(root, f) for f in files if f.endswith('.py')]
    pattern = re.compile(r"LOCK_FILENAME|GATE_FILENAME|_lock_gate|_try_run_lock|is_cleanup_running"
                         r"|\.pattern_cleanup\.lock|start_cleanup_run|run_cleanup\(db")
    for path in paths:
        if path.endswith(os.path.join('main_app', 'background.py')):
            continue
        with open(path) as handle:
            assert not pattern.search(handle.read()), path


def test_a_held_run_lock_blocks_neither_admission_nor_the_marker_write(temp_db):
    import fcntl
    from processing_queue import ProcessingQueue
    handles = [open(os.path.join(str(temp_db.data_dir), name), 'w')
               for name in (pattern_cleanup.LOCK_FILENAME, pattern_cleanup.GATE_FILENAME)]
    try:
        for handle in handles:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        started = time.monotonic()
        assert ProcessingQueue().slot_count() == 0
        _learn(_learn_matcher(), queue_cleanup=True)
        assert time.monotonic() - started < 2.0
    finally:
        for handle in handles:
            handle.close()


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
            patch.object(pattern_cleanup, 'word_timed_spans', return_value=[(0.0, 30.0)]), \
            patch.object(pattern_cleanup, 'rebuild_pattern_audio', rebuild):
        pattern_cleanup.run_cleanup(on, trigger=NEW_PATTERNS_TRIGGER, pattern_ids=[p['id']])
    assert seen == {'call': False, 'audio': False}


def test_the_pass_call_has_a_capped_timeout_no_retries_and_a_normal_run_keeps_both(on, live_route):
    slow = LiveRoute(route=None, provider='anthropic', credential_slot='primary',
                     model='test-model', timeout=600.0, max_retries=2)
    p, other = _queued(on), _queued(on, text=AD2, sponsor='Widgetco', queued=False)
    fake, calls = _fake_llm(_reply())
    with patch.object(pattern_cleanup, '_live_route', return_value=slow):
        _run(on, [p['id']], fake)
        _run(on, [other['id']], fake, trigger='manual')
    assert (calls[0]['llm_timeout'], calls[0]['max_retries']) == (pattern_cleanup.NEW_PATTERNS_CALL_TIMEOUT, 0)
    assert pattern_cleanup.NEW_PATTERNS_CALL_TIMEOUT == 60.0
    assert (calls[1]['llm_timeout'], calls[1]['max_retries']) == (600.0, 2)


# call_llm never lets a cleanup call reach failover or the 429 streak

def _outage():
    import httpx
    import openai
    return openai.APIConnectionError(request=httpx.Request('POST', 'http://example.com'))


def _cleanup_call(client, phase='pattern_cleanup', **overrides):
    kwargs = dict(llm_client=client, model='test-model', system_prompt='s', prompt='p', llm_timeout=1.0,
                  max_retries=0, max_tokens=10, slug=None, episode_id=None, call_label='t',
                  phase_key=phase, provider='anthropic', credential_slot='primary')
    kwargs.update(overrides)
    return llm_call.call_llm(**kwargs)


@pytest.fixture
def failing_client():
    client = MagicMock()
    client.create_message.side_effect = _outage()
    with patch.object(failover, 'is_configured', return_value=True), \
            patch.object(failover, 'trigger', return_value=True) as trigger, \
            patch.object(llm_call, '_sleep_before_retry', return_value=True), \
            patch.object(llm_call, '_end_rate_limit_streak') as streak, \
            patch.object(llm_call, '_ledger_call_once',
                         side_effect=lambda c, kw, m, **k: c.create_message(**kw)):
        yield client, trigger, streak


def test_a_failed_cleanup_call_never_triggers_failover_and_a_detection_call_does(failing_client):
    client, trigger, _ = failing_client
    assert _cleanup_call(client)[0] is None
    trigger.assert_not_called()
    _cleanup_call(client, phase='detection')
    trigger.assert_called_once()


def test_a_cleanup_call_never_touches_the_rate_limit_streak(failing_client):
    client, _, streak = failing_client
    client.create_message.side_effect = None
    client.create_message.return_value = {'content': 'ok'}
    _cleanup_call(client)
    streak.assert_not_called()
    _cleanup_call(client, phase='detection')
    streak.assert_called_once()


def test_scheduled_cleanup_still_retries_and_the_new_pass_dispatches_once(failing_client):
    client, trigger, _ = failing_client
    _cleanup_call(client, max_retries=2)
    assert client.create_message.call_count > 1
    trigger.assert_not_called()
    client.create_message.reset_mock()
    _cleanup_call(client, max_retries=0)
    assert client.create_message.call_count == 1


@pytest.mark.parametrize('review', ['pattern', 'sponsor'])
def test_scheduled_pattern_and_sponsor_reviews_fail_without_failover(on, failing_client, review):
    client, trigger, streak = failing_client
    db = on
    pattern = _queued(db, queued=False)
    sponsor = {'id': 1, 'name': 'Acme', 'aliases': '[]'}
    with patch.object(pattern_cleanup, 'client_for_route', return_value=client), \
            patch.object(pattern_cleanup.sponsor_cleanup, 'build_prompt', return_value='p'):
        with pytest.raises(pattern_cleanup.PatternCleanupCallError):
            if review == 'pattern':
                pattern_cleanup.review_pattern(pattern, None, live=LIVE, system_prompt='s')
            else:
                pattern_cleanup.review_sponsor(db, sponsor, live=LIVE, claimed=set())
    trigger.assert_not_called()
    streak.assert_not_called()


# A queued pattern never waits for good

def test_nothing_is_queued_while_the_review_cannot_run(tick_ready):
    db, _start = tick_ready
    db.dequeue_cleanup_auto()
    for off in (patch.object(pattern_cleanup, 'llm_disabled', return_value=True),
                patch.object(pattern_cleanup, 'ensure_cleanup_supported',
                             side_effect=pattern_cleanup.UnsupportedCleanupRouteError('no'))):
        with off:
            assert pattern_cleanup.auto_review_can_run(db) is False


def test_a_queue_marker_is_the_time_the_pattern_was_queued_and_its_dividers_are_recorded():
    matcher = _learn_matcher()
    before = int(time.time())
    _learn(matcher, queue_cleanup=True)
    kwargs = matcher.db.create_ad_pattern.call_args.kwargs
    assert before <= kwargs['cleanup_queued'] <= int(time.time()) and kwargs['cleanup_hard_times'] == '[]'


def test_a_pattern_waiting_longer_than_the_limit_is_released_unreviewed_even_while_an_episode_runs(tick_ready, caplog):
    import logging
    db, start = tick_ready
    old = _queued(db, text=AD2, sponsor='Widgetco')
    _age(db, old['id'], pattern_cleanup.NEW_PATTERN_MAX_WAIT_S + 60)
    with patch.object(pattern_cleanup, '_busy_slots', return_value=1), \
            caplog.at_level(logging.WARNING, logger='podcast.pattern_cleanup'):
        assert new_pattern_cleanup_tick(db) is None
    start.assert_not_called()
    assert _row(db, old['id'])['cleanup_queued'] is None and _queue_ids(db) != []
    assert any('released' in r.getMessage() and '1 new patterns' in r.getMessage() for r in caplog.records)
    assert old['id'] in {p['id'] for p in db.get_ad_patterns(for_matching=True)}


def test_a_legacy_marker_of_one_reads_as_long_expired(tick_ready):
    db, _start = tick_ready
    legacy = _queued(db, text=AD2, sponsor='Widgetco')
    db.get_connection().execute("UPDATE ad_patterns SET cleanup_queued = 1 WHERE id = ?", (legacy['id'],))
    db.get_connection().commit()
    new_pattern_cleanup_tick(db)
    assert _row(db, legacy['id'])['cleanup_queued'] is None


def test_a_persistent_call_failure_is_released_after_the_limit(on, live_route):
    p = _queued(on)
    fake, _ = _fake_llm(RuntimeError('bad key'))
    _run(on, [p['id']], fake)
    assert _row(on, p['id'])['cleanup_queued'] is not None
    _age(on, p['id'], pattern_cleanup.NEW_PATTERN_MAX_WAIT_S + 60)
    with patch.object(pattern_cleanup, '_new_patterns_backed_off', return_value=True):
        new_pattern_cleanup_tick(on)
    assert _row(on, p['id'])['cleanup_queued'] is None
