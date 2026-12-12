# LLM Providers

[< Docs index](README.md) | [Project README](../README.md)

---

## Contents

- [Hardware for a fully local setup](#hardware-for-a-fully-local-setup)
- [Using Anthropic directly](#using-anthropic-directly)
- [Using Claude Code Wrapper (Max Subscription)](#using-claude-code-wrapper-max-subscription)
- [Using Ollama (Local or Cloud)](#using-ollama-local-or-cloud)
- [Using OpenRouter](#using-openrouter)
- [Using MartLLM](#using-martllm)
- [Using LLMTR](#using-llmtr)
- [Using Atlara](#using-atlara)
- [Using System One](#using-system-one)
- [Running without an LLM](#running-without-an-llm)
- [Per-Stage Providers](#per-stage-providers)
- [LLM Pricing](#llm-pricing)
- [Custom model pricing](#custom-model-pricing)
- [Reviewer Calibration Self-Test](#reviewer-calibration-self-test)

MinusPod uses an LLM to find ads in the transcript, to check the cut audio for leftovers, and to write chapters. The model can be a hosted API, a model on your own hardware through Ollama, or [none at all](#running-without-an-llm).

## Hardware for a fully local setup

No GPU is required. The CPU image transcribes on the CPU, and ad detection can run without an LLM or against a hosted API.

To run the LLM on your own GPU through Ollama, size the card for the detection model, which is the largest one MinusPod loads:

| GPU VRAM | Detection model |
|----------|-----------------|
| 8 GB | `qwen3:8b` Q4_K_M, entry level |
| 12 GB | `qwen3:14b` Q4_K_M, recommended |
| 24 GB | `qwen3.5:27b` or `qwen3.5:35b` Q4_K_M |

The verification and chapter models are smaller and load one at a time, so they do not add to that figure. These sizes come from author testing, not a benchmark. The full tables are in [Local Ollama Models](#local-ollama-models-by-vram-tier).

Local transcription on the same card needs room too: about 2 GB for faster-whisper `small` and 5 to 6 GB for `large-v3` ([Memory Requirements](installation.md#memory-requirements)). The transcription model stays loaded for 30 minutes after its last use by default, so budget for both at once, or transcribe on the CPU or a remote backend.

Video walkthrough: two provider slots, a model per stage, failover, and the spend ledger from provider down to a single episode. The portrait cut and the file are in [Videos](videos/README.md).

https://github.com/user-attachments/assets/87741bcb-35b4-4712-9f91-36207a697cd5

## Using Anthropic directly

Select Anthropic and save an API key under Settings > AI and transcription > LLM provider. Each stage can use its own model. MinusPod chooses a tool-call format that the selected model supports. Models that reject forced tool calls use automatic tool choice with a strict schema. A response without the requested tool result follows the normal bounded retry policy; its token usage still counts.

Temperature is not sent to Anthropic. API version 2026-10-21 removed the parameter on every model, so Anthropic stages run at the model default.

### Reasoning settings

Under LLM tunables, use **Reasoning budget** for models that accept manual thinking budgets, such as Claude 4.5 and 4.6. Use **Reasoning effort** for adaptive-only models, including Opus 4.7, Opus 4.8, and Claude 5 models. MinusPod sends the applicable setting for the model assigned to each stage. Both values persist when switching models or providers.

Leave effort blank to use the configured default; without an environment default, the provider decides. `none` disables thinking where supported; models that require thinking use low effort instead. A numeric budget is not converted into an effort level. Model restrictions follow [Anthropic's thinking API](https://platform.claude.com/docs/en/build-with-claude/thinking).

### Prompt caching

MinusPod requests a 5-minute cache for static Anthropic system prompts. Transcript snippets and other per-call messages remain outside that cache boundary. Caching is automatic; there is no setting to enable it. Short prompts may not meet the provider's minimum cache size, and a changed prompt or expired cache causes a miss. See [Anthropic's prompt caching guide](https://platform.claude.com/docs/en/build-with-claude/prompt-caching).

Input token totals include cache reads and writes. Processing history reports these counts separately as subsets of input tokens. For direct Anthropic calls, estimated cost uses the model's cache-read discount and the 5-minute cache-write rate. For OpenAI-compatible and OpenRouter calls, cached input tokens bill at the model's cache read rate when the pricing catalog or an operator override supplies one, and at the full input rate otherwise. The Stats page shows the resulting cache hit rate (cache reads over input tokens) per model, per run and per contributing call. A provider-reported cost takes precedence; calls without known pricing remain unpriced.

## Using Claude Code Wrapper (Max Subscription)

The [Claude Code OpenAI Wrapper](https://github.com/ttlequals0/claude-code-openai-wrapper) lets you run on a Claude Max subscription instead of API credits.

**Quick Start:**

1. Start the wrapper service:
   ```bash
   docker compose --profile wrapper up -d
   ```

2. Authenticate with Claude (first time only):
   ```bash
   docker compose --profile wrapper run --rm claude-wrapper claude auth login
   ```

3. Configure minuspod to use the wrapper by updating your `.env`:
   ```bash
   LLM_PROVIDER=openai-compatible
   OPENAI_BASE_URL=http://claude-wrapper:8000/v1
   OPENAI_API_KEY=not-needed
   ```

4. Restart minuspod:
   ```bash
   docker compose up -d minuspod
   ```

**Other OpenAI-Compatible Endpoints:**

The `openai-compatible` provider can work with other endpoints by configuring `OPENAI_BASE_URL` and `OPENAI_API_KEY` accordingly. Select models under Settings > AI and transcription > AI models, or use `OPENAI_MODEL` to seed unset model settings.

**Example `.env` for OpenAI-compatible mode:**

```bash
# LLM Configuration (OpenAI-compatible)
LLM_PROVIDER=openai-compatible
OPENAI_BASE_URL=http://claude-wrapper:8000/v1
OPENAI_API_KEY=not-needed

# Server Configuration
BASE_URL=http://localhost:8000
```

`OPENAI_MODEL` is optional. It seeds any unset detection, verification, and chapters model; later Settings choices take precedence.

## Using Ollama (Local or Cloud)

[Ollama](https://ollama.com) is an alternative to the Anthropic API. MinusPod supports both flavors:

- **Local** (`http://host:11434`): no auth, no API costs, nothing leaves the machine.
- **Cloud** (`https://ollama.com/api`): same OpenAI-compatible endpoints, with `Authorization: Bearer <key>` on every request. Free tier works for this pipeline. Grab a key at [ollama.com/settings/keys](https://ollama.com/settings/keys).

Configuration is identical either way: pick `Ollama` in Settings > AI and transcription > LLM provider, set the Base URL, and (for Cloud) paste the key. The key is stored encrypted. Leave it blank for local.

A **Test connection** button sits under the Base URL field for the Ollama and OpenAI Compatible providers. It hits the same `/models` route MinusPod uses to discover models (with the same automatic `/v1` suffix for Ollama), works without an API key, and tells you whether the failure is an unreachable host, a wrong path, or a rejected key. You can test a URL before saving it; a saved API key is only sent when the tested URL matches the saved one.

Anthropic and OpenRouter get the same button. Their endpoints are fixed, so the test checks whether this container can reach the provider and, if not, whether the cause is the network or the saved key.

### Heads up about Ollama Cloud model selection

Ollama Cloud's `/v1/models` advertises the full Ollama library, including previews and local-only tags that Cloud won't actually route. The dropdown shows whatever the endpoint returns, so entries like `gemma4:31b`, `kimi-k2:1t`, and `gpt-oss:120b` can appear but 404 when called.

If an episode processes with zero ads and the logs show `{"type":"error","error":{"type":"not_found_error"}}`, the model isn't really on Cloud. The reliable list is at [ollama.com/search?c=cloud](https://ollama.com/search?c=cloud). Cross-check the base name (before the `:`) before saving.

### Setup

1. Install and start Ollama on your host machine
2. Pull a model (see recommendations below): `ollama pull qwen3:14b`
3. Update your `docker-compose.yml`:

```yaml
environment:
  - LLM_PROVIDER=ollama
  - OPENAI_BASE_URL=http://host.docker.internal:11434/v1
  - OPENAI_MODEL=qwen3:14b
```

> **Linux users:** `host.docker.internal` doesn't resolve by default on Linux. Add `extra_hosts: ["host.docker.internal:host-gateway"]` to your Docker service definition.

The `OPENAI_API_KEY` variable is not required for Ollama. Token counts will still be tracked in the UI but cost will always show as $0.00, which is accurate since local inference is free.

---

### Recommended Models

> **Note:** LLMs are non-deterministic. The same prompt against the same model can yield different ads on different runs. The picks below are starting points.

#### Cloud LLMs (benchmark-tested)

These come from the [offline LLM benchmark](../benchmarks/llm/) included in this repo. The benchmark runs each candidate model against a corpus of human-verified episodes and scores accuracy (F0.5 and F1 at IoU >= 0.5), JSON compliance, latency, and per-episode cost. Full per-model breakdown (precision, recall, boundary accuracy, calibration, latency tail, token efficiency, cross-model agreement) is in [`benchmarks/llm/results/report.md`](../benchmarks/llm/results/report.md). Want to expand the corpus or test more models? See [`benchmarks/llm/CONTRIBUTING.md`](../benchmarks/llm/CONTRIBUTING.md).

The report ranks by F0.5, which weights precision twice as heavily as recall. The pipeline cuts the segments it flags, so a false positive (cutting real content) is a worse failure than a missed ad. F1 is shown next to it.

| Use case | Model | F0.5 | F1 | Cost / episode | Why |
|---|---|---:|---:|---:|---|
| Best accuracy overall | `claude-haiku-4-5` (Anthropic direct) | 0.908 | 0.920 | $1.08 | Tops the table with perfect JSON compliance and a clean pass on both no-ad controls. p50 latency is 24.2s, which is fine for MinusPod's offline pipeline but rules out interactive use. The top tier also holds `qwen/qwen3.5-plus-02-15`, `google/gemini-3.5-flash-lite`, `claude-sonnet-4-6`, the Gemini Flash line, the Grok line, and `mistralai/mistral-medium-3-5`; they trade wins across episodes, so pick among them on speed and cost. Between the two Gemini Flash entries, 3.7 costs $0.64 per episode against 3.6's $1.44 while statistically tied, so there is no reason to pick 3.6. |
| Fast and reliable | `google/gemini-3.5-flash-lite` (via OpenRouter) | 0.860 | 0.851 | $0.36 | p50 0.7s, perfect JSON compliance, clean on both no-ad controls, and third overall, inside the top tier at a tenth of the frontier price. The production pick when you want speed and low cost without giving up accuracy. |
| Best Anthropic-direct at low latency | `claude-sonnet-4-6` | 0.859 | 0.866 | $3.24 | Fourth overall, p50 4.1s versus Haiku's 24.2s, perfect JSON compliance, clean on both no-ad controls. For Anthropic-key users who want faster turnaround than Haiku 4.5; both Opus 4.8 ($5.37/episode) and Opus 5 ($5.38/episode) score lower. |
| Cheapest viable | `qwen/qwen3.7-flash` (via OpenRouter) | 0.767 | 0.774 | $0.07 | Best F0.5 per dollar (10.58) among models with no reliability flags. JSON compliance 0.96 and clean on both no-ad controls. p50 10.1s. A few cheaper models rank higher on raw F0.5/$, but all of them either false-positive on the no-ad controls or return brittle JSON. |


Caveats:
- Corpus size, trial counts, statistical tiering, and how F0.5 and F1 are scored are covered in [`benchmarks/llm/results/report.md`](../benchmarks/llm/results/report.md), linked above.
- The sweep ran against a frozen system prompt, `benchmarks/llm/prompts/2026-08.txt`, not the live one. Reproducing these numbers needs that file, via `benchmark run --snapshot`.
- Provider-side content moderation can take episodes out of a model's reach entirely. One roster model was refused on 15.2% of its calls because the provider's filter blocked explicit transcripts, losing a quarter of the ads in the two affected episodes. If your library includes explicit shows, check [`benchmarks/llm/results/parse-and-moderation.md`](../benchmarks/llm/results/parse-and-moderation.md) before picking a model.

#### Local Ollama Models (by VRAM tier)

The offline benchmark in [`benchmarks/llm/`](../benchmarks/llm/) covers cloud-hosted models (OpenRouter, Anthropic direct). Local Ollama runs are not in that sweep. The recommendations below come from author testing, not a structured benchmark, so verify them on your own content.

Models are loaded sequentially, not concurrently; VRAM requirements are not additive between passes.

##### Pass 1: First Pass Detection

Hardest task. Contextual reasoning, host-read ads, new sponsors. Use your best model here.

| VRAM | Model | Quantization | Notes |
|------|-------|--------------|-------|
| 8GB | `qwen3:8b` | Q4_K_M | Entry level. Handles standard sponsor reads well. |
| 12GB | `qwen3:14b` | Q4_K_M | Best quality-to-VRAM ratio. **Recommended.** |
| 16GB | `qwen3:14b` | Q5_K_M | Higher quality quant; use if you have headroom. |
| 24GB | `qwen3.5:27b` | Q4_K_M | Strong contextual reasoning. 256K context. |
| 24GB | `qwen3.5:35b` | Q4_K_M | Best quality under 40GB. 256K context. |
| 40GB+ | `qwen3.5:122b` | Q4_K_M | Author's best local option for hard cases. Not yet measured in the cloud benchmark. |

##### Verification Pass

Easier task. Looks for remnants in already-cut audio. Speed matters more than raw accuracy.

| VRAM | Model | Quantization | Notes |
|------|-------|--------------|-------|
| 8GB | `qwen3:4b` | Q8_0 | Fast, good JSON compliance. Verification prompt is simpler. |
| 12GB | `qwen3:8b` | Q5_K_M | Strong JSON compliance, faster than 14B. |
| 16GB | `mistral-nemo:12b` | Q4_K_M | Excellent JSON reliability, fast inference. |
| 24GB | `qwen3:14b` | Q5_K_M | Overkill for verification but uses available VRAM productively. |

##### Ad Reviewer

The reviewer is opt-in, so it has no table. It judges each proposed cut once, so run it on the strongest model you can load, at least the one you chose for pass 1. See [Per-Stage Providers](#per-stage-providers).

##### Chapters

Simplest task. Summarization only, no structured detection. Minimize VRAM usage and latency.

| VRAM | Model | Quantization | Notes |
|------|-------|--------------|-------|
| Any | `qwen3:4b` | Q4_K_M | Sufficient for summarization. Fast. |
| Any | `phi4-mini` | Q4_K_M | Lean alternative, strong instruction following. |
| Any | `llama3.2:3b` | Q4_K_M | Smallest viable option if VRAM is tight. |

> **Example split for 16GB VRAM:** Pass 1 -> `qwen3:14b Q5_K_M` / Verification -> `qwen3:8b Q5_K_M` / Chapters -> `qwen3:4b Q4_K_M`

> **Avoid models under 7B for production use.** JSON reliability drops sharply at smaller sizes, turning recoverable errors into silent detection failures. See [JSON Reliability Risks](#json-reliability-risks).

---

### Cloud vs. Local: What Changes

The LLM only sees host-read ads that blend into content, new sponsors not yet in the pattern database, and ambiguous mid-rolls without promo codes or URLs. Everything else (audio fingerprinting, text pattern matching, pre/post-roll heuristics, audio-signal enforcement) runs without an LLM and catches a substantial share of ads regardless of model.

| Content type | Cloud-vs-local impact |
|---|---|
| Standard sponsor reads with promo codes / vanity URLs | Minimal: patterns and fingerprinting cover most of these without the LLM |
| Heavy host-read or conversational ad integrations | Noticeable: requires strong contextual reasoning |
| Network-inserted brand-tagline ads (no promo code, no URL) | Moderate: these are usually under 30 seconds, and short ads are the weakest detection bucket for most models in the cloud benchmark, so don't expect local to outperform |
| New sponsors not in the pattern database | Moderate: depends heavily on model capability |

`qwen3:14b` locally is fine for standard sponsor reads. The gap to cloud-frontier shows up on conversational ad reads that lack clear transitions. To measure the gap on your own content, capture the episode (see [`benchmarks/llm/`](../benchmarks/llm/)) and compare predictions against your verified ground truth.

---

### JSON Reliability Risks

MinusPod's ad detection pipeline requires models to return structured JSON. The Anthropic API enforces this reliably. With Ollama or any open-weights serving, enforcement is model-dependent and failures are more likely.

Failure modes:

- **Malformed JSON**: missing brackets, trailing commas, unquoted keys. The parser tries direct parse, then markdown-fence extraction, then regex scan. Structurally broken JSON falls through all three.
- **Truncated output**: models under memory pressure or processing long transcript windows can cut off mid-response, leaving valid-looking but incomplete JSON.
- **Preamble text**: some models prefix their JSON with conversational text ("Sure, here are the ads I found:"). The parser usually strips this, but it adds fragility.

When a window fails to parse, those ads are silently missed. No UI error; the episode processes normally with gaps in detection coverage.

Cloud models vary widely on this. Benchmark JSON compliance ranges from 0.07 (`openai/o4-mini`, which buries JSON in reasoning chains) and 0.10 (`qwen/qwen3-8b`, which answers in prose) up to 1.00 (the Claude line, the Gemini 3.5 and 3.6 Flash models, Grok, Mistral Medium). See the JSON compliance chart in [`benchmarks/llm/results/report.md`](../benchmarks/llm/results/report.md), and [`parse-and-moderation.md`](../benchmarks/llm/results/parse-and-moderation.md) for what the failures actually look like.

Reducing the risk for local runs:

- Use a model of at least 7B parameters
- Prefer Qwen3 or Mistral families (consistently high JSON compliance in author testing)
- Don't run other GPU workloads concurrently; memory pressure increases truncation risk
- Watch the `extraction_method` field in processing logs

Healthy run signal: `extraction_method` reads `json_array_direct` for most calls. Fallback methods (`markdown_code_block`, `regex_*`) mean the model isn't returning clean JSON. Frequent fallback in production means you should upgrade the model.

## Using OpenRouter

[OpenRouter](https://openrouter.ai) is a unified API that routes to 200+ models (Claude, GPT, Gemini, open-weights) with one API key. OpenRouter also serves speech-to-text models at an OpenAI-compatible `/v1/audio/transcriptions` endpoint, so it can do transcription through the remote backend as well. See [Transcription > OpenRouter](transcription.md#openrouter).

### Setup

1. Get an API key from [openrouter.ai/keys](https://openrouter.ai/keys)
2. Add these to your `.env`, then start with `docker-compose.yml` (GPU) or `docker-compose.cpu.yml` (no GPU):

```bash
LLM_PROVIDER=openrouter
OPENROUTER_API_KEY=sk-or-v1-your-key-here
```

### Model Selection

No model ships by default: pick one in the Settings UI, or seed it with the `OPENAI_MODEL` env var; see its row in [Environment Variables](environment-variables.md#standard) for how seeding works.

Any [OpenRouter model ID](https://openrouter.ai/models) works:

- `anthropic/claude-sonnet-4-5`: Claude Sonnet via OpenRouter
- `openai/gpt-4o`: GPT-4o via OpenRouter
- `google/gemini-2.5-flash-preview`: Gemini Flash via OpenRouter
- `openrouter/free`: router alias that picks a free model per request
- `openrouter/auto`: router alias that picks the best model for the prompt

The `openrouter/free` and `openrouter/auto` aliases are not in OpenRouter's `/api/v1/models` list, so MinusPod adds them to the dropdown for you. Other unlisted model IDs can be typed straight into any model field (the "Type a model ID" link next to each dropdown), or seeded with `OPENAI_MODEL`.

All of these can be changed at runtime from the Settings UI. No container restart needed.

## Using MartLLM

[MartLLM](https://martllm.com) is an OpenAI-compatible API that reaches Claude, GPT, Gemini, DeepSeek, Qwen, Kimi, GLM and other models with one API key. It runs through the `openai-compatible` provider. Configure transcription separately (see [Transcription](transcription.md)).

### Setup

1. Create an API key at [martllm.com](https://martllm.com)
2. Add these to your `.env`, then start with `docker-compose.yml` (GPU) or `docker-compose.cpu.yml` (no GPU):

```bash
LLM_PROVIDER=openai-compatible
OPENAI_BASE_URL=https://api.martllm.com/v1
OPENAI_API_KEY=your-martllm-key
```

Enter the same values under Settings > AI and transcription > LLM provider by choosing OpenAI Compatible. **Test connection** works against `https://api.martllm.com/v1/models`, which needs no key.

### Model Selection

The model dropdown lists the models MartLLM currently serves. IDs use the `vendor/model` form, for example:

- `anthropic/claude-haiku-4.5`
- `anthropic/claude-sonnet-4.6`
- `google/gemini-3-flash`
- `deepseek/deepseek-v4-flash`

The full list with prices is at [martllm.com/models](https://martllm.com/models). Any ID can also be seeded with `OPENAI_MODEL`.

### Pricing

When `OPENAI_BASE_URL` points at `api.martllm.com`, MinusPod reads per-token input, output and cache-read rates from MartLLM's own `/v1/models` list (the same format as OpenRouter's), with LiteLLM filling any gaps. The rates are whatever that list reports. If the list cannot be fetched, LiteLLM pricing is used alone. An operator override still wins; see [LLM Pricing](#llm-pricing).

## Using LLMTR

[LLMTR](https://llmtr.com) is a prepaid OpenAI-compatible API that reaches Claude, GPT, Gemini, DeepSeek, Qwen and other models with one API key. It runs through the `openai-compatible` provider; no extra code path is involved. Configure transcription separately (see [Transcription](transcription.md)).

### Setup

1. Create an API key at [llmtr.com/dashboard/keys](https://llmtr.com/dashboard/keys)
2. Add these to your `.env`, then start with `docker-compose.yml` (GPU) or `docker-compose.cpu.yml` (no GPU):

```bash
LLM_PROVIDER=openai-compatible
OPENAI_BASE_URL=https://llmtr.com/v1
OPENAI_API_KEY=your-llmtr-key
```

Enter the same values under Settings > AI and transcription > LLM provider by choosing OpenAI Compatible. **Test connection** works against `https://llmtr.com/v1/models`, which needs no key.

### Model Selection

The model dropdown lists the models LLMTR currently serves. IDs use the `vendor/model` form, for example `qwen/qwen3.8-flash`. Any ID can also be seeded with `OPENAI_MODEL`. The full list, with per-token prices, is the public `https://llmtr.com/v1/models` response.

MinusPod uses the chat completions API, so pick a model whose `supported_endpoints` includes `/v1/chat/completions`; a few newer models in the list are Responses-only.

### Pricing

When `OPENAI_BASE_URL` points at `llmtr.com`, MinusPod reads per-token input, output and cache-read rates from LLMTR's own `/v1/models` list (the same format as OpenRouter's), with LiteLLM filling any gaps. The rates are whatever that list reports. If the list cannot be fetched, LiteLLM pricing is used alone. An operator override still wins; see [LLM Pricing](#llm-pricing).

## Using Atlara

[Atlara](https://atlara.ai) is a prepaid OpenAI-compatible API at `https://api.atlara.ai/v1`. One API key reaches open models (DeepSeek, GLM, Qwen) and Claude, GPT and Gemini. It runs through the `openai-compatible` provider; no extra code path is involved. Configure transcription separately (see [Transcription](transcription.md)).

### Setup

1. Create an API key at [cloud.atlara.ai](https://cloud.atlara.ai)
2. Add these to your `.env`, then start with `docker-compose.yml` (GPU) or `docker-compose.cpu.yml` (no GPU):

```bash
LLM_PROVIDER=openai-compatible
OPENAI_BASE_URL=https://api.atlara.ai/v1
OPENAI_API_KEY=your-atlara-key
```

Enter the same values under Settings > AI and transcription > LLM provider by choosing OpenAI Compatible. **Test connection** works against `https://api.atlara.ai/v1/models`, which needs the key, so save the key and base URL before testing.

### Model Selection

The model dropdown lists the models available to your key. Model IDs are case-sensitive, for example:

- `DeepSeek-V4.1-Flash`
- `GLM-5.3`
- `qwen/qwen3.8-27b`
- `claude-haiku-5.5`

The full list is at [atlara.ai/models](https://atlara.ai/models), and the API reference at [cloud.atlara.ai/docs](https://cloud.atlara.ai/docs). Any ID can also be seeded with `OPENAI_MODEL`.

### Pricing

Atlara's `/v1/models` list carries no prices, so cost tracking uses LiteLLM pricing where it knows the model ID; an operator override still wins. See [LLM Pricing](#llm-pricing).

## Using System One

Select TypeSafe or System One compatible under Settings > AI and transcription > LLM provider. Each slot keeps its own credentials, endpoint, and tuning profiles. TypeSafe uses a fixed endpoint. Compatible endpoints require their own base URL; `OPENAI_BASE_URL` is not reused. See [System One](system-one.md) for setup and manual migration from the Jev proxy.

Detection, verification, and the ad category pass are supported. System One and TypeSafe are not supported for the reviewer as of 2.103.1. The reviewer needs an LLM provider, and the settings API answers 400 when a change routes it to System One. Chapter generation and Pattern Cleanup require a chat provider. Disabled unsupported routes remain editable, but enabling or manually running them is blocked until the route is repaired. Failover supports chat providers only.

### System One request limits

System One tuning retains four profiles: TypeSafe and compatible settings for each credential slot. The logical request deadline covers every adapter stage, queue wait, retry, and upstream request. Each HTTP request also uses the slot timeout. The default logical deadline is 75 seconds; the default HTTP timeout is 60 seconds. Blank protocol caps remove local limits, but do not prevent upstream truncation. Truncated responses are rejected.

The per-slot retry setting controls retries after the initial request; TypeSafe and compatible providers default to two retries. Retries use the shared backoff policy. The first retry can honor a rate-limit reset or Retry-After hint, capped by the selected profile's maximum Retry-After wait. That cap defaults to 5 seconds and accepts zero, within the remaining logical deadline. Each actual HTTP attempt has its own usage record. Missing usage stays unknown.

The maximum concurrent operations setting defaults to 4 operations per process. Operations sharing a normalized endpoint and credential share capacity across slots and provider types. Conflicting profile limits use the stricter active or queued limit. This is not a cluster-wide limit. A local queue timeout sends no HTTP request and does not trigger the provider circuit breaker or chat failover.

System One preserves caller prompts, policy, and context in its structured questions. It ignores saved temperature, thinking budgets, token caps, JSON-schema settings, and Ollama context settings. Those values are retained for later chat routes. Use the dedicated System One controls for supported adapter tuning.

## Running without an LLM

An LLM is optional. Set the provider to **None** under Settings > AI and transcription > LLM provider, or start with `LLM_PROVIDER=none`. No API key, base URL or model is needed, and an episode is not marked failed or degraded because no model is set.

Without saved patterns or fingerprints, text and audio matching cannot find ads. Other model-free detectors still run. To teach pattern matching an ad, use Add ad in the ad editor, or confirm or adjust a detected marker (see User Corrections in [How It Works](how-it-works.md#pattern-learning)). Each saves a text pattern and, when the episode's original is retained, an audio fingerprint, so the next episode with the same ad is cut with no model. Confirm and adjust learn from the episode's word-timed transcript: on a transcript without word times (YouTube captions, a whisper API that returns none) they learn an edge segment whole but keep the pattern's times inside your span, and an episode without a stored transcript learns nothing. Fingerprints also come from Add audio to pattern on a text-pattern detection, from SponsorBlock marks on YouTube feeds, and from detections made before you switched to None. Synced community patterns add text patterns but no fingerprints. See [Audio fingerprints](how-it-works.md#audio-fingerprints).

Ads are then found by the detectors that need no model:

- Text patterns and audio fingerprints, the main detectors on a regular feed (see [Audio fingerprints](how-it-works.md#audio-fingerprints)), and audio cues
- The cross-fetch differential. A region is cut when another detector agrees and held for review otherwise.
- SponsorBlock marks, on YouTube feeds only. There is no LLM fallback when a video has no marks.

Transcription still runs, because text patterns need the transcript. Hold rules, cuts and publishing run unchanged. The ad reviewer is skipped, so holds that depend on a reviewer verdict, such as the reviewer boundary conflict, do not occur. An episode with no detections publishes uncut, or waits for review when manual approval is on for the feed or globally.

These parts do not run:

| Feature | Without an LLM |
|---------|----------------|
| LLM ad detection, the verification pass, the ad reviewer and the pre-roll and post-roll heuristics | Off, including phases assigned to the secondary provider |
| Chapter generation | Off. Publisher chapters and ad chapters are kept. A chapters mode of `generate` behaves like `auto`. |
| Pattern Cleanup and reviewer calibration | Do not run. A run in progress when you switch to None stops without recording an error. |
| Model lists in Settings | Empty |
| Failover status | LLM probes show as unknown with "LLM disabled" |
| Requests to a model provider or the price catalog | None are sent |

Three routes answer 409 with the code `llm_disabled`: `POST /api/v1/feeds/<slug>/episodes/<id>/regenerate-chapters`, `POST /api/v1/patterns/cleanup/run` and `POST /api/v1/system/model-pricing/refresh`. Listing models for another provider (`GET /api/v1/settings/models?provider=...`, and the models refresh for the secondary or failover slot) and the provider test routes stay available under None, so you can choose a model and check credentials before switching back. Nothing else contacts a provider.

Retry ad detection and Reprocess still work. They rerun the model-free detectors, so a newly added pattern is applied to an episode already processed. Retry ad detection reruns audio fingerprints and text patterns. Reprocess reruns the whole standard pipeline without the model calls.

On regular feeds, text and audio matching recognize saved patterns and do not learn recurring ads on their own. Audio cues and cross-fetch comparison can detect ads without a saved pattern.

Saved API keys and model choices are kept when you switch to None. When you switch to another provider, a stage keeps its model if its provider account is the one it used before None. Otherwise its model field is cleared. If the install started on None, only the stages that use the primary provider are cleared. None cannot be the secondary provider or the failover provider.

## Per-Stage Providers

MinusPod supports up to two full provider configurations: Provider A, and one optional Provider B with its own type, base URL, and API key. See [Provider B](configuration.md#provider-b). Each pipeline stage then picks one of the two, not a provider type directly. Settings > AI and transcription > AI models shows a slot selector next to each model selector:

- **Ad Detection Provider** - `Default (Provider A)` or `Provider B`. Provider B only appears in the list once it is enabled and configured.
- **Verification Provider** - `Same as detection` (default), `Default (Provider A)`, or `Provider B`. Pointing it at the other slot is useful for cost control (a cheap pass-2 sanity check) or comparing two providers' output on the same episode.
- **Chapters Provider** - `Same as detection` (default), `Default (Provider A)`, or `Provider B`, independent of the other two.

The Ad reviewer section (Settings > Detection) has its own slot selector, described in [Ad Reviewer](configuration.md#ad-reviewer). It lists only LLM providers and models. `Same as pass` inherits the provider and model of the pass being reviewed. `Provider A` or `Provider B` runs the reviewer on that slot instead and enables the Review Model selector for its catalog. If you enable the reviewer, give it a more capable model than detection and verification. Those passes run over every window of every episode and dominate token volume, while the reviewer judges each proposed cut once and decides its boundaries and holds. Pick a slot and a model; `Same as pass` would reuse the cheaper model.

[Pattern Cleanup](pattern-cleanup.md), under Settings > Detection > Pattern cleanup, also has its own provider and model selectors. Each can inherit detection's choice. Use a higher-quality model there: an approved pattern affects matches in many later episodes.

Switching a stage's slot only changes that stage. Model discovery re-runs for the newly selected slot, so the model dropdown next to it shows that slot's own catalog. Other stages keep their slot and model unless their provider account also changes.

When a provider type, custom endpoint, or stage route changes the account used by a stage, MinusPod clears that stage's saved model. Empty fields show a reminder to choose a model and stay blank after reload until you choose a replacement. A stage still accepts a hand-typed model ID (the "Type a model ID" link) for models a slot's catalog does not list. Changing only an API key keeps model selections. If a stage is set to Provider B and Provider B is later disabled, that stage falls back to Provider A until Provider B is turned back on.

Each slot needs its own API key and, where relevant, base URL configured under Settings > AI and transcription > LLM provider before a stage can use it; an unconfigured slot's model list comes back empty until credentials are saved. A stage routed to Provider B needs only Provider B's key, even when Provider A has none.

### Routing versus failover

Provider A and Provider B are two independent accounts a stage can be pointed at. Picking one at configuration time is routing: it is not a chain, and nothing at runtime moves a call from one to the other on its own. When a call fails, it retries against the same slot and endpoint, then gives up; the episode does not spill onto the other provider through routing alone. Credentials can change if a key is rotated between attempts; see [provider key rotation and active runs](configuration.md#rotating-or-clearing-a-provider-key). A rate-limit pause behaves the same way: the episode waits in the queue for that account's reset instead of rerouting.

The one time a stage's slot changes on its own, outside failover, is at configuration time: a stage set to Provider B while Provider B is disabled or has no type saved resolves to Provider A, and logs a warning once. That is a fail-safe for an incomplete configuration, evaluated when the route is resolved, not a response to an error.

A separate feature, failover, does move work between providers at runtime: a dedicated standby provider (and transcriber) takes over a slot when the active one is unreachable, times out, or rejects the key, model, or billing, then switches back once it recovers. See [Failover](failover.md) for triggers, mid-run behavior, health probes, and manual control.

System One routes do not participate in chat failover. Choose a supported chat provider for the standby account.

A run's routes are frozen when it starts, and a rotated key is picked up without a restart; see [Endpoint and model changes during an active run](configuration.md#endpoint-and-model-changes-during-an-active-run).

### Staying under an account's limits

Each slot has its own optional requests-per-minute, requests-per-day, and tokens-per-minute caps, counted per account rather than per provider type, so two accounts on the same provider throttle independently. The per-day counter resets at UTC midnight regardless of where you or the provider are. They are off by default. See [Manual request-rate limits](configuration.md#manual-request-rate-limits).

## LLM Pricing

MinusPod tracks token usage and cost for every LLM call. The Settings page and `GET /api/v1/system/token-usage` show per-model breakdowns.

### Custom model pricing

Settings > AI and transcription > AI models shows pricing fields for configured routes, including enabled standby and supported manual chapter and Cleanup models. Enter input and output rates in USD per 1 million tokens. A third optional field sets the cached input rate; leave it blank to bill cached input at the input rate. An operator override wins over catalog pricing and appears as `pricingSource: "operator"`. Leave both fields blank to use the catalog. Save both as `0` to mark a model explicitly free; missing pricing is different.

Inactive prices stay saved and reappear when those models are selected again. Recorded call costs stay unchanged.

### Where pricing data comes from

Pricing is fetched automatically based on your configured provider:

| Provider | Source | Method |
|----------|--------|--------|
| Anthropic | [pricepertoken.com](https://pricepertoken.com) | HTML scrape |
| OpenRouter | OpenRouter API (`/api/v1/models`) | JSON API |
| MartLLM (`api.martllm.com`) | MartLLM API (`/v1/models`) | JSON API |
| LLMTR (`llmtr.com`) | LLMTR API (`/v1/models`) | JSON API |
| OpenAI, Groq, Mistral, DeepSeek, xAI, Together, Fireworks, Perplexity, Google | [pricepertoken.com](https://pricepertoken.com) | HTML scrape |
| Ollama / localhost | N/A | Always $0 |
| TypeSafe | Fixed official Jev pricing | $0.042 USD per 1 million input tokens; output tokens are free |
| System One compatible | Operator pricing override | Unknown unless configured |

Pricing refreshes once every 24 hours in the background. You can also force a refresh with `POST /api/v1/system/model-pricing/refresh`, or view current rates with `GET /api/v1/system/model-pricing`; see [API](api-and-webhooks.md#api).

The OpenRouter API and the LiteLLM fallback also publish a cache read rate for some models. When the primary source has no cache rate for a model, the chain fills it from a later source. An operator override can set it as `cacheReadCostPerMtok`.

### How model matching works

Different sources use different names for the same model. A normalization step strips provider prefixes, date suffixes, and punctuation so that `claude-sonnet-4-5-20250929` (Anthropic API), `anthropic/claude-sonnet-4-5` (OpenRouter), and `Claude Sonnet 4.5` (pricepertoken.com display name) all resolve to the same pricing entry.

### Offline / air-gapped installs

If the pricing fetch fails on startup and the database has no pricing data, MinusPod seeds a built-in table of Anthropic prices. A non-Anthropic model without a catalog row has unknown pricing and accrues $0 until a match or operator override exists. Existing cached pricing is kept when a fetch fails.

### Pricing accuracy

Pricing comes from third-party sources and may lag provider announcements. MinusPod's cost tracking is an estimate. Check your provider's billing dashboard for authoritative figures.

## Reviewer Calibration Self-Test

The reviewer stage (the LLM pass that confirms, adjusts, or rejects candidate ad boundaries) can drift when you switch models or providers. `tools.reviewer_calibration` runs a small fixed corpus of 8 fictional transcripts (4 ad reads, 4 non-ads) through the same `AdReviewer` code path production uses, and reports how often the model's verdict agrees with the expected label plus how often its response carries the structured `is_ad` field the contradiction guard relies on.

Run it manually against your configured provider:

```bash
PYTHONPATH=src python -m tools.reviewer_calibration
```

It prints a pipe-delimited table (case id, expected label, verdict, agreement) followed by a summary line with the model, provider, agreement fraction, and structured fraction. The command exits 1 when agreement falls below 0.75, so it can gate a CI or release check.

Agreement below 0.75 means the reviewer is disagreeing with the expected keep/drop call on 2 or more of the 8 corpus cases. Treat it as a signal to check the model's quality for this stage, not a hard failure: the corpus is small and phrasing conventions differ between models. A low or dropping structured fraction on a model that used to report it consistently means the model has stopped emitting the `is_ad` field, which weakens the reviewer's contradiction guard.

The self-test also runs automatically in a background thread whenever the reviewer model setting (`reviewModel`) changes via the Settings API, and stores its result under the `reviewer_calibration_last` setting. A failed or slow calibration run never blocks the settings save. Set `reviewer_calibration_on_change` to `false` (or the `REVIEWER_CALIBRATION_ON_CHANGE` environment variable) to disable the auto-run. Each auto-run costs 8 LLM calls, one per corpus case. Calibration runs go through the production reviewer, so they emit reviewer telemetry log lines tagged `slug=reviewer-calibration`; exclude that slug from reviewer metric queries so corpus cases do not skew real verdict counts.

---

[< Docs index](README.md) | [Project README](../README.md)
