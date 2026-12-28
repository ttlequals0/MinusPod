# System One

[< Docs index](README.md) | [LLM providers](llm-providers.md) | [Project README](../README.md)

MinusPod includes a native System One adapter for ad detection and verification, including the ad category pass. Chapter generation and Pattern Cleanup are unsupported on System One routes.

As of 2.103.1, the ad reviewer does not run on System One or TypeSafe. It requires an LLM provider, and Settings > Detection > Ad reviewer displays a notice when it would run on System One.

## Providers and credentials

Open Settings > AI and transcription > LLM provider to choose a provider for each credential slot. The System One providers are:

| Provider | Endpoint | Credential |
| --- | --- | --- |
| TypeSafe | Fixed TypeSafe System One endpoint | Provider A: `TYPESAFE_API_KEY` or its saved TypeSafe key. Provider B: its saved slot key. |
| System One compatible | `<base-url>/systemone` | Provider A: `SYSTEMONE_API_KEY` or its saved compatible key. Provider B: its saved slot key. |

- Model discovery for System One compatible uses `<base-url>/models`.
- Provider A uses its saved compatible base URL or `SYSTEMONE_BASE_URL`. Provider B uses its saved slot base URL.
- A compatible base URL is required and does not inherit `OPENAI_BASE_URL`.
- TypeSafe uses its fixed endpoint and requires no base URL.
- The slots have separate credentials and endpoints. Select a model from the catalog or enter an ID that the endpoint supports.

Test and Test connection check only the model catalog and require no stage model, and a public catalog may accept any key. Automatic inference health checks still require a model selected for a supported stage on that slot.

The `openai-compatible` route remains supported for the recognized Jev model IDs `jev-latest`, `jev-preview`, and `typesafe/jev`. MinusPod does not infer System One behavior from an unknown model name. This route does not make chapters or Pattern Cleanup supported.

## Using OpenRouter

OpenRouter serves System One models at `https://openrouter.ai/api/v1/systemone`, the path that the System One compatible provider calls. To use it:

1. Open Settings > AI and transcription > LLM provider and choose System One compatible.
2. Set the base URL to `https://openrouter.ai/api/v1`.
3. Paste an OpenRouter API key into the System One compatible key field. The key saved for the OpenRouter chat provider is a separate setting and is not reused.
4. Select a model for detection and verification.

With an OpenRouter base URL, the model list displays only OpenRouter's decision models. OpenRouter reports the cost of each request, and MinusPod records that figure.

Detection and the ad category pass were checked with `typesafe/jev-1.14`. Other decision models on OpenRouter are untested. OpenRouter returns a 400 when a model cannot answer a question type, so verify results on a few episodes before relying on another model.

## Supported phases

| Phase or feature | Support | Behavior |
| --- | --- | --- |
| Ad detection | Supported | Uses the System One detection adapter and the selected slot's profile. |
| Verification | Supported | Uses the verification stage's effective provider, model, slot, and profile. |
| Ad category classification | Supported | This is part of ad detection. It can be enabled or disabled per profile. |
| Ad reviewer | Unsupported | Rejected with a 400 when saved, and does not run. Choose an LLM provider. |
| Chapter generation | Unsupported | Enabled chapter generation cannot be saved or run when its effective route is System One. Choose a chat provider and model or disable chapter generation. |
| Pattern Cleanup | Unsupported | Enabling scheduled cleanup or starting a manual run is blocked on a known System One route. Choose a chat provider and model. |

Unsupported selections remain visible so that you can repair them.

TypeSafe and System One compatible providers are never offered as a chat failover target. A failover configuration that resolves to a System One route counts as unconfigured.

## How detection is scored

One detection window becomes one System One request. Each transcript line in the window receives one yes or no question. Questions per API request sets the maximum number of questions that share a request. The adapter sends fewer when the provider rejects a request as too large (see [Automatic request splitting](#automatic-request-splitting)). Windows overlap by the detection overlap setting, and the overlap is scored twice.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="images/wf-systemone-dark.svg">
  <img alt="A transcript split into overlapping windows, where the overlap is scored twice. One window becomes one request: a shared state, one question per line split into batches that include the same state, and a prefill per batch. A max prompt tokens budget splits oversized windows. Yes or no answers feed the decision gate, which cuts, holds or keeps" src="images/wf-systemone-light.svg">
</picture>

## Independent tuning profiles

Tuning is stored per credential slot and provider type: Provider A TypeSafe, Provider A System One compatible, Provider B TypeSafe, and Provider B System One compatible.

- Switching providers or slots keeps each profile.
- Profiles are included in configuration exports. Importing an older export merges only the fields it contains and keeps newer values already saved at the destination. Removed reviewer tuning fields in older exports are ignored.
- Reset profile restores that profile's defaults.

System One tunables are under Settings > AI and transcription and show one profile for the selected slot's current native provider type. When both slots use native providers, the Provider selector switches between A and B. Changing a slot's provider type keeps the other profile's saved values and unsaved edits. A saved native Provider B profile remains editable when Provider B is disabled.

| Setting | TypeSafe default | Compatible default | Meaning |
| --- | ---: | ---: | --- |
| Detection confidence threshold | 0.95 | 0.95 | Probability required to open a detected segment. |
| Minimum confidence to continue a segment | 0.40 | 0.40 | Probability required to extend an open segment. Must not exceed the detection threshold. |
| Run ad category classification | On | On | Makes the additional category request for detected segments. |
| Neighboring segments for category context | 2 | 2 | Transcript segments included on either side for category classification. |
| Default ad category | Sponsor | Sponsor | Category used when the category pass is disabled. |
| Logical request deadline | 75 seconds | 75 seconds | A single total budget for all stages of a logical adapter call. Each HTTP request also has the common slot timeout. The deadline applies per request and overrides a longer provider timeout. Local prefill on a 16k context may exceed 75 seconds, so increase it for slow local backends. |
| Questions per API request | No limit | No limit | Optional protocol cap. Requests are split in order when a cap is set. Uncapped requests may contain several hundred questions (one per transcript segment in the window). Some third-party endpoints reject large requests (Bespoke Labs Nimble accepts 64). The cap is a manual upper bound; see Automatic request splitting. |
| Prompt token budget | No limit | No limit | Optional budget in estimated tokens (4 characters per token) for one detection request. A window above it is split into the fewest equal parts that fit, sent separately, and the answers are merged. Set it a little below the model's context, for example, about 7000 for an 8k model. Blank sends each window whole. The category pass is not split. |
| Request size limit | No limit | No limit | Optional serialized JSON request-body cap. |
| Maximum Choice options | 255 | No limit | TypeSafe's fixed limit is 255; compatible endpoints can use an operator-set limit. |
| Maximum concurrent operations | 4 | 4 | Per-process capacity for logical operations sharing an endpoint and credential. A waiting operation uses the logical deadline. Set this to the backend's parallelism. |
| Maximum Retry-After wait | 5 seconds | 5 seconds | Caps the upstream rate-limit wait on the first retry, within the logical deadline. Zero permits no upstream-hint wait. |

Context overflow:

- If the backend responds to a detection request with a 400 that reports a context overflow, MinusPod splits that part in half and retries, up to 3 times (8 parts).
- If the smallest part still fails, the run summary records the window as lost to a context overflow.
- Cost scales with segment count because each segment is one question against the entire window.
- On local servers that cannot reuse the prompt cache across batches (llama.cpp reports "forcing full prompt re-processing" for hybrid models), every batch pays a full prefill of the window. Smaller windows or a hosted System One model fix that.
- Ollama's context comes from the model (the Modelfile `num_ctx`) and is not sent on System One routes. A proxy such as LiteLLM may not pass it through.

Concurrency:

- Capacity is shared across slots and provider types when the normalized endpoint and credential match. If those profiles specify different capacities, active and queued work observes the stricter limit.
- The queue is process-local. Waiting is bounded by the logical request deadline and observes cancellation and credential changes.
- A local queue timeout sends no upstream request, creates no request-usage row, does not trip the provider circuit breaker, and does not trigger chat failover.

Retries and cost:

- HTTP retry count uses the per-slot retry setting. TypeSafe and compatible providers use two retries (Default: 2). Shared retry and Retry-After handling are covered in [LLM providers](llm-providers.md#system-one-request-limits).
- Each actual POST attempt has its own request usage record. Missing token usage remains unknown, not zero.
- TypeSafe's known Jev price is $0.042 USD per 1 million input tokens, with free output tokens. Compatible endpoint costs use provider-reported costs or configured pricing; otherwise, they remain unknown.
- Caller prompts, policy, and context are translated into the adapter's questions. Saved temperature, thinking budgets, token caps, JSON-schema controls, and Ollama context settings are kept but ignored on System One routes.


## Automatic request splitting

Some decision models reject a request that contains too many questions, and the limit is rarely published. When the provider responds with HTTP 400, 413, or 422 to a request with more than one question, the adapter retries with half as many questions per request and keeps the answers that it already has. It remembers the working size for an hour, so subsequent windows start at that size. The adapter halves at most four times per request and then reports the provider's error. A request with one question that is rejected fails as before. The Questions per API request setting remains a manual upper bound, and the lower of the two applies.

## Statistics

The Stats page separates logical System One calls from HTTP requests. A logical call may contain several detection or category requests.

- Logical diagnostics include the phase, outcome, and reason. Calls recorded by earlier versions, including reviewer calls, still count.
- The Average call time card displays milliseconds. Average logical time covers complete adapter calls, including local waits and retries. HTTP dispatch time sums actual request attempts.
- Token totals and known costs include only reported values or estimates from known pricing. Missing or partial usage remains unknown.
- `GET /api/v1/stats/systemone` supports the filters `from`, `to`, `podcastSlug`, `provider`, and `model`. Date filters select whole days of the `tz` query parameter's time zone (default UTC).

Pattern Cleanup statistics (`GET /api/v1/stats/cleanup`) are defined in [Pattern Cleanup > Statistics](pattern-cleanup.md#statistics).

## Migration and configuration backup

An installation that calls the TypeSafe Jev proxy via `openai-compatible` can keep that route when its model is one of the recognized IDs above. To move to the built-in TypeSafe provider:

1. Select TypeSafe for the credential slot.
2. Save that slot's TypeSafe API key.
3. Select the model that TypeSafe offers and route detection or verification to that slot.

No `OPENAI_BASE_URL` value is reused as a System One compatible base URL.

A custom System One endpoint uses the System One compatible provider. Set its own base URL and key for the selected slot. Requests go to `/systemone`, and models are discovered from `/models` under that base URL.

System One profiles and credentials are included in Configuration Import / Export. Credentials are re-encrypted for the destination installation. Merging rules are covered in [Configuration Import / Export](configuration-import-export.md).

## Upstream source and license

The adapter is ported from [MinusPodJev](https://github.com/ttlequals0/MinusPodJev), commit `8ef6033459d8d32b3437db915b9175c2241c34f0`. The upstream project is MIT licensed, and its notice is kept in [`src/systemone/LICENSE`](../src/systemone/LICENSE). Server, proxy authentication, response caching, and module-level metrics are not part of MinusPod's native adapter. Sponsor candidate lookup uses MinusPod's existing sponsor service.

[< LLM providers](llm-providers.md) | [Docs index](README.md) | [Feature index](feature-index.md)
