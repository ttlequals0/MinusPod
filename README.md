<p align="center">
  <img src="frontend/public/logo.png" alt="MinusPod" width="400" />
</p>

MinusPod removes ads from podcasts and YouTube videos on your own server. Add an RSS feed, YouTube channel, playlist, or video, then subscribe in your podcast app.

For podcasts, transcribe locally with faster-whisper or Parakeet, or use a remote API. Choose Claude, Ollama, OpenRouter, an OpenAI-compatible provider, or System One to detect ads. For YouTube, MinusPod downloads audio with yt-dlp and uses SponsorBlock marks to remove ads.

Website: [minuspod.app](https://minuspod.app). Documentation: [minuspod.app/docs](https://minuspod.app/docs/). Demo: [demo.minuspod.app](https://demo.minuspod.app). Community: [r/MinusPod](https://www.reddit.com/r/MinusPod/).

<p align="center">
  <img src="docs/screenshots/dashboard-desktop.png" alt="MinusPod dashboard on desktop" width="600" />
  &nbsp;
  <img src="docs/screenshots/dashboard-mobile.png" alt="MinusPod dashboard on mobile" width="185" />
</p>

A tour of the web UI. More videos, portrait cuts, and the files themselves are on the [videos page](https://github.com/ttlequals0/MinusPod/blob/main/docs/videos/README.md).

https://github.com/user-attachments/assets/737f64e6-ab44-418c-8dce-014200d0b592

## Features

**Ad detection**
- An LLM detects ads in the transcript, and a verification pass and a boundary reviewer check each cut. [How it works](https://minuspod.app/docs/how-it-works/)
- Audio cues, a cross-fetch diff, and the publisher's transcript support the LLM. [Audio cues](https://minuspod.app/docs/audio-cues/), [Transcript differential](https://minuspod.app/docs/transcript-differential/)
- Remove, beep, keep, or mark each ad as a chapter, with five [processing modes](https://minuspod.app/docs/workflows/) per feed.
- Uncertain cuts wait in a review queue, and your corrections become patterns for repeat sponsors. [Web interface](https://minuspod.app/docs/web-interface/)

**Transcription and LLMs**
- Transcribe locally with faster-whisper or Parakeet, or remotely via whisper.cpp, Groq, OpenAI, or OpenVINO. [Transcription](https://minuspod.app/docs/transcription/)
- Use Anthropic, OpenRouter, Ollama, System One, or any OpenAI-compatible endpoint, with [failover](https://minuspod.app/docs/failover/). [LLM providers](https://minuspod.app/docs/llm-providers/)

**Patterns and sponsors**
- Learned patterns are scoped per podcast, per network, or globally. [Configuration](https://minuspod.app/docs/configuration/)
- Share patterns via [AdSieve (Beta)](https://minuspod.app/docs/adsieve/), and clean them up with [Pattern Cleanup](https://minuspod.app/docs/pattern-cleanup/).

**Publishing**
- Re-cut RSS feeds per podcast with loudness leveling and [Podcasting 2.0](https://minuspod.app/docs/podcasting-2.0/) tags.
- Stream cut audio of an unprocessed episode to a podcast app as it becomes ready, rather than returning an error. Off by default. [Configuration](https://minuspod.app/docs/configuration/#streaming-jit)
- OPML import and export, podcast search, and [local feeds](https://minuspod.app/docs/local-feeds/) from your own audio files.
- Sync feeds to [gPodder](https://minuspod.app/docs/gpodder-sync/) servers and episodes to [Audiobookshelf](https://minuspod.app/docs/audiobookshelf-sync/).

**YouTube**
- Turn a channel, playlist, or video into a [podcast feed](https://minuspod.app/docs/youtube-feeds/). Save individual videos from different channels in [One-offs](https://minuspod.app/docs/youtube-feeds/#one-offs).
- Cut community [SponsorBlock](https://sponsor.ajay.app/) marks, with the LLM as an optional addition.
- MinusPod and AdSieve are independent projects, not affiliated with or endorsed by SponsorBlock. SponsorBlock data is CC BY-NC-SA 4.0, so patterns learned from it remain on your instance and are never sent to AdSieve.

**Web UI and administration**
- Manage feeds, episodes, patterns, and stats in a web UI that installs as an app. [Web interface](https://minuspod.app/docs/web-interface/)
- Back up on a schedule, receive notifications, and script it with a REST API. [API and webhooks](https://minuspod.app/docs/api-and-webhooks/)
- Share listening progress and an Up next list between playback apps via the API. [Listening progress](https://minuspod.app/docs/api-and-webhooks/#listening-progress)
- Password auth, per-feed subscriber keys, and encrypted provider keys. [Security](https://minuspod.app/docs/security-and-storage/)

## How it works

The transcriber turns the episode into text. An LLM marks the ad segments. FFmpeg cuts them, and Flask serves the modified feed and audio. One episode, end to end:

https://github.com/user-attachments/assets/834f0a42-93ae-4e44-82ba-b0dc920e7039

The full pipeline is described in [How it works](https://minuspod.app/docs/how-it-works/).

## Quick start

Select the row that matches your setup.

| You have | Run | Start here |
|---|---|---|
| An Apple Silicon Mac | The Mac app, which runs on demand without Docker | [Mac app](#mac-app) |
| A Linux host with an NVIDIA GPU (amd64) | The GPU image, which requires the NVIDIA container runtime | [Docker](#docker) |
| Any other amd64 or arm64 host | The CPU image | [Docker](#docker) |
| Windows or macOS with Docker Desktop | The CPU image | [Docker Desktop guide](https://minuspod.app/docs/docker-desktop/) |
| An Apple Silicon Mac with Docker | The CPU image with a remote Whisper server for faster transcription, or Parakeet running natively on the Mac (untested) | [Transcription](https://minuspod.app/docs/transcription/), [Apple Silicon guide](https://minuspod.app/docs/apple-silicon/) |
| An Intel or AMD GPU | The CPU image with a Whisper server running on the GPU | [OpenVINO](https://minuspod.app/docs/transcription-openvino/), [AMD ROCm](https://minuspod.app/docs/amd-whisper/) |

Plan for an LLM provider: an Anthropic or [OpenRouter](https://openrouter.ai) key, [Ollama](https://ollama.com), System One, or any OpenAI-compatible endpoint. See [LLM providers](https://minuspod.app/docs/llm-providers/) and [Recommended models](https://minuspod.app/docs/llm-providers/#recommended-models). Running without one is possible with limits: [Running without an LLM](https://minuspod.app/docs/llm-providers/#running-without-an-llm).

Some podcast apps, such as Pocket Casts, Overcast, and Castro, fetch feeds from their own servers and require a feed address reachable from the internet. Apps that fetch on the device, such as AntennaPod, work on a home network. See [Local access](https://minuspod.app/docs/security-and-storage/#local-access). [Culvert](https://minuspod.app/docs/culvert/) (Beta) gives a server without inbound access a public feed address via a relay.

### Docker

You need Docker on an amd64 or arm64 host. An NVIDIA GPU speeds up local transcription but is not required. Sizing is covered in [Installation](https://minuspod.app/docs/installation/#memory-requirements).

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

The GPU and CPU images read the same `data/` directory.

Open `http://localhost:8000/ui/`, set a password, save the encryption key it shows, choose an AI provider, and add a feed.

Adding the first podcast on a phone, from the search to playing it in a podcast app:

https://github.com/user-attachments/assets/ee8f862a-2a66-4e62-bc5c-bee98fa96c97

Environment variables, scripted setup, and the `stable` release channel are covered in [Advanced setup](https://minuspod.app/docs/installation/#advanced-setup) and [Installation](https://minuspod.app/docs/installation/).

### Mac app

On an Apple Silicon Mac with macOS 14 or later, MinusPod runs as a regular app. There is no Docker and no always-on server: open the app when you want episodes processed, and quit it when you are done. The LLM is BYOK (bring your own key) or your own provider: transcription runs on the Mac, and ad detection uses an API key you provide or a provider you run, such as Ollama.

1. Download `MinusPod-<version>-arm64.dmg` from the latest release on the [Releases page](https://github.com/ttlequals0/MinusPod/releases) that has one.
2. Open the DMG, drag MinusPod to Applications, then double-click it.
3. Set a password, save the encryption key, add your own LLM key or provider, and add a feed.

Details are covered in [macOS app](https://minuspod.app/docs/installation/#macos-app).

## Community apps

These apps are made by other people and work with a MinusPod server. They are not part of MinusPod.

- [SubCast](https://github.com/GarmonBz/SubCast): a podcast client for Windows and Android that uses the MinusPod API. It plays and downloads episodes, starts processing, shows the queue, and lets you review cuts.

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

The [full docs index](https://minuspod.app/docs/) covers every other page.

## Contributing

Bug reports, feature requests, and pull requests are welcome. For larger changes, open an issue first to agree on the approach. See the [contributor guide](https://github.com/ttlequals0/MinusPod/blob/main/docs/CONTRIBUTING.md) for development setup, build instructions, and tests. Ad-pattern pull requests are closed; benchmark results are submitted via [Benchmark Contributing](https://minuspod.app/docs/benchmarks/llm/contributing/). Fork-derived features and community bug reports are credited in the CHANGELOG entry that includes them.

## Disclaimer

This tool is for personal use only. Use it only with podcasts you have permission to modify, or where such modification is permitted under applicable law. Respect content creators and their terms of service.

YouTube feeds download audio using yt-dlp. This may conflict with YouTube's terms of service; enabling the feature is your choice.

## License

MIT

## LLM disclosure

This project was developed with AI agents acting as a pair programmer. It was NOT vibe-coded. For context, I'm a systems engineer who also writes code professionally, with 15+ years of experience. The codebase follows engineering best practices, and all architecture and design decisions were made by me, not by AI. All code generated by LLMs was reviewed and tested by me, a human.
