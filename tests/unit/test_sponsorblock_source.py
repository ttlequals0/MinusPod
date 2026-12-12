"""The sponsorblock pattern source: migration and backfill, learning, AdSieve exemption and sticky source."""
import json
import sqlite3
from unittest.mock import MagicMock

import pytest

import community_outbox as outbox
from community_client import Result
from community_export import check_readiness
from community_submit_queue import queue_items
from database import Database
from database.schema.tables import TABLE_DDL
from database.sponsorblock_backfill import sponsorblock_backfill_candidates
from pattern_service import PatternService
from text_pattern_matcher import TextPatternMatcher
from tests.unit.community_submit_support import TEXT, close_db, make_db, own_row
from tests.unit.test_ad_patterns_platform_migration import REFERENCING, _dump, _fk_targets, _seed
from tests.unit.test_community_outbox import FakeClient

SB = 'sponsorblock'
GATE = 'ad_patterns_sponsorblock_source_v1'
UNNAMED_TEXT = ('Support the show by visiting our merch store today. We have shirts, mugs and stickers, '
                'and every order helps us keep making episodes. Visit the store link in the description now.')


def _downgrade(conn):
    """Give ad_patterns the CHECK a database built by the previous release has."""
    old = TABLE_DDL['ad_patterns'].replace(", 'sponsorblock'", '').replace('IF NOT EXISTS ', '')
    assert old != TABLE_DDL['ad_patterns'].replace('IF NOT EXISTS ', '')
    conn.commit()
    conn.execute('PRAGMA foreign_keys = OFF')
    conn.execute('BEGIN IMMEDIATE')
    extras = [r['sql'] for r in conn.execute(
        "SELECT sql FROM sqlite_master WHERE sql IS NOT NULL AND name NOT LIKE 'sqlite_%' AND "
        "((type = 'index' AND tbl_name = 'ad_patterns') OR (type = 'trigger' AND "
        "(tbl_name = 'ad_patterns' OR sql LIKE '%ad_patterns%')))")]
    for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'trigger' AND "
                          "(tbl_name = 'ad_patterns' OR sql LIKE '%ad_patterns%')").fetchall():
        conn.execute(f'DROP TRIGGER "{r["name"]}"')
    seq = conn.execute("SELECT seq FROM sqlite_sequence WHERE name = 'ad_patterns'").fetchone()[0]
    conn.execute(old.replace('TABLE ad_patterns', 'TABLE ad_patterns_old', 1))
    conn.execute('INSERT INTO ad_patterns_old SELECT * FROM ad_patterns')
    conn.execute('DROP TABLE ad_patterns')
    conn.execute('ALTER TABLE ad_patterns_old RENAME TO ad_patterns')
    conn.execute("UPDATE sqlite_sequence SET seq = ? WHERE name = 'ad_patterns'", (seq,))
    for sql in extras:
        conn.execute(sql)
    conn.execute('DELETE FROM schema_migrations WHERE name = ?', (GATE,))
    conn.commit()
    conn.execute('PRAGMA foreign_keys = ON')


def _schema(conn):
    out = {}
    for r in conn.execute("SELECT type, name, tbl_name, sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'"):
        out[r['name']] = (r['type'], r['tbl_name'],
                          ' '.join((r['sql'] or '').replace('"', '').replace(", 'sponsorblock'", '').split()))
    return out


def _snapshot(conn):
    return {t: _dump(conn, t) for t in ('ad_patterns', *REFERENCING)}


@pytest.fixture
def legacy(temp_db):
    ids = _seed(temp_db)
    reference = _schema(temp_db.get_connection())
    _downgrade(temp_db.get_connection())
    return temp_db, ids, reference


def _run(db):
    db._run_ad_patterns_sponsorblock_source(db.get_connection())


def test_rebuild_keeps_every_row_and_dependent_row_unchanged(legacy):
    db, ids, _ = legacy
    conn = db.get_connection()
    before = _snapshot(conn)
    _run(db)
    assert _snapshot(conn) == before
    assert len(before['ad_patterns']) == 7 and all(before[t] for t in REFERENCING)
    assert conn.execute('SELECT 1 FROM schema_migrations WHERE name = ?', (GATE,)).fetchone()
    assert db.create_ad_pattern(scope='global', text_template='learned from marks', source=SB)
    assert conn.execute('PRAGMA foreign_key_check').fetchall() == []


def test_schema_matches_a_fresh_database_and_junk_source_is_refused(legacy):
    db, _, reference = legacy
    conn = db.get_connection()
    _run(db)
    assert _schema(conn) == reference
    assert _fk_targets(conn)
    with pytest.raises(sqlite3.IntegrityError):
        db.create_ad_pattern(scope='global', text_template='no', source='bogus')


def test_second_run_is_a_no_op(legacy, monkeypatch):
    db, *_ = legacy
    _run(db)
    after = _snapshot(db.get_connection())
    monkeypatch.setattr(Database, '_rebuild_ad_patterns', lambda *a: pytest.fail('rebuilt again'))
    _run(db)
    assert _snapshot(db.get_connection()) == after


def test_fresh_database_records_the_gate_without_a_rebuild(temp_db):
    assert temp_db.get_connection().execute(
        'SELECT 1 FROM schema_migrations WHERE name = ?', (GATE,)).fetchone()


def test_failure_mid_copy_rolls_back_and_the_next_start_recovers(legacy, monkeypatch):
    db, *_ = legacy
    conn = db.get_connection()
    before = _snapshot(conn)
    original = Database._copy_table_rows

    def boom(*args):
        original(*args)
        raise sqlite3.OperationalError('simulated failure')

    monkeypatch.setattr(Database, '_copy_table_rows', staticmethod(boom))
    _run(db)
    assert _snapshot(conn) == before
    assert not conn.execute('SELECT 1 FROM schema_migrations WHERE name = ?', (GATE,)).fetchone()
    assert "'sponsorblock'" not in conn.execute("SELECT sql FROM sqlite_master WHERE name = 'ad_patterns'").fetchone()[0]
    monkeypatch.setattr(Database, '_copy_table_rows', staticmethod(original))
    _run(db)
    assert _snapshot(conn) == before
    assert conn.execute('SELECT 1 FROM schema_migrations WHERE name = ?', (GATE,)).fetchone()


# Backfill

def _youtube_episode(db, slug='yt-show', episode='ep1', markers=None, youtube=True):
    pid = db.create_podcast(slug, f'https://example.com/{slug}', slug)
    if youtube:
        db.get_connection().execute("UPDATE podcasts SET youtube_source_kind = 'channel' WHERE id = ?", (pid,))
        db.get_connection().commit()
    db.upsert_episode(slug, episode, original_url='https://example.com/a.mp3', title='t')
    db.save_episode_details(slug, episode, ad_markers=markers or [])
    return slug


def _learned(db, slug, episode, start, end, text='learned text for the backfill rule', **kwargs):
    kwargs.setdefault('created_by', 'auto')
    pid = db.create_ad_pattern(scope='podcast', text_template=text, podcast_id=slug,
                               created_from_episode_id=episode, **kwargs)
    db.create_audio_fingerprint(pid, b'fp', end - start, source_podcast_slug=slug, source_episode_id=episode,
                                source_start=start, source_end=end)
    return pid


SB_MARK = {'start': 100.0, 'end': 160.0, 'source': SB, 'detection_stage': SB, 'category': 'sponsor'}
LLM_MARK = {'start': 100.0, 'end': 160.0, 'detection_stage': 'claude', 'category': 'sponsor'}


def test_backfill_retags_only_provable_rows_and_reports_the_rest(temp_db):
    slug = _youtube_episode(temp_db, markers=[SB_MARK])
    certain = _learned(temp_db, slug, 'ep1', 101.0, 159.0)
    outside = _learned(temp_db, slug, 'ep1', 300.0, 340.0, text='outside every marker')
    no_audio = temp_db.create_ad_pattern(scope='podcast', text_template='no fingerprint', podcast_id=slug,
                                         created_by='auto', created_from_episode_id='ep1')
    user_made = _learned(temp_db, slug, 'ep1', 101.0, 159.0, text='user made', created_by='user')
    submitted = _learned(temp_db, slug, 'ep1', 102.0, 158.0, text='already submitted')
    temp_db.update_ad_pattern(submitted, community_submit_result='created', community_id='c1')
    queued = _learned(temp_db, slug, 'ep1', 103.0, 157.0, text='waiting in the outbox')
    temp_db.enqueue_outbox('submit', '{}', pattern_id=queued)
    ids, left = sponsorblock_backfill_candidates(temp_db.get_connection())
    assert ids == [certain] and left == 2
    _run_gate_again(temp_db)
    rows = {r['id']: r['source'] for r in temp_db.get_connection().execute('SELECT id, source FROM ad_patterns')}
    assert rows[certain] == SB
    assert all(rows[i] == 'local' for i in (outside, no_audio, user_made, submitted, queued))


def _run_gate_again(db):
    conn = db.get_connection()
    conn.execute('DELETE FROM schema_migrations WHERE name = ?', (GATE,))
    conn.commit()
    _run(db)


def test_backfill_skips_a_span_another_detector_also_marked_and_non_youtube_feeds(temp_db):
    slug = _youtube_episode(temp_db, markers=[SB_MARK, dict(LLM_MARK, start=120.0, end=150.0)])
    mixed = _learned(temp_db, slug, 'ep1', 101.0, 159.0)
    plain = _youtube_episode(temp_db, slug='rss-show', markers=[SB_MARK], youtube=False)
    rss = _learned(temp_db, plain, 'ep1', 101.0, 159.0)
    assert sponsorblock_backfill_candidates(temp_db.get_connection())[0] == []
    assert mixed and rss


def test_backfill_skips_an_llm_marked_span(temp_db):
    slug = _youtube_episode(temp_db, markers=[LLM_MARK])
    _learned(temp_db, slug, 'ep1', 101.0, 159.0)
    assert sponsorblock_backfill_candidates(temp_db.get_connection())[0] == []


# Learning

def _matcher(db):
    return TextPatternMatcher(db=db)


def _segments(text=UNNAMED_TEXT, end=60.0):
    return [{'start': 0.0, 'end': end, 'text': text}]


def test_unnamed_span_creates_a_sponsorless_sponsorblock_pattern_with_its_category(temp_db):
    pid = _matcher(temp_db).create_pattern_from_ad(
        _segments(), 0.0, 60.0, sponsor=None, scope='podcast', podcast_id='yt-show', episode_id='ep1',
        category='self_promo', source=SB, allow_unnamed=True)
    row = temp_db.get_ad_pattern_by_id(pid)
    assert row['source'] == SB and row['sponsor_id'] is None and row['category'] == 'self_promo'
    assert row['scope'] == 'podcast' and row['podcast_id'] == 'yt-show' and row['created_by'] == 'auto'


def test_unnamed_span_without_the_flag_is_still_rejected(temp_db):
    assert _matcher(temp_db).create_pattern_from_ad(
        _segments(), 0.0, 60.0, sponsor=None, podcast_id='yt-show', category='sponsor') is None


@pytest.mark.parametrize('start,end,text', [
    (0.0, 8.0, UNNAMED_TEXT),
    (0.0, 60.0, 'too short to learn'),
    (0.0, 60.0, UNNAMED_TEXT + ' This podcast is sponsored by our friends. And now a word from another team.'),
    (0.0, 60.0, 'Globex Corporation makes widgets, visit Globex Corporation now. ' + UNNAMED_TEXT),
])
def test_unnamed_span_keeps_the_gates_that_do_not_need_a_name(temp_db, start, end, text):
    temp_db.create_known_sponsor(name='Globex Corporation')
    assert _matcher(temp_db).create_patterns_from_ad(
        _segments(text, end), start, end, sponsor=None, podcast_id='yt-show', category='sponsor',
        source=SB, allow_unnamed=True) == []
    assert temp_db.get_ad_patterns(active_only=False) == []


def test_unnamed_learning_dedupes_against_an_existing_pattern(temp_db):
    matcher = _matcher(temp_db)
    kwargs = dict(sponsor=None, scope='podcast', podcast_id='yt-show', category='sponsor', source=SB,
                  allow_unnamed=True)
    first = matcher.create_patterns_from_ad(_segments(), 0.0, 60.0, episode_id='ep1', **kwargs)
    second = matcher.create_patterns_from_ad(_segments(), 0.0, 60.0, episode_id='ep2', **kwargs)
    assert len(first) == 1 and [p['id'] for p in second] == [first[0]['id']]
    assert len(temp_db.get_ad_patterns(active_only=False)) == 1


def test_unnamed_learning_queues_for_cleanup_like_other_patterns(temp_db):
    pieces = _matcher(temp_db).create_patterns_from_ad(
        _segments(), 0.0, 60.0, sponsor=None, podcast_id='yt-show', category='sponsor', source=SB,
        allow_unnamed=True, queue_cleanup=True)
    row = temp_db.get_ad_pattern_by_id(pieces[0]['id'])
    assert row['cleanup_queued'] is not None


def test_named_span_keeps_its_gates_and_stores_the_source(temp_db):
    ad = ('BetterHelp therapy can help you live a more empowered life. Visit them online to start with a '
          'licensed therapist today. BetterHelp matches you in 24 hours.')
    pid = _matcher(temp_db).create_pattern_from_ad(
        _segments(ad), 0.0, 60.0, sponsor='BetterHelp', podcast_id='yt-show', source=SB)
    assert temp_db.get_ad_pattern_by_id(pid)['source'] == SB
    local = _matcher(temp_db).create_pattern_from_ad(
        _segments(ad + ' Extra words so the dedupe copy differs a lot from the first one. ' * 3), 0.0, 60.0,
        sponsor='BetterHelp', podcast_id='other-show')
    assert temp_db.get_ad_pattern_by_id(local)['source'] == 'local'


def test_user_confirm_of_a_sponsorblock_marker_learns_a_sponsorblock_pattern(monkeypatch):
    from api import patterns as api_patterns
    matcher = MagicMock()
    matcher.create_patterns_from_ad.return_value = [{'id': 5, 'start': 10.0, 'end': 60.0}]
    service = MagicMock()
    service.text_pattern_matcher.return_value = matcher
    db = MagicMock()
    db.get_original_segments.return_value = _segments(end=70.0)
    marker = {'start': 10.0, 'end': 60.0, 'source': SB, 'detection_stage': SB, 'category': 'sponsor',
              'sponsor': 'Acme'}
    monkeypatch.setattr(api_patterns, '_reviewed_marker', lambda *a: marker)
    api_patterns._learn_new_patterns(db, service, 'yt-show', 'ep1', 10.0, 60.0, marker, label='confirmed')
    assert matcher.create_patterns_from_ad.call_args.kwargs['source'] == SB
    monkeypatch.setattr(api_patterns, '_reviewed_marker',
                        lambda *a: {'start': 10.0, 'end': 60.0, 'detection_stage': 'claude', 'sponsor': 'Acme'})
    api_patterns._learn_new_patterns(db, service, 'yt-show', 'ep1', 10.0, 60.0,
                                     {'start': 10.0, 'end': 60.0, 'sponsor': 'Acme'}, label='confirmed')
    assert matcher.create_patterns_from_ad.call_args.kwargs['source'] == 'local'


# AdSieve exemption

@pytest.fixture
def adsieve_db(tmp_path, monkeypatch):
    instance = make_db(tmp_path, monkeypatch, tag='sponsorblock')
    yield instance
    close_db()


def _sb_row(db):
    pid = own_row(db, source=SB)
    db.update_ad_pattern(pid, category='sponsor')
    return pid


def test_readiness_refuses_a_sponsorblock_pattern_first_with_its_own_code(adsieve_db):
    pid = _sb_row(adsieve_db)
    plain = own_row(adsieve_db, text=TEXT + ' and one more thing to remember today')
    result = check_readiness([pid, plain], adsieve_db, unused_days=90)
    assert [(r['id'], r['code'], r['reasons']) for r in result.rejected if r['id'] == pid] == [
        (pid, 'sponsorblock_source', ['Learned from SponsorBlock data, which cannot be shared to AdSieve.'])]
    assert pid not in {o['id'] for o in result.omitted}


def test_queue_items_never_queues_a_sponsorblock_pattern(adsieve_db):
    pid = _sb_row(adsieve_db)
    outcomes = queue_items(adsieve_db, [{'id': pid, 'tier': None, 'overrides': None}])
    assert outcomes[0]['outcome'] == 'refused' and outcomes[0]['outboxId'] is None
    assert adsieve_db.list_outbox() == []


def test_outbox_sender_fails_a_queued_sponsorblock_submit_without_sending(adsieve_db):
    pid = _sb_row(adsieve_db)
    oid = adsieve_db.enqueue_outbox('submit', json.dumps({'text_template': TEXT}), pattern_id=pid)
    client = FakeClient(Result('created', 201, {'result': 'created', 'community_id': 'x'}))
    summary = outbox.drain(adsieve_db, client=client)
    assert summary['failed'] == 1 and not [c for c in client.calls if c[0] == 'submit']
    stored = adsieve_db.list_outbox(ids=[oid])[0]
    assert stored['status'] == 'failed' and stored['last_error'] == 'sponsorblock_source'


def test_a_sponsorblock_pattern_cannot_be_voted_on(adsieve_db):
    from community_votes import VoteError, cast_vote
    pid = _sb_row(adsieve_db)
    with pytest.raises(VoteError):
        cast_vote(adsieve_db, pid, 'up')


# Sticky source

def test_merge_with_a_local_pattern_yields_sponsorblock(temp_db):
    sid = temp_db.create_known_sponsor(name='Acme')
    a = temp_db.create_ad_pattern(scope='podcast', text_template=TEXT, sponsor_id=sid, podcast_id='p',
                                  source=SB, category='sponsor')
    b = temp_db.create_ad_pattern(scope='podcast', text_template=TEXT + ' again', sponsor_id=sid, podcast_id='p',
                                  category='sponsor')
    merged = PatternService(temp_db).merge_similar_patterns([a, b], 'global', None)
    assert temp_db.get_ad_pattern_by_id(merged)['source'] == SB


def test_merge_of_two_local_patterns_stays_local(temp_db):
    sid = temp_db.create_known_sponsor(name='Acme')
    ids = [temp_db.create_ad_pattern(scope='podcast', text_template=TEXT + str(i), sponsor_id=sid, podcast_id='p')
           for i in range(2)]
    assert temp_db.get_ad_pattern_by_id(PatternService(temp_db).merge_similar_patterns(ids, 'global', None))[
        'source'] == 'local'


def test_promotion_in_place_keeps_the_source(temp_db):
    sid = temp_db.create_known_sponsor(name='Acme')
    pid = temp_db.create_ad_pattern(scope='podcast', text_template=TEXT, sponsor_id=sid, podcast_id='p', source=SB)
    assert PatternService(temp_db).promote_pattern(pid, 'global')
    row = temp_db.get_ad_pattern_by_id(pid)
    assert row['source'] == SB and row['scope'] == 'global'


def test_deduplicate_keeps_sponsorblock_on_the_survivor(temp_db):
    sid = temp_db.create_known_sponsor(name='Acme')
    local = temp_db.create_ad_pattern(scope='podcast', text_template=TEXT, sponsor_id=sid, podcast_id='p')
    sb = temp_db.create_ad_pattern(scope='podcast', text_template=TEXT, sponsor_id=sid, podcast_id='p', source=SB)
    temp_db.update_ad_pattern(local, confirmation_count=5)
    assert temp_db.deduplicate_patterns() == 1
    assert [(r['id'], r['source']) for r in temp_db.get_ad_patterns(active_only=False)] == [(local, SB)]
    assert sb


def test_sponsorblock_row_is_untouchable_by_a_sync(temp_db):
    pid = temp_db.create_ad_pattern(scope='global', text_template=TEXT, source=SB)
    with temp_db.community_sync_guard():
        conn = temp_db.get_connection()
        with pytest.raises(sqlite3.DatabaseError, match='local pattern modified'):
            conn.execute('UPDATE ad_patterns SET is_active = 0 WHERE id = ?', (pid,))
        conn.rollback()
        with pytest.raises(sqlite3.DatabaseError, match='local pattern modified'):
            conn.execute('DELETE FROM ad_patterns WHERE id = ?', (pid,))
        conn.rollback()
    assert temp_db.get_ad_pattern_by_id(pid)['source'] == SB
    assert temp_db.update_community_pattern(pid, text_template='overwritten text') is False


def test_pattern_source_helpers_treat_sponsorblock_as_own():
    from utils.community_tags import PATTERN_SOURCES, own_source_sql
    from utils.pattern_merge import is_own, merge_refusal, merged_source, split_origin
    assert SB in PATTERN_SOURCES and own_source_sql() == "source != 'community'"
    assert is_own({'source': SB}) and merge_refusal({'source': SB}, {'source': 'local'}) is None
    assert merge_refusal({'source': SB}, {'source': 'community'})
    assert merged_source({'source': 'local'}, {'source': SB}) == SB and merged_source({'source': 'local'}) == 'local'
    assert merged_source({'source': 'imported'}, default='imported') == 'imported'
    assert split_origin({'source': SB})[0]['source'] == SB
