# MinusPod admin dashboard

A small web page for people who run an AdSieve server or a Culvert server. It shows how each server is doing and lets you act on it from a phone or a desktop browser. It runs on its own and is not part of the MinusPod app.

## Who it is for

- You run an AdSieve server (the community ad-pattern server) and moderate its patterns and submitters.
- You run a Culvert server (the feed relay) and watch its usage, errors and bans.
- You do not need both. Set up only the server you run.

## What it can do

| Area | What you can do |
| --- | --- |
| Overview | See whether each server is up, its version, and the numbers to check first. It refreshes every 60 seconds. |
| Culvert usage | See how many instances are registered, today's requests, data and daily caps, and the 20 busiest instances. |
| Cloudflare usage | See the Cloudflare account's usage for the last 7 days against the Workers Free plan daily limits: Worker requests, Durable Object requests and duration, and D1 rows read and written, with errors and peak memory for each day. This requires a Cloudflare API token. |
| Culvert health | See instances registered, seen and with traffic, and today's error classes with counts and shares. |
| Culvert instance | Look up one instance by token hash, set its limit overrides, ban or unban its token, ban its network. |
| Culvert bans | List the newest 200 bans, lift a ban, ban from a pasted feed address. |
| Culvert limits | Read the global limits, turn the kill switch on (you type `stop` to confirm) or lift it. |
| AdSieve users | See how many users and contributors AdSieve has, above the tabs on the AdSieve page and on the Overview. |
| AdSieve patterns | Filter and page through patterns, then remove, restore, lock, unlock, correct and link them. |
| AdSieve submitters | List submitters, read their submissions and votes, shadowban or lift a shadowban, shadowban a vote's network. |
| AdSieve ad scopes | Approve candidates, retire entries, add networks and ad platforms. |
| AdSieve shows | Archive a show or resume it, by show hash. |
| Settings | Set each server's address and admin token, test the connection, pick a theme, sign out. The page ends with the dashboard's own version, which links to the source on GitHub, and a link to the documentation. |

Every change asks for confirmation and names its target. Hashes are shortened, with a copy button. They never appear in the page address.

## What it cannot do

These limits come from the servers' admin APIs.

- Culvert has no route that lists instances. You can open the 20 busiest from the Usage tab, or paste a token hash. There is no search.
- Culvert's metrics cover today only. They are estimates and lag behind the relay. The Cloudflare usage tab shows the billed figures if a Cloudflare token is set.
- Cloudflare usage covers the entire account, so other Workers on the account are included. The daily limits shown are those of the Workers Free plan.
- Culvert webhook settings and daily caps are not exposed. They stay in the relay's deployment.
- A kill switch set by the deploy variable cannot be cleared here.
- A Culvert network ban can be lifted only from the Bans tab, where its hash is listed.
- AdSieve has no pattern list total, no text search and no list of shows. Patterns come in a fixed order, 50 at a time.
- The dashboard shows AdSieve users (instances that ever submitted a pattern or voted) and contributors (instances with at least one active pattern). It cannot count instances that only sync patterns, because AdSieve records nothing on reads.
- Only newer Culvert relays report the registered instance count. Older relays show a dash.
- You cannot reactivate a retired ad scope. The API needs a show count the dashboard does not have.

## Run it

The image is published on Docker Hub as `ttlequals0/minuspod-admin-dashboard` for linux/amd64 and linux/arm64. Get the compose file by cloning the repository or by downloading `docker-compose.yml` and `.env.example` from this folder. Copy `.env.example` to `.env`, set `DASHBOARD_PASSWORD` (at least 12 characters), then start it.

```bash
cd admin-dashboard
cp .env.example .env
docker compose up -d
```

The compose file publishes the dashboard on `127.0.0.1:8090`, so only your own machine can reach it. Open `http://localhost:8090`. Sign in with the password, then open Settings to add each server's address and admin token. You can set them with environment variables instead.

### Upgrade, pin or build

- Upgrade to the newest release: `docker compose pull && docker compose up -d`. Settings stay in the `dashboard-data` volume.
- Pin a release: set `DASHBOARD_TAG=0.1.0` in `.env`. The default is `latest`. `GET /healthz` returns the running version.
- Build from source: `DASHBOARD_VERSION=$(cat VERSION) docker compose -f docker-compose.yml -f docker-compose.build.yml up -d --build`.

## Environment variables

| Variable | Required | Meaning |
| --- | --- | --- |
| `DASHBOARD_PASSWORD` | Yes | The password for the dashboard. |
| `CULVERT_URL` | No | Base address of the relay, such as `https://relay.example.com`. |
| `CULVERT_ADMIN_TOKEN` | No | The relay's admin token. |
| `CLOUDFLARE_ACCOUNT_ID` | No | The Cloudflare account ID, 32 hexadecimal characters. |
| `CLOUDFLARE_API_TOKEN` | No | A Cloudflare API token with the Account Analytics: Read permission. |
| `ADSIEVE_URL` | No | Base address of the AdSieve server, such as `https://adsieve.example.com`. |
| `ADSIEVE_ADMIN_TOKEN` | No | The AdSieve admin token. |
| `DASHBOARD_NO_AUTH` | No | Turns the password off. Works only on a loopback address. |
| `DASHBOARD_TRUST_PROXY` | No | Trust forwarded headers from a reverse proxy in front of the dashboard. |
| `DASHBOARD_COOKIE_SECURE` | No | `auto` (default) marks the session cookie Secure only behind a trusted proxy that sends `X-Forwarded-Proto: https`. `always` and `never` force it. |
| `DASHBOARD_ALLOW_HTTP_UPSTREAM` | No | Allow plain `http` addresses for the servers. Off by default. |
| `DASHBOARD_HOST` | No | Address the dashboard listens on. |
| `DASHBOARD_PORT` | No | Port the dashboard listens on. |
| `DASHBOARD_ALLOWED_HOSTS` | No | Comma-separated `host[:port]` list. Needed when you reach the dashboard by any name other than localhost, or when the published port differs from the container port. Other addresses get an error page. |
| `DASHBOARD_DATA_DIR` | No | Folder for saved settings. Defaults to `/data`. |

A value set by an environment variable shows as read-only in Settings. Change it in your deployment. A token from the environment needs its address from the environment too.

A saved token is tied to the address it was saved for. If you change the scheme, host or port in Settings, the saved token is cleared and you enter it again in the same form.

## Cloudflare usage

Create an API token in Cloudflare with a single permission, Account Analytics: Read, for the account that runs the relay. On the Settings page, enter the account ID and the token, then select Test connection. The dashboard requests the figures from Cloudflare's analytics API and caches them for 5 minutes.

## Where tokens are stored

Tokens and addresses you save in Settings go to `/data/config.json` as plain text. The file mode is 0600. To keep them across a restart, mount `/data` on a volume. The browser never receives a token. Settings shows only "Token saved" or "No token".

## Security notes

- The dashboard holds admin tokens that can ban instances and remove patterns. Treat it like those tokens.
- The password is checked with scrypt. Sign-in attempts are rate limited.
- A request must arrive within 20 seconds, and one client address may hold at most 16 connections at a time (64 in total), so a slow or greedy client cannot starve the rest.
- Behind a TLS proxy, set `DASHBOARD_TRUST_PROXY=1` or `DASHBOARD_COOKIE_SECURE=always` so the session cookie is Secure. The dashboard logs a warning at startup when it listens on a network address and the cookie would not be Secure.
- Keep it on localhost, or put it behind TLS and a strong password. Do not expose it on plain http.
- Turn on `DASHBOARD_NO_AUTH` only on your own machine.
- The page runs with a strict content security policy. It loads no scripts, fonts or images from other sites.
- The "Ban from a feed URL" form sends the pasted address to the relay. The dashboard does not store it.
- Sign out on a shared device.

## Develop

The page is plain HTML, CSS and JavaScript modules in `static/`. There is no build step and no npm dependency.

- `python3 scripts/dev_mock.py` serves `static/` with placeholder data. It reuses the host check, CSRF rules, settings validation and route allowlist from `server.py`. Set `MOCK_MODE` to `normal`, `empty`, `error`, `unconfigured` or `legacy` (a Culvert relay that omits `instancesTotal`). Set `MOCK_AUTH=1` to require the password `demo`.
- `static/themes.css` and `static/js/themes-catalog.js` are generated from the MinusPod app's themes. Run `node scripts/sync-themes.mjs` after a theme change. The `design:check` script in `frontend` fails when they are stale.
- `static/fonts/` holds Roboto (latin 400, 500 and 700, SIL Open Font License, licence file included), the font the MinusPod app uses, so the page loads nothing from other sites. `static/img/` holds the MinusPod logo and the Culvert icons; `static/img/README` names the source of each. The AdSieve mark is inline in `static/js/ui.js`.
