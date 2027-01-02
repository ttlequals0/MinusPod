# Design specs

Design documents behind larger features. Each spec records the problem, the
decision, and the alternatives at the time it was written; the code and
CHANGELOG are authoritative for current behavior. Tests cite a spec by path
and heading anchor when a test exists to pin a decision made here.

| Spec | Topic | Shipped in |
|---|---|---|
| [2026-05-28 Editable export dialog](2026-05-28-editable-export-dialog-design.md) | Per-export sponsor, alias, and tag overrides in the community pattern export dialog | 2.4.4 |
| [2026-07-01 Cue play UX](2026-07-01-cue-play-ux-design.md) | Play-selection control, content-transition prompt fix, cue pairing parity, threshold suggestion | 2.31.0 |
| [2026-07-08 Ad splice detection](2026-07-08-ad-splice-detection.md) | End-of-episode ad fixes, audio splice-evidence signals, cross-fetch differential | 2.40.x |
| [2026-07-10 Cross-episode scan UI](2026-07-10-cross-episode-scan-ui-design.md) | Play buttons and per-episode match breakdown in the cue scan | 2.42.0 |
| [2026-07-11 Cue feedback tuning](2026-07-11-cue-feedback-tuning-design.md) | Candidate dismissals and verdict-fed threshold suggestion | 2.44.0 |
| [2026-07-12 Ad Review tab](2026-07-12-ad-review-tab-design.md) | Cross-podcast review queue for held and rejected detections | 2.48.0 |
| [2026-07-22 Release process](2026-07-22-release-process-design.md) | Stable channel, GitHub Releases, in-app update checks | 2.73.0 |
| [2026-07-23 Detection tuning](2026-07-23-detection-tuning-design.md) | Pass-2 misses, scoped rejections, sponsor label hygiene | 2.76.0 |
| [2026-07-23 Podping listener](2026-07-23-podping-listener-design.md) | Optional Hive podping subscription as a refresh accelerator | 2.77.0 |
| [2026-07-24 Segment categories](2026-07-24-segment-categories-design.md) | Typed segments with a per-category remove, beep, or keep action | 2.78.0 |
| [2026-07-29 Detected Ads and split](2026-07-29-detected-ads-split-chapters-design.md) | Detected Ads tab, category filters, marker split, chapter density, bug fixes | 2.82.0 |
| [2026-09-06 Parallel Whisper](2026-09-06-parallel-whisper-design.md) | Concurrent episodes and requests against a remote Whisper backend | 2.96.2 |
| [2026-09-06 Recents feed](2026-09-06-recents-feed-design.md) | Opt-in combined feed of every processed episode | 2.96.1 |
| [2026-09-08 Ad chapters](2026-09-08-ad-chapters-design.md) | Publishing kept segments as Podcasting 2.0 chapters | 2.96.8 |
| [2026-10-11 Parakeet backend](2026-10-11-parakeet-backend-design.md) | In-process Parakeet transcription backend | 2.100.0 |
| [2026-10-12 Processing split](2026-10-12-processing-split-design.md) | Splitting `main_app/processing.py` into pipeline stage modules | 2.100.11 |
| [2026-10-14 Download history](2026-10-14-download-history-design.md) | Download recording, geo lookup, retention, row actions, subscriber feed management | Shipped in 2.100.13 |
| [2026-10-14 Detection and search fixes](2026-10-14-detection-and-search-fixes-design.md) | LLM window cap, reviewer clamp and proposals, addressing-mode telemetry, search index, preparing stage | Shipped in 2.100.13 |
| [2026-10-26 Prompt cache stats](2026-10-26-prompt-cache-stats-design.md) | Cache read and write tokens, hit rate on the Stats page, cached-input pricing for OpenAI-compatible and OpenRouter rows | 2.100.23 |
| [2026-11-10 Running without an LLM](2026-11-10-llm-optional-design.md) | `none` LLM provider, model-free Standard runs, disabled model settings in the UI, fingerprint on manual "Add ad" | Not shipped yet |
| [2026-11-11 Audio fingerprints](2026-11-11-audio-fingerprint-design.md) | Measured fingerprint matching with evidence gates, pattern scope, when a fingerprint is created, per-pattern audio controls and match history, settings, Stats section | Not shipped yet |
| [2026-11-11 Cached waveform peaks](2026-11-11-waveform-peaks-cache-design.md) | Peaks file alongside the retained original, filled during processing or on first open, waveforms for episodes over 4 hours | Not shipped yet |
| [2026-11-11 Session settings and "Remember me"](2026-11-11-session-settings-design.md) | Session length settings in the UI and API, per-device "Remember me", Compose pass-through | Not shipped yet |
| [2026-11-12 Processing order for queued episodes](2026-11-12-queue-order-design.md) | Global and per-feed order for queued episodes: as queued, oldest first, or newest first | Not shipped yet |
| [2026-11-11 Logging and database fixes](2026-11-11-logging-and-database-fixes-design.md) | Credential redaction in logs, chapter and transcript fetch retry, WAL size limit, Recents query, JSON gunicorn lines, quieter recurring lines, Parakeet model load without a network check | Not shipped yet |
| [2026-12-09 gPodder sync](2026-12-09-gpodder-sync-design.md) | One-way push of served feed URLs to a gPodder server, reconcile against a pushed-state table, change counter and settle time, settings, API | Built in 2.104.15 |
| [2026-12-09 Transcription helper](2026-12-09-transcription-helper-design.md) | Local transcription models in a separate helper process: no worker stall on load, VRAM released by process exit, cancel between Parakeet windows | Built in 2.104.16 |
| [2026-12-21 Reviewer audio clips](2026-12-21-reviewer-audio-clips-design.md) | Optional audio clip on reviewer requests, probed model capability, text-only fallback, settings, API | Not shipped yet |
| [2026-12-21 Mac update notice](2026-12-21-mac-update-notice-design.md) | Mac app menu item, notification, and banner link for a new release with its DMG, quit confirmation while episodes process | Shipped in 2.105.6 |
| [2026-12-31 Client API](2026-12-31-client-api-design.md) | Client API at /api/v1/client: profiles, device tokens, pairing, listening sync per profile, the playback answer, the library, statistics, cut feedback, import, the change feed, a gPodder server | Not shipped yet |
| [2027-01-01 Object storage](2027-01-01-object-storage-design.md) | Published episodes in an S3-compatible bucket: upload sets, public links, recuts and cleanup, backfill, settings, API | Not shipped yet |
| [2027-01-01 Media address](2027-01-01-media-address-design.md) | Optional media base URL for enclosure, transcript, chapter, and cover links, per-feed override, a switch for feed keys, precedence with object storage | Not shipped yet |
