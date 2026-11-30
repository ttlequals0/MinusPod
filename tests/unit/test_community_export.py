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
    assert payload['sponsor_tags'] == ['tech', 'saas', 'universal']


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
        'slash show. But also try BetterHelp for your mental health needs.'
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
    bundle, rejected, warnings, _omitted = build_bundle([42, 43, 999], db)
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
    bundle, rejected, _warnings, _omitted = build_bundle([42], db)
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
    assert payload['sponsor_tags'] == ['universal']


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
        [1], _shopify_bundle_db(), overrides={1: {'sponsor': 'Shopify'}},
    )
    assert rejected == []
    assert bundle['patterns'][0]['sponsor'] == 'Shopify'


def test_build_bundle_overrides_for_unknown_pattern_id_ignored():
    """An override entry whose key is not in the input ids is dropped silently."""
    from community_export import build_bundle
    bundle, rejected, _warnings, _omitted = build_bundle(
        [1], _shopify_bundle_db(local_sponsor_name='Shopify'),
        overrides={9999: {'sponsor': 'Ignored'}},
    )
    assert rejected == []
    assert bundle['patterns'][0]['sponsor'] == 'Shopify'


def test_build_bundle_no_overrides_unchanged():
    """No overrides arg = same behavior as before this task."""
    from community_export import build_bundle
    bundle, rejected, _warnings, _omitted = build_bundle(
        [1], _shopify_bundle_db(local_sponsor_name='Shopify'),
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
    # The bad string is ignored, so the payload keeps the sponsor-row tags.
    assert payload['sponsor_tags'] == ['universal']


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
    _bundle, rejected, warnings, _omitted = build_bundle([42], db)
    assert rejected == []
    assert warnings == []


def test_build_bundle_warning_keeps_pattern_ready(monkeypatch):
    import community_export
    monkeypatch.setattr(
        community_export, '_readiness_warnings',
        lambda pattern, payload: [{'code': 'example_warning', 'message': 'Example message.'}],
    )
    db = _FakeDB(patterns_by_id={42: _pattern()}, sponsors=[_sponsor()])
    bundle, rejected, warnings, _omitted = build_bundle([42], db)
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
    bundle, rejected, _, _omitted = build_bundle([42], db)
    assert not rejected
    assert bundle['patterns'][0]['source_language'] == 'de'


def test_pattern_without_language_takes_podcast_language_in_payload_only():
    p = _pattern(source_language=None, podcast_id='example-podcast')
    db = _bundle_db(p, {'example-podcast': {'language_override': 'fr'}})
    bundle, rejected, _, _omitted = build_bundle([42], db)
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
    bundle, rejected, _, _omitted = build_bundle([42], _bundle_db(p, podcasts, settings))
    assert bundle['patterns'] == []
    assert rejected[0]['reasons'] == ['language unknown']


def test_pattern_without_podcast_or_language_is_rejected():
    p = _pattern(source_language=None, podcast_id=None)
    bundle, rejected, _, _omitted = build_bundle([42], _bundle_db(p, settings={'whisper_language': 'auto'}))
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
    bundle, rejected, _, _omitted = build_bundle([42], db)
    assert not rejected
    assert bundle['patterns'][0]['source_language'] == 'es'


def test_pattern_without_podcast_uses_global_setting():
    p = _pattern(source_language=None, podcast_id=None)
    bundle, rejected, _, _omitted = build_bundle([42], _bundle_db(p, settings={'whisper_language': 'en'}))
    assert not rejected
    assert bundle['patterns'][0]['source_language'] == 'en'


def test_feed_override_wins_over_global_setting():
    p = _pattern(source_language=None, podcast_id='example-podcast')
    db = _bundle_db(p, {'example-podcast': {'language_override': 'fr'}}, {'whisper_language': 'en'})
    bundle, _, _, _omitted = build_bundle([42], db)
    assert bundle['patterns'][0]['source_language'] == 'fr'


def test_pattern_language_wins_over_feed_and_global():
    p = _pattern(source_language='de', podcast_id='example-podcast')
    db = _bundle_db(p, {'example-podcast': {'language_override': 'fr'}}, {'whisper_language': 'en'})
    bundle, _, _, _omitted = build_bundle([42], db)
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


def test_unused_check_is_skipped_without_a_window():
    p = _pattern(is_active=1, created_at=OLD, last_matched_at=None)
    assert _run(p, days=None)[3] == []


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
