<p align="center">
  <img src="frontend/public/logo.png" alt="MinusPod" width="400" />
</p>

MinusPod is a self-hosted server that strips ads from podcasts and YouTube shows before you hit play. Point it at an RSS feed, playlist or channel and subscribe to the feed it serves. Podcasts are transcribed locally (faster-whisper, Parakeet or a remote API) and an LLM cuts the ads. Your corrections become patterns that catch repeat sponsors without another LLM call. YouTube audio comes through yt-dlp and SponsorBlock marks decide the cuts. Bring your own LLM: Claude, Ollama, OpenRouter, OpenAI-compatible providers or System One.

Website: [minuspod.app](https://minuspod.app). Documentation: [minuspod.app/docs](https://minuspod.app/docs/). Demo: [demo.minuspod.app](https://demo.minuspod.app). Community: [r/MinusPod](https://www.reddit.com/r/MinusPod/).

<p align="center">
  <img src="docs/screenshots/dashboard-desktop.png" alt="MinusPod dashboard on desktop" width="600" />
  &nbsp;
  <img src="docs/screenshots/dashboard-mobile.png" alt="MinusPod dashboard on mobile" width="185" />
</p>

A tour of the web UI. More videos, portrait cuts and the files themselves on the [videos page](https://github.com/ttlequals0/MinusPod/blob/main/docs/videos/README.md).

https://github.com/user-attachments/assets/737f64e6-ab44-418c-8dce-014200d0b592

## Features

**Ad detection**
- An LLM finds ads in the transcript and a second pass verifies the cut. A reviewer (on by default for new installs, it needs an LLM provider) confirms or adjusts each boundary. [How it works](https://minuspod.app/docs/how-it-works/)
- Audio evidence backs the transcript: loudness and DAI transitions, a cross-fetch diff against a second download, per-feed jingle cues, and the publisher's own transcript. [Audio cues](https://minuspod.app/docs/audio-cues/), [Transcript differential](https://minuspod.app/docs/transcript-differential/)
- Each detection gets a category (sponsor, cross-promo, self-promo, intro/outro) and a per-feed action: remove, beep, keep, or mark as a skippable chapter
- Low-confidence cuts wait in a review queue with a waveform editor; your corrections become cross-episode patterns so repeat sponsors are caught without another LLM call
- Five per-feed [processing modes](https://minuspod.app/docs/workflows/), from full detection to pass-through

**Transcription and LLMs**
- Transcribe locally with faster-whisper (the default) or NVIDIA Parakeet (the recommended local backend) on GPU or CPU, or remotely through whisper.cpp, Groq, OpenAI, or OpenVINO. [Transcription](https://minuspod.app/docs/transcription/)
- Anthropic, OpenRouter, Ollama, System One, or any OpenAI-compatible endpoint, switchable at runtime with per-stage models and editable prompts. [LLM providers](https://minuspod.app/docs/llm-providers/)
- Or no LLM at all. With the provider set to None, MinusPod cuts only ads it already knows: learned patterns, AdSieve patterns, and SponsorBlock marks on YouTube. [Running without an LLM](https://minuspod.app/docs/llm-providers/#running-without-an-llm)
- A/B routing between two providers, [failover](https://minuspod.app/docs/failover/) to a standby, rate-limit holds, a weekly processing schedule, and an offline queue for self-hosted endpoints

**Patterns and sponsors**
- Learned patterns scoped per podcast, network, or globally, with a sponsor list and aliases
- [AdSieve (Beta)](https://minuspod.app/docs/adsieve/) patterns. Receive shared ad patterns, vote on them and submit your own. You choose what the instance does, and nothing is sent before you do. AdSieve is a separate project with its own server and data, and is not affiliated with SponsorBlock
- Scheduled [Pattern Cleanup](https://minuspod.app/docs/pattern-cleanup/) suggests trims, splits, and retirements, with approval and undo, and can fix new patterns automatically

**Publishing**
- Re-cut RSS feeds per podcast with versioned audio, a replacement sound at each cut, loudness leveling (global or per feed), and lossless MP3 stream copy where the cut allows
- [Podcasting 2.0](https://minuspod.app/docs/podcasting-2.0/) tags regenerated: transcripts, chapters, AI-content disclosure, value-for-value passed through
- Optional review links and a processing summary (ads removed, processing mode) in each served episode description
- Feeds refresh at a pace that follows how each one publishes, and the Podping listener refreshes a feed seconds after the host announces an episode
- OPML import and export, podcast search from Add feed, an optional cover-art badge, a combined Recents feed, and [local feeds](https://minuspod.app/docs/local-feeds/) built from your own audio files
- [gPodder sync](https://minuspod.app/docs/gpodder-sync/) pushes your feed URLs to a gPodder server (oPodSync, gpodder.net, Podfetch), so podcast apps that sync with it pick up feeds you add and drop feeds you delete. Off by default.
- [Audiobookshelf sync](https://minuspod.app/docs/audiobookshelf-sync/) sends new episodes to an Audiobookshelf library as they finish processing. One way, off by default.

**YouTube**
- Turn a YouTube playlist or channel into a podcast feed: audio through yt-dlp, the video's captions as the transcript, chapters, artwork and descriptions. [YouTube feeds](https://minuspod.app/docs/youtube-feeds/)
- Community [SponsorBlock](https://sponsor.ajay.app/) marks are cut as given and learned as patterns that stay on your instance. MinusPod re-checks a video for new marks after the first cut, and you can vote on the segments it used. The LLM steps in only when a video has no marks, or on top of them per feed. Off by default.
- MinusPod and AdSieve are independent projects. Neither is affiliated with or endorsed by SponsorBlock. SponsorBlock data is licensed CC BY-NC-SA 4.0, so patterns learned from it stay on your instance and are never sent to AdSieve.

**Web UI and administration**
- Feed, episode, queue, search, pattern, sponsor, history, stats, and settings views. Installs as an app on iOS, Android, macOS, and Windows. [Web interface](https://minuspod.app/docs/web-interface/)
- Stats and an LLM cost ledger down to the individual call
- Retention per feed, scheduled encrypted backups, email and webhook notifications, and a REST API with OpenAPI and API tokens for scripts. [API and webhooks](https://minuspod.app/docs/api-and-webhooks/)
- Password auth for the UI and API, feed keys or per-feed subscriber keys for RSS, provider keys encrypted at rest. [Security](https://minuspod.app/docs/security-and-storage/)

## How it works

The transcriber turns the episode into text, an LLM marks the ad segments, FFmpeg cuts them, and Flask serves the modified feed and audio. One episode, end to end:

https://github.com/user-attachments/assets/834f0a42-93ae-4e44-82ba-b0dc920e7039

The full pipeline, including the verification pass, sliding windows, pattern learning, and audio analysis, is in [How it works](https://minuspod.app/docs/how-it-works/).

## Ways to run it

| You have | Run | Start here |
|---|---|---|
| An Apple silicon Mac | The Mac app, which runs on demand without Docker | [Run it on a Mac](#run-it-on-a-mac-on-demand) |
| A Linux host with an NVIDIA GPU (amd64) | The GPU image, which needs the NVIDIA container runtime | [Quick start](#quick-start) |
| Any other amd64 or arm64 host | The CPU image | [Quick start](#quick-start) |
| Windows or macOS with Docker Desktop | The CPU image | [Docker Desktop guide](https://minuspod.app/docs/docker-desktop/) |
| An Apple silicon Mac, with Docker | The CPU image with a remote Whisper server for faster transcription, or Parakeet running natively on the Mac (untested) | [Transcription](https://minuspod.app/docs/transcription/), [Apple Silicon guide](https://minuspod.app/docs/apple-silicon/) |
| An Intel or AMD GPU | The CPU image with a Whisper server running on the GPU | [OpenVINO](https://minuspod.app/docs/transcription-openvino/), [AMD ROCm](https://minuspod.app/docs/amd-whisper/) |

The GPU and CPU images read the same `data/` directory.

## Choose a setup

- With an LLM (recommended for regular podcast feeds): the LLM reads the transcript and finds ads on any show from the first episode. The [ad reviewer](https://minuspod.app/docs/configuration/#ad-reviewer) is on by default for new installs and checks each proposed cut once. An upgraded install keeps its old setting, so turn the reviewer on under Settings if it is off.
- Without an LLM (provider None): MinusPod cuts only ads it already knows or that something else marks.
  - Learned text patterns and audio fingerprints (made when you mark, confirm or adjust ads), AdSieve patterns and, on YouTube feeds, SponsorBlock marks cut on their own.
  - Audio cues only snap edges and back up other detections.
  - The cross-fetch differential cuts only when another detector or a matched cue agrees, and otherwise holds the region for review.
  - Fits a YouTube-only instance, an instance that already has patterns for its shows, or a setup where zero LLM cost matters more than coverage.

A fresh install without an LLM usually finishes a regular podcast episode with zero ads found, because no known pattern matched. Use an LLM provider (a small hosted model or local Ollama both work, see [Recommended models](https://minuspod.app/docs/llm-providers/#recommended-models)) or mark ads by hand to teach it. More in [Running without an LLM](https://minuspod.app/docs/llm-providers/#running-without-an-llm).

## Run it on a Mac, on demand

On an Apple silicon Mac with macOS 14 or later, MinusPod runs as an ordinary app. There is no Docker and no always-on server: open the app when you want episodes processed and quit it when you are done.

1. Download `MinusPod-<version>-arm64.dmg` from the newest release on the [Releases page](https://github.com/ttlequals0/MinusPod/releases) that has one.
2. Open the DMG, drag MinusPod to Applications and double-click it.
3. Set a password, save the encryption key, choose an AI provider and add a feed.

Transcription runs on the Mac itself, with Parakeet by default or MLX Whisper on the Apple GPU. Feeds and audio are served only while the app is open and the Mac is awake, so podcast apps on other devices download episodes during that time. More in [macOS app](https://minuspod.app/docs/installation/#macos-app).

## Requirements

The rest of this page covers the Docker setup.

- Docker on an amd64 or arm64 host. An NVIDIA GPU speeds up local transcription but is not required. On an Apple silicon Mac the CPU image runs natively as arm64, and transcription runs on the CPU because Docker cannot pass the Mac GPU to a container.
- An LLM: an Anthropic or [OpenRouter](https://openrouter.ai) API key, [Ollama](https://ollama.com) for local inference, a System One credential, or any OpenAI-compatible endpoint. An LLM is optional: set `LLM_PROVIDER=none` to run without one ([Running without an LLM](https://minuspod.app/docs/llm-providers/#running-without-an-llm)). Without an LLM, SponsorBlock covers YouTube feeds only.

Whisper and Parakeet sizing and RAM/VRAM figures are in [Installation](https://minuspod.app/docs/installation/#memory-requirements).

## Quick start

```bash
# 1. Get the compose files (or git clone the repo instead)
curl -fsSLO https://raw.githubusercontent.com/ttlequals0/MinusPod/main/docker-compose.cpu.yml  # CPU image
curl -fsSLO https://raw.githubusercontent.com/ttlequals0/MinusPod/main/docker-compose.yml      # NVIDIA GPU image

# 2. Create data directory
mkdir -p data

# 3. Run (pick one)
docker compose up -d                              # NVIDIA GPU image
docker compose -f docker-compose.cpu.yml up -d    # CPU image, no GPU needed
```

Open `http://localhost:8000/ui/`, set an application password, confirm the feed address, save the encryption key it shows, choose an AI provider under Settings > AI and transcription, and add a feed. To configure MinusPod with environment variables instead, see [Advanced setup](https://minuspod.app/docs/installation/#advanced-setup).

The Mac app, Docker Desktop, Docker on Apple silicon and Intel or AMD GPU setups are in [Ways to run it](#ways-to-run-it).

Adding the first podcast on a phone, from the search to playing it in a podcast app:

https://github.com/user-attachments/assets/ee8f862a-2a66-4e62-bc5c-bee98fa96c97

Provider keys are encrypted at rest with a key MinusPod generates on a fresh install and shows once during setup. Your own passphrase and setting up from a script are in [Advanced setup](https://minuspod.app/docs/installation/#advanced-setup). The slower `stable` release channel is in [Installation](https://minuspod.app/docs/installation/).

## Documentation

| Topic | |
|---|---|
| [Installation](https://minuspod.app/docs/installation/) | Requirements, sizing, quick start, CPU image |
| [Docker Desktop](https://minuspod.app/docs/docker-desktop/) | Step-by-step setup on Windows and macOS |
| [Environment variables](https://minuspod.app/docs/environment-variables/) | Every env var |
| [LLM providers](https://minuspod.app/docs/llm-providers/) | Providers, recommended models, pricing |
| [Transcription](https://minuspod.app/docs/transcription/) | faster-whisper, Parakeet, remote APIs, [OpenVINO](https://minuspod.app/docs/transcription-openvino/), [AMD ROCm](https://minuspod.app/docs/amd-whisper/) |
| [Web interface](https://minuspod.app/docs/web-interface/) | Management UI and the ad editor |
| [How it works](https://minuspod.app/docs/how-it-works/) | The detection pipeline in depth |
| [Workflows](https://minuspod.app/docs/workflows/) | Processing modes, re-runs, failure paths |
| [Configuration](https://minuspod.app/docs/configuration/) | Every setting and experiment |
| [Security and storage](https://minuspod.app/docs/security-and-storage/) | Remote access, authenticated feeds, backups |
| [API and webhooks](https://minuspod.app/docs/api-and-webhooks/) | REST endpoints, webhook events, notifications |
| [Podcasting 2.0](https://minuspod.app/docs/podcasting-2.0/) | What is emitted, regenerated, and stripped |
| [Glossary](https://minuspod.app/docs/glossary/) | Terms the app uses |

The [full docs index](https://minuspod.app/docs/) covers the rest. Those pages are audio cues, AdSieve (Beta), gPodder sync, Audiobookshelf sync, Pattern Cleanup, System One and failover. The index also covers local feeds, YouTube feeds, download history, configuration import and export, deployment, releasing, and the [LLM benchmark report](https://minuspod.app/docs/benchmarks/llm/results/).

## Contributing

Bug reports, feature requests, and pull requests are welcome. Open an issue first for larger changes so we can agree on the approach. See the [contributor guide](https://github.com/ttlequals0/MinusPod/blob/main/docs/CONTRIBUTING.md) for development setup, build instructions, and tests. Ad pattern pull requests are closed; benchmark results through [Benchmark Contributing](https://minuspod.app/docs/benchmarks/llm/contributing/). Fork-derived features and community bug reports are credited in the CHANGELOG entry that ships them.

## Disclaimer

This tool is for personal use only. Only use it with podcasts you have permission to modify or where such modification is permitted under applicable laws. Respect content creators and their terms of service.

YouTube feeds download audio with yt-dlp. That can conflict with YouTube's terms of service; the feature is off by default and is yours to enable.

## License

MIT

## LLM disclosure

This project was developed using AI agents as a pair programmer. It was NOT vibe coded. For context, I'm a systems engineer who also writes code professionally with 15+ years of experience. The codebase follows engineering best practices, and all architecture and design decisions were made by me, not by AI. All code generated by LLMs was reviewed and tested by me, a human.
