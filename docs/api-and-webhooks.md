# API & Webhooks

[< Docs index](README.md) | [Project README](../README.md)

---

## Contents

- [API](#api)
- [Notifications](#notifications)
- [Webhooks](#webhooks)
- [Email notifications](#email-notifications)

## API

With `MINUSPOD_URL_PREFIX` set, root-relative URLs in API responses (`processedUrl`, artwork, transcript and chapter URLs) carry the prefix, so a client can fetch them as returned.

REST API available at `/api/v1/`. Interactive docs at `/api/v1/docs`. Full specification: [`openapi.yaml`](../openapi.yaml). The integration suite validates live responses for the common read and update routes against this document, so a response that drifts from the schema fails CI.

A path under `/api/` that no route matches answers 404 with `{"error": "Not found", "status": 404}`, and a method the path does not accept answers 405 with `{"error": "Method not allowed", "status": 405}` and an `Allow` header. Paths outside `/api/` keep their normal pages.

Authenticated write requests (`POST`, `PUT`, `PATCH`, `DELETE`) require an `X-CSRF-Token` header matching the `minuspod_csrf` cookie. The built-in UI sends it. An external client must echo the cookie on each write. `PUT /auth/password` is exempt: initial remote setup uses `X-MinusPod-Setup-Token`, while a later change requires `currentPassword`. Logout can clear stale unauthenticated state, but an authenticated logout still requires CSRF. Requests that carry an [API token](#api-tokens) need no CSRF header.

`GET /api/v1/auth/status` needs no sign-in and returns `passwordSet`, `authenticated`, `setupRequired` and `setupAccess`. `setupRequired` is true when the server requires a password (`MINUSPOD_REQUIRE_AUTH`) and none is set. While no password is set, `setupAccess` says what this caller needs to set the first one with `PUT /api/v1/auth/password`. `none` means nothing is needed: a direct loopback caller, or no required auth and no setup token. `token` means send `MINUSPOD_SETUP_TOKEN` in `X-MinusPod-Setup-Token`. `unavailable` means a remote caller on a server with no setup token: set `MINUSPOD_SETUP_TOKEN` and restart, or use the server itself. Once a password is set, `setupAccess` is `null`. The built-in UI uses these fields to show its first-run setup screen. A wrong setup token gets a 403 and does not count toward the route's limit of 3 requests per hour. Five wrong tokens from a public IP address lock that address out for 15 minutes with a 429 that carries `Retry-After`. Setting `MINUSPOD_SETUP_TOKEN` applies the same check when required auth is off.

`POST /api/v1/auth/login` accepts an optional boolean `rememberMe` (default false; any other type is a 400). A normal session lasts `sessionLifetimeHours` from its last use and a remembered one lasts `sessionRememberDays`. Read both with `GET /api/v1/settings` and save them with `PUT /api/v1/settings/ad-detection`, which takes whole numbers only and resets a value to its default when you send `null`. Every 429 from a rate limit, and the failed-login lockout's 429 on the login route, carries `Retry-After` in whole seconds and the same number as `retryAfterSeconds` in the body.

Key endpoints:
- `GET /api/v1/health` - Readiness check (database, storage); returns 503 if either is down. `checks.llm_model_configured` is always true while the LLM provider is `none`
- `GET /api/v1/health/live` - Liveness probe (process up); always 200, safe for frequent polling
- `GET /api/v1/feeds` - List feeds. With no `page`/`limit`, returns every feed. Passing `page`/`limit` paginates the list; `includeLatestEpisodes=true` (with optional `episodesPerFeed`, default 3, max 20) adds each feed's newest episodes without a separate request per feed. Each feed carries `lastFeedRequestAt` (when a client last fetched its served RSS, or null) and `dormant`; see [Dormant feeds](configuration.md#dormant-feeds).
- `POST /api/v1/feeds` - Add a new feed (supports `maxEpisodes` for RSS cap, `onlyExposeProcessedEpisodes` to hide unprocessed episodes from the served feed, `retentionDaysOverride` for a per-feed retention window or archive, `keepOriginalAudioOverride` for the pre-cut original audio, `processingMode` to pick standard, keep_content, skip_detection or passthrough before the first refresh (cue_only must be set after creation)). Leading and trailing whitespace is stripped from `sourceUrl`; one still holding whitespace or a control character is rejected with 400, here and on `PATCH /api/v1/feeds/{slug}`
- `PATCH /api/v1/feeds/{slug}` - Update feed settings, including title and description rules, duration limits, and the `titleOverride` and `descriptionOverride` display overrides (null clears either). The OpenAPI spec lists all supported fields. `reviewLinksInNotes` (`on`, `off` or `null`) overrides the global review links setting for one feed. `queueOrder` (`queued`, `oldest_first`, `newest_first` or `null`) sets the order of the feed's queued episodes within one priority; `null` follows the global `queueOrder` setting saved with `PUT /api/v1/settings/ad-detection`. `snipShortAsks` (`true`, `false` or `null`) overrides the global short host asks setting for one feed; `null` inherits. `holdForReview` (`true`, `false` or `null`) overrides the global hold-for-review setting for one feed; `null` inherits. `showNotesChapters` (`true` or `false`) turns chapters built from the description's timestamps on or off for one feed. On a YouTube feed, `ytCeilingLlmFallbackOverride` (`true`, `false` or `null`) overrides the global `ceilingLlmFallback` setting; `null` inherits. The feed detail response adds `ytCeilingLlmFallbackApplies`, false while the feed's resolved LLM fallback is on. `cueBlockReachOverride` (seconds, 0 to 600, or `null`) overrides the global `audioCueBlockReachSeconds` for one feed; see [Block reach](audio-cues.md#block-reach).
- `POST /api/v1/feeds/import-opml` - Import feeds from OPML file. Leading and trailing whitespace is stripped from each feed URL; one still holding whitespace or a control character is listed under `failed`
- `GET /api/v1/feeds/export-opml?mode=original|modified` - Export feeds as OPML (original or ad-free URLs). Optional `slugs=a,b` filters the export
- `POST /api/v1/feeds/export-opml?mode=original|modified` - Export selected feeds; send `{"slugs":["a","b"]}` in the JSON body
- `POST /api/v1/feeds/refresh-artwork` - Re-render every feed's cover art (used after toggling the cover-art badge or swapping the badge asset)
- `GET /api/v1/feeds/problems` - Feeds with 3 or more refresh failures in a row, worst first. Each entry has `slug`, `title`, `host` (scheme and host only), `consecutiveFailures`, `errorKind`, a plain `message`, a scrubbed `detail`, `failingSince`, `lastSuccessAt` and `nextRetryAt`. Retry one with `POST /api/v1/feeds/{slug}/refresh`. A token can read it.
- `POST /api/v1/feeds/{slug}/refresh` - Refresh one subscribed feed. Success includes a structured `outcome` with status, new and queued episode counts, plus refresh timestamps; source fetch or parse failures return 502. A manual refresh makes one attempt even while the host's circuit breaker is open.
- `POST /api/v1/feeds/refresh` - Refresh every subscribed feed. Returns per-feed outcomes and totals; HTTP 207 means the pass completed with at least one feed failure.
- `GET/HEAD /api/v1/feeds/{slug}/artwork` - Serve cached feed artwork without admin authentication. Sends an `ETag` and `Cache-Control: no-cache`, and answers a matching `If-None-Match` with 304. The feed object's `artworkUrl` carries a `v` query value that changes when the stored artwork changes. Traversal-like or over-200-character legacy slugs are rejected before this public exemption.
- `POST /api/v1/feeds` with `feedType: "youtube"` - Create a YouTube feed. Send `sourceKind` (`playlist` or `channel`), `sourceId` and `title`; `artworkUrl`, `includeShorts` and `maxEpisodes` are optional. Needs YouTube feeds enabled. The first listing runs before the response
- `GET/PUT /api/v1/settings/youtube` - Read or update the global YouTube settings, yt-dlp status, cookie status and setting bounds. The Data API key is write-only (`apiKeyConfigured` in responses). A generated SponsorBlock ID cannot be cleared or replaced: `PUT` with `sbUserId` returns 409 `error: "generated"` while one is stored, and `sbUserIdGenerated` reports it. `ceilingLlmFallback` (boolean, default true) decides what happens when the watch ceiling passes with no marks: true runs the LLM pipeline, false serves the episode as published; it has no effect while `llmFallback` is on, which `ceilingLlmFallbackApplies` (read-only) reports
- `GET/PUT /api/v1/settings/gpodder` - Read or update the gPodder sync settings: `enabled`, `serverUrl`, `username`, `deviceId`, `targetDevices`, `syncSubscribed`, `syncYoutube`, `syncLocal`, `syncRecents`, `replaceOriginals`, `settleSeconds` (0-600), `fullCheckHours` (0-168). The password is write-only (`passwordConfigured` in responses; an empty string clears it). Responses include `feedAuthEnabled`, `status` and `defaults`. `PUT` returns 400 with the field named, 400 when `serverUrl` or `username` changes without a non-empty `password` in the same request, 400 when `targetDevices` holds more than 20 devices, 409 when the password cannot be stored, and makes the next sync run at once. An empty `serverUrl` also clears the saved password
- `POST /api/v1/settings/gpodder/test` - Check the saved server credentials. Always 200; read `ok`. A redirect is reported, not followed (10 per minute)
- `GET /api/v1/settings/gpodder/devices` - Devices on the sync server as `devices`. 400 when the connection is not saved, 502 when the server refuses, redirects or is unreachable (10 per minute)
- `POST /api/v1/settings/gpodder/sync` - Sync now. Returns `ran`, `ok`, `detail` (`ok` or a reason code) and `devices` (an object keyed by device id with `added`, `removed`, `error`); 200 with `ran: false` when sync is off or blocked, 409 while a sync is already running (10 per minute)
- `GET /api/v1/settings/youtube/sb-user-id` - Reveal the stored SponsorBlock private user ID as `sbUserId`, or 404 `not_configured` (10 per minute)
- `POST /api/v1/settings/youtube/sb-user-id/generate` - Create and store a SponsorBlock private user ID for people without the browser extension. Returns 409 with `error: "configured"` whenever an ID is stored, and 409 with `error: "provider_crypto_unavailable"` when secret encryption is unavailable (10 per minute)
- `POST /api/v1/youtube/preview` - Resolve a pasted playlist, channel or handle URL to a source plus RSS directory matches. Returns `enabled: false` with no lookup when the feature is off
- `POST /api/v1/youtube/test-key` - Check a Data API key, or the stored one when `apiKey` is omitted
- `POST /api/v1/youtube/cookies`, `DELETE /api/v1/youtube/cookies` - Save or remove the Netscape cookies file used by yt-dlp
- `POST /api/v1/youtube/ytdlp/update` - Update the data-volume yt-dlp now (6 per hour)
- Episode responses on YouTube feeds include `sponsorBlock` (`state`, `attempts`, `nextCheckAt`, `segmentCount`, `note`, `lastError`); episode detail adds `submitAllowed` and `submitBlockReason` (why submission is blocked, `null` when allowed); it is `null` elsewhere
- `GET /api/v1/podcast-search?q=query` - Search podcasts through the configured directory (Apple iTunes by default, or Podcast Index)
- `GET /api/v1/feeds/{slug}/episodes` - List episodes with sorting, status, pagination, and literal case-insensitive title `search`. Search applies across the full feed before pagination. `jobState` reports live queue state. `status=filtered` lists the episodes the feed's title, description, and duration filters match; `total` counts the episodes matched, and it combines with `search`, sorting, pagination, and `selection=true`.
- `GET /api/v1/feeds/{slug}/episodes?selection=true` - Return matching episode IDs and action eligibility without loading full episode rows, capped at 501 rows (`truncated` is `true` past that cap). The `selection` array contains `id`, `status`, `jobState`, `titleSkipped`, `descriptionSkipped`, and `durationSkipped`; `episodes` is empty. Pagination is ignored for this projection; bulk actions still accept at most 500 episode IDs.
- `POST /api/v1/feeds/{slug}/episodes/bulk` - Bulk episode actions (process, reprocess, reprocess_full, reprocess_llm, delete)
- `GET /api/v1/feeds/{slug}/episodes/{id}` - Get episode detail with ad markers (a marker whose pattern still exists also carries `patternAudioState`: `active`, `off` or `none`, the state of that pattern's audio fingerprint), transcript, live `jobState`, and processing-run statistics. Each run in `processingRuns` carries `appVersion`, the MinusPod version that made it (null for a run recorded before 2.78.4). New runs include elapsed totals, stage timings, and aggregate FFmpeg time; older runs can have no timing data. The elapsed total ends after the episode and feed are saved; history recording and notifications follow outside it. `transcriptSource` is `whisper`, `upstream` (imported from the publisher feed on a pass-through episode) or null when there is no transcript. `upstreamTranscript` reports the publisher-transcript diff (status, coverage, spans) when the stage ran; an ad marker it corroborates carries `corroborated_by: "transcript_differential"`. See [Upstream Transcript Differential](transcript-differential.md) and `openapi.yaml`
- `GET /api/v1/feeds/{slug}/episodes/{id}/peaks?start=&end=&resolution_ms=` - Waveform peaks for a window of the retained original, as `{"episodeId", "start", "end", "resolutionMs", "peaks"}` with each peak between 0 and 1. The server keeps a small peaks file beside the original and serves from it when `resolution_ms` is a multiple of 10 and `start` is on the 10 ms grid. Other requests are decoded from the audio. The first open of an episode builds the file. For an original longer than 45 minutes the build runs in the background, and the route answers 503 with `Retry-After: 5` until it is ready. A shorter episode also gets that 503 when another request has been building its file for more than 30 seconds. A response is capped at 60000 peaks, so a long window gets a wider bucket rounded up to a multiple of 10 ms. `resolutionMs` reports the width used
- `GET /api/v1/feeds/{slug}/episodes/{id}/artwork` - Serve an episode's cover, fetching and caching it from the publisher on first request. Downloaded covers are cached once per feed by their URL, so episodes sharing a cover share one file. `?size=thumb` serves a 256 px thumbnail (an unknown `size` is a 400). A `v` that matches the token in the episode's `artworkThumbUrl` gets `Cache-Control: private, max-age=604800, immutable`; otherwise it sends an `ETag` and `Cache-Control: no-cache`. Limited to 3000 requests per minute. Publishers block images requested with a cross-site Referer, so the web UI asks here instead of loading them directly. Redirects to the feed cover when the episode has none or the fetch is refused. The URL comes from the episode record, never from the caller
- `POST /api/v1/episodes/{slug}/{id}/reprocess` - Reprocess an episode (body `mode`: reprocess/full/llm/recut; `llm` re-detects on the existing transcript and `recut` re-cuts from the saved ad list, both skipping transcription). See [Reprocessing](configuration.md#reprocessing) for the full mode reference. The older `POST /api/v1/feeds/{slug}/episodes/{id}/reprocess` ignores `mode` and always runs a full reprocess.
- `POST /api/v1/feeds/{slug}/episodes/{id}/cancel` - Cancel processing for a stuck episode
- `POST /api/v1/feeds/{slug}/episodes/{id}/approve` - Publish an episode waiting for manual approval. Returns `{"approved": true, "episode": {...}}`, or 409 when the episode is not waiting or does not exist. Episode payloads carry `awaitingApproval`, `approvalPendingAt` and `approvedAt`; feed payloads carry `awaitingApprovalCount` and `requireManualApproval`
- `GET /api/v1/episodes/awaiting-approval?slug=&limit=&offset=` - Episodes waiting for manual approval across feeds, oldest first: `{"count": n, "episodes": [{"slug", "episodeId", "title", "podcast", "pendingSince", "adCount", "pendingReviewCount"}]}`
- `POST /api/v1/episodes/awaiting-approval/approve` - Approve `{"episodes": [{"slug": "...", "episodeId": "..."}]}` or every waiting episode of `{"slug": "..."}`. Returns `{"approved": n, "skipped": n, "remaining": n}` (a `slug` request approves at most 500 oldest first; `remaining` is the rest), rebuilds each feed once (10 per minute)
- `GET /api/v1/episodes/held?limit=&offset=` - Episodes with detections held for review across feeds, same row shape as awaiting-approval without `pendingSince`
- `POST /api/v1/feeds/{slug}/episodes/{id}/regenerate-chapters` - Regenerate chapter markers and rewrite the ID3 chapters embedded in the MP3. Returns 202 and runs in the background; the episode's `chaptersRegenerating` and `chaptersRegenError` fields report the run. Returns 409 with `code: llm_disabled` while the LLM provider is `none`
- `PUT /api/v1/feeds/{slug}/episodes/{id}/rating` - Rate an episode with `rating` set to `"up"` or `"down"` and optional `notes` (down only). Legacy integers are still accepted: 5 means up and 1 to 4 mean down; anything else is a 400. The `rating.value` in responses and in episode detail is `"up"` or `"down"`. An up records a confirm correction for every cut ad marker and dismisses held ads without pattern learning; the response reports confirmedMarkers and dismissedMarkers. It returns once the corrections are recorded; the audio fingerprints for those ads are built afterwards in one background job and are not reported. `confirm_markers` is optional: omitted behaves as true, and `false` on an up stores the rating only, without confirming cuts or dismissing held ads or upvoting SponsorBlock segments. With `sbVoteEnabled` on, an up also upvotes in the background each SponsorBlock segment cut from the episode that has no sent vote. `DELETE` clears the rating
- `GET /api/v1/feeds/{slug}/episodes/{id}/sponsorblock/candidates` - Segments a person may submit to SponsorBlock for a YouTube episode, with the evidence behind each, or the reason none are allowed
- `POST /api/v1/feeds/{slug}/episodes/{id}/sponsorblock/submit` - Send the reviewed segments to SponsorBlock under the stored private user ID and record the outcome. A 502 (SponsorBlock request failed) carries a short `error` string beside `results`
- `POST /api/v1/feeds/{slug}/episodes/{id}/sponsorblock/vote` - Vote `up` or `down` on a SponsorBlock segment the episode used (body `{"uuid", "vote"}`), sent to SponsorBlock with the stored user ID and recorded on the episode. Needs the setting `sbVoteEnabled` and a stored user ID. 409 `vote_disabled`, `no_user_id` or `own_submission`, 404 `unknown_segment`, 400 `invalid_vote`. A vote SponsorBlock refuses or that cannot be sent is a 502 with the failure recorded; a SponsorBlock rate limit is a 429 with `Retry-After`. Repeating a sent vote sends nothing. Rate limited to 30 per minute
- `POST /api/v1/feeds/{slug}/reprocess-all` - Batch reprocess all episodes
- Feed objects carry `daiPlatform` (the platform detected from the feed URL or an enclosure URL, read-only), `daiPlatformOverride` (a platform id you set, or null) and read-only `daiPlatformHint` (a platform found only in the feed text, a label). The effective platform is the override when set, else `daiPlatform`; it is the only one pattern scope and sharing use, and a refresh never changes the override. `PATCH` accepts `daiPlatformOverride` (a known platform id from `GET /api/v1/platforms`; null or blank clears it; anything else is a 400). A `daiPlatform` in a `PATCH` body sets the override when it differs from the detected platform, and clears it when it equals the detected platform or is empty. An override also turns on the automatic differential fetch, since setting a platform says the feed uses its ad insertion. Detection reads the host of the feed URL and of each enclosure URL. An enclosure whose own host is a listed platform belongs to that platform. Otherwise detection looks through the tracking prefixes in the URL (for example `dts.podtrac.com/redirect.mp3/<host>/...`) to the innermost listed host; it makes no network requests.
- Feed objects (list, detail and every feed write response) carry read-only `sourceGuid` and `sourceGuidStatus`: the source show's `podcast:guid`, taken from the upstream feed when it declares a valid UUID (`declared`) and otherwise derived from the feed's canonical URL after permanent (301 and 308) redirects and any `itunes:new-feed-url` (`derived`). Both are null until the feed first refreshes. A feed that looks private or paid (credentials or a token-like value in its URL path, query, host or fragment, a member or private host, a local or internal host name or address, `itunes:block`; when in doubt it counts as private) keeps no guid and reads `private`; a source that resolves to the guid MinusPod itself serves, or whose feed is generated by another MinusPod instance (its channel `generator` names MinusPod), keeps no guid and reads `self`. They never equal the served feed's `podcast:guid`
- `GET /api/v1/feeds/{slug}/ad-distribution` - Histogram of where ads have historically been cut across the feed's episodes, with learned prior zones. Informational; powers the feed detail Ad Distribution panel and is independent of the learned-positions experiment toggle.
- `POST /api/v1/feeds/{slug}/episodes/{id}/retry-ad-detection` - Retry ad detection only. With `llmProvider` set to `none` it reruns the model-free detectors (audio fingerprints and text patterns), so a newly added pattern is applied to an episode already processed
- `POST /api/v1/episodes/{slug}/{episode_id}/corrections` - Submit ad corrections. A `create`, `confirm` or `adjust` correction also stores an audio fingerprint from the retained original, whatever the LLM provider. Each pattern is fingerprinted over its own span only, and a pattern whose span was split from a longer one and cannot be located gets none. `create` and `confirm` never replace an existing fingerprint or a deleted-audio marker, and `adjust` rebuilds from the adjusted span even after a delete. The response carries `fingerprintStored` and, when it is false, `fingerprintSkippedReason`. Both are absent when the request created or linked no pattern, for example when no sponsor could be resolved or the span did not pass the learning gates. In that case `pattern_id` is null. If reasons differ between patterns, the first of `audio_removed`, `fingerprint_exists`, `span_covers_multiple_patterns`, `span_not_found`, `original_not_retained`, `segment_too_short`, `not_distinctive` and `fingerprint_failed` is reported. `span_not_found` comes from a split or trim whose text cannot be located in the source transcript. A per-ad `confirm` of a match made by an AdSieve pattern upvotes that pattern once when consent is `contribute` (an existing vote stays; the episode thumbs-up does the same through `PUT /api/v1/feeds/{slug}/episodes/{episode_id}/rating`, once per pattern, for each ad it confirms). A `reject` of such a match sends nothing and adds `adsieveVoteOffer` (`patternId`, `communityId`, `sponsor`) unless the pattern is already downvoted. A `reject` marks the matching fingerprint match as rejected, and a later `confirm` or `adjust` that removes that rejection restores the match. A correction whose original ad `start` or `end`, or whose `adjusted_start` or `adjusted_end`, is not a finite number is refused with 400 and nothing is recorded. Storing a fingerprint is best effort and never fails the correction. A `create` also records a user confirm over its span, and the newest decision wins. The confirm replaces earlier not-an-ad rows that match the span, lifts a reviewer reject over it, skips the duration checks, and ends an earlier trim's protection over the span. A later `reject` of the added ad deletes that confirm, so the trim protects the span again. A `create` is refused with nothing stored in three cases: the span is under 1 second (400), the span is longer than the confirmed maximum, 900 seconds by default (400), or the category resolves to Keep or Mark for the feed (409). A `create` without a `category` stores `sponsor` on the marker and the pattern, and an unknown category is refused (400). Repeating a create for the same span (each edge within 0.5 s, while the added ad is still confirmed) adds no marker or correction rows and returns the same 200 body, with `fingerprintStored` false and `fingerprintSkippedReason` `fingerprint_exists`.
- `GET /api/v1/patterns/corrections/unresolved` - List legacy corrections with no feed assignment and the evidence for safe candidates
- `POST /api/v1/patterns/corrections/{id}/assign` - Assign one unresolved correction after `confirm: true`
- `DELETE /api/v1/patterns/corrections/{id}` - Delete one unresolved correction without changing patterns, history, media, or feeds
- `POST /api/v1/patterns/corrections/unresolved/bulk` - Assign or delete 1 to 500 unique correction IDs in one transaction. Both actions need `confirm: true`; assignment also needs one feed proven for every row. One stale or invalid row rejects the batch.
- `GET/POST /api/v1/feeds/{slug}/cue-templates` - List a feed's audio-cue templates, or mark a new one from a window of an episode's original audio (`episodeId`, `startS`, `endS`, `cueType`). See [Audio Cue Detection](audio-cues.md#marking-a-cue)
- `PATCH/DELETE /api/v1/cue-templates/{id}` - Enable/disable, change scope (`podcast` or `network`), set `scoreThreshold`, move the capture window (`sourceOffsetS`/`durationS`; 409 when the original has aged out), or delete a template. See [Managing cues](audio-cues.md#managing-cues)
- `GET /api/v1/cue-templates/{id}/export` - Download a template as a portable zip (lossless WAV plus JSON manifest)
- `POST /api/v1/feeds/{slug}/cue-templates/import` - Import a template zip into a feed (multipart `file`); the MFCC is recomputed from the WAV, sample-rate or channel mismatches are rejected. The manifest's `schemaVersion` field is reserved for a future format change and is only checked for parsing.
- `GET /api/v1/feeds/{slug}/episodes/{id}/cue-loud-spots` - Template-free energy pass over an episode's original audio; returns candidate "loud spots" the capture UI marks as jump points
- `GET /api/v1/feeds/{slug}/episodes/{id}/cue-candidates` - Find-audio-cues scan: recurring in-episode stings (speech-like ones dropped) plus intros and outros shared across the feed (powers the Find audio cues button)
- `POST /api/v1/feeds/{slug}/episodes/{id}/cue-candidates/dismiss` - Dismiss a candidate sound feed-wide (`start_s`, `end_s`, optional `label`; spans over 120 seconds are rejected). Stores the span's fingerprint from the retained original; future candidate scans suppress matching sounds
- `GET /api/v1/feeds/{slug}/cue-candidate-dismissals` - List the feed's dismissed sounds, newest first
- `DELETE /api/v1/cue-candidate-dismissals/{id}` - Undo a dismissal; the sound becomes suggestible again
- `POST /api/v1/feeds/{slug}/episodes/{id}/cue-scan` - Diagnostic: run every enabled template against an episode and return per-template peak scores and match times (optional `scoreThreshold` override)
- `POST /api/v1/feeds/{slug}/episodes/{id}/cue-template-preview` - Run a single template (`templateId`) against an episode
- `POST /api/v1/feeds/{slug}/cue-cross-episode-scan` - Full-body cross-episode scan for recurring segments (`episodeIds`, 2-5). See [Finding cues across episodes](audio-cues.md#finding-cues-across-episodes)
- `POST /api/v1/feeds/{slug}/cue-templates/{id}/optimize-window` - Find the capture window with the best mean match score. See [Optimizing the cue window](audio-cues.md#optimizing-the-cue-window)
- `GET /api/v1/detections` - List ad detections across all feeds with status filter (`needs_review`, `pending`, `rejected`, `accepted`, `all`; default `needs_review`), optional podcast slug (`feed`), free-text search (`q`), sort (`date`, `confidence`, `podcast`), order (`asc`, `desc`), and pagination (`page`, `limit` 1-100, default 20). Each detection with a `patternId` also carries `patternAudioState` (`active`, `off` or `none`). Powers the Patterns > Ad Review tab. A detection whose hold was closed automatically carries `autoClosed: true` and `closedHoldReason`, with status `rejected`.
- `POST /api/v1/detections/close-pending` - Close every pending hold the automatic rule would close, optionally for one feed (`{"feed": "<slug>"}`); returns `{closed, episodes, skipped}`. It updates stored markers and counts and never recuts. Only processed episodes are touched, and an episode whose markers changed during the close is counted in `skipped`. Only feeds where holding is off are touched; a feed that holds is left alone, and naming one returns zeros. Rate limited to 10 per minute.
- `GET /api/v1/patterns` - List ad patterns (filter by scope: `all`, `global`, `network`, `platform` or `podcast`, and by `source`: `local`, `community`, `imported` or `sponsorblock`). Each pattern carries `cleanup_queued` (boolean): true while it waits for its automatic cleanup review and takes no part in matching, the same field as on the single-pattern routes. Each pattern carries an `audio` summary with `state` (`active`, `off` or `none`), `available`, `matchCount` and `meanSimilarity`. The summary comes from one database query and checks no files, so `available` means a source episode still has its original recorded. `GET /api/v1/patterns/{id}/audio` does the file check. `GET /api/v1/patterns/{id}` carries the same `audio` summary
- `PUT /api/v1/patterns/{id}` - Update a pattern's fields, including `scope` (`global`, `network`, `platform` or `podcast`; anything else is a 400). Setting `scope` to `platform` limits the pattern to feeds served by one ad platform: it needs `daiPlatform` in the body, or one already stored on the pattern, and the id must be in the platform list or the request is a 400. While the one-time patterns table upgrade has not completed (check the startup log), setting platform scope is a 409 with code `patterns_upgrade_incomplete`. Leaving platform scope keeps the stored `dai_platform`, and a feed with no effective platform matches no platform-scope pattern. A feed's detected platform is the one named by the host of its feed URL or of an enclosure URL (behind any tracking prefixes); text elsewhere in the feed, such as a link in the show notes, only sets the `daiPlatformHint` label shown for the feed and never matches or shares a platform pattern. Setting `scope` to `network` also sets the pattern's network. It is the optional `networkId` in the body (trimmed, at most 100 characters). Without it, a pattern that is already network scope keeps its network, and any other pattern takes the effective network of its feed (the network override when set, else the detected network). A pattern with no feed network and no `networkId` is a 400. The global and podcast scopes leave the network as it is
- `GET /api/v1/patterns/stats` - Pattern database statistics
- `POST /api/v1/patterns/preview-export` - Read-only readiness check for `{"ids": [...], "overrides"?: {...}}`. Returns `ready` (pattern ids), `warnings` (`{id, sponsor, warnings: [{code, message, suggestion?}]}` for ready patterns with non-blocking findings; `suggestion` is the AdSieve spelling, on `new_sponsor` and `sponsor_spelling` only), `rejected` (`{id, sponsor, reasons, code}`, where `code` is `not_found`, `adsieve_state`, `local_feed`, `tier`, `variant`, `invalid` or `sponsorblock_source`; only `invalid` is something an edit of the sponsor can fix, and `sponsorblock_source` means the pattern was learned from SponsorBlock data and can never be shared) `tiers` (`{id, allowed, narrowest}` for each ready pattern: the sharing tiers it can use, from the narrowest reach to the widest, out of `show`, `network`, `ad_platform` and `all`, and the narrowest that fits it) and the matching `ready_count`, `warning_count`, `rejected_count`. With the consent Receive and contribute the response also carries `submissions` (`{id, tier, body, base}`, the exact request body that would be sent, and `base`, the `{sponsor, aliases}` that body would carry with no override applied) and `dedupe` (`{id, band, communityId, similarity, matchPatternId?, matchSponsor?, matchExcerpt?}` with band `new`, `variant` or `duplicate`; a variant or duplicate also names the local AdSieve row it matched: its id, sponsor and a text excerpt of at most 120 characters, cut on a word boundary and ended with `...`) for each ready pattern, and the body field `tiers` (`{id: tier}`) builds a pattern's body for the chosen tier. An AdSieve pattern the operator edited is ready as a variant of its original (`variantOf` in its `tiers` entry); an unchanged one, one whose original is not confirmed or was removed, one whose sponsor or language changed, and an edit 95 percent or more similar to the original are rejected with a reason. Intros, outros, recaps, interactions and self promos can only use `show`; a cross promo never `all`. A feed with no source guid has no `show` tier, one whose network was typed in or is not an active listed network has no `network` tier, and one with no detected listed ad platform has no `ad_platform` tier. A pattern left with no tier is in `rejected` with a reason that says why. A pattern whose own feed, or the feed of the episode it was learned from, is a local feed is in `rejected` with the reason `This pattern comes from a local feed, which is not shared.` when the instance has Receive and contribute (the AdSieve check); a pattern already submitted is still left out as `submitted` instead, a file export check without that consent is unaffected, and a global pattern with no recorded feed is not affected. A pattern with warnings is also in `ready`. Each pattern carries a code at most once; the codes are `long_duration` (over 120 seconds), `new_sponsor` (sponsor not on the built-in list), `sponsor_spelling` (another spelling is on the AdSieve list), `foreign_domain` (the text names a web domain that is not the sponsor's or an alias's), `ragged_start` (may start mid-sentence: a lowercase word, a clause-opening word or leading punctuation) and `ragged_end` (may end mid-sentence: no sentence-ending punctuation), both advisory and skipped for text with no sentence punctuation at all, and `episode_specific` (an intro or outro with an episode number or a date). Disabled patterns and patterns not matched within the `pattern_cleanup_unused_days` setting are left out of both lists and counted in `omitted_count`, with `omitted_reasons` (`{disabled, unused, submitted, queued}`; `queued` is a pattern still waiting for its automatic cleanup review), so `ready_count` + `rejected_count` + `omitted_count` is the number of distinct ids sent. No file is produced. The earlier `POST /api/v1/patterns/submit-bundle` download is removed and returns 404
- `POST /api/v1/community-patterns/sync` - Start an AdSieve sync in the background (body `{"full"?: bool}`; 6 per hour). 202 `{started: true}`; 409 `consent_required` when consent is not `receive` or `contribute`; 409 `sync_in_progress` while one runs.
- `GET /api/v1/community-patterns/sync-status` - The `GET /settings/community-sync` object plus `running` (true while a sync runs).
- `POST /api/v1/community-patterns/submit` - Queue patterns for AdSieve. Body `{"items": [{"id", "tier", "overrides"?}]}` (1 to 50). Needs the consent Receive and contribute (409 `consent_required`). Each item is checked again with the readiness check, so a pattern from a local feed is `refused` here too, and its `tier` must be one the pattern may use. Returns 202 with `{"items": [{id, outboxId, outcome, reasons?}], "held"}`, where `held` is null normally and `{count, until}` while an AdSieve rate limit hold is active: the submissions are accepted and wait in the outbox until `until` (or Retry now) and nothing is sent meanwhile. `outcome` is `queued` (a background sender delivers it), `confirmed_existing` (a match of 95 percent or more is counted as an upvote on the existing AdSieve pattern instead) or `refused` (with `reasons`). An edited AdSieve pattern is sent as a variant of its original; an unedited one is refused. The bulk flow behind the Share button (Share to AdSieve) and the pattern editor's Share tab both call `POST /api/v1/patterns/preview-export` and then this route; the tab sends one item, the bulk flow up to 50. The result lands on the pattern as `community_submit_result` and `community_submitted_at`
- `POST /api/v1/community-patterns/hold/retry` - End the AdSieve rate limit hold early. Clears the hold, releases the writes it deferred and starts the sender, then returns 200 `{cleared, released}` (`cleared` false and `released` 0 when no hold is active). Needs the consent Receive and contribute (409 `consent_required`). If AdSieve still limits this instance, its next 429 records the hold again.
- `GET /api/v1/community-patterns/outbox` - Queued and finished AdSieve writes, `?ids=1,2` for chosen rows or the 50 newest: `{items: [{id, kind, patternId, status, result, lastError, nextAttemptAt}]}`. `status` is `pending`, `sending`, `done` or `failed`; `result` holds the server's answer (`created`, `variant`, `duplicate`, or `reasons` for a rejection). A `done` result also carries `dropped_variants`, the variants AdSieve did not keep: `[{side, index, reason}]` with `side` `intro` or `outro`, `index` the position in the submitted list from 0 and `reason` one of `duplicate`, `too_short`, `no_words`, `too_few_words` or `no_overlap`; empty when none were dropped
- `GET /api/v1/community-patterns/network-sponsors` - The AdSieve sponsor list as the last sync stored it, read only: `{status, fetchedAt, sponsors: [{name, aliases, patterns, seed, localSponsorId}]}`. `status` is `ok`, `sync_off` (consent is Neither) or `not_fetched`; a status other than `ok` returns an empty list. `localSponsorId` is the id of the known sponsor that shares the name or an alias (the lowest id when several do), or null. Display only: detection never reads it
- `GET /api/v1/community-patterns/network-stats` - The AdSieve network totals as the last sync stored them, read only: `{status, fetchedAt, stats}` with the same `status` values. `stats` is null unless `status` is `ok`, otherwise `{patterns, byTier, byCategory, sponsors, shows, activeUsers, addedPerDay: [{date, patterns}] (the server's last seven UTC days, oldest first), latestChange: {seq, at}, serverVersion, contractVersion}`
- `POST /api/v1/patterns/{id}/vote` - Vote on an AdSieve pattern (body `{"vote": "up"|"down"|"undo", "reason"?}`; `reason` only with `down`, one of `false_positive`, `wrong_sponsor`, `not_an_ad`, `contaminated_text`, `other`). Returns the updated pattern at once; the write to the pattern server goes through a background queue, so an unreachable or rate limited server never fails the call. A downvote turns the pattern off here and keeps it off across syncs. 409 `not_adsieve` for your own patterns, 409 `consent_required` unless consent is `contribute`, 400 `invalid_vote` or `invalid_reason`. Pattern objects carry `community_vote`, `community_vote_reason`, `community_vote_at`, `community_removal_reason`, `community_submitted_at`, `community_submit_result`, `community_variant_id` and `adsieveEditState` (`own`, `not_synced`, `unedited` or `edited`).
- `DELETE /api/v1/community-patterns/all` - Remove every AdSieve pattern and the sync history (body `{"confirm": true}`). Returns `deleted`, `comesBack` (true when consent is `receive` or `contribute`, which also resets the cursor and requests a full sync) and `nextSyncAt`.
- `GET` and `PUT /api/v1/settings/community-sync` - AdSieve consent and server settings. `GET` returns `consent` (`neither`, `receive`, `contribute` or null before an answer), `consentPromptMoved`, `enabled` (read only: consent is receive or contribute), `serverUrl`, `frequency` (`daily` or `weekly`), `nextSyncAt`, `lastRun`, `lastSuccessAt`, `lastChanged`, `lastError`, `lastSummary`, `cursor`, `categories`, `categoryBreakdown`, `communityPatternsMatchingEnabled`, `communitySnapshotsKeep`, `instanceIdSet`, `publicSubmitterId`, `cryptoReady`, `serverContract` and `writesPaused` (null, or `reason`, `server` and `pinned` while submissions and votes are paused because the server's API version differs; a server that does not report a version never pauses). `PUT` accepts any of `consent`, `serverUrl`, `frequency`, `categories`, `communityPatternsMatchingEnabled`, `communitySnapshotsKeep` and `instanceId` (64 hex characters, stored lowercase; null is a 400) and validates every field before writing any. `enabled` in the body is a 400 with code `use_consent`, `cron` a 400 with code `cron_retired`. Choosing `contribute` creates an instance ID when none is stored (409 `provider_crypto_unavailable`, nothing changed, when secret encryption is unavailable); leaving `contribute` discards unsent submissions and votes and keeps the ID; moving from `neither` or unanswered to `receive` or `contribute`, changing `categories`, or changing `serverUrl` asks for a full sync, and moving to a different host also discards unsent submissions and votes. Patterns the new server does not list are removed at the next sync, except ones you protected or edited. An API token that sends `serverUrl` or `instanceId` gets 403 with code `session_only_field` and nothing in the body is written. `serverUrl` must be `https://`; plain `http://` is accepted only for `localhost` and loopback addresses, because the instance ID is a bearer credential.
- `GET /api/v1/settings/community-sync/instance-id` - Reveal the stored instance ID as `instanceId`, or 404 `not_configured` (10 per minute, session only)
- `GET /api/v1/community-patterns/snapshots` - Saved sync-history copies of the AdSieve patterns, newest first: `{snapshots: [{id, takenAt, patternCount, cursor, serverOrigin}]}`. `serverOrigin` is the `scheme://host:port` of the AdSieve server the rows came from. Null means saved before origins were recorded: it restores unless a server change is waiting for its first full sync. An empty string means saved while such a change was waiting: it never restores. Any other value restores only when it matches the configured server. One is saved before each sync that writes, and removing all AdSieve patterns deletes them; the newest `communitySnapshotsKeep` are kept.
- `GET` and `PUT /api/v1/settings/community-sync` - Include `communitySnapshotsKeep`, the number of sync-history copies kept (integer 1 to 3, default 3). A value outside 1 to 3 or not an integer is a 400. Lowering it deletes the extra oldest copies in the same save.
- `POST /api/v1/community-patterns/snapshots/{id}/restore` - Roll the AdSieve patterns back to a snapshot. Returns `restored`, `reinserted`, `reinsertedNewId`, `removed` and `skippedProtected`. Rows keep their ids and the operator's own fields (protected flag, match stats, and an active state set by hand; a row a sync turned on or off goes back to its snapshot state); local patterns are never touched; 404 for an unknown snapshot; 409 with code `snapshot_server_mismatch` (nothing changed) when `serverOrigin` rules the snapshot out, see the list route.
- `POST /api/v1/patterns/import` - Import `{"patterns": [...], "mode": "merge"|"replace"|"supplement"}`. A row with an HTML tag, angle bracket, control character, invisible character or direction override in its text, variants, sponsor name, network id, podcast id or DAI platform is refused; the other rows still import. Returns `imported`, `updated`, `skipped`, `kept`, `deleted`, `rejectedCount`, `rejected` and `warnings` (both `{index, reasons}`, `index` is the row's position in the upload). Variants that older exports stored JSON-encoded are decoded; variants that cannot be read are skipped and listed in `warnings`, and the rest of the row still imports. A row with `source` `sponsorblock` imports as `sponsorblock` (and marks a matching stored row `sponsorblock`); any other `source` imports as `local`. A row with scope `platform` needs a `dai_platform` that is in the platform list, or the whole upload is a 400 (409 with code `patterns_upgrade_incomplete` while the patterns table upgrade has not completed); such a row matches a stored pattern only when its platform is equal too. A sponsor name that matches no existing sponsor must also pass the name rule AdSieve patterns pass (at most 60 characters and 6 words, only letters, digits and `& . ' - + ! / , ( )`), or the row is refused, as is a name that cleans to nothing, such as one made only of quotes (a blank or missing sponsor still imports without one); a name that matches an existing sponsor, ignoring case, spacing and a possessive, is not checked, so restoring a backup onto its own instance is unaffected. `merge` and `supplement` match a row to an existing pattern only when the sponsor (resolved to a sponsor record, so letter case and extra spaces do not matter), scope, network id, podcast id and text (whitespace-normalized) are all equal: `merge` writes the row's variants and category onto it, `supplement` skips it, and every other row is added. A row that matches an AdSieve pattern is skipped in both modes and that pattern is left unchanged. In `merge`, an empty value in the file leaves the stored one alone and the stored text is kept; a match that changes nothing counts in `skipped`. Blank entries in a variants list are dropped in every mode. A row identical to an earlier row in the file is counted in `skipped`. `replace` matches rows the same way: a stored pattern the file contains is updated like `merge` and keeps its id, audio fingerprint and corrections (`kept` counts them, and each also counts in `updated` or `skipped`), a stored local pattern the file does not contain is deleted with its fingerprint (`deleted`; AdSieve patterns are never matched or deleted, so a row equal to one is added as a local pattern; its corrections stay, as when one pattern is deleted), and the rest of the rows are added; `kept` and `deleted` are 0 in the other modes. A row whose text, sponsor, scope, network id, podcast id or (for platform rows) dai_platform differs from the stored pattern counts as a new pattern, so the stored one is deleted. A default export leaves out disabled patterns, so replacing from it deletes them too; tick the export option that includes disabled patterns to keep them. A `replace` upload with any refused row returns 400 with the `rejected` list and changes nothing; use `merge` to import the clean rows.
- `GET /api/v1/patterns/{id}/audio` - Audio fingerprint detail. Returns `state` (`active`, `off` or `none`), `available`, `matchable`, `length`, `createdAt`, `counts` (`matches`, `rejected`, `outOfScope`), `meanSimilarity`, `lastMatchedAt`, `historyBackfillPending` and `markerIndexPending`. `matchable` is false when the fingerprint cannot match under the current minimum coverage setting; it is true when there is no fingerprint. `waitingForReview` is true while the pattern waits for its automatic cleanup review: it does not match yet, and the transcript search behind `addSource` is skipped. `historyBackfillPending` means the upgrade is still filling match history, so counts are not final. `markerIndexPending` means the upgrade is still indexing stored markers, so `addSource` can miss older episodes until it finishes. Rejected matches count only toward `rejected`, not `matches`, `meanSimilarity` or `lastMatchedAt`. Source fields use `podcastSlug`, `episodeId`, `start` and `end`. `builtFrom` and `addSource` also report `available`:
  - `builtFrom`: the recorded origin, even after its original audio expires. For older fingerprints with no recorded origin, it falls back to the newest retained, non-rejected match in scope.
  - `source`: the span used for preview playback.
  - `editSource`: the newest retained, non-rejected match in scope, falling back to the recorded origin. The editor uses this span; rebuilding records it as the new origin. Null when no source is available.
  - `addSource`: only for a pattern with no fingerprint. Uses the pattern's own marker in its origin episode if that episode retains its original; a pattern with no podcast finds the origin by episode id within its scope. Otherwise, searches the 5 most recently processed episodes with a retained original and a confirmation, creation or boundary correction for the pattern, then the 5 most recent in-scope episodes with a retained original and an accepted marker of the pattern, or a text-match or fingerprint member of a merged marker, whose own span is used. An episode with a false-positive correction for the pattern is skipped. Uses the pre-trim span of a reviewer-adjusted marker and the earliest marker when several qualify. When no marker source with a retained original exists, it searches the transcripts of up to 10 of the newest in-scope episodes that keep their original, those whose markers name the pattern's sponsor first and then the newest, for the pattern's own text and returns the first matched span, skipping episodes with a false-positive correction and spans that overlap a rejected marker. Null when neither search finds a source.
- `PUT /api/v1/patterns/{id}/audio` - Turn audio matching on or off with `{"enabled": true}`. Text matching is not affected. A non-boolean `enabled` is a 400, and a pattern with no fingerprint is a 404 with `code: no_audio`
- `DELETE /api/v1/patterns/{id}/audio` - Delete the fingerprint and its match history and keep the pattern. Automatic detection does not rebuild the audio afterwards. Answers `{"deleted": true}`, or 404 with `code: no_audio`
- `POST /api/v1/patterns/{id}/audio/rebuild` - Rebuild the fingerprint from `{"podcastSlug", "episodeId", "start", "end"}`, all required. A bad span or body is a 400, and so is a span longer than 600 seconds. An unknown pattern or episode is a 404. A span that runs past the end of the file is cut to the audio that was decoded, and `length` and `builtFrom.end` report the cut span. The pattern's match history is kept. A span that cannot be stored answers 200 with `fingerprintStored: false` and `fingerprintSkippedReason` (`original_not_retained`, `segment_too_short`, `not_distinctive` or `fingerprint_failed`), the same two fields the corrections route returns. The response is the audio detail object with those two fields added at the same level
- `GET /api/v1/patterns/{id}/audio/matches` - Match history of a pattern's audio, newest first, paged with `page` and `perPage` (default 10, at most 50). A page past the end is lowered to one page after the last, so the response `page` can differ from the one asked for. Each row has `id`, `episodeId`, `podcastSlug`, `episodeTitle`, `start`, `end`, `similarity`, `coverage`, `storedLength`, `inScope`, `audioOnly`, `rejected`, `available` (the episode's original is still retained) and `createdAt`. The response also carries `page`, `perPage` and `total`
- `POST /api/v1/patterns/deduplicate` - Merge near-duplicate patterns. A removed duplicate can pass its fingerprint and history to the keeper only when the keeper is active, has no fingerprint and has not had its audio deleted
- `GET /api/v1/patterns/merge-suggestions` - Same-sponsor near-duplicate clusters that could fold into one row. Compares your own patterns (local and imported); AdSieve patterns never appear
- `POST /api/v1/patterns/merge` - Fold patterns into one. Returns 409 when the request mixes your own and AdSieve patterns
- `GET /api/v1/patterns/{id}/audio/preview` - Play the source span of a pattern's audio as mp3 (Range requests work). Optional `matchId` plays that match instead of the newest retained one. The slice is capped at 600 seconds. A rejected match is never the default source, but its `matchId` plays it from the history list. A `matchId` that is not digits or has more than 18 digits is a 400, and an unsatisfiable `Range` is a 416. At most two slices are encoded at once per process, so a third request answers 503 with `Retry-After: 2`. A slice just encoded is kept for 120 seconds, so Range requests and seeks do not encode it again. Expired slices are dropped on every read and insert, and the cache holds at most 4 slices and 64 MiB per process, evicting the oldest first. A slice larger than 64 MiB is served but not kept. The response is sent with `Cache-Control: no-store`. A pattern with no fingerprint answers 404 with `code: no_audio`, and one whose source episodes no longer keep their originals answers 404 with `code: original_not_retained`
- `GET /api/v1/patterns/cleanup` - Pattern cleanup settings plus live state, pending suggestion counts by kind, `sponsorPending` for sponsor-name suggestions, and `run` (`{id, patternsDone}` for the run holding the lock, else null; `patternsDone` moves as patterns are reviewed). See [Pattern Cleanup](pattern-cleanup.md#api)
- `PUT /api/v1/settings/pattern-cleanup` - Update pattern cleanup settings (`enabled`, `autoApplyNew`, `cron`, `batchSize`, `unusedDays`, `provider`, `model`)
- `POST /api/v1/patterns/cleanup/run` - Start a cleanup batch; `{"force": true}` forces a recheck of all active learned patterns. `{"patternIds": [...]}` (1 to 1000) reviews exactly those patterns, your own and AdSieve patterns you have edited, and refuses an unedited AdSieve pattern with 400 `not_edited` (every id is checked before anything starts). More than 50 ids run as consecutive runs of 50 on one background worker, and the response adds `batches`; progress is the `selection` block of `GET /api/v1/patterns/cleanup`. Returns 202 with `{"runId"}`, 400 for invalid input, or 409 if a run or selection is already in progress or, with `code: llm_disabled`, while the LLM provider is `none`; rate limited to 6/hour, one charge per request however many batches it takes
- `GET /api/v1/patterns/cleanup/runs` - Recent scheduled and manual pattern cleanup runs, newest first; `?trigger=new_patterns` (or `schedule`, `manual`) lists runs started that way, including the new-patterns pass
- `GET /api/v1/patterns/cleanup/suggestions` - List suggestions by `status` and `kind`, paginated with `limit` and `before_id`
- `POST /api/v1/patterns/cleanup/suggestions/{id}/approve` - Approve one suggestion, applying it to the pattern in place. If the pattern changed, was disabled or was deleted since the suggestion was made, the suggestion is cleared from the pending list and the call returns 409 `stale_suggestion` (the bulk result item carries the same `error`). A split or trim also rebuilds audio fingerprints after it is saved, and the response carries `fingerprintStored` and `fingerprintSkippedReason` when audio was involved. A trim switches the old fingerprint off in the same transaction as the text change, so it never matches the removed text; the fingerprint and its match history are kept and `applied.audioDisabled` is true (with `applied.audioDisabledDigest`). A successful rebuild turns the new fingerprint on and sets `applied.audioDisabled` back to false. With no retained source, `fingerprintSkippedReason` is `audio_turned_off`; when the rebuild fails it stays the failure reason, and `applied.audioDisabled` stays true. Undo switches the fingerprint back on only if it is still off and unchanged, and then sets `applied.audioDisabled` to false; a split is unaffected. Each outcome is also logged and kept on the suggestion as `applied.audioOutcomes` (`applied.undoAudioOutcomes` after an undo); a trim also lowers the pattern's stored duration and records `applied.previousAvgDuration` and `applied.fittedAvgDuration`; undo restores the former only if the duration still equals the latter
- `POST /api/v1/patterns/cleanup/suggestions/{id}/reject` - Reject one suggestion; always allowed while pending, including when the pattern changed (the pattern is then not marked reviewed)
- `POST /api/v1/patterns/cleanup/suggestions/{id}/undo` - Undo an approval; 409 on a conflicting later edit. Undoing a trim rebuilds the earlier fingerprint and also reports `fingerprintStored`
- `POST /api/v1/patterns/cleanup/suggestions/bulk` - Approve or reject several suggestion ids at once. Each approved split or trim carries audio like a single approve, and its result item has `fingerprintStored` and `fingerprintSkippedReason`
- `GET /api/v1/patterns/cleanup/sponsor-suggestions` - List sponsor-name suggestions by `status` and `kind` (`sponsor_rename`, `sponsor_merge`, `sponsor_not_sponsor`), paginated with `limit` and `before_id`. They are kept apart from the pattern suggestions. Each row's `sponsor.patternCount` is the number of patterns a merge would move. See [Pattern Cleanup](pattern-cleanup.md#sponsor-names)
- `POST /api/v1/patterns/cleanup/sponsor-suggestions/{id}/approve` - Approve one sponsor-name suggestion. A rename keeps the old name as an alias; a merge moves the row's patterns, corrections and aliases to the target and retires the row; not a sponsor retires the row and keeps its patterns. 409 `stale_suggestion` (and the suggestion is cleared) when a row changed or the new name was taken, `invalid_transition` when it is not pending
- `POST /api/v1/patterns/cleanup/sponsor-suggestions/{id}/reject` - Reject one sponsor-name suggestion
- `POST /api/v1/patterns/cleanup/sponsor-suggestions/{id}/undo` - Undo an approval, restoring both rows and every pattern and correction it moved; 409 when a later approval or a later edit conflicts, with the reason in `details`, for example that another sponsor took the old name of a renamed sponsor
- `GET /api/v1/platforms` - List the active ad-insertion platforms (`id` and display `name`) a pattern can be limited to with scope `platform`. Read only
- `GET /api/v1/sponsors` - List/create/update/delete sponsors (full CRUD). Each sponsor carries `origin`: `sync` for a sponsor created by a sync, `null` for one made locally; a sync sponsor becomes local when you edit it or name it in a correction. Creating or renaming a sponsor to a name another sponsor uses, or holds as an active alias (ignoring case), returns 409
- `GET /api/v1/search?q=query` - Full-text search across all content, grouped into shows, episodes, transcripts, patterns and sponsors. Optional `groups` (comma-separated subset of those five, default all) limits which are computed; an unrequested group is returned empty rather than omitted. Names are case-sensitive, empty tokens from a stray comma are ignored, and duplicates are tolerated. A query shorter than two characters returns every group empty. A request that sends the removed `type` parameter gets a 400
- `GET /api/v1/episodes/processing` - List episodes currently processing
- `POST /api/v1/episodes/processing/cancel-all` - Cancel every active run and clear the waiting queue (failed rows stay for the automatic retry); the response reports `activeRequested`, `queueRowsClosed` (durable queue rows) and `displayEntriesRemoved` (the waiting display list) separately
- `GET /api/v1/history` - Processing history with pagination and export
- `GET /api/v1/history/downloads` - Episode download history with filters, sorting and pagination; see [Download History](download-history.md)
- `GET /api/v1/stats/reviewer` and `GET /api/v1/stats/addressing` - Reviewer and addressing statistics, each with a `byMode` block per addressing mode
- `GET /api/v1/stats/dashboard` - Aggregate stats (avg/min/max time saved, ads, cost, tokens) with optional podcast filter
- `GET /api/v1/stats/by-day?tz=` - Episodes processed by day of week (`dayIndex` 0 is Sunday). Weekdays are those of the `tz` zone (an IANA name such as `Europe/Stockholm`); without a valid `tz` the days are UTC. An invalid `tz` is ignored, never a 400
- `GET /api/v1/stats/by-podcast` - Per-podcast stats (ads, time saved, tokens, cost)
- Every Stats route that takes `from`/`to` (`model-usage`, `episode-costs`, `llm`, `systemone`, `cleanup`, `audio-matching`, `ledger-filter-options`) also accepts `tz`. A date means the whole local day in that zone, converted to UTC instants with the zone's DST rules, so a day on a clock-change date is 23 or 25 hours long. Whole days follow the viewer's time zone: pass `tz` (an IANA name such as `Europe/Stockholm`). Without a valid `tz` the days are UTC; the server's `TZ` environment variable is not used. An invalid `tz` is ignored, never a 400.
- `GET /api/v1/stats/audio-matching?from=&to=&podcastSlug=&tz=` - Audio fingerprint matching counts as `{patternsWithAudio, patternsTotal, audioMatches, foundByAudioOnly, notThisAd, historyBackfillPending}`; `historyBackfillPending` is true while the one-time fill of match history from older episodes is still running after an upgrade. `audioMatches` and `foundByAudioOnly` count match history rows created in the period that are not marked "not this ad", and `notThisAd` counts rows marked that way whose rejection time is in the period. They are the same rows the per-pattern audio history lists, so these totals agree with the pattern counts. `patternsTotal` counts active patterns and `patternsWithAudio` those with an enabled fingerprint. With `podcastSlug`, rows are limited to that feed and the pattern counts cover the patterns whose scope applies to that feed, by the rule the matchers use. An unknown `podcastSlug` answers 200 with zeros. `from` is the start of a day in the `tz` zone and `to` includes the whole day it names, as on the other ledger Stats routes. Whole days follow the viewer's time zone: pass `tz` (an IANA name such as `Europe/Stockholm`). Without a valid `tz` the days are UTC; the server's `TZ` environment variable is not used. An invalid `tz` is ignored, never a 400. A value that is not a date or ISO 8601 timestamp is a 400
- `GET /api/v1/stats/sponsorblock` - What SponsorBlock marks did on this instance, from stored episode data only, as `{votingEnabled, voteBlockReason, episodesWithMarks, segmentsUsed, secondsRemoved, segmentsByCategory, episodesWaiting, episodesWatching, episodesExhausted, submissions, votes}`. `submissions` is `{submitted, duplicate, failed}` and `votes` is `{up, down, failed}`. The call sends nothing.
- `GET /api/v1/stats/adsieve` - What AdSieve patterns did on this instance, from local records only, as `{consent, enabled, contributing, adsCut, secondsSaved, patternMatchedAds, topSponsors, patternsHeld, patternsByCategory, patternsMatched, patternsNeverMatched, upvotesSent, downvotesSent, downvoteReasons, contributed, protectedPatterns, editedPatterns, removedAfterKeeping, since}`. `consent` is `neither`, `receive`, `contribute` or null, and `enabled` is true when the instance receives patterns. `patternsMatched` counts the held AdSieve patterns that matched on or after `since`, the window the ad counts use, and `patternsNeverMatched` counts those with no match at any date. A pattern that matched before `since` is in neither, so the two need not add up to `patternsHeld`. The ad counts are lifetime totals from a log written once per cut ad with the pattern's source as it was at cut time, so a later sync or removed pattern cannot erase them, and deleting an episode or feed keeps them while dropping the link to it. The votes and contribution outcomes come from a ledger that outlives the send queue and counts sends over time, not current votes; it is kept when consent or the server URL changes. The pattern fields are zero unless `enabled`, and the vote and contribution fields are zero unless `contributing`. Both count from `since`, the upgrade that added them, and start from the votes and results the pattern rows held then; a vote queued at the upgrade counts when it sends. The call sends nothing.
- `GET /api/v1/status` - Current processing status with an ETag; the browser polls every 2 seconds and backs off to 30 seconds after failures
- `GET /api/v1/status/stream` - Authenticated SSE compatibility endpoint, limited to 30 seconds and bounded worker slots; an API token can open it and the stream ends if the token is revoked
- `GET /api/v1/system/updates` - Latest stable and edge release info from GitHub Releases, cached 6 hours in-process (`?refresh=true` forces a live fetch, throttled to once per 30 seconds); returns 502 if GitHub is unreachable
- `GET /api/v1/system/token-usage` - LLM token usage and cost breakdown by model
- `GET /api/v1/system/model-pricing` - All known LLM model pricing rates
- `POST /api/v1/system/model-pricing/refresh` - Force refresh pricing from provider source; returns 409 `llm_disabled` while the LLM provider is none (the background refresh also makes no request then)
- `GET /api/v1/system/queue` - Auto-process queue status
- `POST /api/v1/system/vacuum` - Trigger SQLite VACUUM to reclaim disk space
- `GET /api/v1/changelog` - Released changelog sections, newest first (`limit` 1 to 50, default 10, larger values clamp); optional `since` X.Y.Z keeps only newer sections; 400 on a malformed `since` or `limit` below 1. Drives the What's new dialog
- `GET /api/v1/system/status` - Active Podping node, per-node HTTP status, and manual check progress. Also `patternServer` (null while AdSieve consent is unset or `neither`; otherwise `mode`, `reachable`, `reachableDetail` (a fixed reason when `reachable` is false), `checkedAt`, `lastSuccessAt`, `lastChanged`, `holdUntil`, `holdSince`, `outboxCount`, `contractCompatible` (true, false, or null while the server's version is unknown) and `writesPaused` (true while a version mismatch pauses submitting and voting), cached for 15 seconds). Add `?probe=1` to let the read check the AdSieve server: when the last check is over 5 minutes old, consent allows and no rate-limit hold is active, it sends one `GET /health/ready` at most once every 5 minutes per worker process, and records the result. The read waits at most 5 seconds for the check; a slower one finishes in the background and shows on the next read. The request times out after 4 seconds each for connecting, for the headers and for the body. Without `probe=1` the read sends nothing. Includes worker-scoped SQLite WAL, checkpoint, transaction, and busy diagnostics
- `POST /api/v1/system/podping/check` - Check every Podping RPC node without changing the listener's active node; the request is deduplicated while a check is running
- `POST /api/v1/system/database/checkpoint` - Run a WAL checkpoint; the optional JSON body `{"mode": "passive" | "truncate"}` defaults to passive, and truncate also shrinks the WAL file. Returns 400 for any other mode, 409 when active readers prevent completion, and 503 when SQLite fails to run it
- `GET /api/v1/system/diagnostic-export` - Download bounded operational diagnostics for an optional UTC `start`/`end` range (24 hours at most). Each event has time, level, category, source file and line; warnings and errors also carry the static `message` template as written in the source and the `exception` class name. Logged values, exception text, prompts, transcripts, identifiers, secrets and URLs are never included. Rate limited to 6/hour
- `GET /api/v1/system/backup` - Download an encrypted SQLite backup by default. Returns 409 when encryption is unavailable; `encrypted=false` explicitly requests plaintext. See the [security guide](security-and-storage.md#database-backup-sensitivity)
- `POST /api/v1/system/db-backup/run` - Run a scheduled-style backup now, writing a plain SQLite snapshot to the configured destination (rate limited to 6/hour; 409 with the reason if one is already running or the configured destination is not usable)
- `GET/PUT /api/v1/settings/db-backup` - Get or update scheduled backup settings (`enabled`, `cron`, `dest`, `keepCount`). GET also returns `destError`, the reason a stored destination is refused (null when usable); a refused destination is never written to and the failed run records the same text in `lastError`
- `GET/PUT /api/v1/settings/provider-budget` - Read or update durable provider admission settings and current reserved/spent amounts
- `GET /api/v1/settings/provider-budget/currencies` - List supported ISO display currencies
- `GET /api/v1/settings/provider-budget/rate/{currency}` - Fetch a current USD reference rate and optional converted preview amounts
- `GET /api/v1/feeds/subscriber-keys` - List every subscriber key across all feeds with its feed slug and title, never a secret
- `GET/POST /api/v1/feeds/{slug}/subscriber-keys` - List scoped subscriber credentials or create one; the secret and feed URL appear only in the create response
- `DELETE /api/v1/feeds/{slug}/subscriber-keys/{id}` - Revoke one scoped subscriber credential without changing global or sibling credentials
- `DELETE /api/v1/feeds/{slug}/subscriber-keys/{id}/record` - Delete the audit record for a revoked key. Active keys return 409; deleting the record never revalidates the token.
- `GET /api/v1/settings` - Get current settings (includes LLM provider, API key status). `reviewerNeedsLlm` is true when the reviewer is on but its route resolves to System One, so it does not run. `llmEnabled` is false when `llmProvider` is `none`. `reviewLinksInNotes` reports whether served episode descriptions carry the review and rate links; set it with `PUT /api/v1/settings/ad-detection`. `feedItunesBlock` reports whether every served feed carries `itunes:block` (default on) and is set the same way. Full show notes from the source feed are served as `content:encoded` with the same chapter block (`chaptersInNotes`) and timestamp shift, while `description` keeps the summary. `queueOrder` (`queued`, `oldest_first`, `newest_first`) sets the default processing order of queued episodes within one priority. The entries for the four fingerprint numbers, `sessionLifetimeHours` and `sessionRememberDays` also carry `min` and `max` (and `step` for the fingerprint numbers), and `queueOrder` carries `options`, so a client can build its inputs from the response.
- `GET/PUT /api/v1/settings/retention` - Get or update retention configuration. `retentionDays` controls how long the processed audio survives; `originalRetentionDays` controls the pre-cut original separately. Server clamps `originalRetentionDays` to `retentionDays` on save. `unfetchedRetentionDays` (0 to 3650, default 0 = off) keeps a processed episode no client has downloaded past the normal window, and `fetchedRetentionGraceDays` (0 to 365, default 3) keeps a downloaded one after its first download; a value outside its range or a non-integer is a 400 and nothing is saved. Omitted fields keep their value. See [Unfetched-episode retention](configuration.md#unfetched-episode-retention).
- `GET/PUT /api/v1/settings/audio` - Toggle whether originals are kept for ad editor review (`keepOriginalAudio`)
- `GET/PUT /api/v1/settings/processing-timeouts` - Soft and hard processing timeouts in seconds
- `GET/PUT /api/v1/settings/update-check` - Get or update the update-check settings (`enabled` for the daily auto-check, `channel`: `stable` or `edge`)
- `GET /api/v1/feeds/{slug}/episodes/{id}/original.mp3` - Stream the retained pre-cut audio (used by ad editor Review mode)
- `PUT /api/v1/settings/ad-detection` - Update ad detection config. `llmProvider` accepts `none` to run episodes with the model-free detectors only (no key, base URL or model needed; saved keys and models are kept); `secondaryProvider` and `failoverLlmProvider` reject it. `reviewProvider`, `reviewModel`, `failoverLlmReviewModel` or a provider change that routes the reviewer to System One or TypeSafe is a 400 ("System One cannot be used for the reviewer. Choose an LLM provider."). Includes a partial `modelPricingOverrides` map. Each model entry has input and output prices in USD per 1 million tokens; `null` removes an override. The audio fingerprinting fields are `fingerprintEnabled` (boolean) and the numbers `fingerprintMatchStrictness` (0.65 to 0.95, default 0.65), `fingerprintMinCoverage` (0.1 to 1, default 0.5), `fingerprintGapToleranceS` (0 to 15 seconds, default 3.5) and `fingerprintMinAdLengthS` (3 to 30 seconds, default 5). A value outside its range, a string, a boolean in place of a number, or NaN or Infinity is a 400 that names the field and its range, and nothing in the request is saved. `GET /api/v1/settings` returns each as `{value, isDefault}` with the defaults in `defaults`, `POST /api/v1/settings/ad-detection/reset` restores them, and config export and import carry them. They work the same when `llmProvider` is `none`. A change affects later runs and re-detection and never re-fingerprints stored ads. `audioAnalysisEnabled`, `spliceEvidenceEnabled` and `transcribeRawApiChunks` (booleans; a non-boolean is a 400) switch the local audio analysis stage, the splice detector and stream-copied MP3 chunks for the API transcription backend. They are returned by `GET /api/v1/settings` as `{value, isDefault}`. See [Local processing switches](configuration.md#local-processing-switches). `queueOrder` (`queued`, `oldest_first`, `newest_first`) sets the default processing order of queued episodes within one priority. `snipShortAsks` (`true`, `false` or `null`; `null` resets to the default, off) turns on detection of short host asks and sponsor thanks (each flagged marker follows its category's action), and the response echoes it when sent. Markers it flags carry `short_ask: true` in episode detail. `holdForReview` (`true`, `false` or `null`; `null` resets to the default, off) controls whether uncertain detections are held for review; the response echoes it when sent. Upgraded installs start with `true`. `localModelIdleUnloadSeconds` (integer, 10 to 3600 seconds, default 1800) sets how long the local transcription model stays on the GPU after its last transcription. It applies without a restart and is returned by `GET /api/v1/settings` as `{value, isDefault}`. A value outside the range or a non-integer is a 400. `heldWidenSeconds` (0 to 120 seconds, default 0) widens how far past the reviewed span a held ad's edges may be moved and makes an adjust approve the held ad at once; it is global, returned by `GET /api/v1/settings` as `{value, isDefault}`, and a value outside the range or a non-number is a 400. `adaptiveRefreshEnabled` (boolean, default true) and `adaptiveRefreshMaxMinutes` (integer from `rssRefreshIntervalMinutes` to 1440, default 60) control adaptive per-feed refresh; `GET /api/v1/settings` returns both as `{value, isDefault}`, and a bad value is a 400. See [Feed Refresh and Podping](configuration.md#feed-refresh-and-podping). `dormantFeedDays` (integer, 0 to 3650, default 0 = off) pauses auto-processing for a feed no client has fetched in that many days; `GET /api/v1/settings` returns it as `{value, isDefault}`, and a value outside the range or a non-integer is a 400. See [Dormant feeds](configuration.md#dormant-feeds). `affectedRunsAction` (`requeue` or `cancel`, default `requeue`; anything else is a 400 and nothing is saved) says what to do with running jobs bound to an account the save replaces, which is a changed endpoint for a provider type, a changed endpoint for the secondary provider, or a changed secondary provider type. `affectedRunsCancelIds` (a list of run id strings, optional) limits a `cancel` to those runs: every other affected job is requeued and ids that match no affected job are ignored. Without it, `cancel` applies to every affected job, which is how the provider routes have always worked. The Settings page always sends the ids it showed, so a job that started after the list was shown is requeued, not cancelled. A non-list or non-string entry is a 400, as is a request body that is not a JSON object. The choice is applied when the save commits, the same way as on `PUT` and `DELETE /api/v1/settings/providers/{provider}`, and a save that fails validation cancels nothing. A save that moves no account ignores it and leaves running jobs alone. When an account moved, the response carries `accountChanged: true` and `affectedRuns` (`count`, `cancelled`, `requeued`, `action` (the `affectedRunsAction` you sent, `requeue` by default; each run's own `action` and the counts say what happened), and `runs`, each with its own `action`). Choosing a different primary provider type moves no job. `parakeetCpuWorkers` (integer 1 to 16, default 1) sets how many Parakeet 30 second windows decode at once on CPU, at about 0.4 GB more RAM per extra window, and applies from the next transcription; `GET /api/v1/settings` returns it with the read-only `parakeetCpuWorkersApplies`, true only while the backend is local Parakeet on CPU. `tailRetranscribeMinSeconds` and `tailRetranscribeMaxSeconds` (numbers of seconds from 0 to 7200, defaults 10 and 600) set the length range of an untranscribed episode tail that is re-transcribed without voice-activity filtering; a minimum above the maximum is a 400. `whisperCpuThreads` (integer 0 to 64, default 0, seeded from `WHISPER_CPU_THREADS`) sets the threads local faster-whisper uses on the CPU, where 0 keeps the engine default of 4. A value outside the range or a non-integer is a 400. It is ignored on CUDA, and a change reloads the model on the next transcription. `GET /api/v1/settings` also returns the read-only `whisperCpuThreadsApplies`, true only when the backend is local faster-whisper and the selected device is CPU (a load-time fall back from CUDA to CPU still uses the count, and the flag does not show it). `gpuTranscribeMaxConcurrent` (integer 1 to 8, default 1, seeded from `GPU_TRANSCRIBE_MAX_CONCURRENT`) caps local CUDA decodes at once and applies from the next transcription; `GET /api/v1/settings` also returns the read-only `gpuTranscribeMaxConcurrentApplies`, true only when the transcription device is CUDA. `whisperDevice` (`auto`, `cpu` or `cuda`, seeded from `WHISPER_DEVICE`) picks the device for both local backends: `auto` uses CUDA when a GPU is usable, and `cuda` returns 400 when none is (`whisperDeviceCudaAvailable` in `GET /api/v1/settings` reports it). A change reloads the local models on the next transcription and never interrupts a run in progress. It is the configured value; the status endpoint's `whisperDevice` stays the effective device. `reasoningFallbackLevel` (`auto`, `low` or `none`, default `auto`; anything else is a 400) sets the level of the first retry when a window uses its whole output budget on reasoning (`auto` means `none` on the native Ollama provider and `low` elsewhere), and is returned by `GET /api/v1/settings` as `{value, isDefault}`. See [Reasoning exhaustion](configuration.md#retry-when-reasoning-uses-the-whole-output-budget). Display preferences for the web UI are stored here too and returned by `GET /api/v1/settings` with the usual `{value, isDefault}` shape: `dateFormat` (`auto`, `mdy`, `dmy`, `iso`), `timeFormat` (`auto`, `12h`, `24h`) and `weekStart` (`auto`, `sunday`, `monday`, `saturday`, `friday`). All three default to `auto`, which follows the browser locale; any other value is a 400. `audioCueBlockReachSeconds` (0 to 600, default 0 = off) sets the global cue block reach; see [Block reach](audio-cues.md#block-reach).
- `GET /api/v1/settings/providers/{slot}/affected-runs` - Running jobs a save would act on for the `primary` or `secondary` slot. Pass the save's pending values as query parameters (`openaiBaseUrl`, `systemoneBaseUrl`, `secondaryProvider`, `secondaryProviderBaseUrl`, and the `providerB` and `providerBBaseUrl` aliases; an empty `systemoneBaseUrl`, `secondaryProvider` or `secondaryProviderBaseUrl` means cleared, and an empty `openaiBaseUrl` is rejected by the save) and it returns the jobs bound to every account in that slot the change would alter, including a sibling provider type that reads the same endpoint, which is the same set `PUT /api/v1/settings/ad-detection` acts on. Without them it returns the jobs bound to the slot's current account. Each run carries `runId`, `slug`, `episodeId`, `title`, `podcastTitle`, `state`, `slot`, `provider` and `phases`. `PUT` and `DELETE /api/v1/settings/providers/{provider}` take the same `affectedRunsAction` and `affectedRunsCancelIds` and return `accountChanged` and `affectedRuns` when the write moved an account.
- `GET /api/v1/settings/models` - List available AI models from current provider (empty while the provider is `none`). Optional `?slot=` picks the credential slot to probe: `primary` (default), `secondary`, `failover`, or the `a`/`b` aliases for primary/secondary.
- `POST /api/v1/settings/models/refresh` - Force refresh model list from provider (the primary slot returns an empty list while the provider is `none`). Optional JSON body `{"slot": "primary" | "secondary" | "failover" | "a" | "b"}` picks the credential slot (default primary).
- `GET /api/v1/failover` - Current state, probe results, policy, and recent events for every failover target. See [Failover](failover.md#manual-control).
- `POST /api/v1/failover/{target}/trigger` - Manually switch `target` (`llm-a`, `llm-b`, or `transcriber`) onto its failover configuration. Body `{"reason": "..."}` is optional. 409 when that target has no failover configured.
- `POST /api/v1/failover/{target}/cancel` - Manually switch `target` back to its own configuration.
- `POST /api/v1/failover/probe` - Run a health probe for every enabled target immediately and return the results. LLM targets are skipped while the LLM provider is `none` and report `reachable` null with the detail "LLM disabled" (also in `GET /api/v1/failover`) instead of their older results.
- `POST /api/v1/settings/providers/failover/test-connection` - Test the shared LLM failover provider's connection, the same contract as the secondary provider test.
- `POST /api/v1/settings/providers/failover-whisper/test-connection` - Test the transcriber failover connection, including the sample-audio upload.
- `GET/PUT /api/v1/settings/processing-schedule` - Weekly window for starting new runs: `enabled`, `start` and `end` (`HH:MM`, 24-hour), `days` (`mon` to `sun`, the days a window starts). Times are read in the instance time zone (`notification_timezone`). An `end` at or before `start` runs past midnight. The response adds read-only `timezone`, `open` and `nextChangeAt`. Runs in progress finish; everything else, including manual Reprocess and play-triggered starts, waits in the queue until the window opens.
- `GET/PUT /api/v1/status/processing-admission` - Pause or resume new processing runs (survives restarts)
- `POST /api/v1/settings/rate-limit-hold/reset` - Clear every active rate-limit hold without disabling the hold feature
- `GET/POST/PUT/DELETE /api/v1/settings/webhooks` - Webhook CRUD
- `POST /api/v1/settings/webhooks/{id}/test` - Fire test webhook
- `POST /api/v1/settings/webhooks/validate-template` - Validate and preview a payload template. Optional `contentType` (default `application/json`): a `text/*` type previews values unescaped, any other type previews them JSON-escaped
- `GET/PUT /api/v1/settings/notifications/email` - Email notification settings
- `POST /api/v1/settings/notifications/email/test` - Send a test email

### Queue hold state

`GET /api/v1/status` and every frame of `GET /api/v1/status/stream` carry a `hold` block saying why the queue is not moving. It reports what the maintenance tick last observed and never probes a service itself, so polling it makes no provider or Whisper request.

```json
{
  "hold": {
    "queuePaused": true,
    "holdUntil": "2026-01-01T12:30:00Z",
    "holdSince": "2026-01-01T11:45:00Z",
    "offlineHeld": 2,
    "offlineServices": [
      {"service": "whisper", "held": 2, "reachable": false, "checkedAt": "2026-01-01T11:58:00Z"}
    ]
  },
  "jobs": [
    {
      "slug": "my-favorite-podcast",
      "episodeId": "a1b2c3d4e5f6",
      "title": "Episode 42: The Answer",
      "podcastName": "My Favorite Podcast",
      "stage": "pass1:transcribing",
      "progress": 35,
      "startedAt": 1767261900,
      "elapsed": 120,
      "stageDetail": {"processed": 894, "total": 2706, "unit": "seconds"}
    }
  ],
  "whisper": {
    "enabled": true,
    "backend": "openai-api",
    "active": true,
    "inactiveReason": null,
    "capacity": 4,
    "inFlight": 2,
    "transcribingEpisodes": 1,
    "maxEpisodes": {"configured": 2, "effective": 2},
    "leader": true
  }
}
```

`queuePaused` is true only while a rate-limit hold is stopping new claims; `holdUntil` is the provider's own reset time and `holdSince` is when the pause began, both null once the reset has passed. An offline wait parks specific episodes and leaves the rest of the queue running, so it never sets `queuePaused`. `offlineHeld` counts every episode deferred outside the rate-limit hold, including any service `offlineServices` does not break out. `offlineServices` also carries a `sponsorblock` entry while YouTube feeds are on and the SponsorBlock API is unreachable or YouTube episodes are waiting on it; its `held` counts those episodes and it is not part of `offlineHeld`. That entry also carries `waiting`, up to three of those episodes (`slug`, `episodeId`, `title`, `state`, `nextCheckAt`, `attempts`), soonest next check first. It is empty while SponsorBlock is unreachable. A service's `reachable` is `null` until the tick has probed it once, which means "not checked yet" rather than "up".

Both frames also carry `processingSchedule`: `{"enabled": true, "open": false, "nextChangeAt": "2026-01-01T22:00:00Z"}`. While `open` is false the queue holds new starts (a queued entry's `admission.reason` is `outside_schedule` and `resumesAt` is `nextChangeAt`). `nextChangeAt` is null when the schedule is disabled or never closes.

`jobs` lists every running job, oldest first, with the same fields as `currentJob`, which stays as the oldest one. `stageDetail` is null unless a long stage reports sub-progress: during transcription it carries `processed` and `total` in `seconds` of audio (local decode) or `chunks` (remote API with parallel chunks), and it is cleared when the stage changes. It never changes `progress`. `whisper` is the pool snapshot: whether it is on and active, the request cap, and how many requests and episodes are in flight. Pool counters are per gunicorn worker, so `inFlight` and `transcribingEpisodes` are only meaningful when `leader` is true; a non-leader worker always reports those as 0.

Both frames also carry a `patternServer` block, `{"holdUntil": "...", "holdSince": "..."}` while the AdSieve pattern server rate limit is active and null otherwise. It is separate from `hold` and never pauses the queue. They also carry a `failover` block: `{"active": ["llm-a"], "targets": {"llm-a": {"active": true, "source": "auto", "since": "2026-01-01T12:00:00Z"}, "llm-b": {...}, "transcriber": {...}}}`. `active` lists the targets currently on their failover configuration; `targets` gives every target's state regardless. See [Failover](failover.md) for what drives a switch. `GET /api/v1/system/status` additionally carries `failover.targets` (with the `configured` flag) and `failover.probes` (the health-probe results behind auto-trigger and auto-recovery).

### API tokens

Scripts and integrations can use a long-lived token instead of a session cookie. Create one under Settings > Data and security > Security, or with `POST /api/v1/auth/tokens` from a signed-in session (`{"name": "home-assistant"}`). The response holds the plaintext `token` once; it cannot be read again. Tokens need an application password, so creating one on an open instance returns 409.

```bash
# Read configuration
curl -H "Authorization: Bearer mp_your-token-here" http://your-server:8000/api/v1/feeds

# Export runtime configuration (includes provider keys)
curl -H "Authorization: Bearer mp_your-token-here" \
  -o minuspod-runtime-config.json http://your-server:8000/api/v1/system/config-backup
```

- A token authenticates a request by itself. No CSRF header is needed, and a session cookie sent with it is ignored.
- A missing, unknown, revoked or malformed `mp_` token returns 401 and does not fall back to the cookie. Failed attempts count toward an IP lockout of their own, separate from the password login: bad tokens never lock the login, and failed logins never block a valid token.
- A token cannot create, list or revoke tokens, set, change or remove the password, log out, rotate the provider passphrase, reveal the SponsorBlock user ID, or import configuration. Those return 403 and need a signed-in session.
- A token can export configuration, including the provider keys in `config-backup`, and download encrypted database backups (`GET /api/v1/system/backup`). It cannot download an unencrypted database (`encrypted=false` returns 403) or restore one. Treat a token like your password. A token can trigger a backup to the configured destination (`POST /api/v1/system/db-backup/run`) but cannot change backup settings, which need a session.
- `GET /api/v1/auth/tokens` lists active tokens (id, name, prefix, `createdAt`, `lastUsedAt`). `DELETE /api/v1/auth/tokens/{id}` revokes one and `DELETE /api/v1/auth/tokens` revokes all of them (session only). `lastUsedAt` updates at most every 5 minutes.
- Changing the password revokes tokens unless the request sends `"revokeApiTokens": false` (`PUT /api/v1/auth/password`); the response reports `apiTokensRevoked`. Removing the password always revokes all of them. `DELETE /api/v1/auth/tokens` revokes them without a password change.

### Public feed-domain routes

A handful of routes live on the feed domain itself, outside `/api/v1`, and are not part of the OpenAPI spec: the served RSS feed at `/{slug}`, episode audio at `/episodes/{slug}/{episodeId}.mp3`, transcripts and chapters (`.vtt`, `/chapters.json`), feed cover art at `/{slug}/cover-minuspod.jpg`, and:

- `GET /episodes/{slug}/{episodeId}/artwork` - Serve a cached per-episode cover. Sends an `ETag` and `Cache-Control: no-cache`. Local-feed episodes get one whenever an upload, import, or embedded-artwork extraction cached one; 404 if nothing is cached (never fetches on demand). This is the URL a local feed's per-item `<itunes:image>` points at.

All of these are gated by the feed auth key the same way as the RSS feed itself when Authenticated feeds is on; see [Security > Authenticated feeds](security-and-storage.md#authenticated-feeds-optional).

GET and HEAD enforce the same feed key on every public route. A HEAD request for unprocessed subscribed audio proxies the upstream headers and never starts processing. Local audio answers from the retained original. This lets podcast apps inspect media without filling the queue.

## Notifications

MinusPod notifies you when episodes complete or permanently fail, when the LLM provider rejects requests (bad credentials, exhausted spend limits, oversized requests), and when a rate-limit hold or an unreachable endpoint parks the queue. Two channels share the same events: webhooks (HTTP POST to any endpoint) and native email through your own SMTP server. Configure them under Settings > Data and security > Notifications (**Email** and **Webhooks**), or via the REST API.

The section holds the timezone setting and separate **Email** and **Webhooks** subsections. Each collapses independently and remembers its state.

Every payload carries `timestamp` (UTC, `Z`-suffixed) and `timestamp_local` (the same instant in the configured `notification_timezone`, with a UTC offset). `notification_timezone` is an IANA zone name (default `UTC`, or the container's `TZ` env var when it names a valid zone); get or set it at `GET`/`PUT /api/v1/settings/notifications/timezone`. Email shows `timestamp_local` in the Timestamp row, falling back to `timestamp` when the zone is UTC.

## Webhooks

Webhooks fire an HTTP POST to configured URLs. Use a custom Jinja2 payload template to match the receiver's expected format.

### Events

| Event | Fires when |
|---|---|
| `Episode Processed` | Episode finishes processing |
| `Episode Awaiting Approval` | Episode finishes processing but is held out of the served feed until approved (Require manual approval). On a feed that requires approval, `Episode Awaiting Approval` fires when processing finishes and `Episode Processed` fires when the episode is approved, so `Episode Processed` always means the episode is now served. Same payload as `Episode Processed` |
| `Episode Pending Review` | Episode finishes processing with one or more detections held for review. Fires alongside `Episode Processed` or `Episode Awaiting Approval`. The episode is served with the held detections left in until they are approved or rejected, unless it is also awaiting approval. Same payload as `Episode Processed`; `ads_held` carries the count |
| `Episode Failed` | Episode reaches permanently failed status |
| `Auth Failure` | LLM provider rejects the API key as invalid or expired (401/403 without billing markers; rate-limited to one per 5 minutes) |
| `Limit Exceeded` | LLM provider rejects a request because a spend or usage limit is exhausted: a monthly key limit (OpenRouter 403), out of credits (402, Anthropic low balance), or OpenAI `insufficient_quota` (rate-limited to one per 5 minutes). The key is valid; add credits or raise the limit, then reprocess the episode (it is marked permanently failed rather than retried). |
| `Rate Limit Structural` | A single detection-window request exceeds the provider's per-minute token cap (rate-limited to one per 5 minutes). Retrying will not help; the operator needs to shrink the detection window or move to a higher tier. |
| `Feed Refresh Failed` | A feed's upstream RSS fetch fails 3 times in a row. One alert per feed per 5 minutes, with a shared burst cap so an outage that breaks every feed at once sends one alert, not one per feed. |
| `Feed Refresh Recovered` | A feed that had raised `Feed Refresh Failed` refreshes successfully again. One per recovery. |
| `Update Available` | The daily update check finds a newer release on the selected channel (`stable` or `edge`); fires once per version |
| `Cue Template Quiet` | An enabled audio cue template on a `cue_only` feed has matched before but has zero above-threshold matches across the feed's last 5 telemetry-recorded episodes. Rate-limited to one alert per template per 5 minutes. |
| `Queue Held` | A provider 429 with a reset time, or five consecutive 429s with no reset time, paused the queue (Queue Control > Rate-limit hold). One alert per pause; a later 429 that extends the pause is silent. |
| `Queue Resumed` | The rate-limit hold cleared and the queue is claiming work again. One alert per 5 minutes. |
| `Service Offline` | An episode deferred because the LLM or Whisper endpoint was unreachable (Offline queue). One alert per service per 5 minutes. |
| `Service Reachable` | The offline probe found a service back up and re-queued its deferred episodes. One alert per service per 5 minutes. |
| `Failover Triggered` | A target (`llm-a`, `llm-b`, or `transcriber`) switched to its failover configuration, automatically or by hand. Every state change sends an event. See [Failover](failover.md). |
| `Failover Cancelled` | A target switched back to its own configuration. Every state change sends an event. |

The **Test** button sends one sample payload per event the webhook is subscribed to, each shaped like that event's real payload (see Default payloads below) with `test: true` set. A webhook subscribed to three events gets three test deliveries in one click; a custom payload template renders against each event's own variable set (episode-shaped for `Episode Processed`/`Episode Failed`, provider-shaped for the alert events).

If a custom template can't render for an event (for example it uses `episode.title`, which alert events don't have), MinusPod dispatches a default body. Network or endpoint errors can still prevent delivery:

- `text/*` content types get a one-line summary, such as `MinusPod Auth Failure: anthropic claude-sonnet-4 - Invalid API key provided`.
- Any other content type gets the default JSON payload.

The Test result lists each event's `delivered` status and `templateFallback` flag, so a fallback remains visible when delivery fails.

### Template variables

Custom payload templates are Jinja2 strings rendered against these variables. For JSON payloads, interpolated string values are JSON-escaped automatically, so `"{{ episode.title }}"` is safe inside quotes; `{{ value | tojson }}` also works and is not escaped twice.

| Variable | Type | Description |
|---|---|---|
| `event` | string | `Episode Processed`, `Episode Awaiting Approval`, `Episode Pending Review`, `Episode Failed`, `Auth Failure`, `Limit Exceeded`, `Rate Limit Structural`, `Feed Refresh Failed`, `Feed Refresh Recovered`, `Update Available`, `Cue Template Quiet`, `Queue Held`, `Queue Resumed`, `Service Offline`, `Service Reachable`, `Failover Triggered`, or `Failover Cancelled` |
| `timestamp` | string | ISO 8601 UTC timestamp |
| `timestamp_local` | string | ISO 8601 local timestamp with UTC offset, per the notification_timezone setting |
| `podcast.name` | string | Podcast title (falls back to slug if unavailable) |
| `podcast.slug` | string | Feed slug |
| `podcast.auto_process` | bool/null | Whether the podcast is processed automatically: its per-podcast override combined with the global auto-process setting. `false` means episodes are processed on demand. `null` if the value could not be read. Episode events only. |
| `episode.id` | string | Episode ID |
| `episode.title` | string | Episode title |
| `episode.slug` | string | Feed slug |
| `episode.url` | string | Full UI URL to episode |
| `episode.ads_removed` | int | Number of ads removed |
| `episode.ads_held` | int | Number of ads held for review (not cut) |
| `episode.ads_not_cut` | int | Number of detections not cut (rejected by validation, below threshold, or vetoed by the reviewer) |
| `episode.processing_time_secs` | float | Processing duration in seconds |
| `episode.processing_time` | string | Processing duration formatted as M:SS or H:MM:SS |
| `episode.llm_cost` | float | LLM cost in USD |
| `episode.llm_cost_display` | string | LLM cost formatted as $X.XX |
| `episode.time_saved_secs` | float/null | Seconds of audio removed |
| `episode.time_saved` | string/null | Time saved formatted as M:SS or H:MM:SS |
| `episode.error_message` | string/null | Error message (failed events only) |
| `test` | bool | `true` only on test webhook fires; absent on real events |

**Auth Failure events use a different payload:**

| Variable | Type | Description |
|---|---|---|
| `event` | string | `Auth Failure` |
| `timestamp` | string | ISO 8601 UTC timestamp |
| `timestamp_local` | string | ISO 8601 local timestamp with UTC offset, per the notification_timezone setting |
| `provider` | string | LLM provider name (anthropic, openrouter, etc.) |
| `model` | string | Model that failed authentication |
| `error_message` | string | Error details from the provider |
| `status_code` | int/null | HTTP status code (401 or 403) |

**Limit Exceeded events use a different payload:**

| Variable | Type | Description |
|---|---|---|
| `event` | string | `Limit Exceeded` |
| `timestamp` | string | ISO 8601 UTC timestamp |
| `timestamp_local` | string | ISO 8601 local timestamp with UTC offset, per the notification_timezone setting |
| `provider` | string | LLM provider name (openrouter, openai, etc.) |
| `model` | string | Model the rejected request targeted |
| `error_message` | string | Error details from the provider |
| `status_code` | int/null | HTTP status code (402, 403, 429, or 400 depending on provider) |

**Rate Limit Structural events use a different payload:**

| Variable | Type | Description |
|---|---|---|
| `event` | string | `Rate Limit Structural` |
| `timestamp` | string | ISO 8601 UTC timestamp |
| `timestamp_local` | string | ISO 8601 local timestamp with UTC offset, per the notification_timezone setting |
| `provider` | string | LLM provider name |
| `model` | string | Model that returned the 429 |
| `limit` | int | The provider's per-minute token cap |
| `used` | int | Tokens already consumed in the current minute |
| `requested` | int | Tokens this request asked for (greater than `limit` means the request structurally cannot fit) |
| `error_message` | string | Error details from the provider, with URL query strings, URL credentials and feed keys removed |

**Feed Refresh Failed and Feed Refresh Recovered events use a different payload** (Recovered has no `error_message`; `failure_count` is the run length before recovery):

| Variable | Type | Description |
|---|---|---|
| `event` | string | `Feed Refresh Failed` or `Feed Refresh Recovered` |
| `timestamp` | string | ISO 8601 UTC timestamp |
| `timestamp_local` | string | ISO 8601 local timestamp with UTC offset, per the notification_timezone setting |
| `slug` | string | Feed slug |
| `podcast_name` | string | Podcast title (falls back to the slug) |
| `feed_url` | string | Upstream feed scheme and host only; path, query and credentials are dropped |
| `error_message` | string | Error from the most recent fetch attempt |
| `failure_count` | int | Consecutive failed refreshes when the alert fired |

**Update Available events use a different payload:**

| Variable | Type | Description |
|---|---|---|
| `event` | string | `Update Available` |
| `timestamp` | string | ISO 8601 UTC timestamp |
| `timestamp_local` | string | ISO 8601 local timestamp with UTC offset, per the notification_timezone setting |
| `version` | string | Version number of the newer release |
| `channel` | string | Channel the release was found on: `stable` or `edge` |
| `release_date` | string/null | Release date (`YYYY-MM-DD`) |
| `release_url` | string/null | GitHub release page URL |

**Cue Template Quiet events use a different payload:**

| Variable | Type | Description |
|---|---|---|
| `event` | string | `Cue Template Quiet` |
| `timestamp` | string | ISO 8601 UTC timestamp |
| `timestamp_local` | string | ISO 8601 local timestamp with UTC offset, per the notification_timezone setting |
| `podcast.name` | string | Podcast title (falls back to slug if unavailable) |
| `podcast.slug` | string | Feed slug |
| `template.id` | int | Cue template ID |
| `template.label` | string | Cue template label |
| `last_match_at` | string/null | Timestamp of the template's last above-threshold match before it went quiet |

**Queue Held events use a different payload:**

| Variable | Type | Description |
|---|---|---|
| `event` | string | `Queue Held` |
| `timestamp` | string | ISO 8601 UTC timestamp |
| `timestamp_local` | string | ISO 8601 local timestamp with UTC offset, per the notification_timezone setting |
| `hold_until` | string | The provider's reset time; the queue claims no new work until then |
| `hold_until_local` | string | The same reset time in the notification_timezone setting, with UTC offset |
| `error_message` | string | The 429 response that triggered the hold |
| `slug` | string | Feed slug of the episode that hit the limit |
| `episode_id` | string | ID of that episode |
| `podcast_name` | string | Podcast title (falls back to the slug) |

**Queue Resumed events use a different payload:**

| Variable | Type | Description |
|---|---|---|
| `event` | string | `Queue Resumed` |
| `timestamp` | string | ISO 8601 UTC timestamp |
| `timestamp_local` | string | ISO 8601 local timestamp with UTC offset, per the notification_timezone setting |
| `held_since` | string/null | When the hold began; null when no start time was recorded |

**Service Offline events use a different payload:**

| Variable | Type | Description |
|---|---|---|
| `event` | string | `Service Offline` |
| `timestamp` | string | ISO 8601 UTC timestamp |
| `timestamp_local` | string | ISO 8601 local timestamp with UTC offset, per the notification_timezone setting |
| `service` | string | `llm` or `whisper` |
| `error_message` | string | The connection error that deferred the episode |
| `slug` | string | Feed slug of the deferred episode |
| `episode_id` | string | ID of that episode |
| `podcast_name` | string | Podcast title (falls back to the slug) |

**Service Reachable events use a different payload:**

| Variable | Type | Description |
|---|---|---|
| `event` | string | `Service Reachable` |
| `timestamp` | string | ISO 8601 UTC timestamp |
| `timestamp_local` | string | ISO 8601 local timestamp with UTC offset, per the notification_timezone setting |
| `service` | string | `llm` or `whisper` |
| `requeued` | int | Deferred episodes the probe pass sent back to the queue |

**Failover Triggered and Failover Cancelled events use a different payload:**

| Variable | Type | Description |
|---|---|---|
| `event` | string | `Failover Triggered` or `Failover Cancelled` |
| `timestamp` | string | ISO 8601 UTC timestamp |
| `timestamp_local` | string | ISO 8601 local timestamp with UTC offset, per the notification_timezone setting |
| `target` | string | `llm-a`, `llm-b`, or `transcriber` |
| `source` | string | `auto` (mid-run trigger error), `probe` (two failed health probes), or `manual` |
| `reason` | string | Free text: the triggering error, or empty on a manual cancel |

### Default payloads

When no custom template is configured, MinusPod sends these JSON payloads.

**Episode Processed:**

```json
{
  "event": "Episode Processed",
  "timestamp": "2026-04-12T00:15:42Z",
  "timestamp_local": "2026-04-12T00:15:42+00:00",
  "podcast": {
    "name": "My Favorite Podcast",
    "slug": "my-favorite-podcast",
    "auto_process": true
  },
  "episode": {
    "id": "a1b2c3d4e5f6",
    "title": "Episode 42: The Answer",
    "slug": "my-favorite-podcast",
    "url": "http://your-server:8000/ui/feeds/my-favorite-podcast/episodes/a1b2c3d4e5f6",
    "ads_removed": 3,
    "ads_held": 1,
    "ads_not_cut": 1,
    "processing_time_secs": 42.5,
    "processing_time": "0:42",
    "llm_cost": 0.0035,
    "llm_cost_display": "$0.00",
    "time_saved_secs": 187.0,
    "time_saved": "3:07",
    "error_message": null
  }
}
```

**Episode Failed:**

```json
{
  "event": "Episode Failed",
  "timestamp": "2026-04-12T00:15:42Z",
  "timestamp_local": "2026-04-12T00:15:42+00:00",
  "podcast": {
    "name": "My Favorite Podcast",
    "slug": "my-favorite-podcast",
    "auto_process": true
  },
  "episode": {
    "id": "a1b2c3d4e5f6",
    "title": "Episode 42: The Answer",
    "slug": "my-favorite-podcast",
    "url": "http://your-server:8000/ui/feeds/my-favorite-podcast/episodes/a1b2c3d4e5f6",
    "ads_removed": 0,
    "ads_held": 0,
    "ads_not_cut": 0,
    "processing_time_secs": 12.3,
    "processing_time": "0:12",
    "llm_cost": 0.001,
    "llm_cost_display": "$0.00",
    "time_saved_secs": null,
    "time_saved": null,
    "error_message": "Transcription failed: audio file is corrupt or unsupported format"
  }
}
```

**Auth Failure:**

```json
{
  "event": "Auth Failure",
  "timestamp": "2026-04-12T00:15:42Z",
  "timestamp_local": "2026-04-12T00:15:42+00:00",
  "provider": "anthropic",
  "model": "claude-sonnet-4-20250514",
  "error_message": "Invalid API key provided",
  "status_code": 401
}
```

**Limit Exceeded:**

```json
{
  "event": "Limit Exceeded",
  "timestamp": "2026-04-12T00:15:42Z",
  "timestamp_local": "2026-04-12T00:15:42+00:00",
  "provider": "openrouter",
  "model": "anthropic/claude-sonnet-4",
  "error_message": "Key limit exceeded (monthly limit). Manage it using https://openrouter.ai/settings/keys",
  "status_code": 403
}
```

**Rate Limit Structural:**

```json
{
  "event": "Rate Limit Structural",
  "timestamp": "2026-04-12T00:15:42Z",
  "timestamp_local": "2026-04-12T00:15:42+00:00",
  "provider": "groq",
  "model": "llama-3.3-70b-versatile",
  "limit": 6000,
  "used": 2400,
  "requested": 8500,
  "error_message": "rate_limit_exceeded: Request too large for model on tokens per minute"
}
```

**Feed Refresh Failed:**

```json
{
  "event": "Feed Refresh Failed",
  "timestamp": "2026-04-12T00:15:42Z",
  "timestamp_local": "2026-04-12T00:15:42+00:00",
  "slug": "my-podcast",
  "podcast_name": "My Podcast",
  "feed_url": "https://feeds.example.com",
  "error_message": "HTTP 522 from upstream",
  "failure_count": 3
}
```

**Feed Refresh Recovered:**

```json
{
  "event": "Feed Refresh Recovered",
  "timestamp": "2026-04-12T03:15:42Z",
  "timestamp_local": "2026-04-12T03:15:42+00:00",
  "slug": "my-podcast",
  "podcast_name": "My Podcast",
  "feed_url": "https://feeds.example.com",
  "failure_count": 3
}
```

**Update Available:**

```json
{
  "event": "Update Available",
  "timestamp": "2026-04-12T00:15:42Z",
  "timestamp_local": "2026-04-12T00:15:42+00:00",
  "version": "2.74.0",
  "channel": "stable",
  "release_date": "2026-07-22",
  "release_url": "https://github.com/ttlequals0/MinusPod/releases/tag/v2.74.0"
}
```

**Cue Template Quiet:**

```json
{
  "event": "Cue Template Quiet",
  "timestamp": "2026-04-12T00:15:42Z",
  "timestamp_local": "2026-04-12T00:15:42+00:00",
  "podcast": {
    "name": "My Favorite Podcast",
    "slug": "my-favorite-podcast"
  },
  "template": {
    "id": 3,
    "label": "break stinger"
  },
  "last_match_at": "2026-03-01T00:00:00Z"
}
```

**Queue Held:**

```json
{
  "event": "Queue Held",
  "timestamp": "2026-04-12T00:15:42Z",
  "timestamp_local": "2026-04-12T00:15:42+00:00",
  "hold_until": "2026-01-01T12:30:00Z",
  "hold_until_local": "2026-01-01T12:30:00+00:00",
  "error_message": "rate_limit_exceeded: retry after 900 seconds",
  "slug": "my-podcast",
  "episode_id": "a1b2c3d4e5f6",
  "podcast_name": "My Podcast"
}
```

**Queue Resumed:**

```json
{
  "event": "Queue Resumed",
  "timestamp": "2026-04-12T00:15:42Z",
  "timestamp_local": "2026-04-12T00:15:42+00:00",
  "held_since": "2026-01-01T12:15:00Z"
}
```

**Service Offline:**

```json
{
  "event": "Service Offline",
  "timestamp": "2026-04-12T00:15:42Z",
  "timestamp_local": "2026-04-12T00:15:42+00:00",
  "service": "llm",
  "error_message": "Connection refused",
  "slug": "my-podcast",
  "episode_id": "a1b2c3d4e5f6",
  "podcast_name": "My Podcast"
}
```

**Service Reachable:**

```json
{
  "event": "Service Reachable",
  "timestamp": "2026-04-12T00:15:42Z",
  "timestamp_local": "2026-04-12T00:15:42+00:00",
  "service": "llm",
  "requeued": 3
}
```

**Failover Triggered:**

```json
{
  "event": "Failover Triggered",
  "timestamp": "2026-04-12T00:15:42Z",
  "timestamp_local": "2026-04-12T00:15:42+00:00",
  "target": "llm-a",
  "source": "auto",
  "reason": "HTTP 503"
}
```

**Failover Cancelled:**

```json
{
  "event": "Failover Cancelled",
  "timestamp": "2026-04-12T00:15:42Z",
  "timestamp_local": "2026-04-12T00:15:42+00:00",
  "target": "llm-a",
  "source": "manual",
  "reason": ""
}
```

## Email notifications

Point MinusPod at an SMTP server and it emails you for the events you pick. One configuration: SMTP host, port, security (None, STARTTLS, or SSL/TLS), optional username and password, a from address, and a comma-separated recipient list. The password is stored encrypted like provider API keys, so saving one needs `MINUSPOD_MASTER_PASSPHRASE` set.

Emails are HTML with the MinusPod logo embedded inline (no external image fetch) and a plain-text fallback part for text-only clients. Each event renders a subject like `[MinusPod] Episode Failed: My Show - Episode 42` with a short table of facts and, for alert events, the action to take. Alert events (`Auth Failure`, `Limit Exceeded`, `Rate Limit Structural`, `Queue Held`, `Queue Resumed`, `Service Offline`, `Service Reachable`) keep their 5-minute dedup window, shared with webhooks, so a burst of failures produces one email. `Failover Triggered` and `Failover Cancelled` are sent once per state change with no dedup window. The webhook Test button never emails; the email form has its own **Send test email** button that delivers a real message through the saved settings.

By default the failure and alert events, including `Queue Held`, `Queue Resumed`, `Service Offline` and `Service Reachable`, are checked and `Episode Processed` is not, so a working setup stays quiet. SMTP sending runs with a 10 second timeout in a background thread; a down mail server never blocks or fails episode processing. An `Episode Processed` email adds an "Ads held for review" and/or "Detections not cut" row when the run produced either, so a quiet run's table stays short. A send failure logs the full traceback, for SMTP troubleshooting from container logs.

### Example: Pushover

Pushover ingests webhooks natively with data extraction selectors, so MinusPod's default JSON payload works without a custom template.

1. Create a webhook at [pushover.net/dashboard](https://pushover.net/dashboard) and copy its URL.
2. In MinusPod, open Settings > Data and security > Notifications > **Webhooks**: paste the URL, select events, **leave payload template blank**.
3. Click Test in MinusPod to fire a sample payload to Pushover.
4. In Pushover, load the last payload and configure data extraction selectors:

| Field | Selector |
|---|---|
| Title | `{{podcast.name}} - {{event}}` |
| Body | `{{episode.title}}`<br>`{{episode.ads_removed}} ads removed. Saved {{episode.time_saved}}. Cost {{episode.llm_cost_display}}` |
| URL | `{{episode.url}}` |
| URL Title | `Open in MinusPod` |

> Pushover's `{{...}}` selector syntax is evaluated on Pushover's side; these are not Jinja2 templates.

### Example: ntfy

ntfy requires a custom payload template to match its expected JSON format.

1. Self-hosted or ntfy.sh: set your topic name
2. Add a webhook under Settings > Data and security > Notifications > **Webhooks**:
   - **URL:** `https://ntfy.sh/your-topic` (or your self-hosted instance)
   - **Payload template:**
     ```json
     {
       "topic": "your-topic",
       "title": "{{ podcast.name }} - {{ episode.title }}",
       "message": "Removed {{ episode.ads_removed }} ads in {{ episode.processing_time }}. Cost {{ episode.llm_cost_display }}",
       "actions": [{"action": "view", "label": "Open Episode", "url": "{{ episode.url }}"}]
     }
     ```

The template above only renders for the episode events. To receive alert events (Auth Failure, Queue Held, ...) on the same webhook, use a plain-text template instead:

- **URL:** `https://ntfy.sh/your-topic` (the topic is in the URL, so the template has no `topic` field)
- **Content type:** `text/plain` (ntfy shows the body as the message)

Episode failures put the error under `episode.error_message`, while alert events use top-level `error_message`. Use this template:

- **Payload template:**
  ```
  {{ event }}{% if episode is defined %}: {{ podcast.name }} - {{ episode.title }}{% endif %}{% if error_message is defined and error_message %} - {{ error_message }}{% elif episode is defined and episode.error_message is defined and episode.error_message %} - {{ episode.error_message }}{% endif %}
  ```

This renders for every event, for example `Episode Processed: My Show - Episode 42` and `Auth Failure - Invalid API key provided`. Use **Test** to confirm that no subscribed event falls back.

> ntfy also supports header-based delivery (`X-Title`, `X-Message`, `X-Click` headers with plain text body); either approach works with MinusPod's template system.

### Request signing

If a webhook has a secret configured, MinusPod adds an `X-MinusPod-Signature: sha256=<hmac>` header to each POST, computed with HMAC-SHA256 over the request body.

---

[< Docs index](README.md) | [Project README](../README.md)
