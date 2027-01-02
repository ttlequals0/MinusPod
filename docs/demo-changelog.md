# Demo changelog

This file tracks the hosted demo and its tooling, which are separate from the self-hosted app.

## [Unreleased]

### Added

- The demo responds to `/settings/culvert` with Culvert disabled when a snapshot has no recording. The Culvert section shows that Culvert is not available in the demo, its controls are disabled, and its writes return 403 like every other settings write.
- The demo responds to `/settings/gpodder` with the sync off state when a snapshot has no recording, and its writes return 403 like every other settings write.
- The demo export allowlist empties the new `gpodder_pushed` table and excludes the `gpodder_*` settings, so the demo shows gPodder sync disabled.
- The demo export allowlist empties the new `community_sponsors` table (the cached AdSieve sponsor list), so the demo shows its sync off state.
- The crawl visits `/patterns?tab=sponsors&source=adsieve`. The Sponsors tab requests the AdSieve sponsor list (`/community-patterns/network-sponsors`) only under that filter, and the coverage check would otherwise flag the route. The demo responds to that route and `/community-patterns/network-stats` with the sync off state when a snapshot has no recording. The AdSieve option and the Network group therefore show an explanation and no error.
- The demo export allowlist includes the `vad_gap_cut_speechless_adjacent` setting, alongside the other VAD gap settings.
- The demo export allowlist includes the `youtube_ceiling_llm_fallback` setting, alongside `youtube_llm_fallback`.
- The demo export allowlist includes the `reasoning_fallback_level` setting, alongside the other ad-detection tunables.
- The demo export allowlist includes the `audio_cue_block_reach_seconds` setting, alongside the other audio cue tunables.
- The demo export allowlist includes the `allow_public_processing` setting, alongside `artwork_watermark_enabled`.
- The demo responds to the new pattern audio routes (`/patterns/{id}/audio` and `/patterns/{id}/audio/matches`) and `/stats/audio-matching`, so the Audio section, Recent matches, and the Audio matching stats tiles render in the hosted demo. A route with no recorded fixture returns empty data. Audio playback is disabled in the demo.
- The demo export allowlist excludes the `reviewer_audio_enabled` and `reviewer_audio_padding_seconds` settings, so the demo starts with reviewer audio disabled at the registry defaults.
- The demo responds to `/stats/adsieve` with the not-chosen state, so the Stats page AdSieve section renders its explanation.
- The demo export allowlist excludes the two daily limit reset timezone settings, alongside the other provider rate limit settings.
- The demo export allowlist excludes the `youtube_early_pattern_pass` setting, alongside `youtube_sb_recheck_enabled`.

### Changed

- The crawl now visits every Settings category. The category buttons are not tabs, and four of the five panels are hidden, so the crawl never opened the Device Management section. `/profiles`, `/profiles/{id}/devices`, and `/settings/client` were uncovered. The demo shows the one `owner` profile with no devices and the default client settings, since the export empties the client tables and excludes the `client_*` settings. Startup recreates the `owner` profile.
- The coverage check allows `/settings/gpodder/devices`, which Settings requests only on Refresh list with sync configured. The demo responds to it with an empty device list.
- The coverage check allows `/community-patterns/network-stats`. The Stats page mounts the Network group only when AdSieve is enabled, and the demo reports AdSieve as not chosen, so the crawl never requests it.
- The crawl no longer requests `/feeds/{slug}/tags`, because the route is gone. The two crawl tests that used it as their example path now use `/feeds/{slug}/ad-distribution`.
- The snapshot export excludes the AdSieve consent, instance ID, server URL, sync schedule, cursor, language, reachability, contract, and rate limit hold settings. The demo therefore starts with registry defaults and no AdSieve state.
- The snapshot export empties the new `community_outbox` table, which contains queued AdSieve votes and submissions.
- The demo status stub reports `patternServer: null`, so the demo shows no AdSieve row in System health and no rate limit message. The consent prompt never shows in the demo.
- The coverage check allows `/community-patterns/outbox`, which the export dialog polls only after a submission. It also allows `/settings/community-sync/instance-id`, which Settings reads only when Show is pressed on an instance ID. The new write routes (`/community-patterns/sync`, `/community-patterns/submit`, `/community-patterns/all`, `/patterns/{id}/vote`, and `PUT /settings/community-sync`) fall under the demo's refusal of every write, so none reaches the server.
- The snapshot export forces `community_patterns_matching_enabled` to `true` and empties the new `community_pattern_snapshots` table.
- The crawl clicks only disclosures that are visible. Hidden duplicates (the Stats usage table and its phone card list both render) each cost a click timeout, which pushed the fixture check past its 45-minute limit. Each route now has a 2-minute budget and the entire crawl 32 minutes, and the crawl logs the time of every route.
- The crawl opens the ad review editor from the episode tab that shows it. Inactive episode tabs remain mounted but hidden, so the old first-match click timed out on a hidden button and failed the episode routes.
- The coverage check allows `/auth/tokens`, which the Settings page requests only when a password is set and the demo has none.
- The coverage check allows `/setup/state`, which Settings requests only when a password is set and the demo has none. It also allows `/setup/encryption-key`, which Settings requests only when Show encryption key is pressed. The demo build never requests the setup state, so Security shows no key row or reminder, and the demo responds to the key route with 403.
- The snapshot export empties the new `api_tokens` table, so no API token hash reaches the demo database.
- The demo's Needs review filter and count cover only held detections, matching the app. Uncut detections are under Not cut.
- The snapshot export also empties `episode_detection_markers`, the per-episode marker cache behind the Detected ads and Ad review lists.
- The fixture exporter records pattern-audio metadata and paginated match history from the snapshot. Playback remains unavailable because the demo exports no audio files.
- Match-history notices in the demo explain that its history does not update.
- The snapshot export retains the new `pattern_catalog_version` table, a single counter row with no instance data.
- The snapshot export empties the new `audio_fingerprint_matches` match-history table and clears the source feed and episode columns of `audio_fingerprints`.
- The snapshot export retains the five audio fingerprinting settings (`fingerprint_enabled`, `fingerprint_match_strictness`, `fingerprint_min_coverage`, `fingerprint_gap_tolerance_s`, and `fingerprint_min_ad_length_s`) and the new `queue_order`, `session_lifetime_hours`, and `session_remember_days` settings in the demo database.
- The snapshot export empties the `deferred_upgrade_steps` table, which the app refills on the next start.
- The snapshot export retains the new `episode_marker_refs` table, which the app derives from episode markers, and drops its rows for episodes that the snapshot removes. Emptying it would leave the marker index empty, because the upgrade step that fills it is recorded as done.
- The snapshot export drops `llm_pre_none_identity`, the setting that remembers a model identity from before the LLM provider was set to None.
- The snapshot export retains the new `ad_scope_networks`, `ad_scope_platforms`, and `ad_scope_version` tables, which contain the built-in network and ad platform lists and no instance data.
- The snapshot export retains the new `sponsor_cleanup_suggestions` table in full, including the model's reason text, the same way it retains `pattern_cleanup_suggestions`. The table has no feed or episode reference, so the feed window does not trim it, and the leak check covers it like the other kept tables.

## [2.101.34] - 2026-11-09

### Added

- The demo crawl records `/settings/processing-schedule`, and the demo status handler reports the schedule as disabled.

### Changed

- The snapshot export empties `episode_feed_details`, a cache table that the app refills on first read.
- The snapshot export also empties `episode_snap_stats`, the per-episode cache behind the addressing snap distance.

## [2.101.31] - 2026-11-08

### Changed

- The demo fixture check skips when its inputs (app source, demo tooling, snapshot, and site pipeline) match a previous green run. It now also runs for backend changes outside the API package.

### Fixed

- Crawled fixtures rewrite container paths such as `/app/data` to `/demo`, so the leak check passes on the backup settings response.
- The demo peaks handler returns 404 when a recorded waveform has no usable resolution.
- The beacon token is read from the snippet's `token` value, so another 32-character hex string earlier in the snippet is no longer picked up.
- `record_feeds.py` checks every scrubbed feed for leaks before writing any file, and leak reports from the demo scripts are redacted when they run under GitHub Actions.

## [2.101.30] - 2026-11-08

### Fixed

- The demo peaks handler returns 400 when `start` or `end` is not a number.
- Artwork staging skips macOS `._*` metadata files, which broke the demo fixture check. The snapshot recipe now sets `COPYFILE_DISABLE=1` so `tar` omits them from the archives.

## [2.101.28] - 2026-11-07

### Added

- Pushes to `main` notify the site repo. A new workflow sends `docs-updated` when docs, benchmarks, the README, theme tokens, or logos change, and `demo-updated` when the frontend, backend, `openapi.yaml`, or the demo tooling change. The docs site and the hosted demo rebuild from those events.
- Pull requests that touch the API client, the database layer, the API, or the demo tooling build the CPU image and run the demo fixture pipeline against it. The check fails on a broken migration, a page error, a 5xx or 429 response, a leak, or missing coverage.

### Fixed

- Demo build: the waveform editor loads again. The live recorder stores one whole-episode peaks fixture per episode, and the demo slices it to the zoom window that the editor requests. Before, every window received a 404.
- Demo build: model dropdowns list every provider's models in every slot. The live instance lists models only for slots that contain a key, so the recorder now takes the union across slots per provider.
- Demo build: the API explorer is readable on dark themes. Its panel remains white with dark text.
- The demo crawl and HAR converter no longer retain 429 responses. The crawl exits 1 on a throttled response, and the converter skips and counts them, so a throttled run never produces fixtures.
- The demo crawl dismisses the What's new dialog, so clicks reach the page and the ad editor opens. The crawl no longer stalls for 30 seconds on the ad editor button. It also skips menu triggers when expanding sections.
- The demo leak check no longer fires on key prefixes inside words (such as `sk-` in a URL slug containing "disk-"). The Anthropic, OpenRouter, and JWT patterns now require a non-alphanumeric character before the prefix, as the OpenAI pattern did.
- The demo build accepts a pasted Cloudflare Web Analytics snippet as well as a bare token for `VITE_CF_BEACON_TOKEN`.
- The demo artwork staging skips a file it cannot decode and names it in the log, rather than failing the entire build on a single bad download.
- The snapshot includes each feed's rendered RSS (`rss.tar`, recorded by `scripts/demo/record_feeds.py`) as the demo app's RSS cache. Without it, the app, which has no network in the demo pipeline, returns 503 for every feed.

## [2.101.27] - 2026-11-07

### Added

- Demo mode build. `VITE_DEMO=1` (or `npm run build:demo`) builds the frontend as a read-only hosted demo. The UI runs against recorded API fixtures served by a service worker. Writes return 403 with a visible notice. Requests for data that the snapshot does not contain say so rather than responding with something else. Audio playback is disabled with an explanation. Artwork is bundled, podcast search calls iTunes directly, and an in-app API explorer replaces the backend docs page. Normal builds are unchanged.
- Demo snapshot and crawl tooling under `scripts/demo/`. A scrubbed copy of a live database is served by a local backend. A Playwright crawl records every UI route into the fixtures the demo build replays. A GET-only recorder adds provider settings, peaks, and artwork from the live instance. A leak check scans the output for hostnames, IPs, and feed keys before it is published.
