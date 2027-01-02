# Environment Variables

[< Docs index](README.md) | [Project README](../README.md)

---

## Contents

- [Standard](#standard)
- [Security](#security)
- [Advanced](#advanced)
- [Optional](#optional)
- [Deprecated](#deprecated)

After you edit `.env`, run `docker compose up -d` (for the CPU file, `docker compose -f docker-compose.cpu.yml up -d`). `docker compose restart` retains the old values. A fresh install requires no `.env` at all because the password, feed address, and encryption key are set in the browser. A value set here takes precedence over the same setting saved in the app.

**Standard** is what a typical deployment sets, **Security** is hardening, **Advanced** contains tuning knobs, and **Optional** contains opt-in features.

`WHISPER_LANGUAGE`, `WHISPER_COMPUTE_TYPE`, and the `VAD_GAP_*` variables seed only fresh installs; runtime values live in Settings > AI and transcription > Transcription (VAD at `GET/PUT /api/v1/settings`).

## Standard

| Variable | Default | Description |
|----------|---------|-------------|
| `ANTHROPIC_API_KEY` | _(none)_ | Claude API key (required when `LLM_PROVIDER=anthropic`, not needed for Ollama) |
| `LLM_PROVIDER` | `anthropic` | Default LLM provider: `anthropic`, `openrouter`, `openai-compatible`, `ollama`, `typesafe`, `systemone-compatible`, or `none`. `none` runs without an LLM and requires no key or model, so the key and model variables below are ignored. See [Running without an LLM](llm-providers.md#running-without-an-llm) |
| `OPENROUTER_API_KEY` | _(none)_ | OpenRouter API key (required when `LLM_PROVIDER=openrouter`) |
| `OPENAI_BASE_URL` | `http://localhost:8000/v1` | Base URL for OpenAI-compatible API (used only with non-anthropic providers) |
| `TYPESAFE_API_KEY` | _(none)_ | Provider A TypeSafe API key. Provider B uses its saved slot key. |
| `SYSTEMONE_API_KEY` | _(none)_ | Provider A System One-compatible API key. Provider B uses its saved slot key. |
| `SYSTEMONE_BASE_URL` | _(none)_ | Provider A compatible base URL. Provider B uses its saved slot base URL. Requests use `/systemone`; model discovery uses `/models`. Does not inherit `OPENAI_BASE_URL`. |
| `OPENROUTER_BASE_URL` | `https://openrouter.ai/api/v1` | OpenRouter API base URL. Override for private proxies or regional endpoints. |
| `ANTHROPIC_BASE_URL` | _(anthropic default)_ | Anthropic API base URL. Override for private proxies. |
| `OPENAI_API_KEY` | `not-needed` | API key for OpenAI-compatible endpoint (not required for Ollama or local wrappers). An empty value counts as unset. |
| `OPENAI_MODEL` | _(none)_ | Model ID that seeds `claude_model`, `verification_model`, and `chapters_model` whenever one of those settings is unset. No shipped default exists: **required for Ollama** (e.g., `qwen3:14b`) and needed for OpenAI-compatible or OpenRouter unless you select a model in Settings > AI and transcription > AI models. Once a setting has a stored value, the env var no longer affects it. Processing fails, with a message pointing to AI models, until every model setting is configured. There is no `LLM_MODEL` variable. |
| `BASE_URL` | _(unset)_ | Public URL for generated feed links. Optional: the address can be saved on the setup screen or under Settings instead. When set, it takes precedence over the saved address and locks the Settings field. With neither, links use `http://localhost:8000`. |
| `MEDIA_BASE_URL` | _(unset)_ | Second address for episode file links: audio, transcripts, chapters, chapter images, and the channel cover. Feed URLs and GUIDs do not change. When set, it takes precedence over the saved address and locks the Settings field. A feed key remains on the feed address unless Settings > Authenticated feeds > Send feed keys to the media address is enabled. See [Security and storage](security-and-storage.md#media-address-and-feed-keys). |
| `MINUSPOD_APP_BASE_URL` | _(unset)_ | Feed address supplied by an app launcher, used when none is saved in Settings. Unlike `BASE_URL`, it does not lock the field. The macOS app sets it; other installs leave it unset. |
| `MINUSPOD_APP_LOCAL_NAME` | _(unset)_ | The Mac's `.local` network name, for example `your-mac.local`. Set by the macOS app, not by you. Lets feed links follow the name that a device used and lets the pairing page offer it. |
| `MINUSPOD_APP_LAUNCHER_SECRET` | _(unset)_ | Random secret that the macOS app passes to its server on each launch. Set by the macOS app, not by you. Enables the phone pairing routes; with it unset, they return 404. |
| `UI_BASE_URL` | _(falls back to BASE_URL)_ | Public URL for UI links in webhooks (set if the UI is on a different domain than feeds) |
| `WHISPER_MODEL` | `small` (GPU), `tiny` (CPU image) | faster-whisper backend only. Model size. `tiny`, `base`, `small`, `medium`, `large-v3`, `turbo`, plus `.en` variants |
| `WHISPER_DEVICE` | `cuda` (GPU image), `cpu` (CPU image or source) | `cuda` or `cpu`; applies to both local backends. Set to `cpu` with the CPU image or remote backend. Seeds the **Device** setting in Settings > AI and transcription > Transcription (`auto`, `cpu`, or `cuda`); the stored setting takes precedence once saved. |
| `WHISPER_CPU_THREADS` | `0` | faster-whisper backend on the CPU only. Threads used for local transcription, 0 to 64. 0 keeps the engine default of 4. Seeds the **CPU threads** setting in Settings > AI and transcription > Transcription. The stored setting takes precedence once saved and applies from the next transcription without a restart. An invalid value is ignored, and 0 is used. |
| `GPU_TRANSCRIBE_MAX_CONCURRENT` | `1` | Local CUDA transcriptions allowed to decode at once, 1 to 8. Seeds the **Concurrent GPU decodes** setting in Settings > AI and transcription > Transcription; the stored setting takes precedence once saved and applies from the next transcription without a restart. |
| `WHISPER_BACKEND` | `local` (`parakeet` on macOS) | `local` (faster-whisper, in the container), `parakeet` (NVIDIA Parakeet TDT 0.6B v3, in the container), `mlx-whisper` (Whisper on the Apple GPU, Apple Silicon Macs only), or `openai-api` (remote HTTP server). `WHISPER_MODEL` applies to `local` and `mlx-whisper`; `WHISPER_COMPUTE_TYPE` applies to `local` only. `WHISPER_DEVICE` does not apply to `mlx-whisper`. See [Transcription](transcription.md). |
| `PARAKEET_QUANTIZATION` | `auto` | Weight precision for local Parakeet: `auto` (fp32 on CUDA, int8 on CPU), `int8`, or `fp32`. Use `fp32` on CPUs without VNNI where int8 gives garbled or truncated text. A saved setting takes precedence. See [Transcription](transcription.md). |
| `HF_HOME` | `/app/data/.cache` in both images (macOS: `~/Library/Caches/MinusPod/huggingface`) | Persistent model-cache root. Parakeet uses `parakeet/nemo-parakeet-tdt-0.6b-v3` beneath it. See [model storage and sizing](installation.md#parakeet-sizing). |
| `HF_HUB_OFFLINE` | _(unset)_ | Set to `1`, `on`, `yes`, or `true` to disable the Parakeet model update check, so a load never contacts Hugging Face after the first download. See [Transcription](transcription.md). |
| `WHISPER_API_BASE_URL` | _(none)_ | Base URL for OpenAI-compatible whisper API |
| `WHISPER_API_KEY` | _(none)_ | API key for whisper API |
| `WHISPER_API_MODEL` | `whisper-1` | Model name sent to whisper API |
| `WHISPER_LANGUAGE` | `en` | ISO 639-1 language code, or `auto`. |
| `MINUSPOD_RAW_API_CHUNKS` | `false` | `true` sets the default of the `transcribe_raw_api_chunks` setting: MP3 chunks for the API transcription backend are stream-copied, not decoded and re-encoded. Seeds only the default; a value saved in Settings > AI and transcription > Transcription takes precedence. See [Remote Whisper APIs](transcription.md#raw-mp3-chunks). |
| `WHISPER_COMPUTE_TYPE` | `auto` | faster-whisper backend only. `auto`, `float16`, `int8_float16`, `int8`, or `float32`. `auto` selects `float16` on CUDA and `int8` on CPU. See [GPU Compute Type](transcription.md#gpu-compute-type) for per-GPU recommendations. |
| `VAD_GAP_DETECTION_ENABLED` | `true` | `true` or `false`. Toggles the VAD gap detector, which cuts audio regions that Whisper's VAD dropped (sped-up disclaimers, distorted ad tails) that transcript-based detectors never see. Not surfaced in the UI. |
| `VAD_GAP_START_MIN_SECONDS` | `3.0` | Minimum pre-transcript gap (seconds) at episode start that the VAD detector will cut. Anything shorter is left unchanged. |
| `VAD_GAP_MID_MIN_SECONDS` | `8.0` | Minimum mid-episode untranscribed gap. Standalone mid-gaps still require both signoff-before and resume-after context to emit; gaps adjacent to a detected ad extend that ad in place regardless of this threshold. |
| `VAD_GAP_TAIL_MIN_SECONDS` | `3.0` | Minimum post-transcript gap at episode end that the VAD detector will cut when no postroll marker already covers it. |
| `OLLAMA_API_KEY` | _(none)_ | Ollama Cloud key. Leave unset for local. |
| `PODCAST_INDEX_API_KEY` | _(none)_ | PodcastIndex.org API key for podcast search |
| `PODCAST_INDEX_API_SECRET` | _(none)_ | PodcastIndex.org API secret |
| `LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING`, or `ERROR`. At `DEBUG`, the full prompts and LLM responses go to the `podcast.llm_io` logger, split into `(part i/n)` records under Docker's 16 KiB line limit. A merge suggestions call logs one `podcast.pattern_clusters` info line (cache use and timing) when it recomputed a cluster or took 500 ms or longer. |
| `LOG_FORMAT` | `text` | `text` or `json`. JSON prints one object per line with a `level` field and also applies to gunicorn's own access and error logs. Point a log shipper at that field: guessing the level from text mislabels any line containing "error". |
| `DATA_DIR` | `/app/data` (macOS: `~/Library/Application Support/MinusPod`) | Data storage directory. Aliases `DATA_PATH` and `MINUSPOD_DATA_DIR` are also honored. |
| `TZ` | `UTC` | Container timezone (e.g., `America/New_York`). When set to a valid IANA zone, seeds the `notification_timezone` setting that computes `timestamp_local` in webhook and email notifications. Override the setting at Settings > Data and security > Notifications, or `GET/PUT /api/v1/settings/notifications/timezone`, without changing `TZ`. |

## Security

| Variable | Default | Description |
|----------|---------|-------------|
| `MINUSPOD_MASTER_PASSPHRASE` | _(unset)_ | Unlocks the encrypted provider-key store. Optional. A fresh install with no password and no stored provider keys generates a key file in the data directory instead. The setup screen shows it once to back up. When set, it always takes precedence over the generated key. Setting it on an install that ran without one migrates plaintext rows to `enc:v1:` on the next boot. Losing the passphrase or key makes stored keys unrecoverable (env fallback still works). |
| `MINUSPOD_REQUIRE_AUTH` | `true` in Compose | Refuse the API until an application password is set. Direct source runs default to `false` for development compatibility. |
| `MINUSPOD_SETUP_TOKEN` | _(unset)_ | One-time header value for first-password setup. Optional. With it unset, first-time setup from a direct connection on loopback, `10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`, `169.254.0.0/16`, `::1`, `fc00::/7`, or `fe80::/10` requires no token. A generated one-time token is asked for through a reverse proxy (a request with `X-Forwarded-For` or `Forwarded`) or from any other address. That includes the carrier-grade NAT range `100.64.0.0/10` that Tailscale uses. The token is also asked for when `MINUSPOD_SETUP_TOKEN_REQUIRED` is true. MinusPod logs it once at startup (`docker compose logs minuspod`, or the console output or the `MINUSPOD_LOG_FILE` file without Docker) and deletes it when the password is set. A value set here takes precedence over the generated token. When set, every peer except direct loopback must send it as `X-MinusPod-Setup-Token`, including Docker bridge and other private addresses, whether or not `MINUSPOD_REQUIRE_AUTH` is enabled. Remove it after setup. |
| `MINUSPOD_SETUP_TOKEN_REQUIRED` | _(unset)_ | Set to `true` to require the generated setup token from every caller except a direct loopback connection, including callers on a private network. A `MINUSPOD_SETUP_TOKEN` value already requires it. |
| `FEED_AUTH_ENABLED` | `true` on a new install | Starting value of the Authenticated feeds setting. An existing install retains the value it already had, so an upgrade does not change it. A value saved in Settings takes precedence. Setting it `true` creates the feed key when there is none. [Culvert](culvert.md) requires it to be enabled. |
| `MINUSPOD_ALLOW_PUBLIC_PROCESSING` | `false` in Compose | Default for the "Start processing when an episode is played" setting: whether an unauthenticated podcast request can start processing an unprocessed episode. A value saved in Settings takes precedence. Authenticated feed credentials can start processing regardless. Direct source runs default to `true` for compatibility. |
| `SESSION_COOKIE_SECURE` | `auto` in Compose | `auto` (or unset) follows the feed address: an environment `BASE_URL` decides at startup. Otherwise, the cookie is Secure when the request is HTTPS or the saved feed address is https, so a saved http address never makes an HTTPS request non-Secure. Set `true` or `false` only when proxy termination makes that result incorrect; an explicit value always takes precedence. With `MINUSPOD_FEED_PORT` set, `BASE_URL` no longer affects this: the cookie is Secure only when the request itself is HTTPS. |
| `SESSION_COOKIE_SAMESITE` | `Strict` | Override to `Lax` only if a specific integration breaks. |
| `MINUSPOD_ENABLE_HSTS` | `false` | Set to `true` once the deployment is HTTPS-only. Do not enable it on a dual-protocol setup: HSTS pins browsers to HTTPS. |
| `MINUSPOD_URL_PREFIX` | empty | Serve the app under a reverse-proxy sub-path such as `/minuspod`, so the UI is at `/minuspod/ui/` and feeds at `/minuspod/<slug>`. `BASE_URL` must include the same prefix. The first segment cannot be `ui`, `api`, `episodes`, `health`, `opml`, or `login`. See [Sub-path hosting](DEPLOYMENT.md#sub-path-hosting). |
| `MINUSPOD_TRUSTED_PROXY_COUNT` | `0` | Reverse-proxy hops to trust when reading `X-Forwarded-For`; `1` behind Cloudflare, cloudflared, nginx, or Traefik. Leaving it at `0` behind a proxy breaks login lockout and per-IP rate limits. See [Client IP for login lockout](security-and-storage.md#client-ip-for-login-lockout). |
| `MINUSPOD_TRUSTED_PROXIES` | (empty) | Comma-separated IPs or CIDRs allowed to send `X-Forwarded-For`; read only when `MINUSPOD_TRUSTED_PROXY_COUNT` is above `0`. Empty trusts loopback and private ranges (`127.0.0.0/8`, `::1`, `10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`, `100.64.0.0/10`, `fc00::/7`). Forwarded headers from any other peer are ignored. Invalid entries are logged and skipped. |
| `SSRF_IP_PINNING` | `true` | Pin the resolved IP for outbound fetches so a DNS record that flips between check and connect cannot reach an internal target. Set `false` (or `0`, `no`, `off`) only to isolate a fetch failure that you suspect the pin causes. Provider SDK traffic is unaffected. See [Outbound request safety](security-and-storage.md#outbound-request-safety). |
| `MINUSPOD_ALLOW_PRIVATE_FEED_HOSTS` | `false` | Allow RSS feed sources on private, loopback, or LAN hosts. Off by default: feed URLs receive the strict SSRF check (DNS-resolved, private and metadata blocked). The check also runs on refresh so a stored URL cannot be rebound to an internal address. Set `true` only if you serve a feed from a private address (e.g., a LAN Audiobookshelf). |
| `MINUSPOD_PRIVATE_FEED_HOSTS` | unset | Comma-separated hostnames, IP addresses, and CIDR ranges (IPv4 or IPv6) that feed sources may reach on private addresses. Prefer it over `MINUSPOD_ALLOW_PRIVATE_FEED_HOSTS`, which allows every private address. Environment only. A hostname entry allows that exact name on any private address except loopback, link-local, and metadata. An IP or CIDR entry allows any host resolving entirely inside it. Loopback, link-local, unspecified, and cloud metadata addresses (169.254.169.254, 168.63.129.16, fd00:ec2::254) are allowed only by an exact single-address entry (a bare IP, /32, or /128), never by a wider range. A hostname or single-IP entry may end in `:port` (`nas.lan:8000`, `[fd00::5]:3000`) to also allow that one port; feed URLs are otherwise limited to ports 80, 443, 8080, and 8443. Enclosure, audio, and artwork fetches remain strict. Invalid entries are ignored with a startup warning. |

## Advanced

Env-backed rows seed the default of the stored setting named in the row. The stored value is editable at runtime in Settings and takes precedence over the env var.

| Variable | Default | Description |
|----------|---------|-------------|
| `PROCESSING_SOFT_TIMEOUT` | `3600` | Age after which a status entry with no live owner is cleared and waiting entries are dropped from the status list. A live run whose heartbeat is that old is logged as a warning. It never stops a run. Seeds fresh installs; runtime value lives in Settings > AI and transcription > Transcription. |
| `PROCESSING_HARD_TIMEOUT` | `7200` | Longest a run may take. A run past it stops at its next check, and the episode fails (one retry used); a run that does not stop within 120 seconds more has its slot force-released. Must exceed the soft timeout. Seeds fresh installs; runtime value lives in Settings > AI and transcription > Transcription. See [Processing timeouts](transcription.md#processing-timeouts). |
| `AD_DETECTION_MAX_FAILED_WINDOW_RATIO` | `0.25` | Fraction of a detection or verification pass's windows that may fail (LLM error, timeout) before the whole pass counts as failed. `1.0` accepts the pass unless every window failed. Seeds the `ad_detection_max_failed_window_ratio` setting, which is read on every pass, so editing it applies without a restart. A failed first pass fails the episode, which the retry ladder then picks up. A failed verification pass leaves the first-pass result and markers unchanged and records the second scan as incomplete rather than clean. The episode is not reprocessed automatically. |
| `REVIEWER_CALIBRATION_ON_CHANGE` | `true` | Run the reviewer calibration self-test when the reviewer model setting changes. Each run costs 8 LLM calls. Set to `false` to switch models without the check. Env-backed (`reviewer_calibration_on_change`). |
| `LOW_AD_YIELD_ACTION` | `nothing` | Action taken automatically when a pipeline-initiated run removes far less ad time than both the feed's recent average and the low end of its recent episodes. Actions: `nothing`, `redetect` (rerun detection from the stored transcript), `reprocess`, or `full`. Fires at most once per episode (a failed rerun still counts) and never for a manual reprocess. Env-backed (`low_ad_yield_action`); each feed can override it. |
| `EPISODE_LOG_RETENTION_DAYS` | `30` | Days to keep per-run pipeline logs, clamped to `[0, 365]`. `0` disables run log storage and lets the cleanup sweep delete what is already stored. Env-backed (`episode_log_retention_days`); each feed can opt in or out. |
| `EPISODE_LOG_LEVEL` | `debug` | Minimum level kept in a run log: `debug` or `info`. A run log keeps only what the server writes, so debug lines exist only when `LOG_LEVEL` is `DEBUG`. Env-backed (`episode_log_level`). |
| `DOWNLOAD_USER_AGENT` | _(a current Chrome string)_ | User-Agent sent when fetching audio, artwork, and chapters. Some hosts reject browser identifiers below a rolling version floor, which appears as a 403 on download. Env-backed (`download_user_agent`, Settings > Data and security > Outbound requests), so such a host requires no new image. |
| `FEED_USER_AGENT` | `PodcastAdRemover/1.0` | User-Agent sent when fetching RSS. Separate from the download UA because some feed hosts respond only to a declared podcast client. Env-backed (`feed_user_agent`, Settings > Data and security > Outbound requests). |
| `REVIEWER_AUDIO_ENABLED` | `false` | Let the ad reviewer attach short audio clips of each candidate ad to its review request. Off by default. When enabled, audio excerpts of candidate ads are sent to the configured review provider, and only after the audio probe returns `heard` for the review model. See [What is sent to the LLM provider](llm-providers.md#what-is-sent-to-the-llm-provider). Env-backed (`reviewer_audio_enabled`). |
| `REVIEWER_AUDIO_PADDING_SECONDS` | `30` | Seconds of audio before and after the reviewed span included in each clip, 5 to 60. Env-backed (`reviewer_audio_padding_seconds`). |
| `LOG_DOWNLOAD_QUERY` | `false` | Include URL query strings in download logs. The path and full redirect chain are logged either way. Enclosure queries frequently contain a signed CDN token or per-listener tracking ID. Enable this only when debugging a refusal because those values remain in your logs as long as you keep them. Env-backed (`log_download_query`, Settings > Data and security > Outbound requests). |
| `MAX_AUDIO_DOWNLOAD_MB` | `500` | Per-episode download size cap in MB. Increase it for very long or high-bitrate episodes (a 260-minute episode at 256kbps is about 500MB). Keep it finite: it stops a broken or malicious enclosure from filling the disk. Env-backed. |
| `MINUSPOD_MAX_ARTWORK_BYTES` | `26214400` (25 MB) | Cap on podcast artwork download size. Clamped to `[65536, 52428800]`. Env-backed. |
| `MINUSPOD_MAX_RSS_BYTES` | `209715200` (200 MB) | Cap on RSS response body size. Floor is 1 MB. Env-backed. |
| `MINUSPOD_RATE_LIMIT_DISABLED` | `false` | Set to `true`, `1`, or `yes` to disable the API rate limiter. For a throwaway instance such as the demo crawl backend; leave it disabled in a deployment. |
| `RATE_LIMIT_STORAGE_URI` | `memory-threadsafe://` | Flask-limiter storage backend. Default is per-worker; set to `redis://host:6379` and run a Redis sidecar for exact limits across workers. |
| `APP_UID` | `1000` | UID gunicorn runs as inside the container. Override to match host volume ownership. |
| `APP_GID` | `1000` | GID counterpart to `APP_UID`. |
| `GUNICORN_BIND` | `0.0.0.0:8000` | Listen address. Accepts a comma-separated list for multiple sockets. For dual-stack on rootless Podman, use `[::]:8000`, which also accepts IPv4 when the kernel keeps `bindv6only=0` (the default). Do not list both `0.0.0.0:8000` and `[::]:8000` on such a kernel: the second bind fails with `EADDRINUSE` and gunicorn exits. |
| `MINUSPOD_PORT` | `8000` | Port for the default listen address (`0.0.0.0:$MINUSPOD_PORT`). Useful for `network_mode: host` or several instances on one host. Ignored when `GUNICORN_BIND` is set. The container `EXPOSE` remains at `8000` (metadata only); the listen port follows this variable. |
| `MINUSPOD_FEED_PORT` | _(unset, off)_ | Second TCP port that serves only what podcast apps fetch: feeds, episode audio, transcripts, chapters, artwork, and the OPML export (GET and HEAD). Everything else on it, including `/ui`, the rest of `/api` and `/health`, returns an empty 404. Point a tunnel or port forward here. With `GUNICORN_BIND` unset, the app also binds `0.0.0.0:$MINUSPOD_FEED_PORT`; with it set, list an address on this port yourself or startup logs a warning. An invalid value, the same value as `MINUSPOD_PORT`, or a `GUNICORN_BIND` with no address on another port stops startup. TCP ports only. See [Feed-only port](security-and-storage.md#feed-only-port). |
| `MINUSPOD_CLIENT_PORT` | _(unset, off)_ | Third TCP port for listening apps. It serves the feed routes that the feed-only port serves, plus the client path (`/api/v1/client`). Everything else on it, including `/ui` and the admin API, returns an empty 404. The client path is not served via Culvert. With `GUNICORN_BIND` unset, the app also binds `0.0.0.0:$MINUSPOD_CLIENT_PORT`; with it set, list an address on this port yourself or startup logs a warning. An invalid value, or the same value as `MINUSPOD_PORT` or `MINUSPOD_FEED_PORT`, stops startup. TCP ports only. See [Client port](security-and-storage.md#client-port). |
| `MINUSPOD_LOG_FILE` | _(unset, console only)_ | Also write logs to this file, rotated at 10 MB with 5 backups. The parent directory is created. Use one worker (`GUNICORN_WORKERS=1`); with more, rotation is not coordinated between workers. |
| `MINUSPOD_YTDLP_PATH` | `/usr/local/bin/yt-dlp` | Path of the yt-dlp binary used as the baked copy. |
| `GUNICORN_WORKERS` | `2` | Worker count. Episode processing always runs in the background leader worker, so extra workers serve only the API, UI, and feeds. Fewer workers block the UI during RSS refresh; more multiply per-worker rate-limit counters (with `memory://`). |
| `MALLOC_ARENA_MAX` | `2` | Caps glibc malloc arenas per process, which keeps memory freed by processing from scattering. Override it in compose for a different cap. |
| `OPENBLAS_NUM_THREADS` | `1` | OpenBLAS thread count per process. The default avoids idle BLAS threads holding memory. Increasing it gains little: the app has one small matrix product (cue feature mel filterbank). |
| `GUNICORN_TIMEOUT` | `600` | Per-request hard timeout. |
| `GUNICORN_GRACEFUL_TIMEOUT` | `330` | Seconds between SIGTERM and SIGKILL on shutdown. |
| `GUNICORN_ACCESS_LOG` | `-` (stdout) | Where the access log goes. Set it empty to disable it, or to a file path to write there. |
| `GUNICORN_ERROR_LOG` | `-` (stderr) | Where the server error log goes. Set it empty to disable it, or to a file path to write there. |
| `MINUSPOD_STOP_GRACE_PERIOD` | `360s` | Compose container shutdown grace. Keep it longer than `GUNICORN_GRACEFUL_TIMEOUT`. |
| `MINUSPOD_BIND_ADDRESS` | `0.0.0.0` | Host address used by the Compose port mapping. Set `127.0.0.1` when a local reverse proxy, VPN, or wrapper is the only intended entry point. |
| `SECRET_KEY` | _(auto-generated)_ | Flask session signing key. If unset, a random value is generated and stored in the SQLite `settings` table. Set it explicitly only for a custom deployment. Rotating it invalidates every existing session. |
| `SESSION_LIFETIME_HOURS` | `24` | Idle length of a normal session, in hours (1 to 8760). Each use restarts the period. |
| `SESSION_REMEMBER_DAYS` | `30` | Idle length in days (1 to 365) of a session that selects "Remember me" at sign-in. |
| `OMP_NUM_THREADS` | _(library default)_ | Caps OpenMP threads for local `faster-whisper` CPU transcription. On hybrid Intel CPUs, the default may push work onto the slow E-cores; set it to your performance-core count (more threads is not faster). No effect with a remote Whisper API or on GPU. See [Installation](installation.md#intel-hybrid-cpu-tuning-optional). |

`SESSION_LIFETIME_HOURS` and `SESSION_REMEMBER_DAYS` give the starting values. A value saved in Settings > Data and security > Security takes precedence and applies without a restart.

### LLM stage tunables

Every per-stage LLM control in Settings > AI and transcription > LLM tunables has a matching env var: the setting key in uppercase. The variable sets the control's default, a value saved in Settings takes precedence, and the control shows which variable supplied the default. An unset variable leaves the built-in default. See the annotated list in [`.env.example`](../.env.example) and the [configuration guide](configuration.md#configuration).

The stage prefixes are `DETECTION_`, `VERIFICATION_`, `REVIEWER_`, `CHAPTER_BOUNDARY_`, and `CHAPTER_TITLE_`. Each uses the same four suffixes:

| Suffix | Type | Range / values |
|--------|------|----------------|
| `_TEMPERATURE` | float | 0.0 - 2.0 |
| `_MAX_TOKENS` | int | 128 - 32768 |
| `_REASONING_BUDGET` | int | 1024 - 65536 (Anthropic extended thinking) |
| `_REASONING_LEVEL` | enum | `none`, `low`, `medium`, `high` (non-Anthropic providers) |

Examples: `DETECTION_TEMPERATURE`, `VERIFICATION_MAX_TOKENS`, `REVIEWER_REASONING_LEVEL`. Two legacy names still resolve: `AD_DETECTION_MAX_TOKENS` (alias of `DETECTION_MAX_TOKENS`) and `REVIEW_MAX_TOKENS` (alias of `REVIEWER_MAX_TOKENS`).

## Optional

| Variable | Default | Description |
|----------|---------|-------------|
| `STREAM_JIT_ENABLED` | `false` | Streaming JIT: requests for unprocessed episodes hold the requesting HTTP session open and send cut (processed, ad-free) audio as it becomes ready. See [How it works > Streaming JIT](how-it-works.md#streaming-jit). |
| `STREAM_FOLLOWUP_ENABLED` | `true` | Streaming JIT: whether a normal run follows a finished stream. `false` keeps the streamed audio as the episode. A failed stream still receives the run. |
| `STREAM_SLOTS` | `1` | Streaming JIT: how many stream runs may run at once, in their own lane apart from normal processing and not held by the processing schedule. `0` disables streaming. Range 0 to 8. |
| `STREAM_BITRATE` | `auto` | Streaming JIT: MP3 bitrate of the preview. `auto` follows the Audio bitrate setting; `64k`, `96k`, or `128k` fix it. |
| `STREAM_CHUNK_SECONDS` | `60` | Streaming JIT: length of each chunk, 60 to 600 seconds. |
| `STREAM_FIRST_CHUNK_SECONDS` | `30` | Streaming JIT: length of the first chunk, 0 to 600 seconds. 0 uses `STREAM_CHUNK_SECONDS`; otherwise the value is held between 10 seconds and the chunk length. |
| `STREAM_HOLDS_PER_WORKER` | `4` | Streaming JIT: stream connections one web worker holds at once, 1 to 64. |
| `TUNNEL_TOKEN` | _(none)_ | Cloudflare tunnel token. See [Before enabling the tunnel profile](security-and-storage.md#before-enabling-the-tunnel-profile). |
| `SENTRY_DSN` | _(none)_ | Opt-in Sentry. Requires `sentry-sdk` installed. Headers, cookies, CSRF tokens, and credential-like query params are scrubbed before sending; no performance tracing. |
| `MINUSPOD_RELEASE` | _(none)_ | Optional release tag forwarded to Sentry. |
| `SENTRY_ENVIRONMENT` | `production` | Environment tag forwarded to Sentry. |

## Deprecated

| Variable | Description |
|----------|-------------|
| `RETENTION_PERIOD` | Legacy minutes-based retention. Auto-converted to days on first startup. Use the Settings UI or `PUT /api/v1/settings/retention` instead. |

---

[< Docs index](README.md) | [Project README](../README.md) | [Feature index](feature-index.md)
