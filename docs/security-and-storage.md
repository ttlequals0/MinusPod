# Security, Storage & Custom Assets

[< Docs index](README.md) | [Project README](../README.md)

---

## Contents

- [Remote access and security](#remote-access-and-security)
- [Local access](#local-access)
- [Culvert (feed relay)](#culvert-feed-relay)
- [Authenticated feeds](#authenticated-feeds-optional)
- [Provider admission controls](#provider-admission-controls)
- [Data storage](#data-storage)
- [Provider key encryption](#provider-key-encryption)
- [Database backups](#database-backup-sensitivity)
- [Restore and passphrase rotation](#restore-and-passphrase-rotation)
- [Custom assets](#custom-assets-optional)

## Remote access and security

### Local access

MinusPod does not need a public address when your podcast app fetches feeds from the phone or computer it runs on. Set the feed address (under Settings, or with `BASE_URL`) to an address that device can reach, such as `http://192.168.1.50:8000`, a `.local` name, or a VPN address. [Listen on your phone](docker-desktop.md#listen-on-your-phone) has the steps.

An app that fetches feeds from its vendor's servers cannot reach a private address, even when the phone is on the same Wi-Fi as MinusPod. Those apps require a public URL, for example, via [Culvert](#culvert-feed-relay) or the [Cloudflare tunnel](#cloudflare-tunnel).

The following apps fetch from the device:

| App | Platform | Notes |
|-----|----------|-------|
| AntennaPod | Android | Its documentation says [the app itself checks for new episodes](https://antennapod.org/documentation/general/central-distributed). Plain `http://` is allowed. |
| Apple Podcasts | iOS, macOS | Add the feed with Follow a Show by URL. Self-hosters report that the feed is fetched on the device and works over a VPN such as Tailscale. Apple does not document this. |
| AnyTime Podcast Player | Android, iOS | Open source. The app parses the feed itself and allows plain `http://`. |
| Kasts | Linux, Android | Open source. The app fetches feeds itself. |
| gPodder | Linux, Windows, macOS | Open-source desktop client. |

The following apps fetch from their own servers and require a public URL:

| App | Notes |
|-----|-------|
| Pocket Casts | Its support page says [a feed on a home or local network cannot be added](https://support.pocketcasts.com/knowledge-base/podcast-search/), and names `192.168.x.x` and `10.x.x.x` addresses. |
| Overcast | Its podcaster page says it [fetches each feed centrally from its servers](https://overcast.fm/podcasterinfo). Audio is downloaded by the phone. |
| Castro | Its servers [scan every feed for new episodes](https://castro.fm/blog/castro-2-0-the-servers). |

Spotify and Amazon Music cannot follow a feed by URL, so they do not work with MinusPod on any address.

Audiobookshelf fetches podcast feeds from the Audiobookshelf server. A MinusPod feed on a private address may require `DISABLE_SSRF_REQUEST_FILTER` or `SSRF_REQUEST_FILTER_WHITELIST` in its [configuration](https://audiobookshelf.org/docs/documentation/install/configuration).

The lists come from each app's documentation and source code. They were not tested against MinusPod, and an app that is not listed has not been checked. To check one, open the feed URL in the phone's browser. If the browser loads the feed and the app cannot add it, the app fetches from its servers.

Things that stop a device-fetching app from reaching a private address:

- **The phone is off the network.** The app can refresh and download only on the home Wi-Fi or when the VPN is connected.
- **Plain HTTP.** Android 9 and later [blocks plain `http://` unless the app allows it](https://developer.android.com/privacy-and-security/security-config), and iOS has a similar rule. If an app rejects an `http://` feed, serve MinusPod over HTTPS through a reverse proxy.
- **iOS Local Network permission.** An iOS app requires this permission to reach a LAN address or a `.local` name. Allow it under Settings > Privacy & Security > Local Network. [VPN addresses are not covered by it](https://developer.apple.com/documentation/technotes/tn3179-understanding-local-network-privacy).

### Cloudflare tunnel

The docker-compose includes an optional Cloudflare tunnel service for secure remote access without port forwarding:

1. Create a tunnel at [Cloudflare Zero Trust](https://one.dash.cloudflare.com/).
2. Add `TUNNEL_TOKEN` to your `.env` file.
3. Configure the tunnel to point to `http://minuspod:8000`, or to `http://minuspod:8010` if you use the [feed-only port](#feed-only-port), which keeps the web UI and API off the tunnel.

### Before enabling the tunnel profile

The tunnel exposes the admin interface to the public internet. Unless all of the following are set, anyone who reaches the tunnel URL can hit unauthenticated paths and attempt to log in:

1. Set a password via Settings > Data and security > Security.
2. `SESSION_COOKIE_SECURE=true` (Default: `true`, unless `BASE_URL` starts with `http://`).
3. An encryption key so provider API keys are encrypted at rest: your own `MINUSPOD_MASTER_PASSPHRASE`, or the key that a fresh install generates (see [Provider key encryption](#provider-key-encryption)).
4. Either the [feed-only port](#feed-only-port) with the tunnel pointing to it, or a Cloudflare WAF rule blocking `/ui` and `/api` (see below). The docs and OpenAPI spec live under `/api/v1/docs` and `/api/v1/openapi.yaml`, so they are already covered by the `/api` block.
5. `MINUSPOD_TRUSTED_PROXY_COUNT=1` (see [Client IP for login lockout](#client-ip-for-login-lockout)).

### Feed-only port

Set `MINUSPOD_FEED_PORT` to make MinusPod listen on a second TCP port that serves only what podcast apps fetch. A tunnel or port forward pointing to that port has no route to the web UI or the API.

```
MINUSPOD_FEED_PORT=8010
MINUSPOD_TRUSTED_PROXY_COUNT=1
```

Point the tunnel to `http://minuspod:8010`. The tunnel service reaches it over the Compose network, so no host port needs publishing for that. To reach it from the host, uncomment the feed-port mapping in the compose file.

- Served on it, GET and HEAD only: the feed (`/<slug>`), episode audio, `.vtt` transcripts, `/chapters.json`, and chapter images. Also served, GET and HEAD only: episode artwork, the MinusPod cover image, and `/api/v1/feeds/<slug>/artwork`.
- Everything else on it returns an empty 404: `/ui`, the rest of `/api`, `/health`, `/api/v1/health`, the favicon, static files, unknown paths, and every method other than GET and HEAD. No session or CSRF cookie is set there.
- The port is read from the connection's socket, so a `Host` or `X-Forwarded-Host` header cannot make a request count as arriving on the main port.
- Off when unset. With `GUNICORN_BIND` unset, the app binds `0.0.0.0:$MINUSPOD_PORT` and `0.0.0.0:$MINUSPOD_FEED_PORT`. With `GUNICORN_BIND` set, it is used as written, so list an address on the feed port there as well; startup logs a warning if none is. An invalid value, one equal to `MINUSPOD_PORT`, or a `GUNICORN_BIND` with no address on another port stops startup. Unix sockets are not supported.
- Health checks remain on the main port.
- Cookies: with the feed port set and `SESSION_COOKIE_SECURE` unset or `auto`, the session and CSRF cookies are Secure only when the request itself is HTTPS. `BASE_URL` does not affect it. A public `https://` feed address plus the UI on plain LAN HTTP can therefore sign in. An explicit `true` or `false` still takes precedence. When the web UI is behind a TLS-terminating reverse proxy, set `MINUSPOD_TRUSTED_PROXY_COUNT` or `SESSION_COOKIE_SECURE=true`. The cookie is Secure only when MinusPod sees the request as HTTPS.
- Set `BASE_URL` to the public feed host and `UI_BASE_URL` to the LAN address of the UI, so links that open the UI do not point to the feed host.
- What remains required: `MINUSPOD_TRUSTED_PROXY_COUNT` (rate limits on the feed port require the real client IP) and feed keys, which are the real control against unauthorized fetching. The User-Agent filter in the WAF example remains optional. Keep a password set because the main port is still reachable on your LAN.

### Client port

Set `MINUSPOD_CLIENT_PORT` to make MinusPod listen on a third TCP port for listening apps. It is off when unset. See [API and webhooks](api-and-webhooks.md#client-api) for the client path.

| Port | Serves |
|---|---|
| Main (`MINUSPOD_PORT`) | Everything |
| Feed-only (`MINUSPOD_FEED_PORT`) | GET and HEAD of the feed routes |
| Client (`MINUSPOD_CLIENT_PORT`) | The feed routes, plus the client path (`/api/v1/client`) |

- Neither extra port serves the admin API or the web UI. Everything else on them returns an empty 404.
- The client port must differ from the main port and the feed-only port. With `GUNICORN_BIND` set, list an address on it there, as for the feed-only port.
- The client path is not served via Culvert, and a Culvert address is never in a client's address list.
- A device token is required on the client path, even on an instance with no password. Device tokens are stored hashed (SHA-256), and the plaintext is returned once.
- An address in the client address list outside the loopback and private ranges must use `https`. The server rejects one that does not.

### Culvert (feed relay)

Culvert (Beta) is a third way to give podcast apps a public feed address, alongside the [Cloudflare tunnel](#cloudflare-tunnel) and the [feed-only port](#feed-only-port). MinusPod connects out to a relay, so no port is opened and no tunnel or proxy is required. It starts disabled (Default: off). The full guide is [Culvert](culvert.md).

- A relayed request can reach only the endpoints that the feed-only port serves, GET and HEAD only. The web UI and API are not reachable through it.
- A feed key is always required on a relayed request, regardless of the Authenticated feeds setting, and a request without one is rejected before any processing starts.
- The relay operator and Cloudflare can see the traffic in transit. Show names are hashed in the address, but the feed itself passes through.
- Culvert requires secret encryption and enables [Authenticated feeds](#authenticated-feeds-optional).

### Client IP for login lockout

The login lockout blocks an address for 15 minutes after 5 failed logins within 15 minutes. It keys on `request.remote_addr`, which is the real client only in some setups:

- Direct exposure (no proxy, ports published): `remote_addr` is the client. No config is needed.
- Docker with published ports and no reverse proxy: `remote_addr` is the Docker bridge gateway; lockout will not fire. A startup WARN surfaces this. Deploy behind a proxy or switch to `network_mode: host`.
- Behind Cloudflare, nginx, Traefik, or cloudflared: set `MINUSPOD_TRUSTED_PROXY_COUNT=1`. Cloudflare sets `X-Forwarded-For` automatically.
- Multi-proxy chain (e.g., Cloudflare -> nginx -> MinusPod): set the count to the number of proxies you trust. Too high a count lets an attacker spoof their client IP by prepending entries to `X-Forwarded-For`.
- Forwarded headers are honored only when the connecting peer is a trusted proxy: `MINUSPOD_TRUSTED_PROXIES` (comma-separated IPs or CIDRs; Default: loopback and private ranges).
- When a proxy or tunnel is the only entry point, set `MINUSPOD_TRUSTED_PROXIES` to its address. Also set `MINUSPOD_BIND_ADDRESS=127.0.0.1`, or remove the published host port, so clients cannot reach the app directly.
- First-run setup without a token is allowed from a direct loopback connection, or from a private or link-local address (listed under Security recommendations) when MinusPod generated the token. A request with a forwarding header always requires the token.

**Leaving `MINUSPOD_TRUSTED_PROXY_COUNT=0` on a proxy-fronted deployment has the following effects:**

1. **Login lockout never fires.** Every failed login appears to come from the proxy's private or loopback IP (Cloudflare tunnel loopback, Docker bridge gateway, nginx on `127.0.0.1`). The lockout excludes private IPs on purpose. Attackers can brute-force with no rate limit.
2. **Per-IP rate limits degrade to per-proxy.** `POST /feeds` (3/min), `POST /system/cleanup` (1/h), `DELETE /system/queue` (6/h), and the rest key on the proxy as a single client. One user can exhaust them for everyone.
3. **Audit logs contain the incorrect IP.** Every `[ip]` bracket in the access log is the proxy hop.
4. **Auth-failure webhooks send the incorrect IP** in the `clientIp` field.

Startup logs a WARN (`Running in a container without MINUSPOD_TRUSTED_PROXY_COUNT set ...`) when the variable is unset. If you are behind a reverse proxy and the WARN still fires, lockout and rate limits are not working.

### API tokens

An API token (`Authorization: Bearer mp_...`) lets a script call `/api/v1` without a session cookie or CSRF header. See [API tokens](api-and-webhooks.md#api-tokens) for usage.

- Storage: only a SHA-256 hash is kept, in the `api_tokens` table. The plaintext is shown once at creation and is never logged. Log lines and error text redact `mp_` values and `Bearer` credentials.
- Authority: a token has the same access as a signed-in session, with these exceptions. Treat a token like your password and give each integration its own.
  - It cannot manage tokens, the password, or sessions, rotate the provider passphrase, reveal the SponsorBlock user ID, or import configuration.
  - It can export configuration, including provider keys, and download encrypted database backups.
  - It cannot download or restore an unencrypted database, which contains the Flask secret key.
  - It can trigger a backup to the configured destination but cannot change the backup settings (destination, schedule, encryption, retention), which require a session.
- Authentication: the token alone authenticates the request. A cookie sent with it is ignored, so no CSRF header is required. Incorrect tokens return 401 and count toward a lockout separate from the login lockout.
- Revocation: revoke a token under Settings > Data and security > Security. It stops working immediately. Changing the password revokes tokens unless you uncheck **Also revoke API tokens** (API: `revokeApiTokens: false`). Removing the password revokes all of them, and a token does nothing on an instance without a password.
- Backups: a database backup contains the token hashes, so restoring one restores its tokens. Runtime configuration exports do not contain them.

### Security recommendations

Operator checklist:

- Serve over HTTPS (`SESSION_COOKIE_SECURE=true`; Default: `true`, unless `BASE_URL` starts with `http://`).
- `MINUSPOD_TRUSTED_PROXY_COUNT=1` if behind a reverse proxy (see above).
- An encryption key so provider keys encrypt at rest: `MINUSPOD_MASTER_PASSPHRASE`,
  or the key that a fresh install generates. The key encrypts stored API keys; it is not
  a login credential and does not restrict access on its own. The instance remains open
  until a login password is also set.
- Set a password in Settings > Data and security > Security. **Without one, the instance is fully open**: anyone with network access can read everything, change settings, delete feeds, and download a full database backup over the API. Without an encryption key, that backup also contains the session-signing key and provider keys in plaintext.
- `MINUSPOD_ENABLE_HSTS=true` once the deployment is HTTPS-only.
- WAF block on `/ui` and `/api`, unless the public hostname reaches only the [feed-only port](#feed-only-port). Public feed paths must remain reachable: `/<slug>`, `/episodes/<slug>/<episode>.mp3`, `.vtt`, `/chapters.json`, and `/api/v1/feeds/<slug>/artwork`. With `MINUSPOD_URL_PREFIX` set, every path here and the `/ui` and `/api` expression below gain the prefix.

MinusPod includes the rest by default: CSRF, login lockout, SSRF guards, artwork magic-number validation, XXE defense, baseline security headers, non-root container, and rate limits on destructive endpoints. See [`CHANGELOG.md`](../CHANGELOG.md) for the full list.

Compose requires a password before normal API use.

- First-time setup: from a direct connection (no `X-Forwarded-For`, `Forwarded`, `X-Forwarded-Proto`, `X-Forwarded-Host`, `X-Forwarded-Port`, `X-Real-IP`, or `Via` header, and a `Host` of `localhost` or a loopback IP such as `127.0.0.1` or `[::1]`) on loopback, `10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`, `169.254.0.0/16`, `::1`, `fc00::/7`, or `fe80::/10`, the page requires no token. Open it and set a password. A setup token is required when the page is reached via a reverse proxy, by a LAN or public host name, or from any other address, including the `100.64.0.0/10` range that Tailscale uses. It is also required when `MINUSPOD_SETUP_TOKEN_REQUIRED=true`. Enter it on the setup page or send it in the `X-MinusPod-Setup-Token` header.
  - With no `MINUSPOD_SETUP_TOKEN` set, MinusPod generates a one-time token when auth is required and no password exists. It logs the token once per start, so read it with `docker compose logs minuspod` (macOS app: Show Log in the menu bar item; CPU file: `docker compose -f docker-compose.cpu.yml logs minuspod`). The token is deleted once the password is set.
  - `MINUSPOD_SETUP_TOKEN` in the environment still works and takes precedence over the generated one. When it is set, the token is required from every caller except a direct loopback connection, even if `MINUSPOD_REQUIRE_AUTH` is off. Remove it after setup.
  - Until a password is set, anyone who can reach the page on the local network can set it, so set one immediately after the first start. With Docker Desktop, a port forwarded from the internet looks like a local connection, so do not expose port 8000 before the password is set.
  - First-run setup is trust on first use: whoever reaches a fresh instance first sets the password. A request counts as local only when its peer is a loopback address, it has no proxy header, and its `Host` is `localhost` or a loopback IP. A reverse proxy on the same host can make remote visitors look local when it adds no forwarding header and rewrites `Host`, as a bare nginx `proxy_pass` does. Set the password before you expose the instance. `MINUSPOD_SETUP_TOKEN_REQUIRED=true` removes the private-network exemption but not the loopback one. Only a proxy header or a non-local `Host` ends the loopback exemption.
  - If the token does not work, see [Cannot get past the setup screen](troubleshooting.md#cannot-get-past-the-setup-screen).
- Subsequent changes use the current password rather than CSRF.
- A normal session lasts a number of hours from its last use (Default: 24). A sign-in that selects "Remember me" lasts a number of days from its last use (Default: 30). Set both lengths in Settings > Data and security > Security. Leave "Remember me" unselected on a shared device.
- Setting or changing a password revokes older sessions and signs the caller into a new one. Removing it revokes every session, including the caller's.
- Signing out clears the session in this browser only, and a copied cookie remains usable until its idle limit. Changing the password signs out every device and every copy of a cookie.
- Increasing a session length can make a session that exceeded the old limit valid again when it is within the new one.

**Cloudflare WAF example.** Allow only Pocket Casts on the feed host and block admin paths. The path-blocking part is not required for a hostname that reaches only the [feed-only port](#feed-only-port); the User-Agent part remains optional:

```
(http.request.full_uri wildcard r"http*://feed.example.com/*" and not http.user_agent wildcard "*Pocket*Casts*") or starts_with(http.request.uri.path, "/ui") or starts_with(http.request.uri.path, "/api")
```

Swap the User-Agent pattern for your app (`*Overcast*`, `*Castro*`, `*AntennaPod*`, ...).

### Cloudflare caching

Cloudflare caches `.mp3` by default. Feed XML is not cached by default, but a "Cache Everything" rule caches it.

- Feeds, chapters, and transcripts are sent with `Cache-Control: private, no-cache`, so Cloudflare does not store them.
- Feeds also send an `ETag` and respond to a matching `If-None-Match` with 304. A proxy must pass `If-None-Match` and `ETag` through unchanged.
- Episode audio is sent with `no-cache`, so Cloudflare may store a copy but checks with your server before each reuse.

An Edge TTL override, or a rule that ignores cache-control, replaces the header and can serve a stale feed or outdated audio after a reprocess. Do not add one for the feed host. If a zone-wide rule of that kind already exists, add a Cache Rule that bypasses cache for the feed host (hostname equals `feed.example.com`, action Bypass cache).

### Backup destination

A database copy contains the signing key and password hash. For that reason, the scheduled backup destination is rejected if it is inside any directory that MinusPod serves over HTTP. That covers episode audio, artwork, and transcripts under the data directory, run logs, the web UI, and bundled assets.

The check runs when the setting is saved and on every backup run. A bad stored value fails the run: Back up now returns 409 with the reason, and `GET /api/v1/settings/db-backup` returns it as `destError`.

### Outbound request safety

Every outbound fetch that MinusPod makes (RSS sources, enclosures, artwork,
and webhooks) runs through a single SSRF-checked path.

- Operator-typed targets may point to loopback or LAN addresses. URLs taken out of feed content may not.
- Cloud metadata and link-local addresses are rejected at both tiers.
- Redirects are rechecked on every hop, and HTTPS to HTTP downgrades are rejected.
- IPv4-mapped IPv6 addresses are normalized before policy checks.

Feed source URLs must use port 80, 443, 8080, or 8443 unless a listed `host:port` entry names another one. They may be allowed on private hosts via `MINUSPOD_PRIVATE_FEED_HOSTS` (a narrow allow-list) or `MINUSPOD_ALLOW_PRIVATE_FEED_HOSTS` (everything).

- The allow-list is checked against the addresses the connection actually uses, including on redirects. Enclosure, audio, and artwork fetches ignore it.
- Loopback, link-local, unspecified, and cloud metadata addresses open only for an exact single-address entry, never for a range.
- See [Feeds on a private or LAN host](feeds-and-usage.md#feeds-on-a-private-or-lan-host).

The resolved address is pinned: a hostname is resolved once per hop, every returned address is checked, and the connection goes to one of those addresses. A DNS record that answers with a public address for the check and a private one later cannot reach an internal service.

- If a connect fails, the remaining validated addresses are tried, each at most once.
- TLS trust is unchanged: the URL, `Host` header, SNI, and certificate verification remain on the original hostname.
- With an outbound HTTP proxy configured, the proxy resolves the name and the pin does not apply.
- Set `SSRF_IP_PINNING=false` to disable the pin when isolating a fetch failure.

LLM completion traffic is the exception. A configured base URL is checked when you save it and on the calls MinusPod makes directly, but the provider SDKs' own connections are not pinned. Point base URLs to hosts that you control.

### AdSieve traffic

MinusPod sends to the AdSieve server only what [AdSieve (Beta)](adsieve.md#what-is-sent-and-what-is-never-sent) lists, and nothing before you choose.

- The server URL must be HTTPS, except for localhost and loopback addresses.
- Requests use the same SSRF-checked path as other outbound fetches, with redirects rejected, a 20-second request timeout, and a 60-second limit on reading a body.
- A response is capped at 8 MiB for catalog pages and 1 MiB for everything else.
- The instance ID is stored encrypted like other secrets, so secret encryption must be set up for Receive and contribute.
- API tokens cannot read or set the instance ID or the server URL.
- An incoming pattern must pass the character, length, and sponsor-name rules, and its size is checked before any comparison.

### Rate limiting storage

The `memory-threadsafe://` backend (Default) tracks limits within each worker, so with two workers a client can receive up to twice a declared limit. Set `RATE_LIMIT_STORAGE_URI=redis://redis:6379` and provide Redis when the limit must apply across every worker or host. Validate Redis connectivity before exposing the service. Keep two or more application workers because long refresh requests can occupy one worker.

### Request correlation

Every response includes an `X-Request-ID` header. A value you supply on the request (up to 128 chars) is kept; otherwise, a 16-char hex value is generated. Use it to `grep` the matching log lines, or filter on the `request_id` field of the JSON log records.

### Authenticated feeds (optional)

Authenticated feeds is enabled for a new install (Default: on). An existing install retains the setting it had, and an upgrade does not change it. With it disabled, the feed URLs are open: anyone who learns them can read your RSS and download episodes, and a request for an unprocessed episode starts transcription unless `MINUSPOD_ALLOW_PUBLIC_PROCESSING=false`. Compose sets that value, and a source run does not. On an internet-reachable server, strangers can run up provider costs.

Settings > Data and security > Authenticated feeds locks this down. Existing global keys remain valid until you rotate them. The setting cannot be disabled when [Culvert](#culvert-feed-relay) is enabled because every request through Culvert requires a key. Enabling Culvert enables Authenticated feeds if it was disabled, which changes the local feed URLs once.

A feed's settings page has a Security section that creates a credential scoped to that feed and labels it for a device or subscriber. From the Security section you can also revoke a credential without changing any other subscription. The same section lists every subscriber feed across all podcasts with its label and feed. Who fetched what is shown in [Download History](download-history.md).

- RSS, MP3, transcript, chapter, and artwork URLs include `?key=<credential>`. Global credentials are 64 hex characters. Scoped credentials use a 16-character key ID, a dot, and a 64-character secret. Legacy cover URLs with a credential in the filename remain accepted.
- Requests without the key receive a 401. The admin UI, API, and `/health` are unaffected.
- The global key remains visible so you can subscribe. A scoped secret and feed URL appear only in its create response; subsequent list responses show its label, ID, and timestamps without the secret.

Enabling or rotating the global key changes every global URL, so podcast apps using that key must re-add the feeds.

- A scoped subscriber receives RSS with only its own credential in enclosure, transcript, chapter, and artwork URLs. The cached feed never stores that credential.
- Revoking a scoped key stops it immediately. Deleting its audit record afterward does not make the token valid again.
- A key scoped to Recents can read `/recents`, its cover, and assets for episodes currently eligible for that feed. It cannot read source RSS or an unrelated, expired, or unprocessed episode, and loses access to an item that falls outside the Recents window or item limit.

Request and gunicorn access logs omit query strings. Source URLs shown in the UI or written to logs also drop user information and query strings. Legacy credential-bearing artwork paths are redacted, and public feed responses use `Referrer-Policy: no-referrer`. `LOG_DOWNLOAD_QUERY=true` (Default: `false`) is a diagnostic override and can expose signed CDN or listener tokens.

### Device feed keys

A paired app receives a device feed key in the pairing claim, alongside its device token. See [API and webhooks > Device feed keys](api-and-webhooks.md#device-feed-keys).

- The key is valid for every feed on the server, as the global key is. It has the scoped form: a 16-character key ID, a dot, and a 64-character secret.
- It can fetch feeds, audio, transcripts, chapters, and covers, and the original audio of the client path. It cannot sync, report, read settings, or reach the admin API.
- An app that casts to a Chromecast gives the receiver a URL with the key because the receiver fetches the audio itself. The key is exposed to that receiver. Removing the device revokes it.
- The secret is stored encrypted, so that the server can build keyed links for the app. A SHA-256 hash of the secret is what a request is checked against. The secret is shown once, in the claim.
- Removing the device, or deleting its profile, revokes the key immediately. Rotating the global key does not affect it.
- An incorrect key does not count toward the lockout, as for every feed key.
- With Authenticated feeds disabled, a feed needs no key. A valid device key still attributes the request to its device.

### Media address and feed keys

The media address is a second base URL for episode file links. Set it under Settings > Authenticated feeds > Media address, or with `MEDIA_BASE_URL`. A proxy or CDN that you run responds on it and forwards to the feed routes. See [Deployment](DEPLOYMENT.md#media-address-for-a-proxy-or-cdn).

- With Authenticated feeds enabled, every file link contains a feed key. Keys remain on the feed address unless **Send feed keys to the media address** is enabled. A feed that requires a key then retains its file links on the feed address.
- Enabling the switch sends every feed key in the links it serves to the media host. Enable it only for a host that you control. The settings page and the confirmation dialog say so.
- The switch applies to the address origin (scheme, host, and port) that it was enabled for. Changing the address to a different origin, or clearing it, turns the switch off. Saving a path-only change retains it.
- A `MEDIA_BASE_URL` that changes to another origin turns the switch off at the next read, for the same reason.
- The decision is made for each link from what the link contains. A link with a key remains on the feed address when the switch is off, and a link without a key moves. A feed override of disabled retains that feed's links on the feed address.
- The server responds with 503 instead of serving a feed if a key would reach the media address when the switch is off. It never sends the key there in that case.
- A feed served via Culvert retains its relay links. The media address does not apply to it.
- The save route accepts a browser session only, and an API token receives 403. The media address, the switch, and the origin are not part of a configuration export. See [Configuration import and export](configuration-import-export.md).
- The **Test media address** button sends a feed key only when the switch is enabled.

### Daily request limit

A paired app can request processing of episodes. Each profile has a daily request limit, which is the cost control per profile alongside the provider spend cap.

- The limit is one number for the server, 50 by default, in Settings > Device management > Limits > Requests per profile per day. It counts each episode that a request would start, across all devices of the profile.
- A request over the limit is rejected as a whole with 429 and the time of the reset. The count resets at midnight in the server's time zone.
- An audio request with a device feed key that would start processing counts in the same way. Global and subscriber keys are not counted.
- An administrator can reset one profile's count from the profile list. The provider spend cap remains the limit on spend.

### Export and erase of a profile's data

A paired app can export the data of its profile and erase it. An erase removes the listening progress, Up Next, shared items, daily listening counters, follows, and change-feed events of that profile. It keeps the profile, its devices, its limit counters, and every feed and episode. The export of a profile includes the publisher addresses of the shows that it follows, so an export file can hold the address of a private feed, and paired devices are trusted with it. See [API and webhooks](api-and-webhooks.md#client-api).

### Feeds that a paired device adds

A paired app can follow a show that the server does not hold. The server then fetches the address once and adds the feed. See [API and webhooks > The library](api-and-webhooks.md#the-library).

- The server fetches a device's address, and every later fetch of that feed, under the strict tier: public addresses only. This covers the refresh, the scheduled refresh, each redirect hop, audio requests, and the redirect of a direct feed's audio.
- `MINUSPOD_ALLOW_PRIVATE_FEED_HOSTS` and `MINUSPOD_PRIVATE_FEED_HOSTS` apply to feeds that an administrator adds. They never open a loopback, private, or link-local host for a feed that a device added.
- The show's key is derived from the address that the device sent. A `podcast:guid`, a redirect, or a moved-feed notice in the fetched feed cannot give it another key, so a device cannot take over the key of another show. Two addresses that no permanent redirect joins, and whose audio links differ, are two feeds.
- Before the server creates a feed from a device's address, it joins the address to an existing feed that serves the same audio: at least 3 distinct audio links among the fetched feed's 10 latest episodes are the same as those of one existing feed, or every link when it has fewer than 3. The existing feed can be one that another paired device added, so a paired device is trusted not to add a copy of a show.
- Each profile adds at most `newFeedsPerDay` new feeds each day, 50 by default. An address that the server already holds never counts. A library match of a profile first uses a lifetime allowance of 500 new feeds that sits outside the daily limit, and nothing resets it. Settings > Device management > Limits sets it.
- A device-added marker remains on the feed in the database. It survives the deletion of the profile that added the feed, and it is included in a configuration export. An import never removes it from a feed that has it.
- An administrator lifts the marker by changing the feed's source address, in the web UI or with `sourceUrl` on `PATCH /api/v1/feeds/{slug}`. The server then fetches the new address under the operator's rules.
- A feed address is returned to an app as `publisherFeedUrl` only if the server judges it public. An address with a token or key, a private host, or a non-default port is never returned, and neither is a share link that would expose one.
- A preview of an address that a device sends uses the same public-only rules and stores nothing.

### Provider admission controls

Queue Control > Provider admission can reserve a daily allowance and limit concurrent provider runs.

- Workers cannot both claim the final slot. An expired lease still holds its concurrency slot when its run has a live owner.
- Unknown-cost requests can be denied, admitted without a reservation, or charged a fixed reservation.
- A timed-out or lost response remains charged as uncertain until a subsequent result reconciles it.
- This is an admission limit, not a guaranteed provider spending cap because a final charge can exceed its estimate.

Custom model prices apply when completed calls are added to usage and cost history. Admission still uses the unknown-cost policy because there is no token estimate before provider work starts.

Budgets can be entered in supported ISO currencies. MinusPod fetches a Frankfurter reference rate only when a non-USD budget change is saved or a currency switch requires a preview.

- Rates older than 7 days are rejected.
- The rate is saved with the selected currency and source date, and remains visible when the currency service is unavailable.
- Admission checks always use the resulting USD micro-dollar limit.

Compose deployments disable unauthenticated just-in-time processing (`MINUSPOD_ALLOW_PUBLIC_PROCESSING`, Default: `false` in Compose, `true` in a source run). Set `MINUSPOD_ALLOW_PUBLIC_PROCESSING=true` only when a public request should be allowed to start transcription and provider work. Enabling Authenticated feeds also permits a valid global or feed-scoped subscriber credential to start that work.

### Getting the feeds into an app

The OPML export controls (Settings > Data and security > Data management) save an `.opml` file that you import from your device. The file lists modified feeds (MinusPod ad-free URLs) or original feeds (upstream source URLs). Both require a signed-in session. The feed domain serves no OPML address, so a feed key cannot fetch your feed list.

With the Cloudflare WAF rule above, key-gated fetching is unaffected: the cover URL still ends in `.jpg`, and query strings are not part of the matched path.

## Data storage

All data is stored in the `./data` directory:
- `podcast.db` - SQLite database with feeds, episodes, and settings
- `{slug}/` - Per-feed directories with cached RSS and processed audio
- `backups/` - Pre-migration SQLite snapshots, periodic cleanup backups, and the default destination for scheduled database backups

### Container user

The container runs as UID 1000 (`minuspod`). First boot chowns the data volume, then drops privileges. Override with `APP_UID` and `APP_GID` if your host volume belongs to a different UID, or bypass entirely with `docker run --user <N>`.

### Provider key encryption

Provider API keys saved via the UI or API are encrypted at rest with a key derived from a passphrase. The passphrase comes from one of two places:

| Source | When | Where it lives |
|---|---|---|
| `MINUSPOD_MASTER_PASSPHRASE` | You set it in the environment. | Your `.env` or deployment. It always takes precedence over a generated key. |
| Generated key | A fresh install: no `MINUSPOD_MASTER_PASSPHRASE`, no password, and no stored provider keys. | A file named `.encryption_key` in the data directory, mode `0600`. |

- The setup screen shows a generated key once so you can save a copy. Settings > Data and security > Security shows it again and records whether you confirmed saving it. The same value is served by `GET /api/v1/setup/encryption-key`, which requires a browser session and a password. If the setup screen cannot load the key, you can retry or skip. Skipping does not mark the key as saved, and Settings > Data and security > Security retains a reminder until you confirm.
- The key is required to restore an encrypted database backup. Keep a copy somewhere other than beside the backup.
- An install that already ran without a passphrase is not changed: no key is generated, and existing provider keys remain as they are until you set `MINUSPOD_MASTER_PASSPHRASE`.
- A key stored beside the database does not protect a copy of the entire data folder. Anyone who copies the folder gets the database and the key together. Set your own `MINUSPOD_MASTER_PASSPHRASE`, kept outside the data folder, if that matters to you.
- To move from a generated key to your own passphrase, stop every worker and run `python scripts/rotate_master_passphrase.py`. Enter the new passphrase twice (the script does not prompt for the current one when the key is generated), then set `MINUSPOD_MASTER_PASSPHRASE` to the new value before starting MinusPod. Once every value is verified under the new passphrase, the script renames the key file to `.encryption_key.retired-<timestamp>` in the data directory. It is never deleted, and you still need it to open backups made before the rotation. The in-app rotation (`POST /api/v1/settings/providers/rotate-passphrase`) reports only that rotation must run offline. See [Restore and passphrase rotation](#restore-and-passphrase-rotation).

### Database backup sensitivity

The SQLite backup files produced by `GET /api/v1/system/backup`, by the periodic cleanup task, and by scheduled backups (see below) all contain:

- Provider API keys (encrypted with `MINUSPOD_MASTER_PASSPHRASE` or the generated key when one exists; plaintext legacy rows otherwise)
- Flask session signing key
- Webhook HMAC secrets
- Password hash (scrypt)
- The Culvert address values, if Culvert was ever enabled (encrypted like provider keys)
- API token hashes (SHA-256)

Treat the file like a credential. `GET /api/v1/system/backup` requests an encrypted download (Default: `encrypted=true`).

- Encryption requires an encryption key: `MINUSPOD_MASTER_PASSPHRASE` (run `docker compose up -d` after setting it) or the generated key.
- Without a key, the request returns HTTP 409 `backup_encryption_unavailable`; an encryption failure returns HTTP 500. Neither falls back to plaintext.
- Plaintext requires an explicit `encrypted=false` query, and the web UI puts that download behind a separate warning and confirmation.
- The audit log records whether each download was encrypted.

Encrypted downloads use the versioned `MPBK02` envelope, which contains its own salt, so recovery does not require a live database. Its authenticated header contains the PBKDF2 iteration count, random KDF salt, nonce, and plaintext size. Decryption publishes plaintext only after AES-GCM authentication succeeds. Legacy `MPBK01` files still require a database from the same instance for its salt. Scheduled snapshots remain plain SQLite files.

### Scheduled database backups

Scheduled backups copy the SQLite database to a directory you choose, on a cron schedule, for recovery after a bad upgrade or a lost volume. The feature starts disabled (Default: off). Configure it in **Settings > Data and security > Scheduled backups**, or via `GET/PUT /api/v1/settings/db-backup`. "Back up now" (`POST /api/v1/system/db-backup/run`) runs one immediately whether or not scheduling is enabled.

Copies remain consistent when the app is running, and each snapshot is a single file with no `-wal` or `-shm` sidecars. Keep count controls the filenames:

- Keep 1 (overwrite): one fixed file, `minuspod-backup.db`, replaced on each run.
- Keep 2 or more (rotate): timestamped files named `minuspod-backup-auto-YYYYMMDD-HHMMSS.db`, with the oldest pruned once the count is exceeded. The `-auto-` prefix keeps scheduler files distinct from operator-saved downloads (`minuspod-backup-YYYYMMDD-HHMMSS.db`), so a download parked in the same directory is never pruned.

The destination (Default: `/app/data/backups/`) is a directory inside the container (`~/Library/Application Support/MinusPod/backups` in the macOS app). A destination directory that MinusPod creates receives mode `0700`; an existing directory retains its permissions. Each backup file is written with mode `0600`, so other UIDs on the host cannot read a dump that contains provider secrets.

These files contain the same sensitive contents listed under [Database backup sensitivity](#database-backup-sensitivity), and, unlike the download path, they are never encrypted. Point the destination to a directory that you trust, and treat it like a credential store.

Staging uses private directories and atomic publication, so a temporary-file symlink cannot redirect a backup. A detected change of destination during a run stops publication and preserves the previous backup.

### Restore and passphrase rotation

Prepare a new database file when MinusPod is stopped:

```bash
MINUSPOD_MASTER_PASSPHRASE=your-passphrase \
  python scripts/restore_backup.py backup.db.enc data/podcast-restored.db
```

The restore command rejects an existing destination and stale `-wal` or `-shm` sidecars, verifies `PRAGMA integrity_check`, and publishes with mode `0600`.

The script finds the passphrase automatically: `MINUSPOD_MASTER_PASSPHRASE` takes precedence; otherwise, it reads the generated key file in the data directory. Leave the variable off when this data directory made the backup.

A fresh install or another machine has its own generated key, which cannot open the backup. To restore there:

1. Stop the app.
2. Set `MINUSPOD_MASTER_PASSPHRASE` to the saved key, or replace the key file (`.encryption_key`) in the data directory with the saved key.
3. Run `restore_backup.py` as above.
4. Start the app with that same setting.

Without the saved key, the provider keys in the backup cannot be recovered. This is why the setup screen prompts you to save it.

Keep the old `podcast.db` until the prepared file passes review. With every worker stopped, move the old database and its sidecars out of the data directory, move the prepared file to `podcast.db`, then start MinusPod. Never place a restored database beside stale sidecars from another database.

Rotate the provider-key passphrase offline:

```bash
python scripts/rotate_master_passphrase.py
```

The script stops with an error when an application worker is running, and it prompts for the current passphrase unless the install uses a generated key. It snapshots the database first, then re-encrypts and verifies every encrypted value with the new passphrase. Update `MINUSPOD_MASTER_PASSPHRASE` in the deployment before restarting all workers together.

### Decrypting a backup

Encrypted `MPBK02` backup files use AES-GCM with a key derived from the encryption passphrase via PBKDF2 with 600,000 iterations and SHA-256. Decryption requires two things:

1. The encrypted file.
2. The same passphrase that produced it: your `MINUSPOD_MASTER_PASSPHRASE`, or the generated key. `decrypt_backup.py` finds it the way `restore_backup.py` does. `decrypt_backup_standalone.py` has no app imports, so for a generated key, set `MINUSPOD_MASTER_PASSPHRASE` to the key when you run it.

The script in the repo handles this:

```bash
MINUSPOD_MASTER_PASSPHRASE=your-passphrase \
    python scripts/decrypt_backup.py /path/to/backup.db.enc /path/to/backup.db
```

It runs inside the container or on any host with the repo checked out and `cryptography` installed. For a legacy `MPBK01` backup, pass `--salt-db` to `scripts/decrypt_backup_standalone.py` with an intact database from the same instance.

Unencrypted `.db` files are regular SQLite databases. Restore them with `sqlite3` or by copying into place on a stopped instance.

<a id="pattern-import-export"></a>
### Pattern import / export

Before doing a `replace` import, export first so there is a round-trip backup:

```bash
curl -b cookies.txt https://your-minuspod/api/v1/patterns/export?include_corrections=true > patterns-backup.json
```

A pattern import rejects a row whose text or sponsor name contains hostile characters. It also rejects a row that would create a new sponsor with a name over 60 characters or 6 words or with unusual punctuation. Restricting sponsor names stops a shared file from adding free-form text to the sponsor list.

`POST /api/v1/patterns/import` validates the entire upload before any writes. A malformed entry or error mid-import rolls back to the pre-import state, so `replace` mode cannot leave an empty pattern table on a bad upload. Modes:

- `merge`: update matches, add new.
- `replace`: patterns in the file are updated in place and retain their ID, fingerprint, and corrections.
  - Local patterns not in the file are deleted with their fingerprints, including disabled patterns when the export omitted them. AdSieve patterns remain unchanged.
  - A pattern whose text or sponsor was changed in the file counts as a new pattern.
  - Corrections of deleted patterns remain.
- `supplement`: add new only.

## Custom assets (optional)

A short audio marker plays where ads were removed. To use your own replacement audio:

1. Create an `assets` directory alongside your docker-compose.yml.
2. Place your custom `replace.mp3` file in the assets directory.
3. Uncomment the assets volume mount in docker-compose.yml:
   ```yaml
   volumes:
     - ./data:/app/data
     - ./assets:/app/assets:ro  # Uncomment this line
   ```
4. Restart the container.

The `replace.mp3` file is inserted at each ad break. Keep it short (1 to 3 seconds). If no custom asset is provided, the built-in default marker is used. To replace it without a file mount, use **Upload a file** under Replacement audio in Settings > Output > Audio; **Use the default** restores the built-in marker (`POST /api/v1/settings/replacement-audio`).

---

[< Docs index](README.md) | [Project README](../README.md) | [Feature index](feature-index.md)
