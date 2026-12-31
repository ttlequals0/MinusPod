# Podcasting 2.0 in MinusPod

[< Docs index](README.md) | [Project README](../README.md)

---

## Contents

- [The rule](#the-rule)
- [What MinusPod supports](#what-minuspod-supports)
- [Podping](#podping)
- [Feed identity](#feed-identity)
- [Upstream namespace URIs](#upstream-namespace-uris)
- [Compatibility with older players](#compatibility-with-older-players)
- [Example served feed](#example-served-feed)
- [References](#references)

MinusPod sits between the original podcast feed and your player. It
downloads each episode, removes ad segments, re-encodes the audio, and
serves a modified RSS feed that points to the processed files.

MinusPod is a proxy that rewrites someone else's feed, so the Podcast Namespace
(the `podcast:` tags often called "Podcasting 2.0") requires care.

Almost none of this is configurable. Each feed can choose how its
`podcast:chapters` tag is populated (see "Chapter modes" below), and
Podping listening is an opt-in, instance-wide toggle (Default: off; see "Podping"
below). Everything else is automatic for every feed MinusPod serves.

This document covers the proxy case. On a [local feed](local-feeds.md),
MinusPod is the publisher, so there is no upstream tag to pass through,
strip, or regenerate. See
[Local Feeds > Podcasting 2.0 fields](local-feeds.md#podcasting-20-fields)
for what a local feed emits.

Chapters and transcript for the cut audio, the served feed's namespace tags, and the chapter settings. The portrait cut and the file are in [Videos](videos/README.md).

https://github.com/user-attachments/assets/5cf2b084-942b-4d74-b4e6-59156696d416

## The rule

Every Podcast Namespace tag falls into one of four buckets:

1. **Pass through**: the tag is still true after ad removal, so the
   upstream value is copied into the served feed unchanged.
2. **Regenerate**: the tag describes the audio, so MinusPod produces
   its own version for the processed file.
3. **Strip**: the tag asserts something about the original audio that
   is false for the re-cut file, so it is removed.
4. **Always emit**: MinusPod adds the tag regardless of the upstream
   feed.

## What MinusPod supports

### Always emitted

| Tag | Behavior |
|---|---|
| [`podcast:guid`](https://podcasting2.org/docs/podcast-namespace/tags/guid) | MinusPod mints its own feed GUID. See "Feed identity" below. |
| [`podcast:txt`](https://podcasting2.org/docs/podcast-namespace/tags/txt) (`purpose="ai-content"`) | Always set to `true`: the served feed discloses that MinusPod re-cuts the audio. Any upstream `ai-content` value is replaced. |

### Passed through from the original feed

Everything that MinusPod does not generate is copied from the original feed, on the channel and on each episode. That includes tags this page does not list, tags from other namespaces, and custom ones, with their attributes and nested elements. The served feed's root element declares the namespaces they use. The exceptions are the regenerated and stripped tags below and the tags that MinusPod writes itself. On the channel, those are the title, link, description, language, artwork, build date, generator, and `podcast:locked`. On an episode, they are the title, link, description, `guid`, `pubDate`, `enclosure`, `content:encoded`, `itunes:summary`, `itunes:duration`, `itunes:episode`, `itunes:episodeType`, `itunes:explicit`, `itunes:image`, and the transcript and chapters links. A channel-level `itunes:explicit` passes through.

An episode's extra tags are limited to 64 KiB, counted in bytes. Past that, MinusPod serves the episode without them. Episodes that have left the source feed retain the tags stored at the last refresh. An episode stored earlier receives its tags at its next refresh if it is still in the source feed. A refresh that sees an episode with no extra tags, or with more than the limit, clears the tags stored for it.

These remain accurate after ad removal:

| Tag | Why it survives |
|---|---|
| [`podcast:funding`](https://podcasting2.org/docs/podcast-namespace/tags/funding) | The creator's donation links are unaffected by ad removal. |
| [`podcast:locked`](https://podcasting2.org/docs/podcast-namespace/tags/locked) | Reflects the creator's intent about feed re-import. If the original feed has no `locked` tag, MinusPod emits `locked` as `yes` because a private re-feed should not be imported into public directories. |
| [`podcast:podroll`](https://podcasting2.org/docs/podcast-namespace/tags/podroll) | Show recommendations remain valid and useful for discovery. |
| [`podcast:value`](https://podcasting2.org/docs/podcast-namespace/tags/value), [`podcast:valueRecipient`](https://podcasting2.org/docs/podcast-namespace/tags/value-recipient), [`podcast:valueTimeSplit`](https://podcasting2.org/docs/podcast-namespace/tags/value-time-split) | Value-for-value payment information is passed through unchanged so listener support still reaches the original creator. MinusPod does not insert itself into the payment split. |
| [`podcast:license`](https://podcasting2.org/docs/podcast-namespace/tags/license) | Content license is metadata, not tied to the audio timeline. |
| [`podcast:medium`](https://podcasting2.org/docs/podcast-namespace/tags/medium) | Describes the type of content, unaffected. |
| [`podcast:person`](https://podcasting2.org/docs/podcast-namespace/tags/person) | Host and guest credits are unaffected by cutting. |
| [`podcast:updateFrequency`](https://podcasting2.org/docs/podcast-namespace/tags/update-frequency) | The publishing schedule does not change. |
| [`podcast:season`](https://podcasting2.org/docs/podcast-namespace/tags/season), [`podcast:episode`](https://podcasting2.org/docs/podcast-namespace/tags/episode) | Structural numbering, no timeline dependency. Kept on the channel and on each episode, with the `name` and `display` attributes. |
| [`podcast:trailer`](https://podcasting2.org/docs/podcast-namespace/tags/trailer) | A trailer is a separate file, not an offset into the episode. |
| [`podcast:image`](https://podcasting2.org/docs/podcast-namespace/tags/image) | Artwork sources improve display and are unaffected. The deprecated plural `podcast:images`, if present upstream, is also passed through unchanged. |
| [`podcast:socialInteract`](https://podcasting2.org/docs/podcast-namespace/tags/social-interact) | Comment and discussion links are unaffected. |
| [`podcast:block`](https://podcasting2.org/docs/podcast-namespace/tags/block) | The publisher's directory-block hints. Multiple instances are allowed, optionally scoped to one platform with an `id` attribute (e.g., `id="apple"`). MinusPod copies each one verbatim. Stripping these would silently expose the re-feed in directories the publisher chose to keep it out of. |
| [`podcast:complete`](https://podcasting2.org/docs/podcast-namespace/tags/complete) | Boolean for "no more episodes are coming". Applies to the show, not the audio timeline; ad removal does not change whether the run is over. |
| [`podcast:txt`](https://podcasting2.org/docs/podcast-namespace/tags/txt) (general, no `verify` purpose) | Free-form metadata, harmless to pass through. |

### Regenerated for the processed audio

MinusPod produces these for the cut file. The upstream versions are
discarded because their timestamps point into the original, uncut audio,
and subscribers must never be sent to a publisher URL.

Until an episode is processed, the served feed contains no transcript or
chapter URL for it. A play of the audio enclosure starts a JIT processing
job and returns 503 until the cut is ready. Local and YouTube feeds serve the
original audio in the meantime. A filtered episode or a blocked user agent receives a 302
to the original, a permanently failed episode receives 410, and a HEAD request never
starts a job. See [When episodes appear in the feed](feeds-and-usage.md#when-episodes-appear-in-the-feed).

| Tag | Why it is regenerated |
|---|---|
| [`podcast:transcript`](https://podcasting2.org/docs/podcast-namespace/tags/transcript) | MinusPod generates a transcript aligned to the processed audio. An upstream transcript would be offset by every removed ad and would point subscribers to the publisher's CDN. The upstream tag is read but never served, to diff against MinusPod's own transcript for ad evidence; see [Upstream Transcript Differential](transcript-differential.md). |
| [`podcast:chapters`](https://podcasting2.org/docs/podcast-namespace/tags/chapters) | MinusPod serves its own chapters JSON. Its contents depend on the effective chapter mode; see "Chapter modes" below. |
| `itunes:duration` | Recomputed from the processed file's actual length. |
| `enclosure length` | The processed file's byte size. An unprocessed episode passes through upstream's `length` when declared, omitting the attribute otherwise. |

Pass-through episodes are the exception: nothing is cut, so the publisher's timestamps remain valid. At processing time, MinusPod imports the item's `podcast:chapters` and `podcast:transcript` and serves them from its own URLs, never the publisher's.

- A timed transcript (VTT, SRT, or JSON) is stored as the episode transcript, with a VTT when VTT transcripts are enabled.
- An untimed transcript (HTML or plain text) appears only in the Transcript card, with no VTT.
- Once the feed leaves pass-through, the next reprocess transcribes the episode with Whisper. The publisher transcript is not used for detection.

### Chapter modes

Settings > Output > Transcripts and chapters sets the chapter mode: **Auto** (Default),
**Always generate**, or **Off**. New feeds and feeds set to Inherit use that
choice; an explicit Feed Settings value overrides it. During normal processing,
the mode is applied only when Generate Chapters is enabled.

**Auto** takes chapters from the first of the following that yields usable chapters:

1. Embedded ID3 publisher chapters, including a single chapter. The cut step remaps them and preserves their images and links, and recuts recover their metadata from the retained original.
2. The feed's separate `podcast:chapters` JSON file, captured at the last feed refresh. MinusPod fetches it, remaps its timestamps the same way, and uses it when at least two chapters survive.
3. AI-generated chapters.

A failed or malformed JSON fetch counts as unknown, not as "no chapters", and falls back to generation. If the embedded probe fails (for example, a transient ffprobe error), the chapter step is skipped for that run. This ensures that the ID3 frames that the cut step wrote are not overwritten.

Encrypted, compressed, restricted, or malformed ID3 chapter tags stop processing
before existing audio and chapter data are replaced.

Chapter images are served locally when their JPEG or PNG data fits the artwork
size limit. Other embedded image formats remain in the ID3 tags. Local image
URLs retain the validated feed key supplied with the chapter request.

**Always generate** skips the probe and always produces AI chapters. The exception is a Skip ad detection feed with **Use publisher transcript and chapters** enabled. It still probes the embedded and `podcast:chapters` chapters first and generates only when the publisher gives fewer than two. With the same option enabled, a timed `podcast:transcript` replaces Whisper for that feed (see [How It Works > Skip Ad Detection](how-it-works.md#skip-ad-detection)). Chapter mode Off still produces no chapters.

AI chapter titles are written in the feed's transcription language override, else the global transcription language. With the language set to auto,
the titles follow the language spoken in the transcript. Feed chapter notes are
added after this instruction, so a note can still ask for another language.

**Off** stops chapter work for episodes processed from then on: no
probing, no generation, nothing saved, so those episodes have no
`podcast:chapters` tag. Episodes processed earlier retain their chapters until reprocessed.

### Chapters in episode descriptions

Most apps display `podcast:chapters` only once playback starts. To list chapters while browsing, enable **List chapters in episode
descriptions** under Settings > Output > Transcripts and chapters (`chaptersInNotes`,
Default: off).

- Each episode's description in the served feed, and on the episode page, ends with a `Chapters` block: one `mm:ss Title` line per chapter, `h:mm:ss` past an hour. It uses the same chapters as the JSON.
- The block is added when the description is served and never stored, so disabling the setting removes it and regenerating chapters updates it.
- Each feed can override the global value on its Feed Settings page (`chaptersInNotes`: `on`, `off`, or unset to follow the global setting).

When a feed keeps its full show notes in `content:encoded`, MinusPod serves
them as `content:encoded` with the same chapter block and timestamp shift,
while `description` retains the feed's short summary. An item's `itunes:summary`
is served unchanged, without the chapter block or the timestamp shift.

### Review links in episode descriptions

To jump from a podcast app to an episode in MinusPod, enable **Add review
links to episode descriptions** under Settings > Output > Transcripts and chapters
(`reviewLinksInNotes`, Default: off). The description of every episode that
MinusPod has seen then ends with the following links:

- **Review in MinusPod** opens the episode page.
- **Thumbs up** opens it with `?rate=up`, **Thumbs down** with `?rate=down`. Either applies that rating when the page loads, confirms it with an Undo button, and removes the parameter from the address bar. Thumbs down also moves focus to the comment box.
- Links saved in an app from earlier versions (`?rate=5`, and `?rate=1` to `?rate=4`) still work as up and down.

Behavior:

- Links are added as soon as MinusPod has the episode, including while it is still processing, because some apps never refresh show notes. Items that MinusPod has not yet discovered receive no links.
- A rating link is a page address, not an API call. It requires a browser logged in to MinusPod; otherwise, it goes through the login page.
- Links are built from `UI_BASE_URL`, or `BASE_URL` when that is unset.
- Each feed can override the global value on its Feed Settings page (`reviewLinksInNotes`: `on`, `off`, or unset to follow the global setting).

### Processing summary in episode descriptions

To see what MinusPod did to an episode without opening it, enable **Add a
processing summary to episode descriptions** under Settings > Output > Transcripts and
chapters (`processingSummaryInNotes`, Default: off). The description of each
processed episode then ends with a summary of up to two lines:

- The cut line: `3 ads removed (4m 12s)`, `1 ad removed (45s)` for a single cut, or `No ads removed` when nothing was cut.
- The mode line: `Mode: Standard`, `Mode: Keep content only`, `Mode: Transcript and chapters only`, `Mode: Pass-through`, `Mode: Cue-only`, or `Mode: SponsorBlock`.

Behavior:

- The cut line follows the episode's processed result, the same `adsRemoved` and `timeSaved` that the episode page shows. The time uses compact units, such as `45s`, `4m 12s`, or `1h 1m 2s`. It has no colons, so podcast apps do not treat it as a chapter timestamp.
- The mode line shows the mode that the episode was processed in (`processedMode`). Episodes processed before the mode was recorded receive only the cut line.
- A pass-through episode receives only the mode line because nothing was checked. So does a Transcript and chapters only episode with no cuts.
- The order is the original description, the chapter list, the review links, then the summary.
- Only processed episodes receive the summary. Episodes still processing or awaiting approval receive none, and the cut line requires a recorded duration.
- It is added when the description is served and never stored, so disabling the setting removes it.
- Each feed can override the global value on its Feed Settings page (`processingSummaryInNotes`: `on`, `off`, or unset to follow the global setting).

### Ad chapters

Set a category's segment action to **Mark** (Settings > Detection > Segment actions, or
a feed's own override; see [Configuration > Segment
categories](configuration.md#segment-categories)), and MinusPod adds a
chapter at the start of each marked break and a resume chapter at its end,
so an app that skips by chapter can jump past it.

- **Keep** leaves the segment in the audio and publishes no chapter for it.
- A known ad pattern match or an inserted ad in a Keep or Mark category follows the Known ad patterns or Inserted ads override row instead, which cuts it by default. Setting a row to Mark gives those segments a chapter as well; see [Configuration > Overrides for Keep and Mark](configuration.md#overrides-for-keep-and-mark).
- Chapters have no end time, hence the resume chapter. When a generated chapter already starts within two seconds of the end, it serves as the resume point.
- A feed whose chapters mode is Off receives no chapters, Mark or not.

A marked segment requires a detection confidence of at least **Minimum
confidence** (Settings > Output > Transcripts and chapters, Default: 0.9). Enable
**Include segments waiting for review** (Default: off) to chapter held segments as well when
the category they are held under resolves to Mark on that feed.

- They use the waiting-for-review title format.
- Rejecting one removes its chapter without a recut.
- Confirming one queues a recut, which rebuilds the chapter list.

Titles come from **Chapter title** (Default: `Ad: {label}`), **Title
while waiting for review** (Default: `Possible ad: {label}`), and **Resume title**
(Default: `Show`). `{label}` is the category name, such as Sponsor. `{category}` is
its ID, such as `sponsor`, for players that match chapter titles by
keyword.

Switching a category between Keep and Mark, globally or on one feed, takes
effect the next time that feed's chapters are rebuilt: Regenerate Chapters
on an episode, or Re-render episodes with current segment actions on the
feed. Existing episodes are not backfilled automatically.

A category's segment action is the only chapter switch. The deprecated
`adChaptersEnabled` and `adChapterCategories` API fields map onto it:

- `adChaptersEnabled` returns true when any category is Mark. `false` sets every Mark to Keep; `true` has no effect.
- A `true` or `false` entry in `adChapterCategories` sets that category to Mark or Keep.
- New integrations should set `segmentCategoryActions` to `mark` directly.

### Deliberately stripped

These describe the original audio's timeline or bytes, or point to the original audio or feed, and are false or harmful after ad
removal. Two of them may make a conformant player refuse to play the episode. They are removed on the channel and on episodes, except where a row says otherwise.

| Tag | Why it is removed |
|---|---|
| [`podcast:soundbite`](https://podcasting2.org/docs/podcast-namespace/tags/soundbite) | `startTime` and `duration` point into the original timeline. After cutting, that offset is incorrect, so a "highlight" would play the wrong audio, possibly mid-sentence or inside a removed ad. |
| [`podcast:integrity`](https://podcasting2.org/docs/podcast-namespace/tags/integrity) | A cryptographic hash of the original audio bytes. The processed file will never match it. A player that verifies integrity will reject the episode outright. |
| [`podcast:alternateEnclosure`](https://podcasting2.org/docs/podcast-namespace/tags/alternate-enclosure) | Points to other copies of the original, un-stripped audio. Following it bypasses ad removal entirely. |
| [`podcast:source`](https://podcasting2.org/docs/podcast-namespace/tags/source) | Describes sources of the original audio, not the processed file MinusPod serves. |
| [`podcast:liveItem`](https://podcasting2.org/docs/podcast-namespace/tags/live-item) | A live stream. By the time MinusPod has downloaded and processed recorded audio, the live event is over. It has no meaning in a re-cut feed. |
| `podcast:podping` | Declares how the original feed announces updates. MinusPod reads it for the listener (see [Podping](#podping)) but never serves it, because it sends no Podping. |
| [`podcast:guid`](https://podcasting2.org/docs/podcast-namespace/tags/guid) | The original feed's identity. MinusPod mints its own. See [Feed identity](#feed-identity). |
| `psc:chapters`, `media:content`, `media:group` | Podlove chapters use the original timeline. The media elements point to the original audio file. |
| Any element with a `src`, `href`, `url`, or `uri` attribute, or text, that is the episode's original audio URL, and `atom:link` with `rel="enclosure"` | Following it plays the original audio with its ads. On the channel, any episode's original audio URL counts. URLs match when they differ only in `http` versus `https`, a default port, host case, a trailing dot on the host, userinfo, a fragment, whitespace, or percent-encoding. The query counts. |
| Channel `atom:link` with `rel="self"`, `hub`, `next`, `prev`, `previous`, `first`, `last`, or `current` | They describe the original feed's address, not the served one. Other `atom:link` relations pass through. |
| Channel `cloud` | It registers with the original feed's host for update notices. |
| Channel `itunes:new-feed-url` | It would move subscribers to the original feed. |
| [`podcast:txt`](https://podcasting2.org/docs/podcast-namespace/tags/txt) (`purpose="verify"`, `purpose="applepodcastsverify"`, or `purpose="ai-content"`) | An `ai-content` entry is dropped because MinusPod writes its own (see Always emitted). The other two are ownership-verification tokens that a hosting platform issued to the original publisher. They prove nothing about a MinusPod re-feed, and passing them through leaks the original owner's tokens into a feed they do not control. |

For `atom:link`, `rel` contains space-separated values, and a link with no `rel` counts as `alternate`.

Elements and attributes from namespaces that a browser would execute are never passed through, with everything inside them: XHTML, SVG, MathML, XSLT, XLink, XInclude, XML Events, XBL, XUL, XHTML 2, and SMIL. Namespace URIs, well-known tag names, `rel` and `purpose` values, and URL attribute names are compared after trimming whitespace and ignoring case. The `http://` and `https://` forms of a namespace URI count as one. Served feeds send `Content-Security-Policy: default-src 'none'; sandbox` and `X-Content-Type-Options: nosniff`.

Channel children named `item` or `entry` never pass through. The text of `itunes:subtitle`, `itunes:summary`, `media:description`, `content:encoded`, `atom:summary`, and `atom:content` goes through the same sanitizer as descriptions, which strips scripts and event handlers. A feed whose root puts the core RSS tags in a default namespace is treated as plain RSS.

## Podping

Podping is a Hive blockchain notification bus that podcast hosts use
to announce "this feed just updated" when they publish. MinusPod can listen
for these notifications about the feeds it re-serves, but never sends its own.

### MinusPod listens (opt-in)

Settings > General > Global defaults includes a **Podping notifications**
toggle (Default: off). When enabled, MinusPod polls public Hive API nodes
roughly every 3 seconds for new blocks, reads the `podping` and `pp_`-prefixed
custom JSON operations in them, and checks each announced feed URL against your
configured feeds. On a match, it stamps that feed's "last podping" time and
refreshes that one feed immediately rather than waiting for the next scheduled RSS poll.

No Hive account, keys, or wallet are required. The listener reads only the
public chain, with roughly two outbound HTTPS requests every 3 seconds while
the toggle is on (a head poll plus a block fetch). If a node is unreachable,
the listener rotates to the next one and backs off.

When Podping is enabled, open **Podping servers** beneath the toggle to
edit the Hive RPC node list. Add between 1 and 20 HTTP(S) endpoint URLs,
remove or reorder them, then save. MinusPod normalizes and deduplicates the
list and rotates through it for listener traffic and health checks. **Reset
defaults** restores the shipped list. These endpoints are separate from the
observed feed hosts shown in System Health.

Each feed determines which senders count:

- `<podcast:hiveAccount account="...">` inside its `<podcast:podping>` tag names the allowed accounts. MinusPod ignores podpings for that feed from anyone else.
- `usesPodping="false"` asks to be polled, so MinusPod skips podping refreshes for that feed.
- A feed that says nothing accepts any sender.

Scheduled polling runs either way, so a declaration can at worst leave a feed on the schedule.

Settings > System status lists each node's endpoint, latest HTTP status,
and last successful response time, and identifies the node that handles listener
traffic. While the listener is enabled, MinusPod checks every node at startup
and every five minutes. **Check now** runs the same check on demand, even when
the listener is disabled. These checks do not change the active node. The same
summary and check progress are available from `GET /api/v1/system/status`.

Podping is an accelerator, not a replacement for polling. The
scheduled RSS refresh (see [How It Works > Processing
Queue](how-it-works.md#processing-queue) and the [Feed Refresh and
Podping](configuration.md#feed-refresh-and-podping) settings) continues
to run unchanged, so a missed notification costs nothing: the feed is
picked up on its next regular poll.

Coverage depends on the host. Hosts sending Podping notifications
include Spreaker, Buzzsprout, RSS.com, PodServe, Transistor, RedCircle,
Captivate, Podigee, Fireside, PRX Dovetail, Blubrry, Podhome, and
Alitu, alongside a long tail of self-hosted and WordPress feeds. Many
large hosts, including Acast, Megaphone, Libsyn, Simplecast, and Omny,
do not. The toggle speeds up only feeds whose host pings.

That list is a snapshot from three days of Podping traffic on the Hive
chain in July 2026, and hosts adopt Podping over time. Use the Podping
line below to see what a specific feed receives.

With the listener enabled, the feed detail page and the feed lists show one
line per feed, hidden when the listener is disabled:

- `Podping: last ping at <time>` once a notification has arrived for that feed.
- `Podping: enabled, none received yet` when the feed's own tag declares `usesPodping="true"` but it has not been pinged.
- `Podping: never` for everything else.

The API returns more detail:

- `podpingCoverage` on the feeds endpoints separates the reasons a feed reads as never:
  - the publisher declined Podping
  - the publisher opted in but nothing has arrived
  - the host was seen pinging other feeds in the last 30 days
  - nothing is known
- `podpingUses` and `podpingHiveAccounts` return the parsed declaration.
- `GET /api/v1/podping/hosts` lists every domain the listener has seen announcing feeds, which confirms that the listener is receiving traffic at all.
- A feed that remains on never while `/podping/hosts` shows its host pinging usually means that MinusPod's stored source URL does not match what the host announces.

### MinusPod does not emit Podping

MinusPod does not send Podping notifications for the feeds it serves
and has no `podcast:podping` tag or setting to enable that.

A served feed changes only when the upstream feed changes, and players
already discover that through the upstream host. Announcing a re-feed would
tell the ecosystem about a private, ad-stripped derivative of content you do
not own.

## Feed identity

MinusPod mints its own `podcast:guid` rather than reusing the original
feed's, because reusing it could make aggregators treat the two feeds as one.

The GUID follows the
[Podcast Namespace `guid` spec](https://podcasting2.org/docs/podcast-namespace/tags/guid):
a deterministic UUIDv5 over the served feed URL, so the same URL always
produces the same GUID. If you move MinusPod to a different domain, the
served URL and the GUID change.

## Upstream namespace URIs

The Podcast Namespace spec treats several xmlns URIs as equivalent, and
feeds use them interchangeably. MinusPod accepts all of these on parse:

- `https://podcastindex.org/namespace/1.0`
- `https://github.com/Podcastindex-org/podcast-namespace/blob/main/docs/1.0.md`
- `https://github.com/Podcastindex-org/podcast-namespace/blob/master/docs/1.0.md`
- The `http://` variants of each

The served feed always declares the canonical `https://podcastindex.org/namespace/1.0`
URI on its `<rss>` root, no matter which form the upstream feed used.
Passthrough tags are re-emitted under the canonical `podcast:` prefix.

Other namespaces retain the prefix that the upstream feed declared for them. If an
upstream feed uses `itunes`, `content`, `podcast`, or another prefix that MinusPod
already uses for a different URI, MinusPod's own URI takes precedence, and the passed-through
element receives a generated prefix.

## Compatibility with older players

Every tag that MinusPod adds is in the `podcast:` namespace, so a player that
does not understand a tag ignores it. The standard RSS and `itunes:`
elements are unchanged, and older clients continue to work.

## Example served feed

[docs/examples/served-feed.xml](examples/served-feed.xml) is a sanitized
excerpt of a served feed. It shows the `podcast:guid`, `podcast:locked`,
`podcast:funding`, `podcast:txt`, `podcast:transcript`, and
`podcast:chapters` tags as MinusPod emits them.

## References

External Podcasting 2.0 documentation:

- [Podcasting 2.0 documentation home](https://podcasting2.org/docs)
- [Podcast Namespace introduction](https://podcasting2.org/docs/podcast-namespace)
- [RSS 2.0 namespace declaration](https://podcasting2.org/docs/podcast-namespace/1.0)
- [Full tag reference](https://podcasting2.org/docs/podcast-namespace/tags/transcript)
  (sidebar lists every tag)
- [Podcast Namespace source repository](https://github.com/Podcastindex-org/podcast-namespace)
- [Podcasting 2.0 apps and players](https://podcasting2.org/apps)
- [Publishing tools and hosts](https://podcasting2.org/publishing-tools)

Per-tag specifications are linked inline from the tables above.

---

[< Docs index](README.md) | [Project README](../README.md) | [Feature index](feature-index.md)
