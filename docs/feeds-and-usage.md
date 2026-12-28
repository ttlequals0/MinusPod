# Finding Feeds & Usage

[< Docs index](README.md) | [Project README](../README.md)

---

This video shows adding a podcast on a phone and playing it in a podcast app without its ads, from start to finish. The portrait cut and the file are listed in [Videos](videos/README.md).

https://github.com/user-attachments/assets/ee8f862a-2a66-4e62-bc5c-bee98fa96c97

## Finding Podcast RSS Feeds

MinusPod has a built-in podcast search on the Add Feed page. It uses Apple's iTunes directory (Default), which requires no account or API key. To use [PodcastIndex.org](https://podcastindex.org) instead, select it under Settings > Podcast search, get free API credentials at [api.podcastindex.org/signup](https://api.podcastindex.org/signup), and add them there. The **Test connection** button sends a signed one-result search to verify the credentials. Installs that already had PodcastIndex credentials before the provider option existed continue to use PodcastIndex until they choose otherwise.

![Podcast search on the Add Feed page, Dracula dark theme](images/podcast-search-dark.png)

To find RSS feeds manually:

1. **Podcast website** - Look for an "RSS" link in the footer or the subscription options.
2. **Apple Podcasts** - Search on [podcastindex.org](https://podcastindex.org) using the Apple Podcasts URL.
3. **Spotify-exclusive** - Not available (Spotify doesn't expose RSS feeds).
4. **Hosting platforms** - Common patterns:
   - Libsyn: `https://showname.libsyn.com/rss`
   - Spreaker: `https://www.spreaker.com/show/{id}/episodes/feed`
   - Omny: Check the page source for `omnycontent.com` URLs.

### No RSS feed at all

If a show never had an RSS feed to begin with, such as your own recordings or an archive of downloaded episodes, see [Local Feeds](local-feeds.md). That page covers building a feed from your own audio files rather than finding one to subscribe to. For a show that exists only on YouTube, see [YouTube Feeds](youtube-feeds.md).

## Usage

Add your modified feed URL to any podcast app:
```
http://your-server:8000/your-feed-slug
```

The web UI displays the feed URL and can copy it to the clipboard.

With [Culvert](culvert.md) on, each feed also has a remote feed address that works from anywhere. The copy button then opens a menu with **Copy local feed** and **Copy remote feed**. A QR button alongside the copy button shows a code for the subscribe link on an iPhone, iPad, or Android phone. The OPML export includes an address option to write remote addresses. A podcast app subscription is a single URL, so moving a show between the two means adding it again in the app.

### Transcripts

In **Settings > Transcripts and chapters**, enable **Generate VTT
Transcripts**. When a processed episode has a WebVTT transcript, its served RSS
item includes a `podcast:transcript` link with `type="text/vtt"`. A podcast app
that supports this tag can discover the transcript from the MinusPod feed.
Some processing modes may complete without a transcript; see
[Episode Processing Workflows](workflows.md).

A custom player integration can keep the original podcast subscription and
read the transcript link from the matching item in MinusPod's served feed.
Fetch the advertised URL rather than constructing a transcript endpoint.
Preserve its feed-key query string when authentication is enabled, and treat
that URL as a credential. See [Security, Storage & Custom Assets](security-and-storage.md).

The transcript timestamps describe MinusPod's processed audio. Pair them with
that audio for highlighting or tap-to-seek. If playback falls back to the
publisher's original audio, disable those timed interactions until the player
has a matching transcript or a time mapping. Do not use the cut transcript's
timestamps to locate ads in the original audio.

A player that skips ads itself can set the feed to **Detect only** (see
[How It Works > Detect Only](how-it-works.md#detect-only)). Nothing is cut, so the
served audio, the transcript, the chapters and the episode's `adMarkers` all use
the original audio's timeline.

This uses MinusPod's existing RSS and WebVTT interfaces; no server patch is
required. See [Podcasting 2.0](podcasting-2.0.md#regenerated-for-the-processed-audio)
for how transcripts are adjusted after cuts.

### Audiobookshelf

If you use [Audiobookshelf](https://www.audiobookshelf.org/) as your podcast client, its SSRF protection blocks requests to MinusPod when MinusPod runs on a local or private network. Add your MinusPod hostname or IP to Audiobookshelf's whitelist:

```
SSRF_REQUEST_FILTER_WHITELIST=minuspod.local,192.168.1.100
```

This is a comma-separated list of domains excluded from Audiobookshelf's SSRF filter. See [Audiobookshelf Security docs](https://www.audiobookshelf.org/docs/#security) for details.

MinusPod can also send new episodes to an Audiobookshelf library as they finish processing. See [Audiobookshelf sync](audiobookshelf-sync.md).

### Feeds on a private or LAN host

MinusPod blocks private, loopback, and LAN feed source addresses by default (SSRF protection). If a feed source is on a private address (a LAN Audiobookshelf server or a self-hosted feed), there are two options:

- Recommended: list only the hosts that you need in `MINUSPOD_PRIVATE_FEED_HOSTS`, a comma-separated mix of hostnames, IP addresses, and CIDR ranges, for example, `MINUSPOD_PRIVATE_FEED_HOSTS=nas.lan,192.168.1.0/24`.
  - A hostname entry allows that exact name (case-insensitive) on any private address.
  - An IP or CIDR entry allows any hostname that resolves entirely within the range.
  - Loopback, link-local, unspecified, and cloud metadata addresses are allowed only by an exact single-address entry (a bare IP, `/32`, or `/128`). A hostname or a wider range such as `127.0.0.0/8`, `169.254.0.0/16`, or `fd00::/8` never allows them.
  - Other private hosts remain blocked.
- All or nothing: `MINUSPOD_ALLOW_PRIVATE_FEED_HOSTS=true` allows every private feed source address and skips the port check.

Feed URLs must use port 80, 443, 8080, or 8443; otherwise, the add fails with "Blocked port". To use another port on a listed host, add it to the entry as `host:port`, for example, `MINUSPOD_PRIVATE_FEED_HOSTS=nas.lan:8000,192.168.1.7:3000,[fd00::5]:3000`. The entry also allows that host on the default ports, opens only that exact port, and applies to a hostname or a single IP, not a CIDR range.

Both variables apply to feed source URLs only (adding, editing, importing, and refreshing a feed, and redirects from them). Episode audio and artwork URLs found within a feed remain on the strict check. Neither variable can be changed from the UI.

### When episodes appear in the feed

A subscribed feed lists an episode as soon as MinusPod discovers it, before it is processed. The enclosure points to MinusPod, so playing or downloading an episode that is not yet processed starts processing on demand, even on a feed with auto-process disabled. The app receives HTTP 503 with a `Retry-After` header until the cut is ready, then the file. A pass-through episode usually skips the wait because MinusPod streams the publisher's MP3 to the first request while it saves the file. [Workflows](workflows.md) lists the cases that still wait. See [How It Works > Processing Queue](how-it-works.md#processing-queue).

| Setting | Where | Effect |
|---|---|---|
| Hide unprocessed | Feed Settings, per feed: Inherit (Default), On, or Off | On lists only episodes that finished processing. Off lists every discovered episode. Inherit follows the global default. |
| Only expose processed episodes in feed (Default: off) | Settings > Global defaults | The default for feeds set to Inherit. |
| Require manual approval (Default: off) | Settings > Global defaults, and per feed | Holds a finished episode out of the feed until you approve it. An episode that has not finished processing is not held. |

- A dormant feed that also hides unprocessed episodes omits new episodes from the feed, so an app cannot request them on demand. See [Dormant feeds](configuration.md#dormant-feeds).
- A held episode responds to requests for its audio with 503 and `{"error": "awaiting_approval"}`.
- Local feeds list every episode whatever its processing state, latest first, and are never filtered by Hide unprocessed. An episode held for approval is the one exception. The per-feed Hide unprocessed and Require manual approval selects are not shown for them. Their audio is served as uploaded until processing completes, so a play never waits.
- YouTube feeds list every discovered episode up to the feed's cap. Hide unprocessed applies to them but keeps only episodes with a published file, including one being reprocessed. See [YouTube Feeds](youtube-feeds.md#how-processing-works).
- A feed filter set to Hide from feed removes matching episodes from the list. With Keep in feed with original audio, the episode remains listed, and a play redirects (302) to the original audio without processing. See [Title blacklist](configuration.md#title-blacklist).
- A client on the blocked user agent list never starts processing; it is redirected to the original audio. See [Blocked user agents for just-in-time processing](configuration.md#blocked-user-agents-for-just-in-time-processing).
- An episode that failed permanently returns 410. HEAD requests never start processing; they proxy the upstream headers.

## Pocket Casts

Pocket Casts requests an unprocessed episode as soon as it sees it in the feed, which starts processing on feeds that list unprocessed episodes. See [When episodes appear in the feed](#when-episodes-appear-in-the-feed).

Pocket Casts fetches feeds from its own servers, so the feed URL must be public. A LAN or VPN-only address cannot be added; see [Local access](security-and-storage.md#local-access).

### Recommended setup

Enable **Authenticated feeds** (Settings > Data and security > Authenticated feeds, described in [Security, Storage & Custom Assets](security-and-storage.md#authenticated-feeds-optional)) and subscribe with the keyed feed URL. A keyed URL is one that only your instance's subscribers use. The key is part of the RSS, MP3, transcript, chapter, and artwork URLs, so every request that Pocket Casts makes for the show is authenticated. Pocket Casts has not fetched that URL before, so it avoids the stale copy described under [Served feeds are marked private](#served-feeds-are-marked-private).

If a WAF rule on the feed host filters by user agent, it must accept the Pocket Casts user agent. See the [Cloudflare WAF example](security-and-storage.md).

### Pocket Casts transcripts

MinusPod adds the `podcast:transcript` tag to an episode only after it is processed and a transcript exists. **Generate VTT Transcripts** must also be enabled (see [Transcripts](#transcripts) above). Until then, the served feed includes no transcript URL for the episode.

- A publisher's transcript is never passed through on a processed episode because its timestamps would not match the cut audio.
- Two cases use it, and both serve MinusPod's own VTT, not the publisher's URL:
  - A pass-through episode: MinusPod imports a timed upstream transcript. See [Podcasting 2.0](podcasting-2.0.md#regenerated-for-the-processed-audio).
  - A Skip ad detection feed with **Use publisher transcript and chapters** enabled: a timed transcript that fits the audio replaces Whisper, and cues that overlap a cut are omitted. See [Skip Ad Detection](how-it-works.md#skip-ad-detection).

An episode that Pocket Casts read before it was processed has no feed transcript until the app reads the feed again. The app may show its own transcript option for it, which may require a Pocket Casts subscription. If an episode still shows no feed transcript after it is processed, use the `?fresh=1` workaround below.

### Check the feed

Open the served feed URL and look for `<podcast:transcript ...>` inside the episode's `<item>`, then open the `url` it names. If the tag is present and the URL opens, the feed is correct for that episode.

### Served feeds are marked private

Pocket Casts matches an added feed to a public listing when the Title,
Author, Website URL, and Thumbnail URL match, then shows the public show's
metadata rather than yours. The documented fix is `<itunes:block>Yes</itunes:block>`
in the feed. MinusPod adds that tag to every feed that it serves and replaces any
upstream `itunes:block` value, so directories skip the feed and Pocket Casts
stops matching it. Apple Podcasts and Overcast treat the feed as private but
still accept it when added by URL.

Disable it with **Mark served feeds private** in Settings
(`feedItunesBlock`, Default: on). The upstream value then passes through
unchanged. Pocket Casts keeps a match that it already made, so remove a matched
feed and re-add it.

Pocket Casts fetches feeds from its own servers and caches what it fetched for a
feed URL. If you first added a URL while it returned the wrong content (a wrong
address, the private tag disabled, or ads not yet removed), removing and re-adding
that URL may continue to show the old copy.

To work around it, add the feed under a URL that Pocket Casts has not seen: append `?fresh=1`, or `&fresh=1` after an existing `?key=`. MinusPod ignores unknown query parameters and serves the same feed.

## Episode type

A served feed keeps each episode's `itunes:episodeType` (`full`, `bonus`, or
`trailer`) from the source feed, so a player can tell a trailer from a full
episode. A value outside those three is omitted. The type is kept for episodes
that have dropped out of the source feed.

## Tags from the source feed

A served feed keeps every source feed tag that MinusPod does not generate,
on the channel and on each episode. That includes `itunes:season`,
`itunes:title`, `podcast:season`, `podcast:person`, `dc:creator`, categories, custom
namespaces, and the rest, with their attributes and nested elements. A player can then group
episodes by season and show the same credits as in the source feed.

MinusPod writes some tags itself, so they are not copied. On the channel, those are
the title, link, description, language, artwork, build date, generator, and
`podcast:locked`. On an episode, they are the title, link, description, `guid`,
`pubDate`, enclosure, `content:encoded`, `itunes:summary`, `itunes:duration`,
`itunes:episode`, `itunes:episodeType`, `itunes:explicit`, `itunes:image`, and the
transcript and chapters links. A `guid` keeps its `isPermaLink` attribute, so an ID
that is not a URL is not served as a link.

Tags that point to the original audio or to the original feed are removed, and so
are tags from namespaces that a browser would execute, such as XHTML and SVG.
[Podcasting 2.0](podcasting-2.0.md#deliberately-stripped) lists them with the reasons.

- An episode keeps at most 64 KiB of extra tags. A larger set is omitted for that episode.
- Episodes that have left the source feed keep the tags stored at the last refresh.
- A refresh that sees an episode without extra tags, or more than the limit, clears the tags stored for it.
- An episode stored before this behavior shows no extra tags until the next refresh and receives them only if it is still in the source feed.

## LLM Cost and Model-Usage Stats API

Two read-only endpoints expose the LLM call ledger for cost tracking: `GET /api/v1/stats/model-usage` breaks down spend by provider and model, and `GET /api/v1/stats/episode-costs` breaks it down by episode instead. Both are paginated (`page`, `limit`), sortable (`sortBy`, `sortDir`), and filterable by date range (`from`, `to`, whole days of the optional `tz` time zone, default UTC), `podcastSlug`, `provider`, and `model`.

Spend includes failed calls that the provider still billed. A model's cost may be `unknown` if MinusPod has no pricing data for it; `model-usage` reports these separately as `unknownCostCount` rather than folding them into the total as zero. `episode-costs` distinguishes an episode's most recent processing run (`latestRunCostUsd`) from its lifetime total across every run (`cumulativeCostUsd`), which differ once an episode has been reprocessed.

See `openapi.yaml` for full parameter and response details.

---

[< Docs index](README.md) | [Project README](../README.md) | [Feature index](feature-index.md)
