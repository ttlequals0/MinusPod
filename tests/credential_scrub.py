"""Remove provider credentials and endpoints from os.environ before any app module reads them."""
import os

# Credentials, tokens and endpoint/provider selectors read from the environment in src/.
SCRUBBED_ENV_VARS = (
    'ANTHROPIC_API_KEY', 'ANTHROPIC_BASE_URL',
    'OPENAI_API_KEY', 'OPENAI_BASE_URL',
    'OPENROUTER_API_KEY', 'OPENROUTER_BASE_URL',
    'OLLAMA_API_KEY', 'TYPESAFE_API_KEY',
    'SYSTEMONE_API_KEY', 'SYSTEMONE_BASE_URL',
    'LLM_PROVIDER',
    'WHISPER_API_KEY', 'WHISPER_API_BASE_URL', 'WHISPER_API_MODEL', 'WHISPER_BACKEND',
    'PODCAST_INDEX_API_KEY', 'PODCAST_INDEX_API_SECRET',
    'SENTRY_DSN', 'RATE_LIMIT_STORAGE_URI', 'MINUSPOD_SETUP_TOKEN',
)


def scrub():
    for name in SCRUBBED_ENV_VARS:
        os.environ.pop(name, None)


scrub()
