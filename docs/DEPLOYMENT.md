# Deployment Runbook

[< Docs index](README.md) | [Project README](../README.md)

---

## Contents

- [Prerequisites](#prerequisites)
- [Supported topology](#supported-topology)
- [Minimum production environment](#minimum-production-environment)
- [Health monitoring](#health-monitoring)
- [Common issues](#common-issues)
- [Backup and recovery](#backup-and-recovery)
- [SQLite diagnostics](#sqlite-diagnostics)
- [Updating](#updating)
- [Upgrading from 2.x to 3.0](#upgrading-from-2x-to-30)
- [Logs](#logs)
- [Resource usage](#resource-usage)
- [Cloudflare tunnel](#cloudflare-tunnel-optional)
- [Upload size behind a proxy](#upload-size-behind-a-proxy)
- [Security notes](#security-notes)

This runbook covers running MinusPod in production. For a first-time install, see [Installation](installation.md); for every environment variable, see [Environment Variables](environment-variables.md).

## Prerequisites

- Docker (NVIDIA runtime for the GPU image; not required for the CPU image)
- 8 GB RAM minimum; 16 GB+ recommended for `medium` or `large-v3` faster-whisper models or long episodes
- CUDA-capable GPU with NVIDIA driver 525 or newer (GPU image only; the CPU image requires none). An older driver surfaces as a CUDA init error on the first transcription.
  - Whisper (CTranslate2) runs on Maxwell (GTX 9xx) through Blackwell (RTX 50xx).
  - Parakeet (ONNX Runtime) runs on Maxwell through Blackwell, with RTX 50-series confirmed on one card, an RTX 5070 (#990).
  - The GPU image pins cuDNN 9.10.2, the last release that supports cards older than Turing. Pre-Turing cards keep GPU Parakeet only when the image remains on that cuDNN line.
- An LLM API key (Anthropic, OpenRouter, OpenAI-compatible, or an Ollama instance), or `LLM_PROVIDER=none` to run without an LLM ([details](llm-providers.md#running-without-an-llm))

The GPU image is `ttlequals0/minuspod:<version>` and `:latest`. The CPU image is `ttlequals0/minuspod:<version>-cpu` and `:cpu`. See [Installation](installation.md) for variant selection.

## Supported topology

The supported topology is a single MinusPod container with multiple gunicorn workers and a single local persistent `data` volume. For more transcription capacity, put remote transcription replicas behind their own endpoint.

Multiple MinusPod containers or hosts sharing the same SQLite database and data directory are not supported. Redis can share rate limits across workers or hosts, but it does not make the database, process ownership records, or file operations safe for multiple app containers.

## Minimum production environment

Nothing is required in `.env` on day one: the password, feed address, and encryption key are set in the browser. The following values can be set up front:

| Variable | Why |
|----------|-----|
| `ANTHROPIC_API_KEY` (or other provider key) | Required for LLM ad detection. Not required with `LLM_PROVIDER=none`, which uses only the detectors that require no model. See [Running without an LLM](llm-providers.md#running-without-an-llm). |
| `BASE_URL` | Public URL embedded in generated RSS feeds. Optional: it can be saved on the setup screen or in Settings. When set here, it takes precedence and locks that field. |
| `MINUSPOD_MASTER_PASSPHRASE` | Encrypts provider keys and downloadable backups at rest. Optional: a fresh install generates its own key and displays it during setup. Store whichever you use separately from the backup. |

Behind a reverse proxy or Cloudflare tunnel, also set:

- `MINUSPOD_TRUSTED_PROXY_COUNT=1` (higher for multi-hop chains); see [Client IP for login lockout](security-and-storage.md#client-ip-for-login-lockout).
- `MINUSPOD_TRUSTED_PROXIES` to the proxy's address (default: loopback and private ranges).
- `MINUSPOD_BIND_ADDRESS=127.0.0.1` when the proxy is the only entry point.

## Sub-path hosting

To serve MinusPod at `https://host/minuspod/` rather than the host root, set `MINUSPOD_URL_PREFIX=/minuspod` and make `BASE_URL` end with the same prefix, for example, `BASE_URL=https://host/minuspod`. The UI is then at `/minuspod/ui/`, the API at `/minuspod/api/v1/`, and feeds at `/minuspod/<slug>`. No rebuild is required.

The app works whether or not the proxy strips the prefix. Apache, forwarding the prefix unchanged:

```apache
ProxyPass /minuspod/ http://127.0.0.1:8000/minuspod/
ProxyPassReverse /minuspod/ http://127.0.0.1:8000/minuspod/
```

nginx, forwarding the prefix unchanged (a `proxy_pass` with a URI part such as `http://127.0.0.1:8000/` strips it, which also works):

```nginx
location /minuspod/ {
    proxy_pass http://127.0.0.1:8000;
    proxy_set_header Host $host;
    proxy_set_header X-Forwarded-Proto $scheme;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
}
```

- A proxy must send `X-Forwarded-For`; without it, a request that reaches MinusPod from the proxy's own host may look like a direct connection.
- `BASE_URL` must include the prefix. Startup logs a warning when it does not, and feed URLs are incorrect until it does.
- Adding a prefix to an existing install changes feed GUIDs the same way any other `BASE_URL` change does, so subscribers may see the feed as new.
- The container healthcheck continues to call the unprefixed `/api/v1/health`, which the app still responds to.
- The first prefix segment cannot be `ui`, `api`, `episodes`, `health`, `opml`, or `login`.

## Health monitoring

```bash
# Check health (no auth required)
curl http://localhost:8000/api/v1/health

# Expected response
{
    "status": "healthy",
    "checks": {
        "database": true,
        "storage": true,
        "llm_model_configured": true
    },
    "version": "X.Y.Z"
}
```

The endpoint returns 200 with `"status": "healthy"` when the database and the data directory are usable, and 503 with `"status": "unhealthy"` when `checks.database` or `checks.storage` is false. The container healthcheck relies on this. Inspect the container logs to find the cause. `checks.llm_model_configured` is informational: it never changes `status` and is always true with `LLM_PROVIDER=none`. For a liveness probe that never touches the database, use `GET /api/v1/health/live`, which returns 200 `{"status": "ok"}` whenever the process runs.

## Common issues

### Episode stuck in processing

```bash
# Authenticate once; this saves the session and CSRF cookies
curl -sS -c cookies.txt -X POST http://localhost:8000/api/v1/auth/login \
  -H 'Content-Type: application/json' \
  --data '{"password":"your-application-password"}'

# Check current processing status
curl -b cookies.txt http://localhost:8000/api/v1/status

# Cancel stuck episode
CSRF=$(awk '$6 == "minuspod_csrf" { print $7 }' cookies.txt)
curl -b cookies.txt -H "X-CSRF-Token: $CSRF" -X POST \
  http://localhost:8000/api/v1/feeds/{slug}/episodes/{id}/cancel

# Or restart the container
docker-compose restart
```

Cancellation works across gunicorn workers. A request may return HTTP 202 while the owner reaches its next cancellation check, and the episode resets once that worker stops. If the worker dies, the next startup or admission pass marks the run interrupted and returns the episode and queue row to pending without using a retry attempt.

### Out of memory

First distinguish exhausted system RAM from CUDA VRAM using container logs, `docker stats minuspod`, and `nvidia-smi` on NVIDIA hosts.

| Backend | Action |
| --- | --- |
| faster-whisper | Reduce the model size in Settings > AI and transcription > Transcription. `WHISPER_MODEL` seeds unset settings; editing it does not replace a saved choice. |
| Parakeet | The model size is fixed. `WHISPER_MODEL=tiny` and Whisper compute-type changes have no effect. Free memory used by other workloads, use the CPU image with `WHISPER_DEVICE=cpu`, or select a remote transcriber. |
| Remote API | Check memory on the transcription server as well as MinusPod. Reduce request or episode concurrency in the Whisper Pool settings when enabled. |
| Any backend | Increase the container memory limit only if the host has capacity. Include audio buffers and any local LLM in the budget. |

See [Installation > Parakeet sizing](installation.md#parakeet-sizing) and [resource measurement](installation.md#checking-resource-use) for capacity guidance. Episode duration alone does not establish peak memory.

A worker killed by the kernel's OOM handler is recovered at the next restart or maintenance pass. A failed full or LLM reprocess keeps the episode's previous results.

### Claude API errors

- Rate limited: Exponential backoff is built in; wait 60s.
- Authentication: Check that ANTHROPIC_API_KEY is valid.
- Timeout: The episode may be too long; try smaller segments.

### GPU not detected

```bash
# Check NVIDIA runtime
docker info | grep -i nvidia

# Check GPU visibility in container
docker compose exec minuspod nvidia-smi
```

If no GPU is available, set `WHISPER_DEVICE=cpu` (slower but works).

## Backup and recovery

Scheduled backups are under Settings > Data and security > Scheduled backups and are disabled by default. They create private, plaintext SQLite snapshots. A destination within a directory that MinusPod serves over HTTP is rejected when saved and on every run, and Back up now returns 409 with the reason. The API path below creates an encrypted envelope when a master passphrase is configured.

### On-demand SQLite backup (API)

```bash
# Authenticated download via the API. Rate-limited to 6 requests/hour.
curl -sS -b cookies.txt \
  -o minuspod-backup-$(date +%Y%m%d-%H%M%S).db.enc \
  http://localhost:8000/api/v1/system/backup
```

When an encryption key exists (`MINUSPOD_MASTER_PASSPHRASE` or the generated key), new downloads use the self-contained `MPBK02` envelope and require the passphrase that created them. Legacy `MPBK01` downloads also require an intact database from the same instance. See [restore and passphrase rotation](security-and-storage.md#restore-and-passphrase-rotation). Append `?encrypted=false` only when another protection layer covers the plaintext file. A script can send an [API token](api-and-webhooks.md#api-tokens) rather than the cookie; a token can download only encrypted backups.

### Manual filesystem backup

```bash
# Stop the container to flush any in-flight writes
docker-compose stop

# Snapshot the data directory (database, processed audio, status file)
tar -czvf minuspod-backup-$(date +%Y%m%d).tar.gz data/

docker-compose start
```

### Restore

Stop the service with `docker-compose stop`, then follow [Restore and passphrase rotation](security-and-storage.md#restore-and-passphrase-rotation). Migrations run on startup and support an older snapshot.

## SQLite diagnostics

Settings > Data and security > Database stats displays journal mode, busy timeout, database and WAL sizes, free pages, slow statements, long transactions, and commit timing. Counters cover the responding worker process and reset when it restarts.

Run a passive checkpoint from that panel or with `POST /api/v1/system/database/checkpoint`. A successful response returns `logPages`, `checkpointedPages`, and `durationMs`. HTTP 409 with `busy: true` means active readers prevented a complete checkpoint; the WAL is not corrupted or discarded.

## Updating

```bash
# GPU image
docker pull ttlequals0/minuspod:latest
docker-compose up -d

# CPU image
docker pull ttlequals0/minuspod:cpu
docker-compose -f docker-compose.cpu.yml up -d
```

Database migrations run automatically on startup. Take a backup (see above) before pulling a major version.

Rolling back to 2.101.34 is not supported, but it does not corrupt data. If the LLM provider was set to None, set a real provider before rolling back: the older version does not know `none` and falls back to the Anthropic client. The older version ignores match history and waveform peaks files written by the newer version.

The shipped Compose files allow 360 seconds for container shutdown. Keep `MINUSPOD_STOP_GRACE_PERIOD` longer than `GUNICORN_GRACEFUL_TIMEOUT` (330 seconds), which must outlast `MINUSPOD_SHUTDOWN_DRAIN_SECONDS` (300 seconds). Shutdown stops new admission and gives active processing that drain window before workers exit. Interrupted work remains pending for recovery.

Portainer and similar stack managers keep a saved Compose definition that pulling a repository file or image does not update. When an upgrade changes settings such as `stop_grace_period`, copy the change into the live stack before redeploying.

## Upgrading from 2.x to 3.0

This section extends [Backup and recovery](#backup-and-recovery). Listening data moves from one shared set of tables to one set per profile.

Back up the database before the first start on 3.0. The automatic snapshot described below does not replace a backup.

- The first start on 3.0 takes a database snapshot before it changes the listening tables. The file is named `pre-3.0-migration-<timestamp>-<pid>-<id>.db` and is placed in the `backups` folder of the data directory.
- Existing listening data moves to the first profile, `owner`.
- The first profile follows every existing feed through MinusPod, so its library starts with the shows that the server already has. A profile that an administrator creates later follows nothing until its app follows or matches shows.
- A feed that an administrator adds later in the web UI, or through the admin API, is followed by the first profile. A feed that a paired device adds is followed by that device's profile only.
- If the migration fails, the previous tables are unchanged and the server does not start. The log names the backup file. Correct the cause and restart the server.
- A database that 3.0 migrated cannot be opened by 2.x. To return to 2.x, stop the server and restore the snapshot in place of the database. Changes made on 3.0 are lost.
- A 2.x sync client cannot sync again until a device is paired. See [Client API](api-and-webhooks.md#client-api) for pairing.
- The web player no longer records listening. It retains its resume position only in the browser.

## Logs

```bash
# View all logs
docker compose logs minuspod

# Follow logs
docker compose logs -f minuspod

# Last 100 lines
docker compose logs --tail 100 minuspod
```

## Resource usage

Use the [installation sizing tables](installation.md#memory-requirements) as the capacity reference. Whisper estimates do not apply to Parakeet or a separate transcription server, and model disk size is not runtime memory use.

Measure cold startup and a complete episode with [the resource-check procedure](installation.md#checking-resource-use), counting other GPU users and local LLMs.

## Cloudflare tunnel (optional)

For remote access without port forwarding, set `TUNNEL_TOKEN` and `MINUSPOD_TRUSTED_PROXY_COUNT=1` in `.env`, then run `docker-compose --profile tunnel up -d`. Setup steps and what breaks without the proxy count are covered in [Remote access and security](security-and-storage.md#remote-access-and-security). To keep the web UI and API off the tunnel, set `MINUSPOD_FEED_PORT` and point the tunnel to it. See [Feed-only port](security-and-storage.md#feed-only-port).

### Upload size behind a proxy

MinusPod's own limit is the Max upload size setting (default 1024 MB; see [Local upload size limit](configuration.md#local-upload-size-limit)). A proxy in front of it may reject a larger upload first, before it reaches MinusPod.

- Cloudflare caps request bodies at 100 MB on the Free, Pro, and Business plans and returns its own 413. Uploads larger than that require a direct route: a VPN, a LAN address, or an Enterprise plan.
- nginx defaults `client_max_body_size` to 1 MB. Match it to the MinusPod setting:

```nginx
location / {
    client_max_body_size 1g;
    proxy_request_buffering off;
}
```

- Traefik and Caddy do not cap request body size by default.

### Media address for a proxy or CDN

To serve episode files through a proxy or CDN and keep feeds on the server address, set a media address. Feed URLs, GUIDs, and episode IDs do not change.

1. Configure the proxy or CDN to forward every request to the feed routes of this server. Point it at the feed-only port (`MINUSPOD_FEED_PORT`) if one is configured. It must pass range requests and the query string.
2. In Settings > Authenticated feeds, enter the address in **Media address**, for example `https://media.example.com`, and select **Save media address**. Alternatively, set `MEDIA_BASE_URL`, which locks the field.
3. Select **Test media address**. It fetches one public file through both addresses and reports a mismatch in status, type, or length, or an address that does not answer.
4. If Authenticated feeds is enabled, file links contain a feed key, and keys remain on the feed address by default. Those links do not yet move.
5. Confirm control of the media host. It receives every feed key in the links it serves. Then enable **Send feed keys to the media address**. Changing the address to another host turns the switch off again.
6. Keep the previous host working for a time after a change. A podcast app retains the links it has until it fetches the feed again.

See [Security and storage > Media address and feed keys](security-and-storage.md#media-address-and-feed-keys).

## Security notes

- Provider API keys are encrypted at rest when an encryption key exists: your own `MINUSPOD_MASTER_PASSPHRASE`, or the key that a fresh install generates. An older install that ran without one keeps plaintext keys in the SQLite DB until you set the passphrase. See [Provider key encryption](security-and-storage.md#provider-key-encryption).
- Password, setup token, and public-processing policy: see [Security recommendations](security-and-storage.md#security-recommendations), [Provider admission controls](security-and-storage.md#provider-admission-controls), and [Environment Variables](environment-variables.md#security).
- Bind `MINUSPOD_BIND_ADDRESS=127.0.0.1` when a local proxy, VPN, or wrapper is the only intended entry point.
- `SESSION_COOKIE_SECURE=auto` follows the feed address: an environment `BASE_URL` determines it; otherwise, the cookie is Secure when the request is HTTPS or the saved feed address is https. Set it explicitly only for an unusual proxy setup.
- RSS URLs are public by default. Authenticated Feeds adds an existing global credential or a revocable key scoped to one feed. Treat every credential-bearing URL like a password.
- Cloudflare Tunnel or a VPN is recommended for remote access. Direct port forwarding works but skips Cloudflare's WAF.
- The compose file runs the container with `no-new-privileges` and `cap_drop: ALL`. It then adds back only the capabilities that the entrypoint requires to drop root and fix volume ownership (`SETUID`, `SETGID`, `CHOWN`, `DAC_OVERRIDE`, `FOWNER`). Keep the `cap_add` block: removing it leaves a bare `cap_drop: ALL`, which crash-loops the container before gunicorn starts. `docker-compose.cpu.yml` has the same block.

---

[< Docs index](README.md) | [Project README](../README.md) | [Feature index](feature-index.md)
