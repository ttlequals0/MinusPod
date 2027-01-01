# Object storage for published episodes design

Date: 2027-01-01

Tracks: #1342. Ships in the 3.0 line, built alongside the client API
(`2026-12-31-client-api-design.md`).

## Context

MinusPod stores every file on local disk. `src/storage.py` has 96 methods,
many of which return a local path, 45 source files call it, and 21 call sites
send a file from disk. A podcast app can therefore download an episode only
while the server is reachable.

Issue #1342 asks for finished audio in an S3-compatible bucket, such as
Cloudflare R2, Amazon S3, or MinIO. This lets apps download processed
episodes while a home server is offline. The requester maintains a local patch
for this. The issue states two rules: a feed never points to a missing upload,
and a failed upload is retried without processing the episode again.

A bucket cannot verify a feed key. A presigned URL is limited to 7 days, and
an enclosure URL must last, so a link that works while the server is offline
cannot be behind a key.

## Goal

A server can upload each published episode to an S3-compatible bucket. The
bucket is a storage backend for finished files, and an operator may also let
apps fetch from it directly, so that published episodes download while the
server is offline. Feed keys, Culvert, retention, and the client API continue
to work.

## Non-goals

- RSS in the bucket. The feed is built per request and per key.
- Originals, processing files, the database, and streaming previews in the
  bucket.
- A storage interface that replaces `src/storage.py`.
- Culvert serving from R2. It is a later, separate decision.
- A dependency on bucket versioning. R2 does not implement
  `PutBucketVersioning`.

## Decision: The bucket is a backend, with two ways to serve

Object storage is disabled by default. With it enabled, finished files are
uploaded after an episode is published. Two further settings are independent.

| Setting | Default | Effect |
|---|---|---|
| Public links | Disabled | The feed and the playback object list the bucket's public address for a confirmed episode. Episodes download while the server is offline. These links are not behind feed keys |
| Remove the local copy after upload | Disabled | The local finished audio is deleted after the upload is confirmed |

- With public links disabled, every link remains a server link, and the server
  verifies the key on every request. When the local copy exists, the server
  sends it as it does today. When it was removed, the server redirects to a
  presigned URL that is valid for 5 minutes.
- With public links enabled, removing a device does not revoke the bucket
  links that the device already has. The settings page states this before the
  setting is enabled.
- Each of the three settings is global with an override per feed: inherit,
  enabled, or disabled.
- Pass-through and direct feeds have no finished files and upload nothing.

## Decision: A copy first

The upload is a copy. The local finished file remains unless the operator
enables its removal.

- The original audio and the processing files are always local. ffmpeg and the
  fingerprint tool require local files, and a recut starts from the original.
- Transcripts, chapters, and images also remain local in every case, because
  the server reads them on most requests. The bucket receives copies.
- A copy requires no change to the callers of `src/storage.py`. Only four
  places change: the end of publishing, the function that builds file links
  for a feed, the audio route, and retention.

## Decision: An episode uploads as one set

A set is every file that a feed links to for one episode and one media
version: the audio, the transcript, the chapters file, chapter images, and
episode artwork.

- Each set has a random 32-character ID. An object is named `<prefix>/<set
  ID>/<file>`, such as `audio.mp3`. No name includes a slug, an episode ID, or
  a title, so a link does not reveal the show. Culvert hides the show in the
  same way.
- An object never changes after it is written. It is uploaded with a long
  `Cache-Control` lifetime and the correct `Content-Type`.
- The links of an episode are either all server links or all bucket links. The
  feed lists bucket links for an episode only after every object of its set is
  confirmed.
- A set is confirmed when a HEAD request for each object returns the expected
  size and the ETag that the upload returned.
- An early cut with only known ads removed is a published cut and is uploaded.
  A streaming preview is not.

## Decision: Upload is a step in the publishing phase

The upload runs after the cut is published locally. It never starts the
pipeline again, and a failed upload never fails the episode.

| State | Meaning |
|---|---|
| `waiting` | Published, and not yet uploaded |
| `uploading` | In progress |
| `confirmed` | Every object is in the bucket and verified |
| `failed` | Three attempts failed |

- An upload has three attempts with exponential backoff, as the LLM client
  does (`LLM_RETRY_MAX_RETRIES` in `src/config.py`). It is then marked
  `failed`.
- The error that the bucket returned is logged and stored with the set, when
  the response has one.
- A failed episode retains its server links and plays from the server.
- "Re-upload" in the episode page menu forces an upload. On a confirmed set,
  it uploads a new set, and the feed changes to it when it is confirmed.
- "Retry failed uploads" in settings retries every failed set. Three attempts
  last a few minutes, so an outage of an hour leaves every episode of that
  hour failed.
- A file larger than 64 MB uses a multipart upload. At most two uploads run at
  a time.

## Decision: Recuts and cleanup

MinusPod deletes its own objects. It does not depend on a feature of the
bucket.

- A recut uploads a new set. The feed changes to the new set when it is
  confirmed, and the previous set is marked superseded.
- A superseded set is deleted after 7 days by default. The period is
  adjustable from 1 to 90 days. An app with an earlier copy of the feed can
  therefore still download during that period.
- When retention removes an episode, or a feed is deleted, its sets are
  deleted immediately.
- Each set is a row in a new `storage_sets` table: the episode, the media
  version, the set ID, the state, the attempt count, the last error, and the
  times of upload, confirmation, and supersession.
- During a recut, the server reports `processing`, as the client API defines.
  With public links, the previous set remains downloadable until the new set
  is confirmed.
- The docs recommend two bucket lifecycle rules as a safety net: abort
  incomplete multipart uploads after 1 day, and no rule that expires objects
  by age. The docs state that versioning is optional protection on a store
  that has it.

## Decision: Existing episodes

Enabling object storage uploads nothing that is already published.

- "Upload existing episodes" in settings first displays the number of episodes
  and the total size. The operator then starts it.
- It runs at a limited rate, displays its progress, and has a Stop button. It
  resumes where it stopped.
- `POST /storage/backfill` with `dryRun` returns the count and the size.

## Decision: When the bucket and the local copy disagree

- If the local copy was removed and the bucket does not respond, the audio
  route returns 503 with `Retry-After`. The playback state remains `ready`.
- If the bucket reports that an object of a confirmed set is missing, the set
  is marked `failed`. When the original is retained, the server rebuilds the
  cut from it and uploads a new set. Otherwise, the episode reports
  `audio_removed`.
- Disabling object storage stops new uploads and returns every feed to server
  links. It deletes nothing. "Restore local copies" downloads removed files,
  and "Remove bucket copies" deletes every set.
- Changing the bucket or the prefix is refused while confirmed sets exist,
  until one of those two actions completes.

## Decision: Configuration and credentials

| Field | Notes |
|---|---|
| Endpoint, region, bucket, prefix | Region defaults to `auto`. Path-style addressing is a switch, for MinIO |
| Access key ID and secret access key | The secret is encrypted at rest via `src/secrets_crypto.py` and is never returned by the API |
| Public base URL | Required for public links, such as a custom domain on the bucket |
| Days that a superseded set is retained | 7 by default |

- "Test connection" writes, reads, and deletes a small object. With a public
  base URL, it also fetches the object from that URL, and it verifies that the
  bucket does not list its contents to the public.
- Each field also has an environment variable with the prefix `MINUSPOD_S3_`.
- The S3 client is `boto3`, which is a new dependency. It is imported only
  when object storage is enabled.

## Decision: The client API

The 3.0.0 contract already allows this feature without a change.

- `audioUrl`, `transcriptUrl`, and `chaptersUrl` in the playback object may be
  bucket addresses. A client uses them as given.
- A response from the bucket has no media version header. A client uses
  `mediaVersion` from the playback object. Each set has its own object names,
  so a URL identifies one version.
- A gPodder app receives the same feed as any podcast app.
- Download History does not record a download from a public link, because the
  server does not receive the request.

## Decision: UI and documentation

- Settings receives an Object Storage section: the fields above, the three
  switches, Test connection, the upload states with counts, Retry failed
  uploads, Upload existing episodes, Restore local copies, and Remove bucket
  copies.
- The public links switch displays the following before it is enabled: "Anyone
  who has a link can download that file. Links are long and random, and they
  are not protected by feed keys. Removing a device does not revoke links that
  it already has."
- The episode page displays the upload state and the last error, and its menu
  receives Re-upload.
- `docs/object-storage.md`: setup for R2, S3, MinIO, and B2, the two lifecycle
  rules, and a statement that the operator is responsible for what a public
  bucket distributes.
- `openapi.yaml`: the routes under the `Storage` tag in
  `docs/client-api/client-api.openapi.yaml`.

## Tests

- A feed lists a bucket link for an episode only after every object of its set
  is confirmed.
- An upload that fails three times is marked `failed`, its error is stored,
  and the episode plays from the server.
- A failed upload that is retried does not run any pipeline stage.
- Re-upload on a confirmed set creates a new set and supersedes the previous
  one.
- After a recut, the previous set is still downloadable, and it is deleted
  after the retention period.
- Retention deletes a set immediately.
- No object name includes a slug, an episode ID, or a title.
- With public links disabled and the local copy removed, the audio route
  verifies the key and redirects to a presigned URL. A request without a valid
  key receives 401 and no redirect.
- With public links disabled, no response includes a bucket address other than
  that redirect.
- A feed served via Culvert lists the same bucket links as a feed served
  directly.
- A per-feed override disables uploads for one feed.
- The backfill reports its count and size with `dryRun`, stops on request, and
  resumes.
- The secret access key is never present in an API response or a log line.
- A missing object in a confirmed set marks the set `failed`.
- The test connection fails when the bucket lists its contents to the public.

## Alternatives considered

- **Bucket versioning with one object name per file.** R2 does not implement
  it. One name also gives mixed downloads during a recut, stale CDN copies, no
  clean change from one set to the next, and no version in the link.
- **The bucket replaces local storage.** Every install would depend on a
  bucket for playback, and the storage module would change before anything
  shipped.
- **Audio only.** An app that plays from the bucket while the server is
  offline would have no transcript, chapters, or artwork.
- **Presigned enclosure URLs.** They expire within 7 days.
- **Automatic upload of existing episodes.** It can saturate a home uplink for
  hours without warning, and it costs money on S3.
- **Retrying a failed upload indefinitely.** A failure that lasts a day
  requires a person, such as an expired key.
- **RSS in the bucket.** A stored file is one public copy and is outdated when
  the next episode is published. It fits only a feed without a key.
- **Culvert serving from R2.** It retains key checks while the server is
  offline, but it works with R2 only. It changes Culvert from a relay that
  stores nothing to one that reads stored content.
- **A release after the client API.** The operator chose to build both
  together. The feature is therefore its own build phase, disabled by default.
