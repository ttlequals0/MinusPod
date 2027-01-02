# Media address for file links design

Date: 2027-01-01

Tracks: #1343. Ships in the 3.0 line, built in phase 3 of the client API
(`2026-12-31-client-api-design.md`).

## Context

A feed lists every file link on one address: the served base URL. It is the
`BASE_URL` environment variable, else the saved feed address, else a default
(`effective_base_url` in `src/base_url.py`). `normalize_base_url` validates
the saved address, and `PUT /settings/base-url` returns 409 when the variable
is set.

Issue #1343 asks for a second address, so that a listener subscribes at
`feeds.example.com` while enclosures and artwork point to `media.example.com`,
a delivery layer or CDN. Feed URLs and GUIDs must not change, private feeds
remain protected, and feed credentials are never copied to another host
implicitly. The requester rewrites the generated RSS outside MinusPod today.

- `RSSParser` writes the enclosure (`episode_public_url`), the transcript and
  chapters URLs (`_append_podcasting2_tags`), and the channel cover, which is
  a MinusPod link only with the watermark enabled. The per-episode
  `<itunes:image>` is the publisher's URL. `serve_chapters_json` builds the
  chapter image links on each request.
- The item GUID is the upstream GUID, or the episode ID with
  `own_episode_guids`. It does not depend on the base URL.
- The global key is `?key=` on files and a path token on the cover
  (`cover-minuspod-<version>-<key>.jpg`). `_personalize_rss_for_subscriber`
  swaps in a subscriber key at serve time (`src/main_app/feed_auth.py`).
- The cached RSS holds the canonical address. `serve_rss` re-points it with
  `_on_served_address`, and a changed address forces a re-render
  (`extract_cached_base_url`, issue #193).
- A Culvert request is a feed-listener request (`FeedListenerMiddleware`).
  `serve_rss` and `serve_chapters_json` rewrite its links to the relay
  address (`rewrite_feed_links` in `src/culvert_urls.py`).
- `streamJitOverride` is a per-feed nullable integer, returned as inherit,
  enabled, or disabled. Global settings are `SETTINGS_REGISTRY` entries.

## Goal

An operator can set a second address for file links. Feed URLs, GUIDs, and the
show key are unchanged, and a feed key reaches it only if the operator allows
it. If it is unset, nothing changes.

## Non-goals

- Signed or expiring media URLs, and a separate listener or port.
- Rewriting the publisher's URLs for pass-through or direct feeds, which have
  no files on this server.
- Serving RSS from the media address.

## Decision: The media address is a second base URL

The media address is a base URL, unset by default, validated by
`normalize_base_url` like the feed address.

| Setting | Default | Effect |
|---|---|---|
| Media address | Unset | File links of an episode use this address. Unset produces the links of today, byte for byte |
| Send feed keys to the media address | Disabled | Links that include a feed key use the media address |

- The environment variable is `MEDIA_BASE_URL`. It follows `BASE_URL`: it
  takes precedence over the saved value, and the save route returns 409 when
  it is set.
- The address is global with an override per feed: inherit, enabled, or
  disabled, the values of the object storage overrides, stored as
  `streamJitOverride` is. In an aggregating feed such as Recents, each link
  follows the override of the feed that it belongs to.
- The audio, transcript, chapters file, and chapter images of one episode are
  on one host, and so is the channel cover when the watermark is enabled. The
  publisher's artwork links are unchanged. The feed URL, GUID, show key, and
  episode ID do not change.
- The address is applied when the response is built. The cached RSS retains
  the canonical address.
- The address is a proxy or CDN that the operator runs in front of this
  server. A request to it reaches the existing feed routes, so versions, range
  requests, the media version header, and Download History work as they do
  today. MinusPod adds no listener and stores nothing for it. The docs
  recommend the feed-only port (`FEED_LISTENER_ENDPOINTS`).

## Decision: Feed keys

With feed authentication enabled, every link includes a feed key.

- When "Send feed keys to the media address" is disabled, a feed that
  requires a key retains server links. The media address applies only to feeds
  served without a key.
- When it is enabled, links use the media address and retain their key, in
  today's form: `?key=` on files, and the path token on the cover.
- The settings page displays the following before it is enabled: "The media
  address receives every feed key in the links it serves. Enable this only for
  a host that you control."
- The consent is bound to the origin (scheme, host, and port) that it was
  given for. Changing the address to another origin, or clearing it, turns the
  switch off. A path-only change retains it. A `MEDIA_BASE_URL` that changes
  origin turns the switch off at the next read, and the settings page asks
  before keys follow a new origin.
- The decision is made for each link from the content served. A link that
  holds a key, as `key=` in the query or as the token in the cover path, remains
  on the server address when the switch is disabled. A link without a key
  moves.
- When the switch is disabled and a key would still reach the media address,
  the server refuses to serve the feed and returns 503.
- This applies in the same way to a device feed key in the playback object.

## Decision: The client API and other entry points

The 3.0.0 contract already allows another host, so it does not change.

- `audioUrl`, `transcriptUrl`, and `chaptersUrl` in the playback object follow
  the same rules, including the switch for keys.
- With public links enabled and a confirmed set, the bucket link takes
  precedence (`2027-01-01-object-storage-design.md`). Otherwise the media
  address applies. The presigned redirect on the audio route is unchanged.
  The bucket precedence waits for object storage, and until then the media
  address applies to every file link.
- A feed served via Culvert retains its relay links, and the media address is
  not applied there.

## Decision: Changes, test, and UI

- Changing or clearing the address takes effect on the next feed request, for
  cached RSS as well, with no re-render. An app that holds links to the
  previous host retains them until it fetches the feed again, so the operator
  keeps the previous host working for a time.
- "Test" fetches one known public file route via the media address and via the
  server, and compares the status, the type, and the length. It reports a
  mismatch or an unreachable host. With feed authentication enabled, it sends
  a key only if the switch for keys is enabled.
- Settings receives the fields in Authenticated feeds, below the feed address
  (`FeedAddressSettings`). The feed settings receive the override, and
  `openapi.yaml` documents all three.
- The save route accepts a browser session only, and an API token
  receives 403. The address, the switch, and the origin that it was given for
  are not part of a configuration export or import. The per-feed override is.

## Tests

- With no media address, the feed and playback object match 2.x exactly.
- With a media address, every link kind moves, and the feed URL, GUIDs, and
  episode IDs are unchanged.
- With feed authentication enabled, links remain on the server until the
  switch is enabled, and then move with their key.
- A per-feed override of disabled retains server links; enabled moves them.
- With a confirmed set and public links, the audio link is the bucket link.
- A Culvert-served feed lists the same links with and without the address.
- Clearing the address changes a cached feed on the next request.
- The playback object follows the same rules, including a device key.

## Alternatives considered

- **Rewriting outside MinusPod.** This is the current approach of the
  requester. It must track every change to the generated RSS, and a rewrite
  of the RSS does not reach the chapter image links in the chapters file.
- **Always sending keys.** A typo sends every key to the wrong host.
- **Never sending keys.** A private feed with a delivery layer is the
  requester's own case.
- **Signed URLs.** An enclosure URL must last, as the object storage spec
  explains. A signature that expires breaks stored links.
