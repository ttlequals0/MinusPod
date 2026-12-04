"""Review at birth: each learned pattern candidate goes through Pattern Cleanup's review before it is stored.

See docs/specs/2026-12-03-pattern-review-at-birth-design.md.
"""
import json
import logging
import os
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..', 'src'))

import llm_client  # noqa: E402
import pattern_birth_review  # noqa: E402
import pattern_cleanup  # noqa: E402
from cancel import ProcessingCancelled, ProcessingOwnershipLost  # noqa: E402
from llm_client import ProviderRateLimitedError  # noqa: E402
from llm_route import LiveRoute, Route  # noqa: E402
from pattern_cleanup_hash import review_hash  # noqa: E402
from tests.unit.bundled_read_fixture import _segment  # noqa: E402
from tests.unit.provider_error_fakes import FakeProviderError  # noqa: E402
from text_pattern_matcher import TextPatternMatcher  # noqa: E402

LIVE = LiveRoute(route=None, provider='anthropic', credential_slot='primary',
                 model='test-model', timeout=30.0, max_retries=0)
ROUTE = Route(phase='pattern_cleanup', provider_key='anthropic', model_id='test-model',
              base_url=None, slot='primary', credential_slot='primary', account_id=None)
SLUG, EPISODE = 'example-podcast', 'a1b2c3d4e5f6'

HOST_BEFORE = _segment((80.0, 100.0, 'We talked about budgets and saving money for most of the hour today.'))
HOST_AFTER = _segment((130.0, 150.0, 'Okay we are back with the rest of the show today.'))
LEAD = 'Anyway, sure.'
READ = ('Ledgerly keeps every invoice and receipt in one tidy place. '
        'Ledgerly sends the reminders so you never chase a payment. '
        'Start free today at ledgerly dot com.')
# A two-word host lead-in opens the span: cleanup's 5-word floor would turn its trim into keep.
LED = [HOST_BEFORE,
       _segment((100.0, 101.0, LEAD),
                (101.0, 110.0, 'Ledgerly keeps every invoice and receipt in one tidy place.')),
       _segment((110.0, 120.0, 'Ledgerly sends the reminders so you never chase a payment.')),
       _segment((120.0, 130.0, 'Start free today at ledgerly dot com.')),
       HOST_AFTER]

READ_A = ('Ledgerly keeps every invoice and receipt in one tidy place. '
          'Ledgerly sends the reminders so you never chase a payment.')
READ_B = ('Globex Foods brings fresh dinners to your door every week. '
          'Globex Foods recipes take twenty minutes or less to make. '
          'Order Globex Foods tonight and skip the grocery run.')
# Two advertisers back to back; Globex Foods is not in the registry, so nothing splits the span.
PAIR = [_segment((200.0, 210.0, 'Ledgerly keeps every invoice and receipt in one tidy place.')),
        _segment((210.0, 220.0, 'Ledgerly sends the reminders so you never chase a payment.')),
        _segment((220.0, 230.0, 'Globex Foods brings fresh dinners to your door every week.')),
        _segment((230.0, 240.0, 'Globex Foods recipes take twenty minutes or less to make.')),
        _segment((240.0, 250.0, 'Order Globex Foods tonight and skip the grocery run.'))]


def _reply(**body):
    base = {'action': 'keep', 'text': None, 'sponsor': None, 'pieces': [],
            'contaminated': False, 'contamination_reason': None, 'confidence': 0.9,
            'reasons': ['looks clean']}
    base.update(body)
    return SimpleNamespace(content=json.dumps(base))


def _fake_llm(*replies):
    calls = []
    queue = list(replies)

    def fake(**kwargs):
        calls.append(kwargs)
        item = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(item, Exception):
            return None, item
        return item, None
    return fake, calls


@pytest.fixture
def matcher(temp_db, monkeypatch):
    temp_db.create_podcast(SLUG, 'https://example.com/feed.xml', title='Example Podcast')
    temp_db.create_known_sponsor('Ledgerly', [])
    monkeypatch.setattr(llm_client, 'get_effective_provider', lambda: 'anthropic')
    monkeypatch.setattr(pattern_birth_review, 'resolve_route', lambda phase: ROUTE)
    monkeypatch.setattr(pattern_birth_review, 'live_route_from', lambda route: LIVE)
    return TextPatternMatcher(db=temp_db)


@pytest.fixture
def review_on(temp_db):
    temp_db.set_setting('pattern_review_at_birth_enabled', 'true', is_default=False)


def _llm(monkeypatch, *replies):
    fake, calls = _fake_llm(*replies)
    monkeypatch.setattr(pattern_cleanup, 'call_llm', fake)
    return calls


def _learn(matcher, segments, start, end, sponsor='Ledgerly', ad=None, llm_review=True):
    return matcher.create_patterns_from_ad(
        segments=segments, start=start, end=end, sponsor=sponsor, podcast_id=SLUG,
        episode_id=EPISODE, ad=ad or {'start': start, 'end': end}, llm_review=llm_review)


def _row(db, pattern_id):
    """The stored row with its sponsor name, as stamp_reviewed hashes it (no category key when unset)."""
    return db.get_ad_pattern_by_id(pattern_id)


def _patterns(db):
    return {p['id']: p for p in db.get_ad_patterns(podcast_id=SLUG)}


def test_off_makes_no_call_and_learns_as_today(matcher, temp_db, monkeypatch):
    calls = _llm(monkeypatch, _reply(action='trim', text=READ))
    created = _learn(matcher, LED, 100.0, 130.0)
    assert calls == []
    assert [(c['start'], c['end']) for c in created] == [(100.0, 130.0)]
    assert _patterns(temp_db)[created[0]['id']]['text_template'] == f'{LEAD} {READ}'


def test_provider_none_counts_as_off(matcher, temp_db, review_on, monkeypatch):
    monkeypatch.setattr(llm_client, 'get_effective_provider', lambda: 'none')
    calls = _llm(monkeypatch, _reply(action='trim', text=READ))
    created = _learn(matcher, LED, 100.0, 130.0)
    assert calls == []
    assert [(c['start'], c['end']) for c in created] == [(100.0, 130.0)]


def test_a_system_one_cleanup_route_counts_as_off(matcher, temp_db, review_on, monkeypatch):
    def unsupported(db, route=None):
        raise pattern_cleanup.UnsupportedCleanupRouteError('System One')
    monkeypatch.setattr(pattern_birth_review, 'ensure_cleanup_supported', unsupported)
    calls = _llm(monkeypatch, _reply(action='trim', text=READ))
    assert [(c['start'], c['end']) for c in _learn(matcher, LED, 100.0, 130.0)] == [(100.0, 130.0)]
    assert calls == []


def test_a_request_handler_never_calls_the_model_even_when_on(matcher, temp_db, review_on, monkeypatch):
    calls = _llm(monkeypatch, _reply(action='trim', text=READ))
    matcher.create_patterns_from_ad(
        segments=LED, start=100.0, end=130.0, sponsor='Ledgerly', podcast_id=SLUG,
        episode_id=EPISODE, ad={'start': 100.0, 'end': 130.0})
    assert calls == []


def test_keep_learns_the_candidate_and_stamps_it_reviewed(matcher, temp_db, review_on, monkeypatch):
    calls = _llm(monkeypatch, _reply())
    created = _learn(matcher, LED, 100.0, 130.0)
    assert [(c['start'], c['end']) for c in created] == [(100.0, 130.0)]
    pattern = _row(temp_db, created[0]['id'])
    assert pattern['text_template'] == f'{LEAD} {READ}'
    assert pattern['cleanup_reviewed_hash'] == review_hash(
        pattern['text_template'], pattern['sponsor'], pattern.get('category'))
    assert pattern_cleanup.select_candidates(temp_db, force=False, batch_size=10) == []
    call, = calls
    assert call['phase_key'] == 'pattern_review_at_birth' and call['route_phase'] == 'pattern_cleanup'
    assert call['episode_id'] == EPISODE and call['slug'] == SLUG
    assert call['model'] == 'test-model'
    # Cleanup's prompt, with the candidate marked inside its transcript context.
    assert call['system_prompt'] == pattern_cleanup.cleanup_system_prompt(temp_db)
    assert f'[[{LEAD} {READ}]]' in call['prompt']
    assert 'budgets and saving money' in call['prompt'] and 'rest of the show' in call['prompt']


def test_a_two_word_lead_in_is_trimmed_with_times_from_its_words(matcher, temp_db, review_on, monkeypatch):
    _llm(monkeypatch, _reply(action='trim', text=READ))
    created = _learn(matcher, LED, 100.0, 130.0)
    assert [(c['start'], c['end']) for c in created] == [(101.0, 130.0)]
    pattern = _row(temp_db, created[0]['id'])
    assert pattern['text_template'] == READ
    assert pattern['avg_duration'] == pytest.approx(29.0)
    assert pattern['cleanup_reviewed_hash'] == review_hash(READ, 'Ledgerly', pattern.get('category'))


def test_two_advertisers_split_into_two_patterns_with_their_own_spans(matcher, temp_db, review_on,
                                                                      monkeypatch):
    calls = _llm(monkeypatch, _reply(action='split', pieces=[
        {'text': READ_A, 'sponsor': 'Ledgerly'}, {'text': READ_B, 'sponsor': 'Globex Foods'}]))
    created = _learn(matcher, PAIR, 200.0, 250.0)
    assert len(calls) == 1
    assert [(c['start'], c['end']) for c in created] == [(200.0, 220.0), (220.0, 250.0)]
    patterns = _patterns(temp_db)
    assert [(patterns[c['id']]['sponsor'], patterns[c['id']]['text_template']) for c in created] == [
        ('Ledgerly', READ_A), ('Globex Foods', READ_B)]
    assert [patterns[c['id']]['avg_duration'] for c in created] == [pytest.approx(20.0), pytest.approx(30.0)]


def test_without_review_the_two_advertisers_become_one_pattern(matcher, temp_db):
    created = _learn(matcher, PAIR, 200.0, 250.0, llm_review=False)
    assert [(c['start'], c['end']) for c in created] == [(200.0, 250.0)]


def test_retire_contaminated_keep_learns_nothing(matcher, temp_db, review_on, monkeypatch, caplog):
    _llm(monkeypatch, _reply(contaminated=True, contamination_reason='host discussion, not an ad'))
    with caplog.at_level(logging.INFO):
        assert _learn(matcher, LED, 100.0, 130.0) == []
    assert _patterns(temp_db) == {}
    assert 'host discussion, not an ad' in caplog.text


def test_an_unlocatable_piece_learns_nothing(matcher, temp_db, review_on, monkeypatch):
    _llm(monkeypatch, _reply(action='split', pieces=[
        {'text': READ_A, 'sponsor': 'Ledgerly'},
        {'text': 'Globex Foods has the cheapest groceries in the whole country right now.',
         'sponsor': 'Globex Foods'}]))
    assert _learn(matcher, PAIR, 200.0, 250.0) == []
    assert _patterns(temp_db) == {}


def test_low_confidence_learns_nothing(matcher, temp_db, review_on, monkeypatch):
    _llm(monkeypatch, _reply(confidence=0.3))
    assert _learn(matcher, LED, 100.0, 130.0) == []


def test_a_piece_crossing_a_measured_cut_is_declined_alone(matcher, temp_db, review_on, monkeypatch, caplog):
    # The DAI cut at 210 s sits inside the model's first piece.
    ad = {'start': 200.0, 'end': 250.0,
          'dai_core_spans': [{'start': 200.0, 'end': 210.0}, {'start': 210.0, 'end': 250.0}]}
    _llm(monkeypatch, _reply(action='split', pieces=[
        {'text': READ_A, 'sponsor': 'Ledgerly'}, {'text': READ_B, 'sponsor': 'Globex Foods'}]))
    with caplog.at_level(logging.INFO):
        created = _learn(matcher, PAIR, 200.0, 250.0, ad=ad)
    assert [(c['start'], c['end']) for c in created] == [(220.0, 250.0)]
    assert 'crosses a recorded divider at 210.0s' in caplog.text


def test_a_piece_edge_inside_untimed_speech_is_declined(matcher, temp_db, review_on, monkeypatch, caplog):
    untimed = [{'start': 100.0, 'end': 110.0,
                'text': f'{LEAD} Ledgerly keeps every invoice and receipt in one tidy place.'},
               {'start': 110.0, 'end': 120.0,
                'text': 'Ledgerly sends the reminders so you never chase a payment.'},
               {'start': 120.0, 'end': 130.0, 'text': 'Start free today at ledgerly dot com.'}]
    _llm(monkeypatch, _reply(action='trim', text=READ))
    with caplog.at_level(logging.INFO):
        assert _learn(matcher, untimed, 100.0, 130.0) == []
    assert "an edge splits a word, or an untimed segment's words" in caplog.text


@pytest.mark.parametrize('error', [
    RuntimeError('connection reset'),
    ProviderRateLimitedError('slow down', 30.0),
])
def test_a_failed_or_rate_limited_call_learns_nothing_and_never_raises(
        matcher, temp_db, review_on, monkeypatch, caplog, error):
    _llm(monkeypatch, error)
    with caplog.at_level(logging.INFO):
        assert _learn(matcher, LED, 100.0, 130.0) == []
    assert _patterns(temp_db) == {}
    assert 'review at birth declined it' in caplog.text


def test_an_exception_inside_the_call_never_raises(matcher, temp_db, review_on, monkeypatch):
    def boom(**kwargs):
        raise ValueError('System One model does not support the pattern_cleanup phase')
    monkeypatch.setattr(pattern_cleanup, 'call_llm', boom)
    assert _learn(matcher, LED, 100.0, 130.0) == []


def test_an_unresolvable_cleanup_route_learns_nothing(matcher, temp_db, review_on, monkeypatch):
    def missing(phase):
        raise RuntimeError('pattern_cleanup_model is not configured')
    monkeypatch.setattr(pattern_birth_review, 'resolve_route', missing)
    monkeypatch.setattr(pattern_birth_review, 'ensure_cleanup_supported', lambda db, route=None: route)
    calls = _llm(monkeypatch, _reply())
    assert _learn(matcher, LED, 100.0, 130.0) == []
    assert calls == []


def test_a_candidate_too_short_to_learn_is_not_reviewed(matcher, temp_db, review_on, monkeypatch):
    calls = _llm(monkeypatch, _reply())
    short = [_segment((100.0, 110.0, 'Ledgerly keeps every invoice and receipt in one tidy place, Ledgerly.'))]
    assert _learn(matcher, short, 100.0, 110.0) == []
    assert calls == []


def test_piece_times_come_from_the_units_a_piece_starts_and_ends_on():
    from text_pattern_matcher import _piece_times, _unit_offsets
    units = [{'start': 1.0, 'end': 2.0, 'text': 'Anyway,'},
             {'start': 2.0, 'end': 9.0, 'text': ' Acme makes widgets. '},
             {'start': 9.0, 'end': 9.5, 'text': 'Thanks.'}]
    text = 'Anyway,  Acme makes widgets. Thanks.'
    offsets = _unit_offsets(units, text)
    assert offsets is not None
    assert _piece_times(offsets, text, text.index('Acme'), len(text)) == (2.0, 9.5)
    # An edge inside the untimed middle unit has no time of its own.
    assert _piece_times(offsets, text, text.index('makes'), len(text)) is None
    # Leaving off the closing punctuation of a unit keeps its time.
    assert _piece_times(offsets, text, 0, len(text) - 1) == (1.0, 9.5)
    assert _piece_times(offsets, text, 0, text.index('Thanks') + 3) is None
    assert _unit_offsets(units, 'Anyway, Acme makes gadgets. Thanks.') is None


# The reviewer names one sentence's wider brand; the recorded sponsor is read in all three.
VARIANT = [HOST_BEFORE,
           _segment((100.0, 110.0, 'Ledgerly Business keeps every invoice and receipt in one tidy place.')),
           _segment((110.0, 120.0, 'Ledgerly sends the reminders so you never chase a payment.')),
           _segment((120.0, 130.0, 'Start free today at ledgerly dot com.')),
           HOST_AFTER]


def test_a_reviewer_rename_to_a_variant_keeps_the_recorded_sponsor(matcher, temp_db, review_on, monkeypatch):
    _llm(monkeypatch, _reply(action='rename', sponsor='Ledgerly Business'))
    created = _learn(matcher, VARIANT, 100.0, 130.0)
    assert [(c['start'], c['end']) for c in created] == [(100.0, 130.0)]
    pattern = _row(temp_db, created[0]['id'])
    assert pattern['sponsor'] == 'Ledgerly'
    # Not stamped: scheduled cleanup still offers the rename for approval.
    assert pattern['cleanup_reviewed_hash'] is None


# Ledgerly is named once and Globex Foods three times: the name-count gate declines it under Ledgerly.
NAMED_ONCE = [HOST_BEFORE,
              _segment((100.0, 110.0, 'Ledgerly asked us to mention that Globex Foods brings dinners weekly.')),
              _segment((110.0, 120.0, 'Globex Foods recipes take twenty minutes or less to make at home.')),
              _segment((120.0, 130.0, 'Order Globex Foods tonight and skip the grocery run entirely.')),
              HOST_AFTER]


@pytest.mark.parametrize('action', ['rename', 'keep'])
def test_a_reviewer_name_never_lets_a_declined_candidate_through(matcher, temp_db, review_on, monkeypatch,
                                                                 action):
    assert _learn(matcher, NAMED_ONCE, 100.0, 130.0, llm_review=False) == []
    _llm(monkeypatch, _reply(action=action, sponsor='Globex Foods'))
    assert _learn(matcher, NAMED_ONCE, 100.0, 130.0) == []
    assert _patterns(temp_db) == {}


def test_a_split_piece_name_that_is_a_prefix_of_a_known_sponsor_is_not_used(matcher, temp_db, review_on,
                                                                           monkeypatch):
    temp_db.create_known_sponsor('Globex Foods Direct', [])
    _llm(monkeypatch, _reply(action='split', pieces=[
        {'text': READ_A, 'sponsor': 'Ledgerly'}, {'text': READ_B, 'sponsor': 'Globex Foods'}]))
    created = _learn(matcher, PAIR, 200.0, 250.0)
    # The Globex Foods piece falls back to the recorded sponsor, which it never names.
    assert [_row(temp_db, c['id'])['sponsor'] for c in created] == ['Ledgerly']


def test_a_split_piece_for_another_advertiser_takes_the_reviewers_name(matcher, temp_db, review_on, monkeypatch):
    pair = [_segment((200.0, 210.0, 'Ledgerly Business keeps every invoice and receipt in one tidy place.')),
            *PAIR[1:]]
    read_a = READ_A.replace('Ledgerly keeps', 'Ledgerly Business keeps')
    _llm(monkeypatch, _reply(action='split', pieces=[
        {'text': read_a, 'sponsor': 'Ledgerly Business'}, {'text': READ_B, 'sponsor': 'Globex Foods'}]))
    created = _learn(matcher, pair, 200.0, 250.0)
    assert [_row(temp_db, c['id'])['sponsor'] for c in created] == ['Ledgerly', 'Globex Foods']


def test_a_split_piece_under_the_reviewers_name_still_meets_the_gates(matcher, temp_db, review_on, monkeypatch):
    once = [*PAIR[:2],
            _segment((220.0, 238.0, 'Globex Foods brings fresh dinners to your door every single week.')),
            _segment((238.0, 250.0, 'Fresh dinners, twenty minute recipes, and no grocery run at all.'))]
    _llm(monkeypatch, _reply(action='split', pieces=[
        {'text': READ_A, 'sponsor': 'Ledgerly'},
        {'text': 'Globex Foods brings fresh dinners to your door every single week. '
                 'Fresh dinners, twenty minute recipes, and no grocery run at all.',
         'sponsor': 'Globex Foods'}]))
    created = _learn(matcher, once, 200.0, 250.0)
    # Globex Foods is read once: the name-count gate declines its piece, as it would without review.
    assert [_row(temp_db, c['id'])['sponsor'] for c in created] == ['Ledgerly']


@pytest.mark.parametrize(('proposed', 'text', 'chosen'), [
    ('Ledgerlee', 'Ledgerly keeps invoices. Ledgerly sends reminders.', 'Ledgerly'),
    ('Ledgerly Business', 'Ledgerly Business keeps invoices. Ledgerly sends reminders.', 'Ledgerly'),
    ('Globex Foods', 'Globex Foods brings dinners. Order Globex Foods tonight.', 'Globex Foods'),
    (None, 'Ledgerly keeps invoices.', 'Ledgerly'),
    # An unknown short word stays blocked even where the piece writes its own domain.
    ('Brixo', 'Brixo plans trips. Book at brixo.se. Brixo, travel made easy.', 'Ledgerly'),
])
def test_piece_sponsor_prefers_the_better_read_name_with_ties_to_the_recorded_one(
        matcher, temp_db, review_on, proposed, text, chosen):
    reviewer = pattern_birth_review.birth_reviewer(temp_db, podcast_id=SLUG, episode_id=EPISODE,
                                                   sponsors=matcher._registry())
    assert pattern_birth_review.piece_sponsor(reviewer, 'Ledgerly', proposed, text) == chosen


def _learn_as(matcher, segments, start, end, category, ad=None):
    return matcher.create_patterns_from_ad(
        segments=segments, start=start, end=end, sponsor='Ledgerly', podcast_id=SLUG,
        episode_id=EPISODE, category=category, ad=ad or {'start': start, 'end': end}, llm_review=True)


def test_a_reviewer_category_never_replaces_the_recorded_one(matcher, temp_db, review_on, monkeypatch):
    # The category picks the feed's action, so a correction here could turn a kept read into a cut one.
    _llm(monkeypatch, _reply(category='sponsor'))
    created = _learn_as(matcher, LED, 100.0, 130.0, 'self_promo')
    pattern = _row(temp_db, created[0]['id'])
    assert pattern['category'] == 'self_promo'
    # Not stamped: scheduled cleanup still offers the correction for approval.
    assert pattern['cleanup_reviewed_hash'] is None


def test_a_split_piece_category_never_replaces_the_recorded_one(matcher, temp_db, review_on, monkeypatch):
    _llm(monkeypatch, _reply(action='split', pieces=[
        {'text': READ_A, 'sponsor': 'Ledgerly', 'category': 'sponsor'},
        {'text': READ_B, 'sponsor': 'Globex Foods'}]))
    created = _learn_as(matcher, PAIR, 200.0, 250.0, 'self_promo')
    assert [_row(temp_db, c['id'])['category'] for c in created] == ['self_promo', 'self_promo']


@pytest.mark.parametrize('reply', [
    _reply(action='trim', text=READ, contaminated=True, contamination_reason='host talk'),
    _reply(action='split', contaminated=True, contamination_reason='host talk', pieces=[
        {'text': READ_A, 'sponsor': 'Ledgerly'}, {'text': READ_B, 'sponsor': 'Globex Foods'}]),
], ids=['trim', 'split'])
def test_a_contaminated_trim_or_split_learns_nothing(matcher, temp_db, review_on, monkeypatch, reply):
    _llm(monkeypatch, reply)
    segments, start, end = (LED, 100.0, 130.0) if 'trim' in reply.content else (PAIR, 200.0, 250.0)
    assert _learn(matcher, segments, start, end) == []
    assert _patterns(temp_db) == {}


@pytest.fixture
def run():
    import run_context
    ctx = run_context.begin(SLUG, EPISODE, run_id='run-1')
    yield ctx
    run_context.end(ctx)


def test_after_a_failed_call_the_rest_of_the_run_is_declined_without_calling(
        matcher, temp_db, review_on, monkeypatch, run, caplog):
    calls = _llm(monkeypatch, RuntimeError('connection reset'))
    with caplog.at_level(logging.INFO):
        assert _learn(matcher, LED, 100.0, 130.0) == []
        assert _learn(matcher, PAIR, 200.0, 250.0) == []
    assert len(calls) == 1
    assert 'an earlier review call in this run failed' in caplog.text


def test_a_new_run_calls_again(matcher, temp_db, review_on, monkeypatch):
    import run_context
    calls = _llm(monkeypatch, ProviderRateLimitedError('slow down', 30.0), _reply())
    for _ in range(2):
        ctx = run_context.begin(SLUG, EPISODE, run_id='run')
        try:
            _learn(matcher, LED, 100.0, 130.0)
        finally:
            run_context.end(ctx)
    assert len(calls) == 2


@pytest.fixture
def no_retry_wait(monkeypatch):
    from utils import llm_call
    sleeps = []
    monkeypatch.setattr(llm_call.time, 'sleep', sleeps.append)
    monkeypatch.setattr(llm_call, '_sleep_before_retry', lambda delay: sleeps.append(delay) or True)
    return sleeps


class _FailingClient:
    def __init__(self, error):
        self.error = error
        self.calls = []

    def messages_create(self, **kwargs):
        self.calls.append(kwargs)
        raise self.error


@pytest.mark.parametrize('error', [
    FakeProviderError('503 unavailable', status_code=503),
    FakeProviderError('429 rate limit hit', status_code=429),
], ids=['503', '429'])
def test_a_failing_review_call_dispatches_once_with_a_bounded_timeout(
        matcher, temp_db, review_on, monkeypatch, no_retry_wait, error):
    monkeypatch.setattr(pattern_birth_review, 'live_route_from', lambda route: LiveRoute(
        route=None, provider='anthropic', credential_slot='primary', model='test-model',
        timeout=600.0, max_retries=3))
    client = _FailingClient(error)
    monkeypatch.setattr(pattern_cleanup, 'client_for_route', lambda route: client)
    assert _learn(matcher, LED, 100.0, 130.0) == []
    assert len(client.calls) == 1
    assert no_retry_wait == []
    assert client.calls[0]['timeout'] == pattern_birth_review.TIMEOUT_SECONDS


def test_a_rate_limited_review_holds_the_queue(matcher, temp_db, review_on, monkeypatch):
    from rate_limit_hold import get_active_hold
    temp_db.set_setting('rate_limit_hold_enabled', 'true')
    _llm(monkeypatch, ProviderRateLimitedError('slow down', 600.0))
    assert _learn(matcher, LED, 100.0, 130.0) == []
    assert get_active_hold(temp_db, 'anthropic', 'primary')[0] is not None


def test_an_answer_that_is_not_json_stops_the_run(matcher, temp_db, review_on, monkeypatch, run):
    calls = _llm(monkeypatch, SimpleNamespace(content='I think this is a clean ad read.'))
    assert _learn(matcher, LED, 100.0, 130.0) == []
    assert _learn(matcher, PAIR, 200.0, 250.0) == []
    assert len(calls) == 1


@pytest.mark.parametrize('error', [ProcessingCancelled('cancelled'), ProcessingOwnershipLost('reclaimed')],
                         ids=['cancelled', 'ownership-lost'])
@pytest.mark.parametrize('raised', [True, False], ids=['raised', 'returned'])
def test_a_cancel_during_the_review_is_not_swallowed(matcher, temp_db, review_on, monkeypatch, error, raised):
    def fake(**kwargs):
        if raised:
            raise error
        return None, error
    monkeypatch.setattr(pattern_cleanup, 'call_llm', fake)
    with pytest.raises(type(error)):
        _learn(matcher, LED, 100.0, 130.0)


# A 150 s span with one read in its middle: over the 120 s ceiling, and no divider splits it.
LONG = [_segment((100.0, 140.0, 'We spent the first part of the hour on budgets and on saving money.')),
        _segment((140.0, 180.0, 'Then we talked about the housing market and what rates might do next.')),
        _segment((180.0, 190.0, 'Ledgerly keeps every invoice and receipt in one tidy place.')),
        _segment((190.0, 200.0, 'Ledgerly sends the reminders so you never chase a payment.')),
        _segment((200.0, 210.0, 'Start free today at ledgerly dot com.')),
        _segment((210.0, 250.0, 'Back to the show, where we take your questions about retirement.'))]


def test_a_candidate_the_gates_decline_whole_is_not_rescued_by_a_trim(matcher, temp_db, review_on,
                                                                      monkeypatch):
    assert _learn(matcher, LONG, 100.0, 250.0, llm_review=False) == []
    calls = _llm(monkeypatch, _reply(action='trim', text=READ))
    assert _learn(matcher, LONG, 100.0, 250.0) == []
    assert calls == []


@pytest.mark.parametrize('ad', [
    {'start': 100.0, 'end': 130.0, 'merged_member_spans': [
        {'start': 100.0, 'end': 122.0, 'sponsor': 'Ledgerly'},
        {'start': 110.0, 'end': 130.0, 'sponsor': 'Ledgerly'}]},
    {'start': 100.0, 'end': 130.0,
     'dai_core_spans': [{'start': 100.0, 'end': 110.0}, {'start': 110.0, 'end': 130.0}]},
], ids=['overlapping-members', 'dai-cut'])
def test_a_keep_learns_the_span_learning_without_review_would(matcher, temp_db, review_on, monkeypatch, ad):
    off = _learn(matcher, LED, 100.0, 130.0, ad=ad, llm_review=False)
    assert [(c['start'], c['end']) for c in off] == [(100.0, 130.0)]
    for pattern_id in _patterns(temp_db):
        temp_db.delete_ad_pattern(pattern_id)
    _llm(monkeypatch, _reply())
    created = _learn(matcher, LED, 100.0, 130.0, ad=ad)
    assert [(c['start'], c['end']) for c in created] == [(100.0, 130.0)]


def test_a_trim_that_leaves_off_the_closing_period_takes_the_words_times(
        matcher, temp_db, review_on, monkeypatch):
    _llm(monkeypatch, _reply(action='trim', text=READ[:-1]))
    created = _learn(matcher, LED, 100.0, 130.0)
    assert [(c['start'], c['end']) for c in created] == [(101.0, 130.0)]
    assert _row(temp_db, created[0]['id'])['text_template'] == READ[:-1]


def test_a_hard_divider_keeps_its_source_when_a_transition_coincides():
    from split_planning import build_split_candidates
    from utils.text import timed_spans_from_segments
    segments = [_segment((100.0, 115.0, 'Ledgerly keeps every invoice and receipt in one tidy place.')),
                _segment((115.0, 130.0, 'And now a word from Ledgerly. Start free today at ledgerly dot com.'))]
    members = [{'start': 100.0, 'end': 115.0, 'sponsor': 'Ledgerly'},
               {'start': 115.0, 'end': 130.0, 'sponsor': 'Ledgerly'}]
    spans = timed_spans_from_segments(segments, 100.0, 130.0)
    candidates = build_split_candidates(spans, 100.0, 130.0, members=members, segments=segments,
                                        with_source=True)
    assert [(c['time'], c['source']) for c in candidates] == [(115.0, 'member')]
    assert [c['time'] for c in build_split_candidates(
        spans, 100.0, 130.0, members=members, segments=segments)] == [115.0]


def test_an_absorbed_hard_divider_keeps_its_own_time():
    from split_planning import build_split_candidates
    from utils.text import timed_spans_from_segments
    segments = [_segment((100.0, 112.0, 'Ledgerly keeps every invoice and receipt in one tidy place.')),
                _segment((112.0, 115.0, 'And now a word from Ledgerly.')),
                _segment((115.0, 118.0, 'Ledgerly sends the reminders.')),
                _segment((118.0, 140.0, 'Start free today at ledgerly dot com, the place for invoices.'))]
    members = [{'start': 100.0, 'end': 115.0, 'sponsor': 'Ledgerly'},
               {'start': 115.0, 'end': 140.0, 'sponsor': 'Ledgerly'}]
    spans = timed_spans_from_segments(segments, 100.0, 140.0)
    candidate, = build_split_candidates(spans, 100.0, 140.0, members=members, cuts=[118.0],
                                        segments=segments, with_source=True)
    # The soft transition at 112 s still places the divider; the hard check guards the member's 115 s.
    assert (candidate['time'], candidate['source'], candidate['hard_time']) == (112.0, 'member', 115.0)


def test_a_reused_near_duplicate_is_not_stamped(matcher, temp_db, review_on, monkeypatch):
    existing = temp_db.create_ad_pattern(scope='podcast', text_template=f'{LEAD} {READ}', podcast_id=SLUG,
                                         category='self_promo')
    _llm(monkeypatch, _reply())
    created = _learn(matcher, LED, 100.0, 130.0)
    assert [c['id'] for c in created] == [existing]
    assert _row(temp_db, existing)['cleanup_reviewed_hash'] is None


def test_a_sponsor_lookup_error_declines_without_raising(matcher, temp_db, review_on, monkeypatch):
    def broken(db, name):
        raise RuntimeError('database is locked')
    monkeypatch.setattr(pattern_birth_review, 'get_sponsor_row_or_stub', broken)
    _llm(monkeypatch, _reply(action='split', pieces=[
        {'text': READ_A, 'sponsor': 'Ledgerly'}, {'text': READ_B, 'sponsor': 'Globex Foods'}]))
    assert _learn(matcher, PAIR, 200.0, 250.0) == []
