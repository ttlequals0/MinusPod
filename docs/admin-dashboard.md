# Admin dashboard

The admin dashboard is a standalone web page for running an AdSieve or Culvert server. This page explains how it works and how to modify it. For setup, environment variables, and features, see the [dashboard README](../admin-dashboard/README.md).

## Why it has a server

The AdSieve and Culvert admin APIs send no CORS headers, and the browser must never hold their admin tokens. A small Python server (using only the standard library) serves the page and forwards a fixed set of calls, adding the bearer token itself. The `.dockerignore` file keeps `admin-dashboard/` out of the MinusPod image.

## Layout

| Path | Purpose |
|------|---------|
| `server.py` | Serves static files, handles sign-in and settings, and provides the allowlisted proxy |
| `static/` | Plain HTML, CSS, and JS modules; `js/api.js` is the client, and `js/views/` contains one file per screen |
| `scripts/dev_mock.py` | Mock server with placeholder data |
| `scripts/sync-themes.mjs` | Generates the theme files |
| `tests/` | pytest suite; `test_proxy.py` pins the allowlist |
| `VERSION` | The dashboard's own version, independent of the MinusPod app. The only place it is written |
| `Dockerfile`, `docker-compose.yml` | Image (Python Alpine, port 8090) and a localhost-only stack that pulls the published image |
| `docker-compose.build.yml` | Override that builds the image from source instead |
| `scripts/build_image.sh` | Builds and pushes the multi-arch image |

## Request path

The browser communicates only with the dashboard server, which calls AdSieve or Culvert. Write requests require the `X-Dashboard-CSRF: 1` header and an `Origin` that matches `Host`.

| Route | Method | Purpose |
|-------|--------|---------|
| `/healthz` | GET | Liveness and version, no sign-in |
| `/api/session` | GET | Check whether the session is signed in |
| `/api/login`, `/api/logout` | POST | Start or end a session |
| `/api/settings` | GET | Settings for both services; tokens are never returned |
| `/api/settings/{service}` | PUT | Save a URL, a token, or both |
| `/api/settings/{service}/test` | POST | Probe the public and admin endpoints |
| `/api/proxy/{service}/{path}` | GET, POST, PUT, DELETE | Forward an allowlisted call |

`service` is `culvert` or `adsieve`. Errors raised by the dashboard are `{"error": code, "message": text}` with `X-Dashboard-Error: 1`. Upstream errors pass through without that header, which is how `api.js` distinguishes them.

## Proxy allowlist

The `ROUTES` table in `server.py` lists, per service, the methods, a path regex matched in full, a log template, and the allowed query keys.

- A query key must be listed, appear only once, and have a value of 1 to 64 characters from `A-Za-z0-9_.:-`. Routes with no keys refuse any query.
- A path under `/admin` receives the bearer token; public paths never do.
- Refused with 403 `not_allowed`: unknown paths, wrong methods, other query keys. Redirects, non-JSON responses, and bodies over 4 MiB become 502.

When AdSieve or Culvert gains a route:

1. Add a `_route(...)` entry to `ROUTES`, with query keys if it takes any.
2. Add it to `CULVERT` or `ADSIEVE` in `tests/test_proxy.py`, and add a refused variant to `DISALLOWED`.
3. Add a branch to `respond_culvert` or `respond_adsieve` in `scripts/dev_mock.py`. The mock shares `ROUTES`, so without a branch it returns 404.
4. Add the UI in `static/js/views/`.

## Security model

| Threat | Control |
|--------|---------|
| DNS rebinding | `Host` must be in the allowlist (localhost on the port, plus `DASHBOARD_ALLOWED_HOSTS`); otherwise 421 |
| CSRF | Custom header plus same-origin `Origin` on writes; cookie is `HttpOnly`, `SameSite=Strict` |
| Token theft by changing the URL | A saved token is bound to the origin it was saved for and is dropped if the URL changes |
| Password guessing | scrypt (n=2^14, r=8, p=1), 12-character minimum. 5 failures per address per 300 s. Past 20 failures in the window, addresses that already failed are refused. At 300 failures plus in-flight attempts, all are refused. At most 4 hashes run at once |
| Slow or greedy clients | 10 s per socket read, 20 s to receive a request, 64 connections, 16 per address (503 beyond); 15 s upstream timeout |
| Injection | Text-only rendering; CSP allows only same-origin scripts, styles, and connections; no framing |
| Storage | `config.json` mode 0600 in a 0700 directory, written by atomic replace; a corrupt file makes settings read-only (500) until fixed |

Sessions expire after 12 hours idle. Request bodies are capped at 16 KiB (4 KiB for sign-in).

## Settings and environment

`<SERVICE>_URL` and `<SERVICE>_ADMIN_TOKEN` override `/data/config.json`. A field set by the environment cannot be changed in the UI (409 `set_by_environment`). An environment token requires its URL to be set in the environment as well. A file token is used only when its saved origin matches the URL's origin.

## Themes

`static/themes.css`, `js/themes-catalog.js`, `js/theme-init.js`, and the default theme in `index.html` are generated from `frontend/src/themes/themes.ts` and `frontend/src/index.css`. Do not edit them by hand. After a theme change, run `node admin-dashboard/scripts/sync-themes.mjs`. `npm run design:check` in `frontend` runs it with `--check` and fails if the files are stale.

## Develop and test

- `python3 admin-dashboard/scripts/dev_mock.py [--port 8099]` serves the page with placeholder data. Modes: `normal`, `empty`, `error`, `unconfigured`, set by `MOCK_MODE` or `GET /__mode?m=...`. `MOCK_AUTH=1` requires the password `demo`.
- Run `python -m pytest admin-dashboard/tests -q` and `ruff check admin-dashboard`.
- The CI job `admin-dashboard` runs both with ruff 0.15.20. `test_versions.py` fails when the CI Python version differs from the Dockerfile's base image, so change them together.

## Deploy notes

- If the dashboard runs on a single machine, use the compose file as is: the port is published only on `127.0.0.1`.
- If it must be reachable from the network, set up TLS first. Then change the compose port line to `8090:8090` and set `DASHBOARD_ALLOWED_HOSTS` to the public name, for example `dashboard.example.com:8443`. Without it, every request receives 421.
- Behind a TLS proxy, set `DASHBOARD_TRUST_PROXY=1` (also reads `X-Forwarded-For` and `X-Forwarded-Proto`) or `DASHBOARD_COOKIE_SECURE=always`. The limiter keys on the last `X-Forwarded-For` entry, so the proxy must append the real client address. Startup logs a warning when the cookie would lack `Secure`.
- To upgrade, run `docker compose pull && docker compose up -d`. To pin a release, set `DASHBOARD_TAG`. Settings live in the `/data` volume.
- To back up, copy `/data/config.json` and keep the copy as private as the tokens, which are stored as plain text. A reset deletes the saved addresses and tokens. To reset, stop the container, delete the file, start it, and re-enter the settings. Do the same to recover from a corrupt file.

## Release an image

1. Bump `admin-dashboard/VERSION`. A version is spent once its image is pushed.
2. Run `admin-dashboard/scripts/build_image.sh`. It refuses an existing tag unless given `--force`, and pushes `<version>` and `latest` for amd64 and arm64. `--local` builds and loads an amd64 image without pushing.
3. Scan the result: `trivy image --scanners vuln --severity HIGH,CRITICAL ttlequals0/minuspod-admin-dashboard:<version>`.

## Known limits

The admin APIs determine what the dashboard can show. See [What it cannot do](../admin-dashboard/README.md#what-it-cannot-do).
