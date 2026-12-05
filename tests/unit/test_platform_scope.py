"""Ad platform pattern scope: the gate, both matchers, ordering, the API and unchanged learning."""
import pytest

from utils.pattern_tiers import feed_facts

from audio_fingerprinter import AudioFingerprinter
from pattern_service import PatternService
from text_pattern_matcher import TextPatternMatcher
from utils.pattern_scope import pattern_passes_scope

AD_COPY = ("this episode is brought to you by acme mattress the best mattress for deep sleep "
           "visit acme dot com slash podcast for twenty percent off your first order")
FILLER = ("the hosts talk about the news of the week and answer listener questions about "
          "many different unrelated topics and stories ")
SEGMENTS = [{'start': 0.0, 'end': 60.0, 'text': FILLER + AD_COPY + ' ' + FILLER}]


def gate(pattern_platform, platform, scope='platform'):
    return pattern_passes_scope(scope, None, None, 'local', set(), podcast_id='p', network_id=None,
                                podcast_tag_set=set(), pattern_platform=pattern_platform, platform=platform)


@pytest.mark.parametrize('pattern_platform, platform, expected', [
    ('megaphone', 'megaphone', True),
    ('megaphone', 'acast', False),
    ('megaphone', None, False),
    ('megaphone', '', False),
    (None, 'megaphone', False),
    ('', 'megaphone', False),
    (None, None, False),
    ('', '', False),
    ('Megaphone', 'megaphone', False),
])
def test_platform_gate_fails_closed(pattern_platform, platform, expected):
    assert gate(pattern_platform, platform) is expected


def test_platform_pattern_is_never_treated_as_global():
    assert gate(None, None) is False
    assert pattern_passes_scope('global', None, None, 'local', set(), podcast_id='p',
                                network_id=None, podcast_tag_set=set()) is True


def test_other_scopes_ignore_the_platform():
    assert pattern_passes_scope('podcast', None, 'p', 'local', set(), podcast_id='p', network_id=None,
                                podcast_tag_set=set(), pattern_platform='acast', platform='megaphone')


@pytest.fixture
def platform_pattern(temp_db):
    return temp_db.create_ad_pattern(
        scope='platform', text_template=AD_COPY, dai_platform='megaphone', duration=30.0)


@pytest.mark.parametrize('platform, expected', [('megaphone', 1), ('acast', 0), (None, 0)])
def test_text_matcher_matches_only_on_that_platform(temp_db, platform_pattern, platform, expected):
    matcher = TextPatternMatcher(db=temp_db)
    assert len(matcher.find_matches(SEGMENTS, dai_platform=platform)) == expected


def test_text_matcher_without_a_platform_still_matches_global(temp_db, platform_pattern):
    temp_db.create_ad_pattern(scope='global', text_template=AD_COPY + ' now', duration=30.0)
    matches = TextPatternMatcher(db=temp_db).find_matches(SEGMENTS)
    assert {m.pattern_id for m in matches} != {platform_pattern}
    assert platform_pattern not in {m.pattern_id for m in matches}


def test_fingerprint_scope_filter(temp_db, platform_pattern, monkeypatch):
    rows = [
        {'pattern_id': 1, 'fingerprint': 'a', 'duration': 30.0, 'sponsor': 'S', 'scope': 'platform',
         'network_id': None, 'podcast_id': None, 'dai_platform': 'megaphone', 'source': 'local'},
        {'pattern_id': 2, 'fingerprint': 'b', 'duration': 30.0, 'sponsor': 'S', 'scope': 'platform',
         'network_id': None, 'podcast_id': None, 'dai_platform': None, 'source': 'local'},
        {'pattern_id': 3, 'fingerprint': 'c', 'duration': 30.0, 'sponsor': 'S', 'scope': 'global',
         'network_id': None, 'podcast_id': None, 'dai_platform': None, 'source': 'local'},
    ]
    fp = AudioFingerprinter(db=temp_db)
    monkeypatch.setattr(fp, '_load_fingerprints_from_db', lambda: rows)
    ids = lambda platform: [r[0] for r in fp._in_scope_fingerprints('p', None, None, platform)]  # noqa: E731
    assert ids('megaphone') == [1, 3]
    assert ids('acast') == [3]
    assert ids(None) == [3]


def test_stored_fingerprint_rows_carry_the_platform(temp_db, platform_pattern):
    temp_db.create_audio_fingerprint(platform_pattern, b'fp', 30.0)
    rows = temp_db.get_active_fingerprints_with_scope()
    assert [(r['scope'], r['dai_platform']) for r in rows] == [('platform', 'megaphone')]


def test_episode_scope_reads_the_feed_platform(temp_db):
    temp_db.create_podcast('show', 'https://example.com/a.xml', 'A')
    assert temp_db._episode_scope('show')['platform'] is None
    temp_db.update_podcast('show', dai_platform='megaphone')
    assert temp_db._episode_scope('show')['platform'] == 'megaphone'
    assert temp_db.get_effective_dai_platform('show') == 'megaphone'
    assert temp_db.get_effective_dai_platform('missing') is None


def test_match_history_scope_uses_the_platform(temp_db, platform_pattern):
    temp_db.create_podcast('show', 'https://example.com/a.xml', 'A')
    pattern = temp_db._patterns_for_scope({platform_pattern})[platform_pattern]
    scope = temp_db._episode_scope('show')
    assert pattern_passes_scope(pattern['scope'], pattern['network_id'], pattern['podcast_id'],
                                pattern['source'], pattern['sponsor_tags'],
                                pattern_platform=pattern['dai_platform'], **scope) is False
    temp_db.update_podcast('show', dai_platform='megaphone')
    scope = temp_db._episode_scope('show')
    assert pattern_passes_scope(pattern['scope'], pattern['network_id'], pattern['podcast_id'],
                                pattern['source'], pattern['sponsor_tags'],
                                pattern_platform=pattern['dai_platform'], **scope) is True


def test_patterns_for_podcast_order_is_podcast_network_platform_global(temp_db):
    create = temp_db.create_ad_pattern
    ids = {
        'global': create(scope='global', text_template='g'),
        'platform': create(scope='platform', text_template='pl', dai_platform='megaphone'),
        'other_platform': create(scope='platform', text_template='op', dai_platform='acast'),
        'network': create(scope='network', text_template='n', network_id='net'),
        'podcast': create(scope='podcast', text_template='po', podcast_id='show'),
    }
    service = PatternService(temp_db)
    got = [p['id'] for p in service.get_patterns_for_podcast('show', 'net', 'megaphone')]
    assert got == [ids['podcast'], ids['network'], ids['platform'], ids['global']]
    got = [p['id'] for p in service.get_patterns_for_podcast('show', 'net')]
    assert got == [ids['podcast'], ids['network'], ids['global']]


def test_retired_platform_still_scopes_existing_patterns(temp_db, platform_pattern):
    temp_db.get_connection().execute("UPDATE ad_scope_platforms SET retired = 1 WHERE id = 'megaphone'")
    temp_db.get_connection().commit()
    matcher = TextPatternMatcher(db=temp_db)
    assert len(matcher.find_matches(SEGMENTS, dai_platform='megaphone')) == 1
    assert len(matcher.find_matches(SEGMENTS, dai_platform='acast')) == 0
    assert PatternService(temp_db).detect_dai_platform('https://traffic.megaphone.fm/x') is None


def test_learning_never_chooses_platform_scope(temp_db):
    from api.patterns import _learn_new_patterns
    temp_db.create_podcast('show', 'https://example.com/feed.xml', 'Show')
    temp_db.update_podcast('show', dai_platform='megaphone')
    temp_db.upsert_episode(slug='show', episode_id='ep1', original_url='https://example.com/e.mp3',
                           title='E', original_duration=3600.0)
    temp_db.save_original_segments('show', 'ep1', [{'start': 0.0, 'end': 60.0, 'text': AD_COPY}])
    ids = [piece['id'] for piece in _learn_new_patterns(
        temp_db, PatternService(temp_db), 'show', 'ep1', 0.0, 60.0,
        {'sponsor': 'Acme', 'start': 0.0, 'end': 60.0}, label='confirmed')]
    assert ids
    assert {temp_db.get_ad_pattern_by_id(i)['scope'] for i in ids} == {'podcast'}
    assert temp_db.get_connection().execute(
        "SELECT COUNT(*) FROM ad_patterns WHERE scope = 'platform'").fetchone()[0] == 0


def test_community_import_cannot_arrive_with_platform_scope(temp_db):
    pattern_id = PatternService(temp_db).import_community_pattern({
        'community_id': '11111111-1111-1111-1111-111111111111', 'version': 1, 'scope': 'platform',
        'dai_platform': 'megaphone', 'sponsor': 'Acme', 'text_template': AD_COPY,
        'intro_variants': [], 'outro_variants': [],
    })
    row = temp_db.get_ad_pattern_by_id(pattern_id)
    assert (row['scope'], row['dai_platform']) == ('global', None)


@pytest.mark.parametrize('platform', [None, ''])
def test_empty_platform_scope_covers_no_feed(temp_db, platform):
    from database.patterns import _pattern_scope_sql
    temp_db.create_podcast('blank', 'https://example.com/a.xml', 'A')
    temp_db.get_connection().execute("UPDATE podcasts SET dai_platform = '' WHERE slug = 'blank'")
    clause, params = _pattern_scope_sql({'scope': 'platform', 'dai_platform': platform})
    rows = temp_db.get_connection().execute(
        f'SELECT slug FROM podcasts p WHERE 1=1{clause}', params).fetchall()  # noqa: S608
    assert rows == []
    clause, params = _pattern_scope_sql({'scope': 'platform', 'dai_platform': 'megaphone'})
    assert params == ['megaphone']


SHOW_NOTES = '<rss><channel><description>Sponsored by <a href="https://acast.com/x">acast.com</a></description></channel></rss>'


@pytest.mark.parametrize('url, content, expected', [
    ('https://feeds.megaphone.fm/show', None, 'megaphone'),
    ('https://FEEDS.MEGAPHONE.FM/show', None, 'megaphone'),
    ('https://example.com/f.xml', '<enclosure url="https://traffic.megaphone.fm/a.mp3" length="1"/>', 'megaphone'),
    ("https://example.com/f.xml", "<enclosure type='audio/mpeg' url='https://dts.podtrac.com/redirect.mp3/www.acast.com/a.mp3'/>", 'acast'),
    ('https://example.com/f.xml', SHOW_NOTES, None),
    ('https://example.com/f.xml', '<item><link>https://acast.com/ep</link></item> acast.com', None),
    ('https://example.com/megaphone.fm/f.xml', None, None),
    ('https://example.com/f.xml?src=acast.com', None, None),
    ('https://notacast.com/f.xml', None, None),
])
def test_platform_comes_only_from_feed_and_enclosure_hosts(temp_db, url, content, expected):
    assert PatternService(temp_db).detect_platform_from_urls(url, content) == expected


def test_a_show_notes_link_is_a_label_and_never_scopes_or_shares(temp_db):
    temp_db.create_podcast('show', 'https://example.com/a.xml', 'A')
    temp_db.create_ad_pattern(scope='platform', text_template='pl', dai_platform='acast')
    service = PatternService(temp_db)
    assert service.detect_dai_platform('https://example.com/a.xml', SHOW_NOTES) == 'acast'
    detected = service.update_podcast_metadata('show', 'https://example.com/a.xml', SHOW_NOTES)
    assert detected['dai_platform'] is None and detected['dai_platform_hint'] == 'acast'
    row = temp_db.get_podcast_row('show')
    assert row['dai_platform'] is None and row['dai_platform_hint'] == 'acast'
    assert temp_db.get_effective_dai_platform('show') is None and temp_db._episode_scope('show')['platform'] is None
    assert [p['text_template'] for p in service.get_patterns_for_podcast('show', None, temp_db.get_effective_dai_platform('show'))] == []
    assert feed_facts(row, set(), {'acast'}).platform_shareable is False


def test_an_enclosure_host_scopes_and_shares(temp_db):
    temp_db.create_podcast('show', 'https://example.com/a.xml', 'A')
    service = PatternService(temp_db)
    service.update_podcast_metadata('show', 'https://example.com/a.xml', '<enclosure url="https://acast.com/a.mp3"/>')
    row = temp_db.get_podcast_row('show')
    assert row['dai_platform'] == 'acast' and row['dai_platform_hint'] is None
    assert feed_facts(row, set(), {'acast'}).platform_shareable is True
    service.update_podcast_metadata('show', 'https://example.com/a.xml', SHOW_NOTES)
    row = temp_db.get_podcast_row('show')
    assert row['dai_platform'] is None and row['dai_platform_hint'] == 'acast'


def test_existing_feeds_keep_a_platform_only_when_their_urls_name_it(temp_db):
    conn = temp_db.get_connection()
    for slug, url, platform in [('by-feed', 'https://feeds.megaphone.fm/a', 'megaphone'),
                                ('by-text', 'https://example.com/b.xml', 'acast'),
                                ('by-enclosure', 'https://example.com/c.xml', 'acast'),
                                ('no-platform', 'https://example.com/d.xml', None)]:
        temp_db.create_podcast(slug, url, slug)
        temp_db.update_podcast(slug, dai_platform=platform)
    temp_db.upsert_episode('by-enclosure', 'e1', title='t', original_url='https://acast.com/a.mp3')
    conn.execute("DELETE FROM schema_migrations WHERE name = 'podcasts_dai_platform_from_urls_v1'")
    conn.commit()
    temp_db._backfill_platform_from_urls(conn)
    got = {s: (temp_db.get_podcast_row(s)['dai_platform'], temp_db.get_podcast_row(s)['dai_platform_hint'])
           for s in ('by-feed', 'by-text', 'by-enclosure', 'no-platform')}
    assert got == {'by-feed': ('megaphone', None), 'by-text': (None, 'acast'),
                   'by-enclosure': ('acast', None), 'no-platform': (None, None)}
    temp_db.update_podcast('by-text', dai_platform='acast')
    temp_db._backfill_platform_from_urls(conn)
    assert temp_db.get_podcast_row('by-text')['dai_platform'] == 'acast'


def test_missed_ad_learning_counts_platform_patterns_as_coverage(temp_db, monkeypatch):
    temp_db.create_podcast('show', 'https://feeds.megaphone.fm/a', 'A')
    temp_db.update_podcast('show', dai_platform='megaphone')
    service = PatternService(temp_db)
    seen = []
    monkeypatch.setattr(service, 'get_patterns_for_podcast',
                        lambda slug, network_id=None, dai_platform=None: seen.append(dai_platform) or [])
    service.record_verification_misses('show', 'ep', [])
    assert seen == ['megaphone']


def test_community_rows_are_never_promoted(temp_db):
    service = PatternService(temp_db)
    for scope, kw in (('podcast', {'podcast_id': 'show'}), ('network', {'network_id': 'npr'})):
        pid = temp_db.create_ad_pattern(scope=scope, text_template='community ' + scope, source='community',
                                        created_by='community', community_id=f'c-{scope}', **kw)
        service._count_similar_patterns_in_network = lambda p: 99
        service._count_networks_with_similar_pattern = lambda p: 99
        assert service.check_for_promotion(pid) is None
        assert service.promote_pattern(pid, 'global') is False
        assert temp_db.get_ad_pattern_by_id(pid)['scope'] == scope
    local = temp_db.create_ad_pattern(scope='podcast', text_template='local', podcast_id='show')
    assert service.check_for_promotion(local) == 'network'
