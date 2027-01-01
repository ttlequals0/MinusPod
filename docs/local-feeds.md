# Local Feeds

[< Docs index](README.md) | [Project README](../README.md)

---

## Contents

- [Creating a local feed](#creating-a-local-feed)
- [Editing feed metadata](#editing-feed-metadata)
- [Adding episodes](#adding-episodes)
- [Processing behavior](#processing-behavior)
- [Served feed size](#served-feed-size)
- [Episode artwork in the served feed](#episode-artwork-in-the-served-feed)
- [Podcasting 2.0 fields](#podcasting-20-fields)
- [What doesn't apply to local feeds](#what-doesnt-apply-to-local-feeds)
- [Retention, backups, and originals](#retention-backups-and-originals)
- [OPML export](#opml-export)
- [Reference](#reference)

A local feed is a podcast feed that MinusPod builds and serves from your own audio files rather than an upstream RSS feed. Use it to turn an archive of MP3s into a subscribable Podcasting 2.0 feed. Upload or import episodes, and MinusPod runs them through the same ad-removal pipeline as a subscribed feed and generates transcripts and chapters.

Without an upstream, MinusPod is the publisher, not a proxy. That changes how episodes are added, what happens to your original files, and which feed settings apply.

The video shows creating a feed from your own files, uploading an episode, running it through the pipeline, and finding it alongside your subscriptions. The portrait cut and the file are listed in [Videos](videos/README.md).

https://github.com/user-attachments/assets/798a7749-1d1e-4718-bd47-df2a19214229

## Creating a local feed

Send `POST /api/v1/feeds` with `feedType: "local"` rather than a `sourceUrl`:

```json
{
  "feedType": "local",
  "title": "My Archive Show",
  "slug": "my-archive-show",
  "description": "Everything I recorded before I had an RSS feed",
  "author": "Jane Host",
  "explicit": false,
  "categories": ["Comedy", "Arts"]
}
```

`title` is required; `slug` is derived from the title if you don't supply one. The slug is immutable after creation and names the feed's import directory on disk (see below). Everything else is optional at creation and editable with `PATCH /api/v1/feeds/{slug}`.

A local feed has no artwork until you upload one. Most podcast apps and directories expect cover art:

```
POST /api/v1/feeds/{slug}/artwork
```

The request is multipart, with a `file` field that holds a JPEG or PNG image. If the image is smaller than 1400x1400, the response includes a `warning` (podcast directories generally require at least that), but the upload still succeeds.

## Editing feed metadata

`PATCH /api/v1/feeds/{slug}` accepts `title`, `author`, `explicit`, `categories`, and `p20` on local feeds; these return 400 on a subscribed feed, where a refresh overwrites them. `description` is editable on any feed. See [Podcasting 2.0 fields](#podcasting-20-fields) below for `p20`.

## Adding episodes

Upload one episode at a time, or hand MinusPod a batch and let it work out the naming.

### Single-episode upload

```
POST /api/v1/feeds/{slug}/episodes
```

Multipart form: `audio` (required, `.mp3` only, up to 1 GB), plus optional `title`, `season`, `episode`, `publishedAt`, `description`, and `artwork`.

- Season (Default: 1) and episode (Default: one past the highest existing episode number in that season).
- The pair mints an episode ID of the form `s01e05`. MinusPod refuses to overwrite an existing ID (409); use bulk import with `overwrite: true` for that.

After upload:

- Edit one episode with `PATCH /api/v1/feeds/{slug}/episodes/{episodeId}` (title, description, season, episode, publishedAt, `p20`).
- Edit several with `PATCH /api/v1/feeds/{slug}/episodes`: a JSON array of `{episodeId, ...}` edits, up to 500 per request. One bad entry fails the entire request before anything is written.
- Delete one with `DELETE /api/v1/feeds/{slug}/episodes/{episodeId}`. This removes the row and its files outright, without an upstream to rediscover it from. An episode that is currently processing can't be deleted (409) until it finishes or you cancel it.

A concurrent upload, import, processing run, or deletion cannot overwrite an upload's target. If a worker dies while publishing, the previous audio is restored.

### Bulk import

For archives, drop files into the import directory or upload a batch, then run a dry-run scan before committing.

For a worked example of an import-ready archive, see [snarchiver](https://github.com/ttlequals0/snarchiver), which downloads the Security Now back catalog into this layout. The layout is one mp3, description, JSON sidecar, and artwork file per episode, all sharing a stem, with the real air date in each sidecar.

Files come from two places, used either individually or together in one import.

- **Staging area** (`<data>/import-staging/<slug>/`): files you `POST` to `/api/v1/feeds/{slug}/import/upload` (multipart, repeated `files` field, 409 while an import is already running).
  - A finished commit whose `source` was `staging` or `both` sweeps this directory. A `directory`-only commit never touches staging.
  - The sweep removes committed audio and its sidecars, and files that the plan rejected outright (bad naming, empty, a stray `.part`).
  - A skipped or errored entry's audio and sidecars remain (typically a bad sidecar beside a good mp3), so you can fix the issue without re-uploading. The directory is removed once nothing preserved is left.
  - `DELETE /api/v1/feeds/{slug}/import/staging` empties it on demand (409 while an import is running).
  - The UI's "Choose files" button calls this before every new selection, so each pick stands on its own. The Cancel button drops only the reviewed plan on your screen.
  - When the last scan or run left a skipped or errored entry, the UI also offers "Add files to staged set" and "Rescan staged files". "Add files to staged set" uploads more files, e.g., a corrected sidecar, without clearing staging. Both "Add files to staged set" and "Rescan staged files" skip the pre-clear.
- **Import directory** (`<data>/import/<slug>/`): files that you place there, for archives already on the same host or a mounted volume. On a successful commit, MinusPod moves the audio file out and deletes its sidecars (`.txt`, `.json`, artwork). A rejected or errored file's sidecars remain so you can fix and rescan.

Deleting the feed (`DELETE /api/v1/feeds/{slug}`) removes both directories and everything in them, sidecars included.

With the standard docker-compose setup (`- ./data:/app/data`), the import directory for slug `my-archive` is `./data/import/my-archive/` on the host, alongside the compose file. No extra volume is required. Copy an archive in and scan:

```bash
mkdir -p ./data/import/my-archive
cp ~/archives/my-show/*.mp3 ./data/import/my-archive/
# then in the UI: feed page > Local feed > Bulk import > Scan server directory
```

If the archive lives on another disk, mount it into the container as its own volume and copy server-side, or bind-mount it directly at the import path:

```yaml
services:
  minuspod:
    volumes:
      - ./data:/app/data
      - /mnt/archives/my-show:/app/data/import/my-archive
```

A bind mount from a different filesystem makes the commit a copy rather than a same-volume rename. A very large archive therefore imports faster if you copy it into `./data/import/<slug>/` first.

You can also mount one parent folder that contains a subfolder per feed:

```yaml
services:
  minuspod:
    volumes:
      - ./data:/app/data
      - /mnt/data/import:/app/data/import
```

Here, `/mnt/data/import/slug1/` serves the feed with slug `slug1`, `/mnt/data/import/slug2/` serves `slug2`, and so on. Folder names must match feed slugs exactly. Keep a separate copy if the mounted folder is not meant to be consumed. Never mount it read-only.

Files must follow the naming scheme below before MinusPod will touch them.

#### Naming scheme

```
s01e01 - The Beginning.mp3      audio (required)
s01e01 - The Beginning.txt      description sidecar (optional)
s01e01 - The Beginning.jpg      episode artwork sidecar (optional)
s01e01 - The Beginning.json     metadata sidecar (optional)
```

- The season/episode token (`s01e01`) is case-insensitive and must be zero-padded to at least 2 digits, at the start of the filename.
- A sidecar is matched to its audio file by exact basename, not only the token: `s01e01.mp3` pairs with `s01e01.txt`, not with `s01e01 - Title.txt`.
- Everything after `" - "` becomes the episode title. With no title and no title sidecar override, the title falls back to `Episode {n}`.
- Audio must be `.mp3`. Anything else with a recognized audio extension (`.m4a`, `.wav`, `.flac`, `.aac`, `.ogg`, `.wma`, `.opus`, `.aiff`, `.aif`) is rejected with a hint to convert it first:

  ```
  ffmpeg -i in.m4a -codec:a libmp3lame -q:a 2 out.mp3
  ```

- Artwork sidecars are `.jpg`, `.jpeg`, or `.png`. Description sidecars are `.txt`.
- Files that don't match the scheme at all are listed in the dry-run report with a reason and are never imported.

#### JSON sidecar

The optional `.json` sidecar overrides everything derived from the filename, including the season/episode token. All fields are optional. Any key that isn't one of the five below fails the entire sidecar: the episode is skipped, not imported with partial metadata.

```json
{
  "title": "The Beginning",
  "description": "...",
  "published_at": "2019-03-01T12:00:00Z",
  "season": 1,
  "episode": 1
}
```

| Field | Type | Notes |
|---|---|---|
| `title` | string, 1-500 chars | |
| `description` | string | Plain text, or the HTML subset the app already renders elsewhere |
| `published_at` | string | ISO 8601, timezone required |
| `season` | integer >= 0 | |
| `episode` | integer >= 1 | |

A formal JSON Schema for this file is published at [`docs/schemas/episode-sidecar.schema.json`](schemas/episode-sidecar.schema.json), so you can validate a batch of sidecars before importing.

#### Publish dates

If you don't set `published_at` (sidecar or per-episode edit), MinusPod synthesizes one from episode order. Sorted by (season, episode), the latest episode in the batch anchors at import time, and each earlier episode steps back a day. An explicit date anywhere in the batch also anchors the schedule, and episodes between anchors are spaced evenly.

Explicit dates that fall out of order relative to the (season, episode) sort are a hard error. The dry-run report's top-level `batchErrors` names the two conflicting episode IDs, and commit rejects the entire plan when `batchErrors` is non-empty, even though the rest of the batch shows clean. Fix the offending sidecar(s) and rescan.

#### Duplicates and existing episodes

If two files resolve to the same episode ID within one batch, both receive a per-file error. An ID that already exists in the feed is also an error unless you pass `overwrite: true`. With the flag, a re-import fully replaces the episode. New audio and metadata come in, and the prior transcript, chapters, and ad-detection results are discarded as the episode returns to `discovered`. Its processing-history and token-usage rows are retained.

Episode IDs always mint at minimal zero-padded width: `s01e0006 - Title.mp3` mints `s01e06`. The same applies when comparing against the feed, so an existing episode stored under a wide ID like `s01e0006` still collides with the ID that a scan mints for it. If a feed contains both spellings for the same episode, an overwrite commit resets the canonical-ID row and leaves the wide-ID row unchanged; deleting that duplicate is a manual step.

#### Scan, then commit

```
POST /api/v1/feeds/{slug}/import/scan       {"source": "staging" | "directory" | "both", "overwrite": false}
```

The scan returns a dry-run plan. The plan lists every file to import (with resolved season, episode, and title, and dates marked `explicit` or `synthesized`) and every rejected file with a reason. The response also includes a `planHash` that covers the exact files and their sizes and mtimes. Nothing is written yet.

```
POST /api/v1/feeds/{slug}/import/commit     {"planHash": "...", "source": "both", "overwrite": false}
```

Echo the `planHash` from the scan. MinusPod rescans the same source(s) and compares hashes. If anything on disk changed since the scan, commit returns 409 and prompts you to rescan. A second commit while one is running for the same feed also returns 409: only one import runs per feed at a time.

An overwrite keeps the previous file aside until the database and new file publish together, and a failed publication restores it.

Commit runs in the background; poll it with:

```
GET /api/v1/feeds/{slug}/import/status
```

## Processing behavior

Whether an imported or uploaded episode is queued for ad detection depends on whether the feed was empty before the batch.

- **Into an empty feed** (the first import): nothing is queued, whatever auto-process is set to.
- **Into a feed that already has episodes** (a subsequent upload or import): each new episode enters the normal auto-process gate, as on a subscribed feed. There is no publish-date recency check (`autoProcessMaxAgeHours` does not apply).

Either way, an episode that was not queued still processes on first play, via manual reprocess, or via the bulk episode actions.

Until an episode is processed, its enclosure URL is unversioned, which triggers just-in-time processing the first time a player requests it. A subscribed feed returns a 503 or 410 during that wait (or a queue backlog, retry cooldown, or permanent failure). A local feed instead serves the retained original immediately, with range support. The episode page's player does the same, labeled as the original.

## Served feed size

Local feeds serve every episode, so the served RSS includes the entire archive. Set `maxEpisodes` (Default: unset, serves everything) on `PATCH /api/v1/feeds/{slug}` to trim to the latest N; 0 also serves everything. The ceiling is 10000 episodes. On subscribed feeds, the same field remains clamped to between 10 and 500.

A 1000-episode archive runs roughly 1.5 to 2 MB of XML per request, which current podcast apps handle. A few older or resource-constrained apps may not, so set a cap if a listener reports their app failing to load the feed.

## Episode artwork in the served feed

An episode with its own uploaded or extracted cover receives an `<itunes:image>` in the served RSS item that points to:

```
GET /episodes/{slug}/{episodeId}/artwork
```

This is a public route, gated by the same feed key as the RSS feed and audio enclosures when authenticated feeds are enabled. It is not part of the `/api/v1` management API. It serves the stored cover bytes (404 if the episode has none) and is separate from the feed-level cover art at `/{slug}/cover-minuspod.jpg`. See [API & Webhooks](api-and-webhooks.md) for the rest of the public, non-API serving routes.

## Podcasting 2.0 fields

Local feeds support a pragmatic subset of the Podcast Namespace, set via the `p20` object on the feed (`PATCH /api/v1/feeds/{slug}`) and on individual episodes (`PATCH /api/v1/feeds/{slug}/episodes/{episodeId}`).

Feed level (`p20`):

- `funding` (list of `{text, url}`).
- `person` (list of `{text, role, group, img, href}`).
- `license` (list of `{text, url}`).
- `location` (list of `{text, geo, osm}`).
- `txt` (list of `{text, purpose}`).
- `podroll` (list of `{feedGuid, feedUrl, itemGuid, medium}`, recommending other shows). `feedGuid` is required and must be a UUID; the rest are optional.
- The scalars `medium` (one of `podcast`, `music`, `video`, `film`, `audiobook`, `newsletter`, `blog`), `locked` (`yes` or `no`), and `locked_owner` (an email address; blank clears it).

`guid` is minted once at creation from the feed URL and can't be set or changed through this field. Sending `p20: null` clears the six list tags and any locked owner but leaves `guid`, `medium`, and `locked` unchanged.

Episode level (`p20`): `person` and `location`, both lists in the same shape as above.

Value-for-value splits and `liveItem` are not supported for local feeds. MinusPod never emits Podping; see [Podping](podcasting-2.0.md#minuspod-does-not-emit-podping).

## What doesn't apply to local feeds

- Refresh returns 400, "Local feed has no upstream to refresh".
- Podping, cross-fetch differential, and title or duration episode filters do not apply.
- The rest of the pipeline (detection mode, cue templates, chapters mode, segment actions, queue priority, retention overrides) works as on a subscribed feed.

Patterns learned from a local feed's episodes are not offered for sharing with AdSieve. Exporting them to a file still works. The readiness preview on an instance that has not chosen Receive and contribute does not flag them because that instance cannot share at all. See [AdSieve (Beta) > Submitting your own patterns](adsieve.md#submitting-your-own-patterns).

## Retention, backups, and originals

The pre-cut original audio is the only copy of a local episode; there's no upstream to re-download it from. Local feeds are exempt from retention and cleanup. Neither the scheduled sweep (global or per-feed window, and the keep-original-audio setting) nor Reset all episodes (`POST /api/v1/system/cleanup`) ever deletes a local feed's original or processed audio.

Make sure your backup covers `<data>/podcasts/<slug>/` for local feeds. The database backup does not include audio.

## OPML export

Local feeds are skipped in `mode=original` OPML export because there is no upstream URL. They are included in `mode=modified`, which exports the MinusPod-served feed URLs.

## Reference

- [OpenAPI specification](../openapi.yaml) - full request and response shapes for every endpoint above
- [Episode sidecar JSON Schema](schemas/episode-sidecar.schema.json)
- [Glossary](glossary.md) - local feed, import directory, staging area, sidecar file, sNNeNN naming token, dry-run import plan, synthesized publish date
- [Podcasting 2.0](podcasting-2.0.md) - how MinusPod's namespace support differs for feeds that it publishes versus feeds that it re-serves

---

[< Docs index](README.md) | [Project README](../README.md) | [Feature index](feature-index.md)
