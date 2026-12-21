"""A client rebuilt after another worker's settings save must use fresh settings."""
import unittest
from unittest.mock import patch

from tests.app_bootstrap import bootstrap
bootstrap('llm_stale_settings_test_')

import llm_client
from database import Database


class TestClientRebuildUsesFreshSettings(unittest.TestCase):
    def setUp(self):
        self.db = Database()
        self.db.set_setting('llm_provider', 'ollama')
        self.db.set_setting('ollama_num_ctx', '8192')
        self.db.set_setting('provider_config_revision', '1')
        llm_client._client_cache.clear()
        llm_client._circuit_breakers.clear()
        llm_client.clear_settings_cache()

    def tearDown(self):
        llm_client._client_cache.clear()
        llm_client._circuit_breakers.clear()
        llm_client.clear_settings_cache()

    def test_cross_worker_save_with_expired_revision_only(self):
        first = llm_client.get_client_for_provider('ollama')
        self.assertEqual(first._ollama_num_ctx, 8192)

        # Another worker saved: DB changes, this worker's cache is untouched
        # except that the revision entry has expired.
        self.db.set_setting('ollama_num_ctx', '32768')
        self.db.set_setting('provider_config_revision', '2')
        llm_client._provider_cache.delete('provider_config_revision')

        second = llm_client.get_client_for_provider('ollama')
        self.assertIsNot(first, second)
        self.assertEqual(second._ollama_num_ctx, 32768)
        self.assertEqual(second._config_revision, '2')

    def test_fast_path_does_not_clear_settings_cache_or_rebuild(self):
        first = llm_client.get_client_for_provider('ollama')
        with patch.object(llm_client, 'clear_settings_cache') as clear, \
                patch.object(llm_client, '_build_client') as build:
            second = llm_client.get_client_for_provider('ollama')
        self.assertIs(first, second)
        clear.assert_not_called()
        build.assert_not_called()


if __name__ == '__main__':
    unittest.main()
