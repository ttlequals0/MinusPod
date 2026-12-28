# gPodder sync: Design

Issue #1189. Status: built in 2.104.15.

## Intent

A feed added in MinusPod should appear in the operator's podcast apps without
copying a URL by hand. Many apps (AntennaPod, gPodder, Kasts) sync their
subscription list with a gPodder-compatible server. MinusPod pushes its served
feed URLs to that server as subscriptions and removes them when the feed is
deleted.

## Goals

- One way: MinusPod to the gPodder server. MinusPod never imports
  subscriptions from it.
- Covers every way a feed is added or removed, a feed key change, a `BASE_URL`
  change, and a database restore.
- Runs when something changed. An idle instance makes no requests.
- Off by default. Configured in Settings and through the REST API.
- A server outage loses nothing: the next run sends what is still missing.

## Non-goals

- The Nextcloud gPodder Sync protocol.
- Episode actions (play position, played state).
- Importing subscriptions from the server into MinusPod.
- Linking devices into a sync group on the server.
- Cleaning up the server when sync is disabled. What was pushed remains.

## Anti-goals

- MinusPod must never remove a subscription it did not add, except the
  upstream URL of its own feed when the replace switch is on.
- Credentials must never go to a host other than the configured one, and
  never appear in logs, API responses, or exports in clear text.
- A push must never send `http://localhost:8000` because `BASE_URL` is unset.

## Protocol facts this rests on

Verified against the gpodder.net docs and the source of mygpo, oPodSync,
Podfetch, and AntennaPod.

- HTTP Basic on every request is accepted by all three servers. No login call
  or cookie is needed.
- Upload: `POST /api/2/subscriptions/{user}/{device}.json` with
  `{"add": [...], "remove": [...]}`. The response includes `timestamp` and
  `update_urls`, a list of `[sent, stored]` pairs for URLs the server rewrote.
  Podfetch returns `[[]]` when nothing was rewritten.
- gpodder.net responds with 400 when one URL is in both lists.
- Device IDs match `[\w.-]+`, at most 64 characters. A device is created on
  first upload on gpodder.net. Registering it
  (`POST /api/2/devices/{user}/{device}.json`, `{"caption", "type"}`) gives
  it a name in the server's UI. `type` `server` is valid on gpodder.net.
- Device list: `GET /api/2/devices/{user}.json`.
- Scope differs by server. oPodSync keeps one list per account and ignores
  the device. gpodder.net and Podfetch keep one list per device, so a push to
  a `minuspod` device does not reach a phone.
- A remove on oPodSync removes the URL for the entire account. On the other
  two, it affects only that device.
- A query string such as `?key=<hex>` is stored unchanged by all three.
- Bad credentials are 401 on gpodder.net and oPodSync, 403 on Podfetch.
- AntennaPod subscribes and unsubscribes automatically on its next sync when
  its own device list changes.

## Approaches

| | How | Trade-off |
|---|---|---|
| A. Reconcile (chosen) | Store what was pushed. Compare it with the current feed list and send the difference | One mechanism covers every add path, key rotation, and a restore |
| B. Event hooks | Each add and delete path queues its own change | Seven call sites, and key rotation or a restore still requires a full pass |
| C. Replace the list | Upload the entire list for MinusPod's device each time | Cannot remove an upstream URL held by another device |

The maintainer chose A.

## Decisions made by the maintainer

- gPodder API only.
- Push the served URL as the OPML export gives it, including the global feed
  key when authenticated feeds are on.
- Four switches by feed kind: subscribed and YouTube on by default, local and
  recents off.
- A replace switch, off by default: when on, MinusPod also removes the
  upstream URL of a subscribed feed as it adds its own.
- Target devices: Settings lists the devices on the account. MinusPod pushes
  to its own device and to each one ticked.
- A feed key change (authenticated feeds turned on or off, or the key
  regenerated) changes every served URL. Sync follows it: old URLs are
  removed and new ones added. Apps treat that as unsubscribe and subscribe,
  so listening state on the old subscriptions is lost. While gPodder sync is
  on, the feed authentication toggle and the regenerate button warn about
  this before they act.

## Design

### Settings

Registered in `SETTINGS_REGISTRY`. API names in camelCase.

| Setting | Default | Notes |
|---|---|---|
| `gpodder_enabled` | false | |
| `gpodder_server_url` | empty | Base URL. HTTPS required. Plain HTTP only for `localhost` and literal loopback or private IP addresses. No userinfo, query, or fragment |
| `gpodder_username` | empty | |
| `gpodder_password` | empty | In `SECRET_SETTING_KEYS`, never returned; the API reports `passwordConfigured` |
| `gpodder_device_id` | `minuspod` | Validated against `[\w.-]{1,64}` |
| `gpodder_target_devices` | `[]` | JSON list of extra device IDs |
| `gpodder_sync_subscribed` | true | |
| `gpodder_sync_youtube` | true | |
| `gpodder_sync_local` | false | |
| `gpodder_sync_recents` | false | |
| `gpodder_replace_originals` | false | |
| `gpodder_settle_seconds` | 30 | See "When it runs" |
| `gpodder_full_check_hours` | 24 | See "When it runs" |

Config transfer includes all of them, the password through the existing secret
handling. Sync state is not exported.

Run-state settings rows (excluded from config transfer): `gpodder_change_seq`,
`gpodder_changed_at`, `gpodder_synced_seq`, `gpodder_last_success_at`,
`gpodder_last_error`, `gpodder_attempts`, `gpodder_next_attempt_at`,
`gpodder_identity`, `gpodder_device_registered`.

### State

One new table, `gpodder_pushed`: `device_id`, `url` (as sent), `server_url`
(the form the server stored, when `update_urls` reports a rewrite), `kind`
(`served` or `upstream_removed`), `slug`, `pushed_at`, unique on (`device_id`,
`url`, `kind`). It records what MinusPod has told the server, per target
device. The diff compares on `url`; a remove sends `server_url` when set. The
table is added to `SCHEMA_SQL` and to the new-tables path so an upgrade
creates it.

Run state lives in the settings rows listed above. `gpodder_identity` contains
the `server_url` and `username` the table belongs to.

### Reconcile

`gpodder_sync.reconcile(db)`:

1. Stop unless enabled, the server URL, username, and password are set and
   readable, the server URL is valid, and `BASE_URL` is set to a host other
   than `localhost`, a loopback address, or `0.0.0.0`. The blocked reason is one
   of `not_configured`, `password_unreadable`, `invalid_server_url`,
   `base_url_unset`, or `base_url_loopback`.
2. If the stored identity differs from the current server URL and username,
   clear `gpodder_pushed`. A new account starts empty.
3. Desired set: every podcast row (`get_all_podcast_rows`, since
   `get_feeds_export_list` does extra per-feed work and does not expose
   `deletion_requested_at`), minus rows with `deletion_requested_at`, filtered
   by the four kind switches on `feed_type`. The URL is
   `modified_feed_url(BASE_URL, slug, active_feed_key(db))`, the same builder
   the OPML export uses, with `BASE_URL` read from the environment on each
   pass.
4. For each target device (own device first, then `gpodder_target_devices`):
   - `add` = desired minus `served` rows for that device.
   - `remove` = `served` rows for that device minus desired.
   - With the replace switch on, for each subscribed feed whose served URL is
     in `add` and whose upstream URL has no `upstream_removed` row for that
     device and is not itself a desired or pushed served URL, put the upstream
     URL in `remove`. Only `subscribed` feeds have a
     real upstream URL. The match on the server is by exact string, so an app
     that holds a different spelling of the URL retains its subscription. The
     switch is best effort, and the UI says so.
   - Drop from `remove` anything also in `add` (compared on the sent form too).
   - Send in batches of 100 operations (adds and removes counted together). On
     success, update the table in one transaction: insert added rows (with
     `server_url` from `update_urls` when it differs), delete removed rows,
     and insert `upstream_removed` rows.
5. Before the first device is pushed, register the own device once per
   identity and device name (`caption` "MinusPod", `type` `server`, retry once
   with `other` on 400). A failure is logged and does not stop the sync.

Because the table changes only after a successful response, a failed run leaves
the difference in place, and the next run sends it again. There is no separate
outbox.

A key change or a `BASE_URL` change makes every desired URL differ from the
pushed one, so the same pass removes the old URLs and adds the new ones.

An `upstream_removed` row is written once per feed and device, so MinusPod
does not remove the upstream URL again if the operator subscribes to it later.
Deleting the feed in MinusPod removes the served URL and the row. It does not
re-add the upstream URL.

### When it runs

Reconcile runs when something changed, not on a timer.

The background loop runs in one gunicorn worker (the leader), while a feed
add or delete is served by any worker, so an in-memory flag would not reach
the leader. The signal is a database row:

- `gpodder_change_seq`, an integer settings row excluded from config
  transfer, with `gpodder_changed_at` set on every increment. `create_podcast` and `delete_podcast` increment it on the same
  connection as the feed change, so the marker commits or rolls back with it
  and every add path (add, YouTube, local, recents, OPML import, config
  import) is covered in one place. The feed key toggle, the key regenerate
  route, and a save of the gPodder settings also increment it. Startup
  increments it once, which covers a database restore.
- `gpodder_synced_seq` holds the value reconcile last completed for.
- `gpodder_tick(db=None)` in the background loop, alongside the AdSieve outbox
  tick, reads the two rows on each pass. When they are equal, it does nothing
  unless the full check is due: no feed query, no request. When they differ, it
  waits until `gpodder_changed_at` is older than the settle time (so an OPML
  import of 50 feeds is one upload), runs reconcile, and stores the sequence it
  started with once the pass completes.
- After a network error or a 429 or 5xx, the sequence is not stored, so the
  tick retries after `backoff_delay(attempts)` (`gpodder_next_attempt_at`).
  After a refused login or a 400 or 404, the sequence is stored and the error
  kept: no retry until the next change, a settings save, or Sync now.
- A pending retry is `gpodder_next_attempt_at` being set: when due, the tick
  runs a pass even if the sequences are equal (a failed Sync now or full
  check); when not due, it returns. Only a whole-pass stop
  (`credentials_refused`, `server_redirected`, `password_unreadable`) blocks
  until the next change. Device-level errors do not block the full check, and
  `gpodder_last_check_at` (set by every completed pass) times it, so a failing
  device is retried at the full-check interval and does not loop.
- The idle tick reads all `gpodder_` settings rows in one query.

Two tunables, in Settings and the API:

| Setting | Default | Range | Meaning |
|---|---|---|---|
| `gpodder_settle_seconds` | 30 | 0 to 600 | Quiet time after a change before the upload |
| `gpodder_full_check_hours` | 24 | 0 to 168 | A full comparison this often since the last success even with no change recorded, to catch drift. 0 disables it, so sync runs on change only |

"Sync now" runs reconcile in the request worker immediately, ignoring both.
Reconcile holds a cross-process `flock` on `.gpodder_sync.lock` in the data
directory, so it cannot overlap the leader's pass. If the lock is held, the
route returns 409 (a sync is already running).

After a database restore, the table may list URLs the server no longer holds,
or miss ones it does. MinusPod cannot see the server's side, so it corrects
only its own list. The docs say so.

### Failures

| Response | Handling |
|---|---|
| 401 or 403 | Stop the pass. Stored error `credentials_refused`. No retry until a change, a settings save, or Sync now |
| 3xx | Redirects are not followed. Stop the pass. Stored error `server_redirected`. No retry until a change, a save, or Sync now |
| 400 | Stop that device, continue with the others. Stored error `bad_request` |
| 404 on a target device | Stop that device, continue with the others. Stored error `device_not_found:<id>` |
| 429, 5xx, network error, timeout | Stop the pass. Stored error `server_unreachable`. Retry after `backoff_delay` |

Errors are stored as these fixed strings, never the server's text. The first
error of a pass is kept; the UI turns each into a sentence.

### Client

`src/gpodder_client.py`, modeled on `community_client._send`: `safe_get` and
`safe_post` with `URLTrust.OPERATOR_CONFIGURED`, `max_redirects=0`, a 4 MiB
response cap, a 20-second request timeout and a 60-second deadline, Basic auth
header built per request, never raises, returns a `Result`. Only the method
and status are logged. A server URL with userinfo, a query, or a fragment is
rejected when saved. `update_urls` pairs are returned as a map of sent URL to
stored URL, and a non-JSON 2xx body counts as success.

### API

All under `/api/v1`, documented in `openapi.yaml` and
`docs/api-and-webhooks.md`.

| Route | Purpose |
|---|---|
| `GET /settings/gpodder` | Settings, `passwordConfigured`, `feedAuthEnabled`, `defaults`, and `status`: state (`off`, `blocked`, `error`, `pending`, `idle`), blocked reason, last success, last error, next attempt, counts pushed per device |
| `PUT /settings/gpodder` | Update settings. 400 names the field. 409 when the password cannot be stored because encryption is unavailable. Bumps the change counter and clears the retry delay |
| `POST /settings/gpodder/test` | Lists devices with the saved credentials (`list_devices`, not `run_probe`). Always 200 with `ok`, `reachable`, `detail`. 10 per minute |
| `GET /settings/gpodder/devices` | Devices on the account, for the picker. 400 when not configured, 502 when the server refuses or is unreachable. 10 per minute |
| `POST /settings/gpodder/sync` | Run reconcile now. 10 per minute. 409 when the lock is held. 200 with `ran: false` when sync is off or blocked |

### UI

General tab, a new group header "Integrations", one `CollapsibleSection`
"gPodder sync":

```
Integrations
  gPodder sync                                   [ Off ]
    Server URL      [ https://sync.example.com        ]
    Username        [ alice ]   Password [ ******** ]
    Device name     [ minuspod ]
    [ Test connection ]

    Also push to these devices
      [x] phone (AntennaPod)   [ ] laptop        [ Refresh list ]
      Servers such as gpodder.net keep one list per device.

    Feeds to sync
      [x] Subscribed  [x] YouTube  [ ] Local  [ ] Recents
    [ ] Remove the original feed when adding the MinusPod one

    Last sync 2 minutes ago, 42 feeds on 2 devices     [ Sync now ]
    [ Save ]
```

- Explicit section save, per UI-CONTRACT.
- A warning line when authenticated feeds are enabled: the pushed URLs contain the
  feed key, and the sync server and every synced app will hold it.
- A blocked notice naming the blocked reason, including `BASE_URL` unset.
- A warning under the server URL while it starts with `http://`.
- Demo build: writes return 403 as elsewhere.

### Documentation

A new `docs/gpodder-sync.md` (what it does, the per-device caveat, the key
warning, troubleshooting), a glossary entry, the API page, `openapi.yaml`,
and CHANGELOG. The demo allowlist classifies the new settings and table, noted only in
`docs/demo-changelog.md`. Examples use `example.com`.

### Tests

- Reconcile: add, delete, kind switches, key rotation, identity change,
  replace switch written once, a URL never in both lists, batching, and a failed
  send leaves the table unchanged.
- Client: Basic header, no redirect followed, `[[]]` tolerated, rewritten URL
  stored, and 401 and 403 mapped alike.
- API conformance and registry tests, secret never returned.
- Frontend unit tests and a Playwright spec with screenshots at the contract
  widths.

## Decided by the builder

- Plain HTTP is allowed for `localhost` and literal loopback or private IP
  addresses, since self-hosted sync servers on a LAN are common, with a
  warning line in the UI. A LAN hostname needs HTTPS or an IP address, because
  a name cannot be checked without resolving it.
- A `BASE_URL` change is an environment change with no database event. It
  is caught by the startup increment, since changing it needs a restart.

## Live check

Run against oPodSync and Podfetch in local containers: add, delete, feed key
change, the replace switch, a wrong password, and per-device behavior. Neither
server reports an unknown device, so a selected device that no longer exists is
pushed to without an error. On oPodSync, the replace switch removes the
original for the entire account.

Not run: gpodder.net itself, a retry after a 5xx, batches over 100 URLs, and a
server that rewrites a URL (covered by unit tests with a stubbed client).

## Review changes

- Upstream removals (replace switch) are planned from every desired
  subscribed feed that has a `served` row or is being added and has no
  `upstream_removed` row, so a partial failure cannot lose one, and turning the
  switch on later applies to feeds already pushed.
- Deleting a feed's served URL because the feed is gone also deletes that
  device's `upstream_removed` rows for the slug; a kind switch turned off
  keeps them.
- An aborted feed delete clears the delete marker and bumps the change
  counter, so a pass that ran inside the window re-adds the URL.
- The server URL is saved normalized (lowercase scheme and host, no trailing
  slash, path kept), and the identity uses that form.
- `targetDevices` holds at most 20 entries; duplicates and the own device ID
  are dropped on save.
- A save that changes `serverUrl` or `username` to a different non-empty value
  requires a non-empty `password` in the same request (400 otherwise), so a token
  cannot redirect the saved password. An empty `serverUrl` clears the saved
  password.
- A configuration import writes `gpodder_enabled` as false and adds a warning
  to the import result.
- An import that changes the server or username without including a password
  removes the saved password; imported values pass the same validation as the
  route.
- `status()` does not decrypt the password. `password_unreadable` is recorded
  by the pass that finds it.
