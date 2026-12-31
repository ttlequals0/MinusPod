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

All configuration is in the web UI or the REST API. No config files are needed.

### Adding Feeds

Add a feed from the dashboard at `/ui/` (Add Feed, RSS URL, optional custom slug) or with `POST /api/v1/feeds` (see [API & Webhooks](api-and-webhooks.md#api)).

A feed's page has the tabs **Episodes**, **Feed settings**, **Ad distribution**, and **Audio cues**, plus **Local audio** on local feeds and **YouTube** on YouTube feeds. The open tab is tracked in `?section=` (`episodes`, `settings`, `ads`, `cues`, `local`, `youtube`). The per-feed settings below are on the Feed settings tab.

### Global feed defaults

Settings > Global defaults controls verification and cross-fetch differential:

- Verification: run (Default) or skip.
- Cross-fetch: run automatically for feeds that look DAI-served (Default), always run, or stay off.

Settings > Output > Transcripts and chapters controls chapter mode: preserve upstream chapters automatically (Default), always generate chapters, or turn chapters off. During normal processing, the mode applies only when Generate Chapters is on.

**Use publisher transcript and chapters** (Default: off). This makes a Skip ad detection feed use the publisher's linked transcript and chapters rather than Whisper and the chapter model. Set it in the same section, or per feed in Feed Settings (shown only in the Skip ad detection mode). Every other mode ignores it. See [How It Works > Skip Ad Detection](how-it-works.md#skip-ad-detection). API fields: `usePublisherAssets` on `PUT /api/v1/settings/ad-detection` (boolean) and on `PATCH /api/v1/feeds/{slug}` (`on`, `off`, or `null` to follow the global setting).

New feeds use each global choice. A feed set to Inherit follows the global choice; an explicit Feed Settings value overrides it. The same controls are available in `PUT /api/v1/settings/ad-detection` and `PATCH /api/v1/feeds/{slug}`; see the [OpenAPI specification](../openapi.yaml) for fields and accepted values.

**Require manual approval** (Default: off). Enable it in Settings > Global defaults, or set a single feed to On in Feed Settings (Inherit follows the global choice). API fields: `requireManualApprovalDefault` on `PUT /api/v1/settings/ad-detection` and `requireManualApproval` on `PATCH /api/v1/feeds/{slug}`.

- A finished episode remains out of the served RSS feed, the Recents feed, and the audio URL until you approve it. The audio URL returns 503 with `Retry-After: 1800`.
- An `Episode Awaiting Approval` event replaces `Episode Processed`. An `Episode Pending Review` event fires alongside either one when the episode has detections held for review.
- Approve from the episode page, the Queue page's Episode review tab, or `POST /api/v1/feeds/{slug}/episodes/{id}/approve`. A recut that you start also approves the episode. A recut from a SponsorBlock re-check or from **Re-render episodes** does not approve a waiting episode.
- An approved episode remains approved through subsequent reprocesses.

**Widen held ads by (seconds)** (Default: 0). 0 to 120, set in Settings > Global defaults. It applies to all feeds; there is no per-feed control. API: `heldWidenSeconds` on `PUT /api/v1/settings/ad-detection`; a value outside 0 to 120 or a non-number returns a 400.

- At 0, a held ad's edges remain within the reviewed span plus or minus 0.5 seconds, and Adjust records only the new span for the next recut.
- Higher values let you move the edges that many seconds past the reviewed span, stopping at cut, approved, kept, and rejected neighbors and the episode edges. Adjust then immediately approves the held ad.

### Auto-process window

A new episode is auto-queued only if it was published within the auto-process window; older episodes remain discovered until you process them. The window (Default: 48 hours) ranges from 1 to 720 hours. A feed can set its own window in Feed Settings; leaving it empty inherits the global value. API: `autoProcessMaxAgeHours` on `PUT /api/v1/settings/ad-detection` and `autoProcessMaxAgeHoursOverride` (null inherits) on `PATCH /api/v1/feeds/{slug}`.

**Episodes to process when a feed is added** (Default: 0, off). 0 to 25, set in Settings > Global defaults. API: `feedAddBackfillCount` on `PUT /api/v1/settings/ad-detection`; a value outside 0 to 25 returns a 400. It queues the latest N episodes of a new feed, regardless of age, in addition to the auto-process window.

- Applies once per feed, on the first successful refresh of a feed added through Add feed, a YouTube add, or an OPML import.
- Feeds created by a configuration import, the recents feed, and local feeds are excluded.
- It follows the feed's filters: an episode hidden by the title or description filters or the duration limits is not queued.
- Nothing is queued when auto-process is off for the feed. The backfill remains pending and runs on the first refresh after auto-process is enabled.
- An episode already queued within the age window counts toward N. With N at 3, a feed with 2 episodes inside the window receives those 2 plus 1 older episode.

### Audio leveling

Audio Leveling (Default: off) evens out quiet and loud passages. After ad removal, it runs an extra ffmpeg pass with the `dynaudnorm` filter, using Gentle, Normal (Default), Aggressive, Extreme, and Maximum intensity presets. The pass adds processing time but does not change detection or cut boundaries.

A feed can override the on/off choice in Feed Settings > Audio leveling: Use global setting (Default), On, or Off. The intensity preset remains global.

- A change applies to episodes processed afterward and to any subsequent recut or reprocess. Other episodes retain their audio.
- A recut starts from the retained original, so leveling is never applied twice.
- API: `audioNormalizeEnabled` and `audioNormalizeIntensity` on `PUT /api/v1/settings/ad-detection`, and `audioNormalizeOverride` (`true`, `false`, or `null` to inherit) on `POST /api/v1/feeds` and `PATCH /api/v1/feeds/{slug}`. Both are also in the config export and import.

### Ad Detection Settings

Customize ad detection in Settings:
- **LLM Provider** - Switch between Anthropic (direct API), OpenRouter, Ollama (local), or OpenAI-compatible endpoints at runtime without restarting the container
- **AI Model** - Model for the first-pass ad detection. A provider selector sits beside it; leave it on Default to use the LLM Provider above, or select a different configured provider to run detection there instead
- **Verification Model** - Separate model for the post-cut verification pass. Its provider selector (Default: Same as detection) can be set to any other configured provider
- **Chapters Model** - Model for chapter generation (a small model like Haiku works well here). Its provider selector (Default: Same as detection) works the same way
- **Ad chapters** - Set a category's segment action to Mark (see Segment categories below) to publish it as a skippable chapter rather than leaving it in the audio. See [Podcasting 2.0 > Ad chapters](podcasting-2.0.md#ad-chapters)
- **Audio Bitrate** (Default: 128k) - Output bitrate for processed audio
- **Audio Encoder Compression Level** (Default: `default`) - ffmpeg's `libmp3lame` `-compression_level`: 0 is slowest and best quality, 9 is fastest. `default` leaves the flag unset, so ffmpeg's encoding behavior is unchanged
- **System Prompts** - Customizable prompts for first-pass and verification detection
- **Ad break filler gap threshold** (Default: 12 seconds) - ads in the same break separated by fewer than this many seconds of speech are merged into a single cut. Set to 0 to disable. Merges that would exceed 5 minutes total are skipped. See [Nearby-Ad Merge](how-it-works.md#nearby-ad-merge)
- **Compare with the publisher transcript** (Default: on) - diffs the Whisper transcript against the feed's `podcast:transcript` tag, when one exists, and uses missing speech as ad evidence. Each feed can override it (Feed Settings > Advanced > Transcript diff). See [Upstream Transcript Differential](transcript-differential.md)
- **LLM Tunables** - See below

Each customizable prompt has its own **Reset** button alongside its label. The prompts, all under Settings > Detection > Prompts, are the first-pass system, verification, and chapter prompts, plus the Ad Reviewer's review and resurrect prompts. The section-wide "Reset Prompts to Default" and "Reset Reviewer Prompts to Default" buttons are separate. The per-prompt button requires two clicks. It is disabled (with a tooltip) when that prompt is at its default.

### Audio fingerprinting

Settings > Detection > Audio fingerprinting controls how stored ad fingerprints are matched against new episodes. It requires no model and remains enabled when the LLM provider is None. How fingerprints are created and matched is explained in [How It Works > Audio fingerprints](how-it-works.md#audio-fingerprints).

| Setting | Meaning | Default | Allowed | Why this default |
|---------|---------|---------|---------|------------------|
| Enable audio fingerprinting | Turns fingerprint matching on or off for the install | On | On or off | Matching is cheap and requires no model |
| Match strictness | Minimum similarity for a match | 65% | 65% to 95% | The value used before the setting existed. In synthetic tests, a value below 65% had no measurable effect on the matcher. Raising it reduces false matches and increases missed repeats |
| Minimum coverage | Share of the stored ad that must be found | 50% | 10% to 100% | Starting value. Applies to matches with less than 20 s of matching evidence. A match with 20 s or more counts below it as partial, and only the matched part is cut. Plain or repetitive audio counts for less evidence than its length. At 100%, a match with less than 20 s of evidence must find the entire stored ad. Matches with 20 s or more still count as partial |
| Gap tolerance | Longest dropout bridged within a single match | 3.5 s | 0 to 15 s | Starting value. Raising it bridges longer dropouts, such as a swapped-in sound, and a longer damaged stretch than this splits the match |
| Minimum ad length | Shortest span that receives a fingerprint | 5 s | 3 to 30 s | The shortest span fingerprinted before the setting existed |

A value outside the allowed range is rejected with a 400. Changes apply to future runs and to Re-detect ads; ads already stored are never re-fingerprinted. Each setting has a reset to its default, and all are included in configuration export and import. API: `fingerprintEnabled`, `fingerprintMatchStrictness`, `fingerprintMinCoverage`, `fingerprintGapToleranceS`, and `fingerprintMinAdLengthS` on `PUT /api/v1/settings/ad-detection`.

### Seed sponsors

Four toggles determine which LLM passes receive the running list of known sponsors: Detection, Verification, Reviewer, and Resurrect. Turning one off does not disable that pass. Its prompt is no longer seeded with prior sponsors, so the pass evaluates each candidate independently.

All four are on (Default). API: `PUT /api/v1/settings/ad-detection` with `seedSponsorsDetection`, `seedSponsorsVerification`, `seedSponsorsReviewer`, and `seedSponsorsResurrect` (booleans).

### Ad Reviewer

The ad reviewer is a third LLM stage between detection and audio cutting. After pass 1 detection (and again after pass 2), it takes each candidate ad with 60 seconds of transcript on either side. It then confirms the ad, adjusts the start or end within a configured cap, or rejects it as a false positive. It also re-checks validator-rejected detections whose confidence is within 20 percentage points of your `min_cut_confidence` slider and may resurrect them as real ads.

The reviewer is a global switch (Default on new installs: on). An install upgraded from a release where it was disabled keeps it disabled until you enable it under Settings > Detection > Ad reviewer. With the LLM provider set to None, or when the review route resolves to System One, it does not run and costs nothing. Settings reset leaves this switch as you set it.

It helps most with:

- Comedy and fiction podcasts with in-bit fake sponsor reads
- News shows that read sponsor-adjacent copy editorially
- Hosts who mention other shows or Patreon, which the detector flags as promotional
- Episodes where the cut starts a few seconds late or ends a few seconds early

Cost: one extra LLM call per detected ad, plus one per rejected detection in the resurrection band.

Run the reviewer on a more capable model than detection and verification. Those passes read every window of every episode, so they can use cheaper models. The reviewer sees only candidate ads and their surrounding transcript, so a stronger model there costs little extra. Set Ad reviewer provider to `Provider A` or `Provider B` (not `Same as pass`) and choose the model under Ad reviewer model.

The switch and behavior settings are under Settings > Detection > Ad reviewer. Provider and model are under Settings > AI and transcription > AI models, alongside the detection and verification models:

- **Enable ad reviewer** (Default on new installs: on) - master toggle
- **LLM provider required** - System One and TypeSafe are not supported for the reviewer as of 2.103.1. A review provider or model that routes to System One is rejected with a 400 on save. If `Same as pass` or a slot still resolves to System One, the reviewer does not run. A notice then appears here (`reviewerNeedsLlm` in `GET /api/v1/settings`); choose an LLM provider under AI models
- **Ad reviewer provider** (AI models) - `Same as pass` (Default) runs the reviewer on the provider and model that resolved the pass it is reviewing, and ignores the review model setting. `Provider A` or `Provider B` runs it on that slot instead, for example, detection on Provider A and review on a more capable Provider B model
- **Ad reviewer model** (AI models) - used only when Ad reviewer provider is not `Same as pass`. `Same as pass model` reuses the pass-1 detection model on pass-1 review and the verification model on pass-2 review. You can override it with one model for both reviewer passes
- **Runs on** (read-only) - the provider and model the reviewer resolves to, with a link to AI models
- **Max boundary shift** (Default: 60 seconds) - caps how far the reviewer can move start or end timestamps when it adjusts. Enforced regardless of the prompt
- **Send audio to the ad reviewer** (Default: off) - attaches a short audio clip of each candidate ad to its review request, so the reviewer can use what it hears, such as a sung lyric or music under an untranscribed trailer. Audio excerpts of candidate ads are sent to the configured review provider. Clips are cut from the retained original, so pass 1 only. Audio is sent only when the switch is on and **Test audio support** reports `heard` for the review model. Seeded by `REVIEWER_AUDIO_ENABLED`. See [What is sent to the LLM provider](llm-providers.md#what-is-sent-to-the-llm-provider)
- **Audio padding** (Default: 30 seconds, 5 to 60) - seconds of audio before and after the reviewed span in each clip. A span whose clip would exceed 150 seconds sends two clips instead, covering the first and last 30 seconds of the span with the padding. One episode sends at most 1800 seconds of audio; subsequent candidates are reviewed from text. Seeded by `REVIEWER_AUDIO_PADDING_SECONDS`
- **Test audio support** - sends three short synthesized one-word clips to the review model, each a different word, and checks that it names each one correctly. The result is `heard`, `deaf`, `rejected`, `error`, or `untested`, with the provider message under it, and is kept per provider, base URL, and model for 7 days (1 day for `deaf`, which requires a wrong answer in two rounds of clips). A model that spends its entire output allowance before answering, or whose answer names none or several of the test words, reports `error`. Only the OpenAI-compatible and OpenRouter provider types can take audio; other types report `rejected` without a request
- **Review prompt** - system prompt for the confirm/adjust/reject reviewer
- **Resurrect prompt** - system prompt for the resurrect/reject reviewer over rejected detections

An audio failure never fails a review or an episode. If a clip cannot be cut, or the provider rejects or fails the request that included audio, the server logs an error and repeats the same review from text alone. The marker then includes `audioReview` with state `failed`, and the episode detail shows a note on that segment. A text-only review for an expected reason (switch off, model not tested as hearing audio, no retained original, episode audio cap) shows no note.

Reviewer activity surfaces in two places:

- The episode detail page shows the original timestamps on top and a `Reviewer: MM:SS - MM:SS` line beneath when the reviewer adjusted boundaries. After you confirm or adjust that ad yourself, the row shows and plays the span that is cut and reads `Confirmed by you: MM:SS - MM:SS`. It notes the reviewer's earlier times when they differ and drops the Reviewer: adjusted badge. Reviewer-rejected ads have a `Source: Reviewer` tag in the rejected detections list.
- The Stats page shows an Ad Reviewer Stats card with verdict counts (confirmed, adjusted, rejected, resurrected, failed), pass-1 and pass-2 adjustment counts, average boundary shift in seconds, and resurrection count. The card hides when the reviewer has not run.

### Text recurrence hints

Settings > Global defaults includes a Text recurrence hints toggle (Default: off). When enabled, MinusPod compares the current transcript with a show's last two or more processed episodes and flags near-verbatim repeats, such as intros, credits, and other boilerplate. Pass 1 detection treats those spans as hints; nothing is cut based on text recurrence alone.

API: `PUT /api/v1/settings/ad-detection` with `textRecurrenceHints` (boolean).

### Detection Tuning

Settings > Detection > Ad detection has two subsections for tuning how aggressively the verification pass and the cross-fetch differential stage act on their findings. All of these controls are database settings; API: `PUT /api/v1/settings/ad-detection` (see `openapi.yaml`).

**Verification pass** - governs standalone catches: ads that pass 2 finds but pass 1 missed, and that overlap no pass-1 marker.

| Control | Default | Range | Notes |
|---|---|---|---|
| Hold floor | 0.60 | 0.0 - 1.0 | Confidence a standalone verification catch must reach to hold for review. Below it, the catch is dropped and logged rather than surfacing. |
| Autocut | off (0) | 0.5 - 1.0, or off | When enabled, cuts a standalone catch automatically once it reaches this confidence, rather than holding it for review. When it is off, catches only ever hold or drop. |
| Pattern-learning floor | 0.85 | 0.5 - 1.0 | Minimum confidence before a detection can teach the pattern matcher a new sponsor. Applies to ads up to 90 seconds. |
| Pattern-learning floor, long ads | 0.92 | 0.5 - 1.0 | Same floor for ads longer than 90 seconds. Set higher, since a long span is costlier to learn wrong. |
| Learning minimum length | 15s | 1 - 600s | Below this, a detection is usually a fragment or a passing mention rather than an ad, so nothing is learned from it. |
| Learning maximum length | 120s | 1 - 1800s | A longer detection is split at its ad transitions, and each read is learned separately. Raise this for feeds whose ad blocks run long. |

A held standalone catch has a `verification_miss` hold reason and a "Verification catch" chip in the Held for Review section. It uses the same waveform editor and approve/dismiss flow as any other held ad. See [Held for Review](how-it-works.md#held-for-review) and [Verification Pass](how-it-works.md#verification-pass).

**Differential detection** - governs the cross-fetch stage's candidate and hold gates.

| Control | Default | Range | Notes |
|---|---|---|---|
| Correlation ceiling | 0.60 | 0.0 - 1.0 | A cross-fetch region becomes a differential candidate only when its measured correlation is at or below this value. A higher correlation means the two fetches matched too closely to be a real ad swap. |
| Hold minimum length | 10s | 0 - 120s | An uncorroborated differential candidate shorter than this is dropped rather than held for review. Set to 0 to hold a candidate of any length. |

- Raise the correlation ceiling if genuine ad swaps are missed as alignment noise; lower it if identical-content regions surface as false candidates.
- Raise the hold minimum length if short re-roll noise shows up as holds. Lower it (or set it to 0) if a feed's shortest DAI fills are dropped before you can review them.

See [Cross-Fetch Differential](how-it-works.md#cross-fetch-differential) for how these gates fit into the stage, including how audio cue templates corroborate candidates independently of both settings.

#### Opening window exclusion

`adDetectionExcludeStartSeconds` (Default: 0; Settings > Detection > Ad detection, 0 to 600 s) ignores any ad marker that starts within the first N seconds of an episode. This prevents a show's opening cue from being mistaken for an ad break. It applies to the first pass, cue pairs, and the verification pass. A feed can inherit the global value or disable it by setting it to 0. A feed can also set its own 1 to 600 s window (`adDetectionExcludeStartOverride` in Feed Settings). It takes effect on the next process or reprocess.

#### Longest single LLM detection

`maxLlmWindowAdSeconds` is the maximum ad length the model may report in a single detection window. It is set under Settings > Detection > Ad detection as "Longest single LLM detection" (60 to 900 s, Default: 420 s). Longer ads are discarded as implausible.

- Per feed, the cap is the maximum of this global value, the feed's max ad duration cap, and the feed's max ad duration (reject) override. The global max ad duration setting does not raise it.
- A show with a mid-roll that is a single 8 to 10-minute block can be detected as one span by raising either feed value.
- The verification pass uses the same per-feed cap.
- API: `PUT /api/v1/settings/ad-detection` with `maxLlmWindowAdSeconds` (number); feed caps are `maxAdDurationOverride` and `maxAdDurationRejectOverride` on `PATCH /api/v1/feeds/{slug}`.

#### Cut share limit

`maxUncorroboratedCutShare` holds cuts with no supporting evidence when together they exceed a share of the episode. It is "Cut share limit" under Settings > Detection > Ad detection, 0 to 100 %, Default: 50 %. Past it, all of those cuts are held for review with the reason "Large share of episode". 0 disables the guard.

- A cut counts as supported when it has any of the following:
  - A confirmation, a description chapter trim, or a SponsorBlock mark.
  - A pattern, fingerprint, cue, or manual source.
  - Cross-fetch evidence, audio corroboration, or an episode repeat.
- Intro, outro, and recap segments you chose to cut are never counted or held.
- The share is measured in the first pass, before cut edges are extended or snapped. Cuts added by the verification pass are not counted.
- A recut retains these holds until you approve or reject them.
- API: `PUT /api/v1/settings/ad-detection` with `maxUncorroboratedCutShare` (number, 0 to 100).

### Tuning LLM behavior per stage

Each LLM pass can be tuned independently from Settings:

1. **Ad Detection (Pass 1)** - first scan of the full transcript
2. **Verification (Pass 2)** - second scan against the processed audio
3. **Reviewer** - optional confirm/reject pass (shared by both reviewer invocations)
4. **Chapter Boundary Detection** - finds topic transitions
5. **Chapter Title Generation** - writes titles for those chapters

Controls available on each:

| Control | Range | Notes |
|---|---|---|
| Temperature | 0.0 - 2.0 | 0.0 is fully reproducible. Keep detection and chapter boundaries low. Not sent to Anthropic: API version 2026-10-21 removed temperature, so Anthropic stages run at the model default. |
| Max tokens | 128 - 32768 | Response cap. Truncated JSON fails parsing; the salvage helper recovers only single-ad cases. OpenAI-compatible endpoints receive it as `max_tokens`; OpenAI, Azure OpenAI, and OpenRouter receive `max_completion_tokens`. |
| Reasoning | Provider-aware | Older Anthropic models use a token budget (1024-65536 tokens). Adaptive-only Anthropic models, OpenAI, OpenRouter, and Ollama use an effort level (`none`, `low`, `medium`, `high`). |

Anthropic stages expose both controls. The stage's model determines which applies; the other value remains saved. Blank effort uses the configured default. See [Anthropic reasoning](llm-providers.md#reasoning-settings) for what `none` and a blank value do.

Local thinking models can loop at temperature 0.0 with reasoning enabled, repeating the same reasoning until the request times out. If a local model's detection window keeps timing out, use the sampling settings its authors recommend for thinking mode, or set a presence penalty in the server's model configuration.

#### Fallback when the provider rejects a value

If a provider rejects temperature, reasoning, or thinking settings, the in-flight call retries once with a compatible fallback. A concurrent call that records the same incompatibility does not consume the retry. Processing history stores a sanitized notice for each pass whose value was rejected, with the requested and fallback values but no provider error text. The episode page shows notices from the latest completed run. A later pass tries its configured values again.

#### Retry when reasoning uses the whole output budget

When a detection window runs out of output tokens while the model is still reasoning, the window is retried with less reasoning. By default, the retry lowers one level at a time: first to low effort, then, if that also runs out, to reasoning disabled. If an empty response stopped at the output limit, it is retried the same way, whether or not the provider reports reasoning. Some OpenAI-compatible endpoints, such as Google's endpoint for Gemini, omit the reasoning counts.

- A window already at `none` has nothing to lower.
- Adaptive-only Anthropic models stop at low effort and never go to disabled.
- Models where low and disabled send the same request (Anthropic models with a token budget) go straight to disabled.

The `reasoningFallbackLevel` setting chooses the level of the first retry:

- `auto` (Default): `none` on the native Ollama provider, `low` on every other provider. Many local models support thinking only on or off, so a low retry on native Ollama would repeat the same request. An OpenAI-compatible endpoint that points at an Ollama server counts as OpenAI-compatible and receives `low`. A failover provider is judged by its own type.
- `low`: retry at low effort, then with reasoning disabled. Choose it on Ollama for a model with named effort levels, since low effort usually keeps ad boundaries more accurate than turning reasoning off.
- `none`: retry with reasoning disabled immediately. Choose it on any other provider whose model supports only thinking on or off but accepts a named effort and treats it as on. MinusPod cannot detect such models.

The setting is global and also applies to reviewer, chapter, and verification calls.

#### Precise cut edges

Under Global defaults in Settings. API: `preciseCutEdges` on `PUT /api/v1/settings/ad-detection` (Default: off). Moves each cut edge up to 1.5 s into the nearest pause beside a word or sentence boundary so no cut splits a word. The audio around each cut edge is read to find the pause. It also re-decodes near-empty transcript lines during hole repair and shortens the fade beside a moved edge. When no 20 dB pause qualifies, it checks shallower pauses and the quietest frame of the edge's word gap. Near-digital DAI splices are preferred over late word times. Plain cuts are joined with an equal-power crossfade. Two global defaults under Precise cut edges tune it, and both apply to all feeds. They are **Pause drop below speech (dB)** (`cutEdgePauseDropDb`, 6 to 40, Default: 15) and **Cut edge crossfade (ms)** (`cutEdgeCrossfadeMs`, 0 to 200, Default: 40; 0 keeps plain cuts).

#### Env-var defaults

Every tunable has a matching env var (`DETECTION_TEMPERATURE`, `VERIFICATION_MAX_TOKENS`, `REVIEWER_REASONING_LEVEL`, etc.). The env var supplies the default; a value saved in Settings takes precedence. When the env var is set, the control names it. The full list is in `.env.example`.

#### Ollama context window

Ollama truncates prompts that exceed its context window without warning, keeping only the last half, so the start of the prompt, instructions included, is dropped. The default is often 2048 tokens, too small for a full-transcript pass, so detection fails with no error. When the active provider is Ollama, Settings exposes a **Context window (num_ctx)** field. Env-var alias: `OLLAMA_NUM_CTX`.

Set it to **32768** or higher with the default window settings, and stay within your model's trained context. The largest prompts are:

| Call | Prompt size with defaults |
|---|---|
| Chapter boundary detection (2700 s chapter windows) | 18k to 23k tokens |
| Ad detection, 600 s window, fast-talking show | up to ~18k tokens |
| Ad detection, 600 s window, typical show | 10k to 13k tokens |

At 16384 every chapter call is truncated, and chapters degrade to a single chapter. A larger context requires more KV-cache memory. On memory-constrained hosts, use smaller detection windows (below) and smaller chapter windows instead.

#### Detection window geometry

Long episodes are chunked into overlapping windows before detection. These controls are global, not per-stage, and sit above the per-stage controls:

| Control | Range | Default | Notes |
|---|---|---|---|
| Window size | 120-10800 seconds | 600s | Audio covered by each detection request. Lower values reduce tokens per request and help small local models or low-tier provider plans remain below per-minute caps. Raise it for low-request-rate providers (e.g., free tiers capped at a few requests per minute) so the transcript fits in fewer calls. |
| Window overlap | 0-1770 seconds | 180s | Trailing overlap between consecutive windows so an ad straddling a boundary is still visible in the next window. Must be strictly less than window size. |

Window size and overlap also size System One windows. A dense transcript at 600s can reach about 9000 tokens, so set the System One **Prompt token budget** (`maxPromptTokens`) to split windows that estimate above it.

API: `PUT /api/v1/settings` accepts `windowSizeSeconds` and `windowOverlapSeconds`; `overlap >= size` is rejected with a 400. The UI reset buttons clear the stored value so the built-in default applies on the next episode, with no restart.

When the provider returns a 429 because one window's request exceeds the per-minute token cap, MinusPod flags the episode with a `Rate Limit Structural` error. It also fires the matching webhook (see [API & Webhooks](api-and-webhooks.md#events)). Lower **Window size** or move to a higher provider tier. Retries cannot succeed because the request is too big.

### VAD Gap Detector (advanced)

The transcriber's Voice Activity Detection skips regions it classifies as silence or non-speech. Sped-up legal disclaimers at the tail of DIA ads, distorted interstitials, and some ad intros fall into that bucket and never reach the transcript. The other detectors all run on the transcript, so these regions can leak into the processed output, usually at the very start or end of an episode.

The VAD gap detector runs after the other stages and treats untranscribed spans as ad candidates:

- **Head gap** at the top of the episode: cut whenever the first transcribed segment starts more than `VAD_GAP_START_MIN_SECONDS` (Default: 3s) into the audio and nothing already covers it.
- **Mid gap** between segments: if adjacent to a detected ad, the ad's boundary is extended in place. Otherwise, the gap must be at least `VAD_GAP_MID_MIN_SECONDS` (Default: 8s) and have ad-signoff language before it or show-resume language after it. Neutral content pauses are left unchanged.
- **Tail gap** at the bottom: cut when the span is at least `VAD_GAP_TAIL_MIN_SECONDS` (Default: 3s) and the postroll detector has not already marked it.

Disable with `VAD_GAP_DETECTION_ENABLED=false` or via `PUT /api/v1/settings` `{"vadGapDetectionEnabled": false}`. The on/off switch and thresholds are not in the UI.

| Setting (API key) | Default | Meaning |
|---|---|---|
| Cut speech-free gaps next to ads (`vadGapCutSpeechlessAdjacent`) | off | When a stretch with no speech, usually music, touches an ad, cut it with the ad. Off keeps it. Applies only when the detector is on, to gaps with no sign-off or resume wording. With the setting on, a gap that exceeds the 60 s adjacency cap is held for review. |

The setting is in Settings > Detection > Ad detection. A feed can override it in Feed settings > Advanced > Speech-free gaps: Use global setting (Default), Cut, or Keep. API: `vadGapCutSpeechlessOverride` (`true`, `false`, or `null` to inherit) on `POST /api/v1/feeds` and `PATCH /api/v1/feeds/{slug}`; the setting and the override are both in the config export and import.

If the detector cuts too aggressively on a podcast, raise the mid threshold before disabling. `VAD_GAP_MID_MIN_SECONDS=15` or higher limits the standalone mid path to very long spans; the adjacent-ad-extend path still fires.

### Provider API Keys

Set the Anthropic, OpenAI-compatible, OpenRouter, Ollama, and remote Whisper keys from the UI (Settings > AI and transcription > LLM provider and Transcription) or with `PUT /api/v1/settings/providers/<name>`. No container restart is needed. Keys are encrypted with AES-256-GCM.

Two things must be in place first:

1. An encryption passphrase: `MINUSPOD_MASTER_PASSPHRASE` in the container environment, or the key a fresh install generates in the data directory and shows during setup. The encryption key is derived from it (PBKDF2). Treat it like any production secret: back it up, keep it stable, and do not commit it. To rotate it, stop every worker, then run `python scripts/rotate_master_passphrase.py`. The online rotation endpoint rejects the request because sibling workers cannot safely receive a new passphrase. See [Provider key encryption](security-and-storage.md#provider-key-encryption).
2. An admin password set in the UI, so Settings is reachable. The password gates the surface only and is not part of the crypto. Changing it leaves stored keys untouched.

If no passphrase or generated key exists, the key inputs collapse to a "Setup required" note and the API returns `409 provider_crypto_unavailable`. Env-var credentials continue to work. GET responses never include key values, only booleans plus a `db`/`env`/`none` source marker.

### Provider B

Alongside Provider A, you can configure one Provider B: a separate provider type, base URL, and API key that a stage's provider selector can route to. Use it to split cost or capacity across two accounts or providers.

Provider B (Default: off) is set up with `PUT /api/v1/settings/ad-detection`:

- `secondaryProviderEnabled` (boolean) - turns the slot on or off. A stage routed to Provider B when this is off falls back to Provider A. Alias: `providerBEnabled`.
- `secondaryProvider` - the provider type: `anthropic`, `openrouter`, `openai-compatible`, or `ollama`. An empty value clears it. Alias: `providerB`.
- `secondaryProviderBaseUrl` - base URL, used only when the type is `openai-compatible` or `ollama`. SSRF-validated like Provider A's. Empty clears it to the default. Alias: `providerBBaseUrl`.
- `secondaryProviderApiKey` - API key, encrypted like every other provider key. Omit to leave it unchanged; null or empty clears it. Alias: `providerBApiKey`.
- `secondaryProviderRequestsPerMin`, `secondaryProviderRequestsPerDay`, `secondaryProviderTokensPerMin` - manual rate caps; see [Manual request-rate limits](#manual-request-rate-limits), which also covers `secondaryProviderRequestsPerDayResetTimezone`. Aliases: `providerBRequestsPerMin`, `providerBRequestsPerDay`, `providerBTokensPerMin`.

The `providerB*` spellings are current; the `secondary*` keys continue to work on read and write. `GET /api/v1/settings` returns both spellings side by side (`secondaryProviderEnabled` and `providerBEnabled`, and so on), plus `secondaryProviderApiKeyConfigured` (boolean; the key is never returned). `POST /api/v1/settings/providers/secondary/test-connection` runs the same staged connection probe as Provider A, against Provider B's type, base URL, and key.

Changing any Provider B field lifts an active rate-limit hold for that account, as changing Provider A's credentials does.

Base URLs for either slot that embed credentials in the `user:pass@host` form are rejected on save and on a connection test. The URL is copied into each run's non-secret route snapshot and returned by `GET /api/v1/settings`, so an embedded password would leak. Put the key in the API key field. Remote Whisper is exempt, since its endpoint is not in that snapshot.

### Per-provider timeout and retries

Provider A, Provider B, and the LLM failover provider each have their own request timeout and max-retries override (Default: blank). Blank falls back to the provider-type default: 120 seconds and 3 retries for Anthropic and OpenRouter, 600 seconds and 2 retries for OpenAI-compatible endpoints and Ollama. Set via `PUT /api/v1/settings/ad-detection`:

| Payload key | DB setting | Range |
|---|---|---|
| `providerATimeoutSeconds` | `llm_timeout_seconds` | 10-3600 seconds, or blank |
| `providerAMaxRetries` | `llm_max_retries` | 0-10, or blank |
| `providerBTimeoutSeconds` | `secondary_llm_timeout_seconds` | 10-3600 seconds, or blank |
| `providerBMaxRetries` | `secondary_llm_max_retries` | 0-10, or blank |
| `failoverLlmTimeoutSeconds` | `failover_llm_timeout_seconds` | 10-3600 seconds, or blank |
| `failoverLlmMaxRetries` | `failover_llm_max_retries` | 0-10, or blank |

Every value must be a JSON integer or `null`/omitted; a numeric string (`"30"`) is rejected with a 400. `null` or an empty string clears the override back to the provider-type default.

- A max-retries value of 0 sends exactly one request and skips the two per-window retries, so a failing call reaches the failover provider without delay.
- Each slot reads its own override, whichever slot a stage uses.
- See [Failover](failover.md#per-provider-timeouts-and-retries) for how the failover provider's timeout and retries are used mid-run.

`whisperMaxAttempts` (Default: 2) sets upload attempts per chunk, including the first upload. `failoverWhisperMaxAttempts` independently sets failover transcriber upload attempts, 1 to 10. Null or blank inherits the current `whisperMaxAttempts`; omitting it leaves the override unchanged. Configure it under Settings > AI and transcription > Failover, including when the active transcriber runs locally.

### Rotating or clearing a provider key

Saving or clearing a key takes effect without a container restart. Provider settings have a revision marker in the database that every write bumps. An already-built client checks it before each use, so a cached connection on the old key is rebuilt. Sibling workers pick up the change as well.

Effects:

- A run in flight builds its next client against the new key. Rotate keys this way only when the provider account and endpoint remain the same.
- Clearing a key disables that slot's calls immediately; the old key receives no grace period.
- A rate-limit hold on that account is lifted by the same save, so the queue resumes once the new key is in place.

### Endpoint and model changes during an active run

Each run snapshots its routing when it starts: the provider, model, and endpoint for every phase. The run uses that snapshot throughout, and it is stored with the run so a recovered run resumes on the same routes. Editing a stage's provider or model, or a base URL, applies to the next run, not one already underway. The ad reviewer freezes its routing settings the same way.

Credentials are the exception: the snapshot holds endpoints and model IDs, never keys, and keys resolve when a client is built. Rotating a key changes what an in-flight run authenticates with; changing an endpoint does not change where it sends.

Changing a slot's endpoint, or the secondary slot's provider type, moves it to a different account. A run frozen against the old account is requeued or canceled rather than sent to the old endpoint with the new key; see [Switching the provider account](#switching-the-provider-account). Pausing new work alone does not stop an active run. For every other setting, see [When a settings change takes effect](#when-a-settings-change-takes-effect).

### Budgets when a cost is unknown

Provider admission reserves budget before a run starts and reconciles it afterward against actual spend. When some spend has no resolved cost, usually an unpriced or custom model, the reservation is settled as uncertain and continues to count its reserved amount against the daily total. Settling on the known-only subtotal would understate the run and release budget it may have used.

Admission is cautious the same way. A run whose cost cannot be estimated is denied (Default); the behavior is configurable to allow it outright, or against a fixed fallback reservation. A run abandoned by a dead worker is also settled as uncertain, not released, if it had already attempted a provider call.

If your daily budget looks consumed faster than your invoices suggest, unpriced models are the usual cause. Set prices for those model IDs (Settings > AI and transcription > AI models) to make the estimates more accurate. The condition shows per episode as `hasUnknownCost` and in the UI as a partial-total marker.

### Which run a cost figure describes

Three questions look alike on the episode page, so the API keeps them apart:

| Field | Question it answers |
|---|---|
| `activeRunSpend` | What is the run that owns this episode right now spending? Null when no run owns it. |
| `latestRunSpend` | What did the most recent attempt spend? Includes failures and runs that made no LLM call. |
| `cumulativeSpend` | What has this episode cost across every attempt ever made? |

The active run and the latest attempted run are usually the same. They diverge while a reprocess is in flight. `activeRunSpend` climbs live from the ledger, while `latestRunSpend` still describes the previous attempt, because a run's history row is written only when it finishes. Neither is the run that produced the audio being served. That run is the latest one that completed. A failed reprocess of a good episode changes `latestRunSpend` without changing what listeners hear.

### JSON schema response format

Applies to OpenAI-compatible and Ollama endpoints, whether the stage runs on Provider A or Provider B. When enabled, MinusPod asks the endpoint to enforce a JSON schema on detection, review, category repair, and trim-recovery responses rather than only asking for JSON, which reduces malformed replies. The toggle (Default: off) is in **Settings > AI and transcription > LLM provider**.

Support varies by model, not only by server. After the endpoint verifies, MinusPod probes each model the ad pipeline is configured to use, once. Provider A and an enabled Provider B are both probed. One answer is stored per model name, so two OpenAI-compatible endpoints serving the same model name share it. Plain JSON mode is remembered the same way, per model. A model that rejects the schema, or passes the probe but rejects a real request, falls back to plain JSON mode. Verify that your server implements `response_format` with `type: json_schema` before relying on it.

With Ollama, the schema goes out as the native `/api/chat` `format` field (Ollama 0.5 or later), which constrains decoding, so there is no probe. Enable it for Ollama. In plain JSON mode, a model cannot return the list of ads the prompt asks for. It names its own key (`items`, `results`, `ad_spans`) or returns a single ad object, and detections under an unknown key or past the first ad in a window are lost.

Anthropic and OpenRouter call sites are unaffected by this toggle.

### Cover art badge

Settings > Output > Cover art has an **Overlay MinusPod badge on cover art** toggle (Default: off). When enabled, MinusPod adds a small badge to a corner of each served feed's cover art. This makes the filtered version easy to tell from the original in your podcast app. **Badge position** selects the corner: bottom-right (Default), bottom-left, top-right, or top-left. `ARTWORK_BADGE_POSITION` seeds it on a fresh deploy. The badged image is served at `/<slug>/cover-minuspod.jpg`. **Refresh all artwork** in the same section re-renders every feed's cover art. Run it after toggling the setting or swapping the badge asset.

Feeds in pass-through mode receive a grayscale badge with a white ring rather than the green badge, so they stand out from feeds MinusPod cleans. The badge follows the feed's processing mode, so switching a feed into or out of pass-through gives its cover art a new URL.

<img src="screenshots/cover-art-badge.png" alt="Three sample covers with the standard MinusPod badge in the bottom-right corner (top row) and the grayscale pass-through badge (bottom row)" width="600">

### Pass-through mode

Pass-through is a preset on each feed's **Processing mode** select (Feed Settings). See [Processing modes](workflows.md#processing-modes) for the rest. It stops processing that feed's episodes entirely. Each new episode is downloaded and relayed, with no transcription or ad removal. Audio may still be transcoded for serving, so it is not a promise of byte-identical audio; see the caveats below. With the cover art badge enabled, a pass-through feed's cover receives the grayscale badge (see [Cover art badge](#cover-art-badge)). Use it to archive originals or to pause ad removal on a feed without touching your podcast app.

The served feed URL does not change, and switching to another mode resumes full processing for new episodes.

- The serving stack names episode files `.mp3` and declares `audio/mpeg`. Because of that, an enclosure that is not already MP3, or whose codec ffprobe cannot identify, is re-encoded to MP3 at the configured bitrate. An MP3 enclosure is relayed as-is.
- The download size cap (`MINUSPOD_MAX_AUDIO_DOWNLOAD_MB`, Default: 500) still applies. Raise it before archiving very large episodes.
- Chapters and a transcript published on the episode's RSS item are imported and shown, with a Publisher transcript badge on the episode page. Episodes already in pass-through pick them up on their next reprocess. Skip ad detection feeds can use the same assets with **Use publisher transcript and chapters**.
- Episodes served untouched retain their original audio until you reprocess them. The per-episode Recut action still works on episodes with a retained original and ad markers.
- You can still process single episodes of a Pass-through feed. Reprocess, Full reprocess, and Re-detect ads run the normal pipeline on the episodes you select, from the episode page, the row menu, a multi-select, or Reprocess all. The episode remains forced to process, and the run cuts the audio as in Standard mode. New episodes, plays of unprocessed episodes, and automatic reruns on the feed remain pass-through. Setting the episode back to pass-through relays it untouched.
- Re-detect ads requires a saved Whisper transcript. A publisher transcript imported into a pass-through episode does not count, so use Full reprocess first. These runs cost the same Whisper and AI provider time as on a Standard feed, and the cover art badge remains the grayscale pass-through badge.

### Segment categories

Every detected marker has a category (what type of content it is) that resolves to an action (what happens to the audio). A pattern's category is set on creation (the Category select, or `category` on import) and can be changed on the pattern detail modal. See [How It Works > Segment Categories](how-it-works.md#segment-categories) for the pipeline behavior, including the keep-action guards and how a changed action map applies to already-processed episodes.

| Category | Covers | Detected by default |
|---|---|---|
| Sponsor | Paid host-read or produced reads, dynamic ad insertion, platform pre-rolls and post-rolls | Yes |
| Cross-promo | Other-show and network promos | Yes |
| Self-promo | Patreon, merch, subscribe or donate for the show itself | Yes |
| Interaction | Follow, rate, or review prompts | Yes |
| Intro | Show intro or theme | Only when Detect intro, outro, and housekeeping segments is on |
| Outro | Outro and credits | Only when Detect intro, outro, and housekeeping segments is on |
| Recap | "Coming up", headline bumpers, "listen next" housekeeping | Only when Detect intro, outro, and housekeeping segments is on |

Each category maps to one action:

| Action | Effect |
|---|---|
| Remove (Default) | Cut from the audio. Default for every category. |
| Beep | Replaced with a tone; the episode's duration is unchanged. |
| Keep | Left in the audio untouched. |
| Mark | Left in the audio untouched, and published as a skippable chapter. See [Podcasting 2.0 > Ad chapters](podcasting-2.0.md#ad-chapters). |

Resolution order: a per-feed override takes precedence; otherwise, the global default; otherwise, remove. Set the global map on the **Segment actions** card in Settings (a sibling of Global defaults). Set per-feed overrides under the same **Segment actions** heading on the feed's settings page; each category starts inherited until you set it explicitly.

- Global API: `segmentCategoryActions` on `PUT /api/v1/settings/ad-detection` (a partial map, merged over the stored map).
- Per-feed API: `segmentCategoryActions` on `PATCH /api/v1/feeds/{slug}` (replaces the stored override map outright; `null` clears every override).

#### Overrides for Keep and Mark

Two override rows under the categories, on the same cards, determine what happens to a marker whose category resolves to Keep or Mark when the marker is one of these:

| Row | Applies to | Default |
|---|---|---|
| Known ad patterns | A match of a defined pattern: one you created or confirmed, or an AdSieve pattern | Remove |
| Inserted ads | A marker overlapping a region the [cross-fetch differential](how-it-works.md#cross-fetch-differential) measured as different between two downloads | Remove |

Each row is one of **Category** (use the category's action), Remove, Beep, Mark, or Keep. Remove and Beep cut the marker the way a category set to that action would, and Mark gives it an ad chapter like a Mark category. A row never applies to a marker whose category is set to Remove or Beep. When both rows apply to one marker, Known ad patterns decide unless it is set to Category.

The defaults cut both kinds of marker, whatever the category says. A feed's rows start inherited, like its categories.

- Global API: `segmentOverrideActions` on `PUT /api/v1/settings/ad-detection`, a partial map with the keys `known_pattern` and `inserted_ad` and the values `category`, `remove`, `beep`, `mark`, and `keep`, merged over the stored rows.
- Per-feed API: `segmentOverrideActions` on `PATCH /api/v1/feeds/{slug}` (replaces the stored map outright; `null` clears every override).
- The older `daiDifferentialOverridesKeep` field (the **Cut inserted ads in kept categories** switch) is still accepted and sets Inserted ads: `true` to Remove, `false` to Category. `GET /api/v1/settings` still returns it, derived from the row. An install that had the switch off has Inserted ads set to Category on upgrade, and importing an older configuration export does the same.
- Changing a row does not touch processed episodes; re-render them as for a category change. A row that only switches between Keep and Mark takes effect on the next chapter rebuild.

Show-segments detection (whether intro, outro, and recap markers are produced at all) has its own global default on the **Segment actions** card (Default: off). It saves immediately when toggled.

- A feed inherits it until it sets its own value. The feed settings page has an explicit **Inherit / On / Off** choice (`detectShowSegments` on `PATCH /api/v1/feeds/{slug}`; `null` means inherit). It shows the effective value while inheriting.
- Off: the LLM never produces intro, outro, or recap markers for that feed, so those rows of the action map have nothing to act on.
- On: intro, outro, and recap detection is added to that feed's LLM detection windows. The other four categories are detected regardless.

Short host asks have their own switch on the same card. The switch is **Detect short host asks and sponsor thanks** (Default: off) (`snipShortAsks` on `PUT /api/v1/settings/ad-detection`; per feed `snipShortAsks` on `PATCH /api/v1/feeds/{slug}`, `null` inherits).

- The global `PUT` accepts `true`, `false`, or `null` (`null` resets to off), rejects anything else with 400 `snipShortAsks must be true, false, or null`, and echoes the stored value as `snipShortAsks`.
- When enabled, the detection, review, and resurrect prompts treat spoken subscribe and rating asks, the host's own promotion, and sponsor thank-yous as ads. Those markers use a 2-second floor rather than the 7- and 10-second floors.
- A flagged marker retains its category and follows that category's action (remove, beep, keep, or mark).
- Only spans of 2 to 40 seconds in the interaction, self-promo, and sponsor categories qualify.
- Each edge is snapped to a sentence start or end within 1.5 seconds of what the model returned. A span with no such edge retains the normal floors.
- A span of less than 3 seconds retains the short floor only when both edges fall within 0.5 seconds of a sentence edge.
- Off, nothing changes.

To apply a new map to an already-processed feed, use **Re-render episodes** on the feed settings page (`POST /api/v1/feeds/{slug}/rerender-segments`). It recuts every processed episode that has a retained original, saved transcript, and ad detections. Other episodes are skipped, not counted as queued.

### Holding uncertain detections for review

A detection the pipeline is unsure about can be held for review. A held detection remains in the audio until a person approves it. **Hold uncertain detections for review** (Default on new installs: off) turns holding on or off (`holdForReview` on `PUT /api/v1/settings/ad-detection`). A feed can override it with `holdForReview` on `PATCH /api/v1/feeds/{slug}`; `null` inherits. An install upgraded from an earlier version continues to hold until you disable it, because the upgrade writes `true`.

With holding off, holds left at the end of a run or a recut are closed after the second pass and its automatic approvals.

- A closed hold remains in the audio and is listed under Not cut (status `rejected` in the API) with `autoClosed: true` and its `closedHoldReason`. It no longer counts as pending.
- Closing records nothing against the detection: no false-positive correction, no dismissal, no pattern change. If you confirm it later, the next recut cuts it.
- If you re-enable holding, a closed hold becomes pending again at that episode's next recut or reprocess.

Over-length ads (max ad duration, Default: 300 seconds):

- An ad over the limit is cut when its adjusted confidence is 0.90 or more, and it is within the confirmed cap (`max_ad_duration_confirmed`, Default: 900 seconds). This does not depend on the holding setting.
- With holding off, an LLM detection with raw confidence above 0.95 is also cut up to the same cap, even when its adjusted confidence is lower.
- Any other over-length ad is held and then closed.
- A feed's own max ad duration cap still holds any ad over it.

These holds are never closed:

- A hold with a confirm, adjustment, or approval on file, including an automatic approval waiting for a recut.
- The cue-gating holds (`no_cue_evidence`, `cue_template_unproven`, `cue_low_confidence`) on a feed with cue-gated approval or cue-only safety.
- A `max_duration` hold from the feed's own max ad duration cap.

Episode-level queue holds are a separate mechanism and are not affected.

`POST /api/v1/detections/close-pending` closes every pending hold the same rule would close, for one feed (body `{"feed": "<slug>"}`) or all feeds, and returns `{closed, episodes, skipped}`. It changes stored markers and counts and never recuts audio. Only processed episodes are touched; an episode whose markers change while the close runs is left unchanged and counted in `skipped`. It closes holds only on feeds where holding is off, so disable holding first. In the UI, it is **Close all needing review** on the Ad review tab.

### Queue priority

Each feed has a **Queue priority**: High, Normal (Default), or Low, set on the feed's settings page. High processes ahead of other queued episodes; Low runs only when nothing else is waiting.

Three automatic boosts stack on a feed's base priority. Each size is a setting under **Queue > Queue Control > Queue priority**:

| Boost | Default | When it applies |
|---|---|---|
| Play or reprocess | 20 | You press play on an unprocessed episode, or reprocess one by hand (Reprocess, Full Analysis, or Re-detect Ads). Always applies. |
| New episode | 5 | The episode's publish date is within 48 hours of now, and the global **Process new episodes first** toggle (Default: on) is on. |
| Reprocess All | 0 | Bulk work: Reprocess All on a feed, or segment re-renders. The default of 0 keeps a backlog run behind everything else. |

The defaults put a request you make now ahead of backlog work. Raise the Reprocess All boost only if you want backfills to compete with new releases.

Automatic changes only raise a queued episode's priority: pressing play on a queued episode lifts it to the play boost, and background refreshes never lower a boosted episode.

To override by hand, use the -/+ buttons on each row of the **Queue** page (`POST /api/v1/feeds/{slug}/episodes/{episodeId}/queue-priority`). Re-enqueuing the episode with a higher computed priority overwrites a hand-set value, and so does a change to the feed's Queue priority.

Changing a feed's queue priority restamps every episode of that feed still pending with the new base priority. API: `queuePriority` on `PATCH /api/v1/feeds/{slug}` (`high`, `normal`, or `low`). The boost sizes are `queueManualBoost`, `queueFreshBoost`, and `queueBulkBoost` (0-100), and the toggle is `processNewEpisodesFirst`, all on `PUT /api/v1/settings`.

<a id="processing-order"></a>Within one feed and one priority, you can choose the run order (**Processing order** in Queue control and in Feed Settings):

- `As queued` keeps queue order. `Oldest first` and `Newest first` follow the publish date; episodes without one go last.
- The feed's episodes retain the same places in the queue; the order determines only which takes each place. Other feeds are not moved, and priorities still come first.
- Set the global choice (Default: `As queued`) under Queue control on the Queue page and override it per feed. A change applies to episodes already waiting.
- While some episodes are held (a rate limit or the processing schedule), the first row of the Processing Queue list may not be the next one processed.
- API: `queueOrder` (`queued`, `oldest_first`, or `newest_first`) on `PUT /api/v1/settings/ad-detection`, and `queueOrder` (same values, or `null` to follow the default) on `PATCH /api/v1/feeds/{slug}`.

### Title blacklist

Each feed can list glob patterns under **Episode filters > Skip episodes by title** on its detail page. An episode whose title matches any pattern is skipped: never queued for automatic processing, and not detected or cut by just-in-time processing (playing it) either.

Matching is against the entire title, case-insensitive. `*` is a wildcard; a pattern without one must match the entire title, so a substring match requires `*` on both sides. For example, `Bonus Episode *` skips any title starting with "Bonus Episode", and `*live show*` skips any title containing "live show".

The shared **Skipped episodes** choice applies to title, description, and duration filters. **Keep in feed with original audio** (Default) serves the episode unmodified. **Hide from feed** removes it from served RSS. Either way, a manual reprocess overrides the blacklist.

API: `titleSkipPatterns` (array of strings, max 50 patterns, 200 characters each) and `titleSkipAction` (`serve_original` or `hide`) on `PATCH /api/v1/feeds/{slug}`.

### Only include episodes by title

To keep only some episodes rather than growing a skip list, add glob patterns under **Episode filters > Only include episodes by title**. When the list is not empty, an episode whose title matches none of the patterns is skipped as if it matched a skip pattern. The **Skipped episodes** choice and manual reprocess override apply the same way. Skip patterns still apply on top, so a title matching both lists is skipped. An empty list changes nothing; an episode with no title is skipped when the list is set. Matching rules are the same as the title blacklist.

API: `titleIncludePatterns` (array of strings, max 50 patterns, 200 characters each) on `PATCH /api/v1/feeds/{slug}`. The `titleSkipped` flag on episodes is true when either title rule filters the episode.

### Skip episodes by description

Add glob patterns under **Episode filters > Skip episodes by description** for phrases absent from the title, such as *This is a preview*. Matches skip automatic and just-in-time processing, as title matches do.

Matching is against the description's plain text (HTML tags removed) as a single string, case-insensitive. `*` is a wildcard, so a phrase requires `*` on both sides, for example, `*This is a preview. To hear the entire episode*`.

API: `descriptionSkipPatterns` (array of strings, max 50 patterns, 200 characters each) on `PATCH /api/v1/feeds/{slug}`; `titleSkipAction` governs served-RSS visibility for all three filters. The episode list shows a Filtered chip on matched episodes.

To list matched episodes, choose **Filtered** in the status filter on the feed's Episodes list.

### Chapter trim

Some shows publish an episode whose second half is a re-run, with the cut point in the description as a timestamp line such as `(31:26) - Throwback ...`. Under **Chapter trim** (alongside Chapters in the feed's settings), enter a chapter title pattern. It matches the entire title, case-insensitive, and `*` is a wildcard, for example, `*Throwback*`. Then choose **Cut to the end of the episode** or **Cut until the next chapter**.

When a timestamp line in the description matches, that span becomes an Outro marker with the stage badge Description chapter. It is cut regardless of detection confidence or duration, is not sent to the reviewer, and is re-applied on every process, re-detect, and recut. The feed's segment action for Outro still determines the result: remove cuts it; mark or keep leaves it in the audio. A span that ends within 1 s of the episode end is treated as cut to the end.

User corrections take precedence: a keep range or a Not ad on an overlapping marker can carve the trimmed span. With the Outro action set to keep or mark, the span is not cut. Matching reads the upstream description, not the served one with MinusPod's chapter list appended.

The pattern also matches the episode's chapters, whether the feed publishes them or MinusPod generates them.

- Chapters built from the description's own timestamp lines (see Show-notes chapters below) are omitted, since the description match already covers them. Chapters the LLM adds alongside them still count.
- `Cut until the next chapter` cuts every matching chapter, each ending at the next chapter start (touching spans merge); the last chapter runs to the end of the episode. `Cut to the end of the episode` starts at the first match only.
- Generated chapters exist only after a run. When chapters match, the run adds a marker for each span no marker already covers and recuts once. This requires the retained original; without it, no recut is queued. A recut never triggers another.
- The marker's reason reads `Chapter: <title>`. On a subsequent recut, each chapter-derived marker remains while the pattern still matches its title. Changing the mode re-ends it: to the episode end, or the stored span for the next-chapter mode.
- The automatic trim runs only when chapters are enabled for the feed (mode not off). The manual Regenerate Chapters action does not queue a trim.

Timestamp lines accepted at the start of a line: `(mm:ss)`, `(h:mm:ss)`, `mm:ss -`, `[mm:ss]`.

**Skip transcription when a chapter matches.** With a pattern set on a feed in Standard or Keep content mode, enable **Skip transcription** in this section. After the download, the publisher chapters (embedded ID3, else the linked Podcasting 2.0 JSON) are checked against the pattern. An episode that matches is cut by the rule alone, with no transcription and no ad detection.

- Ads not marked as chapters remain in, and the episode has no transcript.
- The trim is applied in the single render, so no recut is needed and the retained original is not required.
- The check runs whatever the chapters mode is.
- An episode with no publisher chapters, a failed chapter fetch, or no title match is processed normally. So is an episode that already has a saved transcript, because the check runs only when a transcript would otherwise be created.
- A feed in Skip detection mode still applies its Chapter trim rule: the episode is transcribed, no ad detection runs, and the matching chapters are cut.

API: `descriptionTrimPattern` (string up to 200 characters, or null) and `descriptionTrimMode` (`to_end` or `to_next`) on `PATCH /api/v1/feeds/{slug}`. `skipTranscription` is accepted in Cue-only mode, or in Standard or Keep content mode when a pattern is set; otherwise the PATCH returns 400.

### Chapter notes

Under **Chapters > Chapter notes**, enter up to 1000 characters. They are sent with every chapter request for the feed as a final `Feed notes:` paragraph. For example: Always make the listener donation and producer thank-you segment its own chapter titled Donations. Pair it with a trim pattern such as `Donations` to cut that segment automatically.

API: `chapterNotes` (string up to 1000 characters, or null) on `PATCH /api/v1/feeds/{slug}`.

### Show-notes chapters

When MinusPod generates chapters, the chapters LLM looks for start times in the description. Any parts it finds become the chapters, with short titles from the notes' own wording (see [How It Works](how-it-works.md#chapter-generation)). With no LLM, or when its call fails, pattern rules still read a list with one time at the start of each line. Disable **Chapters > Chapters from show notes** (Default: on) for a feed whose timestamp lines are not a topic list. Its chapters then come from LLM topic detection, which still receives the listed times as hints.

API: `showNotesChapters` (boolean) on `PATCH /api/v1/feeds/{slug}`.

### Chapter density

The four fields under **Chapter density** in Settings > Output > Transcripts and chapters set how finely generated chapters split an episode:

- **Target chapter length (seconds)** - 120 to 3600 (Default: 600).
- **Transcript window (seconds)** - 600 to 10800 (Default: 2700). One LLM call per window.
- **Maximum chapters** - 1 to 200 (Default: 40).
- **Shortest chapter (seconds)** - 30 to 900 (Default: 180). Shorter chapters merge into the previous chapter.

**Save chapter density** applies it from the next episode.

API: `chapterTargetSeconds`, `chapterWindowSeconds`, `chapterMaxBoundaries`, and `chapterMinDurationSeconds` on `PUT /api/v1/settings/ad-detection`. The target may not exceed the window, and the shortest chapter may not exceed the target.

### Episode duration filters

The feed's **Episode filters** section has optional **Minimum (minutes)** and **Maximum (minutes)** fields. Leave either blank for no limit, then choose **Save duration limits**.

Limits include their endpoints and use the publisher's RSS duration, before any download or ad removal. Episodes with missing, invalid, or zero duration remain eligible. The minimum cannot exceed the maximum.

An episode outside the range skips automatic and just-in-time processing. **Skipped episodes** decide whether they remain in the served feed with original audio or are hidden. Manual reprocessing overrides duration, title, and description filters. Local feeds ignore these upstream filters. On YouTube feeds, videos of 180 seconds or less (Shorts) are skipped before these filters apply; see [YouTube Feeds](youtube-feeds.md#shorts-and-duration-filters).

API: `minDurationSeconds` and `maxDurationSeconds` on `PATCH /api/v1/feeds/{slug}` accept finite, nonnegative numbers in seconds. Null clears a limit; omitted fields retain their saved values. Configuration Import / Export preserves both.

### Recents feed

One optional combined feed at `/recents` includes every episode processed on this instance whose publish date is on or after the day the feed was created. It spans all subscribed and local feeds. Subscribe once, and podcasts you add later appear without another OPML import.

- Create it from Add Feed (the option disappears once it exists). Rename it, set a description, and replace its artwork (the MinusPod icon by default) from its feed page.
- Each item points to its source feed's audio, transcript, and chapters; nothing is copied.
- Episodes published before the feed existed remain excluded even when reprocessed.
- The modified OPML export lists it alongside your other feeds; the original export omits it, since it has no upstream URL.

### YouTube

Settings > YouTube configures [YouTube feeds](youtube-feeds.md). The feature is disabled until **Enable YouTube feeds** is on.

| Setting (API field) | Default | Range | What it does |
|---|---|---|---|
| Enable YouTube feeds (`enabled`) | off | on or off | Master switch for lookup, listing, and the SponsorBlock watcher |
| YouTube Data API key (`apiKey`) | none | string | Optional. Write-only; the API returns `apiKeyConfigured` |
| Processing delay (`processDelayMinutes`) | 60 | 0 to 1440 minutes | Wait after the video's publish time before the first SponsorBlock check |
| SponsorBlock probe attempts (`sbProbeAttempts`) | 6 | 0 to 48 | Lookups before the fallback or watch window |
| Probe interval (`sbProbeIntervalMinutes`) | 30 | 5 to 1440 minutes | Gap between probes |
| Watch interval (`sbWatchIntervalHours`) | 6 | 1 to 48 hours | Gap between checks in the watch window |
| Watch ceiling (`sbWatchMaxDays`) | 7 | 1 to 60 days | Days after publish before the watch ends |
| LLM fallback (`llmFallback`) | on | on or off | Run the LLM pipeline when no marks appear |
| Run the LLM pipeline when the watch ceiling passes (`ceilingLlmFallback`) | on | on or off | Off serves an episode with no marks as published once the watch ceiling passes. No effect when `llmFallback` is on |
| Use YouTube captions as the transcript (`captionsAsTranscript`) | on | on or off | Skip Whisper when captions exist |
| Hide private and deleted episodes (`hidePrivate`) | on | on or off | Skip playlist entries the listing cannot see; disable when the cookies account can watch them |
| Transcribe when captions are missing (`transcribeFallback`) | off | on or off | Run the configured transcriber for videos with no captions; off keeps such videos on SponsorBlock marks only |
| Update yt-dlp daily (`ytdlpAutoUpdate`) | on | on or off | Daily self-update of the data-volume copy |
| Allow SponsorBlock votes (`sbVoteEnabled`) | off | on or off | Lets you vote on SponsorBlock segments, and upvotes them when you thumbs-up an episode or confirm a segment. Votes are sent to the SponsorBlock server with your SponsorBlock user ID. See [YouTube Feeds](youtube-feeds.md) |
| Re-check SponsorBlock after the first cut (`sbRecheckEnabled`) | on | on or off | Looks up a cut episode again at the watch interval until the watch ceiling, and recuts it from the retained original when SponsorBlock lists a segment it has not seen |
| Cut known ads while waiting for SponsorBlock (`earlyPatternPass`) | on | on or off | At the first SponsorBlock check with no marks, cuts a new episode with saved audio fingerprints and text patterns only and publishes it, then continues to wait for marks. Global only; when disabled, nothing is processed until marks appear or the LLM fallback runs |
| Proxy URL (`proxyUrl`) | empty | up to 500 characters, http, https, socks4, socks5, or socks5h | Routes yt-dlp and YouTube Data API requests through a proxy |
| Extra yt-dlp arguments (`ytdlpExtraArgs`) | empty | up to 1000 characters | Added before MinusPod's options on every yt-dlp call; unsafe options are rejected |

A YouTube feed can override the delay, probe attempts, probe interval, LLM fallback, watch ceiling LLM run, captions, private-video hiding, transcription fallback, and Shorts settings. It also adds a pass 1 detection switch. The switch runs the LLM detector in addition to SponsorBlock and cuts both sets of segments.

- Null inherits the global value; 0 is a real value. The watch interval and ceiling are global only.
- Learned patterns run on every YouTube episode and learn from the SponsorBlock marks. Reprocess with AI and Re-detect ads force the LLM for that run.
- API: `GET` and `PUT /api/v1/settings/youtube`. `POST /api/v1/settings/youtube/reset` restores the settings in this table; see [YouTube Feeds](youtube-feeds.md#yt-dlp) for what it retains.
- Per-feed fields on `PATCH /api/v1/feeds/{slug}` are listed in [YouTube Feeds](youtube-feeds.md#per-feed-overrides).

### Streaming JIT

With streaming enabled, a request for an unprocessed episode receives cut audio as it becomes ready. Without streaming, it receives an HTTP 503. See [How it works > Streaming JIT](how-it-works.md#streaming-jit). The streamed file is a preview: when the stream ends, the episode goes through the normal queue, and that run publishes the processed audio.

The settings are under Settings > Streaming. Each reads its environment variable as the default until a value is saved.

| Setting (API field) | Environment variable | Range | Default |
|---------------------|----------------------|-------|---------|
| Stream unprocessed episodes (`streamJitEnabled`) | `STREAM_JIT_ENABLED` | `true` or `false` | `false` |
| Full process after a stream (`streamFollowupEnabled`) | `STREAM_FOLLOWUP_ENABLED` | `true` or `false`; `false` keeps the streamed audio and skips the normal run | `true` |
| Concurrent streams (`streamSlots`) | `STREAM_SLOTS` | 0 to 8; 0 disables streaming | `1` |
| Listeners per worker (`streamHoldsPerWorker`) | `STREAM_HOLDS_PER_WORKER` | 1 to 64 | `4` |
| Stream bitrate (`streamBitrate`) | `STREAM_BITRATE` | `auto` (shown as Match output setting), `64k`, `96k`, `128k` | `auto` |
| First chunk length, seconds (`streamFirstChunkSeconds`) | `STREAM_FIRST_CHUNK_SECONDS` | 0 to 600; 0 uses the chunk length; other values are held to 10 seconds up to the chunk length | `30` |
| Chunk length, seconds (`streamChunkSeconds`) | `STREAM_CHUNK_SECONDS` | 60 to 600 | `60` |
| Show the stream player on the episode page (`episodeStreamPlayerEnabled`) | none | on or off | off |

- Match output setting uses the Audio bitrate from the Output settings. A fixed bitrate is lowered when the episode's declared file size cannot hold it.
- Lookahead is the smaller of 60 seconds and a third of the chunk length.
- Each feed can override the switch under Feed Settings > Streaming (inherit, on, or off); API field `streamJitOverride` on `PATCH /api/v1/feeds/{slug}`. The **Full process** row below it overrides **Full process after a stream** (`streamFollowupOverride`). The other settings are global.
- With **Full process after a stream** off, a stream that finishes, or that stops because its listeners left, retains the preview as the episode and queues no normal run. A preview that stopped early resumes when a listener returns, and receives a normal run if it can no longer resume, for example, after streaming is disabled. A stream that fails, or whose audio does not fit the declared size, still receives the normal run. Processing the episode by hand still replaces the preview. Re-enabling the setting does not queue previews already retained.
- Streams run in a separate lane. The processing schedule does not hold them; pausing processing blocks new ones. A request that finds no free slot receives the normal 503, and the episode is queued as usual.
- An episode on a YouTube feed, a pass-through episode, a Culvert relay request, and an episode the feed filters skip are not streamed.

Operator notes:

- Podcast apps that download episodes in the background may retain the streamed preview until they fetch the episode again after the normal run. With **Full process after a stream** off, the preview is the final audio.
- A held stream uses one web worker thread for as long as the app is connected. A worker holds at most 4 stream connections by default (Listeners per worker), and a request beyond that receives an HTTP 503 with `Retry-After`. A value below `GUNICORN_THREADS` (default 8) keeps the UI and API responsive.
- Behind a reverse proxy, disable response buffering for the audio routes and raise the read and idle timeouts. The response remains open between chunks, so a proxy that buffers it or times it out cuts the stream off. On nginx, that is `proxy_buffering off` and `proxy_read_timeout` (and `proxy_send_timeout`); Apache's equivalent is `proxy_io_timeout`.
- A stream that fails after the response has started drops the connection, so the app sees an incomplete download.
- The preview and the normal run both transcribe the episode and call the LLM. With **Full process after a stream** off, only the preview does.

### Per-feed retention

Global retention is in Settings > Data and security > Storage and retention and applies to every feed. A feed can override it with the **Retention** control on its settings page:

- **Use global** (Default) follows the global window.
- **Keep for N days** sets a window for this feed alone. For example, set it short for a daily news show you never revisit, or long for a show you catch up on slowly.
- **Archive, never delete** retains every processed episode indefinitely. Use it for shows that have stopped publishing, where a swept episode is gone for good because the publisher's feed no longer includes it.

An archived feed is also skipped by **Reset all episodes** in Settings, which otherwise overrides the global retention window. A feed that inherits a globally disabled retention is still wiped by that action. An episode reset this way shows an "Audio removed" chip and is processed again when a podcast app requests it.

Archive retains the pre-cut original audio as well as the cut version. To archive a show without the uncut copies, set **Original audio** to "Discard the uncut copy" on the same page.

**Original audio** overrides the global "Keep original audio" toggle for one feed: inherit, keep, or discard. Review mode in the ad editor plays the pre-cut audio, so discarding it disables that button for episodes processed afterward. It roughly halves what the feed stores. The change applies to the next episode processed and does not delete originals already on disk.

API: `retentionDaysOverride` (integer, `null` to inherit, `0` to archive, 1 to 3650 for a day count) and `keepOriginalAudioOverride` (boolean or `null` to inherit) on `PATCH /api/v1/feeds/{slug}`.

### Unfetched-episode retention

A podcast app that is offline for a while can come back to find episodes already deleted by retention. Settings > Data and security > Storage and retention > **Keep never-downloaded episodes for** (Default: 0, off) retains a processed episode that no client has downloaded for that many days after processing. This replaces the normal window. It applies only when longer than the feed's window (global retention or the feed's own override), so it never makes anything expire sooner. Archived feeds, local feeds, and a globally disabled retention are not swept at all.

**Keep after first download for** (Default: 3 days) retains a downloaded episode at least that long after its first download, so an app whose download failed partway can retry. After that, the normal window applies. If the normal window has already passed, the episode is swept on the next cleanup.

A download is the first `GET` that serves the episode's processed audio.

- Not counted: a `HEAD`, a same-origin request from the web UI's player, a redirect to the original audio, and a "still processing" response.
- When retention resets an episode to Discovered, or a reprocess, recut, or regeneration produces new processed audio, its download time is cleared, and the copy starts fresh. A reset episode shows an "Audio removed" chip and is processed again when a podcast app requests it.
- Episodes retained this way still drop their pre-cut original on the **Retain original audio** schedule. Failed episodes are not retained longer.

On upgrade, each processed episode's first download is filled in from [download history](download-history.md) where a record exists. An episode with no record counts as never downloaded. That includes episodes downloaded before download history existed, while it was disabled, or longer ago than it retains rows (Default: 90 days).

API: `unfetchedRetentionDays` (0 to 3650) and `fetchedRetentionGraceDays` (0 to 365) on `GET`/`PUT /api/v1/settings/retention`.

### Blocked user agents for just-in-time processing

Settings > Data and security > Security has an **Agents that skip processing** list (Default: empty). If a listed User-Agent requests an episode MinusPod has not yet processed, MinusPod responds with 302 to the original audio URL. It does not queue a transcription and ad-detection run. Already-processed episodes are unaffected and serve the cut version to every client.

Matching is case-insensitive, and a bare pattern matches anywhere in the agent string. Start a pattern with `^` to anchor it to the beginning, which short strings like `atc/` require so they cannot match mid-string in an unrelated agent. Each entry is limited to 200 characters; blank entries are dropped on save. The [opawg/user-agents](https://github.com/opawg/user-agents) registry lists the real strings crawlers and podcast apps send.

API: `jitBlockedUserAgents` (array of strings) on `PUT /api/v1/settings/ad-detection`.

### Local upload size limit

Caps the size of a single local-feed upload request (a single episode or a batch of staged import files). Set it in Settings > Output > Audio > Max upload size, or with `localUploadMaxMb` on `PUT /api/v1/settings/ad-detection`. Range 1 to 4096 MB (Default: 1024 MB). A reverse proxy or Cloudflare in front of the server may cap uploads lower; see [Upload size behind a proxy](DEPLOYMENT.md#upload-size-behind-a-proxy).

### Dormant feeds

Settings > Global defaults > **Pause auto-process for unrequested feeds** stops spending transcription and LLM money on feeds nobody listens to. Set a number of days (Default: 0, off). A subscribed feed whose served RSS no client has fetched in that many days goes dormant, and new episodes found by a refresh are no longer queued. A feed never fetched counts from the day it was added.

A dormant feed:

- Still refreshes, at the adaptive maximum wait, so its episode list remains current.
- Still processes an episode on play or manual reprocess.
- Resumes auto-processing the next time a podcast app fetches the feed. The next refresh then queues any unprocessed episode still inside the auto-process window.
- Is never paused when Auto-Process is set to Enabled in Feed Settings. Local feeds and the recents feed are never dormant.

Only GET requests that pass feed authentication count; a HEAD request and the web UI's same-origin requests do not. A feed's fetch time is recorded at most once every 10 minutes. The feed list shows a Dormant label, and the feed page shows when the feed was last fetched.

With **Only expose processed episodes** on, a dormant feed's new episodes are excluded from the served RSS, so a podcast app cannot request them on demand. Episodes inside the auto-process window are queued once the feed is fetched again; older episodes must be processed by hand.

API: `dormantFeedDays` (integer, 0 to 3650) on `PUT /api/v1/settings/ad-detection`. `GET /api/v1/feeds` and `GET /api/v1/feeds/{slug}` return `dormant` and `lastFeedRequestAt` for each feed.

## When a settings change takes effect

A saved setting is written to the database immediately. A queued episode has no copy of your settings, so what matters is when a job reads each setting.

| Job | What it uses |
|---|---|
| Running now | Depends on the setting: read when the job starts, when a step starts, or on every use. The table below shows which. |
| Already queued | The values saved when it starts. Nothing is frozen at queue time except the priority numbers (see Queue and schedule below). If no provider routes could be worked out at job start (for example, no model is chosen yet), model settings are read live. |
| Added later | The values saved at the moment it starts. |

Reprocessing an episode queues a new job, so it also uses the values saved when it starts.

| Setting group | When it is read | Effect on a running job |
|---|---|---|
| AI provider, model per stage and endpoint (AI models, LLM provider) | Once, when the job starts. Covers detection, verification, chapters, and the ad reviewer. A job recovered after a restart retains the values it started with. | None. The next job uses the change. See "Switching the provider account" below for the exception. |
| API keys (LLM provider) | On every model request, within about 5 seconds of the save. | The next request uses the new key. |
| LLM tunables: temperature, max tokens, reasoning, request timeout, retries | On every model request, within about 5 seconds of the save. | Takes effect partway through a step. In one detection pass, windows already sent used the old value and later windows use the new one. |
| Detection window size, overlap, parallel windows | When a detection pass starts, within about 5 seconds of the save. | The current pass is unchanged. A pass that starts later reads them again. |
| Prompts (detection, verification, ad reviewer, chapters) | Detection and verification: when that pass starts. Ad reviewer: when each review run starts. Chapters: when chapters are generated. | The step already running retains its prompt. Steps that start later use the new prompt. |
| Transcription: backend, remote URL, key, model, language, chunk sizes, upload timeout, attempts | When transcription of the audio starts, then held for all of its chunks. | The transcription in progress is unchanged. Gap repair and the verification pass transcribe again and read them again. |
| Transcription: local model and compute type | Before each chunk of local transcription. | A change applies from the next chunk, which reloads the model. One transcript can mix two models. |
| Transcription: device, concurrent GPU decodes, Parakeet decode workers, Parakeet precision | When the next transcription starts. A device or precision change reloads the local models then. | A transcription in progress finishes on the device and limits it started with. |
| Transcription: tail re-run minimum and maximum | When the end of an episode is checked for an untranscribed tail, after the main transcription. | Applies if that check has not run yet. |
| Feed settings covering processing mode (pass-through, skip detection, cue only), skip second pass, hold for review, output audio overrides, description trim, and chapter overrides | Once, when the job starts. | None. |
| Feed settings: keep-content detection, language override | Keep-content: when detection starts. Language: when each transcription starts. | A keep-content change made during download or transcription applies. A change made after detection starts does not. |
| Aggressiveness (minimum cut confidence) | Once, when the job starts. | None. |
| Segment actions (global and per feed) | Once, just before detection. Detection, validation, review, and verification all use that copy. | A change made after that point waits for the next job. |
| Silence snap tunables | Once, when audio analysis runs. Later steps reuse that result. | A mid-job change does not reach later steps. |
| Detection rules and thresholds, global and per feed: max ad duration, splice check, opening exclusion, boundary and cue snapping | When each validation or snapping step runs. The verification pass builds its own. | Later steps use the new value, so the first pass and the verification pass can apply different rules. Unlike the feed settings above, these feed overrides are not held from job start. |
| Ad reviewer on or off | When each review run starts. | Applies to a run that has not started yet. |
| Output audio: bitrate, compression, MP3 stream copy | When cutting starts. | A change made during cutting waits for the next job. |
| Loudness normalization, global and per-feed override | Once, when cutting starts. It determines both stream copy and the normalize pass after verification. | None. The intensity preset is read again when the normalize pass runs. |
| Chapters on or off, chapter prompt, ad-chapter settings, segment actions as the chapter step uses them | When chapters are generated, at the end of the job. The chapter step reads segment actions again, so it can differ from the map the cuts used. | Applies if the job has not reached that step. The chapter model is fixed at job start. |
| Chapter tunables: target length, window, maximum boundaries, minimum duration | Once when chapter generation starts, within about 5 seconds of the save. | Applies if the job has not reached that step. |
| Chapter title language | When chapters are generated. It follows the feed's language override, else the Whisper language setting. | Can differ from the language the transcript was made in if that setting changed mid-job. |
| Learned and AdSieve patterns | Each match checks whether a pattern or sponsor changed and reloads the pattern list if so, so an edit, import, or sync applies to the next match. Audio fingerprinting on or off is checked on each use. | A pattern change applies to the next match in the job, which can fall in the verification pass. |
| Queue and schedule: pause, processing schedule | When a job is about to start. | None. A running job is not stopped by Pause or by the schedule window closing. |
| Queue and schedule: processing order | Each time the next episode is picked. | None on a running job. It reorders the queued episodes. |
| Queue and schedule: priority boosts, feed priority | Stamped on an episode when it is queued. Changing a feed's priority restamps that feed's waiting episodes, and the restamp drops any manual or bulk boost they had. | None. Boost changes apply to episodes queued afterward. |
| Queue and schedule: episodes at once (Whisper pool) | When a job is about to start, the queue re-reads it on every pass. Used only while the pool is on with a remote Whisper backend; otherwise, one episode runs at a time. A light-lane job (pass-through or recut) runs alongside it, one at a time. | None. Lowering the limit never stops a running job. |
| Whisper pool: max requests to backend | Re-read on every queue pass, and each transcription request checks the capacity set at the last refresh (a save, a job start, or the queue's pass). Only while the pool is on with a remote backend. | Changes how many requests the running job can have in flight. A request already in flight is not cut off. |
| Provider budgets | When the job reserves budget, just before its first model step. | A change made before that step applies. After it, the job retains its reservation. |
| Request and token caps | Before a job starts, and before every model request. | Applies to the running job's next request. |
| Processing timeouts (soft and hard) | Soft limit: whenever the status list is refreshed. Hard limit: at every cancel check of a running job. | The soft limit does not stop a running job. It logs a warning for a live run whose heartbeat is that old. It also clears the job from the status display if no worker owns it, and drops waiting entries older than the limit from the status list. The hard limit stops a running job, including one already running when you change it. The run fails at the next cancel check once it is older than the limit. See [Processing timeouts](transcription.md#processing-timeouts). |

### Switching the provider account

A job's account is its provider type plus its endpoint (base URL), never its key. Rotating a key within the same account does not affect jobs. See [Rotating or clearing a provider key](#rotating-or-clearing-a-provider-key).

- **Changing the endpoint** of a slot moves it to a different account.
  - A running job bound to the old account is rejected at its next model request, returns to the queue in its place, and starts again. A transcript it already saved is normally reused. A job that makes no further model request is not affected.
  - When running jobs would be left on the old account, the settings page lists them (podcast, episode, state, provider) and offers Requeue jobs (Default) or Cancel jobs. The list covers every provider type that reads the changed endpoint, so a sibling type (for example, Ollama and OpenAI Compatible share one base URL) is listed as well.
  - Save Changes applies your choice when the save commits. Requeue does not stop the job right away; Cancel asks it to stop immediately.
  - Only running jobs bound to the old account are listed and acted on. Queued jobs hold no account and need nothing. Cancel applies only to the jobs the page listed; a job that started after the list was shown is requeued.
  - The page shows no choice when no running job would be left on the old account. After the save, it shows how many jobs were canceled or requeued.
  - Without a choice, such as an API save that omits `affectedRunsAction`, jobs are requeued.
- **Choosing a different primary provider** does not move a running job. It retains the provider it started with, and the next job uses the new one. The settings page asks nothing in that case.
- **Choosing a different secondary provider** affects only jobs whose stages use that slot. A job that never calls it again continues to run.

A standby provider can also take over partway through a job when failover activates. That is not a settings change; see [Failover](failover.md#what-happens-mid-run).

### Several workers

MinusPod runs several worker processes. Each retains its own copy of provider settings, LLM tunables, timeouts, and retries for 5 seconds. Allow about 5 seconds for the worker running your job to see a change.

- Provider settings: the worker that handled the save sees the change immediately; the others within about 5 seconds.
- LLM tunables and chapter tunables are not refreshed on save, so every worker, including the one that handled it, can lag by up to 5 seconds.
- Processing timeouts and Whisper pool settings: immediately in the saving worker, within about 5 seconds in the others.
- Settings read straight from the database (the pattern list, queue order, feed settings) have no copy and apply at the next read.
- The download User-Agent retains a 30-second copy.

### Environment variables

An environment variable is read at app start, so after changing one, run `docker compose up -d`, because `docker compose restart` retains the old values. For the per-stage LLM controls, it sets only the default: a value saved in Settings takes precedence; see [Environment variables](environment-variables.md#llm-stage-tunables). `WHISPER_DEVICE` has no stored setting, so it changes only when the container is recreated with `docker compose up -d`.

### Changing settings safely

- To change a setting for every stage of one episode, use Queue control to pause the queue, let the running job finish, save the change, then resume. Pause stops new jobs from starting and does not interrupt a running one.
- Avoid changing Transcription or detection thresholds while a job runs. Several are read twice per episode (first pass and verification), so a mid-job change can give one episode a transcript or cut rules from two configurations.

## Output audio

Settings > Output > Audio has independent **Replacement sound** (Default: on) and **MP3 stream copy** (Default: off) choices. Feed Settings > Served feed and storage can override either or inherit it. Turning replacement sound off omits the clip even when a cut falls back to re-encoding. Explicit Beep actions still use the replacement clip.

Stream copy tries compatible, unprotected MPEG-1 Layer III MP3 cuts, preserving source-coded audio outside splice transitions.

- When replacement sound is on, its clip is encoded to match the source.
- The copy path repairs frame packing around joins and validates the output before publishing.
- Ordinary cut edges snap to the nearest MP3 frame. An edge that is word-timed, quote-aligned, reviewer-locked, confirmed, or would move into kept or held audio snaps inward instead, so kept audio is never shortened and at most one frame of the ad remains.
- Cuts at the start or end of the file are copied as well. Chapters and transcript timing use the actual cuts and the encoded replacement duration.
- Validation uses temporary decoded-audio files, limited to 4 GiB each, and checks free disk space.
- Unsupported headers or gapless tags, protected boundaries, and failed resource checks fall back to re-encoding.

Leveling, Beep actions, unsupported audio, unsafe joins, or failed validation use the existing encoder. Output Bitrate applies to that re-encoded output. Bitrate and leveling remain configurable with stream copy enabled.

API: `audioReplacementSoundEnabled` and `audioMp3StreamCopyEnabled` on `PUT /api/v1/settings/ad-detection`; null resets the global choice to its default. `audioReplacementSoundOverride` and `audioMp3StreamCopyOverride` accept true, false, or null (inherit) on `PATCH /api/v1/feeds/{slug}`. These settings are stored in the database, without environment variables.

## Experiments

The Experiments group under Settings > Detection contains opt-in features still being evaluated. All are disabled (Default: off). Enabling one does not change existing processed episodes; it applies to subsequent runs.

### Ad Addressing Mode

Settings > Detection > Ad addressing mode has a select, marked experimental:

- **Timestamps** (Default): the model gives a start and end time for each ad.
- **Segment IDs**: the model names numbered transcript lines, and MinusPod maps them back to the exact Whisper times.
- **Random**: draws one of the two per detection run (and again for the verification pass), so production traffic accumulates an unbiased comparison.

The Stats page, under Addressing modes, shows runs, windows judged, and compliance percentage per mode, which is how often each mode's LLM contract is honored. Random-mode runs count toward whichever mode was drawn for that pass.

Each LLM-detected marker records its detection mode (`addressing_mode`) and the model's bounds before snapping (`llm_start`, `llm_end`). The Ad Reviewer log and corrections include the mode. Two API-only stats blocks use them (the Stats page does not chart them):

- `GET /api/v1/stats/reviewer` returns `byMode` with reviews, verdict counts, and mean boundary shift per mode.
- `GET /api/v1/stats/addressing` returns `byMode` with the held, approved, and rejected rates of corrections and `avgSnapDistance`. That is the mean number of seconds between the model's raw start and end and the stored marker (both edges added, every correction stage included). It covers the 2000 most recent episodes processed in the last 90 days.

Markers and log rows recorded before 2.100.13 have no mode and are excluded.

API: `PUT /api/v1/settings/ad-detection` with `adAddressingMode` (`timestamps`, `segment_ids`, or `random`).

The Stats page also compares ad yield per mode: ads proposed, ads that survived into the pipeline, and why the rest were dropped. The "invalid ref" drop exists only for segment IDs: a made-up segment ID is caught and dropped. A made-up timestamp passes and must be caught by subsequent validation, if at all. Runs before yield tracking (2.92.0) have no yield data, so the yield sample can lag the compliance sample.

### Prompt placeholders

Detection, verification, and reviewer prompts use explicit placeholder substitution. Available placeholders:

- `{sponsor_database}` - replaced at runtime with the dynamic sponsor list (it grows as sponsors are detected). Available in the system, verification, review, and resurrect prompts. If you remove it from a customized prompt, no sponsor list is injected on that prompt.
- `{max_boundary_shift_seconds}` - review prompt only. Replaced with the current `Max boundary shift` setting. The cap is enforced whether or not the placeholder is in the prompt.
- `{override}` - replaced with that pass's override text (see below). If a customized prompt omits it, the override is appended instead.

### Per-pass prompt overrides

Each pass (first, verification, reviewer, resurrect) has an optional **Override** field in Settings (Default: empty). Its text is appended to that pass's prompt at run time, so you can add a tweak (e.g., "keep this show's news roundup") without editing the built-in prompt. To place it elsewhere, add `{override}` to a customized prompt. An empty override changes nothing.

### Per-feed detection notes

The global overrides apply to every feed. For one show, use **Detection notes** on the feed's settings page (up to 1000 characters). The text goes to the detector, the verification pass, and the reviewer in its own prompt section, separate from the podcast description. It is written as instructions for that show: how its intro is structured, how host-read ads usually start, a recurring segment to keep. API: `detectionNotes` on `PATCH /api/v1/feeds/{slug}`.

### Audio Cue Detection

Audio cue detection (Default: off) snaps ad cuts to a show's recurring chime or stinger. Setup, cue types, the find-audio-cues scan, and every tuning control are in [Audio Cue Detection](audio-cues.md).

## Pattern Cleanup

Pattern Cleanup (Default: off) runs an LLM review of your learned ad patterns on a schedule. It suggests trims, splits, sponsor renames, and retirements for patterns that contain extra show content or have stopped matching. Nothing it suggests changes a pattern until you approve it on the Patterns page, unless the automatic option below is enabled.

- Choose its provider, model, UTC cron schedule, model-review batch size, and unused-days threshold under Settings > Detection > Pattern cleanup. Run now also works with scheduling disabled.
- **Fix new patterns automatically** reviews each new pattern after the episode that taught it and applies a split or a text-only trim without approval. See [Fix new patterns automatically](pattern-cleanup.md#fix-new-patterns-automatically).
- Statistics checks can flag new false positives without repeating model reviews.

Full documentation, including force recheck, approve, reject, and undo, and the API: [Pattern Cleanup](pattern-cleanup.md).

## Reprocessing

Reprocessing re-runs detection without re-fetching the episode from the source feed. The episode menu offers four modes; the bulk feed actions offer the same set except Recut Audio:

- **Reprocess** (Default) - uses the learned pattern database plus the LLM. Fastest for routine re-detection.
- **Full Analysis** - skips the pattern database for a fresh LLM-only pass. On a YouTube feed with an LLM configured, it is titled **Reprocess with AI** and runs AI detection once even when SponsorBlock marks exist; the marks are still cut. A Full Analysis that you start yourself always transcribes the audio, even when YouTube captions or a publisher transcript exist; automatic reruns still use them.
- **Recut Audio** - re-cuts the retained original from the episode's current ad list and re-times the saved transcript, with no re-transcription or LLM call. Use it after editing ads by hand. Chapter topics are not regenerated. The MP3 and chapter JSON remain in sync when their timestamps are remapped.
- **Re-detect Ads** - reruns detection and re-cuts using the saved transcript, skipping transcription, which dominates processing time on local hardware. Use it to iterate on detection settings or models without paying for transcription each time. Requires an existing transcript; episodes without one are skipped. It is also offered for failed episodes that still have a transcript. Not available (409) on a feed set to Pass-through, skip ad detection, or `cue_only` mode, which have no detection LLM call to rerun. **Recut Audio** is the equivalent after editing ad markers by hand.

<a id="community-patterns-optional"></a>
## AdSieve (Beta)

AdSieve patterns describe recognized ad reads (sponsor scripts, host-read pre-rolls, etc.) so an instance can skip LLM detection for ads already identified. They come from AdSieve, a shared server. [AdSieve (Beta)](adsieve.md) explains consent, what is sent, voting, submitting, and the send queue.

On first load, the app prompts you to choose Receive patterns, Receive and contribute, or Neither. Nothing is sent before you answer. You can change the choice here at any time.

### What you control

- **Consent** - Receive patterns downloads AdSieve patterns. Receive and contribute also lets the instance vote and submit your own patterns, and creates an instance ID. Neither stops new requests and retains the patterns you have; a request already in progress may finish.
- **Server URL** - the AdSieve server; the public server (Default). It must be HTTPS, except for localhost and loopback addresses. Changing it downloads the patterns again, and changing the host discards unsent votes and submissions. API tokens cannot change it.
- **Sync** - Daily (Default) or Weekly, at a random time chosen once for this instance. **Sync now** starts a sync immediately, limited to 6 per hour. A failed sync is retried after one hour at the earliest, with delays that increase up to the sync interval; see [AdSieve (Beta)](adsieve.md#receiving-patterns).
- **Health check** - While the System health panel is open and the last check is more than 5 minutes old, the AdSieve row sends one request to the server's `/health/ready`. That request also queries the server's database. It sends at most one request every 5 minutes per worker process. The status read waits at most 5 seconds; a slower check finishes in the background and shows on the next read. The request has one 4-second limit covering connecting, headers, and body. The hourly contract check never marks the server reachable. Nothing is sent while the panel is closed, before you choose Receive patterns or Receive and contribute, or during a rate limit.
- **What to sync** - category changes take effect at the next sync. Unchecked categories are disabled without deleting their patterns; checking them again restores them.
- **Instance ID** - shown on demand, copied to another instance, or replaced by pasting one. Only a signed-in session can read or set it.
- **Per-pattern protection** - pin an AdSieve pattern with **Protect from sync** to block updates or deletion by a sync. Splitting an AdSieve pattern retains the pieces as AdSieve patterns and protects them and the original from sync.
- **Use AdSieve patterns to find ads** (Default: on) - a switch in the AdSieve section. Off excludes AdSieve patterns from text matching, audio matching, and the known-sponsor hint. They remain on this instance, listed on the Patterns page with a "Not used" label. It takes effect on the next episode. A pattern you protected from sync is your own copy and continues to match.
- **Sync history** - before a change to AdSieve patterns, MinusPod saves a copy. Under Sync history, the latest copies are listed, each with a Restore button. A copy from a different AdSieve server than the configured one is rejected on restore. **Copies to keep** sets how many are retained (1 to 3, Default: 3); lowering it immediately deletes the extra oldest copies.
- **Remove all at once** - "Remove all AdSieve patterns" in Settings wipes every AdSieve pattern (including any marked Protect from sync) and the saved sync history. A restore therefore cannot bring them back. While receiving is on, the patterns download again at the next sync.

### Settings and environment variables

AdSieve has no environment variables. Every setting is stored in the database and is changed in Settings, AdSieve, or through `PUT /api/v1/settings/community-sync`. A configuration export includes them but omits the consent, instance ID, and sync state, which belong to this instance.

| Setting | API field | Default |
|---|---|---|
| Consent | `consent` (`neither`, `receive`, `contribute`) | Unset until you answer the prompt |
| Server URL | `serverUrl` | The public AdSieve server |
| Sync | `frequency` (`daily`, `weekly`) | `daily` |
| What to sync | `categories` | Every segment category |
| Use AdSieve patterns to find ads | `communityPatternsMatchingEnabled` | On |
| Copies to keep | `communitySnapshotsKeep` (1 to 3) | 3 |

### Your own patterns are never touched by sync

A sync can change only patterns whose source is AdSieve. The database rejects any sync write to a local, imported, or SponsorBlock pattern, so a bug or bad server response cannot edit or delete your own patterns. Your own patterns and AdSieve patterns are also never merged. Deduplication, promotion, merge suggestions, learning, and file import keep them apart, and the merge API returns 409 for a mixed request.

Restoring a copy restores the AdSieve patterns as they were, with the same IDs; each receives its audio fingerprint and match history as saved. If an old ID has been taken, the pattern receives a new ID, and its corrections follow it. Your protect flags, match counts, and manual on/off choices remain as they are. A pattern's sync being turned on or off returns to its saved state. Local patterns are not touched.

### What the readiness check looks at

Check readiness is read-only: it sends nothing and produces no file. It runs from the Share button (Share to AdSieve) in the Patterns page header, from the Export dialog, and for one pattern from the Share tab. With Receive and contribute, Submit to AdSieve then opens the review step; see [AdSieve (Beta)](adsieve.md#submitting-your-own-patterns). For each pattern, the app:

- Checks the text, language, category, and sponsor against the quality rules.
- Checks the sponsor name and aliases against the name rules.
- Warns about a sponsor not in the built-in sponsor list. The warning stops once AdSieve has accepted a pattern from this instance for that sponsor, or when the last synced AdSieve list has it (by name or alias, ignoring case).
- Suggests the AdSieve spelling for a sponsor on that list under another spelling (warning code `sponsor_spelling`). A new sponsor close to a listed name receives a `suggestion` on its `new_sponsor` warning. See [AdSieve (Beta)](adsieve.md#the-network-sponsor-list-and-totals).
- Reports the pattern as ready, ready with warnings, or rejected with the reasons.

Disabled patterns, patterns with no match within the Pattern Cleanup unused-days setting, and patterns waiting for their automatic cleanup review are omitted; the result shows how many and why. Your local patterns are never changed.

### Splice check

The global toggle **Hold long cuts without splice evidence** (Default: on) is in Settings > Detection > Ad detection. It holds a cut of 60 seconds or more for review unless the audio contains evidence of an insertion point near its edges. The rule applies only once the feed's splice calibration reads calibrated, after five episodes of history. See [How It Works > Held for Review](how-it-works.md#held-for-review) for what counts as evidence. It also explains why a feed whose ads are read straight through in one take has every long cut held.

The per-feed **Splice check** setting, under Advanced on the feed's settings page, overrides the global setting either way. A feed that can never satisfy the check then stops being held, without changing your other feeds.

| Setting | Effect |
|---|---|
| Use global (Default) | Follows the global `splice_veto_enabled` setting, on unless an operator changed it |
| Hold cuts without splice evidence | Forces the check on for this feed |
| Cut without splice evidence | Disables it for this feed, so long cuts are judged on the other validation rules alone |

Disabling it gives up a safety net, so use it for a feed you have already watched cut correctly. Held ads are never lost either way: they remain in the audio and wait on the episode page.

### Local processing switches

Audio analysis reads the entire episode with ffmpeg and numpy on the MinusPod host. When transcription and detection run on remote services, it is the main remaining CPU cost, which matters on a small box. Both switches are global.

| Setting (API key) | Default | Off |
|---|---|---|
| Run local audio analysis (`audioAnalysisEnabled`) | on | Skips loudness, transition, silence, cue, and splice analysis in pass 1 and in verification. Detection and validation use the transcript alone, so cue and silence snapping have nothing to snap to and the splice hold never fires. Feeds in Cue-only mode still analyze in pass 1 (their cue detection requires it); they run no verification pass. |
| Collect splice evidence (`spliceEvidenceEnabled`) | on | Skips only the splice detector, the second full decode inside audio analysis. Long cuts are no longer held for missing splice evidence. |

Both are in Settings > Detection > Ad detection and `PUT /api/v1/settings/ad-detection`. For a low-CPU setup, also consider `differentialFetchMode` `off` (no second download and decode), `skipSecondPass` (no verification re-transcription), and, for MP3 episodes sent to a remote API, [Send raw MP3 chunks](transcription.md#raw-mp3-chunks).

## Offline Queue

Your LLM or Whisper server may run only part of the day (a desktop PC hosting Ollama, for example). Episodes that arrive while it is off normally retry a few times and trip the circuit breaker. They end up permanently failed until you reprocess them by hand. The offline queue instead parks an episode that fails because the endpoint is unreachable, with a "queued (offline)" status. MinusPod probes the endpoint every few minutes. Once it responds, the parked episodes return to the processing queue automatically.

Configure it in **Queue > Queue Control**.

| Setting | Default | Notes |
|---|---|---|
| Enabled | off | Park episodes when the LLM or Whisper endpoint is unreachable. |
| Give up after | 48 hours | Episodes still waiting after this long are marked failed and logged. Range 1-720 hours. |

Only connection-level failures qualify: connection refused, DNS errors, timeouts, and repeated 5xx responses. Auth errors, rate limits, and bad responses still fail normally, so a wrong API key does not sit in the queue looking healthy. Turning the toggle off stops new parking, but waiting episodes continue to be probed and expired so nothing is stranded. You can also reprocess a parked episode by hand at any time.

## Rate-Limit Hold

Hosted LLM providers return a 429 with the time their limit resets. Without this feature, an episode that hits one burns its retries against a provider that will not respond for another hour. Every episode behind it does the same. The rate-limit hold returns the episode to the queue and stops the queue from claiming anything until the reset time passes, then continues automatically.

Configure it in **Queue > Queue Control**.

| Setting | Default | Notes |
|---|---|---|
| Enabled | off | Pause the queue when the provider returns a 429 with a reset time longer than five minutes, or returns 429 five times in a row with no reset time. |
| Usage endpoint | (unset) | Optional URL returning provider usage/limit JSON (env `LLM_USAGE_URL`); checked first while a hold is active. |
| Check every | 5 minutes | How often the probe re-checks an active hold. Range 0-60 minutes; 0 disables it (env `RATE_LIMIT_PROBE_MINUTES`). |

A 429 with no reset time at all, as a proxy at its parallel request limit sends, has no time to wait out. After five of them in a row from one provider account, spanning at least 30 seconds with no successful call between, the account is held for 10 minutes. This requires the toggle above.

- Each further hold on the same account doubles the cooldown, up to an hour. A success or a lifted hold resets it.
- Windows that hit the limit together share one hold. After a hold runs out, the next hold from a run of 429s uses the doubled cooldown. A 429 within 15 minutes of the last one still counts toward the old streak, so after a short hold one more can start it.
- The count is kept in the database, so every worker adds to it, and it starts over after 15 minutes without a 429.
- The probe below can lift this hold early.
- A 429 on Provider B or the failover provider holds only that account.

A reset further out than five minutes triggers a hold, as does the run of 429s above. A shorter reset keeps the existing in-process retry, so a single throttled window recovers without pausing the queue.

- The hold covers detection, review, and verification, so a throttle partway through a run returns the entire episode to the queue rather than skipping that stage.
- Nothing bypasses the pause: Play and Reprocess wait with the rest, because a hand-picked episode would only hit the same 429.
- Held episodes retain their queue position and status, so nothing needs releasing.
- Turning the toggle off immediately lifts an active pause.
- An episode that keeps failing on 429s is still given up after 48 hours; see the rules below.

While a hold is active, a probe re-checks it rather than waiting out the provider's stated reset. With a usage endpoint configured, that is checked first and can clear the hold early or push it out to a fresher reset. Without one, a single minimal completion call does the same check.

A hold on one provider is lifted automatically when you update that provider's credentials in Settings > AI and transcription > LLM provider, or turn this toggle off. Changing several provider settings in one save does not clear a hold belonging to just one of them.

Holds are scoped per credential, not only per provider type. If Provider A and Provider B share a provider type (for example, two Anthropic accounts), a 429 on one does not pause the other. Updating a slot's credentials lifts only that slot's hold.

A detection or verification pass stops once it can no longer pass: the failed windows exceed the failed-window ratio, or one window met a hold. The remaining windows are not sent, the episode fails with a count of both, and it is retried. A stopped pass never publishes on pattern markers alone.

Rate-limit failures do not use up the retry count. The episode fails permanently once its first rate-limited failure is more than 48 hours old, with a message that names rate limiting.

- Time spent waiting under a hold counts toward the 48 hours. An episode already past the limit is given up rather than requeued. The provider's hold remains so the rest of the queue continues to wait.
- The 48 hours restart on reprocess, recut, cancel, bulk Process, and a wait in the offline queue or for SponsorBlock marks.
- Automatic retries and podcast-app retries do not restart them. Other failures leave the clock running.

A 429 never triggers failover: the rate-limit hold waits out the reset, since the provider responded and needs only time, not a different account. See [Failover > What triggers it](failover.md#what-triggers-it).

### Manual request-rate limits

MinusPod checks each provider account separately. Provider A and Provider B have separate limits even if they use the same service. Each tracked call reserves capacity before it starts.

- **Requests per minute (RPM)** counts requests sent in the past 60 seconds, including compatibility retries.
- **Tokens per minute (TPM)** counts input and output tokens for calls started in the past 60 seconds. While a call runs, MinusPod uses an estimate. A call can exceed the limit.
- **Requests per day (RPD)** resets at midnight in the timezone you choose (UTC by default). Each active call reserves a slot. Successes and calls that return output retain their slot. Other calls release it.

At a minute limit, the call waits up to 60 seconds at a time for up to 5 minutes. The episode retains its progress.

If the wait expires or the account reaches its daily limit, MinusPod pauses that account's queue. It rechecks usage without a test request and resumes when all limits allow a call.

Set each limit under **Settings > AI and transcription > LLM provider** or with `PUT /api/v1/settings/ad-detection`. The default of 0 means unlimited.

- `providerRequestsPerMin`, `providerRequestsPerDay`, `providerTokensPerMin` - caps for the Provider A account (env `PROVIDER_REQUESTS_PER_MIN`, `PROVIDER_REQUESTS_PER_DAY`, `PROVIDER_TOKENS_PER_MIN`).
- `secondaryProviderRequestsPerMin`, `secondaryProviderRequestsPerDay`, `secondaryProviderTokensPerMin` - caps for the Provider B account (env `SECONDARY_PROVIDER_REQUESTS_PER_MIN`, `SECONDARY_PROVIDER_REQUESTS_PER_DAY`, `SECONDARY_PROVIDER_TOKENS_PER_MIN`); aliases `providerBRequestsPerMin`, `providerBRequestsPerDay`, `providerBTokensPerMin`.
- `providerRequestsPerDayResetTimezone`, `secondaryProviderRequestsPerDayResetTimezone` - IANA timezone name whose midnight resets the per-day count for each account (Default: `UTC`; env `PROVIDER_REQUESTS_PER_DAY_RESET_TIMEZONE`, `SECONDARY_PROVIDER_REQUESTS_PER_DAY_RESET_TIMEZONE`); alias `providerBRequestsPerDayResetTimezone`. An unknown name is rejected with a 400. For Google AI Studio's free tier, which resets at midnight Pacific, set `America/Los_Angeles`.

For an account limited to 5 requests per minute and 20 per day, set `providerRequestsPerMin` to 5 and `providerRequestsPerDay` to 20. Check your account limits first. A larger [detection window](#detection-window-geometry) uses fewer requests per episode. Set `providerTokensPerMin` if the account also has a token cap.

A held or limited provider never reroutes to another provider; the episode waits in the queue for that account's reset.

## Processing Schedule

Some hosts share a GPU with other work, or should remain quiet during the day to save power. The processing schedule limits new runs to a weekly window. Outside it, episodes wait in the queue, and the local transcription model is unloaded so the GPU is free.

Configure it in **Queue > Queue Control > Processing schedule**.

| Setting | Default | Notes |
|---|---|---|
| Process on a schedule | off | Hold new runs outside the window. |
| From | 00:00 | When the window opens, 24-hour `HH:MM`. |
| Until | 06:00 | When the window closes, 24-hour `HH:MM`. |
| Days the window starts on | every day | At least one day is required. |

Times are read in the instance time zone, set under Settings > Notifications (`notification_timezone`); the block shows the zone in use. An Until time at or before From runs past midnight into the next day. The day buttons select the days a window starts, so Fri with 22:00 to 06:00 ends Saturday morning. The same time in both fields is a full 24 hours on the selected days.

Outside the window, no new run starts. That covers automatic processing, Reprocess, bulk actions, and a podcast app requesting an unprocessed episode. These wait in the queue and start when the window opens. The podcast app receives HTTP 503 with `Retry-After: 60`, the same response as when the queue is busy. Episodes already processing when the window closes run to completion.

Approving or rejecting a held ad still works outside the window, because it recuts the retained original without starting a processing run. The operator pause on new processing takes precedence: while it is on, nothing starts even inside the window.

While the window is closed and nothing is running, the local transcription model is unloaded after the configured idle time (Default: 1800 seconds), the same timeout described in [Transcription](transcription.md).

When episodes are waiting, the Queue page shows a Queue hold box indicating that processing is outside its schedule and when it resumes. A waiting row reads "Held: outside the processing schedule. Resumes" followed by the time; the status bar shows "Outside schedule until" and the same time.

The schedule settings are part of the configuration export and import. A stored value that is not valid, such as a hand-edited database entry, is treated as its default and logged as a warning.

API: `GET/PUT /api/v1/settings/processing-schedule`. See [API & Webhooks](api-and-webhooks.md#api) for the fields and for the `processingSchedule` block in the status response.

## Whisper Pool

With a remote Whisper backend (`WHISPER_BACKEND=openai-api`) that accepts several requests at once, the pool lets MinusPod process more than one episode at a time. The episodes share one cap on in-flight transcription requests. Configure it in **Settings > Transcription** under the remote backend fields.

| Setting | Env | Default | Notes |
|---|---|---|---|
| Whisper pool | `WHISPER_POOL_ENABLED` | off | Nothing below applies when this is off or the backend is local. |
| Max requests to backend | `WHISPER_POOL_MAX_REQUESTS` | 4 | Transcription requests in flight at once, across every episode. Range 1-64. Set it to what your backend accepts. |
| Episodes at once | `WHISPER_POOL_MAX_EPISODES` | 1 | Full episodes processed concurrently. Range 1-16. Pass-through runs and standalone recuts use a separate light lane of one job and do not count against it. |

While the pool is on:

- Every run starts from the background worker, so Play on an idle instance begins within a few seconds rather than immediately.
- Each episode retains at least one request slot. Leftover slots go to chunk parallelism, so "Concurrent chunks" is capped by the request cap divided by the number of episodes being transcribed.
- `GET /api/v1/settings/whisper/capacity` returns the resolved numbers, and the settings page shows the worst case (episodes times concurrent chunks) against the cap.
- A 429 from the backend waits and retries rather than counting as a failed chunk.
- Turning the pool off lets runs in flight finish and returns new runs to the single-slot path.

If a backend at `https://your-whisper-host/v1` exposes an optional health endpoint, MinusPod samples it to report the replica count, model, device, and compute type per instance. It also reports a suggested "Max requests" value based on their combined concurrency. Without a health endpoint, nothing changes, and the cap remains manual. The probe always reads `{base}/health` (e.g., `https://your-whisper-host/v1/health`), so a server that exposes health at its root rather than under the API path reports nothing.

For a worked example of a multi-replica backend, including the health endpoint this reads, see [whisper-pool](https://github.com/ttlequals0/whisper-pool). MinusPod works with any OpenAI-compatible Whisper server.

## Outbound Requests

MinusPod identifies itself with two User-Agent strings, because hosts treat them differently. Bot mitigation on some CDNs rejects browser identifiers below a version floor that moves as browsers ship. A string that worked last year then starts drawing a 403 even though the file is there. Other feed hosts respond only to a declared podcast client. A single string cannot satisfy both.

Both include working defaults and are editable in **Settings > Data and security > Outbound requests**. If a host starts rejecting yours, paste in a new string rather than waiting for a release.

| Setting | Default | Sent when |
|---|---|---|
| Audio, artwork, and chapters | a current Chrome string | Downloading media, feed artwork, and upstream chapter files. |
| RSS feeds | `PodcastAdRemover/1.0` | Fetching and validating RSS. |

Requests to AI providers, model lists, price lists, and the Whisper API send `MinusPod/<version>`, which names only the app and its version. The two settings above do not change it.

A value must be printable ASCII on a single line, at most 512 characters. Carriage returns and line feeds are rejected, since the value goes straight into a request header. Reset returns a field to its default.

Feed settings > Advanced > Download User-Agent overrides the global download string for one feed's audio, artwork, chapters, and upstream transcripts. Save a printable ASCII string of up to 512 characters, or choose Use global to clear it. The API field `downloadUserAgentOverride` accepts a string or `null`; blank also clears it. Changing the effective download string allows a fresh attempt for artwork that failed with the previous one.

Feed settings > Advanced > RSS User-Agent overrides the global RSS string for that feed's own fetches, the same way. The API field `feedUserAgentOverride` accepts a string or `null`; blank also clears it. An override that fails validation (e.g., edited directly in the database) is ignored in favor of the global RSS string. A warning is logged once per feed until the stored value changes.

Cross-fetch still selects a random alternate from its podcast-client pool, excluding the feed's effective download string and any accepted fallback string, so an override preserves request variation. Both overrides survive configuration export and import.

### What the download logs record

Every download and availability check logs the requested URL, including the path, then each redirect hop with its status code and the final URL.

Query strings are omitted: on a podcast enclosure, that is where a signed CDN token or per-listener tracking ID lives, and a log outlives both. The "Log query strings on downloads" toggle in the same settings section adds them when you are debugging a refusal that depends on one. Disable it afterward.

### Diagnosing a refusal

When the availability probe returns a 403, MinusPod probes again with the feed User-Agent.

- If that string is accepted, the host is gating on the browser identifier. The episode downloads with the feed string, and a warning names both strings. Change the download User-Agent. Try the one your browser sends.
- If both strings return a 403, the host is blocking regardless of identifier, which is what bot mitigation and rate limits look like. The episode retries on the normal ladder as `CDN blocked the request (403) with both User-Agents`.
- A 404 also retries, since a freshly published episode can briefly 404 while its host provisions the media URL.

Podcast and episode artwork fetches do the same: after a 403 with the download User-Agent, they retry once with the feed User-Agent. Only a 403 with both counts as one failure.

## Scheduled Database Backups

MinusPod can snapshot its SQLite database to a directory on a cron schedule (Default: off). "Back up now" runs a snapshot immediately whether or not the schedule is enabled, rate-limited to 6 runs per hour. Configure it in **Settings > Data and security > Scheduled backups**.

| Setting | Default | Notes |
|---|---|---|
| Enabled | off | Enable the cron schedule. Back up now works regardless. |
| Schedule | `30 3 * * *` | Cron expression, interpreted as UTC. |
| Destination | `/app/data/backups` | Directory path inside the container. Empty uses the default (`backups` in the data folder, which is `~/Library/Application Support/MinusPod` in the macOS app). A directory MinusPod serves over HTTP, or one inside it, is rejected. |
| Keep last | 1 | 1 overwrites a single file; higher retains timestamped copies and prunes the oldest. |

Cron examples (all UTC):

- `30 3 * * *` - daily at 03:30
- `0 */6 * * *` - every 6 hours, on the hour
- `0 4 * * 0` - weekly, Sunday at 04:00

A destination that fails validation is rejected on save and on every run. Back up now then returns 409 with the reason and logs a warning, and `GET /api/v1/settings/db-backup` returns the reason as `destError`.

Snapshots are plain SQLite files and are never encrypted, even with an encryption key set. For filenames, restore steps, and destination directory permissions, see [Scheduled database backups](security-and-storage.md#scheduled-database-backups) in the security guide.

## Feed Refresh and Podping

MinusPod checks each feed's upstream RSS at a rate that matches how the feed publishes. A daily show is checked about every two hours, an hourly feed as often as the refresh interval allows, and a quiet feed less often. The refresh interval you set is the shortest wait between checks and the fallback when nothing better is known. The adaptive maximum is the longest wait for a healthy feed (Default: 60 minutes). Disable adaptive refresh to check every feed on the fixed interval.

Podping is an opt-in accelerator that triggers an immediate refresh of a single feed when its host announces a new episode. Scheduled polling never turns off, so it remains the fallback for hosts that do not send Podping and for missed notifications. See [Podcasting 2.0 > Podping](podcasting-2.0.md#podping) for how the listener works, which hosts send Podping, and the per-feed Podping coverage line on the feed detail page.

| Setting | Default | Notes |
|---|---|---|
| Feed refresh interval | 15 minutes | The shortest wait between checks of a feed. Range 5-1440. Settings > Global defaults. Lowering it immediately pulls in healthy feeds' next checks; raising it applies after the wait already in progress finishes. |
| Adaptive refresh | on | Adapt each feed's wait to how it publishes. When off, feeds refresh on the fixed interval; Retry-After and failure backoff still apply. |
| Adaptive refresh maximum | 60 minutes | The longest wait for a healthy feed. Range from the refresh interval to 1440. Lowering it applies immediately. |
| Pause auto-process for unrequested feeds | 0 (off) | Days without a client fetching a feed before it stops auto-processing new episodes. Range 0-3650. Settings > Global defaults. See [Dormant feeds](#dormant-feeds). |
| Podping notifications | off | Opt-in listener that refreshes a feed immediately when its host sends a Podping notification. While enabled, it checks every RPC node at startup and every five minutes. System Health can run the same check on demand while the listener is off. Settings > Global defaults. |

How each signal changes the wait: the shortest wait any signal justifies takes precedence, and the result remains between the refresh interval and the adaptive maximum.

| Signal | Effect |
|---|---|
| Publish rhythm | The median gap between the last 10 episode dates (at least 3 needed), divided by 12. Future-dated episodes are ignored. |
| An episode is due | Within a quarter of the usual gap around the next expected episode, the wait drops to the refresh interval. A new episode is then picked up within one refresh interval. |
| Feed update hints | `podcast:updateFrequency` (`rrule`) and `sy:updatePeriod` with `sy:updateFrequency` set a slower rhythm for feeds with too few dates. A feed marked `complete="true"` waits the adaptive maximum. Malformed hints are ignored. |
| Cache-Control max-age | A host's `max-age` on a normal response can lengthen the wait up to the adaptive maximum. It never shortens it, and it does not delay a due episode. |
| Retry-After | A 429 or 503 with `Retry-After` (seconds or a date, capped at 24 hours) pauses the feed that long, even with adaptive refresh off. Podping and client polls also wait it out. |
| Failures | After a failed check, the wait doubles from the refresh interval, up to 6 hours. The wait also receives up to 10 percent random spread so feeds on one host do not retry together. One good refresh resets it. This also applies with adaptive refresh off. |
| Dormant feed | A dormant feed (see below) waits the adaptive maximum so it wakes promptly. |

These always refresh immediately and then recompute the wait: a Podping for the feed, a manual refresh of one feed or all feeds, and adding or editing a feed. A podcast app fetching a feed whose cached copy is more than 15 minutes old does the same. That last case holds off while a feed is failing or a host asked MinusPod to wait, so a failing host is not hit by client polls.

Each feed reports `nextRefreshAt`, `refreshIntervalSeconds`, `refreshIntervalReason`, and `consecutiveRefreshFailures` in the API, and the feed detail page shows the next check. Feeds that fail three times in a row are listed in System Health under Feed problems, with a plain reason and a Refresh now button. On upgrade, every feed is due once, and those first checks run in small batches. Each feed then retains its own schedule.

API: `adaptiveRefreshEnabled` (boolean) and `adaptiveRefreshMaxMinutes` (integer, from the refresh interval to 1440) on `PUT /api/v1/settings/ad-detection`; `GET /api/v1/feeds/problems` lists failing feeds.

---

[< Docs index](README.md) | [Project README](../README.md) | [Feature index](feature-index.md)
