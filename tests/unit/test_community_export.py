"""Tests for the community export pipeline (src/community_export.py)."""
import json
import os
import sys
import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..', 'src'))

from community_export import (  # noqa: E402
    BUNDLE_FORMAT,
    ExportError,
    build_bundle,
    build_export_payload,
    strip_pii,
)


def _sponsor(name='Squarespace', aliases=None, tags=None, sponsor_id=1):
    return {
        'id': sponsor_id,
        'name': name,
        'aliases': json.dumps(aliases or []),
        'tags': json.dumps(tags or ['tech', 'saas', 'universal']),
        'is_active': 1,
    }


def _pattern(text=None, sponsor_id=1, **overrides):
    base = dict(
        id=42,
        text_template=(
            text
            or 'Go to Squarespace dot com slash show to start your free trial. '
            'Save ten percent on your first website with code SHOW. '
            'Squarespace gives you the tools to launch any idea.'
        ),
        intro_variants=json.dumps(['Go to Squarespace dot com slash show to start your free trial.']),
        outro_variants=json.dumps([]),
        scope='global',
        sponsor_id=sponsor_id,
        confirmation_count=3,
        false_positive_count=0,
        avg_duration=30.0,
        source='local',
        source_language='en',
    )
    base.update(overrides)
    return base


def test_export_happy_path():
    p = _pattern()
    s = _sponsor()
    payload = build_export_payload(p, [s])
    assert payload['sponsor'] == 'Squarespace'
    assert payload['version'] == 1
    assert payload['sponsor_match'] == 'exact'
    assert 'community_id' in payload
    assert payload['sponsor_tags'] == ['tech', 'saas', 'dtc', 'universal']


def test_export_accepts_unspaced_script_sponsor_inside_sentence():
    text = ('今日のスポンサーはスクエアスペースです。プロモーションコードを使って最初のウェブサイトが'
            '十パーセント割引になります。スクエアスペースで新しいアイデアを形にしましょう。')
    payload = build_export_payload(_pattern(text=text), [_sponsor(name='スクエアスペース')])
    assert payload['sponsor'] == 'スクエアスペース'


def test_export_accepts_punctuated_sponsor_name():
    text = ('Go to Yahoo! dot com slash show to start your free trial. Save ten percent on your '
            'first order with code SHOW. Yahoo! gives you the tools to launch any idea.')
    assert build_export_payload(_pattern(text=text), [_sponsor(name='Yahoo!')])['sponsor'] == 'Yahoo!'


def test_export_rejects_sponsor_name_embedded_in_longer_word():
    text = ('Go to Squarespaces dot com slash show to start your free trial. Save ten percent on '
            'your first website with code SHOW. Squarespaces gives you the tools to launch any idea.')
    with pytest.raises(ExportError) as excinfo:
        build_export_payload(_pattern(text=text), [_sponsor()])
    assert any('does not appear' in r for r in excinfo.value.reasons)


def test_export_rejects_short_text():
    p = _pattern(text='Squarespace dot com slash code')
    with pytest.raises(ExportError) as excinfo:
        build_export_payload(p, [_sponsor()])
    assert any('too short' in r for r in excinfo.value.reasons)


def test_export_accepts_zero_confirmations():
    payload = build_export_payload(_pattern(confirmation_count=0), [_sponsor()])
    assert payload['sponsor'] == 'Squarespace'


def test_export_rejects_more_false_positives_than_confirmations():
    p = _pattern(confirmation_count=1, false_positive_count=2)
    with pytest.raises(ExportError) as excinfo:
        build_export_payload(p, [_sponsor()])
    assert any('false_positive_count' in r for r in excinfo.value.reasons)


def test_export_rejects_when_sponsor_not_in_text():
    p = _pattern(text='Some long ad text that does not name the brand at all '
                      'but is long enough to pass the length check and exceeds the minimum '
                      'fifty characters that the gate requires. Visit example dot com for more.')
    with pytest.raises(ExportError) as excinfo:
        build_export_payload(p, [_sponsor()])
    assert any('sponsor name' in r for r in excinfo.value.reasons)


def test_export_rejects_foreign_sponsor_in_text():
    base_text = (
        'Today\'s episode is brought to you by Squarespace. Go to Squarespace dot com '
        'slash show. But also try BetterHelp for your mental health needs. '
        'Go to betterhelp.com today and let BetterHelp match you with a therapist.'
    )
    p = _pattern(text=base_text)
    sponsors = [
        _sponsor(),
        {
            'id': 2,
            'name': 'BetterHelp',
            'aliases': '[]',
            'tags': json.dumps(['mental_health', 'universal']),
            'is_active': 1,
        },
    ]
    with pytest.raises(ExportError) as excinfo:
        build_export_payload(p, sponsors)
    assert any('foreign sponsor' in r for r in excinfo.value.reasons)


def test_export_strips_consumer_emails():
    text = (
        'Squarespace ad text long enough. Reach out at user@gmail.com '
        'or contact us at sales@business.example for partnerships. Visit Squarespace today.'
    )
    out = strip_pii(text)
    assert '[email]' in out
    assert 'user@gmail.com' not in out
    assert 'sales@business.example' in out  # business kept


def test_export_strips_non_tollfree_phones_keeps_tollfree():
    text = 'Squarespace. Call 1-800-555-1234 or (212) 555-1234 for help.'
    out = strip_pii(text)
    assert '1-800-555-1234' in out
    assert '(212) 555-1234' not in out
    assert '[phone]' in out


class _FakeDB:
    """Tiny stand-in for the DB facade build_bundle calls."""

    def __init__(self, patterns_by_id, sponsors):
        self._patterns = patterns_by_id
        self._sponsors = sponsors

    def get_ad_pattern_by_id(self, pid):
        return self._patterns.get(pid)

    def get_ad_patterns_by_ids(self, ids):
        return {pid: self._patterns[pid] for pid in ids if pid in self._patterns}

    def get_known_sponsors(self, active_only=False):
        if active_only:
            return [s for s in self._sponsors if s.get('is_active')]
        return list(self._sponsors)

    def get_setting(self, key):
        return (getattr(self, 'settings', None) or {}).get(key)

    def get_setting_int(self, key, default=0):
        value = self.get_setting(key)
        return default if value is None else int(value)

    def get_podcast_row(self, slug):
        return (getattr(self, 'podcasts', None) or {}).get(slug)


def test_build_bundle_groups_ready_and_rejected():
    good = _pattern()
    bad_short = _pattern(text='too short', id=43)
    db = _FakeDB(
        patterns_by_id={42: good, 43: bad_short},
        sponsors=[_sponsor()],
    )
    bundle, rejected, warnings, _omitted = build_bundle([42, 43, 999], db, unused_days=90)
    assert bundle['format'] == BUNDLE_FORMAT
    assert bundle['pattern_count'] == 1
    assert len(bundle['patterns']) == 1
    assert bundle['patterns'][0]['sponsor'] == 'Squarespace'
    assert bundle['patterns'][0]['community_id']
    rejected_ids = {r['id'] for r in rejected}
    assert 43 in rejected_ids
    assert 999 in rejected_ids
    not_found = next(r for r in rejected if r['id'] == 999)
    assert 'not found' in not_found['reasons'][0]


def test_build_export_payload_repairs_double_encoded_variants():
    """Patterns created before 2.4.6 had intro/outro_variants stored as
    a double-JSON-encoded string. The export pipeline must decode through
    that and emit a clean list[str], not a list of single characters."""
    raw_text = 'Go to Squarespace dot com slash show to start your free trial. Save ten percent on your first website with code SHOW. Squarespace gives you the tools to launch any idea.'
    intros = ['Intro variant one for Squarespace ad.']
    outros = ['Outro variant for Squarespace ad here.']
    pattern = _pattern(
        text=raw_text,
        # Simulate the production bug: a JSON-encoded string of a
        # JSON-encoded list. `json.loads` once returns a string; the
        # defensive helper has to decode again.
        intro_variants=json.dumps(json.dumps(intros)),
        outro_variants=json.dumps(json.dumps(outros)),
    )
    payload = build_export_payload(pattern, [_sponsor()])
    assert payload['intro_variants'] == intros
    assert payload['outro_variants'] == outros


def test_export_forces_scope_global_even_when_source_is_podcast():
    """Source instances mostly run patterns at scope='podcast', but podcast_id is stripped on export,
    so the bundle must normalize to 'global' (a podcast-scoped row without podcast_id never matches).
    Also confirm podcast_id / network_id never leak into the payload."""
    pattern = _pattern(scope='podcast', podcast_id='cordkillers-only-audio')
    payload = build_export_payload(pattern, [_sponsor()])
    assert payload['scope'] == 'global'
    assert 'podcast_id' not in payload
    assert 'network_id' not in payload


def test_export_forces_scope_global_for_network_scope_too():
    pattern = _pattern(scope='network', network_id='some-network')
    payload = build_export_payload(pattern, [_sponsor()])
    assert payload['scope'] == 'global'
    assert 'podcast_id' not in payload
    assert 'network_id' not in payload


def test_build_export_payload_passes_single_encoded_through():
    """Correctly-encoded patterns must still produce list[str], idempotent."""
    intros = ['Intro variant one for Squarespace ad.']
    pattern = _pattern(intro_variants=json.dumps(intros), outro_variants='[]')
    payload = build_export_payload(pattern, [_sponsor()])
    assert payload['intro_variants'] == intros
    assert payload['outro_variants'] == []


def test_build_bundle_rejects_community_source():
    pattern = _pattern(source='community')
    db = _FakeDB(patterns_by_id={42: pattern}, sponsors=[_sponsor()])
    bundle, rejected, _warnings, _omitted = build_bundle([42], db, unused_days=90)
    assert bundle['pattern_count'] == 0
    assert rejected[0]['id'] == 42
    assert 'only \'local\' can be submitted' in rejected[0]['reasons'][0]


def test_build_export_payload_applies_sponsor_override():
    """An override sponsor replaces the sponsor in the payload and re-classifies."""
    from community_export import build_export_payload
    pattern = {
        'id': 1,
        'sponsor_id': 99,
        'text_template': 'Shopify is the commerce platform behind millions of businesses.',
        'intro_variants': [],
        'outro_variants': [],
        'avg_duration': 30.0,
        'confirmation_count': 1,
        'false_positive_count': 0,
        'source_language': 'en',
    }
    sponsors = [{
        'id': 99,
        'name': 'Spotify',
        'aliases': '[]',
        'tags': '["streaming","universal"]',
        'is_active': True,
    }]
    payload = build_export_payload(pattern, sponsors, override={'sponsor': 'Shopify'})
    assert payload['sponsor'] == 'Shopify'
    assert payload['sponsor_aliases'] == []


def test_build_export_payload_override_sponsor_must_appear_in_text():
    """Override sponsor that does not appear in text fails the gate."""
    from community_export import build_export_payload, ExportError
    pattern = {
        'id': 1,
        'sponsor_id': 99,
        'text_template': 'Shopify is the commerce platform behind millions of businesses.',
        'intro_variants': [],
        'outro_variants': [],
        'avg_duration': 30.0,
        'confirmation_count': 1,
        'false_positive_count': 0,
        'source_language': 'en',
    }
    sponsors = [{
        'id': 99,
        'name': 'Shopify',
        'aliases': '[]',
        'tags': '["universal"]',
        'is_active': True,
    }]
    try:
        build_export_payload(pattern, sponsors, override={'sponsor': 'NotInTheText'})
    except ExportError as e:
        assert any('sponsor name' in r and 'does not appear' in r for r in e.reasons)
    else:
        raise AssertionError('expected ExportError')


def test_build_export_payload_alias_override_clears_aliases():
    """Override sponsor_aliases to an empty list clears all aliases."""
    from community_export import build_export_payload
    pattern = {
        'id': 1,
        'sponsor_id': 99,
        'text_template': 'Shopify is the commerce platform behind millions of businesses.',
        'intro_variants': [],
        'outro_variants': [],
        'avg_duration': 30.0,
        'confirmation_count': 1,
        'false_positive_count': 0,
        'source_language': 'en',
    }
    sponsors = [{
        'id': 99,
        'name': 'Shopify',
        'aliases': '["Shop"]',
        'tags': '["universal"]',
        'is_active': True,
    }]
    payload = build_export_payload(pattern, sponsors, override={'sponsor_aliases': []})
    assert payload['sponsor_aliases'] == []


def test_build_export_payload_tag_override_re_validates():
    """Override sponsor_tags to include an unknown tag triggers rejection."""
    from community_export import build_export_payload, ExportError
    pattern = {
        'id': 1,
        'sponsor_id': 99,
        'text_template': 'Shopify is the commerce platform behind millions of businesses.',
        'intro_variants': [],
        'outro_variants': [],
        'avg_duration': 30.0,
        'confirmation_count': 1,
        'false_positive_count': 0,
        'source_language': 'en',
    }
    sponsors = [{
        'id': 99,
        'name': 'Shopify',
        'aliases': '[]',
        'tags': '["universal"]',
        'is_active': True,
    }]
    try:
        build_export_payload(pattern, sponsors, override={'sponsor_tags': ['universal', 'made_up_tag']})
    except ExportError as e:
        assert any('made_up_tag' in r for r in e.reasons)
    else:
        raise AssertionError('expected ExportError')


def test_build_export_payload_no_override_unchanged():
    """No override = same behavior as before this task."""
    from community_export import build_export_payload
    pattern = {
        'id': 1,
        'sponsor_id': 99,
        'text_template': 'Shopify is the commerce platform behind millions of businesses.',
        'intro_variants': [],
        'outro_variants': [],
        'avg_duration': 30.0,
        'confirmation_count': 1,
        'false_positive_count': 0,
        'source_language': 'en',
    }
    sponsors = [{
        'id': 99,
        'name': 'Shopify',
        'aliases': '["Shop"]',
        'tags': '["universal"]',
        'is_active': True,
    }]
    payload = build_export_payload(pattern, sponsors)
    assert payload['sponsor'] == 'Shopify'
    assert payload['sponsor_aliases'] == ['Shop']
    assert payload['sponsor_tags'] == ['tech', 'saas', 'universal']


def _shopify_bundle_db(local_sponsor_name='Spotify'):
    """Shared fixture for the build_bundle override tests. Pattern text
    mentions Shopify; the DB sponsor row defaults to the (wrong) 'Spotify'
    classifier result so a Shopify override exercises the rewrite path."""
    sponsor = _sponsor(name=local_sponsor_name, tags=['universal'], sponsor_id=99)
    pattern = _pattern(
        id=1,
        sponsor_id=99,
        text='Shopify is the commerce platform behind millions of businesses around the world.',
        intro_variants=json.dumps([]),
    )
    return _FakeDB(patterns_by_id={1: pattern}, sponsors=[sponsor])


def test_build_bundle_applies_per_pattern_overrides():
    """build_bundle threads overrides[pattern_id] to each build_export_payload call."""
    from community_export import build_bundle
    bundle, rejected, _warnings, _omitted = build_bundle(
        [1], _shopify_bundle_db(), overrides={1: {'sponsor': 'Shopify'}}, unused_days=90,
    )
    assert rejected == []
    assert bundle['patterns'][0]['sponsor'] == 'Shopify'


def test_build_bundle_overrides_for_unknown_pattern_id_ignored():
    """An override entry whose key is not in the input ids is dropped silently."""
    from community_export import build_bundle
    bundle, rejected, _warnings, _omitted = build_bundle(
        [1], _shopify_bundle_db(local_sponsor_name='Shopify'),
        overrides={9999: {'sponsor': 'Ignored'}}, unused_days=90,
    )
    assert rejected == []
    assert bundle['patterns'][0]['sponsor'] == 'Shopify'


def test_build_bundle_no_overrides_unchanged():
    """No overrides arg = same behavior as before this task."""
    from community_export import build_bundle
    bundle, rejected, _warnings, _omitted = build_bundle(
        [1], _shopify_bundle_db(local_sponsor_name='Shopify'), unused_days=90,
    )
    assert rejected == []
    assert bundle['patterns'][0]['sponsor'] == 'Shopify'


def test_coerce_overrides_accepts_int_keys_and_filters_unknown_keys():
    """The route helper coerces string-keyed JSON into an int-keyed dict
    and drops any field that is not sponsor / sponsor_aliases / sponsor_tags."""
    from api.patterns import _coerce_overrides
    raw = {
        '1': {'sponsor': 'Shopify', 'sponsor_aliases': ['Shop'], 'sponsor_tags': ['universal']},
        '2': {'sponsor': 'Hims.com', 'unsupported_field': 'ignored'},
        'not_an_int': {'sponsor': 'X'},
    }
    out = _coerce_overrides(raw)
    assert out == {
        1: {'sponsor': 'Shopify', 'sponsor_aliases': ['Shop'], 'sponsor_tags': ['universal']},
        2: {'sponsor': 'Hims.com'},
    }


def test_coerce_overrides_returns_none_when_missing():
    from api.patterns import _coerce_overrides
    assert _coerce_overrides(None) is None
    assert _coerce_overrides({}) == {}


def test_coerce_overrides_rejects_non_dict():
    from api.patterns import _coerce_overrides
    try:
        _coerce_overrides([1, 2, 3])
    except ValueError as e:
        assert 'object' in str(e).lower()
    else:
        raise AssertionError('expected ValueError')


def test_build_export_payload_override_string_tags_does_not_explode_to_chars():
    """A malformed string-shaped sponsor_tags override is treated as 'no tag override'
    rather than coerced into a per-character list."""
    from community_export import build_export_payload
    pattern = {
        'id': 1,
        'sponsor_id': 99,
        'text_template': 'Shopify is the commerce platform behind millions of businesses.',
        'intro_variants': [],
        'outro_variants': [],
        'avg_duration': 30.0,
        'confirmation_count': 1,
        'false_positive_count': 0,
        'source_language': 'en',
    }
    sponsors = [{
        'id': 99,
        'name': 'Shopify',
        'aliases': '[]',
        'tags': '["universal"]',
        'is_active': True,
    }]
    payload = build_export_payload(
        pattern, sponsors, override={'sponsor_tags': 'universal'}
    )
    # The bad string is ignored, so the payload takes the seed list's tags.
    assert payload['sponsor_tags'] == ['tech', 'saas', 'universal']


def test_build_export_payload_whitespace_only_sponsor_override_falls_back_to_db():
    """An override that sets sponsor to '' or '   ' falls back to the DB sponsor
    in the payload (matching the gate's resolution)."""
    from community_export import build_export_payload
    pattern = {
        'id': 1,
        'sponsor_id': 99,
        'text_template': 'Shopify is the commerce platform behind millions of businesses.',
        'intro_variants': [],
        'outro_variants': [],
        'avg_duration': 30.0,
        'confirmation_count': 1,
        'false_positive_count': 0,
        'source_language': 'en',
    }
    sponsors = [{
        'id': 99,
        'name': 'Shopify',
        'aliases': '[]',
        'tags': '["universal"]',
        'is_active': True,
    }]
    payload = build_export_payload(pattern, sponsors, override={'sponsor': '   '})
    assert payload['sponsor'] == 'Shopify'


def test_coerce_overrides_drops_non_string_sponsor():
    """A non-string sponsor field is dropped silently so downstream code
    does not crash on `.strip()` against an int / list / None."""
    from api.patterns import _coerce_overrides
    out = _coerce_overrides({
        '1': {'sponsor': 42, 'sponsor_aliases': ['Shop']},
        '2': {'sponsor': None, 'sponsor_tags': ['universal']},
    })
    assert out == {
        1: {'sponsor_aliases': ['Shop']},
        2: {'sponsor_tags': ['universal']},
    }


def test_coerce_overrides_drops_non_list_aliases_and_tags():
    """A non-list sponsor_aliases / sponsor_tags is dropped silently so
    downstream code does not explode a string into per-char tag values."""
    from api.patterns import _coerce_overrides
    out = _coerce_overrides({
        '1': {'sponsor_aliases': 'Shop'},
        '2': {'sponsor_tags': 'universal'},
        '3': {'sponsor_tags': ['universal', 42]},
    })
    assert out == {1: {}, 2: {}, 3: {}}


def test_an_unset_category_is_omitted_not_exported_as_null():
    """An explicit null re-imports as a present-and-None category, which is the
    representation the pattern read layer drops on the way out."""
    assert 'category' not in build_export_payload(_pattern(category=None), [_sponsor()])
    assert 'category' not in build_export_payload(_pattern(), [_sponsor()])


def test_a_set_category_still_exports():
    payload = build_export_payload(_pattern(category='cross_promo'), [_sponsor()])
    assert payload['category'] == 'cross_promo'


def test_build_bundle_has_no_warnings_by_default():
    db = _FakeDB(patterns_by_id={42: _pattern()}, sponsors=[_sponsor()])
    _bundle, rejected, warnings, _omitted = build_bundle([42], db, unused_days=90)
    assert rejected == []
    assert warnings == []


def test_build_bundle_warning_keeps_pattern_ready(monkeypatch):
    import community_export
    monkeypatch.setattr(
        community_export, '_readiness_warnings',
        lambda pattern, payload: [{'code': 'example_warning', 'message': 'Example message.'}],
    )
    db = _FakeDB(patterns_by_id={42: _pattern()}, sponsors=[_sponsor()])
    bundle, rejected, warnings, _omitted = build_bundle([42], db, unused_days=90)
    assert rejected == []
    assert bundle['pattern_count'] == 1
    assert warnings == [{
        'id': 42,
        'sponsor': 'Squarespace',
        'warnings': [{'code': 'example_warning', 'message': 'Example message.'}],
    }]


def _bundle_db(pattern, podcasts=None, settings=None):
    db = _FakeDB({pattern['id']: pattern}, [_sponsor()])
    db.podcasts = podcasts or {}
    db.settings = settings or {}
    return db


def test_pattern_with_own_language_is_ready_and_keeps_it():
    p = _pattern(source_language='de', podcast_id='example-podcast')
    db = _bundle_db(p, {'example-podcast': {'language_override': 'fr'}})
    bundle, rejected, _, _omitted = build_bundle([42], db, unused_days=90)
    assert not rejected
    assert bundle['patterns'][0]['source_language'] == 'de'


def test_pattern_without_language_takes_podcast_language_in_payload_only():
    p = _pattern(source_language=None, podcast_id='example-podcast')
    db = _bundle_db(p, {'example-podcast': {'language_override': 'fr'}})
    bundle, rejected, _, _omitted = build_bundle([42], db, unused_days=90)
    assert not rejected
    assert bundle['patterns'][0]['source_language'] == 'fr'
    assert p['source_language'] is None
    assert db._patterns[42]['source_language'] is None


@pytest.fixture(autouse=True)
def _no_env_language(monkeypatch):
    monkeypatch.delenv('WHISPER_LANGUAGE', raising=False)


@pytest.mark.parametrize('podcasts,settings', [
    ({'example-podcast': {'language_override': 'auto'}}, {'whisper_language': 'en'}),
    ({}, {'whisper_language': 'auto'}),
    ({'example-podcast': {'language_override': None}}, {'whisper_language': 'auto'}),
])
def test_pattern_without_any_language_is_rejected(podcasts, settings):
    p = _pattern(source_language=None, podcast_id='example-podcast')
    bundle, rejected, _, _omitted = build_bundle([42], _bundle_db(p, podcasts, settings), unused_days=90)
    assert bundle['patterns'] == []
    assert rejected[0]['reasons'] == ['language unknown']


def test_pattern_without_podcast_or_language_is_rejected():
    p = _pattern(source_language=None, podcast_id=None)
    bundle, rejected, _, _omitted = build_bundle([42], _bundle_db(p, settings={'whisper_language': 'auto'}), unused_days=90)
    assert bundle['patterns'] == []
    assert rejected[0]['reasons'] == ['language unknown']


@pytest.mark.parametrize('lang', [None, '', '  '])
def test_export_payload_rejects_missing_language(lang):
    with pytest.raises(ExportError) as exc:
        build_export_payload(_pattern(source_language=lang), [_sponsor()])
    assert 'language unknown' in exc.value.reasons


def test_global_setting_fills_missing_language():
    p = _pattern(source_language=None, podcast_id='example-podcast')
    db = _bundle_db(p, {'example-podcast': {'language_override': None}}, {'whisper_language': 'es'})
    bundle, rejected, _, _omitted = build_bundle([42], db, unused_days=90)
    assert not rejected
    assert bundle['patterns'][0]['source_language'] == 'es'


def test_pattern_without_podcast_uses_global_setting():
    p = _pattern(source_language=None, podcast_id=None)
    bundle, rejected, _, _omitted = build_bundle([42], _bundle_db(p, settings={'whisper_language': 'en'}), unused_days=90)
    assert not rejected
    assert bundle['patterns'][0]['source_language'] == 'en'


def test_feed_override_wins_over_global_setting():
    p = _pattern(source_language=None, podcast_id='example-podcast')
    db = _bundle_db(p, {'example-podcast': {'language_override': 'fr'}}, {'whisper_language': 'en'})
    bundle, _, _, _omitted = build_bundle([42], db, unused_days=90)
    assert bundle['patterns'][0]['source_language'] == 'fr'


def test_pattern_language_wins_over_feed_and_global():
    p = _pattern(source_language='de', podcast_id='example-podcast')
    db = _bundle_db(p, {'example-podcast': {'language_override': 'fr'}}, {'whisper_language': 'en'})
    bundle, _, _, _omitted = build_bundle([42], db, unused_days=90)
    assert bundle['patterns'][0]['source_language'] == 'de'


SHOW_TEXT = 'Welcome back to the show, this is the weekly episode where we talk about everything new in the world.'
PROMO_TEXT = 'Do not forget to check out the Acme Weekly newsletter, it lands in your inbox every Friday morning.'


@pytest.mark.parametrize('category', ['intro', 'outro', 'recap', 'interaction'])
def test_show_categories_ready_without_a_sponsor(category):
    p = _pattern(text=SHOW_TEXT, sponsor_id=None, category=category)
    payload = build_export_payload(p, [_sponsor()])
    assert payload['category'] == category
    assert payload['tier_limit'] == 'show'
    assert payload['sponsor'] is None


def test_show_category_ignores_a_stand_in_sponsor_missing_from_text():
    p = _pattern(text=SHOW_TEXT, sponsor_id=1, category='intro')
    payload = build_export_payload(p, [_sponsor(name='Patreon')])
    assert payload['tier_limit'] == 'show'


def test_sponsor_and_promo_categories_are_not_show_tier():
    assert 'tier_limit' not in build_export_payload(_pattern(), [_sponsor()])
    payload = build_export_payload(
        _pattern(text=PROMO_TEXT, sponsor_id=None, sponsor='Acme Weekly', category='self_promo'), [_sponsor()])
    assert 'tier_limit' not in payload


def test_no_category_is_treated_as_sponsor():
    p = _pattern(text=SHOW_TEXT, sponsor_id=None)
    with pytest.raises(ExportError) as excinfo:
        build_export_payload(p, [_sponsor()])
    assert 'sponsor_id is required' in excinfo.value.reasons


@pytest.mark.parametrize('category', ['cross_promo', 'self_promo'])
def test_promo_categories_need_a_name_in_the_text(category):
    ok = build_export_payload(_pattern(text=PROMO_TEXT, sponsor_id=None, sponsor='Acme Weekly', category=category),
                              [_sponsor()])
    assert ok['sponsor'] == 'Acme Weekly'
    with pytest.raises(ExportError) as missing:
        build_export_payload(_pattern(text=PROMO_TEXT, sponsor_id=None, category=category), [_sponsor()])
    assert any('name' in r for r in missing.value.reasons)
    with pytest.raises(ExportError) as absent:
        build_export_payload(_pattern(text=SHOW_TEXT, sponsor_id=None, sponsor='Acme Weekly', category=category),
                             [_sponsor()])
    assert any('does not appear' in r for r in absent.value.reasons)


def test_promo_category_skips_the_foreign_sponsor_check():
    text = PROMO_TEXT + ' It is also sponsored by Squarespace this week.'
    payload = build_export_payload(
        _pattern(text=text, sponsor_id=None, sponsor='Acme Weekly', category='cross_promo'), [_sponsor()])
    assert payload['sponsor'] == 'Acme Weekly'


@pytest.mark.parametrize('lang', ['english!', 'e', 'en us', ' en', 'en_US'])
def test_export_rejects_malformed_language(lang):
    with pytest.raises(ExportError) as exc:
        build_export_payload(_pattern(source_language=lang), [_sponsor()])
    assert 'language unknown' in exc.value.reasons


@pytest.mark.parametrize('lang', ['en', 'pt-BR', 'zh-Hans-CN'])
def test_export_accepts_well_formed_language(lang):
    assert build_export_payload(_pattern(source_language=lang), [_sponsor()])['source_language'] == lang


OLD = '2020-01-01T00:00:00Z'


def _run(pattern, days=90):
    return build_bundle([42], _bundle_db(pattern), unused_days=days)


def test_disabled_pattern_is_omitted_not_rejected():
    bundle, rejected, warnings, omitted = _run(_pattern(is_active=0))
    assert bundle['patterns'] == [] and rejected == [] and warnings == []
    assert omitted == [{'id': 42, 'reason': 'disabled'}]


def test_unmatched_old_pattern_is_omitted():
    _bundle, rejected, _warnings, omitted = _run(_pattern(is_active=1, created_at=OLD, last_matched_at=None))
    assert rejected == []
    assert omitted == [{'id': 42, 'reason': 'unused'}]


def test_pattern_matched_long_ago_is_omitted():
    assert _run(_pattern(is_active=1, created_at=OLD, last_matched_at=OLD))[3] == [{'id': 42, 'reason': 'unused'}]


def test_recently_created_or_matched_pattern_is_kept():
    from utils.time import utc_now_iso
    now = utc_now_iso()
    for extra in ({'created_at': now, 'last_matched_at': None}, {'created_at': OLD, 'last_matched_at': now}):
        bundle, _rejected, _warnings, omitted = _run(_pattern(is_active=1, **extra))
        assert omitted == [] and bundle['pattern_count'] == 1


def test_unused_window_follows_the_window_given():
    from datetime import timedelta
    from utils.time import utc_now
    created = (utc_now() - timedelta(days=30)).strftime('%Y-%m-%dT%H:%M:%SZ')
    p = _pattern(is_active=1, created_at=created, last_matched_at=None)
    assert _run(p, days=90)[3] == []
    assert _run(p, days=7)[3] == [{'id': 42, 'reason': 'unused'}]


def test_unused_window_is_required():
    with pytest.raises(TypeError):
        build_bundle([42], _bundle_db(_pattern()))


def test_unused_days_setting_reads_the_cleanup_setting_clamped():
    from pattern_cleanup import unused_days_setting
    assert unused_days_setting(_bundle_db(_pattern(), settings={'pattern_cleanup_unused_days': '30'})) == 30
    assert unused_days_setting(_bundle_db(_pattern(), settings={'pattern_cleanup_unused_days': '1'})) == 7


def test_shared_unused_rule_matches_cleanup_retire_suggestion():
    from pattern_cleanup import stats_suggestions
    from pattern_usage import is_unused
    for extra in ({'created_at': OLD, 'last_matched_at': None}, {'created_at': OLD, 'last_matched_at': OLD},
                  {'created_at': None, 'last_matched_at': None}):
        p = _pattern(**extra)
        db = type('D', (), {'get_known_sponsors': lambda self, **k: [], 'get_sponsor_by_name': lambda *a, **k: None})()
        retire = any(i['kind'] == 'retire' for i in stats_suggestions(db, p, 90))
        assert retire == is_unused(p, 90)


def _other(name, sponsor_id, aliases=None):
    return _sponsor(name=name, aliases=aliases, sponsor_id=sponsor_id)


def _ready_and_rejected(text, sponsors, sponsor_id=1, podcasts=None, **pattern_extra):
    p = _pattern(text=text, sponsor_id=sponsor_id, podcast_id='example-podcast', **pattern_extra)
    db = _FakeDB({42: p}, sponsors)
    db.podcasts = podcasts or {}
    bundle, rejected, _w, _o = build_bundle([42], db, unused_days=90)
    return bundle['pattern_count'], rejected


COMMON_WORD_TEXT = (
    'Squarespace makes it simple to build a site, and Squarespace keeps your privacy in mind. '
    'It is simple to start and simple to keep going, and your privacy comes first and your privacy stays yours.'
)


def test_common_words_that_are_sponsor_names_do_not_reject_an_ad():
    sponsors = [_sponsor(), _other('Simple', 2), _other('Privacy', 3)]
    ready, rejected = _ready_and_rejected(COMMON_WORD_TEXT, sponsors)
    assert (ready, rejected) == (1, [])


def test_a_second_advertiser_with_two_mentions_and_evidence_is_rejected():
    text = ('Squarespace builds your site. Squarespace dot com slash show has a free trial. '
            'This episode is also sponsored by Acme Corp. Acme Corp ships fast, go to acmecorp.com today.')
    ready, rejected = _ready_and_rejected(text, [_sponsor(), _other('Acme Corp', 2)])
    assert ready == 0
    assert any('foreign sponsor' in r and 'Acme Corp' in r for r in rejected[0]['reasons'])


def test_one_passing_mention_of_another_advertiser_is_not_enough():
    text = ('Squarespace builds your site. Squarespace dot com slash show has a free trial. '
            'You may have heard about Acme Corp elsewhere, but Squarespace is the one for you.')
    ready, rejected = _ready_and_rejected(text, [_sponsor(), _other('Acme Corp', 2)])
    assert (ready, rejected) == (1, [])


SHOW_READ = ('Squarespace builds your site. Squarespace dot com slash show has a free trial. '
             'You are listening to Example Show, and Example Show is brought to you by Squarespace.')


def test_the_shows_own_name_is_not_another_advertiser():
    sponsors = [_sponsor(), _other('Example Show', 2)]
    podcasts = {'example-podcast': {'title': 'Example Show'}}
    assert _ready_and_rejected(SHOW_READ, sponsors, podcasts=podcasts) == (1, [])


def test_the_shows_name_still_counts_for_a_pattern_without_that_show():
    sponsors = [_sponsor(), _other('Example Show', 2)]
    ready, rejected = _ready_and_rejected(SHOW_READ, sponsors, podcasts={'example-podcast': {'title': 'Other Show'}})
    assert ready == 0 and 'Example Show' in rejected[0]['reasons'][0]


def test_a_global_pattern_with_no_podcast_has_no_show_to_ignore():
    p = _pattern(text=SHOW_READ, podcast_id=None)
    db = _FakeDB({42: p}, [_sponsor(), _other('Example Show', 2)])
    _bundle, rejected, _w, _o = build_bundle([42], db, unused_days=90)
    assert 'Example Show' in rejected[0]['reasons'][0]


@pytest.mark.parametrize('podcast', [
    {'title': 'Example Show', 'network_id': 'acme-network', 'network_id_override': 'Example Show'},
    {'title': 'Other', 'network_id': 'Example Show', 'network_id_override': None},
    {'title': 'Other', 'network_id': 'Example Show', 'network_id_override': ''},
])
def test_the_shows_network_name_is_not_another_advertiser(podcast):
    sponsors = [_sponsor(), _other('Example Show', 2)]
    assert _ready_and_rejected(SHOW_READ, sponsors, podcasts={'example-podcast': podcast}) == (1, [])


def test_the_network_override_replaces_the_detected_network():
    podcast = {'title': 'Other', 'network_id': 'Example Show', 'network_id_override': 'acme-network'}
    ready, _rejected = _ready_and_rejected(
        SHOW_READ, [_sponsor(), _other('Example Show', 2)], podcasts={'example-podcast': podcast})
    assert ready == 0


def test_the_podcast_row_is_read_once_per_podcast():
    patterns = {i: _pattern(text=SHOW_READ, id=i, podcast_id='example-podcast') for i in (1, 2, 3)}
    db = _FakeDB(patterns, [_sponsor(), _other('Example Show', 2)])
    db.podcasts = {'example-podcast': {'title': 'Example Show'}}
    reads = []
    original = db.get_podcast_row
    db.get_podcast_row = lambda slug: reads.append(slug) or original(slug)
    bundle, _r, _w, _o = build_bundle([1, 2, 3], db, unused_days=90)
    assert bundle['pattern_count'] == 3
    assert reads == ['example-podcast']


@pytest.mark.parametrize('own,other,text', [
    ('Progressive', 'Progressive Insurance',
     'Save with Progressive Insurance today. Progressive Insurance quotes take minutes, and Progressive is easy.'),
    ('Progressive Insurance', 'Progressive',
     'Save with Progressive Insurance today. Progressive Insurance quotes take minutes, at progressive.com now. '
     'Visit progressive.com and say Progressive.'),
    ('Hims', 'Hims.com',
     'Start with Hims today and see why Hims works. Go to hims.com now, that is hims.com for your first visit.'),
    ('Hims.com', 'Hims',
     'Start with Hims.com today and see why Hims.com works. Go to hims.com now, say Hims at checkout.'),
])
def test_names_that_contain_each_other_are_one_advertiser(own, other, text):
    sponsors = [_sponsor(name=own), _other(other, 2)]
    assert _ready_and_rejected(text, sponsors) == (1, [])


def test_a_name_inside_a_longer_word_is_a_different_advertiser():
    text = ('Ring keeps your door safe. Ring dot com slash show has a free trial. '
            'Spring is also here, so try Spring at spring.com. Visit spring.com and tell them Spring sent you.')
    ready, rejected = _ready_and_rejected(text, [_sponsor(name='Ring'), _other('Spring', 2)])
    assert ready == 0 and 'Spring' in rejected[0]['reasons'][0]


def test_unrelated_names_with_no_containment_are_still_foreign():
    text = ('Rocket Mortgage can help. Rocket Mortgage dot com slash show has rates. '
            'Quicken Loans offers more. Quicken Loans at quickenloans.com today.')
    ready, rejected = _ready_and_rejected(text, [_sponsor(name='Rocket Mortgage'), _other('Quicken Loans', 2)])
    assert ready == 0 and 'Quicken Loans' in rejected[0]['reasons'][0]


def test_an_inactive_sponsor_is_not_another_advertiser():
    other = _other('Acme Corp', 2)
    other['is_active'] = 0
    text = ('Squarespace builds your site. Squarespace dot com slash show has a free trial. '
            'Acme Corp is mentioned. Acme Corp at acmecorp.com is a different company.')
    assert _ready_and_rejected(text, [_sponsor(), other]) == (1, [])


GLOBEX_READ = 'Globex Corp builds sturdy gear. Globex Corp ships fast. Globex Pro is the upgrade. '
AGREEMENT_CASES = [
    ('one mention', 'Acme Corp is mentioned once.', False),
    ('two mentions of a multi-word name', 'Acme Corp is next. Acme Corp ships fast.', True),
    ('another multi-word name', 'Quicken Loans is next. Quicken Loans has rates.', True),
    ('bare word without evidence', 'Wise folks pick well. Wise choices matter.', False),
    ('bare word with a domain', 'Wise is next. Send money at wise.com, that is wise.com today.', True),
    ('short name', 'Ring is next. Ring keeps your door safe.', False),
    ('name on the non-brand list', 'Day is next. Day returns are free.', False),
    ('the declared sponsor alias', 'Globex Pro is back. Globex Pro is better.', False),
    ('no other name', 'Order today and save ten percent on your first order.', False),
]


@pytest.mark.parametrize('label,tail,expected', AGREEMENT_CASES, ids=[c[0] for c in AGREEMENT_CASES])
def test_the_gate_and_pattern_learning_agree_on_a_foreign_advertiser(temp_db, label, tail, expected):
    from text_pattern_matcher import TextPatternMatcher
    temp_db.create_known_sponsor(name='Globex Corp', aliases=['Globex Pro'])
    for name in ('Globex Pro', 'Acme Corp', 'Quicken Loans', 'Wise', 'Ring', 'Day'):
        if not temp_db.get_known_sponsor_by_name(name):
            temp_db.create_known_sponsor(name=name)
    text = GLOBEX_READ + tail
    learned = TextPatternMatcher(db=temp_db)._contaminating_brands(text, 'Globex Corp')
    sponsors = temp_db.get_known_sponsors(active_only=False)
    row = next(s for s in sponsors if s['name'] == 'Globex Corp')
    pattern = _pattern(text=text, sponsor_id=row['id'], podcast_id=None)
    _b, rejected, _w, _o = build_bundle([42], _FakeDB({42: pattern}, sponsors), unused_days=90)
    gated = any('foreign sponsor' in r for item in rejected for r in item['reasons'])
    assert gated == bool(learned) == expected


@pytest.mark.parametrize('category', ['cross_promo', 'self_promo'])
def test_a_promo_ships_the_name_the_gate_checked(category):
    text = PROMO_TEXT + ' Squarespace is not part of this one.'
    p = _pattern(text=text, sponsor_id=1, sponsor='Acme Weekly', category=category)
    payload = build_export_payload(p, [_sponsor(aliases=['Square Space'])])
    assert payload['sponsor'] == 'Acme Weekly'
    assert payload['sponsor_aliases'] == []


def test_a_promo_keeps_the_sponsor_aliases_when_the_name_is_the_rows():
    text = 'Do not forget to check out Squarespace weekly tips, delivered to your inbox every Friday morning.'
    p = _pattern(text=text, sponsor_id=1, category='cross_promo')
    payload = build_export_payload(p, [_sponsor(aliases=['Square Space'])])
    assert payload['sponsor'] == 'Squarespace'
    assert payload['sponsor_aliases'] == ['Square Space']


def test_a_promo_whose_row_name_is_the_only_one_in_text_is_rejected_for_the_checked_name():
    p = _pattern(sponsor_id=1, sponsor='Acme Weekly', category='cross_promo')
    with pytest.raises(ExportError) as excinfo:
        build_export_payload(p, [_sponsor()])
    assert any('does not appear' in r for r in excinfo.value.reasons)


def test_an_unknown_category_is_rejected_not_exported():
    with pytest.raises(ExportError) as excinfo:
        build_export_payload(_pattern(category='bogus'), [_sponsor()])
    assert 'unknown category: bogus' in excinfo.value.reasons


GLOBEX_TEXT = ('Globex Corp builds sturdy gear for every job. Visit globex dot com slash show today. '
               'Globex Corp ships fast and Globex Corp stands behind it.')
XERO_TEXT = ('Xerox keeps your books in order. Visit xero dot com slash show today. '
             'Xerox ships a free trial and Xerox stands behind it.')


def _bundle_for(pattern, sponsors, overrides=None):
    return build_bundle([pattern['id']], _FakeDB({pattern['id']: pattern}, sponsors), overrides=overrides, unused_days=90)


def _warning_codes(warnings):
    return [w['code'] for item in warnings for w in item['warnings']]


@pytest.mark.parametrize('seconds', [30, 120])
def test_a_pattern_up_to_120_seconds_is_ready_with_no_duration_warning(seconds):
    bundle, rejected, warnings, _o = _bundle_for(_pattern(avg_duration=seconds), [_sponsor()])
    assert (bundle['pattern_count'], rejected, warnings) == (1, [], [])


@pytest.mark.parametrize('seconds', [121, 300])
def test_a_pattern_from_121_to_300_seconds_is_ready_with_the_long_warning(seconds):
    bundle, rejected, warnings, _o = _bundle_for(_pattern(avg_duration=seconds), [_sponsor()])
    assert bundle['pattern_count'] == 1 and rejected == []
    assert warnings == [{'id': 42, 'sponsor': 'Squarespace', 'warnings': [
        {'code': 'long_duration', 'message': 'long, check for more than one ad'}]}]


def test_a_pattern_over_300_seconds_is_rejected():
    bundle, rejected, _w, _o = _bundle_for(_pattern(avg_duration=301), [_sponsor()])
    assert bundle['pattern_count'] == 0
    assert any('avg_duration too long' in r for r in rejected[0]['reasons'])


def test_a_pattern_with_no_duration_is_ready_with_no_duration_warning():
    bundle, rejected, warnings, _o = _bundle_for(_pattern(avg_duration=None), [_sponsor()])
    assert (bundle['pattern_count'], rejected, warnings) == (1, [], [])


def test_the_text_length_limit_is_unchanged():
    text = 'Squarespace ' + 'x' * 3488
    assert len(text) == 3500
    assert _bundle_for(_pattern(text=text), [_sponsor()])[0]['pattern_count'] == 1
    _b, rejected, _w, _o = _bundle_for(_pattern(text=text + 'y'), [_sponsor()])
    assert any('too long' in r for r in rejected[0]['reasons'])


def test_a_misspelling_is_classified_by_its_canonical_name_against_the_seed_list():
    sponsor = _sponsor(name='Xerox', tags=['finance'])
    bundle, rejected, warnings, _o = _bundle_for(_pattern(text=XERO_TEXT), [sponsor])
    assert rejected == []
    assert bundle['patterns'][0]['sponsor_match'] == 'exact'
    assert warnings == []


def test_a_sponsor_not_in_the_seed_list_is_ready_with_the_new_sponsor_warning():
    sponsor = _sponsor(name='Globex Corp', tags=['tech'])
    bundle, rejected, warnings, _o = _bundle_for(_pattern(text=GLOBEX_TEXT), [sponsor])
    assert bundle['pattern_count'] == 1 and rejected == []
    assert bundle['patterns'][0]['sponsor_match'] == 'unknown'
    assert warnings[0]['warnings'] == [{'code': 'new_sponsor', 'message': 'new sponsor, check the spelling'}]


def test_a_seed_sponsor_has_no_new_sponsor_warning():
    assert _bundle_for(_pattern(), [_sponsor()])[2] == []


def test_an_all_tier_pattern_for_a_seed_sponsor_ships_the_seed_tags():
    row = _sponsor(name='Xero')
    row['tags'] = '[]'
    text = 'Xero keeps your books in order. Visit xero dot com slash show. Xero ships a free trial today.'
    bundle, _r, warnings, _o = _bundle_for(_pattern(text=text), [row])
    assert bundle['patterns'][0]['sponsor_tags'] == ['finance', 'saas']
    assert warnings == []
    assert row['tags'] == '[]'


def test_a_contributor_tag_override_beats_the_seed_tags():
    bundle, _r, _w, _o = _bundle_for(_pattern(), [_sponsor()], overrides={42: {'sponsor_tags': ['tech']}})
    assert bundle['patterns'][0]['sponsor_tags'] == ['tech']


def test_an_all_tier_pattern_for_a_non_seed_sponsor_with_no_tags_gets_the_add_a_tag_warning():
    row = _sponsor(name='Globex Corp')
    row['tags'] = '[]'
    bundle, rejected, warnings, _o = _bundle_for(_pattern(text=GLOBEX_TEXT), [row])
    assert bundle['pattern_count'] == 1 and rejected == []
    assert {'code': 'missing_tag', 'message': 'add a tag'} in warnings[0]['warnings']


@pytest.mark.parametrize('category', ['intro', 'outro', 'recap', 'interaction'])
def test_a_show_tier_pattern_needs_no_tag_or_seed_match(category):
    text = 'Welcome back to the show everyone, we have a great episode for you today with a special guest.'
    p = _pattern(text=text, category=category, sponsor_id=None)
    bundle, rejected, warnings, _o = _bundle_for(p, [])
    assert bundle['pattern_count'] == 1 and rejected == []
    assert warnings == []


def test_a_pattern_can_carry_several_warnings():
    row = _sponsor(name='Globex Corp')
    row['tags'] = '[]'
    _b, _r, warnings, _o = _bundle_for(_pattern(text=GLOBEX_TEXT, avg_duration=200), [row])
    assert sorted(_warning_codes(warnings)) == ['long_duration', 'missing_tag', 'new_sponsor']
