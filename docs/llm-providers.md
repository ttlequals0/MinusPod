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
- [Using Sidehop](#using-sidehop)
- [Using System One](#using-system-one)
- [What is sent to the LLM provider](#what-is-sent-to-the-llm-provider)
- [Running without an LLM](#running-without-an-llm)
- [Per-Stage Providers](#per-stage-providers)
- [LLM Pricing](#llm-pricing)
- [Custom model pricing](#custom-model-pricing)
- [Reviewer Calibration Self-Test](#reviewer-calibration-self-test)

MinusPod uses an LLM to find ads in the transcript, to check the cut audio for leftovers, and to write chapters. The model can be a hosted API, a model on your own hardware via Ollama, or [none at all](#running-without-an-llm).

## Hardware for a fully local setup

No GPU is required. The CPU image transcribes on the CPU, and ad detection can run without an LLM or against a hosted API.

To run the LLM on your own GPU via Ollama, size the card for the detection model, which is the largest one MinusPod loads:

| GPU VRAM | Detection model |
|----------|-----------------|
| 8 GB | `qwen3:8b` Q4_K_M, entry level |
| 12 GB | `qwen3:14b` Q4_K_M, recommended |
| 24 GB | `qwen3.5:27b` or `qwen3.5:35b` Q4_K_M |

The verification and chapter models are smaller and load one at a time, so they do not add to that figure. These sizes are based on author testing, not a benchmark. The full tables are in [Local Ollama Models](#local-ollama-models-by-vram-tier).

Local transcription on the same card also requires room: about 2 GB for faster-whisper `small` and 5 to 6 GB for `large-v3` ([Memory Requirements](installation.md#memory-requirements)). The transcription model remains loaded for 30 minutes after its last use (Default: 1800 seconds), so budget for both at once, or transcribe on the CPU or a remote backend.

Video walkthrough: two provider slots, a model per stage, failover, and the spend ledger. The portrait cut and the file are in [Videos](videos/README.md).

https://github.com/user-attachments/assets/56fe1ffe-bf65-411b-8532-d1eeadb8223f

## Using Anthropic directly

Select Anthropic and save an API key under Settings > AI and transcription > LLM provider. Each stage can use its own model. Models that reject forced tool calls use automatic tool choice with a strict schema. A response without the requested tool result is retried under the normal bounded policy, and its token usage still counts.

Temperature is not sent to Anthropic. API version 2026-10-21 removed the parameter on every model, so Anthropic stages run at the model default.

### Reasoning settings

Under LLM tunables:

- **Reasoning budget**: for models that accept manual thinking budgets, such as Claude 4.5 and 4.6.
- **Reasoning effort**: for adaptive-only models, including Opus 4.7, Opus 4.8, and Claude 5 models.

Each stage sends the setting that fits its model. Both values persist when switching models or providers.

A blank effort uses the configured default; without an environment default, the provider determines it. `none` disables thinking where supported; models that require thinking use low effort instead. A numeric budget is not converted into an effort level. Model restrictions follow [Anthropic's thinking API](https://platform.claude.com/docs/en/build-with-claude/thinking).

### Prompt caching

Static Anthropic system prompts receive a 5-minute cache. Transcript snippets and other per-call messages remain outside it. Caching is automatic, with no setting. Short prompts may fall below the provider's minimum cache size, and a changed prompt or expired cache is a miss. See [Anthropic's prompt caching guide](https://platform.claude.com/docs/en/build-with-claude/prompt-caching).

Input token totals include cache reads and writes, which processing history reports separately as subsets. Estimated cost:

- Direct Anthropic calls use the model's cache-read discount and the 5-minute cache-write rate.
- OpenAI-compatible and OpenRouter calls bill cached input at the model's cache-read rate when the pricing catalog or an operator override supplies one, and at the full input rate otherwise.
- A provider-reported cost takes precedence. Calls without known pricing remain unpriced.

The Stats page shows the cache hit rate (cache reads over input tokens) per model, per run, and per contributing call.

## Using Claude Code Wrapper (Max Subscription)

The [Claude Code OpenAI Wrapper](https://github.com/ttlequals0/claude-code-openai-wrapper) runs MinusPod on a Claude Max subscription rather than API credits.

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

The `openai-compatible` provider works with other endpoints via `OPENAI_BASE_URL` and `OPENAI_API_KEY`. Select models under Settings > AI and transcription > AI models, or use `OPENAI_MODEL` to seed unset model settings.

**Example `.env` for OpenAI-compatible mode:**

```bash
# LLM Configuration (OpenAI-compatible)
LLM_PROVIDER=openai-compatible
OPENAI_BASE_URL=http://claude-wrapper:8000/v1
OPENAI_API_KEY=not-needed

# Server Configuration
BASE_URL=http://localhost:8000
```

`OPENAI_MODEL` is optional. It seeds any unset detection, verification, and chapters model; subsequent Settings choices take precedence.

## Using Ollama (Local or Cloud)

[Ollama](https://ollama.com) is an alternative to the Anthropic API. MinusPod supports both flavors:

- **Local** (`http://host:11434`): no auth, no API costs, and nothing leaves the machine.
- **Cloud** (`https://ollama.com/api`): same OpenAI-compatible endpoints, with `Authorization: Bearer <key>` on every request. The free tier works for this pipeline. Get a key at [ollama.com/settings/keys](https://ollama.com/settings/keys).

Configuration is the same either way: select `Ollama` in Settings > AI and transcription > LLM provider, set the Base URL, and (for Cloud) paste the key. The key is stored encrypted. Leave it blank for local.

A **Test connection** button under the Base URL field (Ollama and OpenAI Compatible) calls the `/models` route used for model discovery, with the same automatic `/v1` suffix for Ollama. It works without an API key and reports an unreachable host, an incorrect path, or a rejected key. A URL can be tested before saving; a saved API key is sent only when the tested URL matches the saved one.

Anthropic and OpenRouter have the same button. Their endpoints are fixed, so it checks whether this container can reach the provider and whether a failure is due to the network or the saved key.

### Heads up about Ollama Cloud model selection

Ollama Cloud's `/v1/models` lists the full Ollama library, including previews and local-only tags that Cloud does not route. Entries like `gemma4:31b`, `kimi-k2:1t`, and `gpt-oss:120b` may appear in the dropdown but return 404 when called.

If an episode processes with zero ads and the logs show `{"type":"error","error":{"type":"not_found_error"}}`, its model is not on Cloud. Verify the base name (before the `:`) against [ollama.com/search?c=cloud](https://ollama.com/search?c=cloud) before saving.

### Setup

1. Install and start Ollama on your host machine.
2. Pull a model (see recommendations below): `ollama pull qwen3:14b`
3. Update your `docker-compose.yml`:

```yaml
environment:
  - LLM_PROVIDER=ollama
  - OPENAI_BASE_URL=http://host.docker.internal:11434/v1
  - OPENAI_MODEL=qwen3:14b
```

> **Linux users:** `host.docker.internal` does not resolve by default on Linux. Add `extra_hosts: ["host.docker.internal:host-gateway"]` to your Docker service definition.

The `OPENAI_API_KEY` variable is not required for Ollama. Token counts will still be tracked in the UI, but the cost will always show as $0.00, which is accurate because local inference is free.

---

### Recommended Models

> **Note:** LLMs are non-deterministic. The same prompt against the same model may yield different ads on different runs. The picks below are starting points.

#### Cloud LLMs (benchmark-tested)

These come from the [offline LLM benchmark](../benchmarks/llm/) in this repo. The benchmark scores each model against human-verified episodes on accuracy (F0.5 and F1 at IoU >= 0.5), JSON compliance, latency, and per-episode cost. The full breakdown is in [`benchmarks/llm/results/report.md`](../benchmarks/llm/results/report.md). To expand the corpus or test more models, see [`benchmarks/llm/CONTRIBUTING.md`](../benchmarks/llm/CONTRIBUTING.md).

Ranking is by F0.5, which weights precision twice as heavily as recall, because cutting real content is worse than missing an ad. F1 is shown alongside it.

| Use case | Model | F0.5 | F1 | Cost / episode | Why |
|---|---|---:|---:|---:|---|
| Best accuracy overall | `claude-opus-5-6` (Anthropic direct) | 0.920 | 0.929 | $0.49 | Tops the table with perfect JSON compliance, a clean pass on both no-ad controls, and a p50 latency of 1.0s. The top tier also includes `anthropic/claude-sonnet-5.6`, `claude-fable-5-2`, and three models that require a higher token limit (see below). Fable costs $1.06 per episode and scores lower, so there is no reason to select it for this job. |
| Top tier at half the price | `anthropic/claude-sonnet-5.6` (via OpenRouter) | 0.883 | 0.889 | $0.26 | Statistically tied with Opus 5.6, perfect JSON compliance, clean on both no-ad controls, p50 2.5s. |
| Fast and reliable | `google/gemini-3.5-flash-lite` (via OpenRouter) | 0.837 | 0.852 | $0.026 | p50 0.9s, perfect JSON compliance, clean on both no-ad controls. `anthropic/claude-haiku-5.5` scores the same (0.838) at $0.014 per episode with a p50 of 2.2s. |
| Cheapest viable | `qwen/qwen4-35b-a3b` (via OpenRouter) | 0.840 | 0.856 | $0.0025 | Best F0.5 per dollar in the run (338.32) and tenth on raw accuracy. Perfect JSON compliance, clean on both no-ad controls, p50 1.4s. An open-weight model, so it can also be self-hosted. |
| Decision model | `jev-latest` (TypeSafe, System One) | 0.788 | 0.733 | $0.0047 | The best of the eight decision models tested, and the fastest at p50 0.5s. Precision is 0.849 and recall 0.678: it rarely cuts content but misses more ads than the chat models above. See [Using System One](#using-system-one). |


**With a higher detection token limit.** At the default limit of 4,096 output tokens, fourteen models were truncated on 5% to 72% of calls, mostly while reasoning, and a truncated call finds no ads. Those calls were rerun at 16,384 tokens, and the report marks the rows `max_tokens 16384`. Three of the fourteen reach the top tier. To use one, set **Max tokens** for ad detection to 16384 in Settings, or set `DETECTION_MAX_TOKENS=16384`.

| Model | F0.5 | F1 | Cost / episode | p50 latency | Calls that required the higher limit | p50 latency on those calls |
|---|---:|---:|---:|---:|---:|---:|
| `nvidia/nemotron-3.5-super-vl` (via OpenRouter) | 0.892 | 0.895 | $0.029 | 4.3s | 28% | 11.0s |
| `google/gemini-4-neon` (via OpenRouter) | 0.884 | 0.896 | $0.49 | 10.1s | 8% | 38.1s |
| `meta/muse-spark-1.3` (via OpenRouter) | 0.874 | 0.880 | $0.17 | 6.4s | 5% | 20.8s |

`nvidia/nemotron-3.5-super-vl` is still truncated on about 1% of calls at 16,384 tokens.

Avoid `nvidia/nemotron-3.5-lightning` and `thinkingmachines/inkling-2-mini` for ad detection. At 16,384 tokens, Lightning is still truncated on 26% of calls and ranks last (F0.5 0.480), and Inkling 2 Mini is truncated on 8%.

Caveats:
- Corpus size, trial counts, statistical tiering, and scoring are in [`benchmarks/llm/results/report.md`](../benchmarks/llm/results/report.md).
- Cost per episode is the mean over the 19 corpus episodes for one detection pass, at December 2026 prices.
- Three of the eight decision models reject a request with too many questions. They were run with **Questions per API request** set to 64, 128, and 200.
- The run used a frozen system prompt, `benchmarks/llm/prompts/2026-12.txt`, not the live one. Reproducing the numbers requires that file, via `benchmark run --snapshot`.
- Provider-side content moderation can put episodes out of a model's reach. In this run, one call was refused by a provider's content filter and passed on retry. In the August 2026 sweep, one model was refused on 15.2% of its calls because the provider's filter blocked explicit transcripts, losing a quarter of the ads in the two affected episodes. If your library includes explicit shows, check [`benchmarks/llm/results/parse-and-moderation.md`](../benchmarks/llm/results/parse-and-moderation.md), written from that sweep, before selecting a model.

#### Local Ollama Models (by VRAM tier)

The [offline benchmark](../benchmarks/llm/) covers cloud-hosted models only. These recommendations come from author testing, so verify them on your own content.

Models load one at a time, so VRAM requirements are not additive between passes.

##### Pass 1: First Pass Detection

This is the hardest task: it involves contextual reasoning, host-read ads, and new sponsors. Use your best model here.

| VRAM | Model | Quantization | Notes |
|------|-------|--------------|-------|
| 8GB | `qwen3:8b` | Q4_K_M | Entry level. Handles standard sponsor reads well. |
| 12GB | `qwen3:14b` | Q4_K_M | Best quality-to-VRAM ratio. **Recommended.** |
| 16GB | `qwen3:14b` | Q5_K_M | Higher quality quant; use if you have headroom. |
| 24GB | `qwen3.5:27b` | Q4_K_M | Strong contextual reasoning. 256K context. |
| 24GB | `qwen3.5:35b` | Q4_K_M | Best quality under 40GB. 256K context. |
| 40GB+ | `qwen3.5:122b` | Q4_K_M | Author's best local option for hard cases. Not yet measured in the cloud benchmark. |

##### Verification Pass

This is an easier task: it looks for remnants in already-cut audio. Speed matters more than raw accuracy.

| VRAM | Model | Quantization | Notes |
|------|-------|--------------|-------|
| 8GB | `qwen3:4b` | Q8_0 | Fast, good JSON compliance. The verification prompt is simpler. |
| 12GB | `qwen3:8b` | Q5_K_M | Strong JSON compliance, faster than 14B. |
| 16GB | `mistral-nemo:12b` | Q4_K_M | Excellent JSON reliability, fast inference. |
| 24GB | `qwen3:14b` | Q5_K_M | Overkill for verification but uses available VRAM productively. |

##### Ad Reviewer

The reviewer has no table. It judges each proposed cut once, so run it on the strongest model you can load, at least the one you chose for pass 1. See [Per-Stage Providers](#per-stage-providers).

##### Chapters

This is the simplest task: summarization only, with no structured detection. Minimize VRAM usage and latency.

| VRAM | Model | Quantization | Notes |
|------|-------|--------------|-------|
| Any | `qwen3:4b` | Q4_K_M | Sufficient for summarization. Fast. |
| Any | `phi4-mini` | Q4_K_M | Lean alternative, strong instruction following. |
| Any | `llama3.2:3b` | Q4_K_M | Smallest viable option if VRAM is tight. |

> **Example split for 16GB VRAM:** Pass 1 -> `qwen3:14b Q5_K_M` / Verification -> `qwen3:8b Q5_K_M` / Chapters -> `qwen3:4b Q4_K_M`

> **Avoid models under 7B for production use.** JSON reliability drops sharply at smaller sizes, turning recoverable errors into silent detection failures. See [JSON Reliability Risks](#json-reliability-risks).

---

### Running Ollama on a CPU

Ollama works without a GPU, but it is slow, and memory is the limit. The model and its context window share system RAM with MinusPod, which plans for 8 GB of RAM for episodes up to 2 hours ([Memory Requirements](installation.md#memory-requirements)). A larger context window uses more memory, so size the context, the detection window, and the chapter window together.

If the machine has 8 GB in total, a small hosted model or [running without an LLM](#running-without-an-llm) is the better fit. Transcription still runs locally either way.

#### Starting values

| Setting | Where | Default | CPU starting value | Why |
|---|---|---|---|---|
| Context window (num_ctx) | Settings > AI and processing > LLM provider, shown when the provider is Ollama | Blank (Ollama's own default, often 2048) | 16384 | Large enough for the smaller windows below. 32768 or higher is the general recommendation when memory allows, but it requires more memory than most CPU hosts have free. |
| Window size (seconds) | Settings > AI and processing > LLM tunables > Detection window | 600 | 300 | A 600-second window is 10k to 18k tokens. Halving the window roughly halves the prompt. |
| Overlap (seconds) | Same place | 180 | 90 | Must be less than the window size. A smaller window with the default overlap sends far more requests. |
| Transcript window (seconds) | Settings > Output > Transcripts and chapters > Chapter density | 2700 | 1200 | A 2700-second window is 18k to 23k tokens, which does not fit in 16384. Target chapter length does not change the prompt size. |
| Parallel ad-detection windows | Settings > AI and processing > LLM tunables > Detection concurrency | 4 | 1 | Parallel requests compete for the same cores and memory. |
| Parallel ad reviews | Settings > Detection and patterns > Ad reviewer | 4 | 1 | Same reason. |
| Provider A request timeout (seconds) | Settings > AI and processing > LLM provider | 600 for Ollama | Increase it if windows time out | Range 10 to 3600. |

Prompt sizes are listed under [Ollama context window](configuration.md#ollama-context-window), and the window settings under [Detection window geometry](configuration.md#detection-window-geometry).

For models, `qwen3:8b` Q4_K_M is the entry-level pick for detection, and `qwen3:4b` is sufficient for chapters ([Local Ollama Models](#local-ollama-models-by-vram-tier)). The VRAM column in those tables then applies to system RAM.

#### Signs the settings are wrong

- **"Ollama truncated the prompt"**: the prompt did not fit. Lower the window that failed (detection or chapters) or increase the context window. On the episode page, the lost windows read "prompt cut off by Ollama num_ctx".
- **"model runner has unexpectedly stopped"**: Ollama's own message, reported when it may have run out of resources. Lower the context window, then lower the windows to match.
- **"Reviewer unavailable" on a held ad**: the review call failed. Check whether one of the signs above applies.
- **Read timeouts**: the model is too slow for the request. Lower the parallel settings to 1, then increase the request timeout.
- **A single chapter on every episode**: every chapter call was truncated. Lower the Transcript window.

A thinking model can also loop until the request times out. See [reasoning retry and fallback](configuration.md#retry-when-reasoning-uses-the-whole-output-budget) for the settings.

Reprocess an episode after changing these. The error shown on an episode is from its last run and remains until the next one.

---

### Cloud vs. Local: What Changes

The LLM matters for host-read ads that blend into content, new sponsors not yet in the pattern database, and ambiguous mid-rolls without promo codes or URLs. Audio fingerprinting, text pattern matching, pre-roll and post-roll heuristics, and audio-signal enforcement run without an LLM and catch a substantial share of ads regardless of model.

| Content type | Cloud-vs-local impact |
|---|---|
| Standard sponsor reads with promo codes or vanity URLs | Minimal: patterns and fingerprinting cover most of these without the LLM |
| Heavy host-read or conversational ad integrations | Noticeable: requires strong contextual reasoning |
| Network-inserted brand-tagline ads (no promo code, no URL) | Moderate: usually less than 30 seconds, the weakest detection bucket for most models in the cloud benchmark, so do not expect local to outperform |
| New sponsors not in the pattern database | Moderate: depends heavily on model capability |

`qwen3:14b` locally is fine for standard sponsor reads. The gap to cloud-frontier shows on conversational ad reads without clear transitions. To measure it, capture the episode (see [`benchmarks/llm/`](../benchmarks/llm/)) and compare predictions against your verified ground truth.

---

### JSON Reliability Risks

Ad detection requires structured JSON. The Anthropic API enforces it reliably. With Ollama or other open-weights serving, enforcement depends on the model, and failures are more likely.

Failure modes:

- **Malformed JSON**: missing brackets, trailing commas, unquoted keys. The parser tries direct parse, markdown-fence extraction, then regex scan; structurally broken JSON falls through all three.
- **Truncated output**: models under memory pressure or on long transcript windows can cut off mid-response, leaving valid-looking but incomplete JSON.
- **Preamble text**: some models prefix their JSON with chat text ("Sure, here are the ads I found:"). The parser usually strips it.

When a window fails to parse, its ads are silently missed. There is no UI error, and the episode processes with gaps in coverage.

Cloud models rarely fail this way. In the benchmark, every chat model scores 1.00 on JSON compliance except `claude-haiku-4-5`, which scores 0.60 because it wraps every response in a Markdown code fence that the parser reads. A response truncated at the token limit is excluded from this score and counted as truncated. Decision models return no JSON, so the measure does not apply to them. See the JSON compliance chart in [`benchmarks/llm/results/report.md`](../benchmarks/llm/results/report.md). [`parse-and-moderation.md`](../benchmarks/llm/results/parse-and-moderation.md) shows what the failures looked like in the August 2026 sweep.

Reducing the risk for local runs:

- Use a model of at least 7B parameters.
- Prefer Qwen3 or Mistral families (consistently high JSON compliance in author testing).
- Do not run other GPU workloads concurrently; memory pressure increases truncation risk.
- Watch the `extraction_method` field in processing logs.

A healthy run shows `json_array_direct` in `extraction_method` for most calls. Frequent fallback methods (`markdown_code_block`, `regex_*`) mean the model is not returning clean JSON; upgrade the model.

## Using OpenRouter

[OpenRouter](https://openrouter.ai) is a unified API that routes to 200+ models (Claude, GPT, Gemini, open-weights) with a single API key. OpenRouter also serves speech-to-text models at an OpenAI-compatible `/v1/audio/transcriptions` endpoint, so it can do transcription via the remote backend as well. See [Transcription > OpenRouter](transcription.md#openrouter).

### Setup

1. Get an API key from [openrouter.ai/keys](https://openrouter.ai/keys).
2. Add these to your `.env`, then start with `docker-compose.yml` (GPU) or `docker-compose.cpu.yml` (no GPU):

```bash
LLM_PROVIDER=openrouter
OPENROUTER_API_KEY=sk-or-v1-your-key-here
```

### Model Selection

No model ships by default: select one in the Settings UI, or seed it with the `OPENAI_MODEL` env var; see its row in [Environment Variables](environment-variables.md#standard) for how seeding works.

Any [OpenRouter model ID](https://openrouter.ai/models) works:

- `anthropic/claude-sonnet-4-5`: Claude Sonnet via OpenRouter
- `openai/gpt-4o`: GPT-4o via OpenRouter
- `google/gemini-2.5-flash-preview`: Gemini Flash via OpenRouter
- `openrouter/free`: router alias that selects a free model per request
- `openrouter/auto`: router alias that selects the best model for the prompt

MinusPod adds the `openrouter/free` and `openrouter/auto` aliases to the dropdown, since OpenRouter's `/api/v1/models` list omits them. Other unlisted model IDs can be typed into any model field (the "Type a model ID" link) or seeded with `OPENAI_MODEL`.

Models can be changed from the Settings UI without a container restart.

## Using MartLLM

[MartLLM](https://martllm.com) is an OpenAI-compatible API that reaches Gemini, DeepSeek, Qwen, Kimi, GLM, and other models with a single API key. It runs through the `openai-compatible` provider. Configure transcription separately (see [Transcription](transcription.md)).

### Setup

1. Create an API key at [martllm.com](https://martllm.com).
2. Add these to your `.env`, then start with `docker-compose.yml` (GPU) or `docker-compose.cpu.yml` (no GPU):

```bash
LLM_PROVIDER=openai-compatible
OPENAI_BASE_URL=https://api.martllm.com/v1
OPENAI_API_KEY=your-martllm-key
```

Enter the same values under Settings > AI and transcription > LLM provider by choosing OpenAI Compatible. **Test connection** works against `https://api.martllm.com/v1/models`, which requires no key.

### Model Selection

The model dropdown lists the models that MartLLM currently serves. IDs use the `vendor/model` form, for example:

- `google/gemini-3.7-flash`
- `google/gemini-3-flash`
- `deepseek/deepseek-v4-flash`
- `deepseek/deepseek-v4-pro`

The full list with prices is at [martllm.com/models](https://martllm.com/models). Any ID can also be seeded with `OPENAI_MODEL`.

### Pricing

When `OPENAI_BASE_URL` points to `api.martllm.com`, per-token input, output, and cache-read rates come from MartLLM's own `/v1/models` list (OpenRouter's format), with LiteLLM filling gaps. If the list cannot be fetched, LiteLLM pricing is used alone. An operator override still takes precedence; see [LLM Pricing](#llm-pricing).

## Using LLMTR

[LLMTR](https://llmtr.com) is a prepaid OpenAI-compatible API that reaches Claude, GPT, Gemini, DeepSeek, Qwen, and other models with a single API key. It runs through the `openai-compatible` provider. Configure transcription separately (see [Transcription](transcription.md)).

### Setup

1. Create an API key at [llmtr.com/dashboard/keys](https://llmtr.com/dashboard/keys).
2. Add these to your `.env`, then start with `docker-compose.yml` (GPU) or `docker-compose.cpu.yml` (no GPU):

```bash
LLM_PROVIDER=openai-compatible
OPENAI_BASE_URL=https://llmtr.com/v1
OPENAI_API_KEY=your-llmtr-key
```

Enter the same values under Settings > AI and transcription > LLM provider by choosing OpenAI Compatible. **Test connection** works against `https://llmtr.com/v1/models`, which requires no key.

### Model Selection

The model dropdown lists the models that LLMTR currently serves. IDs use the `vendor/model` form, for example `qwen/qwen3.8-flash`. Any ID can also be seeded with `OPENAI_MODEL`. The full list, with per-token prices, is the public `https://llmtr.com/v1/models` response.

MinusPod uses the chat completions API, so select a model whose `supported_endpoints` includes `/v1/chat/completions`; a few newer models in the list are Responses-only.

### Pricing

When `OPENAI_BASE_URL` points to `llmtr.com`, per-token input, output, and cache-read rates come from LLMTR's own `/v1/models` list (OpenRouter's format), with LiteLLM filling gaps. If the list cannot be fetched, LiteLLM pricing is used alone. An operator override still takes precedence; see [LLM Pricing](#llm-pricing).

## Using Sidehop

[Sidehop](https://sidehop.com) is a prepaid OpenAI-compatible API for open models such as DeepSeek, GLM, Kimi, and Qwen, including uncensored versions for podcasts whose language or topics make other models refuse. It runs through the `openai-compatible` provider. Configure transcription separately (see [Transcription](transcription.md)).

### Setup

1. Create an API key at [sidehop.com/dashboard/settings/keys](https://sidehop.com/dashboard/settings/keys/).
2. Add these to your `.env`, then start with `docker-compose.yml` (GPU) or `docker-compose.cpu.yml` (no GPU):

```bash
LLM_PROVIDER=openai-compatible
OPENAI_BASE_URL=https://api.sidehop.com/v1
OPENAI_API_KEY=your-sidehop-key
```

Or enter the same values under Settings > AI and transcription > LLM provider by choosing OpenAI Compatible. Saved settings win over `.env`, so if you already saved a base URL or an API key there, replace both. Otherwise a key saved for another provider can be sent to Sidehop.

### Model Selection

The model dropdown lists the models that Sidehop currently serves. IDs have no vendor prefix, for example:

- `deepseek-v4.1-flash-1214`
- `glm-5.3-flash`
- `deepseek-v4.1-flash-1214-uncensored`

The full list with prices is at [sidehop.com/models](https://sidehop.com/models/). Any ID can also be seeded with `OPENAI_MODEL`.

### Pricing

MinusPod has no built-in rates for Sidehop. Enter them from its price list as operator overrides; see [Custom model pricing](#custom-model-pricing).

## Using System One

Select TypeSafe or System One compatible under Settings > AI and transcription > LLM provider. Each slot keeps its own credentials, endpoint, and tuning profiles. TypeSafe uses a fixed endpoint. Compatible endpoints require their own base URL; `OPENAI_BASE_URL` is not reused. See [System One](system-one.md) for setup and manual migration from the Jev proxy.

Supported: detection, verification, and the ad category pass. Not supported:

- The reviewer, as of 2.103.1. The settings API returns 400 when a change routes it to System One or TypeSafe.
- Chapter generation and Pattern Cleanup, which require a chat provider.
- Failover, which supports chat providers only.

Disabled unsupported routes remain editable, but enabling or manually running them is blocked until the route is repaired.

### System One request limits

System One tuning keeps four profiles: TypeSafe and compatible settings for each credential slot.

- **Deadlines**: the logical request deadline (Default: 75 seconds) covers every adapter stage, queue wait, retry, and upstream request. Each HTTP request also uses the slot timeout (Default: 60 seconds).
- **Protocol caps**: blank caps remove local limits but do not prevent upstream truncation. Truncated responses are rejected.
- **Retries**: the per-slot setting counts retries after the initial request (Default: 2 for TypeSafe and compatible providers). Retries use the shared backoff policy. The first retry can honor a rate-limit reset or Retry-After hint, capped by the profile's maximum Retry-After wait (Default: 5 seconds, zero allowed) and the remaining logical deadline.
- **Usage**: each HTTP attempt has its own usage record. Missing usage remains unknown.
- **Concurrency**: maximum concurrent operations (Default: 4) is counted per process, not per cluster. Operations sharing a normalized endpoint and credential share capacity across slots and provider types, and conflicting profile limits use the stricter one. A local queue timeout sends no HTTP request and does not trigger the provider circuit breaker or chat failover.

System One ignores saved temperature, thinking budgets, token caps, JSON-schema settings, and Ollama context settings, but retains them for later chat routes. Use the System One controls for adapter tuning. Caller prompts, policy, and context pass through in its structured questions.

## What is sent to the LLM provider

Every LLM request includes text. With reviewer audio enabled, the review request also includes audio.

| Sent | Where | When |
|---|---|---|
| Transcript text of the window or candidate ad | Detection, verification, review, chapters | Always |
| Episode metadata: podcast and episode titles and descriptions, known sponsor names, detection notes | Detection, verification, review, chapters | Always |
| Audio clips of a candidate ad, cut from the retained original, each with padding on either side | Ad reviewer, pass 1 | Only when **Send audio to the ad reviewer** is enabled and the audio test reports `heard` for the review model |

Audio clips are mono 32 kbps mp3, about 240 KB per minute. A clip covers the reviewed span plus the padding (30 seconds each side by default). Past 150 seconds, a candidate sends two clips, one at each edge. One episode sends at most 1800 seconds of audio. No entire episode is ever sent.

The switch is off by default. Only the OpenAI-compatible and OpenRouter provider types can take audio; for every other provider, the reviewer remains text only. **Test audio support** sends three tiny generated clips to the review model, each silent or one short tone, and asks whether each is silent or a tone. The result is retained per provider, base URL, and model: 7 days, or 1 day for `deaf`. A model that names a clip incorrectly in both of two rounds is `deaf`, and one whose provider refuses the audio part is `rejected`; neither receives audio. A response that is neither word, names both, or negates one is an `error` and is not retained.

Audio tokens bill as normal input tokens unless the provider reports a cost. A model with a separate audio rate can make the estimated cost differ from the bill.

If a clip cannot be cut, or the provider fails or refuses a request that included audio, the server logs an error and repeats the same review from text alone. The review and the episode are not failed. See [Ad Reviewer](configuration.md#ad-reviewer) and the `REVIEWER_AUDIO_ENABLED` entry in [Environment variables](environment-variables.md).

## Running without an LLM

| Setup | What finds ads | Good fit |
|-------|----------------|----------|
| With an LLM (recommended) | The LLM reads the transcript and finds ads on any show from the first episode. The [ad reviewer](configuration.md#ad-reviewer) (Default on new installs: on) reviews each proposed cut; an upgraded install can enable it under Settings. | Regular podcast feeds |
| Without an LLM (provider None) | Only ads MinusPod already knows or that something else marks: learned text patterns and audio fingerprints, AdSieve patterns, and SponsorBlock marks on YouTube feeds. Audio cues and the cross-fetch differential only back up other detections. | A YouTube-only instance, an instance that already has patterns for its shows, or zero LLM cost over coverage |

A fresh install on None will usually complete a regular podcast episode with zero ads found because no known pattern matched. Add an LLM provider (a small hosted model or local Ollama both work; see [Recommended Models](#recommended-models)) or mark ads by hand to teach it.

To use no model, set the provider to **None** under Settings > AI and transcription > LLM provider, or start with `LLM_PROVIDER=none`. No API key, base URL, or model is required, and an episode is not marked failed or degraded because no model is set.

Without saved patterns or fingerprints, text and audio matching cannot find ads. To teach one, use Add ad in the ad editor, or confirm or adjust a detected marker (see User Corrections in [How It Works](how-it-works.md#pattern-learning)). Each saves a text pattern and, when the episode's original is retained, an audio fingerprint, so the next episode with the same ad is cut without a model.

- Confirm and adjust learn from the word-timed transcript. Without word times (YouTube captions, a Whisper API that returns none), they learn an entire edge segment but keep the pattern's times within your span. An episode with no stored transcript learns nothing.
- Fingerprints also come from Add audio to pattern on a text-pattern detection, from SponsorBlock marks on YouTube feeds, and from detections made before you switched to None.
- Synced community patterns add text patterns but no fingerprints. See [Audio fingerprints](how-it-works.md#audio-fingerprints).

Ads are cut by the detectors that require no model:

- Text patterns (learned and AdSieve) and audio fingerprints, the main detectors on a regular feed (see [Audio fingerprints](how-it-works.md#audio-fingerprints))
- SponsorBlock marks, on YouTube feeds only. There is no LLM fallback when a video has no marks.

Two more signals do not cut alone. Audio cues snap the edges of a detection and back up another detector (the opt-in cue-only feed preset is the exception). The cross-fetch differential cuts a region only when another detector or a matched cue agrees, and holds it for review otherwise.

Transcription still runs, because text patterns require the transcript. Hold rules, cuts, and publishing run unchanged. The ad reviewer is skipped, so holds that depend on a reviewer verdict, such as the reviewer boundary conflict, do not occur. An episode with no detections publishes uncut, or waits for review when manual approval is enabled for the feed or globally.

These parts do not run:

| Feature | Without an LLM |
|---------|----------------|
| LLM ad detection, the verification pass, the ad reviewer, and the pre-roll and post-roll heuristics | Off, including phases assigned to the secondary provider |
| Chapter generation | Off. Publisher chapters and ad chapters are kept. A chapters mode of `generate` behaves like `auto`. |
| Pattern Cleanup and reviewer calibration | Do not run. A run in progress when you switch to None stops without recording an error. |
| Model lists in Settings | Empty |
| Failover status | LLM probes show as unknown with "LLM disabled" |
| Requests to a model provider or the price catalog | None are sent |

Three routes return 409 with the code `llm_disabled`: `POST /api/v1/feeds/<slug>/episodes/<id>/regenerate-chapters`, `POST /api/v1/patterns/cleanup/run`, and `POST /api/v1/system/model-pricing/refresh`. Model listing for another provider (`GET /api/v1/settings/models?provider=...`, and the models refresh for the secondary or failover slot) and the provider test routes remain available. You can therefore choose a model and verify credentials before switching back. Nothing else contacts a provider.

Retry ad detection and Reprocess still work, so a newly added pattern is applied to an episode already processed. Retry ad detection reruns audio fingerprints and text patterns. Reprocess reruns the entire standard pipeline without the model calls.

On regular feeds, text and audio matching recognize saved patterns and do not automatically learn recurring ads. Audio cues and cross-fetch comparison can flag a region without a saved pattern, but a cut still requires another detector or a matched cue.

Saved API keys and model choices are kept when you switch to None. When you switch to another provider, a stage retains its model if its provider account is the one it used before None. Otherwise, its model field is cleared. If the install started on None, only the stages on the primary provider are cleared. None cannot be the secondary or failover provider.

## Per-Stage Providers

MinusPod supports Provider A and one optional Provider B, each with its own type, base URL, and API key. See [Provider B](configuration.md#provider-b). Each pipeline stage selects one of the two slots, not a provider type. Settings > AI and transcription > AI models shows a slot selector alongside each model selector:

- **Ad Detection Provider** - `Default (Provider A)` (Default) or `Provider B`. Provider B appears in the list only once it is enabled and configured.
- **Verification Provider** - `Same as detection` (Default), `Default (Provider A)`, or `Provider B`. Pointing it to the other slot suits cost control (a cheap pass-2 check) or comparing two providers on one episode.
- **Chapters Provider** - `Same as detection` (Default), `Default (Provider A)`, or `Provider B`, independent of the other two.

The AI models section also lists the ad reviewer's provider and model after verification, described in [Ad Reviewer](configuration.md#ad-reviewer). The selectors are disabled when the reviewer is disabled; enable it under Settings > Detection > Ad reviewer, which shows a read-only "Runs on" line linking here. They list only LLM providers and models.

- `Same as pass` inherits the provider and model of the pass being reviewed.
- `Provider A` or `Provider B` runs the reviewer on that slot and enables the Ad reviewer model selector for its catalog.

Give the reviewer a more capable model than detection and verification. Those passes run over every window of every episode and dominate token volume, while the reviewer judges each proposed cut once. Select a slot and a model because `Same as pass` reuses the cheaper model.

[Pattern Cleanup](pattern-cleanup.md), under Settings > Detection > Pattern cleanup, has its own provider and model selectors, each able to inherit detection's choice. Use a higher-quality model there: an approved pattern affects matches in many subsequent episodes.

Switching a stage's slot changes only that stage. Model discovery re-runs for the new slot, so the dropdown shows that slot's catalog.

- A provider type, custom endpoint, or stage route change that alters a stage's account clears that stage's saved model. The field remains blank after reload until you choose a replacement.
- Changing only an API key preserves model selections.
- A stage accepts a hand-typed model ID (the "Type a model ID" link) for models a catalog does not list.
- A stage set to Provider B falls back to Provider A when Provider B is disabled.

Each slot requires its own API key and, where relevant, base URL under Settings > AI and transcription > LLM provider. An unconfigured slot's model list is empty until credentials are saved. A stage routed to Provider B requires only Provider B's key, even when Provider A has none.

### Routing versus failover

Provider A and Provider B are independent accounts that a stage can point to. Routing is a configuration choice, not a chain: nothing at runtime moves a call from one to the other. A failed call retries against the same slot and endpoint, then gives up. A rate-limit pause behaves the same way: the episode waits in the queue for that account's reset rather than rerouting. A key rotated between attempts changes credentials; see [provider key rotation and active runs](configuration.md#rotating-or-clearing-a-provider-key).

Outside failover, there is one automatic slot change. If a stage is set to Provider B and Provider B is disabled or has no type saved, the stage resolves to Provider A with one logged warning.

Failover does move work between providers at runtime. A dedicated standby provider (and transcriber) takes over a slot when the active one is unreachable, times out, or rejects the key, model, or billing. The standby then switches back once the active one recovers. See [Failover](failover.md) for triggers, mid-run behavior, health probes, and manual control. System One routes do not participate in chat failover, so choose a supported chat provider for the standby account.

A run's routes are frozen when it starts, and a rotated key is picked up without a restart; see [Endpoint and model changes during an active run](configuration.md#endpoint-and-model-changes-during-an-active-run).

### Staying under an account's limits

Each slot has optional requests-per-minute, requests-per-day, and tokens-per-minute caps, counted per account, so two accounts on one provider throttle independently. The per-day counter resets at UTC midnight. All are 0, meaning unlimited (Default: 0). See [Manual request-rate limits](configuration.md#manual-request-rate-limits).

## LLM Pricing

MinusPod tracks token usage and cost for every LLM call. The Settings page and `GET /api/v1/system/token-usage` show per-model breakdowns.

### Custom model pricing

Settings > AI and transcription > AI models shows pricing fields for configured routes, including enabled standby and supported manual chapter and Cleanup models. Enter input and output rates in USD per 1 million tokens. A third optional field sets the cached input rate; leave it blank to bill cached input at the input rate. An operator override takes precedence over catalog pricing and appears as `pricingSource: "operator"`. Leave both fields blank to use the catalog. Save both as `0` to mark a model explicitly free; missing pricing is different.

Inactive prices remain saved and reappear when those models are selected again. Recorded call costs remain unchanged.

### Where pricing data comes from

Pricing is fetched automatically for the configured provider:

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

The OpenRouter API and the LiteLLM fallback also publish a cache-read rate for some models. When the primary source has none, a subsequent source fills it. An operator override can set it as `cacheReadCostPerMtok`.

### How model matching works

Sources name models differently. Prefixes, date suffixes, and punctuation are stripped so that `claude-sonnet-4-5-20250929` (Anthropic API), `anthropic/claude-sonnet-4-5` (OpenRouter), and `Claude Sonnet 4.5` (pricepertoken.com) resolve to the same pricing entry.

### Offline / air-gapped installs

If the pricing fetch fails on startup and the database has no pricing data, MinusPod seeds a built-in table of Anthropic prices. A non-Anthropic model without a catalog row has unknown pricing and accrues $0 until a match or operator override exists. Existing cached pricing is kept when a fetch fails.

### Pricing accuracy

Pricing comes from third-party sources and may lag provider announcements, so cost tracking is an estimate. Check your provider's billing dashboard for authoritative figures.

## Reviewer Calibration Self-Test

The reviewer stage (the LLM pass that confirms, adjusts, or rejects candidate ad boundaries) can drift when you switch models or providers. `tools.reviewer_calibration` runs 8 fictional transcripts (4 ad reads, 4 non-ads) through the production `AdReviewer` code path. It reports how often the verdict agrees with the expected label and how often the response includes the structured `is_ad` field that the contradiction guard relies on.

Run it manually against your configured provider:

```bash
PYTHONPATH=src python -m tools.reviewer_calibration
```

It prints a pipe-delimited table (case id, expected label, verdict, agreement) followed by a summary line with the model, provider, agreement fraction, and structured fraction. The command exits with code 1 when agreement falls below 0.75, so it can gate a CI or release check.

Agreement below 0.75 means the reviewer disagrees with the expected keep/drop call in 2 or more of the 8 cases. Treat it as a signal to check the model for this stage, not a hard failure: the corpus is small, and phrasing varies between models. A low or dropping structured fraction on a model that previously reported it indicates that it stopped emitting the `is_ad` field, which weakens the contradiction guard.

The self-test also runs automatically in the background whenever the reviewer model setting (`reviewModel`) changes via the Settings API, and stores its result under `reviewer_calibration_last`. A failed or slow run never blocks the settings save. Each auto-run costs 8 LLM calls. Set `reviewer_calibration_on_change` (Default: `true`) to `false` (or `REVIEWER_CALIBRATION_ON_CHANGE`) to disable it. Runs emit reviewer telemetry lines tagged `slug=reviewer-calibration`; exclude that slug from reviewer metric queries so corpus cases do not skew real verdict counts.

---

[< Docs index](README.md) | [Project README](../README.md) | [Feature index](feature-index.md)
