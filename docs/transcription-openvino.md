# Intel GPU Transcription (OpenVINO)

[< Docs index](README.md) | [Project README](../README.md)

---

## Contents

- [How it fits together](#how-it-fits-together)
- [1. Compose setup](#1-compose-setup)
- [2. Port conflict](#2-port-conflict)
- [3. Pull the model and enable word timestamps](#3-pull-the-model-and-enable-word-timestamps)
- [4. Point MinusPod at it](#4-point-minuspod-at-it)
- [5. Verify the GPU is doing the work](#5-verify-the-gpu-is-doing-the-work)

This guide offloads Whisper transcription to an Intel GPU using [OpenVINO Model Server](https://docs.openvino.ai/2025/model-server/ovms_what_is_openvino_model_server.html) (OVMS) running alongside the MinusPod CPU image. MinusPod communicates with it as a remote OpenAI-compatible Whisper backend, so transcription runs on the GPU rather than the CPU.

It applies to the **CPU image** on an Intel host with an integrated or discrete GPU (roughly 6th-gen / 2015 and newer; 11th-gen and newer perform best). It does not apply to the NVIDIA GPU image, which uses local CUDA. MinusPod has no local OpenVINO device path: OVMS runs as a separate container reached over HTTP.

This setup was contributed and tested on Intel hardware by @upmcplanetracker in [issue #364](https://github.com/ttlequals0/MinusPod/issues/364).

## How it fits together

- A sidecar container runs `openvino/model_server:latest-gpu` with the host Intel GPU passed through.
- OVMS serves Whisper at an OpenAI-compatible endpoint (`/v3/audio/transcriptions`).
- MinusPod's Transcription backend points to that endpoint. MinusPod appends `/audio/transcriptions` to the configured base URL, so the base URL ends in `/v3`.
- A custom MediaPipe graph enables word-level timestamps, which MinusPod requires for precise ad-boundary detection.

## 1. Compose setup

Add a transcriber service alongside the `minuspod` service in [`docker-compose.cpu.yml`](../docker-compose.cpu.yml):

```yaml
  minuspod-transcriber:
    image: openvino/model_server:latest-gpu
    container_name: minuspod-transcriber
    hostname: minuspod-transcriber
    # Share minuspod's network namespace so the two talk over loopback
    network_mode: "container:minuspod"
    devices:
      - /dev/dri:/dev/dri          # pass through the Intel GPU
    user: "5000:5000"               # the image's built-in ovms user
    volumes:
      - ./openvino/models:/models:rw
    command:
      --config_path /models/config.json
      --rest_port 8001              # MinusPod already uses 8000 in this namespace
    environment:
      - TZ=America/New_York         # set your timezone
    restart: on-failure
    depends_on:
      - minuspod
```

**Container name.** `network_mode: "container:minuspod"` resolves by container name, and the included `docker-compose.cpu.yml` sets none. Add `container_name: minuspod` to the `minuspod` service, or use one of the [other networking options](#other-networking-options) below.

**GPU access.** The OVMS image has a built-in `ovms` user (UID and GID 5000). Running the sidecar as that user keeps root out of the container and still reaches the GPU (tested in issue #558). The model directory must be readable by UID 5000, so run the pull step below with the same `--user 5000:5000`. If the container cannot open `/dev/dri`, add the host's `render` group:

```yaml
    group_add:
      - "993"   # GID from: getent group render | cut -d: -f3
```

If there is no `render` group, use the device's group: `stat -c "%g" /dev/dri/render* | head -n1`. Root (`user: "0:0"`) works as a fallback (the original setup from issue #364) but gives the container more access than it requires.

**Startup order.** The transcriber joins MinusPod's network namespace, so MinusPod must start first. `depends_on` sets the order, and `restart: on-failure` covers a transcriber that starts before MinusPod has bound its socket.

**Podman.** Prefix image names with `docker.io/` (for example, `docker.io/openvino/model_server:latest-gpu`). `user: "5000:5000"` works under rootless Podman as well; if the UID remapping conflicts with the bind mount, use `user: "0:0"`.

### Other networking options

If a shared namespace does not fit your setup, drop `network_mode` and select one of the following:

1. **Shared bridge network.** Put both containers on the same Docker network and reach the transcriber by name: `http://minuspod-transcriber:8001/v3`.
2. **Published port.** Publish the transcriber's port (`ports: ["8001:8001"]`) and point MinusPod to the host's LAN address: `http://your-host-ip:8001/v3`. The transcriber can run on a separate machine from MinusPod this way.

## 2. Port conflict

MinusPod and OVMS both default to port 8000. In a shared network namespace, OVMS fails to bind with `Address already in use`. The `--rest_port 8001` flag above moves OVMS off 8000. If 8001 is also taken, select another free port and use it in the MinusPod settings later.

## 3. Pull the model and enable word timestamps

OVMS can auto-download a model on startup, but that mode rewrites the config on every boot. To keep word timestamps enabled, pull the model once, then serve it via a fixed config and custom graph.

### Step 1: Pull the model once

This downloads the pre-quantized `whisper-large-v3-turbo` weights (about 1.6 GB) from Hugging Face into `./openvino/models`, builds the repository layout, and exits without starting the server.

```bash
docker run --rm -it \
  --user 5000:5000 \
  --device /dev/dri \
  -v ./openvino/models:/models:rw \
  openvino/model_server:latest-gpu \
  --pull \
  --source_model OpenVINO/whisper-large-v3-turbo-int8-ov \
  --model_repository_path /models \
  --task speech2text \
  --target_device GPU \
  --overwrite_models
```

### Step 2: Write the server config

Create `./openvino/models/config.json`. The `name` is the friendly alias that MinusPod will send as the model; `base_path` points to the custom graph directory:

```json
{
    "model_config_list": [
        {
            "config": {
                "name": "whisper-large-v3-turbo",
                "base_path": "whisper-word-ts"
            }
        }
    ]
}
```

### Step 3: Write the custom graph

Create the graph directory and file:

```bash
mkdir -p ./openvino/models/whisper-word-ts
```

Put the following in `./openvino/models/whisper-word-ts/graph.pbtxt`. The `enable_word_timestamps: true` line is the part that matters for MinusPod:

```protobuf
# Custom graph - word timestamps on for MinusPod ad-boundary cutting
input_stream: "HTTP_REQUEST_PAYLOAD:input"
output_stream: "HTTP_RESPONSE_PAYLOAD:output"
node {
    name: "whisper-large-v3-turbo"
    calculator: "S2tCalculator"
    input_side_packet: "STT_NODE_RESOURCES:s2t_servable"
    input_stream: "LOOPBACK:loopback"
    input_stream: "HTTP_REQUEST_PAYLOAD:input"
    output_stream: "LOOPBACK:loopback"
    output_stream: "HTTP_RESPONSE_PAYLOAD:output"
    input_stream_info: {
        tag_index: 'LOOPBACK:0',
        back_edge: true
    }
    node_options: {
        [type.googleapis.com / mediapipe.S2tCalculatorOptions]: {
            models_path: "/models/OpenVINO/whisper-large-v3-turbo-int8-ov"
            target_device: "GPU"
            plugin_config: '{"NUM_STREAMS":"1"}'
            enable_word_timestamps: true
        }
    }
    input_stream_handler {
        input_stream_handler: "SyncSetInputStreamHandler",
        options {
            [mediapipe.SyncSetInputStreamHandlerOptions.ext] {
                sync_set {
                    tag_index: "LOOPBACK:0"
                }
            }
        }
    }
}
```

`models_path` points to the weights downloaded in Step 1. The server runs with `--config_path`, so it reads this graph as written.

### Step 4: Start the transcriber

```bash
docker compose -f docker-compose.cpu.yml up -d
```

Run `docker compose logs minuspod-transcriber`. A healthy start ends with the `whisper-large-v3-turbo` model available and the REST endpoint listening on port 8001.

## 4. Point MinusPod at it

In the MinusPod web UI, open **Settings**, expand **Transcription**, and set:

1. **Backend:** Remote API (OpenAI-compatible).
2. **API Base URL:** `http://127.0.0.1:8001/v3` (for the shared-namespace setup above; use the bridge or host-IP address if you chose a different networking option).
3. **Model Name:** `whisper-large-v3-turbo` (the alias from `config.json`).
4. **Skip FLAC Compression:** ON. MinusPod compresses chunks to FLAC by default, but OVMS has no FLAC decoder and expects raw WAV, so transcription fails unless this is enabled.

Before saving, click **Test connection** (see [Testing a remote endpoint](transcription.md#testing-a-remote-endpoint)). OVMS responds on every path, but only the versioned base (`/v3` here) accepts transcription requests. If Skip FLAC Compression is disabled, the test fails: enable it and test again.

Save. The same fields can be set on first boot with `WHISPER_BACKEND`, `WHISPER_API_BASE_URL`, `WHISPER_API_MODEL`, and `SKIP_FLAC_COMPRESSION`. After that, the UI is the source of truth.

## 5. Verify the GPU is doing the work

Install Intel's GPU monitor on the host:

```bash
# Debian / Ubuntu
sudo apt update && sudo apt install intel-gpu-tools

# Fedora / RHEL
sudo dnf install intel-gpu-tools
```

Run `sudo intel_gpu_top`, then reprocess an episode from the MinusPod dashboard. A short `ffmpeg` CPU spike appears while the audio is sliced, and then the `ovms` process drives the Render/3D engine toward 80 to 100%. That confirms the GPU is running the Whisper passes.

---

[< Docs index](README.md) | [Project README](../README.md) | [Feature index](feature-index.md)
