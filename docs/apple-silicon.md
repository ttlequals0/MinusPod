# MinusPod on Apple Silicon

[< Docs index](README.md) | [Project README](../README.md) | [Feature index](feature-index.md)

---

The [macOS app](installation.md#macos-app) is the simplest way to run MinusPod on an Apple Silicon Mac and requires no Docker. This guide is the Docker alternative, using fast Parakeet transcription from a small server running on the Mac itself.

> **Untested.** This guide was written from the documentation and source code of MinusPod and the Parakeet server it uses. It has not been run on a Mac. Not yet checked: whether the container can reach a server bound to the Mac's loopback address, transcription speed, and whether the server's handling of pauses affects ad detection. Please report what you find.

## Contents

- [What you get](#what-you-get)
- [What you need](#what-you-need)
- [Step 1: Install and start the Parakeet server](#step-1-install-and-start-the-parakeet-server)
- [Step 2: Start MinusPod](#step-2-start-minuspod)
- [Step 3: First-time setup in the browser](#step-3-first-time-setup-in-the-browser)
- [Step 4: Confirm transcription](#step-4-confirm-transcription)
- [Day to day](#day-to-day)
- [Troubleshooting](#troubleshooting)
- [Other options on a Mac](#other-options-on-a-mac)

## What you get

MinusPod runs in Docker Desktop as the CPU image, natively as arm64. Docker Desktop cannot give a container access to the Mac's GPU or Neural Engine, so transcription inside the container runs on the CPU and is slow.

The fast path is to run Parakeet natively on the Mac and have MinusPod call it. [macos-speech-server](https://github.com/dokterbob/macos-speech-server) runs Parakeet TDT 0.6B v3 on the Neural Engine and exposes the OpenAI-style `/v1/audio/transcriptions` endpoint that MinusPod's remote backend uses. The container reaches it at `host.docker.internal`, the name that Docker Desktop gives the Mac. The server is AGPL-3.0 licensed and runs as its own process, separate from MinusPod.

## What you need

- A Mac with an Apple Silicon chip (Apple menu > About This Mac shows it).
- Docker Desktop, installed and running. See [Install Docker Desktop](docker-desktop.md#install-docker-desktop).
- [Homebrew](https://brew.sh), to install the Parakeet server.
- About 700 MB of free disk space for the Parakeet models, plus about 3 GB for the MinusPod image.
- An API key for ad detection (Anthropic or OpenRouter), or no LLM at all. See [Choose a setup](installation.md#choose-a-setup).

## Step 1: Install and start the Parakeet server

Open Terminal and run:

```bash
brew install dokterbob/macos-speech-server/macos-speech-server
brew services start macos-speech-server
```

The first start downloads about 700 MB of models and takes several minutes. It prints nothing while it downloads. The server then listens on `127.0.0.1:8080` and serves Parakeet v3, which covers 25 European languages. It has no password, so leave it on that loopback address.

Check it with any short audio file (a WAV or MP3 of a few seconds):

```bash
curl -s -F file=@sample.wav -F response_format=verbose_json \
  -F 'timestamp_granularities[]=word' \
  http://127.0.0.1:8080/v1/audio/transcriptions
```

The reply must contain a top-level `"words"` array with a `start` and `end` for each word. MinusPod requires those word times to place ad cuts precisely. If the command cannot connect, the models are probably still downloading. Wait and run it again.

## Step 2: Start MinusPod

In a folder of your choice:

```bash
mkdir minuspod
cd minuspod
mkdir -p data
curl -fsSLO https://raw.githubusercontent.com/ttlequals0/MinusPod/main/docker-compose.apple-silicon.yml
docker compose -f docker-compose.apple-silicon.yml up -d
```

This is the CPU compose file with the remote transcription backend already configured to point to the server from step 1. The first start downloads the image, about 3 GB. Wait for the command to finish, then allow a minute for MinusPod to become ready.

## Step 3: First-time setup in the browser

1. Open `http://localhost:8000/ui/` and choose an application password.
2. Confirm the feed address that podcast apps will use. For this Mac alone, `http://localhost:8000` works. This is the address written into every feed; change it later under Settings.
3. Save the encryption key shown. MinusPod generated it to encrypt provider API keys, and you need it to restore an encrypted database backup. It is stored in the data folder, and Settings > Data and security > Security can show it again.
4. Choose an AI provider and model under Settings > AI and transcription, or finish later. Choosing None as the provider requires no model or key.

To follow feeds on your phone, see [Listen on your phone](docker-desktop.md#listen-on-your-phone).

## Step 4: Confirm transcription

1. Open Settings > Transcription. The backend should read **Remote API (OpenAI-compatible)**, with the API Base URL pointing to `host.docker.internal` on port 8080.
2. Press **Test connection** under the API Base URL field. A pass means MinusPod reached the server and received a transcription result. The test requests only segment timestamps, so it does not prove the server returns word timings.
3. Add a feed and process one episode.
4. Read the log:

   ```bash
   docker compose -f docker-compose.apple-silicon.yml logs minuspod
   ```

   The line `Whisper API returned no word timestamps` means the server responded without word times. MinusPod then skips boundary refinement for that transcription. See [Troubleshooting](#troubleshooting).

## Day to day

Run these commands in the `minuspod` folder.

| Task | How |
|---|---|
| Stop MinusPod | `docker compose -f docker-compose.apple-silicon.yml down` |
| Start MinusPod | `docker compose -f docker-compose.apple-silicon.yml up -d` |
| View logs | `docker compose -f docker-compose.apple-silicon.yml logs --tail 100 minuspod` |
| Update MinusPod | `docker compose -f docker-compose.apple-silicon.yml pull`, then `docker compose -f docker-compose.apple-silicon.yml up -d` |
| Stop the Parakeet server | `brew services stop macos-speech-server` |
| Restart the Parakeet server | `brew services restart macos-speech-server` |

The Parakeet server is a Homebrew service that starts at login and runs whether or not MinusPod is. When it is stopped, episodes cannot be transcribed. Back up before updating MinusPod; [Deployment](DEPLOYMENT.md) includes the update notes. Your data is in the `data` folder next to the compose file.

## Troubleshooting

| Problem | What to do |
|---|---|
| Test connection says it could not connect | Check that the server runs with `brew services list`, and that the curl check in step 1 works. If it works on the Mac but not from the container, the Mac may not forward `host.docker.internal` to a server bound to `127.0.0.1`. This is untested. As a fallback, set `servers.http.host` to `0.0.0.0` in the server's `speech-server.yaml` (in `$(brew --prefix)/etc/speech-server/`), then run `brew services restart macos-speech-server`. Other machines on your network can then reach the server, and it has no password, so do this only on a network you trust. |
| The log says no word timestamps | The server responded without a top-level `words` array. Run the curl check in step 1. If it shows no `words`, this server cannot be used with MinusPod as set up here. Please report it, and use one of the other options below. |
| Slow, or short phrases missing from transcripts | The server splits audio on pauses and transcribes each piece separately. The README of another Parakeet server reports that this dropped short phrases of about 2 seconds. This has not been confirmed or measured with MinusPod. Speed on a Mac is also unmeasured. If it is a problem, see [Other options on a Mac](#other-options-on-a-mac). |
| Port 8080 is already in use | See [Advanced: Change the port](#advanced-change-the-port). |
| Words in other scripts are wrong or missing | Parakeet v3 cannot be pinned to a language. The server restricts output to the script of the language MinusPod sends. Check the transcription language under Settings > Transcription. |

### Advanced: Change the port

Set the new port on both sides:

1. In `speech-server.yaml`, set `servers.http.port` to the new port, then run `brew services restart macos-speech-server`. The server also reads the `HTTP_PORT` environment variable.
2. Under Settings > Transcription, change the API Base URL to `http://host.docker.internal:<port>/v1`. Alternatively, before the first start, set `WHISPER_API_BASE_URL` to that value in the shell or in an `.env` file next to the compose file. A value saved in Settings takes precedence.

## Other options on a Mac

- Run everything inside the container using the plain CPU file, `docker-compose.cpu.yml`, with faster-whisper or Parakeet on the CPU. It needs no host server and is slower. See [Docker Desktop on Windows and macOS](docker-desktop.md).
- Run whisper.cpp natively with Metal acceleration and point MinusPod to it. This is the better-documented Mac option. See [whisper.cpp on Apple Silicon (native)](transcription.md#whispercpp-on-apple-silicon-native).
- Other Mac Parakeet servers do not fit; the reasons are in [Parakeet on Apple Silicon (native)](transcription.md#parakeet-on-apple-silicon-native).

---

[< Docs index](README.md) | [Project README](../README.md) | [Feature index](feature-index.md)
