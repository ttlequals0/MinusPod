# Limitations

[< Docs index](README.md) | [Project README](../README.md)

---

## Contents

- [Detection can be wrong](#detection-can-be-wrong)
- [Where detection is weaker](#where-detection-is-weaker)
- [Sources](#sources)
- [Serving and apps](#serving-and-apps)
- [Resources and platforms](#resources-and-platforms)
- [Access](#access)
- [Beta and experimental features](#beta-and-experimental-features)

## Detection can be wrong

A cut may miss part of an ad or take a few seconds of the show alongside one. Safeguards reduce this and do not remove it. Fixes for a specific result are in [Troubleshooting by symptom](troubleshooting.md).

| Safeguard | What it does | What it does not cover |
|---|---|---|
| [Held for review](how-it-works.md#held-for-review) | A cut that trips a hold rule (very long, no splice evidence, an uncorroborated differential, a reviewer conflict, and others) remains in the audio until you approve it | Cuts that no rule catches |
| [Cut share limit](configuration.md#cut-share-limit) | Holds unsupported cuts that together remove more than 50% of an episode (default; 0 disables it) | Cuts with independent evidence (for example, a pattern, fingerprint, cue, SponsorBlock mark, cross-fetch differential, or your confirmation) and cuts added by the verification pass are not counted |
| [Verification pass](how-it-works.md#verification-pass) | Re-transcribes the cut audio to find ads that were missed | Does not run when disabled (globally or per feed), in Cue-only mode, or without an LLM |
| Corrections | Confirm, adjust, or add an ad, and MinusPod learns it, so a later episode with the same ad can be cut without a model | A learned match can still be held or missed |

## Where detection is weaker

- **Dynamically inserted ads** differ per download, so a single fetch does not show every variant. The [cross-fetch differential](how-it-works.md#cross-fetch-differential) compares a second download. By default it runs only on feeds where dynamic insertion is detected, and it doubles that feed's download count in publisher stats.
- **Without an LLM**, a fresh install usually finds zero ads on a regular feed until patterns exist. The verification pass, ad reviewer, and chapter generation are disabled. See [Running without an LLM](llm-providers.md#running-without-an-llm).
- **Non-English shows**: faster-whisper and remote transcription default to English. Set the language or use `auto`; see [Transcription language](transcription.md#transcription-language).

## Sources

- **YouTube**: a video with SponsorBlock marks is cut from the marks and pattern matches only. An unmarked sponsor read therefore remains in unless the feed's Pass 1 detection is enabled (it requires captions or transcription) or you run Reprocess with AI or Re-detect ads. See [What determines the cuts](youtube-feeds.md#what-determines-the-cuts). Some videos require a [cookies file](youtube-feeds.md#cookies).
- **Local feeds**: no refresh, Podping, cross-fetch differential, or duration filters. The original is the only copy and is not in the database backup; see [Retention, backups, and originals](local-feeds.md#retention-backups-and-originals).
- **Publisher transcripts** are never served as published on a processed episode, because their timestamps would not match the cut audio. A pass-through episode imports a timed one, and a Skip ad detection feed does when Use publisher transcript and chapters is enabled. See [Pocket Casts transcripts](feeds-and-usage.md#pocket-casts-transcripts).

## Serving and apps

- MinusPod is not a player. It stores the listening progress and Up next list that playback apps send via the API, so devices can share them, and never acts on them. See the Listening progress section of the API guide. [gPodder sync](gpodder-sync.md) pushes feed subscriptions one way and does not sync playback position.
- Playing an unprocessed episode returns HTTP 503, with `Retry-After` while it is queued or processing. A pass-through episode with an MP3 enclosure is usually streamed to the first request while MinusPod downloads it, and [Workflows](workflows.md) lists the cases that still receive the 503. A local feed plays the original while its episode is processing. Optional [Streaming JIT](how-it-works.md#streaming-jit) (disabled by default) streams cut audio as chunks finish rather than returning 503. Hide unprocessed avoids this; see [When episodes appear in the feed](feeds-and-usage.md#when-episodes-appear-in-the-feed).
- Pocket Casts retains what it first fetched for a feed URL. If it cached a wrong or ad-filled copy, add the feed with `?fresh=1`; see [Served feeds are marked private](feeds-and-usage.md#served-feeds-are-marked-private).

## Resources and platforms

- One episode is processed at a time by default; a remote Whisper pool can increase this. See [Processing Queue](how-it-works.md#processing-queue).
- RAM planning: 8 GB up to 2 hours, 12 GB for 2 to 4 hours, 16 GB beyond. See [Memory Requirements](installation.md#memory-requirements).
- The GPU image is amd64-only. The CPU image has amd64 and arm64. On a Mac, the GPU is not used inside Docker. See [CPU-only image](installation.md#cpu-only-image-no-gpu).

## Access

- A source run without a password is open to anyone on the network, backup download included. Compose sets `MINUSPOD_REQUIRE_AUTH=true`, which refuses the API until a password is set. See [Security recommendations](security-and-storage.md#security-recommendations).
- Feed URLs are open when Authenticated feeds is disabled: anyone who learns one can read the RSS and download processed episodes. A new install starts with it enabled, and an existing install retains its setting. Compose sets `MINUSPOD_ALLOW_PUBLIC_PROCESSING=false`, so a request without a feed key cannot start processing, a podcast app's included. [Authenticated feeds](security-and-storage.md#authenticated-feeds-optional) locks the URLs and lets a keyed request start processing.

## Beta and experimental features

- [Culvert](culvert.md) is in Beta. The relay operator and Cloudflare can see relayed traffic, the server must remain on, and the official relay's daily limits are shared by every user. Resetting the address or changing the relay server breaks every remote subscription. Culvert has not been tested against any podcast app.
- [AdSieve](adsieve.md) is in Beta. Report issues as described in [Feedback](adsieve.md#feedback).
- [Keep content only](how-it-works.md#keep-content-only) and [Cue-only mode](how-it-works.md#cue-only-mode) are experimental. So are Ad addressing mode, Create ads from cue pairs, and Text recurrence hints.

---

[< Docs index](README.md) | [Project README](../README.md) | [Feature index](feature-index.md)
