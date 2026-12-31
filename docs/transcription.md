# Transcription

[< Docs index](README.md) | [Project README](../README.md)

---

## Contents

- [Choosing between Whisper and Parakeet](#choosing-between-whisper-and-parakeet)
- [The transcription helper process](#the-transcription-helper-process)
- [Whisper (faster-whisper)](#whisper-faster-whisper)
  - [GPU compute type](#gpu-compute-type)
- [Parakeet](#parakeet)
- [Remote Whisper APIs](#remote-whisper-apis)
  - [whisper.cpp with Docker (NVIDIA GPU)](#whispercpp-with-docker-nvidia-gpu)
  - [whisper.cpp on Apple Silicon (native)](#whispercpp-on-apple-silicon-native)
  - [Parakeet on Apple Silicon (native)](#parakeet-on-apple-silicon-native)
  - [Intel GPU (OpenVINO Model Server)](#intel-gpu-openvino-model-server)
  - [AMD GPU (ROCm whisper.cpp)](#amd-gpu-rocm-whispercpp)
  - [Testing a remote endpoint](#testing-a-remote-endpoint)
  - [Groq](#groq)
  - [OpenRouter](#openrouter)
  - [OpenAI Whisper API](#openai-whisper-api)
- [Chunked transcription](#chunked-transcription)
- [Failover transcriber](#failover-transcriber)
- [Transcription language](#transcription-language)
- [Processing timeouts](#processing-timeouts)

MinusPod has four transcription backends. Select one with `WHISPER_BACKEND` or in Settings > Transcription > Backend. The setting names still say "whisper" for all of them.

| Backend | `WHISPER_BACKEND` | Runs where | Good at | Settings that apply |
|---|---|---|---|---|
| faster-whisper (Default) | `local` | In the container: CUDA in the GPU image, CPU in the CPU image | Proper names, sponsor names, promo codes; several model sizes | `WHISPER_MODEL`, `WHISPER_COMPUTE_TYPE`, `WHISPER_DEVICE`, language |
| Parakeet TDT 0.6B v3 (recommended) | `parakeet` | In the container via onnx-asr: CUDA in the GPU image, CPU in the CPU image | Speed on a GPU; fewer repetition loops | `WHISPER_DEVICE`, language |
| MLX Whisper (Apple Silicon Macs only) | `mlx-whisper` | In the native macOS app, on the Apple GPU via the mlx-whisper package | Whisper models at GPU speed on a Mac; faster-whisper has no Mac GPU path | `WHISPER_MODEL`, language |
| Remote API | `openai-api` | A separate server (whisper.cpp, Groq, OpenAI, OpenRouter, OpenVINO) | Hosts with no GPU; offloading to another machine | `WHISPER_API_BASE_URL`, `WHISPER_API_KEY`, `WHISPER_API_MODEL`, `whisperMaxAttempts` |

Every backend runs without a GPU.

A local model, from either local backend, unloads after sitting idle for the time set in Settings > Transcription ("Unload idle model after", 10 to 3600 seconds, Default: 1800). A longer idle time means fewer reloads but holds GPU memory longer.

- The timer does not wait for the queue to empty, so GPU memory is freed even while an episode is in detection or rendering.
- The next transcription waits while the [helper process](#the-transcription-helper-process) starts and loads the model, which takes a few seconds. The web server continues to respond.
- The dispatcher checks every 5 seconds while an episode is processing and every 30 seconds while the queue is empty. The unload may therefore come that much later than the configured time.

## Choosing between Whisper and Parakeet

Measured on a Tesla T4 across three episodes:

- Speed: Parakeet transcribed 1.8x to 2.5x faster than Whisper large-v3.
- Ad detection: results matched. Every ad found with both transcripts started and ended within 3 seconds of each other.
- Names: Parakeet is weaker on sponsor names and promo codes, so transcript normalization rules (Settings > AI and transcription > Transcript normalization) matter more with it.
- Fillers: Parakeet retains "uh" and "um" in the transcript.

Parakeet is the recommended local backend: a smaller model (0.6B parameters against 1.55B for Whisper large-v3) with faster transcription and matching detection results. `WHISPER_BACKEND` is still `local` (Default), so an existing install retains its transcriber until you set `WHISPER_BACKEND=parakeet` or select it in Settings > Transcription > Backend.

- Stay on faster-whisper for shows where sponsor names and promo codes drive detection and normalization rules do not cover them.
- Use the remote API backend when the host has no usable GPU.

## The transcription helper process

Both local backends run their model in a separate helper process, `python -m transcribe_helper`, not inside the web worker. A model load of about 6 to 7 seconds on a GPU host therefore does not freeze request threads.

- **One per instance.** The helper starts on the first local transcription and remains while the model is loaded. `ps` and `docker top` show one extra `python -m transcribe_helper` process then. The remote API backend never starts it.
- **Memory.** The helper holds the model's RAM and GPU memory, not the web worker. Idle RAM with the libraries imported and no model loaded was measured at 83 MB on one CPU test machine. It has not been measured in the GPU image, on arm64, or with a model loaded, so plan for the model sizes in [Installation](installation.md#memory-requirements).
- **Idle unload.** The helper exits and its GPU memory is freed. The next transcription starts a new helper and loads the model again.
- **Reloads wait for running work.** An unload, reload, device change, or model switch lets running transcriptions finish, then stops the helper. A new helper starts only after the old one is gone, so two models are never in memory at once.
- **Cancel.** A cancel stops a Parakeet transcription between 30-second windows and a Whisper transcription between segments, so the stop comes after the current window or batch. If the helper does not stop within 5 seconds and nothing else is running on it, it is killed, and the next transcription starts a new one. The run's own ffmpeg, ffprobe, and yt-dlp processes are stopped immediately, and a cancel made through another web worker is picked up within 15 seconds.
- **Crash.** If the helper exits during a transcription, that chunk or episode fails with a message giving the exit code or signal. The helper's last log lines go to the app log. The next transcription starts a fresh helper. The episode is retried under the normal retry limit of 4 failed attempts, then remains failed. Nothing falls back to loading the model in the web worker.
- **Unchanged.** Transcripts and settings are the same, with no new setting or environment variable. Parakeet model downloads and checks still run in the web worker before the helper loads the files.
- **Shutdown.** Stopping the app ends the helper, and a helper that loses its parent exits automatically.

## Whisper (faster-whisper)

This is the local backend (Default). It runs faster-whisper on CTranslate2, with the model set by `WHISPER_MODEL` (Default: `small` on GPU, `tiny` in the CPU image). `WHISPER_MODEL` and `WHISPER_COMPUTE_TYPE` apply to this backend only.

### CPU threads

**CPU threads** in Settings > Transcription sets how many threads faster-whisper uses on the CPU, from 0 to 64 (Default: 0). `WHISPER_CPU_THREADS` seeds it. 0 keeps the engine default of 4. More threads may be faster on a machine with more cores, and slower when those cores are busy.

- It has no effect when the selected device is CUDA, or on Parakeet or a remote backend. If a CUDA load falls back to the CPU, the count applies to that load.
- Changing it reloads the model on the next transcription and does not interrupt one already running.

### GPU compute type

CTranslate2 supports only certain compute types per GPU generation. Set `WHISPER_COMPUTE_TYPE` as an env var or in the dropdown in Settings > Transcription. `auto` (Default) selects `float16` on CUDA and `int8` on CPU. If `float16` fails at model init (common on Pascal GTX 10xx and Maxwell GTX 9xx), the server retries `int8_float16`, then `int8`, then `float32`, and logs the final active type. Any other explicit choice that fails raises an error.

Select a value that matches your GPU:

| GPU generation | Cards | Recommended value |
|---|---|---|
| Blackwell, Hopper, Ada, Ampere | RTX 50xx, H100/H200, RTX 40xx / L40, RTX 30xx / A100 | `auto` (float16) |
| Turing | RTX 20xx, GTX 16xx, T4 | `auto` (float16) |
| Volta | V100, Titan V | `auto` (float16) |
| Pascal (consumer) | GTX 1060 / 1070 / 1080 / 1080 Ti, Titan Xp | `int8` |
| Pascal P100, Jetson TX2 | P100, Jetson TX2 | `float32` |
| Maxwell | GTX 9xx, Titan X Maxwell | `float32` |

Sources:

- CTranslate2 compute-type support matrix: [opennmt.net/CTranslate2/quantization.html](https://opennmt.net/CTranslate2/quantization.html)
- Official NVIDIA CUDA compute-capability table: [developer.nvidia.com/cuda-gpus](https://developer.nvidia.com/cuda-gpus)

## Parakeet

NVIDIA Parakeet TDT 0.6B v3 is the recommended local transcription backend. It runs via ONNX Runtime inside the MinusPod container (CUDA in the GPU image, CPU in the CPU image), with no separate server.

Parakeet does not use compute types. It runs float32 on CUDA via ONNX Runtime and requires cuDNN, which the GPU image pins to the last release that still supports GTX 10-series and older cards (#988).

Parakeet works on RTX 50-series cards (confirmed on an RTX 5070, #990). Expect the first chunk after the model loads to be slow, about a minute in that report, probably a one-time kernel compile. Subsequent chunks ran in seconds.

Select it in Settings > Transcription > Backend with "Local (Parakeet TDT 0.6B v3)", or set:

```bash
WHISPER_BACKEND=parakeet
```

Use `WHISPER_DEVICE=cpu` with the CPU image or `WHISPER_DEVICE=cuda` with the NVIDIA image. The shipped Compose files pass these values from `.env`; existing saved settings take precedence over environment defaults.

Other Settings > Transcription controls for both local backends:

- **Device** (seeded by `WHISPER_DEVICE`): `auto` uses a GPU when one is usable, and `cpu` and `cuda` pin it. `cuda` is rejected when the container has no GPU. With `auto`, a GPU that is visible but fails to load the model falls back to CPU for that load with one warning. The process then continues to use CPU until the model is reloaded or the setting changes. A pinned `cuda` fails instead. Changing it reloads the local models on the next transcription and does not interrupt one already running.
- **Concurrent GPU decodes** (1 to 8, Default: 1, seeded by `GPU_TRANSCRIBE_MAX_CONCURRENT`): how many local transcriptions decode on the GPU at once. Applies from the next transcription.
- **Tail re-run minimum** and **Tail re-run maximum** (seconds, Default: 10 and 600): which untranscribed episode tails are transcribed again without voice-activity filtering. The second pass means a quiet ad break at the end still reaches ad detection.
- **Verification pass by default** (run (Default) or skip): moved here from Global defaults. Feeds can still override it.

The standby transcriber remains in the Failover section.

The first use downloads weights into `$HF_HOME/parakeet/nemo-parakeet-tdt-0.6b-v3`, normally `/app/data/.cache/parakeet/nemo-parakeet-tdt-0.6b-v3`. By default (`PARAKEET_QUANTIZATION=auto`), CPU uses int8 weights and CUDA uses the unquantized fp32 export. Set **Parakeet precision** in Settings > Transcription (`parakeetQuantization` / `PARAKEET_QUANTIZATION`) to `fp32` if int8 produces garbled or truncated output on older AVX2-only CPUs without VNNI (e.g., Intel Skylake), or `int8` to force quantized weights. Download sizes, RAM guidance, and the resource-measurement procedure are covered in [Installation > Parakeet sizing](installation.md#parakeet-sizing).

`python -m transcribe_helper --prefetch-parakeet [--quantization int8|fp32]` downloads the model ahead of time and prints one JSON progress event per line. If the directory contains a different revision, it also switches to the pinned one before it finishes. When the switch cannot run (offline, low disk space, no lock support), it logs a warning and still succeeds because a usable model is on disk.

The model revision is pinned to Hugging Face commit `96a516af41686ac16739edcdf3f3292d8cab5789` (the `onnx-asr-v0.13` tag). Subsequent revisions of the model repository include an int8 export that produces garbled, truncated transcripts on some CPUs ([onnx-asr#193](https://github.com/istupakov/onnx-asr/issues/193)), so MinusPod never follows the repository's latest revision.

After the first download, normal loads read the local copy and skip the network. When the copy is already the pinned revision, nothing is ever checked or downloaded. A copy of another revision, or one downloaded before the revision was recorded, is switched on its first model load, before any transcription uses it. That first transcription waits for the download: about 670 MB for int8 and about 2.5 GB for full precision. The log shows when the switch starts and how long it took.

- **Switch to the pinned revision.** The pinned files go into a staging directory alongside the model directory and replace the local copy only once every file is present. A failed or partial download leaves the local copy unchanged. If the directory also contains the other variant (int8 for CPU, full precision for CUDA), the switch preserves it: a variant already on the pinned revision is retained by hard link or copy, and one that is not is downloaded again in the same step.
- **Two workers.** The first worker to start the switch does the download. The others wait for it, up to 60 minutes, then load the pinned files.
- **Fallback.** If the switch cannot finish, MinusPod logs a single warning that names the reason and continues to transcribe with the model files already on disk. That worker process waits an hour before it tries again. The reasons are an unreachable hub, a failed or stalled download, too little free disk space for a second copy, `HF_HUB_OFFLINE`, a model directory that is a mount point or a symlink, a volume without file locks, and a wait for another worker that runs out. Fix the cause, and the next load after that hour switches, or delete the directory's contents so the next load runs the first download again.
- **Leftovers.** An interrupted switch can leave a `.staging` or `.old` directory alongside the model directory. The next load removes it.

To force a full re-download, delete the model directory. Deleting only the `.minuspod-complete-*.json` file makes the next load compare the files on disk with Hugging Face and fetch the ones that differ.

The decoder uses 30-second windows with a 2-second overlap. Longer inputs and concurrent processing can increase total system RAM use.

For an offline installation, first complete a transcription on a connected instance using the same device mode. Preserve the entire model directory, including external weights and vocabulary. A complete local copy lets the loader continue when a subsequent download attempt fails; an incomplete cache cannot. Keep the directory writable for normal model updates.

Parakeet v3 is multilingual and cannot be pinned to a language. With the transcription language set to `en`, words written in other scripts (Cyrillic, Greek, CJK, Arabic, and so on) are dropped before the transcript is built. The count is logged at INFO. With `auto` or a non-English language, nothing is dropped.

On CPU, Parakeet decodes its 30-second windows one at a time. Increase **Parallel decode workers** in Settings > Transcription (`parakeetCpuWorkers`, 1 to 16, Default: 1) to decode several at once on the same model. The change applies from the next transcription without a restart.

- On one 6-core i5-9500T with the int8 weights, 4 windows decoded a 10-minute excerpt 1.3x faster than 1 (same transcript). In that test, peak RAM increased by about 0.4 GB per extra window. Measure on your own host and leave room under any container memory limit. The log states the estimated extra RAM when the count changes.
- CUDA always decodes one window at a time, and the control indicates this when it has no effect.
- Docker Desktop on a Mac runs Parakeet on the CPU path, so the setting applies there. The gain on Apple Silicon has not been measured.

The faster-whisper model, compute type, and the API settings do not apply to this backend. Parakeet can also be the failover transcriber; see [Failover > Configuration reference](failover.md#configuration-reference).

On narrative shows with music beds (issue #834), Parakeet also produced fewer repetition loops than the Whisper large models.

The CPU image supports Linux arm64, including Docker on Apple Silicon, using the CPU provider. MinusPod does not select Metal or CoreML acceleration, and native macOS and Mac GPU performance have not been measured. For an accelerated external transcriber, use an OpenAI-compatible server with `WHISPER_BACKEND=openai-api`.

## MLX Whisper (Apple GPU)

MLX Whisper runs OpenAI Whisper models on the Apple GPU via the `mlx-whisper` package. It requires an Apple Silicon Mac; the package does not install anywhere else, so the option shows "not installed" in Settings > Transcription > Backend on other hosts. faster-whisper has no GPU path on a Mac, so this is the backend to select for Whisper models there. Parakeet remains the first-run backend on a Mac (Default on a Mac).

Select it in Settings > Transcription > Backend with "Local (MLX Whisper, Apple GPU)", or set:

```
WHISPER_BACKEND=mlx-whisper
```

- **Models.** It reads the same `WHISPER_MODEL` setting as faster-whisper. Supported values: `tiny`, `base`, `small`, `medium`, `large-v3`, `large-v3-turbo` (and `turbo`, the same model). Any other value fails the load with an error that lists these.
- **Cache.** Weights come from the `mlx-community` repositories on Hugging Face and download on first use into `$HF_HOME/hub`, like faster-whisper. With `HF_HUB_OFFLINE=1`, it uses only what is already cached. `python -m transcribe_helper --prefetch-mlx-whisper [--model NAME]` downloads the model ahead of time (default: `WHISPER_MODEL`) and prints one JSON progress event per line.
- **Device.** `WHISPER_DEVICE` does not apply. MLX always uses the Apple GPU, and Settings hides the device, compute type, and concurrent GPU decode controls for this backend.
- **One decode at a time.** The helper runs one MLX decode at a time, so two episodes share the GPU in turn.
- **Cancel.** The `mlx-whisper` library cannot be interrupted partway through a chunk. A cancel takes effect when the chunk ends, or after the helper is killed if it does not stop within 5 seconds.
- **Word timestamps.** Always enabled. The language setting is passed through; `auto` lets the model detect it.

MLX Whisper can also be the failover transcriber; see [Failover > Configuration reference](failover.md#configuration-reference).

## Remote Whisper APIs

The `openai-api` backend sends audio to any OpenAI-compatible transcription endpoint. A server may return a top-level `words` array without `segments`; MinusPod then splits the words into segments at sentence ends, pauses, and a length limit. The sections below cover common servers.

### whisper.cpp with Docker (NVIDIA GPU)

A ready-to-use compose file is provided at [`docker-compose.whisper.yml`](../docker-compose.whisper.yml). It runs [whisper.cpp](https://github.com/ggml-org/whisper.cpp) as a standalone GPU-accelerated transcription server.

**1. Download the model:**

```bash
git clone --depth 1 https://github.com/ggml-org/whisper.cpp
bash whisper.cpp/models/download-ggml-model.sh large-v3-turbo
mkdir -p models && mv whisper.cpp/models/ggml-large-v3-turbo.bin models/
```

Other models are available: replace `large-v3-turbo` with `tiny`, `base`, `small`, `medium`, or `large-v3`. See the [whisper.cpp models README](https://github.com/ggml-org/whisper.cpp/tree/master/models) for the full list.

**2. Start the server:**

```bash
docker compose -f docker-compose.whisper.yml up -d
```

**3. Configure MinusPod** (`.env` or `docker-compose.yml`):

```bash
WHISPER_BACKEND=openai-api
WHISPER_API_BASE_URL=http://whisper-server:8765/v1
WHISPER_DEVICE=cpu
```

If MinusPod and whisper-server are on the same Docker network, use the container name (`whisper-server`). If they are on separate hosts, use the host IP and the exposed port (`http://your-server:8765/v1`).

The `--dtw large.v3.turbo` flag enables word-level timestamps for precise ad boundary detection. `--no-flash-attn` is required alongside `--dtw` on every backend, CUDA and Apple Silicon (Metal) alike. Flash attention silently disables DTW (whisper.cpp logs `dtw_token_timestamps is not supported with flash_attn - disabling` at startup), so word-level timestamps are missing from the API response. On Metal it also produces zero-length and repeated segments, which appear as untranscribed holes that MinusPod has to re-transcribe.

`WHISPER_DEVICE=cpu` stops MinusPod from initializing a local CUDA GPU. MinusPod already preprocesses audio to 16kHz mono WAV, so the whisper.cpp `--convert` flag is not needed.

> **Warning:** If you add `--convert` for use with other clients, whisper.cpp writes temporary converted files to the current working directory. In Docker, the default CWD may not be writable, causing whisper.cpp to silently return empty transcription results (200 with 0 segments). Set `working_dir: /tmp` in your compose file or mount a writable volume if you need `--convert`.

### whisper.cpp on Apple Silicon (native)

whisper.cpp runs natively on Apple Silicon with Metal acceleration. Build from source or use Homebrew:

```bash
# Download model
git clone --depth 1 https://github.com/ggml-org/whisper.cpp
bash whisper.cpp/models/download-ggml-model.sh large-v3-turbo

# Build and run the server
cd whisper.cpp && make -j
./build/bin/whisper-server \
  --host 0.0.0.0 --port 8765 \
  --model models/ggml-large-v3-turbo.bin \
  --inference-path /v1/audio/transcriptions \
  --dtw large.v3.turbo \
  --no-flash-attn

# Configure MinusPod
WHISPER_BACKEND=openai-api
WHISPER_API_BASE_URL=http://host.docker.internal:8765/v1
WHISPER_DEVICE=cpu
```

> **Linux users:** Replace `host.docker.internal` with your host IP, or add `extra_hosts: ["host.docker.internal:host-gateway"]` to your Docker service definition.

### Parakeet on Apple Silicon (native)

> **Untested.** This setup was written from the server's documentation and source and has not been run on a Mac with MinusPod. Treat it as a starting point and report what you find.

Docker Desktop cannot give a container the Mac GPU or Neural Engine, so Parakeet cannot be accelerated inside the container. Instead, run a Parakeet server natively on the Mac and let MinusPod call it as a remote backend. [macos-speech-server](https://github.com/dokterbob/macos-speech-server) runs Parakeet TDT 0.6B v3 via FluidAudio on the Neural Engine. The server also exposes `POST /v1/audio/transcriptions`. The step-by-step guide, with its compose file, is [MinusPod on Apple Silicon](apple-silicon.md).

Other Mac Parakeet servers do not fit. The MLX-based `mlx-audio` server returns only `text` for Parakeet in `verbose_json`, and `parakeet-api` documents its word and segment timestamps as placeholders. `parakeet-ane-server` returns a single whole-clip segment with no words.

If word timings or accuracy are a concern, [whisper.cpp on Apple Silicon (native)](#whispercpp-on-apple-silicon-native) is the documented and better-understood Mac option.

### Intel GPU (OpenVINO Model Server)

On an Intel host with a capable integrated or discrete GPU, OpenVINO Model Server runs Whisper as a remote OpenAI-compatible backend with word-level timestamps, so transcription stops pinning every CPU core. See [Intel GPU Transcription (OpenVINO)](transcription-openvino.md) for the full setup.

### AMD GPU (ROCm whisper.cpp)

whisper.cpp's official images are CUDA-only. A community-contributed guide builds whisper.cpp against AMD ROCm and runs it as a remote OpenAI-compatible backend. It was tested on one AMD GPU by its contributor and is not built or tested by the project's CI. It also records CPU transcription speed measurements for whisper.cpp. See [AMD GPU Transcription (ROCm)](amd-whisper.md).

### Testing a remote endpoint

Only one path on a server accepts transcription requests, so the base URL path is easy to get wrong. The **Test connection** button under the API Base URL field (Settings > Transcription, backend set to Remote API) uploads a one-second generated audio sample. The button uses the same request that the real pipeline sends, so a pass means an actual episode upload will work. It uses the values in the form, saved or not.

The result separates three situations:

- Could not connect: nothing responded at that host and port. Check the address, the port, and that the server is running.
- Reachable, but the request failed. Either no transcription endpoint exists at that path (HTTP 404; OVMS responds only under its versioned base, such as `/v3`), or the endpoint rejected the request. Rejection examples: incorrect model name, missing API key. The message includes the server's response where it helps. If the connection succeeds but the server takes more than 30 seconds (common while a model cold-loads), the test indicates this rather than reporting the server as down.
- Connected: the endpoint accepted the sample and returned a transcription result.

The sample is uploaded in the format that a real episode uses: FLAC (Default), or WAV when Skip FLAC compression (Default: off) is enabled, so the test also catches a server that cannot decode FLAC.

A saved whisper API key is sent with the probe only when the tested URL points to the same server as the saved base URL. Save both the key and the base URL before testing a keyed endpoint.

### Groq

[Groq](https://groq.com) offers fast cloud-based whisper transcription:

```bash
WHISPER_BACKEND=openai-api
WHISPER_API_BASE_URL=https://api.groq.com/openai/v1
WHISPER_API_KEY=gsk_your_key_here
WHISPER_API_MODEL=whisper-large-v3-turbo
WHISPER_DEVICE=cpu
```

### OpenRouter

[OpenRouter](https://openrouter.ai) serves Whisper and other speech-to-text models through an OpenAI-compatible endpoint:

```bash
WHISPER_BACKEND=openai-api
WHISPER_API_BASE_URL=https://openrouter.ai/api/v1
WHISPER_API_KEY=sk-or-v1-your_key_here
WHISPER_API_MODEL=openai/whisper-large-v3-turbo
WHISPER_DEVICE=cpu
```

The transcription key is set separately from the LLM provider key, and the same OpenRouter key works for both. OpenRouter caps an upload at 25 MB, and MinusPod's 10-minute API chunks remain below that.

OpenRouter also lists `nvidia/parakeet-tdt-0.6b-v3`, the model that the local Parakeet backend runs. It has not been tested with MinusPod. MinusPod requests word timestamps, and which models return them varies by model and provider.

### OpenAI Whisper API

```bash
WHISPER_BACKEND=openai-api
WHISPER_API_BASE_URL=https://api.openai.com/v1
WHISPER_API_KEY=sk-your_key_here
WHISPER_API_MODEL=whisper-1
WHISPER_DEVICE=cpu
```

All settings can also be configured via the Settings UI under the Transcription section.

### Raw MP3 chunks

On a weak CPU, the loudness filters and re-encode that prepare each chunk can take longer than the upload budget. With **Send raw MP3 chunks** enabled (Settings > Transcription; Default: off), each chunk of an MP3 episode sent to a remote API is stream-copied from the original instead. Stream-copying takes seconds.

- Hosted Whisper models normalize audio themselves, but a self-hosted server that relies on MinusPod's loudness filters may transcribe quieter audio less well.
- Chunk edges fall on MP3 frame boundaries, about 26 ms.
- A copied chunk larger than 24 MB (a very high bitrate source) is re-encoded as usual so the API does not reject the upload.
- Other source formats and the local backend are unchanged.

API: `transcribeRawApiChunks` on `PUT /api/v1/settings/ad-detection`; `MINUSPOD_RAW_API_CHUNKS=true` sets the default.

## Chunked transcription

Episodes longer than one chunk are transcribed in pieces.

- Local faster-whisper sizes chunks from available GPU memory, or from available system memory on CPU. In a container with a memory limit (cgroup v1 or v2), system memory is the smaller of what the host reports and what is left under the limit. The log line "Calculated chunk duration" shows the result.
- Parakeet starts with 1,800-second outer chunks that overlap by 30 seconds, and decodes each through its 30-second windows.
- MLX Whisper uses the same 1,800-second outer chunks with a 30-second overlap, and Whisper itself steps through each chunk in 30-second windows.
- Remote API chunk sizes come from their separate settings. Chunks upload and transcribe concurrently, since there is no shared GPU to protect.

Each chunk is cut by its own ffmpeg pass, which also applies loudness
normalization and band-pass filtering. These CPU-bound passes run ahead of the
GPU: two extraction workers prepare upcoming chunks while the current one
transcribes. If a chunk hits GPU out-of-memory or an extraction timeout, the
chunk size is halved and the queued extractions are redone at the new size.

If transcription finishes without detecting speech anywhere in the episode, MinusPod marks it permanently failed with "No speech detected in audio" and skips automatic retries. This can happen with a music-only episode. If any chunk still failed and the others produced no segments, the episode follows the usual failure and retry rules.

## Failover transcriber

An optional standby transcriber takes over when the active backend is unreachable, times out, or an API backend rejects the request with 401, 402, 403, or 404. The standby transcriber is set under Settings > AI and transcription > Failover. On the API backend, `whisperMaxAttempts` (Settings > Transcription, 1 to 10, Default: 2) sets how many attempts a chunk receives before it counts as failed and the switch is considered. See [Failover](failover.md#what-happens-mid-run) for how a switch affects a chunk already in progress, and [Failover > Configuration reference](failover.md#configuration-reference) for every failover transcriber setting.

## Transcription language

faster-whisper and remote transcription requests use English (Default: `en`). Parakeet detects language itself; its `en` setting applies the script filter described [above](#parakeet). If you run a non-English show, select the language in Settings > Transcription or set `WHISPER_LANGUAGE` on first boot. Use `auto` for multilingual feeds; the model detects the language per request. Full list: [supported languages](https://whisper-api.com/docs/languages/). A feed can override the global choice with the **Language** select in Feed Settings; **Global default** follows it.

## Processing timeouts

Two timeouts apply to long-running jobs, both in Settings > Transcription:

- Soft timeout (Default: 60 minutes): a status entry older than this clears from the status display once SQLite confirms no live run owns it. Waiting entries older than the soft timeout drop from the status list. A live run whose heartbeat is that old is logged as a warning. It never stops a run.
- Hard timeout (Default: 120 minutes): the maximum time a run may take. It must be greater than the soft timeout.

A run older than the hard timeout stops at its next check, checked every 15 seconds.

- The episode is marked failed with `Processing stopped at the hard timeout of <N>s` and counts one retry. Partial output is removed, and the slot is freed.
- A user cancel that arrives first still counts as a cancel.
- If the processed audio was already published, the episode retains it and is not marked failed.
- The run's own ffmpeg, ffprobe, and yt-dlp processes are stopped.
- If the run has not ended 120 seconds later, MinusPod releases its slot anyway and logs an error with the stuck thread's stack. That episode cannot be restarted until the app restarts, and a start attempt returns `already_processing`.

A canceled run that never stops is released the same way, after the hard timeout plus 120 seconds. Its episode returns to pending with no retry counted, and cannot be restarted until the app restarts either. A request to the transcription helper is also capped at the hard timeout, and the helper is stopped when it is exceeded.

Long CPU runs can reach these limits, and the log names the setting to increase. Values are stored in the database and take effect immediately, including for running jobs. `PROCESSING_SOFT_TIMEOUT` and `PROCESSING_HARD_TIMEOUT` seed only fresh installs.

---

[< Docs index](README.md) | [Project README](../README.md) | [Feature index](feature-index.md)
