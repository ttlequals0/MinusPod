# Client API: Design

Issue #1318 (RFC: player app spec and client API).

One spec covers the entire client API. It is built in full and released in
3.0.0. The sections are in build order: identity first, then listening sync.
Sections for playback, the library, history, and cut feedback follow.

## Context

The API is one Flask blueprint, `api`, at `/api/v1` (`src/api/__init__.py`).
Its `check_auth` hook accepts a browser session or an API token. An API token
is `mp_` plus 43 characters, stored as a SHA-256 hash, with at most 25 active
(`src/database/api_tokens.py`). A token has full access except to the routes
in `SESSION_ONLY_ENDPOINTS`.

When no password is set, the instance is open by design: `check_auth` returns
before it checks any credential.

There is one user. The listening tables added in 2.107 have no owner column.

The pairing that exists today is for the Mac app. The launcher mints a
short-lived token on loopback, and a phone page uses it to list feed addresses
(`src/api/app_pairing.py`, `src/pairing_tokens.py`). It issues no credential.

MinusPod can listen on a feed-only port. `FeedListenerMiddleware` tags a
request by the port it arrived on, and `_gate_feed_listener` returns a bare
404 for anything except GET or HEAD of `FEED_LISTENER_ENDPOINTS`
(`src/main_app/__init__.py`). A request dispatched from Culvert receives the
same tag.

Failed sign-ins are counted per IP address: 5 failures within 15 minutes lock
that address for 15 minutes (`src/database/auth_lockout.py`). Only public
addresses are ever locked. `record_attempt` does nothing for a private
address.

## Goal

A player app pairs with a server once. It receives a token that identifies one
device of one profile, and it uses that token on a client API that is separate
from the admin API. Via that API, the app syncs listening per profile, plays
the correct audio in every processing state, reports on cuts, and reads
statistics. An operator can expose the client API on its own port. An existing
podcast app that supports gPodder sync can also sync with a profile, with no
change to that app.

## Non-goals

- Local network discovery. The server does not announce itself. An app
  receives the address from the QR code or from the listener.
- A push gateway and the Culvert tunnel. The server sends a wake-up request to
  an address that a device registers, and it runs no delivery service.
- The gpodder.net directory and social routes: top lists, suggestions, shared
  podcast lists, and favorites.
- A change to the episode ID rule.
- A batch playback route.
- Roles, per-profile permissions, profile passwords, and single sign-on.
- Any change to admin API tokens.
- Any change to the Mac app pairing at `/app/pairing`. It lists feed addresses
  and issues no credential, so it remains separate.

## Decisions already made in #1318

- The client path is `/api/v1/client/`, separate from the admin API.
- The client path requires a device token on every server, including one with
  no password set.
- Every device is a client. No device token has admin rights, and pairing
  never grants admin access.
- A profile keeps one listener's data separate. It has a unique username and a
  display name, and no role.
- Pairing uses a username and a 6-digit PIN, or a QR code.
- A listener can add and remove devices on their own profile.
- An opt-in `MINUSPOD_CLIENT_PORT` serves the feed-listener routes plus the
  client path.

## Decision: A separate blueprint for the client path

A new blueprint, `client`, is registered at `/api/v1/client`, under
`URL_PREFIX` like every other route. Its code is in a new `src/client_api/`
package.

The blueprint has its own `before_request` hook with one rule: the request
must include `Authorization: Bearer` with an active device token. The hook
sets the profile and the device for the request. It reads no session, and it
runs no CSRF check because the client path ignores cookies. The rule applies
on an instance with no password set.

Two endpoints are exempt, and no others: the pairing claim, where a device
receives its token, and `GET /client/ping`. A test fails if a third endpoint
responds without a token.

`GET /client/ping` returns the server ID, the contract version, and whether
pairing is available. It returns no server name, no server version, no
username, and no feature list because anyone who can reach the port can call
it. An app calls it before pairing to confirm that an address reaches a
MinusPod server and that the server supports a contract version that the app
understands. A response in any other shape, such as the sign-in page of a
proxy, indicates that something between the app and the server responded.

Client endpoints are added to `SESSIONLESS_ENDPOINTS`, so that a client
response never sets a cookie.

A device token is rejected on the admin API, and an API token is rejected on
the client path. The two prefixes differ, so each side rejects the other's
token before any database lookup.

A failed bearer attempt on the client path is counted under the existing
bearer lockout key. Rate limits are defined in "Rate limits and polling".

On an instance with no password, the admin API remains open to every caller,
as it is today. This spec does not change that.

## Decision: Profiles

A new `profiles` table has an ID, a username, a display name, and a creation
time.

- A username is 5 to 32 characters: lowercase letters, digits, hyphen,
  underscore, and period. It is unique, and the comparison ignores case.
- The migration creates the first profile when the table is empty. Its
  username is `owner`, and the operator can rename it.
- At least one profile always exists. A request to delete the last profile
  returns 409.
- Deleting a profile revokes its devices and deletes its listening data.
- At most 50 profiles exist by default.

The admin API has `GET` and `POST /profiles`, and `PATCH` and `DELETE
/profiles/{id}`. They accept a browser session or an API token.

## Decision: Device tokens

A new `device_tokens` table has one row per paired device. A row has the
profile ID, the device ID, a device name, an app ID, the token hash, and a
display prefix. It also has the creation, last-seen, and revocation times.

- The device ID is the stable ID that the client already sends as `deviceId`
  in listening sync. A device that pairs again with the same device ID
  replaces its previous token.
- A token is `mpd_` plus 43 characters from `secrets.token_urlsafe(32)`. Only
  the SHA-256 hash is stored. The plaintext is returned once, in the claim
  response.
- The last-seen time is refreshed at most every 5 minutes, as it is for API
  tokens.
- At most 25 devices are active per profile by default.
- A password change does not revoke device tokens, and neither does "revoke
  all API tokens".
- Device tokens are excluded from config export.
- `DELETE /client/me/devices/{id}` accepts `withPaired` and returns the
  removed count and the devices that the removed device paired, as the admin
  route does.
- Removing a device by either route also voids a live pairing code that the
  device created.
- A device ID is 1 to 64 characters of letters, digits, period, underscore,
  and hyphen, and it starts with a letter or digit. A UUID is recommended. An
  ID with other characters cannot be named in a route.

| Route | Path | Credential |
|---|---|---|
| Who am I | `GET /client/me` | Device token |
| List my devices | `GET /client/me/devices` | Device token |
| Remove one of my devices | `DELETE /client/me/devices/{id}` | Device token |
| List a profile's devices | `GET /profiles/{id}/devices` | Session or API token |
| Remove a profile's device | `DELETE /profiles/{id}/devices/{deviceId}` | Session or API token |
| Remove all of a profile's devices | `DELETE /profiles/{id}/devices` | Session or API token |

A device can remove itself, which signs it out. Removing a device revokes its
token only.

A device row also records how the device was paired: from the web UI, or by
another device, with that device's ID. Device Management displays it.

- When the operator removes a device, the UI lists the devices that it paired
  and offers to remove them as well.
- `DELETE /profiles/{id}/devices` revokes every device and every gPodder app
  password of one profile. The listener then pairs again from the web UI.
- Without the record, a lost phone that paired a second device before it was
  removed would leave that device active, with nothing to show where it came
  from.

## Decision: Pairing

A new `pairing_codes` table has the profile ID, a PIN hash, a QR token hash,
an expiry time, a count of failed attempts, and a used time.

- A pairing code has a 6-digit PIN and a QR token of 43 characters. Both come
  from `secrets`.
- A code expires after 10 minutes, the same lifetime as a Mac app pairing
  token, and it can be used once.
- A profile has one live code. Creating a code voids the previous one.
- The QR code contains JSON: a format version, the server ID, the address
  list, and the QR token. It never contains the PIN.

| Route | Path | Credential |
|---|---|---|
| Add a device, any profile | `POST /profiles/{id}/pairing` | Session only |
| Add a device, own profile | `POST /client/me/pairing` | Device token |
| Claim | `POST /client/pair/claim` | None |

`POST /profiles/{id}/pairing` is added to `SESSION_ONLY_ENDPOINTS`. It mints a
credential, so it follows the same rule as creating an API token.

The claim body has either a username and a PIN, or a QR token. It also has the
device ID, a device name, and an app ID. A successful claim returns 201 with
the device token, the device feed key, the profile, the device, the server ID
and name, and the address list.

A failed claim returns one of three codes.

- `pairing_failed`: an unknown username, an incorrect PIN, or an unknown QR
  token. The three are indistinguishable to the caller.
- `code_expired`: the code for that username or QR token has expired.
- `code_void`: the code was voided, by too many incorrect PINs or by a newer
  code.

The last two codes are separate so that an app can tell the listener to
request a new code. With one code for every failure, a listener who typed a
correct PIN would be told to check it, and would retry a code that can no
longer work.

A finished code is retained for 24 hours so that the claim can return these
two codes, and then it is deleted. The cost is that `code_expired` and
`code_void` confirm that a username exists, for a username whose code finished
within the last 24 hours. The count on the code and the rate limit still
apply.

"Pairing is available" in the ping response is one value for the entire
server. It never depends on a username.

The lockout by IP address does not protect a PIN on a home network because
private addresses are never locked. The control that works there is the count
on the code: after 5 incorrect PINs, the code is void, and the operator
creates a new one. Five guesses out of one million is the exposure of one
code. The claim route also has a rate limit of 10 per minute per IP address.

Hashes are compared with `hmac.compare_digest`.

- A claim whose device ID does not match the device ID format returns 400
  before the code is examined.
- A claim that fails on the device limit leaves the code live.
- A code whose creating device has since been removed returns `code_void`.

## Decision: Listening data per profile

Six listening tables receive a profile ID: progress, Up Next, Up Next state,
items, statistics, and totals. Every existing row goes to the first profile.

Three of the tables assume one user in their keys. `listening_up_next` is
keyed by position alone, and `listening_up_next_state` and `listening_totals`
are single-row tables. Each of the six tables is rebuilt with the profile ID
in its key: the new table is created, the rows are copied, and the tables are
swapped. The triggers on `listening_statistics` are recreated per profile.

- The limits that apply to the server today apply to each profile: 200,000
  stored items, 64 MB of item data, and 1,000,000 statistics rows. A request
  still has at most 500 items. `GET /client/capabilities` lists the values.
- Deleting a profile deletes its listening data.

## Decision: Migrations

Every migration in 3.0.0 is automatic and loses no data.

- The server creates a database backup before the first 3.0.0 migration runs,
  as the encryption migration already does.
- The rebuild of the listening tables runs in one transaction. If it fails,
  the previous tables are unchanged, and the server reports the failure at
  startup.
- The schema migration takes the snapshot because no backup existed before
  schema migrations ran.
- If the totals differ after the copy, the server logs the mismatch and
  retains the recomputed totals.
- A database migrated by 3.0.0 cannot be opened by 2.x. Returning to 2.x
  requires the backup.

## Decision: Listening sync on the client path

| 2.x route | 3.0.0 route |
|---|---|
| `POST /api/v1/listening/sync` | `POST /api/v1/client/listening/sync` |
| `GET /api/v1/listening/up-next` | `GET /api/v1/client/listening/up-next` |
| `DELETE /api/v1/listening` | `DELETE /api/v1/profiles/{id}/listening` |
| `GET /api/v1/feeds/{slug}/episodes/{id}/listening` | Removed |

- The 2.x paths are removed in 3.0.0, with no alias and no notice period.
  Request and response shapes are unchanged.
- Every block of a sync request applies to the profile of the device token.
- The request retains its `deviceId` field. If it differs from the device ID
  of the token, the server returns 400.
- The rate limit on the sync route is counted per device.
- `DELETE /profiles/{id}/listening` is on the admin API. In the UI, Settings >
  Data Management prompts for the profile and for a confirmation.
- A listener erases their own data with `DELETE /client/me/data`, which a
  subsequent section defines.
- The listening section of a config export includes every profile, with each
  profile's data under its username. On import, data goes to the profile with
  the same username, and a missing profile is created. Device tokens are never
  exported.

## Decision: Sync items across apps

One profile may be used from several apps, and the apps do not have the same
features. The sync contract must not let one app remove what another app
wrote.

- Every sync item has a `schema` number, set by the app that writes it. The
  spec defines the number for each shared kind.
- The server stores item data unchanged and never removes a field.
- An app that rewrites an item sends back every field that it received,
  including fields that it does not understand.
- An app that receives an item with a higher schema number than it knows may
  display the item, and does not write it.
- An app that stores its own kind of item uses a prefixed name, such as
  `x-myapp-queue-layout`. A kind name matches `^[a-z0-9_-]{1,64}$`, as it does
  today, so the prefix uses hyphens. A kind without a prefix is one that the
  spec defines.
- The shared kinds and the shape of each value are in
  `docs/client-api/item-kinds.schema.json`. SubCast already stores `star`,
  `archive`, `bookmark`, `folder`, `filter`, and `playlist` items, so the
  shapes must be reconciled with it before the contract is stable.

## Decision: Up Next edits

Today, a device sends the entire Up Next list with a timestamp, and the list
with the latest timestamp replaces the stored list
(`listening_replace_up_next` in `src/database/listening.py`). An edit made
offline on one device therefore removes an edit made on another.

The `upNext` block of a sync request receives an optional `edits` list. Each
edit has a timestamp and one of four actions.

| Action | Fields |
|---|---|
| `add` | The episode, and `next`, `last`, or `after` with a named episode |
| `remove` | The episode |
| `move` | The episode, and the same placement fields as `add` |
| `clear` | None |

- The server applies the edits to the stored list in order of timestamp and
  returns the resulting list.
- An edit that names an episode that is not in the list is skipped and is not
  an error.
- An `add` of an episode that is already in the list moves it.
- A request with `items` still replaces the entire list, as it does today. It
  is the correct call for "replace my queue with this playlist", and a client
  that sends only `items` requires no change.
- The resulting list is capped at 500 entries. An `add` that would exceed the
  cap returns 413, and nothing in the request is applied.
- A request with both `items` and `edits` returns 400.
- An edit applies even if its timestamp is older than the stored list's.
- No table changes.

## Decision: Deletion markers

When a listener deletes an item or clears progress, the server retains a
marker so that the listener's other devices receive the deletion. Nothing
removes these markers today, and they count toward the limit on stored rows.

- A marker is retained for the change feed retention period, 30 days by
  default, and is then removed by the cleanup job.
- The marker lifetime has no setting of its own. It uses the change feed
  retention setting, so that the two cannot differ.
- A device that was away for longer sends a cursor that the server no longer
  has and receives `resync: true`. It then replaces its local copy with the
  server's, which has no deleted items.
- The server records two values per profile, one for progress markers and one
  for item markers. A cursor below the value for its own kind receives
  `resync: true`.
- After `resync: true`, an app must not send back an item that it has locally
  and that the server does not have. That item was deleted on another device.
  The test values include this case.

## Decision: The web player

The web player is an admin tool for manual edits and validation. It is not a
player for everyday listening.

- It no longer syncs listening progress, so its playback is not recorded in
  any profile and does not count in statistics.
- It retains a resume position in the browser only, in local storage. The
  position does not follow the operator to another browser.
- `useListeningProgress` no longer calls the server. The `listening` field is
  removed from the episode detail response.

## Decision: No held connections

No client route holds a request open. Every client route responds immediately,
and a client learns about changes by polling.

- The client path has no long polling, no server-sent events, and no
  WebSockets.
- A response that a client polls includes `pollAfter`, the number of seconds
  to wait before the next request. The value is short when an episode that
  the profile requested is in progress, and long otherwise.
- A client that polls sooner than `pollAfter` is limited by the status group's
  rate limit and receives 429 with `Retry-After`. There is no separate poll
  clock per device.
- A transfer of audio is not a held connection, and it uses the feed routes.

## Decision: Rate limits and polling

A rate limit on the client path is counted per device, by device token. A
count per IP address fails in two common setups. The devices of one household
share an address, and every request behind a reverse proxy may arrive from the
proxy's address.

- Each device has a separate allowance for each group of routes: status (the
  playback answer and the change feed), sync, search, feedback, and the
  library. A burst of status requests does not block a sync.
- The allowance per device per minute is 60 for status, 120 for sync, 30 for
  search, 30 for feedback, and 60 for the library. The library group covers
  the library, show, and episode lists. The numbers are constants in code, not
  settings.
- Polling sooner than `pollAfter` is enforced by the status group's limit
  alone. No per-device poll time is checked.
- The two routes without a token, the ping and the pairing claim, are counted
  per IP address because they have nothing else to count.
- A gPodder app password has its own allowance, as a device does.
- A 429 response is never counted toward the lockout.
- A 429 response includes `pollAfter` as well as `Retry-After`, so that an app
  reads one field in both cases.

The server selects `pollAfter` as follows.

| Condition | `pollAfter` |
|---|---|
| An episode that the profile requested is processing | 5 seconds |
| An episode that the profile requested is queued | 30 seconds |
| An episode is `waiting` with a known `waitUntil` | No sooner than `waitUntil` |
| Nothing is in progress for the profile | 300 seconds |

## Decision: Device feed keys

A paired app fetches feeds, audio, transcripts, and chapters via the existing
feed routes. How audio is served does not change.

Feed authentication has two key types today: the global feed key, and
subscriber keys that each cover one feed (`src/main_app/feed_auth.py`). A
third type is added: a device key.

- A device key is issued in the pairing claim and returned with the device
  token.
- It is valid for every feed on the server, as the global key is.
- It is revoked when its device is removed.
- It has the same two-part form as a subscriber key, an ID and a secret. The
  feed routes look the key up in this order: the global key, a subscriber key,
  then a device key.
- The server stores the secret encrypted, alongside a SHA-256 hash that the
  checks use. The encrypted copy lets the server build keyed links in the
  playback answer.
- A failed device key is not counted toward the lockout, as for every feed
  key.
- With feed authentication disabled, feed routes are open, and the device key
  is not required. A valid key that is presented anyway attributes the request
  to its profile, for the daily request limit and for Download History.
- An app that casts to a Chromecast gives the receiver an audio URL that
  includes the device key because the receiver fetches the audio itself. The
  key can fetch feeds and audio. It cannot sync, report, or read settings, and
  removing the device revokes it. 3.0.0 accepts this exposure and adds no
  separate cast key.

A device key also works via Culvert because Culvert serves the feed routes.
The client path has no audio, transcript, or chapter routes, and no signed
URLs.

## Decision: The playback answer

`GET /client/feeds/{slug}/episodes/{id}/playback` returns everything a player
requires for one episode.

| State | Meaning | Source today |
|---|---|---|
| `ready` | The clean cut is available | `processed` |
| `streaming_preview` | Cut audio from Streaming JIT, until a full run replaces it | `streamed` |
| `queued` | In the queue, and the queue is progressing | `pending` |
| `processing` | A run is in progress | Job state |
| `waiting` | Paused for a reason outside the episode | `deferred`, a hold, the processing schedule, or a SponsorBlock wait |
| `awaiting_approval` | Held until the operator approves it | Approval hold |
| `failed` | The last run failed | `failed` or `permanently_failed` |
| `not_requested` | Known to the server, and never requested | `discovered` |
| `audio_removed` | Processed earlier, and the retention setting removed its audio | "Audio removed" |
| `passthrough` | Served without processing | The feed's pass-through mode |
| `direct` | A direct feed: the server has no audio | The feed's `direct` mode |

| Field | When it is present |
|---|---|
| `state` | Always |
| `mediaVersion`, `provisional`, `provisionalReason` | When audio exists. `provisional` is true for a cut that a full run will replace. The reason is `preview` or `known_ads_only` |
| `replacesVersion` | For `queued`, `processing`, and `waiting`, when an earlier cut existed. It is the version that is being replaced |
| `canRequest` | For `audio_removed`. Whether the profile can request processing now |
| `audioUrl`, `transcriptUrl`, `chaptersUrl` | When they exist. Each is a feed route URL with the device key |
| `duration`, `adSecondsRemoved` | When the episode is processed |
| `queuePosition`, `stage`, `progress` | For `queued` and `processing`. `queuePosition` starts at 0 |
| `waitReason`, `waitUntil` | For `waiting`. The reason is `service_offline`, `rate_limited`, `sponsorblock`, `paused`, or `outside_schedule`. `waitUntil` is null when the server does not know it |
| `retryable` | For `failed`. False for a permanent failure |
| `publisherAudioUrl` | Always, from the feed, for a private feed too |
| `originalUrl` | When the server retains its original |
| `pollAfter` | Always |

- Every response that returns episodes in a list includes this same playback
  object on each row: the library, Up Next, the latest list, and search. A
  screen of 50 episodes requires one request, and an app reads one shape
  everywhere.
- `state` is a single field. It states what can be played now.
- `passthrough` and `direct` are feed modes. An episode of such a feed always
  reports that value. The other states come from the episode.
- When two states apply, the answer is what can be played now. A preview with
  a full run in progress reports `streaming_preview`. A failed episode that is
  queued again reports `queued`. A run with nothing to play reports
  `processing`, `waiting`, `awaiting_approval`, or `queued` by its job state.
- `waitReason` is `paused` when processing is paused and `outside_schedule`
  when the processing schedule is closed. A provider account change is
  reported as `rate_limited`.
- An early cut of a YouTube episode with only known ads removed is `ready`,
  with `provisional` true and the reason `known_ads_only`. The web UI displays
  it as "Known ads only". The full run that replaces it is a new media
  version. It is a flag on `ready` so that an app that ignores the flag still
  plays the episode.
- An episode that is being reprocessed reports `queued` until its run starts
  and `processing` after. The audio route returns 503 for it until the new cut
  is published, and the previous file is not served in the meantime
  (`serve_episode` in `src/main_app/routes.py`). `replacesVersion` tells an app
  that the run is a recut and that a copy it already downloaded is still valid
  to play.
- A local feed holds its own audio and still serves its previous cut during a
  reprocess. Its state is the same, and `audioUrl` remains present.
- `audio_removed` is separate from `not_requested` because the episode has
  progress, sessions, and possibly a rating. An app retains a copy that it
  already downloaded.
- There is no separate progress route on the client path. The playback answer
  includes the progress fields.

## Decision: Requesting processing

`POST /client/episodes/prepare` queues episodes. The body is a list of
episodes, or a show with `latest` set to a whole number.

- Any paired device can call it.
- `latest` is limited by a setting, `latestPerRequest`, with a default of 10
  and a range of 1 to 50. A request above the setting returns 400.
- An unknown episode or show returns 404.
- A profile can request at most 50 episodes per day by default. The limit is
  one server-wide setting, `requestsPerDay`, from 1 to 1000.
- A request is all or nothing. One that would pass the limit queues nothing and
  returns 429 with the time at which the count resets.
- The day resets at midnight in the server's time zone, the one that the
  processing schedule uses.
- An audio request with a device feed key that would start processing counts
  as a request, and at the limit it returns 429 with the reset time.
- An administrator can reset one profile's count.
- A request for an `audio_removed` episode counts as any other request.
- A request counts against the provider spend cap, which remains the limit on
  cost.
- The response has the playback state of each episode.

## Decision: The original audio

A player has two uses for the original, and each has its source.

- **Playing while the cut is prepared.** The app plays `publisherAudioUrl`.
  The server often has no copy yet at that point.
- **Marking a missed ad.** The report must refer to the audio that the server
  cut because the publisher may serve different ads on each request. The app
  uses `originalUrl`.

`GET /client/feeds/{slug}/episodes/{id}/original.mp3` serves the retained
original with a device token, or with the device feed key as `?key=` for a
player that cannot send a header, and supports range requests. It returns 404
when the original is no longer retained. It is the same handler as the admin
route.

- The file is always the server's stored original, never the publisher's.
  `originalUrl` includes the device feed key.

- An app prefers `originalUrl` when it is present, and falls back to
  `publisherAudioUrl`.
- A position saved on the publisher's audio is stored as such, as it is for a
  direct feed. Its conversion to the clean cut is best effort, and the result
  is always marked approximate. The publisher may have served different ads,
  and the server does not store the length of the file that the app played.
- When the episode has chapters, the app also saves the chapter that the
  listener was in. The server keeps the converted position inside that chapter
  on the clean cut. If the converted position is in another chapter, the
  server moves it to the start of the saved chapter. Without chapters, the
  position is converted as it is.
- Every missed-ad report states its audio: `clean`, `server_original`, or
  `publisher`. A report made on the publisher's audio is stored as
  approximate. It is flagged for the operator and never changes a cut.

## Decision: Media versions

The served feed already puts a version in each audio URL. The API exposes that
version as data.

- `mediaVersion` is a field on episode detail, on episode list rows, and in
  the playback answer. Listening sync retains its 2.x field names, so a sync
  progress entry has the same number in its existing `processedVersion` field.
- A recut is reported in the change feed as a `version_changed` event with the
  previous and the current version. There is no separate versions route.
- Audio, transcript, and chapter responses include the header
  `X-MinusPod-Media-Version`, which states the version served. A client that downloads all three compares the headers and
  fetches again if they differ.
- A response that does not originate from the server may omit the header. A
  client then uses `mediaVersion` from the playback object.
- `audioUrl`, `transcriptUrl`, and `chaptersUrl` may be on a different host
  from the server. A client uses each URL as given and never builds one. These
  two rules allow a 3.0.x release to serve files from object storage (#1342)
  without a change to the contract.
- The audio route is unchanged: a request for a version that no longer exists
  receives the current cut, so feed URLs stored by podcast apps continue to
  work.
- A full run that replaces a Streaming JIT preview is a new media version.

Positions survive a recut without a history of cut maps.

- Every saved position has `originalPosition`, the same point on the original
  audio. A client sends both `position` and `originalPosition`.
- A sync response returns each position already converted to the current cut,
  with its `mediaVersion`. A sync row has `converted`, `approximate`, and
  `originalPosition`. There is no remap route.
- When an episode is recut, the server computes `originalPosition` for every
  stored position on that episode that has none. It uses the outgoing cut map
  before it discards that map.
- A position that arrives after a recut, with a previous `mediaVersion` and no
  `originalPosition`, cannot be converted. The server stores it and returns it
  with `converted: false`, for every device of the profile.
- If a saved point is now inside a cut, the converted position is the first
  moment after that cut, after its replacement audio.

## Decision: Neutral keys

A client names a show and an episode with keys that it can compute from a
feed, without the server. Both rules already exist in the code and do not
change.

- **Show key.** The source show's GUID, as `resolve_source_guid` in
  `src/utils/source_guid.py` computes it. That is the feed's declared
  `podcast:guid`. Without one, it is the UUIDv5 of the feed's canonical URL in
  the Podcasting 2.0 namespace. The canonical URL is the target of a permanent
  redirect or of a moved-feed notice, with a lowercase host and no default
  port.
- **Episode ID.** The first 12 hex characters of the MD5 of the trimmed item
  GUID. Without a GUID, the same hash of the enclosure URL
  (`generate_episode_id` in `src/rss_parser.py`).

Every feed and episode response includes its show key alongside the slug and
the episode ID.

`resolve_source_guid` returns no key, with the status `private`, for an
address that it judges to be private. The test values show two such cases: an
address with a token in its query, and an address with a non-default port.

- Every reference to an episode is the pair of show key and episode ID. An
  episode ID is unique only within one show and is never used alone.
- An episode without a GUID receives its ID from its enclosure URL. If the
  publisher changes that URL, the ID changes, and the episode appears as new
  with none of its progress. 3.0.0 retains the rule and documents this limit.
  A changed rule would re-key every stored episode. Removing the query
  string would give one ID to every episode of a feed that identifies its
  episodes by query, such as `download.php?id=123`.
- `docs/client-api/test-vectors.json` lists inputs with the keys that they
  must produce: trimmed GUIDs, URLs with and without a scheme, a trailing
  slash, an uppercase host, and a default port. The server's own functions
  generate the file, and a test fails if the two differ.

The show key comes from the feed, not from the directory where the show was
found. A show found via iTunes and the same show found via PodcastIndex have
one key in two cases. The feed declares a GUID, or both addresses lead to the
same canonical URL.

- A key that a client computes offline is provisional. The match response
  returns the server's key for each show, and the client adopts it.
- On follow and on match, the server fetches the feed and looks for an
  existing feed with the same show key, and then for one with the same audio,
  before it creates one. In 2.x, a new feed is compared with existing slugs
  only.
- A private feed has no source GUID today, so that it cannot be identified
  outside the server. For the client API, the server computes the same
  derivation for a private feed and returns it to paired devices only.
- Two addresses for one show that share no declared GUID, no permanent
  redirect, and no moved-feed notice produce two keys. The server then has two
  feeds for that show, unless a device adds the second address and its audio
  links match those of the first. This spec does not add a way to merge them.

A feed that a device adds is keyed by a key derived from its own address. The
GUID that the feed declares is not used for its identity, so that a device
cannot take the key of an existing show. A feed that an administrator adds
follows the rule above unchanged. When an app asks for a show by key, the
server prefers a feed that the profile follows, then a feed that an
administrator added, then the oldest. Before the server creates a feed from a
device's address, it compares the fetched feed's 10 latest episodes with the
episodes of its existing feeds. If at least 3 distinct audio links are the
same as those of one existing feed, no feed is created, and the profile
follows that feed. A fetched feed with fewer than 3 distinct links joins only
when it has at least 1 and every one matches. The query string is part of a
link.

`POST /client/resolve` takes a list of outside references: a feed URL or a
podcast GUID, with an item GUID or an enclosure URL. For each one, it returns
the slug, the episode ID, the playback state, and the media version, or
`unknown`.

## Decision: The library

A feed exists once on the server, and every profile can follow it. A profile's
library is its list of followed shows.

| Route | Purpose |
|---|---|
| `GET /client/library` | The shows that the profile follows |
| `PUT /client/library/shows/{showKey}` | Follow. Adds the feed to the server when it does not exist |
| `DELETE /client/library/shows/{showKey}` | Unfollow, for this profile only |
| `POST /client/library/shows/{showKey}/route` | Set how this profile listens to a show: `direct` or `minuspod` |
| `POST /client/library/match` | Match a list of shows at the first pairing |

- A follow has a `route`, `direct` or `minuspod`. It is a preference of that
  profile, and two profiles can follow one show with different routes.
- The feed's processing mode is a server setting, and only the web UI changes
  it.
- The server starts processing a `direct` feed when the first profile requests
  `minuspod` for it and the setting that allows a device to add an
  auto-processed show is enabled. With that setting disabled, the
  follow remains `direct`, and the response states that.
- When no profile follows a feed as `minuspod`, the server may stop processing
  its new episodes.
- Each show in `GET /client/library` includes its processing mode, its
  streaming setting, and whether it is processed automatically, so that an app
  can display them.
- A new `direct` feed mode is added. The server fetches and parses the RSS on
  its normal schedule, and it downloads and processes no audio. The app plays
  the publisher's audio URL, so a direct show plays when the server is
  unreachable.
- Pass-through is unchanged. It relays the publisher's audio via the server,
  which `direct` does not.
- A direct feed is an ordinary feed record. Switching it to `minuspod` changes
  its mode, and its history remains attached.
- What a feed does to its audio is shared and is changed only in the web UI.
  How a profile listens to a show is per profile.
- When the last profile unfollows a feed, the server retains it. The feed list
  in the web UI displays each feed's follower count and can filter to feeds
  that nobody follows.
- A private feed is an ordinary shared feed. It can be flagged private, so
  that its URL is masked in the UI and never used in a share link.

An app can be used with no server and paired afterward.

- The app creates shows, progress, and Up Next on the device with the neutral
  keys.
- At the first pairing, the app sends its show list to `POST
  /client/library/match`. For each show, the server checks the show key, then
  the feed URL. If the feed exists, the profile follows it. Otherwise, the
  server adds it as a direct feed. The response states the result for each
  show.
- Progress merges per episode, and the latest change takes precedence.
- Up Next is one ordered list and cannot merge per item. If the profile
  already has one, the app prompts the listener to select which list to
  retain.
- A large first upload is sent as several sync requests of at most 500 items.

## Decision: Sessions and statistics

The server stores daily counters per device today (`listening_statistics`). A
session log is added alongside them.

A sync request receives a `sessions` block. Each session has the following
fields.

| Field | Meaning |
|---|---|
| `sessionId` | Created by the device. A repeated upload of the same ID is ignored |
| Show key, episode ID, `mediaVersion` | What was played, and on which cut |
| `startedAt`, `wallSeconds` | When it started, in UTC, and how long it ran |
| `utcOffsetMinutes` | The device's UTC offset when the session started |
| `fromPosition`, `toPosition` | The range on the cut, with the same range on the original audio |
| `speed`, `trimSavedSeconds` | Playback speed, and time saved by trim silence |
| `endReason` | `paused`, `finished`, `skipped`, or `switched` |

- Sessions are stored per profile in a new `listening_sessions` table, with a
  separate cursor in the sync response.
- At most 500,000 sessions are stored per profile by default. The server never
  deletes a session that it has not counted: before it removes the oldest
  sessions, it adds them to rollup rows.
- The ad time of a session is the length of its range on the original audio
  minus the length of its range on the cut. The server calculates it from the
  session's own two ranges when the session arrives, and stores the number. It
  does not use the current cut map, which may belong to a subsequent cut.
- For a device and day that has sessions, totals come from the sessions.
  Otherwise, they come from the daily counters. Nothing is counted twice.

| Route | Returns |
|---|---|
| `GET /client/listening/stats` | Totals by `day`, `show`, `episode`, or `hour`, between two dates |
| `GET /client/listening/stats/summary` | All-time totals: listened, saved by speed, by trim silence, by skipping, and by ad cuts, plus streaks |
| `GET /client/listening/history` | Sessions, latest first, paged |
| `GET /client/listening/wrap/{year}` | The numbers for a year. The app draws the cards |
| `GET /client/listening/insights` | Completion rate and usual drop-off point per show |

Rollup rows are stored in a new `listening_rollups` table, one row per
profile, show, and month. A row has the time listened, the ad time saved, the
number of sessions, and the number of episodes finished.

- Every total is the rollup rows plus the stored sessions, so a number that an
  app displays never decreases.
- A rollup retains all-time totals, totals per show, and history per month.
  For the removed sessions, it loses the time of day, the device, and the
  exact ranges.
- An import that has totals without session detail writes rollup rows. Totals
  that name no show are written to a row without a show key, dated at the
  start date of the import. This replaces a separate opening balance.
- Rollup rows are small. 200 shows over 10 years is 24,000 rows.

A day is the listener's local day.

- The server computes the day of a session from `startedAt` and
  `utcOffsetMinutes`. It never uses its own time zone.
- A session that crosses local midnight is split at midnight when it is
  counted, and each day receives its share.
- A stored session retains the offset that it was recorded with, so travel and
  daylight saving time do not change past days.
- The server stores an offset. An offset requires no time zone database on the
  server, and its meaning does not change when the rules of a time zone
  change.
- The daily counters already take their day from the app, so sessions and
  counters agree.

## Decision: Import from other apps

Import is done in the web UI only. No client route exists for it, and a device
token cannot call it.

| Step | Route | What happens |
|---|---|---|
| Upload | `POST /import` | The request has the source, the target profile, and the file. The server parses what it requires and discards the file |
| Preview | `GET /import/{id}` | Matched and unmatched shows and episodes, and what would be written |
| Commit | `POST /import/{id}/commit` | The operator selects which shows the profile follows via MinusPod, which as direct feeds, and which to retain as history only |
| Undo | `DELETE /import/{id}` | Removes everything that the import wrote |

- Every importer is a converter from one app's export into one documented JSON
  format, the MinusPod import format. A file in that format is also a source,
  so anyone can write a converter for another app without a change to the
  server.
- 3.0.0 includes the `pocketcasts`, `opml`, `csv`, and `minuspod` sources.
  Pocket Casts is tested against a real export.
- `apple` and `spotify` are documented as planned and untested. No real export
  was available for either.
- An importer verifies its input before it writes. If an expected table or
  field is missing, it stops with a message that names what is missing, and it
  imports nothing.
- Every imported row retains an ID from its source, so importing the same file
  a second time adds nothing.
- A show that the server cannot match is listed in the preview for the
  operator to resolve. It is not dropped.
- The MinusPod import format has shows, episodes with position and played
  status, sessions where the source has them, and totals.
- Shows are matched by show key, then by title via `/podcast-search` when the
  source has no feed URL.
- Imported positions are on the publisher's audio and are stored as such.
- Totals are written to rollup rows. Per-play history becomes sessions.
- Every row that an import writes has the import ID, which is what undo
  removes.
- Settings > Data Management receives the import screen. `POST
  /feeds/import-opml` is unchanged.

The following notes on the two untested sources come from public descriptions
because no real export was available. They are leads for a converter and are
not part of the contract.

| Source | What public descriptions show | Consequence |
|---|---|---|
| Spotify | The extended streaming history is JSON. A podcast play has `ts` (the end time in UTC), `ms_played`, `episode_name`, `episode_show_name`, and `spotify_episode_uri`. Some records have null names | No feed URL and no position within an episode. It can supply listening time per show by name. It cannot supply resume positions |
| Apple Podcasts | The Mac app stores a SQLite database with `ZMTPODCAST` (`ZFEEDURL`, `ZTITLE`) and `ZMTEPISODE` (`ZTITLE`, `ZENCLOSUREURL`, `ZLASTDATEPLAYED`). Dates count seconds from 2001 | Feed URLs are present, so shows can be matched by show key |

- A Spotify file also has the account's username and IP addresses. The
  importer reads the fields above and discards the rest.

## Decision: Cut feedback

A listener reports from the player. Review remains in the web UI.

| Route | Purpose |
|---|---|
| `GET /client/feeds/{slug}/episodes/{id}/segments` | Each cut, held, and kept segment: its ID, its start and end on the original audio and on the cut, sponsor, confidence, status, pattern ID, and SponsorBlock UUID |
| `PUT` and `DELETE /client/feeds/{slug}/episodes/{id}/rating` | Thumbs up confirms every cut segment. Thumbs down records notes for the operator |
| `POST /client/feeds/{slug}/episodes/{id}/missed-ad` | A position with its `originalPosition`, an optional end and sponsor, and the audio it refers to |
| `POST /client/feeds/{slug}/episodes/{id}/segments/{segmentId}/flag` | "That was not an ad" for one segment, with the segment's start and end on the original audio |
| `POST /client/feeds/{slug}/episodes/{id}/bad-cut` | A position where content was removed in error, with no segment ID |
| `POST /client/patterns/{id}/vote` | A vote on a community pattern |
| `POST /client/feeds/{slug}/episodes/{id}/sponsorblock/vote` | A vote on a SponsorBlock segment |
| `GET /feedback/reports` | Admin API: the review queue, with open feedback across episodes |
| `POST /feedback/reports/{id}/apply` and `/dismiss` | Admin API: apply or dismiss one item |

- One setting determines what every type of listener feedback does: a rating,
  a report, and a vote. Its values are "recorded for review" and "act
  directly", and the default is "recorded for review".
- With "recorded for review", feedback is stored and changes nothing. Each
  item waits in the review queue in the web UI, with Apply and Dismiss.
- With "act directly", feedback does what the same action does in the web UI.
  A thumbs up confirms every cut segment and starts the SponsorBlock upvote. A
  report that is not approximate is applied as a correction, and the episode
  is marked for a recut. A vote is sent.
- A change of the setting to "act directly" does not apply the items that are
  already in the queue.
- A rating is a review action on the cut, and an episode has one. The rating
  route is a client mount of the existing handler. A thumbs down stores notes
  for debugging and changes no cut. The server records which profile sent a
  rating.
- A missed-ad report, a flag, and a bad-cut report are stored in a new
  `listener_reports` table. A row has the profile, the episode, the media
  version, the positions on the original audio, and whether the cut was
  provisional. Its status is open, applied, or dismissed.
- Reports include positions on the original audio so that a report still
  identifies its audio after a recut. A missed-ad report includes
  `originalPosition`. A flag includes the segment's start and end on the
  original audio as well as its ID. A report that has neither, on a version
  that is no longer current, is stored as approximate.
- A bad-cut report is for a listener who hears content jump, in an app that
  does not load the segment list. The server attaches the report to the
  segment that has a boundary closest to the position, within 30 seconds. If
  no boundary is that close, the report is stored as approximate.
- A bad-cut report always goes to review, with either value of the setting.
  The server inferred the segment, and restoring audio on an inference could
  return an ad to every listener.
- An approximate report never changes a cut.
- A report on a provisional cut is stored with that mark, so that the review
  queue can rank it lower or dismiss it once the full cut exists.
- The two vote routes are client mounts of the existing handlers. A vote is
  sent with the server's AdSieve instance and SponsorBlock user ID, so a
  pattern or a segment has one vote per server. A pattern downvote disables
  that pattern on the server, as it does in the web UI.
- Confirming, rejecting, adjusting, approving, and recutting are done in the
  web UI.

## Decision: Discovery and feed metadata

| Route | Purpose |
|---|---|
| `GET /client/podcast-search` | Search by name, a client mount of the existing handler |
| `GET /client/podcast-search/top` | Charts by category, from the configured provider. New |
| `GET /client/youtube/search` | A client mount of the existing handler |
| `POST /client/feeds/preview` | Show details and recent episodes for a feed URL, with nothing stored or processed. New |
| `GET /client/search` | Transcript and episode search, limited to the profile's library. Each hit has its timestamp and media version |
| `GET /client/people/episodes` | Episodes in the profile's library with a `podcast:person` tag that has a given name, or a given `href`. New |
| `GET /client/feeds/{slug}/episodes/{id}/share` | The publisher's public link for a show, an episode, or a timestamp. Never a private or keyed URL |

Feed and episode JSON on the client path receive the Podcasting 2.0 data that
the served feed already passes through: persons, podroll, funding, location,
timed links, and chapter artwork. Each field has the names and values of its
Podcasting 2.0 tag.

- A person has the attributes of `podcast:person`: the name, `role`, `group`,
  `img`, and `href`.
- The person search matches the name exactly, ignoring case. It has no person
  IDs and builds no index of people, so two people with one name are returned
  together. A search by `href` is exact where a feed provides one.

## Decision: The change feed and the device poke

`GET /client/events?since=<cursor>` returns the typed events for the profile
since the cursor, a new cursor, `more`, and `pollAfter`. It is the route that
a client polls.

- Every event has a sequence number that only increases. The cursor marks the
  last event that the client received. A timestamp is not used because two
  events can share one, and a clock can be corrected backward. Listening sync
  already reads changes by sequence number.
- The cursor is opaque. A client stores it and returns it, and does not read
  it.
- `more` is true when further events are waiting, and the client then requests
  again immediately.
- An event about an episode includes the episode's current playback object, so
  that an app updates a list row without a second request.

- Event types: `episode_ready`, `requested_ready`, `version_changed`,
  `awaiting_approval`, `processing_failed`, `audio_removed`,
  `library_changed`, and `wrap_ready`.
- `audio_removed` is sent when retention, or an administrator's delete,
  removes the processed audio of an episode.
- `library_changed` is sent when a show is added to or removed from the
  profile's library. It is not sent until the library exists.
- A profile that requested an episode receives `requested_ready` in place of
  `episode_ready`. Other profiles receive `episode_ready`.
- A failure that will be retried sends no event. `processing_failed` is sent
  when a run ends in a failure that is not retried.
- Events are stored in a new table for 30 days by default. A cursor older than
  the retention period returns `resync: true`, and the client refreshes its
  library and sync state in full.
- Per-device notification choices are stored on the device. The feed returns
  everything that the profile may see, and the app filters.

A device may register a poke with `PUT /client/me/devices/{id}/poke`. When an
event occurs for its profile, the server sends a request to the registered
address, and the app then polls the change feed. A poke has one of two types.

| Type | The device registers | The server sends |
|---|---|---|
| `webpush` | An address and the app's two Web Push encryption keys | A standard encrypted Web Push message. UnifiedPush uses Web Push between the application server and the push server, so this type covers UnifiedPush |
| `plain` | An address and an opaque token | A request with the token and a fixed body. This type covers an ntfy topic, or a relay that an app author runs |

- A poke states only that something changed. It never includes a show title or
  an episode title because it passes through a third party.

- A `plain` poke uses the existing webhook sender. A `webpush` poke requires
  one new dependency for Web Push encryption, and a VAPID key pair that the
  server generates once.
- The allowlist matches by host because every UnifiedPush device receives its
  own address under one host.
- An access token for a private ntfy server is a setting per allowed host. A
  device never supplies one.
- The access token is stored encrypted like an API key and is never returned.
- A poke URL must be on a host in an allowlist that the operator controls. The
  list is empty by default, so the poke is disabled until a host is allowed.
  Without this, a paired device could make the server send requests to any
  address, including one inside the operator's network.
- When a device registers a poke on a host that is not allowed, the server
  rejects it and records the request. Settings > Device Management displays
  the device, the app, and the host, with Allow and Ignore. Allowing a host
  allows it for every device.
- No host is trusted by default.
- MinusPod builds and runs no push gateway. Push delivery is not part of
  3.0.0.

## Decision: Profile export and erase

- `GET /client/me/export` returns everything stored for the profile as one
  JSON file: the profile, the library, progress, Up Next, items, sessions,
  statistics, and reports.
- `DELETE /client/me/data` erases the same data for that profile. The request
  body must include the profile's username. The profile and its devices
  remain.
- Deleting a profile in the web UI erases its data and revokes its devices.
- An erase keeps the profile, its devices, and its limit counters. The export
  has no statistics and no reports until the server stores them.

## Decision: Retention and episodes in use

Retention is a server rule that removes an episode's audio after a set time.
It does not consider profiles, so it can remove an episode that a listener is
halfway through.

- Retention skips an episode in any of three cases. It is in any profile's Up
  Next. Any profile has partly played it within the last 30 days. A profile
  requested it, and it is still queued or running.
- One switch alongside the retention setting, enabled by default, controls
  this. The 30 days are adjustable.
- The rule applies to processed audio. It does not apply to the sweep that
  removes retained originals.
- A copy on a phone does not protect an episode. The phone has its own copy,
  which still plays.
- The additional disk use is bounded: Up Next lists are short, and the 30 days
  stop an abandoned episode from being retained indefinitely.
- An episode that retention does remove reports `audio_removed`.

## Decision: A gPodder server

MinusPod is a gPodder client today: it sends the feeds that it serves to a
gPodder server (`src/gpodder_sync.py`). In 3.0.0, it also acts as a gPodder
API v2 server, one account per profile. This lets an existing app such as
AntennaPod sync with a profile without any change to the app.

Only the routes that sync apps use are implemented.

| Group | Routes | In 3.0.0 |
|---|---|---|
| Sign-in | `POST /api/2/auth/{username}/login.json` and `logout.json` | Yes |
| Devices | List and update devices | Yes |
| Subscriptions | Per device and combined, including `POST /api/2/subscriptions/{username}/{deviceid}.json` | Yes |
| Episode actions | `GET` and `POST /api/2/episodes/{username}.json` | Yes |
| Settings | Settings storage | Yes |
| Device synchronization | Sync between devices | Yes |
| Directory and social | Top lists, search, suggestions, shared podcast lists, favorites | No. A directory request returns an empty list |

Sign-in uses a generated password.

- gPodder signs in with a username and a password via HTTP Basic. A profile
  has no password, and that does not change.
- "Add a gPodder app" in Device Management, or from a paired device for its
  own profile, generates a long random password and displays it once. The
  listener enters the profile username and that password in the app.
- Each app password is its own entry in Device Management, with a name and a
  last-used time, and it can be removed individually. Only its hash is stored.
- An app password is valid only on the gPodder routes. It is rejected on the
  client path and on the admin API.
- It counts toward the devices-per-profile limit, incorrect passwords count
  toward the lockout, and "Remove all devices" removes it.
- The login route returns a `sessionid` cookie, as the protocol defines. The
  cookie is valid only on the gPodder routes. Basic credentials are also
  accepted on every request.
- gPodder sends the username and password with requests, and many apps store
  them as typed. That is weaker than a device token and is a property of the
  protocol. A random password per app limits the exposure to one entry that
  can be removed.

The server exchanges feed addresses in both directions because a gPodder app
knows a show only by its feed address and plays the audio of that feed.

- Each gPodder app entry receives a device feed key as well as its password.
- In a subscription list that the server sends, a show that the profile
  follows as `minuspod` has its MinusPod feed address with that key. A show
  followed as `direct` has the publisher's address.
- When an app uploads a publisher's address, the server matches it to an
  existing feed by show key and records the follow.
- The exchange uses the subscription changes, and does not depend on
  `update_urls`. On the app's next request for changes, the server lists the
  publisher's address under `remove` and the MinusPod address under `add`. The
  response to the upload also lists the pair in `update_urls`, for an app that
  applies it.
- AntennaPod parses `update_urls` and never applies it
  (`GpodnetUploadChangesResponse` has no caller that reads `updatedUrls`). It
  does apply `remove` and `add` (`SyncService`). When it applies a `remove`,
  it deletes its local feed, including the episodes that it downloaded for
  that show. Progress returns via episode actions. This cost applies once per
  show, when its address is exchanged.
- A show that the server does not have is added as a `direct` feed and is not
  processed. A first sync can upload 200 subscriptions, and processing all of
  them would be expensive and unrequested. The operator or the listener sets a
  show to `minuspod` in the web UI or in a full app.

An episode action names its episode by the media URL.

- A MinusPod audio URL includes the slug, the episode ID, and the cut version,
  so the server reads all three from the `episode` field. A position on a
  processed show therefore has its media version in most cases. It is marked
  approximate only when the server cannot read the version.
- A `play` action becomes an updated position and a session. It counts in the
  same totals and rollups as a session from a full app.
- `download`, `delete`, and `new` actions are stored and returned to the
  listener's other gPodder apps. They change nothing else.
- Progress from a full app is returned to gPodder apps as a `play` action with
  the address of the current cut. A listener can therefore use a gPodder app
  on one device and a full app on another, on one profile.
- For a `direct` show, the server finds the episode that has the reported
  media URL in the show's feed. An action that matches no episode is stored,
  returned unchanged to gPodder apps, and excluded from statistics.
- A `play` action has no UTC offset. Its day is the UTC day.
- The timestamps that the server issues for `since` are sequence numbers.
- Up Next and sync items are not available to a gPodder app. The protocol has
  no place for them.

The gPodder routes are a separate blueprint. They are served on the main port
and on the client port, and never on the feed-only port or via Culvert.

Three points follow. The first two were verified in AntennaPod's source, and not yet on a device.

- The base path is `/gpodder`. AntennaPod accepts a server address with a
  scheme, a host, a port, and a path (`HostnameParser`), and it builds every
  route under that path.
- AntennaPod calls four groups of routes: sign-in, devices, subscriptions per
  device, and episode actions. Its episode actions include an optional `guid`
  field with the item GUID, which the server uses to find the episode before
  it falls back to the media URL.
- The routes, fields, and mappings are in `docs/client-api/gpodder.md`.

## Decision: Limits

The operator can adjust every limit in this spec. Each limit is a setting with
a default and a range. It is changed in Settings > Device Management or via
the settings API, and a change applies without a restart.

| Limit | Default | Range |
|---|---|---|
| Profiles per server | 50 | 1 to 500 |
| Devices per profile | 25 | 1 to 100 |
| Sessions stored per profile | 500,000 | 10,000 to 5,000,000 |
| Stored sync items per profile | 200,000 | 10,000 to 2,000,000 |
| Sync item data per profile | 64 MB | 8 MB to 1 GB |
| Statistics rows per profile | 1,000,000 | 100,000 to 10,000,000 |
| Change feed retention | 30 days | 1 to 365 days |
| Episodes in one "latest" request | 10 | 1 to 50 |
| Pairing code lifetime | 10 minutes | 1 to 60 minutes |
| Incorrect PINs before a code is void | 5 | 3 to 10 |
| Episodes a profile can request per day | 50 | 1 to 1,000 |
| A device can add an auto-processed show | Enabled | Enabled or disabled |
| Days that a partly played episode is protected from retention | 30 days | 1 to 365 days |

- The 500 items in one sync request are part of the sync contract and are not
  a setting.
- The two pairing limits have narrow ranges because they protect the PIN. With
  10 attempts, the exposure of one code is 10 guesses out of one million.
- A value below current use deletes nothing. It stops new rows until use is
  below the limit.
- `GET /client/capabilities` returns the current values.
- A change to the address list or to the poke allowlist requires a browser
  session, and an API token that changes either receives 403.

## Decision: Capabilities and server identity

`GET /client/capabilities` requires a device token and returns the following:

- The server version.
- The contract version. It is an integer, separate from the server version,
  and it changes only with a breaking change to the client API. It is the
  value that the ping returns, and it has `stable: false` until the RFC
  closes.
- The server ID and the server name.
- Which features are enabled.
- Limits that a client must respect.

The server ID is a new setting, created on first use and never changed. It is
separate from `libraryId`, which changes when the listening library is reset.
The server name is a setting with the default "MinusPod".

## Decision: Addresses

The claim response and `GET /client/me` return an ordered list of addresses. A
client uses the first address that responds.

The default list has one entry: the served base URL, which is the address that
the UI already displays for feeds. With a client port, that entry uses the
client port. The operator can edit the list in the UI to add a VPN, mesh, or
public address.

A Culvert address is never in the list because the client path is not served
via Culvert.

- The server ID is a consistency check and is not authentication.
- An address outside the loopback and private ranges must use `https`, and the
  server rejects one that does not.
- With a client port, the default entry uses the client port only if the feed
  address has an explicit port equal to the main port.

## Decision: The client port

`MINUSPOD_CLIENT_PORT` is unset by default, which disables the listener. It
must differ from `MINUSPOD_PORT` and `MINUSPOD_FEED_PORT`. `gunicorn.conf.py`
binds it as a third address. With `GUNICORN_BIND`, the operator lists it
there.

`FeedListenerMiddleware` sets a second tag when a request arrives on the
client port. The gate then allows two things on that port: GET or HEAD of
`FEED_LISTENER_ENDPOINTS`, and any endpoint of the `client` blueprint.
Everything else returns a bare 404.

- The feed-only port is unchanged. Client endpoints are not in its allowlist,
  so they are blocked there by default.
- A Culvert request retains the feed-listener tag, so the client path is
  blocked via Culvert.
- The main port serves everything, the client path included.

Both compose files receive a commented port mapping and the environment
pass-through, as they have for the feed port.

## Decision: UI

Settings receives a new section, Device Management. It is separate from
Security because it will grow.

- Profiles: each profile with its username, display name, and device count,
  and controls to add, rename, and delete a profile.
- Devices: each profile expands to its devices, with name, app, last seen, how
  the device was paired, and a Remove button. "Remove all devices" revokes
  every device of the profile.
- "Add a gPodder app" displays a generated password once. Each gPodder app is
  listed with the devices.
- "Add a device" opens a dialog with the QR code, the username, the PIN, and
  the time remaining. `qrcode.react` is already a dependency.
- The server name and the address list.
- The poke allowlist, with pending requests from devices.
- The setting that determines what listener feedback does, and the review
  queue with Apply and Dismiss.
- Every limit in the Limits table.

Settings > Data Management receives the import screen, and its "clear
listening data" control prompts for a profile and a confirmation. The
retention setting receives a switch, enabled by default, that protects
episodes in use.

## Decision: Documentation

- `openapi.yaml`: a new `Client` tag with every client route, a `gPodder` tag,
  and the new admin routes. The existing route coverage and conformance tests
  apply to them. The document is published in the repo and on the docs site,
  and it is not served on the client port.
- `docs/client-api/`: the contract files. `client-api.openapi.yaml` has every
  route and schema and merges into `openapi.yaml`. `item-kinds.schema.json`
  and `minuspod-import.schema.json` are JSON Schema files. `test-vectors.json`
  has the test values for keys. `gpodder.md` has the gPodder mapping.
- This spec uses short field names in prose, such as `originalPosition`. The
  OpenAPI file is the authority on names, such as `originalPositionSeconds`.
- A guide for app authors with the support levels below.
- Guidance for a server behind an access proxy, such as Cloudflare Access. The
  proxy rejects a pairing claim before MinusPod receives it, so an app must
  accept custom headers before pairing, in an advanced option on its pairing
  screen. When the ping returns anything other than the ping response, the app
  reports that something between it and the server responded, and points to
  that option.
- `docs/api-and-webhooks.md`: the client path, pairing, and the two credential
  types.
- `docs/environment-variables.md` and `docs/security-and-storage.md`: the
  client port and what each of the three ports serves.
- `CHANGELOG.md`, and a row in the spec table in `docs/specs/README.md`.

## Decision: Support levels

The API is documented in levels, so that an app author can see the smallest
useful build. Each level works without the levels above it.

| Level | Name | What it includes |
|---|---|---|
| 0 | gPodder | An existing app with no change. Subscriptions and progress |
| 1 | Sync | Pairing, the library, progress sync, and playback of clean audio with the device feed key |
| 2 | Playback | The playback answer, requesting processing, media versions, and the change feed |
| 3 | Feedback | Reports, ratings, and votes |
| 4 | Full | Sessions and statistics, Up Next edits, sync items, and the poke |

- Levels are documentation only. An app declares no level, and the server
  enforces none. The server responds to every route in the same way for every
  app.
- Each level has its own list of routes and its own test values.

## Tests

- A client route without a token returns 401, on an instance with a password
  and on one without.
- An API token is rejected on the client path, and a device token is rejected
  on the admin API.
- A client response sets no cookie, and a request with a session cookie and no
  token returns 401.
- A claim with a correct username and PIN returns a token, and a second claim
  with the same code fails.
- An unknown username and an incorrect PIN return the same response. An
  expired code returns `code_expired`, and a voided code returns `code_void`,
  with a correct PIN and with an incorrect one.
- `GET /client/ping` responds without a token and returns exactly three
  fields. Every other client route except the claim returns 401 without a
  token, checked against the full route list.
- The fifth incorrect PIN voids the code, from a private address.
- A device that pairs again with the same device ID has one active token.
- Removing a device revokes its token, and its profile is unchanged.
- The last profile cannot be deleted.
- `POST /profiles/{id}/pairing` rejects an API token.
- On the client port, a client route responds, a feed route responds to GET,
  and an admin route returns a bare 404.
- On the feed-only port, and via a Culvert dispatch, a client route returns a
  bare 404.
- A feed generated before this release resolves every URL after it.
- The migration creates one profile on an existing database and on a new one.
- A 2.x database with listening data is upgraded, and every row is present
  under the first profile.
- A failed rebuild leaves the 2.x tables unchanged.
- A sync request with a `deviceId` that differs from the token returns 400.
- Two profiles sync the same episode, and each reads back only its own
  position.
- A profile at its item limit is rejected, and another profile still syncs.
- The 2.x listening paths return 404.
- Clearing one profile's listening data leaves the other profiles unchanged.
- A config export with two profiles imports into a new server with both.
- No client route accepts a wait parameter, and polling faster than the status
  group's limit returns 429 with `Retry-After` and `pollAfter`.
- A device key fetches a feed and its audio with feed authentication enabled,
  and it is rejected once the device is removed.
- A device key from one device is unaffected when another device is removed.
- The playback answer returns each of the eleven states for an episode in the
  matching condition.
- An episode that is being reprocessed reports `queued` or `processing` with
  `replacesVersion`, and an early cut reports `ready` with `provisional` and
  `known_ads_only`.
- An episode list row has the same playback object as the single route.
- A queued episode during a rate-limit hold reports `waiting` with
  `rate_limited` and the reset time.
- A `prepare` request with `latest` above the `latestPerRequest` setting
  returns 400.
- The original route rejects an API token and a missing token, and returns 404
  when the original is not retained.
- A missed-ad report on the publisher's audio is stored as approximate and
  changes no cut.
- Audio, transcript, and chapter responses for one episode state the same
  version, and a recut changes all three.
- A request for a previous audio version receives the current cut.
- A recut converts a stored position that had no `originalPosition`, and a
  late position is returned with `converted: false`.
- A client-computed show key and episode ID equal the server's for a feed with
  a declared GUID and for one without.
- Two profiles follow one feed, and the server has one feed record.
- Unfollowing by the last profile retains the feed.
- A direct feed downloads no audio, and switching it to `minuspod` retains its
  history.
- A first-pairing match follows an existing feed and adds an unknown one as
  direct.
- A session uploaded twice is stored once, and a day with sessions is not also
  counted from the daily counters.
- A device token is rejected on every import route.
- An import is committed and then undone, and the profile's data equals its
  state before the import.
- A thumbs up on the client path confirms the cut segments, as it does on the
  admin route, and the stored rating names the profile.
- With "recorded for review", a thumbs up, a report, and a vote change nothing
  and appear in the review queue. With "act directly", an exact report marks
  the episode for a recut, and an approximate one does not.
- A change to "act directly" applies no item that is already in the queue.
- A bad-cut report goes to review with either value of the setting.
- A flag with the segment's original start and end is matched after a recut
  changes the segment ID.
- Transcript search for one profile returns no hit from a show that only
  another profile follows.
- A person search returns episodes from two shows that name the same person,
  and none from a show that the profile does not follow.
- A cursor older than the retention period returns `resync: true`, and a
  changed period applies without a restart.
- A poke request has the token and no event content.
- An export followed by an erase leaves the profile and its devices, and no
  listening data.
- A device that pairs another device is recorded as its source, and "Remove
  all devices" revokes every device and app password of one profile only.
- Two devices behind one IP address each have a full rate allowance, and a 429
  response does not count toward the lockout.
- An older app rewrites an item and returns an unknown field unchanged, and an
  item with a higher schema number is not overwritten.
- An `add` edit from one device and a `move` edit from another are both
  present in the resulting Up Next list.
- A deletion marker older than the retention period is removed, and a device
  with an older cursor receives `resync: true`.
- Removing the oldest sessions at the limit leaves every total unchanged.
- A session at 23:00 with an offset of minus 300 minutes is counted on the
  local day, and a session across local midnight is split.
- The ad time of a session equals the difference between its two ranges after
  a later recut.
- A position from the publisher's audio is returned as approximate and inside
  the saved chapter.
- A profile at its daily request limit receives 429, and another profile can
  still request.
- Retention skips an episode in Up Next and one played within the window, and
  removes both with the switch disabled.
- A `webpush` poke is encrypted and has no title, and a poke to a host that is
  not allowed is rejected.
- Importing one file twice writes the same rows once, and an input with a
  missing table imports nothing.
- A gPodder app password signs in on the gPodder routes and is rejected on the
  client path and on the admin API.
- A gPodder subscription upload of a publisher's address returns the MinusPod
  address in `update_urls` for a processed show, and adds an unknown show as
  `direct`.
- A gPodder `play` action on a MinusPod audio URL updates the position that a
  full app reads, with the correct media version.
- The computed keys equal every entry in `docs/client-api/test-vectors.json`.

## Alternatives considered

- **A scope column on `api_tokens`.** One table would then hold two levels of
  access, and a mistake in one scope check would give a device admin rights.
  Separate tables and prefixes let each side reject the other's token
  outright.
- **Client routes inside the `api` blueprint, behind an allowlist.**
  `check_auth` has an open-instance branch and a CSRF check. A separate
  blueprint has one rule and no branches.
- **An open client path on an instance with no password.** The server would
  have no profile for the data, and an app would behave differently by server
  setting.
- **A PIN without a username.** The PIN would then select among every live
  code on the server, and each added profile would weaken it. A username
  limits an attempt to one code.
- **The IP lockout alone for the PIN.** It does nothing for private addresses,
  which is where most pairing occurs.
- **A pairing that also grants an admin token.** A 6-digit PIN is too weak for
  full control of a server, and only a session can create an API token today.
- **Reusing the Mac app pairing tokens.** They list feed addresses, issue no
  credential, and are stored in one settings value with a limit of 20.
- **A separate field for pending work on a ready episode.** It assumed that
  the previous cut remains playable during a recut. It does not: the audio
  route returns 503 until the new cut is published. `state` remains a single
  field, and `replacesVersion` covers the downloaded copy.
- **A batch playback route.** It still requires a second request after a list
  loads. The playback object on every row requires none, and a batch route can
  be added later without a breaking change.
- **Cleaning the enclosure URL before hashing.** It re-keys existing episodes
  on every server, and it merges the episodes of a feed that identifies them
  by query.
- **A timestamp cursor on the change feed.** Two events can share a timestamp,
  and a clock can move backward.
- **Rate limits per IP address.** A household or a reverse proxy presents one
  address for every device.
- **One error for every failed claim.** It tells a listener with a correct PIN
  to check the PIN.
- **A short-lived cast key.** It is a fourth key type for one situation, and
  the device key that reaches a cast receiver is limited to feed routes and is
  revocable.
- **A password on the profile for gPodder.** A listener could select a weak or
  reused one, and it could not be revoked per app.
- **gPodder after 3.0.0.** gPodder sync is widely supported by existing apps,
  so it is in 3.0.0.
- **Apps that declare a support level.** A declared level would have to be
  verified and kept current, and the server responds in the same way to every
  app.
