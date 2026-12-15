"""Tests for multi-provider LLM pricing system."""
import threading
from concurrent.futures import ThreadPoolExecutor
import json
from unittest.mock import patch, MagicMock

from tests.app_bootstrap import bootstrap

bootstrap('pricing_test_')

from config import normalize_model_key


class TestNormalizeModelKey:
    """Test model name normalization for pricing lookups."""

    def test_anthropic_versioned(self):
        assert normalize_model_key('claude-sonnet-4-5-20250929') == 'claudesonnet45'

    def test_anthropic_unversioned(self):
        assert normalize_model_key('claude-sonnet-4-6') == 'claudesonnet46'

    def test_openrouter_prefixed(self):
        assert normalize_model_key('anthropic/claude-sonnet-4-5') == 'claudesonnet45'

    def test_display_name_with_dots(self):
        assert normalize_model_key('Claude Sonnet 4.5') == 'claudesonnet45'

    def test_gpt_model(self):
        assert normalize_model_key('gpt-4o-mini') == 'gpt4omini'

    def test_gpt_versioned(self):
        assert normalize_model_key('gpt-4o-2024-05-13') == 'gpt4o'

    def test_groq_model(self):
        assert normalize_model_key('llama-3.3-70b-versatile') == 'llama3370bversatile'

    def test_deepseek_model(self):
        assert normalize_model_key('deepseek-chat') == 'deepseekchat'

    def test_openrouter_with_provider_prefix(self):
        assert normalize_model_key('google/gemini-2.0-flash') == 'gemini20flash'

    def test_claude_opus_versioned(self):
        assert normalize_model_key('claude-opus-4-5-20251101') == 'claudeopus45'

    def test_claude_opus_unversioned(self):
        assert normalize_model_key('claude-opus-4-6') == 'claudeopus46'

    def test_matching_across_sources(self):
        """Versioned and unversioned names for same model should produce same key."""
        assert normalize_model_key('claude-sonnet-4-5-20250929') == normalize_model_key('claude-sonnet-4-5')

    def test_display_name_matches_api_id(self):
        """Display name from pricepertoken should match API model ID."""
        assert normalize_model_key('Claude Sonnet 4.5') == normalize_model_key('claude-sonnet-4-5')

    def test_openrouter_prefix_stripped(self):
        """OpenRouter prefixed ID should match bare ID."""
        assert normalize_model_key('anthropic/claude-sonnet-4-5') == normalize_model_key('claude-sonnet-4-5')

    def test_empty_string(self):
        assert normalize_model_key('') == ''

    def test_date_only_stripped(self):
        """Date suffix at end should be stripped."""
        assert normalize_model_key('model-20240101') == 'model'

    def test_mid_string_date_not_stripped(self):
        """Date-like patterns not at end should be kept."""
        assert normalize_model_key('model-20240101-beta') == 'model20240101beta'

    def test_non_date_suffix_not_stripped(self):
        """Non-date numeric suffixes should not be stripped."""
        assert normalize_model_key('model-v10000101') == 'modelv10000101'

    def test_openrouter_free_suffix_stripped(self):
        assert normalize_model_key('z-ai/glm-4.5-air:free') == 'glm45air'

    def test_openrouter_beta_suffix_stripped(self):
        assert normalize_model_key('anthropic/claude-sonnet-4-5:beta') == 'claudesonnet45'

    def test_colon_suffix_with_digits_not_stripped(self):
        """Suffix containing digits does not match alpha-only regex, so it is kept."""
        assert normalize_model_key('model:v2-large') == 'modelv2large'


def _book_call(db, model_id, input_tokens, output_tokens):
    """One billable ledger attempt, the live counter writer; (cost, row)."""
    attempt_id = db.begin_llm_attempt(
        run_id='run-pricing', podcast_id=None, episode_id=None,
        phase_key='detection', invoking_pass=1, provider_key='anthropic',
        configured_model=model_id)
    cost = db.finalize_llm_attempt(
        attempt_id, state='success', input_tokens=input_tokens,
        output_tokens=output_tokens)
    row = db.get_connection().execute(
        "SELECT cost_source, cost_usd FROM llm_call_usage WHERE attempt_id = ?",
        (attempt_id,)).fetchone()
    return cost, row


class TestModelPricingOverrides:
    def test_positive_override_precedes_catalog(self, temp_db):
        temp_db.upsert_fetched_pricing([{
            'match_key': normalize_model_key('local-model'),
            'raw_model_id': 'local-model',
            'display_name': 'Local Model',
            'input_cost_per_mtok': 1.0,
            'output_cost_per_mtok': 2.0,
        }], source='litellm')
        temp_db.merge_model_pricing_overrides({
            'local-model': {
                'inputCostPerMtok': 4.0,
                'outputCostPerMtok': 8.0,
            },
        })

        cost, _row = _book_call(temp_db, 'local-model', 1_000_000, 500_000)

        assert cost == 8.0

    def test_explicit_zero_is_free_not_unknown(self, temp_db):
        """A 0/0 override is a priced-as-free call, not a missing rate."""
        temp_db.merge_model_pricing_overrides({
            'free-model': {
                'inputCostPerMtok': 0.0,
                'outputCostPerMtok': 0.0,
            },
        })

        cost, row = _book_call(temp_db, 'free-model', 1000, 500)

        assert cost == 0.0
        assert row['cost_source'] == 'explicit_zero'

    def test_normalized_model_id_uses_override(self, temp_db):
        temp_db.merge_model_pricing_overrides({
            'vendor/local-model-20260911': {
                'inputCostPerMtok': 2.0,
                'outputCostPerMtok': 6.0,
            },
        })

        cost, _row = _book_call(temp_db, 'local-model', 500_000, 500_000)

        assert cost == 4.0

    def test_ambiguous_normalized_override_requires_exact_id(self, temp_db):
        overrides = {
            'vendor-a/local-model': {
                'inputCostPerMtok': 1.0,
                'outputCostPerMtok': 2.0,
            },
            'vendor-b/local-model': {
                'inputCostPerMtok': 3.0,
                'outputCostPerMtok': 4.0,
            },
        }

        assert temp_db.get_model_pricing_override(
            'vendor-a/local-model', overrides) == overrides['vendor-a/local-model']
        assert temp_db.get_model_pricing_override('local-model', overrides) is None

    def test_override_cache_rate_exports_only_when_set(self, temp_db):
        temp_db.merge_model_pricing_overrides({
            'with-cache': {'inputCostPerMtok': 1.0, 'outputCostPerMtok': 2.0,
                           'cacheReadCostPerMtok': 0.25},
            'without-cache': {'inputCostPerMtok': 3.0, 'outputCostPerMtok': 4.0,
                              'cacheReadCostPerMtok': None},
        })
        overrides = temp_db.get_model_pricing_overrides()
        assert overrides['with-cache']['cacheReadCostPerMtok'] == 0.25
        assert overrides['without-cache'] == {
            'inputCostPerMtok': 3.0, 'outputCostPerMtok': 4.0}

    def test_model_listing_carries_override_cache_rate(self, temp_db):
        from unittest.mock import patch
        from api import _enrich_models_with_pricing
        temp_db.merge_model_pricing_overrides({
            'cached-local': {'inputCostPerMtok': 1.0, 'outputCostPerMtok': 2.0,
                             'cacheReadCostPerMtok': 0.25},
        })
        models = [{'id': 'cached-local', 'name': 'Cached'}]
        with patch('api.get_database', return_value=temp_db):
            _enrich_models_with_pricing(models)
        assert models[0]['cacheReadCostPerMtok'] == 0.25
        assert models[0]['pricingSource'] == 'operator'

    def test_concurrent_partial_override_merges_preserve_both_models(self, temp_db):
        barrier = threading.Barrier(2)

        def merge(model_id, rate):
            barrier.wait()
            temp_db.merge_model_pricing_overrides({
                model_id: {
                    'inputCostPerMtok': rate,
                    'outputCostPerMtok': rate,
                },
            })

        with ThreadPoolExecutor(max_workers=2) as executor:
            futures = [
                executor.submit(merge, 'model-a', 1.0),
                executor.submit(merge, 'model-b', 2.0),
            ]
            for future in futures:
                future.result()

        assert temp_db.get_model_pricing_overrides() == {
            'model-a': {'inputCostPerMtok': 1.0, 'outputCostPerMtok': 1.0},
            'model-b': {'inputCostPerMtok': 2.0, 'outputCostPerMtok': 2.0},
        }

    def test_summary_keeps_recorded_cost_after_override_changes(self, temp_db):
        temp_db.merge_model_pricing_overrides({
            'local-model': {
                'inputCostPerMtok': 1.0,
                'outputCostPerMtok': 2.0,
            },
        })
        _book_call(temp_db, 'local-model', 1_000_000, 1_000_000)
        temp_db.merge_model_pricing_overrides({
            'local-model': {
                'inputCostPerMtok': 10.0,
                'outputCostPerMtok': 20.0,
            },
        })

        summary = temp_db.get_token_usage_summary()

        assert summary['totalCost'] == 3.0
        assert summary['models'][0]['totalCost'] == 3.0
        assert summary['models'][0]['inputCostPerMtok'] == 10.0
        assert summary['models'][0]['outputCostPerMtok'] == 20.0

    def test_uncatalogued_model_books_unknown_cost(self, temp_db):
        """No override and no catalog row leaves the spend visibly unknown
        rather than silently priced at zero."""
        cost, row = _book_call(temp_db, 'uncatalogued-model', 1000, 500)

        assert cost == 0.0
        assert row['cost_source'] == 'unknown'
        assert row['cost_usd'] is None




class TestGetPricingSources:
    """Test the ordered pricing-source chain."""

    def test_ollama_chain_is_free_only(self):
        from config import get_pricing_sources
        chain = get_pricing_sources('ollama')
        assert [s['type'] for s in chain] == ['free']

    def test_anthropic_chain_pricepertoken_then_filtered_litellm(self):
        from config import get_pricing_sources
        chain = get_pricing_sources('anthropic')
        assert [s['type'] for s in chain] == ['pricepertoken', 'litellm']
        assert chain[1]['provider_filter'] == 'anthropic'

    def test_openrouter_chain_native_then_litellm(self):
        from config import get_pricing_sources
        chain = get_pricing_sources('openrouter')
        assert [s['type'] for s in chain] == ['openrouter_api', 'litellm']
        assert 'provider_filter' not in chain[1]

    def test_known_openai_domain_chain_pricepertoken_then_litellm(self):
        from config import get_pricing_sources
        chain = get_pricing_sources('openai-compatible', 'https://api.openai.com/v1')
        assert [s['type'] for s in chain] == ['pricepertoken', 'litellm']

    def test_martllm_domain_chain_uses_its_model_list_then_litellm(self):
        from config import get_pricing_sources
        chain = get_pricing_sources('openai-compatible', 'https://api.martllm.com/v1')
        assert [s['type'] for s in chain] == ['openrouter_api', 'litellm']
        assert chain[0]['url'] == 'https://api.martllm.com/v1/models'

    def test_llmtr_domain_chain_uses_its_model_list_then_litellm(self):
        from config import get_pricing_sources
        chain = get_pricing_sources('openai-compatible', 'https://llmtr.com/v1')
        assert [s['type'] for s in chain] == ['openrouter_api', 'litellm']
        assert chain[0]['url'] == 'https://llmtr.com/v1/models'

    def test_unknown_public_domain_chain_is_litellm_unfiltered(self):
        from config import get_pricing_sources
        chain = get_pricing_sources('openai-compatible', 'https://mystery.example.com/v1')
        assert [s['type'] for s in chain] == ['litellm']
        assert 'provider_filter' not in chain[0]

    def test_localhost_chain_is_litellm(self):
        from config import get_pricing_sources
        chain = get_pricing_sources('openai-compatible', 'http://localhost:11434/v1')
        assert [s['type'] for s in chain] == ['litellm']

    def test_rfc1918_chain_is_litellm(self):
        from config import get_pricing_sources
        chain = get_pricing_sources('openai-compatible', 'http://192.168.1.10:8000/v1')
        assert [s['type'] for s in chain] == ['litellm']


class TestPricingSourceMode:
    """Test pricing_source_mode override (auto/litellm/free)."""

    def test_mode_free_returns_free_for_any_provider(self):
        from config import get_pricing_sources
        with patch('config._get_pricing_source_mode', return_value='free'):
            assert [s['type'] for s in get_pricing_sources('openai-compatible', 'http://192.168.1.10/v1')] == ['free']
            assert [s['type'] for s in get_pricing_sources('anthropic')] == ['free']
            assert [s['type'] for s in get_pricing_sources('openrouter')] == ['free']

    def test_mode_litellm_returns_litellm_for_any_provider(self):
        from config import get_pricing_sources
        with patch('config._get_pricing_source_mode', return_value='litellm'):
            assert [s['type'] for s in get_pricing_sources('anthropic')] == ['litellm']
            assert [s['type'] for s in get_pricing_sources('openai-compatible', 'https://api.openai.com/v1')] == ['litellm']

    def test_mode_auto_ollama_still_free(self):
        from config import get_pricing_sources
        with patch('config._get_pricing_source_mode', return_value='auto'):
            chain = get_pricing_sources('ollama')
        assert [s['type'] for s in chain] == ['free']

    def test_mode_auto_lan_is_litellm(self):
        from config import get_pricing_sources
        with patch('config._get_pricing_source_mode', return_value='auto'):
            chain = get_pricing_sources('openai-compatible', 'http://192.168.1.10:8000/v1')
        assert [s['type'] for s in chain] == ['litellm']

    def test_db_error_falls_back_to_auto(self):
        from config import _get_pricing_source_mode
        # Verify _get_pricing_source_mode handles its own exception path
        with patch('database.Database', side_effect=Exception('db gone')):
            result = _get_pricing_source_mode()
        assert result == 'auto'


class TestFetchPricingChain:
    """Test chain fetch: merge precedence, gap-fill, per-source failure."""

    def _row(self, key, in_cost, out_cost):
        return {
            'match_key': key, 'raw_model_id': key, 'display_name': key,
            'input_cost_per_mtok': in_cost, 'output_cost_per_mtok': out_cost,
        }

    def test_first_source_wins_on_key_collision(self):
        from pricing_fetcher import fetch_pricing_chain
        with patch('pricing_fetcher.fetch_openrouter_pricing',
                   return_value=[self._row('claudesonnet5', 3.0, 15.0)]), \
             patch('pricing_fetcher.fetch_litellm_pricing',
                   return_value=[self._row('claudesonnet5', 99.0, 99.0)]):
            merged = fetch_pricing_chain([
                {'type': 'openrouter_api', 'url': 'x'},
                {'type': 'litellm'},
            ])
        by_key = {m['match_key']: m for m in merged}
        assert by_key['claudesonnet5']['input_cost_per_mtok'] == 3.0

    def test_missing_cache_rate_is_filled_from_later_source(self):
        from pricing_fetcher import fetch_pricing_chain
        first = self._row('a', 1.0, 1.0)
        first['cache_read_cost_per_mtok'] = None
        later = self._row('a', 9.0, 9.0)
        later['cache_read_cost_per_mtok'] = 0.5
        with patch('pricing_fetcher.fetch_openrouter_pricing', return_value=[first]), \
             patch('pricing_fetcher.fetch_litellm_pricing', return_value=[later]):
            merged = fetch_pricing_chain([
                {'type': 'openrouter_api', 'url': 'x'},
                {'type': 'litellm'},
            ])
        row = merged[0]
        assert row['cache_read_cost_per_mtok'] == 0.5
        assert row['input_cost_per_mtok'] == 1.0
        assert row['_source'] == 'openrouter_api'

    def test_existing_cache_rate_is_kept(self):
        from pricing_fetcher import fetch_pricing_chain
        first = {**self._row('a', 1.0, 1.0), 'cache_read_cost_per_mtok': 0.1}
        later = {**self._row('a', 9.0, 9.0), 'cache_read_cost_per_mtok': 0.5}
        with patch('pricing_fetcher.fetch_openrouter_pricing', return_value=[first]), \
             patch('pricing_fetcher.fetch_litellm_pricing', return_value=[later]):
            merged = fetch_pricing_chain([
                {'type': 'openrouter_api', 'url': 'x'},
                {'type': 'litellm'},
            ])
        assert merged[0]['cache_read_cost_per_mtok'] == 0.1

    def test_later_source_fills_gap(self):
        from pricing_fetcher import fetch_pricing_chain
        with patch('pricing_fetcher.fetch_openrouter_pricing',
                   return_value=[self._row('a', 1.0, 1.0)]), \
             patch('pricing_fetcher.fetch_litellm_pricing',
                   return_value=[self._row('a', 9.0, 9.0), self._row('b', 2.0, 2.0)]):
            merged = fetch_pricing_chain([
                {'type': 'openrouter_api', 'url': 'x'},
                {'type': 'litellm'},
            ])
        by_key = {m['match_key']: m for m in merged}
        assert by_key['a']['input_cost_per_mtok'] == 1.0
        assert by_key['b']['input_cost_per_mtok'] == 2.0

    def test_per_source_failure_continues(self):
        from pricing_fetcher import fetch_pricing_chain
        with patch('pricing_fetcher.fetch_openrouter_pricing',
                   side_effect=Exception('timeout')), \
             patch('pricing_fetcher.fetch_litellm_pricing',
                   return_value=[self._row('b', 2.0, 2.0)]):
            merged = fetch_pricing_chain([
                {'type': 'openrouter_api', 'url': 'x'},
                {'type': 'litellm'},
            ])
        assert {m['match_key'] for m in merged} == {'b'}

    def test_failing_martllm_list_fetch_still_yields_litellm_rows(self):
        from config import get_pricing_sources
        from pricing_fetcher import fetch_pricing_chain
        chain = get_pricing_sources('openai-compatible', 'https://api.martllm.com/v1')
        with patch('pricing_fetcher.safe_get', side_effect=OSError('connection refused')) as get, \
             patch('pricing_fetcher.fetch_litellm_pricing',
                   return_value=[self._row('b', 2.0, 2.0)]):
            merged = fetch_pricing_chain(chain)
        assert get.call_args.args[0] == 'https://api.martllm.com/v1/models'
        assert [(m['match_key'], m['_source']) for m in merged] == [('b', 'litellm')]


class TestKunavoPricing:
    def test_only_the_openai_compatible_host_uses_the_feed_in_auto_mode(self):
        from config import get_pricing_sources

        base = 'https://api.kunavo.com/v1'
        with patch('config._get_pricing_source_mode', return_value='auto'):
            assert [s['type'] for s in get_pricing_sources('openai-compatible', base)] == ['kunavo', 'litellm']
            other = get_pricing_sources('openai-compatible', 'https://api.kunavo.com.example/v1')
            assert other == [{'type': 'litellm'}]
        for mode in ('free', 'litellm'):
            with patch('config._get_pricing_source_mode', return_value=mode):
                assert get_pricing_sources('openai-compatible', base) == [{'type': mode}]

    def test_base_rates_are_already_per_million_and_litellm_fills_gaps(self):
        from pricing_fetcher import fetch_pricing_chain

        price = {'unit': 'per_1m_tokens', 'input': 0.7, 'output': 3.5, 'cache_read': 0.07,
                 'long_context': {'input': 1.4, 'output': 7}}
        chat = {'id': 'chat-a', 'name': 'Chat A', 'endpoint': 'chat', 'pricing': price}
        models = [
            None, dict(chat, id='missing', pricing={}), dict(chat, id='video', endpoint='video'),
            dict(chat, id='image', pricing=dict(price, unit='per_image')),
            dict(chat, id='partial', pricing=dict(price, output=None)),
            dict(chat, id='negative', pricing=dict(price, input=-1)),
            dict(chat, id='invalid', pricing=dict(price, output=True)), chat,
            dict(chat, id='chat-b', pricing=dict(price, input=0, cache_read=None)),
        ]
        body = json.dumps({'currency': 'USD', 'models': models}).encode()
        fallback = [{'match_key': key, 'input_cost_per_mtok': 9, 'cache_read_cost_per_mtok': 1}
                    for key in ('chata', 'chatb', 'partial')]
        with patch('pricing_fetcher._fetch_capped_body', return_value=body) as fetch, \
             patch('pricing_fetcher.fetch_litellm_pricing', return_value=fallback):
            rows = fetch_pricing_chain([{'type': 'kunavo'}, {'type': 'litellm'}])
        fetch.assert_called_once_with('https://kunavo.com/pricing.json')
        a, b, other = rows
        assert a == {'raw_model_id': 'chat-a', 'match_key': 'chata', 'display_name': 'Chat A',
                     'input_cost_per_mtok': 0.7, 'output_cost_per_mtok': 3.5,
                     'cache_read_cost_per_mtok': 0.07, '_source': 'kunavo'}
        assert b['input_cost_per_mtok'] == 0 and b['cache_read_cost_per_mtok'] == 1
        assert other['_source'] == 'litellm'

    def test_unsupported_currency_or_unavailable_feed_keeps_litellm(self):
        from pricing_fetcher import fetch_pricing_chain

        model = {'id': 'x', 'endpoint': 'chat',
                 'pricing': {'unit': 'per_1m_tokens', 'input': 1, 'output': 2}}
        euro = json.dumps({'currency': 'EUR', 'models': [model]}).encode()
        with patch('pricing_fetcher._fetch_capped_body', side_effect=[euro, OSError('offline')]) as fetch, \
             patch('pricing_fetcher.fetch_litellm_pricing', return_value=[{'match_key': 'x'}]):
            for _ in range(2):
                rows = fetch_pricing_chain([{'type': 'kunavo'}, {'type': 'litellm'}])
                assert rows == [{'match_key': 'x', '_source': 'litellm'}]
            assert fetch.call_count == 2


class TestPricePerTokenScraper:
    """Test the pricepertoken.com HTML scraper."""

    def test_parse_provider_page_layout(self):
        """Test scraping a provider-style page (Model | Context | Input | Output)."""
        from pricing_fetcher import fetch_pricepertoken_pricing

        html = """
        <html><body>
        <table>
            <tr><th>Model</th><th>Context</th><th>Input</th><th>Output</th></tr>
            <tr><td><a href="/m">Claude Sonnet 4.5</a></td><td>200K</td><td>$3.000</td><td>$15.000</td></tr>
            <tr><td>Claude Haiku 4.5</td><td>200K</td><td>$1.000</td><td>$5.000</td></tr>
        </table>
        </body></html>
        """
        with patch('pricing_fetcher.safe_get') as mock_get:
            mock_resp = MagicMock()
            mock_resp.iter_content = MagicMock(return_value=[html.encode()])
            mock_resp.raise_for_status = MagicMock()
            mock_get.return_value = mock_resp

            results = fetch_pricepertoken_pricing('https://pricepertoken.com/pricing-page/provider/anthropic')

        assert len(results) == 2
        assert results[0]['display_name'] == 'Claude Sonnet 4.5'
        assert results[0]['input_cost_per_mtok'] == 3.0
        assert results[0]['output_cost_per_mtok'] == 15.0
        assert results[0]['match_key'] == normalize_model_key('Claude Sonnet 4.5')

    def test_parse_endpoint_page_layout(self):
        """Test scraping an endpoint-style page (Provider | Model | Context | Speed | Input/1M | Output/1M)."""
        from pricing_fetcher import fetch_pricepertoken_pricing

        html = """
        <html><body>
        <table>
            <tr><th>Provider</th><th>Model</th><th>Context</th><th>Speed</th><th>Input/1M</th><th>Output/1M</th></tr>
            <tr><td>Groq</td><td>llama-3.3-70b</td><td>128K</td><td>fast</td><td>$0.590</td><td>$0.790</td></tr>
        </table>
        </body></html>
        """
        with patch('pricing_fetcher.safe_get') as mock_get:
            mock_resp = MagicMock()
            mock_resp.iter_content = MagicMock(return_value=[html.encode()])
            mock_resp.raise_for_status = MagicMock()
            mock_get.return_value = mock_resp

            results = fetch_pricepertoken_pricing('https://pricepertoken.com/endpoints/groq')

        assert len(results) == 1
        assert results[0]['display_name'] == 'llama-3.3-70b'
        assert results[0]['input_cost_per_mtok'] == 0.59
        assert results[0]['output_cost_per_mtok'] == 0.79

    def test_no_table_returns_empty(self):
        from pricing_fetcher import fetch_pricepertoken_pricing

        with patch('pricing_fetcher.safe_get') as mock_get:
            mock_resp = MagicMock()
            mock_resp.iter_content = MagicMock(return_value=[b'<html><body><p>No data</p></body></html>'])
            mock_resp.raise_for_status = MagicMock()
            mock_get.return_value = mock_resp

            results = fetch_pricepertoken_pricing('https://pricepertoken.com/pricing-page/provider/test')

        assert results == []

    def test_missing_columns_returns_empty(self):
        """Table without required model/input/output headers returns empty."""
        from pricing_fetcher import fetch_pricepertoken_pricing

        html = """
        <html><body>
        <table>
            <tr><th>Name</th><th>Speed</th><th>Context</th></tr>
            <tr><td>SomeModel</td><td>fast</td><td>128K</td></tr>
        </table>
        </body></html>
        """
        with patch('pricing_fetcher.safe_get') as mock_get:
            mock_resp = MagicMock()
            mock_resp.iter_content = MagicMock(return_value=[html.encode()])
            mock_resp.raise_for_status = MagicMock()
            mock_get.return_value = mock_resp

            results = fetch_pricepertoken_pricing('https://pricepertoken.com/pricing-page/provider/test')

        assert results == []

    def test_dash_prices_skipped(self):
        from pricing_fetcher import fetch_pricepertoken_pricing

        html = """
        <html><body>
        <table>
            <tr><th>Model</th><th>Input</th><th>Output</th></tr>
            <tr><td>FreeModel</td><td>-</td><td>-</td></tr>
            <tr><td>PaidModel</td><td>$1.000</td><td>$2.000</td></tr>
        </table>
        </body></html>
        """
        with patch('pricing_fetcher.safe_get') as mock_get:
            mock_resp = MagicMock()
            mock_resp.iter_content = MagicMock(return_value=[html.encode()])
            mock_resp.raise_for_status = MagicMock()
            mock_get.return_value = mock_resp

            results = fetch_pricepertoken_pricing('https://pricepertoken.com/pricing-page/provider/test')

        assert len(results) == 1
        assert results[0]['display_name'] == 'PaidModel'


class TestOpenRouterFetcher:
    """Test OpenRouter API pricing fetcher."""

    def test_fetch_openrouter_pricing(self):
        from pricing_fetcher import fetch_openrouter_pricing

        mock_data = {
            'data': [
                {
                    'id': 'anthropic/claude-sonnet-4-5',
                    'name': 'Claude Sonnet 4.5',
                    'pricing': {
                        'prompt': '0.000003',    # $3/Mtok
                        'completion': '0.000015',  # $15/Mtok
                    }
                },
                {
                    'id': 'free/model',
                    'name': 'Free Model',
                    'pricing': {
                        'prompt': '0',
                        'completion': '0',
                    }
                },
            ]
        }

        with patch('pricing_fetcher.safe_get') as mock_get:
            mock_resp = MagicMock()
            mock_resp.iter_content = MagicMock(return_value=[json.dumps(mock_data).encode()])
            mock_resp.raise_for_status = MagicMock()
            mock_get.return_value = mock_resp

            results = fetch_openrouter_pricing()

        # Both models returned (free models stored with $0 pricing)
        assert len(results) == 2
        assert results[0]['raw_model_id'] == 'anthropic/claude-sonnet-4-5'
        assert results[0]['display_name'] == 'Claude Sonnet 4.5'
        assert results[0]['input_cost_per_mtok'] == 3.0
        assert results[0]['output_cost_per_mtok'] == 15.0
        assert results[0]['match_key'] == normalize_model_key('anthropic/claude-sonnet-4-5')
        assert results[1]['raw_model_id'] == 'free/model'
        assert results[1]['input_cost_per_mtok'] == 0.0
        assert results[1]['output_cost_per_mtok'] == 0.0


    def test_openrouter_format_list_fetched_from_source_url(self):
        from pricing_fetcher import _fetch_single_source

        mock_data = {
            'data': [
                {
                    'id': 'deepseek/deepseek-v4-flash',
                    'display_name': 'DeepSeek V4 Flash',
                    'pricing': {
                        'prompt': '0.0000001',       # $0.10/Mtok
                        'completion': '0.0000002',   # $0.20/Mtok
                        'input_cache_read': '0.00000001',
                    }
                },
            ]
        }

        with patch('pricing_fetcher.safe_get') as mock_get:
            mock_resp = MagicMock()
            mock_resp.iter_content = MagicMock(return_value=[json.dumps(mock_data).encode()])
            mock_resp.raise_for_status = MagicMock()
            mock_get.return_value = mock_resp

            results = _fetch_single_source(
                {'type': 'openrouter_api', 'url': 'https://api.martllm.com/v1/models'})

        assert mock_get.call_args.args[0] == 'https://api.martllm.com/v1/models'
        assert len(results) == 1
        assert results[0]['raw_model_id'] == 'deepseek/deepseek-v4-flash'
        assert results[0]['input_cost_per_mtok'] == 0.1
        assert results[0]['output_cost_per_mtok'] == 0.2
        assert results[0]['cache_read_cost_per_mtok'] == 0.01


class TestSeedDefaultPricing:
    """Test the fallback pricing seeder using a lightweight in-memory DB."""

    def _create_test_db(self):
        """Create a minimal in-memory DB with model_pricing table."""
        import sqlite3
        conn = sqlite3.connect(':memory:')
        conn.row_factory = sqlite3.Row
        conn.execute("""
            CREATE TABLE model_pricing (
                model_id TEXT PRIMARY KEY,
                match_key TEXT,
                raw_model_id TEXT,
                display_name TEXT NOT NULL,
                input_cost_per_mtok REAL NOT NULL,
                output_cost_per_mtok REAL NOT NULL,
                cache_read_cost_per_mtok REAL,
                source TEXT DEFAULT 'legacy',
                updated_at TEXT DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
            )
        """)
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_model_pricing_match_key ON model_pricing(match_key)"
        )
        conn.commit()
        return conn

    def test_seed_default_pricing(self):
        """seed_default_pricing should insert DEFAULT_MODEL_PRICING entries."""
        from database.settings import SettingsMixin, DEFAULT_MODEL_PRICING

        conn = self._create_test_db()
        mixin = SettingsMixin()
        mixin.get_connection = lambda: conn

        mixin.seed_default_pricing()

        rows = conn.execute("SELECT * FROM model_pricing").fetchall()
        assert len(rows) == len(DEFAULT_MODEL_PRICING)
        for row in rows:
            assert row['source'] == 'default'
            assert row['match_key'] is not None

    def test_upsert_overwrites_defaults(self):
        """upsert_fetched_pricing should overwrite default-sourced entries."""
        from database.settings import SettingsMixin

        conn = self._create_test_db()
        mixin = SettingsMixin()
        mixin.get_connection = lambda: conn

        # Seed a default entry
        mixin.seed_default_pricing()

        # Upsert with new pricing
        mixin.upsert_fetched_pricing([{
            'match_key': normalize_model_key('claude-sonnet-4-5'),
            'raw_model_id': 'claude-sonnet-4-5',
            'display_name': 'Claude Sonnet 4.5 (Updated)',
            'input_cost_per_mtok': 99.0,
            'output_cost_per_mtok': 199.0,
        }], source='pricepertoken')

        row = conn.execute(
            "SELECT * FROM model_pricing WHERE match_key = ?",
            (normalize_model_key('claude-sonnet-4-5'),)
        ).fetchone()
        assert row['input_cost_per_mtok'] == 99.0
        assert row['source'] == 'pricepertoken'

    def test_upsert_updates_source_on_conflict(self):
        """A second upsert for the same match_key updates source to reflect new provenance."""
        from database.settings import SettingsMixin

        conn = self._create_test_db()
        mixin = SettingsMixin()
        mixin.get_connection = lambda: conn

        row = {
            'match_key': 'testmodel',
            'raw_model_id': 'test-model',
            'display_name': 'Test Model',
            'input_cost_per_mtok': 1.0,
            'output_cost_per_mtok': 2.0,
        }
        mixin.upsert_fetched_pricing([row], source='openrouter_api')
        assert conn.execute("SELECT source FROM model_pricing WHERE match_key='testmodel'").fetchone()['source'] == 'openrouter_api'

        mixin.upsert_fetched_pricing([{**row, 'input_cost_per_mtok': 1.5}], source='litellm')
        r = conn.execute("SELECT source, input_cost_per_mtok FROM model_pricing WHERE match_key='testmodel'").fetchone()
        assert r['source'] == 'litellm'
        assert r['input_cost_per_mtok'] == 1.5

    def test_backfill_fills_gap_left_by_live_fetch(self):
        """A live fetch missing claudeopus48 gets it backfilled at 5/25 (source=default)."""
        from database.settings import SettingsMixin

        conn = self._create_test_db()
        mixin = SettingsMixin()
        mixin.get_connection = lambda: conn

        # Live source publishes everything except Opus 4.8 (too new to be listed).
        mixin.upsert_fetched_pricing([{
            'match_key': 'claudeopus4',
            'raw_model_id': 'claude-opus-4',
            'display_name': 'Claude Opus 4',
            'input_cost_per_mtok': 15.0,
            'output_cost_per_mtok': 75.0,
        }], source='pricepertoken')

        # Backfill defaults -> fills the claudeopus48 gap, leaves live rows intact.
        mixin.seed_default_pricing()

        opus48 = conn.execute(
            "SELECT * FROM model_pricing WHERE match_key = 'claudeopus48'"
        ).fetchone()
        assert opus48 is not None
        assert opus48['input_cost_per_mtok'] == 5.0
        assert opus48['output_cost_per_mtok'] == 25.0
        assert opus48['source'] == 'default'

        # Live Opus 4.0 row untouched (DO NOTHING did not clobber it).
        opus4 = conn.execute(
            "SELECT * FROM model_pricing WHERE match_key = 'claudeopus4'"
        ).fetchone()
        assert opus4['input_cost_per_mtok'] == 15.0
        assert opus4['source'] == 'pricepertoken'


class TestClaudeBackfillGate:
    """Test the unconditional Claude-defaults backfill gate."""

    def _db(self, settings):
        db = MagicMock()
        db.get_setting.side_effect = lambda k: settings.get(k)
        return db

    def test_anthropic_provider_always_backfills(self):
        from pricing_fetcher import _should_backfill_claude_defaults
        assert _should_backfill_claude_defaults(self._db({}), 'anthropic') is True

    def test_openai_compatible_with_claude_model_backfills(self):
        from pricing_fetcher import _should_backfill_claude_defaults
        db = self._db({'claude_model': 'claude-sonnet-5'})
        assert _should_backfill_claude_defaults(db, 'openai-compatible') is True

    def test_openai_compatible_non_claude_model_does_not_backfill(self):
        from pricing_fetcher import _should_backfill_claude_defaults
        db = self._db({'claude_model': 'gpt-4o', 'chapters_model': 'gpt-4o-mini'})
        assert _should_backfill_claude_defaults(db, 'openai-compatible') is False

    def test_verification_model_claude_triggers_backfill(self):
        from pricing_fetcher import _should_backfill_claude_defaults
        db = self._db({'claude_model': 'gpt-4o', 'verification_model': 'claude-opus-4-8'})
        assert _should_backfill_claude_defaults(db, 'openai-compatible') is True


class TestRefreshFreeModeSkipsSeeding:
    """mode=free suppresses both the live fetch and default seeding."""

    def _make_db(self):
        db = MagicMock()
        db.get_pricing_last_updated.return_value = None
        db.get_model_pricing.return_value = []
        return db

    def test_free_mode_with_claude_model_no_backfill(self):
        import pricing_fetcher
        db = self._make_db()
        db.get_setting.side_effect = lambda k: 'claude-sonnet-5' if k == 'claude_model' else None
        with patch('config._get_pricing_source_mode', return_value='free'), \
             patch('pricing_fetcher.get_pricing_sources',
                   return_value=[{'type': 'free'}]), \
             patch('llm_client.get_effective_provider', return_value='anthropic'), \
             patch('llm_client.get_effective_base_url', return_value=''), \
             patch('database.Database', return_value=db):
            pricing_fetcher.refresh_pricing_if_stale(force=True)
        db.seed_default_pricing.assert_not_called()

    def test_free_mode_empty_table_stays_empty(self):
        import pricing_fetcher
        db = self._make_db()
        db.get_setting.return_value = None
        with patch('config._get_pricing_source_mode', return_value='free'), \
             patch('pricing_fetcher.get_pricing_sources',
                   return_value=[{'type': 'free'}]), \
             patch('llm_client.get_effective_provider', return_value='openai-compatible'), \
             patch('llm_client.get_effective_base_url', return_value='http://localhost:11434/v1'), \
             patch('database.Database', return_value=db):
            pricing_fetcher.refresh_pricing_if_stale(force=True)
        db.seed_default_pricing.assert_not_called()
        db.upsert_fetched_pricing.assert_not_called()


class TestRefreshBackfillOnFailure:
    """Backfill runs even when the live fetch returns nothing (Claude configured)."""

    def test_seed_called_when_fetch_empty_and_claude_configured(self):
        import pricing_fetcher
        db = MagicMock()
        db.get_setting.side_effect = lambda k: 'claude-sonnet-5' if k == 'claude_model' else None
        db.get_model_pricing.return_value = []
        with patch('pricing_fetcher.fetch_pricing_chain', return_value=[]), \
             patch('pricing_fetcher.get_pricing_sources',
                   return_value=[{'type': 'litellm'}]), \
             patch('llm_client.get_effective_provider', return_value='openai-compatible'), \
             patch('llm_client.get_effective_base_url', return_value='https://x.example.com/v1'), \
             patch('database.Database', return_value=db):
            pricing_fetcher.refresh_pricing_if_stale(force=True)
        # Empty table -> seed once for the empty-table branch, once for the Claude gate.
        assert db.seed_default_pricing.call_count >= 1


class TestPricingFetcher:
    """Test the unified pricing fetcher."""





class TestParsePrice:
    """Test price parsing helper."""

    def test_dollar_prefix(self):
        from pricing_fetcher import _parse_price
        assert _parse_price('$3.000') == 3.0

    def test_no_prefix(self):
        from pricing_fetcher import _parse_price
        assert _parse_price('3.000') == 3.0

    def test_dash(self):
        from pricing_fetcher import _parse_price
        assert _parse_price('-') is None

    def test_double_dash(self):
        from pricing_fetcher import _parse_price
        assert _parse_price('--') is None

    def test_na(self):
        from pricing_fetcher import _parse_price
        assert _parse_price('N/A') is None

    def test_empty(self):
        from pricing_fetcher import _parse_price
        assert _parse_price('') is None

    def test_free(self):
        from pricing_fetcher import _parse_price
        assert _parse_price('free') == 0.0
        assert _parse_price('Free') == 0.0

    def test_whitespace(self):
        from pricing_fetcher import _parse_price
        assert _parse_price('  $1.500  ') == 1.5

    def test_comma_thousands(self):
        from pricing_fetcher import _parse_price
        assert _parse_price('$1,000.000') == 1000.0


class TestCallLlmForWindowRetry:
    """Test per-window retry logic in _call_llm_for_window."""

    def test_non_retryable_error_skips_per_window_retry(self):
        """Non-retryable errors (auth, forbidden) should not trigger per-window retry."""
        from unittest.mock import MagicMock, patch
        from ad_detector import AdDetector

        detector = AdDetector.__new__(AdDetector)
        detector._llm_client = MagicMock()

        # Simulate auth error (non-retryable)
        auth_error = Exception("401 Unauthorized: invalid API key")
        detector._llm_client.messages_create.side_effect = auth_error

        with patch('utils.llm_call.is_retryable_error', return_value=False), \
             patch('utils.llm_call.calculate_backoff', return_value=0.0):
            response, error = detector._call_llm_for_window(
                model="test-model", system_prompt="test", prompt="test",
                max_retries=1, llm_timeout=10, slug="test", episode_id="ep1",
                window_label="Window 1",
                pass_name="ad_detection_pass_1",
            )

        assert response is None
        assert error is auth_error
        # Non-retryable errors break immediately on first attempt (no retries at all)
        assert detector._llm_client.messages_create.call_count == 1

    def test_retryable_error_triggers_per_window_retry(self):
        """Retryable errors should trigger per-window retry with backoff."""
        from unittest.mock import MagicMock, patch
        from ad_detector import AdDetector

        detector = AdDetector.__new__(AdDetector)
        detector._llm_client = MagicMock()

        transient_error = Exception("500 Internal Server Error")
        success_response = MagicMock()
        # Fail on primary attempts, then succeed on per-window retry
        detector._llm_client.messages_create.side_effect = [
            transient_error, transient_error, success_response
        ]

        with patch('utils.llm_call.is_retryable_error', return_value=True), \
             patch('utils.llm_call.calculate_backoff', return_value=0.0), \
             patch('utils.llm_call.time.sleep'):
            response, error = detector._call_llm_for_window(
                model="test-model", system_prompt="test", prompt="test",
                max_retries=1, llm_timeout=10, slug="test", episode_id="ep1",
                window_label="Window 1",
                pass_name="ad_detection_pass_1",
            )

        assert response is success_response
        assert error is None


class TestEmptyCompletionGuard:
    """Empty LLM completions are retried and surfaced as failed, not '[]' (issue #358)."""

    @staticmethod
    def _resp(content):
        from unittest.mock import MagicMock
        r = MagicMock()
        r.content = content
        return r

    def test_completion_is_empty_helper(self):
        from utils.llm_call import _completion_is_empty
        assert _completion_is_empty(self._resp(None)) is True
        assert _completion_is_empty(self._resp("")) is True
        assert _completion_is_empty(self._resp("  \n ")) is True
        assert _completion_is_empty(self._resp("[]")) is False

    def test_persistently_empty_completion_fails_window(self):
        from unittest.mock import MagicMock, patch
        from ad_detector import AdDetector
        from utils.llm_call import EmptyCompletionError

        detector = AdDetector.__new__(AdDetector)
        detector._llm_client = MagicMock()
        detector._llm_client.messages_create.return_value = self._resp("")

        with patch('utils.llm_call.calculate_backoff', return_value=0.0), \
             patch('utils.llm_call.time.sleep'):
            response, error = detector._call_llm_for_window(
                model="test-model", system_prompt="s", prompt="p",
                max_retries=1, llm_timeout=10, slug="t", episode_id="ep1",
                window_label="Window 1", pass_name="ad_detection_pass_1",
            )

        assert response is None
        assert isinstance(error, EmptyCompletionError)
        # It retried rather than accepting the first empty response.
        assert detector._llm_client.messages_create.call_count > 1

    def test_empty_then_valid_completion_succeeds(self):
        from unittest.mock import MagicMock, patch
        from ad_detector import AdDetector

        detector = AdDetector.__new__(AdDetector)
        detector._llm_client = MagicMock()
        good = self._resp("[]")
        detector._llm_client.messages_create.side_effect = [self._resp(""), good]

        with patch('utils.llm_call.calculate_backoff', return_value=0.0), \
             patch('utils.llm_call.time.sleep'):
            response, error = detector._call_llm_for_window(
                model="test-model", system_prompt="s", prompt="p",
                max_retries=1, llm_timeout=10, slug="t", episode_id="ep1",
                window_label="Window 1", pass_name="ad_detection_pass_1",
            )

        assert response is good
        assert error is None

    def test_valid_empty_array_is_not_a_failure(self):
        # '[]' is a real "no ads" answer, not an empty completion.
        from unittest.mock import MagicMock, patch
        from ad_detector import AdDetector

        detector = AdDetector.__new__(AdDetector)
        detector._llm_client = MagicMock()
        resp = self._resp("[]")
        detector._llm_client.messages_create.return_value = resp

        with patch('utils.llm_call.time.sleep'):
            response, error = detector._call_llm_for_window(
                model="test-model", system_prompt="s", prompt="p",
                max_retries=1, llm_timeout=10, slug="t", episode_id="ep1",
                window_label="Window 1", pass_name="ad_detection_pass_1",
            )

        assert response is resp
        assert error is None
        assert detector._llm_client.messages_create.call_count == 1


class TestGetModelPricingSourceFilter:
    """Test get_model_pricing with source filter."""

    def _create_test_db(self):
        import sqlite3
        conn = sqlite3.connect(':memory:')
        conn.row_factory = sqlite3.Row
        conn.execute("""
            CREATE TABLE model_pricing (
                model_id TEXT PRIMARY KEY,
                match_key TEXT,
                raw_model_id TEXT,
                display_name TEXT NOT NULL,
                input_cost_per_mtok REAL NOT NULL,
                output_cost_per_mtok REAL NOT NULL,
                cache_read_cost_per_mtok REAL,
                source TEXT DEFAULT 'legacy',
                updated_at TEXT DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
            )
        """)
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_model_pricing_match_key ON model_pricing(match_key)"
        )
        return conn

    def test_source_filter(self):
        from database.settings import SettingsMixin

        conn = self._create_test_db()
        mixin = SettingsMixin()
        mixin.get_connection = lambda: conn

        mixin.seed_default_pricing()
        # All seeded entries have source='default'
        all_rows = mixin.get_model_pricing()
        default_rows = mixin.get_model_pricing(source='default')
        other_rows = mixin.get_model_pricing(source='pricepertoken')

        assert len(all_rows) > 0
        assert len(default_rows) == len(all_rows)
        assert len(other_rows) == 0


class TestLiteLLMFallback:
    """Tests for the LiteLLM pricing JSON fallback source."""

    SAMPLE_JSON = {
        "sample_spec": {
            "input_cost_per_token": 0.0,
            "output_cost_per_token": 0.0,
            "litellm_provider": "sample",
        },
        "claude-opus-4-6": {
            "input_cost_per_token": 0.000015,
            "output_cost_per_token": 0.000075,
            "cache_read_input_token_cost": 0.0000015,
            "litellm_provider": "anthropic",
        },
        "gpt-4o": {
            "input_cost_per_token": 0.0000025,
            "output_cost_per_token": 0.00001,
            "cache_read_input_token_cost": 0.00000125,
            "litellm_provider": "openai",
        },
        "bad-cache": {
            "input_cost_per_token": 0.000001,
            "output_cost_per_token": 0.000002,
            "cache_read_input_token_cost": "oops",
            "litellm_provider": "openai",
        },
        "inf-cache": {
            "input_cost_per_token": 0.000001,
            "output_cost_per_token": 0.000002,
            "cache_read_input_token_cost": "inf",
            "litellm_provider": "openai",
        },
        "embedding-model": {
            "output_vector_size": 1536,
            "litellm_provider": "openai",
        },
        "malformed-entry": {
            "input_cost_per_token": "not-a-number",
            "output_cost_per_token": 0.00001,
            "litellm_provider": "openai",
        },
    }

    def _mock_resp(self):
        resp = MagicMock()
        resp.iter_content = MagicMock(return_value=[json.dumps(self.SAMPLE_JSON).encode()])
        resp.raise_for_status = MagicMock()
        return resp

    def test_parses_and_skips_sample_spec(self):
        from pricing_fetcher import fetch_litellm_pricing

        with patch('pricing_fetcher.safe_get', return_value=self._mock_resp()):
            results = fetch_litellm_pricing()

        ids = [r['raw_model_id'] for r in results]
        assert 'sample_spec' not in ids
        assert 'claude-opus-4-6' in ids
        assert 'gpt-4o' in ids
        # embedding entry skipped (missing input_cost_per_token)
        assert 'embedding-model' not in ids
        # malformed entry skipped (bad float)
        assert 'malformed-entry' not in ids

    def test_converts_per_token_to_per_mtok(self):
        from pricing_fetcher import fetch_litellm_pricing

        with patch('pricing_fetcher.safe_get', return_value=self._mock_resp()):
            results = fetch_litellm_pricing()
        claude = next(r for r in results if r['raw_model_id'] == 'claude-opus-4-6')
        assert claude['input_cost_per_mtok'] == 15.0
        assert claude['output_cost_per_mtok'] == 75.0

    def _fetch(self):
        from pricing_fetcher import fetch_litellm_pricing
        with patch('pricing_fetcher.safe_get', return_value=self._mock_resp()):
            return fetch_litellm_pricing()

    def test_cache_read_rate_is_parsed_per_mtok(self):
        rows = {r['raw_model_id']: r for r in self._fetch()}
        assert rows['gpt-4o']['cache_read_cost_per_mtok'] == 1.25
        assert rows['claude-opus-4-6']['cache_read_cost_per_mtok'] == 1.5

    def test_unparseable_cache_rate_keeps_the_row_without_it(self):
        rows = {r['raw_model_id']: r for r in self._fetch()}
        assert rows['bad-cache']['cache_read_cost_per_mtok'] is None
        assert rows['bad-cache']['input_cost_per_mtok'] == 1.0

    def test_infinite_cache_rate_is_dropped(self):
        rows = {r['raw_model_id']: r for r in self._fetch()}
        assert rows['inf-cache']['cache_read_cost_per_mtok'] is None

    def test_provider_filter(self):
        from pricing_fetcher import fetch_litellm_pricing

        with patch('pricing_fetcher.safe_get', return_value=self._mock_resp()):
            anthropic_only = fetch_litellm_pricing(provider_filter='anthropic')
        assert [r['raw_model_id'] for r in anthropic_only] == ['claude-opus-4-6']


class TestOpenRouterCacheRate:
    PAYLOAD = {'data': [
        {'id': 'acme/cached', 'name': 'Cached',
         'pricing': {'prompt': '0.000003', 'completion': '0.000015',
                     'input_cache_read': '0.0000003'}},
        {'id': 'acme/plain', 'name': 'Plain',
         'pricing': {'prompt': '0.000001', 'completion': '0.000002'}},
        {'id': 'acme/negative', 'name': 'Negative',
         'pricing': {'prompt': '0.000001', 'completion': '0.000002',
                     'input_cache_read': '-0.1'}},
        {'id': 'acme/junk', 'name': 'Junk',
         'pricing': {'prompt': '0.000001', 'completion': '0.000002',
                     'input_cache_read': 'inf'}},
    ]}

    def _fetch(self):
        from pricing_fetcher import fetch_openrouter_pricing
        with patch('pricing_fetcher._fetch_capped_body',
                   return_value=json.dumps(self.PAYLOAD).encode()):
            return {r['raw_model_id']: r for r in fetch_openrouter_pricing()}

    def test_cache_read_rate_is_parsed_per_mtok(self):
        assert self._fetch()['acme/cached']['cache_read_cost_per_mtok'] == 0.3

    def test_absent_negative_or_infinite_rate_is_none(self):
        rows = self._fetch()
        for model in ('acme/plain', 'acme/negative', 'acme/junk'):
            assert rows[model]['cache_read_cost_per_mtok'] is None
