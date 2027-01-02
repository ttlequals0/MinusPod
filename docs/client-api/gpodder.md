# gPodder server: routes and mappings

MinusPod 3.0.0 acts as a gPodder API v2 server, one account per profile. This
file is the contract for that work. The protocol reference is the mygpo
documentation at `github.com/gpodder/mygpo`, under `doc/api/reference`.

## Routes

The routes are served under the base path `/gpodder`, on the main port and on
the client port. They are never served on the feed-only port or via Culvert.

| Route | Purpose | Used by AntennaPod |
|---|---|---|
| `POST /gpodder/api/2/auth/{username}/login.json` | Sign in with HTTP Basic. Sets a `sessionid` cookie | Yes |
| `POST /gpodder/api/2/auth/{username}/logout.json` | Sign out | No |
| `GET /gpodder/api/2/devices/{username}.json` | List devices | Yes |
| `POST /gpodder/api/2/devices/{username}/{deviceid}.json` | Create or rename a device | Yes |
| `GET /gpodder/api/2/subscriptions/{username}/{deviceid}.json?since=` | Subscription changes: `add`, `remove`, `timestamp` | Yes |
| `POST /gpodder/api/2/subscriptions/{username}/{deviceid}.json` | Upload `add` and `remove`. Returns `timestamp` and `update_urls` | Yes |
| `GET /gpodder/subscriptions/{username}.json` and `/{username}/{deviceid}.json` | The full subscription list | No |
| `GET /gpodder/api/2/episodes/{username}.json?since=` | Episode actions: `actions`, `timestamp` | Yes |
| `POST /gpodder/api/2/episodes/{username}.json` | Upload episode actions. Returns `timestamp` and `update_urls` | Yes |
| `GET` and `POST /gpodder/api/2/settings/{username}/{scope}.json` | Settings storage | No |
| `GET` and `POST /gpodder/api/2/sync-devices/{username}.json` | Device synchronization | No |

A directory or social route returns an empty list: top lists, search,
suggestions, shared podcast lists, and favorites.

## Sign-in

- The username is the profile username. The password is a generated app
  password, created in Device Management or with `POST
  /client/me/gpodder-apps`.
- Basic credentials are accepted on every request. The `sessionid` cookie is
  valid on the gPodder routes only.
- `{username}` in a path must equal the signed-in username. Otherwise, the
  response is 400 for a cookie and 401 for Basic credentials.
- An incorrect password counts toward the lockout. An app password has its own
  rate allowance.
- Each app password has a device feed key. The app never receives the key as a
  separate value: it is part of the feed addresses that the server sends.

## Subscriptions

| Direction | Rule |
|---|---|
| Server to app, `minuspod` follow | The MinusPod feed address with the app's feed key |
| Server to app, `direct` follow | The publisher's address |
| App to server, a MinusPod feed address | Recognized by its path. The follow is `minuspod` |
| App to server, a publisher's address that the server has | The follow is recorded. When the profile's route is `minuspod`, the next response for changes has the publisher's address in `remove` and the MinusPod address in `add` |
| App to server, an address that the server does not have | Added as a `direct` feed. Not processed |
| App to server, `remove` | Unfollow for the profile. The feed remains on the server |

- `timestamp` values are sequence numbers that the server issues.
- `update_urls` also lists each exchanged pair, for an app that applies it.
- AntennaPod ignores `update_urls` and applies `remove` and `add`. When it
  applies a `remove`, it deletes its local feed and the downloads of that
  show.

## Episode actions

| gPodder field | Mapping |
|---|---|
| `podcast` | The feed address. A MinusPod address gives the slug. A publisher's address is matched by show key |
| `guid` | Optional. The item GUID, which gives the episode ID directly. AntennaPod sends it |
| `episode` | The media URL. A MinusPod audio URL gives the slug, the episode ID, and the media version. A publisher's URL is matched to the enclosure URL in the show's feed |
| `action` | `play` becomes a position and a session. `download`, `delete`, and `new` are stored and returned only |
| `timestamp` | UTC, with no offset. The day of the session is the UTC day |
| `started`, `position`, `total` | Seconds. `started` to `position` is the range of the session. `position` is the new position. The episode is played when `position` is within 30 seconds of `total` |
| `device` | Stored as a label on the app password entry |

- A position on a MinusPod audio URL has the media version from the URL, and
  the server computes its position on the original audio from the cut map.
- A position on a publisher's URL is stored as publisher audio and is
  approximate when converted.
- An action that matches no episode is stored, returned unchanged to gPodder
  apps, and excluded from statistics.
- Progress from a full app is returned as a `play` action, with the feed
  address and the audio URL that this app has for the show, and `started`
  equal to `position`.
- Up Next and sync items are not available to a gPodder app.

## Tests

- An app password signs in and is rejected on the client path and on the admin
  API.
- An upload of a publisher's address for a processed show is followed by a
  change response with that address in `remove` and the MinusPod address in
  `add`.
- An upload of an unknown address adds a `direct` feed.
- A `play` action with a `guid` updates the position that a full app reads.
- A `play` action on a MinusPod audio URL has the media version of that URL.
- A position from a full app is returned as a `play` action.
- A directory route returns an empty list.
- Every gPodder route returns a bare 404 on the feed-only port.
