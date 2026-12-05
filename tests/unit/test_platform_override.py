"""Feed ad platform override: wins over detection, survives refresh, and every consumer reads the effective value."""

import pytest

from config_transfer import ConfigTransferError, _validated_feed_updates
from database.podcasts import display_dai_platform, effective_dai_platform
from pattern_service import PatternService
from text_pattern_matcher import TextPatternMatcher
from utils.pattern_tiers import feed_facts

AD_COPY = ("this episode is brought to you by acme mattress the best mattress for deep sleep "
           "visit acme dot com slash podcast for twenty percent off your first order")
SEGMENTS = [{'start': 0.0, 'end': 60.0, 'text': AD_COPY}]
ENCLOSURE = '<enclosure url="https://acast.com/a.mp3"/>'


@pytest.fixture
def feed(temp_db):
    temp_db.create_podcast('show', 'https://example.com/a.xml', 'A')
    return temp_db


def test_refresh_never_changes_the_override(feed):
    feed.update_podcast('show', dai_platform_override='megaphone')
    PatternService(feed).update_podcast_metadata('show', 'https://example.com/a.xml', ENCLOSURE)
    row = feed.get_podcast_row('show')
    assert (row['dai_platform'], row['dai_platform_override']) == ('acast', 'megaphone')
    assert feed.get_effective_dai_platform('show') == 'megaphone'


def test_clearing_the_override_returns_to_detection(feed):
    feed.update_podcast('show', dai_platform='acast', dai_platform_override='megaphone')
    feed.update_podcast('show', dai_platform_override=None)
    assert feed.get_effective_dai_platform('show') == 'acast'
    feed.update_podcast('show', dai_platform_override='  ')
    assert feed.get_podcast_row('show')['dai_platform_override'] is None


def test_effective_and_display_helpers():
    assert effective_dai_platform({'dai_platform': 'acast', 'dai_platform_override': 'omny'}) == 'omny'
    assert effective_dai_platform({'dai_platform': 'acast', 'dai_platform_override': ''}) == 'acast'
    assert effective_dai_platform({'dai_platform_hint': 'acast'}) is None
    assert display_dai_platform({'dai_platform_hint': 'acast'}) == 'acast'
    assert display_dai_platform({'dai_platform_override': 'omny', 'dai_platform_hint': 'acast'}) == 'omny'
    assert effective_dai_platform(None) is None


def test_platform_pattern_matches_by_the_effective_platform(feed):
    feed.create_ad_pattern(scope='platform', text_template=AD_COPY, dai_platform='megaphone', duration=30.0)
    matcher = TextPatternMatcher(db=feed)
    platform = lambda: feed.get_effective_dai_platform('show')  # noqa: E731
    assert len(matcher.find_matches(SEGMENTS, dai_platform=platform())) == 0
    feed.update_podcast('show', dai_platform_override='megaphone')
    assert len(matcher.find_matches(SEGMENTS, dai_platform=platform())) == 1
    feed.update_podcast('show', dai_platform='megaphone', dai_platform_override='acast')
    assert len(matcher.find_matches(SEGMENTS, dai_platform=platform())) == 0


def test_every_scope_reader_uses_the_effective_platform(feed):
    from api.patterns_audio import _search_context
    from database.patterns import _pattern_scope_sql
    feed.update_podcast('show', dai_platform='acast', dai_platform_override='megaphone')
    assert feed._episode_scope('show')['platform'] == 'megaphone'
    assert _search_context(feed, 'show')[2] == 'megaphone'
    service = PatternService(feed)
    pid = feed.create_ad_pattern(scope='platform', text_template='pl', dai_platform='megaphone')
    assert [p['id'] for p in service.get_patterns_for_podcast('show', None, feed.get_effective_dai_platform('show'))] == [pid]
    for platform, expected in (('megaphone', ['show']), ('acast', [])):
        clause, params = _pattern_scope_sql({'scope': 'platform', 'dai_platform': platform})
        rows = feed.get_connection().execute(
            f'SELECT slug FROM podcasts p WHERE 1=1{clause}', params).fetchall()  # noqa: S608
        assert [r['slug'] for r in rows] == expected


def test_export_tier_facts_use_the_effective_platform():
    row = {'source_guid': 'g', 'dai_platform': None, 'dai_platform_override': 'acast'}
    facts = feed_facts(row, set(), {'acast'})
    assert (facts.platform_shareable, facts.dai_platform) == (True, 'acast')
    row = {'source_guid': 'g', 'dai_platform': 'acast', 'dai_platform_override': 'unlisted'}
    assert feed_facts(row, set(), {'acast'}).platform_shareable is False


def test_import_placement_reads_only_the_tier_id(feed):
    from community_import_scope import resolve_import_scope
    feed.update_podcast('show', dai_platform_override='omny')
    scope = resolve_import_scope(feed, {'tier': 'ad_platform', 'tier_id': 'megaphone'})
    assert (scope.scope, scope.dai_platform) == ('platform', 'megaphone')


def test_config_round_trip_and_unknown_id(feed):
    from config_transfer import export_config
    feed.update_podcast('show', dai_platform_override='megaphone')
    exported = export_config(feed, 'x')
    settings = next(f for f in exported['feeds'] if f['slug'] == 'show')['settings']
    assert settings['dai_platform_override'] == 'megaphone'
    row = feed.get_podcast_row('show')
    assert _validated_feed_updates(feed, row, {'dai_platform_override': 'acast'}, 'subscribed') == {
        'dai_platform_override': 'acast'}
    with pytest.raises(ConfigTransferError):
        _validated_feed_updates(feed, row, {'dai_platform_override': 'nope'}, 'subscribed')


def test_backfill_keeps_a_hand_set_value_as_a_hint_and_never_writes_the_override(feed):
    conn = feed.get_connection()
    feed.update_podcast('show', dai_platform='acast', dai_platform_override='omny')
    conn.execute("DELETE FROM schema_migrations WHERE name = 'podcasts_dai_platform_from_urls_v1'")
    conn.commit()
    feed._backfill_platform_from_urls(conn)
    row = feed.get_podcast_row('show')
    assert (row['dai_platform'], row['dai_platform_hint'], row['dai_platform_override']) == (None, 'acast', 'omny')


def test_backfill_keeps_a_platform_named_by_an_enclosure_behind_trackers(feed):
    conn = feed.get_connection()
    feed.update_podcast('show', dai_platform='megaphone')
    feed.upsert_episode('show', 'e1', title='t',
                        original_url='https://dts.podtrac.com/redirect.mp3/chtbl.com/track/ZZ99/traffic.megaphone.fm/ABC123.mp3')
    conn.execute("DELETE FROM schema_migrations WHERE name = 'podcasts_dai_platform_from_urls_v1'")
    conn.commit()
    feed._backfill_platform_from_urls(conn)
    row = feed.get_podcast_row('show')
    assert (row['dai_platform'], row['dai_platform_hint']) == ('megaphone', None)


@pytest.mark.parametrize('alias', ['', 'p'])
def test_sql_and_python_effective_platform_agree(feed, alias):
    from database.podcasts import effective_platform_sql
    rows = [(None, None), ('', ''), (' ', 'acast'), ('omny', None), (None, 'acast'), ('omny', 'acast'), ('', 'acast')]
    conn = feed.get_connection()
    for i, (override, detected) in enumerate(rows):
        feed.create_podcast(f's{i}', f'https://example.com/{i}.xml', 't')
        conn.execute('UPDATE podcasts SET dai_platform_override = ?, dai_platform = ? WHERE slug = ?',
                     (override, detected, f's{i}'))
    prefix = f'{alias}.' if alias else ''
    got = conn.execute(f'SELECT slug, {effective_platform_sql(alias)} AS v FROM podcasts {alias} '  # noqa: S608
                       "WHERE slug LIKE 's%' ORDER BY slug").fetchall()
    for row in got:
        python = effective_dai_platform(dict(feed.get_podcast_row(row['slug'])))
        assert (row['v'] or None) == python, (prefix, row['slug'])


def test_differential_gate_follows_an_override_alone():
    from config import differential_fetch_effective
    assert differential_fetch_effective(None, dai_platform=display_dai_platform({})) is False
    gate = differential_fetch_effective(None, dai_platform=display_dai_platform({'dai_platform_override': 'omny'}))
    assert gate is True
    assert differential_fetch_effective('off', dai_platform='omny') is False
