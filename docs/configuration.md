# Configuration & Experiments

[< Docs index](README.md) | [Project README](../README.md)

---

## Contents

- [Configuration](#configuration)
- [Global feed defaults](#global-feed-defaults)
- [Audio leveling](#audio-leveling)
- [When a settings change takes effect](#when-a-settings-change-takes-effect)
- [Output audio](#output-audio)
- [Experiments](#experiments)
- [Pattern Cleanup](#pattern-cleanup)
- [Reprocessing](#reprocessing)
- [AdSieve (Beta)](#adsieve-beta)
- [Splice check](#splice-check)
- [Offline Queue](#offline-queue)
- [Rate-Limit Hold](#rate-limit-hold)
- [Processing Schedule](#processing-schedule)
- [Whisper Pool](#whisper-pool)
- [Outbound Requests](#outbound-requests)
- [Scheduled Database Backups](#scheduled-database-backups)
- [Feed Refresh and Podping](#feed-refresh-and-podping)

## Configuration

All configuration is in the web UI or REST API. No config files needed.

### Adding Feeds

Add a feed from the dashboard at `/ui/` (Add Feed, RSS URL, optional custom slug) or with `POST /api/v1/feeds` (see [API & Webhooks](api-and-webhooks.md#api)).

A feed's page has the tabs **Episodes**, **Feed settings**, **Ad distribution** and **Audio cues**, plus **Local audio** on local feeds and **YouTube** on YouTube feeds. The open tab is kept in `?section=` (`episodes`, `settings`, `ads`, `cues`, `local`, `youtube`). The per-feed settings below are on the Feed settings tab.

### Global feed defaults

Settings > Global defaults controls verification and cross-fetch differential. Verification can run or be skipped. Cross-fetch can run automatically for feeds that look DAI-served, always run, or stay off. Settings > Transcripts and chapters controls chapter mode: preserve upstream chapters automatically, always generate chapters, or turn chapters off. During normal processing, the mode is applied only when Generate Chapters is on.

New feeds use each global choice. A feed set to Inherit continues using that choice; an explicit Feed Settings value overrides it. The same controls are available through `PUT /api/v1/settings/ad-detection` and `PATCH /api/v1/feeds/{slug}`; see the [OpenAPI specification](../openapi.yaml) for fields and accepted values.

**Require manual approval.** Off by default. Turn it on in Settings > Global defaults, or set one feed to On in Feed Settings (Inherit follows the global choice). A finished episode then stays out of the served RSS feed, the Recents feed and the audio URL until you approve it. Meanwhile the audio URL answers 503 with `Retry-After: 1800`, and an `Episode Awaiting Approval` event replaces `Episode Processed`. An `Episode Pending Review` event fires alongside either event when the finished episode has detections held for review. Approve from the episode page, the Queue page's Episode review tab, or `POST /api/v1/feeds/{slug}/episodes/{id}/approve`. A recut also approves the episode. Once approved, an episode stays approved through later reprocesses. The API fields are `requireManualApprovalDefault` on `PUT /api/v1/settings/ad-detection` and `requireManualApproval` on `PATCH /api/v1/feeds/{slug}`.

**Widen held ads by (seconds).** 0 to 120, default 0, set in Settings > Global defaults. At 0, a held ad's edges stay within the reviewed span plus or minus 0.5 seconds, and Adjust only records the new span for the next recut. A higher value lets you move the edges that many seconds past the reviewed span, stopping at cut, approved, kept and rejected neighbours and the episode edges, and makes Adjust approve the held ad at once. It applies to all feeds; there is no per-feed control. The API field is `heldWidenSeconds` on `PUT /api/v1/settings/ad-detection`; a value outside 0 to 120 or a non-number is a 400.

### Auto-process window

A new episode is auto-queued only if it was published within the auto-process window; older ones stay discovered until you process them. The default is 48 hours and the range is 1 to 720 hours. A feed can set its own window in Feed Settings; leave it empty to inherit the global value. API fields: `autoProcessMaxAgeHours` on `PUT /api/v1/settings/ad-detection` and `autoProcessMaxAgeHoursOverride` (null inherits) on `PATCH /api/v1/feeds/{slug}`.

### Audio leveling

Audio Leveling evens out quiet and loud passages in the processed audio. It runs an additional ffmpeg pass using the `dynaudnorm` filter after ad removal, with Gentle, Normal, Aggressive, Extreme, and Maximum intensity presets. The additional pass adds processing time; it does not change detection or ad-cut boundaries.

A feed can override the on/off choice in Feed settings > Audio leveling: Use global setting (the default), On or Off. The intensity preset stays global. A change applies to episodes processed afterward and to any later recut or reprocess, which reads the current settings; other episodes keep their audio. A recut starts from the retained original, so leveling is never applied twice. API: `audioNormalizeEnabled` and `audioNormalizeIntensity` on `PUT /api/v1/settings/ad-detection`, and `audioNormalizeOverride` (`true`, `false` or `null` to inherit) on `POST /api/v1/feeds` and `PATCH /api/v1/feeds/{slug}`. It is also in the config export and import.

### Ad Detection Settings

Customize ad detection in Settings:
- **LLM Provider** - Switch between Anthropic (direct API), OpenRouter, Ollama (local), or OpenAI-compatible endpoints at runtime without restarting the container
- **AI Model** - Model for first pass ad detection. A provider selector sits beside it; leave it on Default to use the LLM Provider above, or pick a different configured provider to run detection there instead
- **Verification Model** - Separate model for the post-cut verification pass. Its provider selector defaults to Same as detection and can be pointed at any other configured provider
- **Chapters Model** - Model for chapter generation (a small model like Haiku works well here). Its provider selector also defaults to Same as detection
- **Ad chapters** - Set a category's segment action to Mark (see Segment categories below) to publish it as a skippable chapter instead of just leaving it in the audio. See [Podcasting 2.0 > Ad chapters](podcasting-2.0.md#ad-chapters)
- **Audio Bitrate** - Output bitrate for processed audio (default 128k)
- **Audio Encoder Compression Level** - ffmpeg's `libmp3lame` `-compression_level`: 0 is slowest and best quality, 9 is fastest. Default `default` leaves the flag unset, so ffmpeg's own encoding behavior is unchanged
- **System Prompts** - Customizable prompts for first pass and verification detection
- **Ad break filler gap threshold** - ads in the same break separated by less than this many seconds of speech are merged into one cut. Default 12 seconds. Set to 0 to disable. Merges that would exceed 5 minutes total are skipped. See [Nearby-Ad Merge](how-it-works.md#nearby-ad-merge)
- **Compare with the publisher transcript** - diffs the Whisper transcript against the feed's `podcast:transcript` tag, when one exists, and uses missing speech as ad evidence. On by default; each feed can override it (Feed Settings > Advanced > Transcript diff). See [Upstream Transcript Differential](transcript-differential.md)
- **LLM Tunables** - See below

Each customizable prompt (first pass system, verification, chapter, and the Ad Reviewer's review and resurrect prompts under Settings > Detection > Prompts) has its own **Reset** button next to its label, in addition to the section-wide "Reset Prompts to Default" / "Reset Reviewer Prompts to Default" buttons. The per-prompt button is a two-click confirm; it stays visible but disabled (with a tooltip) while that prompt is already at its default, so a customized prompt is easy to spot and revert without resetting every prompt at once.

### Audio fingerprinting

Settings > Detection > Audio fingerprinting controls how stored ad fingerprints are matched against new episodes. It needs no model and stays enabled when the LLM provider is None. How fingerprints are made and matched is in [How It Works > Audio fingerprints](how-it-works.md#audio-fingerprints).

| Setting | Meaning | Default | Allowed | Why this default |
|---------|---------|---------|---------|------------------|
| Enable audio fingerprinting | Turns fingerprint matching on or off for the install | On | On or off | Matching is cheap and needs no model |
| Match strictness | Minimum similarity for a match | 65% | 65% to 95% | The value used before the setting existed. In synthetic tests a value below 65% had no measured effect on the matcher. Raising it gives fewer false matches and more missed repeats |
| Minimum coverage | Share of the stored ad that must be found | 50% | 10% to 100% | Starting value. Applies to matches with under 20 s of matching evidence. A match with 20 s or more counts below it as a partial match, and only the matched part is cut. Plain or repetitive audio counts for less evidence than its length. At 100%, a match with under 20 s of evidence must find the whole stored ad, and matches with 20 s or more still count as partial |
| Gap tolerance | Longest dropout bridged inside one match | 3.5 s | 0 to 15 s | Starting value. Raising it bridges longer dropouts such as a swapped-in sound, and a longer damaged stretch than this splits the match |
| Minimum ad length | Shortest span that gets a fingerprint | 5 s | 3 to 30 s | The shortest span fingerprinted before the setting existed |

A value outside the allowed range is rejected with a 400. Changes apply to later runs and to Re-detect ads. They never re-fingerprint ads that are already stored, and each setting has a reset to its default. The settings are included in configuration export and import. API: `fingerprintEnabled`, `fingerprintMatchStrictness`, `fingerprintMinCoverage`, `fingerprintGapToleranceS` and `fingerprintMinAdLengthS` on `PUT /api/v1/settings/ad-detection`.

### Seed sponsors

Four toggles decide which LLM passes are handed the running list of known sponsors: Detection, Verification, Reviewer, and Resurrect. Turning one off does not turn off that pass; it stops seeding its prompt with prior sponsors, so the pass judges each candidate on its own. Turning off Reviewer, for example, makes that pass an independent second opinion rather than a check that already expects the sponsor it is reviewing.

All four default on. API: `PUT /api/v1/settings/ad-detection` with `seedSponsorsDetection`, `seedSponsorsVerification`, `seedSponsorsReviewer`, `seedSponsorsResurrect` (booleans).

### Ad Reviewer

The ad reviewer is a third LLM stage that sits between detection and audio cutting. After pass 1 detection (and again after pass 2), the reviewer takes each candidate ad along with 60 seconds of transcript on either side. It decides one of three things: confirm the detection as is, adjust the start or end timestamps within a configured cap, or reject the segment as a false positive. The reviewer also gets a second look at validator-rejected detections whose confidence sits within 20 percentage points of your `min_cut_confidence` slider, and may resurrect them as real ads.

It is on by default for new installs. An install that upgraded from a release where it was off keeps it off until you turn it on under Settings > Detection > Ad reviewer. With the LLM provider set to None, or when the review route resolves to System One, it does not run and costs nothing. Settings reset leaves this switch as you set it.

When it helps most:

- Comedy and fiction podcasts that include in-bit fake sponsor reads (the torture test for this feature)
- News shows that read sponsor-adjacent copy editorially without it actually being an ad break
- Hosts who organically mention their own other shows or Patreon, where the detector flags a non-ad as promotional
- Episodes where you have noticed the cut is starting a few seconds late or ending a few seconds early

Cost is one extra LLM call per detected ad, and one extra call per rejected detection in the resurrection band.

Run the reviewer on a more capable model than detection and verification. Those two passes read every window of every episode and account for most of the token volume, so they can run on cheaper models. The reviewer sees only the candidate ads and their surrounding transcript, judges each proposed cut once, and decides its boundaries and holds, so a stronger model there costs little extra. To do this, set Ad reviewer provider to `Provider A` or `Provider B` (not `Same as pass`) and choose the model under Ad reviewer model, both in Settings > AI and transcription > AI models next to the detection and verification models.

The switch and behavior settings live under Settings > Detection > Ad reviewer. The provider and model are chosen under Settings > AI and transcription > AI models:

- **Enable ad reviewer** - master toggle, on by default for new installs
- **LLM provider required** - System One and TypeSafe are not supported for the reviewer as of 2.103.1. A review provider or model that routes to System One is refused with a 400 when saved. If `Same as pass` or a slot still resolves to System One, the reviewer does not run and a notice appears here (`reviewerNeedsLlm` in `GET /api/v1/settings`); choose an LLM provider under AI models
- **Ad reviewer provider** (AI models) - `Same as pass` (default) runs the reviewer on whichever provider and model resolved the pass it is reviewing, and ignores the review model setting below. Pick `Provider A` or `Provider B` to run the reviewer on that slot instead, such as detection on Provider A with review on a more capable model from a Provider B account
- **Ad reviewer model** (AI models) - only used when Ad reviewer provider is not `Same as pass`. `Same as pass model` reuses the pass-1 detection model on pass-1 review and the verification model on pass-2 review. You can override to a single specific model for both reviewer passes (for example, run pass-1 detection on a smaller cheap model and run reviewer on a larger model that is better at boundary work)
- **Runs on** (read-only) - the provider and model the reviewer resolves to, with a link to AI models
- **Max boundary shift** - caps how far the reviewer can move start or end timestamps when it chooses adjust. Default 60 seconds. Enforced in code regardless of what the prompt says
- **Review prompt** - system prompt for the confirm/adjust/reject reviewer
- **Resurrect prompt** - system prompt for the resurrect/reject reviewer over rejected detections

Reviewer activity surfaces in two places:

- The episode detail page shows the original timestamps on top and a `Reviewer: MM:SS - MM:SS` line beneath when the reviewer adjusted boundaries. Reviewer-rejected ads carry a `Source: Reviewer` tag in the rejected detections list.
- The Stats page shows an Ad Reviewer Stats card with verdict counts (confirmed, adjusted, rejected, resurrected, failed), pass-1 and pass-2 adjustment counts, average boundary shift in seconds, and resurrection count. The card hides when the reviewer has not run.

### Text recurrence hints

Settings > Global defaults has a Text recurrence hints toggle. When on, MinusPod compares the current transcript against a show's last two or more processed episodes and flags spans of wording that repeat near-verbatim, such as intros, credits, and other boilerplate. Those spans go to pass 1 detection as a hint; nothing is ever cut on text recurrence alone.

Off by default. API: `PUT /api/v1/settings/ad-detection` with `textRecurrenceHints` (boolean).

### Detection Tuning

Settings > Detection > Ad detection has two grouped subsections for tuning how aggressively the verification pass and the cross-fetch differential stage act on what they find. All six controls are database settings; API: `PUT /api/v1/settings/ad-detection` (see `openapi.yaml`).

**Verification pass** - governs standalone catches: ads pass 2 finds that pass 1 missed and that overlap no pass-1 marker.

| Control | Default | Range | Notes |
|---|---|---|---|
| Hold floor | 0.60 | 0.0 - 1.0 | Confidence a standalone verification catch must reach to hold for review. Below it, the catch is dropped and logged instead of surfacing. |
| Autocut | off (0) | 0.5 - 1.0, or off | When enabled, cuts a standalone catch automatically once it reaches this confidence, instead of holding it for review. Off by default, so catches only ever hold or drop. |
| Pattern-learning floor | 0.85 | 0.5 - 1.0 | Minimum confidence before a detection can teach the pattern matcher a new sponsor. Applies to ads up to 90 seconds. |
| Pattern-learning floor, long ads | 0.92 | 0.5 - 1.0 | Same floor for ads longer than 90 seconds. Higher by default, since a long span is costlier to learn wrong. |
| Learning minimum length | 15s | 1 - 600s | Below this, a detection is usually a fragment or a passing mention rather than an ad, so nothing is learned from it. |
| Learning maximum length | 120s | 1 - 1800s | A longer detection is split at its ad transitions and each read is learned separately. Raise this for feeds whose ad blocks run long. |

A held standalone catch carries a `verification_miss` hold reason and shows a "Verification catch" chip in the Held for Review section; it gets the same waveform editor and approve/dismiss flow as any other held ad. See [Held for Review](how-it-works.md#held-for-review) and [Verification Pass](how-it-works.md#verification-pass).

**Differential detection** - governs the cross-fetch stage's candidate and hold gates.

| Control | Default | Range | Notes |
|---|---|---|---|
| Correlation ceiling | 0.60 | 0.0 - 1.0 | A cross-fetch region becomes a differential candidate only when its measured correlation is at or below this value. A higher correlation means the two fetches matched too closely to be a real ad swap. |
| Hold minimum length | 10s | 0 - 120s | An uncorroborated differential candidate shorter than this is dropped instead of held for review. Set to 0 to hold a candidate of any length. |

Raise the correlation ceiling if genuine ad swaps are being missed as alignment noise, or lower it if identical-content regions are surfacing as false differential candidates. Raise the hold minimum length if short re-roll noise is showing up as holds; lower it (or disable it) if a feed's shortest DAI fills are being dropped before you get a chance to review them. See [Cross-Fetch Differential](how-it-works.md#cross-fetch-differential) for how these gates fit into the stage, including how audio cue templates corroborate candidates independently of both settings.

#### Opening window exclusion

`adDetectionExcludeStartSeconds` (Settings > Detection > Ad detection, 0 to 600 s, default 0) ignores any ad marker that begins inside the first N seconds of an episode, so a show's opening cue is not mistaken for an ad break. The exclusion applies to the first pass, cue pairs, and the verification pass. Each feed can inherit the global value, disable it with 0, or set its own 1 to 600 s window (`adDetectionExcludeStartOverride` in Feed Settings). A marker that starts inside the window is not cut; markers that start at or after the boundary are handled normally. The setting takes effect on the next process or reprocess.

#### Longest single LLM detection

`maxLlmWindowAdSeconds` (Settings > Detection > Ad detection, "Longest single LLM detection", 60 to 900 s, default 420 s) is the longest single ad the model may report for one detection window. A longer one is discarded as implausible. For each feed the cap is the largest of this global value, the feed's max ad duration cap and the feed's max ad duration (reject) override. A show whose mid-roll is one continuous 8 to 10 minute block can be detected as one span by raising either feed value. The global max ad duration setting does not raise it. The verification pass uses the same per-feed cap. API: `PUT /api/v1/settings/ad-detection` with `maxLlmWindowAdSeconds` (number); feed caps are `maxAdDurationOverride` and `maxAdDurationRejectOverride` on `PATCH /api/v1/feeds/{slug}`.

### Tuning LLM behavior per stage

Each LLM pass can be tuned independently from Settings. The five passes:

1. **Ad Detection (Pass 1)** - first scan of the full transcript
2. **Verification (Pass 2)** - second scan against the processed audio
3. **Reviewer** - optional confirm/reject pass (shared by both reviewer invocations)
4. **Chapter Boundary Detection** - finds topic transitions
5. **Chapter Title Generation** - writes titles for those chapters

Controls available on each:

| Control | Range | Notes |
|---|---|---|
| Temperature | 0.0 - 2.0 | 0.0 is fully reproducible. Keep detection and chapter boundaries low. Not sent to Anthropic: API version 2026-10-21 removed temperature, so Anthropic stages run at the model default. |
| Max tokens | 128 - 32768 | Response cap. Truncated JSON fails parsing; the salvage helper only recovers single-ad cases. OpenAI-compatible endpoints receive it as `max_tokens`; OpenAI, Azure OpenAI and OpenRouter receive `max_completion_tokens`. |
| Reasoning | Provider-aware | Older Anthropic models use a token budget (1024-65536 tokens). Adaptive-only Anthropic models, OpenAI, OpenRouter, and Ollama use an effort level (`none`, `low`, `medium`, `high`). |

Anthropic stages expose both controls. The stage's model determines which setting applies; the other value stays saved for later use. Blank effort uses the configured default. See [Anthropic reasoning](llm-providers.md#reasoning-settings) for what `none` and a blank value do.

Local thinking models can loop at temperature 0.0 with reasoning on. In one report a model repeated the same paragraph of reasoning until the request timed out. If a detection window on a local model keeps timing out, try the sampling settings the model's authors recommend for thinking mode, or set a presence penalty in the server's model configuration.

#### Fallback when the provider rejects a value

If a provider rejects temperature, reasoning, or thinking settings, that in-flight call can retry once with a compatible fallback. A concurrent call that records the same incompatibility does not consume the retry. Processing history stores a sanitized notice for each pass whose reasoning or thinking value was rejected. The notice includes requested and fallback values but no provider error text. The episode page shows notices from the latest completed run. A later pass tries its configured values again.

#### Retry when reasoning uses the whole output budget

When a detection window runs out of output tokens while the model is still reasoning, the window is retried with less reasoning. The retry lowers one level at a time by default: first to low effort, then, if the low retry also runs out, to reasoning disabled. A window already at `none` has nothing to lower. Adaptive-only Anthropic models stop at low effort and never go to disabled. Models where low and disabled send the same request (Anthropic models with a token budget) go straight to disabled.

The `reasoningFallbackLevel` setting chooses the level of the first retry. It has three values:

- `auto` (default): `none` on the native Ollama provider, `low` on every other provider. Many local models only support thinking on or off, so a low retry on native Ollama would repeat the same request and exhaust the budget again. An OpenAI-compatible endpoint that points at an Ollama server counts as OpenAI-compatible and gets `low`. A failover provider is judged by its own type.
- `low`: retry at low effort, then with reasoning disabled. Choose it on Ollama for a model with named effort levels, because low effort usually keeps ad boundaries more accurate than turning reasoning off.
- `none`: retry with reasoning disabled straight away. Choose it on any other provider whose model only supports thinking on or off but accepts a named effort and treats it as on. MinusPod cannot detect such models.

The setting is global and also applies to the reviewer, chapter and verification calls.

#### Env-var defaults

Every tunable has a matching env var (`DETECTION_TEMPERATURE`, `VERIFICATION_MAX_TOKENS`, `REVIEWER_REASONING_LEVEL`, etc.). The env var supplies the default; a value saved in Settings wins over it, like every other env-backed setting. When the env var is set, the control shows a note naming the variable it inherits its default from. Full list in `.env.example`.

#### Ollama context window

Ollama truncates prompts that exceed its context window without telling you. It keeps only the last half of the window, so the start of the prompt, the instructions included, is dropped and the model answers without them. The default is often 2048 tokens, too small for a full-transcript pass, and detection fails silently. When the active provider is Ollama, Settings exposes a **Context window (num_ctx)** field. Env-var alias: `OLLAMA_NUM_CTX`.

Set it to **32768** or higher with the default window settings, and stay within your model's trained context. The largest prompts are:

| Call | Prompt size with defaults |
|---|---|
| Chapter boundary detection (2700 s chapter windows) | 18k to 23k tokens |
| Ad detection, 600 s window, fast-talking show | up to ~18k tokens |
| Ad detection, 600 s window, typical show | 10k to 13k tokens |

At 16384 every chapter call is cut and chapters degrade to a single chapter. A larger context needs more memory for the KV cache, so on memory-constrained hosts the alternative is smaller detection windows (below) and chapter windows.

#### Detection window geometry

Long episodes are chunked into overlapping windows before being sent to the detection LLM. These controls are global rather than per-stage, and sit above the per-stage controls:

| Control | Range | Default | Notes |
|---|---|---|---|
| Window size | 120-10800 seconds | 600s | How much audio each detection request covers. Lower values reduce tokens per request and help small local models or low-tier provider plans stay under per-minute caps. Raise it toward the top of the range for low-request-rate providers (e.g. free tiers capped at a few requests per minute) so more of the transcript fits in fewer calls. |
| Window overlap | 0-1770 seconds | 180s | Trailing overlap between consecutive windows so an ad straddling a boundary is still visible in the next window. Must be strictly less than window size. |

Window size and overlap also size System One windows. A dense transcript at 600s can reach about 9000 tokens, so set the System One **Prompt token budget** (`maxPromptTokens`) to split windows automatically when they estimate above it.

API: `PUT /api/v1/settings` accepts `windowSizeSeconds` and `windowOverlapSeconds`. Cross-field validation rejects `overlap >= size` with a 400. The reset-to-default buttons in the UI clear the stored value so the built-in defaults apply on the next episode; no restart needed.

When the provider returns a 429 because a single window's request exceeds the per-minute token cap, MinusPod flags the episode with a `Rate Limit Structural` error and fires the matching webhook (see [API & Webhooks](api-and-webhooks.md#events)). Lower **Window size** here, or move to a higher provider tier; the retry loop won't eventually succeed because the request itself is too big.

### VAD Gap Detector (advanced)

The transcriber uses Voice Activity Detection to skip regions it classifies as silence or non-speech. Sped-up legal disclaimers at the tail of DIA ads, distorted interstitials, and some ad intros fall into that bucket and never make it into the transcript. Since MinusPod's Claude, text-pattern, and roll detectors all run against the transcript, these regions are invisible to them and can leak into the processed output, usually at the very start or end of an episode.

The VAD gap detector runs after the other stages and treats untranscribed spans as ad candidates:

- **Head gap** at the top of the episode: cut whenever the first transcribed segment starts more than `VAD_GAP_START_MIN_SECONDS` (default 3s) into the audio and nothing already covers it.
- **Mid gap** between segments: if the span is adjacent to a detected ad, the ad's boundary is extended in place. Otherwise, the gap must be at least `VAD_GAP_MID_MIN_SECONDS` (default 8s) AND have ad-signoff language before it or show-resume language after it. Neutral content pauses are left alone.
- **Tail gap** at the bottom: cut when the span is at least `VAD_GAP_TAIL_MIN_SECONDS` (default 3s) and the postroll detector hasn't already marked it.

Disable with `VAD_GAP_DETECTION_ENABLED=false` or via `PUT /api/v1/settings` `{"vadGapDetectionEnabled": false}`. The knob is intentionally not in the UI; operators reach it via env or API.

If the detector is cutting too aggressively on a specific podcast, raise the mid threshold before disabling. `VAD_GAP_MID_MIN_SECONDS=15` or higher restricts the standalone mid path to very long spans; the adjacent-ad-extend path still fires regardless.

### Provider API Keys

You can set the Anthropic, OpenAI-compatible, OpenRouter, Ollama, and remote Whisper keys from the UI (Settings > AI and transcription > LLM provider and Transcription) or via `PUT /api/v1/settings/providers/<name>`. No container restart needed. Keys are encrypted with AES-256-GCM.

Two things have to be in place first:

1. `MINUSPOD_MASTER_PASSPHRASE` set in the container environment. PBKDF2 derives the encryption key from it, so treat it like any other production secret: back it up, keep it stable, and do not commit it. To rotate, stop every worker and run `python scripts/rotate_master_passphrase.py`. The online rotation endpoint refuses the request because sibling workers cannot safely receive a new passphrase.
2. An admin password set in the UI, so Settings is reachable. The password gates the surface only; it isn't part of the crypto. Changing it leaves stored keys untouched.

If the passphrase is missing, the key inputs collapse to a "Setup required" note, the API returns `409 provider_crypto_unavailable`, and env-var credentials keep working. GET responses never include key values, only booleans plus a `db`/`env`/`none` source marker.

### Provider B

Alongside Provider A above, you can configure one Provider B: a separate provider type, base URL, and API key that a stage's provider selector can route to instead of Provider A. Use it to split cost or capacity across two accounts or providers.

Provider B is off by default. Configure it via `PUT /api/v1/settings/ad-detection`:

- `secondaryProviderEnabled` (boolean) - turns the slot on or off. A stage set to route to Provider B while this is off falls back to Provider A. Alias: `providerBEnabled`.
- `secondaryProvider` - the provider type: `anthropic`, `openrouter`, `openai-compatible`, or `ollama`. An empty value clears it. Alias: `providerB`.
- `secondaryProviderBaseUrl` - base URL, used only when the type is `openai-compatible` or `ollama`. SSRF-validated the same way as Provider A's base URL. Empty clears it back to the default. Alias: `providerBBaseUrl`.
- `secondaryProviderApiKey` - API key for Provider B, encrypted the same way as every other provider key. Omit to leave it unchanged; null or empty clears it. Alias: `providerBApiKey`.
- `secondaryProviderRequestsPerMin`, `secondaryProviderRequestsPerDay`, `secondaryProviderTokensPerMin` - manual rate caps; see [Manual request-rate limits](#manual-request-rate-limits). Aliases: `providerBRequestsPerMin`, `providerBRequestsPerDay`, `providerBTokensPerMin`.

The `providerB*` spellings are the current ones; the `secondary*` keys above keep working on both read and write, so an existing integration needs no change. `GET /api/v1/settings` reports both spellings side by side (`secondaryProviderEnabled` and `providerBEnabled`, and so on), plus `secondaryProviderApiKeyConfigured` (a boolean; the key itself is never returned). `POST /api/v1/settings/providers/secondary/test-connection` runs the same staged connection probe used for Provider A, but against Provider B's type, base URL, and key, so you can confirm it works before pointing a stage at it.

Changing any Provider B field lifts an active rate-limit hold for that account, the same as changing Provider A's credentials does.

Base URLs for either slot are rejected if they embed credentials in the `user:pass@host` form, on save and on a connection test alike. The URL is copied into each run's non-secret route snapshot and returned by `GET /api/v1/settings`, so an embedded password would leak. Put the key in the API key field instead. Remote Whisper is exempt, since its endpoint is not part of that snapshot.

### Per-provider timeout and retries

Each of Provider A, Provider B, and the LLM failover provider has its own request timeout and max-retries override, blank by default. A blank value falls back to the provider-type default: 120 seconds and 3 retries for Anthropic and OpenRouter, 600 seconds and 2 retries for OpenAI-compatible endpoints and Ollama. Set via `PUT /api/v1/settings/ad-detection`:

| Payload key | DB setting | Range |
|---|---|---|
| `providerATimeoutSeconds` | `llm_timeout_seconds` | 10-3600 seconds, or blank |
| `providerAMaxRetries` | `llm_max_retries` | 0-10, or blank |
| `providerBTimeoutSeconds` | `secondary_llm_timeout_seconds` | 10-3600 seconds, or blank |
| `providerBMaxRetries` | `secondary_llm_max_retries` | 0-10, or blank |
| `failoverLlmTimeoutSeconds` | `failover_llm_timeout_seconds` | 10-3600 seconds, or blank |
| `failoverLlmMaxRetries` | `failover_llm_max_retries` | 0-10, or blank |

Every value here must be a JSON integer or `null`/omitted; a numeric string (`"30"`) is rejected with a 400 rather than coerced. `null` or an empty string clears the override back to the provider-type default. A max-retries value of 0 sends exactly one request and also skips the two per-window retries, so a failing call reaches the failover provider without delay. Each slot reads its own override, whichever slot a stage uses. See [Failover](failover.md#per-provider-timeouts-and-retries) for how the failover provider's timeout and retries are used mid-run.

Transcription uses `whisperMaxAttempts` for upload attempts per chunk, including the first upload. `failoverWhisperMaxAttempts` independently sets failover transcriber upload attempts from 1 to 10. Null or blank inherits the current `whisperMaxAttempts`; omitting it leaves the override unchanged. Configure it under Settings > AI and transcription > Failover, including when the active transcriber runs locally.

### Rotating or clearing a provider key

Saving a new key, or clearing one, takes effect without a container restart. Provider settings carry a revision marker that every write path bumps, and an already-built client checks that marker before each use, so a cached connection built on the old key is rebuilt rather than reused. The marker lives in the database, so sibling workers pick up the change too, not just the one that handled the request.

Effects:

- A run in flight builds its next client against the new key. Only rotate keys this way when the provider account and endpoint remain the same.
- Clearing a key disables that slot's calls, with no grace period where the old key keeps working.
- A rate-limit hold on that account is lifted by the same save, so the queue resumes as soon as the new key is in place.

### Endpoint and model changes during an active run

Each run snapshots its routing when it starts: for every phase, the provider, the model, and the endpoint. The whole run then uses that snapshot, and it is stored with the run so a recovered run resumes on the same routes rather than silently re-resolving. Editing a stage's provider or model, or changing a base URL, therefore does not take effect on a run already underway; it applies to the next run. The ad reviewer freezes its own routing settings the same way, so a mid-run change cannot re-route review.

Credentials are the deliberate exception, as described above: the snapshot holds endpoints and model ids, never keys, and keys resolve when a client is built. Rotating a key changes what an in-flight run authenticates with; changing an endpoint does not change where it sends.

Changing a slot's endpoint, or the secondary slot's provider type, moves it to a different account. A run frozen against the old account is requeued or cancelled rather than sent to the old endpoint with the new key; see [Switching the provider account](#switching-the-provider-account). Pausing new work alone does not stop an active run. For every other setting, see [When a settings change takes effect](#when-a-settings-change-takes-effect).

### Budgets when a cost is unknown

Provider admission reserves budget before a run starts and reconciles it afterwards against what the run actually spent. When some of that spend has no resolved cost, usually an unpriced or custom model, reconciliation stays conservative. Settling on the known-only subtotal would understate the run and release budget it may well have used. Instead, the reservation is settled as uncertain and keeps counting its reserved amount against the daily total.

Admission is cautious the same way. A run whose cost cannot be estimated is denied admission by default; the behavior is configurable to allow it outright, or to allow it against a fixed fallback reservation. A run abandoned by a dead worker is also settled as uncertain rather than released whenever it had already attempted a provider call.

If your daily budget looks consumed faster than your invoices suggest, unpriced models are the usual reason. Set prices for those model ids (Settings > AI and transcription > AI models) and the estimates sharpen. The same condition surfaces per episode as `hasUnknownCost` and in the UI as a partial-total marker.

### Which run a cost figure describes

Three different questions look alike on the episode page, so the API keeps them apart:

| Field | Question it answers |
|---|---|
| `activeRunSpend` | What is the run that owns this episode right now spending? Null when no run owns it. |
| `latestRunSpend` | What did the most recent attempt spend? Includes failures and runs that made no LLM call. |
| `cumulativeSpend` | What has this episode cost across every attempt ever made? |

The active run and the latest attempted run are usually the same run. They diverge while a reprocess is in flight: `activeRunSpend` climbs live from the ledger, and `latestRunSpend` still describes the previous attempt, because a run's history row is only written when it finishes. Neither is the same as the run that produced the audio being served, which is the latest run that actually completed; a failed reprocess of a good episode changes `latestRunSpend` without changing what listeners hear.

### JSON schema response format

OpenAI-compatible and Ollama endpoints, whether the stage runs on Provider A or is routed to Provider B. When on, MinusPod asks the endpoint to enforce a JSON schema on detection, review, category repair, and trim-recovery responses instead of only asking for JSON, which cuts malformed replies. Off by default; the toggle is in **Settings > AI and transcription > LLM provider**.

Support varies by model, not just by server. MinusPod probes each model the ad pipeline is configured to use, once, after the endpoint verifies. Provider A and an enabled Provider B are both probed, and one answer is stored per model name, so two OpenAI-compatible endpoints that serve the same model name share it. Plain JSON mode is remembered the same way, so one model's rejection does not speak for the others on that endpoint. A model that rejects the schema falls back to plain JSON mode, and so does a model that passes the probe but rejects a real request. Check that your server implements `response_format` with `type: json_schema` before relying on it.

With Ollama the schema goes out as the native `/api/chat` `format` field (Ollama 0.5 or later), which constrains decoding to it, so there is no probe. Turn it on for Ollama: in plain JSON mode a model cannot return the list of ads the prompt asks for, so it names its own key (`items`, `results`, `ad_spans`) or returns a single ad object, and detections under an unknown key or past the first ad in a window are lost.

Anthropic and OpenRouter call sites are unaffected by this toggle.

### Cover art badge

Settings > Output > Cover art has an **Overlay MinusPod badge on cover art** toggle, off by default. When on, MinusPod adds a small badge to a corner of each served feed's cover art, so the filtered version is easy to tell apart from the original in your podcast app. **Badge position** picks the corner: bottom-right (default), bottom-left, top-right, or top-left, which helps when the show's own logo sits under the badge. `ARTWORK_BADGE_POSITION` seeds it on a fresh deploy. The badged image is served at `/<slug>/cover-minuspod.jpg`. A **Refresh all artwork** button in the same section re-renders every feed's cover art, which you run after toggling the setting or swapping the badge asset.

<img src="screenshots/cover-art-badge.png" alt="Podcast cover art with the MinusPod badge in the bottom-right corner" width="200">

### Pass-through mode

Pass-through is one of the presets on each feed's **Processing mode** select (Feed Settings); see [Processing modes](workflows.md#processing-modes) for the rest. Choosing it stops processing that feed's episodes entirely: each new episode is downloaded and relayed, with no transcription or ad removal. Audio may still be transcoded for serving, so pass-through is not a promise of byte-identical audio; see the caveat below. Useful for archiving originals, or for pausing ad removal on a feed without touching your podcast app.

The served feed URL does not change. Your app keeps pulling the same MinusPod feed, and switching to another mode resumes full processing for new episodes. Two caveats. First, the serving stack names episode files `.mp3` and declares `audio/mpeg`, so an enclosure that is not already MP3 is re-encoded to MP3 at the configured bitrate, as is one whose codec ffprobe cannot identify; an MP3 enclosure is relayed as-is. Second, the download size cap (`MINUSPOD_MAX_AUDIO_DOWNLOAD_MB`, default 500) still applies, so raise it before archiving very large episodes. Chapters and a transcript published on the episode's RSS item are imported and shown, with a Publisher transcript badge on the episode page. Episodes already in pass-through pick them up on their next reprocess. Episodes that were served untouched keep their original audio until you reprocess them. While the feed is on Pass-through, a full or AI reprocess just re-downloads the current copy; the per-episode Recut action still works on episodes that have a retained original and ad markers.

### Segment categories

Every detected marker carries a category (what kind of content it is) that resolves to an action (what happens to the audio). A pattern's category is set on creation (the Category select, or `category` on import) and can be changed on the pattern detail modal. See [How It Works > Segment Categories](how-it-works.md#segment-categories) for the pipeline behavior, including the keep-action guards and how a changed action map applies to already-processed episodes.

| Category | Covers | Detected by default |
|---|---|---|
| Sponsor | Paid host-read or produced reads, dynamic ad insertion, platform pre/post-rolls | Yes |
| Cross-promo | Other-show and network promos | Yes |
| Self-promo | Patreon, merch, subscribe/donate for the show itself | Yes |
| Interaction | Follow/rate/review prompts | Yes |
| Intro | Show intro or theme | Only when Detect intro, outro, and housekeeping segments is on |
| Outro | Outro and credits | Only when Detect intro, outro, and housekeeping segments is on |
| Recap | "Coming up", headline bumpers, "listen next" housekeeping | Only when Detect intro, outro, and housekeeping segments is on |

Each category maps to one action:

| Action | Effect |
|---|---|
| Remove | Cut from the audio. Default for every category. |
| Beep | Replaced with a tone; the episode's duration is unchanged. |
| Keep | Left in the audio untouched. |
| Mark | Left in the audio untouched, and published as a skippable chapter. See [Podcasting 2.0 > Ad chapters](podcasting-2.0.md#ad-chapters). |

Resolution order: a per-feed override, if set, wins; otherwise the global default applies; otherwise the action is remove. Segment actions have their own dedicated **Segment actions** card in Settings (a sibling of Global defaults, not nested inside it). Set the global map there. Set per-feed overrides on the feed's settings page under the same **Segment actions** heading; each category starts inherited from the global map until you set it explicitly. API: global map is `segmentCategoryActions` on `PUT /api/v1/settings/ad-detection` (a partial map, merged over the stored global map); per-feed overrides are `segmentCategoryActions` on `PATCH /api/v1/feeds/{slug}` (replaces the stored override map outright; `null` clears every override).

Show-segments detection (whether intro, outro, and recap markers get produced at all) has its own global default alongside the global action map on the **Segment actions** card, off by default, and saves immediately when toggled. A feed inherits that default until it sets its own value: the feed settings page exposes an explicit **Inherit / On / Off** choice (`detectShowSegments` on `PATCH /api/v1/feeds/{slug}`; `null` means inherit) and shows the effective value while inheriting. With detection off, the LLM never produces intro/outro/recap markers for that feed, so those rows of the action map have nothing to act on regardless of how they are set. With it on, intro/outro/recap detection is added to that feed's LLM detection windows; the other four categories are detected regardless of this setting.

Short host asks have their own switch on the same card, off by default: **Detect short host asks and sponsor thanks** (`snipShortAsks` on `PUT /api/v1/settings/ad-detection`; per feed `snipShortAsks` on `PATCH /api/v1/feeds/{slug}`, `null` inherits). The global `PUT` accepts `true`, `false` or `null` (`null` resets to off), rejects anything else with 400 `snipShortAsks must be true, false, or null`, and echoes the stored value as `snipShortAsks`. When on, the detection, review and resurrect prompts treat spoken subscribe and rating asks, the host's own promotion and sponsor thank-yous as ads, and those markers use a 2 second floor instead of the 7 and 10 second ones. A flagged marker keeps its category and follows that category's action (remove, beep, keep or mark). Only spans of 2 to 40 seconds in the interaction, self-promo and sponsor categories qualify; each edge is snapped to a sentence start or end within 1.5 seconds of what the model returned, and a span with no such edge keeps the normal floors. A span under 3 seconds keeps the short floor only when both edges land within 0.5 seconds of a sentence edge. Off, nothing changes.

To apply a new map to an already-processed feed, use the **Re-render episodes with current segment actions** button on the feed settings page (`POST /api/v1/feeds/{slug}/rerender-segments`). It recuts every processed episode that still has a retained original, saved transcript, and ad detections. Episodes that do not meet those preconditions are skipped, not counted as queued.

### Holding uncertain detections for review

A detection the pipeline is unsure about can be held for review. A held detection stays in the audio until a person approves it. **Hold uncertain detections for review** turns holding on or off (`holdForReview` on `PUT /api/v1/settings/ad-detection`). A feed can override it with `holdForReview` on `PATCH /api/v1/feeds/{slug}`; `null` inherits. Holding is off on new installs. An install upgraded from an earlier version keeps holding until you turn it off: the upgrade writes `true`.

With holding off, the holds left at the end of a run or a recut are closed. This happens after the second pass and its automatic approvals. A closed hold stays in the audio and is listed under Not cut (status `rejected` in the API) with `autoClosed: true` and its `closedHoldReason`. It no longer counts as pending. Closing records nothing against the detection: no false-positive correction, no dismissal and no pattern change. Confirm it later and the next recut cuts it, like any other detection that was not cut. If you turn holding back on, a closed hold becomes pending again at that episode's next recut or reprocess.

An ad longer than the max ad duration (300 seconds by default) is cut when its adjusted confidence is 0.90 or more and it is within the confirmed cap (`max_ad_duration_confirmed`, 900 seconds by default). That rule does not depend on this setting. With holding off, an LLM detection with raw confidence above 0.95 is also cut up to the same cap, even when its adjusted confidence is lower. Any other over-length ad is held and then closed. A feed's own max ad duration cap still holds any ad over it.

These holds are never closed:

- A hold with a confirm, adjustment or approval on file, including an automatic approval waiting for a recut.
- The cue-gating holds (`no_cue_evidence`, `cue_template_unproven`, `cue_low_confidence`) on a feed with cue-gated approval or cue-only safety.
- A `max_duration` hold from the feed's own max ad duration cap.

Episode-level queue holds are a separate mechanism and are not affected.

`POST /api/v1/detections/close-pending` closes every pending hold the same rule would close, for one feed (body `{"feed": "<slug>"}`) or for all feeds, and returns `{closed, episodes, skipped}`. It changes stored markers and counts and never recuts audio. Only processed episodes are touched. An episode whose markers change while the close runs is left alone and counted in `skipped`. It closes holds only on feeds where holding is off, so turn holding off first. In the UI it is **Close all needing review** on the Ad review tab.

### Queue priority

Each feed has a **Queue priority**: High, Normal (default), or Low, set on the feed's settings page. High processes ahead of other queued episodes; Low runs only once nothing else is waiting.

Three automatic boosts stack on top of a feed's base priority, and the size of each is a setting under **Queue > Queue Control > Queue priority**:

| Boost | Default | When it applies |
|---|---|---|
| Play or reprocess | 20 | You press play on an unprocessed episode, or reprocess one by hand (Reprocess, Full Analysis, or Re-detect Ads). Always applies. |
| New episode | 5 | The episode's publish date is within 48 hours of now, and the global **Process new episodes first** toggle (on by default) is on. |
| Reprocess All | 0 | Bulk work: Reprocess All on a feed, or segment re-renders. The default of 0 keeps a backlog run behind everything else. |

The defaults follow one rule: a request you make right now beats backlog work. Raise the Reprocess All boost only if you want backfills to compete with new releases.

Automatic changes only ever raise a queued episode's priority: pressing play on an episode already sitting in the queue lifts it to the play boost, and background refreshes can never knock a boosted episode back down.

You can override that by hand. Each row on the **Queue** page has -/+ buttons that can raise or lower its priority. The endpoint is `POST /api/v1/feeds/{slug}/episodes/{episodeId}/queue-priority`. Re-enqueueing the episode with a higher computed priority still overwrites a hand-set value, and so does a change to the feed's own Queue priority.

Changing a feed's queue priority restamps every episode of that feed still pending in the queue with the new base priority. API: `queuePriority` on `PATCH /api/v1/feeds/{slug}` (`high`, `normal`, or `low`); the boost sizes are `queueManualBoost`, `queueFreshBoost`, and `queueBulkBoost` (0-100) and the toggle is `processNewEpisodesFirst`, all on `PUT /api/v1/settings`.

Within one feed and one priority you can choose the order episodes run in. `As queued` keeps the order they were queued in, `Oldest first` and `Newest first` follow the publish date, and episodes without a publish date go last. The feed's episodes keep the same places in the queue; the order only decides which of them takes each place, so other feeds are not moved and priorities still come first. Set the default under Queue control on the Queue page and override it per feed. A change applies to episodes already waiting. While some episodes are held (a rate limit or the processing schedule), the first row of the Processing Queue list may not be the next one processed. API: `queueOrder` (`queued`, `oldest_first`, or `newest_first`) on `PUT /api/v1/settings/ad-detection`, and `queueOrder` (the same values, or `null` to follow the default) on `PATCH /api/v1/feeds/{slug}`.

### Title blacklist

Each feed can list glob patterns under **Episode filters > Skip episodes by title** on its detail page. An episode whose title matches any pattern is skipped: it is never queued for automatic processing, and just-in-time processing (playing it) does not detect or cut it either.

Matching is against the whole title, case-insensitive. `*` is a wildcard; a pattern with no wildcard must match the entire title exactly, so a substring match needs `*` on both sides. For example `Bonus Episode *` skips any title starting with "Bonus Episode", and `*live show*` skips any title containing "live show" anywhere.

The shared **Skipped episodes** choice applies to title, description, and duration filters. **Keep in feed with original audio** (default) serves the episode unmodified. **Hide from feed** removes it from served RSS. Either way, a manual reprocess overrides the blacklist and processes the episode normally.

API: `titleSkipPatterns` (array of strings, max 50 patterns, 200 characters each) and `titleSkipAction` (`serve_original` or `hide`) on `PATCH /api/v1/feeds/{slug}`.

### Only include episodes by title

To keep only some episodes instead of growing a skip list, add glob patterns under **Episode filters > Only include episodes by title**. When the list is not empty, an episode whose title matches none of the patterns is skipped as if it matched a skip pattern. The **Skipped episodes** choice and the manual reprocess override apply to it the same way. Skip patterns still apply on top, so a title that matches both lists is skipped. An empty list changes nothing, and an episode with no title is skipped while the list is set. Matching rules are the same as the title blacklist.

API: `titleIncludePatterns` (array of strings, max 50 patterns, 200 characters each) on `PATCH /api/v1/feeds/{slug}`. The `titleSkipped` flag on episodes is true when either title rule filters the episode.

### Skip episodes by description

Add glob patterns under **Episode filters > Skip episodes by description**. Use them for phrases absent from the title, such as *This is a preview*. Matches skip automatic and just-in-time processing, as title matches do.

Matching is against the description's plain text, with HTML tags removed, as a single whole-text string, case-insensitive. `*` is a wildcard, so a phrase needs `*` on both sides, for example `*This is a preview. To hear the entire episode*`.

API: `descriptionSkipPatterns` (array of strings, max 50 patterns, 200 characters each) on `PATCH /api/v1/feeds/{slug}`; `titleSkipAction` governs served-RSS visibility for all three filters. The episode list shows a Filtered chip on episodes a rule matches.

To see which episodes the filters match, choose **Filtered** in the status filter on the feed's Episodes list; it lists the same episodes that carry the Filtered chip. The served feed shows what the rules leave in.

### Chapter trim

Some shows publish an episode whose second half is a re-run, and the description lists the cut point as a timestamp line such as `(31:26) - Throwback ...`. Under **Chapter trim** (beside Chapters in the feed's settings), enter a chapter title pattern (whole title, case-insensitive, `*` is a wildcard, for example `*Throwback*`) and choose **Cut to the end of the episode** or **Cut until the next chapter**.

When a timestamp line in the description matches, that span becomes an Outro marker with the stage badge Description chapter. It is cut regardless of detection confidence or duration, is not sent to the reviewer, and is re-applied on every process, re-detect, and recut. The feed's segment action for Outro still decides the result: remove cuts it, mark or keep leaves it in the audio. A span that ends within 1 s of the episode end is treated as cut to the end.

User corrections win: a keep range or a Not ad on an overlapping marker can carve the trimmed span, and with the Outro action set to keep or mark the span is not cut. Matching reads the upstream description, not the served one with MinusPod's chapter list appended.

The pattern also matches the episode's chapters, whether the feed publishes them or MinusPod generates them. Chapters built from the description's own timestamp lines (see Show-notes chapters below) are left out, since the description match above already covers them. Chapters the LLM adds beside them still count. `Cut until the next chapter` cuts every matching chapter, each ending at the next chapter start (touching spans merge), and the last chapter runs to the end of the episode. `Cut to the end of the episode` starts at the first match only. Generated chapters only exist after a run. When chapters match, the run adds a marker for each span no marker already covers and recuts the episode once. This needs the retained original; without it no recut is queued. A recut never triggers another. The marker's reason reads `Chapter: <title>`. On a later recut, each chapter-derived marker stays while the pattern still matches its title. Changing the mode re-ends it: to the episode end, or the stored span for the next-chapter mode. The automatic trim runs only when chapters are enabled for the feed (mode not off), and the manual Regenerate Chapters action does not queue a trim.

Timestamp lines accepted at the start of a line: `(mm:ss)`, `(h:mm:ss)`, `mm:ss -`, `[mm:ss]`.

**Skip transcription when a chapter matches.** With a pattern set on a feed in Standard or Keep content mode, turn on **Skip transcription** in this section. After the download, an episode whose publisher chapters (embedded ID3, else the linked Podcasting 2.0 JSON) match the pattern is cut by the rule alone, with no transcription and no ad detection. Ads that are not marked as chapters stay in, and the episode has no transcript. The trim is applied in the single render, so no recut is needed and the retained original is not required. The check runs whatever the chapters mode is. An episode with no publisher chapters, a failed chapter fetch or no title match is processed normally. An episode that already has a saved transcript is reprocessed normally, because the chapter check runs only when a transcript would otherwise be made. A feed in Skip detection mode still applies its Chapter trim rule: the episode is transcribed, no ad detection runs, and the matching chapters are cut.

API: `descriptionTrimPattern` (string up to 200 characters, or null) and `descriptionTrimMode` (`to_end` or `to_next`) on `PATCH /api/v1/feeds/{slug}`. `skipTranscription` is accepted in Cue-only mode, or in Standard or Keep content mode when a pattern is set; otherwise the PATCH returns 400.

### Chapter notes

Under **Chapters > Chapter notes**, enter up to 1000 characters sent with every chapter request for the feed as a final `Feed notes:` paragraph, for example: Always make the listener donation and producer thank-you segment its own chapter titled Donations. Pair it with a trim pattern such as `Donations` to cut that segment automatically.

API: `chapterNotes` (string up to 1000 characters, or null) on `PATCH /api/v1/feeds/{slug}`.

### Show-notes chapters

When MinusPod generates chapters and the chapters LLM finds parts of the episode with start times in the description, they become the chapters with short titles from the notes' own wording, as described in [How It Works](how-it-works.md#chapter-generation). With no LLM, or when its call fails, pattern rules still read a list with one time at the start of each line. Turn off **Chapters > Chapters from show notes** for a feed whose timestamp lines are not a topic list; its chapters then come from LLM topic detection, which still gets the listed times as hints. On by default.

API: `showNotesChapters` (boolean) on `PATCH /api/v1/feeds/{slug}`.

### Episode duration filters

The feed's **Episode filters** section has optional **Minimum (minutes)** and **Maximum (minutes)** fields. Leave either blank for no limit, then choose **Save duration limits**.

Limits include their endpoints and use the publisher's RSS duration, before any download or ad removal. Episodes with missing, invalid, or zero duration stay eligible. The minimum cannot exceed the maximum.

An episode outside the range skips automatic and just-in-time processing. **Skipped episodes** decides whether it stays in the served feed with original audio or is hidden. Manual reprocessing overrides duration, title, and description filters. Local feeds ignore these upstream filters. On YouTube feeds, videos of 180 seconds or less (Shorts) are skipped before these filters apply; see [YouTube Feeds](youtube-feeds.md#shorts-and-duration-filters).

API: `minDurationSeconds` and `maxDurationSeconds` on `PATCH /api/v1/feeds/{slug}` accept finite, nonnegative numbers in seconds. Null clears a limit; omitted fields keep their saved values. Configuration Import / Export preserves both limits.

### Recents feed

One optional combined feed at `/recents` carries every episode processed on
this instance whose publish date is on or after the day the feed was
created, across all subscribed and local feeds. Subscribe to it once and
podcasts you add later show up in it without another OPML import. Create it
from Add Feed (the option disappears once it exists); rename it, set a
description, and replace its artwork (the MinusPod icon by default) from its
feed page. Each item points at its source feed's audio, transcript, and
chapters, so nothing is copied. Episodes published before the feed existed
stay out even when they are reprocessed. The modified OPML export lists it
alongside your other feeds; the original export skips it, since it has no
upstream URL.

### YouTube

Settings > YouTube configures [YouTube feeds](youtube-feeds.md). The feature is off until **Enable YouTube feeds** is on.

| Setting (API field) | Default | Range | What it does |
|---|---|---|---|
| Enable YouTube feeds (`enabled`) | off | on or off | Master switch for lookup, listing and the SponsorBlock watcher |
| YouTube Data API key (`apiKey`) | none | string | Optional. Write-only; the API reports `apiKeyConfigured` |
| Processing delay (`processDelayMinutes`) | 60 | 0 to 1440 minutes | Wait after the video's publish time before the first SponsorBlock check |
| SponsorBlock probe attempts (`sbProbeAttempts`) | 6 | 0 to 48 | Lookups before the fallback or watch window |
| Probe interval (`sbProbeIntervalMinutes`) | 30 | 5 to 1440 minutes | Gap between probes |
| Watch interval (`sbWatchIntervalHours`) | 6 | 1 to 48 hours | Gap between checks in the watch window |
| Watch ceiling (`sbWatchMaxDays`) | 7 | 1 to 60 days | Days after publish before the watch ends |
| LLM fallback (`llmFallback`) | on | on or off | Run the LLM pipeline when no marks appear |
| Run the LLM pipeline when the watch ceiling passes (`ceilingLlmFallback`) | on | on or off | Off serves an episode with no marks as published once the watch ceiling passes. No effect while `llmFallback` is on |
| Use YouTube captions as the transcript (`captionsAsTranscript`) | on | on or off | Skip Whisper when captions exist |
| Hide private and deleted episodes (`hidePrivate`) | on | on or off | Skip playlist entries the listing cannot see; turn off when the cookies account can watch them |
| Transcribe when captions are missing (`transcribeFallback`) | off | on or off | Run the configured transcriber for videos with no captions; off keeps such videos on SponsorBlock marks only |
| Update yt-dlp daily (`ytdlpAutoUpdate`) | on | on or off | Daily self-update of the data-volume copy |
| Allow SponsorBlock votes (`sbVoteEnabled`) | off | on or off | Lets you vote on SponsorBlock segments, and upvotes them when you thumbs-up an episode or confirm a segment. Votes are sent to the SponsorBlock server with your SponsorBlock user ID. See [YouTube Feeds](youtube-feeds.md) |
| Re-check SponsorBlock after the first cut (`sbRecheckEnabled`) | on | on or off | Looks up a cut episode again at the watch interval until the watch ceiling, and recuts it from the retained original when SponsorBlock lists a segment it has not seen |
| Proxy URL (`proxyUrl`) | empty | up to 500 characters, http, https, socks4, socks5 or socks5h | Routes yt-dlp and YouTube Data API requests through a proxy |
| Extra yt-dlp arguments (`ytdlpExtraArgs`) | empty | up to 1000 characters | Added before MinusPod's own options on every yt-dlp call; unsafe options are rejected |

A YouTube feed overrides the delay, probe attempts, probe interval, LLM fallback, watch ceiling LLM run, captions, private-video hiding, transcription fallback, and Shorts settings per feed, and adds a pass 1 detection switch, which runs the LLM detector in addition to SponsorBlock and cuts both sets of segments. Learned patterns run on every YouTube episode and learn from the SponsorBlock marks; Full reprocess and Re-detect ads force the LLM for that run. Null inherits the global value; 0 is a real value. The watch interval and ceiling are global only. API: `GET` and `PUT /api/v1/settings/youtube`. `POST /api/v1/settings/youtube/reset` restores the settings in this table; see [YouTube Feeds](youtube-feeds.md#yt-dlp) for what it keeps. Per-feed fields on `PATCH /api/v1/feeds/{slug}` are listed in [YouTube Feeds](youtube-feeds.md#per-feed-overrides).

### Per-feed retention

Global retention lives in Settings > Data and security > Storage and retention and applies to every feed. Any single feed can override it from its own settings page with the **Retention** control, which offers three choices:

- **Use global** (default) follows the global window.
- **Keep for N days** sets a window for this feed alone. Use a short window on a daily news show you never revisit, or a long one on a show you catch up with slowly.
- **Archive, never delete** keeps every processed episode indefinitely. This is the option for shows that have stopped publishing, where a swept episode is gone for good because the publisher's feed no longer carries it.

An archived feed is also skipped by the **Clear all processed audio** action in Settings. That action is an explicit operator wipe and overrides the global retention window, but a per-feed archive is a deliberate "never delete this show", so it wins. A feed that inherits a globally disabled retention is still wiped by that action.

Archive keeps the pre-cut original audio as well as the cut version. To archive a show without paying for the uncut copies, set **Original audio** to "Discard the uncut copy" on the same page.

The **Original audio** control overrides the global "Keep original audio" toggle for one feed, with the same three choices: inherit, keep, or discard. The pre-cut audio is what Review mode in the ad editor plays, so discarding it disables that button for episodes processed afterwards. It roughly halves what the feed stores. The change applies to the next episode processed; it does not delete originals already on disk.

API: `retentionDaysOverride` (integer, `null` to inherit, `0` to archive, 1 to 3650 for a day count) and `keepOriginalAudioOverride` (boolean or `null` to inherit) on `PATCH /api/v1/feeds/{slug}`.

### Unfetched-episode retention

A podcast app that is offline for a while can come back to find episodes already deleted by retention. Settings > Data and security > Storage and retention > **Keep never-downloaded episodes for** keeps a processed episode that no client has downloaded for that many days after processing, instead of the normal window. The default is 0, which turns this off. It only applies when it is longer than the feed's window (the global retention or the feed's own override), so it never makes anything expire sooner. If a feed's own override is shorter, unheard episodes are kept for the longer of the two. Archived feeds, local feeds, and a globally disabled retention are not swept at all, so they are unaffected.

Once an episode has been downloaded, **Keep after first download for** (default 3 days) keeps it at least that long after the first download, so an app whose download failed partway can retry. After that the episode follows the normal window. If the normal window has already passed, it is swept on the next cleanup.

A download is the first `GET` that serves the episode's processed audio. A `HEAD`, a same-origin request from the web UI's own player, a redirect to the original audio, and a "still processing" response do not count. When retention resets an episode to Discovered, its download time is cleared, so a reprocessed copy starts fresh. The same holds when a reprocess, recut or regeneration produces new processed audio. Episodes kept this way still drop their pre-cut original on the **Retain original audio** schedule. Failed episodes are not kept longer.

On upgrade, each processed episode's first download is filled in from [download history](download-history.md) where a record exists. A processed episode with no history record counts as never downloaded. That includes episodes downloaded before download history existed, while it was off, or longer ago than download history keeps rows (90 days by default).

API: `unfetchedRetentionDays` (0 to 3650) and `fetchedRetentionGraceDays` (0 to 365) on `GET`/`PUT /api/v1/settings/retention`.

### Blocked user agents for just-in-time processing

Settings > Data and security > Security has an **Agents that skip processing** list, empty by default. If a listed User-Agent asks for an episode MinusPod has not processed yet, MinusPod answers with a 302 to the original audio URL rather than queueing a transcription and ad-detection run. Already-processed episodes are unaffected and still serve the cut version to every client, listed or not.

Matching is case-insensitive, and a bare pattern matches anywhere in the agent string. Start a pattern with `^` to anchor it to the beginning, which short strings like `atc/` need so they cannot match in the middle of an unrelated agent. Each entry is limited to 200 characters; blank or whitespace-only entries are dropped when saved. The [opawg/user-agents](https://github.com/opawg/user-agents) registry lists the real strings crawlers and podcast apps send, useful when picking a pattern.

API: `jitBlockedUserAgents` (array of strings) on `PUT /api/v1/settings/ad-detection`.

### Local upload size limit

Caps the size of one local-feed upload request (a single episode or a batch of staged import files). Set it in Settings > Output > Audio > Max upload size, or with `localUploadMaxMb` on `PUT /api/v1/settings/ad-detection`. Default 1024 MB, range 1 to 4096 MB. A reverse proxy or Cloudflare in front of the server may cap uploads lower than this setting; see [Upload size behind a proxy](DEPLOYMENT.md#upload-size-behind-a-proxy).

### Dormant feeds

Settings > Global defaults > **Pause auto-process for unrequested feeds** stops spending transcription and LLM money on feeds nobody listens to. Set it to a number of days. A subscribed feed whose served RSS no client has fetched in that many days goes dormant, and new episodes found by a refresh are no longer queued for processing. A feed that has never been fetched counts from the day it was added. The default is 0, which turns this off.

A dormant feed still refreshes, at the adaptive maximum wait, so its episode list stays current. Playing an episode still processes it on demand, and so does a manual reprocess. The next time a podcast app fetches the feed, auto-process resumes. The next refresh then queues any episode still inside the auto-process window that has not been processed. A feed with Auto-Process set to Enabled in Feed Settings is never paused. Local feeds and the recents feed are never dormant.

Only GET requests that pass feed authentication count. A HEAD request and the web UI's own same-origin requests do not. Each feed's fetch time is recorded at most once every 10 minutes. The feed list shows a Dormant label. The feed page also shows when the feed was last fetched.

With **Only expose processed episodes** on, a dormant feed's new episodes are left out of the served RSS, so a podcast app cannot request them on demand. Episodes inside the auto-process window are still queued once the feed is fetched again, but older ones have to be processed by hand.

API: `dormantFeedDays` (integer, 0 to 3650) on `PUT /api/v1/settings/ad-detection`. `GET /api/v1/feeds` and `GET /api/v1/feeds/{slug}` return `dormant` and `lastFeedRequestAt` for each feed.

## When a settings change takes effect

A saved setting is written to the database at once. An episode in the queue carries no copy of your settings, so what matters is when a job reads each setting.

| Job | What it uses |
|---|---|
| Running now | Depends on the setting. Each one is read when the job starts, when a step starts, or on every use. The table below says which. |
| Already queued | The values saved at the moment it starts. Nothing is frozen when an episode is queued, except the priority numbers (see Queue and schedule below). If no provider routes could be worked out at job start (for example no model is chosen yet), model settings are read live instead of frozen. |
| Added later | The values saved at the moment it starts. |

Reprocessing an episode queues a new job, so it also uses the values saved when it starts.

| Setting group | When it is read | Effect on a running job |
|---|---|---|
| AI provider, model per stage and endpoint (AI models, LLM provider) | Once, when the job starts. Covers detection, verification, chapters and the ad reviewer. A job recovered after a restart keeps the values it started with. | None. The next job uses the change. See "Switching the provider account" below for the exception. |
| API keys (LLM provider) | On every model request, within about 5 seconds of the save. | The next request uses the new key. |
| LLM tunables: temperature, max tokens, reasoning, request timeout, retries | On every model request, within about 5 seconds of the save. | Takes effect part way through a step. In one detection pass, windows already sent used the old value and later windows use the new one. |
| Detection window size, overlap, parallel windows | When a detection pass starts, within about 5 seconds of the save. | The current pass is unchanged. A pass that starts later reads them again. |
| Prompts (detection, verification, ad reviewer, chapters) | Detection and verification: when that pass starts. Ad reviewer: when each review run starts. Chapters: when chapters are generated. | The step already running keeps its prompt. Steps that start later use the new one. |
| Transcription: backend, remote URL, key, model, language, chunk sizes, upload timeout, attempts | When transcription of the audio starts, then held for all of its chunks. | The transcription in progress is unchanged. Gap repair and the verification pass transcribe again and read them again. |
| Transcription: local model and compute type | Before each chunk of local transcription. | A change applies from the next chunk, which reloads the model. One transcript can mix two models. |
| Transcription: device, concurrent GPU decodes, Parakeet decode workers | When the next transcription starts. A device change reloads the local models then. | A transcription in progress finishes on the device and limits it started with. |
| Transcription: tail re-run minimum and maximum | When the end of an episode is checked for an untranscribed tail, after the main transcription. | Applies if that check has not run yet. |
| Feed settings covering processing mode (pass-through, skip detection, cue only), skip second pass, hold for review, output audio overrides, description trim and chapter overrides | Once, when the job starts. | None. |
| Feed settings: keep-content detection, language override | Keep-content: when detection starts. Language: when each transcription starts. | A keep-content change made during download or transcription applies. One made after detection starts does not. |
| Aggressiveness (minimum cut confidence) | Once, when the job starts. | None. |
| Segment actions (global and per feed) | Once, just before detection. Detection, validation, review and verification all use that copy. | A change made after that point waits for the next job. |
| Silence snap tunables | Once, when audio analysis runs. Later steps reuse that result. | A mid-job change does not reach later steps. |
| Detection rules and thresholds, global and per feed: max ad duration, splice check, opening exclusion, boundary and cue snapping | When each validation or snapping step runs. The verification pass builds its own. | Later steps use the new value, so the first pass and the verification pass can apply different rules. Unlike the feed settings above, these feed overrides are not held from job start. |
| Ad reviewer on or off | When each review run starts. | Applies to a run that has not started yet. |
| Output audio: bitrate, compression, MP3 stream copy | When cutting starts. | A change made during cutting waits for the next job. |
| Loudness normalization, global and per-feed override | Once, when cutting starts. It decides both stream copy and the normalize pass after verification. | None. The intensity preset is read again when the normalize pass runs. |
| Chapters on or off, chapter prompt, ad-chapter settings, segment actions as the chapter step uses them | When chapters are generated, at the end of the job. The chapter step reads segment actions again, so it can differ from the map the cuts used. | Applies if the job has not reached that step. The chapters model is fixed at job start. |
| Chapter tunables: target length, window, maximum boundaries, minimum duration | Once when chapter generation starts, within about 5 seconds of the save. | Applies if the job has not reached that step. |
| Chapter title language | When chapters are generated. It follows the feed's language override, else the Whisper language setting. | Can differ from the language the transcript was made in if that setting changed mid-job. |
| Learned and AdSieve patterns | Each match checks whether a pattern or sponsor changed and reloads the pattern list if so, so an edit, import or sync applies to the next match. Audio fingerprinting on or off is checked on each use. | A pattern change applies to the next match in the job, which can fall in the verification pass. |
| Queue and schedule: pause, processing schedule | When a job is about to start. | None. A running job is not stopped by Pause or by the schedule window closing. |
| Queue and schedule: processing order | Each time the next episode is picked. | None on a running job. It reorders the queued episodes. |
| Queue and schedule: priority boosts, feed priority | Stamped on an episode when it is queued. Changing a feed's priority restamps that feed's waiting episodes, and the restamp drops any manual or bulk boost they carried. | None. Boost changes apply to episodes queued afterwards. |
| Queue and schedule: episodes at once (Whisper pool) | When a job is about to start; the queue re-reads it on every pass. Used only while the pool is on with a remote Whisper backend, otherwise one episode runs at a time. | None. Lowering the limit never stops a running job. |
| Whisper pool: max requests to backend | Re-read on every queue pass, and each transcription request checks the capacity set at the last refresh (a save, a job start or the queue's pass). Only while the pool is on with a remote backend. | Changes how many requests the running job can have in flight. A request already in flight is not cut off. |
| Provider budgets | When the job reserves budget, just before its first model step. | A change made before that step applies. After it, the job keeps its reservation. |
| Request and token caps | Before a job starts, and before every model request. | Applies to the running job's next request. |
| Processing timeouts (soft and hard) | Soft limit: whenever the status list is refreshed. Hard limit: at every cancel check of a running job. | The soft limit does not stop a running job: it logs a warning for a live run whose heartbeat is that old, clears the job from the status display if no worker owns it, and drops waiting entries older than the limit from the status list. The hard limit stops a running job, including one already running when you change it. The run is checked against the current value at each cancel check and fails at the next check once it is older than the limit. See [Processing timeouts](transcription.md#processing-timeouts). |

### Switching the provider account

A job's account is its provider type plus its endpoint (base URL), never its key. Rotating a key within the same account does not affect jobs. See [Rotating or clearing a provider key](#rotating-or-clearing-a-provider-key).

- **Changing the endpoint** of a slot moves it to a different account. A running job bound to the old account is refused at its next model request, goes back to the queue in its place and starts again. A transcript it already saved is normally reused, so transcription is not repeated. A job that makes no further model request is not affected. When you change an endpoint and running jobs would be left on the old account, the settings page lists them, with each job's podcast, episode, state and provider, and offers Requeue jobs (the default) or Cancel jobs. The list covers every provider type that reads the endpoint you changed, so a job on a sibling type (for example Ollama and OpenAI Compatible share one base URL) is listed and acted on too. Save Changes applies your choice when the save commits. Requeue drops the job's stored route, so the running job is refused at its next model request and goes back to the queue; it does not stop right away. Cancel asks the job to stop at once. Only running jobs bound to the old account are listed and acted on. Queued jobs hold no account and need nothing. The page shows no choice when no running job would be left on the old account, and Cancel applies only to the jobs the page listed. A job that started after the list was shown is requeued. After the save the page says how many jobs were cancelled or requeued. Without a choice, such as an API save that omits `affectedRunsAction`, jobs are requeued.
- **Choosing a different primary provider** does not move a running job. It keeps the provider it started with, and the next job uses the new one. The settings page asks nothing in that case.
- **Choosing a different secondary provider** affects only jobs whose stages use that slot. A job that never calls it again keeps running.

A standby provider can also take over part way through a job when failover activates. That is not a settings change; see [Failover](failover.md#what-happens-mid-run).

### Several workers

MinusPod runs several worker processes, and each keeps its own short-lived copy of provider settings, LLM tunables, timeouts and retries for 5 seconds. For provider settings, the worker that handled the save sees the change at once and the others within about 5 seconds. LLM tunables and chapter tunables are not refreshed on save, so every worker, including the one that handled the save, can lag by up to 5 seconds. Processing timeouts and Whisper pool settings apply at once in the worker that handled the save and within about 5 seconds in the others. The worker running your job is the one that matters, so allow about 5 seconds. Settings read straight from the database, such as the pattern list, queue order and feed settings, have no copy and are seen at the next read. The processing timeouts and the Whisper pool settings each keep their own 5-second copy, and the download User-Agent keeps a 30-second copy.

### Environment variables

An environment variable is read when the app starts, so changing one needs a restart. For the per-stage LLM controls the variable only sets the default: a value saved in Settings takes over from it; see [Environment variables](environment-variables.md#llm-stage-tunables). `WHISPER_DEVICE` has no stored setting, so it changes only with a restart.

### Changing settings safely

- To change a setting for every stage of one episode, use Queue control to pause the queue, let the running job finish, save the change, then resume. Pause stops new jobs from starting and does not interrupt a running one.
- Avoid changing Transcription or detection thresholds while a job runs. Several are read twice per episode, once for the first pass and once for verification, so a mid-job change can give one episode a transcript or cut rules from two different configurations.

## Output audio

Settings > Output > Audio has independent **Replacement sound** and **MP3 stream
copy** choices. Replacement sound is on by default; stream copy is off. Feed
Settings > Served feed and storage can override either choice or inherit it.
Turning replacement sound off omits the clip even when a cut falls back to
re-encoding. Explicit Beep actions still use the replacement clip.

Stream copy tries compatible, unprotected MPEG-1 Layer III MP3 cuts, preserving
source-coded audio outside splice transitions. When replacement sound is on, its clip is
encoded to match the source. The copy path repairs frame packing around joins
and validates the output before publishing it.

Ordinary cut edges snap to the nearest MP3 frame. A word-timed, quote-aligned,
reviewer-locked or confirmed edge snaps inward instead, so kept audio is never
shortened and at most one frame of the ad remains. Cuts at the start or end of the
file are copied too. Chapters and transcript timing use those
actual cuts and the encoded replacement duration. Validation uses temporary
decoded-audio files, limited to 4 GiB each, and checks free disk space. Unsupported
headers or gapless tags, protected boundaries and failed resource checks fall
back to re-encoding.

Leveling, Beep actions, unsupported audio, unsafe joins
or failed validation use the existing encoder. Output Bitrate applies to that
re-encoded output. Bitrate and leveling remain configurable with stream copy on.

API: `audioReplacementSoundEnabled` and `audioMp3StreamCopyEnabled` on
`PUT /api/v1/settings/ad-detection`; null resets the global choice to its default.
Feed `audioReplacementSoundOverride` and `audioMp3StreamCopyOverride` accept
true, false or null on `PATCH /api/v1/feeds/{slug}`; null means inherit.
These settings are stored in the database, without environment variables.

## Experiments

The Experiments group under Settings > Detection holds opt-in features that are still being evaluated. Everything here is disabled by default. Turning a feature on does not change behavior on existing processed episodes; it applies only to subsequent processing runs.

### Ad Addressing Mode

Settings > Detection > Ad addressing mode has a select, marked experimental. Timestamps, the default, asks the model for a start and end time for each ad. Segment IDs asks the model to name numbered transcript lines instead; MinusPod then maps those line numbers back to the exact Whisper times, so the model never has to guess a timestamp. Random draws one of the two per detection run (and independently again for the verification pass), so production traffic accumulates an unbiased comparison over time. Segment IDs is still being benchmarked against Timestamps, and the results decide whether the default ever changes.

How often each mode's LLM contract is actually honored shows up on the Stats page, under Addressing modes: runs, windows judged, and compliance percentage per mode. Random-mode runs count toward whichever mode was drawn for that pass.

Each LLM-detected marker also records the mode it was detected under (`addressing_mode`) and the model's bounds before snapping (`llm_start`, `llm_end`), and the Ad Reviewer log and corrections carry the mode. Two stats blocks use them. `GET /api/v1/stats/reviewer` returns `byMode` with reviews, verdict counts and mean boundary shift per mode. `GET /api/v1/stats/addressing` returns `byMode` with the held, approved and rejected rate of corrections and `avgSnapDistance`, the mean seconds between the model's raw start and end and the stored marker (both edges added, every correction stage included). These blocks are API only; the Stats page does not chart them. The snap distance covers the 2000 most recent episodes processed in the last 90 days. Markers and log rows recorded before 2.100.13 carry no mode and are excluded.

Default `timestamps`. API: `PUT /api/v1/settings/ad-detection` with `adAddressingMode` (`timestamps`, `segment_ids`, or `random`).

The Stats page also compares ad yield per mode: how many ads each proposed, how many survived into the pipeline, and why the rest were dropped. The "invalid ref" drop exists only for segment IDs. A made-up segment ID is caught and dropped, while a made-up timestamp passes and has to be caught by later validation, if at all. Runs before yield tracking (2.92.0) carry no yield data, so the yield sample can lag the compliance sample.

### Prompt placeholders

Detection, verification, and reviewer prompts use explicit placeholder substitution rather than always appending dynamic content. Available placeholders:

- `{sponsor_database}` - substituted at runtime with the dynamic sponsor list (the one that grows as new sponsors are detected). Available in the system, verification, review, and resurrect prompts. If you remove this placeholder from your customized prompt, no sponsor list is injected on that prompt.
- `{max_boundary_shift_seconds}` - review prompt only. Substituted with the current `Max boundary shift` setting. The boundary cap is enforced in code regardless of whether the placeholder is in the prompt.
- `{override}` - replaced with that pass's override text (see below). If a customized prompt omits it, the override is appended instead.

### Per-pass prompt overrides

Each pass (first, verification, reviewer, resurrect) has an optional **Override** field in Settings, empty by default. Text there is appended to that pass's prompt at run time, so you can add a tweak (e.g. "keep this show's news roundup") without editing the built-in prompt. To put it somewhere other than the end, add `{override}` to a customized prompt where you want it. An empty override changes nothing.

### Per-feed detection notes

The global overrides apply to every feed. For one show, use **Detection notes** on the feed's settings page (up to 1000 characters). The text goes to the detector, the verification pass and the reviewer in its own prompt section, separate from the podcast description, as instructions for that show. Use it for things only that show does: how its intro is structured, how host-read ads usually start, a recurring segment to keep. API: `detectionNotes` on `PATCH /api/v1/feeds/{slug}`.

### Audio Cue Detection

Audio cue detection snaps ad cuts to a show's recurring chime or stinger, and is
off by default. Setup, cue types, the find-audio-cues scan, and every tuning
control are documented in [Audio Cue Detection](audio-cues.md).

## Pattern Cleanup

Pattern Cleanup runs an LLM review of your learned ad patterns on a schedule,
suggesting trims, splits, sponsor renames, and retirements for patterns that
carry extra show content or have stopped matching. Off by default. Unless the automatic option below is on,
nothing it suggests changes a pattern until you approve it on the Patterns
page. Choose its provider, model, UTC cron schedule, model-review batch size,
and unused-days threshold under Settings > Detection > Pattern cleanup. Run now also works
with scheduling off. The optional switch Fix new patterns automatically reviews each new pattern
after the episode that taught it and applies a split or a text-only trim without approval. See
[Fix new patterns automatically](pattern-cleanup.md#fix-new-patterns-automatically). Statistics checks can flag new false positives without
repeating model reviews. Full documentation, including force recheck,
approve/reject/undo, and the API: [Pattern Cleanup](pattern-cleanup.md).

## Reprocessing

Reprocessing an episode re-runs detection without re-fetching it from the source feed. The episode menu offers four modes; the bulk feed actions offer the same set apart from Recut Audio:

- **Reprocess** (default) - uses the learned pattern database plus the LLM. Fastest option for routine re-detection.
- **Full Analysis** - skips the pattern database for a fresh LLM-only pass.
- **Recut Audio** - re-cuts the retained original from the episode's current ad list and re-times the saved transcript, without re-transcribing or calling the LLM. Use it after editing ads by hand to regenerate the output file. Because no LLM runs, chapter topics are not regenerated. The MP3 and chapter JSON are kept in sync when their timestamps are remapped.
- **Re-detect Ads** - reruns detection and re-cuts using the transcript already saved for the episode, skipping the transcription step that dominates processing time on local hardware. Requires an existing transcript; episodes without one are skipped, and it is also offered for failed episodes that still have a transcript. Use it to iterate on detection settings or models without paying for transcription each time. Not available on a feed set to Pass-through, skip ad detection, or `cue_only` mode (returns a 409): none of those modes has a detection LLM call to rerun, so **Recut Audio** is the equivalent action after editing ad markers by hand.

<a id="community-patterns-optional"></a>
## AdSieve (Beta)

AdSieve patterns describe recognized ad reads (sponsor scripts, host-read pre-rolls, etc.) so an instance can skip the LLM detection step for ads that have already been identified. They come from AdSieve, a shared server. [AdSieve (Beta)](adsieve.md) explains consent, what is sent, voting, submitting and the send queue.

The first time the app loads it asks you to choose Receive patterns, Receive and contribute, or Neither. Nothing is sent before you answer. You can change the choice here at any time.

### What you control

- **Consent** - Receive patterns downloads AdSieve patterns. Receive and contribute also lets the instance vote and submit your own patterns, and it makes an instance ID. Neither stops new requests and keeps the patterns you have. A request already in progress may finish.
- **Server URL** - the AdSieve server. The default is the public server. It must be HTTPS, except for localhost and loopback addresses. Changing it downloads the patterns again, and changing the host discards votes and submissions that have not been sent. API tokens cannot change it.
- **Sync** - Daily (the default) or Weekly, at a random time chosen once for this instance. **Sync now** starts a sync at once and is limited to 6 an hour. A failed sync is retried after one hour at the earliest, with delays that grow up to the sync interval; see [AdSieve (Beta)](adsieve.md#receiving-patterns).
- **Health check** - While the System health panel is open and the last check is more than 5 minutes old, the AdSieve row sends one request to the server's `/health/ready`, at most once every 5 minutes per worker process. That route also queries the server's database. The status read waits at most 5 seconds for it; a slower check finishes in the background and shows on the next read. The request has one 4 second limit covering connecting, the headers and the body. The hourly contract check never marks the server reachable. It sends nothing while the panel is closed, before you choose Receive patterns or Receive and contribute, or during a rate limit.
- **What to sync** - category changes take effect at the next sync. Unchecked categories are turned off without deleting their patterns. Checking them again restores them.
- **Instance ID** - shown on demand, copied to another instance, or replaced by pasting one. Only a signed-in session can read or set it.
- **Per-pattern protection** - pin any AdSieve pattern with **Protect from sync** to prevent updates or deletion by a sync. Splitting an AdSieve pattern keeps the pieces as AdSieve patterns and protects them, and the original, from sync.
- **Use AdSieve patterns to find ads** - a switch in the AdSieve (Beta) section. Off keeps AdSieve patterns out of text matching, audio matching and the known-sponsor hint. They stay on this instance and stay listed on the Patterns page with a "Not used" label. It takes effect on the next episode. An AdSieve pattern you protected from sync is your own copy and keeps matching.
- **Sync history** - before a change to AdSieve patterns, MinusPod saves a copy of them. Under Sync history the newest copies are listed, each with a Restore button. A copy from a different AdSieve server than the one configured now is refused on restore. **Copies to keep** sets how many are kept (1 to 3, default 3); lowering it deletes the extra oldest copies at once.
- **Remove all at once** - "Remove all AdSieve patterns" in Settings wipes every AdSieve pattern (including any you marked Protect from sync). It also deletes the saved sync history, so a restore cannot bring them back. While receiving is on, the patterns download again at the next sync.

### Settings and environment variables

AdSieve has no environment variables. Every setting lives in the database and is changed in Settings, AdSieve (Beta) or through `PUT /api/v1/settings/community-sync`. A configuration export carries them but leaves out the consent, the instance ID and the sync state, which belong to this instance.

| Setting | API field | Default |
|---|---|---|
| Consent | `consent` (`neither`, `receive`, `contribute`) | Unset until you answer the prompt |
| Server URL | `serverUrl` | The public AdSieve server |
| Sync | `frequency` (`daily`, `weekly`) | `daily` |
| What to sync | `categories` | Every segment category |
| Use AdSieve patterns to find ads | `communityPatternsMatchingEnabled` | On |
| Copies to keep | `communitySnapshotsKeep` (1 to 3) | 3 |

### Your own patterns are never touched by sync

A sync can only change patterns whose source is AdSieve. The database refuses any sync write to a local, imported or SponsorBlock pattern, so a bug or a bad server answer cannot edit or delete your own patterns. Your own patterns and AdSieve patterns are also never merged with each other: deduplication, promotion, merge suggestions, learning and file import keep them apart, and the merge API returns 409 for a mixed request.

Restoring a copy puts the AdSieve patterns back as they were, with the same ids. Every restored pattern gets its audio fingerprint and match history back exactly as saved. If its old id has been taken, it gets a new id and its corrections follow it. Your protect flags, match counts and on/off choices you made by hand stay as they are, while a pattern a sync turned on or off goes back to its saved state, and local patterns are not touched.

### What the readiness check looks at

Check readiness is read-only: it sends nothing and produces no file. It runs from the Share button (Share to AdSieve) in the Patterns page header, from the Export dialog, and for one pattern from the Share tab. With Receive and contribute, Submit to AdSieve then opens the review step. See [AdSieve (Beta)](adsieve.md#submitting-your-own-patterns). For each pattern, the app:

- Checks the text, language, category and sponsor against the quality rules
- Checks the sponsor name and aliases against the name rules
- Warns about a sponsor that is not in the built-in sponsor list. The warning stops once AdSieve has accepted a pattern from this instance for that sponsor, or when the last synced AdSieve list has it (by name or alias, ignoring case).
- Suggests the AdSieve spelling for a sponsor on that list under another spelling (warning code `sponsor_spelling`). A new sponsor close to a listed name gets a `suggestion` on its `new_sponsor` warning. See [AdSieve (Beta)](adsieve.md#the-network-sponsor-list-and-totals).
- Reports the pattern as ready, ready with warnings, or rejected with the reasons

Disabled patterns, patterns with no match within the Pattern Cleanup unused-days setting and patterns still waiting for their automatic cleanup review are left out. The result says how many and why. Your local patterns are never changed.

### Splice check

A long cut is held for review unless the audio carries evidence of an insertion point near its edges. See [How It Works > Held for Review](how-it-works.md#held-for-review) for what counts as evidence, and why a feed whose ads are read straight through in one take has every long cut held.

The per-feed **Splice check** setting, under Advanced on the feed's settings page, is the way out. It overrides the global either way, so a feed that can never satisfy the check stops being held by it without changing anything for your other feeds.

| Setting | Effect |
|---|---|
| Use global | Follows the global `splice_veto_enabled` setting, on unless an operator changed it |
| Hold cuts without splice evidence | Forces the check on for this feed |
| Cut without splice evidence | Turns it off for this feed, so long cuts are judged on the other validation rules alone |

Turning it off gives up a safety net, so it suits a feed you have already watched cut correctly. Held ads are never lost either way: they stay in the audio and wait on the episode page.

### Local processing switches

Audio analysis reads the whole episode with ffmpeg and numpy on the MinusPod host. When transcription and detection run on remote services it is the main CPU cost left, which matters on a small box. Both switches are global and on by default.

| Setting (API key) | Default | Off |
|---|---|---|
| Run local audio analysis (`audioAnalysisEnabled`) | on | Skips loudness, transition, silence, cue and splice analysis in pass 1 and in verification. Detection and validation use the transcript alone, so cue and silence snapping have nothing to snap to and the splice hold never fires. Feeds in Cue-only mode still analyse in pass 1 (their cue detection needs it); they run no verification pass. |
| Collect splice evidence (`spliceEvidenceEnabled`) | on | Skips only the splice detector, the second full decode inside audio analysis. Long cuts are no longer held for missing splice evidence. |

Both are in Settings > Detection > Ad detection and in `PUT /api/v1/settings/ad-detection`. For a low-CPU setup also consider `differentialFetchMode` `off` (no second download and decode), `skipSecondPass` (no verification re-transcription) and, for MP3 episodes sent to a remote API, [Send raw MP3 chunks](transcription.md#raw-mp3-chunks).

## Offline Queue

If your LLM or Whisper server only runs part of the day (a desktop PC that hosts Ollama, for example), episodes that arrive while it is off normally retry a few times, trip the circuit breaker, and end up permanently failed until you reprocess them by hand. The offline queue changes that: an episode that fails because the endpoint is unreachable is parked with a "queued (offline)" status instead. Every few minutes MinusPod probes the endpoint, and once it answers again the parked episodes go back into the processing queue on their own.

The feature is off by default. Configure it in **Queue > Queue Control**.

| Setting | Default | Notes |
|---|---|---|
| Enabled | off | Park episodes when the LLM or Whisper endpoint is unreachable. |
| Give up after | 48 hours | Episodes still waiting after this long are marked failed and logged. Range 1-720 hours. |

Only connection-level failures qualify: connection refused, DNS errors, timeouts, and repeated 5xx responses. Auth errors, rate limits, and bad responses still fail normally, so a wrong API key does not sit in the queue looking healthy. Turning the toggle off stops new episodes from being parked, but anything already waiting keeps being probed and expired so nothing is stranded. You can also reprocess a parked episode by hand at any time.

## Rate-Limit Hold

Hosted LLM providers answer a 429 with the time their limit resets. Without this feature an episode that hits one burns its retries against a provider that will not answer for another hour, and every episode behind it does the same. The rate-limit hold puts the episode back in the queue instead and stops the queue from claiming anything until the reset time passes, then carries on by itself.

The feature is off by default. Configure it in **Queue > Queue Control**.

| Setting | Default | Notes |
|---|---|---|
| Enabled | off | Pause the queue when the provider reports a 429 with a reset time longer than five minutes, or answers 429 five times in a row with no reset time. |
| Usage endpoint | (unset) | Optional URL returning provider usage/limit JSON (env `LLM_USAGE_URL`); checked first while a hold is active. |
| Check every | 5 minutes | How often the probe re-checks an active hold. Range 0-60 minutes; 0 turns it off (env `RATE_LIMIT_PROBE_MINUTES`). |

A 429 with no reset time at all, as a proxy at its parallel request limit sends, has no time to wait out. After five of them in a row from one provider account, spanning at least 30 seconds and with no successful call between, the account is held for 10 minutes instead. Each further hold on the same account doubles the cooldown, up to an hour, and a success or a lifted hold resets it. Windows that hit the limit together share one hold. After a hold runs out, the next hold on that account from a run of 429s uses the doubled cooldown. A 429 within 15 minutes of the last one still counts toward the old streak, so after a short hold one more can start it. The count is kept in the database, so every worker adds to it, and it starts over after 15 minutes without a 429. The probe below can lift this hold early. A 429 on Provider B or the failover provider holds only that account. This needs the toggle above; it does not run with the hold off.

A reset further out than five minutes triggers a hold, and so does the run of 429s with no reset described above. A shorter reset keeps the existing in-process retry, so a single throttled window recovers without pausing the queue. The hold covers detection, review, and verification, so a throttle part-way through a run sends the whole episode back to the queue rather than skipping that stage. Nothing bypasses the pause: Play and Reprocess wait with the rest, because a hand-picked episode would only hit the same 429. Held episodes keep their queue position and status, so nothing needs releasing. An episode that keeps failing on 429s is still given up once its first rate-limited failure is more than 48 hours old, and time spent under a hold counts toward that. Turning the toggle off lifts an active pause at once.

While a hold is active, a probe re-checks it instead of waiting out the provider's stated reset. With a usage endpoint configured it is checked first and can clear the hold early or push it out to a fresher reset; without one, a single minimal completion call does the same check.

A hold on one provider is lifted automatically when you update that provider's own credentials in Settings > AI and transcription > LLM provider, or when you turn this toggle off. Changing several provider settings together in one save does not clear a hold that belongs to just one of them.

Holds are scoped per credential, not just per provider type. If Provider A and Provider B use the same provider type, for example two Anthropic accounts, a 429 on one does not pause the other. Updating a slot's credentials lifts only that slot's hold.

Whatever the hold setting, a detection or verification pass stops as soon as it can no longer pass: once the failed windows exceed the failed-window ratio, or one window met a hold, the remaining windows are not sent. The episode fails with a message that counts the failed windows and the windows not sent, and is retried. A stopped pass never publishes on pattern markers alone. An episode that keeps failing on rate limits is retried without using up its retry count, and ends as permanently failed once its first rate-limited failure is more than 48 hours old, with a message that names rate limiting. An episode waiting under a hold is not a failed attempt, but the time it waits counts toward the 48 hours: when a hold is due for an episode already past the limit, the episode is given up instead of requeued, and the provider's hold stays so the rest of the queue keeps waiting. Reprocess, recut, cancel and bulk Process start the 48 hours over, and so does an episode that waits in the offline queue or for SponsorBlock marks. An automatic retry or a retry triggered by a podcast app does not; other failures leave the clock running.

A 429 never triggers failover: the rate-limit hold above handles it by waiting out the reset, since the provider answered and only needs time, not a different account. See [Failover > What triggers it](failover.md#what-triggers-it).

### Manual request-rate limits

The rate-limit hold above reacts to a 429 after it happens. Manual request-rate limits check recent ledger usage before a tracked call. They are best-effort controls: concurrent calls can pass the check together, and adapter-internal compatibility retries are not recorded as separate requests. Token limits use recorded usage, not a reservation for the next request, so a call can cross the configured token limit. Both features share the same queue-hold machinery, so a manual limit pauses the queue exactly like a real 429 and resumes on its own. A manual hold clears only when its reset time passes, and is never cleared early by the usage probe (that probe sends a real request, which would burn the quota the cap protects).

Limits are scoped to one provider account, meaning one credential slot on one provider type: Provider A and Provider B count separately even when both point at the same provider. Counting comes from the LLM call ledger: requests in the last 60 seconds against the per-minute cap (RPM), input plus output tokens of finalized calls in the last 60 seconds against the tokens-per-minute cap (TPM), and requests since the last UTC midnight against the per-day cap (RPD). When any cap is reached, that account's queue is paused. A per-minute pause (RPM or TPM) lifts about 60 seconds after the oldest contributing call in the window; the per-day pause lifts at the next UTC midnight, which is the fixed reset boundary regardless of your server's timezone or the provider's own billing day. When more than one cap is over, the later reset wins.

All are off by default (0 means unlimited). Configure them under **Settings > AI and transcription > LLM provider**, or via `PUT /api/v1/settings/ad-detection`:

- `providerRequestsPerMin`, `providerRequestsPerDay`, `providerTokensPerMin` - caps for the Provider A account (env `PROVIDER_REQUESTS_PER_MIN`, `PROVIDER_REQUESTS_PER_DAY`, `PROVIDER_TOKENS_PER_MIN`).
- `secondaryProviderRequestsPerMin`, `secondaryProviderRequestsPerDay`, `secondaryProviderTokensPerMin` - caps for the Provider B account (env `SECONDARY_PROVIDER_REQUESTS_PER_MIN`, `SECONDARY_PROVIDER_REQUESTS_PER_DAY`, `SECONDARY_PROVIDER_TOKENS_PER_MIN`); aliases `providerBRequestsPerMin`, `providerBRequestsPerDay`, `providerBTokensPerMin`.

For an account limited to 5 requests per minute and 20 per day, set `providerRequestsPerMin` to 5 and `providerRequestsPerDay` to 20. Check your account limits before choosing values. A larger [detection window](#detection-window-geometry) uses fewer requests per episode. Set `providerTokensPerMin` if the account also has a token cap.

A held or limited provider never reroutes to another provider: the episode waits in the queue for that account's reset.

## Processing Schedule

Some hosts share a GPU with other work, or should stay quiet during the day to save power. The processing schedule limits when MinusPod starts new runs to a weekly window. Outside the window episodes wait in the queue, and the local transcription model is unloaded so the GPU is free for other work.

The feature is off by default. Configure it in **Queue > Queue Control > Processing schedule**.

| Setting | Default | Notes |
|---|---|---|
| Process on a schedule | off | Hold new runs outside the window. |
| From | 00:00 | When the window opens, 24-hour `HH:MM`. |
| Until | 06:00 | When the window closes, 24-hour `HH:MM`. |
| Days the window starts on | every day | At least one day is required. |

Times are read in the instance time zone, which is the zone set under Settings > Notifications (`notification_timezone`). The block shows the zone in use. An Until time at or before From runs past midnight into the next day. The day buttons pick the days a window starts, so Fri with 22:00 to 06:00 ends on Saturday morning. The same time in both fields is a full 24 hours on the selected days.

Outside the window no new run starts. That covers automatic processing, Reprocess, bulk actions, and a podcast app that requests an unprocessed episode. These wait in the queue and start when the window opens. The podcast app gets HTTP 503 with `Retry-After: 60`, the same answer it gets when the queue is busy. Episodes already processing when the window closes run to completion.

Approving or rejecting a held ad still works outside the window, because it recuts the retained original without starting a processing run. The operator pause on new processing comes first: while it is on, nothing starts even inside the window.

While the window is closed and nothing is running, the local transcription model is unloaded once it has been idle for the configured time (default 1800 seconds), the same timeout described in [Transcription](transcription.md).

When episodes are waiting, the Queue page shows a Queue hold box that says processing is outside its schedule and when it resumes. A waiting row reads "Held: outside the processing schedule. Resumes" followed by the time. The status bar shows "Outside schedule until" and the same time.

The schedule settings are part of the configuration export and import. A stored value that is not valid, such as a hand-edited database entry, is treated as its default and logged as a warning.

The schedule is also available through `GET/PUT /api/v1/settings/processing-schedule`. See [API & Webhooks](api-and-webhooks.md#api) for the fields and for the `processingSchedule` block in the status response.

## Whisper Pool

Off by default. With a remote Whisper backend (`WHISPER_BACKEND=openai-api`)
that accepts several requests at once, the pool lets MinusPod process more
than one episode at a time and share one cap on in-flight transcription
requests between them. Configure it in **Settings > Transcription** under
the remote backend fields.

| Setting | Env | Default | Notes |
|---|---|---|---|
| Whisper pool | `WHISPER_POOL_ENABLED` | off | Nothing below applies while this is off or the backend is local. |
| Max requests to backend | `WHISPER_POOL_MAX_REQUESTS` | 4 | Transcription requests in flight at once, across every episode. Range 1-64. Set it to what your backend accepts. |
| Episodes at once | `WHISPER_POOL_MAX_EPISODES` | 1 | Episodes processed concurrently. Range 1-16. |

While the pool is on, every run starts from the background worker, so a
Play on an idle instance begins within a few seconds instead of at once.
Each episode keeps at least one request slot. Leftover slots go to chunk
parallelism, so "Concurrent chunks" is capped by the request cap divided
by the episodes transcribing. `GET /api/v1/settings/whisper/capacity`
reports the resolved numbers, and the settings page shows the worst case
(episodes times concurrent chunks) against the cap. A 429 from the backend
waits and retries instead of counting as a failed chunk. Turning the pool
off lets runs in flight finish and returns new runs to the single-slot
path.

When a backend at `https://your-whisper-host/v1` exposes an optional
health endpoint, MinusPod samples it to report the replica count, model,
device, and compute type per instance, plus a suggested "Max requests"
value based on their combined concurrency. This is entirely optional:
without a health endpoint, nothing changes and the cap stays a manual
setting. The probe always reads `{base}/health` (e.g.
`https://your-whisper-host/v1/health`), so a server that exposes health at
its root rather than under the API path reports nothing.

For a worked example of a multi-replica backend, including the health
endpoint this reads, see
[whisper-pool](https://github.com/ttlequals0/whisper-pool). MinusPod works
with any OpenAI-compatible Whisper server. That one happens to expose the
fields described above.

## Outbound Requests

MinusPod identifies itself with two User-Agent strings, and hosts treat them differently. Bot mitigation on some CDNs refuses browser identifiers below a version floor that moves as new browsers ship. A string that worked last year starts drawing a 403 on download, even though the file is there. Other feed hosts do the reverse and answer only a declared podcast client. One string cannot satisfy both, so there are two.

Both ship with working defaults and are editable in **Settings > Data and security > Outbound requests**. A host that starts refusing yours is fixed by pasting in a new string rather than by waiting for a release.

| Setting | Default | Sent when |
|---|---|---|
| Audio, artwork, and chapters | a current Chrome string | Downloading media, feed artwork, and upstream chapter files. |
| RSS feeds | `PodcastAdRemover/1.0` | Fetching and validating RSS. |

Requests to AI providers, model lists, price lists, and the Whisper API send `MinusPod/<version>` instead. It names only the app and its version, and the two settings above do not change it.

A value must be printable ASCII on a single line, at most 512 characters. Carriage returns and line feeds are rejected, since the value goes straight into a request header. Reset returns a field to its default.

Feed settings > Advanced > Download User-Agent overrides the global download string for one feed's audio, artwork, chapters, and upstream transcripts. Save a printable ASCII string of up to 512 characters, or choose Use global to clear it. The API field `downloadUserAgentOverride` accepts a string or `null`; blank also clears it. Changing the effective download string also allows a fresh attempt for artwork that failed with the previous string.

Feed settings > Advanced > RSS User-Agent overrides the global RSS string for that feed's own fetches, the same way the download override works. The API field `feedUserAgentOverride` accepts a string or `null`; blank also clears it. An override that fails validation (e.g. edited directly in the database) is ignored in favor of the global RSS string, with a warning logged once per feed until the stored value changes.

Cross-fetch still selects a random alternate from its podcast-client pool. It excludes the feed's effective download string and any accepted fallback string, so setting an override preserves request variation. Both overrides survive configuration export and import.

### What the download logs record

Every download and availability check logs the URL it requested, including the path, followed by each redirect hop with its status code and the final URL it landed on. That is usually enough to see which file was asked for and where the host sent it.

Query strings are left out. On a podcast enclosure that is where a signed CDN token or a per-listener tracking id lives, and a log outlives both. The "Log query strings on downloads" toggle in the same settings section adds them when you are debugging a refusal that depends on one. Turn it back off afterwards.

### Diagnosing a refusal

When the availability probe draws a 403, MinusPod probes once more with the feed User-Agent. If that string is accepted, the host is gating on the browser identifier: the episode downloads with the feed string and a warning names both strings, so the download User-Agent is the one to change. Try the User-Agent your own browser sends. If both strings draw a 403, the host is blocking regardless of identifier, which is what bot mitigation and rate limits look like. The episode then retries on the normal ladder as `CDN blocked the request (403) with both User-Agents`. A 404 also retries, since a freshly published episode can 404 briefly while its host provisions the media URL.

Podcast and episode artwork fetches do the same: after a 403 with the download User-Agent they retry once with the feed User-Agent, and only a 403 with both counts as one failure.

## Scheduled Database Backups

MinusPod can snapshot its SQLite database to a directory on a cron schedule. The feature is off by default. The "Back up now" button runs a snapshot immediately whether or not the schedule is enabled, and is rate limited to 6 runs per hour. Configure it in **Settings > Data and security > Scheduled backups**.

| Setting | Default | Notes |
|---|---|---|
| Enabled | off | Turn on the cron schedule. Back up now works regardless. |
| Schedule | `30 3 * * *` | Cron expression, interpreted as UTC. |
| Destination | `/app/data/backups` | Directory path inside the container. Empty uses the default. A directory MinusPod serves over HTTP, or one inside it, is refused. |
| Keep last | 1 | 1 overwrites a single file; higher keeps timestamped copies and prunes the oldest. |

Cron examples (all UTC):

- `30 3 * * *` - daily at 03:30
- `0 */6 * * *` - every 6 hours, on the hour
- `0 4 * * 0` - weekly, Sunday at 04:00

A destination that fails validation is refused when you save it and on every run. Back up now then answers 409 with the reason and logs a warning, and `GET /api/v1/settings/db-backup` returns the reason as `destError`.

The snapshots are plain SQLite files and are never encrypted, even with `MINUSPOD_MASTER_PASSPHRASE` set. For filenames, restore steps, and how destination directory permissions are handled, see [Scheduled database backups](security-and-storage.md#scheduled-database-backups) in the security guide.

## Feed Refresh and Podping

MinusPod checks each feed's upstream RSS at a rate that matches how the feed publishes. A daily show is checked about every two hours, a feed that posts hourly is checked as often as the refresh interval allows, and a quiet feed is checked less often. The refresh interval you set is the shortest wait between checks and the fallback when nothing better is known. The adaptive maximum is the longest wait for a healthy feed, so by default no healthy feed waits more than 60 minutes. Turn adaptive refresh off to check every feed on the fixed interval.

Podping is an opt-in accelerator that can trigger an immediate refresh of a single feed when its host announces a new episode; scheduled polling never turns off, so it stays the fallback for hosts that don't send Podping and for any notification the listener misses. See [Podcasting 2.0 > Podping](podcasting-2.0.md#podping) for how the listener works, which hosts send Podping, and the per-feed Podping coverage line on the feed detail page.

| Setting | Default | Notes |
|---|---|---|
| Feed refresh interval | 15 minutes | The shortest wait between checks of a feed. Range 5-1440. Settings > Global defaults. Lowering it pulls healthy feeds' next checks in at once; raising it applies after the wait already in progress finishes. |
| Adaptive refresh | on | Adapt each feed's wait to how it publishes. When off, feeds refresh on the fixed interval; Retry-After and failure backoff still apply. |
| Adaptive refresh maximum | 60 minutes | The longest wait for a healthy feed. Range from the refresh interval to 1440. Lowering it applies at once. |
| Pause auto-process for unrequested feeds | 0 (off) | Days without a client fetching a feed before it stops auto-processing new episodes. Range 0-3650. Settings > Global defaults. See [Dormant feeds](#dormant-feeds). |
| Podping notifications | off | Opt-in listener that refreshes a feed immediately when its host sends a Podping notification. While enabled, it checks every RPC node at startup and every five minutes. System Health can run the same check on demand while the listener is off. Settings > Global defaults. |

How each signal changes the wait. The shortest wait any signal justifies wins, and the result always stays between the refresh interval and the adaptive maximum.

| Signal | Effect |
|---|---|
| Publish rhythm | The median gap between the last 10 episode dates (at least 3 needed), divided by 12. Future-dated episodes are ignored. |
| An episode is due | Within a quarter of the usual gap around the next expected episode, the wait drops to the refresh interval, so a new episode is picked up as fast as before. |
| Feed update hints | `podcast:updateFrequency` (`rrule`) and `sy:updatePeriod` with `sy:updateFrequency` set a slower rhythm for feeds with too few dates. A feed marked `complete="true"` waits the adaptive maximum. Malformed hints are ignored. |
| Cache-Control max-age | A host's `max-age` on a normal response can lengthen the wait up to the adaptive maximum. It never shortens it, and it does not delay a due episode. |
| Retry-After | A 429 or 503 with `Retry-After` (seconds or a date, capped at 24 hours) pauses the feed that long, even with adaptive refresh off. Podping and client polls also wait it out. |
| Failures | After a failed check the wait doubles from the refresh interval, up to 6 hours, with up to 10 percent random spread so feeds on one host do not retry together. One good refresh resets it. This also applies with adaptive refresh off. |
| Dormant feed | A dormant feed (see below) waits the adaptive maximum so it wakes promptly. |

These always refresh right away and then recompute the wait: a Podping for the feed, a manual refresh of one feed or all feeds, adding or editing a feed, and a podcast app fetching a feed whose cached copy is more than 15 minutes old. That last one holds off while a feed is failing or a host asked MinusPod to wait, so a failing host is not hit by client polls.

Each feed reports `nextRefreshAt`, `refreshIntervalSeconds`, `refreshIntervalReason` and `consecutiveRefreshFailures` in the API, and the feed detail page shows the next check. Feeds that fail three times in a row are listed in System Health under Feed problems, with a plain reason and a Refresh now button. On upgrade every feed is due once, in the same small batches as before, and then keeps its own schedule.

API: `adaptiveRefreshEnabled` (boolean) and `adaptiveRefreshMaxMinutes` (integer, from the refresh interval to 1440) on `PUT /api/v1/settings/ad-detection`; `GET /api/v1/feeds/problems` lists failing feeds.

---

[< Docs index](README.md) | [Project README](../README.md)
