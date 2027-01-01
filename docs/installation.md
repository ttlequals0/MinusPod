# Installation

[< Docs index](README.md) | [Project README](../README.md)

---

## Contents

- [Choose a setup](#choose-a-setup)
- [macOS app](#macos-app)
- [Requirements](#requirements)
- [Parakeet sizing](#parakeet-sizing)
- [Checking resource use](#checking-resource-use)
- [Quick Start](#quick-start)
- [Advanced setup](#advanced-setup)
- [CPU-only image (no GPU)](#cpu-only-image-no-gpu)
- [Docker Desktop on Windows and macOS](docker-desktop.md)
- [Without an LLM](#without-an-llm)
- [YouTube only, without transcription or AI](#youtube-only-without-transcription-or-ai)
- [Intel hybrid CPU tuning (optional)](#intel-hybrid-cpu-tuning-optional)

## Choose a setup

- With an LLM (recommended for regular podcast feeds): the LLM reads the transcript and finds ads on any show from the first episode. The [ad reviewer](configuration.md#ad-reviewer) (default on new installs: on) checks each proposed cut once and fixes the boundaries. An upgraded install retains its previous setting, so enable it under Settings if it is disabled.
- Without an LLM (provider None): MinusPod cuts only ads that it already knows about or that something else marks. It suits a YouTube-only instance, an instance that already has patterns for its shows, or a setup where zero LLM cost matters more than coverage.
  - Cuts on their own: learned text patterns and audio fingerprints (created when you mark, confirm, or adjust ads), AdSieve patterns, and, on YouTube feeds, SponsorBlock marks.
  - Audio cues only snap edges and back up other detections.
  - The cross-fetch differential cuts only when another detector or a matched cue agrees, and holds the region for review otherwise.

A fresh install without an LLM usually finishes a regular podcast episode with zero ads found because no known pattern matched. Use an LLM provider (a small hosted model or local Ollama both work; see [Recommended models](llm-providers.md#recommended-models)) or mark ads by hand to teach it. See [Running without an LLM](llm-providers.md#running-without-an-llm) for more.

## macOS app

The macOS app is a native app for Apple Silicon Macs running macOS 14 or later. It bundles Python, ffmpeg, and the transcription runtime (MLX Whisper and Parakeet), so it needs no Docker, environment variables, or terminal. The LLM is BYOK (bring your own key) or your own provider: transcription runs on the Mac, and ad detection uses an API key that you add or a provider that you run, such as Ollama.

The app suits on-demand use: open it when you want episodes processed, then quit it when you are done. Feeds and audio are served only while it is open and the Mac is awake.

1. Download `MinusPod-<version>-arm64.dmg` from the latest release on the [Releases page](https://github.com/ttlequals0/MinusPod/releases) that has one.
2. Open the DMG and drag MinusPod to Applications.
3. Double-click MinusPod. It shows a Dock icon and a menu bar item, and MinusPod opens in its own window on first-time setup.
4. Choose an application password and save the encryption key. In the **Feed access** step, choose **Culvert relay (suggested)** for a public address, or **Local network only**. Culvert is preselected when secret encryption is set up. **Local network only** keeps the address that the app supplies as the Mac's `.local` network name, for example `http://your-mac.local:8000`. See [Culvert](culvert.md).
5. Add your own API key (BYOK) or your own provider under Settings > AI and transcription, or finish later.
6. Add a podcast, then subscribe to its MinusPod feed in a podcast app. For a phone, choose **Add to My Phone...** in the menu bar item and scan the QR code with the phone. The phone opens a page with a Subscribe link and a Copy button for every feed. With Culvert on, an iPhone or iPad receives Copy buttons and the steps for Follow a Show by URL in Apple Podcasts. The code works for 10 minutes, and the phone must be on the same network as the Mac.

The speech model downloads in the background on first run, and the menu bar status line shows progress. Clicking the Dock icon opens the window. Closing the window leaves the server running; quit from the Dock or menu bar to stop it. If the Mac's network address changes and a phone was added by IP address, the Mac posts a notification prompting you to scan again.

| Menu item | What it does |
|---|---|
| Open MinusPod | Opens the MinusPod window |
| Open in Browser | Opens the web UI in the default browser instead |
| Add to My Phone... | Displays a QR code. Scan it to open a page with subscribe and copy buttons for every feed |
| Allow Other Devices on My Network | Default: on. Disable it to make the server reachable only from this Mac |
| Open at Login | Starts the app when you log in |
| Show Log, Open Data Folder | Opens the log file or the data folder |
| Update available: `<version>` | Appears only when an update is available. Choose **Download update** or **Release notes** |
| Restart Server | Restarts the bundled server |
| Quit | Stops the server and frees the port |

| Item | Location |
|---|---|
| Data (database, encryption key, audio) | `~/Library/Application Support/MinusPod` |
| Logs | `~/Library/Logs/MinusPod` |

To uninstall, quit the app and delete it from Applications. The data folder remains until you delete it. If the app is force-quit, the next launch stops the server that it left behind.

Links that open in a new tab in the browser, such as API docs in Settings, open in a separate window in the Mac app. Closing that window returns to the main window.

### Updating the Mac app

The app does not replace itself. When a newer release is available, the menu bar item adds an **Update available: `<version>`** entry, the Mac posts one notification per version, and the web UI banner offers **Download update**. A release is announced only once its DMG is attached, so the notice may arrive a little after the release page appears. It follows the update channel and the daily check in Settings.

1. Choose **Download update** from the menu bar item, the banner, or the notification. The DMG downloads in the browser. **Release notes** opens the release page.
2. Quit MinusPod. If episodes are being processed, the app prompts first because quitting stops them. An interrupted episode is reset to pending with no retry penalty.
3. Open the DMG and drag MinusPod to Applications, replacing the old copy.
4. Open MinusPod again.

Settings, the database, the encryption key, and audio live in `~/Library/Application Support/MinusPod`, outside the app, so replacing the app preserves them.

## Requirements

### Minimum

- Any Docker host (amd64 or arm64), 2 CPU cores, 8 GB RAM
- An Anthropic API key, an [OpenRouter](https://openrouter.ai) API key, [Ollama](https://ollama.com) for local inference, or any OpenAI-compatible endpoint. An LLM is optional; see [Without an LLM](#without-an-llm).

A GPU is recommended but not required. The CPU image and [remote backends](transcription.md) work without one.

### Memory Requirements

**faster-whisper GPU VRAM:** These are approximate planning values from the application's [memory profiles](../src/config.py), not measured peaks for every GPU or compute type. They do not apply to Parakeet.

| faster-whisper model | VRAM Required |
|---------------|---------------|
| tiny | ~1 GB |
| base | ~1 GB |
| small | ~2 GB |
| medium | ~4 GB |
| large-v3 | ~5-6 GB |
| turbo | ~5 GB |

**Local model memory:** The local model's RAM and VRAM belong to the [transcription helper process](transcription.md#the-transcription-helper-process), not the web worker. The helper's overhead has not been measured in the GPU image.

**System RAM:** These are whole-application planning allowances, not backend-specific benchmarks.

| Episode Length | RAM Required |
|----------------|-------------|
| < 1 hour | 8 GB |
| 1-2 hours | 8 GB |
| 2-4 hours | 12 GB |
| > 4 hours | 16 GB |

### Parakeet sizing

Parakeet uses one fixed model, `nemo-parakeet-tdt-0.6b-v3`. There is no `tiny`, `small`, or `large` selector. By default (`PARAKEET_QUANTIZATION=auto`), MinusPod uses int8 weights on CPU and unquantized fp32 weights on CUDA; set `PARAKEET_QUANTIZATION=fp32` (or `int8`) to override either choice. `WHISPER_COMPUTE_TYPE` does not affect Parakeet.

| Deployment | Host RAM | GPU VRAM | Initial model download |
| --- | --- | --- | --- |
| CPU image, amd64 or arm64 | Start with the application's 8 GB minimum; measure the workload before imposing a container limit | None | About 0.670 GB (670,480,039 bytes) |
| GPU image, amd64 with NVIDIA runtime | Same 8 GB application baseline; GPU memory is additional | Peak requirement is not measured in this repository | About 2.550 GB (2,549,805,955 bytes) |

Download sizes total the files that [MinusPod's loader](../src/parakeet_transcriber.py) selects, including vocabulary and configuration, from the [ONNX model file listing](https://huggingface.co/istupakov/parakeet-tdt-0.6b-v3-onnx/tree/96a516af41686ac16739edcdf3f3292d8cab5789), checked on 2026-12-21. That is the revision that MinusPod pins. GB here means 1,000,000,000 bytes.

These downloads are disk requirements, not RAM or VRAM minima. Runtime tensors, CUDA workspaces, audio buffers, and concurrent services need more memory. Measure the ONNX Runtime peak ([Checking resource use](#checking-resource-use)) before choosing a GPU or setting a memory limit.

The cache lives at `$HF_HOME/parakeet/nemo-parakeet-tdt-0.6b-v3`, normally `/app/data/.cache/parakeet/nemo-parakeet-tdt-0.6b-v3`. Keep it on the persistent data volume. Switching between CPU and CUDA downloads another weight set; keeping both uses about 3.220 GB before download metadata or temporary files. Allow extra disk space for those, episode audio, and backups.

Inference uses 30-second windows with 2-second overlap, which bounds each model call but not the application's RAM use. See [Parakeet setup](transcription.md#parakeet) for device settings, offline use, and limitations.

### Checking resource use

Process a representative retained episode, including your longest usual episode, and watch from a cold model load through transcription, detection, and audio cutting:

```bash
docker stats minuspod

# NVIDIA hosts: sample device-wide VRAM use during the run.
nvidia-smi --query-gpu=name,memory.used,memory.total --format=csv -l 1
```

Record the image version, CPU or GPU, backend, episode duration, highest observed container RAM, and highest observed GPU memory. GPU totals include other processes, and a single idle reading is not a peak. Leave capacity for the host and other services; a local Ollama model requires its own RAM and VRAM budget.

## Quick Start

Download the compose file, create the data folder, start it, then finish in the browser:

```bash
# 1. Get the compose files (or git clone the repo instead)
curl -fsSLO https://raw.githubusercontent.com/ttlequals0/MinusPod/main/docker-compose.cpu.yml  # CPU image
curl -fsSLO https://raw.githubusercontent.com/ttlequals0/MinusPod/main/docker-compose.yml      # NVIDIA GPU image

# 2. Create data directory
mkdir -p data

# 3. Run (pick one)
docker compose up -d                            # NVIDIA GPU image
docker compose -f docker-compose.cpu.yml up -d  # CPU image
```

1. Open `http://localhost:8000/ui/` and set an application password.
2. In the **Feed access** step, choose how podcast apps reach MinusPod: **Culvert relay** (a public address with no configuration required; see [Culvert](culvert.md)), **My own address** (a reverse proxy or tunnel that you run), or **Local network only**. For the last two, confirm the address written into every feed. All three can be changed later under Settings.
3. Save the encryption key shown. MinusPod generated it to encrypt provider API keys, and you need it to restore an encrypted database backup. It is stored in the data folder, and Settings > Data and security > Security can show it again.
4. Choose an AI provider and model under Settings > AI and transcription, or finish later. Choosing None as the provider requires no model or key.

Watch the setup from start to finish, including the AdSieve choice. The portrait cut and the file are listed in [Videos](videos/README.md).

https://github.com/user-attachments/assets/bdb0133e-22d5-42e4-a01c-780dd54597bb

On Windows or macOS with Docker Desktop, see [Docker Desktop on Windows and macOS](docker-desktop.md). To configure MinusPod with environment variables or via a script instead, see [Advanced setup](#advanced-setup).

### Advanced setup

Every setting can also be set via environment variables. Put them in a `.env` file alongside the compose file. A value set there takes precedence over the same setting saved in the app and over a generated key or token. After you edit `.env`, run `docker compose up -d` (or the CPU command above), because `docker compose restart` retains the old values. Every variable is listed in [Environment variables](environment-variables.md).

```bash
cat > .env << EOF
ANTHROPIC_API_KEY=your-key-here
BASE_URL=http://localhost:8000
MINUSPOD_MASTER_PASSPHRASE=long-random-string-you-will-not-lose
OPENAI_MODEL=claude-haiku-4-5
MINUSPOD_SETUP_TOKEN=a-long-random-one-time-value
EOF
```

- `BASE_URL` sets the feed address and locks the field in Settings.
- `MINUSPOD_MASTER_PASSPHRASE` encrypts provider keys and API-downloaded database backups. When it is set, MinusPod does not generate a key. Pick a long random value and keep it somewhere separate from the database.
- `MINUSPOD_SETUP_TOKEN` replaces the generated token and is required from every caller except a direct loopback connection. Remove it after setup.
- `OPENAI_MODEL` seeds the model settings, or choose each model under Settings > AI and transcription > AI models. Env vars seed unset settings; stored values take precedence afterward.

An existing installation that runs without a passphrase is not changed. Its provider keys remain unchanged until you set `MINUSPOD_MASTER_PASSPHRASE`. Setting it later migrates existing plaintext rows to `enc:v1:` encrypted storage on the next boot, after a mandatory SQLite snapshot in `data/backups/`. See [Provider key encryption](security-and-storage.md#provider-key-encryption).

#### Setup token

Until a password is set, anyone who can reach the page on the local network can set it, so set the password right after the first start. With Docker Desktop, a port forwarded from the internet appears as a local connection, so do not expose port 8000 before the password is set.

MinusPod prompts for a setup token when the setup page is accessed via a reverse proxy or from any address outside the following list. The list covers loopback, `10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`, `169.254.0.0/16`, and for IPv6 `::1`, `fc00::/7`, and `fe80::/10`. The carrier-grade NAT range `100.64.0.0/10`, which Tailscale uses, is not on that list, so first-time setup over a Tailscale address prompts for the token. Opening MinusPod directly on its local network address avoids it. When a token is requested, MinusPod generates a one-time token and logs it once at startup. Read it with one of the following commands, depending on which compose file you started:

```bash
docker compose logs minuspod
docker compose -f docker-compose.cpu.yml logs minuspod
```

Without Docker, the token appears in the server process's console output. If `MINUSPOD_LOG_FILE` is set, it appears in that file instead.

The token is deleted once the password is set. To always require it, even on the local network, set `MINUSPOD_SETUP_TOKEN_REQUIRED=true`. To use a custom token, set `MINUSPOD_SETUP_TOKEN`.

#### Setting the password from a script

Compose blocks protected API access until you set an application password under Settings > Data and security > Security. To set it from a script rather than the browser, include the setup token in the `X-MinusPod-Setup-Token` header when required:

```bash
curl -sS -X PUT http://your-server:8000/api/v1/auth/password \
  -H 'Content-Type: application/json' \
  -H 'X-MinusPod-Setup-Token: token-from-the-logs' \
  --data '{"newPassword":"a-long-application-password"}'
```

For why Compose requires a password and how `MINUSPOD_REQUIRE_AUTH` works, see [Security recommendations](security-and-storage.md#security-recommendations) and [Environment Variables](environment-variables.md#security).

### CPU-only image (no GPU)

The CPU variant omits the bundled NVIDIA/CUDA Python wheels, reducing the image size from about 8 GB to about 3 GB. It is a multi-arch manifest for `linux/amd64` and `linux/arm64`, and Docker selects the appropriate architecture. The GPU image is amd64-only. On an Apple Silicon Mac, the CPU image runs natively as arm64, but the Mac GPU is not used inside Docker, so use `WHISPER_BACKEND=openai-api` for faster transcription.

Reuse the same `data/` directory (and the same `.env`, if you use one) as in the Quick Start, then:

```bash
docker compose -f docker-compose.cpu.yml up -d
```

That pulls `ttlequals0/minuspod:cpu` (the floating CPU tag). The `:latest` tag is always the GPU image, so CPU users track `:cpu` or a versioned `-cpu` tag.

- To pin a release, set `MINUSPOD_VERSION=X.Y.Z-cpu` in `.env`.
- For vetted builds, set `MINUSPOD_VERSION=stable-cpu` (or `stable` for GPU). These tags move only after a production soak (see [Releasing & Channels](releasing.md)).

The CPU image transcribes locally with `faster-whisper` or Parakeet. For Parakeet, set `WHISPER_BACKEND=parakeet` and keep `WHISPER_DEVICE=cpu`. A remote backend (`WHISPER_BACKEND=openai-api`) also works: Groq, OpenAI, or a self-hosted whisper.cpp server (see `docker-compose.whisper.yml`). See [Remote Whisper APIs](transcription.md#remote-whisper-apis) for the `.env` settings.

On an Apple Silicon Mac, `docker-compose.apple-silicon.yml` is the CPU configuration, with the remote backend pointing to a Parakeet server running natively on the Mac (untested). See [MinusPod on Apple Silicon](apple-silicon.md).

### Without an LLM

To run without a model, choose None under Settings > AI and transcription > LLM provider (or set `LLM_PROVIDER=none` in `.env`) and omit the provider keys. Transcription still runs, and the cuts described in [Choose a setup](#choose-a-setup) apply.

A fresh install with None finds little or nothing on a regular podcast feed until you mark ads with Add ad or confirm or adjust a marker. Those actions save patterns and audio fingerprints that cut the same ad in subsequent episodes. Confirm and adjust require word times for a span within a transcript segment (see the link below). SponsorBlock marks cover only YouTube feeds. See [Running without an LLM](llm-providers.md#running-without-an-llm) for how fingerprints are created and what is disabled.

### YouTube only, without transcription or AI

If you follow only YouTube sources, MinusPod can cut sponsor segments from community SponsorBlock marks with no LLM provider and no GPU. This recipe keeps Whisper idle: no setting removes the transcription backend from the image.

1. Use the CPU image (`docker-compose.cpu.yml`). No provider key is required:

   ```bash
   mkdir -p data
   docker compose -f docker-compose.cpu.yml up -d
   ```

   Open the setup page and complete the steps in the Quick Start.

2. Open Settings > General > YouTube and turn on **Enable YouTube feeds** (Default: off). Leave **Use YouTube captions as the transcript** on (Default: on) and **Transcribe when captions are missing** off (Default: off).
3. Disable **LLM fallback** (Default: on) and **Run the LLM pipeline when the watch ceiling passes** (Default: on) in Settings > General > YouTube, or per feed under the feed's YouTube section. With fallback enabled, an episode without marks goes to the LLM pipeline. With both disabled, it continues to wait for marks and is served unmodified once the watch ceiling passes.
4. Leave **Pass 1 detection** off for each feed (Default: off) so the LLM does not run on top of the marks.

With these settings, cuts come from SponsorBlock marks plus learned audio and text patterns. Whisper does not run: captions become the transcript, and a video with no captions is cut from its marks alone, without a transcript. The transcription backend runs only if you enable **Transcribe when captions are missing**. The LLM detection, boundary review, and verification stages do not run.

Creator chapters from the video are reused. For a video without them, chapters are generated with an LLM call when **Generate Chapters** is enabled. Without a provider, disable it in Settings > Output > Transcripts and chapters, or set the feed's chapter mode to Off.

For the full list of settings, see [YouTube Feeds](youtube-feeds.md).

### Intel hybrid CPU tuning (optional)

Intel CPUs from 12th gen onward split their cores into fast P-cores and slow E-cores. The thread pool behind `faster-whisper` ignores this split, so work can run on the slow E-cores. Capping the thread count and keeping work on the P-cores can help a lot. For example, one user reported a 30-minute episode dropping from roughly 20 minutes to less than a minute on an i7-13620H. More threads are not faster, so match the count to your hardware.

Two knobs, smallest change first:

1. Cap the OpenMP thread pool to your P-core count. This alone removes oversubscription:

   ```bash
   docker run -e OMP_NUM_THREADS=8 ... ttlequals0/minuspod:cpu
   ```

2. Pin the container to the P-cores so the scheduler cannot push work onto E-cores. Find the P-core IDs with `lscpu --all --extended` (the higher-clocked cores), then:

   ```bash
   # Docker
   docker run -e OMP_NUM_THREADS=8 --cpuset-cpus=0-11 ... ttlequals0/minuspod:cpu
   ```

   ```ini
   # Podman Quadlet (minuspod.container)
   [Container]
   Environment=OMP_NUM_THREADS=8
   CPUSetCPUs=0-11
   ```

   To bind threads instead of restricting the cgroup, use `OMP_PROC_BIND=close` with `OMP_PLACES=cores`.

Match `OMP_NUM_THREADS` and the cpuset range to your chip; the values above are for a 6 P-core part with 12 P-threads. The payoff depends on the CPU and model size. For sustained transcription, a remote Whisper API is better.

<details>
<summary>Build the CPU image locally</summary>

To modify `Dockerfile.cpu` or compile from source, uncomment the `build:` block in `docker-compose.cpu.yml` and run with `--build`:

```bash
docker compose -f docker-compose.cpu.yml up -d --build
```

</details>

---

[< Docs index](README.md) | [Project README](../README.md) | [Feature index](feature-index.md)
