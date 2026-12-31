# MinusPod Documentation

Start with the [project README](../README.md) for a quick install, then use these pages for details.

## Contents

- [Installation](installation.md) - requirements, Whisper and Parakeet sizing, resource measurement, quick start, CPU-only image, Intel hybrid CPU tuning
- [Docker Desktop on Windows and macOS](docker-desktop.md) - step-by-step setup with the CPU image, phone access, updates, optional NVIDIA GPU
- [MinusPod on Apple Silicon](apple-silicon.md) - untested guide to the CPU image on a Mac with Parakeet transcription running natively on the Mac
- [Environment Variables](environment-variables.md) - every env var, grouped by use
- [LLM Providers](llm-providers.md) - Claude Code wrapper, Ollama (local or cloud), OpenRouter, recommended models, pricing, and [running without an LLM](llm-providers.md#running-without-an-llm)
- [Model Benchmark](../benchmarks/llm/results/report.md) - per-model accuracy, JSON compliance, latency, and cost on human-verified episodes
- [Transcription](transcription.md) - faster-whisper (default) and Parakeet (recommended local) backends, choosing between them, GPU compute types, remote APIs (whisper.cpp, Groq, OpenAI, OpenRouter), language, the transcription helper process, timeouts
- [Finding Feeds & Usage](feeds-and-usage.md) - podcast search, finding RSS feeds, when episodes appear in the feed, Audiobookshelf
- [Web Interface](web-interface.md) - the management UI, ad editor workflow, screenshots
- [How It Works & Detection Pipeline](how-it-works.md) - the transcription -> detection -> cut pipeline, verification pass, sliding windows, processing queue, validation, pattern learning, audio analysis
- [Episode Processing Workflows](workflows.md) - visual map of the pipeline, the five processing modes, re-runs, and failure paths
- [Videos](videos/README.md) - a UI tour, an animated walk through the pipeline, and one short video per feature, in portrait and landscape cuts, plus how to rebuild and re-record them
- [Configuration & Experiments](configuration.md) - settings, per-stage LLM tuning, VAD gap detector, provider keys, ad reviewer, AdSieve (Beta), feed refresh and dormant feeds, scheduled backups
- [Security, Storage & Custom Assets](security-and-storage.md) - local and remote access, login lockout, backups, custom ad markers
- [Culvert (feed relay)](culvert.md) - a public feed address through a relay with no open port: what it does and does not do, privacy, requirements, remote addresses and OPML, connection states, reset and rotate, backups and restores, sync address choice, running your own relay, troubleshooting
- [Audio Cue Detection](audio-cues.md) - per-feed cue templates, the find-audio-cues scan, cue types, settings, and tuning
- [Pattern Cleanup](pattern-cleanup.md) - scheduled or manual LLM review and statistics checks: trims, splits, renames, retirements, false-positive or contamination flags, approve, reject, and undo, API
- [AdSieve (Beta)](adsieve.md) - consent, syncing, voting and submitting patterns, the instance ID, sharing tiers, what is and is never sent, how the open-source server works
- [gPodder Sync](gpodder-sync.md) - push your feed URLs to a gPodder server (oPodSync, gpodder.net, Podfetch) so podcast apps pick them up: setup, per-device servers, authenticated feeds, replacing the original feed, troubleshooting
- [Audiobookshelf Sync](audiobookshelf-sync.md) - send new episodes to an Audiobookshelf podcast library as they finish processing: setup, requirements, per-feed exclusion, deleting feeds, troubleshooting
- [Upstream Transcript Differential](transcript-differential.md) - diffing the Whisper transcript against the publisher's ad-free `podcast:transcript`, how gaps corroborate or hold, settings
- [System One](system-one.md) - native TypeSafe and compatible providers, supported phases (not the reviewer), profiles, migration, and statistics
- [Failover](failover.md) - standby LLM provider and transcriber, triggers, health probes, recovery, manual control, API
- [Download History](download-history.md) - the History Downloads tab: what is recorded, filters, optional geo lookup, retention, privacy, API
- [Local Feeds](local-feeds.md) - build a feed from your own audio files: creation, uploads, bulk archive import, naming scheme, JSON sidecar schema
- [YouTube Feeds](youtube-feeds.md) - turn a playlist or channel into a feed: SponsorBlock-first processing, captions, yt-dlp lifecycle, cookies
- [Configuration Import / Export](configuration-import-export.md) - export and restore global settings and selected feed configuration
- [Intel GPU Transcription (OpenVINO)](transcription-openvino.md) - offload Whisper to an Intel GPU via OpenVINO Model Server
- [AMD GPU Transcription (ROCm)](amd-whisper.md) - community-contributed whisper.cpp server on an AMD GPU, with CPU benchmark numbers
- [API & Webhooks](api-and-webhooks.md) - REST endpoints, API tokens, webhook events, payload templates, signing
- [Podcasting 2.0](podcasting-2.0.md) - what MinusPod emits, regenerates, and deliberately strips from the Podcast Namespace, and why
- [Deployment Runbook](DEPLOYMENT.md) - running in production: health checks, backups, updates, common issues
- [Releasing & Channels](releasing.md) - stable vs edge channels, how releases are tagged and promoted
- [Admin dashboard](admin-dashboard.md) - maintainer notes for the standalone AdSieve and Culvert dashboard: proxy allowlist, security model, deploy notes
- [Container Security Updates](container-security.md) - pinned security patches for media libraries and base packages in the GPU and CPU images
- [Feature index](feature-index.md) - every feature in one table, each linked to its documentation
- [Troubleshooting by symptom](troubleshooting.md) - a missed ad, cut show content, held or stuck episodes, slow processing, missing episodes, stale notes in an app, a 401 on the feed
- [Limitations](limitations.md) - where detection can be wrong, what each source cannot do, platform and access limits, Beta and experimental features
- [Glossary](glossary.md) - terms the app uses, each linked to the docs that cover it
- [Design Specs](specs/README.md) - design documents behind larger features, cited by tests that pin a design decision
- [Demo changelog](demo-changelog.md) - changes to the hosted demo and its tooling
- [Admin dashboard changelog](admin-dashboard-changelog.md) - changes to the admin dashboard, a separate image from the app
- [Contributing](CONTRIBUTING.md) - development prerequisites, setup, builds, tests, and pull requests

[< Project README](../README.md)
