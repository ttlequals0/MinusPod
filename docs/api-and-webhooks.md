# API & Webhooks

[< Docs index](README.md) | [Project README](../README.md)

---

## Contents

- [API](#api)
- [Notifications](#notifications)
- [Webhooks](#webhooks)
- [Email notifications](#email-notifications)

## API

With `MINUSPOD_URL_PREFIX` set, root-relative URLs in API responses (`processedUrl`, artwork, transcript, and chapter URLs) include the prefix, so a client can fetch them as returned.

REST API at `/api/v1/`. Interactive docs at `/api/v1/docs`. Full specification: [`openapi.yaml`](../openapi.yaml). CI validates live responses for the common read and update routes against that schema.

A path under `/api/` that no route matches returns 404 with `{"error": "Not found", "status": 404}`, and a method the path does not accept returns 405 with `{"error": "Method not allowed", "status": 405}` and an `Allow` header. Paths outside `/api/` keep their normal pages.

Authenticated write requests (`POST`, `PUT`, `PATCH`, `DELETE`) require an `X-CSRF-Token` header that matches the `minuspod_csrf` cookie.

- The built-in UI sends it. An external client must echo the cookie on each write.
- Requests that include an [API token](#api-tokens) require no CSRF header.
- `PUT /auth/password` is exempt: initial setup uses `X-MinusPod-Setup-Token` when a token is required, and a later change requires `currentPassword`.
- `POST /api/v1/auth/logout` - Clear the current session. A signed-in logout requires the CSRF cookie and header pair; a caller with no session may clear stale state. A request that includes an API token receives 403. Returns `authenticated` and `message`.

`GET /api/v1/auth/status` requires no sign-in and returns `passwordSet`, `authenticated`, `setupRequired`, `setupAccess`, `setupTokenSource`, `setupLogLocation`, and `setupComplete`.

- `setupRequired` is true when the server requires a password (`MINUSPOD_REQUIRE_AUTH`) and none is set.
- `setupComplete` is true once first-run setup is complete, the same value as `complete` in `GET /api/v1/setup/state`. It is null unless the caller is signed in.
- When no password is set, `setupAccess` indicates what this caller requires to set the first one with `PUT /api/v1/auth/password`:
  - `none`: nothing. This applies to:
    - A direct loopback caller.
    - A direct caller on `10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`, `169.254.0.0/16`, `fc00::/7`, or `fe80::/10`, when the server generated the token and `MINUSPOD_SETUP_TOKEN_REQUIRED` is not true.
    - Any caller when there is no required auth and no setup token.
  - `token`: send the setup token in `X-MinusPod-Setup-Token`. It is `MINUSPOD_SETUP_TOKEN`, or a one-time token the server generated and logged at startup. A generated token is asked for through a reverse proxy (a request with `X-Forwarded-For` or `Forwarded`). A generated token is also asked for from any other address (including the `100.64.0.0/10` range Tailscale uses), or when `MINUSPOD_SETUP_TOKEN_REQUIRED` is true.
  - `unavailable`: a remote caller and no token could be generated or read. Set `MINUSPOD_SETUP_TOKEN` and run `docker compose up -d`, or use the server itself.
- `setupTokenSource` indicates where the token comes from: `env` (`MINUSPOD_SETUP_TOKEN`), `generated` (read it with `docker compose logs minuspod`), or `null`. The token is never returned.
- `setupLogLocation` indicates where the server logs a generated token: `container` (Docker), `file` (`MINUSPOD_LOG_FILE` is set), or `console` (the terminal or service that started MinusPod). It is a category, never a path.
- Once a password is set, `setupAccess`, `setupTokenSource`, and `setupLogLocation` are `null`.
- An incorrect setup token receives a 403 and does not count toward the route's limit of 3 requests per hour. Five incorrect tokens from a public IP address lock that address out for 15 minutes with a 429 that includes `Retry-After`.
- Setting `MINUSPOD_SETUP_TOKEN` applies the same check when required auth is disabled.

First-run setup routes (all require authentication, and writes require CSRF):

- `GET /api/v1/setup/state` - Setup progress. Installs that had a password or a feed before this existed read as complete. Fields:
  - `complete`.
  - `baseUrl` (`value` and `source`: `env`, `saved`, `app`, or `default`).
  - `encryptionKey` (`source`: `env`, `generated`, or `none`, and `backupAcknowledged`).
  - `llmConfigured` (true when the LLM provider is `none`, or a model and any required key are set).
- `POST /api/v1/setup/complete` - Mark setup finished.
- `GET /api/v1/setup/encryption-key` - The key the app generated on a fresh install, needed to restore an encrypted backup. Session only (an API token receives 403), not cached, limited to 30 per hour. 404 when the key is not app-generated, 409 until a password is set.
- `POST /api/v1/setup/encryption-key/acknowledge` - Record that the key was saved. Session only; 404 when the key is not app-generated.

Mac app pairing routes (404 unless the server was started by the macOS app). None requires a session or CSRF token, and responses are sent with `Cache-Control: no-store`:

- `POST /api/v1/app/pairing` - Mint a 10-minute pairing token. Launcher only: the TCP peer must be loopback and `X-MinusPod-Launcher-Secret` must match, else 403. Returns 201 with `token`, `expiresAt`, and `path` (`/pair/<token>`). Only a hash of the token is stored.
- `GET /api/v1/app/pairing` - Same guard. Returns `ipPaired`, true once any phone reported that it uses the Mac's IP address.
- `GET /api/v1/app/update` - Same guard. Returns `updateAvailable`, `version`, `releaseUrl`, and `macDownloadUrl` (the last three null when no update is announced) from the same cached check as `GET /system/updates`. 502 if GitHub is unreachable.
- `GET /api/v1/app/processing` - Same guard. Returns `count`, the episodes processing now, for the launcher's quit confirmation.
- `GET /api/v1/app/pairing/{token}` - The token is the credential. Returns `ipBase`, `nameBase` (null when the app set no `.local` name), `healthPath`, `addPage`, `expiresAt`, and `feeds` (`slug`, `title`, `path`). `addPage` is true when Culvert is usable and the relay reports contract 0.2.0 or newer, so a phone can be sent to `https://<relay host>/add#<feed address>`. Paths are relative to a base and include `?key=` when feed auth is enabled. When Culvert is enabled and usable, `ipBase` is the remote address, `nameBase` is null, and the paths are the remote ones. 404 for an unknown or expired token.
- `POST /api/v1/app/pairing/{token}/address` - Body `{"address": "ip"}` or `{"address": "name"}`. Returns 204. `ip` sets the flag that `ipPaired` reports; `name` never clears it. 400 for another body.
- `GET /api/v1/app/culvert` - Same launcher guard. Returns `enabled` and the Culvert connection `state` (`disabled` when off, `unknown` when no worker reports).
- `POST /api/v1/app/culvert/reconnect` - Same guard. Prompts the Culvert client to reconnect. A client in a reconnect wait skips the rest of it. A live connection is pinged and retained, with its streams, when the relay responds within 5 s; otherwise, it is replaced immediately. Returns 202 `{"requested": true}`, or 200 `{"requested": false}` when Culvert is disabled. A relay-imposed wait (limited, version not supported) is retained.

The phone page is `GET /pair/<token>` (not under `/api/v1`), served only when the token is live.

`POST /api/v1/auth/login` accepts an optional boolean `rememberMe` (default false; any other type is a 400).

- A normal session lasts `sessionLifetimeHours` from its last use. A remembered one lasts `sessionRememberDays`.
- Read both with `GET /api/v1/settings`. Save them with `PUT /api/v1/settings/ad-detection`, which takes only whole numbers and resets a value to its default when you send `null`.
- Every 429 from a rate limit, and the failed-login lockout's 429 on the login route, includes `Retry-After` in whole seconds and the same number as `retryAfterSeconds` in the body.

Key endpoints:
- `GET /api/v1/health` - Readiness check (database, storage); returns 503 if either is down. `checks.llm_model_configured` is always true when the LLM provider is `none`
- `GET /api/v1/health/live` - Liveness probe (process up); always 200, safe for frequent polling
- `GET /api/v1/openapi.yaml` - The OpenAPI spec file. Sign-in required (401 without it). Paths in the spec are relative to `/api/v1`.
- `GET /api/v1/feeds/{slug}` - Feed detail. It adds `refreshState`, which the list omits. It contains the raw refresh scheduler inputs (last attempt and failure times, `retryAfterUntil`, the HTTP and update hints, `feedComplete`, parse failure count and time, `channelMetadataAt`, and `artworkFailureState`). Use it to see why a feed is waiting.
- `GET /api/v1/feeds` - List feeds. Each feed has `directModeAllowed`, a boolean that is `true` when the server accepts `processingMode: direct` for the feed. `GET /api/v1/feeds/{slug}` returns it too.
  - With no `page` or `limit`, returns every feed. Passing them paginates.
  - `includeLatestEpisodes=true` (optional `episodesPerFeed`, default 3, max 20) adds each feed's latest episodes.
  - Each feed includes `lastFeedRequestAt` (when a client last fetched its served RSS, or null) and `dormant`; see [Dormant feeds](configuration.md#dormant-feeds).
- `POST /api/v1/feeds` - Add a new feed.
  - Optional fields:
    - `maxEpisodes` (RSS cap).
    - `onlyExposeProcessedEpisodes` (hide unprocessed episodes from the served feed).
    - `retentionDaysOverride` (per-feed retention window or archive).
    - `keepOriginalAudioOverride` (keep the pre-cut original audio).
    - `vadGapCutSpeechlessOverride` (`true`, `false`, or `null`: cut speech-free gaps alongside ads; `null` inherits `vadGapCutSpeechlessAdjacent`).
    - `streamJitOverride` (`true`, `false`, or `null`: stream unprocessed episodes of this feed; `null` inherits `streamJitEnabled`, `true` takes precedence over the global switch off, zero stream slots still disable it).
    - `streamFollowupOverride` (`true`, `false`, or `null`: whether a normal run follows a finished stream of this feed; `null` inherits `streamFollowupEnabled`, `false` keeps the streamed audio as the episode).
    - `processingMode` (standard, keep_content, skip_detection, or passthrough, applied before the first refresh; cue_only must be set after creation).
  - Leading and trailing whitespace is stripped from `sourceUrl`. One that still contains whitespace or a control character is a 400, here and on `PATCH /api/v1/feeds/{slug}`.
- `PATCH /api/v1/feeds/{slug}` - Update feed settings, including title and description rules and duration limits. The OpenAPI spec lists all supported fields. Notable fields:
  - `titleOverride`, `descriptionOverride`: display overrides (null clears either).
  - `reviewLinksInNotes` (`on`, `off`, or `null`): overrides the global review links setting for one feed.
  - `processingSummaryInNotes` (`on`, `off`, or `null`): overrides the global processing summary setting for one feed.
  - `usePublisherAssets` (`on`, `off`, or `null`): overrides the global setting for one feed. It takes effect only in the skip_detection processing mode.
  - `queueOrder` (`queued`, `oldest_first`, `newest_first`, or `null`): order of the feed's queued episodes within one priority. `null` follows the global `queueOrder` saved with `PUT /api/v1/settings/ad-detection`.
  - `segmentOverrideActions` (object with `known_pattern` and `inserted_ad`, each `category`, `remove`, `beep`, `mark`, or `keep`, or `null`): per-feed override of what happens to known ad pattern matches and inserted ads in categories set to Keep or Mark. An unlisted row inherits the global value, each PATCH replaces the entire object, and `null` clears every row to inherit.
  - `snipShortAsks` (`true`, `false`, or `null`): overrides the global short host asks setting. `null` inherits.
  - `holdForReview` (`true`, `false`, or `null`): overrides the global hold-for-review setting. `null` inherits.
  - `showNotesChapters` (`true` or `false`): chapters built from the description's timestamps.
  - `ytCeilingLlmFallbackOverride` (YouTube feeds; `true`, `false`, or `null`): overrides the global `ceilingLlmFallback`. `null` inherits. The feed detail adds `ytCeilingLlmFallbackApplies`, false when the feed's resolved LLM fallback is enabled.
  - `cueBlockReachOverride` (seconds, 0 to 600, or `null`): overrides the global `audioCueBlockReachSeconds`; see [Block reach](audio-cues.md#block-reach).
- `POST /api/v1/feeds/import-opml` - Import feeds from an OPML file. Leading and trailing whitespace is stripped from each feed URL; one that still contains whitespace or a control character is listed under `failed`.
- `GET /api/v1/feeds/export-opml?mode=original|modified` - Export feeds as OPML (original or ad-free URLs). Optional `slugs=a,b` filters the export
- `POST /api/v1/feeds/export-opml?mode=original|modified` - Export selected feeds; send `{"slugs":["a","b"]}` in the JSON body
  - Both take `address=local|remote` (default `local`). `remote` writes the Culvert addresses and requires `mode=modified`: 400 otherwise, and 409 with code `culvert_not_active` when Culvert is not active.
- `POST /api/v1/feeds/refresh-artwork` - Re-render every feed's cover art (used after toggling the cover-art badge or swapping the badge asset)
- `GET /api/v1/feeds/problems` - Feeds with 3 or more refresh failures in a row, worst first. A token can read it.
  - Each entry includes `slug`, `title`, `host` (scheme and host only), `consecutiveFailures`, `errorKind`, a plain `message`, a scrubbed `detail`, `failingSince`, `lastSuccessAt`, and `nextRetryAt`.
  - Retry one with `POST /api/v1/feeds/{slug}/refresh`.
- `POST /api/v1/feeds/{slug}/refresh` - Refresh one subscribed feed. A manual refresh makes one attempt even when the host's circuit breaker is open.
  - Success includes a structured `outcome` with status, new and queued episode counts, and refresh timestamps.
  - Source fetch or parse failures return 502.
- `POST /api/v1/feeds/refresh` - Refresh every subscribed feed. Returns per-feed outcomes and totals; HTTP 207 means the pass completed with at least one feed failure.
- `POST /api/v1/feeds/regenerate` - Re-fetch each feed's upstream source and re-render its served RSS, for example after a change to the cover-art badge. A change to the server address, the feed key, or the media address does not require it. A cached served feed is corrected locally at its next request, without fetching the publisher. Feeds cached by an older version are marked at the first request or by a background pass at startup. Unlike a refresh, it never re-discovers or queues episodes, so it cannot start processing. Returns `message` and `feedCount`; 429 when rate limited. Podcast apps still re-fetch the feed on their own schedule before the change shows.
- `GET/HEAD /api/v1/feeds/{slug}/artwork` - Serve cached feed artwork without admin authentication.
  - Sends an `ETag` and `Cache-Control: no-cache`, and responds to a matching `If-None-Match` with 304.
  - The feed object's `artworkUrl` includes a `v` query value that changes when the stored artwork changes.
  - Traversal-like or over-200-character legacy slugs are rejected before this public exemption.
- `POST /api/v1/feeds` with `feedType: "youtube"` - Enable YouTube feeds first. Send `sourceKind` (`playlist`, `channel`, or `video`), `sourceId`, and `title`. The first listing runs in the background.
- `GET/PUT /api/v1/settings/youtube` - Read or update the global YouTube settings, yt-dlp status, cookie status, and setting bounds.
  - The Data API key is write-only (`apiKeyConfigured` in responses).
  - A generated SponsorBlock ID cannot be cleared or replaced: `PUT` with `sbUserId` returns 409 `error: "generated"` when one is stored, and `sbUserIdGenerated` reports it.
  - `ceilingLlmFallback` (boolean, default true) determines what happens when the watch ceiling passes with no marks: true runs the LLM pipeline, false serves the episode as published. It has no effect when `llmFallback` is enabled, which the read-only `ceilingLlmFallbackApplies` reports.
  - `earlyPatternPass` (boolean, default true) processes a new standard-mode YouTube episode at the first SponsorBlock check with no marks, using saved audio fingerprints and text patterns only. It publishes the episode while the SponsorBlock wait continues. It is global only. An episode served this way includes the `early_patterns` flag in `sponsorBlock.note`, and its run records `processedMode` as `patterns`.
- `POST /api/v1/settings/reviewer-audio/test` - Probe the model the reviewer would use now with three short synthesized one-word clips and return the `reviewerAudioProbe` object. The model must name every clip of a round correctly, with one more round after a wrong answer, and each clip in a round is a different word. 200 whatever the result, so read `state`; 429 after 10 tests in an hour. A provider type with no audio encoder is `rejected` without a request. The call is billed as normal input.
- `GET/PUT /api/v1/settings/preferences` - Read or update the web UI preferences shared by every browser, as `preferences`. `GET` returns every key with its default filled in; `PUT` takes a partial object, validates every key before writing any, and returns the same shape. An unknown key or a bad value is a 400 naming the key; `null` resets a key to its default.
  - `theme` (`light`, `dark`, `system`; default `system`), `themeId` (1 to 40 characters; `ayu`), `playbackRate` (0.8, 1, 1.25, 1.5, 1.75, or 2; 1), `transcriptView` (`paragraphs`, `lines`), `transcriptContext` (0, 1, or 3; 0), `adInboxPlayWhileDragging` (boolean; false), `adEditorReviewMode` (`processed`, `original`), `dashboardViewMode` (`grid`, `list`), `dashboardView` (`podcasts`, `episodes`), `dashboardEpisodesPerPodcast` (1 to 10; 3), `dashboardSortBy` (`recent`, `title`).
  - `updateBannerDismissedVersion` and `whatsNewSeenVersion` (strings up to 40 characters) and `patternServerHoldDismissed` (string up to 64 characters) default to an empty string.
- `GET/PUT /api/v1/settings/gpodder` - Read or update the gPodder sync settings: `enabled`, `serverUrl`, `username`, `deviceId`, `targetDevices`, `syncSubscribed`, `syncYoutube`, `syncLocal`, `syncRecents`, `replaceOriginals`, `address` (`local` or `remote`), `settleSeconds` (0 to 600), and `fullCheckHours` (0 to 168).
  - `address` selects which feed addresses are pushed. Changing it re-pushes on the next run. With `remote` and Culvert not active, nothing new is pushed, nothing is removed, it does not fall back to local, and `status.warning` is `culvert_inactive`. A reset of the Culvert address replaces the pushed addresses on the next run.
  - The password is write-only (`passwordConfigured` in responses; an empty string clears it). Responses include `feedAuthEnabled`, `status`, and `defaults`.
  - `PUT` makes the next sync run immediately. It returns:
    - 400 with the field named.
    - 400 when `serverUrl` or `username` changes without a non-empty `password` in the same request.
    - 400 when `targetDevices` contains more than 20 devices.
    - 409 when the password cannot be stored.
  - An empty `serverUrl` also clears the saved password.
- `POST /api/v1/settings/gpodder/test` - Check the saved server credentials. Always 200; read `ok`. A redirect is reported, not followed (10 per minute)
- `GET /api/v1/settings/gpodder/devices` - Devices on the sync server as `devices`. 400 when the connection is not saved, 502 when the server refuses, redirects, or is unreachable (10 per minute)
- `POST /api/v1/settings/gpodder/sync` - Sync now. Returns `ran`, `ok`, `detail` (`ok` or a reason code), and `devices` (an object keyed by device ID with `added`, `removed`, `error`). It returns 200 with `ran: false` when sync is disabled or blocked, and 409 when a sync is already running (10 per minute)
- `GET/PUT /api/v1/settings/audiobookshelf` - Read or update the Audiobookshelf sync settings (MinusPod to Audiobookshelf, off by default): `enabled`, `serverUrl`, `libraryId`, `folderId`, `syncSubscribed`, `syncYoutube`, `syncLocal`, `maxEpisodesToKeep` (0 to 1000, 0 keeps all), `updateMaxEpisodes`, `enforceEpisodeLimit`, `removeOnDelete`, `address` (`local` or `remote`).
  - `enforceEpisodeLimit` deletes the oldest episodes, with their files, from podcasts over their limit in Audiobookshelf after synced episodes arrive. The limit counts only episodes MinusPod sent; other episodes are left unchanged and are not counted. See [The episode limit](audiobookshelf-sync.md#the-episode-limit).
  - `address` selects which feed and episode addresses are handed to Audiobookshelf; a change updates the feed URL of items already created. With `remote` and Culvert not active, nothing is created, fixed, or removed, and `status.warning` is `culvert_inactive`.
  - The API key is write-only (`apiKeyConfigured` in responses, true only when the key decrypts; `apiKey` null or an empty string clears it). Responses include `feedAuthEnabled`, `status`, and `defaults`. The token must belong to an admin user.
  - Turning `enabled` on records the enable time; only episodes that finish processing after it are handed over. A feed's `audiobookshelfSyncExcluded` (feed GET and PATCH) opts it out.
  - `PUT` returns 400 with the field named, 400 when `serverUrl` changes without a non-empty `apiKey` in the same request, and 409 when the key cannot be stored. Plain `http://` is allowed for localhost, private or loopback IPs, and host names that resolve only to private addresses.
- `POST /api/v1/settings/audiobookshelf/test` - Check a server and API key from the body (`serverUrl`, `apiKey`, falling back to the saved values). Always 200; read `ok` (10 per minute)
- `GET /api/v1/settings/audiobookshelf/libraries` - Podcast libraries and their folders as `libraries`. 400 when the connection is not saved, 502 when the server refuses, redirects, or is unreachable (10 per minute)
- `POST /api/v1/settings/audiobookshelf/sync` - Sync now. Returns `ran`, `ok`, `detail` (`ok` or a reason code), `created`, `pushed`, `updated`, `removed`, and `trimmed` (episodes deleted to apply a limit). It returns 200 with `ran: false` when sync is disabled or blocked, and 409 when a sync is already running (10 per minute)
- `GET /api/v1/settings/youtube/sb-user-id` - Reveal the stored SponsorBlock private user ID as `sbUserId`, or 404 `not_configured` (10 per minute)
- `POST /api/v1/settings/youtube/sb-user-id/generate` - Create and store a SponsorBlock private user ID for people without the browser extension. Returns 409 with `error: "configured"` whenever an ID is stored, and 409 with `error: "provider_crypto_unavailable"` when secret encryption is unavailable (10 per minute)
- `POST /api/v1/youtube/preview` - Look up a channel, handle, playlist, or video and matching RSS feeds. A watch link with a playlist returns the playlist and a separate `videoId`.
- `GET /api/v1/youtube/search?q=` - Ranked playlist and channel candidates for a show name. Playlists the channel owner marked as a podcast rank first. It uses the Data API when a key is set and yt-dlp otherwise, and caches results for 10 minutes. Returns `enabled: false` without a lookup when YouTube feeds are disabled. 400 without `q`, 502 when the lookup fails, 429 when rate limited.
- `POST /api/v1/settings/youtube/reset` - Restore the YouTube tunables, proxy, and extra yt-dlp arguments to their defaults.
- `POST /api/v1/youtube/one-offs` - Add a video to One-offs. A watch link with a playlist adds only the video. Both YouTube endpoints return `enabled: false` without a lookup when YouTube feeds are disabled.
- `DELETE /api/v1/feeds/{slug}/episodes/{episode_id}` - Delete a local or One-offs episode and its files. HTTP 202 means the episode is busy. A processing episode is told to stop, and the server deletes it when its processing or upload ends. No retry is needed.
- `POST /api/v1/feeds/{slug}/episodes/passthrough` - Set or clear the per-episode pass-through override. Body `{"episodeIds": [...], "enabled": true}` with 1 to 500 episode IDs. A flagged episode is relayed with no transcription, ad detection, or cutting, even when the feed's processing mode is not pass-through. The audio may still be transcoded to MP3 when the publisher's file is not already MP3. Enabling queues a normal reprocess for each episode so the pass-through branch runs now; disabling returns the episode to its feed's processing mode. Repeated IDs are deduplicated. 5 per minute.
- `POST /api/v1/feeds/{slug}/import/upload` - Local feeds only. Stage files for a bulk archive import. Multipart, repeated field `files`, saved under each file's original name in the feed's staging area so a later scan can parse the `sNNeNN` naming scheme. A name that is empty, starts with a dot, is over 255 UTF-8 bytes, or contains a path separator, `..`, or NUL is rejected for that file only. Up to 1 GB in total.
- `POST /api/v1/feeds/{slug}/import/scan` - Local feeds only. Dry run: scans the staging area and the import directory and returns the plan to review. Nothing is written. Body: `source` (`staging`, `directory`, or `both`, default `both`) and `overwrite` (default false; when true, a file whose `sNNeNN` ID matches an existing episode replaces it and discards its transcripts, chapters, and processing state, rather than failing as a collision).
- `POST /api/v1/feeds/{slug}/import/commit` - Local feeds only. Takes the scan body plus the `planHash` from the latest scan. The server scans again and returns 409 when the hash differs because a file changed. It starts a background job and returns 202; only one import per feed runs at a time, and a second commit when one runs is also a 409. The first commit into an empty feed queues nothing for auto-process; a later commit into a feed that has episodes does.
- `GET /api/v1/feeds/{slug}/import/status` - Local feeds only. Progress of the feed's background import job. A feed that never imported reads as idle.
- `DELETE /api/v1/feeds/{slug}/import/staging` - Local feeds only. Empty the feed's upload staging area. The UI clears it at the start of each file selection, so this is for wiping an abandoned upload by hand.
- `POST /api/v1/youtube/test-key` - Check a Data API key, or the stored one when `apiKey` is omitted
- `POST /api/v1/youtube/cookies`, `DELETE /api/v1/youtube/cookies` - Save or remove the Netscape cookies file used by yt-dlp
- `POST /api/v1/youtube/ytdlp/update` - Update the data-volume yt-dlp now (6 per hour)
- Episode responses on YouTube feeds include `sponsorBlock` (`state`, `attempts`, `nextCheckAt`, `segmentCount`, `note`, `lastError`). It is `null` elsewhere.
  - Episode detail adds `submitAllowed` and `submitBlockReason` (why submission is blocked, `null` when allowed).
- `GET /api/v1/podcast-search?q=query` - Search podcasts via the configured directory (Apple iTunes by default, or Podcast Index)
- `POST /api/v1/settings/podcast-index/test` - Send the same signed request the podcast search uses (a one-result search) with the saved Podcast Index credentials. A pass means search will work. Unsaved form values are not used; save them first. 429 when rate limited.
- `GET /api/v1/feeds/{slug}/episodes` - List episodes with sorting, status, pagination, and literal case-insensitive title `search`. Each row includes `audioRemoved`, true for a Discovered episode that was processed before and has no processed or original audio file left. It also includes `transcriptAvailable`, true when a saved Whisper transcript exists that Re-detect ads can reuse (false for a publisher transcript or none). The latest-episode summaries in `GET /api/v1/feeds` include it as well; where a row source does not compute it, the field is omitted.
  - Search applies across the full feed before pagination. `jobState` reports live queue state.
  - `status=filtered` lists the episodes the feed's title, description, and duration filters match. `total` counts them, and it combines with `search`, sorting, pagination, and `selection=true`.
- `GET /api/v1/feeds/{slug}/episodes?selection=true` - Return matching episode IDs and action eligibility without full episode rows, capped at 501 rows (`truncated` is `true` past that cap).
  - The `selection` array contains `id`, `status`, `jobState`, `titleSkipped`, `descriptionSkipped`, and `durationSkipped`. `episodes` is empty.
  - Pagination is ignored. Bulk actions still accept at most 500 episode IDs.
- `POST /api/v1/feeds/{slug}/episodes/bulk` - Bulk episode actions (process, reprocess, reprocess_full, reprocess_llm, delete)
  - On the One-offs feed, `delete` removes the files and the episode rows for every listed episode, whatever its status. An episode that is processing or uploading is reported in `skippedEpisodes` with the reason `Deleting when processing stops`. A processing episode is told to stop, and the server deletes it when its processing or upload ends.
- `GET /api/v1/feeds/{slug}/episodes/{id}` - Episode detail with ad markers, transcript, live `jobState`, and processing-run statistics.
  - `episodeNumber` and `seasonNumber` are the episode's `itunes:episode` and `itunes:season` on a subscribed feed, or the values you set on a local feed. Each is `null` when there is none.
  - A marker whose pattern still exists includes `patternAudioState`: `active`, `off`, or `none`, the state of that pattern's audio fingerprint.
  - Each run in `processingRuns` includes `appVersion`, the MinusPod version that created it (null before 2.78.4). New runs include elapsed totals, stage timings, and aggregate FFmpeg time; older runs may have no timing data. `stats` also includes `originalSizeBytes` and `processedSizeBytes` (downloaded and processed file size; absent on older runs).
  - `transcriptSource` is `whisper`, `youtube_captions` (a YouTube feed that used the video's captions as the transcript), `upstream` (imported from the publisher feed on a pass-through episode, or used on a Skip ad detection feed with `usePublisherAssets`), or null with no transcript.
  - When the feed used publisher assets, each run in `processingRuns` also includes `transcriptSource`, `upstreamTranscript` (`timed`, or why the publisher transcript was not used), and `chaptersSource` (`id3`, `upstream`, or `generated`). The top-level `upstreamTranscript` below is a different field.
  - The top-level `upstreamTranscript` reports the publisher-transcript diff (status, coverage, spans) when the stage ran. An ad marker it corroborates includes `corroborated_by: "transcript_differential"`. See [Upstream Transcript Differential](transcript-differential.md) and `openapi.yaml`.
- `GET /api/v1/feeds/{slug}/episodes/{id}/peaks?start=&end=&resolution_ms=` - Waveform peaks for a window of the retained original, as `{"episodeId", "start", "end", "resolutionMs", "peaks"}` with each peak between 0 and 1.
  - A peaks file kept alongside the original serves requests when `resolution_ms` is a multiple of 10 and `start` is on the 10 ms grid. Other requests are decoded from the audio.
  - The first open of an episode builds the file. For an original longer than 45 minutes, the build runs in the background, and the route returns 503 with `Retry-After: 5` until it is ready. A shorter episode receives that 503 when another request has been building its file for more than 30 seconds.
  - A response is capped at 60000 peaks, so a long window receives a wider bucket rounded up to a multiple of 10 ms. `resolutionMs` reports the width used.
- `GET /api/v1/feeds/{slug}/episodes/{id}/transcript` - The full transcript text of an episode. 404 when there is none.
- `GET /api/v1/feeds/{slug}/episodes/{id}/original-transcript` - The transcript text captured before ad segments were cut. 404 when none was stored.
- `GET /api/v1/feeds/{slug}/episodes/{id}/original-segments` - The pre-cut transcript segments with timestamps. 404 when none were stored.
- `GET /api/v1/feeds/{slug}/episodes/{id}/final-segments` - The post-cut transcript segments with timestamps adjusted for the removed ads. 404 when none were stored.
- `GET /api/v1/feeds/{slug}/episodes/{id}/transcript-span?start=&end=` - The transcript text within a window, used by the ad editor to fill the text template when a new ad is marked. `start` and `end` are required.
- `GET /api/v1/feeds/{slug}/episodes/{id}/split-candidates?start=&end=` - Proposed divider points for a multi-sponsor ad marker. It finds ad-transition phrases in the transcript within the window and maps each to the start of the transcript segment it falls in. A window with no phrase returns no candidates and a single piece, which is a valid response. Candidates that would leave a piece shorter than the minimum ad duration are omitted.
- `GET /api/v1/feeds/{slug}/episodes/{id}/processed.mp3` - Stream the current processed (ad-free) audio under session auth. Range requests work. HEAD works as well. The public feed route serves the same file but requires a feed key when Authenticated feeds is enabled. 404 when the episode is not processed or the file is missing.
- `GET /api/v1/feeds/{slug}/episodes/{id}/chapters` - The episode's Podcasting 2.0 chapters (`application/json+chapters`) under session or token auth, with no feed key. Local chapter images point at the chapter-images route. `?download=1` sends it as an attachment. 404 when there are no chapters.
- `GET /api/v1/feeds/{slug}/episodes/{id}/transcript.vtt` - The episode's WebVTT transcript under session or token auth, with no feed key. `?download=1` sends it as an attachment. 404 when there is none.
- `GET /api/v1/feeds/{slug}/episodes/{id}/chapter-images/{filename}` - A local JPEG or PNG extracted from an embedded chapter. 404 when it does not exist.
- `GET /api/v1/feeds/{slug}/episodes/{id}/runs/{run_number}/log` - The captured pipeline log of one processing run (`run_number` matches `processingRuns[].runNumber`). `format=json` (default) returns parsed lines and `format=raw` downloads the JSONL file. `level` sets the minimum level for the json format. A log is stored only when the feed opts in and the retention setting is above zero. The 404 body tells a run that stored no log from one whose log the retention sweep removed. The optional `history_id` query parameter selects a single run by its `processingRuns[].historyId` (or the History entry `id`). Use it when two runs share a run number, for example, a stream preview and the first full run.
- `GET /api/v1/feeds/{slug}/episodes/{id}/artwork` - Serve an episode's cover, fetched from the publisher and cached on first request. The URL comes from the episode record, never from the caller.
  - Covers are cached once per feed by URL, so episodes that share a cover share one file.
  - `?size=thumb` serves a 256 px thumbnail (an unknown `size` is a 400).
  - A `v` that matches the token in the episode's `artworkThumbUrl` receives `Cache-Control: private, max-age=604800, immutable`. Otherwise, it sends an `ETag` and `Cache-Control: no-cache`.
  - Limited to 3000 requests per minute.
  - Redirects to the feed cover when the episode has none or the fetch is refused.
- `POST /api/v1/episodes/{slug}/{id}/reprocess` - Reprocess an episode. Body `mode`: reprocess, full, llm, or recut. `llm` re-detects on the existing transcript and `recut` re-cuts from the saved ad list; both skip transcription. `full` always transcribes the audio, even on a YouTube feed with captions enabled or a feed that uses publisher transcripts. See [Reprocessing](configuration.md#reprocessing) for the full mode reference.
  - The older `POST /api/v1/feeds/{slug}/episodes/{id}/reprocess` is the same handler and reads `mode` the same way. A request with no body or a non-JSON body runs the default `reprocess`.
  - On a pass-through feed, `reprocess`, `full`, and `llm` process the episode rather than relaying it again. The episode remains processed until it is set to pass-through again. The same holds for `reprocess`, `reprocess_full`, and `reprocess_llm` in the bulk action and for `reprocess-all`. Automatic runs on the feed remain pass-through; `recut` is unchanged. `llm` returns 400 when only a publisher transcript is saved; use `full` instead.
- `POST /api/v1/feeds/{slug}/episodes/{id}/cancel` - Cancel processing for a stuck episode
- `POST /api/v1/feeds/{slug}/episodes/{id}/queue-priority` - Change the dequeue priority of a queued episode. Send exactly one of `priority` (absolute, higher runs sooner) or `delta` (added to the stored value on the server). Both clamp to -1000 to 1000. A later change of the feed's `queuePriority` restamps the row and overwrites this value. 404 when the feed is unknown or the episode has no pending queue row. Returns the stored `priority`.
- `GET /api/v1/feeds/{slug}/episodes/{id}/progress` - One episode's live state. `state` is `processing` (a job is running, or a run is registered for it and has not published a job yet), `queued` (a pending queue row or a waiting-list entry), or `idle`. Returns `stage`, `progress` (0 to 100), `startedAt`, `elapsed` (seconds), `stageDetail`, `queuePosition`, `queueTotal`, `priority`, `episodeStatus`, and `stream`; fields that do not apply are null. `stream` is `{state, readySeconds, adsRemoved, lane}` when the episode has a streaming preview that is not retired (`lane` is always `stream`), else null. An episode with `episodeStatus` `streamed` reports `queuePosition` for its following normal run when one is queued. Queue numbers match `GET /api/v1/episodes/processing`. 404 when the feed or episode is unknown.
- `POST /api/v1/feeds/{slug}/episodes/{id}/approve` - Publish an episode waiting for manual approval. Returns `{"approved": true, "episode": {...}}`, or 409 when the episode is not waiting or does not exist.
  - Episode list and detail payloads include `processedMode` (`standard`, `keep_content`, `skip_detection`, `cue_only`, `passthrough`, `sponsorblock`, or `null`): the mode the last full run used. A standalone recut retains the earlier value, and episodes processed before it was recorded return `null`.
  - Episode payloads include `awaitingApproval`, `approvalPendingAt`, and `approvedAt`. Feed payloads include `awaitingApprovalCount` and `requireManualApproval`.
- `GET /api/v1/episodes/awaiting-approval?slug=&limit=&offset=` - Episodes waiting for manual approval across feeds, oldest first: `{"count": n, "episodes": [{"slug", "episodeId", "title", "podcast", "pendingSince", "adCount", "pendingReviewCount"}]}`
- `POST /api/v1/episodes/awaiting-approval/approve` - Approve `{"episodes": [{"slug": "...", "episodeId": "..."}]}` or every waiting episode of `{"slug": "..."}`. Rebuilds each feed once (10 per minute).
  - Returns `{"approved": n, "skipped": n, "remaining": n}`.
  - A `slug` request approves at most 500, oldest first. `remaining` is the rest.
- `GET /api/v1/episodes/held?limit=&offset=` - Episodes with detections held for review across feeds, same row shape as awaiting-approval without `pendingSince`
- `GET /api/v1/episodes/pending-recuts?slug=` - Episodes with review decisions that are not yet cut into the audio. A correction that changes the audio marks its episode rather than recutting it, so an episode with several decisions is listed once and cut once. `slug` limits the list to one feed.
- `POST /api/v1/episodes/pending-recuts/apply` - Queue one recut per pending episode, with the same preconditions as the per-feed segment re-render. Optional body `{"slug": "example-podcast"}` limits it to one feed. An episode without its retained original audio, or whose run is queued or running, is skipped and retains its mark. 429 when rate limited.
- `POST /api/v1/feeds/{slug}/episodes/{id}/regenerate-chapters` - Regenerate chapter markers and rewrite the ID3 chapters embedded in the MP3.
  - Returns 202 and runs in the background. The episode's `chaptersRegenerating` and `chaptersRegenError` fields report the run.
  - Returns 409 with `code: llm_disabled` when the LLM provider is `none`.
- `PUT /api/v1/feeds/{slug}/episodes/{id}/rating` - Rate an episode with `rating` set to `"up"` or `"down"` and optional `notes` (down only). `DELETE` clears the rating.
  - Legacy integers are still accepted: 5 means up and 1 to 4 mean down. Anything else is a 400. `rating.value` in responses and episode detail is `"up"` or `"down"`.
  - An up records a confirm correction for every cut ad marker and dismisses held ads without pattern learning. The response reports `confirmedMarkers` and `dismissedMarkers`.
  - It returns once the corrections are recorded. The audio fingerprints for those ads are built afterward in one background job and are not reported.
  - `confirm_markers` is optional. Omitted behaves as true. `false` on an up stores the rating only: no confirmed cuts, no dismissed held ads, no SponsorBlock upvotes.
  - With `sbVoteEnabled` enabled, an up also upvotes in the background each SponsorBlock segment cut from the episode that has no sent vote.
- `GET /api/v1/feeds/{slug}/episodes/{id}/sponsorblock/candidates` - Segments a person may submit to SponsorBlock for a YouTube episode, with the evidence behind each, or the reason none are allowed
- `POST /api/v1/feeds/{slug}/episodes/{id}/sponsorblock/submit` - Send the reviewed segments to SponsorBlock under the stored private user ID and record the outcome. A 502 (SponsorBlock request failed) includes a short `error` string alongside `results`
- `POST /api/v1/feeds/{slug}/episodes/{id}/sponsorblock/vote` - Vote `up` or `down` on a SponsorBlock segment the episode used (body `{"uuid", "vote"}`). The vote is sent to SponsorBlock with the stored user ID and recorded on the episode. Requires the setting `sbVoteEnabled` and a stored user ID. Rate limited to 30 per minute.
  - Errors: 409 `vote_disabled`, `no_user_id`, or `own_submission`; 404 `unknown_segment`; 400 `invalid_vote`.
  - A vote SponsorBlock refuses or that cannot be sent is a 502 with the failure recorded. A SponsorBlock rate limit is a 429 with `Retry-After`.
  - Repeating a sent vote sends nothing.
- `POST /api/v1/feeds/{slug}/reprocess-all` - Batch reprocess all episodes
- `POST /api/v1/feeds/{slug}/rerender-segments` - Queue a recut for every processed episode of the feed that still has its retained original, saved transcript segments, and ad detections. Each recut resolves segment-category actions against the current per-feed and global settings, so this applies a changed segment-category setting to episodes already processed. 429 when rate limited.
- Feed objects include three platform fields:
  - `daiPlatform`: the platform detected from the feed URL or an enclosure URL (read-only).
  - `daiPlatformOverride`: a platform ID you set, or null.
  - `daiPlatformHint`: a platform found only in the feed text, a label (read-only).
  - The effective platform is the override when set, else `daiPlatform`. It is the only platform that pattern scope and sharing use, and a refresh never changes the override.
  - `PATCH` accepts `daiPlatformOverride`: a known platform ID from `GET /api/v1/platforms`. Null or blank clears it; anything else is a 400.
  - A `daiPlatform` in a `PATCH` body sets the override when it differs from the detected platform, and clears it when it equals the detected platform or is empty.
  - An override also enables the automatic differential fetch, since setting a platform indicates that the feed uses its ad insertion.
  - Detection reads the host of the feed URL and of each enclosure URL and makes no network requests. It looks through tracking prefixes (for example, `dts.podtrac.com/redirect.mp3/<host>/...`) to the innermost listed host. An enclosure whose own host is a listed platform belongs to that platform.
- Feed objects (list, detail, and every feed write response) include read-only `sourceGuid` and `sourceGuidStatus`. Both are null until the feed first refreshes, and neither equals the served feed's `podcast:guid`.
  - `declared`: the source show's `podcast:guid`, from the upstream feed when it declares a valid UUID.
  - `derived`: otherwise derived from the feed's canonical URL after permanent (301 and 308) redirects and any `itunes:new-feed-url`.
  - `private`: no GUID is kept for a feed that looks private or paid. When in doubt, it counts as private. A feed looks private when it has any of the following:
    - Credentials or a token-like value in its URL path, query, host, or fragment.
    - A member or private host.
    - A local or internal host name or address.
    - `itunes:block`.
  - `self`: no GUID is kept for a source that resolves to the GUID MinusPod itself serves. The same holds for a source whose feed is generated by another MinusPod instance (its channel `generator` names MinusPod).
- `GET /api/v1/feeds/{slug}/ad-distribution` - Histogram of where ads have historically been cut across the feed's episodes, with learned prior zones. Informational; independent of the learned-positions experiment toggle.
- `POST /api/v1/feeds/{slug}/episodes/{id}/retry-ad-detection` - Retry ad detection only. With `llmProvider` set to `none`, it reruns the model-free detectors (audio fingerprints and text patterns), so a newly added pattern is applied to an episode already processed
- `POST /api/v1/episodes/{slug}/{episode_id}/corrections` - Submit ad corrections.
  - Fingerprints:
    - A `create`, `confirm`, or `adjust` correction also stores an audio fingerprint from the retained original, whatever the LLM provider. Each pattern is fingerprinted only over its own span. A pattern split from a longer one whose span cannot be located receives none.
    - `create` and `confirm` never replace an existing fingerprint or a deleted-audio marker. `adjust` rebuilds from the adjusted span even after a delete.
    - The response includes `fingerprintStored` and, when false, `fingerprintSkippedReason`. Both are absent when the request created or linked no pattern (no sponsor could be resolved, or the span did not pass the learning gates); `pattern_id` is then null.
    - If reasons differ between patterns, the first of `audio_removed`, `fingerprint_exists`, `span_covers_multiple_patterns`, `span_not_found`, `original_not_retained`, `segment_too_short`, `not_distinctive`, and `fingerprint_failed` is reported. `span_not_found` comes from a split or trim whose text cannot be located in the source transcript.
    - Storing a fingerprint is best effort and never fails the correction.
  - AdSieve patterns:
    - A per-ad `confirm` of a match made by an AdSieve pattern upvotes that pattern once when consent is `contribute`. An existing vote remains. The episode thumbs-up does the same via `PUT /api/v1/feeds/{slug}/episodes/{episode_id}/rating`, once per pattern, for each ad it confirms.
    - A `reject` of such a match sends nothing and adds `adsieveVoteOffer` (`patternId`, `communityId`, `sponsor`) unless the pattern is already downvoted.
  - A `reject` without `original_ad.pattern_id` takes the ID from the stored marker if the rejected span covers more than half of the span the pattern matched. Only then does it add to the pattern's `false_positive_count`, store the ID on the correction, and return `adsieveVoteOffer`. A `reject` that covers half or less is recorded but does not add to the count and returns no `adsieveVoteOffer`. `confirm` and `adjust` never take the marker's ID.
  - A `reject` marks the matching fingerprint match as rejected. A later `confirm` or `adjust` that removes that rejection restores the match.
  - A correction whose original ad `start` or `end`, or whose `adjusted_start` or `adjusted_end`, is not a finite number is a 400 and nothing is recorded.
  - `create`:
    - It also records a user confirm over its span, and the latest decision takes precedence. The confirm replaces earlier not-an-ad rows that match the span, lifts a reviewer reject over it, skips the duration checks, and ends an earlier trim's protection over the span. A later `reject` of the added ad deletes that confirm.
    - Refused with nothing stored:
      - A span of less than 1 second (400).
      - A span longer than the confirmed maximum, 900 seconds by default (400).
      - A category that resolves to Keep or Mark for the feed (409).
    - Without a `category`, it stores `sponsor` on the marker and the pattern. An unknown category is a 400.
    - Repeating a create for the same span adds no marker or correction rows. The same span means each edge within 0.5 s, when the added ad is still confirmed. The response is the same 200 body, with `fingerprintStored` false and `fingerprintSkippedReason` `fingerprint_exists`.
- `DELETE /api/v1/episodes/{slug}/{episode_id}/corrections/{correction_id}` - Delete one correction row of that episode, whatever its origin. Patterns, fingerprints, audio, and stored markers remain as they are; the next redetect or recut no longer sees the correction.
- `GET /api/v1/patterns/corrections/unresolved` - List legacy corrections with no feed assignment and the evidence for safe candidates
- `POST /api/v1/patterns/corrections/{id}/assign` - Assign one unresolved correction after `confirm: true`
- `DELETE /api/v1/patterns/corrections/{id}` - Delete one unresolved correction without changing patterns, history, media, or feeds
- `POST /api/v1/patterns/corrections/unresolved/bulk` - Assign or delete 1 to 500 unique correction IDs in one transaction. Both actions require `confirm: true`; assignment also requires one feed proven for every row. One stale or invalid row rejects the batch.
- `GET/POST /api/v1/feeds/{slug}/cue-templates` - List a feed's audio-cue templates, or mark a new one from a window of an episode's original audio (`episodeId`, `startS`, `endS`, `cueType`). See [Audio Cue Detection](audio-cues.md#marking-a-cue)
- `PATCH/DELETE /api/v1/cue-templates/{id}` - Enable or disable, change scope (`podcast` or `network`), set `scoreThreshold`, move the capture window (`sourceOffsetS` and `durationS`; 409 when the original has aged out), or delete a template. See [Managing cues](audio-cues.md#managing-cues)
- `GET /api/v1/cue-templates/{id}/export` - Download a template as a portable zip (lossless WAV plus JSON manifest)
- `GET /api/v1/cue-templates/{id}/audio` - Stream the raw audio of a cue template as inline WAV. 404 for an unknown template.
- `POST /api/v1/feeds/{slug}/cue-templates/import` - Import a template zip into a feed (multipart `file`); the MFCC is recomputed from the WAV, and sample-rate or channel mismatches are rejected. The manifest's `schemaVersion` field is reserved for a future format change and is checked only for parsing.
- `GET /api/v1/feeds/{slug}/episodes/{id}/cue-loud-spots` - Template-free energy pass over an episode's original audio; returns candidate "loud spots" the capture UI marks as jump points
- `GET /api/v1/feeds/{slug}/episodes/{id}/cue-candidates` - Find-audio-cues scan: recurring in-episode stings (speech-like ones dropped) plus intros and outros shared across the feed (powers the Find audio cues button)
- `GET /api/v1/feeds/{slug}/episodes/{id}/detected-cues` - Audio cues already found on an episode, as candidates for a cue template. It merges the episode's stored cue signals (template and spectral) with a template-free loud-spot pass over the original audio, each labeled by source. Advisory only: it does not change the cut.
- `POST /api/v1/feeds/{slug}/episodes/{id}/cue-candidates/dismiss` - Dismiss a candidate sound feed-wide (`start_s`, `end_s`, optional `label`; spans over 120 seconds are rejected). Stores the span's fingerprint from the retained original; future candidate scans suppress matching sounds
- `GET /api/v1/feeds/{slug}/cue-candidate-dismissals` - List the feed's dismissed sounds, newest first
- `DELETE /api/v1/cue-candidate-dismissals/{id}` - Undo a dismissal; the sound becomes suggestible again
- `POST /api/v1/feeds/{slug}/episodes/{id}/cue-scan` - Run every enabled template against an episode as a diagnostic and return per-template peak scores and match times (optional `scoreThreshold` override)
- `POST /api/v1/feeds/{slug}/episodes/{id}/cue-template-preview` - Run a single template (`templateId`) against an episode
- `POST /api/v1/feeds/{slug}/cue-cross-episode-scan` - Full-body cross-episode scan for recurring segments (`episodeIds`, 2 to 5). See [Finding cues across episodes](audio-cues.md#finding-cues-across-episodes)
- `POST /api/v1/feeds/{slug}/cue-templates/{id}/optimize-window` - Find the capture window with the best mean match score. See [Optimizing the cue window](audio-cues.md#optimizing-the-cue-window)
- `POST /api/v1/cue-detections/{id}/verdict` - Set a cue detection's review verdict with `{"verdict": "pending" | "confirmed" | "rejected"}`. The verdict is an advisory quality signal for a feed's cues and never changes an episode's cut.
- `GET /api/v1/feeds/{slug}/cue-detections/advisory` - Per-feed cue health: outcome and verdict counts, match-score range, and confirm rate across the feed's processed episodes.
- `POST /api/v1/feeds/{slug}/cue-threshold-suggest` - Suggest a global cue match threshold for the feed by sweeping a sample of episodes. Body `episodeId` (the anchor episode, required) and optional `rescan` to skip cached results. The suggestion is advisory; a cue below 0.80 confidence does not change cuts whatever this value is.
- `GET /api/v1/cue-detections/aggregate` - The per-feed advisory shape across all feeds, plus a match-score histogram.
- `GET /api/v1/detections` - List ad detections across all feeds. Powers the Patterns > Ad Review tab.
  - Parameters: status filter (`needs_review`, `pending`, `rejected`, `accepted`, `all`; default `needs_review`), podcast slug (`feed`), free-text search (`q`), sort (`date`, `confidence`, `podcast`), order (`asc`, `desc`), pagination (`page`, `limit` 1 to 100, default 20).
  - A detection with a `patternId` also includes `patternAudioState` (`active`, `off`, or `none`).
  - A detection whose hold was closed automatically includes `autoClosed: true` and `closedHoldReason`, with status `rejected`.
- `POST /api/v1/detections/close-pending` - Close every pending hold the automatic rule would close, optionally for one feed (`{"feed": "<slug>"}`). Returns `{closed, episodes, skipped}`. Rate limited to 10 per minute.
  - It updates stored markers and counts and never recuts.
  - Only processed episodes are touched. An episode whose markers changed during the close is counted in `skipped`.
  - Only feeds where holding is disabled are touched. A feed that holds is left unchanged, and naming one returns zeros.
- `GET /api/v1/patterns` - List ad patterns. Filter by scope (`all`, `global`, `network`, `platform`, or `podcast`) and by `source` (`local`, `community`, `imported`, or `sponsorblock`).
  - Each pattern includes `cleanup_queued` (boolean): true when it waits for its automatic cleanup review and takes no part in matching. The single-pattern routes return the same field.
  - Each pattern includes an `audio` summary with `state` (`active`, `off`, or `none`), `available`, `matchCount`, and `meanSimilarity`. `GET /api/v1/patterns/{id}` returns the same summary.
  - The summary checks no files, so `available` means a source episode still has its original recorded. `GET /api/v1/patterns/{id}/audio` does the file check.
- `PUT /api/v1/patterns/{id}` - Update a pattern's fields, including `scope` (`global`, `network`, `platform`, or `podcast`; anything else is a 400).
  - `platform`: limits the pattern to feeds served by one ad platform. It requires `daiPlatform` in the body, or one already stored on the pattern, and the ID must be in the platform list or the request is a 400.
    - When the one-time patterns table upgrade has not completed (check the startup log), setting platform scope is a 409 with code `patterns_upgrade_incomplete`.
    - Leaving platform scope retains the stored `dai_platform`. A feed with no effective platform matches no platform-scope pattern.
    - A feed's detected platform is named by the host of its feed URL or of an enclosure URL (behind any tracking prefixes). Text elsewhere in the feed, such as a show-notes link, sets only the `daiPlatformHint` label and never matches or shares a platform pattern.
  - `network`: also sets the pattern's network from the optional `networkId` in the body (trimmed, at most 100 characters). Without it, a pattern already in network scope retains its network. Any other pattern takes the effective network of its feed (the network override when set, else the detected network). A pattern with no feed network and no `networkId` is a 400.
  - The global and podcast scopes leave the network as it is.
- `GET /api/v1/patterns/stats` - Pattern database statistics
- `GET /api/v1/patterns/health` - Report on patterns too large to match well. Returns totals plus `issues`, with `critical_count` for patterns over 3500 characters and `warning_count` for patterns over 2500.
- `GET /api/v1/patterns/contaminated` - Active patterns that contain several ad-transition phrases and may be merged multi-sponsor ads. Returns `count` and `patterns`.
- `POST /api/v1/patterns/{id}/split` - Split a contaminated pattern into single-sponsor patterns. The original is disabled and a new pattern is created for each detected sponsor segment. When the original has audio that is enabled, each new pattern is fingerprinted over its own span of the recorded source episode. When that source is gone, a retained in-scope match is used. With no retained source, the response includes `fingerprintStored: false`; that never fails the split.
- `GET /api/v1/patterns/export?include_corrections=` - Download all patterns as JSON for backup or transfer. Each row retains its `source`. `include_corrections` attaches each pattern's correction rows as `corrections`.
- `POST /api/v1/patterns/backfill-false-positives` - Fill in transcript text for false-positive corrections made before cross-episode matching existed, by extracting it from each correction's original boundaries.
- `POST /api/v1/patterns/bulk-delete` - Permanently delete patterns by `ids` or by `source` (`local`, `community`, `imported`, or `sponsorblock`). `confirm: true` and `expected_count` are both required, and the call is rejected when the matched count differs from `expected_count`.
- `POST /api/v1/patterns/bulk-disable` - Same body as bulk-delete, but sets the patterns inactive rather than deleting them.
- `POST /api/v1/patterns/{id}/protect` - Mark an AdSieve pattern as protected from sync. `DELETE /api/v1/patterns/{id}/protect` clears the flag.
- `POST /api/v1/patterns/preview-export` - Read-only readiness check for `{"ids": [...], "overrides"?: {...}}`. No file is produced. The earlier `POST /api/v1/patterns/submit-bundle` download is removed and returns 404.
  - Core response:
    - `ready`: pattern IDs. A pattern with warnings is also in `ready`.
    - `warnings`: `{id, sponsor, warnings: [{code, message, suggestion?}]}` for ready patterns with non-blocking findings. `suggestion` is the AdSieve spelling, only on `new_sponsor` and `sponsor_spelling`.
    - `rejected`: `{id, sponsor, reasons, code}`. `code` is `not_found`, `adsieve_state`, `local_feed`, `tier`, `variant`, `invalid`, or `sponsorblock_source`. Only `invalid` is fixable by editing the sponsor. `sponsorblock_source` means the pattern was learned from SponsorBlock data and can never be shared.
    - `tiers`: `{id, allowed, narrowest}` for each ready pattern. It lists the sharing tiers the pattern can use, from the narrowest reach to the widest, out of `show`, `network`, `ad_platform`, and `all`, and the narrowest that fits.
    - `ready_count`, `warning_count`, `rejected_count`.
  - With the consent Receive and contribute, the response also includes:
    - `submissions`: `{id, tier, body, base}`, the exact request body that would be sent, and the `{sponsor, aliases}` that body would contain with no override applied.
    - `dedupe`: `{id, band, communityId, similarity, matchPatternId?, matchSponsor?, matchExcerpt?}` for each ready pattern, with band `new`, `variant`, or `duplicate`. A variant or duplicate also names the local AdSieve row it matched. That is its ID, sponsor, and a text excerpt of at most 120 characters, truncated on a word boundary and ended with `...`.
    - The body field `tiers` (`{id: tier}`) builds a pattern's body for the chosen tier.
  - Variants and tiers:
    - An AdSieve pattern the operator edited is ready as a variant of its original (`variantOf` in its `tiers` entry). The following are rejected with a reason:
      - An unchanged one.
      - One whose original is not confirmed or was removed.
      - One whose sponsor or language changed.
      - An edit 95 percent or more similar to the original.
    - Intros, outros, recaps, interactions, and self promos can use only `show`. A cross promo never uses `all`.
    - A feed with no source GUID has no `show` tier. One whose network was typed in or is not an active listed network has no `network` tier. One with no detected listed ad platform has no `ad_platform` tier. A pattern left with no tier is in `rejected` with a reason that explains why.
  - Local feeds: a pattern counts as local via its own feed or the feed of the episode it was learned from.
    - When the instance has Receive and contribute (the AdSieve check), such a pattern is in `rejected` with the reason `This pattern comes from a local feed, which is not shared.`
    - A pattern already submitted is omitted as `submitted` instead.
    - A file export check without that consent is unaffected, as is a global pattern with no recorded feed.
  - Warning codes (each at most once per pattern):
    - `long_duration`: over 120 seconds.
    - `new_sponsor`: sponsor not on the built-in list.
    - `sponsor_spelling`: another spelling is on the AdSieve list.
    - `foreign_domain`: the text names a web domain that is not the sponsor's or an alias's.
    - `ragged_start`: may start mid-sentence (a lowercase word, a clause-opening word, or leading punctuation).
    - `ragged_end`: may end mid-sentence (no sentence-ending punctuation). Both ragged codes are advisory and skipped for text with no sentence punctuation at all.
    - `episode_specific`: an intro or outro with an episode number or a date.
  - Omitted: disabled patterns and patterns not matched within the `pattern_cleanup_unused_days` setting are omitted from both lists and counted in `omitted_count`. `omitted_reasons` is `{disabled, unused, submitted, queued}`, where `queued` is a pattern still waiting for its automatic cleanup review. Therefore, `ready_count` + `rejected_count` + `omitted_count` is the number of distinct IDs sent.
- `POST /api/v1/community-patterns/sync` - Start an AdSieve sync in the background (body `{"full"?: bool}`; 6 per hour). 202 `{started: true}`; 409 `consent_required` when consent is not `receive` or `contribute`; 409 `sync_in_progress` when one runs.
- `GET /api/v1/community-patterns/sync-status` - The `GET /settings/community-sync` object plus `running` (true when a sync runs).
- `POST /api/v1/community-patterns/submit` - Queue patterns for AdSieve. Body `{"items": [{"id", "tier", "overrides"?}]}` (1 to 50). Requires the consent Receive and contribute (409 `consent_required`).
  - Each item is checked again with the readiness check, so a pattern from a local feed is `refused` here as well. Its `tier` must be one the pattern may use.
  - Returns 202 with `{"items": [{id, outboxId, outcome, reasons?}], "held"}`.
    - `held` is null normally, and `{count, until}` when an AdSieve rate limit hold is active. During a hold, submissions are accepted and wait in the outbox until `until` (or Retry now). Nothing is sent in the meantime.
    - `outcome` is one of:
      - `queued`: a background sender delivers it.
      - `confirmed_existing`: a match of 95 percent or more is counted as an upvote on the existing AdSieve pattern instead.
      - `refused`, with `reasons`.
  - An edited AdSieve pattern is sent as a variant of its original. An unedited one is refused.
  - The Share to AdSieve button (bulk, up to 50 items) and the pattern editor's Share tab (one item) both call `POST /api/v1/patterns/preview-export` and then this route.
  - The result is written to the pattern as `community_submit_result` and `community_submitted_at`.
- `POST /api/v1/community-patterns/hold/retry` - End the AdSieve rate limit hold early. Clears the hold, releases the writes it deferred, and starts the sender, then returns 200 `{cleared, released}` (`cleared` false and `released` 0 when no hold is active). Requires the consent Receive and contribute (409 `consent_required`). If AdSieve still limits this instance, its next 429 records the hold again.
- `GET /api/v1/community-patterns/outbox` - Queued and finished AdSieve writes, `?ids=1,2` for chosen rows or the 50 latest: `{items: [{id, kind, patternId, status, result, lastError, nextAttemptAt}]}`.
  - `status` is `pending`, `sending`, `done`, or `failed`.
  - `result` contains the server's response (`created`, `variant`, `duplicate`, or `reasons` for a rejection).
  - A `done` result also includes `dropped_variants`, the variants AdSieve did not keep: `[{side, index, reason}]`. `side` is `intro` or `outro`, `index` the position in the submitted list from 0, and `reason` one of `duplicate`, `too_short`, `no_words`, `too_few_words`, or `no_overlap`. Empty when none were dropped.
- `GET /api/v1/community-patterns/network-sponsors` - The AdSieve sponsor list as the last sync stored it, read only: `{status, fetchedAt, sponsors: [{name, aliases, patterns, seed, localSponsorId}]}`. Display only; detection never reads it.
  - `status` is `ok`, `sync_off` (consent is Neither), or `not_fetched`. A status other than `ok` returns an empty list.
  - `localSponsorId` is the ID of the known sponsor that shares the name or an alias (the lowest ID when several do), or null.
- `GET /api/v1/community-patterns/network-stats` - The AdSieve network totals as the last sync stored them, read only: `{status, fetchedAt, stats}` with the same `status` values.
  - `stats` is null unless `status` is `ok`, otherwise `{patterns, byTier, byCategory, sponsors, shows, activeUsers, addedPerDay: [{date, patterns}], latestChange: {seq, at}, serverVersion, contractVersion}`.
  - `addedPerDay` is the server's last seven UTC days, oldest first.
- `POST /api/v1/patterns/{id}/vote` - Vote on an AdSieve pattern. Body `{"vote": "up"|"down"|"undo", "reason"?}`. `reason` is allowed only with `down`: `false_positive`, `wrong_sponsor`, `not_an_ad`, `contaminated_text`, or `other`.
  - Returns the updated pattern immediately. The write to the pattern server goes through a background queue, so an unreachable or rate-limited server never fails the call.
  - A downvote disables the pattern here and keeps it disabled across syncs.
  - Errors: 409 `not_adsieve` for your own patterns, 409 `consent_required` unless consent is `contribute`, 400 `invalid_vote` or `invalid_reason`.
  - Pattern objects include `community_vote`, `community_vote_reason`, `community_vote_at`, `community_removal_reason`, `community_submitted_at`, `community_submit_result`, `community_variant_id`, and `adsieveEditState` (`own`, `not_synced`, `unedited`, or `edited`).
- `DELETE /api/v1/community-patterns/all` - Remove every AdSieve pattern and the sync history (body `{"confirm": true}`). Returns `deleted`, `comesBack` (true when consent is `receive` or `contribute`, which also resets the cursor and requests a full sync), and `nextSyncAt`.
- `GET` and `PUT /api/v1/settings/community-sync` - AdSieve consent and server settings.
  - `GET` returns `consent` (`neither`, `receive`, `contribute`, or null before an answer), `consentPromptMoved`, `enabled` (read only, and true when consent is receive or contribute), `serverUrl`, and `frequency` (`daily` or `weekly`). It returns `nextSyncAt`, `lastRun`, `lastSuccessAt`, `lastChanged`, `lastError`, `lastSummary`, and `cursor`. It also returns `categories`, `categoryBreakdown`, `communityPatternsMatchingEnabled`, `communitySnapshotsKeep`, `instanceIdSet`, `publicSubmitterId`, `cryptoReady`, `serverContract`, and `writesPaused`.
    - `writesPaused` is null, or `reason`, `server`, and `pinned` when submissions and votes are paused because the server's API version differs. A server that does not report a version never pauses.
  - `PUT` accepts any of `consent`, `serverUrl`, `frequency`, `categories`, `communityPatternsMatchingEnabled`, `communitySnapshotsKeep`, and `instanceId` (64 hex characters, stored lowercase; null is a 400) and validates every field before writing any.
    - `enabled` in the body is a 400 with code `use_consent`. `cron` is a 400 with code `cron_retired`.
    - Choosing `contribute` creates an instance ID when none is stored (409 `provider_crypto_unavailable`, nothing changed, when secret encryption is unavailable). Leaving `contribute` discards unsent submissions and votes and retains the ID.
    - The following request a full sync: moving from `neither` or unanswered to `receive` or `contribute`, changing `categories`, and changing `serverUrl`. Moving to a different host also discards unsent submissions and votes.
    - Patterns the new server does not list are removed at the next sync, except ones you protected or edited.
    - An API token that sends `serverUrl` or `instanceId` receives 403 with code `session_only_field`, and nothing in the body is written.
    - `serverUrl` must be `https://`. Plain `http://` is accepted only for `localhost` and loopback addresses because the instance ID is a bearer credential.
- `GET /api/v1/settings/community-sync/instance-id` - Reveal the stored instance ID as `instanceId`, or 404 `not_configured` (10 per minute, session only)
- `GET /api/v1/community-patterns/snapshots` - Saved sync-history copies of the AdSieve patterns, newest first: `{snapshots: [{id, takenAt, patternCount, cursor, serverOrigin}]}`.
  - One is saved before each sync that writes. The latest `communitySnapshotsKeep` are kept. Removing all AdSieve patterns deletes them.
  - `serverOrigin` is the `scheme://host:port` of the server the rows came from:
    - Null: saved before origins were recorded. It restores unless a server change is waiting for its first full sync.
    - Empty string: saved when such a change was waiting. It never restores.
    - Any other value: restores only when it matches the configured server.
- `GET` and `PUT /api/v1/settings/community-sync` - Include `communitySnapshotsKeep`, the number of sync-history copies kept (integer 1 to 3, default 3). A value outside 1 to 3 or not an integer is a 400. Lowering it deletes the extra oldest copies in the same save.
- `POST /api/v1/community-patterns/snapshots/{id}/restore` - Roll the AdSieve patterns back to a snapshot. Returns `restored`, `reinserted`, `reinsertedNewId`, `removed`, and `skippedProtected`.
  - Rows retain their IDs and the operator's own fields (protected flag, match stats, and an active state set by hand). A row a sync enabled or disabled returns to its snapshot state.
  - Local patterns are never touched.
  - Errors: 404 for an unknown snapshot; 409 with code `snapshot_server_mismatch` (nothing changed) when `serverOrigin` rules the snapshot out; see the list route.
- `POST /api/v1/patterns/import` - Import `{"patterns": [...], "mode": "merge"|"replace"|"supplement"}`.
  - Response: `imported`, `updated`, `skipped`, `kept`, `deleted`, `rejectedCount`, `rejected`, and `warnings`. `rejected` and `warnings` are lists of `{index, reasons}`, where `index` is the row's position in the upload. `kept` and `deleted` are 0 outside `replace`.
  - Refused rows (the other rows still import):
    - A row with an HTML tag, angle bracket, control character, invisible character, or direction override in its text, variants, sponsor name, network ID, podcast ID, or DAI platform.
    - A sponsor name that matches no existing sponsor and fails the AdSieve name rule: at most 60 characters and 6 words, only letters, digits, and `& . ' - + ! / , ( )`. A name that cleans to nothing, such as one made only of quotes, is refused as well. A blank or missing sponsor still imports without one.
    - A name that matches an existing sponsor, ignoring case, spacing, and a possessive, is not checked, so restoring a backup onto its own instance is unaffected.
  - Row handling:
    - Variants that older exports stored JSON-encoded are decoded. Variants that cannot be read are skipped and listed in `warnings`, and the rest of the row still imports. Blank entries in a variants list are dropped in every mode.
    - A row with `source` `sponsorblock` imports as `sponsorblock` (and marks a matching stored row `sponsorblock`). Any other `source` imports as `local`.
    - A row with scope `platform` requires a `dai_platform` that is in the platform list. Otherwise, the entire upload is a 400 (409 with code `patterns_upgrade_incomplete` when the patterns table upgrade has not completed). Such a row matches a stored pattern only when its platform is equal as well.
    - A row identical to an earlier row in the file is counted in `skipped`.
  - Matching: `merge` and `supplement` match a row to an existing pattern only when sponsor, scope, network ID, podcast ID, and text (whitespace-normalized) are all equal. The sponsor is resolved to a sponsor record, so letter case and extra spaces do not matter.
    - `merge` writes the row's variants and category onto the match. An empty value in the file leaves the stored value unchanged, the stored text is kept, and a match that changes nothing counts in `skipped`.
    - `supplement` skips a match.
    - Every other row is added.
    - A row that matches an AdSieve pattern is skipped in both modes, and that pattern is left unchanged.
  - `replace` matches rows the same way:
    - A stored pattern the file contains is updated like `merge` and retains its ID, audio fingerprint, and corrections. `kept` counts them, and each also counts in `updated` or `skipped`.
    - A stored local pattern the file does not contain is deleted with its fingerprint (`deleted`). Its corrections remain, as when one pattern is deleted.
    - A row counts as a new pattern when it differs from the stored one in text, sponsor, scope, network ID, podcast ID, or (for platform rows) dai_platform. The stored pattern is therefore deleted.
    - AdSieve patterns are never matched or deleted, so a row equal to one is added as a local pattern.
    - A default export omits disabled patterns, so replacing from it deletes them as well. Select the export option that includes disabled patterns to keep them.
    - A `replace` upload with any refused row returns 400 with the `rejected` list and changes nothing. Use `merge` to import the clean rows.
- `GET /api/v1/patterns/{id}/audio` - Audio fingerprint detail. Returns `state` (`active`, `off`, or `none`), `available`, `matchable`, `length`, `createdAt`, `counts` (`matches`, `rejected`, `outOfScope`), `meanSimilarity`, `lastMatchedAt`, `historyBackfillPending`, and `markerIndexPending`. Source fields use `podcastSlug`, `episodeId`, `start`, and `end`.
  - `matchable` is false when the fingerprint cannot match under the current minimum coverage setting. It is true when there is no fingerprint.
  - `waitingForReview` is true when the pattern waits for its automatic cleanup review: it does not match yet, and the transcript search behind `addSource` is skipped.
  - `historyBackfillPending` means the upgrade is still filling match history, so counts are not final.
  - `markerIndexPending` means the upgrade is still indexing stored markers, so `addSource` may miss older episodes until it finishes.
  - Rejected matches count only toward `rejected`, not `matches`, `meanSimilarity`, or `lastMatchedAt`.
  - Source fields (`builtFrom` and `addSource` also report `available`):
    - `builtFrom`: the recorded origin, even after its original audio expires. For older fingerprints with no recorded origin, it falls back to the latest retained, non-rejected match in scope.
    - `source`: the span used for preview playback.
    - `editSource`: the latest retained, non-rejected match in scope, falling back to the recorded origin. The editor uses this span; rebuilding records it as the new origin. Null when no source is available.
    - `addSource`: only for a pattern with no fingerprint. Null when neither search below finds a source.
      - Marker search, first: the pattern's own marker in its origin episode, if that episode retains its original. A pattern with no podcast finds the origin by episode ID within its scope. Otherwise, it searches:
        - The 5 most recently processed episodes with a retained original and a confirmation, creation, or boundary correction for the pattern.
        - Then the 5 most recent in-scope episodes with a retained original and an accepted marker of the pattern, or a text-match or fingerprint member of a merged marker. The span of the matched marker, text-match member, or fingerprint member is used.
      - Transcript search, when no marker source with a retained original exists. It searches for the pattern's text in the transcripts of up to 10 of the latest in-scope episodes that retain their original. Episodes whose markers name the pattern's sponsor come first, then the latest. The first matched span is returned.
      - Both searches skip an episode with a false-positive correction for the pattern. The marker search uses the pre-trim span of a reviewer-adjusted marker and the earliest marker when several qualify. The transcript search skips spans that overlap a rejected marker.
- `PUT /api/v1/patterns/{id}/audio` - Enable or disable audio matching with `{"enabled": true}`. Text matching is not affected. A non-boolean `enabled` is a 400, and a pattern with no fingerprint is a 404 with `code: no_audio`
- `DELETE /api/v1/patterns/{id}/audio` - Delete the fingerprint and its match history and keep the pattern. Automatic detection does not rebuild the audio afterward. Returns `{"deleted": true}`, or 404 with `code: no_audio`
- `POST /api/v1/patterns/{id}/audio/rebuild` - Rebuild the fingerprint from `{"podcastSlug", "episodeId", "start", "end"}`, all required. The pattern's match history is kept.
  - A bad span or body is a 400, and so is a span longer than 600 seconds. An unknown pattern or episode is a 404.
  - A span that runs past the end of the file is truncated to the audio that was decoded. `length` and `builtFrom.end` report the truncated span.
  - A span that cannot be stored returns 200 with `fingerprintStored: false` and `fingerprintSkippedReason` (`original_not_retained`, `segment_too_short`, `not_distinctive`, or `fingerprint_failed`), the same two fields the corrections route returns.
- `GET /api/v1/patterns/{id}/audio/matches` - Match history of a pattern's audio, newest first, paged with `page` and `perPage` (default 10, at most 50).
  - A page past the end is lowered to one page after the last, so the response `page` may differ.
  - Each row includes `id`, `episodeId`, `podcastSlug`, `episodeTitle`, `start`, `end`, `similarity`, `coverage`, `storedLength`, `inScope`, `audioOnly`, `rejected`, `available` (the episode's original is still retained), and `createdAt`.
  - The response also includes `page`, `perPage`, and `total`.
- `POST /api/v1/patterns/deduplicate` - Merge near-duplicate patterns. A removed duplicate can pass its fingerprint and history to the keeper only when the keeper is active, has no fingerprint, and has not had its audio deleted
- `GET /api/v1/patterns/merge-suggestions` - Same-sponsor near-duplicate clusters that could fold into one row. Compares your own patterns (local and imported); AdSieve patterns never appear
- `POST /api/v1/patterns/merge` - Fold patterns into one. Returns 409 when the request mixes your own and AdSieve patterns
- `GET /api/v1/patterns/{id}/audio/preview` - Play the source span of a pattern's audio as MP3 (Range requests work). The slice is capped at 600 seconds. The response is sent with `Cache-Control: no-store`.
  - Optional `matchId` plays that match rather than the latest retained one. A rejected match is never the default source, but its `matchId` plays it from the history list.
  - Errors:
    - 400 for a `matchId` that is not digits or has more than 18 digits.
    - 416 for an unsatisfiable `Range`.
    - 404 with `code: no_audio` for a pattern with no fingerprint.
    - 404 with `code: original_not_retained` when its source episodes no longer retain their originals.
  - At most two slices are encoded at once per process, so a third request receives 503 with `Retry-After: 2`.
  - A slice just encoded is kept for 120 seconds, so Range requests and seeks do not encode it again. The cache holds at most 4 slices and 64 MiB per process, evicting the oldest first. A slice larger than 64 MiB is served but not kept.
- `GET /api/v1/patterns/cleanup` - Pattern cleanup settings plus live state, pending suggestion counts by kind, and `sponsorPending` for sponsor-name suggestions. `run` is `{id, patternsDone}` for the run that holds the lock, else null; `patternsDone` moves as patterns are reviewed. See [Pattern Cleanup](pattern-cleanup.md#api)
- `PUT /api/v1/settings/pattern-cleanup` - Update pattern cleanup settings (`enabled`, `autoApplyNew`, `cron`, `batchSize`, `unusedDays`, `provider`, `model`)
- `POST /api/v1/patterns/cleanup/run` - Start a cleanup batch. Returns 202 with `{"runId"}`. Rate limited to 6 per hour, one charge per request however many batches it takes.
  - `{"force": true}` forces a recheck of all active learned patterns.
  - `{"patternIds": [...]}` (1 to 1000) reviews exactly those patterns: your own and AdSieve patterns you have edited. An unedited AdSieve pattern is refused with 400 `not_edited` (every ID is checked before anything starts).
  - More than 50 IDs run as consecutive runs of 50 on one background worker, and the response adds `batches`. Progress is the `selection` block of `GET /api/v1/patterns/cleanup`.
  - Errors: 400 for invalid input. 409 if a run or selection is already in progress, or with `code: llm_disabled` when the LLM provider is `none`.
- `GET /api/v1/patterns/cleanup/runs` - Recent scheduled and manual pattern cleanup runs, newest first; `?trigger=new_patterns` (or `schedule`, `manual`) lists runs started that way, including the new-patterns pass
- `GET /api/v1/patterns/cleanup/suggestions` - List suggestions by `status` and `kind`, paginated with `limit` and `before_id`
- `POST /api/v1/patterns/cleanup/suggestions/{id}/approve` - Approve one suggestion, applying it to the pattern in place.
  - If the pattern changed, was disabled, or was deleted since the suggestion was made, the suggestion is cleared from the pending list. The call returns 409 `stale_suggestion`, and the bulk result item includes the same `error`.
  - A split or trim also rebuilds audio fingerprints after it is saved. The response includes `fingerprintStored` and `fingerprintSkippedReason` when audio was involved.
  - A trim disables the old fingerprint in the same transaction as the text change, so it never matches the removed text. The fingerprint and its match history are kept, `applied.audioDisabled` is true, and `applied.audioDisabledDigest` is set.
    - A successful rebuild enables the new fingerprint and sets `applied.audioDisabled` back to false.
    - With no retained source, `fingerprintSkippedReason` is `audio_turned_off`. When the rebuild fails, it remains the failure reason, and `applied.audioDisabled` remains true.
    - Undo re-enables the fingerprint only if it is still disabled and unchanged, then sets `applied.audioDisabled` to false. A split is unaffected.
  - Each audio outcome is kept on the suggestion as `applied.audioOutcomes` (`applied.undoAudioOutcomes` after an undo).
  - A trim also lowers the pattern's stored duration and records `applied.previousAvgDuration` and `applied.fittedAvgDuration`. Undo restores the former only if the duration still equals the latter.
- `POST /api/v1/patterns/cleanup/suggestions/{id}/reject` - Reject one suggestion; always allowed when pending, including when the pattern changed (the pattern is then not marked reviewed)
- `POST /api/v1/patterns/cleanup/suggestions/{id}/undo` - Undo an approval; 409 on a conflicting later edit. Undoing a trim rebuilds the earlier fingerprint and also reports `fingerprintStored`
- `POST /api/v1/patterns/cleanup/suggestions/bulk` - Approve or reject several suggestion IDs at once. Each approved split or trim handles audio like a single approve, and its result item includes `fingerprintStored` and `fingerprintSkippedReason`
- `GET /api/v1/patterns/cleanup/sponsor-suggestions` - List sponsor-name suggestions by `status` and `kind` (`sponsor_rename`, `sponsor_merge`, `sponsor_not_sponsor`), paginated with `limit` and `before_id`. They are kept apart from the pattern suggestions. See [Pattern Cleanup](pattern-cleanup.md#sponsor-names)
  - Each row's `sponsor.patternCount` is the number of patterns a merge would move.
- `POST /api/v1/patterns/cleanup/sponsor-suggestions/{id}/approve` - Approve one sponsor-name suggestion.
  - A rename retains the old name as an alias.
  - A merge moves the row's patterns, corrections, and aliases to the target and retires the row.
  - Not a sponsor retires the row and retains its patterns.
  - Errors: 409 `stale_suggestion` (and the suggestion is cleared) when a row changed or the new name was taken; 409 `invalid_transition` when it is not pending.
- `POST /api/v1/patterns/cleanup/sponsor-suggestions/{id}/reject` - Reject one sponsor-name suggestion
- `POST /api/v1/patterns/cleanup/sponsor-suggestions/{id}/undo` - Undo an approval, restoring both rows and every pattern and correction it moved. 409 when a later approval or edit conflicts. The reason is in `details` (for example, another sponsor took the old name of a renamed sponsor).
- `GET /api/v1/platforms` - List the active ad-insertion platforms (`id` and display `name`) a pattern can be limited to with scope `platform`. Read only
- `GET /api/v1/networks` - The known podcast networks, as `networks`, used for network-level pattern matching.
- `GET /api/v1/sponsors` - List, create, update, and delete sponsors (full CRUD).
  - Each sponsor includes `origin`: `sync` for a sponsor created by a sync, `null` for one created locally. A sync sponsor becomes local when you edit it or name it in a correction.
  - Creating or renaming a sponsor to a name another sponsor uses, or holds as an active alias (ignoring case), returns 409.
- `GET /api/v1/sponsors/{id}` - One sponsor. `PUT /api/v1/sponsors/{id}` updates any subset of `name`, `aliases`, `category`, `segment_category` (`null` clears it), `common_ctas`, and `is_active`. It returns 409 when another sponsor already uses the name or holds it as an active alias. `DELETE /api/v1/sponsors/{id}` removes the sponsor and unlinks its patterns (their sponsor ID becomes null) without deleting them.
- `GET /api/v1/sponsors/normalizations?category=&include_inactive=` - Sponsor name normalization rules.
- `POST /api/v1/sponsors/normalizations` - Add a rule with `terms` (a regex applied case-insensitively), `canonical` (the replacement), and `category` (`sponsor`, `url`, `number`, or `phrase`). The older names `pattern` and `replacement` are still accepted. An invalid regex is a 400. Returns 201.
- `PUT /api/v1/sponsors/normalizations/{id}` - Update any subset of those fields. `DELETE /api/v1/sponsors/normalizations/{id}` deactivates the rule (a soft delete).
- `GET /api/v1/search?q=query` - Full-text search across all content, grouped into shows, episodes, transcripts, patterns, and sponsors.
  - Optional `groups` (comma-separated subset of those five, default all) limits which are computed. An unrequested group is returned empty, not omitted. Names are case-sensitive, empty tokens from a stray comma are ignored, and duplicates are tolerated.
  - A query shorter than two characters returns every group empty.
  - A request that sends the removed `type` parameter receives a 400.
- `POST /api/v1/search/rebuild` - Rebuild the full-text search index from scratch, covering podcasts, episodes, patterns, and sponsors. 1 per minute.
- `GET /api/v1/search/stats` - Search index statistics as `stats`, including item counts by type.
- `GET /api/v1/episodes/processing` - List episodes currently processing, then the waiting queue. `queuePosition` counts the entire waiting list in dequeue order; a pass-through or standalone recut job may start before rows ahead of it. `startedAt` on a running job is an ISO 8601 date-time string, or null when unknown. Every row includes `lane` (`main`, `light`, or `stream`): the lane a running job holds a slot in, or the lane a waiting episode will be admitted to.
- `POST /api/v1/episodes/processing/cancel-all` - Cancel every active run and clear the waiting queue (failed rows remain for the automatic retry). The response reports `activeRequested`, `queueRowsClosed` (durable queue rows), and `displayEntriesRemoved` (the waiting display list) separately
- `POST /api/v1/episodes/processing/queue-priority` - Change the dequeue priority of many queued episodes at once. Body: `items` (1 to 500 objects with string `slug` and `episodeId`; duplicates count once) and exactly one of `priority` or `delta`. The rules and the -1000 to 1000 clamp match the single-episode route. Applied in one transaction. Returns `updated` (each with the stored `priority`) and `notQueued` (no pending queue row, or an unknown feed).
- `GET /api/v1/history` - Processing history with pagination and export. A streaming preview run has `mode` `stream`, plus `streamSpeed` (audio seconds processed per second of work) and `streamOutcome` (`completed`, `abandoned`, `failed`, or `waiting`); both are null on other rows. Each row also includes `hasLog`, which is true when the run stored a pipeline log that the run-log endpoint can serve.
- `GET /api/v1/history/stats` - Aggregate processing statistics: totals processed, completed, and failed, ads detected, average processing time in seconds, and total input and output tokens.
- `GET /api/v1/history/export?format=&status=&podcast_slug=` - Download processing history as a CSV or JSON file, optionally filtered by status or feed slug. 429 when rate limited.
- `GET /api/v1/history/downloads` - Episode download history with filters, sorting, and pagination; see [Download History](download-history.md)
- `GET /api/v1/stats/reviewer` and `GET /api/v1/stats/addressing` - Reviewer and addressing statistics, each with a `byMode` block per addressing mode
- `GET /api/v1/stats/dashboard` - Aggregate stats (avg/min/max time saved, ads, cost, tokens) with optional podcast filter
- `GET /api/v1/stats/by-day?tz=` - Episodes processed by day of week (`dayIndex` 0 is Sunday). Weekdays are those of the `tz` zone (an IANA name such as `Europe/Stockholm`). Without a valid `tz`, the days are UTC. An invalid `tz` is ignored, never a 400.
- `GET /api/v1/stats/by-podcast` - Per-podcast stats (ads, time saved, tokens, cost)
- `GET /api/v1/stats/model-usage` - Spend by provider and model from the LLM usage ledger, paginated (`page`, `limit`), sortable (`sortBy`, `sortDir`), and filterable (`from`, `to`, `tz`, `podcastSlug`, `provider`, `model`). A model ID served by two providers is two rows. Spend includes billed failures; `unknownCostCount` counts billable rows whose cost could not be resolved, so unpriced spend does not read as zero.
- `GET /api/v1/stats/episode-costs` - Per-episode LLM cost from the same ledger, with the same paging, sorting, and filters. `latestRunCostUsd` and `lastActivityAt` always describe the episode's latest run, while `cumulativeCostUsd` sums only runs that match every filter.
- `GET /api/v1/stats/episode-costs/runs?slug=&episodeId=` - Per-run, per-phase cost rows for one episode, in the same shape as `processingRuns` on the episode detail. Both parameters are required; 404 when the episode is unknown.
- `GET /api/v1/stats/spend/attempts` - The individual ledger attempts a spend total was summed from, so an unknown cost can be traced to the attempt with no price. Scope it with `runId`, or with `slug` and `episodeId` for every run of one episode; `provider` narrows it. It lists at most 200 rows, and `truncated` indicates when more exist.
- `GET /api/v1/stats/ledger-filter-options` - The providers and models present in the ledger, for filter dropdowns. It honors `from`, `to`, `tz`, and `podcastSlug`, is never paginated, and `pairs` keeps which models belong to which provider.
- `GET /api/v1/stats/llm` - LLM call statistics for non-System One providers: calls, requests, latencies in milliseconds, known cost in USD, and unknown usage and cost counts. Filters: `from`, `to`, `tz`, `podcastSlug`, `provider`, `model`.
- `GET /api/v1/stats/systemone` - The same statistics for native System One calls. Logical calls include failures before dispatch, and logical and dispatch latency are measured separately. Prompts, transcripts, and credentials are never included.
- `GET /api/v1/stats/cleanup` - Pattern Cleanup accounting: attributed usage, checks, and proposals by cleanup run start date, plus `unattributedUsage` for older unlinked ledger rows (absent under a `podcastSlug` filter). Filters as for `stats/llm`.
- Every Stats route that takes `from` and `to` (`model-usage`, `episode-costs`, `llm`, `systemone`, `cleanup`, `audio-matching`, `ledger-filter-options`) also accepts `tz`, an IANA name such as `Europe/Stockholm`.
  - A date means the entire local day in that zone, converted to UTC instants with the zone's DST rules. Therefore, a day on a clock-change date is 23 or 25 hours long.
  - Without a valid `tz`, the days are UTC. The server's `TZ` environment variable is not used. An invalid `tz` is ignored, never a 400.
- `GET /api/v1/stats/audio-matching?from=&to=&podcastSlug=&tz=` - Audio fingerprint matching counts as `{patternsWithAudio, patternsTotal, audioMatches, foundByAudioOnly, notThisAd, historyBackfillPending}`.
  - `audioMatches` and `foundByAudioOnly` count match history rows created in the period that are not marked "not this ad". `notThisAd` counts rows marked that way whose rejection time is in the period.
  - `patternsTotal` counts active patterns. `patternsWithAudio` counts those with an enabled fingerprint.
  - `historyBackfillPending` is true when the one-time fill of match history from older episodes is still running after an upgrade.
  - With `podcastSlug`, rows are limited to that feed, and the pattern counts cover the patterns whose scope applies to it, by the rule the matchers use. An unknown `podcastSlug` returns 200 with zeros.
  - `from` is the start of a day in the `tz` zone, and `to` includes the entire day it names, as on the other ledger Stats routes. A value that is not a date or ISO 8601 timestamp is a 400.
- `GET /api/v1/stats/downloads?from=&to=&tz=&podcastSlug=` - Download history summary: `{enabled, retentionDays, totals, bySubscriber, byPodcast, byClient, byBlockedClient, byDay}`; see [Download History](download-history.md)
- `GET /api/v1/stats/sponsorblock` - What SponsorBlock marks did on this instance, from stored episode data only. The call sends nothing.
  - Response: `{votingEnabled, voteBlockReason, episodesWithMarks, segmentsUsed, secondsRemoved, segmentsByCategory, episodesWaiting, episodesWatching, episodesExhausted, submissions, votes}`.
  - `submissions` is `{submitted, duplicate, failed}` and `votes` is `{up, down, failed}`.
- `GET /api/v1/stats/adsieve` - What AdSieve patterns did on this instance, from local records only. The call sends nothing.
  - Response: `{consent, enabled, contributing, adsCut, secondsSaved, patternMatchedAds, topSponsors, patternsHeld, patternsByCategory, patternsMatched, patternsNeverMatched, upvotesSent, downvotesSent, downvoteReasons, contributed, protectedPatterns, editedPatterns, removedAfterKeeping, since}`.
  - `consent` is `neither`, `receive`, `contribute`, or null. `enabled` is true when the instance receives patterns.
  - `patternsMatched` counts held AdSieve patterns that matched on or after `since`, the window the ad counts use. `patternsNeverMatched` counts those with no match at any date. A pattern that matched before `since` is in neither, so the two need not add up to `patternsHeld`.
  - Ad counts are lifetime totals from a log written once per cut ad with the pattern's source as it was at cut time. A later sync or removed pattern cannot erase them, and deleting an episode or feed keeps them while dropping the link to it.
  - Votes and contribution outcomes come from a ledger that outlives the send queue and counts sends over time. It does not hold current votes. It is kept when consent or the server URL changes.
  - The pattern fields are zero unless `enabled`. The vote and contribution fields are zero unless `contributing`.
  - Both count from `since`, the upgrade that added them. A vote queued at the upgrade counts when it sends.
- `GET /api/v1/status` - Current processing status with an ETag; the browser polls every 2 seconds and backs off to 30 seconds after failures
- `GET /api/v1/status/stream` - Authenticated SSE compatibility endpoint, limited to 30 seconds and bounded worker slots; an API token can open it, and the stream ends if the token is revoked
- `GET /api/v1/system/updates` - Latest stable and edge release info from GitHub Releases, cached 6 hours in-process. `?refresh=true` forces a live fetch, throttled to once per 30 seconds. Returns 502 if GitHub is unreachable. When the server was started by the Mac app, the payload also includes `macDownloadUrl`, the direct HTTPS link to that release's DMG. A release without its DMG attached is not announced (`updateAvailable` remains false).
- `GET /api/v1/system/token-usage` - LLM token usage and cost breakdown by model
- `GET /api/v1/system/model-pricing` - All known LLM model pricing rates
- `POST /api/v1/system/model-pricing/refresh` - Force refresh pricing from provider source; returns 409 `llm_disabled` when the LLM provider is none (the background refresh also makes no request then)
- `GET /api/v1/system/queue` - Auto-process queue status. Without parameters, `items` contains the pending and processing rows, capped at 100. `state` (`pending`, `processing`, `failed`, or `completed`) with `offset` (default 0) and `limit` (1 to 1000, default 100) lists that state's rows instead. Each row includes `attempts`, `errorMessage`, and `updatedAt`, and the response adds `itemsTotal`. Every row includes `lane` (`main`, `light`, or `stream`), the lane it runs in or will be admitted to while it waits. Pending rows are in dequeue order; failed and completed rows list the most recently updated first. A bad `state`, `offset`, or `limit` is a 400.
- `GET /api/v1/system/jobs` - The periodic background jobs, each with `name`, `description`, `triggerable`, `lastRunAt`, `lastOk`, `lastDetail`, and `requestedAt` (set when a triggered run waits for the background leader). Run state is written at most once per 5-minute maintenance tick; `reviewer_calibration` reports the stored calibration result. `stream_settle` and `stream_file_sweep` report the streaming maintenance steps and cannot be triggered.
- `POST /api/v1/system/jobs/{name}/run` - Run one job now: `stuck_processing_reset`, `failed_queue_retry`, `reviewer_calibration`, `youtube_metadata_backfill`, or `community_outbox_drain`. Returns 202 `{name, requested}`; all but the calibration are handed to the background leader, and a repeat request when one is pending changes nothing. `failed_queue_retry` ignores the backoff and retry window. 404 for an unknown job, 409 for a job that is not triggerable or a calibration that cannot start, 429 when rate limited (6 per minute).
- `POST /api/v1/system/vacuum` - Trigger SQLite VACUUM to reclaim disk space
- `POST /api/v1/system/cleanup` - Run the cleanup of episodes older than the retention period now. 429 when rate limited.
- `GET /api/v1/changelog` - Released changelog sections, newest first (`limit` 1 to 50, default 10, larger values clamp). Optional `since` X.Y.Z keeps only newer sections; 400 on a malformed `since` or `limit` below 1. Drives the What's new dialog
- `GET /api/v1/system/status` - Active Podping node, per-node HTTP status, and manual check progress. Also includes worker-scoped SQLite WAL, checkpoint, transaction, and busy diagnostics.
  - `patternServer`: null when AdSieve consent is unset or `neither`. Otherwise `mode`, `reachable`, `reachableDetail` (a fixed reason when `reachable` is false), `checkedAt`, `lastSuccessAt`, `lastChanged`, `holdUntil`, `holdSince`, and `outboxCount`. It also includes `contractCompatible` (true, false, or null when the server's version is unknown) and `writesPaused` (true when a version mismatch pauses submitting and voting). Cached for 15 seconds.
  - `culvert`: `enabled` and `status`, the same connection status as `GET /api/v1/settings/culvert` (no secret, token, or digest). `status.state` is `disabled` when Culvert is disabled.
  - `?probe=1` lets the read check the AdSieve server. When the last check is over 5 minutes old, consent allows, and no rate-limit hold is active, it sends one `GET /health/ready`. It sends at most one every 5 minutes per worker process and records the result.
    - The read waits at most 5 seconds. A slower check finishes in the background and shows on the next read.
    - The request times out after 4 seconds each for connecting, for the headers, and for the body.
    - Without `probe=1`, the read sends nothing.
- `POST /api/v1/system/podping/check` - Check every Podping RPC node without changing the listener's active node; the request is deduplicated when a check is running
- `GET /api/v1/podping/nodes` - The effective Podping RPC server list and the shipped defaults.
- `PUT /api/v1/podping/nodes` - Replace the server list with `{"nodes": [...]}`. URLs are normalized and deduplicated, must use HTTP or HTTPS, and cannot contain credentials, a query string, or a fragment (400 otherwise). The change reaches the running listener without resetting its block position.
- `POST /api/v1/podping/nodes/reset` - Restore the default server list.
- `GET /api/v1/podping/hosts?limit=` - Domains the Podping listener has seen announce feed URLs, including ones that match no local feed, most recently active first. Each row includes `domain`, `firstSeenAt`, `lastSeenAt`, `pingCount`, and `active` (seen within `activeWindowDays`). The response also includes `totalDomains`, `activeDomains`, `listenerEnabled`, `allNodesDown`, `degradedSince`, and per-node health in `nodes`. `limit` is clamped to 1 to 500 and does not change the totals. Counts are per domain, so there is no per-notification history, and earlier rows remain visible when the listener is disabled.
- `POST /api/v1/system/database/checkpoint` - Run a WAL checkpoint. Optional JSON body `{"mode": "passive" | "truncate"}` defaults to passive. Truncate also shrinks the WAL file.
  - Errors: 400 for any other mode, 409 when active readers prevent completion, 503 when SQLite fails to run it.
- `GET /api/v1/system/diagnostic-export` - Download bounded operational diagnostics for an optional UTC `start` and `end` range (24 hours at most). The download contains events, per-route request counts, a system and setup summary, processing runs without feed or episode identity, and episode ratings. Rate limited to 6 per hour.
  - Each event includes time, level, category, source file, and line. Warnings and errors also include the static `message` template as written in the source and the `exception` class name.
  - Logged values, exception text, prompts, transcripts, identifiers, secrets, and URLs are never included.
- `GET /api/v1/system/backup` - Download an encrypted SQLite backup by default. Returns 409 when encryption is unavailable; `encrypted=false` explicitly requests plaintext. See the [security guide](security-and-storage.md#database-backup-sensitivity)
- `POST /api/v1/system/db-backup/run` - Run a scheduled-style backup now, writing a plain SQLite snapshot to the configured destination. Rate limited to 6 per hour. 409 with the reason if one is already running or the configured destination is not usable.
- `GET/PUT /api/v1/settings/db-backup` - Get or update scheduled backup settings (`enabled`, `cron`, `dest`, `keepCount`).
  - GET also returns `destError`, the reason a stored destination is refused (null when usable).
  - A refused destination is never written to, and the failed run records the same text in `lastError`.
- `GET /api/v1/system/config-export` - Download settings, feed, and webhook configuration as formatted JSON, ready to attach to a bug report. Secret-shaped keys (API keys, passwords, tokens, the feed auth key, webhook secrets) are dropped. Credentials and tracking query parameters are stripped from URLs, and each webhook URL is reduced to scheme and host. 6 per hour.
- `GET /api/v1/system/config-backup` - Download the runtime configuration backup as JSON to import into another MinusPod installation. It includes credentials, secrets, and private feed URLs, so never attach it to a bug report; see [Configuration import and export](configuration-import-export.md). 5 per hour.
  - The backup stores listening data under `listening`. Past the 10 MiB limit, it drops `items` and then `statistics`, lists them in `omitted`, and omits `libraryId`. Import warns about `omitted` and keeps the destination's own data and library ID so apps resend theirs.
- `POST /api/v1/system/config-import/preview` - Check a runtime configuration document without writing anything. Body `document`, `scope` (`everything`, `global`, or `feeds`), and optional `selectedFeeds` (slugs; omitted means every feed in the document). Returns setting names and feed slugs, never credential values. Session only; 20 per hour. 413 for an oversized document.
- `POST /api/v1/system/config-import` - Apply a previewed import. The body is the preview body plus the `previewToken` from the preview of the same document and selection. Settings are merged atomically, and credentials are re-encrypted for this installation. Omitted settings and feeds only in the destination remain as they are. It does not restore a database, episodes, history, metrics, patterns, or media. Session only; 5 per hour. 409 when the token no longer matches.
- `GET/PUT /api/v1/settings/provider-budget` - Read or update durable provider admission settings and current reserved and spent amounts
- `GET /api/v1/settings/provider-budget/currencies` - List supported ISO display currencies
- `GET /api/v1/settings/provider-budget/rate/{currency}` - Fetch a current USD reference rate and optional converted preview amounts
- `GET /api/v1/feeds/subscriber-keys` - List every subscriber key across all feeds with its feed slug and title, never a secret
- `GET/POST /api/v1/feeds/{slug}/subscriber-keys` - List scoped subscriber credentials or create one; the secret and feed URL appear only in the create response
- `DELETE /api/v1/feeds/{slug}/subscriber-keys/{id}` - Revoke one scoped subscriber credential without changing global or sibling credentials
- `DELETE /api/v1/feeds/{slug}/subscriber-keys/{id}/record` - Delete the audit record for a revoked key. Active keys return 409; deleting the record never revalidates the token.
- `POST /api/v1/settings/feed-auth/regenerate-key` - Replace the global feed auth key. The old key stops working immediately, so apps subscribed with it must use the new URLs. Returns the new key as `feedAuthKey`. 409 when Authenticated feeds is disabled. 3 per hour.
- `GET /api/v1/settings` - Get current settings (includes LLM provider, API key status).
  - `reviewerNeedsLlm` is true when the reviewer is enabled but its route resolves to System One, so it does not run.
  - `reviewerAudioEnabled` (boolean, default false, seeded from `REVIEWER_AUDIO_ENABLED`) and `reviewerAudioPaddingSeconds` (integer 5 to 60, default 30, seeded from `REVIEWER_AUDIO_PADDING_SECONDS`) control audio clips on reviewer requests. Set both with `PUT /api/v1/settings/ad-detection`; a non-boolean switch or a padding outside 5 to 60 is a 400.
  - `reviewerAudioProbe` is read-only: `state` (`heard`, `rejected`, `deaf`, `error`, or `untested`), `checkedAt`, `provider`, `model`, and `message` (the provider's error text, redacted). It is `untested` until the review route's model is probed, and again after a change of review provider, base URL, or model, or after 7 days (1 day for `deaf`).
  - `volumeThresholdDb` and `transitionThresholdDb` (numbers 0.5 to 24 dB, defaults 3.0 and 3.5) set the audio analysis volume and transition thresholds. `adDetectionMaxFailedWindowRatio` (number 0 to 1, default 0.25, seeded from `AD_DETECTION_MAX_FAILED_WINDOW_RATIO`) is the share of a detection pass's windows that may fail before the pass fails. `reviewerCalibrationOnChange` (boolean, default true, seeded from `REVIEWER_CALIBRATION_ON_CHANGE`) runs the reviewer self-test when the review model changes. Set all four with `PUT /api/v1/settings/ad-detection`; a value outside its range or of the wrong type is a 400 that names the field.
  - `llmEnabled` is false when `llmProvider` is `none`.
  - `reviewLinksInNotes` reports whether served episode descriptions include the review and rate links. `feedItunesBlock` reports whether every served feed includes `itunes:block` (default on). Set both with `PUT /api/v1/settings/ad-detection`.
  - `allowPublicProcessing` reports whether a podcast app request without a feed key can start processing an episode that is not processed yet. `MINUSPOD_ALLOW_PUBLIC_PROCESSING` supplies the default, and a value saved with `PUT /api/v1/settings/ad-detection` takes precedence. It has no effect when `feedAuthEnabled` is true because a keyed request can always start processing.
  - `processingSummaryInNotes` reports whether served episode descriptions end with a processing summary: a cut line such as `3 ads removed (4m 12s)` and a `Mode: Standard` line. Set it with `PUT /api/v1/settings/ad-detection`.
  - `usePublisherAssets` reports whether Skip ad detection feeds use the publisher's transcript and chapters rather than Whisper and the chapter model (default off). Set it with `PUT /api/v1/settings/ad-detection`; it does not rebuild served feeds. Processing stats on an episode's runs add `transcriptSource`, `upstreamTranscript`, and `chaptersSource`.
  - Full show notes from the source feed are served as `content:encoded` with the same chapter block (`chaptersInNotes`) and timestamp shift. `description` retains the summary.
  - `segmentOverrideActions` (object with `known_pattern` and `inserted_ad`, each `category`, `remove`, `beep`, `mark`, or `keep`): what happens to known ad pattern matches and inserted ads whose category is set to Keep or Mark. Send only the rows you change; both default to `remove`. `daiDifferentialOverridesKeep` is still accepted and maps to the `inserted_ad` row.
  - `queueOrder` (`queued`, `oldest_first`, `newest_first`) sets the default processing order of queued episodes within one priority.
  - `reprocessCorrectionsPolicy` (`keep`, `delete`, `auto`) determines whether a detection rerun that a user requests deletes the episode's saved corrections. `auto` deletes them only if the original audio is retained.
  - The entries for the four fingerprint numbers, `sessionLifetimeHours`, and `sessionRememberDays` also include `min` and `max` (and `step` for the fingerprint numbers). `queueOrder` and `reprocessCorrectionsPolicy` include `options`. A client can build its inputs from the response.
- `GET /api/v1/settings/culvert` - The Culvert (feed relay) state: `enabled`, `serverUrl`, `defaultServerUrl`, `identityExists`, `identityState` (`ok`, `missing`, `partial`, `unreadable`), `cryptoReady`, `active` (enabled and usable), `feedAuthEnabled`, and `status`. The route token, instance secret, and slug key are never returned.
  - `status` is the relay connection as the background leader last reported it, identical from every worker. It contains `state` (`disabled`, `connecting`, `connected`, `reconnecting`, `offline`, `limited`, `address_lost`, `secret_rejected`, `in_use_elsewhere`, `version_not_supported`, or `unknown` when Culvert is enabled and the leader has not reported for 90 seconds), `lastError` (short code), `lastConnectedAt`, `idleExpiryDays`, and `rotationPending`. `addPage` is true when Culvert is enabled and the relay last reported contract 0.2.0 or newer, so it serves the `/add` page. It is false for an older or unknown contract. `expiresAt` applies when Culvert is disabled with a stored address: last connect plus idle expiry, `null` when unknown. `rotation` is the latest secret rotation request: `status`, `outcome`, `reason`, `requestedAt`, and `finishedAt`.
- `POST /api/v1/settings/culvert/enable` - Enable Culvert. It creates the address when none exists and enables Authenticated feeds if it is disabled (`feedAuthTurnedOn` in the response; local feed URLs then gain a key). Idempotent. 409 with code `crypto_unavailable` when secret encryption is not set up, or `identity_partial` or `identity_unreadable` when the stored address cannot be used; nothing is generated then. Limited to 10 per hour.
- `POST /api/v1/settings/culvert/disable` - Disable Culvert and keep the address. Limited to 10 per hour.
- `PUT /api/v1/settings/culvert/server-url` - Set the relay server with body `{"serverUrl": "https://culvert.example.com", "confirm": true}`. A different server creates a new address, so an existing address requires `confirm: true`; without it, the response is 409 with code `reset_required`. 400 for an invalid URL. Limited to 10 per hour.
- `POST /api/v1/settings/culvert/rotate-secret` - Replace the instance secret; the address and remote URLs do not change. Returns 202 immediately, and the leader does the work; read `status.rotation` for the outcome. 409 with code `not_connected` unless Culvert is connected, or `rotation_busy` when one is queued or running. Session only. Limited to 5 per hour.
- `POST /api/v1/settings/culvert/reset-address` - Create a new address with body `{"confirm": true}`; every remote URL changes. 400 with code `confirm_required` without it. Limited to 5 per hour.
  - Enable, disable, server-url, rotate-secret, and reset-address are session only (an API token receives 403): they change what is exposed via a public relay or invalidate every remote URL. The read route is open to tokens because it contains no secret.
  - Disabling `feedAuthEnabled` with `PUT /api/v1/settings/ad-detection` when Culvert is enabled is a 409 with code `feed_auth_required_by_culvert`. New installs start with Authenticated feeds enabled; an upgrade never changes the setting.
- `PUT /api/v1/settings/base-url` - Save the public feed address with body `{"baseUrl": "http://your-server:8000"}`; it applies without a restart. It returns 400 for an invalid address and 409 when the `BASE_URL` environment variable is set, and is limited to 30 per hour. Session only (an API token receives 403). Each change is logged with the old and new address. The effective value and its source (`baseUrlSource`: `env`, `saved`, `app`, or `default`) are also in `settings` of `GET /api/v1/system/status`.
- `GET /api/v1/settings/media-address` - The media address (`mediaAddress.value` and `mediaAddress.source`: `env`, `saved`, or `none`) and `sendFeedKeys`.
- `PUT /api/v1/settings/media-address` - Save the media address and the key switch with body `{"mediaAddress": "https://media.example.com", "sendFeedKeys": false}`; either field alone works and a blank or null address clears it. The switch applies only to the origin (scheme, host, and port) it was enabled for: a request that changes the origin or clears the address without `sendFeedKeys: true` turns it off. It returns 400 for an address that does not validate and 409 when the `MEDIA_BASE_URL` environment variable is set. Session only (an API token receives 403), limited to 30 per hour.
- `POST /api/v1/settings/media-address/test` - Fetch one public file through the media address and the feed address and compare status, content type and length. The response has a fixed `result` (`ok`, `mismatch`, `unreachable`, `no_file`, `not_set`) and never a response body. Limited to 10 per minute.
- `GET/PUT /api/v1/settings/retention` - Get or update retention configuration. Omitted fields retain their value. See [Unfetched-episode retention](configuration.md#unfetched-episode-retention).
  - `retentionDays`: how long the processed audio survives.
  - `originalRetentionDays`: how long the pre-cut original survives. The server clamps it to `retentionDays` on save.
  - `unfetchedRetentionDays` (0 to 3650, default 0 = off): keeps a processed episode no client has downloaded past the normal window.
  - `fetchedRetentionGraceDays` (0 to 365, default 3): keeps a downloaded episode after its first download.
  - A value outside its range or a non-integer is a 400, and nothing is saved.
- `GET/PUT /api/v1/settings/audio` - Toggle whether originals are kept for ad editor review (`keepOriginalAudio`)
- `GET /api/v1/settings/replacement-audio` - Metadata of the audio spliced in where an ad was cut. `source` is `uploaded` when you supplied a file and `default` otherwise.
- `POST /api/v1/settings/replacement-audio` - Upload a replacement file as multipart field `file` (MP3, WAV, M4A, OGG, or FLAC, up to 5 MB and 30 seconds). It is transcoded to MP3 and kept on the data volume, and applies from the next episode without a restart. Every cut becomes as long as this file. 400 for a rejected file, 429 when rate limited.
- `DELETE /api/v1/settings/replacement-audio` - Remove an uploaded file so the shipped default applies again.
- `GET /api/v1/settings/replacement-audio/file` - Download the audio in use for preview. 404 when there is none.
- `GET/PUT /api/v1/settings/processing-timeouts` - Soft and hard processing timeouts in seconds
- `GET/PUT /api/v1/settings/update-check` - Get or update the update-check settings (`enabled` for the daily auto-check, `channel`: `stable` or `edge`)
- `GET /api/v1/feeds/{slug}/episodes/{id}/original.mp3` - Stream the retained pre-cut audio (used by ad editor Review mode). HEAD works as well.
- `PUT /api/v1/settings/ad-detection` - Update ad detection config. `GET /api/v1/settings` returns each setting below as `{value, isDefault}` (defaults in `defaults`), and `POST /api/v1/settings/ad-detection/reset` restores them. A value outside its range or of the wrong type is a 400 that names the field, and nothing in the request is saved. Fields:
  - LLM provider:
    - `llmProvider` accepts `none` to run episodes with only the model-free detectors (no key, base URL, or model required; saved keys and models are kept). `secondaryProvider` and `failoverLlmProvider` reject it.
    - `reviewProvider`, `reviewModel`, `failoverLlmReviewModel`, or a provider change that routes the reviewer to System One or TypeSafe is a 400 ("System One cannot be used for the reviewer. Choose an LLM provider.").
    - `modelPricingOverrides`: a partial map. Each model entry includes input and output prices in USD per 1 million tokens; `null` removes an override.
    - `reasoningFallbackLevel` (`auto`, `low`, or `none`, default `auto`): level of the first retry when a window uses its entire output budget on reasoning. `auto` means `none` on the native Ollama provider and `low` elsewhere. See [Reasoning exhaustion](configuration.md#retry-when-reasoning-uses-the-whole-output-budget).
  - Audio fingerprinting (they work the same when `llmProvider` is `none`; a change affects later runs and re-detection and never re-fingerprints stored ads; config export and import include them):
    - `fingerprintEnabled` (boolean).
    - `fingerprintMatchStrictness` (0.65 to 0.95, default 0.65).
    - `fingerprintMinCoverage` (0.1 to 1, default 0.5).
    - `fingerprintGapToleranceS` (0 to 15 seconds, default 3.5).
    - `fingerprintMinAdLengthS` (3 to 30 seconds, default 5).
  - Local processing: `audioAnalysisEnabled`, `spliceEvidenceEnabled`, and `transcribeRawApiChunks` (booleans; a non-boolean is a 400) switch the local audio analysis stage, the splice detector, and stream-copied MP3 chunks for the API transcription backend. See [Local processing switches](configuration.md#local-processing-switches).
  - VAD gap detector: `vadGapCutSpeechlessAdjacent` (boolean, default false; a non-boolean is a 400) cuts speech-free gaps alongside ads with the ad. See [VAD gap detector](configuration.md#vad-gap-detector-advanced).
  - Queue and review:
    - `queueOrder` (`queued`, `oldest_first`, `newest_first`): default processing order of queued episodes within one priority.
    - `reprocessCorrectionsPolicy` (`keep`, `delete`, `auto`): whether a detection rerun that a user requests deletes the episode's saved corrections. Default `keep`.
    - `snipShortAsks` (`true`, `false`, or `null`; `null` resets to the default, off): detects short host asks and sponsor thanks. Each flagged marker follows its category's action and includes `short_ask: true` in episode detail. The response echoes it when sent.
    - `holdForReview` (`true`, `false`, or `null`; `null` resets to the default, off): whether uncertain detections are held for review. Upgraded installs start with `true`. The response echoes it when sent.
    - `heldWidenSeconds` (0 to 120 seconds, default 0): widens how far past the reviewed span a held ad's edges may be moved. It also makes an adjust approve the held ad immediately. Global; a non-number is a 400.
    - `preciseCutEdges` (boolean, default false): places each cut edge in the pause alongside a nearby word boundary, re-decodes near-empty transcript lines during hole repair, and shortens the fade to the pause. See [Precise cut edges](configuration.md#precise-cut-edges). Global; a non-boolean is a 400.
    - `cutEdgePauseDropDb` (number, 6 to 40, default 15): how far below the local speech level, in dB, a pause must drop to count as a cut-edge pause. Applies with `preciseCutEdges`. Global.
    - `cutEdgeCrossfadeMs` (number, 0 to 200, default 40): equal-power crossfade across plain cuts under `preciseCutEdges`, in ms; 0 keeps plain cuts. Global.
    - `maxUncorroboratedCutShare` (number, 0 to 100, default 50): percent of an episode that cuts without supporting evidence may remove together before being held with the `high_cut_share` reason. 0 disables it. See [Cut share limit](configuration.md#cut-share-limit). Global; a value outside 0 to 100 or a non-number is a 400.
  - Feed refresh and retention:
    - `adaptiveRefreshEnabled` (boolean, default true) and `adaptiveRefreshMaxMinutes` (integer from `rssRefreshIntervalMinutes` to 1440, default 60) control adaptive per-feed refresh. See [Feed Refresh and Podping](configuration.md#feed-refresh-and-podping).
    - `dormantFeedDays` (integer, 0 to 3650, default 0 = off): pauses auto-processing for a feed no client has fetched in that many days. See [Dormant feeds](configuration.md#dormant-feeds).
    - `audioCueBlockReachSeconds` (0 to 600, default 0 = off): global cue block reach. See [Block reach](audio-cues.md#block-reach).
  - Transcription:
    - `localModelIdleUnloadSeconds` (integer, 10 to 3600 seconds, default 1800): how long the local transcription model remains on the GPU after its last transcription. Applies without a restart.
    - `parakeetCpuWorkers` (integer 1 to 16, default 1): how many Parakeet 30-second windows decode at once on CPU, at about 0.4 GB more RAM per extra window. Applies from the next transcription. `GET /api/v1/settings` also returns the read-only `parakeetCpuWorkersApplies`, true only when the backend is local Parakeet on CPU.
    - `parakeetQuantization` (`auto`, `int8`, or `fp32`, default `auto`, seeded from `PARAKEET_QUANTIZATION`): weight precision for local Parakeet. `auto` uses fp32 on CUDA and int8 on CPU. `fp32` is for CPUs without VNNI where int8 gives garbled output, at about 2.4 GB of disk and 3.1 GB of RAM. Any other value is a 400. A change reloads the model on the next transcription. `GET /api/v1/settings` also returns the read-only `parakeetQuantizationApplies`, true only when the backend is local Parakeet.
    - `tailRetranscribeMinSeconds` and `tailRetranscribeMaxSeconds` (0 to 7200 seconds, defaults 10 and 600): length range of an untranscribed episode tail that is re-transcribed without voice-activity filtering. A minimum above the maximum is a 400.
    - `whisperCpuThreads` (integer 0 to 64, default 0, seeded from `WHISPER_CPU_THREADS`): threads local faster-whisper uses on the CPU. 0 keeps the engine default of 4. It is ignored on CUDA, and a change reloads the model on the next transcription. `GET /api/v1/settings` also returns the read-only `whisperCpuThreadsApplies`, true only when the backend is local faster-whisper and the selected device is CPU. A load-time fallback from CUDA to CPU still uses the count, and the flag does not show it.
    - `gpuTranscribeMaxConcurrent` (integer 1 to 8, default 1, seeded from `GPU_TRANSCRIBE_MAX_CONCURRENT`): caps local CUDA decodes at once. Applies from the next transcription. `GET /api/v1/settings` also returns the read-only `gpuTranscribeMaxConcurrentApplies`, true only when the transcription device is CUDA and the backend is not `mlx-whisper`.
    - `whisperBackend` (`local`, `parakeet`, `mlx-whisper`, or `openai-api`, from `WHISPER_BACKEND`): with no stored value and no `WHISPER_BACKEND`, an install that has the Parakeet packages but not faster-whisper uses `parakeet`. macOS does the same whenever the Parakeet packages are installed. Selecting a local backend whose packages are missing returns 400 (`whisperLocalAvailable`, `whisperParakeetAvailable`, and `whisperMlxAvailable` in `GET /api/v1/settings` report them; `mlx-whisper` installs only on Apple Silicon Macs); re-sending the stored value is accepted.
    - `whisperDevice` (`auto`, `cpu`, or `cuda`, seeded from `WHISPER_DEVICE`): device for the faster-whisper and Parakeet backends; `mlx-whisper` ignores it, and the status endpoint reports its `whisperDevice` as `apple-gpu`. `auto` uses CUDA when a GPU is usable. `cuda` returns 400 when none is (`whisperDeviceCudaAvailable` in `GET /api/v1/settings` reports it). A change reloads the local models on the next transcription and never interrupts a run in progress. It is the configured value; the status endpoint's `whisperDevice` remains the effective device.
  - Display preferences for the web UI: `dateFormat` (`auto`, `mdy`, `dmy`, `iso`), `timeFormat` (`auto`, `12h`, `24h`), and `weekStart` (`auto`, `sunday`, `monday`, `saturday`, `friday`). All default to `auto`, which follows the browser locale. Any other value is a 400.
  - Running jobs when a provider account changes:
    - `affectedRunsAction` (`requeue` or `cancel`, default `requeue`; anything else is a 400, and nothing is saved) indicates what to do with running jobs bound to an account the save replaces. An account is replaced by a changed endpoint for a provider type, a changed endpoint for the secondary provider, or a changed secondary provider type. A save that moves no account ignores it. Choosing a different primary provider type moves no job.
    - `affectedRunsCancelIds` (optional list of run ID strings) limits a `cancel` to those runs. Every other affected job is requeued, and IDs that match no affected job are ignored. Without it, `cancel` applies to every affected job. The Settings page always sends the IDs it showed, so a job that started after the list was shown is requeued, not canceled.
    - A non-list or non-string entry is a 400, as is a request body that is not a JSON object.
    - The choice is applied when the save commits, the same way as on `PUT` and `DELETE /api/v1/settings/providers/{provider}`. A save that fails validation cancels nothing.
    - When an account moved, the response includes `accountChanged: true` and `affectedRuns`. It contains `count`, `cancelled`, `requeued`, `action` (the `affectedRunsAction` you sent; each run's own `action` and the counts indicate what happened), and `runs`, each with its own `action`.
- `GET /api/v1/settings/providers/{slot}/affected-runs` - Running jobs a save would act on for the `primary` or `secondary` slot.
  - Pass the save's pending values as query parameters: `openaiBaseUrl`, `systemoneBaseUrl`, `secondaryProvider`, `secondaryProviderBaseUrl`, and the `providerB` and `providerBBaseUrl` aliases. An empty `systemoneBaseUrl`, `secondaryProvider`, or `secondaryProviderBaseUrl` means cleared. An empty `openaiBaseUrl` is rejected by the save.
  - It returns the jobs bound to every account in that slot the change would alter, including a sibling provider type that reads the same endpoint. This is the same set `PUT /api/v1/settings/ad-detection` acts on. Without parameters, it returns the jobs bound to the slot's current account.
  - Each run includes `runId`, `slug`, `episodeId`, `title`, `podcastTitle`, `state`, `slot`, `provider`, and `phases`.
  - `PUT` and `DELETE /api/v1/settings/providers/{provider}` take the same `affectedRunsAction` and `affectedRunsCancelIds` and return `accountChanged` and `affectedRuns` when the write moved an account.
- `GET /api/v1/settings/providers` - Encryption readiness (`cryptoReady`) and the status of each provider (configured, source, and base URL or model where they apply, plus `headerNames`). Key values and header values are never returned.
- `PUT /api/v1/settings/providers/{provider}` - Optional `headers` sets custom request headers for that provider's key set: a string sets or replaces a header (for example, `CF-Access-Client-Id`), `null` removes it, names not listed stay unchanged, and `{}` changes nothing. Names match without regard to case. A key set is limited to 10 headers. A name is 1 to 64 HTTP token characters and cannot be `Host`, `Content-Length`, `Transfer-Encoding`, or `Connection`. A value is 1 to 4096 characters with no line breaks, null characters, or surrounding spaces. Invalid input returns 400. Values are write-only and encrypted. Clearing the API key with `apiKey: null` keeps the headers, and `DELETE` on the provider removes them. The response includes `headerNames`, sorted.
- `POST /api/v1/settings/providers/rotate-passphrase` - Always refuses with 409: rotating the master passphrase online is not safe with several workers. Stop every worker, run `python scripts/rotate_master_passphrase.py`, update the deployment environment, and restart all workers together. An API token receives 403.
- `POST /api/v1/settings/providers/{provider}/test` - Check a provider connection. Native System One providers check model discovery without a stage model, so a pass confirms the catalog connection, not inference.
- `POST /api/v1/settings/providers/{provider}/test-connection` - Probe a provider with a configurable endpoint. Optional body `baseUrl` (a key present in the body takes precedence even when empty), `model`, and, for `whisper`, `skipFlacCompression`; unsaved values can be tested before saving. `whisper` uploads a one-second generated sample the way a real transcription would. The saved API key and saved headers are sent only when the tested URL has the same scheme, host, and port as the saved base URL. An optional `headers` object (same shape as on `PUT`) tries unsaved headers for that request only; they are never stored. `anthropic` and `openrouter` probe their fixed public endpoints with the saved key and ignore the body. A pass confirms model discovery, not inference.
- `POST /api/v1/settings/providers/secondary/test-connection` - The same probe for the optional secondary provider slot. Its key is `secondaryProviderApiKey` and its headers are `secondaryProviderHeaders`; body `provider`, `baseUrl`, and `headers` override the saved `secondaryProvider` and `secondaryProviderBaseUrl` so an unsaved form can be tested. Returns `ok: false` with a `detail` when no secondary provider type is set.
- `GET /api/v1/settings/models` - List available AI models from the current provider (empty while the provider is `none`). Optional `?slot=` selects the credential slot to probe: `primary` (default), `secondary`, `failover`, or the `a` and `b` aliases for primary and secondary.
- `POST /api/v1/settings/models/refresh` - Force refresh model list from provider (the primary slot returns an empty list while the provider is `none`). Optional JSON body `{"slot": "primary" | "secondary" | "failover" | "a" | "b"}` selects the credential slot (default primary).
- `GET /api/v1/settings/whisper-models` - The Whisper models available for transcription, as `models`, with resource requirements.
- `GET /api/v1/settings/whisper/capacity` - Remote transcription pool state: `enabled`, `backend`, `active` (enabled and the backend is the remote API), `inactiveReason` (`disabled` or `local_backend` when inactive), `capacity`, `inFlight`, `transcribingEpisodes`, and `maxEpisodes`. Read from the responding process's own pool.
- `POST /api/v1/settings/prompts/reset` - Reset only the system prompts to their defaults. Model selection and other settings remain.
- `POST /api/v1/settings/prompts/{name}/reset` - Reset one prompt (`system`, `verification`, `review`, `resurrect`, `chapter`, or `pattern_cleanup`) and its override, if it has one, to the default. 404 for an unknown name.
- `GET /api/v1/failover` - Current state, probe results, policy, and recent events for every failover target. See [Failover](failover.md#manual-control).
- `POST /api/v1/failover/{target}/trigger` - Manually switch `target` (`llm-a`, `llm-b`, or `transcriber`) onto its failover configuration. Body `{"reason": "..."}` is optional. 409 when that target has no failover configured.
- `POST /api/v1/failover/{target}/cancel` - Manually switch `target` back to its own configuration.
- `POST /api/v1/failover/probe` - Run a health probe for every enabled target immediately and return the results. LLM targets are skipped when the LLM provider is `none` and report `reachable` null with the detail "LLM disabled" (also in `GET /api/v1/failover`) rather than their older results.
- `POST /api/v1/settings/providers/failover/test-connection` - Test the shared LLM failover provider's connection, the same contract as the secondary provider test.
- `POST /api/v1/settings/providers/failover-whisper/test-connection` - Test the transcriber failover connection, including the sample-audio upload.
- `GET/PUT /api/v1/settings/processing-schedule` - Weekly window for starting new runs: `enabled`, `start` and `end` (`HH:MM`, 24-hour), and `days` (`mon` to `sun`, the days a window starts).
  - Times are read in the instance time zone (`notification_timezone`). An `end` at or before `start` runs past midnight.
  - The response adds read-only `timezone`, `open`, and `nextChangeAt`.
  - Runs in progress finish. Everything else, including manual Reprocess and play-triggered starts, waits in the queue until the window opens.
- `GET/PUT /api/v1/status/processing-admission` - Pause or resume new processing runs (survives restarts)
- `POST /api/v1/settings/rate-limit-hold/reset` - Clear every active rate-limit hold without disabling the hold feature
- `GET/PUT /api/v1/settings/rate-limit-hold` - Rate-limit queue hold settings. `enabled` (off by default) pauses the queue when a provider 429 includes a reset time longer than five minutes; setting it false clears an active pause. `llmUsageUrl` is the provider usage endpoint the hold probe checks first (an empty string clears it, and it must pass the same SSRF check as other base URLs). `rateLimitProbeMinutes` is 0 to 60, with 0 disabling probing.
- `GET/PUT /api/v1/settings/offline-queue` - Offline queue for LLM and Whisper outages, off by default. With `enabled`, an episode that fails because its provider endpoint is unreachable is deferred rather than failed and processed once the service is back. `ttlHours` (1 to 720) is how long a deferred episode waits before it is marked failed.
- `GET/PUT /api/v1/settings/reviewer` - Ad-reviewer settings: `updatePatternsFromReviewerAdjustments`, `minTrimThreshold` (1 to 120), and `parallelAds` (1 to 32, default 4), the number of ads reviewed at once.
- `GET/POST/PUT/DELETE /api/v1/settings/webhooks` - Webhook CRUD
- `PUT /api/v1/settings/webhooks/{id}` - Update one webhook. Any of `url`, `events`, `enabled`, `secret`, `payloadTemplate` (`null` clears it), and `contentType`. 404 for an unknown ID. `DELETE /api/v1/settings/webhooks/{id}` removes it.
- `POST /api/v1/settings/webhooks/{id}/test` - Fire a test webhook
- `POST /api/v1/settings/webhooks/validate-template` - Validate and preview a payload template. Optional `contentType` (default `application/json`): a `text/*` type previews values unescaped, any other type previews them JSON-escaped
- `GET/PUT /api/v1/settings/notifications/email` - Email notification settings
- `POST /api/v1/settings/notifications/email/test` - Send a test email

### Listening progress

Playback apps can store their position per episode and an Up next list on the server so several devices of one profile share them. MinusPod only stores and returns this data. It never changes a feed or processing because of it.

Listening sync is on the client path. It requires a device token (`mpd_`), and the admin API and API tokens do not reach it. Data is stored per profile: a device reads and writes only the listening data of its own profile. See [Client API](#client-api) for pairing and the two credential types.

- `POST /api/v1/client/listening/sync` - Send one device's changes and receive the other devices' changes. The request and response retain the field names of 2.x. `deviceId` must equal the ID of the paired device, and any other value returns 400. Limited to 120 per minute, counted per device.
- `GET /api/v1/client/listening/up-next` - The Up next list of the profile, each item an episode with its `playback` object, and `changedAt`. An item whose episode no longer exists is omitted.

The request body contains `deviceId` (1 to 64 characters), `clientTime` (milliseconds), `since` (the `cursor` from the last response, 0 on the first call), and `progress`.

- `progress` contains at most 500 entries of `slug`, `episodeId`, `positionSeconds`, `durationSeconds`, `played`, `processedVersion`, `changedAt`, and optional `deleted`, `originalPositionSeconds`, `audio`, and `chapterOriginalStartSeconds`.
- `pull` is optional and defaults to true. With `pull` false, the changes are applied, and only `cursor`, `serverTime`, `skipped`, and `libraryId` are returned.
- `upNext` is optional and takes either `items` or `edits`, never both. Sending both returns 400.
- `statistics` and `items` are optional blocks with their own cursors, independent of `since`. The server returns each only when the request sends it.

The response includes `cursor`, `serverTime`, `libraryId`, `progress` (each entry with `title` and `podcastTitle`), `upNext` (only when it changed and this device did not write it), `skipped`, and `hasMore`. `libraryId` is created once per database and is replaced when the profile's listening data is cleared, so a client can tell that the server no longer holds what it sent.

Up Next:

- `items` replaces the whole list. It contains `changedAt` and at most 500 `{slug, episodeId}` entries in order.
- `edits` changes the list in place. Each edit has an `action` of `add`, `remove`, `move`, or `clear` and a `changedAt`. An `add` or `move` also has a placement, where `place` is `next`, `last`, or `after`, and `after` names the episode to follow.
- The list is capped at 500 entries. A replace with more entries returns 400. An `add` that would exceed the cap returns 413 with `limit_reached`, and nothing in the request is applied.
- An edit applies even if its `changedAt` is older than the stored list's.

Statistics and shared items:

- `statistics` contains `cursor` and at most 500 `days`. Each day has `deviceId`, `day` (the device's local `YYYY-MM-DD`), `slug`, and the whole-second counters `listened`, `savedBySpeed`, `savedByTrimming`, `skipped`, and `savedByAdCuts` (missing counters are 0). A day's `deviceId` is the name the device counts under and need not match the request's `deviceId`.
- The server retains the larger of the stored and sent value per counter, so a counter never goes down, and the days remain after a feed is deleted.
- `items` contains `cursor` and at most 500 `{kind, id, schema, value, changedAt}` entries. `schema` is a number that the app defines. The server stores it and the `value` unchanged and never reads either.
- `value` is any JSON up to 512 KiB and 64 levels of nesting, and `null` is a tombstone. `NaN` and `Infinity` are rejected with 400. `kind` is 1 to 64 characters of `a-z0-9_-`, and `id` is 1 to 512 characters.
- A page contains at most 500 entries, and an items page also stops at about 1 MiB of values. The response returns `statistics` and `items` as `{cursor, days or items, hasMore}`.

Limits per profile:

- A profile holds at most 50,000 live items. That limit is fixed.
- The other limits are 64 MiB of item values, 200,000 item rows counting tombstones, and 1,000,000 statistics days by default. They are the `itemBytesPerProfile`, `itemsPerProfile`, and `statisticsRowsPerProfile` fields of `limits` in `GET/PUT /api/v1/settings/client`.
- Settings > Device management > Limits displays eleven limit fields. Four cover devices and pairing: Profiles per server, Devices per profile, Pairing code lifetime (minutes), and Incorrect PINs before a code is void. Four cover listening data: Sync items per profile, Stored item size per profile (bytes), Statistics rows per profile, and Change history retention (days). Three cover requests and feeds: Requests per profile per day, Latest episodes per request, and New feeds per profile per day.
- A request that would exceed a limit returns 413, and its error names the store that is full. Nothing in it is applied. Updates, deletions of stored keys, and smaller values still succeed.
- A tombstone is retained so that an older write of the same key still loses.

How sync resolves changes:

- For each episode, the change with the latest `changedAt` takes precedence. If `changedAt` values are equal, the higher `deviceId` takes precedence. A losing change is ignored without an error.
- The server corrects each device's clock: it shifts every `changedAt` by the difference between its own time and `clientTime`, and clamps any corrected future time to server time.
- A replaced Up next list follows the same latest-change rule. Edits are applied in order against the stored list.
- An unknown feed or episode is listed in `skipped` with a reason and does not fail the request. A malformed body, a negative position, or more than 500 entries in a batch is a 400.
- The entire request is applied in one transaction, so a failed request changes nothing.
- The response omits entries this device wrote in the same request. When more than 500 entries are due, `hasMore` is true: call again with the returned `cursor` until it is false.
- Each entry includes `processedVersion` (when the position was recorded) and `currentProcessedVersion`. `stale` is true when they differ, which means a re-cut may have shifted the position. Each entry also has `converted`, `approximate`, and `originalPositionSeconds`. The response converts a position to the current cut when it can. See [The original audio](#the-original-audio).
- Removed progress is retained as a tombstone with `deleted: true`. Deleting a feed removes its progress and Up next entries. Removing a single episode on retention retains its progress because the episode may return.

Deletion markers:

- A tombstone is removed after the change feed retention period, 30 days by default. The `eventRetentionDays` field of `limits` in `GET/PUT /api/v1/settings/client` sets it (1 to 365), and the daily cleanup applies it.
- The server records two values per profile: the highest sequence number of a removed progress marker and the highest of a removed item marker.
- A device whose cursor is below the value for its own kind receives `resync: true` with the full state. The `since` cursor is compared with the progress value and the `items` cursor with the item value. The device then replaces its local copy rather than merging.

Admin route:

- `DELETE /api/v1/profiles/{profileId}/listening` - Clears one profile's progress, Up next list, statistics, and shared items, and replaces its `libraryId`. Returns 204, or 404 for an unknown profile. Accepts a session or an API token. Limited to 6 per minute. Devices of the profile learn of it on their next sync.

Removed in 3.0:

- `POST /api/v1/listening/sync`
- `GET /api/v1/listening/up-next`
- `GET /api/v1/feeds/{slug}/episodes/{episode_id}/listening`
- `DELETE /api/v1/listening`
- The `listening` field of the episode detail response.

These routes and the field have no alias. Existing sync clients must pair a device and use the client routes.

### Queue hold state

`GET /api/v1/status` and every frame of `GET /api/v1/status/stream` include a `hold` block that indicates why the queue is not moving. It reports what the maintenance tick last observed and never probes a service, so polling it makes no provider or Whisper request.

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

- `queuePaused` is true only when a rate-limit hold is stopping new claims. `holdUntil` is the provider's reset time, and `holdSince` is when the pause began; both are null once the reset has passed.
- An offline wait parks specific episodes and leaves the rest of the queue running, so it never sets `queuePaused`. `offlineHeld` counts every episode deferred outside the rate-limit hold, including any service `offlineServices` does not break out.
- `offlineServices` also contains a `sponsorblock` entry when YouTube feeds are enabled and the SponsorBlock API is unreachable or YouTube episodes are waiting on it.
  - Its `held` counts those episodes. It is not part of `offlineHeld`.
  - It also includes `waiting`: up to three of those episodes (`slug`, `episodeId`, `title`, `state`, `nextCheckAt`, `attempts`), soonest next check first. Empty when SponsorBlock is unreachable.
- A service's `reachable` is `null` until the tick has probed it once, which means "not checked yet" rather than "up".

Both frames also include `processingSchedule`: `{"enabled": true, "open": false, "nextChangeAt": "2026-01-01T22:00:00Z"}`.

- When `open` is false, the queue holds new starts: a queued entry's `admission.reason` is `outside_schedule` and `resumesAt` is `nextChangeAt`.
- `nextChangeAt` is null when the schedule is disabled or never closes.

- `jobs` lists every running job, oldest first, with the same fields as `currentJob`, which remains as the oldest one.
- Each job includes `lane` (`main`, `light`, or `stream`), the processing lane its run holds a slot in.
- `stageDetail` is null unless a long stage reports sub-progress. During transcription, it contains `processed` and `total` in `seconds` of audio (local decode) or `chunks` (remote API with parallel chunks). It is cleared when the stage changes and never changes `progress`.
- `whisper` is the pool snapshot: whether it is enabled and active, the request cap, and how many requests and episodes are in flight. Pool counters are per gunicorn worker, so `inFlight` and `transcribingEpisodes` are meaningful only when `leader` is true. A non-leader worker always reports 0.

Both frames also include two more blocks:

- `patternServer`: `{"holdUntil": "...", "holdSince": "..."}` when the AdSieve pattern server rate limit is active, null otherwise. It is separate from `hold` and never pauses the queue.
- `failover`: `{"active": ["llm-a"], "targets": {"llm-a": {"active": true, "source": "auto", "since": "2026-01-01T12:00:00Z"}, "llm-b": {...}, "transcriber": {...}}}`. `active` lists the targets currently on their failover configuration. `targets` gives every target's state regardless. See [Failover](failover.md) for what drives a switch.

`GET /api/v1/system/status` includes an `llm` block built from recorded state, with no LLM call. The block contains `configured`, the detection `provider` and `model`, and `breaker` (`state` and `retryAfterSeconds`). It also contains `lastCall` (`at`, `outcome`, `provider`, `model`, and the exception class `errorClass` of a failure) and `reviewer` (`enabled`, `canRun`, `recommended`). The last call comes from the shared call ledger, so every worker agrees. The circuit breaker is per worker process, so `breaker` is what the responding worker knows. The response also includes `failover.targets` (with the `configured` flag) and `failover.probes` (the health-probe results behind auto-trigger and auto-recovery).

### API tokens

Scripts and integrations can use a long-lived token rather than a session cookie. Create one under Settings > Data and security > Security, or with `POST /api/v1/auth/tokens` from a signed-in session (`{"name": "home-assistant"}`). The response contains the plaintext `token` once; it cannot be read again. Tokens require an application password, so creating one on an open instance returns 409.

```bash
# Read configuration
curl -H "Authorization: Bearer mp_your-token-here" http://your-server:8000/api/v1/feeds

# Export runtime configuration (includes provider keys)
curl -H "Authorization: Bearer mp_your-token-here" \
  -o minuspod-runtime-config.json http://your-server:8000/api/v1/system/config-backup
```

- A token authenticates a request by itself. No CSRF header is required, and a session cookie sent with it is ignored.
- A missing, unknown, revoked, or malformed `mp_` token returns 401 and does not fall back to the cookie. Failed attempts count toward an IP lockout of their own, separate from the password login: bad tokens never lock the login, and failed logins never block a valid token.
- A token cannot create, list, or revoke tokens, set, change, or remove the password, log out, rotate the provider passphrase, reveal the SponsorBlock user ID, or import configuration. Those return 403 and require a signed-in session.
- A token can export configuration, including the provider keys in `config-backup`, and download encrypted database backups (`GET /api/v1/system/backup`). Treat a token like your password.
- It can trigger a backup to the configured destination (`POST /api/v1/system/db-backup/run`). It cannot change backup settings, download an unencrypted database (`encrypted=false` returns 403), or restore one. Those require a session.
- `GET /api/v1/auth/tokens` lists active tokens (ID, name, prefix, `createdAt`, `lastUsedAt`). `DELETE /api/v1/auth/tokens/{id}` revokes one, and `DELETE /api/v1/auth/tokens` revokes all of them (session only). `lastUsedAt` updates at most every 5 minutes.
- Changing the password revokes tokens unless the request sends `"revokeApiTokens": false` (`PUT /api/v1/auth/password`); the response reports `apiTokensRevoked`. Removing the password always revokes all of them. `DELETE /api/v1/auth/tokens` revokes them without a password change.

Feed objects (`GET /api/v1/feeds`, feed detail, and the create and subscriber-key responses) include `feedUrl`, the local address, and `remoteFeedUrl`, the Culvert address, which is `null` when Culvert is not active.

### Client API

The client path, `/api/v1/client`, is for listening apps. It covers profiles, device tokens, pairing, addresses, the client port, [listening sync](#listening-progress), device feed keys, playback answers, requests for processing, the original audio, the change feed, and the media address. It also covers [the library](#the-library), [show keys](#show-keys), [discovery](#discovery), and search of the followed shows. The rest of the client API in the [design spec](specs/2026-12-31-client-api-design.md) is not built yet, including cut feedback and the gPodder routes. Its contract version is 1 and `stable` is `false` until the RFC closes. The routes are in the `Client` and `Client admin` tags of [`openapi.yaml`](../openapi.yaml).

There are two credential types, and each side rejects the other's.

- An API token (`mp_`) authenticates the admin API. The client path rejects it with 401.
- A device token (`mpd_`) authenticates the client path. It is a profile's device credential, and the admin API rejects it.
- A device token is required on the client path even on an instance with no password. Only `GET /api/v1/client/ping` and `POST /api/v1/client/pair/claim` require no token.
- A device token is sent as `Authorization: Bearer mpd_...`. No CSRF header is required, and a failed attempt counts toward an IP lockout.

A device pairs with a code that the profile's owner creates. The code has a 6-digit PIN and a QR token, and it expires after 10 minutes by default. A profile has one live code, and creating a code voids the previous one.

- A device sends the username and the PIN, or the QR token, with `deviceId`, `deviceName`, and `appId` in `POST /api/v1/client/pair/claim`. A claim returns 201 with the device token, the device feed key, the profile, the device, the server, and the address list. The token and the feed key are returned once.
- A device ID is 1 to 64 characters of letters, digits, period, underscore, and hyphen, and it starts with a letter or digit. A UUID is recommended. A claim with another format returns 400 before the code is examined.
- A claim that fails returns 403 with a `code`. `pairing_failed` means an unknown username, an incorrect PIN, or an unknown QR token, and an app tells the listener to check the username and the PIN. `code_expired` means the code has expired. `code_void` means that too many incorrect PINs or a newer code voided it, or that the device that created it was removed. For the last two, an app tells the listener to create a new code.
- A claim that exceeds the device limit returns 409 with `limit_reached` and leaves the code live. The claim route is limited to 10 per minute per IP address.
- A device that claims again with the same device ID replaces its previous token.

Client routes:

- `GET /api/v1/client/ping` - Check that an address reaches a MinusPod server. Requires no token. Returns `serverId`, `contractVersion`, and `pairingAvailable`.
- `POST /api/v1/client/pair/claim` - Exchange a pairing code for a device token. Requires no token.
- `GET /api/v1/client/me` - The profile and the device of the token, with the server identity and the address list.
- `GET /api/v1/client/me/devices` - The devices and gPodder apps of the profile.
- `DELETE /api/v1/client/me/devices/{id}` - Remove one device of the profile, which revokes its token and its feed key and voids a live pairing code that it created. A device can remove itself. With `withPaired=true`, the devices that it paired are removed too. Returns `removed` and `pairedDevices`.
- `POST /api/v1/client/me/pairing` - Create a pairing code for the profile of the token. The new device is recorded as paired by this device.
- `GET /api/v1/client/me/export` - Everything stored for the profile, as one JSON file in the MinusPod import format: the username, the followed shows with their routes, episode progress, Up Next, and shared items. It has no statistics and no reports, as the server stores no sessions or rollups. It has no device token, feed key, or limit counter. A followed show includes its `feedUrl` and the `enclosureUrl` of its episodes, even for a feed judged private. A show that is not followed omits both for a private feed. Limited to 60 per minute per device, shared with the other library routes.
- `DELETE /api/v1/client/me/data` - Erase the data of the profile. The body is `{"username": "..."}` and must equal the profile's username, or the route returns 400 and erases nothing. The erase removes listening progress, Up Next, shared items and their deletion markers, daily listening counters, follows, and change-feed events, in one transaction. The profile, its devices, its limit counters, the feeds, and the episodes remain. Returns 204. The next sync of a device receives a new `libraryId`, and `resync: true` if its cursor predates the erase. Limited like the export.
- `POST /api/v1/client/listening/sync` - Exchange listening changes for the profile of the token. See [Listening progress](#listening-progress).
- `GET /api/v1/client/listening/up-next` - The Up next list of the profile, each item with its `playback` object.
- `GET /api/v1/client/listening/stats` - Totals of the profile between two local dates (`from`, `to`), grouped by `groupBy` day, show, episode or hour. Limited to 60 per minute per device.
- `GET /api/v1/client/listening/stats/summary` - All-time totals, the first day with data and the current and longest streaks. An optional `utcOffsetMinutes` sets today. Limited to 60 per minute per device.
- `GET /api/v1/client/listening/history` - The profile's stored sessions, newest first, with `limit` and `cursor`. Limited to 60 per minute per device.
- `GET /api/v1/client/listening/wrap/{year}` - The totals, top shows, months, listening days, longest streak and busiest hour of one year; 404 for a year without listening or after the current year. An optional `utcOffsetMinutes` sets today. Limited to 60 per minute per device.
- `GET /api/v1/client/listening/insights` - Completion rate and usual drop-off point per show, from the profile's stored progress. Limited to 60 per minute per device.
- `GET /api/v1/client/events` - The change feed. Without `since` it returns no events and a cursor for the present. With a cursor it returns up to 100 events, a new opaque `cursor`, `more`, and `pollAfter`. A malformed cursor returns 400. Limited to 60 per minute per device, shared with the other status routes. See [The change feed](#the-change-feed).
- `GET /api/v1/client/feeds/{slug}/episodes` - The episodes of one show, latest first, in pages of `limit` (default 50, at most 200). The response has an opaque `nextCursor`, `null` on the last page, and the `cursor` query parameter returns the next page. Each row has its `playback` object and this profile's `progress`. Limited to 60 per minute per device, shared with the other library routes.
- `GET /api/v1/client/feeds/{slug}/episodes/{episode_id}/playback` - The playback answer for one episode: its `state`, the feed route URLs, `mediaVersion`, and `pollAfter`. 404 with `unknown_show` or `unknown_episode`. Limited to 60 per minute per device, shared with the other status routes. See [The playback object](#the-playback-object).
- `GET /api/v1/client/feeds/{slug}/episodes/{episode_id}/original.mp3` - The original audio that the server retains, with range requests. It requires a device token header or the device feed key as `?key=`. 404 with `original_not_retained` when the server holds no original. See [The original audio](#the-original-audio).
- `POST /api/v1/client/episodes/prepare` - Queue episodes, given as `episodes` (up to 50 keys) or as `showKey` with `latest`. Returns 202 with each episode's playback object and `requestsRemainingToday`. See [Requesting processing](#requesting-processing). Limited to 60 per minute per device, shared with the other status routes.
- `GET /api/v1/client/library` - The shows that the profile follows, each with its route, processing mode, streaming setting, feed addresses, and the `persons`, `podroll`, and `funding` tags of the channel. Limited to 60 per minute per device, shared with the other library routes.
- `PUT /api/v1/client/library/shows/{showKey}` - Follow a show by key, or by `feedUrl` when the server does not have it. The server fetches a new feed once and adds it as a direct feed, or as an auto-processed one when `route` is `minuspod` and a device may add a processed show (`routeRefused` is `true` otherwise). A new feed counts against the profile's daily limit of new feeds (`newFeedsPerDay` in `GET/PUT /api/v1/settings/client`, 50 by default, 1 to 500), and a request over the limit returns 429 with `daily_feed_limit` and `resetAt`. The response includes the server's key. A feed that a device adds is keyed by the derived key of its own address, never by a declared `podcast:guid`. A client that computed the declared GUID offline adopts the key in the response.
- `DELETE /api/v1/client/library/shows/{showKey}` - Unfollow for this profile only. Returns 204 also when the show was not followed, and 404 with `unknown_show` for a key that no feed has.
- `POST /api/v1/client/library/shows/{showKey}/route` - Set `direct` or `minuspod` for a followed show, with the same refusal rule as the follow. Returns 404 when the profile does not follow the show.
- `POST /api/v1/client/library/match` - Follow up to 500 shows at the first pairing. Each result is `followed_existing`, `added_direct`, or `failed` with a short error category. A profile has a lifetime allowance of 500 new feeds that a match can add outside the daily limit. One match of a profile runs at a time, and a second match at the same moment returns 429 with `Retry-After`.
- `POST /api/v1/client/resolve` - Turn up to 500 references (a `feedUrl` or `podcastGuid`, with an `itemGuid` or `enclosureUrl`) into episodes with their playback object, or `found: false`. Fetches nothing.
- `GET /api/v1/client/feeds/{slug}` - One feed of the server as a library show, with `following` false and the feed's default route when the profile does not follow it.
- `GET /api/v1/client/library/latest` - The latest episodes across the followed shows, in pages of `limit` (default 50, at most 200) with an opaque `nextCursor`.
- `GET /api/v1/client/feeds/{slug}/episodes/{episode_id}/share` - The publisher's public links as `url`, the episode page that the feed names, and `showUrl`, the show's page. Each is `null` when the feed's address is not positively judged public or the publisher gave no link. A link that is an address of this server, contains a key, or is shaped like a private one is never returned. The server stores the episode link at each feed refresh, so an episode that no refresh has seen since then has none. `t` is a position in seconds on the original audio; it is validated and does not change the link. A `t` that is not a finite number of seconds from 0 returns 400. 404 with `unknown_show` or `unknown_episode`. Limited to 60 per minute per device, shared with the other library routes.
- `GET /api/v1/client/podcast-search` - Search the configured directory for shows by name (`q`). The response is that of `GET /api/v1/podcast-search`, and a failure includes a fixed message and the client error shape. Limited to 30 per minute per device, shared with the other search routes.
- `GET /api/v1/client/podcast-search/top` - The top shows of the configured search provider: the iTunes top podcasts, or the PodcastIndex trending shows. `category` is an iTunes genre ID, or a PodcastIndex category name, `country` is a two-letter store country for iTunes (`us` by default), and `limit` is 1 to 100 (50 by default). Each show is a `ShowPreview` with `showKey` and `onServer`. The chart is fetched from a fixed provider host, cached on the server for one hour for each provider, category, and country, and a provider failure returns 502 with a fixed message. Limited to 30 per minute per device, shared with the other search routes.
- `POST /api/v1/client/feeds/preview` - Show details and up to 20 recent episodes for the feed at `sourceUrl`, as a `ShowPreview`. Nothing is stored, queued, or processed. The address is checked before any connection and every redirect is checked again, under the same public-only rules as a feed that a device adds, whatever the operator allowed for the administrator's feeds. The fetch has its own short time and size limits and does not count toward the failure tracking of the host. `onServer` is `true` when the server holds a feed at that address, and `showKey` is that feed's key, else the key that a follow would get, and `null` for an address judged private. A failure returns 400 with one of a few fixed messages. Limited to 30 per minute per device, shared with the other search routes.
- `GET /api/v1/client/search` - Search the titles, descriptions, and transcripts of the episodes of the shows that the profile follows (`q`, 1 to 200 characters, and `limit`, 1 to 200). Each hit has `type` (`episode` or `transcript`), the episode, and a plain-text `snippet`. A transcript hit has `positionSeconds`, the start of the first transcript segment that matches, on the cut that `mediaVersion` names. Both are omitted when the stored transcript has no timing or no segment matches, and an episode without a cut has no `mediaVersion`. The server reads the stored transcripts of at most 10 transcript hits for the positions, and the other hits have no position. Limited to 30 per minute per device, shared with the other search routes.
- `GET /api/v1/client/people/episodes` - Episodes of the shows that the profile follows with a `podcast:person` tag of the given `name` (exact, ignoring case) or `href` (exact). With both, one person must match both. One of the two is required, and `limit` and `cursor` page as on the other lists. The server keeps no index of people: one request reads at most 500 episodes that have a person tag, newest first, so a page can hold fewer than `limit` episodes and still return a `nextCursor`. Limited to 30 per minute per device, shared with the other search routes.
- `GET /api/v1/client/youtube/search` - Search YouTube playlists and channels (`q`). The response is that of `GET /api/v1/youtube/search`, with `enabled` false when YouTube feeds are disabled. A failure returns 502 with a fixed message. Limited to 30 per minute per device, shared with the other search routes.
- `GET /api/v1/client/capabilities` - The server version, the contract version, the server identity, the enabled features, and the limits.

Admin routes for the client API. They accept a session or an API token unless stated.

- `GET/POST /api/v1/profiles` - List profiles, or create one with `username` and an optional `displayName`. 409 when the username is taken or the server is at its profile limit.
- `PATCH/DELETE /api/v1/profiles/{profileId}` - Rename a profile, or delete it with its devices and listening data. The last profile cannot be deleted.
- `GET/DELETE /api/v1/profiles/{profileId}/devices` - List a profile's devices, or remove every device and gPodder app of the profile.
- `DELETE /api/v1/profiles/{profileId}/listening` - Clear one profile's listening data. See [Listening progress](#listening-progress).
- `POST /api/v1/profiles/{profileId}/requests/reset` - Reset the requests that a profile has used today. Each profile in the list also has `requestsToday`. Returns the profile, or 404.
- `DELETE /api/v1/profiles/{profileId}/devices/{deviceId}` - Remove one device, with the same `withPaired` option and response as the client route.
- `POST /api/v1/profiles/{profileId}/pairing` - Create a pairing code for any profile. Requires a browser session, and an API token receives 403.
- `GET/PUT /api/v1/settings/client` - The server name, the address list, the limits, the poke allowlist, and related settings. A change applies without a restart. A change to `addresses` or `pokeAllowedHosts` requires a browser session, and an API token that changes either receives 403. An access token for a private ntfy server is stored encrypted and is never returned.

The address list is ordered, and a client uses the first address that responds. An address outside the loopback and private ranges must use `https`, and the server rejects one that does not. The server ID in the ping is a consistency check and is not authentication. With a client port, the default address uses the client port only if the feed address has an explicit port equal to the main port. See [Security and storage](security-and-storage.md#client-port) for what each port serves.

#### Device feed keys

A paired app fetches feeds, audio, transcripts, chapters, and covers via the feed routes, which are the same routes that podcast apps use. It needs no other credential for them.

- The pairing claim returns a device feed key with the device token. The key is valid for every feed on the server, as the global feed key is.
- The key has the same two-part form as a subscriber key, `<id>.<secret>`. The feed routes check the global key first, then a subscriber key, then a device key.
- A device key fetches feeds and their files only. It cannot sync, report, read settings, or reach the admin API. The one client route that accepts it is the original audio route.
- The server stores the secret encrypted, so that it can build keyed links in playback answers, and stores a SHA-256 hash that the checks use. The secret is never returned again after the claim.
- Removing the device, or its profile, revokes the key. A revoked or unknown key returns 401. A failed key does not count toward the lockout, as for every feed key.
- A served feed requested with a device key has that key in every link, and a Culvert request works the same way. The server never leaves the global key in such a feed and returns 503 instead.
- When feed authentication is disabled, the feed routes need no key. A valid device key still attributes the request to its device, for the daily request limit and for Download History.

#### The playback object

`GET /api/v1/client/feeds/{slug}/episodes`, the playback route, `POST /api/v1/client/episodes/prepare`, the change feed, and `GET /api/v1/client/listening/up-next` return one shape for an episode: `playback`. A list of 50 episodes costs one request and a fixed number of queries.

`state` is always present and states what the device can play now.

| State | Meaning |
|---|---|
| `ready` | The cut is published. |
| `streaming_preview` | The cut comes from Streaming JIT, and a full run will replace it. |
| `queued` | The episode waits in the queue, and the queue is progressing. |
| `processing` | A run is in progress. |
| `waiting` | The episode waits for a reason outside itself. See `waitReason`. |
| `awaiting_approval` | The cut is held until the operator approves it. |
| `failed` | The last run failed. `retryable` is false for a permanent failure. |
| `not_requested` | The server knows the episode and no one has requested it. |
| `audio_removed` | The episode was processed and retention removed its audio. `canRequest` states whether the profile has requests left today. |
| `passthrough` | The feed is served without processing. |
| `direct` | A direct feed, where the server has no audio. The app plays `publisherAudioUrl`. |

- `passthrough` and `direct` come from the feed's mode. Every episode of such a feed reports that value. The other states come from the episode.
- When two states apply, the answer is what the device can play now. A reprocess reports `queued` or `processing` with `replacesVersion`. A preview with a full run in progress reports `streaming_preview`. A failed episode that is queued again reports `queued`.
- A feed that uses the upstream audio has no `audioUrl` during a reprocess. A local feed still serves its previous cut, and `audioUrl` remains present.
- `waitReason` is one of the following:
  - `service_offline`: a self-hosted LLM or Whisper endpoint is down, and `waitUntil` is null.
  - `rate_limited`: a provider hold, a manual hold, or a provider account change.
  - `paused`: processing is paused.
  - `outside_schedule`: the processing schedule is closed.
  - `sponsorblock`: a YouTube episode waits for SponsorBlock marks.
- `waitUntil` is in milliseconds and is null when the server does not know it.
- `queuePosition` starts at 0. `stage` and `progress` (0 to 1) appear for `processing`.
- `mediaVersion`, `provisional`, and `provisionalReason` (`preview` or `known_ads_only`) appear when audio exists. `replacesVersion` appears on `queued`, `processing`, and `waiting` when an earlier cut existed.
- `audioUrl`, `transcriptUrl`, `chaptersUrl`, `durationSeconds`, and `adSecondsRemoved` appear when the files can be fetched now. Each URL is a feed route URL with the device feed key when feed authentication is enabled, and it is on the [media address](#media-versions-and-the-media-address) when one applies.
- `publisherAudioUrl` is the publisher's audio address. It is returned for private feeds too, and it is `null` when the episode has none. `originalUrl` is present when the server retains the original. See [The original audio](#the-original-audio).
- `pollAfter` is the number of seconds to wait before the next status request. It is 5 for an episode that this profile requested and that is processing, and 30 when it is queued. A `waiting` episode is not polled before a known `waitUntil`. Otherwise, the value is 300.

#### Requesting processing

`POST /api/v1/client/episodes/prepare` queues episodes. Any paired device can call it. The body has either `episodes`, a list of 1 to 50 `{showKey, episodeId}` keys, or `showKey` with `latest`.

- `latest` is a whole number from 1 to the `latestPerRequest` limit, 10 by default. The limit ranges from 1 to 50, and a larger value returns 400.
- An unknown show returns 404 with `unknown_show`, and an unknown episode returns 404 with `unknown_episode`.
- An episode that is ready, queued, or running is returned as it is and does not count. A failed episode is queued again with its retry count retained.
- The response has status 202, the playback object of each episode, and `requestsRemainingToday`.

The daily request limit caps how many requests one profile makes each day, across all its devices. It is the `requestsPerDay` limit in `GET/PUT /api/v1/settings/client`: one number for the server, 50 by default, from 1 to 1000. It is the cost control per profile alongside the provider spend cap, which remains the limit on spend.

- Each episode that a request would start counts as one request. An `audio_removed` episode counts like any other.
- A request is all or nothing. When it would take the profile past the limit, the server queues nothing and returns 429 with `code` `daily_request_limit`, `resetAt` (milliseconds), `Retry-After`, and `pollAfter`.
- The day starts and ends at midnight in the server's time zone, the one that the processing schedule uses, or UTC when none is set.
- A request for audio with a device feed key that would start processing counts in the same way. At the limit it returns 429 with the same body, and nothing starts. A feed that serves its own audio returns the stored file instead of 429.
- A global or subscriber key is never counted.
- An administrator resets a profile's count with `POST /api/v1/profiles/{profileId}/requests/reset`. The profile can then request again immediately.

#### The original audio

`GET /api/v1/client/feeds/{slug}/episodes/{episode_id}/original.mp3` serves the original that the server retains, with range requests. The file is always the server's stored copy, never the publisher's because the publisher can serve different ads to each request.

- The route accepts a device token header. It also accepts the device feed key as `?key=`, so that an audio player that cannot send a header can stream it. `originalUrl` in the playback object includes that key.
- An incorrect key returns 401 and does not count toward the lockout.
- A position saved on the publisher's audio has `audio: "publisher"`. Its conversion to the cut is best effort and always marked `approximate`.

Positions survive a recut. A sync request can send `originalPositionSeconds` (the same point on the original audio), `audio` (`clean` or `publisher`), and `chapterOriginalStartSeconds` for each progress entry.

- A sync response converts each position to the episode's current cut. Each progress entry has `converted`, `approximate`, and `originalPositionSeconds`, and `processedVersion` is the current version after a conversion.
- `converted` is false when the position was saved on an earlier cut with no `originalPositionSeconds`. The server then returns the stored position unchanged.
- When an episode is recut, the server computes the original position of each stored position that lacks one, from the outgoing cut map before it discards that map.
- A point inside a removed ad converts to the first moment after the cut, after its replacement audio.
- When the entry has a saved chapter and the converted position falls in another chapter of the cut, the position moves to the start of the saved chapter.
- `progress` on an episode row of the client API is converted in the same way.

#### The change feed

`GET /api/v1/client/events?since=<cursor>` returns the events that the profile may read, oldest first. It never holds a request open.

- Without `since`, the response has no events and a `cursor` for the present. With a cursor it returns up to 100 events, a new `cursor`, `more`, and `pollAfter`. When `more` is true, request again immediately.
- The cursor is opaque. A client stores it and sends it back. A cursor that the server did not return receives 400.
- Events are retained for `eventRetentionDays`, 30 by default. A cursor older than that, or ahead of the newest event, returns `resync: true` with no events, and the client refreshes its state in full.
- An event about an episode includes the episode with its current `playback` object. A `version_changed` event also has `previousVersion` and `currentVersion`.
- `pollAfter` is the shortest value among the profile's open requests, or 300.

| Event type | Sent when |
|---|---|
| `episode_ready` | An episode becomes playable when it had no playable cut before. A profile that requested it receives `requested_ready` in its place. |
| `requested_ready` | An episode that this profile requested becomes playable. |
| `version_changed` | A new cut replaces one that was playable. The event has the previous and the current version. |
| `awaiting_approval` | A finished cut is held until the operator approves it. |
| `processing_failed` | A run ends in a failure that is not retried. A failure that will be retried sends no event. |
| `audio_removed` | Retention, or an administrator's delete, removed the processed audio. |
| `library_changed` | A show is added to or removed from the profile's library. |
| `wrap_ready` | A yearly summary is ready. Not sent yet. |

A full cut that replaces a Streaming JIT preview sends both `episode_ready` and `version_changed`, and `previousVersion` is the preview's `mediaVersion`.

A client ignores an event type that it does not know.

#### Media versions and the media address

The playback object, and the episode detail and list rows of the admin API, have `mediaVersion`, the version of the processed audio. Its value is opaque, and only a change matters.

- The audio, transcript, and chapters responses on the feed routes have the header `X-MinusPod-Media-Version`. A client that downloads all three compares the headers and fetches again if they differ. A response that does not come from the server may omit it, and the client then uses `mediaVersion`.
- A request for a version that no longer exists still receives the current cut.

The media address is a second base URL for episode files. See [Security and storage](security-and-storage.md#media-address-and-feed-keys) for the key rules and [Deployment](DEPLOYMENT.md#media-address-for-a-proxy-or-cdn) for a setup.

- It moves the audio, transcript, chapters, chapter image, and channel cover links in a feed, and the file URLs in a playback answer. Feed URLs, GUIDs, and episode IDs do not change.
- `MEDIA_BASE_URL` takes precedence over the saved address. `PUT /api/v1/settings/media-address` then returns 409 with `media_address_from_env` when it tries to change the address.
- A feed overrides it with `mediaAddressOverride` (`true`, `false`, or `null` to inherit) on `POST` and `PATCH /api/v1/feeds/{slug}`. In an aggregating feed, each link follows the override of the feed it belongs to.
- A feed served via Culvert retains its relay links, and the media address does not apply there.

#### The library

A profile's library is the set of shows that it follows. A follow belongs to one profile and has a route, which states how the app plays the show.

- `direct`: the app plays the publisher's audio. The server lists the episodes and does not download or process them.
- `minuspod`: the app plays the episodes that the server processes and serves.

The profiles of a server share one feed record for each show. Unfollowing removes the follow of that profile only. The feed, its episodes, and its mode remain on the server after the last profile unfollows. A device changes only the follows of its own profile.

- `GET /api/v1/client/library` lists the followed shows, oldest follow first, as library shows. A library show has `showKey`, `slug`, `title`, `route`, `feedMode`, `following`, and `feedUrl`, the keyed MinusPod address, which is `null` for a direct feed. It also has `publisherFeedUrl`, `streaming`, `autoProcess`, `private`, and the [Podcasting 2.0 fields](#podcasting-20-fields). `feedMode` is `standard`, `keep_content`, `skip_detection`, `passthrough`, `cue_only`, or `direct`.
- `PUT /api/v1/client/library/shows/{showKey}` follows a show. The body is optional and has `route` and `feedUrl`. With `feedUrl`, the server looks for a feed at that address. Without it, the server looks up `showKey` and returns 404 with `unknown_show` if it holds no such feed.
- A follow that the server cannot resolve by key requires `feedUrl`. The server fetches the address once, creates the feed as a direct feed, and starts loading its episodes in the background. The response is the library show, and its `showKey` is the server's key.
- Before the server creates a feed from a device's address, it compares the fetched feed's 10 latest episodes with the episodes of its existing feeds. If at least 3 distinct audio links are the same as those of one existing feed, no feed is created, and the profile follows that feed. A fetched feed with fewer than 3 distinct links joins only when every one matches. The query string is part of a link.
- A join changes nothing on the existing feed and counts against neither the daily limit nor the match allowance. If several feeds qualify, the server prefers a feed that an administrator added, then the oldest. A follow responds as it does for an address that resolves to that feed, a match result is `followed_existing`, and a feed preview reports `onServer` as `true`. Adding a feed in the web UI does not use this rule.
- Without `route`, an existing follow retains its route. A new follow of a direct feed is `direct`, and a new follow of any other feed is `minuspod`. A feed that the server adds is `direct`.
- `DELETE /api/v1/client/library/shows/{showKey}` unfollows. It returns 204 also when the profile did not follow the show, and 404 with `unknown_show` if no feed has the key.
- `POST /api/v1/client/library/shows/{showKey}/route` sets `route` on a followed show. It returns 400 for any other value and 404 if the profile does not follow the show.
- `GET /api/v1/client/feeds/{slug}` returns one feed as a library show. `following` is `false` and `route` is the feed's default if the profile does not follow it. An unknown slug returns 404 with `unknown_show`.
- `GET /api/v1/client/library/latest` returns the latest episodes of the followed shows, with the `limit` and `cursor` paging of the other episode lists.

A request for `minuspod` on a direct feed prompts the server to start processing it. The server does so only if a device may add a processed show, which is `deviceCanAddProcessedShow` in `GET/PUT /api/v1/settings/client` and is enabled by default.

- If the setting is enabled, the feed changes to the Standard mode with auto-process on. The episodes that it already lists and its history remain. The change applies to the feed, so it affects every profile that follows it.
- If the setting is disabled, the follow remains `direct`, and the response has `routeRefused: true`. The field is present only when the server rejected the route.
- A new feed that a device adds with `route` set to `minuspod` is created in the Standard mode with auto-process on. With the setting disabled, it is created as a direct feed and the response has `routeRefused: true`.
- A request for `direct` on a feed that is already processed changes only the follow. The feed retains its mode.

`POST /api/v1/client/library/match` follows the shows of an app's local library, typically at the first pairing. It accepts up to 500 entries, and a larger library is sent in several requests.

- Each entry has `feedUrl` and an optional `showKey`, which the response returns as `clientShowKey`. A request with no `shows` list, or with more than 500 entries, returns 400.
- If the server holds a feed at the address, the profile follows it with no fetch. The route of an existing follow is retained. The route of a new follow is that feed's default.
- Otherwise, the server fetches the address under the [public-only rules](#feeds-that-a-device-adds) and adds a direct feed. A match never creates a processed feed.
- Up to 8 new addresses are fetched at a time. An address that takes more than 20 seconds, or that is not finished when the request reaches 60 seconds, fails with `timeout`.
- Two addresses that lead to one show end as one feed when one of them permanently redirects to the other. A GUID or a moved-feed notice does not join two feeds.

Each entry receives one result, in the order of the request. `result` is one of the values below, and a failure of one entry never changes the others.

| `result` | Meaning |
|---|---|
| `followed_existing` | The server held the feed, or the fetch led to a feed that it holds. `show` is the library show. |
| `added_direct` | The server added the feed as a direct feed and the profile follows it. `show` is the library show. |
| `failed` | The entry was not followed. `error` names the category, and the result has no `show`. |

`error` is one of `invalid_url`, `blocked_address`, `unreachable`, `timeout`, `not_a_feed`, `daily_limit`, or `internal_error`. An entry that is not an object with a `feedUrl` string returns `invalid_url`.

- `timeout`, `daily_limit`, and `internal_error` can succeed if the same entry is sent again later. The other categories require a different address.
- The response never states the fetched content or the address that the server reached, only the category.
- Each profile has a lifetime allowance of 500 new feeds that a match can add outside the [daily limit of new feeds](#the-daily-limit-of-new-feeds). When it is used, the new feeds of a match count against the daily limit, and an entry over the limit fails with `daily_limit`.
- Only a feed that the server did not already hold uses the allowance. Nothing resets it.
- One match of a profile runs at a time. A second match that arrives during the first returns 429 with `Retry-After` and `pollAfter`.

#### Show keys

Every feed and episode of the client API has a `showKey`. The key is a UUID that an app can compute itself, and the server's key is the one that counts. The response to a follow and each result of a match return it, and the app adopts it.

- A feed that an administrator added has the `podcast:guid` that its channel declares. Without a valid, non-nil declaration, its key is derived from the feed address. The derivation follows a permanent redirect or a moved-feed notice to the current address, lowercases the host, and drops a default port and a fragment.
- A feed that a device added always has the key derived from its own address, as the server received it. A `podcast:guid`, a redirect, or a moved-feed notice in that feed never changes the key, so a feed cannot claim the key of another show.
- A feed that is judged private is stored with no `podcast:guid`. Its key is derived from the stored address, and `publisherFeedUrl` is `null`.
- If several feeds share one key, a lookup by key returns the feed that the profile follows. Otherwise it returns a feed that an administrator added, and then the oldest.
- A follow of an address that permanently redirects to the address of an existing feed follows that feed.
- Two addresses of one show that devices added, with no permanent redirect between them, are two feeds with two keys. The server does not merge them.

`POST /api/v1/client/feeds/preview` and the charts return a `showKey` too. It is the key of the feed that the server holds at that address, or the key that a follow would give, and `null` for an address judged private.

#### Resolving references

`POST /api/v1/client/resolve` turns references from outside the library into episodes, for example an episode link that a listener opened in another app. It fetches nothing.

- `references` holds up to 500 entries. Each has a `feedUrl` or a `podcastGuid`, with an `itemGuid` or an `enclosureUrl`. More than 500 entries returns 400.
- A result is `found: true` with the episode and its `playback` object, or `found: false`. A result follows the order of the request.
- The show is found by the stored address first, then by the `podcastGuid`, then by the key derived from `feedUrl`. The episode is found by the item GUID, else by the enclosure address.

#### The daily limit of new feeds

A profile adds at most `newFeedsPerDay` feeds that the server did not hold each day. The limit is in `GET/PUT /api/v1/settings/client`, with a default of 50 and a range of 1 to 500. It is shown in Settings > Device management > Limits.

- A follow or a match entry counts if the server has to fetch an address that no feed holds. A follow of a feed that the server already holds never counts.
- The count is taken before the fetch. An address that cannot be fetched, or that turns out to belong to an existing feed, gives the count back.
- A follow over the limit returns 429 with `code` `daily_feed_limit`, `resetAt` in milliseconds, `Retry-After`, and `pollAfter`. The message states that the daily limit of new feeds is reached. The server fetches nothing.
- The day starts and ends at midnight in the server's time zone, as for the [daily request limit](#requesting-processing). A match entry over the limit fails with `daily_limit`, not a 429.
- A match first uses the profile's lifetime allowance of 500 new feeds, which does not count toward the daily limit. When the allowance is used, a match counts like a follow. Nothing resets the allowance.
- An administrator cannot reset this count. It is independent of the count of processing requests.

#### Feeds that a device adds

A feed that a paired device adds is marked as added by a device, and the server fetches it under stricter rules than a feed that an administrator adds.

- The server fetches only public addresses. An address on a loopback, private, or link-local range, a name that resolves to one, and a redirect that leads to one are rejected on every fetch. This includes the feed refresh, the scheduled refresh, audio requests, and the redirect of a direct feed's audio.
- The rules apply even if `MINUSPOD_ALLOW_PRIVATE_FEED_HOSTS` or `MINUSPOD_PRIVATE_FEED_HOSTS` allows the address for an administrator's feeds.
- The mark remains on the feed until an administrator changes its address in the web UI or with `PATCH /api/v1/feeds/{slug}` and `sourceUrl`. The server then fetches the new address under the operator's rules.
- An address over 2048 characters is rejected with `invalid_url`. A rejected address returns only a fixed category and message.
- The server sends the Feed Added webhook event for a feed that a device adds, and it loads the episodes in the background.
- The publisher's feed address is returned as `publisherFeedUrl` only when the server judges it public. For example, a token or key in the address, a private host, a non-default port, or an `itunes:block` tag marks it private.

#### Discovery

The discovery routes find shows and episodes. Each route below is in the search group, except the share route, which is in the library group.

- `GET /api/v1/client/podcast-search?q=` searches the configured directory. The response is that of `GET /api/v1/podcast-search`.
- `GET /api/v1/client/podcast-search/top` returns the chart of the configured provider. `category` is an iTunes genre ID, or a PodcastIndex category name of up to 40 letters, digits, spaces, underscores, ampersands, and hyphens. `country` is two letters and applies to iTunes, with `us` by default. `limit` is 1 to 100, with a default of 50.
- A category that the configured provider has no chart for returns 400. A PodcastIndex chart without saved credentials returns 503. A provider failure returns 502 with a fixed message.
- `GET /api/v1/client/youtube/search?q=` searches YouTube playlists and channels. `enabled` is `false` if YouTube feeds are disabled.
- `POST /api/v1/client/feeds/preview` takes `sourceUrl` and returns a `ShowPreview`: `title`, `feedUrl`, `author`, `description`, `artworkUrl`, `showKey`, `onServer`, and up to 20 recent episodes with `episodeId`, `title`, `publishedAt`, and `durationSeconds`. It stores nothing and processes nothing.
- A preview scans the first 500 entries for the 20 latest with audio. It accepts a body of up to 5 MiB, follows at most 5 redirects, and stops after 20 seconds. It uses the public-only rules and has no effect on the failure tracking of the host. A failure returns 400 with a fixed message.
- `GET /api/v1/client/search?q=&limit=` searches the titles, descriptions, and transcripts of the followed shows. A hit has `type`, `episode`, and `snippet`. A `transcript` hit has `positionSeconds` and `mediaVersion`.
- `positionSeconds` is the start of the first transcript segment that matches, in seconds on the cut that `mediaVersion` names. A hit has neither field if the transcript has no timing or no segment matches. An episode with no cut has `positionSeconds` on the original audio and no `mediaVersion`.
- Search treats the query as text. Operators and quotes do not widen it, and they never cause an error. The positions of at most 10 transcript hits are read for each request.
- `GET /api/v1/client/people/episodes?name=` or `?href=` returns episodes of the followed shows with a matching `podcast:person`. The name matches exactly, ignoring case, and the address matches exactly. The server maintains no index of people and reads at most 500 episodes with a person tag for each request. A page can therefore hold fewer than `limit` episodes and still have a `nextCursor`.
- `GET /api/v1/client/feeds/{slug}/episodes/{episode_id}/share` returns `url`, the publisher's page for the episode, and `showUrl`, the publisher's page for the show. Both are `null` if the feed's address is not judged public. Each is also `null` if the publisher gave no link. A link is never returned if it is an address of this server or the media address, has a key, or is shaped like a private link.

#### Podcasting 2.0 fields

Library shows return the channel's `persons`, `podroll`, and `funding`. Episodes return `persons` from the item. The fields use the names of the Podcasting 2.0 tags and are cleaned again when they are returned.

- A person has `name`, `role`, `group`, `img`, and `href`. A show returns at most 50 people and 50 `podroll` entries, and an episode returns at most 50 people.
- A `podroll` entry has `feedGuid` or `feedUrl`. A `funding` entry has `url` and `text`, and a show returns at most 20.
- An address that is not HTTP or HTTPS is returned as `null`. Markup in a value is never expanded.

#### Rate limits of the client path

A limit on the client path is counted per device, by device token. The devices of one household share an address, and a reverse proxy may hide the real one. Each device has a separate allowance for each group, so a burst of status requests does not block a sync.

| Group | Routes | Limit per device per minute |
|---|---|---|
| Status | The playback answer, `POST /client/episodes/prepare`, the change feed | 60 |
| Sync | `POST /client/listening/sync`, `GET /client/listening/up-next` | 120 |
| Search | The discovery and search routes. See [Discovery](#discovery). | 30 |
| Feedback | The cut feedback routes, not built yet | 30 |
| Library | The episode list of a show, the library routes, `POST /client/resolve`, `GET /client/feeds/{slug}`, and the share route | 60 |

- The ping and the pairing claim have no token. They are counted per IP address: the claim at 10 per minute, and the ping at the default of 200 per minute. The other client routes without a group use that default per IP address.
- A 429 includes the `Retry-After` header and `pollAfter` in the body, both in seconds. An app reads either one.
- A 429 never counts toward the lockout.
- Polling sooner than `pollAfter` has no separate clock. Only the status group's limit of 60 per minute limits it.
- Counters are kept in each worker process unless `RATE_LIMIT_STORAGE_URI` points to a shared store, so the effective limit can be higher with several workers.

#### Admin additions for the client API

- Each profile in `GET /api/v1/profiles` has `requestsToday`, the counted requests since midnight or the last reset.
- `POST /api/v1/profiles/{profileId}/requests/reset` sets `requestsToday` back to 0 and returns the profile, or 404.
- `GET/PUT /api/v1/settings/client` has two more limits: `requestsPerDay` and `latestPerRequest`. It also has `retentionProtectInUse` (default on) and `retentionProtectDays` (default 30, 1 to 365) for [Retention and episodes in use](#retention-and-episodes-in-use).
- `GET /api/v1/settings/media-address`, `PUT /api/v1/settings/media-address`, and `POST /api/v1/settings/media-address/test` manage the media address. They are listed with the other settings routes.
- Feeds have `mediaAddressOverride`, and episode detail and list rows have `mediaVersion`.
- `GET/PUT /api/v1/settings/client` also has `newFeedsPerDay` (default 50, 1 to 500), the daily limit of [new feeds](#the-daily-limit-of-new-feeds) for each profile.
- `processingMode` accepts `direct` on `POST /api/v1/feeds` and `PATCH /api/v1/feeds/{slug}`. Only a subscribed feed with an upstream RSS address can be direct, and any other feed returns 400. A direct feed lists episodes and never downloads or processes audio.
- Each feed in `GET /api/v1/feeds` and `GET /api/v1/feeds/{slug}` has `directModeAllowed`. It is `true` for a subscribed feed with publisher audio and `false` for a local, Recents, or YouTube feed.
- On a direct feed, each action that would process audio returns 409 and queues nothing. These are reprocess, full reprocess, re-detect, recut, streaming reprocess, reprocess all, retry ad detection, re-render segments, the bulk `process` and `reprocess` actions, and setting pass-through for an episode. Deleting episodes and clearing pass-through remain available.
- Feed objects have `followerCount`, the number of profiles that follow the feed, which is 0 for a feed that nobody follows. `GET /api/v1/feeds?followers=none` returns only the feeds that nobody follows, and any other value returns 400. The filter works with `sortBy`, `limit`, and `page`.
- A feed that a device added retains the [public-only fetch rules](#feeds-that-a-device-adds) until `PATCH /api/v1/feeds/{slug}` changes its `sourceUrl`. A configuration import never lifts them.
- Rows of `GET /api/v1/history/downloads` have `device` (`id`, `name`, and `profileUsername`) when a device feed key made the download, and `null` otherwise. Such a row has no subscriber key.

#### Retention and episodes in use

The retention cleanup skips the processed audio of an episode that a profile uses, unless `retentionProtectInUse` is off.

- An episode is in use in three cases:
  - It is in any profile's Up Next.
  - A profile has partly played it and changed the position within the last `retentionProtectDays` days.
  - A profile requested it, and it is still queued or running.
- The rule applies to processed audio. It does not apply to the sweep that removes retained originals.
- An episode that retention does remove reports `audio_removed` and sends an `audio_removed` event. A copy on a device still plays.

### Public feed-domain routes

A handful of routes live on the feed domain itself, outside `/api/v1`, and are not part of the OpenAPI spec. They are the served RSS feed at `/{slug}`, episode audio at `/episodes/{slug}/{episodeId}.mp3`, transcripts and chapters (`.vtt`, `/chapters.json`), feed cover art at `/{slug}/cover-minuspod.jpg`, and:

- `GET /episodes/{slug}/{episodeId}/artwork` - Serve a cached per-episode cover. Sends an `ETag` and `Cache-Control: no-cache`. This is the URL a local feed's per-item `<itunes:image>` points at.
  - Local-feed episodes get one whenever an upload, import, or embedded-artwork extraction cached one. It never fetches on demand: 404 if nothing is cached.
- `GET /episodes/{slug}/{episodeId}/chapter-images/{filename}` - Serve an extracted embedded chapter image (JPEG or PNG) from local storage with no remote fetch. HEAD works as well. With authenticated feeds, it requires a valid global or scoped subscriber key as `key`, and the served chapters JSON adds it to local image URLs. Unlike the other routes here, it is listed in `openapi.yaml`, as `/api/v1/episodes/{slug}/{episode_id}/chapter-images/{filename}`.

A request that arrives via Culvert receives the same documents with every link to this instance rewritten to the remote form. The Culvert base replaces the local base, and each show slug becomes its 16-character hash. This covers the RSS feed (enclosures, covers, transcript, chapters, and episode artwork links) and `chapters.json` chapter images. The cached feed is not changed, and the local response is unchanged. Responses served via Culvert have their own `ETag`, so a shared cache never confuses them with the local copy. Links to the admin UI, such as the review links some feeds put in episode notes, remain local.

All of these are gated by the feed auth key the same way as the RSS feed when Authenticated feeds is enabled; see [Security > Authenticated feeds](security-and-storage.md#authenticated-feeds-optional).

GET and HEAD enforce the same feed key on every public route. A HEAD request for unprocessed subscribed audio proxies the upstream headers and never starts processing. Local audio responds from the retained original.

### Streaming JIT routes

Two routes under `/api/v1` serve the streaming JIT; either the global `streamJitEnabled` setting or a feed's `streamJitOverride` enables them as long as `streamSlots` is above 0. See [How it works > Streaming JIT](how-it-works.md#streaming-jit).

- `GET /api/v1/streaming/streams` - List the active, finished, and failed streaming runs: slug, episode, state (`fetching`, `streaming`, `waiting`, `paused`, `done`, `error`, `cancelled`), durations, ad counts, and when it ended. It returns an empty list, not an error, when streaming is unusable (neither `streamJitEnabled` nor any feed's `streamJitOverride` is enabled, or `streamSlots` is 0). The unfiltered list contains the 100 most recently updated runs; the `slug` and `episodeId` query parameters narrow it, and with both, only that one run is read. This is the Queue page's Streaming tab.
- `GET /api/v1/streaming/{slug}/{episodeId}/audio` - Serve the streamed cut. When the run processes, the response remains open and grows with each finished chunk (no Content-Length). A closed range `bytes=N-M` is served from byte N. An open-ended `bytes=N-` with N above 0 receives a 206 against the run's declared final size, or a 416 at or past it. With no size stored, it receives a 200 from the first byte. A run that fails ends the response; the episode goes to the normal queue. With `streamFollowupEnabled` disabled, or `streamFollowupOverride` false on the feed, no normal run follows a finished stream, and this route continues to serve the preview. A failed stream still receives one.

The reprocess endpoint's `mode` accepts `streaming` to start a stream via the API. It returns 409 with the reason when streaming is disabled for the episode, processing is paused, or no stream slot is free, and queues nothing. Streams run in their own lane. `streamSlots` (0 to 8, default 1, `STREAM_SLOTS`) sets how many run at once, and 0 disables streaming. Read it with `GET /api/v1/settings` and save it with `PUT /api/v1/settings/ad-detection`. The processing schedule does not hold them (a pause does). A request that finds no free slot receives the normal 503, and the episode queues as usual. An episode queued for a stream that can no longer run (no slot, or streaming disabled for it) returns to the normal queue. A reader waiting on it is closed. `streamFollowupEnabled` (default true, `STREAM_FOLLOWUP_ENABLED`) sets whether a normal run follows a finished stream, and a feed can override it with `streamFollowupOverride`. It is read and saved via the same two routes as `streamSlots`.

When a stream ends, the episode has status `streamed` (a stream that served nothing returns to its earlier status). The preview file is served from the usual enclosure URL until a queued, ordinary processing run publishes the real file and the status becomes `processed`. A stream that ended in error or was canceled is not served, and the request receives the same response as with streaming disabled. A failed run returns it to `streamed` with the error and retry count as normal failure records. Episode detail includes `streamPreview` (`state`, `adMarkers`, `adsRemoved`, `adsSeconds`, `endedAt`) when the episode has a stream and is not processed, and null otherwise. Nothing from a stream is held for review or learned from, and `POST /api/v1/episodes/{slug}/{episodeId}/corrections` and its DELETE return 409 when the status is `streamed`.

A reverse proxy in front of the server requires its read and idle timeouts raised above the streaming duration, or disabled for these responses. The stream route remains open between chunks, and a proxy that times out an idle response cuts the stream off. On nginx, that is `proxy_read_timeout` (and `proxy_send_timeout`); see [Configuration](configuration.md#streaming-jit).

## Notifications

MinusPod notifies you when episodes complete or permanently fail and when a rate-limit hold or an unreachable endpoint parks the queue. It also notifies you when the LLM provider rejects requests (bad credentials, exhausted spend limits, oversized requests). Webhooks (HTTP POST to any endpoint) and native email via your own SMTP server share the same events. Configure them under Settings > Data and security > Notifications (**Email** and **Webhooks**), or via the REST API.

Every payload includes `timestamp` (UTC, `Z`-suffixed) and `timestamp_local` (the same instant in the configured `notification_timezone`, with a UTC offset).

- `notification_timezone` is an IANA zone name (default `UTC`, or the container's `TZ` env var when it names a valid zone). Get or set it at `GET`/`PUT /api/v1/settings/notifications/timezone`.
- Email shows `timestamp_local` in the Timestamp row, falling back to `timestamp` when the zone is UTC.

## Webhooks

Webhooks fire an HTTP POST to configured URLs. A custom Jinja2 payload template matches the receiver's format.

### Events

| Event | Fires when |
|---|---|
| `Episode Processed` | Episode finishes processing |
| `Episode Awaiting Approval` | Episode finishes processing but is held out of the served feed until approved (Require manual approval). On a feed that requires approval, `Episode Awaiting Approval` fires when processing finishes and `Episode Processed` fires when the episode is approved, so `Episode Processed` always means the episode is now served. Same payload as `Episode Processed` |
| `Episode Pending Review` | Episode finishes processing with one or more detections held for review. Fires alongside `Episode Processed` or `Episode Awaiting Approval`. The episode is served with the held detections left in until they are approved or rejected, unless it is also awaiting approval. Same payload as `Episode Processed`; `ads_held` contains the count |
| `Episode Failed` | Episode reaches permanently failed status |
| `Auth Failure` | LLM provider rejects the API key as invalid or expired (401 or 403 without billing markers; rate-limited to one per 5 minutes) |
| `Limit Exceeded` | LLM provider rejects a request because a spend or usage limit is exhausted. Examples are a monthly key limit (OpenRouter 403), out of credits (402, Anthropic low balance), or OpenAI `insufficient_quota` (rate-limited to one per 5 minutes). The key is valid; add credits or increase the limit, then reprocess the episode (it is marked permanently failed rather than retried). |
| `Rate Limit Structural` | A single detection-window request exceeds the provider's per-minute token cap (rate-limited to one per 5 minutes). Retrying will not help; the operator needs to shrink the detection window or move to a higher tier. |
| `Feed Refresh Failed` | A feed's upstream RSS fetch fails 3 times in a row. One alert per feed per 5 minutes, with a shared burst cap so an outage that breaks every feed at once sends one alert rather than one per feed. |
| `Feed Refresh Recovered` | A feed that had raised `Feed Refresh Failed` refreshes successfully again. One per recovery. |
| `Feed Added` | A feed is added individually through the API or the UI. Imports fire `Feeds Imported` instead. The built-in recents and one-offs feeds never fire it. Email is off by default. |
| `Feed Updated` | A feed's title, description, or source URL changes through a feed edit. A settings-only edit and refresh bookkeeping do not fire it. `changed` lists what changed. Email is off by default. |
| `Feed Removed` | A feed is deleted. The event fires after the delete completes, not while the delete waits for uploads to finish. Email is off by default. |
| `Feeds Imported` | An OPML import or a configuration import creates at least one feed. One event per import, sent after the import commits. Feeds that a configuration import only updated are not listed. Email is off by default. |
| `Update Available` | The daily update check finds a newer release on the selected channel (`stable` or `edge`); fires once per version |
| `Cue Template Quiet` | An enabled audio cue template on a `cue_only` feed has matched before but has zero above-threshold matches across the feed's last 5 telemetry-recorded episodes. Rate-limited to one alert per template per 5 minutes. |
| `Queue Held` | A provider 429 with a reset time, or five consecutive 429s with no reset time, paused the queue (Queue Control > Rate-limit hold). One alert per pause; a later 429 that extends the pause is silent. |
| `Queue Resumed` | The rate-limit hold cleared and the queue is claiming work again. One alert per 5 minutes. |
| `Service Offline` | An episode deferred because the LLM or Whisper endpoint was unreachable (Offline queue). One alert per service per 5 minutes. |
| `Service Reachable` | The offline probe found a service back up and re-queued its deferred episodes. One alert per service per 5 minutes. |
| `Failover Triggered` | A target (`llm-a`, `llm-b`, or `transcriber`) switched to its failover configuration, automatically or by hand. Every state change sends an event. See [Failover](failover.md). |
| `Failover Cancelled` | A target switched back to its own configuration. Every state change sends an event. |

The **Test** button sends one sample payload per event the webhook is subscribed to, each shaped like that event's real payload (see Default payloads below) with `test: true` set. A webhook subscribed to three events receives three test deliveries. A custom payload template renders against each event's variable set (episode-shaped for `Episode Processed` and `Episode Failed`, provider-shaped for the alert events).

If a custom template cannot render for an event (for example, if it uses `episode.title`, which alert events do not have), MinusPod dispatches a default body. Network or endpoint errors may still prevent delivery.

- `text/*` content types receive a one-line summary, such as `MinusPod Auth Failure: anthropic claude-sonnet-4 - Invalid API key provided`.
- Any other content type receives the default JSON payload.

The Test result lists each event's `delivered` status and `templateFallback` flag, so a fallback remains visible when delivery fails.

### Template variables

Custom payload templates are Jinja2 strings rendered against these variables. For JSON payloads, interpolated string values are JSON-escaped automatically, so `"{{ episode.title }}"` is safe inside quotes; `{{ value | tojson }}` also works and is not escaped twice.

| Variable | Type | Description |
|---|---|---|
| `event` | string | `Episode Processed`, `Episode Awaiting Approval`, `Episode Pending Review`, `Episode Failed`, `Auth Failure`, `Limit Exceeded`, `Rate Limit Structural`, `Feed Refresh Failed`, `Feed Refresh Recovered`, `Feed Added`, `Feed Updated`, `Feed Removed`, `Feeds Imported`, `Update Available`, `Cue Template Quiet`, `Queue Held`, `Queue Resumed`, `Service Offline`, `Service Reachable`, `Failover Triggered`, or `Failover Cancelled` |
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
| `error_message` | string | Error details from the provider, with URL query strings, URL credentials, and feed keys removed |

**Feed Refresh Failed and Feed Refresh Recovered events use a different payload** (Recovered has no `error_message`; `failure_count` is the run length before recovery):

| Variable | Type | Description |
|---|---|---|
| `event` | string | `Feed Refresh Failed` or `Feed Refresh Recovered` |
| `timestamp` | string | ISO 8601 UTC timestamp |
| `timestamp_local` | string | ISO 8601 local timestamp with UTC offset, per the notification_timezone setting |
| `slug` | string | Feed slug |
| `podcast_name` | string | Podcast title (falls back to the slug) |
| `feed_url` | string | Upstream feed scheme and host only; path, query, and credentials are dropped |
| `error_message` | string | Error from the most recent fetch attempt |
| `failure_count` | int | Consecutive failed refreshes when the alert fired |

**Feed Added, Feed Updated, and Feed Removed events use a different payload:**

| Variable | Type | Description |
|---|---|---|
| `event` | string | `Feed Added`, `Feed Updated`, or `Feed Removed` |
| `timestamp` | string | ISO 8601 UTC timestamp |
| `timestamp_local` | string | ISO 8601 local timestamp with UTC offset, per the notification_timezone setting |
| `slug` | string | Feed slug |
| `podcast_name` | string | Podcast title (falls back to the slug) |
| `feed_type` | string | `subscribed`, `local`, or `youtube` |
| `feed_url` | string | Upstream source scheme and host only; path, query, and credentials are dropped. Empty for local feeds |
| `changed` | array | `Feed Updated` only. Any of `title`, `description`, and `source_url` |
| `previous_name` | string | `Feed Updated` only, and only when `title` changed. The name before the change |

**Feeds Imported events use a different payload:**

| Variable | Type | Description |
|---|---|---|
| `event` | string | `Feeds Imported` |
| `timestamp` | string | ISO 8601 UTC timestamp |
| `timestamp_local` | string | ISO 8601 local timestamp with UTC offset, per the notification_timezone setting |
| `source` | string | `opml` or `config` |
| `count` | int | Number of feeds the import created. Always the real total |
| `feeds` | array | Up to 500 objects with `slug`, `podcast_name`, `feed_type`, and `feed_url`. `feed_url` is the upstream scheme and host only, and is empty for local feeds |
| `truncated` | bool | `true` only when `feeds` was truncated at 500 entries |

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
| `requeued` | int | Deferred episodes the probe pass returned to the queue |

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

**Feed Updated:**

```json
{
  "event": "Feed Updated",
  "timestamp": "2026-04-12T00:15:42Z",
  "timestamp_local": "2026-04-12T00:15:42+00:00",
  "slug": "example-podcast",
  "podcast_name": "Example Podcast",
  "feed_type": "subscribed",
  "feed_url": "https://example.com",
  "changed": ["title"],
  "previous_name": "Old Example Podcast"
}
```

**Feeds Imported:**

```json
{
  "event": "Feeds Imported",
  "timestamp": "2026-04-12T00:15:42Z",
  "timestamp_local": "2026-04-12T00:15:42+00:00",
  "source": "opml",
  "count": 2,
  "feeds": [
    {"slug": "example-podcast", "podcast_name": "Example Podcast", "feed_type": "subscribed", "feed_url": "https://example.com"},
    {"slug": "other-podcast", "podcast_name": "Other Podcast", "feed_type": "subscribed", "feed_url": "https://example.com"}
  ]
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

Email goes through one SMTP configuration: SMTP host, port, security (None, STARTTLS, or SSL/TLS), optional username and password, a from address, and a comma-separated recipient list. The password is stored encrypted like provider API keys, so saving one requires `MINUSPOD_MASTER_PASSPHRASE` to be set.

Emails are HTML with the MinusPod logo embedded inline (no external image fetch) and a plain-text fallback part for text-only clients. Each event renders a subject like `[MinusPod] Episode Failed: My Show - Episode 42` with a short table of facts and, for alert events, the action to take.

- Alert events (`Auth Failure`, `Limit Exceeded`, `Rate Limit Structural`, `Queue Held`, `Queue Resumed`, `Service Offline`, `Service Reachable`) retain their 5-minute dedup window, shared with webhooks, so a burst of failures produces one email.
- `Failover Triggered` and `Failover Cancelled` are sent once per state change with no dedup window.
- The webhook Test button never emails. The email form has its own **Send test email** button that delivers a real message via the saved settings.

By default, the failure and alert events, including `Queue Held`, `Queue Resumed`, `Service Offline`, and `Service Reachable`, are checked, and `Episode Processed` is not, so a working setup remains quiet.

- SMTP sending runs with a 10-second timeout in a background thread. A down mail server never blocks or fails episode processing. A send failure logs the full traceback for SMTP troubleshooting.
- An `Episode Processed` email adds an "Ads held for review" or "Detections not cut" row, or both, when the run produced either.

### Example: Pushover

Pushover ingests webhooks natively with data extraction selectors, so MinusPod's default JSON payload works without a custom template.

1. Create a webhook at [pushover.net/dashboard](https://pushover.net/dashboard) and copy its URL.
2. In MinusPod, open Settings > Data and security > Notifications > **Webhooks**: paste the URL, select events, and leave the payload template blank.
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

1. Self-hosted or ntfy.sh: Set your topic name.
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

The template above renders only for the episode events. To receive alert events (Auth Failure, Queue Held, ...) on the same webhook, use a plain-text template instead:

- **URL:** `https://ntfy.sh/your-topic` (the topic is in the URL, so the template has no `topic` field)
- **Content type:** `text/plain` (ntfy shows the body as the message)

Episode failures put the error under `episode.error_message`, while alert events use top-level `error_message`. Use this template:

- **Payload template:**
  ```
  {{ event }}{% if episode is defined %}: {{ podcast.name }} - {{ episode.title }}{% endif %}{% if error_message is defined and error_message %} - {{ error_message }}{% elif episode is defined and episode.error_message is defined and episode.error_message %} - {{ episode.error_message }}{% endif %}
  ```

This renders for every event, for example, `Episode Processed: My Show - Episode 42` and `Auth Failure - Invalid API key provided`. Use **Test** to confirm that no subscribed event falls back.

> ntfy also supports header-based delivery (`X-Title`, `X-Message`, `X-Click` headers with a plain-text body); either approach works with MinusPod's template system.

### Request signing

If a webhook has a secret configured, MinusPod adds an `X-MinusPod-Signature: sha256=<hmac>` header to each POST, computed with HMAC-SHA256 over the request body.

---

[< Docs index](README.md) | [Project README](../README.md) | [Feature index](feature-index.md)
